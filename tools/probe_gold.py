"""Find Breeze's code for MCX Gold Mini (and Gold), asking exactly the way the working
Crude downloader asks: 1-second candles, one 990-second window, right="others" and
strike "0" for futures. CRUDE goes first as a control: if CRUDE finds nothing, the
call format is wrong, not the codes.

Expiries come from the MCX bhavcopy (Dec 2026):
  GOLDM futures 05 Jan 2027 / 05 Feb 2027, options 29 Jan 2027
  GOLD  futures 05 Feb 2027 / 02 Apr 2027, options 26 Jan 2027
"""
import os, time, logging, datetime as dt
logging.disable(logging.INFO)
from breeze_connect import BreezeConnect

DAY = os.environ.get("PROBE_DAY", "2026-12-30")
W0, W1 = f"{DAY}T16:00:00.000Z", f"{DAY}T16:16:29.000Z"
GAP = 60.0 / int(os.environ.get("CALLS_PER_MIN", "40"))

FUT = [("CRUDE", "2027-01-19")]
for code in ["GOLDM", "GOLDMINI", "GOLDMI", "GOLDMN", "GLDMIN", "GOLDMIN", "GOLDM1", "GOLD"]:
    for e in ["2027-01-05", "2027-02-05"]:
        FUT.append((code, e))
FUT += [("GOLD", "2027-04-02"), ("GOLDGUINEA", "2027-01-30"), ("GOLDPETAL", "2027-01-30"), ("GOLDTEN", "2027-01-30")]

b = BreezeConnect(api_key=os.environ["BREEZE_API_KEY"])
b.generate_session(api_secret=os.environ["BREEZE_API_SECRET"], session_token=os.environ["BREEZE_SESSION_TOKEN"])
calls, last = 0, 0.0


def ask(code, exp, product, right, strike):
    global calls, last
    w = last + GAP - time.time()
    if w > 0:
        time.sleep(w)
    last = time.time(); calls += 1
    try:
        r = b.get_historical_data_v2(interval="1second", from_date=W0, to_date=W1, stock_code=code,
                                     exchange_code="MCX", product_type=product,
                                     expiry_date=exp + "T07:00:00.000Z", right=right, strike_price=str(strike))
    except Exception as e:
        return 0, f"exception {e}"[:120], None
    rows = (r or {}).get("Success") or []
    return len(rows), str((r or {}).get("Error") or "")[:120], (rows[-1] if rows else None)


found = []
for code, exp in FUT:
    n, err, x = ask(code, exp, "futures", "others", 0)
    tag = "FOUND" if n else "none "
    extra = f"last {x['datetime']} close {x.get('close')} vol {x.get('volume')} oi {x.get('open_interest')}" if x else err
    print(f"{tag} futures {code:<11} exp {exp}: {n} rows  {extra}  [calls {calls}]", flush=True)
    if n and code != "CRUDE":
        found.append((code, exp, float(x["close"])))

# options on every code that had futures
for code, fexp, px in found:
    oexps = ["2027-01-29", "2027-01-27", "2027-01-26", "2027-02-26"] if code != "GOLD" else ["2027-01-26", "2027-02-23", "2027-03-26"]
    atm = int(round(px / 500) * 500) if code != "GOLD" else int(round(px / 1000) * 1000)
    for oe in oexps:
        for right in ["call", "put"]:
            n, err, x = ask(code, oe, "options", right, atm)
            extra = f"last {x['datetime']} close {x.get('close')} vol {x.get('volume')}" if x else err
            print(f"{'FOUND' if n else 'none '} options {code:<11} exp {oe} {right} {atm}: {n} rows  {extra}  [calls {calls}]", flush=True)

print("Calls used:", calls)
