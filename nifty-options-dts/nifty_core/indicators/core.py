"""Average true range on daily candles, and 15-minute bars built from 5-minute ones.

ATR is Wilder's: the first value is the plain average of the first n true ranges, then
ATR = (previous ATR x (n - 1) + true range) / n. A true range needs the previous close, so n + 1 candles are needed.
The VWAP is not computed here: the exchange publishes the NIFTY future's own day VWAP, which is recorded.
"""
from decimal import Decimal

from ..data.models import Candle

ATR_PERIODS = (5, 10, 14)


def true_ranges(candles):
    """One true range for every candle after the first (anything with .high, .low and .close, oldest first)."""
    return [max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close)) for p, c in zip(candles, candles[1:])]


def atr(candles, n):
    """Wilder's ATR over `candles`, or None when there are fewer than n + 1."""
    ranges = true_ranges(candles)
    if len(ranges) < n:
        return None
    value = sum(ranges[:n], Decimal(0)) / n
    for tr in ranges[n:]:
        value = (value * (n - 1) + tr) / n
    return value


def fifteen_minute_bars(candles, session_open):
    """Complete 15-minute bars from 5-minute candles of one day, aligned to the session open. A bar with a missing
    5-minute candle is left out, and so is the one still forming."""
    groups = {}
    for c in candles:
        minutes = (c.start.hour - session_open.hour) * 60 + c.start.minute - session_open.minute
        if minutes >= 0:
            groups.setdefault(minutes // 15, {})[minutes % 15] = c
    out = []
    for _, parts in sorted(groups.items()):
        if sorted(parts) != [0, 5, 10]:
            continue
        three = [parts[0], parts[5], parts[10]]
        volumes = [c.volume for c in three]
        out.append(Candle(three[0].start, 15, three[0].open, max(c.high for c in three), min(c.low for c in three),
                          three[-1].close, None if None in volumes else sum(volumes)))
    return tuple(out)
