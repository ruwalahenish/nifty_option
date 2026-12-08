"""The exact trade, the advice book, the history tool, the two read-only APIs and the page. Offline."""
import contextlib
import copy
import datetime
import io
import json
import os
from decimal import Decimal as Dec

from nifty_core.advisory import daily
from nifty_core.data.fixture_provider import FixtureProvider
from nifty_core.journal import journal as J
from nifty_core.live_session import LiveSession
from nifty_core.selector import params as SP
from nifty_live import live_run
from tests import _scenarios as sc
from tests.integration.test_adaptive_pipeline import Base
from tests.integration.test_advisory import T1230, advisory_ctx, tight_cfg
from tests.integration.test_pipeline import big_cfg
from tests.unit.test_selector import values
from tools import dashboard, history, live_ui


class SessionBase(Base):
    def session(self, advice_cfg=None, ctx=None, run_id="r1"):
        scen = sc.scenario("sideways")
        ctx = ctx or advisory_ctx()._replace(selector_params=SP.build_params(values(entry_confirmations=1)))
        self.ctx, self.scen = ctx, scen
        self.journals = os.path.join(self.dir, "journal")
        live = J.Journal(os.path.join(self.journals, "live_%s.jsonl" % scen.day), "fixture", run_id)
        book = J.Journal(os.path.join(self.journals, "advicebook_%s.jsonl" % scen.day), "fixture", "a-" + run_id)
        s = LiveSession(ctx, os.path.join(self.dir, "trader"), live, scen.day, auto_entry=True,
                        advice_cfg=advice_cfg or big_cfg(), book_journal=book)
        s.step(T1230, scen)
        return s

    def state_file(self, session):
        view = session.snapshot(T1230)
        view["mode"], view["written_at"] = "LIVE", T1230.isoformat()
        path = os.path.join(self.dir, "state.json")
        live_run.write_state(view, path)
        return view, path


class TradeTableTests(SessionBase):
    def test_every_leg_keeps_the_quote_the_limit_and_the_expected_fill_apart(self):
        view, _ = self.state_file(self.session())
        trade, cfg = view["advice"]["trade"], big_cfg()
        self.assertEqual(len(trade["legs"]), 4)
        self.assertEqual([l["action"] for l in trade["legs"][:2]], ["BUY", "BUY"])       # the protection first
        slip, net = cfg.slippage_points_per_leg, Dec(0)
        for leg in trade["legs"]:
            buy = leg["action"] == "BUY"
            self.assertEqual(leg["limit_price"], leg["quoted_ask" if buy else "quoted_bid"])
            self.assertEqual(Dec(leg["estimated_fill"]), Dec(leg["limit_price"]) + (slip if buy else -slip))
            self.assertEqual(leg["quantity"], trade["lot_size"] * trade["lots"])
            net += -Dec(leg["limit_price"]) if buy else Dec(leg["limit_price"])
        self.assertEqual(Dec(trade["net_credit_points_quoted"]), net)
        self.assertEqual(Dec(trade["net_credit_points_estimated"]), net - 4 * slip)

    def test_money_figures_are_net_of_costs_and_slippage(self):
        view, _ = self.state_file(self.session())
        t = view["advice"]["trade"]
        extra = Dec(t["transaction_costs_inr"]) + Dec(t["slippage_allowance_inr"])
        self.assertGreater(extra, 0)
        self.assertAlmostEqual(Dec(t["max_profit_net_inr"]), Dec(t["max_profit_gross_inr"]) - extra, delta=Dec("0.02"))
        self.assertAlmostEqual(Dec(t["max_loss_net_inr"]), Dec(t["max_loss_gross_inr"]) + extra, delta=Dec("0.02"))
        self.assertLessEqual(Dec(t["max_loss_net_inr"]), big_cfg().risk_per_trade_inr)
        self.assertIsNone(t["probability_of_profit"])
        units, credit = t["quantity"], Dec(t["net_credit_points_quoted"])
        self.assertAlmostEqual(Dec(t["stop"]["buy_back_at_points"]), credit + Dec(t["stop"]["loss_inr"]) / units,
                               delta=Dec("0.01"))
        self.assertLess(Dec(t["target"]["buy_back_at_points"]), credit)

    def test_the_daily_analysis_of_a_trade_has_all_five_sections(self):
        view, _ = self.state_file(self.session())
        out = daily.structured(view["advice"])
        self.assertEqual(out["decision"]["verdict"], "TRADE")
        self.assertEqual(len(out["legs"]), 4)
        self.assertEqual(out["risk_reward"]["max_loss_inr"], view["advice"]["trade"]["max_loss_net_inr"])
        self.assertTrue(out["recommendation"]["invalid_if"][0].startswith("Exit the trade on"))
        self.assertIn("E. DECISION: TRADE", daily.text(out))


class AdviceBookTests(SessionBase):
    def test_a_recommendation_is_followed_at_the_real_limits_in_its_own_journal(self):
        view, _ = self.state_file(self.session())
        trades = view["advice_book"]["trades"]
        self.assertEqual(len(trades), 1)
        self.assertFalse(trades[0]["closed"])
        self.assertEqual(len(trades[0]["legs"]), 4)
        self.assertTrue(os.path.exists(os.path.join(self.journals, "advicebook_%s.jsonl" % self.scen.day)))

    def test_no_recommendation_means_no_book_entry_while_the_shadow_book_trades(self):
        view, _ = self.state_file(self.session(advice_cfg=tight_cfg()))
        self.assertEqual(view["advice"]["status"], "NO_TRADE")
        self.assertEqual(view["advice_book"], {"trades": []})
        self.assertEqual(view["totals"]["trades_today"], 1)

    def test_a_restart_remembers_the_book_and_does_not_enter_the_same_trade_again(self):
        self.session(run_id="r1")                                        # stops without closing: an orphan
        view, _ = self.state_file(self.session(run_id="r2"))
        trades = view["advice_book"]["trades"]
        self.assertEqual([t["strategy"] for t in trades], ["earlier run"])
        self.assertTrue(trades[0]["closed"])

    def test_the_direction_rule_keeps_the_book_out_too(self):
        ctx = advisory_ctx()._replace(selector_params=SP.build_params(values(entry_confirmations=1)),
                                      advice_direction_rule=True)
        view, _ = self.state_file(self.session(ctx=ctx))                 # no VIX or VWAP: direction unavailable
        self.assertEqual(view["advice"]["status"], "NO_TRADE")
        self.assertEqual(view["advice_book"], {"trades": []})


class HistoryToolTests(SessionBase):
    def build(self, **kw):
        return history.build_day(self.scen.day, self.journals, os.path.join(self.dir, "rec"),
                                 os.path.join(self.dir, "history"), ctx=self.ctx, **kw)

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            history.main(["--history-dir", os.path.join(self.dir, "history"), "--journal-dir",
                          os.path.join(self.dir, "journal")] + list(args))
        return out.getvalue()

    def test_the_runner_saves_the_row_when_it_stops(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            live_run.save_history(self.scen.day, self.journals, os.path.join(self.dir, "rec"), self.ctx)
        self.assertIn("TODAY", out.getvalue())
        self.assertEqual(len(history.saved_rows(os.path.join(self.dir, "history"))), 1)

    def test_a_day_is_saved_from_its_journals_and_the_newest_row_wins(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        first = self.build()
        self.assertEqual(first["advice"]["trade_checks"], 1)
        self.assertEqual(len(first["advice_book"]["trades"]), 1)
        self.assertEqual(len(first["paper_book"]["trades"]), 1)
        self.assertIsNone(first["actual"])                                   # nothing was recorded for the day
        self.build()
        rows = history.saved_rows(os.path.join(self.dir, "history"))
        self.assertEqual([r["day"] for r in rows], [self.scen.day.isoformat()])
        shown = self.run_cli("show")
        self.assertIn("incomplete day", shown)
        self.assertIn("Recommended at 12:30: Iron Condor", shown)
        self.assertIn("1 day(s).", shown)

    def test_a_recorded_day_is_judged_from_its_candle_file(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        folder = os.path.join(self.dir, "rec", self.scen.day.isoformat())
        os.makedirs(folder)
        with open(os.path.join(folder, "candles.csv"), "w", encoding="utf-8", newline="") as fh:
            fh.write("start,open,high,low,close,volume\n"                           # the recorder's own layout
                     "%sT09:15:00+05:30,24378.05,24391.95,24296.3,24356.15,\n"
                     "%sT15:25:00+05:30,24354.7,24363.5,24335.55,24341.35,\n" % ((self.scen.day.isoformat(),) * 2))
        actual = self.build()["actual"]
        self.assertEqual((actual["open"], actual["high"], actual["close"], actual["complete"]),
                         ("24378.05", "24391.95", "24341.35", True))

    def test_a_day_without_a_live_journal_has_no_row(self):
        self.assertIsNone(history.build_day(datetime.date(2026, 1, 1), self.dir, self.dir, self.dir))

    def test_fills_are_added_and_voided_but_never_removed(self):
        from nifty_core import pipeline
        ctx = pipeline.load_context(None, "real_readonly", "advisory")
        now = datetime.datetime(2026, 12, 8, 11, 0, tzinfo=history.IST)
        expiry = datetime.date(2026, 12, 15)
        lot = ctx.specs.lot_size(expiry, ctx.data_mode).value
        folder = os.path.join(self.dir, "history")
        args = history.argparse.Namespace(expiry=expiry.isoformat(), quantity=lot, strike=26000, type="PE",
                                          price="54.5", date=None, time=None, side="SELL", note="<b>x</b>")
        history.add_fill(args, folder, now, ctx)
        history.add_fill(args, folder, now, ctx)
        self.assertEqual([f["number"] for f in history.live_fills(folder)], [1, 2])
        self.run_cli("void", "1")
        self.assertEqual([f["number"] for f in history.live_fills(folder)], [2])
        self.assertEqual(len(J.read_records(history.fills_path(folder))), 3)
        with self.assertRaises(SystemExit):
            self.run_cli("void", "1")
        for bad in ({"quantity": lot + 1}, {"quantity": 0}, {"price": "0"}, {"price": "nan"}, {"price": "x"}):
            worse = copy.copy(args)
            vars(worse).update(bad)
            with self.assertRaises(SystemExit):
                history.add_fill(worse, folder, now, ctx)


class ApiTests(SessionBase):
    def test_today_gives_the_five_sections_and_history_the_saved_days(self):
        s = self.session()
        view, path = self.state_file(s)
        status, text = dashboard.api_route("/api/analysis/today", path, now=T1230)
        body = json.loads(text)
        self.assertEqual((status, body["analysis"]["decision"]["verdict"]), (200, "TRADE"))
        self.assertEqual(len(body["analysis"]["legs"]), 4)
        # after the prices' validity the same record is not a trade any more
        later = json.loads(dashboard.api_route("/api/analysis/today", path, now=T1230 + datetime.timedelta(seconds=90))[1])
        analysis = later["analysis"]
        self.assertEqual((analysis["decision"]["verdict"], analysis["decision"]["prices_expired"], analysis["legs"],
                          analysis["risk_reward"], analysis["recommendation"]["strategy"]),
                         ("NO TRADE", True, [], None, "No Trade"))
        self.assertIn("have expired", analysis["decision"]["why"])
        s.finish(T1230 + datetime.timedelta(minutes=1))
        folder = os.path.join(self.dir, "history")
        history.build_day(self.scen.day, self.journals, self.dir, folder, ctx=self.ctx)
        status, text = dashboard.api_route("/api/history", path, folder)
        self.assertEqual((status, json.loads(text)["totals"]["days"]), (200, 1))

    def test_with_nothing_recorded_they_say_so(self):
        missing = os.path.join(self.dir, "none.json")
        self.assertEqual(dashboard.api_route("/api/analysis/today", missing)[0], 404)
        status, text = dashboard.api_route("/api/history", missing, self.dir)
        self.assertEqual((status, json.loads(text)["days"]), (200, []))
        self.assertEqual(dashboard.api_route("/api/orders", missing)[0], 404)


class PageTests(SessionBase):
    def test_the_card_shows_the_exact_trade_and_the_advice_book(self):
        view, path = self.state_file(self.session())
        html = live_ui.live_fragment(path, now=T1230)
        for text in ("Limit price", "Expected fill", "Quantity", "Max loss INR", "buy the whole position back",
                     "Advice book (simulated)", "No probability of profit is shown"):
            self.assertIn(text, html)
        self.assertIn(view["advice"]["trade"]["legs"][0]["estimated_fill"], html)

    def test_a_trade_that_cannot_be_worked_out_is_not_shown_as_actionable(self):
        view, path = self.state_file(self.session())
        view["advice"]["trade"] = None
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, now=T1230)
        self.assertIn("not something to act on", html)
        self.assertNotIn("Limit price", html)

    def test_text_from_the_state_file_is_escaped(self):
        view, path = self.state_file(self.session())
        view["advice"]["trade"]["note"] = "<script>1</script>"
        view["advice"]["trade"]["legs"][0]["strike"] = "<img src=x>"
        view["advice_book"]["trades"][0]["strategy"] = "<svg onload=1>"
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, now=T1230)
        for raw in ("<script>1", "<img src=x>", "<svg onload"):
            self.assertNotIn(raw, html)

    def test_a_strategy_without_a_setup_reads_as_not_scored(self):
        view, path = self.state_file(self.session())
        view["advice"]["scorecard"][0]["score"] = None
        live_run.write_state(view, path)
        self.assertIn("not scored (no setup)", live_ui.live_fragment(path, now=T1230))
