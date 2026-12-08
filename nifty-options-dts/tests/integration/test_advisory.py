"""The advisory profile and the advice at the user's real limits, beside the paper shadow book. Offline."""
import datetime
import json
import os
from decimal import Decimal as Dec

from nifty_core import pipeline
from nifty_core.errors import ConfigError
from nifty_core.journal import journal as J
from nifty_core.live_session import LiveSession
from nifty_core.market.ist import parse_ist
from nifty_core.selector import engine as E
from nifty_core.selector import params as SP
from nifty_live import live_run
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_adaptive_pipeline import DAY, Base
from tests.integration.test_pipeline import big_cfg
from tests.unit.test_selector import values
from tools import live_ui

T1230 = parse_ist("%s 12:30" % DAY)
# the fixture has an option snapshot at 12:30 only, so successive checks are seconds apart (as in the pipeline tests)
STEP = datetime.timedelta(seconds=10)


def advisory_ctx():
    """The advisory profile without its expected-range and direction rules: these fixtures carry no India VIX, VWAP or
    past days. Those rules have their own tests in test_expected_range.py and test_direction.py."""
    return pipeline.load_context(big_cfg(), "fixture", "advisory")._replace(advice_short_outside_range=False,
                                                                           advice_direction_rule=False)


def tight_cfg():
    return big_cfg()._replace(risk_per_trade_inr=Dec("100"), max_daily_loss_inr=Dec("150"))


class AdvisoryProfileTests(NoNetworkTestCase):
    def test_it_uses_the_adaptive_rules_and_offers_only_credit_spreads_and_the_condor(self):
        ctx, adaptive = advisory_ctx(), pipeline.load_context(big_cfg(), "fixture", "adaptive")
        self.assertEqual(ctx.allowed_strategies, (E.CREDIT, E.CONDOR))
        self.assertIsNone(adaptive.allowed_strategies)
        self.assertEqual(ctx.selector_params.fingerprint, adaptive.selector_params.fingerprint)
        self.assertEqual(ctx.strategy_params.fingerprint, adaptive.strategy_params.fingerprint)
        sel = E.select_at(sc.provider("sideways"), ctx, ctx.selector_params, T1230)
        self.assertEqual([e.strategy for e in sel.evaluations], [E.CREDIT, E.CONDOR])

    def test_an_unknown_profile_is_still_refused(self):
        with self.assertRaises(ConfigError):
            pipeline.load_context(big_cfg(), "fixture", "nothing_here")


class AdviceTests(Base):
    def run_slots(self, advice_cfg, slots=3, skip=None):
        scen = sc.scenario("sideways")
        r = pipeline.DayRunner(sc.provider("sideways"), scen.day, advisory_ctx(), os.path.join(self.dir, "trader"),
                               J.Journal(self.path, "fixture", "r1"), auto_entry=True, advice_cfg=advice_cfg)
        r.start(T1230)
        for i in range(slots):
            r.tick(T1230 + i * STEP, skip_entry_reason=skip)
        return r, [x["payload"] for x in self.records("ADVICE")]

    def test_a_pick_is_recommended_only_after_it_repeats_with_executable_prices(self):
        _, advice = self.run_slots(big_cfg())
        self.assertEqual([a["status"] for a in advice[:2]], ["WAITING_CONFIRMATION", "TRADE"])
        trade = advice[1]
        self.assertEqual(trade["strategy"], "Iron Condor")
        for leg in trade["setup"]["legs"]:                            # buy at the ask, sell at the bid
            self.assertEqual(leg["price"], leg["ask" if leg["action"] == "BUY" else "bid"], leg)
        self.assertLessEqual(Dec(trade["worst_case_inr"]), big_cfg().risk_per_trade_inr)
        self.assertIsNotNone(trade["prices_valid_until"])
        json.dumps(trade)

    def test_advice_goes_on_while_the_paper_book_holds_a_position(self):
        r, advice = self.run_slots(big_cfg(), slots=4)
        self.assertTrue(r.pm.active())
        self.assertEqual(len(advice), 4)

    def test_at_a_small_limit_it_says_no_trade_and_how_much_was_needed_while_the_paper_book_trades(self):
        r, advice = self.run_slots(tight_cfg())
        self.assertEqual({a["status"] for a in advice}, {"NO_TRADE"})
        self.assertEqual(advice[0]["reasons"][0]["code"], "NEEDS_MORE_RISK")
        self.assertGreater(Dec(advice[0]["cheapest_setup_risk_inr"]), Dec("100"))
        self.assertEqual(r.entries, 1)

    def test_unusable_data_gives_no_trade_with_the_reason(self):
        _, advice = self.run_slots(big_cfg(), slots=1, skip="the feed is frozen")
        self.assertEqual((advice[0]["status"], advice[0]["reasons"][0]["text"]), ("NO_TRADE", "the feed is frozen"))

    def test_without_an_advice_config_nothing_is_added(self):
        _, advice = self.run_slots(None)
        self.assertEqual(advice, [])


class AdvicePageTests(Base):
    def page(self, advice_cfg, later=0):
        scen = sc.scenario("sideways")
        ctx = advisory_ctx()
        ctx = ctx._replace(selector_params=SP.build_params(values(entry_confirmations=1)))
        session = LiveSession(ctx, os.path.join(self.dir, "trader"), J.Journal(self.path, "fixture", "r%d" % later),
                              scen.day, auto_entry=True, advice_cfg=advice_cfg)
        session.step(T1230, scen)
        view = session.snapshot(T1230)
        view["mode"] = "LIVE"
        view["written_at"] = T1230.isoformat()
        path = os.path.join(self.dir, "state.json")
        live_run.write_state(view, path)
        return view, live_ui.live_fragment(path, now=T1230 + datetime.timedelta(seconds=later))

    def test_the_page_shows_the_advice_apart_from_the_shadow_book(self):
        view, html = self.page(tight_cfg())
        self.assertEqual(view["advice"]["status"], "NO_TRADE")
        self.assertIn("Advice at your real limits", html)
        self.assertIn("paper shadow book", html)
        self.assertIn("your limit is INR 100.00", html)
        self.assertIn("Both strategies", html)

    def test_old_prices_are_marked_as_expired(self):
        view, html = self.page(big_cfg())
        self.assertEqual(view["advice"]["status"], "TRADE")
        self.assertIn("Prices valid until", html)
        self.assertNotIn("These prices have expired", html)
        later = live_ui.live_fragment(os.path.join(self.dir, "state.json"), now=T1230 + datetime.timedelta(seconds=90))
        self.assertIn("These prices have expired", later)
