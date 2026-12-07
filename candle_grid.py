"""Multi-day price candles on the same bar grid as a TradingView chart.

A TradingView 2D (3D, 4D, 5D) chart counts exchange sessions from the first session of each calendar
year: sessions 1..n make the first candle, n+1..2n the second, and so on. The count restarts every
January, so the last candle of a year can hold fewer than n sessions. Sessions are counted on the
exchange calendar, not on a ticker's own trading days, so every ticker shares the same candle
boundaries, including one that listed part-way through a year or missed a day.

Checked against TradingView's time("2D") ... time("5D") on AMEX:SPY daily bars, December 2022 to
December 2026 (1,000 sessions, four year ends, the 2025-01-09 market closure).

Only standard-library code: the sandboxed strategy runner imports this module.
"""
from __future__ import annotations

import bisect
import math
from typing import Dict, Iterable, List, Optional, Sequence


def session_blocks(sessions: Sequence[str], n: int) -> List[List[str]]:
    """Exchange sessions (ISO days, ascending) -> the sessions of each n-day candle, oldest first.

    The list must start at the first session of a calendar year, otherwise that year's candles would be
    counted from the wrong day (paper_trading.market.chart_sessions returns such a list)."""
    if n < 1:
        raise ValueError("A candle needs at least one session.")
    blocks: List[List[str]] = []
    year, count = None, 0
    for day in sessions:
        if day[:4] != year:
            year, count = day[:4], 0
        if count % n == 0:
            blocks.append([])
        blocks[-1].append(day)
        count += 1
    return blocks


def candles(history: Dict[str, Dict[str, dict]], n: int, sessions: Sequence[str], asof: str,
            symbols: Optional[Iterable[str]] = None, max_candles: Optional[int] = None) -> dict:
    """Daily history {day: {ticker: bar}} -> completed n-day candles on the TradingView grid.

    Returns {"history": {last session of the candle: {ticker: candle}},
             "starts": {last session of the candle: its first session},
             "forming": [sessions of the candle still forming on the as-of day] or []}.

    A candle is complete when its last session is on or before `asof`; the candle still forming on the
    as-of day is left out, as it has not closed. A candle is keyed by its last session, the day its
    close became known, so nothing downstream can act on it earlier. TradingView stamps the same candle
    with its first session; "starts" gives that date.

    A ticker with no bar on some session of a candle (not yet listed, halted) gets the candle built from
    the bars it has, as on the chart. A bar on a day the calendar does not list joins the candle of the
    next session, so a candle never holds a bar from after its own last day. open = first open, high = highest, low = lowest, close = last close,
    volume = total."""
    if n < 1:
        raise ValueError("A candle needs at least one session.")
    blocks = session_blocks(sessions, n)
    ends = [block[-1] for block in blocks]
    firsts = [block[0] for block in blocks]
    block_of = [i for i, block in enumerate(blocks) for _ in block]  # session number -> candle number
    wanted = None if symbols is None else set(symbols)
    per: Dict[str, List[List[dict]]] = {}  # ticker -> [candle index, bars in day order]
    for day in sorted(history):
        at = bisect.bisect_left(sessions, day)
        if day > asof or at == len(sessions):
            continue
        index = block_of[at]
        if ends[index] > asof:
            continue  # still forming
        for sym, bar in history[day].items():
            if wanted is not None and sym not in wanted:
                continue
            rows = per.setdefault(sym, [])
            if not rows or rows[-1][0] != index:
                rows.append([index, []])
            rows[-1][1].append(bar)
    out: Dict[str, Dict[str, dict]] = {}
    for sym, rows in per.items():
        for index, bars in rows[-max_candles:] if max_candles else rows:
            highs = [float(b.get("h", max(b.get("o", b["c"]), b["c"]))) for b in bars]
            lows = [float(b.get("l", min(b.get("o", b["c"]), b["c"]))) for b in bars]
            out.setdefault(ends[index], {})[sym] = {
                "o": float(bars[0].get("o", bars[0]["c"])), "h": max(highs), "l": min(lows),
                "c": float(bars[-1]["c"]), "v": math.fsum(float(b.get("v") or 0.0) for b in bars)}
    forming: List[str] = []
    at = bisect.bisect_right(firsts, asof) - 1
    if at >= 0 and ends[at] > asof:
        forming = list(blocks[at])
    return {"history": out, "starts": {ends[i]: firsts[i] for i in range(len(blocks)) if ends[i] in out},
            "forming": forming}
