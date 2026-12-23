"""Run a strategy over Breeze 1-second data.

    python run_backtest.py --strategy sensex_straddle_sl_cost --data data --out results
    python run_backtest.py --strategy sensex_straddle_sl_cost --resolution 1min      # Tradetron-like
    python run_backtest.py --strategy sensex_straddle_sl_cost --set sl_pct=0.3 --set entry_time=09:30:00

Runs every day that has option data (optionally limited by --start/--end), writes
trades.csv, daily.csv and summary.md to --out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib
import json
import sys
from pathlib import Path

import pandas as pd

from backtester.data import DataStore
from backtester.report import summarize, trade_rows


def parse_set(items):
    out = {}
    for it in items or []:
        k, v = it.split("=", 1)
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy", default="sensex_straddle_sl_cost")
    ap.add_argument("--data", default="data", help="folder mirroring the Google Drive folders")
    ap.add_argument("--out", default="results")
    ap.add_argument("--start"); ap.add_argument("--end")
    ap.add_argument("--resolution", choices=["1s", "1min"], default="1s")
    ap.add_argument("--broker", default="IIFL", help="IIFL, SHOONYA or NONE")
    ap.add_argument("--capital", type=float, default=250000)
    ap.add_argument("--set", action="append", help="override a parameter, e.g. sl_pct=0.3")
    a = ap.parse_args(argv)

    mod = importlib.import_module(f"strategies.{a.strategy}")
    params = {**mod.DEFAULTS, **parse_set(a.set)}
    store = DataStore(a.data)
    days = store.option_days("SENSEX")
    if a.start:
        days = [d for d in days if d >= dt.date.fromisoformat(a.start)]
    if a.end:
        days = [d for d in days if d <= dt.date.fromisoformat(a.end)]
    if not days:
        print("No option data found under", a.data); return 1

    all_trades, day_rows = [], []
    for d in days:
        legs, note = mod.run_day(store, d, params, a.resolution)
        rows = trade_rows(d, legs, "BSE", a.broker)
        all_trades += rows
        net = sum(r["net"] for r in rows)
        day_rows.append(dict(date=d, net=round(net, 2), legs=" ".join(
            f"{r['leg']} {r['entry']}→{r['exit']} {r['reason']} {r['exit_time']}" for r in rows), note=note))
        print(f"{d} {d:%a}  net ₹{net:>9,.0f}  {note}")
        for r in rows:
            print(f"     {r['leg']:>9}  in {r['entry_time']} @{r['entry']:<8} out {r['exit_time']} @{r['exit']:<8} {r['reason']:<10} net ₹{r['net']:,.0f}")

    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    tr, dy = pd.DataFrame(all_trades), pd.DataFrame(day_rows)
    tag = f"{a.strategy}_{a.resolution}"
    tr.to_csv(out / f"trades_{tag}.csv", index=False)
    dy.to_csv(out / f"daily_{tag}.csv", index=False)
    title = f"{a.strategy} — {a.resolution} data — {a.broker} charges"
    md = summarize(tr, dy, title, params, a.capital)
    (out / f"summary_{tag}.md").write_text(md)
    print("\n" + md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
