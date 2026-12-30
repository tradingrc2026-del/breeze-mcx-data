"""Gold Mini: slippage by strike at entry and exit times, from the recorded order book."""
import sys, glob, numpy as np, pandas as pd
for f in sorted(glob.glob(sys.argv[1] + "/ticks_*.csv.gz")):
    d = pd.read_csv(f, low_memory=False); d = d[(d["index"] == "GOLDM")]
    t = d.recv_ist.str; d["s"] = t[:2].astype(int)*3600 + t[3:5].astype(int)*60 + t[6:].astype(float)
    print("FILE", f, len(d))
    f0 = d[d.kind == "FUT"]
    for lab, a, b in (("15:35-15:40", 56100, 56400), ("15:35 first min", 56100, 56160), ("23:45-23:49", 85500, 85800)):
        x = f0[(f0.s >= a) & (f0.s < b)]
        print("==", lab, "future", x.ltp.median() if len(x) else None)
        o = d[d.kind.isin(["CE", "PE"]) & (d.s < b) & (d.s >= a - 60)].copy(); o["strike"] = o.strike.astype(float).astype(int)
        R = []
        for k, g in o.groupby("strike"):
            r = {}
            for kind, h in g.groupby("kind"):
                h = h[(h.bid1_price > 0) & (h.ask1_price > 0)]
                h = h[h.s >= a] if (h.s >= a).any() else h.tail(1)
                if not len(h): continue
                mid = (h.bid1_price + h.ask1_price)/2
                left, cost = 3.0, 0.0
                px = h[[f"bid{i}_price" for i in range(1, 6)]].to_numpy(float); q = np.nan_to_num(h[[f"bid{i}_qty" for i in range(1, 6)]].to_numpy(float))
                take = np.clip(3 - (q.cumsum(1) - q), 0, q); avg = np.nansum(take*np.nan_to_num(px), 1)/np.maximum(take.sum(1), 1e-9)
                r[kind] = (mid.median(), (h.ask1_price - h.bid1_price).median(), np.median(mid - avg), np.median(take.sum(1)), h.volume.max())
            if len(r) == 2:
                m = r["CE"][0] + r["PE"][0]; s = r["CE"][2] + r["PE"][2]
                R.append((k, abs(r["CE"][0]-r["PE"][0]), m, (r["CE"][1]+r["PE"][1])/m*100, s/m*100, s*10, r["CE"][3], r["PE"][3], r["CE"][4], r["PE"][4]))
        if R: print(pd.DataFrame(R, columns="strike ce_pe_gap premium gap% slip3% rs_per_lot fillCE fillPE volCE volPE".split()).round(2).to_string(index=False))
