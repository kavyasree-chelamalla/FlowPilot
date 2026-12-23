import os, tempfile, unittest, threading, time, json, sqlite3
from pathlib import Path
from datetime import datetime, timezone
from email.message import EmailMessage
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEST_DATA=tempfile.TemporaryDirectory()
os.environ["FLOWPILOT_DATA"]=TEST_DATA.name
os.environ.pop("DATABASE_URL",None)
os.environ.pop("FLOWPILOT_TOKEN",None)
os.environ["FLOWPILOT_ALLOW_PRIVATE"]="true"
import shutil
# Only use a real browser binary. Some minimal CI images contain a broken wrapper.
if shutil.which("chromium") and Path("/usr/lib/chromium/chromium").exists():
    os.environ["BROWSER_EXECUTABLE"]=shutil.which("chromium")
def browser_available():
    if os.getenv("BROWSER_EXECUTABLE"): return True
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p: return Path(p.chromium.executable_path).is_file()
    except Exception: return False
from fastapi.testclient import TestClient
from flowpilot import db, config
from flowpilot.api import app
from flowpilot.engine import Engine
from flowpilot.schema import validate
from flowpilot.scheduler import next_time, tick

DEMO={"name":"Local CSV","allowed_hosts":[],"output_folder":"reports","steps":[
    {"action":"write_file","file":"incoming/report.csv","content":"account,amount\nSales,1500\n"},
    {"action":"read_file","file":"incoming/*.csv","output":"parsed/data.json"},
    {"action":"move_file","source":"incoming/*.csv","destination":"archive"}]}

class FlowPilotTests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app)
        self.client.__enter__()
        with db.tx(True) as c:
            for table in ("logs","runs","flows","credentials"): c.execute("DELETE FROM "+table)
    def tearDown(self): self.client.__exit__(None,None,None)
    def save(self,plan):
        r=self.client.post("/api/flows",json={"definition":plan})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()["id"]
    def enqueue(self,fid):
        r=self.client.post(f"/api/flows/{fid}/run")
        self.assertEqual(r.status_code,200,r.text)
        return r.json()["id"]
    def detail(self,rid): return self.client.get("/api/runs/"+rid).json()
    def execute(self,fid):
        rid=self.enqueue(fid)
        run=db.claim("test-worker")
        self.assertEqual(run["id"],rid)
        Engine(run).execute()
        return rid,self.detail(rid)
    def test_rag_retrieval_and_eval(self):
        from flowpilot.intelligence import chunks,retrieve,evaluate,answer
        idx=chunks([("revenues.txt","December revenue was 1500 dollars."),("other.txt","Weather is cloudy.")])
        matches=retrieve(idx,"December revenue")
        self.assertEqual(matches[0]["source"],"revenues.txt")
        self.assertFalse(evaluate({"answer":"x","citations":["D999"],"abstained":False},matches)["passed"])
        self.assertTrue(answer("unknown",[])["abstained"])

    def test_rag_workflow_approval_and_metrics(self):
        plan={"name":"RAG","steps":[{"action":"write_file","file":"docs/a.txt","content":"December revenue 1500 dollars"},
            {"action":"rag_index","file":"docs/*.txt","output":"index.json"},
            {"action":"rag_answer","file":"index.json","query":"December revenue","output":"answer.json"}]}
        rid=self.enqueue(self.save(plan)); run=db.claim("test")
        with patch("flowpilot.intelligence.answer",return_value={"answer":"1500 dollars","citations":["D1"],"abstained":False,"usage":{}}) as provider:
            thread=threading.Thread(target=lambda:Engine(run).execute()); thread.start()
            for _ in range(100):
                if self.detail(rid)["status"]=="waiting_input": break
                time.sleep(.03)
            self.assertEqual(self.detail(rid)["status"],"waiting_input")
            provider.assert_not_called()
            self.assertEqual(self.client.post(f"/api/runs/{rid}/verify",json={"value":"approved"}).status_code,200)
            thread.join(5); self.assertFalse(thread.is_alive())
            provider.assert_called_once()
        result=self.detail(rid)
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual(len(result["step_metrics"]),3)

    def test_mcp_reject_unconfigured(self):
        from flowpilot.connectors import call
        with patch.dict(os.environ,{"FLOWPILOT_MCP_SERVERS":"{}"}):
            with self.assertRaises(ValueError): call("unknown","write",{})
        self.assertRaises(ValueError,validate,{"name":"bad","steps":[{"action":"mcp_call","server":"x","tool":"y","arguments":"[]","output":"result.json"}]})

    def test_denied_approval_never_calls_provider(self):
        plan={"name":"Stop","steps":[{"action":"await_approval"},{"action":"write_file","file":"result.txt","content":"not permitted"}]}
        rid=self.enqueue(self.save(plan)); run=db.claim("test")
        thread=threading.Thread(target=lambda:Engine(run).execute()); thread.start()
        for _ in range(100):
            if self.detail(rid)["status"]=="waiting_input": break
            time.sleep(.03)
        self.assertEqual(self.client.post(f"/api/runs/{rid}/verify",json={"value":"denied"}).status_code,200)
        thread.join(5)
        self.assertEqual(self.detail(rid)["status"],"cancelled")
        self.assertEqual(self.detail(rid)["files"],[])

    def test_viewer_cannot_mutate_or_read_artifacts(self):
        with patch.object(config,"TOKEN","admin"),patch.object(config,"VIEWER_TOKEN","viewer"):
            h={"Authorization":"Bearer viewer"}
            self.assertEqual(self.client.get("/api/status",headers=h).status_code,200)
            self.assertEqual(self.client.post("/api/flows",headers=h,json={"definition":DEMO}).status_code,401)
            self.assertEqual(self.client.get("/api/credentials",headers=h).status_code,401)

    def test_builtin_mcp_file_scopes(self):
        from flowpilot.mcp_tools import invoke
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/"report.txt").write_text("Revenue 1500")
            result=invoke("file_read",{"path":"report.txt"},root)
            self.assertIn("Revenue 1500",result["structuredContent"]["text_preview"])
            with self.assertRaises(ValueError): invoke("file_read",{"path":"../secret"},root)
            with self.assertRaises(ValueError): invoke("file_read",{"path":"report.txt","unexpected":1},root)

    def test_gmail_and_outlook_tools(self):
        from flowpilot.mcp_tools import invoke
        with patch.dict(os.environ,{"FLOWPILOT_GMAIL_TOKEN":"fake","FLOWPILOT_OUTLOOK_TOKEN":"fake"}):
            with patch("flowpilot.mcp_tools.get_json",return_value={"messages":[{"id":"m1"}]}) as request:
                result=invoke("gmail_search",{"query":"subject:report","limit":3},None)
                self.assertEqual(result["structuredContent"]["messages"][0]["id"],"m1")
                self.assertEqual(request.call_args.args[2]["maxResults"],3)
                invoke("outlook_list",{"unread_only":True},None)
                self.assertEqual(request.call_args.args[2]["$filter"],"isRead eq false")

    def test_mcp_http_auth_and_discovery(self):
        from flowpilot.mcp_server import VERSION
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{"FLOWPILOT_MCP_INBOUND_TOKEN":"mcp-key","FLOWPILOT_MCP_FILE_ROOT":folder}):
            path=Path(folder)/"a.txt"; path.write_text("hello")
            body={"jsonrpc":"2.0","id":1,"method":"server/discover"}
            self.assertEqual(self.client.post("/mcp",json=body).status_code,401)
            h={"Authorization":"Bearer mcp-key"}
            self.assertEqual(self.client.post("/mcp",json=body,headers=h).json()["result"]["supportedVersions"],[VERSION])
            body.update(method="tools/call",params={"_meta":{"io.modelcontextprotocol/protocolVersion":VERSION},"name":"file_read","arguments":{"path":"a.txt"}})
            result=self.client.post("/mcp",json=body,headers=h).json()
            self.assertEqual(result["result"]["structuredContent"]["text_preview"],"hello")
            body["params"]["arguments"]["path"]="../a.txt"
            self.assertTrue(self.client.post("/mcp",json=body,headers=h).json()["result"]["isError"])

    def test_sql_named_lookup(self):
        from flowpilot.mcp_tools import invoke
        with tempfile.TemporaryDirectory() as tmp:
            dbpath=Path(tmp)/"reports.db"
            with sqlite3.connect(dbpath) as conn:
                conn.execute("CREATE TABLE reports(amount INTEGER)")
                conn.execute("INSERT INTO reports VALUES(1500)")
            cfg={"total":{"database":str(dbpath),"sql":"SELECT amount FROM reports WHERE amount > ?"},"bad":{"database":str(dbpath),"sql":"DELETE FROM reports"}}
            with patch.dict(os.environ,{"FLOWPILOT_MCP_SQL_LOOKUPS":json.dumps(cfg)}):
                result=invoke("sql_lookup",{"name":"total","parameters":[100]},None)
                self.assertEqual(result["structuredContent"]["rows"],[[1500]])
                with self.assertRaises(sqlite3.DatabaseError): invoke("sql_lookup",{"name":"bad"},None)

    def test_mcp_attachment_approval_and_export(self):
        plan={"name":"Attachment","steps":[{"action":"mcp_call","server":"builtin","tool":"gmail_attachment","arguments":'{"message_id":"m1","attachment_id":"a1"}',"output":"result.json","attachment_file":"report.txt"}]}
        with patch.dict(os.environ,{"FLOWPILOT_GMAIL_TOKEN":"fake"}):
            rid=self.enqueue(self.save(plan)); run=db.claim("test")
            with patch("flowpilot.mcp_tools.get_json",return_value={"data":"aGVsbG8","size":5}) as provider:
                thread=threading.Thread(target=lambda:Engine(run).execute()); thread.start()
                for _ in range(100):
                    if self.detail(rid)["status"]=="waiting_input": break
                    time.sleep(.03)
                provider.assert_not_called()
                self.client.post(f"/api/runs/{rid}/verify",json={"value":"approved"})
                thread.join(5)
                provider.assert_called_once()
            self.assertEqual(self.detail(rid)["status"],"succeeded")
            self.assertEqual(self.client.get(f"/api/runs/{rid}/files/report.txt").content,b"hello")

    def test_drive_calendar_tools(self):
        from flowpilot.mcp_tools import invoke
        with patch.dict(os.environ,{"FLOWPILOT_DRIVE_TOKEN":"fake","FLOWPILOT_CALENDAR_TOKEN":"fake"}),patch("flowpilot.mcp_tools.get_json",return_value={"items":[]}) as request:
            invoke("drive_list",{"name_contains":"report","limit":5},None)
            self.assertEqual(request.call_args.args[2]["q"],"trashed=false and name contains 'report'")
            invoke("calendar_list",{"time_min":"2026-12-23T00:00:00Z","time_max":"2026-12-24T00:00:00Z"},None)
            self.assertEqual(request.call_args.args[2]["orderBy"],"startTime")
            with self.assertRaises(ValueError): invoke("calendar_list",{"time_min":"2026-12-24T00:00:00Z","time_max":"2026-12-23T00:00:00Z"},None)

    def test_mcp_imap_allowlist_and_search(self):
        from flowpilot.mcp_tools import invoke
        self.client.post("/api/credentials",json={"name":"reports","kind":"imap","host":"localhost","username":"mail@example.com","secret":"fake","port":993})
        class Mailbox:
            def __init__(self,*a,**kw): pass
            def __enter__(self): return self
            def __exit__(self,*a): pass
            def login(self,*a): return "OK",[]
            def select(self,*a,**kw):
                assert kw["readonly"]
                return "OK",[]
            def uid(self,command,*a):
                if command=="search": return "OK",[b"1"]
                return "OK",[(b"header",b"Subject: report\r\nFrom: test@example.com\r\n\r\n")]
        with patch.dict(os.environ,{"FLOWPILOT_MCP_IMAP_CONNECTIONS":'["reports"]'}),patch("imaplib.IMAP4_SSL",Mailbox):
            result=invoke("imap_search",{"credential":"reports"},None)
            self.assertEqual(result["structuredContent"]["messages"][0]["subject"],"report")
            with self.assertRaises(ValueError): invoke("imap_search",{"credential":"unapproved"},None)

    def test_full_file_flow(self):
        rid,result=self.execute(self.save(DEMO))
        self.assertEqual(result["status"],"succeeded",result)
        self.assertEqual({x["path"] for x in result["files"]},{"archive/report.csv","parsed/data.json"})
        j=self.client.get(f"/api/runs/{rid}/files/parsed/data.json").json()
        self.assertEqual(j[0]["rows"][1],["Sales","1500"])
    def test_independent_claims_and_cancel(self):
        fid=self.save(DEMO); a=self.enqueue(fid); b=self.enqueue(fid)
        claimed=[]
        ts=[threading.Thread(target=lambda:claimed.append(db.claim("worker"))) for _ in range(2)]
        for t in ts:t.start()
        for t in ts:t.join()
        self.assertEqual({x["id"] for x in claimed},{a,b})
        c=self.enqueue(fid); self.client.post(f"/api/runs/{c}/cancel")
        self.assertEqual(self.detail(c)["status"],"cancelled")
        self.assertIsNone(db.claim("worker"))
    def test_scope_and_invalid_paths(self):
        self.assertRaises(ValueError,validate,{"name":"x","steps":[{"action":"write_file","file":"../secret","content":"x"}]})
        self.assertRaises(ValueError,validate,{"name":"x","allowed_hosts":["a.example"],"steps":[{"action":"goto","url":"https://b.example"}]})
    def test_cron(self):
        t=datetime(2026,12,22,13,0,tzinfo=timezone.utc).timestamp()
        self.assertEqual(next_time("0 13 * * *",t),t+86400)
        self.assertEqual(next_time("*/15 * * * *",t),t+900)
        fid=self.save(DEMO)
        r=self.client.put(f"/api/flows/{fid}/schedule",json={"cron":"* * * * *","enabled":True})
        self.assertEqual(r.status_code,200,r.text)
        with db.tx(True) as c:c.execute("UPDATE flows SET next_run=? WHERE id=?",(db.now()-5,fid))
        tick(); tick()
        runs=self.client.get("/api/runs").json()
        self.assertEqual(len(runs),1); self.assertEqual(runs[0]["trigger"],"schedule")
    def test_credentials_and_email(self):
        r=self.client.post("/api/credentials",json={"name":"mail","kind":"imap","host":"localhost","username":"me@example.com","secret":"fake-secret","port":993})
        self.assertEqual(r.status_code,200,r.text)
        self.assertNotIn("fake-secret",self.client.get("/api/credentials").text)
        with db.tx() as c:
            raw=c.one("SELECT secret FROM credentials")
        self.assertNotEqual(raw["secret"],"fake-secret"); self.assertEqual(config.decrypt(raw["secret"]),"fake-secret")
        msg=EmailMessage();msg["Subject"]="Report";msg["From"]="sender@example.com";msg.set_content("Test report");msg.add_attachment(b"x,y\n1,2\n",maintype="text",subtype="csv",filename="report.csv")
        content=msg.as_bytes()
        class Mailbox:
            def __init__(self,*a,**kw): pass
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def login(self,*a):return "OK",[]
            def select(self,*a,**kw):return "OK",[]
            def uid(self,op,*a):
                if op=="search":return "OK",[b"7"]
                if a[-1]=="(RFC822.SIZE)":return "OK",[f"7 (RFC822.SIZE {len(content)})".encode()]
                return "OK",[(b"7",content)]
        with patch("flowpilot.engine.imaplib.IMAP4_SSL",Mailbox):
            _,result=self.execute(self.save({"name":"mail","allowed_hosts":[],"steps":[{"action":"email_fetch","credential":"mail","include_body":True},{"action":"read_file","file":"email/**/*.csv"}]}))
        self.assertEqual(result["status"],"succeeded",result)
        self.assertTrue(any(x["path"].endswith("report.csv") for x in result["files"]))
    def test_human_verification_pause(self):
        plan={"name":"Verify","steps":[{"action":"await_approval","message":"Approve on trusted device."},{"action":"write_file","file":"approved.txt","content":"Approved"}]}
        rid=self.enqueue(self.save(plan)); run=db.claim("verification-test")
        runner=threading.Thread(target=lambda:Engine(run).execute(),daemon=True);runner.start()
        for _ in range(100):
            d=self.detail(rid)
            if d["status"]=="waiting_input":break
            time.sleep(.05)
        self.assertEqual(d["status"],"waiting_input")
        self.assertEqual(d["challenge"]["kind"],"approval")
        self.assertEqual(self.client.post(f"/api/runs/{rid}/verify",json={}).status_code,200)
        runner.join(5)
        self.assertEqual(self.detail(rid)["status"],"succeeded")
        self.assertIsNone(self.detail(rid)["challenge"])
    def test_auth(self):
        with patch("flowpilot.config.TOKEN","protected-token"):
            self.assertEqual(self.client.get("/api/flows").status_code,401)
            self.assertEqual(self.client.get("/api/flows",headers={"Authorization":"Bearer protected-token"}).status_code,200)
    def test_ai_planner_mock(self):
        class Response:
            def raise_for_status(self): pass
            def json(self):return {"choices":[{"message":{"content":json.dumps({"reply":"Draft ready","definition":DEMO})}}]}
        with patch.dict(os.environ,{"AI_API_KEY":"test","AI_MODEL":"test"}),patch("flowpilot.planner.httpx.post",return_value=Response()):
            r=self.client.post("/api/chat",json={"message":"Organize a CSV"})
            self.assertEqual(r.status_code,200,r.text); self.assertEqual(r.json()["definition"]["name"],"Local CSV")
    @unittest.skipUnless(browser_available(),"Chromium binary unavailable in test environment")
    def test_browser_download_and_human_otp(self):
        class Site(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path=="/report.csv":
                    data=b"account,amount\nSales,10\n";self.send_response(200);self.send_header("Content-Type","text/csv");self.send_header("Content-Disposition",'attachment; filename="report.csv"')
                else:
                    data=b'<html><label>Code<input name="otp"></label><a href="/report.csv" download>Download report</a></html>';self.send_response(200);self.send_header("Content-Type","text/html")
                self.end_headers();self.wfile.write(data)
            def log_message(self,*a):pass
        server=ThreadingHTTPServer(("127.0.0.1",0),Site); thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            plan={"name":"browser","allowed_hosts":["127.0.0.1"],"steps":[{"action":"goto","url":f"http://127.0.0.1:{server.server_port}/"},{"action":"await_otp","selector":"label=Code"},{"action":"download","selector":"text=Download report"},{"action":"read_file","file":"last_download"}]}
            rid=self.enqueue(self.save(plan)); run=db.claim("browser-test"); runner=threading.Thread(target=lambda:Engine(run).execute(),daemon=True);runner.start()
            for _ in range(100):
                d=self.detail(rid)
                if d["status"] in ("waiting_input","failed"):break
                time.sleep(.1)
            self.assertEqual(d["status"],"waiting_input",d)
            resp=self.client.post(f"/api/runs/{rid}/verify",json={"value":"123456"});self.assertEqual(resp.status_code,200,resp.text)
            runner.join(25)
            d=self.detail(rid)
            self.assertEqual(d["status"],"succeeded",d)
            self.assertNotIn("123456",json.dumps(d))
            self.assertTrue(any(x["path"]=="downloads/report.csv" for x in d["files"]))
        finally:server.shutdown();server.server_close()

if __name__=="__main__":unittest.main()
