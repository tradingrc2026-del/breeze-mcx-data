"""List option underlyings: NSE/BSE F&O from Breeze's public security master, MCX via get_names."""
import io, os, zipfile, urllib.request, csv, collections, json, logging
raw = urllib.request.urlopen("https://directlink.icicidirect.com/NewSecurityMaster/SecurityMaster.zip", timeout=120).read()
z = zipfile.ZipFile(io.BytesIO(raw))
os.makedirs("underlyings", exist_ok=True)
for n, exch in (("FONSEScripMaster.txt", "NFO"), ("FOBSEScripMaster.txt", "BFO")):
    rows = list(csv.DictReader(io.StringIO(z.read(n).decode("latin-1"))))
    rows = [{k.strip().strip('"'): (v or "").strip().strip('"') for k, v in r.items()} for r in rows]
    u = {}
    for r in rows:
        it = r["InstrumentName"]
        if not it.startswith("OPT"):
            continue
        k = r["ShortName"]
        d = u.setdefault(k, {"type": "INDEX" if it == "OPTIDX" else "STOCK", "name": r["CompanyName"],
                             "lot": r["LotSize"], "expiries": set(), "strikes": set()})
        d["expiries"].add(r["ExpiryDate"]); d["strikes"].add(r["StrikePrice"])
    with open(f"underlyings/{exch}.csv", "w") as f:
        f.write("exchange,type,breeze_code,name,lot_size,live_expiries,live_strikes\n")
        for k, d in sorted(u.items(), key=lambda x: (x[1]["type"] != "INDEX", x[0])):
            f.write(f'{exch},{d["type"]},{k},"{d["name"]}",{d["lot"]},{len(d["expiries"])},{len(d["strikes"])}\n')
    print(f"=== {exch}: {sum(d['type']=='INDEX' for d in u.values())} index + {sum(d['type']=='STOCK' for d in u.values())} stock option underlyings")
    for k, d in u.items():
        if d["type"] == "INDEX":
            print(f"  INDEX {k:<10} {d['name']:<35} lot {d['lot']:<5} expiries {len(d['expiries'])}")
    print("  STOCKS:", " ".join(sorted(k for k, d in u.items() if d["type"] == "STOCK")))

tok = os.environ.get("BREEZE_SESSION_TOKEN")
if tok:
    logging.disable(logging.INFO)
    from breeze_connect import BreezeConnect
    b = BreezeConnect(api_key=os.environ["BREEZE_API_KEY"])
    b.generate_session(api_secret=os.environ["BREEZE_API_SECRET"], session_token=tok)
    cands = ["CRUDE", "CRUDEM", "CRUDEOIL", "CRUDEOILM", "GOLD", "GOLDM", "GOLDMINI", "GOLDGUINEA", "GOLDPETAL", "GOLDTEN",
             "SILVER", "SILVERM", "SILVERMIC", "SILVERMINI", "NATGAS", "NATGASM", "NATURALGAS", "COPPER", "ZINC", "ZINCMINI",
             "LEAD", "LEADMINI", "ALUMINIUM", "ALUMINI", "NICKEL", "COTTON", "MENTHAOIL", "CPO", "KAPAS"]
    print("=== MCX codes recognised by Breeze (get_names):")
    out = {}
    for c in cands:
        try:
            r = b.get_names(exchange_code="MCX", stock_code=c)
            out[c] = r
            print(" ", c, "->", json.dumps(r)[:300])
        except Exception as e:
            print(" ", c, "-> error", str(e)[:150])
    json.dump(out, open("underlyings/MCX_get_names.json", "w"), indent=1, default=str)
