"""The live digital twin. Runs the SimPy depot in real time, talks to the OCR pipeline over a
WebSocket, keeps the depot state in Redis and streams the yard picture to the dashboard.

  python run_live.py --ocr wss://xxxx.trycloudflare.com          # real pipeline in Colab
  python run_live.py --ocr ws://localhost:8766                   # mock server (testing only)
  python run_live.py --ocr wss://... --policy baseline           # manual check + FIFO, for comparison
"""
import argparse, asyncio, json, threading, time
import redis, websockets
import config as C
from data import make_bookings
from ocr_client import LiveOCR
from twin import Twin

POLICIES = {"smart": ("ocr", "milp"), "ocr_only": ("ocr", "fifo"), "baseline": ("manual", "fifo"),
            "blind": ("manual", "blind")}
ap = argparse.ArgumentParser()
ap.add_argument("--ocr", required=True, help="WebSocket address printed by the last notebook cell")
ap.add_argument("--policy", choices=list(POLICIES), default="smart")
ap.add_argument("--speed", type=float, default=6, help="simulated seconds per real second")
ap.add_argument("--start", default="07:58", help="clock time the demo starts at, e.g. 08:55 to jump to the peak")
ap.add_argument("--demand", type=float, default=1.0)
ap.add_argument("--seed", type=int, default=None, help="fix the random day (default: a new day every run)")
ap.add_argument("--redis", default="redis://localhost:6379/0")
ap.add_argument("--port", type=int, default=8765, help="WebSocket port the dashboard yard view listens to")
a = ap.parse_args()

r = redis.Redis.from_url(a.redis)
try:
    r.ping()
except redis.exceptions.ConnectionError:
    raise SystemExit(f"Redis is not running at {a.redis}. Start it first (see README).")

ocr = LiveOCR(a.ocr)
print("Connecting to the OCR server ...")
images = ocr.images()
print(f"OCR server ready, {len(images)} test images")
seed = a.seed if a.seed is not None else int(time.time())
h, m = map(int, a.start.split(":"))
start = h * 3600 + m * 60
bookings = [b for b in make_bookings(images, seed=seed, demand=a.demand) if b["arrival"] >= start]
verify, sched = POLICIES[a.policy]
twin = Twin(bookings, ocr, r, verify=verify, sched=sched, live=True, start=start, forecast=True)
r.hset("control", mapping={"speed": a.speed, "paused": 0})
print(f"{len(bookings)} trucks booked, policy = {a.policy}. Open the dashboard: streamlit run dashboard.py")

latest = {"json": "{}"}


async def feed(ws):                                    # every dashboard yard view gets the picture 5x per second
    try:
        while True:
            await ws.send(latest["json"])
            await asyncio.sleep(0.2)
    except websockets.ConnectionClosed:
        pass


async def serve():
    async with websockets.serve(feed, "localhost", a.port):
        await asyncio.Future()

threading.Thread(target=lambda: asyncio.run(serve()), daemon=True).start()

last = time.time()
while True:
    time.sleep(0.1)
    now_real = time.time()
    dt, last = now_real - last, now_real
    ctl = {k.decode(): float(v) for k, v in r.hgetall("control").items()}
    if verify == "ocr":
        for b in twin.bookings[twin.next_arrival:twin.next_arrival + 3]:
            ocr.prefetch(b["image"])                   # the "camera" sees the next trucks coming
        for tid, (name, ev) in list(twin.ocr_wait.items()):
            if ocr.ready(name):
                ev.succeed()
                del twin.ocr_wait[tid]
    holding = bool(twin.ocr_wait)                      # a truck is at the camera and the pipeline has not answered yet
    if holding:
        twin.env.run(until=twin.env.now + 1e-3)        # the simulated clock waits for the real OCR
    elif not ctl.get("paused"):
        twin.env.run(until=twin.env.now + dt * ctl.get("speed", a.speed))
    snap = twin.snapshot()
    snap.update(policy=a.policy, speed=ctl.get("speed", a.speed), paused=bool(ctl.get("paused")),
                holding=holding, ocr_status=ocr.status, ocr_source=ocr.label,
                booked=len(bookings), stamp=now_real)
    latest["json"] = json.dumps(snap)
    r.set("twin:snapshot", latest["json"])
