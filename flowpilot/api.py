import secrets, os
from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from . import config, db, planner
from .schema import validate, hostname, ACTION_HELP
from .scheduler import next_time
from .engine import safe_path

@asynccontextmanager
async def lifespan(app):
    db.init()
    yield
app=FastAPI(title="FlowPilot",version="0.3.0",lifespan=lifespan,docs_url=None,redoc_url=None)
from .mcp_server import router as mcp_router
app.include_router(mcp_router)
STATIC=Path(__file__).resolve().parent.parent/"static"

@app.middleware("http")
async def authenticate(request:Request,call_next):
    if request.url.path.startswith("/api/"):
        if config.TOKEN:
            token=request.headers.get("Authorization","").removeprefix("Bearer ")
            if config.VIEWER_TOKEN and secrets.compare_digest(token,config.VIEWER_TOKEN) and request.method in ("GET","HEAD") and request.url.path in ("/api/status","/api/metrics","/api/runs"):
                pass
            elif not secrets.compare_digest(token,config.TOKEN):
                return JSONResponse({"detail":"Authentication required."},status_code=401)
        else:
            # Local-only mode. Never expose without configured authentication.
            if request.client and request.client.host not in ("127.0.0.1","::1","testclient"):
                return JSONResponse({"detail":"Set FLOWPILOT_TOKEN for remote access."},status_code=403)
            if request.url.hostname not in ("localhost","127.0.0.1","::1","testserver"):
                return JSONResponse({"detail":"Local mode requires localhost."},status_code=403)
        if request.method not in ("GET","HEAD","OPTIONS"):
            origin=request.headers.get("origin")
            if origin and origin.rstrip("/")!=str(request.base_url).rstrip("/"):
                return JSONResponse({"detail":"Cross-origin requests are blocked."},status_code=403)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["Referrer-Policy"]="no-referrer"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Content-Security-Policy"]="default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    if request.url.path.startswith("/api/"): response.headers["Cache-Control"]="no-store"
    return response

@app.exception_handler(ValueError)
async def invalid(_,exc): return JSONResponse({"detail":str(exc)},status_code=400)

def get_flow(c,fid):
    r=c.one("SELECT * FROM flows WHERE id=?",(fid,))
    if not r: raise HTTPException(404,"Workflow not found.")
    return r

def flow_public(r):
    r=dict(r); r["definition"]=db.loads(r["definition"])
    return r

@app.get("/api/status")
def status():
    with db.tx() as c:
        counts=c.all("SELECT status,COUNT(*) AS count FROM runs GROUP BY status")
        fc=c.one("SELECT COUNT(*) AS count FROM flows")
    return {"ai_configured":planner.configured(),"database":"PostgreSQL" if db.PG else "SQLite",
            "counts":{r["status"]:r["count"] for r in counts},"flow_count":fc["count"],"actions":ACTION_HELP}

@app.get("/api/flows")
def flows():
    with db.tx() as c: return [flow_public(r) for r in c.all("SELECT * FROM flows ORDER BY updated DESC")]

@app.post("/api/flows")
def create_flow(body:dict):
    plan=validate(body.get("definition")); fid=db.uid()
    with db.tx(True) as c:
        c.execute("INSERT INTO flows(id,name,definition,updated) VALUES(?,?,?,?)",(fid,plan["name"],db.dumps(plan),db.now()))
        return flow_public(get_flow(c,fid))

@app.put("/api/flows/{fid}")
def update_flow(fid:str,body:dict):
    plan=validate(body.get("definition"))
    with db.tx(True) as c:
        get_flow(c,fid)
        c.execute("UPDATE flows SET name=?,definition=?,updated=? WHERE id=?",(plan["name"],db.dumps(plan),db.now(),fid))
        return flow_public(get_flow(c,fid))

@app.put("/api/flows/{fid}/schedule")
def schedule(fid:str,body:dict):
    cron=str(body.get("cron","")).strip()
    enabled=body.get("enabled",False)
    if type(enabled) is not bool: raise ValueError("enabled must be boolean.")
    nxt=next_time(cron) if enabled else None
    with db.tx(True) as c:
        get_flow(c,fid)
        c.execute("UPDATE flows SET schedule=?,enabled=?,next_run=?,updated=? WHERE id=?",(cron,int(enabled),nxt,db.now(),fid))
        return flow_public(get_flow(c,fid))

@app.delete("/api/flows/{fid}")
def delete_flow(fid:str):
    with db.tx(True) as c:
        get_flow(c,fid); c.execute("DELETE FROM flows WHERE id=?",(fid,))
    return {"ok":True}

@app.post("/api/flows/{fid}/run")
def run_flow(fid:str):
    with db.tx(True) as c: rid=db.queue(c,get_flow(c,fid))
    return {"id":rid,"status":"queued"}

@app.get("/api/runs")
def runs():
    with db.tx() as c: return [db.public_run(r) for r in c.all("SELECT * FROM runs ORDER BY created DESC LIMIT 200")]

def get_run(c,rid):
    r=c.one("SELECT * FROM runs WHERE id=?",(rid,))
    if not r: raise HTTPException(404,"Run not found.")
    return r

@app.get("/api/runs/{rid}")
def run_details(rid:str):
    with db.tx() as c:
        r=get_run(c,rid)
        logs=c.all("SELECT ts,level,message FROM logs WHERE run_id=? ORDER BY ts,id",(rid,))
    root=safe_path(config.ARTIFACTS,r["output_dir"])
    files=[]
    if root.exists():
        for p in root.rglob("*"):
            if len(files)>=1000: break
            if p.is_file() and p.resolve().is_relative_to(root):
                files.append({"path":str(p.relative_to(root)),"size":p.stat().st_size})
    with db.tx() as c: metrics=c.all("SELECT step,action,attempts,latency_ms,status FROM step_metrics WHERE run_id=? ORDER BY step",(rid,))
    result=db.public_run(r); result["step_metrics"]=metrics; result["challenge"]=db.loads(r["challenge"]); result["logs"]=logs; result["files"]=files
    return result

@app.post("/api/runs/{rid}/cancel")
def cancel(rid:str):
    with db.tx(True) as c:
        get_run(c,rid)
        c.execute("""UPDATE runs SET cancel_requested=1,
            status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,
            finished=CASE WHEN status='queued' THEN ? ELSE finished END
            WHERE id=? AND status IN ('queued','running','waiting_input')""",(db.now(),rid))
    return {"ok":True}

@app.post("/api/runs/{rid}/verify")
def verify(rid:str,body:dict):
    value=str(body.get("value",""))
    with db.tx(True) as c:
        r=get_run(c,rid)
        if r["status"]!="waiting_input" or not r["challenge"]: raise HTTPException(409,"Run is not awaiting verification.")
        kind=db.loads(r["challenge"])["kind"]
        if kind=="otp" and (not value.strip() or len(value)>32): raise ValueError("Enter a valid verification code.")
        if kind=="approval": value="denied" if body.get("value")=="denied" else "approved"
        if c.execute("UPDATE runs SET response=? WHERE id=? AND status='waiting_input' AND response IS NULL",(config.encrypt(value),rid)).rowcount!=1:
            raise HTTPException(409,"Verification already submitted.")
    return {"ok":True}

@app.get("/api/runs/{rid}/files/{file_path:path}")
def artifact(rid:str,file_path:str):
    with db.tx() as c: r=get_run(c,rid)
    root=safe_path(config.ARTIFACTS,r["output_dir"]); p=safe_path(root,file_path)
    if not p.is_file(): raise HTTPException(404,"File not found.")
    return FileResponse(p,filename=p.name,media_type="application/octet-stream")

@app.get("/api/credentials")
def credentials():
    with db.tx() as c: return c.all("SELECT id,name,kind,host,username,port FROM credentials ORDER BY name")

@app.post("/api/credentials")
def add_credential(body:dict):
    name=str(body.get("name","")).strip(); kind=body.get("kind")
    host=hostname(body.get("host","")); user=str(body.get("username","")).strip(); secret=str(body.get("secret",""))
    port=body.get("port",993)
    if not name or len(name)>80 or kind not in ("browser","imap") or not user or not secret or len(secret)>8192:
        raise ValueError("Name, type, host, username and password are required.")
    if type(port) is not int or not 1<=port<=65535: raise ValueError("Invalid port.")
    with db.tx(True) as c:
        if c.one("SELECT id FROM credentials WHERE name=? AND kind=?",(name,kind)): raise HTTPException(409,"Credential name already exists.")
        cid=db.uid()
        c.execute("INSERT INTO credentials(id,name,kind,host,username,secret,port) VALUES(?,?,?,?,?,?,?)",
                  (cid,name,kind,host,user,config.encrypt(secret),port))
    return {"id":cid,"name":name}

@app.delete("/api/credentials/{cid}")
def remove_credential(cid:str):
    with db.tx(True) as c: c.execute("DELETE FROM credentials WHERE id=?",(cid,))
    return {"ok":True}

@app.post("/api/chat")
def chat(body:dict):
    msg=str(body.get("message","")).strip()
    if not msg or len(msg)>12000: raise ValueError("Enter an instruction of up to 12,000 characters.")
    with db.tx() as c: creds=c.all("SELECT name,kind,host FROM credentials")
    current=body.get("current")
    if current: current=validate(current)
    history=body.get("history",[])
    if not isinstance(history,list): history=[]
    return planner.plan(msg,current,creds,history)

@app.get("/api/mcp/catalog")
def mcp_catalog():
    from .connectors import tool_catalog
    from .mcp_tools import tool_descriptions
    return {"servers":tool_catalog(),"builtin":tool_descriptions(config.ARTIFACTS)}

@app.get("/api/metrics")
def metrics():
    with db.tx() as c:
        return c.all("SELECT action,status,COUNT(*) AS count,AVG(latency_ms) AS avg_ms,SUM(attempts) AS attempts FROM step_metrics GROUP BY action,status")

@app.get("/")
def home(): return FileResponse(STATIC/"index.html")
app.mount("/static",StaticFiles(directory=STATIC),name="static")
