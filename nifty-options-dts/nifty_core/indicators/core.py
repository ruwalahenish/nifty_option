"""Average true range on daily candles, 15-minute bars built from 5-minute ones, EMA, running VWAP and its crossings.

ATR is Wilder's: the first value is the plain average of the first n true ranges, then
ATR = (previous ATR x (n - 1) + true range) / n. A true range needs the previous close, so n + 1 candles are needed.
The VWAP is not computed here: the exchange publishes the NIFTY future's own day VWAP, which is recorded.
"""
from decimal import Decimal

from ..data.models import Candle

ATR_PERIODS = (5, 10, 14)
OPENING_RANGE_CANDLES = 6          # 30 minutes of 5-minute candles: the ONE opening-range length (direction, selector, ORB setup)
EMA_PERIOD = 20
EMA_SLOPE_CANDLES = 3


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


def ema(values, period=EMA_PERIOD):
    """Exponential moving average of `values` (oldest first), the same length: None until `period` values exist. It is seeded
    with the plain average of the first `period` values, then ema = value x k + previous x (1 - k) with k = 2 / (period + 1).
    Only the values given are used, so with one day's candles the first figure is the 20th candle of the day."""
    out = [None] * len(values)
    if len(values) < period:
        return out
    k = Decimal(2) / (period + 1)
    current = sum(values[:period], Decimal(0)) / period
    out[period - 1] = current
    for i in range(period, len(values)):
        current = values[i] * k + current * (1 - k)
        out[i] = current
    return out


def running_vwap(bars):
    """The volume-weighted average of the typical price (high + low + close) / 3 from the first bar of the session up to
    each bar, so it starts afresh every day. None where no volume has been seen yet or a bar has no volume."""
    out, money, volume = [], Decimal(0), 0
    for b in bars:
        if b.volume is None:
            out.append(None)
            continue
        money += (b.high + b.low + b.close) / 3 * b.volume
        volume += b.volume
        out.append(money / volume if volume else None)
    return out


def vwap_crossings(bars, window):
    """How many times the close changed side of the running VWAP over the last `window` bars (a close on it is skipped)."""
    sides = []
    for b, v in list(zip(bars, running_vwap(bars)))[-int(window):]:
        if v is not None and b.close != v:
            sides.append(1 if b.close > v else -1)
    return sum(1 for a, b in zip(sides, sides[1:]) if a != b)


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
