"""Trading charges per order, from the user's Dec 2026 contract notes (IIFL and Shoonya).

All rates are on premium turnover (price x quantity) for index options.
GST 18% applies to brokerage + exchange + clearing + SEBI fee (not STT or stamp duty).
Older dates had different STT/exchange rates; these are today's rates applied throughout.
"""
from __future__ import annotations

EXCHANGE = {           # exchange transaction charge, both sides
    "BSE": 0.000325,   # Sensex options 0.0325%
    "NSE": 0.0003553,  # Nifty / Bank Nifty options 0.03553% (incl. IPF)
}
STT_SELL = 0.0015      # 0.15% on sell premium
STAMP_BUY = 0.00003    # 0.003% on buy premium
SEBI = 0.000001        # 0.0001%
GST = 0.18


def order_charges(price: float, qty: int, lots: int, side: str, exchange: str = "BSE",
                  broker: str = "IIFL") -> float:
    """Total charges in rupees for one executed order (side 'B' or 'S')."""
    turnover = price * qty
    if broker.upper() == "IIFL":
        brokerage = 1.0 * lots                 # Rs 1 per lot per side
        clearing = 0.000015 * turnover         # 0.0015%
    elif broker.upper() == "SHOONYA":
        brokerage, clearing = 5.0, 0.0         # flat Rs 5 per executed order
    else:                                      # no charges (gross)
        return 0.0
    exch = EXCHANGE[exchange] * turnover
    sebi = SEBI * turnover
    gst = GST * (brokerage + clearing + exch + sebi)
    stt = STT_SELL * turnover if side == "S" else 0.0
    stamp = STAMP_BUY * turnover if side == "B" else 0.0
    return brokerage + clearing + exch + sebi + gst + stt + stamp
