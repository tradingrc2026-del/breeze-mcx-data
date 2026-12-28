"""Turns recorded ticks into an entry-time slippage comparison: data/report.html, data/seconds_<day>.csv.gz"""
import configparser, glob, os, re
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
LOT = {"NIFTY": 65, "SENSEX": 20, "CRUDEOIL": 1, "GOLDM": 1}  # Zerodha shows MCX depth in lots
STALE = {"NSE": 10, "MCX": 60}  # ignore a quote older than this many seconds (thin MCX strikes update rarely)
mkt = lambda ix: "MCX" if ix in ("CRUDEOIL", "GOLDM") else "NSE"
# (what, book side used, sign, from, to, compared with, price used for "kept")
SESSIONS = {"NSE": (("entry", "bid", 1, "09:15:05", "12:00", "09:20", "15:25"), ("exit", "ask", -1, "15:00:05", "15:30", "15:25", None)),
            "MCX": (("entry", "bid", 1, "15:30:05", "16:00", "15:35", "23:45"), ("re-sell", "bid", 1, "23:15:00", "23:35", "23:25", "23:40"),
                    ("exit", "ask", -1, "22:55:05", "23:50", "23:45", None))}
hms = lambda s: f"{s//3600:02d}:{s//60%60:02d}:{s%60:02d}"
sec = lambda t: sum(int(x) * m for x, m in zip((t + ":00").split(":")[:3], (3600, 60, 1)))


def walk(px, qty, need):
    """Average price for filling `need` units through the 5 visible levels (any remainder at the 5th price)."""
    q = np.nan_to_num(qty)
    take = np.clip(need - (np.cumsum(q, 1) - q), 0, q)
    left = need - take.sum(1)
    last = pd.DataFrame(px).ffill(axis=1).iloc[:, -1].to_numpy()
    out = (np.nansum(take * np.nan_to_num(px), 1) + left * last) / need
    return out, left > 0


def grid(g, col, secs, strikes, stale):
    """Last known value at each second, per strike; blank if the quote is older than `stale` seconds."""
    p = g.pivot_table(index="s", columns="strike", values=col, aggfunc="last", dropna=False)
    return p.reindex(np.arange(p.index.min(), secs[-1] + 1)).ffill(limit=stale).reindex(index=secs, columns=strikes)


def lots_for(c, ix):
    return [int(x) for x in c["mcx_lots" if mkt(ix) == "MCX" else "lots"].split(",")]


def one_day(path, c):
    df = pd.read_csv(path, low_memory=False)
    t = df.recv_ist.str
    df["s"] = np.ceil(t[:2].astype(int) * 3600 + t[3:5].astype(int) * 60 + t[6:].astype(float)).astype(int)
    delay = c.getint("delay_seconds")
    o = df[df.kind.isin(["CE", "PE"]) & (df.bid1_price > 0) & (df.ask1_price > 0)].copy()
    o["strike"] = o.strike.astype(float).astype(int)
    o["mid"], o["spr"] = (o.bid1_price + o.ask1_price) / 2, o.ask1_price - o.bid1_price
    B = {sd: [o[[f"{sd}{i}_{f}" for i in range(1, 6)]].to_numpy(float) for f in ("price", "qty")] for sd in ("bid", "ask")}
    out = []
    for (ix, exp), g0 in o.groupby(["index", "expiry"]):
      lots = lots_for(c, ix)
      for side, sd, sign, lo, hi, _, kept in SESSIONS[mkt(ix)]:
        if g0.s.max() < sec(lo) + delay or g0.s.min() > sec(hi):
            continue
        pos = o.index.get_indexer(g0.index)
        g = g0.copy()
        for n in lots:
            g[f"w{n}"], g[f"thin{n}"] = walk(B[sd][0][pos], B[sd][1][pos], n * LOT[ix])
        secs = np.arange(sec(lo), min(int(g.s[g.s <= sec(hi)].max()), sec(hi)) + 1)
        both = sorted(set(g.strike[g.kind == "CE"]) & set(g.strike[g.kind == "PE"]))
        G = lambda col, S=secs: [grid(g[g.kind == k], col, S, both, STALE[mkt(ix)]).to_numpy(float) for k in ("CE", "PE")]
        mc, mp = G("mid")
        gap = np.where(np.isnan(mc + mp), np.inf, np.abs(mc - mp))
        ok = np.isfinite(gap).any(1)
        a, r = gap.argmin(1), np.arange(len(secs))
        r2 = np.minimum(r + delay, len(secs) - 1)
        ref = (mc + mp)[r, a]
        d = pd.DataFrame({"side": side, "sec": secs, "index": ix, "expiry": exp, "strike": np.array(both)[a], "straddle_mid": ref})
        d["spread_pct"] = sum(G("spr"))[r, a] / ref * 100
        vol = sum(G("volume"))
        d["volume_1s"] = np.r_[np.nan, (vol[r[1:], a[1:]] - vol[r[:-1], a[1:]])]
        mx = sum(G("mid", np.array([sec(kept)])))[0][a] if kept else np.nan
        for n in lots:
            w = sum(G(f"w{n}"))
            d[f"now{n}"] = sign * (ref - w[r, a]) / ref * 100          # spread + order size, filled instantly
            d[f"slip{n}"] = sign * (ref - w[r2, a]) / ref * 100        # same, but filled `delay` seconds later
            d[f"thin{n}"] = sum(np.nan_to_num(x) for x in G(f"thin{n}"))[r, a] > 0
            d[f"held{n}"] = w[r2, a] - mx                       # points kept if held to exit, no stop-loss
        out.append(d[ok])
    return pd.concat(out)


def main():
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(HERE, "config.ini"), encoding="utf-8-sig")
    c, ddir = cfg["report"], os.path.join(HERE, cfg["record"]["data_dir"])
    days = []
    for f in sorted(glob.glob(os.path.join(ddir, "ticks_*.csv.gz"))):
        day = re.search(r"\d{4}-\d\d-\d\d", os.path.basename(f))[0]
        p = os.path.join(ddir, f"seconds_{day}.csv.gz")
        if not os.path.exists(p):
            one_day(f, c).to_csv(p, index=False)
        days.append(pd.read_csv(p).assign(day=day))
    if not days:
        print("No recordings yet.")
        return
    A = pd.concat(days)
    A["contract"] = A["index"] + A.groupby(["day", "index"]).expiry.rank("dense").map({1: " this expiry", 2: " next expiry"})
    m = A.sec // 60
    A["entry"] = m.map(lambda x: f"{x//60:02d}:{x%60:02d}") + np.where(A.sec % 60 < 10, " first 10 sec", " after 10 sec")
    H, S = [], []
    for (side, con), g in A.groupby(["side", "contract"]):
        ix = g["index"].iloc[0]
        lots = lots_for(c, ix)
        n0 = lots[0]
        at, kept = next((x[5], x[6]) for x in SESSIONS[mkt(ix)] if x[0] == side)
        base = at + " first 10 sec"
        n = g.day.nunique()
        d = g.groupby(["entry", "day"])[["straddle_mid", "spread_pct", "volume_1s"] + [f"slip{x}" for x in lots] + [f"held{n0}"]].mean()
        t = d.groupby("entry").mean()
        if not kept:
            t = t.drop(columns=f"held{n0}")
        t["worst day"] = d[f"slip{n0}"].groupby("entry").max()
        u = d[f"slip{n0}"].unstack("entry")
        if base in u:
            diff = u.sub(u[base], axis=0)                       # same-day comparison with the baseline minute
            mean, sd, k = diff.mean(), diff.std(), diff.count()
            t["vs base"] = mean
            t["days needed"] = np.ceil((2.8 * sd / 0.05) ** 2).clip(lower=20)   # to detect a 0.05% gap, 80% power
            t["verdict"] = np.where((k >= 20) & (mean.abs() > 3 * sd / np.sqrt(k)), np.where(mean < 0, "cheaper", "dearer"), "not proven")
            t.loc[base, ["vs base", "days needed", "verdict"]] = [0, np.nan, "baseline"]
        t = t.rename(columns={"straddle_mid": "straddle (pts)", "spread_pct": "bid-ask gap %", "volume_1s": "volume per sec",
                              f"held{n0}": f"pts kept to {kept}, no SL", **{f"slip{x}": f"slippage % {x} lots" for x in lots}})
        H.append(f"<h2>{side.title()} | {con}: {n} day{'s' * (n > 1)}</h2>" + t.reset_index().to_html(index=False, float_format=lambda x: f"{x:.3f}", na_rep="", border=0))
        S.append(t.reset_index().assign(side=side, contract=con, days=n))
        if side != "entry":
            continue
        near = g[(g.sec >= sec(at) - 15) & (g.sec <= sec(at) + 30)].groupby("sec")[["spread_pct", f"slip{n0}", "volume_1s"]].mean().reset_index()
        near["sec"] = near.sec.map(hms)
        near.columns = ["time", "bid-ask gap %", f"slippage % {n0} lots", "volume per sec"]
        H.append(f"<details><summary>{con}: second by second around {at}</summary>" + near.to_html(index=False, float_format=lambda x: f"{x:.3f}", border=0) + "</details>")
    css = "body{font:14px system-ui;margin:20px}table{border-collapse:collapse}td,th{padding:4px 10px;border-bottom:1px solid #ddd;text-align:right}th{position:sticky;top:0;background:#fff}"
    note = (f"Slippage = straddle mid price at the signal against the average price from selling into the visible bids (entry) or buying from the visible offers (exit) {c['delay_seconds']} "
            "seconds later, as % of premium. Exit rows use the straddle that is ATM at that time. Positive = worse. 'vs base' compares the same days with "
            "the baseline row. 'not proven' stays until there are 20+ days and the gap is clearly larger than day-to-day noise.")
    p = os.path.join(ddir, "report.html")
    with open(p, "w", encoding="utf-8") as f:
        f.write(f"<!DOCTYPE html><meta charset=utf-8><title>Entry slippage</title><style>{css}</style><h1>Entry slippage by time</h1><p>{note}</p>" + "".join(H))
    pd.concat(S).round(3).to_csv(os.path.join(ddir, "summary.csv"), index=False)
    print("Report:", p)


if __name__ == "__main__":
    main()
