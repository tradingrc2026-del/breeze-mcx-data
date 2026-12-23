"""Option legs with stop-loss, trailing stop-loss and 'exit at cost' rules, bar by bar.

Fill rules (the same at 1-second or 1-minute resolution):
  * entry at the close of the entry bar, less slippage for a sale (plus for a buy)
  * a stop on a SHORT leg triggers when the bar's high reaches the stop level and fills
    at the stop level, or at the bar's open if the price gapped through it, plus slippage
  * the trailing level is updated only AFTER the stop check, from the bar's low, so a
    bar never uses its own low to tighten a stop that its own high then hits
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .data import Bars


@dataclass
class Leg:
    name: str
    bars: Bars
    strike: int
    right: str            # CE / PE
    side: str             # S (short) or B (long)
    lots: int
    lot_size: int
    sl_pct: float | None = None      # 0.40 = stop at entry + 40%
    tsl_pct: float | None = None     # trailing distance, 0.40 = 40%
    tsl_mode: str = "entry"          # "entry": trail by 40% of ENTRY price; "price": 40% of best price;
                                     # "tradetron": Leg TSL tsl-pct (activate at tsl_pct profit,
                                     # lock tsl_lock profit, then +tsl_step TSL per +tsl_step profit)
    tsl_lock: float = 0.01
    tsl_step: float = 0.01
    slippage: float = 0.0            # rupees per unit, against us on every fill
    entry_i: int | None = None
    entry_px: float = math.nan
    exit_i: int | None = None
    exit_px: float = math.nan
    reason: str = ""
    best: float = math.nan           # lowest price since entry (short) / highest (long)
    events: list = field(default_factory=list)

    @property
    def qty(self):
        return self.lots * self.lot_size

    @property
    def is_open(self):
        return self.entry_i is not None and self.exit_i is None

    def enter(self, i: int) -> bool:
        px = self.bars.close[i]
        if not np.isfinite(px):
            return False
        self.entry_i = i
        self.entry_px = px - self.slippage if self.side == "S" else px + self.slippage
        self.best = px
        return True

    def stop_level(self) -> float:
        """Current stop for a short leg (price at which we buy back)."""
        lv = math.inf
        if self.sl_pct is not None:
            lv = min(lv, self.entry_px * (1 + self.sl_pct))
        if self.tsl_pct is not None and np.isfinite(self.best):
            if self.tsl_mode == "tradetron":
                profit = (self.entry_px - self.best) / self.entry_px      # short leg profit, fraction
                if profit >= self.tsl_pct:
                    steps = math.floor((profit - self.tsl_pct) / self.tsl_step + 1e-9)
                    lv = min(lv, self.entry_px * (1 - self.tsl_lock - steps * self.tsl_step))
            elif self.tsl_mode == "entry":
                lv = min(lv, self.best + self.tsl_pct * self.entry_px)
            else:
                lv = min(lv, self.best * (1 + self.tsl_pct))
        return lv

    def check_stop(self, i: int, extra_level: float | None = None, extra_reason: str = "") -> bool:
        """Check bar i against the stop (and an optional extra level such as 'cost').
        Returns True if the leg was closed on this bar."""
        if not self.is_open or i <= self.entry_i:
            return False
        h, o = self.bars.high[i], self.bars.open[i]
        if not np.isfinite(h):
            return False
        if self.side != "S":
            raise NotImplementedError("long-leg stops not needed yet")
        lv = self.stop_level()
        fixed = self.entry_px * (1 + self.sl_pct) if self.sl_pct is not None else math.inf
        why = "SL" if lv >= fixed - 1e-9 else "TSL"
        if extra_level is not None and extra_level < lv:
            lv, why = extra_level, extra_reason
        if h >= lv:
            self.close(i, max(lv, o), why)
            return True
        # no exit: update the trailing reference with this bar's low
        lo = self.bars.low[i]
        if np.isfinite(lo):
            self.best = min(self.best, lo)
        return False

    def close(self, i: int, px: float, reason: str):
        self.exit_i = i
        self.exit_px = px + self.slippage if self.side == "S" else px - self.slippage
        self.reason = reason

    def gross_pnl(self) -> float:
        if self.entry_i is None or self.exit_i is None:
            return 0.0
        sign = 1 if self.side == "S" else -1
        return sign * (self.entry_px - self.exit_px) * self.qty
