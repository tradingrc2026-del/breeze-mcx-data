"""Offline tests against a simulated Breeze server. Run: python tests/test_sim.py"""
import sys, os, tempfile, glob, shutil, subprocess, json
from datetime import datetime, date, timedelta
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, "fakebreeze")); sys.path.insert(0, ROOT)
import pandas as pd
import breeze_connect as bc
import breeze_mcx_1sec as m

PASS = []
def ok(name, cond, extra=""):
    PASS.append(cond); print(("PASS " if cond else "FAIL ") + name, extra)

def setup(out, maxcalls=10**6, start="2026-11-02", end="2026-11-12", test_days=3, opts=True, cutoff=date(2026, 11, 12)):
    m.OUT_DIR = out; m.SLEEP_SEC = 0; m.TEST_DAYS = test_days; m.START_DATE = start; m.END_DATE = end
    m.MAX_CALLS = maxcalls; m.calls = 0; m._checked = False; m._enforce_checked = False
    m.INCLUDE_OPTIONS = opts; m.row_hist.clear()
    c = bc.Fake(); c.cutoff = cutoff; m.client = c
    return c

def expected(name, day):
    f = datetime.combine(day, datetime.min.time()).replace(hour=9)
    t = datetime.combine(day, datetime.min.time()).replace(hour=23, minute=59, second=59)
    if name.startswith("FUT_"):
        kind, exp, st = "futures", date.fromisoformat(name[4:]), 0
    else:
        _, e, st = name.split("_"); kind, exp, st = "options", date.fromisoformat(e), int(st)
    fk = bc.Fake(); fk.cutoff = date(2099, 1, 1)
    return len(fk.rows("1second", f, t, kind, exp, st))

def files(out):
    return sorted(glob.glob(os.path.join(out, m.SYMBOL, "*", "*.csv.gz")))

def check_rows(out):
    bad = 0
    for gz in files(out):
        name = os.path.basename(os.path.dirname(gz)); day = date.fromisoformat(os.path.basename(gz)[:10])
        df = pd.read_csv(gz)
        if len(df) != expected(name, day) or not df.datetime.is_unique or not df.datetime.is_monotonic_increasing:
            bad += 1; print("  MISMATCH", name, day, len(df), expected(name, day))
    return bad

def series_by_day(out):
    d = {}
    for gz in files(out):
        d.setdefault(os.path.basename(gz)[:10], set()).add(os.path.basename(os.path.dirname(gz)))
    return d

# ---- S1: like the user's run
print("== S1 basic run + rerun")
d1 = tempfile.mkdtemp(); c = setup(d1)
st = m.run(); ok("S1 status done", st == "done", st)
ok("S1 22 files", len(files(d1)) == 22, len(files(d1)))
ok("S1 row counts exact", check_rows(d1) == 0)
n0 = c.n; m.calls = 0; m.run(); ok("S1 rerun makes zero API calls", c.n == n0, c.n - n0)

# ---- S2: fresh runner with only manifest + expiries (state restore)
print("== S2 cap stop, then resume on a fresh runner with state only")
d2 = tempfile.mkdtemp(); setup(d2, maxcalls=150)
st = m.run(); ok("S2 first run stops on cap", st == "cap", st)
d3 = tempfile.mkdtemp(); os.makedirs(os.path.join(d3, m.SYMBOL))
for f in ("manifest.txt", "expiries.json"):
    shutil.copy(os.path.join(d2, m.SYMBOL, f), os.path.join(d3, m.SYMBOL, f))
setup(d3)
st = m.run(); ok("S2 resume status done", st == "done", st)
f2 = {os.path.relpath(x, d2) for x in files(d2)}; f3 = {os.path.relpath(x, d3) for x in files(d3)}
ok("S2 no file downloaded twice", not (f2 & f3), sorted(f2 & f3)[:3])
ok("S2 union has all 22 files", len(f2 | f3) == 22, len(f2 | f3))
ok("S2 row counts exact", check_rows(d2) == 0 and check_rows(d3) == 0)

# ---- S2b: ATM missing from state and fut file not local -> one small call recovers it
print("== S2b ATM recovery")
d4 = tempfile.mkdtemp(); os.makedirs(os.path.join(d4, m.SYMBOL))
shutil.copy(os.path.join(d1, m.SYMBOL, "expiries.json"), os.path.join(d4, m.SYMBOL, "expiries.json"))
lines = [l for l in open(os.path.join(d1, m.SYMBOL, "manifest.txt")) if not l.startswith("ATM|") and not l.startswith(("CE_", "PE_"))]
open(os.path.join(d4, m.SYMBOL, "manifest.txt"), "w").writelines(lines)
setup(d4); st = m.run()
ok("S2b status done", st == "done", st)
ok("S2b only the 20 option files fetched", len(files(d4)) == 20 and all(os.path.basename(os.path.dirname(x)).startswith(("CE_", "PE_")) for x in files(d4)), len(files(d4)))
ok("S2b row counts exact", check_rows(d4) == 0)

# ---- S3: contracts across an expiry boundary, newest first, months resolved lazily
print("== S3 cross-month")
d5 = tempfile.mkdtemp(); setup(d5, start="2026-10-14", end="2026-10-21", test_days=None)
st = m.run(); ok("S3 status done", st == "done", st)
sb = series_by_day(d5)
def opts(e): return {f"{t}_{e}_{s}" for t in ("CE", "PE") for s in range(5900, 6101, 50)}
exp_sets = {
 "2026-10-14": {"FUT_2026-10-20"} | opts("2026-10-15"),
 "2026-10-15": {"FUT_2026-10-20"} | opts("2026-10-15"),
 "2026-10-16": {"FUT_2026-10-20", "FUT_2026-11-19"} | opts("2026-11-17"),
 "2026-10-19": {"FUT_2026-10-20", "FUT_2026-11-19"} | opts("2026-11-17"),
 "2026-10-20": {"FUT_2026-10-20", "FUT_2026-11-19"} | opts("2026-11-17"),
 "2026-10-21": {"FUT_2026-11-19"} | opts("2026-11-17")}
ok("S3 right contracts every day", sb == exp_sets, {k: (sb.get(k) ^ v) for k, v in exp_sets.items() if sb.get(k) != v})
ok("S3 row counts exact", check_rows(d5) == 0)

# ---- S4: months Breeze has no contracts for are skipped, remembered, and not re-probed
print("== S4 unavailable months")
d6 = tempfile.mkdtemp(); c = setup(d6, start="2026-08-03", end="2026-10-21", test_days=None, opts=False)
st = m.run(); ok("S4 status done", st == "done", st)
cal = json.load(open(os.path.join(d6, m.SYMBOL, "expiries.json")))
ok("S4 Aug+Sep marked unavailable", {"2026-08", "2026-09"} <= set(cal["unavailable"]), cal["unavailable"])
ok("S4 October fut files present", len(files(d6)) >= 15, len(files(d6)))
n0 = c.n; m.calls = 0; m.run(); ok("S4 rerun makes zero API calls", c.n == n0, c.n - n0)

# ---- S5: GitHub-style entrypoint, env vars only, exit codes, job summary
print("== S5 CI entrypoint")
d7 = tempfile.mkdtemp(); summ = os.path.join(d7, "summary.md")
env = dict(os.environ, PYTHONPATH=os.path.join(HERE, "fakebreeze"), BREEZE_API_KEY="k", BREEZE_API_SECRET="s",
           BREEZE_SESSION_TOKEN="good", OUT_DIR=os.path.join(d7, "out"), TEST_DAYS="2", START_DATE="2026-11-02",
           END_DATE="2026-11-12", SLEEP_SEC="0", INCLUDE_OPTIONS="false", GITHUB_STEP_SUMMARY=summ)
r = subprocess.run([sys.executable, "breeze_mcx_1sec.py"], cwd=ROOT, env=env, capture_output=True, text=True)
ok("S5 exit 0 with good token", r.returncode == 0, r.stdout[-300:] + r.stderr[-300:])
ok("S5 files written", len(glob.glob(os.path.join(d7, "out", m.SYMBOL, "*", "*.csv.gz"))) == 2)
ok("S5 job summary written", os.path.exists(summ) and "Calls used" in open(summ).read())
env2 = dict(env, BREEZE_SESSION_TOKEN="bad", OUT_DIR=os.path.join(d7, "out2"))
r2 = subprocess.run([sys.executable, "breeze_mcx_1sec.py"], cwd=ROOT, env=env2, capture_output=True, text=True)
ok("S5 exit 1 with expired token", r2.returncode == 1 and "Login/session problem" in r2.stdout, r2.stdout[-200:])

# ---- END_DATE=auto
m.END_DATE = "auto"; m.resolve_end_date()
ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
ok("auto END_DATE is yesterday (IST)", m.END_DATE == (ist.date() - timedelta(days=1)).isoformat(), m.END_DATE)

print("\nALL PASSED" if all(PASS) else "\nSOME FAILED"); print(sum(PASS), "/", len(PASS))
