"""Bookings (the appointment list for one day) and the offline OCR sources."""
import csv, random, re
import config as C

NAME_RE = re.compile(r'(?<![A-Za-z0-9])([A-Z]{4}\d{7})(?:_([0-9A-Z]{2}[A-Z][0-9]|NOSIZE))?(?![A-Z0-9])')


def iso6346_check_digit(first10):
    values, v = {}, 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0: v += 1
        values[ch] = v; v += 1
    return sum((values[c] if c.isalpha() else int(c)) * (2 ** i) for i, c in enumerate(first10)) % 11 % 10


def is_valid_code(code):
    return bool(re.fullmatch(r'[A-Z]{4}\d{7}', code or "")) and iso6346_check_digit(code[:10]) == int(code[10])


def truth_from_name(name):
    """Same rule as the notebook: '..._TEMU3108252_22G1.jpg' -> ('TEMU3108252', '22G1')."""
    ms = list(NAME_RE.finditer(name.rsplit(".", 1)[0]))
    if not ms:
        return None, None
    code, size = ms[-1].groups()
    return code, (None if size in (None, "NOSIZE") else size)


def size_class(size):
    """ISO size/type code -> lane class. '22G1' -> '20', '45R1' / '42G1' / 'L5G1' -> '40'.
    No size (not printed, or not read) -> 'ANY': the truck may only use the lanes that take both sizes."""
    if not size: return "ANY"
    return "20" if size[0] == "2" else "40" if size[0] in "4LM" else "ANY"


def synthetic_images(n, seed=1):
    """Fake image list with valid ISO 6346 codes, for running without the dataset."""
    rng, out, seen = random.Random(seed), [], set()
    while len(out) < n:
        first10 = rng.choice(["TEMU", "MSKU", "CMAU", "TCLU", "GLDU", "DFSU"]) + f"{rng.randrange(10**6):06d}"
        code = first10 + str(iso6346_check_digit(first10))
        if code not in seen:
            seen.add(code)
            size = rng.choice(["22G1", "22G1", "22G1", "42G1", "45G1", "45R1", None])   # some have no size
            out.append({"name": f"synthetic_{code}_{size or 'NOSIZE'}.jpg", "code": code, "size": size})
    return out


def make_bookings(images, seed=0, demand=1.0):
    """One day of appointments. Each booking is one truck carrying the container shown in one test image.
    Process times are drawn here so that every policy is compared on exactly the same day."""
    rng = random.Random(seed)
    arrivals = []
    for h, rate in enumerate(C.ARRIVALS_PER_HOUR):          # Poisson arrivals, hour by hour
        t = C.DAY_START + h * 3600
        end = t + 3600
        while True:
            t += rng.expovariate(rate * demand / 3600)
            if t >= end: break
            arrivals.append(t)
    by_code = {}
    for im in images:                                       # one booking per container number
        by_code.setdefault(im["code"], im)
    pool = list(by_code.values())
    rng.shuffle(pool)
    if len(arrivals) > len(pool):
        print(f"note: only {len(pool)} different containers available, day cut to {len(pool)} trucks")
        arrivals = arrivals[:len(pool)]
    bookings = []
    for n, (t, im) in enumerate(zip(arrivals, pool)):
        slot = int(t // 3600) * 3600
        u = rng.random()
        win = slot if u < C.P_ON_TIME else (slot + 3600 if u < C.P_ON_TIME + C.P_EARLY else slot - 3600)
        size = im.get("size") or ""                     # from the file name; "" when the image has no size
        sc = size_class(size)
        real = sc if sc != "ANY" else "40"              # unknown size: assume the longer 40 ft handling time
        bookings.append({
            "id": f"T{n + 1:03d}", "image": im["name"], "code": im["code"], "size": size, "size_class": sc,
            "critical": rng.random() < C.P_CRITICAL, "win_start": win, "win_end": win + 3600,
            "on_time": win == slot, "arrival": t, "eta": win + rng.uniform(0, 3600),
            "service": rng.triangular(C.SERVICE[real][0], C.SERVICE[real][2], C.SERVICE[real][1]),
            "manual": rng.triangular(C.MANUAL_CHECK[0], C.MANUAL_CHECK[2], C.MANUAL_CHECK[1]),
            "recheck": rng.triangular(C.RECHECK[0], C.RECHECK[2], C.RECHECK[1]),
        })
    return bookings


class ReplayOCR:
    """OCR results saved by the notebook (ocr_results.csv): the real outcome of your pipeline per image."""
    label = "replay of saved OCR results"

    def __init__(self, path):
        self.rows = {}
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                self.rows[row["name"]] = {"name": row["name"], "status": row["status"], "code": row["code"],
                                          "size": row["size"], "valid": row["status"] == "valid",
                                          "ms": float(row["ms"] or C.OCR_S_DEFAULT * 1000)}

    def images(self):
        out = []
        for n in self.rows:
            code, size = truth_from_name(n)
            if code: out.append({"name": n, "code": code, "size": size})
        return out

    def prefetch(self, name): pass
    def ready(self, name): return True
    def get(self, name, booking=None): return self.rows[name]


class AssumedOCR:
    """No saved results: assume a share p of reads is verified and correct. This is an ASSUMPTION."""
    def __init__(self, p_verified=0.80, seed=0):
        self.p, self.seed = p_verified, seed
        self.label = f"ASSUMED OCR verified rate {p_verified:.0%}"

    def prefetch(self, name): pass
    def ready(self, name): return True

    def get(self, name, booking=None):
        ok = random.Random(f"{self.seed}/{name}").random() < self.p
        return {"name": name, "status": "valid" if ok else "invalid", "valid": ok,
                "code": booking["code"] if ok else booking["code"][:-1] + str((int(booking["code"][-1]) + 1) % 10),
                "size": booking["size"] or "", "ms": C.OCR_S_DEFAULT * 1000}
