"""Skipped trades are rebuilt from the day's journal, kept in a file and shown on the Live page. Offline."""
import datetime
import os
from unittest import mock

from nifty_core.data.fixture_provider import FixtureProvider
from nifty_core.journal import journal as J
from nifty_live import live_run
from tests import _scenarios as sc
from tests.integration.test_adaptive_pipeline import Base
from tests.integration.test_advisory import T1230, advisory_ctx
from tools import plain_ui, scoreboard


def advice(at, code="ADVICE_BOOK_LIMIT", strategy="Iron Condor", status="NO_TRADE"):
    return {"decision_time": at.isoformat(), "status": status, "strategy": strategy,
            "reasons": [{"code": code, "text": "x"}]}


class ScoreboardTests(Base):
    def records(self, *payloads):
        return [{"kind": "ADVICE", "payload": p} for p in payloads]

    def rows(self, *payloads):
        return scoreboard.rows_for(self.records(*payloads), FixtureProvider(sc.scenario("sideways")), advisory_ctx())

    def test_a_refused_trade_is_counted_once_with_the_rule_that_refused_it(self):
        rows = self.rows(advice(T1230), advice(T1230))
        self.assertEqual([(r["time"], r["why"]) for r in rows], [("12:30", scoreboard.LIMIT)])
        self.assertTrue(rows[0]["trade"].startswith("sold "))

    def test_checks_that_offered_no_setup_are_not_counted(self):
        self.assertEqual(self.rows(advice(T1230, "AWAITING_CONFIRMATION", status="WAITING_CONFIRMATION"),
                                   advice(T1230, "NEEDS_MORE_RISK", strategy=None),
                                   advice(T1230, "NO_STRATEGY_QUALIFIES", strategy=None)), [])

    def test_the_day_is_kept_and_shown_on_the_page(self):
        scen = sc.scenario("sideways")
        journals = os.path.join(self.dir, "trader", "journal")
        live = J.Journal(os.path.join(journals, "live_%s.jsonl" % scen.day), "fixture", "r1")
        live.append("ADVICE", T1230, advice(T1230))
        with mock.patch.object(live_run, "scenario_from_recording", return_value=scen):
            rows = scoreboard.update(scen.day, journals, self.dir, advisory_ctx())
        self.assertEqual(len(rows), 1)
        board = plain_ui.load_board(os.path.join(self.dir, "trader", "history"))
        self.assertEqual(board["days"], {scen.day.isoformat(): rows})
        st = {"day": scen.day.isoformat()}
        html = plain_ui.summary(st, T1230, journals)
        self.assertIn("Skipped trades", html)
        self.assertIn(scoreboard.LIMIT, html)

    def test_a_day_with_no_recorded_prices_is_an_error_that_does_not_end_the_program(self):
        live = J.Journal(os.path.join(self.dir, "journal", "live_2026-12-14.jsonl"), "fixture", "r1")
        live.append("ADVICE", T1230, advice(T1230))
        with self.assertRaises(ValueError):
            scoreboard.update(datetime.date(2026, 12, 14), os.path.join(self.dir, "journal"), self.dir, advisory_ctx())

    def test_a_day_with_no_advice_is_left_out(self):
        self.assertIsNone(scoreboard.update(datetime.date(2026, 1, 1), self.dir))
