"""
Breeze API 1-second downloader: SENSEX weekly OPTIONS (BFO), current-week expiry.

For each trading day it downloads every strike the SENSEX spot passed through that day
(day low to day high, in 100-point steps) plus one strike either side, CE and PE, on the
current weekly expiry, at 1-second resolution, 09:15:00-15:30:00.

Writes one Parquet file per trading day:
    <out>/SENSEX_OPT/<YEAR>/SENSEX_OPT_<YYYY-MM-DD>.parquet
Columns: datetime (IST, naive), right (CE/PE), strike, expiry, open, high, low, close,
volume, open_interest. Seconds with no trade are absent (carry the last price forward).

Resumable: days already on disk (or listed in --skip-list) are skipped. A day is only
started when the remaining call budget can finish it, so no day is ever left half done.

Budget: ~23 calls per contract-day (1,000 candles per call); a typical day is
6-10 strikes x 2 = 12-20 contracts = ~300-450 calls. Breeze allows 5,000 calls/day.

Usage:
    python breeze_sensex_opt_1sec.py --out out_opt --start 2026-06-01 --end 2026-12-17
    python breeze_sensex_opt_1sec.py --plan          # print the plan (spot ranges, strikes), ~2 calls
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
import time
from pathlib import Path

import pandas as pd

from breeze_index_1sec import RateLimiter, BudgetExhausted, iso, detect_shift, connect, load_env

STOCK, SPOT_EXCH, OPT_EXCH = "BSESEN", "BSE", "BFO"
STEP = 100                      # SENSEX strike interval
MARGIN_STRIKES = 1              # extra strikes beyond the day's range, each side
SESSION_START, SESSION_END = dt.time(9, 15, 0), dt.time(15, 30, 0)
WINDOW = 990                    # seconds per call (< 1,000-candle cap)
CALLS_PER_MIN = 85
DEFAULT_MAX_CALLS = 4800
CALLS_PER_CONTRACT = math.ceil((22500 + 1) / WINDOW)   # 23


class SessionError(Exception):
    pass


class Api:
    def __init__(self, breeze, limiter):
        self.b, self.lim, self.shift = breeze, limiter, None

    def call(self, interval, start, end, exch, product, expiry=None, right="others", strike=""):
        shift = self.shift or dt.timedelta(0)
        last = None
        for attempt in range(5):
            self.lim.wait()
            kw = dict(interval=interval, from_date=iso(start + shift), to_date=iso(end + shift),
                      stock_code=STOCK, exchange_code=exch, product_type=product)
            if product == "options":
                kw.update(expiry_date=expiry.strftime("%Y-%m-%dT07:00:00.000Z"),
                          right=right, strike_price=str(strike))
            try:
                r = self.b.get_historical_data_v2(**kw)
            except Exception as e:
                last = str(e); time.sleep(2 ** attempt); continue
            if not r:
                last = "empty response"; time.sleep(2 ** attempt); continue
            err = r.get("Error")
            if err:
                low = str(err).lower()
                if "limit" in low and ("day" in low or "exceed" in low):
                    raise BudgetExhausted(err)
                if "session" in low or "token" in low or "unauth" in low:
                    raise SessionError(err)
                if "no data" in low or "not found" in low:
                    return pd.DataFrame()
                last = err; time.sleep(2 ** attempt); continue
            df = pd.DataFrame(r.get("Success") or [])
            if not df.empty:
                df["datetime"] = pd.to_datetime(df["datetime"])
                if self.shift is None and interval in ("1second", "1minute"):
                    self.shift = detect_shift(df["datetime"], start, end)
                    if self.shift != dt.timedelta(0):
                        print(f"  note: Breeze times offset; correcting by {self.shift}")
                        return self.call(interval, start, end, exch, product, expiry, right, strike)
            return df
        raise RuntimeError(f"Breeze call failed after retries: {last}")


def daily_ranges(api, start, end):
    """Spot daily candles -> {date: (low, high)}. Also defines the trading days."""
    out, cur = {}, start
    while cur <= end:
        ce = min(end, cur + dt.timedelta(days=900))
        df = api.call("1day", dt.datetime.combine(cur, dt.time(0)), dt.datetime.combine(ce, dt.time(23, 59)),
                      SPOT_EXCH, "cash")
        for _, r in df.iterrows():
            d = pd.Timestamp(r["datetime"]).date()
            if start <= d <= end:
                out[d] = (float(r["low"]), float(r["high"]))
        cur = ce + dt.timedelta(days=1)
    return dict(sorted(out.items()))


def strikes_for(low, high):
    lo = math.floor(low / STEP) * STEP - MARGIN_STRIKES * STEP
    hi = math.ceil(high / STEP) * STEP + MARGIN_STRIKES * STEP
    return list(range(lo, hi + STEP, STEP))


def find_expiry(api, day, strike, cache):
    """Current-week expiry on `day`: first date >= day for which Breeze has the ATM call."""
    for e in sorted(cache):                       # reuse a known expiry of the same week
        ed = dt.date.fromisoformat(e)
        if day <= ed <= day + dt.timedelta(days=6) and cache[e]:
            return ed
    t0, t1 = dt.datetime.combine(day, SESSION_START), dt.datetime.combine(day, dt.time(15, 29))
    for k in range(0, 9):
        cand = day + dt.timedelta(days=k)
        if cand.weekday() >= 5:
            continue
        df = api.call("1minute", t0, t1, OPT_EXCH, "options", cand, "call", strike)
        if len(df):
            cache[cand.isoformat()] = True
            return cand
    return None


def fetch_contract_day(api, day, expiry, right, strike):
    t, stop, parts = dt.datetime.combine(day, SESSION_START), dt.datetime.combine(day, SESSION_END), []
    while t <= stop:
        w1 = min(t + dt.timedelta(seconds=WINDOW - 1), stop)
        df = api.call("1second", t, w1, OPT_EXCH, "options", expiry, right, strike)
        if not df.empty:
            parts.append(df)
        t = w1 + dt.timedelta(seconds=1)
    if not parts:
        return pd.DataFrame()
    df = pd.concat(parts, ignore_index=True).drop_duplicates("datetime").sort_values("datetime")
    keep = [c for c in ["datetime", "open", "high", "low", "close", "volume", "open_interest"] if c in df]
    df = df[keep].copy()
    for c in keep[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df.insert(1, "right", "CE" if right == "call" else "PE")
    df.insert(2, "strike", strike)
    df.insert(3, "expiry", pd.Timestamp(expiry))
    return df


def out_path(out, day):
    return out / "SENSEX_OPT" / str(day.year) / f"SENSEX_OPT_{day:%Y-%m-%d}.parquet"


def main(argv=None):
    here = Path(__file__).resolve().parent
    load_env(here / "breeze.env")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2026-06-01")
    ap.add_argument("--end", default=None, help="default: yesterday")
    ap.add_argument("--out", default=str(here / "data"))
    ap.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    ap.add_argument("--skip-list", default=None)
    ap.add_argument("--oldest-first", action="store_true")
    ap.add_argument("--plan", action="store_true", help="only print days, ranges, strikes and call estimate")
    a = ap.parse_args(argv)

    key, sec = os.environ.get("BREEZE_API_KEY"), os.environ.get("BREEZE_API_SECRET")
    tok = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    if not (key and sec and tok):
        print("Missing BREEZE_API_KEY / BREEZE_API_SECRET / BREEZE_SESSION_TOKEN"); return 2
    try:
        api = Api(connect(key, sec, tok), RateLimiter(CALLS_PER_MIN, a.max_calls))
    except Exception as e:
        print(f"LOGIN FAILED (session token expired? it changes daily): {e}"); return 1

    start = dt.date.fromisoformat(a.start)
    end = dt.date.fromisoformat(a.end) if a.end else dt.date.today() - dt.timedelta(days=1)
    out = Path(a.out)
    skip = set()
    if a.skip_list and Path(a.skip_list).exists():
        skip = {Path(l.strip()).name for l in Path(a.skip_list).read_text().splitlines() if l.strip()}

    try:
        ranges = daily_ranges(api, start, end)
    except SessionError as e:
        print(f"LOGIN/SESSION PROBLEM: {e}"); return 1
    days = list(ranges) if a.oldest_first else list(ranges)[::-1]
    todo = [d for d in days if out_path(out, d).name not in skip and not out_path(out, d).exists()]
    est = {d: len(strikes_for(*ranges[d])) * 2 * CALLS_PER_CONTRACT + 2 for d in todo}
    print(f"{len(ranges)} trading days {start}..{end}; {len(ranges) - len(todo)} done, {len(todo)} to go, "
          f"~{sum(est.values())} calls (~{math.ceil(sum(est.values()) / a.max_calls)} daily runs)")
    if a.plan:
        for d in todo[:15]:
            lo, hi = ranges[d]
            print(f"  {d}  spot {lo:.0f}-{hi:.0f}  strikes {len(strikes_for(lo, hi))}  ~{est[d]} calls")
        print(f"Calls used: {api.lim.calls}"); return 0

    cache_p = out / "SENSEX_OPT" / "expiries.json"
    cache = json.loads(cache_p.read_text()) if cache_p.exists() else {}
    saved = 0
    try:
        for d in todo:
            left = a.max_calls - api.lim.calls
            if est[d] + 10 > left:
                print(f"\nStopping before {d}: needs ~{est[d]} calls, {left} left today.")
                break
            lo, hi = ranges[d]
            ks = strikes_for(lo, hi)
            atm = int(round((lo + hi) / 2 / STEP) * STEP)
            exp = find_expiry(api, d, atm, cache)
            if exp is None:
                print(f"  {d}: no weekly expiry found, skipped"); continue
            frames = []
            for k in ks:
                for right in ("call", "put"):
                    f = fetch_contract_day(api, d, exp, right, k)
                    if not f.empty:
                        frames.append(f)
            df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
            p = out_path(out, d)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            df.to_parquet(tmp, index=False)
            os.replace(tmp, p)
            cache_p.parent.mkdir(parents=True, exist_ok=True)
            cache_p.write_text(json.dumps(cache, indent=1, sort_keys=True))
            saved += 1
            print(f"  {d} exp {exp}  spot {lo:.0f}-{hi:.0f}  {len(ks)} strikes  {len(df):>7} rows  "
                  f"[calls {api.lim.calls}/{a.max_calls}]")
    except BudgetExhausted as e:
        print(f"\nStopped: Breeze daily limit reached ({e}). Finished days are saved; run again tomorrow.")
    except SessionError as e:
        print(f"\nStopped: session problem: {e}")
        return 1
    print(f"\nSaved {saved} days this run; {len(todo) - saved} left. Calls used: {api.lim.calls}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
