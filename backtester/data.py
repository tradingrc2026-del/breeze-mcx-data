"""Load Breeze 1-second parquet files into per-second (or per-minute) price grids.

Folder layout (as written by the downloaders, mirrored from Google Drive):
    <root>/Breeze_Index_1sec/<SYMBOL>/<YEAR>/<SYMBOL>_<YYYY-MM-DD>.parquet
    <root>/Breeze_SENSEX_OPT_1sec/SENSEX_OPT/<YEAR>/SENSEX_OPT_<YYYY-MM-DD>.parquet

A "grid" is one row per second from 09:15:00 to 15:30:00 (22,501 rows). Seconds with
no trade carry the last price forward (open = high = low = close = last close).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

SESSION_START = dt.time(9, 15, 0)
SESSION_END = dt.time(15, 30, 0)

INDEX_DIR = "Breeze_Index_1sec"
OPTION_DIRS = {"SENSEX": ("Breeze_SENSEX_OPT_1sec", "SENSEX_OPT")}


@dataclass
class Bars:
    """OHLC arrays on a fixed time grid (seconds or minutes)."""
    times: pd.DatetimeIndex
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    traded: np.ndarray          # True where at least one real trade/print happened

    def index_at(self, t: dt.datetime) -> int:
        """First bar at or after time t."""
        return int(self.times.searchsorted(pd.Timestamp(t)))

    def __len__(self):
        return len(self.times)


def session_grid(day: dt.date, step_s: int = 1) -> pd.DatetimeIndex:
    return pd.date_range(dt.datetime.combine(day, SESSION_START),
                         dt.datetime.combine(day, SESSION_END), freq=f"{step_s}s")


def to_bars(df: pd.DataFrame, day: dt.date, resolution: str = "1s") -> Bars | None:
    """Turn raw 1-second rows (datetime, open, high, low, close) into a full-session grid.

    resolution "1s" keeps every second; "1min" builds 1-minute candles first
    (what Tradetron-style backtests see)."""
    if df is None or df.empty:
        return None
    s = df.set_index("datetime").sort_index()[["open", "high", "low", "close"]].astype(float)
    s = s[~s.index.duplicated(keep="last")]
    if resolution == "1min":
        s = s.resample("60s", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna(subset=["close"])
        grid = session_grid(day, 60)
    else:
        grid = session_grid(day, 1)
    s = s.reindex(grid)
    traded = s["close"].notna().to_numpy()
    close = s["close"].ffill()
    # before the first print of the day there is no price: leave NaN
    o = s["open"].where(traded, close).to_numpy()
    h = s["high"].where(traded, close).to_numpy()
    lo = s["low"].where(traded, close).to_numpy()
    return Bars(grid, o, h, lo, close.to_numpy(), traded)


class DataStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._opt_cache: dict = {}

    # ---- index -------------------------------------------------------------
    def index_file(self, symbol: str, day: dt.date) -> Path:
        return self.root / INDEX_DIR / symbol / str(day.year) / f"{symbol}_{day:%Y-%m-%d}.parquet"

    def index_bars(self, symbol: str, day: dt.date, resolution="1s") -> Bars | None:
        p = self.index_file(symbol, day)
        return to_bars(pd.read_parquet(p), day, resolution) if p.exists() else None

    # ---- options -----------------------------------------------------------
    def option_file(self, underlying: str, day: dt.date) -> Path:
        top, sub = OPTION_DIRS[underlying]
        return self.root / top / sub / str(day.year) / f"{sub}_{day:%Y-%m-%d}.parquet"

    def option_days(self, underlying: str) -> list[dt.date]:
        top, sub = OPTION_DIRS[underlying]
        files = sorted((self.root / top / sub).rglob(f"{sub}_*.parquet"))
        return [dt.date.fromisoformat(f.stem.split("_")[-1]) for f in files]

    def option_chain(self, underlying: str, day: dt.date) -> pd.DataFrame | None:
        key = (underlying, day)
        if key not in self._opt_cache:
            p = self.option_file(underlying, day)
            self._opt_cache = {key: pd.read_parquet(p) if p.exists() else None}  # keep one day
        return self._opt_cache[key]

    def option_bars(self, underlying, day, strike, right, resolution="1s") -> Bars | None:
        ch = self.option_chain(underlying, day)
        if ch is None:
            return None
        d = ch[(ch["strike"] == strike) & (ch["right"] == right)]
        return to_bars(d, day, resolution)

    def strikes(self, underlying, day) -> list[int]:
        ch = self.option_chain(underlying, day)
        return [] if ch is None else sorted(int(k) for k in ch["strike"].unique())

    def expiry(self, underlying, day):
        ch = self.option_chain(underlying, day)
        return None if ch is None else pd.Timestamp(ch["expiry"].iloc[0]).date()
