"""
Breeze API 1-second downloader: NIFTY, BANK NIFTY, SENSEX (spot index).

Writes one Parquet file per instrument per trading day:
    <out>/<SYMBOL>/<YEAR>/<SYMBOL>_<YYYY-MM-DD>.parquet
Columns: datetime (IST, naive), open, high, low, close, volume

It can resume: days already on disk (or listed in --skip-list) are skipped,
so you can run it again every day until the full history is in.

Limits it works within (ICICI Breeze):
  * 1,000 candles per request  -> about 23 calls per instrument per day
  * 100 calls/min, 5,000 calls/day -> paced at ~85/min, stops at --max-calls
  * session token valid until midnight -> generate a new one each day

Usage (PC):
    python breeze_index_1sec.py --out "G:/My Drive/BreezeData"            # asks for token
    python breeze_index_1sec.py --start 2024-01-01 --end 2024-03-31 --symbols NIFTY
    python breeze_index_1sec.py --probe                                     # 3-call test
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import time
import urllib.parse
from pathlib import Path

import pandas as pd

# ---------------------------------------------------------------- settings
INSTRUMENTS = {
    # name      : (breeze stock_code, exchange_code)
    "NIFTY":     ("NIFTY",  "NSE"),
    "BANKNIFTY": ("CNXBAN", "NSE"),
    "SENSEX":    ("BSESEN", "BSE"),
}
SESSION_START = dt.time(9, 15, 0)
SESSION_END = dt.time(15, 30, 0)
WINDOW_SECONDS = 990          # < 1,000-candle cap, with margin
CALLS_PER_MIN = 85            # Breeze allows 100
DEFAULT_MAX_CALLS = 4800      # Breeze allows 5,000/day; keep a buffer
HISTORY_YEARS = 3             # Breeze keeps ~3 years of 1-second data
IST_SHIFT = dt.timedelta(hours=5, minutes=30)


# ---------------------------------------------------------------- helpers
def load_env(path: Path) -> None:
    """Read KEY=VALUE lines from breeze.env into os.environ (if present)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def iso(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


class RateLimiter:
    def __init__(self, per_min: int, max_calls: int):
        self.gap = 60.0 / per_min
        self.max_calls = max_calls
        self.calls = 0
        self._last = 0.0

    def wait(self) -> None:
        if self.calls >= self.max_calls:
            raise BudgetExhausted()
        delay = self._last + self.gap - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last = time.monotonic()
        self.calls += 1


class BudgetExhausted(Exception):
    pass


class BreezeError(Exception):
    pass


class Fetcher:
    """Wraps breeze.get_historical_data_v2 with pacing, retries and the
    time-zone check (Breeze labels times with 'Z' but treats them as IST;
    the first call verifies this and adapts if that ever changes)."""

    def __init__(self, breeze, limiter: RateLimiter):
        self.breeze = breeze
        self.limiter = limiter
        self.shift = None  # timedelta to add to requested times; None = unknown

    def _call(self, interval, start, end, code, exch):
        last_err = None
        for attempt in range(5):
            self.limiter.wait()
            try:
                r = self.breeze.get_historical_data_v2(
                    interval=interval, from_date=iso(start), to_date=iso(end),
                    stock_code=code, exchange_code=exch, product_type="cash")
            except Exception as e:  # network hiccup
                last_err = str(e)
                time.sleep(2 ** attempt)
                continue
            if r is None:
                last_err = "empty response"
                time.sleep(2 ** attempt)
                continue
            err = r.get("Error")
            if err:
                low = str(err).lower()
                if "limit" in low and ("day" in low or "exceed" in low):
                    raise BudgetExhausted(err)
                if "session" in low or "token" in low or "unauth" in low:
                    raise BreezeError(f"Session problem: {err}")
                if "no data" in low or "not found" in low:
                    return []
                last_err = err
                time.sleep(2 ** attempt)
                continue
            return r.get("Success") or []
        raise BreezeError(f"Failed after retries: {last_err}")

    def window(self, start, end, code, exch, interval="1second"):
        shift = self.shift or dt.timedelta(0)
        rows = self._call(interval, start + shift, end + shift, code, exch)
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        df["datetime"] = pd.to_datetime(df["datetime"])
        if self.shift is None and interval == "1second":
            self.shift = detect_shift(df["datetime"], start, end)
            if self.shift != dt.timedelta(0):
                print(f"  note: Breeze times are offset; correcting by {self.shift}")
                return self.window(start, end, code, exch, interval)
        return df


def detect_shift(times: pd.Series, start, end) -> dt.timedelta:
    lo, hi = times.min(), times.max()
    if lo >= pd.Timestamp(start) - pd.Timedelta(seconds=1) and hi <= pd.Timestamp(end) + pd.Timedelta(seconds=1):
        return dt.timedelta(0)
    # data came back 5h30m later than asked -> we must ask 5h30m earlier
    if lo >= pd.Timestamp(start + IST_SHIFT) - pd.Timedelta(seconds=1):
        return -IST_SHIFT
    if hi <= pd.Timestamp(end - IST_SHIFT) + pd.Timedelta(seconds=1):
        return IST_SHIFT
    return dt.timedelta(0)


def trading_days(fetch: Fetcher, start: dt.date, end: dt.date) -> list[dt.date]:
    """Trading days from NIFTY daily candles (3 calls cover ~3 years)."""
    days: set[dt.date] = set()
    cur = start
    while cur <= end:
        chunk_end = min(end, cur + dt.timedelta(days=900))
        rows = fetch._call("1day",
                           dt.datetime.combine(cur, dt.time(0, 0)),
                           dt.datetime.combine(chunk_end, dt.time(23, 59)),
                           "NIFTY", "NSE")
        for r in rows:
            days.add(pd.Timestamp(r["datetime"]).date())
        cur = chunk_end + dt.timedelta(days=1)
    return sorted(d for d in days if start <= d <= end)


def fetch_day(fetch: Fetcher, day: dt.date, code: str, exch: str) -> pd.DataFrame:
    t = dt.datetime.combine(day, SESSION_START)
    stop = dt.datetime.combine(day, SESSION_END)
    parts = []
    while t <= stop:
        w_end = min(t + dt.timedelta(seconds=WINDOW_SECONDS - 1), stop)
        df = fetch.window(t, w_end, code, exch)
        if not df.empty:
            parts.append(df)
        t = w_end + dt.timedelta(seconds=1)
    if not parts:
        return pd.DataFrame(columns=["datetime", "open", "high", "low", "close", "volume"])
    df = pd.concat(parts, ignore_index=True)
    keep = [c for c in ["datetime", "open", "high", "low", "close", "volume"] if c in df]
    df = df[keep].drop_duplicates("datetime").sort_values("datetime")
    for c in keep[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.reset_index(drop=True)


def out_path(out: Path, name: str, day: dt.date) -> Path:
    return out / name / str(day.year) / f"{name}_{day:%Y-%m-%d}.parquet"


def read_skip_list(path: str | None) -> set[str]:
    if not path or not Path(path).exists():
        return set()
    return {Path(l.strip()).name for l in Path(path).read_text().splitlines() if l.strip()}


def connect(api_key: str, api_secret: str, token: str):
    from breeze_connect import BreezeConnect  # imported late: it downloads a file on import
    b = BreezeConnect(api_key=api_key)
    b.generate_session(api_secret=api_secret, session_token=token)
    return b


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    here = Path(__file__).resolve().parent
    load_env(here / "breeze.env")

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    today = dt.date.today()
    ap.add_argument("--start", default=None, help="YYYY-MM-DD (default: 3 years ago)")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (default: yesterday)")
    ap.add_argument("--symbols", default="NIFTY,BANKNIFTY,SENSEX")
    ap.add_argument("--out", default=os.environ.get("BREEZE_OUT", str(here / "data")))
    ap.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    ap.add_argument("--skip-list", default=None, help="text file of file names already stored elsewhere")
    ap.add_argument("--newest-first", action="store_true", help="download recent days first")
    ap.add_argument("--last-days", type=int, default=0, help="only the last N trading days (test runs)")
    ap.add_argument("--probe", action="store_true", help="test: fetch 3 windows and print them")
    a = ap.parse_args(argv)

    api_key = os.environ.get("BREEZE_API_KEY")
    api_secret = os.environ.get("BREEZE_API_SECRET")
    if not api_key or not api_secret:
        print("Set BREEZE_API_KEY and BREEZE_API_SECRET (in breeze.env or environment).")
        return 2
    token = os.environ.get("BREEZE_SESSION_TOKEN", "").strip()
    if not token:
        url = "https://api.icicidirect.com/apiuser/login?api_key=" + urllib.parse.quote_plus(api_key)
        print("Log in here, then copy the API Session value from the page:\n  " + url)
        token = input("Paste today's session token: ").strip()

    breeze = connect(api_key, api_secret, token)
    limiter = RateLimiter(CALLS_PER_MIN, a.max_calls)
    fetch = Fetcher(breeze, limiter)

    end = dt.date.fromisoformat(a.end) if a.end else today - dt.timedelta(days=1)
    start = dt.date.fromisoformat(a.start) if a.start else end - dt.timedelta(days=365 * HISTORY_YEARS - 7)
    names = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    bad = [n for n in names if n not in INSTRUMENTS]
    if bad:
        print(f"Unknown symbols {bad}; choose from {list(INSTRUMENTS)}")
        return 2

    if a.probe:
        day = trading_days(fetch, end - dt.timedelta(days=10), end)[-1]
        for n in names:
            code, exch = INSTRUMENTS[n]
            t = dt.datetime.combine(day, SESSION_START)
            df = fetch.window(t, t + dt.timedelta(seconds=59), code, exch)
            print(f"\n{n} ({code}/{exch}) {day}: {len(df)} rows")
            print(df.head(5).to_string(index=False) if not df.empty else "  NO DATA")
        print(f"\nCalls used: {limiter.calls}")
        return 0

    out = Path(a.out)
    skip = read_skip_list(a.skip_list)
    print(f"Range {start} -> {end}; symbols {names}; output {out}")
    if a.last_days:
        start = max(start, end - dt.timedelta(days=a.last_days * 2 + 10))
    days = trading_days(fetch, start, end)
    if a.last_days:
        days = days[-a.last_days:]
    if a.newest_first:
        days = days[::-1]
    todo = [(d, n) for d in days for n in names
            if out_path(out, n, d).name not in skip and not out_path(out, n, d).exists()]
    total = len(days) * len(names)
    print(f"{len(days)} trading days; {total - len(todo)} files done, {len(todo)} to go "
          f"(~{len(todo) * 23} calls, ~{-(-len(todo) * 23 // a.max_calls)} daily runs)")

    saved = 0
    try:
        for d, n in todo:
            code, exch = INSTRUMENTS[n]
            df = fetch_day(fetch, d, code, exch)
            p = out_path(out, n, d)
            p.parent.mkdir(parents=True, exist_ok=True)
            if df.empty:
                print(f"  {n} {d}: no data (marked empty)")
            tmp = p.with_suffix(".tmp")
            df.to_parquet(tmp, index=False)
            os.replace(tmp, p)
            saved += 1
            print(f"  {n} {d}: {len(df):>6} rows   [calls {limiter.calls}/{a.max_calls}]")
    except BudgetExhausted as e:
        print(f"\nStopped: daily call budget reached{(' (' + str(e) + ')') if str(e) else ''}. "
              "Run again tomorrow with a new session token; it continues where it stopped.")
    except BreezeError as e:
        print(f"\nStopped: {e}")
        return 1
    left = len(todo) - saved
    print(f"\nSaved {saved} files this run; {left} left. Calls used: {limiter.calls}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
