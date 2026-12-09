"""Market direction in five levels, from the evidence known at one moment.

    STRONG_BULLISH / BULLISH / NEUTRAL / BEARISH / STRONG_BEARISH, or UNAVAILABLE when too little can be judged

Each factor votes +1 (bullish), -1 (bearish) or 0, or is left out when its data is missing. score = sum(vote x weight) /
sum(weight of judged factors). It counts agreeing evidence; it is NOT a probability and NOT a forecast.

Stages
    PRE_MARKET   before the first candle: only GIFT NIFTY, global markets and yesterday. Provisional, confidence LOW.
    OPENING      until the first 15 minutes are complete. Provisional, confidence LOW.
    LIVE         the market's own behaviour carries most of the weight.
"Strong" additionally needs at least two of today's price factors to agree, so an overnight gap alone can never make it.
The day's trend reuses the two existing classifiers (regime and selector analysis); this module adds no third one.
India VIX, IV changes and scheduled events say how risky a day is, not which way it goes: they are listed as cautions.
"""
import datetime
from decimal import Decimal

from .. import news as news_mod
from ..chain import analysis as chain_analysis
from ..context import market as context_mod
from ..errors import DataNotAvailable
from ..indicators import core as indicators
from ..market import events as events_mod
from ..market.ist import ist_datetime, to_ist
from ..regime import engine as regime_engine
from ..selector import analysis as selector_analysis
from .params import FACTORS

STRONG_BULLISH, BULLISH, NEUTRAL = "STRONG_BULLISH", "BULLISH", "NEUTRAL"
BEARISH, STRONG_BEARISH, UNAVAILABLE = "BEARISH", "STRONG_BEARISH", "UNAVAILABLE"
PRE_MARKET, OPENING, LIVE = "PRE_MARKET", "OPENING", "LIVE"
OPENING_CANDLES = 3
OPENING_RANGE_CANDLES = indicators.OPENING_RANGE_CANDLES
PRICE_FACTORS = ("vwap", "ema", "opening_range", "structure", "day_trend")
TODAY_ONLY = ("ema", "opening_range", "structure", "day_trend", "volume")
PRE_MARKET_FACTORS = ("gap", "global", "previous_day")
GLOBAL_NAMES = ("sp500", "us_tech_100", "dow_jones", "nikkei_225", "hang_seng")
GLOBAL_MAX_AGE_DAYS = 4          # a weekend plus a holiday
GIFT_MAX_AGE_HOURS = 12
TITLES = {"gap": "Gap / GIFT NIFTY", "global": "Global markets", "previous_day": "Previous day",
          "day_levels": "Previous day's high and low", "vwap": "Future against its VWAP",
          "ema": "EMA 20 (5-minute)", "opening_range": "Opening %d-minute range" % (OPENING_RANGE_CANDLES * 5),
          "structure": "Highs and lows (15-minute)",
          "day_trend": "Today's trend", "volume": "Future volume", "futures_premium": "Future premium change",
          "oi_walls": "Largest open-interest strikes", "oi_change": "Open-interest additions", "pcr": "Put-call ratio"}
NOTE = ("A weighted count of the evidence listed here. It is not a forecast and the score is not a probability. The "
        "thresholds and weights are not validated on market data.")


def _p(x):
    return "{:,.2f}".format(Decimal(x))


def _change_pct(last, previous):
    return (Decimal(last) / Decimal(previous) - 1) * 100


def _sign(x, band):
    return 1 if x >= band else -1 if x <= -band else 0


def _recent(quote, collected, hours):
    when = (quote or {}).get("last_trade_time")
    if not when or not quote.get("last") or not quote.get("prev_close"):
        return False
    age = collected - datetime.datetime.fromisoformat(when)
    return age <= datetime.timedelta(hours=hours)


# Each factor returns (vote, detail), or (None, why it cannot be judged).
def _gap(d, p):
    if d["candles"]:
        if d["previous"] is None:
            return None, "no previous close in the data"
        gap = _change_pct(d["candles"][0].open, d["previous"].close)
        return _sign(gap, p.gap_pct), "today opened %+.2f%% from the previous close %s" % (gap, _p(d["previous"].close))
    doc = d["premarket"]
    gift = (doc or {}).get("gift_nifty")
    if doc is None or not _recent(gift, datetime.datetime.fromisoformat(doc["collected_at"]), GIFT_MAX_AGE_HOURS):
        return None, "no current GIFT NIFTY quote"
    move = _change_pct(gift["last"], gift["prev_close"])
    return _sign(move, p.gap_pct), "GIFT NIFTY %s, %+.2f%% from its previous close (an indication, not the open)" % (
        _p(gift["last"]), move)


def _global(d, p):
    doc = d["premarket"]
    if doc is None:
        return None, "no pre-market snapshot"
    collected = datetime.datetime.fromisoformat(doc["collected_at"])
    moves = [(name, _change_pct(q["last"], q["prev_close"])) for name, q in sorted((doc.get("global") or {}).items())
             if name in GLOBAL_NAMES and _recent(q, collected, GLOBAL_MAX_AGE_DAYS * 24)]
    if len(moves) < 3:
        return None, "fewer than three global indices have a current quote"
    average = sum(m for _, m in moves) / len(moves)
    up, down = sum(1 for _, m in moves if m > 0), sum(1 for _, m in moves if m < 0)
    vote = _sign(average, p.global_move_pct)
    if (vote > 0 and up * 2 <= len(moves)) or (vote < 0 and down * 2 <= len(moves)):
        vote = 0                                           # one large mover against the rest is not a global mood
    return vote, "average %+.2f%% (%s)" % (average, ", ".join("%s %+.2f%%" % (n.replace("_", " "), m) for n, m in moves))


def _previous_day(d, p):
    daily = d["daily"]
    if len(daily) < 2:
        return None, "fewer than two past daily candles"
    last, before = daily[-1], daily[-2]
    where = (last.close - last.low) / (last.high - last.low) if last.high > last.low else Decimal("0.5")
    up, down = last.close > before.close, last.close < before.close
    vote = 1 if up and where >= p.previous_day_close_high else -1 if down and where <= p.previous_day_close_low else 0
    return vote, "%s closed %+.2f%%, at %.0f%% of its range" % (last.date.isoformat(), _change_pct(last.close, before.close),
                                                               where * 100)


def _day_levels(d, p):
    prev, spot = d["previous"], d["spot"]
    if prev is None or spot is None:
        return None, "no previous high and low, or no current price"
    vote = 1 if spot > prev.high else -1 if spot < prev.low else 0
    word = "above" if vote > 0 else "below" if vote < 0 else "inside"
    return vote, "spot %s is %s the previous day's range %s - %s" % (_p(spot), word, _p(prev.low), _p(prev.high))


def _vwap(d, p):
    f = d["future"]
    if f is None or f.vwap is None:
        return None, "no current NIFTY future with its VWAP"
    gap = (f.value / f.vwap - 1) * 100
    return _sign(gap, p.vwap_band_pct), "future %s against its day VWAP %s (%+.2f%%)" % (_p(f.value), _p(f.vwap), gap)


def _opening_range(d, p):
    """A breakout counts only as a 5-minute CLOSE beyond the range by the buffer, confirmed by volume, and not already
    failed. A wick, a close inside, a close beyond both edges (a whipsaw), or a breakout without volume votes 0. A retest is
    an entry-timing rule (the intraday setup), not a part of this reading."""
    cs, n = d["candles"], OPENING_RANGE_CANDLES
    if len(cs) < n:
        return None, "the first %d minutes are not complete" % (n * 5)
    high, low = max(c.high for c in cs[:n]), min(c.low for c in cs[:n])
    buffer = p.opening_range_buffer_pct / 100
    up, down = high * (1 + buffer), low * (1 - buffer)
    range_text = "%s - %s" % (_p(low), _p(high))
    close, after = cs[-1].close, cs[n:]
    broke_up, broke_down = any(c.close > up for c in after), any(c.close < down for c in after)
    if broke_up and broke_down:
        return 0, "closes have been beyond both edges of the opening range %s: a whipsaw, not a breakout" % range_text
    side = 1 if close > up else -1 if close < down else 0
    if side == 0:
        if broke_up or broke_down:
            return 0, "last close %s is back inside the opening range %s after a breakout: it failed" % (_p(close), range_text)
        return 0, "last close %s is inside the opening range %s" % (_p(close), range_text)
    word = "above" if side > 0 else "below"
    start = len(cs)                                         # the unbroken run of closes beyond the edge that ends now
    while start - 1 >= n and (cs[start - 1].close > high if side > 0 else cs[start - 1].close < low):
        start -= 1
    bars = dict((b.start, b) for b in d["future_bars"] if b.volume is not None)
    earlier = [bars[c.start].volume for c in cs[:start] if c.start in bars]
    during = [bars[c.start].volume for c in cs[start:] if c.start in bars]
    lead = "last close %s is %s the opening range %s" % (_p(close), word, range_text)
    if len(earlier) < n or not during or sum(earlier) <= 0:
        return 0, lead + ", but the future's volume cannot be checked: not confirmed"
    ratio = Decimal(max(during)) / (Decimal(sum(earlier)) / len(earlier))
    if ratio < p.volume_ratio:
        return 0, lead + ", but volume was only %.2f times the earlier bars (needs %s): not confirmed" % (ratio, p.volume_ratio)
    return side, lead + ", on %.2f times the earlier volume" % ratio


def _ema(d, p):
    closes = [c.close for c in d["candles"]]
    need = indicators.EMA_PERIOD + indicators.EMA_SLOPE_CANDLES
    if len(closes) < need:
        return None, "the 20-candle EMA needs %d completed 5-minute candles today and %d exist" % (need, len(closes))
    series = indicators.ema(closes)
    now, before = series[-1], series[-1 - indicators.EMA_SLOPE_CANDLES]
    slope = (now / before - 1) * 100
    close = closes[-1]
    vote = 1 if close > now and slope >= p.ema_slope_pct else -1 if close < now and slope <= -p.ema_slope_pct else 0
    side = "above" if close > now else "below" if close < now else "on"
    return vote, "last close %s is %s its 20-candle EMA %s, which moved %+.3f%% over the last %d candles" % (
        _p(close), side, _p(now), slope, indicators.EMA_SLOPE_CANDLES)


def _structure(d, p):
    bars = d["bars15"][-3:]
    if len(bars) < 3:
        return None, "fewer than three complete 15-minute bars"
    steps = list(zip(bars, bars[1:]))
    if all(b.high > a.high and b.low > a.low for a, b in steps):
        return 1, "the last three 15-minute bars made higher highs and higher lows"
    if all(b.high < a.high and b.low < a.low for a, b in steps):
        return -1, "the last three 15-minute bars made lower highs and lower lows"
    return 0, "the last three 15-minute bars show no sequence of higher or lower highs and lows"


def _day_trend(d, p):
    a, label = d["analysis"], d["regime_label"]
    if a is None and label in (None, regime_engine.NO_DATA):
        return None, "not enough candles to read the day"
    votes = []
    if a is not None:
        votes.append({selector_analysis.TRENDING_BULLISH: 1, selector_analysis.TRENDING_BEARISH: -1}.get(a.structure, 0))
    votes.append({regime_engine.BULLISH: 1, regime_engine.BEARISH: -1}.get(label, 0))
    vote = 0 if 1 in votes and -1 in votes else 1 if 1 in votes else -1 if -1 in votes else 0
    return vote, "selector reads %s; regime engine reads %s" % (
        "nothing yet" if a is None else a.structure.replace("_", " ").lower(), str(label).replace("_", " ").lower())


def _volume(d, p):
    bars = [b for b in d["future_bars"] if b.volume is not None]
    if len(bars) < 6:
        return None, "fewer than six future candles with volume"
    average = Decimal(sum(b.volume for b in bars)) / len(bars)
    if average <= 0:
        return None, "the future shows no volume"
    last = bars[-3:]
    ratio = Decimal(sum(b.volume for b in last)) / 3 / average
    move = last[-1].close - last[0].open
    vote = 0 if ratio < p.volume_ratio else 1 if move > 0 else -1 if move < 0 else 0
    return vote, "last 15 minutes traded %.2f times the day's average volume while the future moved %+.2f points" % (ratio, move)


def _futures_premium(d, p):
    f, spot, previous = d["future"], d["spot"], d["previous"]
    if f is None or spot is None or previous is None or f.prev_close is None or not d["candles"]:
        return None, "needs the current future, its previous close and the index's previous close"
    now, before = f.value - spot, f.prev_close - previous.close
    change = (now - before) / spot * 100
    return _sign(change, p.premium_change_pct), "premium %s points against %s at the previous close" % (_p(now), _p(before))


def _price_side(d):
    """+1 above today's open, -1 below, 0 at it, None without candles. Open interest is only counted when price agrees."""
    if not d["candles"] or d["spot"] is None:
        return None
    gap = d["spot"] - d["candles"][0].open
    return 1 if gap > 0 else -1 if gap < 0 else 0


def _with_price(d, lean, detail):
    side = _price_side(d)
    if side is None:
        return None, "no price action to read it with"
    if lean and lean != side:
        return 0, detail + "; price does not agree, so it is not counted"
    return lean, detail


def _oi_walls(d, p):
    a = d["chain"]
    if a is None or not a["highest_call_oi"] or not a["highest_put_oi"]:
        return None, "no open interest"
    call, put = a["highest_call_oi"][0], a["highest_put_oi"][0]
    high, low, spot = Decimal(call["strike"]), Decimal(put["strike"]), Decimal(a["spot"])
    detail = "largest call wall %s, largest put wall %s, spot %s" % (call["strike"], put["strike"], _p(spot))
    if spot > high and (call["oi_change"] or 0) < 0:
        return _with_price(d, 1, detail + "; above the call wall while it unwinds")
    if spot < low and (put["oi_change"] or 0) < 0:
        return _with_price(d, -1, detail + "; below the put wall while it unwinds")
    return 0, detail


def _oi_change(d, p):
    a = d["chain"]
    totals = (a or {}).get("totals") or {}
    calls, puts = totals.get("call_oi_change"), totals.get("put_oi_change")
    if calls is None or puts is None:
        return None, "no previous-day open interest"
    lean = 0
    if puts > 0 and puts >= p.oi_change_ratio * max(calls, 0):
        lean = 1
    elif calls > 0 and calls >= p.oi_change_ratio * max(puts, 0):
        lean = -1
    return _with_price(d, lean, "added since the previous close: puts %+.1f lakh, calls %+.1f lakh" % (
        Decimal(puts) / 100000, Decimal(calls) / 100000))


def _pcr(d, p):
    ratio = (d["chain"] or {}).get("pcr_oi")
    if ratio is None:
        return None, "no open interest"
    lean = 1 if Decimal(ratio) > p.pcr_high else -1 if Decimal(ratio) < p.pcr_low else 0
    return _with_price(d, lean, "put-call ratio by open interest %s" % ratio)


JUDGES = {"gap": _gap, "global": _global, "previous_day": _previous_day, "day_levels": _day_levels, "vwap": _vwap,
          "ema": _ema, "opening_range": _opening_range, "structure": _structure, "day_trend": _day_trend, "volume": _volume,
          "futures_premium": _futures_premium, "oi_walls": _oi_walls, "oi_change": _oi_change, "pcr": _pcr}


def _cautions(d, p, vix, events):
    out = []
    if vix is not None and vix.prev_close is not None:
        change = _change_pct(vix.value, vix.prev_close)
        if change >= p.vix_jump_pct:
            out.append("India VIX is up %.1f%% at %s: expect larger moves." % (change, vix.value))
    iv = (d["chain"] or {}).get("atm_iv") or {}
    for side in ("call", "put"):
        change = iv.get(side + "_change")
        if change is not None and Decimal(change) >= p.iv_jump_points:
            out.append("At-the-money %s IV has risen %s points since this morning." % (side, change))
    if d["regime_label"] == regime_engine.HIGH_VOLATILITY:
        out.append("The regime engine reports abnormal movement today.")
    for e in events:
        if events_mod.is_unknown(e):
            out.append("Today's scheduled events are not known: your events calendar has not been reviewed.")
        else:
            out.append("Scheduled %s-impact event today: %s." % (e.impact, e.name))
    return out


def _invalidation(d, level):
    """What would show this reading to be wrong, as levels that can be watched."""
    up, down = level in (BULLISH, STRONG_BULLISH), level in (BEARISH, STRONG_BEARISH)
    cs, f, prev, a = d["candles"], d["future"], d["previous"], d["analysis"]
    opening = cs[:OPENING_RANGE_CANDLES] if len(cs) >= OPENING_RANGE_CANDLES else []
    out = []
    if up or down:
        word = "below" if up else "above"
        if f is not None and f.vwap is not None:
            out.append("The future trading %s its day VWAP (now %s)." % (word, _p(f.vwap)))
        if opening:
            edge = min(c.low for c in opening) if up else max(c.high for c in opening)
            out.append("A 5-minute close %s the opening range %s %s." % (word, "low" if up else "high", _p(edge)))
        stop = None if a is None else a.support if up else a.resistance
        if stop is not None:
            out.append("A 5-minute close %s %s %s." % (word, "support" if up else "resistance", _p(stop)))
    elif level == NEUTRAL:
        if opening:
            out.append("A 5-minute close outside the opening range %s - %s." % (
                _p(min(c.low for c in opening)), _p(max(c.high for c in opening))))
        if prev is not None:
            out.append("A 5-minute close outside the previous day's range %s - %s." % (_p(prev.low), _p(prev.high)))
    if not cs:
        out.append("The first 15 minutes of trading disagreeing with it.")
    return out


def evaluate(as_of, p, candles=(), analysis=None, regime_label=None, chain=None, context=context_mod.EMPTY,
             events=(), session_open=datetime.time(9, 15)):
    """The direction as a JSON-safe dict. `candles` are today's completed 5-minute candles, `chain` is the dict from
    chain.analysis, `events` today's scheduled events. Only what was known at `as_of` is read from `context`."""
    as_of = to_ist(as_of)
    candles = [c for c in candles if c.end <= as_of]
    bars = [b for b in context.future_bars if b.end <= as_of]
    daily = [d for d in context.daily if d.date < as_of.date()]
    d = {"candles": candles, "analysis": analysis, "regime_label": regime_label, "chain": chain, "daily": daily,
         "previous": daily[-1] if daily else None, "future": context_mod.current(context.future, as_of),
         "premarket": context_mod.premarket_at(context, as_of), "future_bars": bars,
         "bars15": indicators.fifteen_minute_bars(candles, session_open),
         "spot": Decimal(chain["spot"]) if chain is not None else candles[-1].close if candles else None}
    stage = PRE_MARKET if not candles else OPENING if len(candles) < OPENING_CANDLES else LIVE
    wanted = (PRE_MARKET_FACTORS if stage == PRE_MARKET else
              tuple(f for f in FACTORS if stage == LIVE or f not in TODAY_ONLY))
    factors = []
    for key in wanted:
        vote, detail = JUDGES[key](d, p)
        factors.append({"key": key, "name": TITLES[key], "vote": vote, "weight": getattr(p, "weight_" + key),
                        "detail": detail})
    judged = [f for f in factors if f["vote"] is not None]
    total = sum(f["weight"] for f in factors)
    weight = sum(f["weight"] for f in judged)
    coverage = Decimal(weight) / total if total else Decimal(0)
    net = sum(f["vote"] * f["weight"] for f in judged)
    cast = sum(abs(f["vote"]) * f["weight"] for f in judged)
    score = Decimal(net) / weight if weight else Decimal(0)
    agreement = Decimal(abs(net)) / cast if cast else Decimal(0)

    crossings = indicators.vwap_crossings(bars, p.vwap_cross_window)
    choppy = crossings >= p.vwap_cross_limit                # price keeps changing side of VWAP: no clean direction
    if coverage < p.min_coverage or not weight:
        level = UNAVAILABLE
    elif abs(score) < p.level_score:
        level = NEUTRAL
    else:
        sign = 1 if score > 0 else -1
        agreeing = sum(1 for f in judged if f["key"] in PRICE_FACTORS and f["vote"] == sign)
        strong = stage == LIVE and abs(score) >= p.strong_score and agreeing >= 2 and not choppy
        level = ((STRONG_BULLISH if strong else BULLISH) if sign > 0 else (STRONG_BEARISH if strong else BEARISH))

    if stage != LIVE or level == UNAVAILABLE:
        confidence = "LOW"
    elif level == NEUTRAL:
        confidence = "MODERATE" if coverage >= p.high_agreement else "LOW"
    elif coverage >= p.high_agreement and agreement >= p.high_agreement and abs(score) >= p.strong_score:
        confidence = "HIGH"
    elif coverage >= p.moderate_agreement and agreement >= p.moderate_agreement:
        confidence = "MODERATE"
    else:
        confidence = "LOW"

    if choppy and level in (BULLISH, BEARISH, STRONG_BULLISH, STRONG_BEARISH):
        confidence = "LOW"

    flags = news_mod.fresh_high(context.news, as_of, int(p.news_fresh_minutes))

    def say(wanted_votes):
        return ["%s: %s" % (f["name"], f["detail"]) for f in judged if f["vote"] in wanted_votes]
    lean = 1 if level in (BULLISH, STRONG_BULLISH) else -1 if level in (BEARISH, STRONG_BEARISH) else 0
    return {"as_of": as_of.isoformat(), "stage": stage, "provisional": stage != LIVE, "level": level,
            "score": str(score.quantize(Decimal("0.01"))), "confidence": confidence,
            "coverage_pct": int(coverage * 100), "factors": factors,
            "supporting": say((lean,)) if level != UNAVAILABLE else [],
            "conflicting": (say((-lean,)) if lean else say((1, -1))) if level != UNAVAILABLE else [],
            "neutral": say((0,)) if lean else [],
            "unavailable": ["%s: %s" % (f["name"], f["detail"]) for f in factors if f["vote"] is None],
            "cautions": _cautions(d, p, context_mod.current(context.vix, as_of), events) + (
                ["Price has changed side of the day's VWAP %d times in the last %d bars: no clean direction, so the "
                 "reading is capped at moderate strength with low confidence." % (crossings, int(p.vwap_cross_window))]
                if choppy else []) + [
                "High-importance headline at %s: %s. Headlines are not scored; read it before acting." % (
                    i["published"][11:16], i["heading"]) for i in flags],
            "news_flags": [{"heading": i["heading"], "published": i["published"], "tags": i["tags"]} for i in flags],
            "invalidation": _invalidation(d, level), "vwap_crossings": crossings, "note": NOTE,
            "thresholds_fingerprint": p.fingerprint}


def at(provider, ctx, as_of):
    """The direction as known at `as_of`, through the read-only provider."""
    as_of = to_ist(as_of)
    session = ctx.calendar.session(as_of.date())
    candles = selector_analysis.completed_candles(provider, ctx.calendar, ctx.regime_params, as_of)
    scenario = getattr(provider, "scenario", None)
    analysis = (selector_analysis.analyse(candles, as_of, ctx.selector_params)
                if candles and ctx.selector_params is not None else None)
    regime = regime_engine.classify_at(provider, ctx.calendar, as_of, ctx.regime_params, ctx.data_mode,
                                       getattr(scenario, "data_label", None)) if candles else None
    try:
        events = provider.get_event_calendar(as_of.date())
    except DataNotAvailable:
        events = ()
    today = [e for e in events if (e.when.date() if isinstance(e.when, datetime.datetime) else e.when) == as_of.date()]
    return evaluate(as_of, ctx.direction_params, candles, analysis, None if regime is None else regime.label,
                    chain_analysis.at(provider, ctx, as_of), getattr(scenario, "context", context_mod.EMPTY), today,
                    session.open if session is not None else datetime.time(9, 15))


def summary(direction):
    """The few figures worth keeping with each journaled decision."""
    if direction is None:
        return None
    out = {k: direction[k] for k in ("level", "score", "confidence", "stage", "coverage_pct", "invalidation")}
    out["news_flags"] = len(direction.get("news_flags") or ())
    out["votes"] = {f["key"]: f["vote"] for f in direction["factors"]}
    return out


def against(kind_direction, level):
    """True when a structure leaning `kind_direction` ("BULL", "BEAR" or None for a range trade) goes against `level`."""
    if kind_direction == "BULL":
        return level in (BEARISH, STRONG_BEARISH)
    if kind_direction == "BEAR":
        return level in (BULLISH, STRONG_BULLISH)
    return level in (STRONG_BULLISH, STRONG_BEARISH)
