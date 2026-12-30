"""Share of 20 ft, 40 ft and no-size containers in the test set.
  py count_sizes.py                      # uses ocr_results.csv in this folder
  py count_sizes.py path\\to\\ocr_results.csv
"""
import collections, csv, sys
from data import truth_from_name, size_class

path = sys.argv[1] if len(sys.argv) > 1 else "ocr_results.csv"
with open(path, newline="", encoding="utf-8") as f:
    rows = [r for r in csv.DictReader(f) if truth_from_name(r["name"])[0]]

LABEL = {"20": "20 ft", "40": "40 ft", "ANY": "no size"}


def show(title, classes, codes, note):
    n = len(classes)
    print(f"\n{title}  ({n} images)  {note}")
    count = collections.Counter(classes)
    for k in ("20", "40", "ANY"):
        print(f"  {LABEL[k]:8} {count[k]:5}  {100 * count[k] / n:5.1f}%")
    print("  most common codes:", ", ".join(f"{c} x{m}" for c, m in collections.Counter(codes).most_common(8)))


truth = [truth_from_name(r["name"])[1] or "" for r in rows]
show("TRUE size (from the file name)", [size_class(s) for s in truth], [s or "none" for s in truth],
     "what is really on the containers")

read = [r["size"] or "" for r in rows]
show("SIZE THE OCR READ", [size_class(s) for s in read], [s or "none" for s in read],
     "this is what decides the lane")

missed = sum(1 for t, s in zip(truth, read) if t and not s)
wrong = sum(1 for t, s in zip(truth, read) if t and s and size_class(t) != size_class(s))
print(f"\nSize printed but OCR read nothing : {missed}")
print(f"OCR read a size of the wrong class : {wrong}  (e.g. 20 ft read as 40 ft)")

# one booking per container code, like the simulation
seen = {}
for r, t in zip(rows, truth):
    seen.setdefault(truth_from_name(r["name"])[0], t)
print(f"\nDifferent container codes: {len(seen)}  (a normal simulated day needs about 380)")
