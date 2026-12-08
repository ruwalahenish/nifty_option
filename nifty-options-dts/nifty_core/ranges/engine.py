"""Expected range: three estimates shown side by side, never averaged.

    VIX       one day = spot x VIX/100 x sqrt(1/252). India VIX is an annualised expected volatility.
    Straddle  the at-the-money call plus put (mid prices) is the market's price for the move to EXPIRY. The one-day figure
              divides it by sqrt(sessions left, today included): an assumption (moves growing with the square root of
              time), and labelled as one.
    ATR       the 14-day average true range of past sessions (a full high-to-low figure).

    base          = the VIX one-day move                       (points either side of spot)
    conservative  = the smaller of base and ATR14 / 2
    wide          = the larger of 2 x base and ATR14

An estimate that lacks its input is None and the reason is listed in `problems`. These are sizes of ordinary movement,
not forecasts of direction and not probabilities. Only data received by the decision time is used.
"""
import datetime
from decimal import Decimal

from ..context import market as context_mod
from ..data.models import CE, PE, OptionContract
from ..errors import CalendarNotCovered
from ..indicators import core as indicators

SESSIONS_PER_YEAR = 252
NOTE = "Sizes of ordinary movement either side of spot. Not a forecast of direction and not a probability."


def _points(x):
    return None if x is None else str(x.quantize(Decimal("0.01")))


def vix_move(spot, vix):
    """One-day expected move in index points."""
    return spot * vix / 100 / Decimal(SESSIONS_PER_YEAR).sqrt()


def sessions_left(calendar, day, expiry):
    """Trading sessions from `day` to `expiry`, both included, or None when the calendar cannot say."""
    n, d = 0, day
    try:
        while d <= expiry:
            n += 1 if calendar.is_trading_day(d) else 0
            d += datetime.timedelta(days=1)
    except CalendarNotCovered:
        return None
    return n or None


def atm_straddle(chain, expiry):
    """(strike, call mid + put mid) at the strike nearest spot, or None when either side is not two-sided."""
    strikes = sorted({q.contract.strike for q in chain.for_expiry(expiry)})
    if not strikes:
        return None
    atm = min(strikes, key=lambda k: abs(k - chain.spot))
    total = Decimal(0)
    for kind in (CE, PE):
        q = chain.get(OptionContract(chain.underlying, expiry, atm, kind))
        if q is None or not q.bid or not q.ask or q.ask < q.bid:
            return None
        total += (q.bid + q.ask) / 2
    return atm, total


def build(context, chain, as_of, calendar, min_days_to_expiry=0):
    """The expected range at `as_of` as a JSON-safe dict. `chain` must be the one known then (or None)."""
    day = as_of.date()
    problems = []
    out = {"as_of": as_of.isoformat(), "spot": None, "vix": None, "straddle": None, "atr": None, "previous_day": None,
           "future": None, "conservative_points": None, "base_points": None, "wide_points": None, "problems": problems,
           "note": NOTE}
    if chain is None:
        problems.append("no option chain at this time")
        return out
    spot = chain.spot
    out["spot"] = str(spot)

    base = None
    vix = context_mod.current(context.vix, as_of)
    if vix is None:
        problems.append("no current India VIX value")
    else:
        base = vix_move(spot, vix.value)
        out["vix"] = {"value": str(vix.value), "one_day_points": _points(base),
                      "as_of": (vix.exchange_time or vix.time).isoformat()}

    expiries = [e for e in chain.expiries() if (e - day).days >= min_days_to_expiry]
    found = atm_straddle(chain, expiries[0]) if expiries else None
    left = sessions_left(calendar, day, expiries[0]) if expiries else None
    if found is None or left is None:
        problems.append("no two-sided at-the-money call and put for an eligible expiry")
    else:
        strike, price = found
        out["straddle"] = {"expiry": expiries[0].isoformat(), "strike": str(strike), "points_to_expiry": _points(price),
                           "sessions_left": left, "one_day_points": _points(price / Decimal(left).sqrt())}

    atr14 = None
    daily = context.daily
    if daily:
        last = daily[-1]
        out["previous_day"] = {"date": last.date.isoformat(), "open": str(last.open), "high": str(last.high),
                               "low": str(last.low), "close": str(last.close)}
        try:
            expected = calendar.previous_trading_day(day)
        except CalendarNotCovered:
            expected = None
        if expected is None or last.date != expected:
            problems.append("the daily candles end on %s, not on the previous session, so ATR is not used" % last.date)
        else:
            values = {n: indicators.atr(daily, n) for n in indicators.ATR_PERIODS}
            atr14 = values[14]
            out["atr"] = dict({"atr%d" % n: _points(v) for n, v in values.items()}, last_candle=last.date.isoformat())
            if atr14 is None:
                problems.append("fewer than 15 daily candles: no 14-day ATR")
    else:
        problems.append("no past daily candles")

    future = context_mod.current(context.future, as_of)
    if future is not None:
        out["future"] = {"last": str(future.value), "premium_points": _points(future.value - spot),
                         "vwap": None if future.vwap is None else str(future.vwap),
                         "above_vwap": None if future.vwap is None else future.value > future.vwap}

    if base is not None:
        out["base_points"] = _points(base)
        if atr14 is not None:
            out["conservative_points"] = _points(min(base, atr14 / 2))
            out["wide_points"] = _points(max(2 * base, atr14))
    return out


def base_points(expected):
    """The base half-width as a Decimal, or None."""
    return None if not expected or expected.get("base_points") is None else Decimal(expected["base_points"])
