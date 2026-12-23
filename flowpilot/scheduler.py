"""UTC five-field numeric cron scheduler, with a single durable next-run timestamp."""
from datetime import datetime, timezone, timedelta
import time
from . import db

def field(spec,lo,hi):
    values=set()
    for part in spec.split(","):
        base,sep,step=part.partition("/")
        if sep:
            if not step.isdigit() or not 1<=int(step)<=hi-lo+1: raise ValueError("Invalid cron step.")
            step=int(step)
        else: step=1
        if base=="*": a,b=lo,hi
        elif "-" in base:
            bounds=base.split("-")
            if len(bounds)!=2 or not all(x.isdigit() for x in bounds): raise ValueError("Invalid cron range.")
            a,b=map(int,bounds)
        elif base.isdigit(): a=int(base); b=hi if sep else a
        else: raise ValueError("Cron supports numeric fields only.")
        if not lo<=a<=b<=hi: raise ValueError("Cron field is outside its range.")
        values.update(range(a,b+1,step))
    return values

def next_time(cron,start=None):
    parts=cron.split() if isinstance(cron,str) else []
    if len(parts)!=5: raise ValueError("Use five-field UTC cron: minute hour day month weekday.")
    minute,hour,dom,month,dow=[field(s,*bounds) for s,bounds in zip(parts,[(0,59),(0,23),(1,31),(1,12),(0,7)])]
    if 7 in dow: dow.add(0)
    start=datetime.fromtimestamp(db.now() if start is None else start,timezone.utc)
    first=start.replace(hour=0,minute=0,second=0,microsecond=0)
    for i in range(366*8):
        day=first+timedelta(days=i)
        if day.month not in month: continue
        dmatch=day.day in dom; wmatch=(day.weekday()+1)%7 in dow
        # Standard Vixie cron: restricted DOM and DOW are ORed.
        match=(dmatch and wmatch) if parts[2].startswith("*") or parts[4].startswith("*") else (dmatch or wmatch)
        if not match: continue
        for h in sorted(hour):
            for m in sorted(minute):
                candidate=day.replace(hour=h,minute=m)
                if candidate>start: return candidate.timestamp()
    raise ValueError("No matching schedule within eight years.")

def tick():
    now=db.now()
    with db.tx(True) as c:
        lock=" FOR UPDATE SKIP LOCKED" if db.PG else ""
        for flow in c.all("SELECT * FROM flows WHERE enabled=1 AND next_run<=?"+lock,(now,)):
            busy=c.one("SELECT id FROM runs WHERE flow_id=? AND status IN ('queued','running','waiting_input') LIMIT 1",(flow["id"],))
            if not busy: db.queue(c,flow,"schedule")
            c.execute("UPDATE flows SET next_run=? WHERE id=?",(next_time(flow["schedule"],now),flow["id"]))
    db.reap()

def main():
    db.init()
    print("Scheduler active (UTC cron).",flush=True)
    while True:
        try: tick()
        except Exception as e: print("Scheduler error:",type(e).__name__,flush=True)
        time.sleep(5)
if __name__=="__main__": main()
