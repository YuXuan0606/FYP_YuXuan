"""Unit, integration and system tests for the depot twin.   Run:  py test_system.py
Each test prints PASS/FAIL with the test data used, so the output can go straight onto a slide."""
import time
import config as C
from data import is_valid_code, size_class, make_bookings, ReplayOCR
from scheduler import compatible, check_plan, milp
from twin import Twin

results = []
def test(level, name, data, fn):
    t0 = time.time()
    try:
        ok, got = fn()
    except Exception as e:
        ok, got = False, f"error: {e}"
    results.append((level, name, data, got, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {level:11} {name:46} {got}  ({time.time() - t0:.1f} s)", flush=True)

LANES = [{"id": l["id"], "type": l["type"], "free_in": 0.0} for l in C.LANES]
def truck(i, size, critical=False, on_time=True):
    return {"id": i, "size": size, "critical": critical, "on_time": on_time, "verified": 0.0}

# ---------------- Unit tests ----------------
test("Unit", "ISO 6346: valid codes accepted", "TEMU3108252, CLHU3630200",
     lambda: ((ok := all(map(is_valid_code, ["TEMU3108252", "CLHU3630200"]))), "both valid" if ok else "rejected"))
test("Unit", "ISO 6346: wrong check digit rejected", "TEMU3108253, CLHU3630201",
     lambda: ((ok := not any(map(is_valid_code, ["TEMU3108253", "CLHU3630201"]))), "both invalid" if ok else "accepted"))
test("Unit", "ISO 6346: wrong format rejected", "TEMU310825 (10 chars), 1234ABC5678",
     lambda: ((ok := not any(map(is_valid_code, ["TEMU310825", "1234ABC5678", ""]))), "all invalid" if ok else "accepted"))
test("Unit", "Size code -> lane type", "22G1, 45G1, 45R1, L5G1, (none)",
     lambda: ((got := [size_class(s) for s in ["22G1", "45G1", "45R1", "L5G1", ""]]) == ["20", "40", "40", "40", "ANY"], " ".join(got)))
test("Unit", "Lane accepts only matching sizes", "20 ft lane vs 40 ft truck; mixed lane",
     lambda: ((ok := compatible("20", "20") and not compatible("20", "40") and compatible("ANY", "40")
               and not compatible("40", "ANY")), "correct" if ok else "wrong"))

def plan_checker():
    trucks = [truck("A", "40"), truck("B", "20")]
    good = {"A": {"lane": "L3", "pos": 0, "start": 0}, "B": {"lane": "L1", "pos": 0, "start": 0}}
    wrong_type = {"A": {"lane": "L1", "pos": 0, "start": 0}, "B": {"lane": "L2", "pos": 0, "start": 0}}
    same_slot = {"A": {"lane": "L6", "pos": 0, "start": 0}, "B": {"lane": "L6", "pos": 0, "start": 0}}
    v = [check_plan(p, trucks, LANES) for p in (good, wrong_type, same_slot)]
    return v[0] == 0 and v[1] > 0 and v[2] > 0, f"valid plan 0 errors, wrong lane {v[1]}, same slot {v[2]}"
test("Unit", "Plan checker catches invalid plans", "valid / 40 ft in 20 ft lane / 2 trucks 1 slot", plan_checker)

def milp_valid():
    trucks = [truck(f"T{i}", s) for i, s in enumerate(["20", "40", "ANY", "40", "20", "ANY", "40", "20"])]
    t0 = time.time(); plan, status = milp(0.0, trucks, LANES); ms = (time.time() - t0) * 1000
    return plan is not None and check_plan(plan, trucks, LANES) == 0 and len(plan) == 8, \
        f"8 of {len(plan or {})} planned, {check_plan(plan or {}, trucks, LANES)} errors, {status}, {ms:.0f} ms"
test("Unit", "MILP: valid plan for 8 mixed trucks", "3x 20 ft, 3x 40 ft, 2x size not read", milp_valid)

def milp_priority():
    lanes = [{"id": "L1", "type": "20", "free_in": 600.0}] + [{"id": l["id"], "type": l["type"], "free_in": 1e5}
                                                             for l in C.LANES if l["id"] != "L1"]
    trucks = [truck("normal", "20"), truck("critical", "20", critical=True)]
    plan, _ = milp(0.0, trucks, lanes)
    first = [i for i, p in plan.items() if p["lane"] == "L1" and p["pos"] == 0]
    return first == ["critical"], f"first in lane: {first[0] if first else 'none'}"
test("Unit", "MILP: critical cargo goes first", "1 free 20 ft lane, normal + critical truck", milp_priority)

# ---------------- Integration tests ----------------
ocr = ReplayOCR("ocr_results.csv")
bookings = make_bookings(ocr.images(), seed=0, demand=1.0)

def twin_redis():
    tw = Twin(bookings, ocr)
    n = sum(tw.r.exists(f"booking:{b['code']}") for b in bookings)
    return n == len(bookings), f"{n}/{len(bookings)} bookings in Redis"
test("Integration", "Twin -> Redis: bookings loaded", f"{len(bookings)} bookings (day 0)", twin_redis)

def stage1_rules():
    tw = Twin(bookings, ocr); b = bookings[0]
    cases = [({"status": "no_detect", "valid": False, "code": ""}, "no code found in image"),
             ({"status": "no_text", "valid": False, "code": ""}, "code not readable"),
             ({"status": "invalid", "valid": False, "code": "TEMU3108253"}, "check digit wrong"),
             ({"status": "valid", "valid": True, "code": "CLHU3630200" if b["code"] != "CLHU3630200" else "TEMU3108252"},
              "no booking for this code"),
             ({"status": "valid", "valid": True, "code": b["code"]}, "")]
    tw.by_code = {b["code"]: b}
    for k in list(tw.r.scan_iter("booking:*")):
        if k.decode() != f"booking:{b['code']}": tw.r.delete(k)
    got = [tw._stage1(res, b)[1] for res, _ in cases]
    tw.inside.add(b["code"]); dup = tw._stage1(cases[-1][0], b)[1]
    ok = got == [c for _, c in cases] and dup == "container already inside the depot"
    return ok, f"{sum(g == c for g, (_, c) in zip(got, cases)) + (dup == 'container already inside the depot')}/6 cases handled correctly"
test("Integration", "OCR result -> Stage 1 gate decision", "no code, unreadable, bad digit, no booking, ok, duplicate", stage1_rules)

# ---------------- System tests ----------------
def full_day(sched, verify):
    k = Twin(bookings, ocr, verify=verify, sched=sched).run()
    return k
def system_smart():
    k = full_day("milp", "ocr")
    ok = k["completed"] == len(bookings) and k["conflicts"] == 0
    return ok, f"{k['completed']}/{len(bookings)} trucks done, {k['conflicts']} conflicts, {k['solves']} solves"
test("System", "Full simulated day, proposed system", f"{len(bookings)} trucks, real OCR results", system_smart)

results_csv = "test_results.csv"
import csv
with open(results_csv, "w", newline="") as f:
    w = csv.writer(f); w.writerow(["level", "test", "test data", "result", "pass"]); w.writerows(results)
print(f"\n{sum(r[-1] for r in results)}/{len(results)} tests passed. Saved {results_csv}")
