"""Trade list, daily P&L and a markdown summary."""
from __future__ import annotations

import pandas as pd

from .costs import order_charges


def trade_rows(day, legs, exchange="BSE", broker="IIFL"):
    rows = []
    for L in legs:
        if L.entry_i is None or L.exit_i is None:
            continue
        side_in, side_out = ("S", "B") if L.side == "S" else ("B", "S")
        ch = (order_charges(L.entry_px, L.qty, L.lots, side_in, exchange, broker)
              + order_charges(L.exit_px, L.qty, L.lots, side_out, exchange, broker))
        g = L.gross_pnl()
        rows.append(dict(
            date=day, leg=L.name, side=L.side, lots=L.lots, qty=L.qty,
            entry_time=L.bars.times[L.entry_i].time(), entry=round(L.entry_px, 2),
            exit_time=L.bars.times[L.exit_i].time(), exit=round(L.exit_px, 2),
            reason=L.reason, gross=round(g, 2), charges=round(ch, 2), net=round(g - ch, 2)))
    return rows


def summarize(trades: pd.DataFrame, days: pd.DataFrame, title: str, params: dict, capital: float) -> str:
    if trades.empty:
        return f"# {title}\n\nNo trades.\n"
    daily = trades.groupby("date")["net"].sum()
    eq = daily.cumsum()
    dd = min(0.0, (eq - eq.cummax().clip(lower=0)).min())
    wins = (daily > 0).sum()
    lines = [
        f"# {title}", "",
        f"Period: {daily.index.min()} to {daily.index.max()}  |  trading days with a trade: {len(daily)}",
        "",
        "| Metric | Value |", "|---|---|",
        f"| Net P&L (after charges) | ₹{daily.sum():,.0f} |",
        f"| Gross P&L | ₹{trades['gross'].sum():,.0f} |",
        f"| Charges | ₹{trades['charges'].sum():,.0f} |",
        f"| Return on ₹{capital:,.0f} | {100 * daily.sum() / capital:.2f}% |",
        f"| Winning days | {wins} of {len(daily)} ({100 * wins / len(daily):.0f}%) |",
        f"| Average day | ₹{daily.mean():,.0f} |",
        f"| Best day | ₹{daily.max():,.0f} ({daily.idxmax()}) |",
        f"| Worst day | ₹{daily.min():,.0f} ({daily.idxmin()}) |",
        f"| Max drawdown | ₹{dd:,.0f} |",
        "", "**How legs exited**", "",
        "| Exit | Legs |", "|---|---|",
    ]
    for k, v in trades["reason"].value_counts().items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "**Day by day**", "", "| Date | Net ₹ | Legs | Note |", "|---|---|---|---|"]
    for _, r in days.iterrows():
        lines.append(f"| {r['date']} | {r['net']:,.0f} | {r['legs']} | {r['note']} |")
    lines += ["", "Parameters: " + ", ".join(f"{k}={v}" for k, v in params.items())]
    return "\n".join(lines) + "\n"
