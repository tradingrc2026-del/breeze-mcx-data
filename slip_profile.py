"""Second-by-second ATM straddle, 09:19:00-09:36:00, from Breeze 1-second option trades."""
import datetime as dt, re, sys
from pathlib import Path
import numpy as np, pandas as pd
from slip_validate import grids, atm, sec
files, R = {}, []
for p in sorted(Path(sys.argv[1]).rglob("*_OPT_*.parquet")):
    ix, day = re.search(r"(NIFTY|SENSEX)_OPT_(\d{4}-\d\d-\d\d)", p.name).groups()
    if (ix, day) not in files or "IDX" in str(p):
        files[ix, day] = p
for (ix, day), p in sorted(files.items()):
    df = pd.read_parquet(p)
    K, G = grids(df)
    dte = (pd.Timestamp(df.expiry.iloc[0]).date() - dt.date.fromisoformat(day)).days
    f = atm(K, G, sec(9, 20))
    for t in range(sec(9, 19), sec(9, 36) + 1):
        j = atm(K, G, t)
        if j is None or f is None:
            continue
        S = lambda k, i: G["C"][k][t, i] + G["P"][k][t, i]
        R.append((ix, day, dte, t, K[j], S("t", j), S("l", j), S("v", j), S("t", f)))
    print(ix, day, "ok", flush=True)
Path(sys.argv[2]).mkdir(exist_ok=True)
pd.DataFrame(R, columns="index day dte t strike px low vol fixed".split()).round(3).to_csv(f"{sys.argv[2]}/profile.csv.gz", index=False)
