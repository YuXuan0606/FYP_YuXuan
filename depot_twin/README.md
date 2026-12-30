# Depot digital twin (FYP objectives 2 and 3)

| File | What it is |
|---|---|
| `config.py` | Every depot assumption (lanes, arrival rates, process times, scheduler weights). Edit here. |
| `scheduler.py` | **Objective 2.** Reads depot state from Redis, solves a rolling-horizon MILP with OR-Tools, writes the plan back. |
| `twin.py` | **Objective 3.** SimPy model of the depot: Stage 1 (OCR check) -> Stage 2 (lane assignment), plus the what-if prediction. |
| `experiment.py` | Baseline vs smart system on the same simulated days. Gives the numbers for the 25% target. |
| `run_live.py` | The live demo engine: SimPy in real time + WebSocket to the OCR pipeline + Redis. |
| `dashboard.py`, `yard_view.html` | Streamlit operator dashboard with the live yard picture. |
| `mock_ocr_server.py` | Fake OCR server for testing without Colab. Not for report numbers. |

## Setup (once)

    pip install -r requirements.txt

Redis: on Windows the easiest is Docker Desktop, then `docker run -d -p 6379:6379 redis`.
(Alternatives: Memurai, or `sudo apt install redis-server` inside WSL. Mac: `brew install redis`.)

## Live demo

1. **Colab**: open `Fyp_latest_with_server.ipynb`, run all cells up to section 6, then section 8.
   It prints a line like `python run_live.py --ocr wss://xxxx.trycloudflare.com`. Leave the notebook open.
2. **Laptop, terminal 1**: start Redis (see above).
3. **Laptop, terminal 2**: paste the line from Colab, e.g. `python run_live.py --ocr wss://xxxx.trycloudflare.com`
   Useful options: `--start 08:55` (jump to the morning peak), `--speed 6`, `--policy baseline` (manual check + FIFO, shortest lane queue), `--policy blind` (worst case: next lane in turn).
4. **Laptop, terminal 3**: `streamlit run dashboard.py`

Each truck is one random test image. When it reaches a gate camera the image is sent through your real
YOLO -> Real-ESRGAN -> GLM-OCR pipeline. Check digit correct and booking found: Stage 2 gives it a lane.
Otherwise a red alert names the gate and a worker rechecks it. If the pipeline is slower than the
simulation, the simulated clock waits for it.

No Colab at hand? `python mock_ocr_server.py` then `python run_live.py --ocr ws://localhost:8766`.

## Results for the report

    python experiment.py --ocr-csv ocr_results.csv      # ocr_results.csv comes from notebook section 7
    python experiment.py                                # without the CSV: ASSUMES 80% verified reads

Prints mean queueing time (congestion delay), turnaround time, the reduction against the baseline,
and the constraint compliance rate, and saves `experiment_results.csv`.
