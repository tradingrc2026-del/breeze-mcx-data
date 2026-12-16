import sys, datetime as dt, pandas as pd, tempfile, pathlib
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
import breeze_index_1sec as m

class Fake:
    """Mimics Breeze: 1000-candle cap, optional +5:30 offset bug, holidays, daily limit."""
    def __init__(self, offset=False, limit=10**9):
        self.offset, self.calls, self.limit = offset, 0, limit
    def get_historical_data_v2(self, interval, from_date, to_date, stock_code, exchange_code, product_type):
        self.calls += 1
        if self.calls > self.limit:
            return {"Success": None, "Error": "API Limit exceeded for the day", "Status": 500}
        f = dt.datetime.strptime(from_date, "%Y-%m-%dT%H:%M:%S.000Z")
        t = dt.datetime.strptime(to_date, "%Y-%m-%dT%H:%M:%S.000Z")
        if self.offset: f += m.IST_SHIFT; t += m.IST_SHIFT
        if interval == "1day":
            d, rows = f.date(), []
            while d <= t.date():
                if d.weekday() < 5 and d != dt.date(2025, 1, 15):  # fake holiday
                    rows.append({"datetime": f"{d} 00:00:00", "close": 1})
                d += dt.timedelta(days=1)
            return {"Success": rows, "Error": None}
        rows, x = [], f
        lo = dt.datetime.combine(f.date(), dt.time(9,15)); hi = dt.datetime.combine(f.date(), dt.time(15,30))
        while x <= t and len(rows) < 1000:
            if lo <= x <= hi:
                rows.append({"datetime": str(x), "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 0})
            x += dt.timedelta(seconds=1)
        return {"Success": rows, "Error": None}

m.CALLS_PER_MIN = 10**7
def run(fake, out, **kw):
    m.connect = lambda *a: fake
    import os; os.environ.update(BREEZE_API_KEY="k", BREEZE_API_SECRET="s", BREEZE_SESSION_TOKEN="t")
    args = ["--start","2025-01-13","--end","2025-01-17","--out",out] + kw.get("extra", [])
    return m.main(args)

for offset in (False, True):
    out = tempfile.mkdtemp()
    fake = Fake(offset=offset)
    run(fake, out)
    files = sorted(pathlib.Path(out).rglob("*.parquet"))
    df = pd.read_parquet(files[0])
    print("offset", offset, "files", len(files), "rows/day", len(df), df.datetime.min(), df.datetime.max(), "calls", fake.calls)
    assert len(files) == 12 and len(df) == 22501 and df.datetime.is_unique

# budget stop + resume
out = tempfile.mkdtemp()
fake = Fake(limit=60); run(fake, out)
n1 = len(list(pathlib.Path(out).rglob("*.parquet")))
fake2 = Fake(); run(fake2, out)
n2 = len(list(pathlib.Path(out).rglob("*.parquet")))
print("after limit:", n1, "after resume:", n2, "resume calls:", fake2.calls)
assert n2 == 12 and fake2.calls == 1 + (12 - n1) * 23
