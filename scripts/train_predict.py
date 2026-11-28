"""
train_predict.py — the 8 models, their backtests and the JSON files for the app.

Every model is first BACKTESTED: trained on everything except the last
`backtest_working_days` (30) and tested on those days. The result goes to
docs/data/accuracy.json in plain words. Then the model is retrained on ALL
data and used for the live predictions.

  1 Headcount forecast        line x next 7 working days   (regressor)
  2 Individual absence risk   person x next working day    (classifier)
  3 Late arrival risk         person/line x next day       (classifier)
  4 Chronic absentee alert    person                        (trend score)
  5 Attrition early warning   person x next 60 days        (classifier on snapshots)
  6 Eid / holiday return      department x day 1/2/3       (classifier on past Eids)
  7 Overtime need             line x next 7 days           (derived from model 1)
  8 Punch anomalies           person / pair                 (rules + IsolationForest)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor, IsolationForest
from sklearn.metrics import roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (build_calendar, data_end_date, load_config, load_employees, load_holidays,  # noqa: E402
                    now_dhaka, paths, read_json, read_punches, shift_minutes, today_dhaka, write_json)
from features import ATTR_X, LATE_X, LINE_X, PERSON_X, Panel, line_daily, line_features  # noqa: E402
from ingest import derive_attendance, punch_days  # noqa: E402

RNG = 7


def pct(x, d=0):
    return "—" if x is None or not np.isfinite(x) else f"{x * 100:.{d}f}%"


def clf(max_iter=200, small=False):
    """Gradient boosting classifier. small=True: stronger regularisation for
    models with few positive examples (attrition, Eid)."""
    if small:
        return HistGradientBoostingClassifier(max_iter=max_iter, learning_rate=0.05, max_depth=3, max_leaf_nodes=8,
                                              min_samples_leaf=150, l2_regularization=5.0, random_state=RNG)
    return HistGradientBoostingClassifier(max_iter=max_iter, learning_rate=0.07, max_leaf_nodes=31,
                                          min_samples_leaf=40, l2_regularization=1.0, random_state=RNG)


def safe_auc(y, p):
    try:
        return float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Reasons — plain-language explanation for every flagged person
# ---------------------------------------------------------------------------
def absence_reason(r, cal_next, factory_rate):
    out = []
    if r["streak"] >= 2:
        out.append(f"Absent the last {int(r['streak'])} working days in a row")
    elif r["absent_yday"] == 1:
        out.append("Absent on the last working day")
    if r["abs10"] >= 3:
        out.append(f"Absent {int(r['abs10'])} of last 10 days")
    if np.isfinite(r["rate30"]) and r["rate30"] >= 2 * factory_rate and r["rate30"] >= 0.1:
        out.append(f"30-day absence {pct(r['rate30'])} (factory {pct(factory_rate)})")
    if cal_next.get("post_payday") and np.isfinite(r["payday_rate"]) and r["payday_rate"] > max(1.5 * r["rate180"], 0.08):
        out.append(f"pattern rises after payday ({pct(r['payday_rate'])} vs {pct(r['rate180'])} normally)")
    if cal_next.get("after_off") and np.isfinite(r["afteroff_rate"]) and r["afteroff_rate"] > max(1.5 * r["rate180"], 0.08):
        out.append(f"often absent after the weekly off/holiday ({pct(r['afteroff_rate'])})")
    if r["tenure_days"] < 180:
        out.append(f"new joiner ({int(r['tenure_days'] // 30)} months)")
    if cal_next.get("eid_reopen"):
        out.append(f"day {int(cal_next['eid_reopen'])} after Eid reopening")
    if not out:
        out.append(f"90-day absence {pct(r['rate90'])}; calendar risk tomorrow")
    s = "; ".join(out[:3])
    return s[0].upper() + s[1:]


def late_reason(r):
    out = []
    if r["present20"] > 0:
        out.append(f"Late {int(r['late20'])} of last {int(r['present20'])} days present")
    if r["avg_min_late30"] > 0:
        out.append(f"average {r['avg_min_late30']:.0f} min late when late")
    if r["late_yday"] == 1:
        out.append("late on the last working day")
    return "; ".join(out) or "Lateness pattern"


def attrition_reason(r):
    out = []
    if np.isfinite(r["delta_abs"]) and r["delta_abs"] > 0.03:
        out.append(f"Absence up from {pct(r['base_rate'])} to {pct(r['rate30'])} in the last 30 days")
    if np.isfinite(r["delta_late"]) and r["delta_late"] > 0.05:
        out.append(f"lateness up from {pct(r['late_base'])} to {pct(r['late_rate20'])}")
    if r["spells30"] >= 2:
        out.append(f"{int(r['spells30'])} separate absence spells this month")
    if r["streak"] >= 3:
        out.append(f"absent {int(r['streak'])} days in a row now")
    if r["tenure_days"] < 365:
        out.append(f"tenure only {int(r['tenure_days'] // 30)} months")
    if not out:
        out.append("Attendance pattern similar to people who resigned")
    s = "; ".join(out[:3])
    return s[0].upper() + s[1:]


# ---------------------------------------------------------------------------
class Pipeline:
    def __init__(self):
        t0 = time.time()
        self.cfg = load_config()
        self.emp = load_employees()
        self.hol = load_holidays()
        self.punches = read_punches()
        self.att = derive_attendance(self.cfg, self.punches, self.emp)
        self.data_end = pd.Timestamp(self.att["date"].max())
        anchor = max(self.data_end, today_dhaka() - pd.Timedelta(days=1))
        self.H = int(self.cfg.get("forecast_working_days", 7))
        self.BT = int(self.cfg.get("backtest_working_days", 30))
        cal = build_calendar(self.data_end + pd.Timedelta(days=1), anchor + pd.Timedelta(days=self.H * 2 + 25),
                             self.cfg, self.hol)
        self.cal_future_all = cal
        wf = cal[cal["is_working"]].reset_index(drop=True)
        # forecast days: the next H working days after max(data end, yesterday)
        self.fdates = list(wf.loc[wf["date"] > anchor, "date"].iloc[: self.H])
        self.cal_future = wf[wf["date"] <= self.fdates[-1]]
        self.panel = Panel(self.att, self.emp, self.cal_future)
        self.P = self.panel
        self.t_next = self.P.D + int((self.cal_future["date"] < self.fdates[0]).sum())
        self.cal_next = self.P.cal.iloc[self.t_next].to_dict()
        fe = self.fdates[0]
        e = self.emp
        self.active_now = set(e[(e["join_date"] <= fe) & (e["resign_date"].isna() | (e["resign_date"] >= fe))]["emp_id"])
        self.info = e.set_index("emp_id")[["name", "department", "line", "shift", "designation", "join_date"]]
        self.factory_rate30 = float(self.att[self.att["date"] > self.data_end - pd.Timedelta(days=45)]["absent"].mean())
        self.acc = []
        print(f"prepared {len(self.att):,} attendance rows, data end {self.data_end.date()}, "
              f"forecast {self.fdates[0].date()}..{self.fdates[-1].date()} ({time.time() - t0:.1f}s)")

    def person_cols(self, idx):
        ids = self.P.emp_ids[idx]
        inf = self.info.loc[ids]
        return pd.DataFrame({"emp_id": ids, "name": inf["name"].to_numpy(), "department": inf["department"].to_numpy(),
                             "line": inf["line"].to_numpy(), "shift": inf["shift"].to_numpy()})

    def live_mask(self, f):
        return f["emp_idx"].map(lambda i: self.P.emp_ids[i] in self.active_now).to_numpy()

    # -------------------------------------------------------------------- 1
    def m1_headcount(self):
        t0 = time.time()
        ld = line_daily(self.att)
        last = self.att[self.att["date"] == self.data_end]
        act_now = last.groupby(["department", "line"]).size().rename("active").reset_index()
        fut = act_now.merge(self.cal_future[["date"]], how="cross")
        fut["absent"], fut["rate"] = np.nan, np.nan
        L = line_features(pd.concat([ld, fut], ignore_index=True), self.P.cal)
        hist = L[L["rate"].notna() & L["roll28_lag7"].notna()]
        test_dates = np.sort(ld["date"].unique())[-self.BT:]
        tr, te = hist[~hist["date"].isin(test_dates)], hist[hist["date"].isin(test_dates)].copy()
        reg = lambda: HistGradientBoostingRegressor(loss="poisson", max_iter=300, learning_rate=0.05,
                                                    min_samples_leaf=30, random_state=RNG)
        m = reg().fit(tr[LINE_X], tr["rate"], sample_weight=tr["active"])
        te["pred_abs"] = np.clip(m.predict(te[LINE_X]), 0, 1) * te["active"]
        te["naive_abs"] = te["roll28_lag7"] * te["active"]
        te["pres"], te["pred_pres"] = te["active"] - te["absent"], te["active"] - te["pred_abs"]
        line_mape = float((abs(te["pred_pres"] - te["pres"]) / te["pres"].clip(lower=1)).mean())
        line_mae = float(abs(te["pred_abs"] - te["absent"]).mean())
        fac = te.groupby("date")[["absent", "pred_abs", "naive_abs", "active"]].sum().reset_index()
        fac_mape = float((abs(fac["pred_abs"] - fac["absent"]) / fac["absent"].clip(lower=1)).mean())
        fac_mae = float(abs(fac["pred_abs"] - fac["absent"]).mean())
        naive_mae = float(abs(fac["naive_abs"] - fac["absent"]).mean())
        fac_pres_mape = float((abs(fac["pred_abs"] - fac["absent"]) / (fac["active"] - fac["absent"])).mean())
        self.m1_backtest = te
        self.acc.append(dict(
            id=1, model="Headcount forecast", metrics={"line_present_MAPE": line_mape, "line_absent_MAE": line_mae,
                                                        "factory_absent_MAPE": fac_mape, "factory_absent_MAE": fac_mae,
                                                        "naive_factory_absent_MAE": naive_mae,
                                                        "factory_present_MAPE": fac_pres_mape},
            headline=f"±{line_mape * 100:.1f}% per line",
            plain=(f"Each line's present headcount was forecast within ±{line_mape * 100:.1f}% on average over the "
                   f"last {self.BT} working days (forecast made 7 working days ahead). For the whole factory the "
                   f"absent count was off by {fac_mae:.0f} people per day on average (MAPE {fac_mape * 100:.0f}%), "
                   f"versus {naive_mae:.0f} people for a simple 4-week-average guess."),
            series={"dates": fac["date"].dt.strftime("%Y-%m-%d").tolist(), "actual": fac["absent"].round(0).tolist(),
                    "predicted": fac["pred_abs"].round(1).tolist()}))
        # production: retrain on everything, forecast the next H working days
        m = reg().fit(hist[LINE_X], hist["rate"], sample_weight=hist["active"])
        f = L[L["date"].isin(self.fdates)].copy()
        f["exp_absent"] = np.clip(m.predict(f[LINE_X]), 0, 1) * f["active"]
        req = self.cfg.get("required_headcount") or {}
        ratio = float(self.cfg.get("default_required_ratio", 0.95))
        f["required"] = f.apply(lambda r: int(req.get(r["line"], round(r["active"] * ratio))), axis=1)
        f["exp_present"] = f["active"] - f["exp_absent"]
        f["gap"] = f["exp_present"] - f["required"]
        red = float(self.cfg.get("gap_red_pct", 5)) / 100
        # less than half a person short rounds to "on target"
        f["status"] = np.where(f["gap"] > -0.5, "green", np.where(f["gap"] >= -red * f["required"], "amber", "red"))
        self.m1 = f
        print(f"  m1 headcount: line MAPE {line_mape:.3f}, factory MAE {fac_mae:.1f} ({time.time() - t0:.1f}s)")

    # -------------------------------------------------------------------- 2
    def m2_individual(self):
        t0 = time.time()
        D = self.P.D
        S = self.P.stack(range(120, D))
        S["_test"] = S["t"] >= D - self.BT
        tr, te = S[~S["_test"]], S[S["_test"]].copy()
        m = clf().fit(tr[PERSON_X], tr["y_absent"])
        te["p"] = m.predict_proba(te[PERSON_X])[:, 1]
        auc = safe_auc(te["y_absent"], te["p"])
        prec50 = float(te.groupby("t").apply(lambda g: g.nlargest(50, "p")["y_absent"].mean(), include_groups=False).mean())
        base = float(te["y_absent"].mean())
        self.acc.append(dict(id=2, model="Individual absence risk", metrics={"ROC_AUC": auc, "precision_top50": prec50,
                                                                          "base_rate": base},
                             headline=f"{prec50 * 100:.0f}% hit rate in top 50",
                             plain=(f"Each day the 50 people with the highest risk were checked: on average "
                                    f"{prec50 * 100:.0f}% of them really were absent, against {base * 100:.0f}% for a random "
                                    f"person. Ranking quality (ROC-AUC) {auc:.2f} — 0.5 is guessing, 1.0 is perfect.")))
        m = clf().fit(S[PERSON_X], S["y_absent"])
        f = self.P.person_features(self.t_next)
        f = f[self.live_mask(f)].copy()
        f["risk"] = m.predict_proba(f[PERSON_X])[:, 1]
        self.m2_all = f
        top = f.nlargest(int(self.cfg.get("top_n_people", 100)), "risk")
        out = self.person_cols(top["emp_idx"].to_numpy())
        out["risk"] = top["risk"].to_numpy()
        out["rate30"] = top["rate30"].to_numpy()
        out["reason"] = [absence_reason(r, self.cal_next, self.factory_rate30) for _, r in top.iterrows()]
        self.m2 = out
        self.m2_model = m
        print(f"  m2 individual: AUC {auc:.3f}, prec@50 {prec50:.2f} (base {base:.3f}) ({time.time() - t0:.1f}s)")

    # -------------------------------------------------------------------- 3
    def m3_late(self):
        t0 = time.time()
        D = self.P.D
        S = self.P.stack(range(120, D), require_present=True)
        test = S["t"] >= D - self.BT
        m = clf().fit(S.loc[~test, LATE_X], S.loc[~test, "y_late"])
        p = m.predict_proba(S.loc[test, LATE_X])[:, 1]
        auc = safe_auc(S.loc[test, "y_late"], p)
        te = S[test].assign(p=p)
        prec50 = float(te.groupby("t").apply(lambda g: g.nlargest(50, "p")["y_late"].mean(), include_groups=False).mean())
        base = float(te["y_late"].mean())
        self.acc.append(dict(id=3, model="Late arrival risk", metrics={"ROC_AUC": auc, "precision_top50": prec50,
                                                                    "base_rate": base},
                             headline=f"AUC {auc:.2f}",
                             plain=(f"Of the 50 people most likely to be late each day, {prec50 * 100:.0f}% were really "
                                    f"late (normal late rate {base * 100:.0f}%). Ranking quality (ROC-AUC) {auc:.2f}.")))
        m = clf().fit(S[LATE_X], S["y_late"])
        f = self.P.person_features(self.t_next)
        f = f[self.live_mask(f)].copy()
        f["p_late"] = m.predict_proba(f[LATE_X])[:, 1]
        f = f.merge(self.m2_all[["emp_idx", "risk"]], on="emp_idx", how="left")
        f["exp_late"] = f["p_late"] * (1 - f["risk"].fillna(0))
        top = f.nlargest(int(self.cfg.get("top_n_people", 100)), "p_late")
        ppl = self.person_cols(top["emp_idx"].to_numpy())
        ppl["risk"] = top["p_late"].to_numpy()
        ppl["avg_min_late"] = top["avg_min_late30"].round(0).to_numpy()
        ppl["reason"] = [late_reason(r) for _, r in top.iterrows()]
        pc = self.person_cols(f["emp_idx"].to_numpy())
        pc["exp_late"] = f["exp_late"].to_numpy()
        lines = pc.groupby(["department", "line"]).agg(people=("emp_id", "size"), expected_late=("exp_late", "sum")).reset_index()
        lines["late_pct"] = lines["expected_late"] / lines["people"]
        self.m3 = {"date": self.fdates[0], "people": ppl.to_dict("records"),
                   "lines": lines.sort_values("late_pct", ascending=False).to_dict("records")}
        print(f"  m3 late: AUC {auc:.3f} ({time.time() - t0:.1f}s)")

    # -------------------------------------------------------------------- 4
    def chronic_scores(self, t):
        P = self.P
        f = P.person_features(t)
        months = []
        for i in range(5, -1, -1):          # 6 blocks of 26 working days, oldest first
            r, _ = P.rate(t, 26, gap=26 * i)
            months.append(r)
        Mx = np.vstack(months).T            # E x 6
        x = np.arange(6) - 2.5
        ok = np.isfinite(Mx).all(axis=1)
        slope = np.where(ok, (np.nan_to_num(Mx) * x).sum(axis=1) / (x ** 2).sum(), np.nan)
        f["slope"] = slope                   # change in absence rate per month
        f["months"] = list(Mx)
        fr90 = float(np.nanmean(f["rate90"]))
        f["score"] = (0.4 * f["rate30"].fillna(0) + 0.4 * f["rate90"].fillna(0) + 0.2 * f["rate180"].fillna(0)) \
            * (1 + np.clip(np.nan_to_num(slope) * 10, -0.5, 1.0))
        f["flag"] = (f["tenure_days"] >= 120) & (f["rate90"] >= max(0.15, 2.5 * fr90)) & (f["spells90"] >= 2) & \
                    ((np.nan_to_num(slope) > 0.01) | (f["rate30"] >= f["rate90"]) | (f["rate180"] >= 0.15))
        return f, fr90

    def m4_chronic(self):
        D = self.P.D
        f0, _ = self.chronic_scores(D - self.BT)
        f0 = f0[self.P.act[:, D - self.BT - 1]]
        nxt, _ = self.P.rate(D, self.BT)
        f0["next_rate"] = nxt[f0["emp_idx"]]
        flagged = f0[f0["flag"]]
        prec = float((flagged["next_rate"] >= 0.10).mean()) if len(flagged) else None
        others = float((f0.loc[~f0["flag"], "next_rate"] >= 0.10).mean())
        f, fr90 = self.chronic_scores(D)
        f = f[self.live_mask(f) & f["flag"]].sort_values("score", ascending=False).head(int(self.cfg["top_n_people"]))
        out = self.person_cols(f["emp_idx"].to_numpy())
        out["score"] = (f["score"] * 100).round(1).to_numpy()
        out["rate30"], out["rate90"], out["rate180"] = f["rate30"].to_numpy(), f["rate90"].to_numpy(), f["rate180"].to_numpy()
        out["spells90"] = f["spells90"].astype(int).to_numpy()
        out["trend"] = [[round(float(v), 3) if np.isfinite(v) else None for v in m] for m in f["months"]]
        out["reason"] = [
            (f"Absence {pct(r.rate30)} (30 days) vs {pct(r.rate90)} (90 days) vs {pct(r.rate180)} (180 days)"
             + ("; trend rising" if np.isfinite(r.slope) and r.slope > 0.01 else "")
             + f"; {int(r.spells90)} separate absence spells in 90 days (factory average 90-day rate {pct(fr90)})")
            for r in f.itertuples()]
        self.m4 = out
        truth = read_json(paths.demo_truth, None)
        demo = None
        if truth:
            found = set(out["emp_id"]) & set(truth["chronic"]) & self.active_now
            demo = len(found) / max(1, len(set(truth["chronic"]) & self.active_now))
        plain = (f"Of the {len(flagged)} people this rule would have flagged {self.BT} working days ago, "
                 f"{pct(prec)} went on to miss at least 10% of the next {self.BT} working days "
                 f"(compared with {pct(others)} of everyone else).")
        if demo is not None:
            plain += f" Demo check: {pct(demo)} of the synthetic 'chronic drift' workers are on the current list."
        self.acc.append(dict(id=4, model="Chronic absentee alert", metrics={"precision": prec, "others_rate": others,
                                                                         "flagged_backtest": len(flagged),
                                                                         "demo_recall": demo},
                             headline=f"{pct(prec)} of flags confirmed", plain=plain))
        print(f"  m4 chronic: {len(out)} flagged, backtest precision {prec}")

    # -------------------------------------------------------------------- 5
    def m5_attrition(self):
        t0 = time.time()
        P, D = self.P, self.P.D
        horizon = int(self.cfg.get("attrition_horizon_days", 60))
        resign = self.P.emp["resign_date"].to_numpy("datetime64[ns]")
        rows = []
        for t in range(180, D, 10):
            f = P.person_features(t)
            d = P.dates[t]
            keep = P.act[:, t - 1] & ~(resign < d)
            f = f[keep].copy()
            r = resign[f["emp_idx"]]
            f["y"] = ((r > d) & (r <= d + np.timedelta64(horizon, "D"))).astype(int)
            # only snapshots whose whole 60-day window is already known can be used
            f["labelled"] = d + np.timedelta64(horizon, "D") <= np.datetime64(self.data_end)
            f["date"] = d
            rows.append(f)
        S = pd.concat(rows, ignore_index=True)
        S = S[S["labelled"]]
        last_lab = S["date"].max()
        test = S["date"] > last_lab - np.timedelta64(120, "D")
        train = S["date"] + np.timedelta64(horizon, "D") < S.loc[test, "date"].min()
        m = clf(max_iter=120, small=True).fit(S.loc[train, ATTR_X], S.loc[train, "y"])
        te = S[test].copy()
        te["p"] = m.predict_proba(te[ATTR_X])[:, 1]
        auc = safe_auc(te["y"], te["p"])
        te["rank"] = te.groupby("date")["p"].rank(ascending=False, pct=True)
        caught = te[(te["y"] == 1)]
        recall = float((caught["rank"] <= 0.10).mean()) if len(caught) else None
        n_leavers = int(caught["emp_idx"].nunique())
        self.acc.append(dict(id=5, model="Attrition early warning", metrics={"ROC_AUC": auc, "recall_top10pct": recall,
                                                                          "leavers_in_test": n_leavers},
                             headline=f"{pct(recall)} of leavers caught",
                             plain=(f"Tested on the {n_leavers} people who resigned in the latest fully known period: "
                                    f"{pct(recall)} of them were already in the top 10% risk list up to 60 days before "
                                    f"they left. Ranking quality (ROC-AUC) {auc:.2f}.")))
        m = clf(max_iter=120, small=True).fit(S[ATTR_X], S["y"])
        f = P.person_features(D)
        f = f[self.live_mask(f) & P.act[:, D - 1]].copy()
        f["risk"] = m.predict_proba(f[ATTR_X])[:, 1]
        top = f.nlargest(int(self.cfg["top_n_people"]), "risk")
        out = self.person_cols(top["emp_idx"].to_numpy())
        out["risk"] = top["risk"].to_numpy()
        out["tenure_months"] = (top["tenure_days"] / 30.4).round(1).to_numpy()
        out["reason"] = [attrition_reason(r) for _, r in top.iterrows()]
        self.m5 = out
        print(f"  m5 attrition: AUC {auc}, recall@10% {recall} ({time.time() - t0:.1f}s)")

    # -------------------------------------------------------------------- 6
    def m6_eid(self):
        t0 = time.time()
        P = self.P
        near = set(self.cfg.get("near_districts", []))
        far = (~self.P.emp["home_district"].isin(near)).to_numpy(float)
        cal = self.att.drop_duplicates("date")[["date", "eid_reopen", "reopen_group"]]
        ev = cal[cal["eid_reopen"] > 0].sort_values("date")
        events = [(g, list(x["date"])) for g, x in ev.groupby("reopen_group", sort=False) if len(x) == 3]
        events.sort(key=lambda e: e[1][0])
        di = {d: i for i, d in enumerate(pd.to_datetime(P.dates))}

        def rows_for(t1, prev_t1, active_mask, ks=(1, 2, 3)):
            f = P.person_features(t1)
            f["far"] = far
            f["prev_day1_absent"] = np.where(P.act[:, prev_t1], P.absent[:, prev_t1], np.nan) if prev_t1 is not None else np.nan
            out = []
            for k in ks:
                g = f[active_mask(k)].copy()
                g["k"] = k
                out.append(g)
            return pd.concat(out, ignore_index=True)

        X = ["far", "tenure_days", "rate90", "rate180", "dept", "k", "prev_day1_absent", "night"]
        hist = []
        for j, (g, ds) in enumerate(events):
            t1 = di[ds[0]]
            prev = di[events[j - 1][1][0]] if j else None
            r = rows_for(t1, prev, lambda k: P.act[:, t1 + k - 1])
            r["y"] = 1 - P.absent[r["emp_idx"], t1 + r["k"] - 1]
            r["event"] = g
            hist.append(r)
        res = {"next_event": None, "by_dept": [], "history": [], "last_event": None}
        if not hist:
            self.acc.append(dict(id=6, model="Eid / holiday return", metrics={}, headline="no Eid yet",
                                 plain="No long holiday in the history yet, so this model cannot be tested."))
            self.m6 = res
            return
        H = pd.concat(hist, ignore_index=True)
        dept_name = dict(enumerate(self.P.emp["department"].astype("category").cat.categories))
        H["department"] = H["dept"].map(dept_name)
        for g, x in H.groupby("event", sort=False):
            res["history"].append({"event": g, "date": events[[e[0] for e in events].index(g)][1][0],
                                   "k1": x.loc[x.k == 1, "y"].mean(), "k2": x.loc[x.k == 2, "y"].mean(),
                                   "k3": x.loc[x.k == 3, "y"].mean()})
        last = events[-1][0]
        metrics, plain = {}, "Only one Eid in the history; the forecast uses its return curve."
        if len(events) >= 2:
            tr, te = H[H["event"] != last], H[H["event"] == last].copy()
            m = clf(max_iter=150).fit(tr[X], tr["y"])
            te["p"] = m.predict_proba(te[X])[:, 1]
            cmp_ = te.groupby(["department", "k"]).agg(actual=("y", "mean"), pred=("p", "mean")).reset_index()
            naive = tr.groupby(["department", "k"])["y"].mean().rename("naive")
            cmp_ = cmp_.join(naive, on=["department", "k"])
            mae = float(abs(cmp_["pred"] - cmp_["actual"]).mean())
            nmae = float(abs(cmp_["naive"] - cmp_["actual"]).mean())
            metrics = {"MAE_pct_points": mae * 100, "naive_MAE_pct_points": nmae * 100}
            plain = (f"Predicting {last} from earlier holidays only: the return % per department was off by "
                     f"{mae * 100:.1f} percentage points on average (days 1-3), versus {nmae * 100:.1f} points for "
                     f"simply repeating the average of past holidays.")
        self.acc.append(dict(id=6, model="Eid / holiday return", metrics=metrics,
                             headline=f"±{metrics.get('MAE_pct_points', float('nan')):.1f} pts" if metrics else "1 event",
                             plain=plain))
        m = clf(max_iter=150).fit(H[X], H["y"])
        # next long holiday after the data end
        fut = self.hol[(self.hol["type"] == "eid") & (self.hol["date"] > self.data_end)].sort_values("date")
        last_rows = H[H["event"] == last]
        last_dept = last_rows.groupby(["department", "k"])["y"].mean().unstack()
        res["last_event"] = {"name": last, "reopen": events[-1][1][0]}
        if len(fut):
            gname = fut.iloc[0]["group"] or fut.iloc[0]["name"]
            days = fut[fut["group"] == gname]["date"] if fut.iloc[0]["group"] else fut.iloc[:1]["date"]
            c = build_calendar(days.min() - pd.Timedelta(days=3), days.max() + pd.Timedelta(days=12), self.cfg, self.hol)
            reopen = list(c[(c["eid_reopen"] > 0) & (c["date"] > days.max())]["date"].iloc[:3])
            t = P.D
            act_mask = np.array([eid in self.active_now for eid in P.emp_ids]) & P.act[:, P.D - 1]
            f = rows_for(t, di[events[-1][1][0]], lambda k: act_mask)
            f["tenure_days"] = f["tenure_days"] + (reopen[0] - self.data_end).days if reopen else f["tenure_days"]
            f["p"] = m.predict_proba(f[X])[:, 1]
            f["department"] = f["dept"].map(dept_name)
            pr = f.groupby(["department", "k"])["p"].mean().unstack()
            cnt = f[f["k"] == 1].groupby("department").size()
            for d in pr.index:
                res["by_dept"].append({"department": d, "active": int(cnt.get(d, 0)),
                                       "pred_k1": pr.loc[d, 1], "pred_k2": pr.loc[d, 2], "pred_k3": pr.loc[d, 3],
                                       "last_k1": last_dept.loc[d, 1] if d in last_dept.index else None,
                                       "last_k2": last_dept.loc[d, 2] if d in last_dept.index else None,
                                       "last_k3": last_dept.loc[d, 3] if d in last_dept.index else None})
            tot = f.groupby("k")["p"].mean()
            res["next_event"] = {"name": gname, "closure_from": days.min(), "closure_to": days.max(),
                                 "reopen_dates": reopen, "factory_k1": tot.get(1), "factory_k2": tot.get(2),
                                 "factory_k3": tot.get(3),
                                 "expected_absent_k1": float(((1 - f.loc[f.k == 1, "p"]).sum()))}
        self.m6 = res
        print(f"  m6 eid: {len(events)} past events, {metrics} ({time.time() - t0:.1f}s)")

    # -------------------------------------------------------------------- 7
    def m7_overtime(self):
        hrs = float(self.cfg.get("standard_hours_per_day", 8))
        cov = float(self.cfg.get("ot_coverage_factor", 0.6))
        f = self.m1.copy()
        f["ot_hours"] = f["exp_absent"] * hrs * cov
        self.m7 = f[["date", "department", "line", "exp_absent", "ot_hours"]]
        te = self.m1_backtest
        err = float((abs(te["pred_abs"] - te["absent"]) * hrs * cov).mean())
        fac = te.groupby("date")[["pred_abs", "absent"]].sum()
        ferr = float((abs(fac["pred_abs"] - fac["absent"]) * hrs * cov).mean())
        self.acc.append(dict(id=7, model="Overtime need", metrics={"line_OT_MAE_hours": err, "factory_OT_MAE_hours": ferr},
                             headline=f"±{err:.0f} h per line/day",
                             plain=(f"Derived from the headcount forecast (predicted absent × {hrs:g} h × coverage "
                                    f"{cov:g}). Over the last {self.BT} working days the OT need per line was off by "
                                    f"{err:.1f} hours per day on average ({ferr:.0f} hours for the whole factory).")))

    # -------------------------------------------------------------------- 8
    def m8_anomalies(self):
        t0 = time.time()
        cfg = self.cfg
        since = self.data_end - pd.Timedelta(days=90)
        p = self.punches[self.punches["punch_datetime"] >= since.strftime("%Y-%m-%d")].copy()
        p["dt"] = pd.to_datetime(p["punch_datetime"])
        pdays = punch_days(p, self.emp, cfg)
        name = self.info["name"].to_dict()
        found = []

        def person(e):
            return {"emp_id": e, "name": name.get(e, "(not in master)"),
                    "department": self.info["department"].get(e, ""), "line": self.info["line"].get(e, "")}

        # --- a) buddy punching: IN punches within 15 s on the same device, repeatedly
        firsts = pdays[["emp_id", "work_date", "first_in"]].merge(
            p[["emp_id", "dt", "device_id"]].rename(columns={"dt": "first_in"}), on=["emp_id", "first_in"], how="left")
        firsts = firsts.sort_values(["work_date", "device_id", "first_in"]).reset_index(drop=True)
        pairs = []
        for lag in (1, 2, 3):
            nxt = firsts.shift(-lag)
            ok = (nxt["work_date"] == firsts["work_date"]) & (nxt["device_id"] == firsts["device_id"]) & \
                 ((nxt["first_in"] - firsts["first_in"]).dt.total_seconds().between(0, 15))
            a, b = firsts.loc[ok, "emp_id"].to_numpy(), nxt.loc[ok, "emp_id"].to_numpy()
            pairs.append(pd.DataFrame({"a": np.minimum(a, b), "b": np.maximum(a, b), "d": firsts.loc[ok, "work_date"].to_numpy(),
                                       "dev": firsts.loc[ok, "device_id"].to_numpy()}))
        pr = pd.concat(pairs).drop_duplicates(["a", "b", "d"])
        cnt = pr.groupby(["a", "b"]).agg(days=("d", "nunique"), first=("d", "min"), last=("d", "max"), dev=("dev", "first")).reset_index()
        pres_days = pdays.groupby("emp_id")["work_date"].apply(set)
        cand = cnt[cnt["days"] >= 8]
        buddy_ids = set()
        for r in cand.itertuples():
            both = len(pres_days.get(r.a, set()) & pres_days.get(r.b, set()))
            if both and r.days / both >= 0.3:
                buddy_ids |= {r.a, r.b}
                found.append({"type": "Buddy punching", "severity": "high", "people": [person(r.a), person(r.b)],
                              "date_from": r.first, "date_to": r.last, "count": int(r.days),
                              "evidence": f"IN punches within 15 seconds of each other on {r.days} of {both} days both "
                                          f"were present (device {r.dev}). Random chance is about 1-2%."})
        # --- b) impossible shifts
        pdays["span_h"] = (pdays["last_out"] - pdays["first_in"]).dt.total_seconds() / 3600
        imp = pdays[(pdays["out_before_in"]) | ((pdays["n_punches"] >= 2) & ((pdays["span_h"] < 1) | (pdays["span_h"] > 16)))]
        for r in imp.itertuples():
            if r.out_before_in:
                ev = f"OUT punch ({r.last_out:%H:%M}) recorded before the IN punch ({r.first_in:%H:%M})"
                kind = "Out before in"
            elif r.span_h < 1:
                ev, kind = f"Shift of only {r.span_h * 60:.0f} minutes ({r.first_in:%H:%M}-{r.last_out:%H:%M})", "Shift under 1 hour"
            else:
                ev, kind = f"Shift of {r.span_h:.1f} hours ({r.first_in:%d %b %H:%M} - {r.last_out:%d %b %H:%M})", "Shift over 16 hours"
            found.append({"type": "Impossible shift", "subtype": kind, "severity": "medium", "people": [person(r.emp_id)],
                          "date_from": r.work_date, "date_to": r.work_date, "count": 1, "evidence": ev})
        # --- c) off-day punches without OT approval
        cal = build_calendar(since, self.data_end + pd.Timedelta(days=1), cfg, self.hol).set_index("date")
        wd = pdays["work_date"].map(cal["is_working"])
        off = pdays[wd == False]  # noqa: E712
        appr = set()
        if paths.ot_approvals.exists():
            a = pd.read_csv(paths.ot_approvals, dtype=str)
            appr = set(a["emp_id"] + "|" + a["date"])
        off = off[~(off["emp_id"] + "|" + off["work_date"].dt.strftime("%Y-%m-%d")).isin(appr)]
        for r in off.itertuples():
            hn = cal.loc[r.work_date, "holiday_name"] or "Friday (weekly off)"
            found.append({"type": "Off-day punch", "severity": "low", "people": [person(r.emp_id)],
                          "date_from": r.work_date, "date_to": r.work_date, "count": int(r.n_punches),
                          "evidence": f"Punched on {hn} ({r.first_in:%H:%M}-{r.last_out:%H:%M}) with no OT approval on file"})
        # --- d) IsolationForest on each person's punch behaviour (last 90 days)
        sh = shift_minutes(cfg)
        st = pdays["emp_id"].map(self.info["shift"]).fillna("General").map(lambda s: sh.get(s, sh["General"])[0])
        pdays["in_min"] = (pdays["first_in"] - pdays["work_date"]).dt.total_seconds() / 60 - st
        pdays["single"] = (pdays["n_punches"] == 1).astype(float)
        work = pdays[wd == True]  # noqa: E712
        feat = work.groupby("emp_id").agg(in_mean=("in_min", "mean"), in_std=("in_min", "std"), span_mean=("span_h", "mean"),
                                          span_std=("span_h", "std"), single=("single", "mean"), days=("work_date", "size"))
        feat = feat[feat["days"] >= 20].fillna(0)
        iso = IsolationForest(n_estimators=200, contamination=0.02, random_state=RNG).fit(feat.drop(columns="days"))
        feat["score"] = -iso.score_samples(feat.drop(columns="days"))
        feat["out"] = iso.predict(feat.drop(columns=["days", "score"])) == -1
        z = (feat - feat.median()) / feat.std().replace(0, 1)
        labels = {"in_mean": ("average arrival", lambda v: f"{v:+.0f} min vs shift start"),
                  "in_std": ("arrival varies", lambda v: f"±{v:.0f} min day to day"),
                  "span_mean": ("average shift length", lambda v: f"{v:.1f} h"),
                  "span_std": ("shift length varies", lambda v: f"±{v:.1f} h"),
                  "single": ("days with only one punch", lambda v: f"{v * 100:.0f}%")}
        for e, r in feat[feat["out"]].sort_values("score", ascending=False).iterrows():
            top = z.loc[e, list(labels)].abs().sort_values(ascending=False).index[:2]
            ev = "; ".join(f"{labels[c][0]} {labels[c][1](r[c])} (typical {labels[c][1](feat[c].median())})" for c in top)
            found.append({"type": "Unusual punch pattern", "severity": "low", "people": [person(e)],
                          "date_from": since + pd.Timedelta(days=1), "date_to": self.data_end, "count": int(r["days"]),
                          "evidence": "Statistical outlier (IsolationForest): " + ev})
        order = {"high": 0, "medium": 1, "low": 2}
        found.sort(key=lambda x: (order[x["severity"]], -pd.Timestamp(x["date_to"]).value))
        self.m8 = found[:200]
        counts = pd.Series([x["type"] for x in found]).value_counts().to_dict()
        truth = read_json(paths.demo_truth, None)
        plain = (f"Rules check every punch of the last 90 days: {counts.get('Buddy punching', 0)} buddy-punching pairs, "
                 f"{counts.get('Impossible shift', 0)} impossible shifts, {counts.get('Off-day punch', 0)} off-day punches "
                 f"without approval, plus {counts.get('Unusual punch pattern', 0)} statistical outliers.")
        metrics = {"counts": counts}
        if truth:
            tb = {tuple(sorted(x)) for x in truth["buddy_pairs"]}
            fb = {tuple(sorted([x["people"][0]["emp_id"], x["people"][1]["emp_id"]])) for x in found if x["type"] == "Buddy punching"}
            ti = {(e, d) for e, d, _ in truth["impossible"] if pd.Timestamp(d) > since}
            fi = {(x["people"][0]["emp_id"], pd.Timestamp(x["date_from"]).strftime("%Y-%m-%d")) for x in found if x["type"] == "Impossible shift"}
            metrics.update(demo_buddy_recall=len(tb & fb) / max(1, len(tb)), demo_buddy_false=len(fb - tb),
                           demo_impossible_recall=len(ti & fi) / max(1, len(ti)))
            plain += (f" Demo check against the injected test anomalies: {len(tb & fb)} of {len(tb)} buddy pairs found "
                      f"({len(fb - tb)} false alarms); {pct(metrics['demo_impossible_recall'])} of impossible shifts found.")
        self.acc.append(dict(id=8, model="Punch anomalies", metrics=metrics, headline=f"{len(found)} found", plain=plain))
        print(f"  m8 anomalies: {counts} ({time.time() - t0:.1f}s)")

    # ---------------------------------------------------------------- export
    def export(self):
        n = int(self.cfg["top_n_people"])
        f = self.m1
        nxt = f[f["date"] == self.fdates[0]]
        fac7 = f.groupby("date").agg(expected_absent=("exp_absent", "sum"), expected_present=("exp_present", "sum"),
                                     required=("required", "sum"), active=("active", "sum")).reset_index()
        stale = (today_dhaka() - pd.Timedelta(days=1) - self.data_end).days
        hi_risk = int((self.m2_all["risk"] >= 0.30).sum())
        attr_alerts = int((self.m5["risk"] >= 0.25).sum())
        summary = {
            "factory": self.cfg.get("factory_name"), "data_end": self.data_end,
            "last_retrained": now_dhaka().strftime("%Y-%m-%d %H:%M"), "demo": bool(self.cfg.get("demo", {}).get("enabled")),
            "stale_days": int(stale), "next_day": self.fdates[0],
            "next_day_calendar": {k: (float(v) if isinstance(v, (int, float, np.floating, np.integer)) else v)
                                  for k, v in self.cal_next.items() if k in ("after_off", "post_payday", "eid_reopen")},
            "kpi": {"expected_absent": float(nxt["exp_absent"].sum()), "active": int(nxt["active"].sum()),
                    "expected_absent_pct": float(nxt["exp_absent"].sum() / max(1, nxt["active"].sum())),
                    "lines_below_required": int((nxt["status"] != "green").sum()), "lines_red": int((nxt["status"] == "red").sum()),
                    "lines_total": int(len(nxt)), "high_risk_people": hi_risk, "attrition_alerts": attr_alerts,
                    "chronic": int(len(self.m4)), "anomalies": int(len(self.m8)),
                    "anomalies_high": int(sum(1 for a in self.m8 if a["severity"] == "high")),
                    "expected_ot_hours_7d": float(self.m7["ot_hours"].sum()),
                    "recent_absence_rate": self.factory_rate30},
            "forecast_7d": fac7.to_dict("records"),
            "predicted_vs_actual": next(a["series"] for a in self.acc if a["id"] == 1),
            "next_eid": self.m6.get("next_event"),
        }
        write_json("summary.json", summary)
        write_json("headcount_forecast.json", {"dates": self.fdates, "rows": f[["date", "department", "line", "active",
                   "required", "exp_absent", "exp_present", "gap", "status"]].to_dict("records")})
        write_json("individual_risk.json", {"date": self.fdates[0], "factory_rate": self.factory_rate30,
                                            "people": self.m2.head(n).to_dict("records")})
        write_json("late_risk.json", self.m3)
        write_json("chronic.json", {"people": self.m4.to_dict("records")})
        write_json("attrition.json", {"horizon_days": self.cfg.get("attrition_horizon_days", 60),
                                      "people": self.m5.to_dict("records")})
        write_json("eid_return.json", self.m6)
        write_json("overtime.json", {"dates": self.fdates, "coverage_factor": self.cfg.get("ot_coverage_factor"),
                                     "hours_per_day": self.cfg.get("standard_hours_per_day"),
                                     "rows": self.m7.to_dict("records")})
        write_json("anomalies.json", {"window_from": self.data_end - pd.Timedelta(days=90), "window_to": self.data_end,
                                      "items": self.m8})
        write_json("accuracy.json", {"backtest_days": self.BT, "generated": now_dhaka().strftime("%Y-%m-%d %H:%M"),
                                     "models": sorted(self.acc, key=lambda a: a["id"])})
        if not (paths.out / "import_log.json").exists():
            write_json("import_log.json", [])

    def run(self):
        for step in [self.m1_headcount, self.m2_individual, self.m3_late, self.m4_chronic, self.m5_attrition,
                     self.m6_eid, self.m7_overtime, self.m8_anomalies]:
            step()
        self.export()


def main():
    t0 = time.time()
    Pipeline().run()
    print(f"train_predict done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
