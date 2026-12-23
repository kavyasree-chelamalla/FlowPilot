import argparse, concurrent.futures, socket, time, threading
from . import db
from .engine import Engine

def execute(run):
    stop=threading.Event()
    def heartbeat():
        while not stop.wait(10):
            try: db.touch(run["id"])
            except Exception: pass
    th=threading.Thread(target=heartbeat,daemon=True); th.start()
    try: Engine(run).execute()
    except Exception:
        db.finish(run["id"],"failed","Unable to initialize execution."); db.log(run["id"],"Run initialization failed.","error")
    finally: stop.set(); th.join(timeout=1)
    
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--concurrency",type=int,default=2)
    args=parser.parse_args()
    db.init()
    name=socket.gethostname()+"-"+db.uid()[:8]
    print(f"Worker {name} active; concurrency={args.concurrency}",flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1,args.concurrency)) as pool:
        futures=set()
        while True:
            futures={f for f in futures if not f.done()}
            if len(futures)<max(1,args.concurrency):
                run=db.claim(name)
                if run: futures.add(pool.submit(execute,run)); continue
            time.sleep(.5)
if __name__=="__main__": main()
