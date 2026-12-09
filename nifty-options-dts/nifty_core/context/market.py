"""The optional "context" section of a scenario: India VIX and NIFTY future observations, and past daily candles.

    {"vix":    [{"time": ..., "value": "14.50", "exchange_time": ...}, ...],
     "future": [{"time": ..., "value": "26288.0", "vwap": "26165.75", "exchange_time": ...}, ...],
     "daily":  [{"date": "2026-12-07", "open": ..., "high": ..., "low": ..., "close": ...}, ...],
     "future_bars": [{"start": ..., "open": ..., "high": ..., "low": ..., "close": ..., "volume": 1200}, ...],
     "premarket": {"collected_at": ..., "gift_nifty": {...}, "global": {...}, "flows": {...}, "news": [...]}}

Observations may carry "prev_close". "future_bars" are the future's 5-minute candles of the day (the index has no volume).
"premarket" is kept as it was collected; it may be used only from its collected_at on.

`time` is when the value was RECEIVED: nothing received after a decision time may be used by it. `exchange_time` says how
old the value itself is. A scenario without the section has an empty context; nothing is ever filled in. Reading only.
"""
import datetime
from collections import namedtuple

from .. import news as news_mod
from ..data.models import Candle, aware, money
from ..errors import DataValidationError

MAX_AGE_SECONDS = 300            # an observation older than this is not "current" (VIX and the future tick every few s)

Observation = namedtuple("Observation", "time value vwap exchange_time prev_close", defaults=(None,))
Daily = namedtuple("Daily", "date open high low close")
MarketContext = namedtuple("MarketContext", "vix future daily future_bars premarket news", defaults=((), None, ()))
EMPTY = MarketContext((), (), ())


def _moment(text, what):
    try:
        return aware(datetime.datetime.fromisoformat(text), what)
    except (TypeError, ValueError):
        raise DataValidationError("BAD_TIMESTAMP", "%s is not an ISO timestamp: %r" % (what, text))


def _series(rows, name):
    out = []
    for i, row in enumerate(rows or ()):
        what = "context.%s[%d]" % (name, i)
        exchange = row.get("exchange_time")
        out.append(Observation(_moment(row.get("time"), what + ".time"),
                               money(row.get("value"), what + ".value", allow_zero=False),
                               money(row.get("vwap"), what + ".vwap", allow_none=True, allow_zero=False),
                               None if exchange is None else _moment(exchange, what + ".exchange_time"),
                               money(row.get("prev_close"), what + ".prev_close", allow_none=True, allow_zero=False)))
    return tuple(sorted(out, key=lambda o: o.time))


def parse(section, day):
    """A MarketContext from the scenario's "context" dict (or None). Daily candles must all be before `day`."""
    if not section:
        return EMPTY
    daily = []
    for i, row in enumerate(section.get("daily") or ()):
        what = "context.daily[%d]" % i
        try:
            date = datetime.date.fromisoformat(row.get("date"))
        except (TypeError, ValueError):
            raise DataValidationError("BAD_TIMESTAMP", "%s.date is not a date" % what)
        if date >= day:
            raise DataValidationError("LOOKAHEAD", "%s is not before %s: a day's own candle is not history" % (what, day))
        o, h, l, c = (money(row.get(k), "%s.%s" % (what, k), allow_zero=False) for k in ("open", "high", "low", "close"))
        if not (l <= o <= h and l <= c <= h):
            raise DataValidationError("CANDLE_INCONSISTENT", "%s: need low <= open,close <= high" % what)
        if daily and date <= daily[-1].date:
            raise DataValidationError("CANDLE_ORDER", "context.daily must be in increasing date order")
        daily.append(Daily(date, o, h, l, c))
    return MarketContext(_series(section.get("vix"), "vix"), _series(section.get("future"), "future"), tuple(daily),
                         _bars(section.get("future_bars"), day), _premarket(section.get("premarket")), _news(section.get("news")))


def _bars(rows, day):
    out = []
    for i, row in enumerate(rows or ()):
        what = "context.future_bars[%d]" % i
        start = _moment(row.get("start"), what + ".start")
        if start.date() != day:
            raise DataValidationError("WRONG_DAY", "%s is not on %s" % (what, day))
        if out and start <= out[-1].start:
            raise DataValidationError("CANDLE_ORDER", "context.future_bars must be in increasing time order")
        out.append(Candle(start, 5, row.get("open"), row.get("high"), row.get("low"), row.get("close"), row.get("volume")))
    return tuple(out)


def _news(rows):
    try:
        return news_mod.parse(rows)
    except ValueError as e:
        raise DataValidationError("BAD_SCHEMA", str(e))


def _premarket(doc):
    if not doc:
        return None
    if not isinstance(doc, dict):
        raise DataValidationError("BAD_SCHEMA", "context.premarket must be an object")
    _moment(doc.get("collected_at"), "context.premarket.collected_at")
    return doc


def premarket_at(context, as_of):
    """The pre-market snapshot if it had been collected by `as_of`, else None."""
    doc = context.premarket
    if doc is None or _moment(doc["collected_at"], "context.premarket.collected_at") > as_of:
        return None
    return doc


def current(series, as_of, max_age=MAX_AGE_SECONDS):
    """The newest observation received by `as_of`, if it is still current then; otherwise None."""
    known = [o for o in series if o.time <= as_of]
    if not known:
        return None
    latest = known[-1]
    if (as_of - (latest.exchange_time or latest.time)).total_seconds() > max_age:
        return None
    return latest
