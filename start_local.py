"""Launch the API, scheduler, and local worker together. Press Ctrl+C to stop."""
import argparse, os, subprocess, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def main():
    p=argparse.ArgumentParser();p.add_argument("--port",type=int,default=8000);p.add_argument("--concurrency",type=int,default=2);args=p.parse_args()
    if not 1<=args.port<=65535 or not 1<=args.concurrency<=32: raise SystemExit("Invalid port or concurrency (1–32).")
    env=os.environ.copy()
    if (ROOT/".env").exists():
        for line in (ROOT/".env").read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key,value=line.split("=",1)
                env.setdefault(key.strip(),value.strip())
    env.setdefault("FLOWPILOT_DATA",str(ROOT/"data"))
    subprocess.check_call([sys.executable,"-c","from flowpilot.db import init; init()"],cwd=ROOT,env=env)
    procs=[]
    try:
        for command in (
            ["-m","uvicorn","flowpilot.api:app","--host","127.0.0.1","--port",str(args.port)],
            ["-m","flowpilot.worker","--concurrency",str(args.concurrency)],
            ["-m","flowpilot.scheduler"]):
            procs.append(subprocess.Popen([sys.executable,*command],cwd=ROOT,env=env))
        print(f"FlowPilot is starting at http://127.0.0.1:{args.port}. Press Ctrl+C to stop.",flush=True)
        while all(p.poll() is None for p in procs): time.sleep(.5)
        raise SystemExit("A service exited. Check its output.")
    except KeyboardInterrupt: pass
    finally:
        for proc in procs:
            if proc.poll() is None:proc.terminate()
        for proc in procs:
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill()
if __name__=="__main__":main()
