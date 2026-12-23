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
    def test_full_file_flow(self):
        rid,result=self.execute(self.save(DEMO))
        self.assertEqual(result["status"],"succeeded",result)
        self.assertEqual({x["path"].replace("\\","/") for x in result["files"]},{"archive/report.csv","parsed/data.json"})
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
        self.assertTrue(any(x["path"].replace("\\","/").endswith("report.csv") for x in result["files"]))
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
    def test_browser_actions_with_mock_objects(self):
        r=self.client.post("/api/credentials",json={"name":"Portal","kind":"browser","host":"127.0.0.1","username":"mock-user","secret":"mock-password","port":993})
        self.assertEqual(r.status_code,200,r.text)

        class MockLocator:
            def __init__(self,values=None):
                self.values=values or []
                self.filled=[]
                self.clicked=0
            def fill(self,value):
                self.filled.append(value)
            def click(self,**kwargs):
                self.clicked+=1
            def wait_for(self,**kwargs):
                pass
            def count(self):
                return len(self.values)
            def nth(self,index):
                return MockLocator([self.values[index]])
            def get_attribute(self,name):
                return self.values[0] if name=="href" else None
            def inner_text(self):
                return self.values[0]

        class MockRequest:
            def get(self,*args,**kwargs):
                class Response:
                    status=200
                    ok=True
                    headers={"content-length":"25"}
                    def body(self):
                        return b"account,amount\nSales,10\n"
                    def dispose(self):
                        pass
                return Response()

        class MockContext:
            def __init__(self):
                self.request=MockRequest()
            def close(self):
                pass

        class MockPage:
            url="http://127.0.0.1/"
            def goto(self,*args,**kwargs):
                pass

        page=MockPage()
        context=MockContext()
        link_locator=MockLocator(["/report.csv"])
        extract_locator=MockLocator(["North","South"])
        locators={}

        def mock_browser_page(engine):
            engine.context=context
            engine.page=page
            return page
        def mock_locator(engine,selector):
            locators.setdefault(selector,MockLocator())
            return locators[selector]
        def mock_all_locator(engine,selector):
            if selector=="a.report": return link_locator
            if selector==".region": return extract_locator
            return MockLocator()

        plan={"name":"Mock browser flow","allowed_hosts":["127.0.0.1"],"steps":[
            {"action":"goto","url":"http://127.0.0.1/"},
            {"action":"fill_secret","selector":"#username","credential":"Portal","field":"username"},
            {"action":"fill_secret","selector":"#password","credential":"Portal","field":"password"},
            {"action":"fill","selector":"#note","value":"test data"},
            {"action":"wait_for","selector":"#ready"},
            {"action":"click","selector":"#submit"},
            {"action":"download_links","selector":"a.report","folder":"incoming","max_items":10},
            {"action":"extract","selector":".region","file":"mock/regions.json","max_items":100},
            {"action":"read_file","file":"incoming/*.csv","output":"parsed/report.json"}
        ]}
        with patch.object(Engine,"browser_page",mock_browser_page),patch.object(Engine,"locator",mock_locator),patch.object(Engine,"all_locator",mock_all_locator):
            _,result=self.execute(self.save(plan))

        self.assertEqual(result["status"],"succeeded",result)
        self.assertTrue(any(x["path"].endswith("report.csv") for x in result["files"]))
        extracted=self.client.get("/api/runs/"+result["id"]+"/files/mock/regions.json").json()
        self.assertEqual(extracted,["North","South"])
        self.assertEqual(locators["#username"].filled,["mock-user"])
        self.assertEqual(locators["#password"].filled,["mock-password"])
        self.assertEqual(locators["#note"].filled,["test data"])
        self.assertEqual(locators["#submit"].clicked,1)
    def test_ai_planner_rejects_malformed_provider_response(self):
        class MalformedResponse:
            def raise_for_status(self):
                pass
            def json(self):
                return {"choices":[{"message":{"content":"not json"}}]}
        with patch.dict(os.environ,{"AI_API_KEY":"test","AI_MODEL":"test"}),patch("flowpilot.planner.httpx.post",return_value=MalformedResponse()):
            r=self.client.post("/api/chat",json={"message":"Make a workflow"})
        self.assertEqual(r.status_code,400,r.text)
        self.assertIn("AI request failed",r.json()["detail"])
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
            self.assertTrue(any(x["path"].replace("\\","/")=="downloads/report.csv" for x in d["files"]))
        finally:server.shutdown();server.server_close()

if __name__=="__main__":unittest.main()
