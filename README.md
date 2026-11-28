# Absentee AI — Workforce Absence Prediction

A free web app for factory management (COO, production heads, HR) that predicts absence-related outcomes for a garment/sweater factory, shows how accurate past predictions were, and lets an admin import new biometric punch data from the screen. After every import the models retrain automatically.

- **Hosting:** GitHub Pages (the app) + GitHub Actions (training). No server, no paid service.
- **Stack:** Python (pandas, numpy, scikit-learn, PyYAML) for data and models; plain HTML/CSS/JavaScript for the app; Chart.js from a CDN.
- **Data:** synthetic test data for now (fake names). Real biometric exports later through the Import screen.

New here? Follow **[SETUP_GUIDE.md](SETUP_GUIDE.md)** step by step.

---

## The 8 predictions

| # | Prediction | Level | Method | Backtest (test data) |
|---|---|---|---|---|
| 1 | Headcount forecast | line, next 7 working days | gradient-boosting regressor on absence rate (lags ≥ 7 days) | present headcount within ±4.0% per line |
| 2 | Individual absence risk | person, next working day | gradient-boosting classifier | 39% of the top 50 really absent (base 6%), AUC 0.81 |
| 3 | Late arrival risk | person + line, next working day | gradient-boosting classifier | AUC 0.88 |
| 4 | Chronic absentee alert | person | 30/90/180-day rates, absence spells, 6-month slope | 80% of flags confirmed in the next 30 days |
| 5 | Attrition early warning | person, next 60 days | classifier on snapshots every 10 working days | 38% of leavers in the top-10% list, AUC 0.67 |
| 6 | Eid / holiday return | department, day 1/2/3 after reopening | classifier on past Eid reopenings | ±4.5 percentage points (vs ±6.2 naive) |
| 7 | Overtime need | line, next 7 days | expected absent × 8 h × coverage factor | ±5 h per line per day |
| 8 | Punch anomalies | person / pair | rules + IsolationForest | demo check: 6/6 buddy pairs, all impossible shifts |

Every model is **backtested**: trained without the last 30 working days, then tested on them. The result is shown in plain words on the *Model accuracy* screen. The live predictions come from a retrain on all the data. Every flagged person has a plain-language reason, for example *"Absent 4 of last 10 days; pattern rises after payday"*.

## How it works

```
Import screen (browser) ──PUT──▶ data/incoming/punch_YYYYMMDD_HHMMSS.csv
                                        │ push triggers the workflow
                                        ▼
GitHub Action: ingest (validate, merge, dedupe) → features → 8 models + backtests
               → docs/data/*.json → move file to data/processed/ → commit → publish Pages
                                        ▼
App (docs/index.html) reads docs/data/*.json
```

The same workflow also runs **every night at 00:00 Dhaka time**, so forecasts roll forward even without uploads, and it can be started by hand (Actions → *Retrain and publish* → *Run workflow*).

## Repository layout

```
absentee-ai/
├─ config.yaml                 factory settings (shifts, late threshold, payday, OT factor, ...)
├─ requirements.txt
├─ scripts/
│  ├─ common.py                config, calendar (Fri off, holidays, payday, Eid reopen), storage
│  ├─ generate_test_data.py    synthetic data (+ --next N test upload file, --check stats)
│  ├─ ingest.py                validate + merge + dedupe incoming files; daily attendance
│  ├─ features.py              shared feature engineering (employee × working-day matrices)
│  ├─ train_predict.py         all 8 models + backtests + JSON export
│  └─ run_pipeline.py          what the Action runs: bootstrap → ingest → train → export
├─ data/
│  ├─ master/punches/YYYY-MM.csv.gz   full deduplicated punch history, one file per month
│  ├─ master/employees.csv            employee master
│  ├─ master/holidays.csv             holidays; type "eid" marks a long factory closure
│  ├─ master/ot_approvals.csv         approved off-day work (emp_id, date, reason)
│  ├─ incoming/  processed/  rejected/
├─ docs/                        GitHub Pages site
│  ├─ index.html  app.js  styles.css
│  └─ data/*.json               outputs read by the app
└─ .github/workflows/pipeline.yml
```

## Run it on your own PC (optional)

```bash
pip install -r requirements.txt
python scripts/run_pipeline.py                 # first run creates the test data
python scripts/generate_test_data.py --check   # absence by weekday, after Eid, after payday
python scripts/generate_test_data.py --next 7  # CSV with the next 7 working days to test the import
cd docs && python -m http.server 8000          # open http://localhost:8000
```

## File formats for import

| Type | Required columns | Optional |
|---|---|---|
| Punch log | `emp_id`, `punch_datetime` (or a date column + a time column) | `device_id`, `punch_type` (IN/OUT) |
| Employee master | `emp_id`, `department`, `join_date` | `name, line, designation, shift, gender, resign_date, home_district` |
| Holiday calendar | `date`, `name` | `type` (`public` or `eid`), `group` (e.g. `Eid al-Fitr 2027`) |

The Import screen lets you match differently named columns (e.g. *Card No* → emp_id), remembers your choice, accepts `.csv` and `.xlsx`, and converts everything to the standard format before uploading. The server checks every file again: missing columns or more than 20% bad rows means the file is **rejected** and the reason appears in the import log. Punches are de-duplicated on `(emp_id, punch_datetime)`, so uploading overlapping data is safe.

## Switching to real data

1. Upload the real **employee master** and **holiday calendar** first (Import screen → type), then the punch export.
2. In `config.yaml` set `demo.enabled: false`, check the shift times, late threshold and payday rule.
3. Delete the test history: `data/master/punches/*`, `data/master/_demo_truth.json`, then upload the real exports (several months at least; 12+ months is best so Eid patterns can be learned).
4. ⚠ **A free GitHub Pages site is public.** Before using real employee names, move to a private setup (company server, or a paid private Pages plan). See section 13 of the handoff.

## Changes from the handoff (and why)

- **Punch history is stored per month** (`data/master/punches/2026-11.csv.gz`) instead of one `punches.csv.gz`. A daily import only rewrites one small file, so the repository does not grow by ~5 MB on every import.
- **Pages is published by the workflow itself** (Settings → Pages → Source: *GitHub Actions*), not "deploy from branch". Commits made by the workflow carry `[skip ci]`, which would also block a branch-based Pages build. This way the site is live the moment the run finishes, and the Import screen's "Retraining…" status means the new numbers are online when it says done.
- **PyYAML** is added to `requirements.txt` to read `config.yaml`. It is tiny and free.
- **`ot_approvals.csv`** was added so off-day punches with approved overtime are not flagged as anomalies.
- **Test data holds back the last 7 working days**, so the import can be tested right away with a ready-made file (`demo.holdback_working_days`). Set `demo.auto_extend: true` if you want the demo to add synthetic days by itself every night.
- **Required headcount** defaults to 92% of active people on each line (`default_required_ratio`); set exact numbers per line under `required_headcount`.
