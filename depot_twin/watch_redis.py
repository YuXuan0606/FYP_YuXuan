"""Live view of what is stored in Redis while the demo runs.  py watch_redis.py   (Ctrl+C to stop)"""
import json, os, time
import redis

r = redis.Redis(decode_responses=True)
LANES = [f"L{i}" for i in range(1, 9)]


def clock(t):
    t = float(t)
    return f"{int(t // 3600) % 24:02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"


while True:
    pipe = r.pipeline()
    for l in LANES:
        pipe.hgetall(f"lane:{l}")
    pipe.zrange("pool", 0, -1, withscores=True)
    pipe.hgetall("plan")
    pipe.lrange("alerts", -5, -1)
    pipe.dbsize()
    *lanes, pool, plan, alerts, size = pipe.execute()
    out = [f"REDIS live view   ({size} keys)   refreshed {time.strftime('%H:%M:%S')}", ""]
    out.append("lane:<id>   type  status  truck   free_at")
    for l, h in zip(LANES, lanes):
        if h:
            out.append(f"  {l:8} {h['type']:5} {h['status']:7} {h['truck'] or '-':7} {clock(h['free_at'])}")
    out += ["", f"pool   (verified trucks waiting for a lane: {len(pool)})"]
    for truck, t in pool:
        p = json.loads(plan[truck]) if truck in plan else None
        out.append(f"  {truck}  verified {clock(t)}  plan: "
                   + (f"{p['lane']} position {p['pos'] + 1}, start about {clock(p['start'])}" if p else "not in this round"))
    out += ["", "alerts   (last 5 raised)"]
    for a in map(json.loads, alerts):
        out.append(f"  {clock(a['t'])}  gate G{a['gate'] + 1}  {a['truck']}  {a['reason']}  read: {a['read'] or '(nothing)'}")
    os.system("cls" if os.name == "nt" else "clear")
    print("\n".join(out))
    time.sleep(1)
