"""1) Backtest fills (1-minute candles, open price, stops on candle close) against second-by-second fills on the same days.
2) Straddle price in 15-second windows around entry and exit, always at one fixed strike per day."""
import glob, os, re, sys, collections, datetime as dt
import numpy as np, pandas as pd
from numba import njit

def panel(df, t0, n):
    d = pd.to_datetime(df.datetime); df = df.assign(s=d.dt.hour*3600 + d.dt.minute*60 + d.dt.second - t0, k=df.strike.astype(float).astype(int), r=df.right.astype(str).str.upper().str[0])
    df = df[(df.s >= 0) & (df.s < n) & (df.close > 0)].drop_duplicates(["r", "k", "s"], keep="last")
    K = sorted(set(df.k[df.r == "C"]) & set(df.k[df.r == "P"])); out = {}
    for r in "CP":
        g = df[df.r == r]; P = lambda c: g.pivot(index="s", columns="k", values=c).reindex(index=range(n), columns=K).astype(float)
        c, o, h, l, v = (P(x) for x in ("close", "open", "high", "low", "volume")); ty = (c + o + h + l)/4
        age = pd.DataFrame(np.where(c.notna(), np.arange(n)[:, None], np.nan)).ffill().to_numpy()
        out[r] = dict(raw=ty.to_numpy(), L=c.ffill().to_numpy(), T=ty.ffill().to_numpy(), O=o.bfill(limit=59).to_numpy(), v=v.fillna(0).to_numpy(), age=np.arange(n)[:, None] - age)
    return np.array(K), out

def atm(G, t, maxage=20):
    g = np.abs(G["C"]["L"][t] - G["P"]["L"][t]); g = np.where((G["C"]["age"][t] <= maxage) & (G["P"]["age"][t] <= maxage), g, np.nan)
    return None if np.isnan(g).all() else int(np.nanargmin(g))

@njit(cache=True)
def sim(LC, LP, TC, TP, OC, OP, t0, t1, live, sl):
    """live=1: watches every second, fills 2-3 s after the signal. live=0: watches 1-minute closes, fills at the next open."""
    L = (LC, LP); T = (TC, TP); O = (OC, OP); lag = 2
    e = np.zeros(2); x = np.full(2, np.nan); best = np.full(2, 1e18); first = -1; stops = 0
    for i in range(2): e[i] = (T[i][t0+lag] + T[i][t0+lag+1])/2 if live else O[i][t0]
    t = t0 + (5 if live else 59); step = 1 if live else 60
    while t < t1:
        for i in range(2):
            if not np.isnan(x[i]): continue
            p = L[i][t]; lv = e[i]*(1+sl); pr = (e[i]-best[i])/e[i]
            if pr >= .4: lv = min(lv, e[i]*(1 - .01 - np.floor((pr-.4)/.01 + 1e-9)*.01))
            if first >= 0 and first != i: lv = min(lv, e[i])
            if p >= lv:
                x[i] = (T[i][min(t+lag, t1+3)] + T[i][min(t+lag+1, t1+3)])/2 if live else O[i][t+1]
                if first < 0: first = i
                stops += 1
            else: best[i] = min(best[i], p)
        t += step
    for i in range(2):
        if np.isnan(x[i]): x[i] = (T[i][t1+lag] + T[i][t1+lag+1])/2 if live else O[i][t1]
    return e[0]+e[1]-x[0]-x[1], e[0]+e[1]+x[0]+x[1], e[0]+e[1], stops

def bucket(G, j, a, w=15):
    s = 0.
    for r in "CP":
        x = G[r]["raw"][a:a+w, j]; x = x[~np.isnan(x)]
        if len(x) == 0:
            if G[r]["age"][a+w-1, j] > 30: return np.nan
            x = G[r]["T"][a+w-1:a+w, j]
        s += x.mean()
    return s

def roll(G, j, a, b):
    s = 0.
    for r in "CP":
        x = G[r]["raw"][a:b, j]; x = np.diff(x[~np.isnan(x)])
        if len(x) < 100: return np.nan
        c = np.mean((x[1:]-x.mean())*(x[:-1]-x.mean())); s += np.sqrt(max(-c, 0))
    return s

def tslip(G, j, t):
    """signed move from the candle open to 2-3 s (and 5 s) later, straddle"""
    o = sum(G[r]["O"][t, j] for r in "CP"); a = sum((G[r]["T"][t+2, j]+G[r]["T"][t+3, j])/2 for r in "CP"); b = sum(G[r]["T"][t+5, j] for r in "CP")
    return o, a, b

A, B, C, V = [], [], [], []
def index(ix, day, df):
    t0 = 9*3600 + 900; n = 22500; S = lambda h, m, s=0: h*3600 + m*60 + s - t0
    K, G = panel(df, t0, n); dte = (pd.Timestamp(df.expiry.iloc[0]).date() - dt.date.fromisoformat(day)).days; base = (ix, day, dte)
    j = atm(G, S(9, 20))
    if j is None: return
    prem = sum(G[r]["L"][S(9, 20), j] for r in "CP")
    for a in range(S(9, 19), S(9, 25), 15): B.append(base + ("entry", a + t0, K[j], prem, bucket(G, j, a)))
    for a in range(S(15, 15), S(15, 30), 15): B.append(base + ("exit", a + t0, K[j], prem, bucket(G, j, a)))
    hs = roll(G, j, S(9, 20), S(9, 50))
    arr = lambda j: [np.ascontiguousarray(G[r][k][:, j]) for k in "LTO" for r in "CP"]
    for t in [S(9, 20)] + list(range(S(9, 25), S(13, 1), 5*60)):
        q = atm(G, t)
        if q is None: continue
        X = arr(q); r0 = sim(*X, t, S(15, 25), 0, .4); r1 = sim(*X, t, S(15, 25), 1, .4)
        A.append(base + ("straddle", t + t0, r0[0], r1[0], r0[1], r1[1], r0[2], r0[3], r1[3]))
        A.append(base + ("timed_in", t + t0) + tslip(G, q, t) + (0, 0, 0, 0))
    for m in (18, 20, 21, 25, 26, 27): A.append(base + ("timed_out", S(15, m) + t0) + tslip(G, j, S(15, m)) + (0, 0, 0, 0))
    for a in range(S(9, 19), S(9, 25), 15):
        q = atm(G, a)
        if q is not None: C.append(base + (a + t0, K[q]) + sim(*arr(q), a, S(15, 25), 1, .4))
    # combined-premium VWAP crosses: exit 2% above, entry below, acted on at the next minute
    for q in (j,):
        P = G["C"]["T"][:, q] + G["P"]["T"][:, q]; v = G["C"]["v"][:, q] + G["P"]["v"][:, q]; cv = np.nancumsum(np.nan_to_num(P)*v); vw = cv/np.maximum(np.cumsum(v), 1); inp = False
        for t in range(S(9, 20), S(15, 20), 60):
            p = P[t-1]
            if not inp and p < vw[t-1]: inp = True; V.append(base + ("sell", t + t0) + tslip(G, q, t))
            elif inp and p > 1.02*vw[t-1]: inp = False; V.append(base + ("buy", t + t0) + tslip(G, q, t))
    A.append(base + ("roll", 0, hs, prem, 0, 0, 0, 0, 0))

def crude(day, fs):
    F = pd.concat([pd.read_csv(f, usecols=["datetime", "open", "high", "low", "close", "volume", "strike", "expiry", "right"]) for f in fs]); F = F[F.expiry == F.expiry.min()]
    t0 = 15*3600 + 1800; n = 30300; S = lambda h, m, s=0: h*3600 + m*60 + s - t0
    F["right"] = F.right.str.upper().str[0]; K, G = panel(F, t0, n)
    m = dt.date.fromisoformat(day); end = pd.to_datetime(F.datetime).max(); ec = end.hour*3600 + end.minute*60 + end.second
    us_dst = dt.date(2026, 3, 8) <= m < dt.date(2026, 11, 1); close = S(23, 30) if us_dst else S(23, 55)
    dte = (pd.Timestamp(F.expiry.iloc[0]).date() - m).days; base = ("CRUDE", day, dte); j = atm(G, S(15, 35), 60)
    if j is None: print("crude no atm", day); return
    prem = sum(G[r]["L"][S(15, 35), j] for r in "CP"); fresh = np.mean([(~np.isnan(G[r]["raw"][S(15, 35):S(15, 40), j])).mean() for r in "CP"])
    for a in range(0, S(15, 40), 15): B.append(base + ("entry", a + t0, K[j], prem, bucket(G, j, a)))
    if ec + 60 >= close + t0:
        for a in range(close - 1500, close, 15): B.append(base + ("exit", a - close, K[j], prem, bucket(G, j, a)))
        for k in (30, 25, 20, 15, 10, 9, 8, 7, 6, 5): A.append(base + ("timed_out", -k) + tslip(G, j, close - k*60) + (0, 0, 0, 0))
    else: print("crude short day", day, end)
    for mn in range(31, 46): 
        q = atm(G, S(15, mn), 60)
        if q is not None: A.append(base + ("timed_in", S(15, mn) + t0) + tslip(G, q, S(15, mn)) + (0, 0, 0, 0))
    A.append(base + ("roll", 0, roll(G, j, S(15, 35), S(16, 5)), prem, fresh, 0, 0, 0, 0))

files = {}
for p in sorted(glob.glob("data/**/*_OPT_*.parquet", recursive=True)):
    m = re.search(r"(NIFTY|SENSEX)_OPT_(\d{4}-\d\d-\d\d)", p)
    if m.groups() not in files or "/idx/" in p: files[m.groups()] = p
for (ix, day), p in sorted(files.items()):
    try: index(ix, day, pd.read_parquet(p))
    except Exception as e: print("SKIPPED", ix, day, type(e).__name__, e)
g = collections.defaultdict(list)
for f in glob.glob("data/mcx/CRUDE/[CP]E_*/*.csv.gz"): g[os.path.basename(f)[:10]].append(f)
for day in sorted(g):
    try: crude(day, g[day])
    except Exception as e: print("SKIPPED crude", day, type(e).__name__, e)
os.makedirs("out", exist_ok=True); h = ["ix", "day", "dte"]
pd.DataFrame(A, columns=h + "kind t a b c d e f g".split()).round(4).to_csv("out/orders.csv.gz", index=False)
pd.DataFrame(B, columns=h + "side t strike prem px".split()).round(3).to_csv("out/buckets.csv.gz", index=False)
pd.DataFrame(C, columns=h + "t strike pnl turn prem stops".split()).round(3).to_csv("out/shield.csv.gz", index=False)
pd.DataFrame(V, columns=h + "side t a b c".split()).round(3).to_csv("out/vwap.csv.gz", index=False)
print("DAYS", pd.DataFrame(B, columns=h + "side t strike prem px".split()).groupby("ix").day.nunique().to_dict())
