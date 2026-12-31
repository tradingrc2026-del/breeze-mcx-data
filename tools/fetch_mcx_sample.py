"""Fetch Breeze 1-second candles for a few MCX option contracts on given days and print them
compactly to the log (no data is committed), for comparing with another vendor's data.

CONTRACTS env: semicolon list of  day,code,expiry,right,strike  e.g.
  2026-12-29,GOLDM,2026-12-29,put,124000;2026-12-30,GOLDM,2027-01-29,put,110000
Output lines:  B|<day>|<code>|<expiry>|<right>|<strike>|<HH:MM:SS>|o|h|l|c|v|oi
"""
import os, time, logging, datetime as dt
logging.disable(logging.INFO)
from breeze_connect import BreezeConnect

b = BreezeConnect(api_key=os.environ["BREEZE_API_KEY"])
b.generate_session(api_secret=os.environ["BREEZE_API_SECRET"], session_token=os.environ["BREEZE_SESSION_TOKEN"])
gap = 60.0 / int(os.environ.get("CALLS_PER_MIN", "15"))
iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
calls, last = 0, 0.0
for spec in [s for s in os.environ["CONTRACTS"].split(";") if s.strip()]:
    day, code, exp, right, strike = [x.strip() for x in spec.split(",")]
    d = dt.date.fromisoformat(day)
    t, stop = dt.datetime.combine(d, dt.time(9, 0)), dt.datetime.combine(d, dt.time(23, 55))
    n = 0
    first_err = None
    while t <= stop:
        w1 = min(t + dt.timedelta(seconds=989), stop)
        wait = last + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        last = time.time(); calls += 1
        try:
            r = b.get_historical_data_v2(interval="1second", from_date=iso(t), to_date=iso(w1), stock_code=code,
                                         exchange_code="MCX", product_type="options",
                                         expiry_date=exp + "T07:00:00.000Z", right=right, strike_price=strike)
        except Exception as e:
            r = {"Error": str(e)}
        rows = (r or {}).get("Success") or []
        if not rows and first_err is None and (r or {}).get("Error"):
            first_err = str(r["Error"])[:120]
        for x in rows:
            print(f"B|{day}|{code}|{exp}|{right}|{strike}|{str(x['datetime'])[11:19]}|{x.get('open')}|{x.get('high')}|"
                  f"{x.get('low')}|{x.get('close')}|{x.get('volume')}|{x.get('open_interest')}")
            n += 1
        t = w1 + dt.timedelta(seconds=1)
        if n == 0 and t > dt.datetime.combine(d, dt.time(11, 0)):
            break          # nothing by 11:00 -> contract/code not available; move on
    print(f"SUMMARY {spec}: {n} rows; first error: {first_err}  [calls {calls}]", flush=True)
