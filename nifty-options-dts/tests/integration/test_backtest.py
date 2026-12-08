"""The backtest on recorded days: loading, replaying through the live session, and the report. Offline."""
import contextlib
import datetime
import io
import json
import os
from decimal import Decimal as Dec

from nifty_core.data.fixture_provider import parse_scenario
from nifty_core.market import events as events_mod
from nifty_core import pipeline
from nifty_core.selector import params as SP
from tests import _scenarios as sc
from tests.integration.test_adaptive_pipeline import Base
from tests.integration.test_advisory import advisory_ctx, tight_cfg
from tests.integration.test_pipeline import big_cfg
from tests.unit.test_selector import values
from tools import evaluate, history

NO_EVENTS = events_mod.EventCalendar(None, None, (), None)


def with_later_snapshots(*clocks, **kw):
    """The sideways fixture up to its 12:30 option chain, which is repeated at each of `clocks`, so a position can be
    closed."""
    with open(os.path.join(history.PROJECT, "tests", "fixtures", "scenarios", "sideways.json"), encoding="utf-8") as fh:
        doc = json.load(fh)
    doc["chains"] = [c for c in doc["chains"] if c["snapshot_time"][11:16] <= "12:30"]
    first = doc["chains"][-1]
    for clock in clocks:
        text = json.dumps(first).replace("12:30:00", clock + ":00")
        copy = json.loads(text)
        for quote in copy["quotes"]:
            for key in ("bid", "ask", "ltp"):
                if kw.get("factor") and quote.get(key) is not None:
                    quote[key] = str(Dec(str(quote[key])) * kw["factor"])
        doc["chains"].append(copy)
    ctx = replay_ctx()
    return parse_scenario(doc, ctx.specs, ctx.calendar, ctx.data_mode)


def replay_ctx():
    return advisory_ctx()._replace(selector_params=SP.build_params(values(entry_confirmations=1)))


class ReplayTests(Base):
    def replay(self, scenario, advice_cfg=None, name="w"):
        return evaluate.replay([(scenario, None)], replay_ctx(), advice_cfg or big_cfg(), os.path.join(self.dir, name))

    def test_a_day_runs_through_both_books_and_closes_by_the_flat_time(self):
        out = self.replay(with_later_snapshots("15:15", "15:20"))
        self.assertEqual((len(out["advice"]), len(out["shadow"]), len(out["rows"])), (1, 1, 1))
        t = out["advice"][0]
        self.assertEqual((t["strategy"], t["entry_time"][11:16], t["closed_at"][11:16]),
                         ("IRON_CONDOR", "12:30", "15:15"))
        self.assertEqual(Dec(t["gross_inr"]) - Dec(t["costs_inr"]), Dec(t["net_inr"]))
        self.assertGreater(Dec(t["costs_inr"]), 0)
        self.assertLess(Dec(t["net_inr"]), 0)                  # same prices at the exit: costs and slippage are lost

    def test_a_position_the_data_cannot_close_counts_as_a_full_loss(self):
        out = self.replay(with_later_snapshots())               # no snapshot after the entry
        t = out["advice"][0]
        self.assertEqual(t["exit_reason"], evaluate.UNCLOSED)
        self.assertEqual(Dec(t["net_inr"]), -Dec(t["risk_inr"]))

    def test_a_stale_price_is_never_used_to_close(self):
        out = self.replay(with_later_snapshots("14:30"))         # nothing between the entry and 14:30
        self.assertEqual(out["advice"][0]["closed_at"][11:16], "14:30")

    def test_later_data_does_not_change_an_earlier_entry(self):
        plain = self.replay(with_later_snapshots("15:15"), name="a")["advice"][0]
        wild = self.replay(with_later_snapshots("13:00", "15:15", factor=Dec(3)), name="b")["advice"][0]
        for key in ("entry_time", "strategy", "risk_inr"):
            self.assertEqual(plain[key], wild[key])

    def test_the_real_limit_is_kept_while_the_paper_book_trades(self):
        out = self.replay(with_later_snapshots("15:15"), advice_cfg=tight_cfg())
        self.assertEqual((len(out["advice"]), len(out["shadow"])), (0, 1))

    def test_the_weeks_losses_carry_to_the_next_day_and_reset_on_monday(self):
        week = evaluate._Week()
        monday = datetime.date(2026, 11, 2)
        self.assertEqual(week.before(monday, "advice"), 0)
        week.add("advice", [{"net_inr": "-700"}, {"net_inr": "100"}])
        self.assertEqual(week.before(monday + datetime.timedelta(days=1), "advice"), Dec("600"))
        self.assertEqual(week.before(monday + datetime.timedelta(days=1), "shadow"), 0)
        self.assertEqual(week.before(monday + datetime.timedelta(days=7), "advice"), 0)

    def test_the_report_studies_the_rules_at_the_paper_limit(self):
        ctx = replay_ctx()
        report = evaluate.run([(with_later_snapshots("15:15"), None)], ctx, tight_cfg(), self.dir, 1, 1)
        self.assertEqual(report["books"]["advice"]["measures"]["trades"], 0)
        self.assertEqual(report["study_risk_per_trade_inr"], str(ctx.cfg.risk_per_trade_inr))
        self.assertEqual(report["variants"]["without either rule"]["trades"], 1)
        self.assertIsNone(report["walk_forward"])               # one day is not a training and a testing window
        text = evaluate.render(report)
        for part in ("SYNTHETIC", "ADVICE BOOK", "PAPER SHADOW BOOK", "RULE STUDY", "WALK-FORWARD", "India VIX missing",
                     "maximum drawdown", "Expiry day"):
            self.assertIn(part, text)
        json.dumps(report)


CHAIN_HEAD = "snapshot_time,spot,expiry,strike,type,bid,ask,ltp,bid_qty,ask_qty,volume,open_interest,timestamp"


class ThinningTests(Base):
    def chains(self, *clocks):
        return [{"snapshot_time": "2026-11-05T%s+05:30" % c} for c in clocks]

    def test_every_check_still_sees_the_same_newest_snapshot(self):
        full = self.chains("09:16:00", "09:20:05", "09:44:50", "09:44:58", "09:45:03", "09:49:59", "09:50:00",
                           "09:52:00", "09:53:00", "15:39:00")
        times = [datetime.datetime.fromisoformat("2026-11-05T%s:00+05:30" % c) for c in ("09:45", "09:50", "09:55", "10:00")]
        kept = evaluate.thin(full, times)

        def newest(chains, at):
            return max((c["snapshot_time"] for c in chains
                        if datetime.datetime.fromisoformat(c["snapshot_time"]) <= at), default=None)
        for at in times:
            self.assertEqual(newest(kept, at), newest(full, at), at)
        self.assertEqual([c["snapshot_time"][11:19] for c in kept],
                         ["09:16:00", "09:20:05", "09:44:58", "09:50:00", "09:53:00", "15:39:00"])

    def test_nothing_recorded_stays_nothing(self):
        self.assertEqual(evaluate.thin([], []), [])


class RecordingTests(Base):
    def record(self, day="2026-11-05", first="09:45", last="15:25"):
        folder = os.path.join(self.dir, "rec", day)
        os.makedirs(folder)
        with open(os.path.join(folder, "candles.csv"), "w", encoding="utf-8", newline="") as fh:
            fh.write("start,open,high,low,close,volume\n")
            for clock in ("09:15", last):
                fh.write("%sT%s:00+05:30,24300,24320,24290,24310,\n" % (day, clock))
        with open(os.path.join(folder, "chain.csv"), "w", encoding="utf-8", newline="") as fh:
            fh.write(CHAIN_HEAD + "\n")
            stamp = "%sT%s:00+05:30" % (day, first)
            for option_type in ("CE", "PE"):
                fh.write("%s,24300,2026-11-17,24300,%s,100,101,100.5,65,65,1000,5000,%s\n" % (stamp, option_type, stamp))
        return os.path.join(self.dir, "rec")

    def ctx(self):
        return pipeline.load_context(big_cfg()._replace(data_mode="real_readonly"), "real_readonly", "advisory")

    def load(self, folder, include=False, events=NO_EVENTS):
        return evaluate.load_days(self.ctx(), folder, [], include, events)

    def test_a_complete_day_is_loaded_and_an_incomplete_one_is_left_out_with_the_reason(self):
        self.record("2026-11-05")
        self.record("2026-11-06", last="14:40")
        folder = self.record("2026-11-09", first="11:00")
        days, skipped = self.load(folder)
        self.assertEqual([s.day.isoformat() for s, _ in days], ["2026-11-05"])
        self.assertEqual([name for name, _ in skipped], ["2026-11-06", "2026-11-09"])
        self.assertIn("ends at 14:45", skipped[0][1])
        self.assertIn("starts at 11:00", skipped[1][1])
        self.assertEqual(len(self.load(folder, include=True)[0]), 3)

    def test_only_listed_events_are_applied_not_the_unreviewed_placeholder(self):
        folder = self.record()
        self.assertEqual(self.load(folder)[0][0][0].events, ())
        listed = events_mod.EventCalendar(None, None, ((datetime.date(2026, 11, 5), "RBI policy", "HIGH"),), None)
        events = self.load(folder, events=listed)[0][0][0].events
        self.assertEqual([e.name for e in events], ["RBI policy"])

    def test_a_folder_that_cannot_be_read_is_reported_not_fatal(self):
        folder = self.record("2026-11-09")
        os.makedirs(os.path.join(folder, "2026-11-05"))                  # only a pre-market snapshot, say
        os.makedirs(os.path.join(folder, "2026-11-06"))
        for name in ("candles.csv", "chain.csv"):                        # files without the needed columns
            with open(os.path.join(folder, "2026-11-06", name), "w", encoding="utf-8") as fh:
                fh.write("nothing\n1\n")
        os.makedirs(os.path.join(folder, "notes"))
        days, skipped = self.load(folder)
        self.assertEqual([s.day.isoformat() for s, _ in days], ["2026-11-09"])
        self.assertEqual([n for n, _ in skipped], ["2026-11-05", "2026-11-06", "notes"])
        self.assertIn("nothing recorded", skipped[0][1])

    def test_the_command_writes_a_report_into_a_fresh_folder(self):
        folder = self.record()
        with open(os.path.join(history.PROJECT, "config", "config.example.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["data_mode"] = "real_readonly"
        config = os.path.join(self.dir, "cfg.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        out_dir = os.path.join(self.dir, "out")
        args = ["--recordings", folder, "--config", config, "--advice-config", config, "--out-dir", out_dir,
                "--slippage", "2"]
        for _ in range(2):
            out = io.StringIO()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(evaluate.main(args, out), 0)
            self.assertIn("slippage 2 points per leg", out.getvalue())
            self.assertIn("NO TRADES", out.getvalue())
        runs = os.listdir(out_dir)
        self.assertEqual(len(runs), 2)
        with open(os.path.join(out_dir, runs[0], "report.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["days"], ["2026-11-05"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            evaluate.main(args[:-1] + ["-1"], io.StringIO())
