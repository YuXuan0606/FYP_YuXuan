"""Objective I numbers from ocr_results.csv (saved by notebook section 7).
  py pipeline_stats.py                       # uses ocr_results.csv in this folder
  py pipeline_stats.py path\\to\\ocr_results.csv
"""
import csv, statistics as st, sys


def edit_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


path = sys.argv[1] if len(sys.argv) > 1 else "ocr_results.csv"
rows = list(csv.DictReader(open(path, newline="", encoding="utf-8")))
n = len(rows)
correct = sum(r["code"] == r["truth_code"] for r in rows)
verified = sum(r["status"] == "valid" for r in rows)
wrong_ok = sum(r["status"] == "valid" and r["code"] != r["truth_code"] for r in rows)
cer = st.mean(edit_distance(r["code"], r["truth_code"]) / len(r["truth_code"]) for r in rows)
sized = [r for r in rows if r["truth_size"]]
size_ok = sum(r["size"] == r["truth_size"] for r in sized)
ms = [float(r["ms"]) for r in rows]
status = {s: sum(r["status"] == s for r in rows) for s in ("valid", "invalid", "no_text", "no_detect")}

print(f"Test images                  : {n}")
print(f"End-to-end accuracy          : {100 * correct / n:.1f}%  ({correct}/{n})")
print(f"Mean CER                     : {cer:.3f}   (share of characters wrong)")
print(f"Verified by check digit      : {100 * verified / n:.1f}%")
print(f"Verified but actually wrong  : {wrong_ok}")
print(f"Size code exactly right      : {100 * size_ok / len(sized):.1f}%  ({size_ok}/{len(sized)} images with a size)")
print(f"Time per image               : mean {st.mean(ms) / 1000:.2f} s, median {st.median(ms) / 1000:.2f} s")
print(f"Outcomes                     : {status}")
