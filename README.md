# A Real-Time Depot Traffic Management System with OCR-Enabled Entry Recognition and Constraint-Based Gate Scheduling

The system reads container numbers at the depot gate, checks them, and assigns each truck to a loading lane in real time. A digital twin of the depot predicts congestion and compares the system against the current manual process.

## Objectives and results

| Objective | Method | Result |
|---|---|---|
| I. Read ISO 6346 container numbers from gate images (target ≥ 80%) | YOLO26 → Real-ESRGAN → GLM-OCR → ISO 6346 check digit | **91.8%** end-to-end accuracy (696 test images) |
| II. Assign trucks to loading lanes with no conflicts | Redis (live depot state) + OR-Tools MILP (rolling horizon) | **0 conflicts**, 91.9% of plans optimal within 0.5 s |
| III. Predict congestion and cut congestion delay by ≥ 25% | SimPy digital twin + Streamlit dashboard | **30.6%** cut in arrival → loading start (30 simulated days) |

## Repository contents

| File / folder | What it is |
|---|---|
| `fyp_train_yolo26.ipynb` | Trains the YOLO26s detector (container code + size code) |
| `fyp_train_yolov8.ipynb` | Trains YOLOv8s under the same settings, for comparison |
| `FYP_OCR_Result.ipynb` | Objective I evaluation: full pipeline on the test set, YOLOv8 vs YOLO26, booking check, robustness test |
| `FYP_live_demo_server.ipynb` | Runs the OCR pipeline on Colab as a WebSocket server (via ngrok) for the live demo |
| `depot_twin/` | Objectives II and III: scheduler, digital twin, dashboard, experiment and tests |

### Inside `depot_twin/`

| File | What it is |
|---|---|
| `config.py` | All depot settings (lanes, arrival rates, process times, scheduler weights) |
| `scheduler.py` | MILP lane assignment with OR-Tools, plus the plan checker |
| `twin.py` | SimPy model of the depot and the 60-minute congestion prediction |
| `run_live.py` | Live demo: twin in real time + Redis + WebSocket to the OCR server |
| `dashboard.py`, `yard_view.html` | Streamlit operator dashboard and live yard view |
| `experiment.py` | Baseline vs OCR only vs OCR + MILP on the same simulated days |
| `show_results.py` | Prints the result table from `experiment_results.csv` |
| `pipeline_stats.py` | OCR pipeline statistics from `ocr_results.csv` |
| `test_system.ipynb` | Unit, integration and system tests (16 / 16 pass) |
| `ocr_results.csv` | OCR results of the 696 test images (from `FYP_OCR_Result.ipynb`) |
| `experiment_results.csv` | 30-day experiment results |
| `mock_ocr_server.py` | Fake OCR server for testing without Colab |

## Setup

```bash
cd depot_twin
pip install -r requirements.txt
docker run -d -p 6379:6379 redis      # Redis, using Docker Desktop
```

## Live demo

1. **Colab:** open `FYP_live_demo_server.ipynb`, add your ngrok token as a Colab Secret named `NGROK_AUTHTOKEN`, and run all cells. The last cell prints a command with a `wss://` address.
2. **Terminal 1:** start Redis (see Setup).
3. **Terminal 2:** run the printed command, for example
   ```bash
   py run_live.py --ocr wss://<your-address>.ngrok-free.app
   ```
4. **Terminal 3:**
   ```bash
   streamlit run dashboard.py
   ```

Without Colab: `py mock_ocr_server.py`, then `py run_live.py --ocr ws://localhost:8766`.

## Reproduce the results

```bash
py experiment.py --ocr-csv ocr_results.csv --days 30   # 30-day experiment, saves experiment_results.csv
py show_results.py                                      # result table for normal traffic (1.0x)
py show_results.py --demand 1.2                         # busy day
```

Run `test_system.ipynb` for the automated tests.

## Dataset
https://drive.google.com/drive/folders/13LpHEeFExmDJnw_U9peqLR-8uAAUMEzi?usp=sharing 
