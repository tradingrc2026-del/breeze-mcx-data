"""How long to rest at mid, and how far to step. Models Tradetron's retry: limit at mid, move the limit K ticks
against us after every W seconds, N times, then market. Fill test uses real 1-second trades:
strict = a trade printed THROUGH our price; touch = a trade printed at our price."""
import datetime as dt, re, sys
from pathlib import Path
import numpy as np, pandas as pd
from slip_validate import grids, atm, sec
WS, KS, NS, TICK = (1, 2, 3, 5, 8, 10, 15, 20, 30), (0, 1, 2, 3, 5, 10, 20, 40), (0, 1, 2, 3, 5, 10), 0.05
JM = max(NS)


def leg(g, t, j, sell):
    """Returns mid0, market fill now, and {(W,K): arrays per N of fill price, seconds, filled-by-limit} for both fill tests."""
    s = 1 if sell else -1
    good, wors = (g["h"], g["l"]) if sell else (g["l"], g["h"])
    m0 = (g["t"][t, j] + g["t"][t - 1, j]) / 2
    end = t + 1 + 335
    hi, lo = s * good[t + 1:end, j], s * wors[t + 1:end, j]   # in "bigger is better for us" terms
    tr = g["tr"][t + 1:end, j]
    if np.isnan(m0) or len(hi) < 335 or np.isnan(lo[0]):
        return None
    hi = np.where(tr, hi, -np.inf)
    lo = pd.Series(lo).ffill().to_numpy()
    out = {}
    for W in WS:
        nw = min(JM + 1, 330 // W)
        mx = hi[:nw * W].reshape(nw, W)
        for K in KS:
            L = s * m0 - np.arange(nw) * K * TICK
            for test, eps in (("strict", TICK * .5), ("touch", -1e-9)):
                ok = mx > (L + eps)[:, None]
                any_ = ok.any(1)
                f = int(np.argmax(any_)) if any_.any() else 99
                ft = f * W + int(np.argmax(ok[f])) + 1 if f < 99 else 0
                # already marketable when it arrives (whole first second trades beyond our limit): filled at the market, not at L
                px = L.copy()
                first = lo[np.arange(nw) * W]
                mk = first > L
                px[mk] = first[mk]
                if mk.any() and int(np.argmax(mk)) <= f:
                    f = int(np.argmax(mk)); ft = f * W + 1
                r = []
                for N in NS:
                    if N >= nw:
                        r.append((np.nan,) * 3)
                    elif f <= N:
                        r.append((s * px[f], ft, 1.))
                    else:
                        q = (N + 1) * W
                        r.append((s * lo[q], q + 1, 0.))
                out[W, K, test] = np.array(r)
    return m0, s * lo[0], out


def straddle(G, t, js, sell, legs="CP"):
    a = [leg(G[r], t, j, sell) for r, j in zip(legs, js)]
    if any(x is None for x in a):
        return None
    ref, s = sum(x[0] for x in a), 1 if sell else -1
    res = {("mkt", 0, "mkt"): np.array([[s * (ref - sum(x[1] for x in a)) / ref * 100, 1, 0.]] * len(NS))}
    for k in a[0][2]:
        A = [x[2][k] for x in a]
        res[k] = np.c_[s * (ref - sum(y[:, 0] for y in A)) / ref * 100, np.max([y[:, 1] for y in A], 0), np.mean([y[:, 2] for y in A], 0)]
    return res


def collect(ev, base):
    if not ev:
        return []
    out = []
    for k in ev[0]:
        X = np.stack([e[k] for e in ev])
        for i, N in enumerate(NS):
            if k[0] == "mkt" and i:
                continue
            c = X[:, i]
            if np.isnan(c[:, 0]).all():
                continue
            out.append((*base, k[0], k[1], N, k[2], len(c), c[:, 0].mean(), np.quantile(c[:, 0], .9), c[:, 1].mean(), c[:, 2].mean()))
    return out


def main(root, outdir):
    files, R = {}, []
    for p in sorted(Path(root).rglob("*_OPT_*.parquet")):
        ix, day = re.search(r"(NIFTY|SENSEX)_OPT_(\d{4}-\d\d-\d\d)", p.name).groups()
        if (ix, day) not in files or "IDX" in str(p):
            files[ix, day] = p
    for (ix, day), p in sorted(files.items()):
        df = pd.read_parquet(p)
        K, G = grids(df)
        dte = (pd.Timestamp(df.expiry.iloc[0]).date() - dt.date.fromisoformat(day)).days
        f = atm(K, G, sec(9, 20))
        T = {"entry919": [sec(9, 19, x) for x in range(0, 31, 5)], "entry920": [sec(9, 20, x) for x in range(0, 6)],
             "entry": [sec(9, 21) + x for x in range(0, 2340, 20)], "exit": [sec(15, 0) + x for x in range(0, 1440, 20)]}
        for side, ts in T.items():
            ev = []
            for t in ts:
                j = f if side == "exit" else atm(K, G, t)
                if j is not None:
                    e = straddle(G, t, (j, j), side != "exit")
                    if e:
                        ev.append(e)
            R += collect(ev, (ix, day, dte, side))
        ev = []                                   # stop-loss buy-backs, one leg, from entries every 30 minutes
        for e0 in range(sec(9, 20), sec(14, 1), 1800):
            j = atm(K, G, e0)
            if j is None:
                continue
            for r in "CP":
                p0 = G[r]["t"][e0 + 2, j]
                for sl in (.3, .4):
                    z = slice(e0 + 5, sec(15, 15))
                    hit = np.flatnonzero(G[r]["tr"][z, j] & (G[r]["h"][z, j] >= p0 * (1 + sl)))
                    if len(hit) and p0 > 20:
                        e = straddle(G, e0 + 5 + hit[0], (j,), False, r)
                        if e:
                            ev.append(e)
        R += collect(ev, (ix, day, dte, "stop"))
        print(ix, day, "ok", flush=True)
    Path(outdir).mkdir(exist_ok=True)
    pd.DataFrame(R, columns="index day dte side W K N test n cost p90 secs limit".split()).round(4).to_csv(f"{outdir}/chase.csv.gz", index=False)


if __name__ == "__main__":
    main(*sys.argv[1:3])
