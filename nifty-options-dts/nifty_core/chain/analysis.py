"""Option-chain analysis of one snapshot: where open interest sits, how it changed, what trades and what can be filled.

    open interest change   against the PREVIOUS DAY's open interest (reported by the data service)
    IV change              against the first snapshot of today at or after 09:20 (the opening minutes are noisy)
    resistance zones       the strikes at or above spot with the most call open interest
    support zones          the strikes at or below spot with the most put open interest
    liquid                 passes the same spread, volume, open-interest and quoted-size limits the selector uses

Open interest counts outstanding contracts. It does not say who bought and who sold, so nothing here is evidence of
direction on its own, and the observations are worded that way. Totals cover only the strikes in the data (the recorder
keeps those within about 1,000 points of spot). A value the data does not have stays None and is listed in `problems`.
This module only describes: it selects and blocks nothing.
"""
import datetime
from decimal import Decimal

from ..data.models import CE, PE
from ..errors import ContractError, DataNotAvailable
from ..strategy import engine as strategy_engine

BASELINE_FROM = datetime.time(9, 20)
STRIKES_EACH_SIDE = 8
TOP = 3
ZONES = 2
LAKH = Decimal(100000)
NOTE = ("Open interest shows outstanding contracts, not who is buying or selling: it is not evidence of direction on its "
        "own. Read it with price, volume and implied volatility.")


def _text(x, places="0.01"):
    return None if x is None else str(x.quantize(Decimal(places)))


def _ratio(a, b):
    return None if not b else _text(Decimal(a) / Decimal(b))


def _lakh(x):
    return "%+.2f lakh" % (Decimal(x) / LAKH)


def _change(quote):
    if quote.open_interest is None or quote.previous_oi is None:
        return None
    return quote.open_interest - quote.previous_oi


def _side(quote, earlier, units, params):
    """One option as JSON-safe figures."""
    if quote is None:
        return None
    reasons = []
    if units is not None:
        for side in ("BUY", "SELL"):
            reasons += [r.code for r in strategy_engine._liquidity_rejections("", quote, side, units, params)]
    iv_change = None
    if quote.iv is not None and earlier is not None and earlier.iv is not None:
        iv_change = quote.iv - earlier.iv
    return {"bid": None if quote.bid is None else str(quote.bid), "ask": None if quote.ask is None else str(quote.ask),
            "spread_pct": _text(quote.spread_pct_of_mid), "volume": quote.volume, "oi": quote.open_interest,
            "oi_change": _change(quote), "iv": _text(quote.iv), "iv_change": _text(iv_change),
            "liquid": None if units is None else not reasons, "why_not": sorted(set(reasons))}


def _top(quotes, key, keep=lambda value: True, n=TOP):
    """The n largest by key(quote) as {strike, oi, oi_change, volume}; quotes without the value are left out."""
    ranked = [(key(q), q) for q in quotes if key(q) is not None and keep(key(q))]
    ranked.sort(key=lambda pair: (-abs(pair[0]), pair[1].contract.strike))
    return [{"strike": str(q.contract.strike), "oi": q.open_interest, "oi_change": _change(q), "volume": q.volume}
            for _, q in ranked[:n]]


def _total(quotes, key):
    values = [key(q) for q in quotes]
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _signals(spot, calls, puts):
    """Plain observations about price against the two largest walls. Never a direction call."""
    out = []
    wall_call = max((q for q in calls if q.open_interest), key=lambda q: q.open_interest, default=None)
    wall_put = max((q for q in puts if q.open_interest), key=lambda q: q.open_interest, default=None)
    if wall_call is None or wall_put is None:
        return out
    high, low = wall_call.contract.strike, wall_put.contract.strike
    for beyond, wall, strike, side, word, move in ((spot > high, wall_call, high, "call", "above", "breakout"),
                                                   (spot < low, wall_put, low, "put", "below", "breakdown")):
        if not beyond:
            continue
        change = _change(wall)
        if change is not None and change < 0:
            tail = "and %s open interest there is falling: a possible %s, to be confirmed by price and volume" % (side, move)
        else:
            tail = "but %s open interest there has not fallen: a %s is not confirmed" % (side, move)
        out.append("Spot %s is %s %s, the strike with the most %s open interest, %s." % (spot, word, strike, side, tail))
    if low <= spot <= high:
        out.append("Spot %s is between the largest put wall %s and the largest call wall %s." % (spot, low, high))
    return out


def analyse(chain, expiry, params, units=None, baseline=None):
    """The analysis of `chain` for one expiry as a JSON-safe dict, or None when it holds no quote for that expiry.
    `baseline` is an earlier chain of the same day (for IV changes); `units` is one lot (for the depth rule)."""
    quotes = chain.for_expiry(expiry)
    if not quotes:
        return None
    spot = chain.spot
    calls = [q for q in quotes if q.contract.option_type == CE]
    puts = [q for q in quotes if q.contract.option_type == PE]
    strikes = sorted({q.contract.strike for q in quotes})
    atm = min(strikes, key=lambda k: abs(k - spot))
    by_strike = {(q.contract.strike, q.contract.option_type): q for q in quotes}

    def earlier(quote):
        return None if baseline is None or quote is None else baseline.get(quote.contract)

    at = strikes.index(atm)
    rows = []
    for k in strikes[max(0, at - STRIKES_EACH_SIDE): at + STRIKES_EACH_SIDE + 1]:
        ce, pe = by_strike.get((k, CE)), by_strike.get((k, PE))
        rows.append({"strike": str(k), "atm": k == atm,
                     "call_is": "ATM" if k == atm else ("ITM" if k < atm else "OTM"),
                     "put_is": "ATM" if k == atm else ("OTM" if k < atm else "ITM"),
                     "ce": _side(ce, earlier(ce), units, params), "pe": _side(pe, earlier(pe), units, params)})

    totals = {"call_oi": _total(calls, lambda q: q.open_interest), "put_oi": _total(puts, lambda q: q.open_interest),
              "call_oi_change": _total(calls, _change), "put_oi_change": _total(puts, _change),
              "call_volume": _total(calls, lambda q: q.volume), "put_volume": _total(puts, lambda q: q.volume)}

    def zones(group, wanted):
        found = _top([q for q in group if wanted(q.contract.strike)], lambda q: q.open_interest, lambda v: v > 0, ZONES)
        return [dict(z, points_from_spot=str(abs(Decimal(z["strike"]) - spot))) for z in found]

    def volume_leaders(group, total):
        return [dict(z, share_pct=_ratio(z["volume"] * 100, total))
                for z in _top(group, lambda q: q.volume, lambda v: v > 0)]

    atm_ce, atm_pe = by_strike.get((atm, CE)), by_strike.get((atm, PE))
    atm_iv = {"call": None, "put": None, "call_change": None, "put_change": None,
              "since": None if baseline is None else baseline.snapshot_time.isoformat()}
    for name, quote in (("call", atm_ce), ("put", atm_pe)):
        if quote is not None and quote.iv is not None:
            atm_iv[name] = _text(quote.iv)
            before = earlier(quote)
            if before is not None and before.iv is not None:
                atm_iv[name + "_change"] = _text(quote.iv - before.iv)

    problems = []
    if not any(q.open_interest for q in quotes):
        problems.append("no open interest in this data")
    if totals["call_oi_change"] is None or totals["put_oi_change"] is None:
        problems.append("no previous-day open interest in this data, so changes cannot be shown")
    if atm_iv["call"] is None and atm_iv["put"] is None:
        problems.append("no implied volatility in this data")
    elif baseline is None:
        problems.append("no earlier snapshot today to compare implied volatility with")

    resistance, support = zones(calls, lambda k: k >= spot), zones(puts, lambda k: k <= spot)
    forward = None
    if atm_ce is not None and atm_pe is not None and atm_ce.is_two_sided and atm_pe.is_two_sided:
        forward = atm + atm_ce.mid - atm_pe.mid          # put-call parity at the money

    observations = _signals(spot, calls, puts)
    for found, edge, side, word in ((resistance, strikes[-1], "call", "highest"), (support, strikes[0], "put", "lowest")):
        if found and Decimal(found[0]["strike"]) == edge:
            observations.append("The largest %s open interest is at %s, the %s strike in this data: there may be more "
                                "beyond it." % (side, edge, word))
    if totals["call_oi_change"] is not None and totals["put_oi_change"] is not None:
        observations.append("Since the previous close, call open interest changed by %s and put open interest by %s." % (
            _lakh(totals["call_oi_change"]), _lakh(totals["put_oi_change"])))

    return {"as_of": chain.snapshot_time.isoformat(), "expiry": expiry.isoformat(), "spot": str(spot),
            "atm_strike": str(atm), "strikes_covered": [str(strikes[0]), str(strikes[-1])], "totals": totals,
            "pcr_oi": _ratio(totals["put_oi"] or 0, totals["call_oi"]),
            "pcr_volume": _ratio(totals["put_volume"] or 0, totals["call_volume"]),
            "highest_call_oi": _top(calls, lambda q: q.open_interest, lambda v: v > 0),
            "highest_put_oi": _top(puts, lambda q: q.open_interest, lambda v: v > 0),
            "call_additions": _top(calls, _change, lambda v: v > 0), "put_additions": _top(puts, _change, lambda v: v > 0),
            "call_unwinding": _top(calls, _change, lambda v: v < 0), "put_unwinding": _top(puts, _change, lambda v: v < 0),
            "call_volume_leaders": volume_leaders(calls, totals["call_volume"]),
            "put_volume_leaders": volume_leaders(puts, totals["put_volume"]),
            "resistance_zones": resistance, "support_zones": support, "atm_iv": atm_iv,
            "implied_forward": _text(forward), "rows": rows, "observations": observations, "problems": problems, "note": NOTE}


def baseline_of(chains, latest):
    """The first snapshot of `latest`'s day at or after 09:20 that is earlier than `latest` (else the earliest one)."""
    earlier = [c for c in chains if c.snapshot_time < latest.snapshot_time
               and c.snapshot_time.date() == latest.snapshot_time.date()]
    settled = [c for c in earlier if c.snapshot_time.time() >= BASELINE_FROM]
    found = settled or earlier
    return found[0] if found else None


def at(provider, ctx, as_of):
    """The analysis as known at `as_of` through the read-only provider, or None when there is no chain."""
    try:
        chain = provider.get_option_chain(as_of=as_of)
    except DataNotAvailable:
        return None
    expiries = chain.expiries()
    eligible = [e for e in expiries if (e - as_of.date()).days >= ctx.strategy_params.min_days_to_expiry]
    if not expiries:
        return None
    expiry = (eligible or expiries)[0]
    try:
        units = ctx.strategy_params.candidate_lots * ctx.specs.lot_size(expiry, ctx.data_mode).value
    except ContractError:
        units = None
    scenario = getattr(provider, "scenario", None)
    baseline = baseline_of(scenario.chains, chain) if scenario is not None else None
    return analyse(chain, expiry, ctx.strategy_params, units, baseline)


def summary(analysis):
    """The few figures worth keeping with each journaled advice."""
    if analysis is None:
        return None
    return {k: analysis[k] for k in ("expiry", "pcr_oi", "pcr_volume", "resistance_zones", "support_zones", "atm_iv")}
