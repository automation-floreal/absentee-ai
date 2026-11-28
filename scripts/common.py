"""
common.py — shared helpers used by every script.

  * load_config()        read config.yaml
  * paths                where every file lives
  * build_calendar()     one row per calendar date with working-day flags,
                         payday, Eid reopening, season features
  * read/write punches   the master punch history is stored as one gzip CSV
                         per month (data/master/punches/YYYY-MM.csv.gz) so a
                         daily import only rewrites one small file and the repo
                         stays small.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parent.parent


class paths:
    config = ROOT / "config.yaml"
    master = ROOT / "data" / "master"
    punches_dir = ROOT / "data" / "master" / "punches"
    employees = ROOT / "data" / "master" / "employees.csv"
    holidays = ROOT / "data" / "master" / "holidays.csv"
    ot_approvals = ROOT / "data" / "master" / "ot_approvals.csv"
    demo_truth = ROOT / "data" / "master" / "_demo_truth.json"
    incoming = ROOT / "data" / "incoming"
    processed = ROOT / "data" / "processed"
    rejected = ROOT / "data" / "rejected"
    out = ROOT / "docs" / "data"


PUNCH_COLS = ["emp_id", "punch_datetime", "device_id", "punch_type"]
DHAKA = timezone(timedelta(hours=6))


def load_config() -> dict:
    with open(paths.config, encoding="utf-8") as f:
        return yaml.safe_load(f)


def now_dhaka() -> datetime:
    return datetime.now(DHAKA).replace(tzinfo=None)


def today_dhaka() -> pd.Timestamp:
    return pd.Timestamp(now_dhaka().date())


def write_json(name: str, obj) -> None:
    """Write a compact JSON file into docs/data (NaN -> null)."""
    paths.out.mkdir(parents=True, exist_ok=True)

    def clean(o):
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [clean(v) for v in o]
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating, float)):
            return None if not np.isfinite(o) else round(float(o), 4)
        if isinstance(o, (pd.Timestamp, datetime)):
            return o.strftime("%Y-%m-%d")
        if isinstance(o, np.bool_):
            return bool(o)
        return o

    with open(paths.out / name, "w", encoding="utf-8") as f:
        json.dump(clean(obj), f, separators=(",", ":"), ensure_ascii=False)


def read_json(path: Path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Shifts
# ---------------------------------------------------------------------------
def shift_minutes(cfg: dict) -> dict:
    """{shift_name: (start_min, end_min, break_min)} with end possibly > 1440."""
    out = {}
    for name, s in cfg["shifts"].items():
        h, m = map(int, s["start"].split(":"))
        start = h * 60 + m
        h, m = map(int, s["end"].split(":"))
        end = h * 60 + m
        if end <= start:
            end += 1440  # crosses midnight
        out[name] = (start, end, int(s.get("break_minutes", 0)))
    return out


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def load_holidays() -> pd.DataFrame:
    if not paths.holidays.exists():
        return pd.DataFrame(columns=["date", "name", "type", "group"])
    h = pd.read_csv(paths.holidays, dtype=str).fillna("")
    h["date"] = pd.to_datetime(h["date"])
    for c in ["name", "type", "group"]:
        if c not in h:
            h[c] = ""
    return h


def build_calendar(start, end, cfg: dict, holidays: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per calendar date between start and end (inclusive).

    Columns: date, is_working, is_off_friday, is_holiday, holiday_name,
    holiday_group, wd_index (running working-day number), dow (0=Sat..5=Thu),
    after_off (first working day after a non-working day), after_holiday,
    off_len (number of non-working days just before this working day),
    eid_reopen (1/2/3 = k-th working day after a long closure, else 0),
    is_payday, days_since_payday, post_payday (1 if 1-3 working days after
    payday), month, monsoon, winter.
    """
    if holidays is None:
        holidays = load_holidays()
    off_dow = WEEKDAYS.index(cfg.get("weekly_off_day", "Friday"))
    dates = pd.date_range(pd.Timestamp(start) - pd.Timedelta(days=40), pd.Timestamp(end) + pd.Timedelta(days=5))
    cal = pd.DataFrame({"date": dates})
    cal["is_off_friday"] = cal["date"].dt.dayofweek == off_dow
    hol = holidays.drop_duplicates("date").set_index("date")
    cal["is_holiday"] = cal["date"].isin(hol.index)
    cal["holiday_name"] = cal["date"].map(hol["name"]).fillna("") if len(hol) else ""
    cal["holiday_group"] = cal["date"].map(hol["group"]).fillna("") if len(hol) else ""
    cal["holiday_type"] = cal["date"].map(hol["type"]).fillna("") if len(hol) else ""
    cal["is_working"] = ~(cal["is_off_friday"] | cal["is_holiday"])
    cal["wd_index"] = cal["is_working"].cumsum()

    # day of week in work-week order: Saturday=0 ... Thursday=5 (Friday=6)
    cal["dow"] = (cal["date"].dt.dayofweek - (off_dow + 1)) % 7

    # length of the non-working run immediately before each date
    off_len, run, had_hol, last_group = [], 0, [], []
    hol_in_run, grp = False, ""
    eid_reopen, k_after, eid_grp_run = [], 0, ""
    for w, h, g, t in zip(cal["is_working"], cal["is_holiday"], cal["holiday_group"], cal["holiday_type"]):
        if w:
            off_len.append(run)
            had_hol.append(hol_in_run)
            if run >= 4 and grp:               # long closure just ended
                k_after, eid_grp_run = 1, grp
            elif k_after:
                k_after += 1
            eid_reopen.append(k_after if 1 <= k_after <= 3 else 0)
            last_group.append(eid_grp_run if 1 <= k_after <= 3 else "")
            if k_after > 3:
                k_after = 0
            run, hol_in_run, grp = 0, False, ""
        else:
            off_len.append(0)
            had_hol.append(False)
            eid_reopen.append(0)
            last_group.append("")
            run += 1
            hol_in_run = hol_in_run or bool(h)
            if t == "eid" and g:
                grp = g
    cal["off_len"] = off_len
    cal["after_off"] = cal["is_working"] & (cal["off_len"] > 0)
    cal["after_holiday"] = cal["is_working"] & np.array(had_hol)
    cal["eid_reopen"] = eid_reopen
    cal["reopen_group"] = last_group

    # payday = Nth working day of the month
    n = int(cfg.get("payday_working_day", 7))
    cal["ym"] = cal["date"].dt.to_period("M")
    wrank = cal[cal["is_working"]].groupby("ym").cumcount() + 1
    cal["is_payday"] = False
    cal.loc[wrank[wrank == n].index, "is_payday"] = True
    last_pay, dsp = None, []
    for w, p, idx in zip(cal["is_working"], cal["is_payday"], cal["wd_index"]):
        if p:
            last_pay = idx
        dsp.append(idx - last_pay if (last_pay is not None) else 30)
    cal["days_since_payday"] = np.minimum(dsp, 30)
    cal["post_payday"] = cal["is_working"] & cal["days_since_payday"].between(1, 3)
    cal["month"] = cal["date"].dt.month
    cal["monsoon"] = cal["month"].isin([6, 7, 8, 9])
    cal["winter"] = cal["month"].isin([12, 1])
    cal = cal[(cal["date"] >= pd.Timestamp(start)) & (cal["date"] <= pd.Timestamp(end))]
    return cal.drop(columns=["ym"]).reset_index(drop=True)


def next_working_days(after, n: int, cfg: dict, holidays=None) -> list:
    """The next n working dates strictly after `after`."""
    cal = build_calendar(pd.Timestamp(after) + pd.Timedelta(days=1), pd.Timestamp(after) + pd.Timedelta(days=n * 3 + 20), cfg, holidays)
    return list(cal.loc[cal["is_working"], "date"].iloc[:n])


# ---------------------------------------------------------------------------
# Punch storage (monthly partitions)
# ---------------------------------------------------------------------------
def read_punches() -> pd.DataFrame:
    files = sorted(paths.punches_dir.glob("*.csv.gz"))
    if not files:
        return pd.DataFrame(columns=PUNCH_COLS)
    df = pd.concat([pd.read_csv(f, dtype=str, keep_default_na=False) for f in files], ignore_index=True)
    return df[PUNCH_COLS]


def write_punch_months(df: pd.DataFrame, months: set[str] | None = None) -> None:
    """Write punches grouped by month. Only the given months are rewritten."""
    paths.punches_dir.mkdir(parents=True, exist_ok=True)
    df = df.copy()
    df["_m"] = df["punch_datetime"].str[:7]
    for m, part in df.groupby("_m"):
        if months is not None and m not in months:
            continue
        part = part.drop(columns="_m").sort_values(["punch_datetime", "emp_id"])
        # mtime=0 keeps the gzip bytes identical for identical data (no noisy commits)
        import gzip
        with gzip.GzipFile(paths.punches_dir / f"{m}.csv.gz", "wb", mtime=0) as gz:
            gz.write(part.to_csv(index=False).encode("utf-8"))


def load_employees() -> pd.DataFrame:
    e = pd.read_csv(paths.employees, dtype=str, keep_default_na=False)
    e["join_date"] = pd.to_datetime(e["join_date"], errors="coerce")
    e["resign_date"] = pd.to_datetime(e["resign_date"].replace("", None), errors="coerce")
    return e


def data_end_date(punches: pd.DataFrame):
    """Last calendar date that looks like a full working day of punches
    (at least 25% of the typical daily number of people). Off-day overtime and
    night-shift OUT punches the next morning do not count."""
    if punches is None or len(punches) == 0:
        return None
    d = punches["punch_datetime"].str[:10]
    per_day = punches.assign(d=d).groupby("d")["emp_id"].nunique()
    full = per_day[per_day >= 0.25 * per_day.median()]
    return pd.Timestamp(full.index.max()) if len(full) else None
