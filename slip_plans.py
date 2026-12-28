"""Shield and V2 (Phoenix) on 1-second Sensex options, for several entry / exit times. 1 lot (20), IIFL charges.
Timed fills: average trade price 1-2 s after the signal, 0.10% worse. Stops: trigger on the traded price, filled
1-2 s later at the traded price, 0.10% worse. Leg TSL modelled as Tradetron's profit lock."""
import datetime as dt, math, re, sys
from pathlib import Path
import numpy as np, pandas as pd
from slip_validate import grids, sec
from backtester.costs import order_charges

Q, HS = 20, .001
ENT = {"9:19": sec(9, 19), "9:20": sec(9, 20), "9:20:40": sec(9, 20, 40), "9:21": sec(9, 21), "9:30": sec(9, 30)}
EXI = {"15:18": sec(15, 18), "15:21": sec(15, 21), "15:25": sec(15, 25)}


def near(px, t):
    return float(np.nanmean(px[t + 1:t + 3]))


def straddle(K, T, H, t0, t1):
    """Sells the ATM straddle at t0. Returns net rupees, charges, second both legs were stopped (or None), stops hit."""
    gap = np.abs(T["C"][t0] - T["P"][t0])
    if np.isnan(gap).all():
        return np.nan, 0, None, 0        # no prices yet at this time: day dropped for all plans
    j = int(np.nanargmin(gap))
    leg = {r: dict(e=near(T[r][:, j], t0) * (1 - HS), best=np.inf, x=None) for r in "CP"}
    chg = sum(order_charges(v["e"], Q, 1, "S") for v in leg.values())
    ev = {r: (H[r][:, j], T[r][:, j]) for r in "CP"}
    order, stops = [], 0
    for t in range(t0 + 3, t1):
        for r in "CP":
            v = leg[r]
            if v["x"] is not None:
                continue
            h = ev[r][0][t]
            if np.isnan(h):
                continue
            lv = v["e"] * 1.4
            pr = (v["e"] - v["best"]) / v["e"]
            if pr >= .4:
                lv = min(lv, v["e"] * (1 - .01 - math.floor((pr - .4) / .01 + 1e-9) * .01))
            if order and order[0] != r:
                lv = min(lv, v["e"])
            if h >= lv:
                v["x"] = near(ev[r][1], t) * (1 + HS)
                order.append(r); stops += 1
            else:
                v["best"] = min(v["best"], ev[r][1][t])
        if len(order) == 2:
            break
    end = t if len(order) == 2 else None
    for r in "CP":
        if leg[r]["x"] is None:
            leg[r]["x"] = near(ev[r][1], t1) * (1 + HS)
    chg += sum(order_charges(v["x"], Q, 1, "B") for v in leg.values())
    return sum((v["e"] - v["x"]) * Q for v in leg.values()) - chg, chg, end, stops


def main(root, out):
    files, R = {}, []
    for p in sorted(Path(root).rglob("SENSEX_OPT_*.parquet")):
        d = re.search(r"\d{4}-\d\d-\d\d", p.name)[0]
        if d not in files or "IDX" in str(p):
            files[d] = p
    for d, p in sorted(files.items()):
        df = pd.read_parquet(p)
        K, G = grids(df)
        day = dt.date.fromisoformat(d)
        dte = (pd.Timestamp(df.expiry.iloc[0]).date() - day).days
        T = {r: pd.DataFrame(np.where(G[r]["tr"], G[r]["t"], np.nan)).ffill().to_numpy() for r in "CP"}
        H = {r: np.where(G[r]["tr"], G[r]["h"], np.nan) for r in "CP"}
        for en, t0 in ENT.items():
            for xn, t1 in EXI.items():
                n, c, end, s = straddle(K, T, H, t0, t1)
                R.append((d, dte, day.weekday(), "Shield", en, xn, n, c, 1, s))
                k = 1
                while end is not None and end + 300 <= sec(14, 45, 59):
                    n2, c2, end, s2 = straddle(K, T, H, end + 300, t1)
                    n += n2; c += c2; s += s2; k += 1
                R.append((d, dte, day.weekday(), "V2", en, xn, n, c, k, s))
        print(d, "ok", flush=True)
    Path(out).mkdir(exist_ok=True)
    pd.DataFrame(R, columns="day dte wd strat entry exit net charges straddles stops".split()).round(2).to_csv(f"{out}/plans.csv.gz", index=False)


if __name__ == "__main__":
    main(*sys.argv[1:3])
