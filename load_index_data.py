"""Load downloaded 1-second data for backtests.

    from load_index_data import load
    df = load("NIFTY", "2025-01-01", "2025-03-31")              # 1-second
    m1 = load("BANKNIFTY", "2025-01-01", "2025-01-31", "1min")  # resampled
"""
import os
from pathlib import Path
import pandas as pd

ROOT = Path(os.environ.get("BREEZE_OUT", Path(__file__).resolve().parent / "data"))


def load(symbol, start, end, resample=None, root=ROOT):
    s, e = pd.Timestamp(start).date(), pd.Timestamp(end).date()
    files = [p for p in sorted((Path(root) / symbol).rglob(f"{symbol}_*.parquet"))
             if s <= pd.Timestamp(p.stem.split("_")[-1]).date() <= e]
    if not files:
        raise FileNotFoundError(f"No {symbol} files between {s} and {e} in {root}")
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True).set_index("datetime")
    if resample:
        agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
        df = df.resample(resample, label="left", closed="left").agg(agg).dropna(subset=["open"])
    return df
