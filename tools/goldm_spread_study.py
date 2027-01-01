"""Gold Mini: spread the 15:35 short straddle over three strikes (ATM-500, ATM, ATM+500).

Compares, on Breeze 1-second data, a single 15:35 ATM straddle (strike in multiples of 1,000,
the live rule) with the same lots split equally over ATM-500 / ATM / ATM+500:
  * volume at the strikes actually traded in each window (entry, main exit, re-entry, final exit)
    and the lots per leg that could be worked in a 5-minute window at a given share of volume;
  * three exit plans:
      hold      - hold everything to the final exit window (live rule)
      full_re   - buy back all in the main exit window, re-sell all in the re-entry window
                  (new ATM, spread the same way), buy back in the final exit window
      half_re   - as full_re but re-sell half the lots.
Prices: last traded price, averaged over the minutes of each window (one slice a minute).

Usage: python tools/goldm_spread_study.py DATA_DIR OUT_DIR [DAY_FROM] [DAY_TO]
Winter session only (close 23:55); summer days are skipped.
"""
import json
import os
import re
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

COST_RT = 3.0                 # points per lot per extra round trip (both legs: spread + charges)
PARTICIPATION = (0.05, 0.10, 0.20)
WINDOWS = {                   # name: (start hh, mm), 5 one-minute slices
    "entry_1535": (15, 35),
    "main_exit_2310": (23, 10),
    "reentry_2321": (23, 21),
    "final_exit_2345": (23, 45),
}

data_dir, out_dir = sys.argv[1], sys.argv[2]
DAY_FROM = sys.argv[3] if len(sys.argv) > 3 else "0000-00-00"
DAY_TO = sys.argv[4] if len(sys.argv) > 4 else "9999-99-99"
os.makedirs(out_dir, exist_ok=True)
root = os.path.join(data_dir, "GOLDMI")

pat = re.compile(r"^(CE|PE)_(\d{4}-\d{2}-\d{2})_(\d+)$")
files = defaultdict(dict)
for name in os.listdir(root):
    m = pat.match(name)
    if not m:
        continue
    right, exp, k = m.group(1), m.group(2), int(m.group(3))
    for f in os.listdir(os.path.join(root, name)):
        if f.endswith(".csv.gz"):
            files[f[:10]][(right, exp, k)] = os.path.join(root, name, f)


def winter(day):
    return ("2025-11-03" <= day <= "2026-03-08") or day >= "2026-11-02" or day <= "2025-03-07"


def load(path, s0, s1):
    d = pd.read_csv(path, usecols=["datetime", "close", "volume"])
    d["datetime"] = pd.to_datetime(d["datetime"])
    d = d.sort_values("datetime")
    d["s"] = d.datetime.dt.hour * 3600 + d.datetime.dt.minute * 60 + d.datetime.dt.second
    grid = np.arange(s0, s1 + 1)
    px = pd.Series(np.nan, index=grid)
    vol = pd.Series(0.0, index=grid)
    dd = d[(d.s >= s0) & (d.s <= s1)]
    dd = dd.groupby("s").agg(close=("close", "last"), volume=("volume", "sum")).reset_index()
    tr = dd[dd.volume > 0]
    px.loc[tr.s.values] = tr.close.values
    vol.loc[dd.s.values] = dd.volume.values
    if np.isnan(px.iloc[0]):
        before = d[d.s <= s0]
        px.iloc[0] = before.close.iloc[-1] if len(before) else (dd.close.iloc[0] if len(dd) else np.nan)
    return px.ffill(), vol


def clk(h, m, s=0):
    return h * 3600 + m * 60 + s


rows, cap_rows = [], []
diag = defaultdict(int)
for day in sorted(files):
    if not (DAY_FROM <= day <= DAY_TO):
        continue
    if not winter(day):
        diag["summer_skipped"] += 1
        continue
    c = files[day]
    exps = sorted({e for (_, e, _) in c if e > day})
    if not exps:
        continue
    exp = exps[0]
    strikes = sorted({k for (r, e, k) in c if e == exp and ("CE", e, k) in c and ("PE", e, k) in c})
    if len(strikes) < 3:
        diag["too_few_strikes"] += 1
        continue
    S0, S1 = clk(15, 30), clk(23, 54, 59)
    ser = {k: (load(c[("CE", exp, k)], S0, S1), load(c[("PE", exp, k)], S0, S1)) for k in strikes}

    def fwd(sec):
        best = None
        for k, ((cp, _), (pp, _)) in ser.items():
            a, b = cp.loc[sec], pp.loc[sec]
            if np.isnan(a) or np.isnan(b):
                continue
            if best is None or abs(a - b) < best[0]:
                best = (abs(a - b), k + a - b)
        return best[1] if best else np.nan

    def strad_win(k, win):              # mean straddle over the window's 5 one-minute slices (at :30)
        h, m = WINDOWS[win]
        (cp, _), (pp, _) = ser[k]
        secs = [clk(h, m + i, 30) for i in range(5)]
        return float(np.mean([cp.loc[s] + pp.loc[s] for s in secs]))

    def vol_win(k, win):                # lots traded in the window, per leg
        h, m = WINDOWS[win]
        (_, cv), (_, pv) = ser[k]
        a, b = clk(h, m), clk(h, m + 4, 59)
        return float(cv.loc[a:b].sum()), float(pv.loc[a:b].sum())

    def sets(sec):
        F = fwd(sec)
        if np.isnan(F):
            return None
        k0 = int(round(F / 1000) * 1000)
        if k0 not in ser:
            return None
        out = {"single_atm": [("CE", k0, 1.0), ("PE", k0, 1.0)],
               "three_strikes": [(r, k, 1 / 3) for k in (k0 - 500, k0, k0 + 500) for r in ("CE", "PE")],
               # busy legs only: calls at ATM and above, puts at ATM and below (no in-the-money legs)
               "atm_otm_2": [("CE", k0, .5), ("CE", k0 + 500, .5), ("PE", k0, .5), ("PE", k0 - 500, .5)],
               "atm_otm_3": [("CE", k0 + i, 1 / 3) for i in (0, 500, 1000)] + [("PE", k0 - i, 1 / 3) for i in (0, 500, 1000)]}
        return {n: (legs if all(k in ser for _, k, _ in legs) else None) for n, legs in out.items()}

    E, R = sets(clk(15, 35, 30)), sets(clk(23, 21, 0))
    if E is None:
        diag["no_entry_strike"] += 1
        continue
    R = R or {}

    def leg_px(r, k, a, b=None):
        (cp, cv), (pp, pv) = ser[k]
        x = cp if r == "CE" else pp
        return float(x.loc[a:b].mean()) if b else float(x.loc[a])

    def legs_win(legs, win):            # weighted sum of leg prices averaged over the window slices
        h, m = WINDOWS[win]
        return float(np.mean([sum(w * leg_px(r, k, clk(h, m + i, 30)) for r, k, w in legs) for i in range(5)]))

    def legs_entry(legs):
        return sum(w * leg_px(r, k, clk(15, 35), clk(15, 36)) for r, k, w in legs)

    def leg_vol(r, k, win):
        h, m = WINDOWS[win]
        (_, cv), (_, pv) = ser[k]
        v = cv if r == "CE" else pv
        return float(v.loc[clk(h, m): clk(h, m + 4, 59)].sum())

    for setup, ke in E.items():
        kr = R.get(setup)
        if ke is None:
            diag[f"{setup}_entry_strikes_missing"] += 1
            continue
        entry = legs_entry(ke)
        main_x = legs_win(ke, "main_exit_2310")
        hold = entry - legs_win(ke, "final_exit_2345")
        r = dict(day=day, setup=setup, legs_entry=" ".join(f"{a}{k}" for a, k, _ in ke), hold=hold,
                 main_exit_only=entry - main_x)
        if kr is not None:
            re_leg = legs_win(kr, "reentry_2321") - legs_win(kr, "final_exit_2345") - COST_RT
            r.update(legs_reentry=" ".join(f"{a}{k}" for a, k, _ in kr), reentry_leg=re_leg,
                     full_re=(entry - main_x) + re_leg, half_re=(entry - main_x) + 0.5 * re_leg)
        else:
            diag[f"{setup}_reentry_strikes_missing"] += 1
        rows.append(r)
        # capacity (lots of the whole position per leg side): each leg gets weight w of the lots,
        # so position lots = min over legs of (participation * leg volume / w)
        for win, legs in (("entry_1535", ke), ("main_exit_2310", ke), ("final_exit_2345_hold", ke),
                          ("reentry_2321", kr), ("final_exit_2345_reentry", kr)):
            if legs is None:
                continue
            w_ = "final_exit_2345" if win.startswith("final") else win
            lim = min(leg_vol(a, k, w_) / w for a, k, w in legs)
            cr = dict(day=day, setup=setup, window=win, total_leg_lots=sum(leg_vol(a, k, w_) for a, k, _ in legs))
            for p in PARTICIPATION:
                cr[f"cap_{int(p * 100)}pct"] = p * lim
            cap_rows.append(cr)

df = pd.DataFrame(rows)
cap = pd.DataFrame(cap_rows)
df.to_csv(os.path.join(out_dir, "spread_by_day.csv"), index=False)
cap.to_csv(os.path.join(out_dir, "spread_capacity_by_day.csv"), index=False)


def tstat(x):
    x = x.dropna()
    return float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 2 and x.std() > 0 else 0.0


summ = []
for setup, g in df.groupby("setup"):
    g = g.dropna(subset=["full_re"])
    r = dict(setup=setup, days=len(g))
    for col in ("hold", "main_exit_only", "reentry_leg", "full_re", "half_re"):
        r[f"{col}_mean"] = g[col].mean()
        r[f"{col}_median"] = g[col].median()
        r[f"{col}_worst"] = g[col].min()
    for col in ("full_re", "half_re", "main_exit_only"):
        d = g[col] - g["hold"]
        r[f"{col}_vs_hold_mean"] = d.mean()
        r[f"{col}_vs_hold_t"] = tstat(d)
        r[f"{col}_vs_hold_better_pct"] = (d > 0).mean() * 100
    r["hold_sd"] = g["hold"].std()
    r["full_re_sd"] = g["full_re"].std()
    r["half_re_sd"] = g["half_re"].std()
    summ.append(r)
summ = pd.DataFrame(summ)
# paired difference: three strikes minus single, same days
if len(df):
    w = df.pivot_table(index="day", columns="setup", values=["hold", "full_re", "half_re"])
    pair = {}
    for col in ("hold", "full_re", "half_re"):
        if (col, "three_strikes") in w and (col, "single_atm") in w:
            d = (w[(col, "three_strikes")] - w[(col, "single_atm")]).dropna()
            pair[col] = dict(days=len(d), three_minus_single_mean=d.mean(), t=tstat(d))
        for alt in ("atm_otm_2", "atm_otm_3"):
            if (col, alt) in w and (col, "single_atm") in w:
                d = (w[(col, alt)] - w[(col, "single_atm")]).dropna()
                pair[f"{col}_{alt}"] = dict(days=len(d), minus_single_mean=d.mean(), t=tstat(d))
else:
    pair = {}
summ.to_csv(os.path.join(out_dir, "spread_summary.csv"), index=False)

csum = []
for (setup, win), g in cap.groupby(["setup", "window"]):
    r = dict(setup=setup, window=win, days=len(g))
    for col in [c for c in g.columns if c.startswith("cap_")] + ["total_leg_lots"]:
        r[f"{col}_median"] = g[col].median()
        r[f"{col}_p10"] = g[col].quantile(0.10)
        r[f"{col}_min"] = g[col].min()
    csum.append(r)
csum = pd.DataFrame(csum)
csum.to_csv(os.path.join(out_dir, "spread_capacity_summary.csv"), index=False)

with open(os.path.join(out_dir, "summary.json"), "w") as f:
    json.dump(dict(diag=dict(diag), pnl=summ.to_dict("records"), paired=pair,
                   capacity=csum.to_dict("records")), f, indent=1, default=float)
print("days analysed:", df.day.nunique() if len(df) else 0, flush=True)   # public repo: results go to Drive only
