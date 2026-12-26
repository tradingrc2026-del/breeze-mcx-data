"""List F&O / MCX underlyings from Breeze's public security master (no login needed)."""
import io, zipfile, urllib.request, csv, collections
raw = urllib.request.urlopen("https://directlink.icicidirect.com/NewSecurityMaster/SecurityMaster.zip", timeout=120).read()
z = zipfile.ZipFile(io.BytesIO(raw))
print("FILES:", z.namelist())
for n in z.namelist():
    txt = z.read(n).decode("latin-1")
    rows = list(csv.reader(io.StringIO(txt)))
    print(f"\n######## {n}: {len(rows)-1} rows")
    print("HEADER:", [h.strip().strip('"') for h in rows[0]][:40])
    for r in rows[1:4]:
        print("SAMPLE:", [c.strip().strip('"') for c in r][:40])
