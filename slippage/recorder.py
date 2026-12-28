"""Records live Nifty / Sensex / Crude Oil / Gold Mini straddle strikes from Zerodha Kite Connect. READ-ONLY: contains no order code."""
import configparser, csv, ctypes, datetime as D, gzip, http.server, json, os, shutil, sys, threading, time
import urllib.parse, webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
IST = D.timezone(D.timedelta(hours=5, minutes=30))
SPOT = {"NIFTY": 256265, "SENSEX": 265}
VIX = 264969
STEP = {"NIFTY": 50, "SENSEX": 100, "CRUDEOIL": 50, "GOLDM": 500}
MCX = ("CRUDEOIL", "GOLDM")
HEAD = (["recv_ist", "symbol", "index", "kind", "strike", "expiry", "exch_time", "last_trade_time", "ltp", "last_qty",
         "volume", "oi", "total_buy_qty", "total_sell_qty"] +
        [f"{s}{i}_{f}" for s in ("bid", "ask") for i in range(1, 6) for f in ("price", "qty", "orders")])


def now():
    return D.datetime.now(IST)


def say(m):
    print(now().strftime("%H:%M:%S"), m, flush=True)


def windows(text, day):
    out = []
    for w in filter(str.strip, text.split(",")):
        a, b = [D.time.fromisoformat(x.strip()) for x in w.split("-")]
        out.append((D.datetime.combine(day, a, IST), D.datetime.combine(day, b, IST)))
    return sorted(out)


class Recorder:
    def __init__(self, instruments, cfg, path, day):
        self.cfg, self.day, self.lock = cfg, day, threading.Lock()
        self.wins = {"NSE": windows(cfg["windows"], day), "MCX": windows(cfg["mcx_windows"], day)}
        self.meta = {} if not self.wins["NSE"] else {SPOT["NIFTY"]: ("NIFTY 50", "NIFTY", "SPOT", "", ""), SPOT["SENSEX"]: ("SENSEX", "SENSEX", "SPOT", "", ""),
                     VIX: ("INDIA VIX", "VIX", "SPOT", "", "")}
        self.chain, self.have, self.ws = {}, {k: set() for k in STEP}, None
        self.driver = {v: k for k, v in SPOT.items()} if self.wins["NSE"] else {}  # token whose price sets the ATM strike
        want = [("NIFTY", cfg.getint("nifty_expiries")), ("SENSEX", cfg.getint("sensex_expiries"))] if self.wins["NSE"] else []
        want += [(k, 1) for k in MCX] if self.wins["MCX"] else []
        for ix, n in want:
            mine = [i for i in instruments if i["name"] == ix and i["expiry"] and i["expiry"] >= day]
            opts = [i for i in mine if i["instrument_type"] in ("CE", "PE")]
            # the live MCX strategies skip option expiry day, so there the expiry must be after today
            exps = sorted({i["expiry"] for i in opts if ix not in MCX or i["expiry"] > day})[:n]
            if not exps:
                raise SystemExit(f"No live {ix} option contracts found in Zerodha's instrument list")
            self.chain[ix] = {}
            for i in opts:
                if i["expiry"] in exps:
                    self.chain[ix].setdefault(int(i["strike"]), []).append(i)
            futs = sorted((i for i in mine if i["instrument_type"] == "FUT"), key=lambda i: i["expiry"])
            if ix in MCX:  # an MCX option settles into the first future expiring on or after it
                futs = [i for i in futs if i["expiry"] >= exps[0]]
                self.driver[futs[0]["instrument_token"]] = ix
            if futs:
                self._meta(futs[0], ix)
            say(f"{ix}: expiries {', '.join(map(str, exps))}")
        if os.path.exists(path + ".gz"):  # an earlier session today: continue the same file and keep its strikes
            with gzip.open(path + ".gz", "rb") as a, open(path, "wb") as b:
                shutil.copyfileobj(a, b)
        if os.path.exists(path):
            with open(path, newline="") as f:
                old = {(r["index"], int(r["strike"])) for r in csv.DictReader(f) if r["kind"] in ("CE", "PE")}
            for ix, k in old:
                self.have[ix].add(k)
                for i in self.chain.get(ix, {}).get(k, []):
                    self._meta(i, ix)
            say(f"Continuing today's file, following {len(old)} earlier strikes")
        self.f = open(path, "a", newline="", buffering=1 << 16)
        self.w = csv.writer(self.f)
        if self.f.tell() == 0:
            self.w.writerow(HEAD)
        self.rows, self.last, self.flushed = 0, time.time(), time.time()

    def _meta(self, i, ix):
        self.meta[i["instrument_token"]] = (i["tradingsymbol"], ix, i["instrument_type"], int(i["strike"]) or "", i["expiry"])

    def active(self, t, ix=None):
        w = self.wins["NSE"] + self.wins["MCX"] if ix is None else self.wins["MCX" if ix in MCX else "NSE"]
        return any(a <= t <= b for a, b in w)

    def on_connect(self, ws, _r=None):
        self.ws = ws
        with self.lock:
            t = list(self.meta)
        ws.subscribe(t)
        ws.set_mode("full", t)
        say(f"Connected, {len(t)} instruments")

    def widen(self, ix, spot):
        """Subscribe ATM +/- N. When the index moves, strikes are added and never dropped."""
        n, step = self.cfg.getint("strikes_each_side"), STEP[ix]
        atm = round(spot / step) * step
        if set(range(atm - (n - 2) * step, atm + (n - 2) * step + 1, step)) <= self.have[ix]:
            return
        new = []
        for k in range(atm - n * step, atm + n * step + 1, step):
            if k not in self.have[ix]:
                self.have[ix].add(k)
                for i in self.chain[ix].get(k, []):
                    self._meta(i, ix)
                    new.append(i["instrument_token"])
        if new and self.ws:
            self.ws.subscribe(new)
            self.ws.set_mode("full", new)
            say(f"{ix} spot {spot:.0f}, ATM {atm}: added {len(new)} option contracts")

    def on_ticks(self, _ws, ticks, t=None):
        t = t or now()
        self.last = time.time()
        with self.lock:
            for k in ticks:
                tok = k["instrument_token"]
                m = self.meta.get(tok)
                if not m:
                    continue
                if tok in self.driver and t >= self.wins["MCX" if m[1] in MCX else "NSE"][0][0] - D.timedelta(minutes=5 if m[1] in MCX else 0):
                    self.widen(m[1], k["last_price"])
                if not self.active(t, m[1]) or self.f.closed:
                    continue
                d = k.get("depth") or {}
                lv = []
                for s in ("buy", "sell"):
                    L = d.get(s, [])
                    for i in range(5):
                        x = L[i] if i < len(L) else None
                        lv += [x["price"], x["quantity"], x["orders"]] if x and x["price"] else ["", "", ""]
                T = lambda x: x.astimezone(IST).strftime("%H:%M:%S") if x else ""
                self.w.writerow([t.strftime("%H:%M:%S.%f")[:-3], *m, T(k.get("exchange_timestamp")), T(k.get("last_trade_time")),
                                 k["last_price"], k.get("last_traded_quantity", ""), k.get("volume_traded", ""), k.get("oi", ""),
                                 k.get("total_buy_quantity", ""), k.get("total_sell_quantity", ""), *lv])
                self.rows += 1
            if not self.f.closed and time.time() - self.flushed > 3:
                self.f.flush()
                self.flushed = time.time()

    def close(self):
        with self.lock:
            self.f.close()


def login(kc, secret):
    """Opens Zerodha's own login page and catches the redirect. Your password never touches this script."""
    p = os.path.join(HERE, "token.json")
    if os.path.exists(p):
        with open(p) as f:
            s = json.load(f)
        if s.get("day") == str(now().date()):
            kc.set_access_token(s["access_token"])
            try:
                kc.profile()
                return s["access_token"]
            except Exception:
                pass
    if os.environ.get("CI"):
        raise SystemExit("The Zerodha login is no longer valid. Sign in again and start a new run.")
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "request_token" in q:
                got["t"] = q["request_token"][0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Login received. You can close this tab.")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 5010), H)
    srv.timeout = 1
    say("Opening the Zerodha login page. Please sign in there.")
    webbrowser.open(kc.login_url())
    while "t" not in got:
        srv.handle_request()
    srv.server_close()
    tok = kc.generate_session(got["t"], api_secret=secret)["access_token"]
    with open(p, "w") as f:
        json.dump({"day": str(now().date()), "access_token": tok}, f)
    kc.set_access_token(tok)
    return tok


def main():
    from kiteconnect import KiteConnect, KiteTicker
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(HERE, "config.ini"), encoding="utf-8-sig")
    key, secret = cfg["kite"]["api_key"].strip(), cfg["kite"]["api_secret"].strip()
    if not key or not secret:
        raise SystemExit("Fill in api_key and api_secret in config.ini first.")
    day = now().date()
    wins = sorted(windows(cfg["record"]["windows"], day) + windows(cfg["record"]["mcx_windows"], day), key=lambda w: w[1])
    if day.weekday() > 4 and "--force" not in sys.argv:
        raise SystemExit("Weekend: nothing to record. (Use --force on a special session.)")
    if now() > wins[-1][1]:
        say("This session's recording window is already over; nothing to record.")
        return
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # stop Windows sleeping while this runs
    kc = KiteConnect(api_key=key)
    tok = login(kc, secret)
    first = min(w[0] for w in wins)
    wait = (first - now()).total_seconds() - 600
    if wait > 0:
        say(f"Logged in. Waiting until 10 minutes before {first:%H:%M}")
        time.sleep(wait)
    say("Reading contract list...")
    ins = []
    if cfg["record"]["windows"].strip():
        ins += kc.instruments("NFO") + kc.instruments("BFO")
    if cfg["record"]["mcx_windows"].strip():
        ins += kc.instruments("MCX")
    ddir = os.path.join(HERE, cfg["record"]["data_dir"])
    os.makedirs(ddir, exist_ok=True)
    path = os.path.join(ddir, f"ticks_{day}.csv")
    rec = Recorder(ins, cfg["record"], path, day)
    kws = KiteTicker(key, tok, reconnect_max_tries=300)
    kws.on_connect, kws.on_ticks = rec.on_connect, rec.on_ticks
    kws.on_close = lambda ws, c, r: say(f"Connection closed: {c} {r}")
    kws.on_error = lambda ws, c, r: say(f"Connection error: {c} {r}")
    kws.connect(threaded=True)
    say(f"Recording index: {cfg['record']['windows'] or '-'} | MCX: {cfg['record']['mcx_windows'] or '-'}. Leave this window open.")
    beat = 0
    try:
        while now() <= wins[-1][1]:
            time.sleep(1)
            beat += 1
            if beat % 60 == 0 and rec.active(now()):
                gap = time.time() - rec.last
                say(f"{rec.rows:,} rows" + (f"  WARNING: no data for {gap:.0f}s" if gap > 10 else ""))
    except KeyboardInterrupt:
        say("Stopped by you.")
    kws.stop_retry()
    kws.close()
    rec.close()
    if rec.rows == 0:
        say("No data was recorded (market holiday?).")
        if os.path.getsize(path) < 2000:
            os.remove(path)
        sys.exit(1)
    with open(path, "rb") as a, gzip.open(path + ".gz", "wb") as b:
        shutil.copyfileobj(a, b)
    os.remove(path)
    done = os.path.join(ddir, f"seconds_{day}.csv.gz")
    if os.path.exists(done):
        os.remove(done)  # rebuild today with the new session
    say(f"Saved {rec.rows:,} rows to {path}.gz")
    import report
    report.main()


if __name__ == "__main__":
    main()
