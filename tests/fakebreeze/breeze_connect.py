import hashlib
from datetime import datetime, date, timedelta

HOL = {date(2026, 11, 10)}
FUT_EXP = {date(2026, 10, 20), date(2026, 11, 19), date(2026, 12, 18)}
OPT_EXP = {date(2026, 10, 15), date(2026, 11, 17), date(2026, 12, 16)}
CAP = 1000


def trades(key, p):
    return hashlib.md5(str(key).encode()).digest()[0] / 255.0 < p


class Fake:
    def __init__(s, api_key=None):
        s.n = 0
        s.cutoff = date(2026, 11, 12)
        s.bad = False

    def rows(s, interval, f, t, kind, exp, strike):
        out = []
        if kind == "futures":
            if exp not in FUT_EXP: return out
            p, px = 0.95, 6012
        else:
            if exp not in OPT_EXP or strike % 50 or abs(strike - 6000) > 500: return out
            p, px = 0.30, 100
        step = 1 if interval == "1second" else 60
        cur = f.replace(second=0) if step == 60 else f
        while cur <= t:
            if cur.date() not in HOL and cur.date() <= s.cutoff and cur.weekday() < 5 and (9, 0) <= (cur.hour, cur.minute) < (23, 30):
                if step == 60 or trades((kind, exp, strike, cur), p):
                    out.append({"datetime": cur.strftime("%Y-%m-%d %H:%M:%S"), "open": px, "high": px, "low": px, "close": px, "volume": 1})
            cur += timedelta(seconds=step)
        return out

    def get_historical_data_v2(s, interval, from_date, to_date, stock_code, exchange_code, product_type, expiry_date, right, strike_price):
        s.n += 1
        if s.bad:
            return {"Status": 500, "Error": "Session token expired", "Success": None}
        f = datetime.strptime(from_date[:19], "%Y-%m-%dT%H:%M:%S")
        t = datetime.strptime(to_date[:19], "%Y-%m-%dT%H:%M:%S")
        if stock_code != "CRUDE" or exchange_code != "MCX":
            return {"Status": 200, "Error": None, "Success": []}
        exp = date.fromisoformat(expiry_date[:10])
        r = s.rows(interval, f, t, product_type, exp, int(strike_price))
        return {"Status": 200, "Error": None, "Success": r[:CAP]}


class BreezeConnect(Fake):
    def generate_session(self, api_secret, session_token):
        self.bad = (session_token == "bad")
