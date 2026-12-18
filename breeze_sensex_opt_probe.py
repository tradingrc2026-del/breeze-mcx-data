"""
Probe: does ICICI Breeze serve 1-SECOND history for SENSEX weekly options (BFO)?

About 35 calls. For each probe day it:
  1. reads the SENSEX spot at 09:20 (1-minute candle) and rounds it to the ATM strike (100s),
  2. finds the nearest weekly expiry that Breeze has data for (tries the next 8 calendar days),
  3. fetches ~16 minutes of 1-second candles (09:20:00-09:36:29) for the ATM call and put,
and prints what came back. Nothing is written to Drive.

Usage:  python breeze_sensex_opt_probe.py --days 2026-12-17,2026-06-01,2025-12-17
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time

import pandas as pd

from breeze_index_1sec import RateLimiter, iso, detect_shift, connect, load_env  # reuse helpers
from pathlib import Path

STOCK = "BSESEN"
STRIKE_STEP = 100


class Probe:
    def __init__(self, breeze):
        self.b = breeze
        self.lim = RateLimiter(60, 200)
        self.shift = None

    def call(self, interval, start, end, exch, product, expiry=None, right="others", strike=""):
        shift = self.shift or dt.timedelta(0)
        self.lim.wait()
        kw = dict(interval=interval, from_date=iso(start + shift), to_date=iso(end + shift),
                  stock_code=STOCK, exchange_code=exch, product_type=product)
        if product == "options":
            kw.update(expiry_date=expiry.strftime("%Y-%m-%dT07:00:00.000Z"), right=right,
                      strike_price=str(strike))
        try:
            r = self.b.get_historical_data_v2(**kw)
        except Exception as e:
            return None, f"exception: {e}"
        if not r:
            return None, "empty response"
        if r.get("Error"):
            return None, str(r["Error"])
        rows = r.get("Success") or []
        df = pd.DataFrame(rows)
        if not df.empty:
            df["datetime"] = pd.to_datetime(df["datetime"])
        return df, None


def main() -> int:
    load_env(Path(__file__).resolve().parent / "breeze.env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", default="2026-12-17,2026-06-01,2025-12-17")
    a = ap.parse_args()

    key, sec = os.environ.get("BREEZE_API_KEY"), os.environ.get("BREEZE_API_SECRET")
    tok = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    if not (key and sec and tok):
        print("Missing BREEZE_API_KEY / BREEZE_API_SECRET / BREEZE_SESSION_TOKEN")
        return 2
    try:
        p = Probe(connect(key, sec, tok))
    except Exception as e:
        print(f"LOGIN FAILED (session token probably expired; it changes daily): {e}")
        return 1

    summary = []
    for ds in [d.strip() for d in a.days.split(",") if d.strip()]:
        day = dt.date.fromisoformat(ds)
        print(f"\n================ {day} ({day:%a}) ================")
        t0 = dt.datetime.combine(day, dt.time(9, 15))
        spot, err = p.call("1minute", t0, t0 + dt.timedelta(minutes=10), "BSE", "cash")
        if err or spot is None or spot.empty:
            print(f"  spot: no data ({err})"); summary.append((ds, "no spot", "", "", "")); continue
        if p.shift is None:
            p.shift = detect_shift(spot["datetime"], t0, t0 + dt.timedelta(minutes=10))
        px = float(pd.to_numeric(spot["close"]).iloc[min(5, len(spot) - 1)])
        atm = int(round(px / STRIKE_STEP) * STRIKE_STEP)
        print(f"  spot ~09:20 = {px:.2f}  -> ATM {atm}")

        expiry = None
        for k in range(0, 8):
            cand = day + dt.timedelta(days=k)
            if cand.weekday() >= 5:
                continue
            df, err = p.call("1minute", t0, dt.datetime.combine(day, dt.time(15, 29)), "BFO", "options",
                             cand, "call", atm)
            n = 0 if df is None else len(df)
            print(f"  expiry try {cand} ({cand:%a}): {n} 1-min rows{(' | ' + err) if err else ''}")
            if n:
                expiry = cand
                break
        if not expiry:
            summary.append((ds, atm, "no expiry found", "", "")); continue
        # sanity: Breeze must NOT return data for an expiry that cannot exist (a Saturday)
        sat = day + dt.timedelta(days=(5 - day.weekday()) % 7 or 7)
        df, err = p.call("1minute", t0, dt.datetime.combine(day, dt.time(15, 29)), "BFO", "options",
                         sat, "call", atm)
        n = 0 if df is None else len(df)
        print(f"  sanity: fake expiry {sat} (Sat) -> {n} rows "
              f"{'(OK, expiry is enforced)' if n == 0 else '(WARNING: expiry NOT enforced; detection unreliable)'}")

        w0 = dt.datetime.combine(day, dt.time(9, 20))
        w1 = w0 + dt.timedelta(seconds=989)
        res = []
        for right in ("call", "put"):
            df, err = p.call("1second", w0, w1, "BFO", "options", expiry, right, atm)
            n = 0 if df is None else len(df)
            print(f"\n  1-SECOND {right.upper()} {atm} exp {expiry}: {n} rows{(' | ' + err) if err else ''}")
            if n:
                cols = [c for c in ["datetime", "open", "high", "low", "close", "volume", "open_interest"] if c in df]
                print("  columns:", list(df.columns))
                print(df[cols].head(5).to_string(index=False))
                print("  ...")
                print(df[cols].tail(3).to_string(index=False))
                gaps = df["datetime"].diff().dt.total_seconds().fillna(1)
                print(f"  seconds covered {n}/990, largest gap {gaps.max():.0f}s")
            res.append(n)
        summary.append((ds, atm, str(expiry), res[0], res[1]))

    print("\n================ SUMMARY ================")
    print("day         ATM     expiry        CE_1s_rows PE_1s_rows (of 990)")
    for r in summary:
        print("  ".join(str(x) for x in r))
    print(f"Calls used: {p.lim.calls}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
