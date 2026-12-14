"""What would the skipped trades have done? PAPER ONLY.

    python -m tools.scoreboard                      every day that has a live journal and a recording
    python -m tools.scoreboard --date 2026-12-14

A SKIPPED TRADE is a setup the market rules found and the advice then refused. Each different one (the same options) is
counted once a day, from the first time it was refused.
SIMPLE TEST: entered at the recorded prices with slippage and costs, left at the loss limit, the profit target or the
closing time, looked at every 5 minutes. The advice book has more exit rules, so its own results can differ.
NOT SCORED: a rule that stops a setup being found at all (trend, momentum, range) leaves nothing to test. The one
exception is "the sold strike must be outside the expected range", which is re-run without that rule.
A few trades prove nothing. Not financial advice.
"""
import argparse
import datetime as dt
import json
import os
import sys
from decimal import Decimal

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

from nifty_core import config as config_mod                        # noqa: E402
from nifty_core import pipeline                                    # noqa: E402
from nifty_core.advisory import trade as trade_table               # noqa: E402
from nifty_core.data.fixture_provider import FixtureProvider       # noqa: E402
from nifty_core.data.models import OptionContract                  # noqa: E402
from nifty_core.errors import NiftyError                           # noqa: E402
from nifty_core.journal import journal as journal_mod              # noqa: E402
from nifty_core.selector import engine as selector_engine          # noqa: E402
from tools.plain_ui import BOARD_FILE, ENDINGS, load_board         # noqa: E402

JOURNAL_DIR = os.path.join(PROJECT, "trader", "journal")
RECORDINGS = os.path.join(PROJECT, "data", "recordings")
ADVICE_CONFIG = os.path.join(PROJECT, "my_advice_config.json")

LIMIT, DIRECTION, NEWS, CLOSE_STRIKE, OTHER = ("Your daily or trade limit", "Against the market direction", "Fresh news",
                                               "Sold strike too close to the price", "Another safety rule")
WHY = {"ADVICE_BOOK_LIMIT": LIMIT, "AGAINST_DIRECTION": DIRECTION, "PRICE_AGAINST_SPREAD": DIRECTION,
       "OPENING_RANGE_BROKEN": DIRECTION, "DIRECTION_UNAVAILABLE": DIRECTION, "NEWS_FLAG": NEWS}


def simulate(provider, ctx, trade, start):
    """(how it ended, net INR) for a trade entered at `start`, or (None, None) when the data ends before it does."""
    cfg = ctx.cfg
    slip = cfg.slippage_points_per_leg
    entry = Decimal(trade["net_credit_points_estimated"])
    stop, target = Decimal(trade["stop"]["buy_back_at_points"]), Decimal(trade["target"]["buy_back_at_points"])
    costs, quantity = Decimal(trade["transaction_costs_inr"]), int(trade["quantity"])
    legs = [(leg["action"], OptionContract("NIFTY", dt.date.fromisoformat(leg["expiry"]), leg["strike"], leg["type"]))
            for leg in trade["legs"]]
    flat_by = cfg.flat_by_ist
    for t in pipeline.tick_times(ctx, start.date()):
        if t <= start:
            continue
        try:
            chain = provider.get_option_chain(as_of=t)
        except NiftyError:
            continue
        if (t - chain.snapshot_time).total_seconds() > cfg.data_stale_after_seconds:
            continue
        quoted, paid = Decimal(0), Decimal(0)                   # to buy the position back: at the quotes, and filled
        for action, contract in legs:
            q = chain.get(contract)
            price = None if q is None else (q.ask if action == "SELL" else q.bid)
            if price is None:
                break
            quoted += price if action == "SELL" else -price
            paid += price + slip if action == "SELL" else -(price - slip)
        else:
            if quoted >= stop:
                ending = "STOP_LOSS"
            elif quoted <= target:
                ending = "PROFIT_TARGET"
            elif t.strftime("%H:%M") >= flat_by:
                ending = "FORCED_FLAT_BY"
            else:
                continue
            return ENDINGS[ending], ((entry - paid) * quantity - costs).quantize(Decimal("0.01"))
    return None, None


def rows_for(records, provider, ctx, label=None):
    """One row for each different trade the advice refused, from a day's journal records."""
    relaxed = ctx._replace(short_outside_range=False)
    rows, seen = [], set()
    for record in records:
        advice = record["payload"]
        if record["kind"] != "ADVICE" or advice.get("status") != "NO_TRADE" or not advice.get("reasons"):
            continue
        t = dt.datetime.fromisoformat(advice["decision_time"])
        code = advice["reasons"][0]["code"]
        if advice.get("strategy"):
            use, why = ctx, WHY.get(code, OTHER)
        elif code == "NO_STRATEGY_QUALIFIES" and ctx.short_outside_range:
            use, why = relaxed, CLOSE_STRIKE
        else:
            continue
        chosen = selector_engine.select_at(provider, use, use.selector_params, t, False, None, label)
        if chosen.outcome != selector_engine.TRADE:
            continue
        if why == CLOSE_STRIKE and selector_engine.select_at(
                provider, ctx, ctx.selector_params, t, False, None, label).outcome == selector_engine.TRADE:
            continue                                     # that rule was not what stopped it: do not blame it
        trade = trade_table.build(chosen, use.cfg)
        if trade is None:
            continue
        key = tuple((leg["action"], leg["contract"]) for leg in trade["legs"])
        if key in seen:
            continue
        seen.add(key)
        ending, net = simulate(provider, use, trade, t)
        rows.append({"time": t.strftime("%H:%M"), "why": why, "ending": ending,
                     "net_inr": None if net is None else str(net),
                     "trade": ", ".join("%s %s %s" % ("sold" if leg["action"] == "SELL" else "bought", leg["strike"],
                                                      "Call" if leg["type"] == "CE" else "Put")
                                       for leg in sorted(trade["legs"], key=lambda leg: leg["action"] != "SELL"))})
    return rows


def load_context():
    cfg = config_mod.load_config(ADVICE_CONFIG)
    return pipeline.load_context(cfg, cfg.data_mode, "advisory")


def update(day, journal_dir=JOURNAL_DIR, day_dir=None, ctx=None):
    """Work out one day and keep it in trader/history/scoreboard.json. Returns the rows, or None when the day has no
    advice to score."""
    from nifty_live import live_run                              # here: live_run calls this module at the close
    path = os.path.join(journal_dir, "live_%s.jsonl" % day.isoformat())
    records = journal_mod.read_records(path)
    if not any(r["kind"] == "ADVICE" for r in records):
        return None
    ctx = ctx or load_context()
    try:
        scenario = live_run.scenario_from_recording(day_dir or os.path.join(RECORDINGS, day.isoformat()), day, ctx)
    except SystemExit as e:                    # the CSV reader exits on a missing or bad file: not fatal here
        raise ValueError(str(e))
    rows = rows_for(records, FixtureProvider(scenario), ctx, scenario.data_label)
    history_dir = os.path.join(os.path.dirname(os.path.abspath(journal_dir)), "history")
    board = load_board(history_dir)
    board["days"][day.isoformat()] = rows
    os.makedirs(history_dir, exist_ok=True)
    target = os.path.join(history_dir, BOARD_FILE)
    with open(target + ".tmp", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(board, fh, indent=1)
    os.replace(target + ".tmp", target)
    return rows


def describe(day, rows):
    out = ["%s: %d different trade(s) skipped" % (day, len(rows))]
    for r in rows:
        result = "not finished yet" if r["net_inr"] is None else "INR %s (%s)" % (r["net_inr"], r["ending"])
        out.append("  %s  %-44s %-36s %s" % (r["time"], r["trade"], r["why"], result))
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m tools.scoreboard", description="What would the skipped trades have done?")
    p.add_argument("--date", default=None, help="YYYY-MM-DD (default: every day with a journal and a recording)")
    p.add_argument("--journal-dir", default=JOURNAL_DIR)
    p.add_argument("--recordings", default=RECORDINGS)
    a = p.parse_args(argv)
    if a.date:
        days = [a.date]
    else:
        names = os.listdir(a.journal_dir) if os.path.isdir(a.journal_dir) else []
        days = sorted(n[5:-6] for n in names if n.startswith("live_") and n.endswith(".jsonl"))
    ctx = load_context()
    for text in days:
        try:
            day = dt.date.fromisoformat(text)
            rows = update(day, a.journal_dir, os.path.join(a.recordings, text), ctx)
        except (NiftyError, OSError, ValueError, KeyError) as e:
            print("%s: could not be worked out (%s)" % (text, e))
            continue
        print("%s: no advice to score" % text if rows is None else describe(text, rows))
    print("Simple test on recorded prices with pretend money. A few days prove nothing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
