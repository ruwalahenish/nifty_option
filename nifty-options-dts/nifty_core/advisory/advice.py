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
from ..data.models import OptionContract
from ..errors import NiftyError
from ..instruments.leg import BUY, SELL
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
    votes = dict((f["key"], f["vote"]) for f in direction.get("factors", ()))
    if lean:                                         # the two price-side indicators must not both be against the spread
        opposite = -1 if lean == "BULL" else 1
        if votes.get("vwap") == opposite and votes.get("ema") == opposite:
            return "PRICE_AGAINST_SPREAD", "%s: the future is on the wrong side of its VWAP and price is on the wrong side " \
                "of its rising or falling EMA 20" % selector_engine.KIND_TITLES[kind]
    elif votes.get("opening_range") in (1, -1):      # a condor wants a range, and a confirmed breakout says there is none
        return "OPENING_RANGE_BROKEN", "Iron Condor: price has broken out of the opening range on volume, so this is not a " \
            "range day"
    return None


def smallest_spread(chain, ctx, t, reach=600):
    """The credit structure with the smallest worst case in the chain, ignoring every market rule except how far the short
    options must be from the spot (the selector's own minimum: a near or in-the-money short has a small worst case only
    because it all but surely reaches it): a floor under what a one-strike-wide bull put, bear call or iron condor could
    risk now (sell at the bid, buy at the ask, costs and slippage included). It says whether the risk limit can be met at
    all by the structures this system offers. {"risk_inr", ...} or None when nothing can be priced."""
    day, mode = t.date(), ctx.data_mode
    try:
        interval = Decimal(str(ctx.specs.strike_interval(day, mode).value))
    except NiftyError:
        return None
    expiries = [e for e in chain.expiries() if (e - day).days >= ctx.strategy_params.min_days_to_expiry]
    if not expiries:
        return None
    expiry, lots = expiries[0], ctx.strategy_params.candidate_lots
    spot = chain.spot
    spread_gap = spot * Decimal(str(ctx.selector_params.credit_short_distance_pct)) / 100
    condor_gap = spot * Decimal(str(ctx.selector_params.condor_short_distance_pct)) / 100

    def build(kind, pairs):
        legs = [structures.priced_leg(chain, OptionContract("NIFTY", expiry, strike, option), side, lots, ctx.specs, mode)
                for strike, option, side in pairs]
        built = structures.CreditStructure.create(kind, legs, ctx.specs, day, mode)
        risk, _ = built.defined_risk_inr(ctx.cost_engine, ctx.cfg.slippage_points_per_leg, day)
        return built, risk

    sides = {structures.KIND_BULL_PUT: [], structures.KIND_BEAR_CALL: []}
    for strike in sorted({q.contract.strike for q in chain.for_expiry(expiry)}):
        if abs(strike - chain.spot) > reach:
            continue
        for kind, option, step in ((structures.KIND_BULL_PUT, "PE", -interval), (structures.KIND_BEAR_CALL, "CE", interval)):
            if (strike > spot - spread_gap) if option == "PE" else (strike < spot + spread_gap):
                continue                                   # the short must be as far out as the selector requires
            try:
                built, risk = build(kind, [(strike, option, SELL), (strike + step, option, BUY)])
            except NiftyError:
                continue
            if built.net_credit_points > 0:
                sides[kind].append((risk, built, strike, step))
    found = [(risk, selector_engine.KIND_TITLES[kind], "%s / %s" % (strike, strike + step), built.net_credit_points)
             for kind, rows in sides.items() for risk, built, strike, step in rows]
    best_puts = sorted((r for r in sides[structures.KIND_BULL_PUT] if r[2] <= spot - condor_gap),
                       key=lambda r: -r[1].net_credit_points)[:4]
    best_calls = sorted((r for r in sides[structures.KIND_BEAR_CALL] if r[2] >= spot + condor_gap),
                        key=lambda r: -r[1].net_credit_points)[:4]
    for _, put, put_strike, put_step in best_puts:
        for _, call, call_strike, call_step in best_calls:
            try:
                built, risk = build(structures.KIND_IRON_CONDOR, [
                    (call_strike, "CE", SELL), (call_strike + call_step, "CE", BUY),
                    (put_strike, "PE", SELL), (put_strike + put_step, "PE", BUY)])
            except NiftyError:
                continue
            found.append((risk, selector_engine.KIND_TITLES[structures.KIND_IRON_CONDOR],
                          "%s / %s and %s / %s" % (put_strike, put_strike + put_step, call_strike, call_strike + call_step),
                          built.net_credit_points))
    if not found:
        return None
    risk, title, strikes, credit = min(found, key=lambda r: r[0])
    return {"risk_inr": _money(risk), "strategy": title, "strikes": strikes, "expiry": expiry.isoformat(),
            "credit_points": str(credit)}


def news_veto(direction):
    """(code, text) while a high-importance headline is fresh, else None. Headlines are not scored: this only waits."""
    flags = direction.get("news_flags") or ()
    if not flags:
        return None
    return "NEWS_FLAG", "a high-importance headline came out in the last half hour: %s (%s). Read it and wait; headlines " \
        "are not scored" % (flags[0]["heading"], flags[0]["published"][11:16])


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
                  "smallest_spread": None,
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

    def _floor(self, t):
        try:
            chain = self.provider.get_option_chain(as_of=t)
        except NiftyError:
            return None
        return smallest_spread(chain, self.ctx, t)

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
                  "data_time": None if chain is None else chain["as_of"], "smallest_spread": self._floor(t),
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
        veto = (direction_veto(kind, direction) or news_veto(direction)) if ctx.advice_direction_rule else None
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
