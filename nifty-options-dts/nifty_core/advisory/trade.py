"""The exact trade of a recommendation: every leg with its executable price, and the money figures net of costs.

Three kinds of price, never mixed:
    quoted      the bid and ask observed in the chain
    estimated   the fill this system expects: sell at the bid, buy at the ask, then the configured slippage against you
    actual      what you really paid or received; only you know it (python -m tools.history fill)
Stop and target belong to the WHOLE position (what it costs to buy it back). A stop on one leg could close the bought leg
and leave a naked short. No probability of profit is shown: none has been validated.
"""
from decimal import Decimal

from ..costs.engine import slipped_price
from ..costs.models import BUY as COST_BUY, SELL as COST_SELL

NOTE = ("Prices are estimates from the quotes at the decision time. Use limit orders, enter the bought legs first, and "
        "do not chase a worse price. Stop and target apply to the whole position, not to single legs.")


def _s(x, places="0.01"):
    return str(Decimal(x).quantize(Decimal(places)))


def _invalidation(plan):
    rule = plan["invalidate"]
    if rule["rule"] == "close_below":
        return "a 5-minute close below %s" % rule["level"]
    if rule["rule"] == "close_above":
        return "a 5-minute close above %s" % rule["level"]
    return "a 5-minute close outside %s - %s, or within %s points of a short strike (%s or %s)" % (
        rule["low"], rule["high"], rule["buffer_points"], rule["short_put"], rule["short_call"])


def build(selection, cfg):
    """The trade table of a TRADE selection of a credit structure, as a JSON-safe dict; None for anything else."""
    candidate = selection.candidate
    plan = getattr(candidate, "exit_plan", None)
    if candidate is None or not plan:
        return None
    proposal = next(e.proposal for e in selection.evaluations if e.strategy == selection.selected)
    structure, setup = proposal.structure, selection.setup
    units, credit = structure.units, structure.net_credit_points
    quotes = {leg["contract"]: leg for leg in setup["legs"]}
    legs, estimated = [], Decimal(0)
    for leg in sorted(proposal.legs, key=lambda l: not l.is_long):              # buy the protection first
        quoted = quotes[leg.contract.symbol]
        side = COST_BUY if leg.is_long else COST_SELL
        fill = slipped_price(leg.entry_price, side, cfg.slippage_points_per_leg, structure.tick)
        estimated += -fill if leg.is_long else fill
        legs.append({"action": "BUY" if leg.is_long else "SELL", "strike": str(leg.strike), "type": leg.option_type,
                     "expiry": structure.expiry.isoformat(), "contract": leg.contract.symbol, "quoted_bid": quoted["bid"],
                     "quoted_ask": quoted["ask"], "limit_price": str(leg.entry_price), "estimated_fill": str(fill),
                     "quantity": units})
    parts = proposal.risk_parts
    costs = parts["entry_costs_inr"] + parts["estimated_exit_costs_inr"]
    slippage = parts["slippage_inr"]
    target_gross, stop_gross = Decimal(plan["target_gross_inr"]), Decimal(plan["stop_gross_inr"])
    net_profit = proposal.max_profit_inr - costs - slippage
    net_loss = Decimal(proposal.defined_risk_inr)
    return {"strategy": setup["strategy"], "expiry": structure.expiry.isoformat(), "lots": structure.lots,
            "lot_size": structure.lot_size, "quantity": units, "legs": legs,
            "net_credit_points_quoted": str(credit), "net_credit_points_estimated": str(estimated),
            "stop": {"buy_back_at_points": _s(credit + stop_gross / units), "loss_inr": _s(stop_gross)},
            "target": {"buy_back_at_points": _s(credit - target_gross / units), "profit_inr": _s(target_gross)},
            "time_exit": cfg.flat_by_ist, "invalidation": _invalidation(plan),
            "max_profit_gross_inr": _s(proposal.max_profit_inr), "max_loss_gross_inr": _s(proposal.max_loss_inr),
            "transaction_costs_inr": _s(costs), "slippage_allowance_inr": _s(slippage),
            "max_profit_net_inr": _s(net_profit), "max_loss_net_inr": _s(net_loss),
            "net_reward_to_risk": _s(net_profit / net_loss) if net_loss else None,
            "breakevens_at_expiry": setup["breakevens_at_expiry"], "probability_of_profit": None, "note": NOTE}
