"""Find which MCX commodity codes Breeze has data for, and each one's next futures expiry.

For each candidate code it asks for the daily futures candle of one recent trading day
with every weekday from that day to ~2 months ahead as the expiry, stopping at the first
hit. A code whose first answer is a hard error (not just 'no data') is skipped.
Slow by design (CALLS_PER_MIN) so it can run next to the download chains.
"""
import os, json, time, logging, datetime as dt
logging.disable(logging.INFO)
from breeze_connect import BreezeConnect

CALLS_PER_MIN = int(os.environ.get("CALLS_PER_MIN", "15"))
DAY = dt.date.fromisoformat(os.environ.get("PROBE_DAY", "2026-12-30"))
HORIZON = int(os.environ.get("HORIZON_DAYS", "62"))
CODES = os.environ.get("CODES", "").split(",") if os.environ.get("CODES") else [
    "CRUDE", "CRUDEM", "CRUDEOIL", "NATGAS", "NATGASM", "NATURALGAS",
    "GOLD", "GOLDM", "GOLDGUINEA", "GOLDGU", "GOLDPETAL", "GOLDPE", "GOLDTEN",
    "SILVER", "SILVERM", "SILVERMIC", "SILVMI", "SILVEM",
    "COPPER", "ZINC", "ZINCMINI", "ZINCMI", "LEAD", "LEADMINI", "LEADMI",
    "ALUMINIUM", "ALUMIN", "ALUMINI", "ALUMNI", "NICKEL", "COTTON", "MENTHAOIL", "MENOIL",
]

b = BreezeConnect(api_key=os.environ["BREEZE_API_KEY"])
b.generate_session(api_secret=os.environ["BREEZE_API_SECRET"], session_token=os.environ["BREEZE_SESSION_TOKEN"])
iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
t0, t1 = dt.datetime.combine(DAY, dt.time(9, 0)), dt.datetime.combine(DAY, dt.time(23, 59))
gap = 60.0 / CALLS_PER_MIN
calls = 0
last = 0.0


def ask(code, exp):
    global calls, last
    wait = last + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    last = time.time(); calls += 1
    try:
        return b.get_historical_data_v2(interval="1day", from_date=iso(t0), to_date=iso(t1), stock_code=code,
                                        exchange_code="MCX", product_type="futures",
                                        expiry_date=exp.isoformat() + "T07:00:00.000Z")
    except Exception as e:
        return {"Error": f"exception: {e}"}


found, skipped, none = {}, {}, []
for code in CODES:
    code = code.strip().upper()
    hit = None
    for k in range(HORIZON):
        e = DAY + dt.timedelta(days=k)
        if e.weekday() > 4:
            continue
        r = ask(code, e) or {}
        if r.get("Success"):
            c = r["Success"][0]
            hit = {"expiry": e.isoformat(), "close": c.get("close"), "volume": c.get("volume"),
                   "open_interest": c.get("open_interest")}
            break
        err = str(r.get("Error") or "")
        if k == 0 and err and "no data" not in err.lower():
            skipped[code] = err[:150]
            break
    if hit:
        found[code] = hit
        print(f"FOUND  {code:<11} next futures expiry {hit['expiry']}  close {hit['close']}  vol {hit['volume']}  [calls {calls}]", flush=True)
    elif code not in skipped:
        none.append(code)
        print(f"none   {code:<11} (no futures expiring within {HORIZON} days)  [calls {calls}]", flush=True)
    else:
        print(f"error  {code:<11} {skipped[code]}  [calls {calls}]", flush=True)

print("\n=== SUMMARY")
print("Found:", json.dumps(found, indent=1))
print("No data:", none)
print("Errors:", json.dumps(skipped, indent=1))
print("Calls used:", calls)
