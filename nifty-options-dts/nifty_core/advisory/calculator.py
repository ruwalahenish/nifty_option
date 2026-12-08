"""The risk calculator: money figures and position size of a defined-risk credit spread or iron condor.

It answers "what if I had this capital and risked this much", and it can only be stricter than the configured limits:
the size it permits is the smallest of what you enter, the per-trade limit, what is left of the day's and week's loss
limits, the lot ceiling and the trade count. It computes; it changes nothing.
"""
from decimal import Decimal

from ..data.models import CE, PE, OptionContract
from ..instruments.leg import OptionLeg
from ..risk import engine as risk_engine
from ..selector import structures

ZERO = Decimal(0)


def limits_from(cfg, book=None, week_before=ZERO):
    """The configured limits as a JSON-safe dict, with the day's use taken from `book` (a RiskManager) when there is one.
    Without it the use is None: not known, which is not the same as nothing."""
    out = {"account_capital_inr": str(cfg.account_capital_inr), "risk_per_trade_pct": str(cfg.risk_per_trade_pct),
           "risk_per_trade_inr": str(cfg.risk_per_trade_inr), "max_daily_loss_inr": str(cfg.max_daily_loss_inr),
           "max_weekly_loss_inr": None if cfg.max_weekly_loss_inr is None else str(cfg.max_weekly_loss_inr),
           "max_trades_per_day": cfg.max_trades_per_day, "max_lots_allowed": risk_engine.effective_max_lots(cfg),
           "slippage_points_per_leg": str(cfg.slippage_points_per_leg), "trades_today": None, "open_lots": None,
           "open_risk_inr": None, "day_loss_used_inr": None, "week_loss_used_inr": None}
    if book is not None:
        snap = book.snapshot()
        out.update(trades_today=snap.trades_today, open_lots=snap.open_lots,
                   open_risk_inr=str(snap.open_risk_reserved_inr), day_loss_used_inr=str(snap.realized_loss_used_inr),
                   week_loss_used_inr=str(Decimal(week_before) + snap.realized_loss_used_inr))
    return out


def structure_of(legs, expiry, lots, specs, data_mode, trade_date):
    """A validated credit structure from `legs` [{action, strike, type, price}]: puts only is a bull put spread, calls
    only a bear call spread, both an iron condor. Anything with an uncovered short is refused (SpreadError)."""
    types = {leg["type"] for leg in legs}
    kind = (structures.KIND_IRON_CONDOR if types == {CE, PE} else
            structures.KIND_BULL_PUT if types == {PE} else structures.KIND_BEAR_CALL)
    lot_size = specs.lot_size(expiry, data_mode).value
    built = [OptionLeg(OptionContract("NIFTY", expiry, leg["strike"], leg["type"]), leg["action"], lots, lot_size,
                       leg["price"]) for leg in legs]
    return structures.CreditStructure.create(kind, built, specs, trade_date, data_mode)


def money_of(structure, cost_engine, slippage, day):
    """Net figures of one structure: loss and profit after costs and slippage."""
    loss, parts = structure.defined_risk_inr(cost_engine, slippage, day)
    costs = parts["entry_costs_inr"] + parts["estimated_exit_costs_inr"]
    return {"max_loss_inr": loss, "max_profit_inr": structure.gross_max_profit_inr - costs - parts["slippage_inr"],
            "costs_inr": costs, "slippage_inr": parts["slippage_inr"], "units": structure.units,
            "lot_size": structure.lot_size, "net_credit_points": structure.net_credit_points,
            "width_points": structure.width_points, "kind": structure.kind}


def _left(limit, used, reserved):
    return max(ZERO, Decimal(limit) - Decimal(used or 0) - Decimal(reserved or 0))


def calculate(capital, risk_pct, lots, limits, priced=None):
    """Figures for the entered `capital`, `risk_pct` and `lots` against `limits` (see limits_from). `priced(n)` returns
    money_of the trade at n lots; without it only the budgets are worked out. Values are Decimals."""
    entered = Decimal(capital) * Decimal(risk_pct) / 100
    system = Decimal(limits["risk_per_trade_inr"])
    caps = [("your per-trade limit", system), ("what you entered", entered),
            ("what is left of today's loss limit",
             _left(limits["max_daily_loss_inr"], limits["day_loss_used_inr"], limits["open_risk_inr"]))]
    if limits["max_weekly_loss_inr"] is not None:
        caps.append(("what is left of this week's loss limit",
                     _left(limits["max_weekly_loss_inr"], limits["week_loss_used_inr"], limits["open_risk_inr"])))
    system_budget = min(value for name, value in caps if name != "what you entered")
    limited_by, budget = min(caps, key=lambda c: c[1])
    max_lots, open_lots = limits["max_lots_allowed"], limits["open_lots"] or 0
    no_more = []
    if (limits["trades_today"] or 0) >= limits["max_trades_per_day"]:
        no_more.append("the %d trades allowed today are used" % limits["max_trades_per_day"])
    if open_lots >= max_lots:
        no_more.append("a position of %d lot(s) is already open; the ceiling is %d" % (open_lots, max_lots))
    out = {"entered_budget_inr": entered, "system_limit_inr": system, "budget_inr": budget, "limited_by": limited_by,
           "no_new_trade": no_more, "usage_known": limits["day_loss_used_inr"] is not None, "trade": None}
    if priced is None:
        return out
    one, chosen = priced(1), priced(lots)
    permitted = 0
    if not no_more:
        for n in range(1, max_lots - open_lots + 1):
            if priced(n)["max_loss_inr"] <= budget:
                permitted = n
    over = []
    if chosen["max_loss_inr"] > entered:
        over.append("the maximum loss is above the INR %s you entered" % entered.quantize(Decimal("0.01")))
    if chosen["max_loss_inr"] > system_budget:
        over.append("the maximum loss is above the INR %s your limits allow now" % system_budget.quantize(Decimal("0.01")))
    if lots > max_lots - open_lots:
        over.append("%d lot(s) is more than the %d the system allows" % (lots, max(0, max_lots - open_lots)))
    out["trade"] = {"loss_per_lot_inr": one["max_loss_inr"], "permitted_lots": permitted, "lots": lots,
                    "exceeds": over + no_more, **chosen}
    return out
