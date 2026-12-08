"""The advisory rule "short strikes outside the expected range": strict for advice, only recorded for the paper book."""
import copy
import datetime
import json
import os
from decimal import Decimal as Dec
from unittest import mock

from nifty_core import pipeline
from nifty_core.data.fixture_provider import FixtureProvider, parse_scenario
from nifty_core.errors import ConfigError
from nifty_core.journal import journal as J
from nifty_core.live_session import LiveSession
from nifty_core.market.ist import parse_ist
from nifty_core.selector import engine as E
from nifty_live import live_run
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_adaptive_pipeline import DAY, Base
from tests.integration.test_pipeline import big_cfg
from tools import live_ui

T1230 = parse_ist("%s 12:30" % DAY)
STEP = datetime.timedelta(seconds=10)


def scenario_with_vix(vix):
    with open(os.path.join(sc.SCEN_DIR, "sideways.json"), encoding="utf-8") as fh:
        doc = json.load(fh, parse_float=Dec)
    if vix is not None:
        doc = dict(doc, context={"vix": [{"time": "%sT12:29:50+05:30" % DAY, "value": vix}]})
    return parse_scenario(doc, sc.specs(), sc.calendar())


def advisory():
    return pipeline.load_context(big_cfg(), "fixture", "advisory")


def short_distances(setup, spot):
    return [abs(Dec(leg["strike"]) - spot) for leg in setup["legs"] if leg["action"] == "SELL"]


class RuleTests(NoNetworkTestCase):
    def test_the_advisory_profile_applies_it_to_advice_only(self):
        ctx = advisory()
        self.assertEqual((ctx.advice_short_outside_range, ctx.short_outside_range), (True, False))
        self.assertFalse(pipeline.load_context(big_cfg(), "fixture", "adaptive").advice_short_outside_range)

    def test_it_pushes_the_short_strikes_outside_the_base_range(self):
        scen = scenario_with_vix("9")           # a move a little wider than where the shorts sit without the rule
        ctx = advisory()
        free = E.select_at(FixtureProvider(scen), ctx, ctx.selector_params, T1230)
        strict = E.select_at(FixtureProvider(scen), ctx._replace(short_outside_range=True), ctx.selector_params, T1230)
        base = Dec(strict.expected_range["base_points"])
        spot = Dec(strict.expected_range["spot"])
        self.assertEqual(strict.outcome, E.TRADE, [r.text for r in strict.reasons])
        self.assertTrue(all(d >= base for d in short_distances(strict.setup, spot)))
        self.assertLess(min(short_distances(free.setup, spot)), base)    # without the rule they sit inside

    def test_without_vix_the_rule_gives_no_trade_and_says_why(self):
        ctx = advisory()._replace(short_outside_range=True)
        sel = E.select_at(FixtureProvider(scenario_with_vix(None)), ctx, ctx.selector_params, T1230)
        self.assertEqual(sel.outcome, E.NO_TRADE)
        self.assertEqual(sel.reasons[0].code, "EXPECTED_RANGE_UNAVAILABLE")
        self.assertIsNone(sel.candidate)

    def test_the_rule_is_refused_for_strategies_it_cannot_protect(self):
        doc = {"schema_version": 1, "kind": "PROFILE", "allowed_strategies": [E.FLY],
               "advice_short_strikes_outside_range": True}
        with mock.patch.object(pipeline, "load_json", return_value=doc):
            with self.assertRaises(ConfigError):
                pipeline.profile_doc("advisory")


class BookTests(Base):
    def test_the_paper_book_keeps_trading_and_records_that_its_shorts_were_inside(self):
        scen = scenario_with_vix("40")       # so wide a range that no structure outside it collects enough credit
        r = pipeline.DayRunner(FixtureProvider(scen), scen.day, advisory(), os.path.join(self.dir, "trader"),
                               J.Journal(self.path, "fixture", "r1"), auto_entry=True, advice_cfg=big_cfg())
        r.start(T1230)
        r.tick(T1230)
        r.tick(T1230 + STEP)
        self.assertEqual(r.entries, 1)
        decision = self.decisions()[-1]
        self.assertIs(decision["short_strikes_outside_range"], False)
        self.assertIsNotNone(decision["expected_range"]["base_points"])
        advice = self.records("ADVICE")[-1]["payload"]
        self.assertEqual(advice["status"], "NO_TRADE")
        self.assertTrue(advice["short_strikes_must_be_outside_range"])
        self.assertTrue(any("expected one-day move" in x["text"] for x in advice["reasons"]), advice["reasons"])

    def test_the_page_shows_the_three_estimates_without_averaging(self):
        scen = scenario_with_vix("14")
        session = LiveSession(advisory(), os.path.join(self.dir, "trader"), J.Journal(self.path, "fixture", "r1"),
                              scen.day)
        session.step(T1230, scen)
        view = session.snapshot(T1230)
        path = os.path.join(self.dir, "state.json")
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, now=T1230)
        for text in ("Expected range today", "India VIX", "ATM straddle", "14-day ATR", "Conservative", "not a probability"):
            self.assertIn(text, html)
        self.assertIn("no past daily candles", html)
