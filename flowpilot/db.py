import contextlib, json, sqlite3, time, uuid
from .config import ROOT, DB_URL

PG = DB_URL.startswith(("postgresql://", "postgres://"))

def now(): return time.time()
def uid(): return uuid.uuid4().hex
def dumps(o): return json.dumps(o, ensure_ascii=False)
def loads(v): return json.loads(v) if v else None

class Conn:
    def __init__(self, raw): self.raw=raw
    def execute(self, sql, params=()):
        return self.raw.execute(sql.replace("?", "%s") if PG else sql, params)
    def one(self, sql, params=()):
        r=self.execute(sql,params).fetchone()
        return dict(r) if r else None
    def all(self, sql, params=()):
        return [dict(r) for r in self.execute(sql,params).fetchall()]

@contextlib.contextmanager
def tx(write=False):
    if PG:
        import psycopg
        from psycopg.rows import dict_row
        raw=psycopg.connect(DB_URL, row_factory=dict_row)
    else:
        raw=sqlite3.connect(ROOT / "flowpilot.db", timeout=20)
        raw.row_factory=sqlite3.Row
        raw.execute("PRAGMA busy_timeout=20000")
    try:
        if not PG and write: raw.execute("BEGIN IMMEDIATE")
        yield Conn(raw)
        raw.commit()
    except BaseException:
        raw.rollback()
        raise
    finally: raw.close()

def init():
    with tx(True) as c:
        c.execute("""CREATE TABLE IF NOT EXISTS flows (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, definition TEXT NOT NULL,
            schedule TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 0,
            next_run DOUBLE PRECISION, updated DOUBLE PRECISION NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, flow_id TEXT NOT NULL, flow_name TEXT NOT NULL,
            definition TEXT NOT NULL, status TEXT NOT NULL, trigger TEXT NOT NULL,
            created DOUBLE PRECISION NOT NULL, started DOUBLE PRECISION, finished DOUBLE PRECISION,
            heartbeat DOUBLE PRECISION, step INTEGER DEFAULT 0, total INTEGER NOT NULL,
            cancel_requested INTEGER DEFAULT 0, challenge TEXT, response TEXT,
            error TEXT, worker TEXT, output_dir TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS logs (
            id TEXT PRIMARY KEY, run_id TEXT NOT NULL, ts DOUBLE PRECISION NOT NULL,
            level TEXT NOT NULL, message TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS credentials (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
            host TEXT NOT NULL, username TEXT NOT NULL, secret TEXT NOT NULL,
            port INTEGER NOT NULL DEFAULT 993)""")
        c.execute("""CREATE TABLE IF NOT EXISTS step_metrics (
            run_id TEXT NOT NULL, step INTEGER NOT NULL, action TEXT NOT NULL,
            attempts INTEGER NOT NULL, latency_ms INTEGER NOT NULL, status TEXT NOT NULL,
            PRIMARY KEY(run_id,step))""")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cred_names ON credentials(kind, name)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, created)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_runs_flow ON runs(flow_id, created)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_logs_run ON logs(run_id, ts)")

def log(run_id, message, level="info"):
    with tx(True) as c:
        c.execute("INSERT INTO logs(id,run_id,ts,level,message) VALUES(?,?,?,?,?)",
                  (uid(),run_id,now(),level,str(message)[:1000]))

def queue(c, flow, trigger="manual"):
    definition=loads(flow["definition"])
    rid=uid()
    out=definition.get("output_folder","outputs").strip("/") + "/" + rid
    c.execute("""INSERT INTO runs(id,flow_id,flow_name,definition,status,trigger,created,total,output_dir)
        VALUES(?,?,?,?,?,?,?,?,?)""",(rid,flow["id"],flow["name"],flow["definition"],"queued",trigger,now(),len(definition["steps"]),out))
    return rid

def claim(worker):
    with tx(True) as c:
        lock=" FOR UPDATE SKIP LOCKED" if PG else ""
        r=c.one("SELECT * FROM runs WHERE status='queued' AND cancel_requested=0 ORDER BY created LIMIT 1"+lock)
        if not r: return None
        t=now()
        n=c.execute("UPDATE runs SET status='running', started=?, heartbeat=?, worker=? WHERE id=? AND status='queued'",
                    (t,t,worker,r["id"])).rowcount
        return r if n==1 else None

def finish(run_id, status, error=None):
    with tx(True) as c:
        c.execute("UPDATE runs SET status=?,finished=?,error=?,challenge=NULL,response=NULL WHERE id=? AND status IN ('running','waiting_input')",
                  (status,now(),error,run_id))

def touch(run_id):
    with tx(True) as c:
        c.execute("UPDATE runs SET heartbeat=? WHERE id=? AND status IN ('running','waiting_input')",(now(),run_id))

def reap():
    with tx(True) as c:
        c.execute("""UPDATE runs SET status='failed',finished=?,error='Worker stopped responding; review output before rerunning.',challenge=NULL,response=NULL
            WHERE status IN ('running','waiting_input') AND heartbeat < ?""",(now(),now()-90))

def public_run(r):
    if not r: return None
    return {k:v for k,v in r.items() if k not in ("response","definition")}

def record_step(rid,step,action,attempts,latency,status):
    with tx(True) as c:
        c.execute("INSERT INTO step_metrics(run_id,step,action,attempts,latency_ms,status) VALUES(?,?,?,?,?,?)",
                  (rid,step,action,attempts,latency,status))
