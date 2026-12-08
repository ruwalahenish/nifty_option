"""The fixed daily analysis: sections A to E, built from one journaled advice record.

A market analysis, B recommended strategy, C trade legs, D risk and reward, E final decision. It adds nothing to the
record it is given: a value that record does not have is None and prints as "not available". Given the time now, a TRADE
whose prices are no longer valid is NO TRADE: an old premium is never shown as something to act on.
"""
import datetime
from decimal import Decimal

TRADE_WORD, NO_TRADE_WORD = "TRADE", "NO TRADE"
POP_TEXT = "not shown: no probability has been validated"


def _zone(zones):
    return zones[0]["strike"] if zones else None


def _expired(advice, now):
    try:
        return now > datetime.datetime.fromisoformat(advice["prices_valid_until"])
    except (KeyError, ValueError, TypeError):
        return True                                       # no stated validity: not usable


def structured(advice, now=None):
    """The five sections as a JSON-safe dict, or None without an advice record. Pass `now` (aware) for anything shown
    as current; leave it out to print a record as it was made."""
    if not advice:
        return None
    direction, expected = advice.get("direction") or {}, advice.get("expected_range") or {}
    chain, trade = advice.get("chain") or {}, advice.get("trade")
    spot, base = expected.get("spot"), expected.get("base_points")
    lower = upper = None
    if spot is not None and base is not None:
        lower, upper = str(Decimal(spot) - Decimal(base)), str(Decimal(spot) + Decimal(base))
    reasons = [r["text"] for r in advice.get("reasons") or []]
    actionable = advice.get("status") == "TRADE" and trade is not None
    expired = actionable and now is not None and _expired(advice, now)
    if expired:
        actionable = False
        reasons = ["The prices of the %s recommendation made at %s have expired. Wait for the next 5-minute check." % (
            advice.get("strategy"), str(advice.get("decision_time"))[11:16])]
    window = advice.get("entry_window") or [None, None]
    invalid = list(direction.get("invalidation") or [])
    if actionable:
        invalid.insert(0, "Exit the trade on %s." % trade["invalidation"])
    return {
        "market": {"direction": direction.get("level"), "confidence": direction.get("confidence"), "nifty": spot,
                   "india_vix": (expected.get("vix") or {}).get("value"), "expected_low": lower, "expected_high": upper,
                   "support": _zone(chain.get("support_zones")), "resistance": _zone(chain.get("resistance_zones")),
                   "condition": advice.get("market"), "data_time": advice.get("data_time")},
        "recommendation": {"strategy": advice.get("strategy") if actionable else "No Trade", "reasons": reasons,
                           "expiry": trade["expiry"] if actionable else None, "analysis_time": advice.get("decision_time"),
                           "entry_from": window[0], "entry_until": window[1],
                           "prices_valid_until": advice.get("prices_valid_until") if actionable else None,
                           "invalid_if": invalid},
        "legs": trade["legs"] if actionable else [],
        "risk_reward": None if not actionable else {
            "net_credit_points": trade["net_credit_points_estimated"], "max_profit_inr": trade["max_profit_net_inr"],
            "max_loss_inr": trade["max_loss_net_inr"], "breakevens": trade["breakevens_at_expiry"],
            "stop": trade["stop"], "target": trade["target"], "costs_inr": trade["transaction_costs_inr"],
            "net_reward_to_risk": trade["net_reward_to_risk"], "probability_of_profit": POP_TEXT,
            "exit_by": trade["time_exit"]},
        "decision": {"verdict": TRADE_WORD if actionable else NO_TRADE_WORD,
                     "waiting": advice.get("status") == "WAITING_CONFIRMATION", "prices_expired": expired,
                     "why": reasons[0] if reasons else None}}


def text(analysis):
    """Printable form of `structured`."""
    if analysis is None:
        return "No analysis has been recorded."

    def say(value):
        return "not available" if value in (None, "", []) else str(value).replace("_", " ")
    m, r, risk, d = analysis["market"], analysis["recommendation"], analysis["risk_reward"], analysis["decision"]
    out = ["A. MARKET", "  Direction: %s (confidence %s)" % (say(m["direction"]), say(m["confidence"])),
           "  NIFTY: %s   India VIX: %s" % (say(m["nifty"]), say(m["india_vix"])),
           "  Expected one-day range: %s to %s" % (say(m["expected_low"]), say(m["expected_high"])),
           "  Support: %s   Resistance: %s" % (say(m["support"]), say(m["resistance"])),
           "  Condition: %s" % say(m["condition"]), "  Data time: %s" % say(m["data_time"]),
           "", "B. STRATEGY: %s" % r["strategy"], "  Analysed at %s; entries from %s to %s; expiry %s" % (
               say(r["analysis_time"]), say(r["entry_from"]), say(r["entry_until"]), say(r["expiry"]))]
    out += ["  - %s" % line for line in r["reasons"]]
    out += ["  Wrong if: %s" % line for line in r["invalid_if"]]
    out += ["", "C. TRADE LEGS"]
    if analysis["legs"]:
        out.append("  %-5s %-9s %-3s %10s %10s %12s %10s %8s" % (
            "", "Strike", "", "Bid", "Ask", "Entry price", "Est. fill", "Qty"))
        out += ["  %-5s %-9s %-3s %10s %10s %12s %10s %8s" % (l["action"], l["strike"], l["type"], l["quoted_bid"],
                l["quoted_ask"], l["limit_price"], l["estimated_fill"], l["quantity"]) for l in analysis["legs"]]
    else:
        out.append("  none")
    out += ["", "D. RISK AND REWARD"]
    if risk:
        out += ["  Net credit (estimated): %s points" % risk["net_credit_points"],
                "  Max profit / max loss after costs: INR %s / INR %s (ratio %s)" % (
                    risk["max_profit_inr"], risk["max_loss_inr"], risk["net_reward_to_risk"]),
                "  Breakeven at expiry: %s" % ", ".join(risk["breakevens"]),
                "  Stop: buy back at %s points (loss INR %s). Target: %s points (profit INR %s). Exit by %s." % (
                    risk["stop"]["buy_back_at_points"], risk["stop"]["loss_inr"], risk["target"]["buy_back_at_points"],
                    risk["target"]["profit_inr"], risk["exit_by"]),
                "  Estimated costs: INR %s. Probability of profit: %s" % (risk["costs_inr"], risk["probability_of_profit"])]
    else:
        out.append("  none")
    out += ["", "E. DECISION: %s%s" % (d["verdict"], " (waiting for confirmation)" if d["waiting"] else ""),
            "  %s" % say(d["why"]), "", "Analysis only: no order is placed. Not financial advice."]
    return "\n".join(out)
