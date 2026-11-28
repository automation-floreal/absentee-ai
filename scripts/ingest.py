"""
ingest.py — validate and merge new files from data/incoming/ into the master.

File types (by file name prefix):
  punch_*.csv       punch log: emp_id, punch_datetime[, device_id, punch_type]
  employees_*.csv   employee master (rows are added/updated by emp_id)
  holidays_*.csv    holiday calendar: date, name[, type, group]
                    type = "eid" marks a long factory closure; group names it
                    e.g. "Eid al-Fitr 2027"

Rules ("never trust the browser"):
  * required columns must exist, otherwise the file is REJECTED
  * rows with an unreadable date, empty emp_id or a future date are dropped;
    if more than 20% of rows are bad, the whole file is REJECTED
  * punches are de-duplicated on (emp_id, punch_datetime), so uploading the
    same or overlapping data twice is safe
  * accepted files move to data/processed/, rejected files to data/rejected/;
    every outcome is written to docs/data/import_log.json

derive_attendance() turns raw punches into one row per employee per working
day: present/absent, first IN, last OUT, minutes late, worked hours.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (PUNCH_COLS, build_calendar, data_end_date, load_config, load_employees,  # noqa: E402
                    load_holidays, now_dhaka, paths, read_json, read_punches, shift_minutes, write_json,
                    write_punch_months)

MAX_BAD_SHARE = 0.20
EMP_COLS = ["emp_id", "name", "department", "line", "designation", "shift", "gender", "join_date", "resign_date",
            "home_district"]


def _read_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding_errors="replace")
    df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]
    df = df.apply(lambda s: s.str.strip())
    return df[(df != "").any(axis=1)]          # drop fully empty rows


def parse_datetimes(s: pd.Series) -> pd.Series:
    """Accept the standard 'YYYY-MM-DD HH:MM:SS' and common biometric formats."""
    out = pd.to_datetime(s, format="%Y-%m-%d %H:%M:%S", errors="coerce")
    miss = out.isna() & (s != "")
    if miss.any():
        out[miss] = pd.to_datetime(s[miss], errors="coerce", dayfirst=True, format="mixed")
    return out


# ---------------------------------------------------------------------------
def ingest_punch_file(path: Path, master: pd.DataFrame, known_emp: set) -> tuple[pd.DataFrame, dict]:
    df = _read_csv(path)
    log = {"file": path.name, "type": "punches", "rows_in_file": int(len(df))}
    missing = [c for c in ["emp_id", "punch_datetime"] if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}. Found: {', '.join(df.columns)}")
    if df.empty:
        raise ValueError("The file has no data rows.")
    for c in ["device_id", "punch_type"]:
        if c not in df:
            df[c] = ""
    df["punch_type"] = df["punch_type"].str.upper().replace({"I": "IN", "O": "OUT", "CHECK-IN": "IN",
                                                               "CHECK-OUT": "OUT", "C/IN": "IN", "C/OUT": "OUT"})
    df.loc[~df["punch_type"].isin(["IN", "OUT"]), "punch_type"] = ""
    dt = parse_datetimes(df["punch_datetime"])
    bad_date = dt.isna()
    future = dt > pd.Timestamp(now_dhaka())
    no_emp = df["emp_id"] == ""
    bad = bad_date | future | no_emp
    log.update(bad_dates=int(bad_date.sum()), future_dates=int(future.sum()), empty_emp_id=int(no_emp.sum()))
    if bad.mean() > MAX_BAD_SHARE:
        raise ValueError(f"{bad.mean():.0%} of rows are invalid (unreadable date {int(bad_date.sum())}, "
                         f"future date {int(future.sum())}, empty emp_id {int(no_emp.sum())}). "
                         f"Limit is {MAX_BAD_SHARE:.0%}.")
    df = df[~bad].copy()
    df["punch_datetime"] = dt[~bad].dt.strftime("%Y-%m-%d %H:%M:%S")
    df = df[PUNCH_COLS]
    unknown = sorted(set(df["emp_id"]) - known_emp)
    before = len(master)
    merged = pd.concat([master, df], ignore_index=True).drop_duplicates(["emp_id", "punch_datetime"], keep="first")
    added = len(merged) - before
    log.update(rows_valid=int(len(df)), rows_added=int(added), duplicates_skipped=int(len(df) - added),
               date_from=df["punch_datetime"].min()[:10], date_to=df["punch_datetime"].max()[:10],
               unique_employees=int(df["emp_id"].nunique()),
               unknown_emp_ids=len(unknown), unknown_examples=unknown[:5])
    log["_months"] = sorted(set(df["punch_datetime"].str[:7]))
    return merged, log


def ingest_employee_file(path: Path) -> dict:
    df = _read_csv(path)
    missing = [c for c in ["emp_id", "department", "join_date"] if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")
    for c in EMP_COLS:
        if c not in df:
            df[c] = ""
    for c in ["join_date", "resign_date"]:
        d = pd.to_datetime(df[c].replace("", None), errors="coerce", format="mixed")
        bad = d.isna() & (df[c] != "")
        if c == "join_date":
            bad |= d.isna()
        if bad.mean() > MAX_BAD_SHARE:
            raise ValueError(f"{int(bad.sum())} rows have an unreadable {c}")
        df = df[~bad].copy()
        df[c] = d[~bad].dt.strftime("%Y-%m-%d").fillna("")
    df["shift"] = df["shift"].replace("", "General")
    df["line"] = np.where(df["line"] == "", df["department"], df["line"])
    old = pd.read_csv(paths.employees, dtype=str, keep_default_na=False) if paths.employees.exists() else \
        pd.DataFrame(columns=EMP_COLS)
    upd = set(df["emp_id"]) & set(old["emp_id"])
    new = pd.concat([old[~old["emp_id"].isin(df["emp_id"])], df[EMP_COLS]], ignore_index=True)
    new.sort_values("emp_id").to_csv(paths.employees, index=False)
    return {"file": path.name, "type": "employees", "rows_in_file": int(len(df)), "rows_added": len(df) - len(upd),
            "rows_updated": len(upd)}


def ingest_holiday_file(path: Path) -> dict:
    df = _read_csv(path)
    missing = [c for c in ["date", "name"] if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")
    for c in ["type", "group"]:
        if c not in df:
            df[c] = ""
    d = pd.to_datetime(df["date"], errors="coerce", format="mixed")
    if d.isna().mean() > MAX_BAD_SHARE:
        raise ValueError(f"{int(d.isna().sum())} rows have an unreadable date")
    df = df[d.notna()].copy()
    df["date"] = d[d.notna()].dt.strftime("%Y-%m-%d")
    df["type"] = df["type"].str.lower().replace("", "public")
    old = pd.read_csv(paths.holidays, dtype=str, keep_default_na=False) if paths.holidays.exists() else \
        pd.DataFrame(columns=["date", "name", "type", "group"])
    new = pd.concat([old[~old["date"].isin(df["date"])], df[["date", "name", "type", "group"]]])
    new.sort_values("date").to_csv(paths.holidays, index=False)
    return {"file": path.name, "type": "holidays", "rows_in_file": int(len(df)), "rows_added": int(len(df)),
            "date_from": df["date"].min(), "date_to": df["date"].max()}


def run_ingest() -> list[dict]:
    """Process every file in data/incoming. Returns the new log entries."""
    files = sorted(p for p in paths.incoming.glob("*") if p.is_file() and not p.name.startswith("."))
    if not files:
        print("ingest: no incoming files")
        return []
    paths.processed.mkdir(parents=True, exist_ok=True)
    paths.rejected.mkdir(parents=True, exist_ok=True)
    master = read_punches()
    known = set(pd.read_csv(paths.employees, dtype=str)["emp_id"]) if paths.employees.exists() else set()
    touched: set[str] = set()
    entries = []
    # employee + holiday files first, so punches can be matched to new employees
    order = sorted(files, key=lambda p: (0 if p.name.startswith(("employees", "holidays")) else 1, p.name))
    for f in order:
        entry = {"file": f.name, "time": now_dhaka().strftime("%Y-%m-%d %H:%M:%S")}
        try:
            if f.suffix.lower() != ".csv":
                raise ValueError("Only .csv files are accepted (the app converts Excel to CSV before upload).")
            if f.name.startswith("employees"):
                entry.update(ingest_employee_file(f))
                known = set(pd.read_csv(paths.employees, dtype=str)["emp_id"])
            elif f.name.startswith("holidays"):
                entry.update(ingest_holiday_file(f))
            else:
                master, info = ingest_punch_file(f, master, known)
                touched |= set(info.pop("_months"))
                entry.update(info)
            entry["status"] = "accepted"
            dest = paths.processed / f.name
        except Exception as e:  # noqa: BLE001 — any problem rejects the file with a reason
            entry.update(status="rejected", reason=str(e))
            dest = paths.rejected / f.name
        if dest.exists():
            dest = dest.with_name(f"{dest.stem}_{now_dhaka():%H%M%S}{dest.suffix}")
        shutil.move(str(f), dest)
        entries.append(entry)
        print(f"ingest: {f.name}: {entry['status']} {entry.get('reason', '')} "
              f"{'+' + str(entry.get('rows_added')) + ' rows' if 'rows_added' in entry else ''}")
    if touched:
        write_punch_months(master, touched)
    log = read_json(paths.out / "import_log.json", [])
    log = (entries[::-1] + log)[:200]
    write_json("import_log.json", log)
    return entries


# ---------------------------------------------------------------------------
# Daily attendance
# ---------------------------------------------------------------------------
def derive_attendance(cfg: dict, punches: pd.DataFrame | None = None, emp: pd.DataFrame | None = None):
    """One row per (employee, working day) while employed, from first data day to data end.

    Columns: emp_id, date, department, line, shift, absent, late, minutes_late,
    worked_hours, n_punches + calendar columns (dow, after_off, eid_reopen ...).
    Also returns nothing for days before an employee joined or after resign_date.
    """
    if punches is None:
        punches = read_punches()
    if emp is None:
        emp = load_employees()
    sh = shift_minutes(cfg)
    days = punch_days(punches, emp, cfg)
    start = pd.Timestamp(days["work_date"].min())
    end = data_end_date(punches)
    cal = build_calendar(start, end, cfg, load_holidays())
    wcal = cal[cal["is_working"]]

    # employee x working-day grid (only while employed)
    e = emp.copy()
    e["j"] = e["join_date"].fillna(start)
    e["r"] = e["resign_date"].fillna(pd.Timestamp("2100-01-01"))
    grid = e[["emp_id", "department", "line", "shift", "j", "r"]].merge(wcal[["date"]], how="cross")
    grid = grid[(grid["date"] >= grid["j"]) & (grid["date"] <= grid["r"])].drop(columns=["j", "r"])
    att = grid.merge(days.rename(columns={"work_date": "date"}), on=["emp_id", "date"], how="left")
    att["absent"] = att["n_punches"].isna()
    st = att["shift"].map(lambda s: sh.get(s, sh["General"])[0])
    brk = att["shift"].map(lambda s: sh.get(s, sh["General"])[2])
    att["minutes_late"] = ((att["first_in"] - att["date"]).dt.total_seconds() / 60 - st).where(~att["absent"])
    att["late"] = (att["minutes_late"] > cfg["late_threshold_minutes"]) & ~att["absent"]
    span = (att["last_out"] - att["first_in"]).dt.total_seconds() / 3600
    att["worked_hours"] = (span - brk / 60).where(att["n_punches"] >= 2).clip(lower=0)
    att["n_punches"] = att["n_punches"].fillna(0).astype(int)
    att["active"] = True
    att = att.merge(cal.drop(columns=["is_working", "is_off_friday", "is_holiday", "holiday_name", "holiday_type",
                                      "holiday_group"]), on="date", how="left")
    return att.sort_values(["date", "emp_id"]).reset_index(drop=True)


def punch_days(punches: pd.DataFrame, emp: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Group raw punches into (emp_id, work_date) with first IN / last OUT.

    A punch belongs to the work date whose shift window contains it: from
    4 h before shift start until 20 h after shift start (handles Night shift
    that ends the next morning)."""
    sh = shift_minutes(cfg)
    p = punches.copy()
    p["dt"] = pd.to_datetime(p["punch_datetime"])
    shift_of = emp.set_index("emp_id")["shift"]
    start_min = p["emp_id"].map(shift_of).fillna("General").map(lambda s: sh.get(s, sh["General"])[0])
    p["work_date"] = (p["dt"] - pd.to_timedelta(start_min - 240, unit="m")).dt.normalize()
    is_out = p["punch_type"] == "OUT"
    is_in = p["punch_type"] == "IN"
    p["in_dt"] = p["dt"].where(~is_out)
    p["out_dt"] = p["dt"].where(~is_in)
    p["is_in"], p["is_out"] = is_in, is_out
    g = p.groupby(["emp_id", "work_date"])
    d = g.agg(first_in=("in_dt", "min"), last_out=("out_dt", "max"), first_any=("dt", "min"), last_any=("dt", "max"),
              n_punches=("dt", "size"), has_in=("is_in", "max"), has_out=("is_out", "max")).reset_index()
    d["first_in"] = d["first_in"].fillna(d["first_any"])
    d["last_out"] = d["last_out"].fillna(d["last_any"])
    d["out_before_in"] = d["has_in"] & d["has_out"] & (d["last_out"] < d["first_in"])
    return d.drop(columns=["first_any", "last_any", "has_in", "has_out"])


if __name__ == "__main__":
    run_ingest()
