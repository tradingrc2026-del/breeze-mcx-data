"""Gold Mini evening study on Breeze 1-second data.

Questions (for the 15:35 ATM short straddle held into the evening):
  1. Best time to exit to protect profit.
  2. Does any trailing stop help?
  3. Exact re-entry and exit times (exit early, re-sell ATM later, buy back before the close).
  4. Volume at ATM and ATM +/- 1 strike (500 apart), minute by minute, for scaling.

Times are measured against the session close (23:30 summer, 23:55 winter) so both
sessions line up: the live exit is close-10 (23:20 / 23:45).

Usage: python tools/goldm_evening_study.py DATA_DIR OUT_DIR
DATA_DIR holds GOLDMI/<FUT_|CE_|PE_...>/<YYYY-MM-DD>.csv.gz
"""
import json
import os
import re
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

LOT_RS = 10            # rupees per point per Gold Mini lot
COST_RT = 3.0          # points per lot for one buy-back of both legs (spread + charges), applied per round trip
STEP = 500

data_dir, out_dir = sys.argv[1], sys.argv[2]
DAY_FROM = sys.argv[3] if len(sys.argv) > 3 else "0000-00-00"      # optional date window
DAY_TO = sys.argv[4] if len(sys.argv) > 4 else "9999-99-99"
os.makedirs(out_dir, exist_ok=True)
root = os.path.join(data_dir, "GOLDMI")

pat = re.compile(r"^(CE|PE)_(\d{4}-\d{2}-\d{2})_(\d+)$")
files = defaultdict(dict)            # day -> {(right, expiry, strike): path}
for name in os.listdir(root):
    m = pat.match(name)
    if not m:
        continue
    right, exp, k = m.group(1), m.group(2), int(m.group(3))
    for f in os.listdir(os.path.join(root, name)):
        if f.endswith(".csv.gz"):
            files[f[:10]][(right, exp, k)] = os.path.join(root, name, f)


def tsec(ts):
    return ts.dt.hour * 3600 + ts.dt.minute * 60 + ts.dt.second


def load(path):
    d = pd.read_csv(path, usecols=["datetime", "close", "volume"])
    d["datetime"] = pd.to_datetime(d["datetime"])
    d = d.sort_values("datetime")
    d["s"] = tsec(d["datetime"])
    return d


def series(d, s0, s1):
    """Last traded price per second (updates only on seconds with volume), and volume per second."""
    grid = np.arange(s0, s1 + 1)
    px = pd.Series(np.nan, index=grid)
    vol = pd.Series(0.0, index=grid)
    dd = d[(d.s >= s0) & (d.s <= s1)]
    traded = dd[dd.volume > 0]
    px.loc[traded.s.values] = traded.close.values
    vol.loc[dd.s.values] = dd.volume.values
    first = d[d.s <= s0]
    if px.isna().iloc[0]:
        px.iloc[0] = first.close.iloc[-1] if len(first) else (dd.close.iloc[0] if len(dd) else np.nan)
    return px.ffill(), vol


days_out = []
vol_rows = []
paths = {}            # day -> dict with straddle series etc.

for day in sorted(files):
    if not (DAY_FROM <= day <= DAY_TO):
        continue
    contracts = files[day]
    exps = sorted({e for (_, e, _) in contracts if e > day})
    if not exps:
        continue
    exp = exps[0]
    strikes = sorted({k for (r, e, k) in contracts if e == exp and (("CE", e, k) in contracts) and (("PE", e, k) in contracts)})
    if len(strikes) < 3:
        continue
    loaded = {}
    for k in strikes:
        loaded[k] = (load(contracts[("CE", exp, k)]), load(contracts[("PE", exp, k)]))
    # MCX closes 23:55 while US daylight saving is off, else 23:30
    winter = ("2025-11-03" <= day <= "2026-03-08") or day >= "2026-11-02" or day <= "2025-03-07"
    close_s = 23 * 3600 + (55 if winter else 30) * 60
    S0, S1 = 15 * 3600 + 30 * 60, close_s - 1
    ser = {k: (series(c, S0, S1), series(p, S0, S1)) for k, (c, p) in loaded.items()}

    def synth_fwd(sec, ser=ser):           # bind this day's series (no late binding)
        best = None
        for k, ((cp, _), (pp, _)) in ser.items():
            c, p = cp.loc[sec], pp.loc[sec]
            if np.isnan(c) or np.isnan(p):
                continue
            if best is None or abs(c - p) < best[0]:
                best = (abs(c - p), k + c - p)
        return best[1] if best else np.nan

    e_sec = 15 * 3600 + 35 * 60 + 30
    F0 = synth_fwd(e_sec)
    if np.isnan(F0):
        continue
    k_live = int(round(F0 / 1000) * 1000)            # live rule: multiples of 1,000
    if k_live not in ser:
        k_live = min(ser, key=lambda k: abs(k - F0))
    (cp, cv), (pp, pv) = ser[k_live]
    strad = (cp + pp)
    entry = float(strad.loc[15 * 3600 + 35 * 60: 15 * 3600 + 36 * 60].mean())
    pnl = entry - strad                                # points per lot, per second
    dte = (pd.Timestamp(exp) - pd.Timestamp(day)).days
    paths[day] = dict(pnl=pnl, close=close_s, entry=entry, k=k_live, F0=F0, ser=ser, synth=synth_fwd, dte=dte, exp=exp)
    days_out.append(dict(day=day, exp=exp, dte=dte, close=f"{close_s // 3600}:{close_s % 3600 // 60:02d}", F0=round(F0, 1),
                         strike=k_live, entry=round(entry, 1), n_strikes=len(strikes)))

    # volume by minute, dynamic ATM (nearest 500 to synthetic forward each minute)
    for m in range(15 * 60 + 30, close_s // 60):
        sec = m * 60 + 30
        F = synth_fwd(sec)
        if np.isnan(F):
            continue
        atm = int(round(F / STEP) * STEP)
        row = dict(day=day, min_to_close=close_s // 60 - m, hhmm=f"{m // 60}:{m % 60:02d}")
        for off in (-1, 0, 1):
            k = atm + off * STEP
            if k in ser:
                (_, cvv), (_, pvv) = ser[k]
                row[f"ce_{off}"] = float(cvv.loc[m * 60: m * 60 + 59].sum())
                row[f"pe_{off}"] = float(pvv.loc[m * 60: m * 60 + 59].sum())
                row[f"zero_s_{off}"] = int(((cvv.loc[m * 60: m * 60 + 59] == 0) & (pvv.loc[m * 60: m * 60 + 59] == 0)).sum())
        vol_rows.append(row)

days = pd.DataFrame(days_out)
days.to_csv(os.path.join(out_dir, "days.csv"), index=False)
vol = pd.DataFrame(vol_rows)
vol.to_csv(os.path.join(out_dir, "volume_by_minute.csv"), index=False)
N = len(paths)
res = {"days": N, "first_day": days.day.min(), "last_day": days.day.max(),
       "summer_days": int((days.close == "23:30").sum()), "winter_days": int((days.close == "23:55").sum())}


def at(p, close_s, mins_before):
    return float(p["pnl"].loc[close_s - mins_before * 60])


# ---------- 1. exit time ----------
rows = []
for mb in list(range(240, 4, -5)) + [4, 3, 2, 1]:
    v = np.array([at(p, p["close"], mb) for p in paths.values()])
    base = np.array([at(p, p["close"], 10) for p in paths.values()])
    d = v - base
    rows.append(dict(min_before_close=mb, mean_pts=v.mean(), median_pts=np.median(v), total_rs=v.sum() * LOT_RS,
                     vs_live_mean=d.mean(), vs_live_t=(d.mean() / (d.std(ddof=1) / np.sqrt(len(d)))) if d.std() > 0 else 0,
                     beats_live_pct=(d > 0).mean() * 100))
exit_tbl = pd.DataFrame(rows)
exit_tbl.to_csv(os.path.join(out_dir, "q1_exit_time.csv"), index=False)

# decay vs risk per 10-minute band in the last 4 hours (change in straddle P&L within the band)
band = []
for a in range(240, 0, -10):
    ch = np.array([at(p, p["close"], max(a - 10, 1)) - at(p, p["close"], a) for p in paths.values()])
    band.append(dict(band=f"close-{a} to close-{max(a - 10, 1)}", mean_gain_pts=ch.mean(), sd_pts=ch.std(ddof=1),
                     worst_pts=ch.min(), best_pts=ch.max(), up_pct=(ch > 0).mean() * 100))
pd.DataFrame(band).to_csv(os.path.join(out_dir, "q1_decay_by_band.csv"), index=False)

# ---------- 2. trailing stops on the Gold straddle (points per lot) ----------
def run_trail(p, start, give, gate_mb, lock=None, live_mb=10):
    s_end = p["close"] - live_mb * 60
    gate = p["close"] - gate_mb * 60 if gate_mb else 15 * 3600 + 36 * 60
    x = p["pnl"].loc[15 * 3600 + 36 * 60: s_end].values
    secs = np.arange(15 * 3600 + 36 * 60, s_end + 1)
    peak = -1e9
    for i, v in enumerate(x):
        if secs[i] < gate:
            continue
        peak = max(peak, v)
        if peak >= start:
            floor = peak - give if lock is None else max(lock, peak - give)
            if v <= floor:
                return v - 2.0, True            # extra 2 pts for a hurried exit
    return x[-1], False


trail_rows = []
hold = np.array([at(p, p["close"], 10) for p in paths.values()])
for gate in (0, 180, 120, 90, 60, 30):
    for start in (50, 75, 100, 150, 200, 300):
        for give in (25, 50, 75, 100, 150):
            if give >= start + 50:
                continue
            r = [run_trail(p, start, give, gate) for p in paths.values()]
            v = np.array([a for a, _ in r]); hits = sum(b for _, b in r)
            d = v - hold
            trail_rows.append(dict(gate_min_before_close=gate or "none", start_pts=start, giveback_pts=give, hits=hits,
                                   total_vs_hold_pts=d.sum(), mean_vs_hold=d.mean(),
                                   t=(d.mean() / (d.std(ddof=1) / np.sqrt(len(d)))) if d.std() > 0 else 0,
                                   worst_day=v.min(), hold_worst=hold.min()))
trail = pd.DataFrame(trail_rows).sort_values("total_vs_hold_pts", ascending=False)
trail.to_csv(os.path.join(out_dir, "q2_trailing.csv"), index=False)

# ---------- 3. exit + re-entry ----------
DIAG = defaultdict(int)


def reentry_leg(p, t2_mb, t3_mb, step=500):
    s2, s3 = p["close"] - t2_mb * 60, p["close"] - t3_mb * 60
    F = p["synth"](s2)
    if np.isnan(F):
        DIAG["no_forward"] += 1
        return np.nan
    k = int(round(F / step) * step)
    if k not in p["ser"]:
        near = min(p["ser"], key=lambda x: abs(x - F))
        if abs(near - F) > 500:
            DIAG["strike_not_downloaded"] += 1
            return np.nan
        DIAG["used_nearest_downloaded_strike"] += 1
        k = near
    DIAG["ok"] += 1
    (cp, _), (pp, _) = p["ser"][k]
    e = float((cp + pp).loc[s2: s2 + 30].mean())          # 30 s to work the entry
    x = float((cp + pp).loc[s3])
    return e - x - COST_RT


re_rows = []
for t2 in range(45, 14, -1):
    for t3 in (15, 12, 10, 9, 8, 7, 6, 5):
        if t3 >= t2:
            continue
        for st in (500, 1000):
            v = np.array([reentry_leg(p, t2, t3, st) for p in paths.values()])
            ok = v[~np.isnan(v)]
            if len(ok) < max(3, N // 2):
                continue
            half = len(ok) // 2
            re_rows.append(dict(reenter_min_before_close=t2, exit_min_before_close=t3, strike_step=st, days=len(ok),
                                mean_pts=ok.mean(), median_pts=np.median(ok), win_pct=(ok > 0).mean() * 100,
                                worst_pts=ok.min(), t=ok.mean() / (ok.std(ddof=1) / np.sqrt(len(ok))),
                                first_half_mean=ok[:half].mean(), second_half_mean=ok[half:].mean()))
print("re-entry rows:", len(re_rows), flush=True)
re_tbl = pd.DataFrame(re_rows)
if len(re_tbl):
    re_tbl = re_tbl.sort_values("mean_pts", ascending=False)
re_tbl.to_csv(os.path.join(out_dir, "q3_reentry_leg.csv"), index=False)

# full plan: exit main at T1, re-enter half size at T2, exit at T3; compare with holding to close-10
plan_rows = []
# variants: (share exited at T1, re-entry size at T2); whatever is not exited at T1 is held to T3
VARIANTS = {"full_out_half_back": (1.0, 0.5), "full_out_full_back": (1.0, 1.0), "half_out_hold_half": (0.5, 0.0)}
plist = list(paths.values())
main_at = {mb: np.array([at(p, p["close"], mb) for p in plist]) for mb in range(5, 61)}
re_cache = {}
for t2 in range(40, 14, -1):
    for t3 in (12, 11, 10, 9, 8):
        if t3 < t2:
            re_cache[(t2, t3)] = np.nan_to_num(np.array([reentry_leg(p, t2, t3, 1000) for p in plist]))
for t1 in range(60, 19, -1):
    for t2 in range(min(t1 - 1, 40), 14, -1):
        for t3 in (12, 11, 10, 9, 8):
            if t3 >= t2:
                continue
            for name, (f, g) in VARIANTS.items():
                if g == 0 and t2 != min(t1 - 1, 40):
                    continue                     # no re-entry: T2 is irrelevant, keep one row
                d = f * main_at[t1] + (1 - f) * main_at[t3] + g * re_cache[(t2, t3)] - main_at[10]
                plan_rows.append(dict(variant=name, main_exit_mb=t1, reenter_mb=t2 if g else None, reexit_mb=t3,
                                      total_vs_hold_pts=d.sum(), mean_vs_hold=d.mean(),
                                      t=d.mean() / (d.std(ddof=1) / np.sqrt(len(d))), better_days_pct=(d > 0).mean() * 100,
                                      worst_vs_hold=d.min()))
plan = pd.DataFrame(plan_rows).sort_values("total_vs_hold_pts", ascending=False)
plan.to_csv(os.path.join(out_dir, "q3_full_plan.csv"), index=False)

# ---------- 4. volume summary ----------
vsum = []
if len(vol):
    vol["band"] = (vol.min_to_close - 1) // 15 * 15 + 15          # 15-minute bands before close
    for b, g in vol.groupby("band"):
        row = dict(min_before_close=f"{b - 15}-{b}", minutes=len(g))
        for off in (-1, 0, 1):
            for side in ("ce", "pe"):
                col = f"{side}_{off}"
                if col in g:
                    s = g[col].dropna()
                    row[f"{side}{off:+d}_median"] = s.median()
                    row[f"{side}{off:+d}_p10"] = s.quantile(0.10)
            zc = f"zero_s_{off}"
            if zc in g:
                row[f"no_trade_seconds{off:+d}"] = g[zc].mean()
        vsum.append(row)
vsum = pd.DataFrame(vsum).sort_values("minutes", ascending=False)
vsum.to_csv(os.path.join(out_dir, "q4_volume_by_band.csv"), index=False)

# ---------- late surge check by clock time ----------
def clk(h, m):
    return h * 3600 + m * 60


surge_rows = []
for day, p in paths.items():
    last = p["close"] - 1
    def sv(sec, k=None):
        sec = min(sec, last)
        if k is None:
            return p["entry"] - float(p["pnl"].loc[sec])          # 15:35 strike straddle
        (cp, _), (pp, _) = p["ser"][k]
        return float(cp.loc[sec] + pp.loc[sec])
    F = p["synth"](clk(23, 0))
    ka = int(round(F / 1000) * 1000) if not np.isnan(F) else None
    if ka not in p["ser"]:
        ka = min(p["ser"], key=lambda x: abs(x - F)) if not np.isnan(F) else None
    row = dict(day=day, session="winter" if p["close"] > clk(23, 40) else "summer", dte=p["dte"])
    for a, b in ((clk(23, 0), clk(23, 20)), (clk(23, 10), clk(23, 20)), (clk(23, 20), clk(23, 30)),
                 (clk(23, 15), clk(23, 30)), (clk(23, 30), clk(23, 45)), (clk(22, 30), clk(23, 0))):
        tag = f"{a // 3600}{a % 3600 // 60:02d}_{b // 3600}{b % 3600 // 60:02d}"
        if a >= last:
            continue
        row[f"live_{tag}"] = sv(b) - sv(a)
        if ka is not None:
            base = sv(a, ka)
            row[f"atm_{tag}"] = sv(b, ka) - base
            row[f"atm_{tag}_pct"] = (sv(b, ka) - base) / base * 100 if base > 0 else np.nan
    surge_rows.append(row)
surge = pd.DataFrame(surge_rows)
surge.to_csv(os.path.join(out_dir, "surge_by_day.csv"), index=False)
sg = []
if len(surge):
    surge["period"] = np.where(surge.day < "2026-10-15", "A: before 15 Oct", "B: from 15 Oct")
    surge["week"] = pd.to_datetime(surge.day).dt.to_period("W").astype(str)
    cols = [c for c in surge.columns if c.startswith(("atm_", "live_"))]
    for (per, ses), g in surge.groupby(["period", "session"]):
        r = dict(period=per, session=ses, days=len(g))
        for c in cols:
            x = g[c].dropna()
            if len(x) > 2:
                r[c + "_mean"] = x.mean()
                r[c + "_rise_pct_days"] = (x > 0).mean() * 100
                r[c + "_t"] = x.mean() / (x.std(ddof=1) / np.sqrt(len(x))) if x.std() > 0 else 0
        sg.append(r)
    pd.DataFrame(sg).to_csv(os.path.join(out_dir, "surge_by_period.csv"), index=False)
    wk = surge.groupby("week")[[c for c in cols if c.endswith("_pct") or c.startswith("atm_2320_2330")]].mean()
    wk["days"] = surge.groupby("week").size()
    wk.to_csv(os.path.join(out_dir, "surge_by_week.csv"))
res["surge_by_period"] = sg

res["exit_best"] = exit_tbl.sort_values("mean_pts", ascending=False).head(5).to_dict("records")
res["exit_live"] = exit_tbl[exit_tbl.min_before_close == 10].to_dict("records")
res["trail_top"] = trail.head(8).to_dict("records")
res["reentry_top"] = re_tbl.head(10).to_dict("records")
res["reentry_diag"] = dict(DIAG)
res["plan_top"] = plan.head(10).to_dict("records")
res["hold_total_pts"] = float(hold.sum())
with open(os.path.join(out_dir, "summary.json"), "w") as f:
    json.dump(res, f, indent=1, default=float)
print("days analysed:", N, flush=True)      # this repo is public: results go to Drive only, nothing else in the log
