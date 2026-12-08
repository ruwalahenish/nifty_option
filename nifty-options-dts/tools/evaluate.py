"""Backtest the advice on recorded days: the live session's own code, replayed day by day, then measured.

    python -m tools.evaluate                        every complete day in data/recordings
    python -m tools.evaluate --slippage 2           the same with 2 points of slippage on every leg
    python -m tools.evaluate --train 20 --test 5    walk-forward window sizes, in days

WHAT IS REPLAYED  Each day runs through the same session as live: the advice, the advice book (your limits) and the
paper shadow book. Entries and exits are SIMULATED and automatic. Fills are at the recorded bid (sell) and ask (buy)
plus slippage, with brokerage and taxes. Each decision sees only data recorded up to that moment.
RULE STUDY  The direction and range rules were chosen by judgement. Their variants are compared, and walked forward,
at the PAPER limit: at a small real limit the advice rarely trades at all, so there would be nothing to compare. This
changes no limit of yours.
LIMITS  A day whose recording starts after 10:00 or ends before 15:25 is left out. A position the data could not close
is counted as a full loss. Scheduled events are applied only when config/market/events.json lists them. The week's loss
limit carries across days. Past results do not predict future results. PAPER ONLY. Not financial advice.

For a ticket-by-ticket replay that enters only what you approve, use tools/backtest.py.
"""
import argparse
import datetime as dt
import json
import os
import sys
from decimal import Decimal, InvalidOperation

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from nifty_core import config as config_mod                        # noqa: E402
from nifty_core import pipeline                                    # noqa: E402
from nifty_core.backtest import metrics                            # noqa: E402
from nifty_core.chain import analysis as chain_analysis            # noqa: E402
from nifty_core.data.fixture_provider import load_scenario_file, parse_scenario   # noqa: E402
from nifty_core.errors import NiftyError                           # noqa: E402
from nifty_core.history import outcome                             # noqa: E402
from nifty_core.journal import journal as journal_mod              # noqa: E402
from nifty_core.journal import report as report_mod                # noqa: E402
from nifty_core.live_session import LiveSession                    # noqa: E402
from nifty_core.market import events as events_mod                 # noqa: E402
from nifty_core.market.expiry import is_expiry_day                 # noqa: E402
from nifty_core.positions import manager as manager_mod            # noqa: E402
from tools import csv_to_scenario                                  # noqa: E402
from tools import history as history_tool                          # noqa: E402

RECORDINGS = os.path.join(PROJECT, "data", "recordings")
OUT_DIR = os.path.join(PROJECT, "trader", "backtest")
LATEST_START = dt.time(10, 0)
UNCLOSED = "UNCLOSED_COUNTED_AS_FULL_LOSS"
# rule variants of the advice, the configured one first. They exist to test the two rules that were chosen by judgement.
VARIANTS = (("as configured", {}),
            ("without the direction rule", {"advice_direction_rule": False}),
            ("without the range rule", {"advice_short_outside_range": False}),
            ("without either rule", {"advice_direction_rule": False, "advice_short_outside_range": False}))
CONDITION_TITLES = (("strategy", "By strategy"), ("trend", "Trending or sideways"), ("volatility", "Volatility"),
                    ("gap", "Opening gap"), ("expiry", "Expiry day"))


def thin(chains, times):
    """Only the snapshots a replay can read: the newest at or before each check, plus the day's comparison snapshot.
    A day recorded every few seconds holds thousands; the checks are five minutes apart."""
    stamped = [(dt.datetime.fromisoformat(c["snapshot_time"]), c) for c in chains]
    if not stamped:
        return []
    keep = {0, len(stamped) - 1}
    settled = [i for i, (at, _) in enumerate(stamped) if at.time() >= chain_analysis.BASELINE_FROM]
    keep.update(settled[:1])
    i = -1
    for now in sorted(times):
        while i + 1 < len(stamped) and stamped[i + 1][0] <= now:
            i += 1
        if i >= 0:
            keep.add(i)
    return [stamped[k][1] for k in sorted(keep)]


def recorded_scenario(folder, day, ctx, events):
    """The recording in `folder` as a scenario, with the listed events of that day."""
    def path(name):
        return os.path.join(folder, name)
    doc = csv_to_scenario.build(day.isoformat(), "recorded_%s" % day, path("candles.csv"), path("chain.csv"),
                                context_path=path("context.csv"), daily_path=path("daily.csv"),
                                future_path=path("future_candles.csv"), premarket_path=path("premarket.json"))
    doc["chains"] = thin(doc["chains"], pipeline.tick_times(ctx, day))
    doc["events"] = [e for e in events_mod.scenario_events(events, day)
                     if not e["name"].startswith(events_mod.UNKNOWN)]
    return parse_scenario(doc, ctx.specs, ctx.calendar, ctx.data_mode)


def incomplete(scenario):
    """Why this day cannot be judged, or None."""
    if not scenario.chains or not scenario.candles:
        return "no option-chain snapshots or candles"
    first = min(c.snapshot_time for c in scenario.chains)
    if first.time() > LATEST_START:
        return "the recording starts at %s, after %s" % (first.strftime("%H:%M"), LATEST_START.strftime("%H:%M"))
    last = scenario.candles[-1].end
    if last.time() < outcome.DAY_COMPLETE_FROM:
        return "the recording ends at %s, before %s" % (last.strftime("%H:%M"),
                                                        outcome.DAY_COMPLETE_FROM.strftime("%H:%M"))
    return None


def load_days(ctx, recordings, scenario_files, include_incomplete, events):
    """([(scenario, recording folder or None)] in date order, [(name, why it was left out)])."""
    found, skipped = {}, []
    sources = [(path, None) for path in scenario_files]
    if not scenario_files and os.path.isdir(recordings):
        sources = [(os.path.join(recordings, n), n) for n in sorted(os.listdir(recordings))
                   if os.path.isdir(os.path.join(recordings, n))]
    for path, name in sources:
        label = name or os.path.basename(path)
        try:
            if name is None:
                scenario, folder = load_scenario_file(path, ctx.specs, ctx.calendar, ctx.data_mode), None
            else:
                date = dt.date.fromisoformat(name)
                absent = [f for f in ("candles.csv", "chain.csv") if not os.path.isfile(os.path.join(path, f))]
                if absent:                       # for example a folder holding only a pre-market snapshot
                    skipped.append((label, "nothing recorded: no %s" % " or ".join(absent)))
                    continue
                scenario, folder = recorded_scenario(path, date, ctx, events), path
            if (scenario.data_label == "FIXTURE_SYNTHETIC") != (ctx.data_mode == "fixture"):
                raise NiftyError("labelled %s but the config data_mode is %r" % (scenario.data_label, ctx.data_mode))
            why = incomplete(scenario)
            if why and not include_incomplete:
                skipped.append((label, why))
            elif scenario.day in found:
                skipped.append((label, "a second file for %s" % scenario.day))
            else:
                found[scenario.day] = (scenario, folder)
        except (NiftyError, OSError, ValueError, KeyError, SystemExit) as e:   # the converter exits on a bad file
            skipped.append((label, str(e)))
    return [found[day] for day in sorted(found)], skipped


def trades_of(runner, day):
    """The runner's simulated trades. One still open at the end counts as the loss of its whole defined risk."""
    out = []
    for p in runner.pm.positions():
        report = runner.pm.pnl_report(p.position_id)
        risk = report["estimated_at_approval"]["approved_total_defined_risk_inr"]
        if p.state == manager_mod.CLOSED:
            gross, net = Decimal(report["gross_pnl_inr"]), Decimal(report["net_realized_pnl_inr"])
            closed_at, why = p.closed_at, p.exit_reason          # the manager keeps it as ISO text
        else:
            gross, net = -Decimal(risk), -Decimal(risk)
            closed_at, why = day.isoformat() + "T23:59:00+05:30", UNCLOSED
        out.append({"day": day.isoformat(), "strategy": p.strategy_type, "entry_time": p.entry_time.isoformat(),
                    "closed_at": closed_at, "exit_reason": why, "lots": p.lots, "risk_inr": risk,
                    "gross_inr": str(gross), "costs_inr": str(gross - net), "net_inr": str(net)})
    return out


class _Week(object):
    """Net losses of the current ISO week, per book, so the weekly limit works across replayed days."""

    def __init__(self):
        self.key, self.net = None, {}

    def before(self, day, book):
        key = day.isocalendar()[:2]
        if key != self.key:
            self.key, self.net = key, {}
        return max(Decimal(0), -self.net.get(book, Decimal(0)))

    def add(self, book, trades):
        self.net[book] = self.net.get(book, Decimal(0)) + sum((Decimal(t["net_inr"]) for t in trades), Decimal(0))


def replay(days, ctx, advice_cfg, work_dir):
    """Every day through a LiveSession. Returns {"advice": trades, "shadow": trades, "rows": history rows}."""
    journals, kill = os.path.join(work_dir, "journal"), os.path.join(work_dir, "kill")
    week, out = _Week(), {"advice": [], "shadow": [], "rows": []}
    for scenario, folder in days:
        day = scenario.day
        source = journal_mod.data_source_for_label(scenario.data_label)

        def journal(prefix):
            return journal_mod.Journal(os.path.join(journals, "%s_%s.jsonl" % (prefix, day.isoformat())), source,
                                       "bt-%s-%s" % (prefix, day.isoformat()))
        session = LiveSession(ctx, kill, journal("live"), day, auto_entry=True, advice_cfg=advice_cfg,
                              prior_week_loss=week.before(day, "shadow"), book_journal=journal("advicebook"),
                              book_week_loss=week.before(day, "advice"))
        end = max(c.snapshot_time for c in scenario.chains) + dt.timedelta(minutes=pipeline.TICK_MINUTES)
        last = None
        for now in pipeline.tick_times(ctx, day):
            if now > end:
                break
            session.step(now, scenario)
            last = now
        if last is None:
            continue
        session.finish(last)
        for name, runner in (("shadow", session.runner), ("advice", session.book)):
            if runner is not None:
                trades = trades_of(runner, day)
                out[name] += trades
                week.add(name, trades)
        row = history_tool.build_day(day, journals, history_dir=os.path.join(work_dir, "history"), ctx=ctx,
                                     day_dir=folder or os.path.join(work_dir, "no_recording"))
        if row:
            out["rows"].append(row)
    return out


def conditions_of(days, ctx):
    out, previous = {}, None
    for scenario, _ in days:
        context, day = scenario.context, scenario.day
        before = [d for d in (context.daily if context else ()) if d.date < day]
        close = before[-1].close if before else None
        if close is None and previous is not None and ctx.calendar.next_trading_day(previous[0]) == day:
            close = previous[1]
        vix = Decimal(str(context.vix[0].value)) if context and context.vix else None
        out[day.isoformat()] = metrics.day_conditions(scenario.candles, close, vix,
                                                      is_expiry_day(day, ctx.calendar, ctx.specs, ctx.data_mode))
        previous = (day, scenario.candles[-1].close)
    return out


def missing_data(days):
    """{what: [days]} that lack an input the advice rules need. On such a day those rules refuse every trade."""
    out = {}
    for scenario, _ in days:
        context = scenario.context
        for what, there in (("India VIX", context and context.vix), ("the NIFTY future", context and context.future),
                            ("past daily candles", context and context.daily)):
            if not there:
                out.setdefault(what, []).append(scenario.day.isoformat())
    return out


def run(days, ctx, advice_cfg, work_dir, train, test, variants=VARIANTS):
    """The whole report as a JSON-safe dict. `variants` are studied at the paper limit (ctx.cfg)."""
    base = replay(days, ctx, advice_cfg, os.path.join(work_dir, "base"))
    study = {name: replay(days, ctx._replace(**changes), ctx.cfg, os.path.join(work_dir, "variant%d" % i))["advice"]
             for i, (name, changes) in enumerate(variants)}
    dates = [s.day.isoformat() for s, _ in days]
    conditions = conditions_of(days, ctx)
    fixture = ctx.data_mode == "fixture"
    minimum = report_mod.MIN_REAL_TRADES
    books = {}
    for book, cfg in (("advice", advice_cfg), ("shadow", ctx.cfg)):
        if cfg is None:
            continue
        measures = metrics.stats(base[book], cfg.account_capital_inr)
        books[book] = {"risk_per_trade_inr": str(cfg.risk_per_trade_inr), "verdict": metrics.verdict(measures, minimum),
                       "measures": measures, "trades": base[book],
                       "groups": metrics.groups(base[book], conditions, cfg.account_capital_inr)}
    forward = metrics.walk_forward(dates, study, train, test, capital=ctx.cfg.account_capital_inr)
    return {"kind": "BACKTEST", "paper": True, "synthetic": fixture, "days": dates, "conditions": conditions,
            "slippage_points_per_leg": str((advice_cfg or ctx.cfg).slippage_points_per_leg), "books": books,
            "reading": outcome.totals(base["rows"]), "minimum_trades": minimum,
            "study_risk_per_trade_inr": str(ctx.cfg.risk_per_trade_inr), "missing_data": missing_data(days),
            "variants": {name: {"trades": len(t), "net_inr": metrics.stats(t)["net_inr"]} for name, t in study.items()},
            "walk_forward": forward, "walk_forward_needs_days": train + test}


def _measure_lines(m, show):
    if not m["trades"]:
        return []
    if not show:
        return ["  trades %d (statistics stay hidden until there are enough)" % m["trades"]]

    def say(x):
        return "-" if x is None else x
    rate = m["win_rate_95_pct"] or ["-", "-"]
    mean = m["expectancy_95_inr"] or ["-", "-"]
    return ["  trades %d: %d won, %d lost; win rate %s%% (95%% interval %s to %s)" % (
        m["trades"], m["wins"], m["losses"], say(m["win_rate_pct"]), rate[0], rate[1]),
        "  net INR %s after INR %s costs; average profit %s, average loss %s" % (
            m["net_inr"], m["costs_inr"], say(m["average_profit_inr"]), say(m["average_loss_inr"])),
        "  expectancy INR %s a trade (95%% interval %s to %s); %s per rupee risked" % (
            say(m["expectancy_inr"]), mean[0], mean[1], say(m["expectancy_per_rupee_risked"])),
        "  profit factor %s; average profit / average loss %s" % (
            say(m["profit_factor"]), say(m["reward_to_risk_realised"])),
        "  maximum drawdown INR %s (%s%% of capital); longest losing run %d; largest loss %s" % (
            m["max_drawdown_inr"], say(m["max_drawdown_pct_of_capital"]), m["max_consecutive_losses"],
            say(m["largest_loss_inr"]))]


def _whole(amount):
    return "{:,.0f}".format(Decimal(amount))


def render(report):
    out = ["BACKTEST of %d day(s)%s, slippage %s points per leg. SIMULATED. Not financial advice." % (
        len(report["days"]), " on SYNTHETIC data" if report["synthetic"] else "", report["slippage_points_per_leg"])]
    if not report["days"]:
        return "\n".join(out + ["No complete day to test."])
    if report["synthetic"]:
        out.append(report_mod.FIXTURE_CAVEAT)
    for what, dates in sorted(report["missing_data"].items()):
        effect = ("The expected range cannot be worked out, so the advice refuses every trade on such a day."
                  if what == "India VIX" else "The direction reading has less to work with on such a day.")
        out.append("NOTE: %s missing on %d of %d day(s). %s" % (what, len(dates), len(report["days"]), effect))
    minimum = report["minimum_trades"]
    for name, title in (("advice", "ADVICE BOOK (your limits)"), ("shadow", "PAPER SHADOW BOOK")):
        book = report["books"].get(name)
        if book is None:
            continue
        show = report["synthetic"] or book["measures"]["trades"] >= minimum
        out += ["", "%s, INR %s risk per trade" % (title, _whole(book["risk_per_trade_inr"])), "  " + book["verdict"]]
        out += _measure_lines(book["measures"], show)
        for key, heading in CONDITION_TITLES:
            parts = []
            for value, g in book["groups"].get(key, {}).items():
                text = "%s: %s%d trade(s)" % (value.replace("_", " ").lower(),
                                             "" if key == "strategy" else "%d day(s), " % g["days"], g["trades"])
                if show and g["trades"]:
                    text += ", net %s, %d won" % (g["measures"]["net_inr"], g["measures"]["wins"])
                parts.append(text)
            if parts:
                out.append("  %-22s %s" % (heading, " | ".join(parts)))
    r = report["reading"]
    out += ["", "READINGS: direction right on %d of %d days judged; move within the expected range on %d of %d." % (
        r["direction_correct"], r["direction_judged"], r["within_base_range"], r["range_judged"])]
    out += ["", "RULE STUDY at INR %s risk per trade, over all days (picking the best afterwards would be overfitting):" %
            _whole(report["study_risk_per_trade_inr"])]
    out += ["  %-28s %d trade(s)%s" % (name, v["trades"], ", net INR %s" % v["net_inr"]
                                       if report["synthetic"] or v["trades"] >= minimum else "")
            for name, v in report["variants"].items()]
    forward = report["walk_forward"]
    out += ["", "WALK-FORWARD (a variant is chosen on earlier days and judged only on the days after)"]
    if forward is None:
        out.append("  not run: it needs at least %d complete days, there are %d." % (
            report["walk_forward_needs_days"], len(report["days"])))
    else:
        out += ["  test %s to %s: %s, %d trade(s)" % (f["test"][0], f["test"][1], f["chosen"], f["test_trades"])
                for f in forward["folds"]]
        m = forward["measures"]
        out.append("  Out of sample: " + metrics.verdict(m, minimum))
        out += _measure_lines(m, report["synthetic"] or m["trades"] >= minimum)
    return "\n".join(out)


def main(argv=None, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="python -m tools.evaluate", description=__doc__.split("\n")[0])
    p.add_argument("--recordings", default=RECORDINGS)
    p.add_argument("--scenarios", nargs="*", default=[], help="scenario JSON files instead of recordings")
    p.add_argument("--config", default=os.path.join(PROJECT, "my_real_config.json"), help="the shadow book's limits")
    p.add_argument("--advice-config", default=os.path.join(PROJECT, "my_advice_config.json"), help="your real limits")
    p.add_argument("--profile", default="advisory")
    p.add_argument("--slippage", default=None, help="points per leg, in place of the configured figure")
    p.add_argument("--train", type=int, default=20)
    p.add_argument("--test", type=int, default=5)
    p.add_argument("--include-incomplete", action="store_true")
    p.add_argument("--events-file", default=events_mod.DEFAULT_PATH)
    p.add_argument("--out-dir", default=OUT_DIR)
    a = p.parse_args(argv)
    if a.train < 1 or a.test < 1:
        p.error("--train and --test must be at least 1")
    try:
        cfg, advice_cfg = config_mod.load_config(a.config), config_mod.load_config(a.advice_config)
        advice_cfg = advice_cfg._replace(data_mode=cfg.data_mode)
        if a.slippage is not None:
            slip = Decimal(a.slippage)
            if not slip.is_finite() or slip < 0:
                p.error("--slippage must be zero or more")
            cfg, advice_cfg = cfg._replace(slippage_points_per_leg=slip), advice_cfg._replace(slippage_points_per_leg=slip)
        ctx = pipeline.load_context(cfg, cfg.data_mode, a.profile)
        days, skipped = load_days(ctx, a.recordings, a.scenarios, a.include_incomplete, events_mod.load(a.events_file))
        sys.stderr.write("replaying %d day(s) %d times; allow about a second for each\n" % (len(days), len(VARIANTS) + 1))
        # a fresh folder for every run: journals are append-only and an old one would be restored into the new run
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        work = os.path.join(a.out_dir, "run_" + stamp)
        os.makedirs(work)
        report = run(days, ctx, advice_cfg, work, a.train, a.test)
        report["left_out"] = skipped
        with open(os.path.join(work, "report.json"), "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1)
    except InvalidOperation:
        p.error("--slippage must be a number")
    except NiftyError as e:
        sys.exit("error: %s" % e)
    out.write(render(report) + "\n")
    for name, why in skipped:
        out.write("left out %s: %s\n" % (name, why))
    out.write("Full report and journals: %s\n" % work)
    return 0 if report["days"] else 1


if __name__ == "__main__":
    sys.exit(main())
