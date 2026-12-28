"""Slippage study on Breeze 1-second option trades (no bid/ask in this data).
Writes one row per day / index / signal time, and one row per simulated stop-loss exit."""
import datetime as dt, re, sys
from pathlib import Path
import numpy as np, pandas as pd

STEP, T0, N = {"NIFTY": 50, "SENSEX": 100}, 9 * 3600 + 15 * 60, 22501
sec = lambda h, m, s=0: h * 3600 + m * 60 + s - T0


def grids(df):
    df = df.copy()
    d = pd.to_datetime(df.datetime)
    df["s"] = d.dt.hour * 3600 + d.dt.minute * 60 + d.dt.second - T0
    df["strike"] = df.strike.astype(float).astype(int)
    df["r"] = df.right.astype(str).str.upper().str[0]
    df = df[(df.s >= 0) & (df.s < N) & (df.close > 0)].drop_duplicates(["r", "strike", "s"], keep="last")
    both = sorted(set(df.strike[df.r == "C"]) & set(df.strike[df.r == "P"]))
    out = {}
    for r in "CP":
        g = df[df.r == r]
        P = {c: g.pivot(index="s", columns="strike", values=c).reindex(index=range(N), columns=both).astype(float) for c in ("open", "high", "low", "close", "volume")}
        tr = P["close"].notna()
        cl = P["close"].ffill(limit=5)            # price older than 5 s is treated as missing
        out[r] = {"c": cl.to_numpy(), "v": P["volume"].fillna(0).to_numpy(), "tr": tr.to_numpy(),
                  **{k[0]: P[k].where(tr, cl).to_numpy() for k in ("open", "high", "low")}}
        out[r]["t"] = (out[r]["o"] + out[r]["h"] + out[r]["l"] + out[r]["c"]) / 4
    return np.array(both), out


def atm(K, G, t):
    gap = np.abs(G["C"]["c"][t] - G["P"]["c"][t])
    return None if np.isnan(gap).all() else int(np.nanargmin(gap))


def one(ix, day, df):
    K, G = grids(df)
    exp = pd.Timestamp(df.expiry.iloc[0]).date()
    base = dict(index=ix, day=str(day), dte=(exp - day).days)
    rows, stops = [], []
    minutes = [(9, m) for m in range(16, 60)] + [(10, 0)] + [(15, m) for m in range(0, 29)]
    for h, m in minutes:
        for off in range(0, 60, 10):
            t = sec(h, m, off)
            j = atm(K, G, t)
            if j is None:
                continue
            S = lambda f, u: G["C"][f][u, j] + G["P"][f][u, j]
            d = dict(base, time=f"{h:02d}:{m:02d}", off=off, strike=K[j], ref=S("o", t))
            for L in (1, 2, 3, 5):
                d[f"typ{L}"], d[f"lo{L}"], d[f"hi{L}"] = S("t", t + L), S("l", t + L), S("h", t + L)
            w = slice(t, t + 10)
            d["vol10"] = S("v", w).sum()
            d["rng"] = np.nanmean(S("h", w) - S("l", w))
            if off == 0:                          # Roll's estimate: trades bouncing between bid and ask
                for r in "CP":
                    x = np.diff(G[r]["c"][t:t + 60, j])
                    x = x[~np.isnan(x)]
                    d["cov" + r] = np.mean((x[1:] - x.mean()) * (x[:-1] - x.mean())) if len(x) > 30 else np.nan
            rows.append(d)
    for e in range(sec(9, 20), sec(14, 1), 1800):
        j = atm(K, G, e)
        if j is None:
            continue
        for r in "CP":
            p = G[r]["t"][e + 2, j]
            for sl in (.3, .4):
                lv = p * (1 + sl)
                hit = np.flatnonzero(G[r]["tr"][e + 5:sec(15, 25), j] & (G[r]["h"][e + 5:sec(15, 25), j] >= lv))
                if len(hit) and p > 5:
                    u = e + 5 + hit[0]
                    d = dict(base, entry=e, leg=r, strike=K[j], sl=sl, prem=p, level=lv, trig=u, first=G[r]["h"][u, j])
                    for L in (1, 2, 3, 5, 15):
                        d[f"typ{L}"], d[f"hi{L}"] = G[r]["t"][u + L, j], G[r]["h"][u + L, j]
                    stops.append(d)
    return rows, stops


def main(root, out):
    files = {}
    for p in sorted(Path(root).rglob("*_OPT_*.parquet")):
        ix, day = re.search(r"(NIFTY|SENSEX)_OPT_(\d{4}-\d\d-\d\d)", p.name).groups()
        if (ix, day) not in files or "IDX" in str(p):
            files[ix, day] = p
    R, S = [], []
    for (ix, day), p in sorted(files.items()):
        try:
            a, b = one(ix, dt.date.fromisoformat(day), pd.read_parquet(p))
            R += a; S += b
            print(ix, day, p.parts[-4] if len(p.parts) > 3 else "", "rows", len(a), "stops", len(b), flush=True)
        except Exception as e:
            print("SKIPPED", ix, day, type(e).__name__, e)
    Path(out).mkdir(exist_ok=True)
    pd.DataFrame(R).round(4).to_csv(f"{out}/entries.csv.gz", index=False)
    pd.DataFrame(S).round(4).to_csv(f"{out}/stops.csv.gz", index=False)


if __name__ == "__main__":
    main(*sys.argv[1:3])
