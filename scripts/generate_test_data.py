"""
generate_test_data.py — realistic synthetic punch data for a sweater factory.

The simulation is DETERMINISTIC: the same seed always produces exactly the
same punches for any given day. That means a "test upload" file for some days
overlaps the master history perfectly and dedupe works as expected.

Usage
  python scripts/generate_test_data.py                 # bootstrap master data
  python scripts/generate_test_data.py --next 7        # CSV with the next 7
                                                       # working days after the
                                                       # master history (for the
                                                       # on-screen import test)
  python scripts/generate_test_data.py --extend        # write an incoming file
                                                       # up to yesterday (nightly
                                                       # demo auto-extend)
  python scripts/generate_test_data.py --check         # print sanity stats

What is simulated (see handoff section 6):
  * ~800 active employees, 11 departments, lines, General + Night (Knitting)
  * ~15-20% annual turnover with replacements; absence + lateness ramp up
    30-60 days before resigning (attrition signal)
  * personal baselines, day-after-Friday / holiday / Eid / payday effects,
    monsoon + winter effects, short tenure, sickness runs (absent yesterday)
  * ~3% chronic group drifting upward over months
  * anomalies: buddy-punching pairs, impossible shifts, off-day punches
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (PUNCH_COLS, build_calendar, load_config, paths, read_punches,  # noqa: E402
                    shift_minutes, today_dhaka, write_punch_months)

# ---------------------------------------------------------------------------
# Static reference data
# ---------------------------------------------------------------------------
DEPARTMENTS = [  # name, headcount, lines, designations
    ("Knitting", 120, ["K1", "K2", "K3", "K4"], ["Knitting Operator", "Helper", "Supervisor"]),
    ("Linking", 200, [f"L{i}" for i in range(1, 9)], ["Linking Operator", "Helper", "Supervisor"]),
    ("Mending", 80, ["M1", "M2", "M3"], ["Mending Operator", "Helper"]),
    ("Washing", 40, ["W1", "W2"], ["Washing Operator", "Helper"]),
    ("QC", 60, ["Q1", "Q2"], ["QC Inspector", "QC Supervisor"]),
    ("Pressing", 50, ["P1", "P2"], ["Iron Man", "Helper"]),
    ("Finishing", 90, ["F1", "F2", "F3"], ["Finishing Operator", "Helper"]),
    ("Packing", 60, ["PK1", "PK2"], ["Packer", "Helper"]),
    ("Sample", 30, ["S1"], ["Sample Operator", "Sample Supervisor"]),
    ("Maintenance", 30, ["MT"], ["Mechanic", "Electrician"]),
    ("Admin", 40, ["AD"], ["Executive", "Officer", "Office Assistant"]),
]
DEVICE_OF_DEPT = {"Knitting": "D01", "Linking": "D02", "Mending": "D03", "Washing": "D04", "QC": "D03",
                  "Pressing": "D04", "Finishing": "D05", "Packing": "D05", "Sample": "D01",
                  "Maintenance": "D06", "Admin": "D06"}
FEMALE_SHARE = {"Knitting": 0.15, "Linking": 0.8, "Mending": 0.85, "Washing": 0.2, "QC": 0.6, "Pressing": 0.1,
                "Finishing": 0.7, "Packing": 0.5, "Sample": 0.5, "Maintenance": 0.02, "Admin": 0.35}
DISTRICTS = [  # name, weight
    ("Dhaka", 6), ("Gazipur", 8), ("Narayanganj", 4), ("Narsingdi", 3), ("Manikganj", 2), ("Munshiganj", 1),
    ("Mymensingh", 8), ("Jamalpur", 6), ("Sherpur", 4), ("Tangail", 6), ("Kishoreganj", 4), ("Netrokona", 3),
    ("Rangpur", 6), ("Kurigram", 5), ("Gaibandha", 5), ("Nilphamari", 3), ("Dinajpur", 3), ("Bogura", 4),
    ("Sirajganj", 4), ("Barishal", 3), ("Bhola", 3), ("Cumilla", 3), ("Noakhali", 2), ("Faridpur", 2),
]
NEAR = {"Dhaka", "Gazipur", "Narayanganj", "Narsingdi", "Manikganj", "Munshiganj"}
MALE = ["Rahim", "Karim", "Jamal", "Kamal", "Sohel", "Rubel", "Shakil", "Hasan", "Rakib", "Arif", "Faruk", "Nayeem",
        "Sabbir", "Mizan", "Rasel", "Liton", "Babul", "Jahid", "Tanvir", "Masud", "Shohag", "Alamgir", "Monir", "Habib"]
FEMALE = ["Rina", "Shirin", "Nasrin", "Shathi", "Moushumi", "Rehana", "Taslima", "Sumaiya", "Ayesha", "Fatema",
          "Rokeya", "Jesmin", "Lipi", "Shapla", "Mukta", "Popy", "Bithi", "Asma", "Halima", "Rupa", "Morjina", "Khadiza"]
LAST = ["Akter", "Begum", "Khatun", "Hossain", "Islam", "Rahman", "Ahmed", "Uddin", "Mia", "Sarker", "Mollah",
        "Sheikh", "Howlader", "Talukder", "Mondal", "Prodhan", "Biswas", "Khan", "Chowdhury", "Bhuiyan"]

# Approximate Bangladesh public holidays and factory Eid closures (edit via Import -> holiday calendar)
HOLIDAYS = [
    ("2024-12-16", "Victory Day", "public"), ("2024-12-25", "Christmas Day", "public"),
    ("2025-02-15", "Shab-e-Barat", "public"), ("2025-02-21", "Language Martyrs' Day", "public"),
    ("2025-03-26", "Independence Day", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Fitr closure", "eid:Eid al-Fitr 2025") for d in pd.date_range("2025-03-28", "2025-04-05")],
    ("2025-04-14", "Pohela Boishakh", "public"), ("2025-05-01", "May Day", "public"),
    ("2025-05-11", "Buddha Purnima", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Adha closure", "eid:Eid al-Adha 2025") for d in pd.date_range("2025-06-04", "2025-06-12")],
    ("2025-07-06", "Ashura", "public"), ("2025-08-05", "July Mass Uprising Day", "public"),
    ("2025-08-16", "Janmashtami", "public"), ("2025-09-05", "Eid-e-Miladunnabi", "public"),
    ("2025-10-01", "Durga Puja", "public"), ("2025-10-02", "Durga Puja (Bijoya Dashami)", "public"),
    ("2025-12-16", "Victory Day", "public"), ("2025-12-25", "Christmas Day", "public"),
    ("2026-02-04", "Shab-e-Barat", "public"), ("2026-02-21", "Language Martyrs' Day", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Fitr closure", "eid:Eid al-Fitr 2026") for d in pd.date_range("2026-03-17", "2026-03-25")],
    ("2026-03-26", "Independence Day", "public"),
    ("2026-04-14", "Pohela Boishakh", "public"), ("2026-05-01", "May Day / Buddha Purnima", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Adha closure", "eid:Eid al-Adha 2026") for d in pd.date_range("2026-05-24", "2026-05-31")],
    ("2026-06-25", "Ashura", "public"), ("2026-08-05", "July Mass Uprising Day", "public"),
    ("2026-08-26", "Eid-e-Miladunnabi", "public"), ("2026-09-04", "Janmashtami", "public"),
    ("2026-10-20", "Durga Puja (Bijoya Dashami)", "public"),
    ("2026-12-16", "Victory Day", "public"), ("2026-12-25", "Christmas Day", "public"),
    ("2027-01-24", "Shab-e-Barat", "public"), ("2027-02-21", "Language Martyrs' Day", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Fitr closure", "eid:Eid al-Fitr 2027") for d in pd.date_range("2027-03-06", "2027-03-14")],
    ("2027-04-14", "Pohela Boishakh", "public"), ("2027-05-01", "May Day", "public"),
    *[(d.strftime("%Y-%m-%d"), "Eid al-Adha closure", "eid:Eid al-Adha 2027") for d in pd.date_range("2027-05-14", "2027-05-21")],
    ("2027-08-05", "July Mass Uprising Day", "public"),
    ("2027-12-16", "Victory Day", "public"), ("2027-12-25", "Christmas Day", "public"),
]


def holidays_frame() -> pd.DataFrame:
    rows = []
    for d, name, t in HOLIDAYS:
        if t.startswith("eid:"):
            rows.append((d, name, "eid", t[4:]))
        else:
            rows.append((d, name, "public", ""))
    return pd.DataFrame(rows, columns=["date", "name", "type", "group"])


def logit(p):
    return np.log(p / (1 - p))


# ---------------------------------------------------------------------------
# Employees (deterministic chains of "slots": a replacement takes the same seat)
# ---------------------------------------------------------------------------
def make_employees(cfg: dict) -> pd.DataFrame:
    d = cfg["demo"]
    rng = np.random.default_rng(d["seed"])
    start = pd.Timestamp(d["start_date"])
    horizon = start + pd.Timedelta(days=365 * 4)         # fixed so ids never change
    scale = d["employees"] / sum(x[1] for x in DEPARTMENTS)
    dist_names = [x[0] for x in DISTRICTS]
    dist_w = np.array([x[1] for x in DISTRICTS], float)
    dist_w /= dist_w.sum()

    rows, eid = [], 10001
    for dept, hc, lines, desigs in DEPARTMENTS:
        n = int(round(hc * scale))
        for s in range(n):
            line = lines[s % len(lines)]
            shift = "Night" if (dept == "Knitting" and s % 5 < 2) else "General"
            # first occupant joined some time before the history starts
            join = start - pd.Timedelta(days=int(rng.integers(20, 365 * 8)))
            while join < horizon:
                female = rng.random() < FEMALE_SHARE[dept]
                first = rng.choice(FEMALE if female else MALE)
                desig = desigs[0] if rng.random() < 0.7 else rng.choice(desigs)
                # tenure: 14% are "early leavers" (< 1 year), the rest long-stay
                if rng.random() < 0.14:
                    tenure = int(rng.integers(40, 365))
                else:
                    tenure = int(rng.exponential(365 * 5.5)) + 120
                resign = join + pd.Timedelta(days=tenure)
                rows.append(dict(emp_id=f"E{eid}", name=f"{first} {rng.choice(LAST)}", department=dept, line=line,
                                 designation=desig, shift=shift, gender="F" if female else "M",
                                 join_date=join, resign_date=resign,
                                 home_district=rng.choice(dist_names, p=dist_w)))
                eid += 1
                join = resign + pd.Timedelta(days=int(rng.integers(3, 30)))
    emp = pd.DataFrame(rows)
    # keep everyone employed at some point from the history start onward
    emp = emp[emp["resign_date"] >= start].reset_index(drop=True)
    return emp


# ---------------------------------------------------------------------------
# Day-by-day simulation
# ---------------------------------------------------------------------------
def simulate(cfg: dict, end: pd.Timestamp):
    """Simulate from demo.start_date to `end`. Returns (punches df, employees, truth)."""
    d = cfg["demo"]
    seed = d["seed"]
    start = pd.Timestamp(d["start_date"])
    emp = make_employees(cfg)
    hol = holidays_frame()
    hol["date"] = pd.to_datetime(hol["date"])
    cal = build_calendar(start, end, cfg, hol)
    sh = shift_minutes(cfg)
    N = len(emp)
    rng = np.random.default_rng(seed + 1)

    # --- personal latent traits ------------------------------------------
    base = logit(np.clip(rng.beta(1.2, 42, N), 0.004, 0.3))
    high = rng.random(N) < 0.08
    base[high] += 1.0
    late_mean = rng.normal(-17, 7, N)                       # minutes vs shift start
    chronic_late = rng.random(N) < 0.08
    late_mean[chronic_late] = rng.normal(9, 5, chronic_late.sum())
    late_sd = rng.uniform(3, 8, N)
    far = ~emp["home_district"].isin(NEAR).to_numpy()
    join = emp["join_date"].to_numpy("datetime64[D]")
    resign = emp["resign_date"].to_numpy("datetime64[D]")
    shows_ramp = rng.random(N) < 0.75                       # most leavers show warning signs
    # chronic drift: ~3% of people, starting at a random point in the last 14 months
    chronic = np.zeros(N, bool)
    long_stay = (resign > np.datetime64(end + pd.Timedelta(days=120))) & (join < np.datetime64(end - pd.Timedelta(days=400)))
    cand = np.flatnonzero(long_stay)
    chronic[rng.choice(cand, size=max(1, int(0.03 * d["employees"])), replace=False)] = True
    drift_start = np.datetime64(end) - rng.integers(90, 420, N).astype("timedelta64[D]")

    # --- anomaly set-up -----------------------------------------------------
    buddy_pairs = []
    for dept in ["Linking", "Knitting", "Finishing", "Mending", "Packing", "Pressing"]:
        idx = np.flatnonzero(long_stay & (emp["department"] == dept).to_numpy() & (emp["shift"] == "General").to_numpy())
        a, b = rng.choice(idx, 2, replace=False)
        buddy_pairs.append((int(a), int(b)))
    buddy_of = {b: a for a, b in buddy_pairs}

    dept_dev = emp["department"].map(DEVICE_OF_DEPT).to_numpy()
    shift_start = emp["shift"].map(lambda s: sh[s][0]).to_numpy()
    shift_end = emp["shift"].map(lambda s: sh[s][1]).to_numpy()
    is_maint = (emp["department"] == "Maintenance").to_numpy()

    out_emp, out_dt, out_dev, out_type = [], [], [], []
    ot_approvals = []
    truth = {"buddy_pairs": [[emp.emp_id[a], emp.emp_id[b]] for a, b in buddy_pairs],
             "impossible": [], "offday_unapproved": [],
             "chronic": emp.emp_id[chronic].tolist(), "resign_ramp": []}

    prev_absent = np.zeros(N, bool)
    streak = np.zeros(N, int)
    for _, day in cal.iterrows():
        date = day["date"]
        dn = np.datetime64(date.date())
        r = np.random.default_rng([seed, int(date.toordinal())])     # per-day stream => deterministic
        active = (join <= dn) & (resign >= dn)
        if not day["is_working"]:
            # --- off-day work: maintenance with approval; a few without -------
            if day["is_off_friday"] or day["is_holiday"]:
                cands = np.flatnonzero(active & is_maint)
                if day["is_off_friday"] and date.day <= 7 and len(cands):
                    pick = r.choice(cands, min(6, len(cands)), replace=False)
                    for i in pick:
                        ot_approvals.append((emp.emp_id[i], date.strftime("%Y-%m-%d"), "Maintenance shutdown work"))
                        _add_shift(out_emp, out_dt, out_dev, out_type, emp.emp_id[i], date, 9 * 60 + r.normal(0, 5),
                                   15 * 60 + r.normal(0, 10), dept_dev[i], r)
                if r.random() < 0.3 or (day["is_off_friday"] and (date.toordinal() // 7) % 2 == 0):
                    i = int(r.choice(np.flatnonzero(active)))
                    truth["offday_unapproved"].append([emp.emp_id[i], date.strftime("%Y-%m-%d")])
                    _add_shift(out_emp, out_dt, out_dev, out_type, emp.emp_id[i], date, shift_start[i] + r.normal(10, 20),
                               shift_start[i] + 300 + r.normal(0, 30), dept_dev[i], r)
            continue

        # --- absence probability ------------------------------------------------
        z = base.copy()
        if day["after_off"]:
            z += 0.35
        if day["after_holiday"]:
            z += 0.45
        k = int(day["eid_reopen"])
        if k:
            z += np.where(far, [0, 2.6, 1.8, 0.9][k], [0, 1.3, 0.7, 0.3][k])
        if day["post_payday"]:
            z += 0.45
        if day["monsoon"]:
            z += 0.18
        if day["winter"]:
            z += 0.12
        rain = bool(day["monsoon"]) and r.random() < 0.35
        if rain:
            z += 0.25
        z += r.normal(0, 0.10)                                    # factory-wide daily shock
        tenure = (dn - join).astype(int)
        z += np.where(tenure < 180, 0.55, 0.0)
        z += np.where(prev_absent, np.where(streak >= 3, 1.0, 2.0), 0.0)
        months_drift = np.clip((dn - drift_start).astype(int) / 30.0, 0, None)
        z += np.where(chronic, np.minimum(0.16 * months_drift, 1.5), 0.0)
        days_to_resign = (resign - dn).astype(int)
        # attrition signal: rises gradually from ~60 days before the resign date
        ramp = np.where(shows_ramp & (days_to_resign <= 65), np.clip((65 - days_to_resign) / 45.0, 0, 1) ** 0.8, 0.0)
        z += 2.1 * ramp
        p = 1 / (1 + np.exp(-z))
        absent = (r.random(N) < p) & active
        # buddy punching: the "absent" partner still gets punched in by the friend
        present = active & ~absent

        # --- arrival time ---------------------------------------------------------
        offs = r.normal(late_mean + 14 * ramp + (6 if rain else 0), late_sd)
        offs += np.where(r.random(N) < 0.03, r.exponential(25, N), 0)      # occasional bad day
        offs = np.clip(offs, -55, 170)
        ot = r.choice([0, 0, 0, 60, 120], N) + r.normal(4, 6, N)
        ot = np.clip(ot, -20, 150)
        imp_today = set()
        if r.random() < 0.12:                                      # an impossible shift today
            i = int(r.choice(np.flatnonzero(present)))
            imp_today.add(i)
        for i in np.flatnonzero(present):
            if i in buddy_of and not present[buddy_of[i]]:
                continue                                           # friend absent: no punch
            in_m = shift_start[i] + offs[i]
            out_m = shift_end[i] + ot[i]
            if i in buddy_of and r.random() < 0.88:
                a = buddy_of[i]
                in_m = shift_start[a] + offs[a] + r.uniform(0, 15) / 60.0
            if i in imp_today:
                kind = r.choice(["out_before_in", "too_short", "too_long"])
                truth["impossible"].append([emp.emp_id[i], date.strftime("%Y-%m-%d"), str(kind)])
                if kind == "out_before_in":
                    _punch(out_emp, out_dt, out_dev, out_type, emp.emp_id[i], date, in_m, dept_dev[i], "IN")
                    _punch(out_emp, out_dt, out_dev, out_type, emp.emp_id[i], date, in_m - 25, dept_dev[i], "OUT")
                    continue
                out_m = in_m + (35 if kind == "too_short" else 17.5 * 60)
            missing_out = r.random() < 0.012
            _add_shift(out_emp, out_dt, out_dev, out_type, emp.emp_id[i], date, in_m, None if missing_out else out_m,
                       dept_dev[i], r)
        prev_absent = absent
        streak = np.where(absent, streak + 1, 0)

    truth["resign_ramp"] = emp.emp_id[shows_ramp].tolist()
    pun = pd.DataFrame({"emp_id": out_emp, "punch_datetime": out_dt, "device_id": out_dev, "punch_type": out_type})
    pun["punch_datetime"] = pd.to_datetime(pun["punch_datetime"]).dt.strftime("%Y-%m-%d %H:%M:%S")
    pun = pun.drop_duplicates(["emp_id", "punch_datetime"])
    return pun, emp, truth, pd.DataFrame(ot_approvals, columns=["emp_id", "date", "reason"]), hol


def _punch(e, dt, dv, ty, emp_id, date, minutes, dev, typ):
    e.append(emp_id)
    dt.append(date + pd.Timedelta(seconds=int(round(minutes * 60))))
    dv.append(dev)
    ty.append(typ)


def _add_shift(e, dt, dv, ty, emp_id, date, in_m, out_m, dev, r):
    blank = r.random() < 0.15        # some devices do not record IN/OUT
    _punch(e, dt, dv, ty, emp_id, date, in_m, dev, "" if blank else "IN")
    if out_m is not None:
        _punch(e, dt, dv, ty, emp_id, date, out_m, dev, "" if blank else "OUT")


# ---------------------------------------------------------------------------
# Output modes
# ---------------------------------------------------------------------------
def working_days_back(cfg, end, n):
    hol = holidays_frame()
    hol["date"] = pd.to_datetime(hol["date"])
    cal = build_calendar(end - pd.Timedelta(days=n * 2 + 30), end, cfg, hol)
    wd = cal.loc[cal["is_working"], "date"]
    return wd.iloc[-n - 1] if n else end


def master_employee_view(emp: pd.DataFrame, data_end: pd.Timestamp, known_until: pd.Timestamp) -> pd.DataFrame:
    """What HR would have in the employee master: people who joined by `known_until`,
    resign date only if it has already happened by `data_end`."""
    e = emp[emp["join_date"] <= known_until].copy()
    e["resign_date"] = np.where(e["resign_date"] <= data_end, e["resign_date"].dt.strftime("%Y-%m-%d"), "")
    e["join_date"] = e["join_date"].dt.strftime("%Y-%m-%d")
    return e[["emp_id", "name", "department", "line", "designation", "shift", "gender", "join_date", "resign_date",
              "home_district"]]


def bootstrap(cfg):
    yesterday = today_dhaka() - pd.Timedelta(days=1)
    end = working_days_back(cfg, yesterday, int(cfg["demo"].get("holdback_working_days", 0)))
    print(f"Generating synthetic history {cfg['demo']['start_date']} -> {end.date()} ...")
    pun, emp, truth, ota, hol = simulate(cfg, end)
    paths.master.mkdir(parents=True, exist_ok=True)
    write_punch_months(pun)
    master_employee_view(emp, end, yesterday).to_csv(paths.employees, index=False)
    hol.assign(date=hol["date"].dt.strftime("%Y-%m-%d")).to_csv(paths.holidays, index=False)
    ota.to_csv(paths.ot_approvals, index=False)
    with open(paths.demo_truth, "w") as f:
        json.dump(truth, f)
    print(f"  {len(pun):,} punches, {len(emp):,} employees in simulation, master end {end.date()}")


def next_file(cfg, n_days: int | None, out_dir: Path) -> Path | None:
    """Punches for the working days after the master history (never past yesterday).
    Rows already in the master are left out, so the file contains only new punches."""
    from common import data_end_date
    existing = read_punches()
    last_work = data_end_date(existing)
    yesterday = today_dhaka() - pd.Timedelta(days=1)
    if last_work is None:
        print("No master history yet — run without arguments first.")
        return None
    hol = holidays_frame()
    hol["date"] = pd.to_datetime(hol["date"])
    cal = build_calendar(last_work + pd.Timedelta(days=1), max(yesterday, last_work + pd.Timedelta(days=1)), cfg, hol)
    work = cal.loc[cal["is_working"] & (cal["date"] <= yesterday), "date"]
    if n_days:
        work = work.iloc[:n_days]
    if work.empty:
        print("Master history already reaches yesterday — nothing new to generate.")
        return None
    end = work.iloc[-1]
    pun, *_ = simulate(cfg, end)
    pun = pun[pun["punch_datetime"] >= (last_work + pd.Timedelta(days=1)).strftime("%Y-%m-%d")]
    key = existing["emp_id"] + "|" + existing["punch_datetime"]
    pun = pun[~(pun["emp_id"] + "|" + pun["punch_datetime"]).isin(set(key))]
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / f"punch_test_{work.iloc[0]:%Y%m%d}_{end:%Y%m%d}.csv"
    pun[PUNCH_COLS].to_csv(f, index=False)
    print(f"Wrote {f} ({len(pun):,} punches, {work.iloc[0].date()} -> {end.date()})")
    return f


def check():
    """Print sanity statistics of the derived attendance."""
    from ingest import derive_attendance
    cfg = load_config()
    att = derive_attendance(cfg)
    a = att[att["active"]]
    print(f"Overall absence rate: {a['absent'].mean():.1%}  (rows {len(a):,})")
    print("\nBy work-week day:")
    names = ["Sat", "Sun", "Mon", "Tue", "Wed", "Thu"]
    for k, v in a.groupby("dow")["absent"].mean().items():
        print(f"  {names[int(k)]}: {v:.1%}")
    print("\nAfter Eid reopening (day k):")
    for k, v in a.groupby("eid_reopen")["absent"].mean().items():
        print(f"  day {k}: {v:.1%}")
    print(f"\nPost-payday (1-3 days): {a[a.post_payday]['absent'].mean():.1%} vs other {a[~a.post_payday]['absent'].mean():.1%}")
    print(f"Monsoon: {a[a.monsoon]['absent'].mean():.1%}  other: {a[~a.monsoon]['absent'].mean():.1%}")
    pres = a[~a["absent"]]
    print(f"Late rate (present days): {pres['late'].mean():.1%}")
    e = pd.read_csv(paths.employees, dtype=str, keep_default_na=False)
    res = e[e.resign_date != ""]
    years = (a["date"].max() - a["date"].min()).days / 365
    print(f"Resignations: {len(res)} over {years:.1f} years -> {len(res) / years / a.groupby('date').size().mean():.1%} annual turnover")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--next", type=int, metavar="N", help="write a test upload CSV with the next N working days")
    ap.add_argument("--extend", action="store_true", help="write data/incoming file up to yesterday")
    ap.add_argument("--check", action="store_true", help="print sanity statistics")
    ap.add_argument("--out", default=".", help="output folder for --next (default: current folder)")
    a = ap.parse_args()
    cfg = load_config()
    if a.check:
        check()
    elif a.next:
        next_file(cfg, a.next, Path(a.out))
    elif a.extend:
        next_file(cfg, None, paths.incoming)
    else:
        bootstrap(cfg)
