"""Print the experiment table for one traffic level from experiment_results.csv (no re-run needed).

  py show_results.py                 # normal traffic (demand 1.0)
  py show_results.py --demand 1.2    # busy days
"""
import argparse, csv, statistics as st

ap = argparse.ArgumentParser()
ap.add_argument("--demand", type=float, default=1.0, help="traffic level to show: 0.8, 1.0 or 1.2")
ap.add_argument("--csv", default="experiment_results.csv")
a = ap.parse_args()

rows = [r for r in csv.DictReader(open(a.csv, newline="")) if abs(float(r["demand"]) - a.demand) < 1e-9]
if not rows:
    raise SystemExit(f"No rows for demand {a.demand} in {a.csv}")
policies = list(dict.fromkeys(r["policy"] for r in rows))          # same order as experiment.py
base = policies[0]
days = len({r["day"] for r in rows})
sel = lambda p, key: [float(r[key]) for r in sorted((r for r in rows if r["policy"] == p), key=lambda r: int(r["day"]))]
cut = lambda p, key: st.mean(100 * (b - x) / b for b, x in zip(sel(base, key), sel(p, key)))   # paired, same days

print(f"\n=== demand x{a.demand:.1f}  ({days} days) ===")
print(f"{'policy':28} {'trucks':>6} {'wait min':>9} {'TAT min':>8} {'wait cut':>9} {'TAT cut':>8} {'to bay':>7} {'bay cut':>8} "
      f"{'gate min':>8} {'gate cut':>8} {'check s':>8} {'check cut':>9} {'critical wait':>13} {'compliance':>10} {'in dwell':>8}")
for p in policies:
    print(f"{p:28} {st.mean(sel(p, 'trucks')):6.0f} {st.mean(sel(p, 'mean_wait_min')):9.1f} {st.mean(sel(p, 'mean_tat_min')):8.1f} "
          f"{cut(p, 'mean_wait_min'):8.1f}% {cut(p, 'mean_tat_min'):7.1f}% {st.mean(sel(p, 'mean_bay_min')):7.1f} "
          f"{cut(p, 'mean_bay_min'):7.1f}% {st.mean(sel(p, 'mean_gate_min')):8.1f} {cut(p, 'mean_gate_min'):7.1f}% "
          f"{st.mean(sel(p, 'mean_check_s')):8.0f} {cut(p, 'mean_check_s'):8.1f}% {st.mean(sel(p, 'critical_wait_min')):13.1f} "
          f"{st.mean(sel(p, 'compliance_pct')):9.1f}% {st.mean(sel(p, 'within_dwell_pct')):7.1f}%")

smart = [r for r in rows if r["policy"].startswith("smart")]
solves = sum(int(r["solves"]) for r in smart); opt = sum(int(r["optimal"]) for r in smart)
print(f"\nSmart scheduler (demand x{a.demand:.1f}): {solves} MILP solves, {opt} optimal ({100 * opt / solves:.1f}%), "
      f"{sum(int(r['fallback']) for r in smart)} time-limited/fallback, {sum(int(r['conflicts']) for r in smart)} conflicts.")
