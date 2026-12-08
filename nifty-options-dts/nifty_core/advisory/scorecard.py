"""The nine-factor scorecard of each offered strategy: 2 (good), 1 (acceptable), 0 (poor) or not judged, with the reason.

The score is 100 x points / (2 x factors judged), given only when there is a priced setup to score: without strikes,
most factors cannot be judged and the average of the rest would flatter it. It shows WHERE a setup is strong or weak. It is not a probability of
winning and it does not decide anything: the selector's required conditions, the risk gate and the direction rule do.
Only the credit spread and the iron condor are scored, the strategies the advisory profile offers.

FACTORS is the list of factors; each is a function of one Subject returning (points or None, reason). A further factor,
including one from a statistical model once there is data to fit and test it, is one more entry there.
"""
from collections import namedtuple
from decimal import Decimal

from ..direction import engine as direction_engine
from ..market import events as events_mod
from ..ranges import engine as ranges
from ..selector import analysis as selector_analysis
from ..selector import engine as selector_engine

NOTE = ("A checklist score, not a probability of winning. It explains a setup; it does not decide whether to trade.")
ACCEPTED, WAITING, REJECTED = "ACCEPTED", "WAITING", "REJECTED"
Subject = namedtuple("Subject", "evaluation condor side shorts selection direction chain ctx events")


def _side(evaluation, analysis, direction):
    """"BULL" or "BEAR" for a credit spread, None when neither the trend nor the direction gives a side."""
    if evaluation.proposal is not None:
        return evaluation.proposal.direction
    structure = None if analysis is None else analysis.structure
    if structure == selector_analysis.TRENDING_BULLISH:
        return "BULL"
    if structure == selector_analysis.TRENDING_BEARISH:
        return "BEAR"
    level = (direction or {}).get("level")
    if level in (direction_engine.BULLISH, direction_engine.STRONG_BULLISH):
        return "BULL"
    if level in (direction_engine.BEARISH, direction_engine.STRONG_BEARISH):
        return "BEAR"
    return None


def _direction(condor, side, direction):
    level = (direction or {}).get("level")
    if level in (None, direction_engine.UNAVAILABLE):
        return None, "the market direction cannot be judged"
    word = level.replace("_", " ").lower()
    if condor:
        points = 2 if level == direction_engine.NEUTRAL else 0 if level.startswith("STRONG") else 1
        return points, "direction is %s; a condor wants neutral" % word
    if side is None:
        return 0, "direction is %s and there is no trend to sell against" % word
    if direction_engine.against(side, level):
        return 0, "direction is %s, against this spread" % word
    return (1 if level == direction_engine.NEUTRAL else 2), "direction is %s for a %s" % (
        word, "bull put" if side == "BULL" else "bear call")


def _technical(evaluation):
    failed = [c.name for c in evaluation.conditions if c.required and not c.passed]
    if not failed:
        return 2, "every required market condition passes"
    return (1 if len(failed) == 1 else 0), "not met: %s" % ", ".join(failed)


def _chain(shorts, chain):
    if not shorts:
        return None, "no structure to compare with the open interest"
    if chain is None:
        return None, "no option-chain analysis"
    results = []
    for leg in shorts:
        put = leg.option_type == "PE"
        zones = chain["support_zones" if put else "resistance_zones"]
        if not zones:
            continue
        zone = Decimal(zones[0]["strike"])
        behind = leg.strike <= zone if put else leg.strike >= zone
        results.append((behind, "short %s %s is %s the largest %s open interest at %s" % (
            leg.strike, leg.option_type, "behind" if behind else "in front of", "put" if put else "call", zone)))
    if not results:
        return None, "no open-interest zone on the side of the short strikes"
    good = sum(1 for behind, _ in results if behind)
    return (2 if good == len(results) else 1 if good else 0), "; ".join(text for _, text in results)


def _range(shorts, expected):
    base = ranges.base_points(expected)
    if not shorts or base is None:
        return None, "no structure" if not shorts else "no expected range"
    spot = Decimal(expected["spot"])
    nearest = min(abs(leg.strike - spot) for leg in shorts)
    conservative = Decimal(expected["conservative_points"]) if expected.get("conservative_points") else base
    points = 2 if nearest >= base else 1 if nearest >= conservative else 0
    return points, "nearest short strike is %.0f points away; expected one-day move %.0f (conservative %.0f)" % (
        nearest, base, conservative)


def _premium(analysis, chain, p, dp):
    if analysis is None:
        return None, "the day cannot be read yet"
    iv = (chain or {}).get("atm_iv") or {}
    rising = any(iv.get(k) is not None and Decimal(iv[k]) >= dp.iv_jump_points for k in ("call_change", "put_change"))
    low = analysis.volatility == selector_analysis.VOL_LOW
    unsettled = rising or analysis.vol_expanding
    return 2 - int(low) - int(unsettled), "volatility %s%s; premium is sold, so it should be worth selling and not rising" % (
        analysis.volatility.lower(), " and rising" if unsettled else "")


def _liquidity(proposal):
    if proposal is None:
        return None, "no structure"
    friction = proposal.friction_pct
    return (2 if friction <= 10 else 1 if friction <= 20 else 0), "bid-ask spreads of all legs are %.1f%% of the credit" % friction


def _reward(evaluation, condor, p, cfg):
    proposal = evaluation.proposal
    if proposal is None:
        cheapest = evaluation.cheapest_risk_inr
        if cheapest is not None and cheapest > cfg.risk_per_trade_inr:
            return 0, "the cheapest structure risks INR %.2f, above your INR %.2f" % (cheapest, cfg.risk_per_trade_inr)
        return None, "no structure"
    floor = p.min_credit_to_width_condor if condor else p.min_credit_to_width_spread
    points = 2 if proposal.quality >= floor * Decimal("1.5") else 1
    return points, "credit is %.1f%% of the width (floor %.1f%%); worst case INR %.2f, reward-to-risk %.2f" % (
        proposal.quality * 100, floor * 100, proposal.defined_risk_inr, proposal.reward_to_risk)


def _event(events):
    if any(events_mod.is_unknown(e) for e in events):
        return 0, "your events calendar has not been reviewed for today"
    high = [e.name for e in events if e.impact == "HIGH"]
    if high:
        return 0, "high-impact event today: %s" % ", ".join(high)
    other = [e.name for e in events]
    if other:
        return 1, "event today: %s" % ", ".join(other)
    return 2, "no scheduled event today in your calendar"


def _data(chain, expected, direction):
    if chain is None:
        return 0, "no option chain"
    missing = list(chain.get("problems") or [])
    missing += ["no expected range"] if expected is None else list(expected.get("problems") or [])
    left_out = [f["name"] for f in (direction or {}).get("factors", []) if f["vote"] is None]
    if left_out:
        missing.append("direction factors not judged: %s" % ", ".join(left_out))
    if not missing:
        return 2, "nothing missing"
    return 1, "; ".join(missing)


FACTORS = (
    ("Directional alignment", lambda s: _direction(s.condor, s.side, s.direction)),
    ("Technical confirmation", lambda s: _technical(s.evaluation)),
    ("Option-chain confirmation", lambda s: _chain(s.shorts, s.chain)),
    ("Expected-range alignment", lambda s: _range(s.shorts, s.selection.expected_range)),
    ("IV and premium", lambda s: _premium(s.selection.analysis, s.chain, s.ctx.selector_params, s.ctx.direction_params)),
    ("Liquidity", lambda s: _liquidity(s.evaluation.proposal)),
    ("Risk and reward", lambda s: _reward(s.evaluation, s.condor, s.ctx.selector_params, s.ctx.cfg)),
    ("Event risk", lambda s: _event(s.events)),
    ("Data quality", lambda s: _data(s.chain, s.selection.expected_range, s.direction)))
NAMES = tuple(name for name, _ in FACTORS)


def decide(cards, selected, status, reasons):
    """Add to each card what became of that strategy and why. `selected`: the selector's pick (None for no trade);
    `status` and `reasons`: the advice's verdict. The score plays no part in it."""
    texts = [r["text"] for r in reasons]
    for card in cards or []:
        blockers = card.pop("_blockers")
        if card["key"] != selected:
            card["decision"] = REJECTED
            card["decision_reasons"] = blockers or (
                ["it qualified, but the other strategy ranked higher"] if selected and card["eligible"] else texts)
        elif status == "TRADE":
            card["decision"] = ACCEPTED
            card["decision_reasons"] = ["every required condition passes, it fits your limits, and it was the pick at "
                                        "consecutive checks"]
        else:
            card["decision"] = WAITING if status == "WAITING_CONFIRMATION" else REJECTED
            card["decision_reasons"] = texts
    return cards


def build(selection, direction, chain, ctx, events):
    """One entry per offered strategy, in the selector's order. `ctx.cfg` carries the limits the setup was built for."""
    analysis = selection.analysis
    out = []
    for e in selection.evaluations:
        if e.strategy not in (selector_engine.CREDIT, selector_engine.CONDOR):
            continue
        condor = e.strategy == selector_engine.CONDOR
        side = None if condor else _side(e, analysis, direction)
        shorts = [] if e.proposal is None else [leg for leg in e.proposal.legs if not leg.is_long]
        subject = Subject(e, condor, side, shorts, selection, direction, chain, ctx, events)
        results = [factor(subject) for _, factor in FACTORS]
        judged = [points for points, _ in results if points is not None]
        title = "Iron Condor" if condor else {"BULL": "Bull Put Credit Spread", "BEAR": "Bear Call Credit Spread"}.get(
            side, "Credit Spread (no side)")
        scored = e.proposal is not None and judged
        out.append({"key": e.strategy, "strategy": title,
                    "_blockers": ["%s: %s" % (b.name, b.detail) for b in e.blockers], "score": int(Decimal(100 * sum(judged)) / (2 * len(judged))) if scored else None,
                    "judged": len(judged), "eligible": e.eligible,
                    "factors": [{"name": name, "points": points, "detail": detail}
                                for name, (points, detail) in zip(NAMES, results)]})
    return out
