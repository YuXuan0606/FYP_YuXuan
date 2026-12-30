"""All depot assumptions in one place. Times are in SECONDS unless the name says otherwise.

These numbers are ASSUMPTIONS (no real depot data yet). Replace them with real
figures from Infinity Logistics when you have them, then re-run experiment.py.
"""

# ── layout ───────────────────────────────────────────────────────────────────
N_GATES = 3                      # entry gates, each with one OCR camera
LANES = [                        # yard service lanes (loading bays)
    {"id": "L1", "type": "20"},  # 20 ft containers only
    {"id": "L2", "type": "20"},
    {"id": "L3", "type": "40"},  # 40/45 ft containers only
    {"id": "L4", "type": "40"},
    {"id": "L5", "type": "40"},
    {"id": "L6", "type": "ANY"}, # 20/40 ft lanes; trucks with no size printed can only use these
    {"id": "L7", "type": "ANY"},
    {"id": "L8", "type": "ANY"},
]
YARD_CAP = 16                    # trucks that fit inside the yard (8 serving + 8 waiting)
N_RECHECK_WORKERS = 2            # workers who answer "manual check" alerts (smart system)

# ── working day ──────────────────────────────────────────────────────────────
DAY_START = 8 * 3600             # first arrivals 08:00
# expected truck arrivals per hour, 08:00 .. 18:00 (morning + evening peak)
ARRIVALS_PER_HOUR = [30, 48, 52, 40, 30, 28, 36, 50, 48, 30]
P_ON_TIME, P_EARLY = 0.75, 0.15  # rest arrive late (outside their 1-hour appointment window)
P_CRITICAL = 0.10                # share of critical cargo

# ── process times ────────────────────────────────────────────────────────────
MANUAL_CHECK = (45, 90, 180)     # baseline: clerk reads + types the code, looks up the booking, picks a lane (min, mode, max)
RECHECK = (60, 100, 200)         # smart: worker walks to the gate and does the same check for one failed read
CAMERA_S = 5                     # truck stops in front of the camera
OCR_S_DEFAULT = 4.0              # OCR time when no measured value is available
PAPERWORK_S = 20                 # barrier opens, slip printed
TRAVEL_GATE_PARK = 30
TRAVEL_PARK_LANE = 90
TRAVEL_GATE_LANE = 120           # = gate->park + park->lane, so both systems drive the same distance
TRAVEL_LANE_EXIT = 90
SERVICE = {"20": (300, 420, 720), "40": (360, 540, 900)}   # loading/unloading at the lane
MEAN_SERVICE = {k: sum(v) / 3 for k, v in SERVICE.items()}  # triangular mean, used for planning
MEAN_SERVICE["ANY"] = MEAN_SERVICE["40"]   # size not read: plan with the longer (40 ft) time

# ── scheduler (objective 2) ──────────────────────────────────────────────────
SOLVER = "SCIP"                  # OR-Tools MILP backend
SOLVER_TIME_LIMIT_MS = 500
HORIZON_TRUCKS = 8               # rolling horizon: trucks optimised per solve
POSITIONS = 2                    # queue positions planned per lane
HORIZON_S = 3600
MAX_WAIT_S = 30 * 60             # dwell limit: a verified truck should start within 30 min
W_CRITICAL, W_ON_TIME = 5, 2     # weights: critical cargo and on-time appointments go first
OVER_PENALTY = 10                # cost per second over the dwell limit

# ── digital twin prediction (objective 3) ────────────────────────────────────
FORECAST_EVERY_S = 300           # re-run the what-if every 5 simulated minutes
FORECAST_AHEAD_S = 3600          # look 60 minutes ahead
JAM_THRESHOLD = 12               # warn when this many trucks are predicted to be waiting
