"""
Breeze API 1-second downloader: NIFTY and SENSEX weekly OPTIONS around the 09:20 ATM.

For each trading day (newest first, starting from --end) and each index:
  1. reads the spot at 09:20 and rounds it to the nearest strike (NIFTY 50s, SENSEX 100s),
  2. finds the current weekly expiry Breeze has data for,
  3. downloads 1-second candles 09:15:00-15:30:00 for that strike +/- N strikes (default 6),
     CE and PE (13 strikes x 2 = 26 contracts),
  4. finds the straddle ATM at 09:20 (strike where |CE - PE| is smallest). If that differs from
     the spot ATM it downloads the missing strikes so the file always holds straddle-ATM +/- N.

Writes one Parquet file per index per day:
    <out>/<SYM>_OPT/<YEAR>/<SYM>_OPT_<YYYY-MM-DD>.parquet
Columns: datetime (IST), right (CE/PE), strike, expiry, open, high, low, close, volume,
open_interest, spot_0920, spot_atm, straddle_atm.
Plus <out>/<SYM>_OPT/days/<SYM>_<date>.json with the day's summary (expiry, ATMs, strikes, rows).

Resumable: index-days already on Drive (--skip-list) are skipped. An index-day is only started
when the remaining call budget can finish it (~600-700 calls).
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

INDICES = {
    #          stock code, spot exch, option exch, strike step
    "NIFTY":  ("NIFTY",  "NSE", "NFO", 50),
    "SENSEX": ("BSESEN", "BSE", "BFO", 100),
}
SESSION_START, SESSION_END = dt.time(9, 15, 0), dt.time(15, 30, 0)
ATM_TIME = dt.time(9, 20, 0)
WINDOW = 990
CALLS_PER_MIN = 85
DEFAULT_MAX_CALLS = 4800
CALLS_PER_CONTRACT = math.ceil((22500 + 1) / WINDOW)   # 23


class SessionError(Exception):
    pass


class Api:
    def __init__(self, breeze, limiter):
        self.b, self.lim, self.shift = breeze, limiter, None

    def call(self, interval, start, end, stock, exch, product, expiry=None, right="others", strike=""):
        shift = self.shift or dt.timedelta(0)
        last, rl_waits, attempt = None, 0, -1
        while attempt < 4:
            attempt += 1
            self.lim.wait()
            kw = dict(interval=interval, from_date=iso(start + shift), to_date=iso(end + shift),
                      stock_code=stock, exchange_code=exch, product_type=product)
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
                if "limit" in low and "day" in low:
                    raise BudgetExhausted(err)
                if "limit" in low and "exceed" in low:
                    # usually the per-minute limit (many chains at once): wait and retry;
                    # give up only if it lasts ~10 minutes
                    rl_waits += 1
                    if rl_waits > 10:
                        raise BudgetExhausted(err)
                    print(f"  rate limit hit, waiting 60 s ({rl_waits}/10)")
                    time.sleep(60); attempt -= 1; continue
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
                        return self.call(interval, start, end, stock, exch, product, expiry, right, strike)
            return df
        raise RuntimeError(f"Breeze call failed after retries: {last}")


def trading_days(api, start, end):
    stock, exch = INDICES["NIFTY"][0], INDICES["NIFTY"][1]
    df = api.call("1day", dt.datetime.combine(start, dt.time(0)), dt.datetime.combine(end, dt.time(23, 59)),
                  stock, exch, "cash")
    days = sorted({pd.Timestamp(t).date() for t in df["datetime"]}) if len(df) else []
    return [d for d in days if start <= d <= end]


def spot_at(api, sym, day):
    stock, exch = INDICES[sym][0], INDICES[sym][1]
    t0 = dt.datetime.combine(day, SESSION_START)
    df = api.call("1minute", t0, t0 + dt.timedelta(minutes=10), stock, exch, "cash")
    if df.empty:
        return None
    df = df.sort_values("datetime")
    at = df[df["datetime"].dt.time >= ATM_TIME]
    row = at.iloc[0] if len(at) else df.iloc[-1]
    return float(row["open"] if len(at) else row["close"])


def find_expiry(api, sym, day, strike, cache):
    stock, _, oex, _ = INDICES[sym]
    # A cached expiry within 6 days is reused only after checking that no earlier expiry
    # (e.g. today itself, or one moved earlier by a holiday) sits between `day` and it.
    known = sorted(dt.date.fromisoformat(e) for e in cache.get(sym, []))
    nxt = next((ed for ed in known if day <= ed <= day + dt.timedelta(days=6)), None)
    t0, t1 = dt.datetime.combine(day, ATM_TIME), dt.datetime.combine(day, dt.time(9, 30))
    horizon = (nxt - day).days if nxt else 10
    for k in range(0, horizon):
        cand = day + dt.timedelta(days=k)
        if cand.weekday() >= 5:
            continue
        df = api.call("1minute", t0, t1, stock, oex, "options", cand, "call", strike)
        if len(df):
            cache.setdefault(sym, []).append(cand.isoformat())
            return cand
    if nxt:
        return nxt
    for k in range(horizon, 10):
        cand = day + dt.timedelta(days=k)
        if cand.weekday() >= 5:
            continue
        df = api.call("1minute", t0, t1, stock, oex, "options", cand, "call", strike)
        if len(df):
            cache.setdefault(sym, []).append(cand.isoformat())
            return cand
    return None


def fetch_contract_day(api, sym, day, expiry, right, strike):
    stock, _, oex, _ = INDICES[sym]
    t, stop, parts = dt.datetime.combine(day, SESSION_START), dt.datetime.combine(day, SESSION_END), []
    while t <= stop:
        w1 = min(t + dt.timedelta(seconds=WINDOW - 1), stop)
        df = api.call("1second", t, w1, stock, oex, "options", expiry, right, strike)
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


def price_at(df, right, strike, t):
    s = df[(df["right"] == right) & (df["strike"] == strike) & (df["datetime"] <= t)]
    return float(s.iloc[-1]["close"]) if len(s) else None


def straddle_atm(df, strikes, day):
    t = dt.datetime.combine(day, ATM_TIME)
    best = None
    for k in strikes:
        ce, pe = price_at(df, "CE", k, t), price_at(df, "PE", k, t)
        if ce is None or pe is None:
            continue
        diff = abs(ce - pe)
        if best is None or diff < best[1]:
            best = (k, diff, ce + pe)
    return best


def out_path(out, sym, day):
    return out / f"{sym}_OPT" / str(day.year) / f"{sym}_OPT_{day:%Y-%m-%d}.parquet"


def do_index_day(api, sym, day, n, cache, max_calls=10**9):
    step = INDICES[sym][3]
    spot = spot_at(api, sym, day)
    if spot is None:
        return None, "no spot data"
    s_atm = int(round(spot / step) * step)
    exp = find_expiry(api, sym, day, s_atm, cache)
    if exp is None:
        return None, "no weekly expiry found"
    strikes = [s_atm + i * step for i in range(-n, n + 1)]
    frames = []
    for k in strikes:
        for right in ("call", "put"):
            f = fetch_contract_day(api, sym, day, exp, right, k)
            if not f.empty:
                frames.append(f)
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if df.empty:
        return None, "no option data"
    best = straddle_atm(df, strikes, day)
    st_atm = best[0] if best else s_atm
    extra = [st_atm + i * step for i in range(-n, n + 1) if st_atm + i * step not in strikes]
    if extra and len(extra) * 2 * CALLS_PER_CONTRACT + 5 > max_calls - api.lim.calls:
        print(f"  {sym} {day}: not enough calls left for extra strikes {extra}; kept spot-ATM range")
        extra = []
    for k in extra:                                   # keep straddle ATM +/- n complete
        for right in ("call", "put"):
            f = fetch_contract_day(api, sym, day, exp, right, k)
            if not f.empty:
                frames.append(f)
    if extra:
        df = pd.concat(frames, ignore_index=True)
        strikes = sorted(strikes + extra)
    df["spot_0920"], df["spot_atm"], df["straddle_atm"] = spot, s_atm, st_atm
    df = df.sort_values(["strike", "right", "datetime"]).reset_index(drop=True)
    info = dict(symbol=sym, date=day.isoformat(), expiry=exp.isoformat(), spot_0920=spot,
                spot_atm=s_atm, straddle_atm=st_atm,
                straddle_0920=(round(best[2], 2) if best else None),
                strikes=strikes, contracts=int(df.groupby(["strike", "right"]).ngroups), rows=len(df))
    return df, info


def main(argv=None):
    here = Path(__file__).resolve().parent
    load_env(here / "breeze.env")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2023-12-01", help="oldest day to go back to")
    ap.add_argument("--end", default="2026-12-01", help="newest day (downloads go backwards from here)")
    ap.add_argument("--symbols", default="NIFTY,SENSEX")
    ap.add_argument("--otm", type=int, default=6, help="strikes each side of ATM")
    ap.add_argument("--out", default=str(here / "data"))
    ap.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    ap.add_argument("--skip-list", default=None)
    ap.add_argument("--max-days", type=int, default=0, help="stop after this many index-days (0 = no limit)")
    a = ap.parse_args(argv)

    key, sec = os.environ.get("BREEZE_API_KEY"), os.environ.get("BREEZE_API_SECRET")
    tok = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    if not (key and sec and tok):
        print("Missing BREEZE_API_KEY / BREEZE_API_SECRET / BREEZE_SESSION_TOKEN"); return 2
    try:
        api = Api(connect(key, sec, tok), RateLimiter(CALLS_PER_MIN, a.max_calls))
    except Exception as e:
        print(f"LOGIN FAILED (session token expired? it changes daily): {e}"); return 1

    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    out = Path(a.out)
    skip = set()
    if a.skip_list and Path(a.skip_list).exists():
        skip = {Path(l.strip()).name for l in Path(a.skip_list).read_text().splitlines() if l.strip()}
    cache_p = out / "expiries.json"
    cache = json.loads(cache_p.read_text()) if cache_p.exists() else {}

    start, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    try:
        days = trading_days(api, start, end)[::-1]
    except SessionError as e:
        print(f"LOGIN/SESSION PROBLEM: {e}"); return 1
    todo = [(d, s) for d in days for s in syms if out_path(out, s, d).name not in skip]
    per = (2 * a.otm + 1) * 2 * CALLS_PER_CONTRACT + 5    # extra strike only if budget allows
    print(f"{len(days)} trading days {start}..{end}; {len(days) * len(syms) - len(todo)} index-days done, "
          f"{len(todo)} to go (~{per} calls each, ~{max(1, a.max_calls // per)} per run)")

    saved, worked = 0, []
    result = "done"
    try:
        for d, s in todo:
            left = a.max_calls - api.lim.calls
            if per > left:
                print(f"\nStopping before {s} {d}: needs ~{per} calls, {left} left in this run.")
                result = "cap"; break
            if a.max_days and saved >= a.max_days:
                result = "max-days"; break
            df, info = do_index_day(api, s, d, a.otm, cache, a.max_calls)
            if df is None:
                print(f"  {s} {d}: skipped ({info})"); continue
            p = out_path(out, s, d)
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            df.to_parquet(tmp, index=False)
            os.replace(tmp, p)
            ip = out / f"{s}_OPT" / "days" / f"{s}_{d:%Y-%m-%d}.json"
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_text(json.dumps(info, indent=1))
            cache_p.parent.mkdir(parents=True, exist_ok=True)
            cache_p.write_text(json.dumps(cache, indent=1, sort_keys=True))
            saved += 1; worked.append(f"{s} {d}")
            print(f"  {s} {d} exp {info['expiry']}  spot@9:20 {info['spot_0920']:.1f}  ATM spot {info['spot_atm']}"
                  f" / straddle {info['straddle_atm']} (straddle {info['straddle_0920']})  "
                  f"{len(info['strikes'])} strikes  {info['rows']:>7} rows  [calls {api.lim.calls}/{a.max_calls}]")
    except BudgetExhausted as e:
        print(f"\nStopped: Breeze daily limit reached ({e})."); result = "breeze-limit"
    except SessionError as e:
        print(f"\nStopped: session problem: {e}"); result = "session"
    print(f"\nResult: {result}\nSaved {saved} index-days this run; oldest: {worked[-1] if worked else '-'}"
          f"\nCalls used: {api.lim.calls}")
    return 1 if result == "session" else 0


if __name__ == "__main__":
    sys.exit(main())
