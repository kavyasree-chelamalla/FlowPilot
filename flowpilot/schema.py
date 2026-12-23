import re
from urllib.parse import urlsplit

ACTIONS = {
 "goto": ("url",), "click": ("selector",), "fill": ("selector","value"),
 "fill_secret": ("selector","credential","field"), "wait_for": ("selector",),
 "download": ("selector",), "download_links": ("selector",),
 "extract": ("selector","file"), "await_otp": ("selector",),
 "await_approval": (), "email_fetch": ("credential",), "read_file": ("file",),
 "move_file": ("source","destination"), "write_file": ("file","content"),
 "mkdir": ("folder",),
 "rag_index": ("file","output"), "rag_answer": ("file","query","output"), "mcp_call": ("server","tool","arguments","output"), "api_get":("connection","endpoint","output")
}
ACTION_HELP = {
 "goto":"Navigate to an HTTP(S) URL.",
 "click":"Click a locator. Use CSS, text=Sign in, or label=Email.",
 "fill":"Fill a non-secret value.",
 "fill_secret":"Fill username or password from a stored browser credential bound to the current host.",
 "wait_for":"Wait until a locator is visible.",
 "download":"Click a download link/button and save the downloaded file.",
 "download_links":"Download matching href links through the authenticated browser context; max_items optional.",
 "extract":"Extract matched element text or attributes to a JSON file; attribute optional.",
 "await_otp":"Pause for a human-entered OTP, then fill selector without logging code.",
 "await_approval":"Pause until a person approves an external MFA prompt; no selector required.",
 "email_fetch":"Search an IMAP mailbox and save attachments and optional message text. Optional folder, sender, subject, unread_only, max_items, include_body.",
 "read_file":"Read TXT/CSV/JSON/PDF/XLSX file or glob into a JSON summary (optional output).",
 "move_file":"Move a file/glob into a folder relative to run output.",
 "write_file":"Write literal text into a file.",
 "mkdir":"Create a folder relative to run output.",
 "rag_index":"Build a local hybrid retrieval index from matching run files.",
 "rag_answer":"Retrieve evidence and answer with citations; requires human approval before sending evidence to AI.",
 "api_get":"Get JSON from a configured API endpoint with human approval.",
 "mcp_call":"Call an administrator-allowlisted MCP tool after human approval. arguments is a JSON object encoded as a string."
}
OPTIONALS = {
 "goto":("timeout_ms",), "click":("timeout_ms",), "fill":(), "fill_secret":(),
 "wait_for":("timeout_ms",), "download":("folder","filename","timeout_ms"),
 "download_links":("folder","max_items"),"extract":("attribute","max_items"),
 "await_otp":("message",),"await_approval":("message",),
 "email_fetch":("folder","sender","subject","unread_only","max_items","include_body","output_folder"),
 "read_file":("output",),"move_file":(),"write_file":(),"mkdir":(),
 "rag_index":(), "rag_answer":(), "mcp_call":("attachment_file",), "api_get":()
}

def relative(path, glob=False):
    if not isinstance(path,str) or not path or len(path)>300 or path.startswith(("/", "\\")) or "\\" in path:
        raise ValueError("Use a relative path inside the run folder.")
    pieces=path.split("/")
    if any(p in ("",".","..") or ":" in p or "\x00" in p for p in pieces):
        raise ValueError("Invalid relative path.")
    if not glob and any(c in path for c in "*?[]"):
        raise ValueError("Wildcards are only supported for source file patterns.")
    return path

def hostname(value):
    if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}",value) or value.startswith(".") or value.endswith("."):
        raise ValueError("Host must be an exact hostname, without scheme, wildcard or path.")
    return value.lower()

def validate(definition):
    if not isinstance(definition,dict): raise ValueError("Workflow must be a JSON object.")
    name=str(definition.get("name","")).strip()
    if not name or len(name)>100: raise ValueError("Workflow name must be 1–100 characters.")
    hosts=definition.get("allowed_hosts",[])
    if not isinstance(hosts,list) or len(hosts)>30: raise ValueError("allowed_hosts must be a list of up to 30 exact hosts.")
    hosts=list(dict.fromkeys(hostname(h) for h in hosts))
    output=relative(definition.get("output_folder","outputs"))
    steps=definition.get("steps")
    if not isinstance(steps,list) or not 1<=len(steps)<=100: raise ValueError("Workflow requires 1–100 steps.")
    result=[]
    for i,s in enumerate(steps,1):
        if not isinstance(s,dict): raise ValueError(f"Step {i} must be an object.")
        a=s.get("action")
        if a not in ACTIONS: raise ValueError(f"Step {i}: unsupported action {a!r}.")
        if set(s)-({"action","label"} | set(ACTIONS[a]) | set(OPTIONALS[a])):
            raise ValueError(f"Step {i}: unsupported action parameters.")
        for k in ACTIONS[a]:
            if k not in s or not isinstance(s[k],str) or len(s[k])>100000 or (k!="value" and k!="content" and not s[k].strip()):
                raise ValueError(f"Step {i}: {k} is required.")
        for k in ("file","folder","filename","source","destination","output","output_folder","attachment_file"):
            if k in s and not (a=="email_fetch" and k=="folder"):
                relative(s[k],glob=(a in ("read_file","rag_index") and k=="file") or k=="source")
        for k in ("max_items","timeout_ms"):
            if k in s and (type(s[k]) is not int or not 1<=s[k]<=(100 if k=="max_items" else 120000)):
                raise ValueError(f"Step {i}: invalid {k}.")
        for k in ("unread_only","include_body"):
            if k in s and type(s[k]) is not bool: raise ValueError(f"Step {i}: {k} must be boolean.")
        for k,v in s.items():
            if k not in ("max_items","timeout_ms","include_body","unread_only") and not isinstance(v,str):
                raise ValueError(f"Step {i}: {k} must be a string.")
        if a=="goto":
            u=urlsplit(s["url"])
            if u.scheme not in ("http","https") or u.hostname not in hosts or u.username or u.password:
                raise ValueError(f"Step {i}: URL must use HTTP(S) and a listed allowed host.")
        if a=="fill_secret" and s["field"] not in ("username","password"):
            raise ValueError(f"Step {i}: field must be username or password.")
        if a=="mcp_call":
            if "attachment_file" in s and (s["server"]!="builtin" or s["tool"] not in ("gmail_attachment","outlook_attachment")): raise ValueError("Attachment export requires a built-in attachment tool.")
            if len(s["arguments"])>4000: raise ValueError("MCP arguments exceed review limit.")
            import json
            try: args=json.loads(s["arguments"])
            except ValueError: raise ValueError("MCP arguments must be valid JSON.") from None
            if not isinstance(args,dict): raise ValueError("MCP arguments must be a JSON object.")
        result.append(s)
    return {"name":name,"description":str(definition.get("description",""))[:2000],
            "allowed_hosts":hosts,"output_folder":output,"steps":result}
