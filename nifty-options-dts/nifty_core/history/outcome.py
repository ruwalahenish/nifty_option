"""One row of history: what the system said on a day, and what then happened. Pure: it is handed the records.

    reading      the first LIVE direction reading at or after 09:45 that could be judged. Fixed in advance so a day cannot
                 be scored with whichever reading turned out best.
    direction    CORRECT or WRONG: bullish needs a close more than flat_day_pct above the reading's price, bearish the
                 same below, neutral a close within it. Judged only for a complete day.
    range        which band held the largest move from the reading's price, either way, up to the close
    books        the advice book (recommendations followed at your limits) and the paper shadow book, both SIMULATED
    refused      shadow-book entries made while the advice said no, with their result: what following the rules gave up,
                 or avoided
A few days prove nothing; the counts are kept so that many days can.
"""
import datetime
from decimal import Decimal

from ..direction import engine as direction_engine

READING_FROM = datetime.time(9, 45)
CHECKS_FROM, CHECKS_TO = datetime.time(9, 45), datetime.time(15, 15)    # the 5-minute checks a watched day must have
EXPECTED_CHECKS = 67
UNUSABLE = "DATA_NOT_USABLE"
DAY_COMPLETE_FROM = datetime.time(15, 25)          # the last candle must end at or after this
UP, DOWN, FLAT = "UP", "DOWN", "FLAT"
CORRECT, WRONG = "CORRECT", "WRONG"
BANDS = (("conservative_points", "WITHIN_CONSERVATIVE"), ("base_points", "WITHIN_BASE"), ("wide_points", "WITHIN_WIDE"))
BEYOND = "BEYOND_WIDE"


def _when(text):
    return datetime.datetime.fromisoformat(text)


def _money(x):
    return None if x is None else str(Decimal(x).quantize(Decimal("0.01")))


def _reading(advice):
    for record in advice:
        direction, expected = record.get("direction") or {}, record.get("expected_range") or {}
        if (_when(record["decision_time"]).time() >= READING_FROM and direction.get("stage") == direction_engine.LIVE
                and direction.get("level") not in (None, direction_engine.UNAVAILABLE) and expected.get("spot")):
            return {"time": record["decision_time"], "level": direction["level"], "score": direction.get("score"),
                    "confidence": direction.get("confidence"), "spot": expected["spot"],
                    "conservative_points": expected.get("conservative_points"),
                    "base_points": expected.get("base_points"), "wide_points": expected.get("wide_points")}
    return None


def _actual(candles, reading, flat_pct):
    """(actual movement, direction outcome, range band). Candles are the day's completed 5-minute candles."""
    if not candles:
        return None, None, None
    actual = {"open": str(candles[0].open), "high": str(max(c.high for c in candles)),
              "low": str(min(c.low for c in candles)), "close": str(candles[-1].close),
              "complete": candles[-1].end.time() >= DAY_COMPLETE_FROM, "move_points": None, "move_pct": None,
              "largest_move_points": None}
    if reading is None:
        return actual, None, None
    spot = Decimal(reading["spot"])
    after = [c for c in candles if c.start >= _when(reading["time"])]
    if not after:
        return actual, None, None
    move = candles[-1].close - spot
    largest = max(max(c.high for c in after) - spot, spot - min(c.low for c in after), Decimal(0))
    pct = move / spot * 100
    actual.update(move_points=str(move), move_pct=str(pct.quantize(Decimal("0.01"))), largest_move_points=str(largest))
    if not actual["complete"]:
        return actual, None, None
    went = UP if pct > flat_pct else DOWN if pct < -flat_pct else FLAT
    band = None
    if reading.get("base_points") is not None:
        band = next((name for key, name in BANDS if reading.get(key) is not None and largest <= Decimal(reading[key])),
                    BEYOND)
    return actual, went, band


def _verdict(level, went):
    if level is None or went is None:
        return None
    expected = UP if level in (direction_engine.BULLISH, direction_engine.STRONG_BULLISH) else (
        DOWN if level in (direction_engine.BEARISH, direction_engine.STRONG_BEARISH) else FLAT)
    return CORRECT if went == expected else WRONG


def _coverage(advice):
    """How much of the day was watched: the 5-minute checks from 09:45 to 15:15 that had usable data, each counted once."""
    usable = set()
    for r in advice:
        t = _when(r["decision_time"])
        slot = datetime.time(t.hour, t.minute - t.minute % 5)
        reasons = r.get("reasons") or []
        if CHECKS_FROM <= slot <= CHECKS_TO and not (reasons and reasons[0].get("code") == UNUSABLE):
            usable.add(slot)
    return {"first_check": advice[0]["decision_time"] if advice else None,
            "last_check": advice[-1]["decision_time"] if advice else None,
            "usable_checks": len(usable), "expected_checks": EXPECTED_CHECKS}


def _advice_summary(advice):
    trades = [r for r in advice if r.get("status") == "TRADE" and r.get("trade")]
    why_not = {}
    for r in advice:
        if r.get("status") == "NO_TRADE" and r.get("reasons"):
            code = r["reasons"][0]["code"]
            why_not[code] = why_not.get(code, 0) + 1
    first = None
    if trades:
        r = trades[0]
        t = r["trade"]
        first = {"time": r["decision_time"], "strategy": t["strategy"], "expiry": t["expiry"], "quantity": t["quantity"],
                 "legs": [{"action": l["action"], "strike": l["strike"], "type": l["type"],
                           "limit_price": l["limit_price"]} for l in t["legs"]],
                 "net_credit_points": t["net_credit_points_estimated"], "max_loss_inr": t["max_loss_net_inr"],
                 "why": [x["text"] for x in r.get("reasons") or []][:3]}
    return {"checks": len(advice), "trade_checks": len(trades), "first_trade": first,
            "no_trade_reasons": dict(sorted(why_not.items(), key=lambda kv: -kv[1])), "coverage": _coverage(advice)}


def _book(trades):
    out = [{"opened_at": t["opened_at"], "exit_reason": t["exit_reason"], "net_pnl_inr": t["net"],
            "administrative": bool(t.get("administrative")),
            "legs": [{"contract": l["contract"], "side": l["side"], "entry": l["entry"]} for l in t["legs"]]}
           for t in trades]
    return {"trades": out, "net_pnl_inr": _money(sum((Decimal(t["net"]) for t in trades), Decimal(0)))}


def _refused(advice, paper_trades):
    """Shadow-book entries made while the latest advice at that moment was not TRADE."""
    out = []
    for trade in paper_trades:
        opened = _when(trade["opened_at"])
        before = [r for r in advice if _when(r["decision_time"]) <= opened]
        if before and before[-1].get("status") != "TRADE":
            reasons = before[-1].get("reasons") or []
            if reasons and reasons[0].get("code") == "ADVICE_BOOK_LIMIT":     # no room left, not a refusal of the setup
                continue
            out.append({"opened_at": trade["opened_at"], "net_pnl_inr": trade["net"],
                        "exit_reason": trade.get("exit_reason"), "administrative": bool(trade.get("administrative")),
                        "advice_code": reasons[0].get("code") if reasons else None,
                        "advice_said": reasons[0]["text"] if reasons else before[-1].get("status")})
    return out


def fill_result(fills, cost_engine):
    """The user's own fills of one day. P&L only when every contract was bought and sold in equal quantity."""
    from ..costs.models import LegExecution
    if not fills:
        return None
    net_qty, cash = {}, Decimal(0)
    for f in fills:
        sign = 1 if f["side"] == "BUY" else -1
        net_qty[f["contract"]] = net_qty.get(f["contract"], 0) + sign * int(f["quantity"])
        cash -= sign * Decimal(f["price"]) * int(f["quantity"])
    open_contracts = sorted(c for c, q in net_qty.items() if q)
    out = {"fills": fills, "open_contracts": open_contracts, "gross_pnl_inr": None, "costs_inr": None, "net_pnl_inr": None}
    if open_contracts:
        return out
    executions = [LegExecution("fill%d" % i, f["side"], Decimal(f["price"]), int(f["quantity"]),
                               datetime.date.fromisoformat(f["date"])) for i, f in enumerate(fills)]
    costs = cost_engine.entry_costs(executions).total
    out.update(gross_pnl_inr=_money(cash), costs_inr=_money(costs), net_pnl_inr=_money(cash - costs))
    return out


def build(day, advice, candles, paper_trades, book_trades, flat_pct, fills=None, assumptions=None):
    """The day's row as a JSON-safe dict. `advice`: ADVICE payloads in order; `candles`: the day's completed candles;
    `paper_trades` and `book_trades`: pipeline.restore_trades of the two journals; `fills`: fill_result or None;
    `assumptions`: the slippage and limits each book ran with, as its journal recorded them."""
    advice = sorted(advice, key=lambda r: r["decision_time"])
    reading = _reading(advice)
    actual, went, band = _actual(candles, reading, flat_pct)
    return {"day": day.isoformat(), "reading": reading, "actual": actual,
            "direction_result": _verdict(None if reading is None else reading["level"], went), "market_went": went,
            "range_result": band, "advice": _advice_summary(advice), "advice_book": _book(book_trades),
            "paper_book": _book(paper_trades), "refused_by_advice": _refused(advice, paper_trades), "your_fills": fills,
            "assumptions": assumptions or {}}


def totals(rows):
    """Counts over many days. Never a rate without its count."""
    judged = [r for r in rows if r.get("direction_result")]
    ranged = [r for r in rows if r.get("range_result")]
    return {"days": len(rows), "direction_judged": len(judged),
            "direction_correct": sum(1 for r in judged if r["direction_result"] == CORRECT),
            "range_judged": len(ranged),
            "within_base_range": sum(1 for r in ranged if r["range_result"] in ("WITHIN_CONSERVATIVE", "WITHIN_BASE")),
            "days_with_a_recommendation": sum(1 for r in rows if r["advice"]["trade_checks"]),
            "advice_book_net_inr": _money(sum((Decimal(r["advice_book"]["net_pnl_inr"]) for r in rows), Decimal(0))),
            "paper_book_net_inr": _money(sum((Decimal(r["paper_book"]["net_pnl_inr"]) for r in rows), Decimal(0)))}
