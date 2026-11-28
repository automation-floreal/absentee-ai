"""
features.py — shared feature engineering.

The daily attendance table is turned into a "Panel": employee x working-day
matrices (absent, late, minutes late, active). Rolling features are computed
with cumulative sums, so features for ANY day t only use days before t (no
peeking into the future). Index t == number of days means "the next working
day after the data ends" — that is what the live predictions use.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

CAL_FEATURES = ["dow", "after_off", "after_holiday", "off_len", "eid_reopen", "days_since_payday", "post_payday",
                "month", "monsoon", "winter"]


class Panel:
    def __init__(self, att: pd.DataFrame, emp: pd.DataFrame, cal_future: pd.DataFrame):
        """att: output of ingest.derive_attendance; emp: employee master;
        cal_future: calendar rows (working days) for dates after the data end."""
        self.dates = np.array(sorted(att["date"].unique()), dtype="datetime64[ns]")
        self.emp = emp.set_index("emp_id").loc[sorted(att["emp_id"].unique())].reset_index()
        self.emp_ids = self.emp["emp_id"].to_numpy()
        E, D = len(self.emp_ids), len(self.dates)
        ei = pd.Index(self.emp_ids).get_indexer(att["emp_id"])
        di = pd.Index(self.dates).get_indexer(att["date"])
        self.E, self.D = E, D
        self.act = np.zeros((E, D), bool)
        self.act[ei, di] = True
        self.absent = np.zeros((E, D))
        self.absent[ei, di] = att["absent"].to_numpy(float)
        self.present = self.act & (self.absent == 0)
        self.late = np.zeros((E, D))
        self.late[ei, di] = att["late"].to_numpy(float)
        self.mlate = np.zeros((E, D))
        self.mlate[ei, di] = att["minutes_late"].clip(lower=0).fillna(0).to_numpy()
        # calendar: history + future working days, indexed 0..D+len(future)-1
        cal_hist = att.drop_duplicates("date").set_index("date").loc[self.dates, CAL_FEATURES].reset_index()
        self.cal = pd.concat([cal_hist, cal_future[["date"] + CAL_FEATURES]], ignore_index=True)
        for c in CAL_FEATURES:
            self.cal[c] = self.cal[c].astype(float)
        self.all_dates = self.cal["date"].to_numpy("datetime64[ns]")
        self.join = self.emp["join_date"].to_numpy("datetime64[ns]")
        self.dept_code = self.emp["department"].astype("category").cat.codes.to_numpy()
        self.night = (self.emp["shift"] == "Night").to_numpy(float)
        self._cs = {}

    # --- cumulative sums: C[:, t] = sum over days < t ----------------------
    def _c(self, name, x):
        if name not in self._cs:
            self._cs[name] = np.concatenate([np.zeros((self.E, 1)), np.cumsum(x, axis=1)], axis=1)
        return self._cs[name]

    def window(self, name, x, t, k, gap=0):
        """Sum of x over working days [t-gap-k, t-gap) for every employee."""
        C = self._c(name, x)
        hi = np.clip(t - gap, 0, self.D)
        lo = np.clip(t - gap - k, 0, self.D)
        return C[:, hi] - C[:, lo]

    def rate(self, t, k, gap=0, what="absent"):
        num = self.window(what, getattr(self, what) * (self.act if what == "absent" else self.present), t, k, gap)
        den = self.window("act" if what == "absent" else "present", (self.act if what == "absent" else self.present).astype(float), t, k, gap)
        return np.where(den > 0, num / np.maximum(den, 1), np.nan), den

    def streak_matrix(self):
        """S[:, t] = consecutive absent working days ending at t-1."""
        if "streak" not in self._cs:
            S = np.zeros((self.E, self.D + 1))
            run = np.zeros(self.E)
            for t in range(self.D):
                run = np.where(self.act[:, t] & (self.absent[:, t] == 1), run + 1, 0)
                S[:, t + 1] = run
            self._cs["streak"] = S
        return self._cs["streak"]

    def spells(self, t, k):
        """Number of absence spells (runs) that started in the window [t-k, t)."""
        starts = (self.absent == 1) & self.act
        prev = np.concatenate([np.zeros((self.E, 1), bool), starts[:, :-1]], axis=1)
        return self.window("spellstart", (starts & ~prev).astype(float), t, k)

    def masked_rate(self, t, k, mask_name, mask):
        """Absence rate only on days where calendar mask is true (e.g. post-payday)."""
        m = np.broadcast_to(mask[None, : self.D], (self.E, self.D))
        num = self.window("abs_" + mask_name, self.absent * self.act * m, t, k)
        den = self.window("act_" + mask_name, (self.act * m).astype(float), t, k)
        return np.where(den >= 3, num / np.maximum(den, 1), np.nan)

    # --- the person-level feature block ------------------------------------
    def person_features(self, t: int) -> pd.DataFrame:
        """Features for every employee for target working-day index t
        (uses only days < t). Calendar features are those of day t."""
        r30, n30 = self.rate(t, 30)
        r90, _ = self.rate(t, 90)
        r180, _ = self.rate(t, 180)
        base, _ = self.rate(t, 150, gap=30)                 # own baseline, excluding last 30 days
        lr20, np20 = self.rate(t, 20, what="late")
        lr90, _ = self.rate(t, 90, what="late")
        lbase, _ = self.rate(t, 150, gap=30, what="late")
        ml = self.window("mlate", self.mlate * self.late, t, 30)
        nl = self.window("late", self.late * self.present, t, 30)
        cal = self.cal.iloc[min(t, len(self.cal) - 1)]
        pp = self.cal["post_payday"].to_numpy()[: self.D] > 0
        ao = self.cal["after_off"].to_numpy()[: self.D] > 0
        S = self.streak_matrix()
        tdate = self.all_dates[min(t, len(self.all_dates) - 1)]
        th = min(t, self.D)                                  # last history index + 1
        f = pd.DataFrame({
            "rate30": r30, "rate90": r90, "rate180": r180, "base_rate": base,
            "delta_abs": r30 - base,
            "abs7": self.window("absent", self.absent * self.act, t, 7),
            "abs10": self.window("absent", self.absent * self.act, t, 10),
            "days_obs30": n30,
            "absent_yday": (self.absent[:, th - 1] * self.act[:, th - 1]) if th >= 1 else 0,
            "streak": S[:, th],
            "spells90": self.spells(t, 90),
            "spells30": self.spells(t, 30),
            "late_rate20": lr20, "late_rate90": lr90, "late_base": lbase, "delta_late": lr20 - lbase,
            "late20": self.window("late", self.late * self.present, t, 20), "present20": np20,
            "avg_min_late30": np.where(nl > 0, ml / np.maximum(nl, 1), 0),
            "late_yday": (self.late[:, th - 1] * self.present[:, th - 1]) if th >= 1 else 0,
            "payday_rate": self.masked_rate(t, 180, "pp", pp),
            "afteroff_rate": self.masked_rate(t, 180, "ao", ao),
            "tenure_days": (tdate - self.join).astype("timedelta64[D]").astype(float),
            "dept": self.dept_code, "night": self.night,
        })
        for c in CAL_FEATURES:
            f[c] = cal[c]
        f["emp_idx"] = np.arange(self.E)
        f["t"] = t
        return f

    def stack(self, ts, require_active=True, require_present=False) -> pd.DataFrame:
        """Person features for many target days, keeping only rows where the
        employee was active (or present) on that day. Adds y_absent / y_late."""
        parts = []
        for t in ts:
            f = self.person_features(t)
            keep = self.act[:, t] if require_active else np.ones(self.E, bool)
            if require_present:
                keep = self.present[:, t]
            f = f[keep]
            f["y_absent"] = self.absent[f["emp_idx"], t]
            f["y_late"] = self.late[f["emp_idx"], t]
            parts.append(f)
        return pd.concat(parts, ignore_index=True)


PERSON_X = ["rate30", "rate90", "rate180", "abs7", "abs10", "absent_yday", "streak", "spells90", "late_rate20",
            "payday_rate", "afteroff_rate", "tenure_days", "dept", "night"] + CAL_FEATURES
LATE_X = ["late_rate20", "late_rate90", "avg_min_late30", "late_yday", "late20", "rate30", "absent_yday",
          "tenure_days", "dept", "night"] + CAL_FEATURES
ATTR_X = ["rate30", "base_rate", "delta_abs", "abs10", "streak", "spells30", "spells90", "late_rate20", "late_base",
          "delta_late", "avg_min_late30", "tenure_days", "dept", "night"]


def line_daily(att: pd.DataFrame) -> pd.DataFrame:
    """Absent count / active count per (department, line, date)."""
    g = att.groupby(["department", "line", "date"]).agg(active=("absent", "size"), absent=("absent", "sum")).reset_index()
    g["rate"] = g["absent"] / g["active"]
    return g


def line_features(ld: pd.DataFrame, cal: pd.DataFrame) -> pd.DataFrame:
    """Model-1 features per line-day. Lags are >= 7 working days so the same
    model can forecast 1..7 working days ahead.
    `ld` may contain future rows (rate = NaN) to be filled with features."""
    ld = ld.sort_values(["line", "date"]).copy()
    g = ld.groupby("line")["rate"]
    ld["lag7"] = g.shift(7)
    ld["lag14"] = g.shift(14)
    ld["roll28_lag7"] = g.transform(lambda s: s.shift(7).rolling(28, min_periods=10).mean())
    ld["roll90_lag7"] = g.transform(lambda s: s.shift(7).rolling(90, min_periods=20).mean())
    ld = ld.merge(cal[["date"] + CAL_FEATURES], on="date", how="left")
    ld["dept_code"] = ld["department"].astype("category").cat.codes
    ld["line_code"] = ld["line"].astype("category").cat.codes
    return ld


LINE_X = ["lag7", "lag14", "roll28_lag7", "roll90_lag7", "dept_code", "line_code", "active"] + CAL_FEATURES
