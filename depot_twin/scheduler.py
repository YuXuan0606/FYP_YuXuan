"""Objective 2: smart lane assignment.

The scheduler only talks to Redis:
  reads   pool (verified trucks waiting), truck:<id>, lane:<id>
  writes  truck:<id> plan_lane / plan_pos / plan_start, and the 'plan' hash

solve()  -> rolling-horizon MILP with Google OR-Tools
greedy() -> simple earliest-free-lane rule (used as solver fallback and in the fast what-if)
"""
import json
from ortools.linear_solver import pywraplp
import config as C


def compatible(lane_type, size_class):
    return lane_type == "ANY" or lane_type == size_class


def weight(t):
    return (C.W_CRITICAL if t["critical"] else 1) * (C.W_ON_TIME if t["on_time"] else 1)


def read_state(r, now):
    """Depot state from Redis: (trucks in the pool, lanes)."""
    ids = [i.decode() for i in r.zrange("pool", 0, -1)]
    pipe = r.pipeline()
    for i in ids:
        pipe.hgetall(f"truck:{i}")
    for ln in C.LANES:
        pipe.hgetall(f"lane:{ln['id']}")
    res = pipe.execute()
    trucks = []
    for i, h in zip(ids, res[:len(ids)]):
        h = {k.decode(): v.decode() for k, v in h.items()}
        trucks.append({"id": i, "size": h["size_class"], "critical": h["critical"] == "1",
                       "on_time": h["on_time"] == "1", "verified": float(h["t_verified"])})
    lanes = []
    for ln, h in zip(C.LANES, res[len(ids):]):
        h = {k.decode(): v.decode() for k, v in h.items()}
        free_in = max(0.0, float(h.get("free_at", now)) - now)
        lanes.append({"id": ln["id"], "type": ln["type"], "free_in": free_in})
    return trucks, lanes


def greedy(now, trucks, lanes):
    """Highest weight first, each truck to the compatible lane that is free earliest."""
    free = {l["id"]: max(l["free_in"], C.TRAVEL_PARK_LANE) for l in lanes}
    pos = {l["id"]: 0 for l in lanes}
    plan = {}
    for t in sorted(trucks, key=lambda t: (-weight(t), t["verified"])):
        options = [l for l in lanes if compatible(l["type"], t["size"]) and pos[l["id"]] < C.POSITIONS]
        if not options:
            continue
        l = min(options, key=lambda l: free[l["id"]])["id"]
        plan[t["id"]] = {"lane": l, "pos": pos[l], "start": now + free[l]}
        free[l] += C.MEAN_SERVICE[t["size"]]
        pos[l] += 1
    return plan


def milp(now, trucks, lanes):
    """Assign trucks to (lane, queue position). Returns (plan, status).

    x[i,l,k] = 1  truck i takes queue position k of lane l        (binary decision variable)
    u[i]     = 1  truck i stays in the pool until the next solve
    Position 0 of lane l starts when the lane is free (base_l, known from Redis).
    Position 1 starts after the truck in position 0 has finished (y links the two trucks).
    """
    s = pywraplp.Solver.CreateSolver(C.SOLVER)
    s.SetTimeLimit(C.SOLVER_TIME_LIMIT_MS)
    K = range(C.POSITIONS)
    assert C.POSITIONS == 2, "this model plans two positions per lane"
    base = {l["id"]: max(l["free_in"], C.TRAVEL_PARK_LANE) for l in lanes}      # bay availability
    dur = {t["id"]: C.MEAN_SERVICE[t["size"]] for t in trucks}
    x, u, o, wait = {}, {}, {}, {}
    for t in trucks:
        i = t["id"]
        u[i] = s.BoolVar(f"u_{i}")
        for l in lanes:
            if compatible(l["type"], t["size"]):                 # vehicle type <-> lane type
                for k in K:
                    x[i, l["id"], k] = s.BoolVar(f"x_{i}_{l['id']}_{k}")
        s.Add(sum(v for (a, _, _), v in x.items() if a == i) + u[i] == 1)     # exactly one decision per truck
    for t in trucks:
        wait[t["id"]] = 0
    for l in lanes:
        L = l["id"]
        first = [(i, v) for (i, a, b), v in x.items() if a == L and b == 0]
        second = [(i, v) for (i, a, b), v in x.items() if a == L and b == 1]
        s.Add(sum(v for _, v in first) <= 1)                     # one truck per lane slot: no overlap
        s.Add(sum(v for _, v in second) <= sum(v for _, v in first))            # fill positions in order
        # Waiting time
        for i, v in first:
            wait[i] += base[L] * v
        for i, v in second:
            wait[i] += base[L] * v
            for j, vj in first:
                if j != i:                                       # y = 1 when j is served just before i
                    y = s.NumVar(0, 1, f"y_{i}_{j}_{L}")
                    s.Add(y >= v + vj - 1)
                    wait[i] += dur[j] * y
    # Objective
    cost = 0
    for t in trucks:
        i, wt = t["id"], weight(t)                               # critical x5, on-time x2
        o[i] = s.NumVar(0, s.infinity(), f"o_{i}")               # seconds over the dwell limit
        s.Add(o[i] >= (now - t["verified"]) + wait[i] - C.MAX_WAIT_S * (1 - u[i]) - 10 * C.HORIZON_S * u[i])
        left_over = max(0.0, (now - t["verified"]) + C.HORIZON_S - C.MAX_WAIT_S)
        cost += wt * wait[i] + C.OVER_PENALTY * o[i] + u[i] * (wt * C.HORIZON_S + C.OVER_PENALTY * left_over)
    s.Minimize(cost)
    status = s.Solve()
    if status not in (pywraplp.Solver.OPTIMAL, pywraplp.Solver.FEASIBLE):
        return None, "failed"
    chosen = {(L, k): i for (i, L, k), v in x.items() if v.solution_value() > 0.5}
    plan = {}
    for (L, k), i in chosen.items():
        start = base[L] + (dur[chosen[L, 0]] if k == 1 else 0)
        plan[i] = {"lane": L, "pos": k, "start": now + start}
    return plan, ("optimal" if status == pywraplp.Solver.OPTIMAL else "feasible")


def check_plan(plan, trucks, lanes):
    """Independent check of one plan: returns the number of rule violations."""
    size = {t["id"]: t["size"] for t in trucks}
    ltype = {l["id"]: l["type"] for l in lanes}
    seen, bad = set(), 0
    for i, p in plan.items():
        bad += not compatible(ltype[p["lane"]], size[i])       # wrong lane type
        bad += (p["lane"], p["pos"]) in seen                   # two trucks in one slot
        seen.add((p["lane"], p["pos"]))
    for L in ltype:
        slots = sorted((p["pos"], p["start"], i) for i, p in plan.items() if p["lane"] == L)
        for (_, s0, i0), (_, s1, _) in zip(slots, slots[1:]):
            bad += s1 + 1e-6 < s0 + C.MEAN_SERVICE[size[i0]]   # overlapping service times
    return int(bad)


def solve(r, now, method="milp", stats=None):
    """Read state from Redis, solve, write the plan back to Redis."""
    trucks, lanes = read_state(r, now)
    if not trucks:
        r.delete("plan")
        return {}
    # rolling horizon: only the most urgent trucks are optimised now, the rest wait for the next solve
    horizon = sorted(trucks, key=lambda t: (-weight(t), t["verified"]))[:C.HORIZON_TRUCKS]
    plan, status = (None, "greedy")
    if method == "milp":
        plan, status = milp(now, horizon, lanes)
    if plan is None:
        plan = greedy(now, horizon, lanes)
        status = "greedy" if method != "milp" else "fallback"
    if stats is not None:
        stats["solves"] += 1
        stats[status] = stats.get(status, 0) + 1
        stats["plan_violations"] += check_plan(plan, horizon, lanes)
    pipe = r.pipeline()
    pipe.delete("plan")
    # Scheduler reads the pool and lane status, then writes its plan back
    for t in trucks:
        p = plan.get(t["id"])
        if p:
            pipe.hset(f"truck:{t['id']}", mapping={"plan_lane": p["lane"], "plan_pos": p["pos"],
                                                   "plan_start": round(p["start"], 1)})
            pipe.hset("plan", t["id"], json.dumps(p))
        else:
            pipe.hdel(f"truck:{t['id']}", "plan_lane", "plan_pos", "plan_start")
    pipe.execute()
    return plan
