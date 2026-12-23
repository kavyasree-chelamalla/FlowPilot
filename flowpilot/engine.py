"""Approved, allowlisted actions. A fresh browser context and folder per run."""
import csv, email, imaplib, ipaddress, json, mimetypes, os, re, shutil, socket, ssl, time
from email.header import decode_header, make_header
from email.policy import default
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from . import db, config
from .schema import validate

class Cancelled(Exception): pass

def safe_path(root, name):
    p=(root / name).resolve()
    if not p.is_relative_to(root.resolve()): raise ValueError("File path escapes the run folder.")
    return p

def unique_path(directory, filename):
    filename=Path(str(filename).replace("\\","/")).name
    filename=re.sub(r'[^a-zA-Z0-9._ -]',"_",filename).strip(" .")[:150] or "download"
    directory.mkdir(parents=True,exist_ok=True)
    p=directory / filename
    n=1
    while p.exists():
        p=directory / f"{Path(filename).stem}-{n}{Path(filename).suffix}"
        n+=1
    return p

def host_permitted(host, allowed):
    if not host or host.lower() not in allowed: return False
    if config.ALLOW_PRIVATE: return True
    try:
        ips=[ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(host,None)]
        return bool(ips) and all(ip.is_global for ip in ips)
    except (OSError,ValueError): return False

def check_url(url, allowed):
    u=urlsplit(url)
    if u.scheme not in ("http","https") or u.username or u.password or not host_permitted(u.hostname,allowed):
        raise ValueError("URL or host is outside the approved network scope.")
    return u

def parse_file(path):
    if path.stat().st_size>config.MAX_BYTES: raise ValueError("File exceeds the parsing limit.")
    suffix=path.suffix.lower()
    result={"file":path.name,"bytes":path.stat().st_size,"format":suffix[1:]}
    if suffix==".csv":
        with path.open(encoding="utf-8-sig",errors="replace",newline="") as f:
            import itertools
            result["rows"]=list(itertools.islice(csv.reader(f),501))
    elif suffix==".json":
        # Bound sample size; avoid embedding an entire large document.
        sample=path.read_text(encoding="utf-8",errors="replace")[:100000]
        try: result["data"]=json.loads(sample)
        except ValueError: result["text_preview"]=sample
    elif suffix==".xlsx":
        from openpyxl import load_workbook
        w=load_workbook(path,read_only=True,data_only=True)
        try:
            result["sheets"]={s.title:[[str(v) if v is not None else None for v in row]
                                      for row in s.iter_rows(max_row=min(s.max_row or 1,200),max_col=min(s.max_column or 1,100),values_only=True)]
                              for s in w.worksheets[:20]}
        finally: w.close()
    elif suffix==".pdf":
        from pypdf import PdfReader
        r=PdfReader(path)
        result["pages"]=len(r.pages)
        result["text_preview"]="\n".join((p.extract_text() or "")[:10000] for p in r.pages[:20])[:100000]
    elif suffix in (".txt",".html",".log",".xml",".md",".tsv"):
        with path.open(encoding="utf-8",errors="replace") as f: result["text_preview"]=f.read(100000)
    else: result["note"]="Unsupported for extraction; original file preserved."
    return result

class Engine:
    def __init__(self,run):
        self.run=run; self.id=run["id"]; self.plan=validate(db.loads(run["definition"]))
        self.root=safe_path(config.ARTIFACTS,run["output_dir"])
        self.root.mkdir(parents=True,exist_ok=True)
        self.allowed=set(self.plan["allowed_hosts"])
        self.browser=self.pw=self.context=self.page=None
        self.deadline=time.monotonic()+config.MAX_RUN_SECONDS
        self.last_file=None
    def check(self):
        with db.tx() as c: r=c.one("SELECT status,cancel_requested FROM runs WHERE id=?",(self.id,))
        if not r or r["cancel_requested"] or r["status"] not in ("running","waiting_input"): raise Cancelled()
        if time.monotonic()>self.deadline: raise TimeoutError("Run exceeded its configured time limit.")
    def credential(self,name,kind):
        with db.tx() as c:
            r=c.one("SELECT * FROM credentials WHERE name=? AND kind=?",(name,kind))
        if not r: raise ValueError("Required credential not found: "+name)
        return r
    def path(self,name):
        if name=="last_download" and self.last_file: return self.last_file
        return safe_path(self.root,name)
    def log(self,message,level="info"): db.log(self.id,message,level)
    def browser_page(self):
        if self.page: return self.page
        from playwright.sync_api import sync_playwright
        self.pw=sync_playwright().start()
        self.browser=self.pw.chromium.launch(headless=True,executable_path=config.BROWSER_EXECUTABLE)
        self.context=self.browser.new_context(accept_downloads=True,service_workers="block",ignore_https_errors=False)
        def guard(route):
            u=urlsplit(route.request.url)
            if u.scheme in ("data","blob","about"): return route.continue_()
            try:
                check_url(route.request.url,self.allowed)
                route.continue_()
            except Exception: route.abort()
        self.context.route("**/*",guard)
        self.page=self.context.new_page()
        self.page.set_default_timeout(30000)
        return self.page
    def locator(self,selector):
        p=self.browser_page()
        if selector.startswith("label="): return p.get_by_label(selector[6:],exact=True).first
        if selector.startswith("text="): return p.get_by_text(selector[5:],exact=True).first
        return p.locator(selector).first
    def all_locator(self,selector):
        p=self.browser_page()
        if selector.startswith("label="): return p.get_by_label(selector[6:],exact=True)
        if selector.startswith("text="): return p.get_by_text(selector[5:],exact=True)
        return p.locator(selector)
    def challenge(self,kind,message):
        with db.tx(True) as c:
            c.execute("UPDATE runs SET status='waiting_input',challenge=?,response=NULL WHERE id=?",
                      (db.dumps({"kind":kind,"message":message}),self.id))
        self.log("Waiting for authorized human verification.")
        until=min(time.monotonic()+config.OTP_TIMEOUT,self.deadline)
        while time.monotonic()<until:
            self.check()
            with db.tx(True) as c:
                r=c.one("SELECT response FROM runs WHERE id=?",(self.id,))
                if r and r["response"]:
                    value=config.decrypt(r["response"])
                    c.execute("UPDATE runs SET status='running',challenge=NULL,response=NULL WHERE id=?",(self.id,))
                    return value
            time.sleep(0.7)
        raise TimeoutError("Verification challenge expired.")
    def save_download(self,download,folder,filename=None):
        target=unique_path(self.path(folder),filename or download.suggested_filename)
        download.save_as(target)
        if target.stat().st_size>config.MAX_BYTES:
            target.unlink(missing_ok=True); raise ValueError("Download exceeded file size limit.")
        self.last_file=target
        self.log("Saved "+str(target.relative_to(self.root)))
    def get_links(self,s):
        loc=self.all_locator(s["selector"])
        for i in range(min(loc.count(),s.get("max_items",10))):
            self.check()
            h=loc.nth(i).get_attribute("href")
            if not h: continue
            url=urljoin(self.page.url,h)
            # Follow only explicitly approved redirects.
            for _ in range(6):
                check_url(url,self.allowed)
                r=self.context.request.get(url,timeout=30000,max_redirects=0)
                try:
                    if r.status in (301,302,303,307,308):
                        url=urljoin(url,r.headers.get("location","")); continue
                    if not r.ok: raise ValueError(f"Download request failed (HTTP {r.status}).")
                    if int(r.headers.get("content-length",0) or 0)>config.MAX_BYTES: raise ValueError("File exceeds size limit.")
                    data=r.body()
                    if len(data)>config.MAX_BYTES: raise ValueError("File exceeds size limit.")
                    target=unique_path(self.path(s.get("folder","downloads")),Path(urlsplit(url).path).name or "file")
                    target.write_bytes(data); self.last_file=target
                    self.log("Saved "+str(target.relative_to(self.root))); break
                finally: r.dispose()
            else: raise ValueError("Too many redirects.")
    def fetch_email(self,s):
        cred=self.credential(s["credential"],"imap")
        if not host_permitted(cred["host"],{cred["host"]}): raise ValueError("IMAP host is not permitted.")
        out=self.path(s.get("output_folder","email"))
        out.mkdir(parents=True,exist_ok=True)
        def quoted(v):
            if any(ord(ch)<32 or ord(ch)>126 for ch in v): raise ValueError("IMAP filters must be printable ASCII.")
            return '"'+v.replace("\\","\\\\").replace('"','\\"')+'"'
        criteria=["UNSEEN" if s.get("unread_only") else "ALL"]
        for key,imap_key in (("sender","FROM"),("subject","SUBJECT")):
            if s.get(key): criteria.extend([imap_key,quoted(s[key])])
        with imaplib.IMAP4_SSL(cred["host"],cred["port"],ssl_context=ssl.create_default_context(),timeout=30) as box:
            box.login(cred["username"],config.decrypt(cred["secret"]))
            status,_=box.select(quoted(s.get("folder","INBOX")),readonly=True)
            if status!="OK": raise ValueError("Unable to open mailbox.")
            status,ids=box.uid("search",None,*criteria)
            if status!="OK": raise ValueError("Mailbox search failed.")
            for mid in reversed(ids[0].split()[-s.get("max_items",20):]):
                self.check()
                status,info=box.uid("fetch",mid,"(RFC822.SIZE)")
                size_text=b" ".join(x for x in info or [] if isinstance(x,bytes))
                match=re.search(rb"RFC822.SIZE (\d+)",size_text)
                if status!="OK" or not match or int(match.group(1))>config.MAX_BYTES:
                    self.log("Skipped email outside size limit.", "warning"); continue
                status,data=box.uid("fetch",mid,"(BODY.PEEK[])")
                if status!="OK": continue
                raw=next((x[1] for x in data if isinstance(x,tuple)),None)
                if not raw or len(raw)>config.MAX_BYTES: continue
                msg=email.message_from_bytes(raw,policy=default)
                folder=out / ("message-"+mid.decode())
                folder.mkdir(exist_ok=True)
                for part in msg.iter_attachments():
                    fname=part.get_filename()
                    payload=part.get_payload(decode=True)
                    if fname and payload is not None and len(payload)<=config.MAX_BYTES:
                        target=unique_path(folder,fname); target.write_bytes(payload); self.last_file=target
                        self.log("Saved "+str(target.relative_to(self.root)))
                meta={"subject":str(msg.get("Subject","")),"from":str(msg.get("From","")),"date":str(msg.get("Date",""))}
                if s.get("include_body"):
                    body=msg.get_body(preferencelist=("plain","html"))
                    if body: meta["body"]=str(body.get_content())[:100000]
                (folder/"message.json").write_text(db.dumps(meta),encoding="utf-8")
    def step(self,s):
        self.check()
        a=s["action"]
        if a=="goto":
            check_url(s["url"],self.allowed)
            self.browser_page().goto(s["url"],wait_until="domcontentloaded",timeout=s.get("timeout_ms",30000))
        elif a=="click": self.locator(s["selector"]).click(timeout=s.get("timeout_ms",30000))
        elif a=="fill": self.locator(s["selector"]).fill(s["value"])
        elif a=="fill_secret":
            self.browser_page()
            cred=self.credential(s["credential"],"browser")
            host=urlsplit(self.page.url).hostname
            if host!=cred["host"]: raise ValueError("Credential is not approved for the current website.")
            if urlsplit(self.page.url).scheme!="https" and not config.ALLOW_PRIVATE: raise ValueError("Credentials require HTTPS.")
            value=cred["username"] if s["field"]=="username" else config.decrypt(cred["secret"])
            try: self.locator(s["selector"]).fill(value)
            except Exception: raise ValueError("Credential form fill failed; check selector.") from None
        elif a=="wait_for": self.locator(s["selector"]).wait_for(state="visible",timeout=s.get("timeout_ms",30000))
        elif a=="download":
            p=self.browser_page()
            with p.expect_download(timeout=s.get("timeout_ms",60000)) as d: self.locator(s["selector"]).click()
            self.save_download(d.value,s.get("folder","downloads"),s.get("filename"))
        elif a=="download_links": self.get_links(s)
        elif a=="extract":
            l=self.all_locator(s["selector"]); values=[]
            for i in range(min(l.count(),s.get("max_items",100))):
                values.append(l.nth(i).get_attribute(s["attribute"]) if s.get("attribute") else l.nth(i).inner_text())
            self.write_json(s["file"],values)
        elif a=="await_otp":
            value=self.challenge("otp",s.get("message","Enter the one-time code for this workflow."))
            try: self.locator(s["selector"]).fill(value)
            except Exception: raise ValueError("Verification form fill failed; check selector.") from None
        elif a=="await_approval":
            if self.challenge("approval",s.get("message","Approve the sign-in on your trusted device, then resume."))!="approved": raise Cancelled()
        elif a=="email_fetch": self.fetch_email(s)
        elif a=="read_file":
            if s["file"]=="last_download": paths=[self.path("last_download")]
            else: paths=[p.resolve() for p in self.root.glob(s["file"]) if p.is_file()]
            if not paths: raise ValueError("No matching files to read.")
            summaries=[]
            for p in paths[:100]:
                self.check()
                if not p.is_relative_to(self.root): raise ValueError("File escapes run folder.")
                summaries.append(parse_file(p))
            self.write_json(s.get("output","parsed/data.json"),summaries)
        elif a=="move_file":
            paths=[self.path("last_download")] if s["source"]=="last_download" else [p.resolve() for p in self.root.glob(s["source"]) if p.is_file()]
            if not paths: raise ValueError("No matching files to move.")
            dest=self.path(s["destination"])
            for p in paths[:100]:
                self.check()
                if not p.is_relative_to(self.root): raise ValueError("File escapes run folder.")
                target=unique_path(dest,p.name); shutil.move(str(p),str(target)); self.last_file=target
                self.log("Moved "+str(target.relative_to(self.root)))
        elif a=="rag_index":
            from .intelligence import chunks
            docs=[]
            for p in list(self.root.glob(s["file"]))[:100]:
                self.check()
                if p.is_file() and p.resolve().is_relative_to(self.root):
                    docs.append((str(p.relative_to(self.root)),json.dumps(parse_file(p),ensure_ascii=False)))
            if not docs: raise ValueError("No matching documents to index.")
            self.write_json(s["output"],chunks(docs))
        elif a=="rag_answer":
            from .intelligence import retrieve, answer
            p=self.path(s["file"])
            if p.stat().st_size>config.MAX_BYTES: raise ValueError("Index too large.")
            evidence=retrieve(json.loads(p.read_text()),s["query"])
            if evidence:
                if self.challenge("approval","Approve sending retrieved document excerpts to the configured AI provider?")!="approved": raise Cancelled()
            result=answer(s["query"],evidence)
            result["evidence"]=[{"id":c["id"],"source":c["source"],"offset":c["offset"],"score":c["score"]} for c in evidence]
            self.write_json(s["output"],result)
        elif a=="api_get":
            from .connectors import api_get
            if self.challenge("approval",f"Approve API request to configured connection {s['connection']}, endpoint {s['endpoint']}?")!="approved": raise Cancelled()
            self.write_json(s["output"],api_get(s["connection"],s["endpoint"]))
        elif a=="mcp_call":
            from .connectors import call,tool_catalog
            if s["tool"] not in tool_catalog().get(s["server"],[]): raise ValueError("MCP tool not allowed.")
            if self.challenge("approval",f"Approve MCP tool {s['server']}/{s['tool']} with arguments: {s['arguments']}")!="approved": raise Cancelled()
            result=call(s["server"],s["tool"],json.loads(s["arguments"]),root=self.root)
            if "attachment_file" in s:
                import base64
                data=result.get("structuredContent",{})
                encoded=data.get("data") if s["tool"]=="gmail_attachment" else data.get("contentBytes")
                if not isinstance(encoded,str): raise ValueError("Attachment has no supported binary payload.")
                try:
                    blob=base64.b64decode(encoded+"="*(-len(encoded)%4),altchars=b"-_",validate=True)
                except Exception: raise ValueError("Invalid attachment payload.") from None
                if len(blob)>config.MAX_BYTES: raise ValueError("Attachment too large.")
                p=self.path(s["attachment_file"]); p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(blob); self.last_file=p
                data.pop("data",None); data.pop("contentBytes",None)
                result={"structuredContent":data,"saved_file":str(p.relative_to(self.root))}
            self.write_json(s["output"],result)
        elif a=="mkdir": self.path(s["folder"]).mkdir(parents=True,exist_ok=True)
        elif a=="write_file":
            p=self.path(s["file"]); p.parent.mkdir(parents=True,exist_ok=True); p.write_text(s["content"],encoding="utf-8")
    def write_json(self,name,data):
        p=self.path(name); p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
        self.log("Wrote "+str(p.relative_to(self.root)))
    def execute(self):
        try:
            self.log("Execution started.")
            for i,s in enumerate(self.plan["steps"],1):
                self.check()
                with db.tx(True) as c: c.execute("UPDATE runs SET step=? WHERE id=?",(i,self.id))
                self.log(f"Step {i}: {s['action']}")
                start=time.monotonic()
                attempt=0
                try:
                    while True:
                        attempt+=1
                        try: self.step(s); break
                        except OSError:
                            # Only replay deterministic local writes/reads. Never retry external side effects.
                            if s["action"] not in {"mkdir","write_file","read_file","rag_index"} or attempt>=3: raise
                            self.check(); time.sleep(attempt)
                    db.record_step(self.id,i,s["action"],attempt,round((time.monotonic()-start)*1000),"succeeded")
                except Exception:
                    db.record_step(self.id,i,s["action"],attempt,round((time.monotonic()-start)*1000),"failed")
                    raise
            self.check()
            db.finish(self.id,"succeeded"); self.log("Execution completed.")
        except Cancelled:
            db.finish(self.id,"cancelled"); self.log("Run cancelled.","warning")
        except Exception as ex:
            # Browser exceptions may expose page text, URLs, or filled secrets.
            msg=str(ex)[:300] if type(ex) in (ValueError,TimeoutError) else f"{type(ex).__name__}: step failed; review action and connectivity."
            db.finish(self.id,"failed",msg); self.log(msg,"error")
        finally:
            for obj in (self.context,self.browser):
                if obj:
                    try: obj.close()
                    except Exception: pass
            if self.pw:
                try:self.pw.stop()
                except Exception:pass
