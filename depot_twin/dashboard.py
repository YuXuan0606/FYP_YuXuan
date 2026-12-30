"""Operator dashboard.  streamlit run dashboard.py
Reads the depot state from Redis every second; the yard picture is streamed over a WebSocket."""
import base64, io, json, os, pathlib
import pandas as pd
import redis
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image

st.set_page_config(page_title="Depot digital twin", layout="wide")
r = redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
YARD_PORT = os.environ.get("YARD_PORT", "8765")
STATE = {"QUEUE": "Queueing at gate", "SCAN": "At camera (OCR)", "RECHECK": "Manual check",
         "VERIFIED": "Verified", "TO_PARK": "Going to parking", "PARKED": "Parked, waiting for lane",
         "TO_LANE": "Going to lane", "LANE_WAIT": "Waiting at lane", "SERVICE": "Loading", "EXIT": "Leaving",
         "DONE": "Left depot"}


def show_crop(data, max_w=200, max_h=200):
    """Show the code crop at a fixed box size: wide crops up to 200 px wide, vertical crops up to 200 px tall."""
    w, h = Image.open(io.BytesIO(data)).size
    st.image(data, width=max(1, int(w * min(max_w / w, max_h / h))))


def clock(t):
    return f"{int(t // 3600) % 24:02d}:{int(t % 3600 // 60):02d}"


def load():
    try:
        raw = r.get("twin:snapshot")
    except redis.exceptions.ConnectionError:
        st.error("Redis is not running. Start Redis, then run_live.py.")
        return None
    if not raw:
        st.info("No data yet. Start the twin:  python run_live.py --ocr <address from the notebook>")
        return None
    return json.loads(raw)


with st.sidebar:
    st.header("Simulation control")
    try:
        ctl = {k.decode(): float(v) for k, v in r.hgetall("control").items()}
    except redis.exceptions.ConnectionError:
        ctl = {}

    def push():                                         # only write when the operator moves a control
        r.hset("control", mapping={"speed": st.session_state.speed, "paused": int(st.session_state.paused)})

    st.slider("Speed (simulated seconds per real second)", 1, 30, int(ctl.get("speed", 6)), key="speed", on_change=push)
    st.toggle("Pause", bool(ctl.get("paused", 0)), key="paused", on_change=push)
    st.caption("With the real OCR, each read takes about 4 real seconds. At high speed the clock "
               "simply waits for the pipeline, so nothing is skipped.")

st.title("Depot digital twin")


@st.fragment(run_every=1.0)
def top():
    s = load()
    if not s: return
    k = s["kpis"]
    st.caption(f"Policy: **{s['policy']}**  |  OCR: {s['ocr_source']} ({s['ocr_status']})  |  "
               f"{s['booked']} trucks booked today")
    for a in s["alerts"]:                               # Stage 1 failed -> tell the worker which gate
        st.error(f"**Gate G{a['gate'] + 1}: manual check needed** for truck {a['truck']}  ·  {a['reason']}"
                 + (f"  ·  OCR read: {a['read']}" if a["read"] else "") + f"  ·  since {clock(a['t'])}", icon="🚨")
    f = s.get("forecast")
    if f and f["jam"]:
        st.warning(f"**Congestion predicted:** about {f['peak']} trucks waiting at {clock(f['peak_t'])} "
                   f"(what-if run at {clock(f['made_at'])}).", icon="⚠️")
    c = st.columns(8)
    c[0].metric("Clock", s["clock"])
    c[1].metric("Arrived / left", f"{k['arrived']} / {k['completed']}")
    c[2].metric("Mean queueing time", f"{k['mean_wait_min']:.1f} min")
    c[3].metric("Mean turnaround", f"{k['mean_tat_min']:.1f} min")
    c[4].metric("OCR verified", f"{k['ocr_verified']} / {k['ocr_reads']}")
    c[5].metric("Manual checks done", k["rechecks"])
    c[6].metric("Size not read", k["size_not_read"])
    c[7].metric("Scheduling conflicts", k["conflicts"])


top()
yard_html = pathlib.Path(__file__).with_name("yard_view.html").read_text().replace("__PORT__", YARD_PORT)
if hasattr(st, "iframe"):                               # newer Streamlit
    st.iframe(yard_html, height=640)
else:
    components.html(yard_html, height=640)


@st.fragment(run_every=1.0)
def bottom():
    s = load()
    if not s: return
    st.subheader("Gate images")
    for col, g in zip(st.columns(len(s["gates"])), s["gates"]):
        with col:
            last = g["last"]
            st.markdown(f"**{g['id']}**  ·  queue {g['queue']}  ·  now: {g['truck'] or 'empty'}")
            img = r.get(f"capture:{int(g['id'][1:]) - 1}")
            if img and last:
                st.image(base64.b64decode(img), width="stretch")
                crop = r.get(f"crop:{int(g['id'][1:]) - 1}")
                if crop: show_crop(base64.b64decode(crop))
            if last:
                line = f"{last['truck']}: read `{last['read'] or '(nothing)'}` {last['size']}  ·  {last['ms'] / 1000:.1f} s"
                if last["ok"]:
                    st.success(f"Verified, sent to Stage 2  \n{line}")
                else:
                    st.error(f"Not verified: {last['reason']}. Worker to check this gate.  \n{line}")
            else:
                st.caption("No capture yet")

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Trucks and lane assignment")
        rows = [{"Truck": t["id"], "Container": t["code"], "Size": t["size"],
                 "Priority": "CRITICAL" if t["critical"] else ("on time" if t["on_time"] else "off window"),
                 "Gate": t["gate"], "Checked by": t["verified_by"], "Status": STATE.get(t["state"], t["state"]),
                 "Lane": t["lane"], "Arrived": clock(t["arrive"]), "Waited (min)": t["wait_min"]}
                for t in sorted(s["trucks"], key=lambda t: -t["arrive"])]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=420)
    with right:
        st.subheader("Lanes")
        st.dataframe(pd.DataFrame([{"Lane": l["id"], "Takes": "20/40 ft, size unknown" if l["type"] == "ANY" else l["type"] + " ft",
                                    "Loading now": l["truck"], "Coming next": l["next"],
                                    "Free at about": clock(l["free_at"])} for l in s["lanes"]]),
                     hide_index=True, width="stretch")
        f = s.get("forecast")
        if f:
            st.subheader("Prediction: trucks waiting, next 60 min")
            st.line_chart(pd.DataFrame({"trucks waiting": [p["waiting"] for p in f["points"]]},
                                       index=[clock(p["t"]) for p in f["points"]]), height=180)
    st.subheader("Event log")
    st.text("\n".join(f"{clock(e['t'])}  {e['text']}" for e in s["log"]) or "(nothing yet)")


bottom()
