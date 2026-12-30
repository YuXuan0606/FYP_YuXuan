"""Objective 3 evidence: baseline vs smart system on the same simulated days (no dashboard, runs fast).

  python experiment.py                              # assumed OCR rate (see --p-verified)
  python experiment.py --ocr-csv ocr_results.csv    # real per-image results from your notebook
"""
import argparse, csv, statistics as st, time
import config as C
from data import make_bookings, synthetic_images, ReplayOCR, AssumedOCR
from twin import Twin

POLICIES = {"baseline (manual + FIFO)": ("manual", "fifo"),      # every reduction is measured against this row
            "OCR only (OCR + FIFO)": ("ocr", "fifo"),
            "smart (OCR + MILP)": ("ocr", "milp")}

ap = argparse.ArgumentParser()
ap.add_argument("--ocr-csv", help="ocr_results.csv saved by the notebook")
ap.add_argument("--p-verified", type=float, default=0.80, help="assumed share of verified reads when no CSV")
ap.add_argument("--days", type=int, default=5, help="number of simulated days (different random seeds)")
ap.add_argument("--demand", type=float, nargs="+", default=[0.8, 1.0, 1.2], help="arrival volume multipliers")
ap.add_argument("--out", default="experiment_results.csv")
a = ap.parse_args()

rows, t0 = [], time.time()
for demand in a.demand:
    for day in range(a.days):
        if a.ocr_csv:
            ocr = ReplayOCR(a.ocr_csv); images = ocr.images()
        else:
            ocr = AssumedOCR(a.p_verified, seed=day); images = synthetic_images(700)
        bookings = make_bookings(images, seed=day, demand=demand)
        for name, (verify, sched) in POLICIES.items():
            k = Twin(bookings, ocr, verify=verify, sched=sched).run()
            assert k["completed"] == len(bookings), "not every truck finished"
            rows.append(dict(k, policy=name, demand=demand, day=day, trucks=len(bookings)))
            print(f"demand {demand:.1f} day {day} {name:28} wait {k['mean_wait_min']:6.1f} min  "
                  f"TAT {k['mean_tat_min']:6.1f} min  conflicts {k['conflicts']}", flush=True)

with open(a.out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)

print(f"\nOCR source: {ocr.label}   |   {a.days} days per demand level   |   {time.time() - t0:.0f} s")
for demand in a.demand:
    print(f"\n=== demand x{demand:.1f} ===")
    print(f"{'policy':28} {'trucks':>6} {'wait min':>9} {'TAT min':>8} {'wait cut':>9} {'TAT cut':>8} {'to bay':>7} {'bay cut':>8} {'gate min':>8} {'gate cut':>8} {'check s':>8} {'check cut':>9} {'critical wait':>13} "
          f"{'compliance':>10} {'in dwell':>8}")
    sel = lambda p, key: [r[key] for r in rows if r["policy"] == p and r["demand"] == demand]
    base_w, base_t = sel(list(POLICIES)[0], "mean_wait_min"), sel(list(POLICIES)[0], "mean_tat_min")
    for p in POLICIES:
        w_, t_ = sel(p, "mean_wait_min"), sel(p, "mean_tat_min")
        cut_w = st.mean(100 * (b - x) / b for b, x in zip(base_w, w_))     # paired, same days
        cut_t = st.mean(100 * (b - x) / b for b, x in zip(base_t, t_))
        base_y, y_ = sel(list(POLICIES)[0], "mean_bay_min"), sel(p, "mean_bay_min")
        cut_y = st.mean(100 * (b - x) / b for b, x in zip(base_y, y_))    # arrival -> loading starts
        base_g, g_ = sel(list(POLICIES)[0], "mean_gate_min"), sel(p, "mean_gate_min")
        cut_g = st.mean(100 * (b - x) / b for b, x in zip(base_g, g_))    # arrival -> through the gate
        base_c, c_ = sel(list(POLICIES)[0], "mean_check_s"), sel(p, "mean_check_s")
        cut_c = st.mean(100 * (b - x) / b for b, x in zip(base_c, c_))    # gate check time, manual vs OCR
        print(f"{p:28} {st.mean(sel(p, 'trucks')):6.0f} {st.mean(w_):9.1f} {st.mean(t_):8.1f} {cut_w:8.1f}% "
              f"{cut_t:7.1f}% {st.mean(y_):7.1f} {cut_y:7.1f}% {st.mean(g_):8.1f} {cut_g:7.1f}% {st.mean(c_):8.0f} {cut_c:8.1f}% {st.mean(sel(p, 'critical_wait_min')):13.1f} {st.mean(sel(p, 'compliance_pct')):9.1f}% {st.mean(sel(p, 'within_dwell_pct')):7.1f}%")
smart = [r for r in rows if r["policy"].startswith("smart")]
print(f"\nSmart scheduler: {sum(r['solves'] for r in smart)} MILP solves, "
      f"{sum(r['optimal'] for r in smart)} optimal, {sum(r['fallback'] for r in smart)} time-limited/fallback, "
      f"{sum(r['conflicts'] for r in smart)} conflicts.  Saved {a.out}")
