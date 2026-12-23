import sys, datetime as dt, tempfile, pathlib
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from backtester.data import DataStore, session_grid
from strategies import sensex_straddle_sl_cost as S
from backtester.costs import order_charges

root = pathlib.Path(tempfile.mkdtemp())
def path_series(day, points):
    """piecewise-linear price through (time, price) points; trades only every 2nd second"""
    g = session_grid(day)
    ts = [pd.Timestamp(dt.datetime.combine(day, dt.time.fromisoformat(t))) for t, _ in points]
    x = (g - g[0]).total_seconds(); xp = [(t - g[0]).total_seconds() for t in ts]
    px = np.interp(x, xp, [p for _, p in points])
    df = pd.DataFrame({"datetime": g, "open": px, "high": px, "low": px, "close": px})
    return df.iloc[::2]   # gaps: seconds with no trade

def write_day(day, ce_pts, pe_pts, spot=85010):
    rows = []
    for right, pts in (("CE", ce_pts), ("PE", pe_pts)):
        d = path_series(day, pts); d.insert(1, "right", right); d.insert(2, "strike", 85000)
        d.insert(3, "expiry", pd.Timestamp(day)); rows.append(d)
        o = d.copy(); o["strike"] = 85100; rows.append(o)
    p = root / "Breeze_SENSEX_OPT_1sec/SENSEX_OPT" / str(day.year); p.mkdir(parents=True, exist_ok=True)
    pd.concat(rows).to_parquet(p / f"SENSEX_OPT_{day}.parquet")
    ip = root / "Breeze_Index_1sec/SENSEX" / str(day.year); ip.mkdir(parents=True, exist_ok=True)
    g = session_grid(day); pd.DataFrame({"datetime": g, "open": spot, "high": spot, "low": spot, "close": float(spot)}).to_parquet(ip / f"SENSEX_{day}.parquet")

A, B, C = dt.date(2026,12,7), dt.date(2026,12,8), dt.date(2026,12,9)   # Mon, Tue, Wed
# A: CE 200 -> 300 by 10:00 (SL at 280); PE 200 -> 150 by 10:00 -> 210 by 11:00 (cost exit at 200)
write_day(A, [("09:15:00",200),("09:20:00",200),("10:00:00",300),("15:30:00",300)],
             [("09:15:00",200),("09:20:00",200),("10:00:00",150),("11:00:00",210),("15:30:00",210)])
# B: CE 200 -> 100 by 10:00 -> 190 by 11:00 (TSL at 100+80=180); PE flat 200 -> exit 15:25
write_day(B, [("09:15:00",200),("09:20:00",200),("10:00:00",100),("11:00:00",190),("15:30:00",190)],
             [("09:15:00",200),("09:20:00",200),("09:30:00",180),("15:30:00",180)])
write_day(C, [("09:15:00",200),("15:30:00",200)], [("09:15:00",200),("15:30:00",200)])

st = DataStore(root); p = {**S.DEFAULTS, "slippage": 0.0, "tsl_pct": 0.40}
for d in (A, B, C):
    legs, note = S.run_day(st, d, p)
    print(d, note, [(L.name, round(L.entry_px,2), round(L.exit_px,2), L.reason, str(L.bars.times[L.exit_i].time())) for L in legs])
legsA, _ = S.run_day(st, A, p); ce, pe = legsA
assert ce.reason == "SL" and abs(ce.exit_px - 280) < 0.3, ce.exit_px
assert pe.reason == "COST" and abs(pe.exit_px - 200) < 0.3 and pe.exit_i > ce.exit_i
legsB, _ = S.run_day(st, B, p); ce, pe = legsB
assert ce.reason == "TSL" and abs(ce.exit_px - 180) < 0.3, ce.exit_px
assert pe.reason == "EXIT 15:25"
assert S.run_day(st, C, p)[0] == []
# 1-min mode runs too
legs1, n1 = S.run_day(st, A, p, "1min"); print("1min A:", [(L.name, L.entry_px, L.exit_px, L.reason) for L in legs1])
# charges sanity: sell 20 qty @ 200, IIFL
print("charges sell 20@200:", round(order_charges(200,20,1,"S"),2), "buy:", round(order_charges(200,20,1,"B"),2))
print("ALL OK")
