"""
MCX 1-SECOND history (Crude, Gold Mini, ...; set SYMBOL) (futures + options ATM +/- N) from ICICI Direct Breeze API.
Resumable. Works in two modes:

  * GitHub Actions (unattended): reads BREEZE_API_KEY / BREEZE_API_SECRET / BREEZE_SESSION_TOKEN
    from environment variables; the workflow restores/uploads state to Google Drive with rclone.
  * Google Colab (interactive): asks for the three values in hidden prompts and writes to Drive.

OUTPUT (one gzip CSV per series per day):
  <OUT_DIR>/CRUDE/FUT_2026-11-19/2026-11-12.csv.gz
  <OUT_DIR>/CRUDE/CE_2026-11-17_6000/2026-11-12.csv.gz
  <OUT_DIR>/CRUDE/manifest.txt     (what is done; this is the resume state, kept on Drive)
  <OUT_DIR>/CRUDE/expiries.json    (resolved expiry calendar)
"""
import os, sys, json, time, getpass, logging
from collections import Counter
from datetime import datetime, timedelta, date, timezone, time as dtime
import pandas as pd

# ============================ CONFIG =======================================
SYMBOL          = "CRUDE"               # Breeze's stock code for MCX Crude Oil (confirmed by test)
START_DATE      = "2024-11-14"          # ~24 months back
END_DATE        = "auto"                # "auto" = yesterday (IST); or a fixed "YYYY-MM-DD"
INCLUDE_FUTURES = True
INCLUDE_OPTIONS = True                  # True = ~10x more calls than futures alone
N_STRIKES       = 2                     # ATM +/- 2  (5 strikes x call+put)
STRIKE_STEP     = 50                    # VERIFY: crude option strike gap
ATM_TIME        = (9, 20)               # ATM fixed from futures price at this time
SESSION_START   = (9, 0)
SESSION_END     = (23, 59)              # covers 23:30 and 23:55 closes
FUT_CHUNK_MIN   = 15                    # first window size for futures (~900 rows)
OPT_CHUNK_MIN   = 60                    # options are sparse; a window auto-splits if it hits ROW_CAP
ROW_CAP         = 1000                  # assumed Breeze rows-per-call limit (auto-split at this size)
MAX_CALLS       = 4800                  # stay under the ~5000/day API cap
SLEEP_SEC       = 0.65                  # ~90 calls/min
RETRIES         = 3
CLOCK_OFFSET_HOURS = 0                  # change only if the time self-check fails
NEWEST_FIRST    = True                  # recent data first; old months that Breeze lacks are skipped
UNAVAILABLE_RETRY_DAYS = 14             # re-check a month Breeze had no contract for after this many days
TEST_DAYS       = 2                     # None = full run
OUT_DIR         = "/content/drive/MyDrive/Breeze_MCX_1sec"
EXPIRY_OVERRIDES = {"fut": {}, "opt": {}}   # e.g. {"fut": {"2026-11": "2026-11-19"}}
FUT_NOMINAL_DAY = 19                    # where expiry auto-detect starts looking
OPT_NOMINAL_DAY = 16
# ===========================================================================


class StopRun(Exception):
    pass


class FetchFailed(Exception):
    pass


class ExpiryNotFound(Exception):
    pass


client = None
CAL_PATH = None
calls = 0
_checked = False
_enforce_checked = False
row_hist = Counter()
_manifest = set()
_atm = {}
AUTH_HINTS = ("session", "token", "unauthor", "expired", "invalid api")


# ------------------------------ settings -------------------------------------
def resolve_end_date():
    global END_DATE
    if str(END_DATE).lower() == "auto":
        ist = datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)
        END_DATE = (ist.date() - timedelta(days=1)).isoformat()


def apply_env():
    """Let the GitHub workflow override settings without editing the file."""
    global OUT_DIR, TEST_DAYS, START_DATE, END_DATE, INCLUDE_OPTIONS, SLEEP_SEC, MAX_CALLS
    global SYMBOL, STRIKE_STEP, N_STRIKES, FUT_NOMINAL_DAY, OPT_NOMINAL_DAY, ATM_TIME, SESSION_START
    e = os.environ
    if e.get("SESSION_START"):                  # download only from this time of day (e.g. 15:30)
        hh, mm = e["SESSION_START"].split(":")[:2]
        SESSION_START = (int(hh), int(mm))
    # contract settings (so the same script serves CRUDE, GOLDM, ...)
    if e.get("SYMBOL"):
        SYMBOL = e["SYMBOL"].strip().upper()
    if e.get("STRIKE_STEP"):
        STRIKE_STEP = int(e["STRIKE_STEP"])
    if e.get("N_STRIKES"):
        N_STRIKES = int(e["N_STRIKES"])
    if e.get("FUT_NOMINAL_DAY"):
        FUT_NOMINAL_DAY = int(e["FUT_NOMINAL_DAY"])
    if e.get("OPT_NOMINAL_DAY"):
        OPT_NOMINAL_DAY = int(e["OPT_NOMINAL_DAY"])
    if e.get("ATM_TIME"):
        hh, mm = e["ATM_TIME"].split(":")[:2]
        ATM_TIME = (int(hh), int(mm))
    if e.get("OUT_DIR"):
        OUT_DIR = e["OUT_DIR"]
    if "TEST_DAYS" in e:
        TEST_DAYS = int(e["TEST_DAYS"]) if e["TEST_DAYS"].strip() else None
    if e.get("START_DATE"):
        START_DATE = e["START_DATE"]
    if e.get("END_DATE"):
        END_DATE = e["END_DATE"]
    if e.get("INCLUDE_OPTIONS"):
        INCLUDE_OPTIONS = e["INCLUDE_OPTIONS"].strip().lower() in ("1", "true", "yes")
    if e.get("SLEEP_SEC"):
        SLEEP_SEC = float(e["SLEEP_SEC"])
    if e.get("MAX_CALLS"):
        MAX_CALLS = int(e["MAX_CALLS"])
    resolve_end_date()


# ------------------------------ helpers -------------------------------------
def stamp(dt):
    return (dt - timedelta(hours=CLOCK_OFFSET_HOURS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def exp_iso(d):
    return d.strftime("%Y-%m-%d") + "T07:00:00.000Z"


def mkey(d):
    return d.strftime("%Y-%m")


def next_key(key):
    y, m = map(int, key.split("-"))
    return f"{y + (m == 12)}-{(m % 12) + 1:02d}"


def day_start(d):
    return datetime.combine(d, dtime(*SESSION_START))


def day_end(d):
    return datetime.combine(d, dtime(*SESSION_END, 59))


def self_check(df, w0, w1):
    global _checked
    t = pd.to_datetime(df["datetime"])
    slack = timedelta(minutes=2)
    if t.min() < w0 - slack or t.max() > w1 + slack:
        raise StopRun(f"TIME MISMATCH: asked {w0} to {w1}, got {t.min()} to {t.max()}. "
                      f"Adjust CLOCK_OFFSET_HOURS (e.g. 5.5 or -5.5) and re-run.")
    _checked = True
    print(f"time self-check OK: asked {w0.time()}-{w1.time()}, got {t.min().time()}-{t.max().time()}")


def call(kind, expiry, right, strike, interval, w0, w1, retries=None):
    """One Breeze call. Returns DataFrame (possibly empty). Raises FetchFailed / StopRun."""
    global calls
    retries = RETRIES if retries is None else retries
    err = ""
    for attempt in range(retries):
        if calls >= MAX_CALLS:
            raise StopRun("daily call cap reached")
        calls += 1
        time.sleep(SLEEP_SEC)
        res = None
        try:
            res = client.get_historical_data_v2(
                interval=interval, from_date=stamp(w0), to_date=stamp(w1),
                stock_code=SYMBOL, exchange_code="MCX",
                product_type="futures" if kind == "fut" else "options",
                expiry_date=exp_iso(expiry), right=right, strike_price=str(strike))
        except Exception as e:
            err = repr(e)
        if res is not None:
            if res.get("Status") == 200:
                df = pd.DataFrame(res.get("Success") or [])
                if interval == "1second":
                    row_hist[len(df)] += 1
                if len(df) and not _checked and "datetime" in df:
                    self_check(df, w0, w1)
                return df
            err = str(res.get("Error") or res)
        if any(h in err.lower() for h in AUTH_HINTS):
            raise StopRun("Login/session problem: " + err)
        time.sleep(3 * (attempt + 1))
    raise FetchFailed(err)


def fetch_window(kind, expiry, right, strike, w0, w1):
    """1-second rows for [w0, w1]; splits the window in half whenever the row cap is hit."""
    df = call(kind, expiry, right, strike, "1second", w0, w1)
    if len(df) >= ROW_CAP:
        if (w1 - w0) < timedelta(seconds=2):
            print("WARNING: row cap hit on a 1-second window", w0)
            return df
        mid = w0 + timedelta(seconds=int((w1 - w0).total_seconds() // 2) + 1)
        a = fetch_window(kind, expiry, right, strike, w0, mid - timedelta(seconds=1))
        b = fetch_window(kind, expiry, right, strike, mid, w1)
        return pd.concat([a, b])
    return df


def fetch_series_day(kind, expiry, right, strike, day, chunk_min):
    frames = []
    s, end = day_start(day), day_end(day)
    while s < end:
        w1 = min(s + timedelta(minutes=chunk_min) - timedelta(seconds=1), end)
        df = fetch_window(kind, expiry, right, strike, s, w1)
        if len(df):
            frames.append(df)
        s += timedelta(minutes=chunk_min)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames).drop_duplicates(subset="datetime")
    out["datetime"] = pd.to_datetime(out["datetime"])
    return out.sort_values("datetime").reset_index(drop=True)


# ------------------------------ storage + state -----------------------------
def sdir(name):
    return os.path.join(OUT_DIR, SYMBOL, name)


def paths(name, day):
    base = os.path.join(sdir(name), day.isoformat())
    return base + ".csv.gz", base + ".nodata"


def manifest_path():
    # each parallel chain appends to its own file (MANIFEST_NAME); all are read on start
    return os.path.join(OUT_DIR, SYMBOL, os.environ.get("MANIFEST_NAME") or "manifest.txt")


def load_manifest():
    _manifest.clear()
    _atm.clear()
    mdir = os.path.join(OUT_DIR, SYMBOL)
    files = sorted(f for f in os.listdir(mdir) if f.startswith("manifest") and f.endswith(".txt")) if os.path.isdir(mdir) else []
    lines = [ln for f in files for ln in open(os.path.join(mdir, f))]
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("ATM|"):
            _, name, d, v = line.split("|")
            _atm[(name, d)] = int(v)
        else:
            _manifest.add(line)


def mark(line):
    _manifest.add(line)
    with open(manifest_path(), "a") as f:
        f.write(line + "\n")


def record_atm(name, day, strike):
    _atm[(name, str(day))] = strike
    with open(manifest_path(), "a") as f:
        f.write(f"ATM|{name}|{day}|{strike}\n")


def is_nodata(name, day):
    return f"NODATA|{name}|{day}" in _manifest or os.path.exists(paths(name, day)[1])


def have(name, day):
    return (f"{name}|{day}" in _manifest or is_nodata(name, day) or os.path.exists(paths(name, day)[0]))


def save(name, day, df, meta):
    os.makedirs(sdir(name), exist_ok=True)
    gz, nod = paths(name, day)
    if df.empty:
        open(nod, "w").close()
        mark(f"NODATA|{name}|{day}")
        return
    for k, v in meta.items():
        df[k] = v
    tmp = gz + ".tmp"
    df.to_csv(tmp, index=False, compression="gzip")
    os.replace(tmp, gz)
    mark(f"{name}|{day}")


def atm_from_df(df):
    t = pd.to_datetime(df["datetime"])
    sub = df[t.dt.time >= dtime(*ATM_TIME)]
    if sub.empty:
        return None
    col = "close" if "close" in df else "open"
    px = float(sub.iloc[0][col])
    return int(round(px / STRIKE_STEP) * STRIKE_STEP) if px > 0 else None


def ensure_series(name, kind, expiry, right, strike, day, chunk_min):
    if have(name, day):
        return
    df = fetch_series_day(kind, expiry, right, strike, day, chunk_min)
    atm = atm_from_df(df) if (kind == "fut" and not df.empty) else None
    save(name, day, df, {"symbol": SYMBOL, "expiry": expiry.isoformat(), "right": right, "strike": strike})
    if atm:
        record_atm(name, day, atm)
    print(f"{day} {name}: {len(df)} rows | calls {calls}")


def atm_strike(fut_name, fut_expiry, day):
    """ATM strike for the day: from saved state, else from the saved file, else one small call."""
    v = _atm.get((fut_name, str(day)))
    if v:
        return v
    gz, _ = paths(fut_name, day)
    if os.path.exists(gz):
        v = atm_from_df(pd.read_csv(gz))
    else:                                    # file lives on Drive only: re-read just the ATM minute
        a = datetime.combine(day, dtime(*ATM_TIME))
        try:
            v = atm_from_df(call("fut", fut_expiry, "others", 0, "1second", a, a + timedelta(minutes=10)))
        except FetchFailed:
            v = None
    if v:
        record_atm(fut_name, day, v)
    return v


# --------------------------- expiry calendar --------------------------------
def weekday_candidates(nom, span=5):
    out = [nom]
    for k in range(1, span + 1):
        out += [nom - timedelta(days=k), nom + timedelta(days=k)]
    return [d for d in out if d.weekday() < 5]


def week_before(d):
    d -= timedelta(days=7)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    last = date.fromisoformat(END_DATE)          # never probe a date that has not happened yet
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    return min(d, last)


def probe_days(d, n=4):
    """d and the n weekdays before it (so a holiday probe day is not fatal)."""
    out = [d]
    while len(out) <= n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out


def probe(kind, expiry, right, strike, day):
    """1-minute whole-day probe. Returns a DataFrame (empty on no data or failure)."""
    try:
        return call(kind, expiry, right, strike, "1minute", day_start(day), day_end(day), retries=1)
    except FetchFailed:
        return pd.DataFrame()


def resolve_month(key, cal, fut_only=False):
    y, m = map(int, key.split("-"))
    cal.setdefault("nofut", {})
    if key not in cal["fut"] and key not in cal["nofut"]:
        nom = date(y, m, FUT_NOMINAL_DAY)
        found = None
        for pday in probe_days(week_before(nom)):          # skip holidays: try a few earlier days
            for c in weekday_candidates(nom):
                if len(probe("fut", c, "others", 0, pday)):
                    found = c
                    break
            if found:
                break
        if not found:
            if fut_only or not INCLUDE_OPTIONS:
                raise ExpiryNotFound(f"no futures contract data for {key}")
            # this month's future is missing in Breeze; the month's options (and the days after
            # the future's expiry) can still be priced from next month's future
            cal["nofut"][key] = date.today().isoformat()
            print("no futures contract data for", key, "- using the next month's future")
        else:
            cal["fut"][key] = found.isoformat()
            print("futures expiry", key, "->", cal["fut"][key])
    if key in cal["nofut"] and fut_only:
        raise ExpiryNotFound(f"no futures contract data for {key}")
    if fut_only:
        return
    if INCLUDE_OPTIONS and key not in cal["opt"]:
        nom = date(y, m, OPT_NOMINAL_DAY)
        # the future to price the options from: this month's, unless it has already expired
        # by the probe day (Gold Mini: options ~26th of month M sit on the future of month M+1)
        fkey = key
        if key not in cal["fut"] or date.fromisoformat(cal["fut"][key]) < week_before(nom):
            fkey = next_key(key)
            resolve_month(fkey, cal, fut_only=True)
        fdf, pday = pd.DataFrame(), None
        for pday in probe_days(week_before(nom)):          # first non-holiday day with futures data
            fdf = probe("fut", date.fromisoformat(cal["fut"][fkey]), "others", 0, pday)
            if not fdf.empty:
                break
        if fdf.empty:
            raise ExpiryNotFound(f"no futures data on {pday} to derive a strike for {key} options")
        col = "close" if "close" in fdf else "open"
        strike = int(round(float(fdf.iloc[0][col]) / STRIKE_STEP) * STRIKE_STEP)
        for c in weekday_candidates(nom):
            if len(probe("opt", c, "call", strike, pday)):
                cal["opt"][key] = c.isoformat()
                break
            # the expiry may be right but this strike not listed: try a round strike 2 steps away
            alt = int(round(float(fdf.iloc[0][col]) / (STRIKE_STEP * 2)) * STRIKE_STEP * 2)
            if alt != strike and len(probe("opt", c, "call", alt, pday)):
                cal["opt"][key] = c.isoformat()
                break
        else:
            raise ExpiryNotFound(f"no options contract data for {key}")
        print("options expiry", key, "->", cal["opt"][key])


def expiry_not_enforced():
    """True if Breeze returns data for an expiry that cannot exist (then auto-detect is unreliable)."""
    nom = date(int(END_DATE[:4]), int(END_DATE[5:7]), FUT_NOMINAL_DAY) + timedelta(days=12)
    while nom.weekday() >= 5:
        nom += timedelta(days=1)
    pday = week_before(date.fromisoformat(END_DATE))
    return len(probe("fut", nom, "others", 0, pday)) > 0


def load_cal():
    p = os.path.join(OUT_DIR, SYMBOL, os.environ.get("EXPIRIES_NAME") or "expiries.json")
    base = os.path.join(OUT_DIR, SYMBOL, "expiries.json")
    src = p if os.path.exists(p) else base
    cal = json.load(open(src)) if os.path.exists(src) else {}
    for k in ("fut", "opt", "unavailable"):
        cal.setdefault(k, {})
    for k in ("fut", "opt"):
        cal[k].update(EXPIRY_OVERRIDES.get(k, {}))
    return cal, p


def save_cal(cal, p):
    json.dump(cal, open(p, "w"), indent=1, sort_keys=True)


def front_for(cal, kind, day):
    """Nearest expiry on/after `day`, looking only at this month and the next."""
    k0 = mkey(day)
    vals = sorted(date.fromisoformat(cal[kind][k]) for k in (k0, next_key(k0)) if k in cal[kind])
    return next((v for v in vals if v >= day), None)


def ensure_expiries(day, cal, cal_path):
    """Make sure the expiries needed to trade `day` are known. Raises ExpiryNotFound if Breeze lacks them."""
    global _enforce_checked

    def resolve(key):
        global _enforce_checked
        if (key in cal["fut"] or key in cal.get("nofut", {})) and (not INCLUDE_OPTIONS or key in cal["opt"]):
            return
        un = cal["unavailable"].get(key)
        if un and not os.environ.get("RECHECK_UNAVAILABLE") and (date.today() - date.fromisoformat(un)).days < UNAVAILABLE_RETRY_DAYS:
            raise ExpiryNotFound(f"{key} has no contract data (checked {un})")
        if not _enforce_checked and not (EXPIRY_OVERRIDES["fut"] or EXPIRY_OVERRIDES["opt"]):
            if expiry_not_enforced():
                raise StopRun("Breeze returned data for an expiry that cannot exist, so auto-detect is unreliable. "
                              "Fill EXPIRY_OVERRIDES with the real expiry dates and re-run.")
            _enforce_checked = True
        try:
            resolve_month(key, cal)
        except ExpiryNotFound:
            cal["unavailable"][key] = date.today().isoformat()
            save_cal(cal, cal_path)
            raise
        cal["unavailable"].pop(key, None)
        save_cal(cal, cal_path)

    k = mkey(day)
    resolve(k)
    need_next = front_for(cal, "fut", day) is None or (INCLUDE_OPTIONS and front_for(cal, "opt", day) is None)
    if need_next:
        resolve(next_key(k))
    return front_for(cal, "fut", day) is not None and (not INCLUDE_OPTIONS or front_for(cal, "opt", day) is not None)


# ------------------------------- main run -----------------------------------
def trading_days():
    d0 = datetime.strptime(START_DATE, "%Y-%m-%d").date()
    d1 = datetime.strptime(END_DATE, "%Y-%m-%d").date()
    days = [d0 + timedelta(n) for n in range((d1 - d0).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    return days[-TEST_DAYS:] if TEST_DAYS else days


def process_day(day, cal):
    f_exp = front_for(cal, "fut", day)
    o_exp = front_for(cal, "opt", day) if INCLUDE_OPTIONS else None
    u_exp = None
    if o_exp:
        u_exp = front_for(cal, "fut", o_exp)
        if u_exp is None:                       # e.g. Gold Mini: options expire before the next month's future
            try:
                ensure_expiries(o_exp, cal, CAL_PATH)
            except ExpiryNotFound:
                pass
            u_exp = front_for(cal, "fut", o_exp)
        if u_exp is None:
            print(day, "no underlying future found for options expiring", o_exp)
            o_exp = None
    futs = []
    if INCLUDE_FUTURES and f_exp:
        futs.append(f_exp)
    if u_exp and u_exp not in futs:
        futs.append(u_exp)
    missing = [e for e in futs if not have(f"FUT_{e}", day)]
    if missing and len(probe("fut", missing[0], "others", 0, day)) == 0:
        for e in missing:                                   # nothing traded all day -> holiday
            save(f"FUT_{e}", day, pd.DataFrame(), {})
        print(day, "no data (holiday)")
        return
    for e in missing:
        ensure_series(f"FUT_{e}", "fut", e, "others", 0, day, FUT_CHUNK_MIN)
    if not o_exp:
        return
    uname = f"FUT_{u_exp}"
    if is_nodata(uname, day):
        return
    atm = atm_strike(uname, u_exp, day)
    if atm is None:
        print(day, "no ATM reference, options skipped")
        return
    for k in range(-N_STRIKES, N_STRIKES + 1):
        for right, tag in (("call", "CE"), ("put", "PE")):
            st = atm + k * STRIKE_STEP
            ensure_series(f"{tag}_{o_exp}_{st}", "opt", o_exp, right, st, day, OPT_CHUNK_MIN)


def run():
    resolve_end_date()
    os.makedirs(os.path.join(OUT_DIR, SYMBOL), exist_ok=True)
    load_manifest()
    days = trading_days()
    if NEWEST_FIRST:
        days = days[::-1]
    global CAL_PATH
    cal, cal_path = load_cal()
    CAL_PATH = cal_path
    stats = Counter()
    status = "done"
    fails = 0
    try:
        for day in days:
            c0 = calls
            try:
                if not ensure_expiries(day, cal, cal_path):
                    stats["skipped"] += 1
                    continue
            except ExpiryNotFound as e:
                stats["skipped"] += 1
                print(day, "skipped:", e)
                continue
            try:
                process_day(day, cal)
                fails = 0
            except FetchFailed as e:
                fails += 1
                stats["failed"] += 1
                print("fetch failed", day, e)
                if fails >= 3:
                    raise StopRun("3 days in a row failed - check login / network")
                continue
            stats["worked" if calls > c0 else "already_complete"] += 1
    except StopRun as e:
        status = "cap" if "call cap" in str(e) else "error"
        print("STOPPED:", e)
    reached = stats["worked"] + stats["already_complete"] + stats["skipped"] + stats["failed"]
    lines = [f"Result: {status}",
             f"Calls used: {calls}",
             f"Days in range: {len(days)} | worked this run: {stats['worked']} | already complete: {stats['already_complete']} "
             f"| skipped (no contract data): {stats['skipped']} | failed: {stats['failed']} | not reached: {len(days) - reached}"]
    print("\n".join(lines))
    if TEST_DAYS:
        print("rows-per-call histogram (top 8):", row_hist.most_common(8))
        print("If one round number (500, 1000...) repeats a lot, that is Breeze's row cap - set ROW_CAP to it.")
    if status == "done":
        print("ALL DONE")
    elif status == "cap":
        print("Call limit reached for today. Run again tomorrow with a fresh session token to continue.")
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a") as f:
            f.write("### MCX 1-second download\n" + "\n".join("- " + x for x in lines) + "\n")
    return status


def main():
    global client, OUT_DIR
    apply_env()
    logging.disable(logging.INFO)               # hide the SDK's DEBUG chatter
    in_ci = bool(os.environ.get("BREEZE_SESSION_TOKEN"))
    if in_ci:
        key = os.environ["BREEZE_API_KEY"]
        secret = os.environ["BREEZE_API_SECRET"]
        token = os.environ["BREEZE_SESSION_TOKEN"]
    else:
        try:
            from google.colab import drive
            drive.mount("/content/drive")
        except ImportError:
            print("Not in Colab: using OUT_DIR as given:", OUT_DIR)
        key = os.environ.get("BREEZE_API_KEY") or getpass.getpass("Breeze API key: ")
        secret = os.environ.get("BREEZE_API_SECRET") or getpass.getpass("Breeze API secret: ")
        token = getpass.getpass("Today's session token: ")
        if TEST_DAYS:
            OUT_DIR += "_test"
    from breeze_connect import BreezeConnect
    client = BreezeConnect(api_key=key)
    client.generate_session(api_secret=secret, session_token=token)
    status = run()
    if in_ci and status == "error":
        sys.exit(1)


if __name__ == "__main__":
    main()
