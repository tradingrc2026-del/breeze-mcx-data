"""Find Breeze's stock code and real expiries for an MCX contract (default: Gold Mini)."""
import os, io, zipfile, urllib.request, datetime as dt, json, logging
logging.disable(logging.INFO)
from breeze_connect import BreezeConnect
b = BreezeConnect(api_key=os.environ["BREEZE_API_KEY"])
b.generate_session(api_secret=os.environ["BREEZE_API_SECRET"], session_token=os.environ["BREEZE_SESSION_TOKEN"])
want = os.environ.get("PROBE", "GOLD")

print("== security master lines mentioning", want)
try:
    raw = urllib.request.urlopen("https://directlink.icicidirect.com/NewSecurityMaster/SecurityMaster.zip", timeout=60).read()
    z = zipfile.ZipFile(io.BytesIO(raw))
    print("files:", z.namelist())
    for n in z.namelist():
        if "MCX" in n.upper() or "COM" in n.upper():
            lines = z.read(n).decode("latin-1").splitlines()
            print(n, "header:", lines[0][:300])
            hits = [l for l in lines if want in l.upper()][:40]
            for l in hits: print("  ", l[:300])
except Exception as e:
    print("master download failed:", e)

for code in ["GOLDM", "GOLDMI", "GOLDMINI", "GOLDMN", "GOLD"]:
    try:
        print("get_names", code, b.get_names(exchange_code="MCX", stock_code=code))
    except Exception as e:
        print("get_names", code, "error", e)

day0 = dt.datetime(2026, 12, 24, 9, 0); day1 = dt.datetime(2026, 12, 24, 23, 59)
iso = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S.000Z")
found = {}
for code in ["GOLDM", "GOLDMINI", "GOLD"]:
    for m in [(2027, 1), (2027, 2), (2027, 3)]:
        for d in range(1, 29):
            e = dt.date(*m, d)
            if e.weekday() > 4: continue
            r = b.get_historical_data_v2(interval="1day", from_date=iso(day0), to_date=iso(day1), stock_code=code,
                                         exchange_code="MCX", product_type="futures", expiry_date=e.isoformat()+"T07:00:00.000Z")
            if r and r.get("Success"):
                found.setdefault(code, []).append((e.isoformat(), r["Success"][0].get("close")))
print("FUTURES FOUND:", json.dumps(found, indent=1))
