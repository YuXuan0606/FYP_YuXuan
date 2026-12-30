"""Objective 3: the digital twin, a SimPy discrete-event model of the depot.

Flow of one truck
  arrive -> gate queue -> gate camera
     Stage 1  OCR + ISO 6346 check digit + booking lookup
              verified      -> Stage 2
              not verified  -> alert, a worker rechecks at that gate, then Stage 2
     Stage 2  lane assignment (scheduler.py) -> parking -> lane -> service -> exit

verify = "manual" (clerk at every gate) | "ocr"
sched  = "fifo"  first come first served; the clerk sends the truck to the fitting lane with the shortest queue
         "blind" first come first served; next fitting lane in turn, busy or not (worst case)
         "milp"  OR-Tools optimiser | "greedy" earliest-free lane (used inside the what-if)
Baseline = manual + fifo.  Smart system = ocr + milp.
"""
import collections, json
import simpy
import fakeredis
import config as C
import scheduler
from data import size_class

# ── picture layout (used by the dashboard yard view, canvas is 1000 x 590) ───
GATE_X, GATE_Y = 235, [130, 240, 350]
PARK_X, PARK_Y = 300, 430
LANE_Y = [44 + i * 50 for i in range(len(C.LANES))]
LANE_WAIT_X, LANE_X = 690, 810
EXIT = (960, 520)


class Truck:
    def __init__(self, b):
        self.b, self.id = b, b["id"]
        self.state, self.gate, self.lane, self.code = "QUEUE", None, None, ""
        self.size, self.size_class = "", "ANY"          # set at the gate, from what was read there
        self.t_arrive = self.t_gate = self.t_verified = self.t_gate_exit = None
        self.t_lane_start = self.t_lane_end = self.t_exit = None
        self.recheck_wait = 0.0
        self.verified_by, self.reason = "", ""
        self.pos, self.move = (0, 0), None
        self.dispatch = None


class Twin:
    def __init__(self, bookings, ocr, r=None, verify="ocr", sched="milp", live=False,
                 start=None, lane_hold=None, forecast=False):
        self.env = simpy.Environment(initial_time=start if start is not None else C.DAY_START - 600)
        self.r = r if r is not None else fakeredis.FakeRedis(server=fakeredis.FakeServer())
        self.bookings = sorted(bookings, key=lambda b: b["arrival"])
        self.ocr, self.verify, self.sched, self.live = ocr, verify, sched, live
        self.fifo = sched in ("fifo", "blind")          # no scheduler: trucks drive straight to a lane and queue
        self.lane_load = collections.Counter()          # trucks sent to each lane and not finished yet
        self.gates = [simpy.Resource(self.env, 1) for _ in range(C.N_GATES)]    # 3 gates, 1 camera each
        self.gate_q = [[] for _ in range(C.N_GATES)]
        self.gate_truck = [None] * C.N_GATES
        self.gate_info = [{} for _ in range(C.N_GATES)]
        self.workers = simpy.Resource(self.env, C.N_RECHECK_WORKERS)            # 2 recheck workers
        self.yard = simpy.Container(self.env, C.YARD_CAP, init=C.YARD_CAP)      # 16 trucks inside the yard
        self.lanes = {l["id"]: simpy.Resource(self.env, 1) for l in C.LANES}    # 8 loading lanes
        self.lane_serving = {l["id"]: None for l in C.LANES}
        self.lane_inbound = {l["id"]: [] for l in C.LANES}
        self.lane_hold_until = {}
        self.rr = collections.Counter()                 # round-robin counters for the blind baseline
        self.trucks, self.pool, self.done = {}, [], []
        self.inside, self.by_code = set(), {b["code"]: b for b in self.bookings}   # containers inside the depot now
        self.next_arrival = 0
        self.ocr_wait = {}                              # live mode: trucks at the camera waiting for the OCR answer
        self.alerts, self.log = [], collections.deque(maxlen=40)
        self.stats = collections.Counter()
        self.sched_stats = collections.Counter()
        self.forecast, self.series = None, []
        self.r.flushdb()
        pipe = self.r.pipeline()
        for b in self.bookings:                         # the appointment list lives in Redis
            pipe.hset(f"booking:{b['code']}", mapping={"truck": b["id"],
                      "critical": int(b["critical"]), "win_start": b["win_start"], "win_end": b["win_end"]})
        for l in C.LANES:
            pipe.hset(f"lane:{l['id']}", mapping={"type": l["type"], "status": "free", "truck": "",
                                                  "free_at": self.env.now})
        pipe.execute()
        for lane, sec in (lane_hold or {}).items():
            self.env.process(self._hold_lane(lane, sec))
        self.env.process(self._arrivals())
        if not self.fifo:
            self.env.process(self._dispatch_tick())
        if forecast:
            self.env.process(self._forecast_tick())

    # ── helpers ──────────────────────────────────────────────────────────────
    def say(self, text):
        self.log.appendleft({"t": self.env.now, "text": text})

    def go(self, t, to, seconds):
        t.move = (t.pos[0], t.pos[1], to[0], to[1], self.env.now, self.env.now + seconds)
        t.pos = to
        return self.env.timeout(seconds)

    def lane_free_at(self, lane):
        """Expected time this lane can take another truck (what the scheduler sees as bay availability)."""
        now = self.env.now
        t = max(now, self.lane_hold_until.get(lane, now))
        s = self.lane_serving[lane]
        if s:
            t = max(t, s.t_lane_start + C.MEAN_SERVICE[s.size_class])
        for q in self.lane_inbound[lane]:
            t = max(t, q.eta_lane) + C.MEAN_SERVICE[q.size_class]
        return t

    def publish_lanes(self):
        pipe = self.r.pipeline()
        for l in C.LANES:
            s = self.lane_serving[l["id"]]
            pipe.hset(f"lane:{l['id']}", mapping={"free_at": round(self.lane_free_at(l["id"]), 1),
                      "status": "busy" if s else "free", "truck": s.id if s else ""})
        pipe.execute()

    def waiting_count(self):
        return sum(t.state in ("QUEUE", "PARKED", "LANE_WAIT", "RECHECK") for t in self.trucks.values())

    # ── processes ────────────────────────────────────────────────────────────
    def _hold_lane(self, lane, sec):
        self.lane_hold_until[lane] = self.env.now + sec
        with self.lanes[lane].request() as req:
            yield req
            yield self.env.timeout(sec)

    def _arrivals(self):
        for i, b in enumerate(self.bookings):
            if b["arrival"] > self.env.now:
                yield self.env.timeout(b["arrival"] - self.env.now)
            self.next_arrival = i + 1
            self.env.process(self._truck(b))

    def _truck(self, b):
        env, t = self.env, Truck(b)
        self.trucks[t.id] = t
        t.t_arrive = env.now
        self.stats["arrived"] += 1
        if b.get("preverified"):                        # only used by the what-if forecast
            t.code, t.t_gate, t.t_verified, t.t_gate_exit = b["code"], env.now, env.now, env.now
            t.size, t.size_class = b.get("seen_size", b["size"]), size_class(b.get("seen_size", b["size"]))
            t.pos = (PARK_X, PARK_Y)
        else:
            yield from self._gate(t)                                            # Stage 1: OCR + check digit + booking
        yield from (self._yard_fifo(t) if self.fifo else self._yard_smart(t))   # Stage 2: scheduler picks the lane
        # service at the lane
        b = t.b
        t.state, t.t_lane_start = "SERVICE", env.now
        self.lane_serving[t.lane] = t
        if t in self.lane_inbound[t.lane]: self.lane_inbound[t.lane].remove(t)
        self.r.hset(f"truck:{t.id}", mapping={"state": "SERVICE", "lane": t.lane, "t_lane_start": env.now})
        t.pos = (LANE_X, LANE_Y[self._lane_index(t.lane)])
        yield env.timeout(b["service"])                 # loading / unloading at the lane
        t.t_lane_end = env.now
        self.lane_serving[t.lane] = None
        self.lanes[t.lane].release(t.lane_req)
        self.lane_load[t.lane] -= 1
        if self.fifo:
            yield self.yard.put(1)
        else:
            self.replan()                               # a lane became free -> re-optimise
        t.state = "EXIT"
        yield self.go(t, EXIT, C.TRAVEL_LANE_EXIT)
        t.t_exit, t.state = env.now, "DONE"
        self.inside.discard(t.code)                     # left the depot: a later visit passes again
        self.done.append(t)
        self.r.hset(f"truck:{t.id}", mapping={"state": "DONE", "t_exit": env.now})

    def _lane_index(self, lane):
        return next(i for i, l in enumerate(C.LANES) if l["id"] == lane)

    def _gate(self, t):
        env, b = self.env, t.b
        g = min(range(C.N_GATES), key=lambda i: len(self.gate_q[i]) + (self.gate_truck[i] is not None))
        t.gate = g
        self.gate_q[g].append(t)
        t.pos = (GATE_X - 45 * len(self.gate_q[g]), GATE_Y[g])
        with self.gates[g].request() as req:
            yield req
            self.gate_q[g].remove(t)
            self.gate_truck[g] = t
            t.t_gate, t.state, t.pos = env.now, "SCAN", (GATE_X, GATE_Y[g])
            if self.verify == "manual":                 # baseline: a clerk checks every truck
                yield env.timeout(b["manual"])
                t.code, t.verified_by, t.size = b["code"], "clerk", b["size"]
            else:
                # Stage 1: camera -> OCR -> check digit -> booking lookup
                yield env.timeout(C.CAMERA_S)           # trucks stop in front of the camera
                if not self.ocr.ready(b["image"]):      # live: hold until the real pipeline answers
                    ev = env.event()
                    self.ocr_wait[t.id] = (b["image"], ev)
                    yield ev
                res = self.ocr.get(b["image"], b)
                yield env.timeout(res["ms"] / 1000)
                ok, reason = self._stage1(res, b)
                self.stats["ocr_reads"] += 1
                self.gate_info[g] = {"truck": t.id, "image": b["image"], "read": res.get("code", ""),
                                     "size": res.get("size", ""), "truth": b["code"], "status": res["status"],
                                     "ok": ok, "reason": reason, "ms": round(res["ms"]), "t": env.now}
                if self.live and res.get("image_b64"):
                    self.r.set(f"capture:{g}", res["image_b64"])
                    self.r.set(f"crop:{g}", res.get("crop_b64", ""))
                if ok:
                    t.code, t.verified_by = res["code"], "OCR"
                    t.size = res.get("size") or ""      # lane type comes from the size the OCR read
                    self.stats["size_not_read"] += not t.size
                    self.stats["size_wrong"] += bool(t.size and b["size"] and t.size != b["size"])
                    self.stats["ocr_verified"] += 1
                    self.stats["ocr_wrong_accepted"] += res["code"] != b["code"]
                    self.say(f"Gate G{g + 1}: {t.id} read {res['code']} - verified")
                else:
                    # not verified -> tell a worker to check this gate
                    t.state, t.reason = "RECHECK", reason
                    alert = {"gate": g, "truck": t.id, "reason": reason, "read": res.get("code", ""),
                             "t": env.now, "open": True}
                    self.alerts.append(alert)
                    # Failed read
                    self.r.rpush("alerts", json.dumps(alert))
                    self.say(f"ALERT Gate G{g + 1}: {t.id} not verified ({reason}) - manual check needed")
                    t0 = env.now
                    with self.workers.request() as w:
                        yield w
                        t.recheck_wait = env.now - t0
                        yield env.timeout(b["recheck"])
                    alert["open"], alert["closed_t"] = False, env.now
                    t.code, t.verified_by, t.size = b["code"], "worker", b["size"]
                    self.stats["rechecks"] += 1
                    self.say(f"Gate G{g + 1}: {t.id} checked by worker - {b['code']}")
            self.inside.add(t.code)
            t.size_class = size_class(t.size)
            t.t_verified, t.state = env.now, "VERIFIED"
            yield env.timeout(C.PAPERWORK_S)
            if self.fifo:
                options = [l for l in C.LANES if scheduler.compatible(l["type"], t.size_class)]
                if self.sched == "blind":               # worst case: next fitting lane in turn, busy or not
                    t.lane = options[self.rr[t.size_class] % len(options)]["id"]
                    self.rr[t.size_class] += 1
                else:                                   # clerk picks the fitting lane with the fewest trucks;
                    t.lane = min(options, key=lambda l: (self.lane_load[l["id"]], l["type"] == "ANY"))["id"]
                self.lane_load[t.lane] += 1             # on a tie the dedicated lane, keeping 20/40 lanes spare
            t.t_gate_exit = env.now
            self.gate_truck[g] = None

    def _stage1(self, res, b):
        if res["status"] == "no_detect": return False, "no code found in image"
        if res["status"] == "no_text": return False, "code not readable"
        if not res["valid"]: return False, "check digit wrong"
        # A verified code must match the booking
        if not self.r.exists(f"booking:{res['code']}"): return False, "no booking for this code"
        if res["code"] in self.inside: return False, "container already inside the depot"
        return True, ""

    def _yard_fifo(self, t):
        # Same overflow parking as the smart system, so the comparison is fair:
        # a truck that cannot enter the full yard waits in parking instead of blocking its gate.
        if self.yard.level == 0:
            t.state = "TO_PARK"
            slot = self.stats["parked"] % 24
            self.stats["parked"] += 1
            yield self.go(t, (PARK_X + 44 * (slot % 8), PARK_Y + 34 * (slot // 8)), C.TRAVEL_GATE_PARK)
            t.state = "PARKED"
            yield self.yard.get(1)
            t.state = "TO_LANE"
            yield self.go(t, (LANE_WAIT_X, LANE_Y[self._lane_index(t.lane)]), C.TRAVEL_PARK_LANE)
        else:
            yield self.yard.get(1)
            t.state = "TO_LANE"
            yield self.go(t, (LANE_WAIT_X, LANE_Y[self._lane_index(t.lane)]), C.TRAVEL_GATE_LANE)
        t.state = "LANE_WAIT"
        t.lane_req = self.lanes[t.lane].request()
        yield t.lane_req

    def _yard_smart(self, t):
        env, b = self.env, t.b
        # ── Stage 2: hand the verified truck to the scheduling engine ──
        t.dispatch = env.event()
        self.pool.append(t)
        # The verified trucks joined the waiting pool
        self.r.hset(f"truck:{t.id}", mapping={"code": t.code, "size": t.size, "size_class": t.size_class,
                    "critical": int(b["critical"]), "on_time": int(b["on_time"]),
                    "t_verified": t.t_verified, "state": "POOL"})
        self.r.zadd("pool", {t.id: t.t_verified})
        self.replan()
        if t.dispatch.triggered and not b.get("preverified"):
            t.state = "TO_LANE"                         # a lane slot is open: drive straight there, no parking
            yield self.go(t, (LANE_WAIT_X, LANE_Y[self._lane_index(t.lane)]), C.TRAVEL_GATE_LANE)
            t.state = "LANE_WAIT"
            t.lane_req = self.lanes[t.lane].request()
            yield t.lane_req
            return
        if not b.get("preverified"):
            t.state = "TO_PARK"
            slot = self.stats["parked"] % 24
            self.stats["parked"] += 1
            yield self.go(t, (PARK_X + 44 * (slot % 8), PARK_Y + 34 * (slot // 8)), C.TRAVEL_GATE_PARK)
        t.state = "PARKED"
        yield t.dispatch
        t.state = "TO_LANE"
        yield self.go(t, (LANE_WAIT_X, LANE_Y[self._lane_index(t.lane)]), C.TRAVEL_PARK_LANE)
        t.state = "LANE_WAIT"
        t.lane_req = self.lanes[t.lane].request()
        yield t.lane_req

    def replan(self):
        """Event-driven: called the moment a truck is verified or a lane is released."""
        if self.fifo or not self.pool:
            return
        self.publish_lanes()
        self.plan = scheduler.solve(self.r, self.env.now, self.sched, self.sched_stats)
        self._dispatch()

    def _dispatch(self):
        """Call forward the first planned truck of each lane: one loading plus one waiting per lane.
        Everyone else stays in parking and is re-optimised at the next solve."""
        now = self.env.now
        for t in list(self.pool):
            p = getattr(self, "plan", {}).get(t.id)
            if not p or p["pos"] != 0 or self.lane_inbound[p["lane"]]:
                continue
            if True:                                    # one truck may wait at the lane, so a lane never stands idle
                t.lane, t.eta_lane = p["lane"], now + C.TRAVEL_PARK_LANE
                self.lane_inbound[t.lane].append(t)
                self.lane_load[t.lane] += 1
                self.pool.remove(t)
                self.r.zrem("pool", t.id)
                self.r.hdel("plan", t.id)
                self.r.hset(f"truck:{t.id}", mapping={"state": "DISPATCHED", "lane": t.lane})
                self.stats["assigned"] += 1
                self.say(f"{t.id} ({t.code}) -> lane {t.lane}")
                t.dispatch.succeed()

    def _dispatch_tick(self):
        last = 0
        while True:
            yield self.env.timeout(15)
            if self.pool and self.env.now - last >= 60:   # keep the plan fresh while trucks wait
                last = self.env.now
                self.replan()
            else:
                self._dispatch()

    # ── prediction: fast what-if copy of the next hour ───────────────────────
    def _forecast_tick(self):
        while True:
            self.run_forecast()
            yield self.env.timeout(C.FORECAST_EVERY_S)

    def run_forecast(self):
        from data import AssumedOCR
        now = self.env.now
        future = []
        for t in self.trucks.values():                  # trucks already here start the what-if where they are
            if t.state in ("QUEUE", "SCAN", "RECHECK", "VERIFIED"):
                future.append(dict(t.b, arrival=now))
            elif t.state in ("TO_PARK", "PARKED"):
                future.append(dict(t.b, arrival=now, preverified=True, seen_size=t.size))
        # the twin only knows the bookings, not the true arrival times: trucks of a window that is still
        # open are expected evenly over the rest of that window, late trucks over the next 30 minutes
        groups = collections.defaultdict(list)
        for b in self.bookings[self.next_arrival:]:     # expected trucks from the booking windows
            groups[b["win_start"]].append(b)
        for win, bs in groups.items():
            a0, a1 = max(win, now), max(win + 3600, now + 1800)
            for j, b in enumerate(bs):
                eta = a0 + (a1 - a0) * (j + 1) / (len(bs) + 1)
                if eta < now + C.FORECAST_AHEAD_S:
                    future.append(dict(b, arrival=eta))
        hold = {l["id"]: self.lane_free_at(l["id"]) - now for l in C.LANES}
        rate = self.stats["ocr_verified"] / self.stats["ocr_reads"] if self.stats["ocr_reads"] >= 10 else 0.85
        w = Twin(future, AssumedOCR(rate, seed=int(now)), verify=self.verify,
                 sched=self.sched if self.fifo else "greedy", start=now, lane_hold=hold)
        points = [{"t": now, "waiting": self.waiting_count()}]
        for k in range(1, C.FORECAST_AHEAD_S // 300 + 1):
            w.env.run(until=now + k * 300)
            points.append({"t": now + k * 300, "waiting": w.waiting_count()})
        peak = max(points[1:], key=lambda p: p["waiting"])
        self.forecast = {"made_at": now, "points": points, "peak": peak["waiting"], "peak_t": peak["t"],
                         "jam": peak["waiting"] >= C.JAM_THRESHOLD}
        if self.forecast["jam"]:
            self.say(f"PREDICTION: about {peak['waiting']} trucks waiting at {clock(peak['t'])}")

    # ── results ──────────────────────────────────────────────────────────────
    def wait_of(self, t):
        """Congestion delay of one truck = time spent queueing (not driving, not being served)."""
        travel = C.TRAVEL_GATE_LANE
        return ((t.t_gate - t.t_arrive) + t.recheck_wait + (t.t_gate_exit - t.t_verified - C.PAPERWORK_S)
                + (t.t_lane_start - t.t_gate_exit - travel))

    def kpis(self):
        d = self.done
        n = len(d)
        waits = [self.wait_of(t) for t in d]
        k = {"arrived": self.stats["arrived"], "completed": n,
             "mean_wait_min": sum(waits) / n / 60 if n else 0.0,
             "mean_gate_min": sum(t.t_gate_exit - t.t_arrive for t in d) / n / 60 if n else 0.0,
             "mean_tat_min": sum(t.t_exit - t.t_arrive for t in d) / n / 60 if n else 0.0,
             # arrival -> loading starts, minus the fixed driving time: gate queue + check + paperwork + lane wait
             "mean_bay_min": sum(t.t_lane_start - t.t_arrive - C.TRAVEL_GATE_LANE for t in d) / n / 60 if n else 0.0,
             "mean_check_s": sum(t.t_verified - t.t_gate for t in d) / n if n else 0.0,   # reach gate -> verified
             "max_wait_min": max(waits) / 60 if n else 0.0,
             "critical_wait_min": (sum(self.wait_of(t) for t in d if t.b["critical"]) / 60
                                   / max(1, sum(t.b["critical"] for t in d))),
             "ocr_reads": self.stats["ocr_reads"], "ocr_verified": self.stats["ocr_verified"],
             "rechecks": self.stats["rechecks"], "wrong_accepted": self.stats["ocr_wrong_accepted"],
             "size_not_read": self.stats["size_not_read"], "size_wrong": self.stats["size_wrong"],
             "solves": self.sched_stats["solves"], "optimal": self.sched_stats["optimal"],
             "fallback": self.sched_stats["fallback"] + self.sched_stats["feasible"]}
        k.update(self.compliance())
        return k

    def compliance(self):
        """Independent check of what actually happened, from the truck records."""
        ltype = {l["id"]: l["type"] for l in C.LANES}
        started = [t for t in self.trucks.values() if t.t_lane_start is not None]
        conflicts = sum(not scheduler.compatible(ltype[t.lane], t.size_class) for t in started)
        conflicts += sum(t.t_lane_start < t.t_verified for t in started)
        for lane in ltype:                              # two trucks in one lane at the same time?
            iv = sorted((t.t_lane_start, t.t_lane_end or float("inf")) for t in started if t.lane == lane)
            conflicts += sum(b0 < a1 - 1e-6 for (_, a1), (b0, _) in zip(iv, iv[1:]))
        n = len(started)
        in_limit = sum(t.t_lane_start - t.t_verified <= C.MAX_WAIT_S + C.TRAVEL_GATE_LANE for t in started)
        return {"assigned": n, "conflicts": int(conflicts) + self.sched_stats["plan_violations"],
                "compliance_pct": 100.0 * (n - conflicts) / n if n else 100.0,
                "within_dwell_pct": 100.0 * in_limit / n if n else 100.0}

    def position(self, t):
        if t.state == "QUEUE":
            i = self.gate_q[t.gate].index(t) if t in self.gate_q[t.gate] else 0
            return GATE_X - 45 * (i + 1), GATE_Y[t.gate]
        m, now = t.move, self.env.now
        if m and now < m[5]:
            f = (now - m[4]) / (m[5] - m[4])
            return m[0] + (m[2] - m[0]) * f, m[1] + (m[3] - m[1]) * f
        return t.pos

    def snapshot(self):
        """Everything the dashboard shows, as one JSON-ready dict."""
        now, trucks = self.env.now, []
        plan = getattr(self, "plan", {})
        for t in self.trucks.values():
            if t.state == "DONE" and now - t.t_exit > 600:
                continue
            x, y = self.position(t)
            p = plan.get(t.id) if t in self.pool else None
            trucks.append({"id": t.id, "x": round(x, 1), "y": round(y, 1), "state": t.state,
                           "code": t.code or "?", "size": t.size or ("not read" if t.t_verified else ""), "critical": t.b["critical"],
                           "on_time": t.b["on_time"], "gate": f"G{t.gate + 1}" if t.gate is not None else "",
                           "lane": t.lane or (p["lane"] + " (planned)" if p else ""),
                           "verified_by": t.verified_by, "arrive": t.t_arrive,
                           "wait_min": round((now if t.t_lane_start is None else t.t_lane_start) / 60
                                             - t.t_arrive / 60, 1)})
        lanes = [{"id": l["id"], "type": l["type"],
                  "truck": self.lane_serving[l["id"]].id if self.lane_serving[l["id"]] else "",
                  "next": ", ".join(q.id for q in self.lane_inbound[l["id"]]),
                  "free_at": self.lane_free_at(l["id"])} for l in C.LANES]
        gates = [{"id": f"G{g + 1}", "queue": len(self.gate_q[g]),
                  "truck": self.gate_truck[g].id if self.gate_truck[g] else "",
                  "state": self.gate_truck[g].state if self.gate_truck[g] else "IDLE",
                  "last": self.gate_info[g]} for g in range(C.N_GATES)]
        return {"now": now, "clock": clock(now), "verify": self.verify, "sched": self.sched,
                "trucks": trucks, "lanes": lanes, "gates": gates, "kpis": self.kpis(),
                "alerts": [a for a in self.alerts if a["open"]], "alert_history": self.alerts[-8:],
                "log": list(self.log)[:14], "forecast": self.forecast,
                "layout": {"gate_x": GATE_X, "gate_y": GATE_Y, "lane_y": LANE_Y, "lane_x": LANE_X,
                           "park": [PARK_X, PARK_Y], "exit": EXIT}}

    def run(self, until=24 * 3600):
        self.env.run(until=until)
        return self.kpis()


def clock(t):
    return f"{int(t // 3600) % 24:02d}:{int(t % 3600 // 60):02d}"
