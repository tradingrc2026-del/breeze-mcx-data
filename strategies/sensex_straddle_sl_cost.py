"""SAHI Edge · Shield · SENSEX  (Tradetron template 999481830, deployment 999883310)

Rules, as configured on Tradetron:
  * Mon, Tue, Thu, Fri at 09:20: sell 1 lot ATM CE + 1 lot ATM PE, current weekly expiry
    (ATM = SENSEX spot rounded to the nearest 100)
  * each leg: fixed 40% stop-loss on its entry premium (no trailing SL, per the user).
    Note: the Tradetron template's leg-exit conditions also contain a "Leg TSL 40%"
    clause; set tsl_pct=0.4 to test that version.
  * when one leg's SL/TSL hits, the other leg also exits if its price comes back to its
    entry price (stop moved to cost); its own SL/TSL stays active too
  * no re-entry; everything still open is closed at 15:25
"""
from __future__ import annotations

import datetime as dt

from backtester.engine import Leg

DEFAULTS = dict(
    entry_time="09:20:00",
    exit_time="15:25:00",
    weekdays=[0, 1, 3, 4],      # Python weekday(): Mon=0 ... Fri=4 -> Mon, Tue, Thu, Fri
    lots=1,
    lot_size=20,                # SENSEX lot size (Dec 2026)
    sl_pct=0.40,
    tsl_pct=None,               # no trailing SL (set 0.4 to add one)
    tsl_mode="entry",           # if used: trail by tsl_pct of entry premium below the lowest price seen
    strike_step=100,
    slippage=0.5,               # rupees per unit on every fill
    sl_to_cost=True,
)


def run_day(store, day: dt.date, p: dict, resolution: str = "1s"):
    """Returns (legs, note). legs is a list of closed Leg objects (empty if no trade)."""
    if day.weekday() not in p["weekdays"]:
        return [], "not a trading weekday for this strategy"
    t_in = dt.datetime.combine(day, dt.time.fromisoformat(p["entry_time"]))
    t_out = dt.datetime.combine(day, dt.time.fromisoformat(p["exit_time"]))

    spot = store.index_bars("SENSEX", day, resolution)
    strikes = store.strikes("SENSEX", day)
    if not strikes:
        return [], "no option data"
    if spot is not None:
        i0 = spot.index_at(t_in)
        s = spot.close[i0]
        atm = int(round(s / p["strike_step"]) * p["strike_step"])
        how = f"spot {s:.0f}"
    else:   # no index file: ATM = strike where CE and PE premiums are closest
        best = None
        for k in strikes:
            ce = store.option_bars("SENSEX", day, k, "CE", resolution)
            pe = store.option_bars("SENSEX", day, k, "PE", resolution)
            if ce is None or pe is None:
                continue
            i0 = ce.index_at(t_in)
            d = abs(ce.close[i0] - pe.close[i0])
            if best is None or d < best[0]:
                best = (d, k)
        if best is None:
            return [], "no ATM found"
        atm, how = best[1], "CE/PE parity (no index file)"
    if atm not in strikes:
        return [], f"ATM {atm} not in downloaded strikes"

    legs = []
    for right in ("CE", "PE"):
        bars = store.option_bars("SENSEX", day, atm, right, resolution)
        if bars is None:
            return [], f"no data for {atm}{right}"
        leg = Leg(f"{atm}{right}", bars, atm, right, "S", p["lots"], p["lot_size"],
                  sl_pct=p["sl_pct"], tsl_pct=p["tsl_pct"], tsl_mode=p["tsl_mode"],
                  tsl_lock=p.get("tsl_lock", 0.01), tsl_step=p.get("tsl_step", 0.01),
                  slippage=p["slippage"])
        if not leg.enter(bars.index_at(t_in)):
            return [], f"no price for {atm}{right} at entry"
        legs.append(leg)

    ce, pe = legs
    end_i = ce.bars.index_at(t_out)
    first_sl = None                     # which leg's own SL/TSL hit first
    for i in range(ce.entry_i + 1, end_i + 1):
        if i == end_i:                  # 15:25: close whatever is open
            for leg in legs:
                if leg.is_open:
                    leg.close(i, leg.bars.close[i], "EXIT 15:25")
            break
        for leg, other in ((ce, pe), (pe, ce)):
            if not leg.is_open:
                continue
            cost = leg.entry_px if (p["sl_to_cost"] and first_sl is other) else None
            if leg.check_stop(i, cost, "COST") and first_sl is None and leg.reason in ("SL", "TSL"):
                first_sl = leg
        if not ce.is_open and not pe.is_open:
            break
    return legs, f"ATM {atm} ({how}), expiry {store.expiry('SENSEX', day)}"
