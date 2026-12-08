"""A recommendation at the user's REAL limits: TRADE, WAITING_CONFIRMATION or NO_TRADE. It never enters anything.

The paper book (nifty_core.pipeline) may run at a higher per-trade limit so that there are trades to learn from (a
"shadow book"). This module asks the same selector and the same risk engine the question that matters for real money:
does anything fit MY limits? When nothing does, it says how much risk the cheapest qualifying structure needed. The limit
is never raised to make a trade fit.

* Prices are executable ones (sell at the bid, buy at the ask) and expire after data_stale_after_seconds.
* The day's and week's limits are applied to the advice book, which follows this card, as if its trades were yours.
  It knows nothing about orders you place yourself.
PAPER analysis only. Not financial advice, and no order is placed.
"""
import datetime
from decimal import Decimal

from ..chain import analysis as chain_analysis
from ..direction import engine as direction_engine
from ..risk import engine as risk_engine
from ..risk import ledger as ledger_mod
from ..selector import engine as selector_engine
from ..selector import structures
from . import scorecard
from . import trade as trade_table

TRADE, WAITING, NO_TRADE = "TRADE", "WAITING_CONFIRMATION", "NO_TRADE"
NOTE = ("Recommendation only: no order is placed. Check the bid and ask in your broker app before acting, and enter the "
        "bought legs first. The daily and weekly limits are counted on the simulated advice book, not on your account, so "
        "keep your own count of what you lose. Not financial advice.")


def _money(x):
    return None if x is None else str(Decimal(x).quantize(Decimal("0.01")))


def _reason(code, text):
    return {"code": code, "text": text}


def direction_veto(kind, direction):
    """(code, text) when the market direction forbids this structure, else None. It can only block, never create."""
    level = direction["level"]
    if level == direction_engine.UNAVAILABLE:
        return "DIRECTION_UNAVAILABLE", "the market direction cannot be judged: %s" % "; ".join(direction["unavailable"])
    lean = {structures.KIND_BULL_PUT: "BULL", structures.KIND_BEAR_CALL: "BEAR"}.get(kind)
    if direction_engine.against(lean, level):
        return "AGAINST_DIRECTION", "%s goes against the market direction, which is %s (score %s)" % (
            selector_engine.KIND_TITLES[kind], level.replace("_", " ").lower(), direction["score"])
    return None


class Advisor(object):
    """One day's advice. `ctx` carries the real limits in ctx.cfg. A pick must repeat at consecutive slots before it is
    recommended, exactly as in the paper book."""

    def __init__(self, provider, day, ctx, kill_dir):
        if ctx.selector_params is None:
            raise ValueError("advice needs a selector profile (adaptive or advisory)")
        self.provider, self.day, self.ctx, self.kill_dir = provider, day, ctx, kill_dir
        self._pick, self._count = None, 0
        self.account = None     # set when a book follows this advice: () -> (its DayLedger, week's loss before today)

    def _record(self, t, status, reasons, **more):
        cfg = self.ctx.cfg
        record = {"decision_time": t.isoformat(), "status": status, "reasons": reasons, "market": None,
                  "strategy": None, "confidence": None, "setup": None, "trigger": None, "exit_rules": None,
                  "cheapest_setup_risk_inr": None, "worst_case_inr": None, "prices_valid_until": None, "note": NOTE,
                  "expected_range": None, "short_strikes_must_be_outside_range": bool(self.ctx.short_outside_range),
                  "chain": None, "direction": None, "scorecard": None, "trade": None, "data_time": None,
                  "entry_window": [cfg.entry_window_start_ist, min(cfg.entry_window_end_ist,
                                                                   self.ctx.selector_params.latest_entry_credit_ist)],
                  "direction_must_agree": bool(self.ctx.advice_direction_rule),
                  "limits": {"account_capital_inr": str(cfg.account_capital_inr),
                             "risk_per_trade_inr": _money(cfg.risk_per_trade_inr),
                             "max_daily_loss_inr": _money(cfg.max_daily_loss_inr),
                             "max_weekly_loss_inr": _money(cfg.max_weekly_loss_inr)}}
        record.update(more)
        scorecard.decide(record["scorecard"], record.pop("selected", None), status, reasons)
        return record

    def _risk(self, candidate, ledger, t, week_before):
        ctx = self.ctx
        return risk_engine.evaluate(candidate, ledger, t, ctx.cfg, ctx.cost_engine, ctx.specs, ctx.calendar,
                                    self.kill_dir, week_before)

    def at(self, t, skip_reason=None):
        """The advice as of time t, JSON-safe. `skip_reason`: the data of this slot may not be used."""
        if skip_reason is not None:
            self._pick, self._count = None, 0
            return self._record(t, NO_TRADE, [_reason("DATA_NOT_USABLE", skip_reason)])
        ctx, p = self.ctx, self.ctx.selector_params
        label = getattr(getattr(self.provider, "scenario", None), "data_label", None)
        sel = selector_engine.select_at(self.provider, ctx, p, t, False, self.kill_dir, label)
        cheapest = [e.cheapest_risk_inr for e in sel.evaluations if e.cheapest_risk_inr is not None]
        cheapest = min(cheapest) if cheapest else None
        chain = chain_analysis.at(self.provider, ctx, t)
        direction = direction_engine.at(self.provider, ctx, t)
        events = [e for e in self.provider.get_event_calendar(t.date())
                  if (e.when.date() if isinstance(e.when, datetime.datetime) else e.when) == t.date()]
        common = {"market": sel.analysis.summary if sel.analysis is not None else None,
                  "cheapest_setup_risk_inr": _money(cheapest), "expected_range": sel.expected_range,
                  "chain": chain_analysis.summary(chain), "direction": direction_engine.summary(direction),
                  "data_time": None if chain is None else chain["as_of"],
                  "scorecard": scorecard.build(sel, direction, chain, ctx, events)}
        if sel.outcome != selector_engine.TRADE:
            self._pick, self._count = None, 0
            reasons = [_reason(r.code, r.text) for r in sel.reasons]
            if cheapest is not None and cheapest > ctx.cfg.risk_per_trade_inr:
                reasons.insert(0, _reason("NEEDS_MORE_RISK", (
                    "the cheapest structure that passes the market and price rules risks INR %s (worst case with costs and "
                    "slippage); your limit is INR %s" % (_money(cheapest), _money(ctx.cfg.risk_per_trade_inr)))))
            return self._record(t, NO_TRADE, reasons, **common)
        candidate = sel.candidate
        kind = candidate.strategy_type
        self._count = self._count + 1 if kind == self._pick else 1
        self._pick = kind
        common.update(strategy=selector_engine.KIND_TITLES[kind], confidence=sel.confidence, selected=sel.selected)
        veto = direction_veto(kind, direction) if ctx.advice_direction_rule else None
        if veto is not None:                                 # it can only turn a TRADE into NO TRADE
            return self._record(t, NO_TRADE, [_reason(*veto)], **common)
        decision = self._risk(candidate, ledger_mod.DayLedger(self.day, ctx.cfg.account_capital_inr), t, Decimal(0))
        if decision.outcome != risk_engine.APPROVED:
            return self._record(t, NO_TRADE, [_reason(r.code, r.text) for r in decision.reasons], **common)
        if self.account is not None:                         # the setup fits; does the day or week still have room?
            ledger, week_before = self.account()
            decision = self._risk(candidate, ledger, t, week_before)
            if decision.outcome != risk_engine.APPROVED:
                said = [_reason("ADVICE_BOOK_LIMIT", "your limits leave no room: the advice book, which follows this "
                                "card and is counted as your trading, has %d trade(s) today, %d still open" % (
                                    len(ledger.positions), len(ledger.open_positions())))]
                return self._record(t, NO_TRADE, said + [_reason(r.code, r.text) for r in decision.reasons], **common)
        if self._count < p.entry_confirmations:
            return self._record(t, WAITING, [_reason("AWAITING_CONFIRMATION", (
                "it must stay the pick at %d consecutive 5-minute checks (%d so far)" % (
                    p.entry_confirmations, self._count)))], **common)
        until = t + datetime.timedelta(seconds=ctx.cfg.data_stale_after_seconds)
        return self._record(t, TRADE, [_reason("WHY", line) for line in sel.why], setup=sel.setup,
                            trigger=list(sel.trigger), exit_rules=sel.exit_rules, prices_valid_until=until.isoformat(),
                            worst_case_inr=_money(decision.calculation["total_defined_risk_inr"]),
                            trade=trade_table.build(sel, ctx.cfg), **common)
