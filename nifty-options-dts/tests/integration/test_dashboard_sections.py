"""The risk calculator, the limits the advice obeys, the seven dashboard sections and the two new pages. Offline."""
import datetime
import json
import os
import re
from decimal import Decimal as Dec
from urllib.parse import urlencode

from nifty_core import pipeline
from nifty_core.advisory import calculator
from nifty_core.errors import NiftyError
from nifty_core.journal import journal as J
from nifty_core.risk import ledger as ledger_mod
from nifty_live import live_run
from tests.integration.test_advisory import T1230, advisory_ctx, tight_cfg
from tests.integration.test_history import SessionBase
from tests.integration.test_pipeline import big_cfg
from tools import charts, dashboard, history, live_ui, panels_ui, risk_page

SPREAD = [{"action": "SELL", "type": "PE", "strike": "26000", "price": "60"},
          {"action": "BUY", "type": "PE", "strike": "25900", "price": "35"}]
TODAY = datetime.date(2026, 12, 8)
EXPIRY = datetime.date(2026, 12, 15)


def real_cfg():
    return big_cfg()._replace(account_capital_inr=Dec("100000"), risk_per_trade_pct=Dec("1"),
                              risk_per_trade_inr=Dec("1000"), max_daily_loss_inr=Dec("1500"),
                              max_weekly_loss_inr=Dec("3000"), max_lots=1, max_trades_per_day=2)


class CalculatorTests(SessionBase):
    def setUp(self):
        super(CalculatorTests, self).setUp()
        self.real = pipeline.load_context(None, "real_readonly", "advisory")

    def priced(self, n, legs=SPREAD):
        structure = calculator.structure_of(legs, EXPIRY, n, self.real.specs, self.real.data_mode, TODAY)
        return calculator.money_of(structure, self.real.cost_engine, Dec("0.5"), TODAY)

    def calc(self, capital="100000", pct="1", lots=1, **changes):
        limits = calculator.limits_from(real_cfg())
        limits.update(changes)
        return calculator.calculate(Dec(capital), Dec(pct), lots, limits, self.priced)

    def test_the_figures_of_one_lot_by_hand(self):
        one = self.priced(1)
        lot = one["lot_size"]
        self.assertEqual((one["net_credit_points"], one["width_points"], one["units"]), (Dec("25"), Dec("100"), lot))
        self.assertEqual(one["slippage_inr"], Dec("0.5") * 2 * lot)
        self.assertEqual(one["max_loss_inr"], Dec("75") * lot + one["slippage_inr"] + one["costs_inr"])
        self.assertEqual(one["max_profit_inr"], Dec("25") * lot - one["slippage_inr"] - one["costs_inr"])

    def test_a_trade_above_the_limit_is_not_permitted_whatever_is_entered(self):
        out = self.calc(capital="10000000", pct="100")           # a huge what-if does not raise the real limit
        self.assertEqual((out["budget_inr"], out["limited_by"]), (Dec("1000"), "your per-trade limit"))
        self.assertEqual(out["trade"]["permitted_lots"], 0)
        self.assertGreater(out["trade"]["loss_per_lot_inr"], Dec("1000"))
        self.assertTrue(any("your limits allow now" in t for t in out["trade"]["exceeds"]))

    def test_a_smaller_entry_than_the_limit_is_the_budget(self):
        out = self.calc(capital="50000", pct="1")
        self.assertEqual((out["budget_inr"], out["limited_by"]), (Dec("500"), "what you entered"))

    def test_within_generous_limits_one_lot_is_permitted_and_two_are_not(self):
        out = self.calc(pct="50", lots=2, risk_per_trade_inr="50000", max_daily_loss_inr="60000",
                        max_weekly_loss_inr="90000")
        self.assertEqual(out["trade"]["permitted_lots"], 1)               # the ceiling, not the arithmetic
        self.assertEqual(out["trade"]["exceeds"], ["2 lot(s) is more than the 1 the system allows"])

    def test_losses_already_made_shrink_the_budget(self):
        out = self.calc(day_loss_used_inr="900", week_loss_used_inr="900", open_risk_inr="0", trades_today=1,
                        open_lots=0)
        self.assertEqual((out["budget_inr"], out["limited_by"]), (Dec("600"), "what is left of today's loss limit"))
        out = self.calc(day_loss_used_inr="0", week_loss_used_inr="3000", open_risk_inr="0", trades_today=0, open_lots=0)
        self.assertEqual(out["budget_inr"], Dec("0"))

    def test_used_trades_or_an_open_position_permit_nothing(self):
        for change in ({"trades_today": 2}, {"open_lots": 1}):
            out = self.calc(pct="50", risk_per_trade_inr="50000", max_daily_loss_inr="60000", **change)
            self.assertEqual(out["trade"]["permitted_lots"], 0, change)
            self.assertTrue(out["no_new_trade"])

    def test_an_uncovered_short_cannot_be_priced(self):
        with self.assertRaises(NiftyError):
            self.priced(1, [SPREAD[0]])
        with self.assertRaises(NiftyError):                            # the "cover" is on the wrong side
            self.priced(1, [SPREAD[0], dict(SPREAD[1], strike="26100", price="80")])


class CalculatorPageTests(SessionBase):
    def setUp(self):
        super(CalculatorPageTests, self).setUp()
        self.cfg = os.path.join(self.dir, "limits.json")
        with open(os.path.join(history.PROJECT, "config", "config.example.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        raw.update(account_capital_inr=100000, risk_per_trade_pct=1.0, max_daily_loss_pct=1.5, max_weekly_loss_pct=3.0,
                   max_lots=1, max_trades_per_day=2, data_mode="real_readonly")
        with open(self.cfg, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        self.now = datetime.datetime(2026, 12, 8, 11, 0, tzinfo=risk_page.IST)

    def render(self, **query):
        return risk_page.render(urlencode(query), os.path.join(self.dir, "none.json"), self.now, self.cfg)

    def test_without_a_session_it_uses_your_limits_file_and_says_losses_are_unknown(self):
        html = self.render()
        self.assertIn("Maximum permissible risk now", html)
        self.assertIn("are not known", html)
        self.assertIn("There is no current recommendation", html)

    def test_your_own_spread_is_priced_and_marked_when_it_exceeds_the_budget(self):
        html = self.render(expiry="2026-12-15", ps_strike="26000", ps_price="60", pb_strike="25900", pb_price="35")
        for text in ("EXCEEDS THE RISK BUDGET", "Maximum loss per lot", "Permitted position size", "<b>0 lot(s)</b>",
                     "Transaction costs"):
            self.assertIn(text, html)

    def test_entering_more_risk_than_the_limit_says_the_limit_stays(self):
        self.assertIn("stays in force", self.render(risk_pct="10"))

    def test_bad_input_is_explained_and_never_echoed_unescaped(self):
        for query in ({"capital": "-5"}, {"risk_pct": "nan"}, {"lots": "1.5"}, {"lots": "100000000"}):
            self.assertIn("must be", self.render(**query), query)
        html = self.render(capital="'><script>x", expiry="<b>", ps_strike="<i>", ps_price="1")
        for raw in ("<script>x", "value='<b>", "<i>"):
            self.assertNotIn(raw, html)
        self.assertIn("cannot be priced", self.render(expiry="2026-12-15", ps_strike="26000", ps_price="60"))
        self.assertIn("that expiry has passed", self.render(expiry="2026-12-01", ps_strike="26000", ps_price="60",
                                                           pb_strike="25900", pb_price="35"))

    def test_without_a_limits_file_nothing_is_calculated(self):
        html = risk_page.render("", os.path.join(self.dir, "none.json"), self.now, os.path.join(self.dir, "missing.json"))
        self.assertIn("nothing is calculated", html)
        self.assertNotIn("Maximum permissible risk now", html)


class AdviceObeysTheBookTests(SessionBase):
    def advisor(self):
        s = self.session()
        return s, s.runner.advisor

    def next_check(self, s):
        return s.runner.advisor.at(T1230 + datetime.timedelta(seconds=10))

    def test_while_the_advice_book_holds_a_position_nothing_more_is_recommended(self):
        s, _ = self.advisor()
        self.assertEqual(s.runner.last_advice["status"], "TRADE")
        again = self.next_check(s)
        self.assertEqual((again["status"], again["reasons"][0]["code"]), ("NO_TRADE", "ADVICE_BOOK_LIMIT"))
        self.assertIsNone(again["trade"])

    def test_the_weeks_loss_stops_the_recommendation(self):
        s, advisor = self.advisor()
        cfg = advisor.ctx.cfg._replace(max_weekly_loss_pct=Dec("3"), max_weekly_loss_inr=Dec("15000"))
        advisor.ctx = advisor.ctx._replace(cfg=cfg)
        advisor.account = lambda: (ledger_mod.DayLedger(self.scen.day, cfg.account_capital_inr), Dec("15000"))
        out = self.next_check(s)
        self.assertEqual((out["status"], out["reasons"][0]["code"]), ("NO_TRADE", "ADVICE_BOOK_LIMIT"))

    def test_without_a_book_the_card_is_as_before(self):
        s, advisor = self.advisor()
        advisor.account = None
        self.assertEqual(self.next_check(s)["status"], "TRADE")


class SectionTests(SessionBase):
    def html(self, session=None, journal_dir=None):
        view, path = self.state_file(session or self.session())
        return view, live_ui.live_fragment(path, journal_dir or self.journals, now=T1230)

    def test_the_seven_sections_come_before_the_paper_shadow_book(self):
        _, html = self.html()
        order = [html.index("<section id=%s>" % key) for key in
                 ("advice", "today", "direction", "range", "chain", "risk", "pastdays", "shadow")]
        self.assertEqual(order, sorted(order))
        for target in re.findall(r"<a href='#(\w+)'>", html):
            if target != "direction":                       # the fixture has no direction evidence on some days
                self.assertTrue("<section id=%s>" % target in html, target)

    def test_the_overview_and_risk_figures_come_from_the_state(self):
        view, html = self.html()
        self.assertEqual(view["market_session"], "OPEN")
        self.assertEqual(view["real_limits"]["risk_per_trade_inr"], str(big_cfg().risk_per_trade_inr))
        self.assertEqual(view["real_limits"]["trades_today"], 1)
        for text in ("Market today", "India VIX", "GIFT NIFTY", "Future VWAP", "Open the risk calculator",
                     "1 made, 1 lot(s) open", "No day has been saved yet"):
            self.assertIn(text, html)

    def suggestion(self, change=None, later=0):
        view, path = self.state_file(self.session())
        if change:
            change(view)
            live_run.write_state(view, path)
        html = live_ui.live_fragment(path, self.journals, now=T1230 + datetime.timedelta(seconds=later))
        section = html[html.index("<section id=advice>"):html.index("<section id=today>")]
        taken = []
        for row in re.findall(r"<tr>(.*?)</tr>", section.split("</table>")[0], re.S):
            cells = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
            if cells and cells[2].endswith(("TAKE", "WAIT")):
                taken.append(cells[0])
        return section, taken

    def test_the_news_fold_shows_tagged_headlines_without_a_sentiment_label(self):
        items = [{"published": "2026-12-08T12:10:00+05:30", "age_minutes": 20, "importance": "HIGH", "phase": "market hours",
                  "tags": ["policy"], "heading": "RBI cuts repo rate", "stale": False},
                 {"published": "2026-12-07T18:00:00+05:30", "age_minutes": 1110, "importance": "LOW", "phase": "after close",
                  "tags": [], "heading": "Quarterly results scheduled", "stale": True}]

        def add(view):
            view["news"] = items
            view["direction"] = view.get("direction") or {"level": "NEUTRAL", "as_of": T1230.isoformat(), "coverage_pct": 50,
                                                          "confidence": "LOW", "score": "0", "factors": []}
        view, path = self.state_file(self.session())
        add(view)
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, self.journals, now=T1230)
        news = html[html.index("Headlines"):]
        for text in ("RBI cuts repo rate", "20 min", "18 h", "policy", "(stale)", "1 fresh high-importance",
                     "Not scored", "never as bullish or bearish"):
            self.assertIn(text, news)
        view["news"] = []
        live_run.write_state(view, path)
        self.assertIn("No headline has been received yet", live_ui.live_fragment(path, self.journals, now=T1230))

    def test_the_suggestion_names_the_strategy_to_take_and_marks_only_that_one(self):
        section, taken = self.suggestion()
        self.assertIn("Strategy suggestion: right now", section)
        self.assertIn("Take now: Iron Condor", section)
        self.assertIn("Limit price", section)
        self.assertEqual(taken, ["Iron Condor"])
        for name in ("Bull Put Spread", "Bear Call Spread", "No Trade"):
            self.assertIn(name, section)

    def test_expired_closed_or_old_advice_offers_nothing_to_take(self):
        section, taken = self.suggestion(later=90)
        self.assertIn("Do not take it now", section)
        self.assertEqual(taken, ["No Trade"])
        for change, later, words in ((lambda v: v.update(market_session="CLOSED"), 0, "the market is closed"),
                                     (None, 1200, "more than 10 minutes old")):
            section, taken = self.suggestion(change, later)
            self.assertIn(words, section)
            self.assertEqual(taken, ["No Trade"])
            self.assertNotIn("Limit price", section)
            self.assertNotIn("Take now", section)

    def test_expired_prices_are_labelled_expired_and_the_reason_says_so(self):
        section, _ = self.suggestion(later=90)
        self.assertIn(">EXPIRED</span>", section.replace("</i>", ">"))
        table = section.split("</table>")[0]
        condor = next(r for r in re.findall(r"<tr>(.*?)</tr>", table, re.S) if "Iron Condor" in r)
        self.assertIn("those prices have expired", condor)
        self.assertNotIn("every required condition passes", condor)

    def test_the_two_paper_books_are_told_apart(self):
        _, html = self.html()
        self.assertIn("Shadow book: open paper position", html)
        card = html[html.index("<section id=advice>"):html.index("<section id=today>")]
        self.assertIn("its strikes can differ", html)
        self.assertIn("so its strikes can differ", card)

    def test_fresh_prices_are_not_labelled_expired(self):
        section, _ = self.suggestion()
        self.assertNotIn("EXPIRED", section)

    def test_an_unconfirmed_pick_still_means_no_trade(self):
        def waiting(view):
            view["advice"].update(status="WAITING_CONFIRMATION", trade=None,
                                  reasons=[{"code": "AWAITING_CONFIRMATION", "text": "one more check"}])
        section, taken = self.suggestion(waiting)
        self.assertIn("Wait: Iron Condor is not confirmed yet", section)
        self.assertEqual(taken, ["Iron Condor", "No Trade"])
        self.assertNotIn("Limit price", section)

    def test_the_market_session_word_follows_the_clock(self):
        s = self.session()
        for clock, word in (("09:00", "NOT OPEN YET"), ("12:00", "OPEN"), ("23:00", "CLOSED")):
            hour, minute = map(int, clock.split(":"))
            self.assertEqual(s.snapshot(T1230.replace(hour=hour, minute=minute))["market_session"], word)

    def test_a_cheaper_limit_is_explained_in_the_risk_section(self):
        _, html = self.html(self.session(advice_cfg=tight_cfg()))
        self.assertIn("above your INR 100.00 per trade", html)

    def test_saved_days_show_on_the_page_and_on_the_history_page(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        history.build_day(self.scen.day, self.journals, self.dir, os.path.join(self.dir, "history"), ctx=self.ctx)
        _, html = self.html(s)
        self.assertIn("1 day(s) saved", html)
        status, full = dashboard.route(self.journals, "/history", None)
        self.assertEqual(status, 200)
        for text in ("Expected range", "Actual movement", "Your execution prices", "Maximum loss", "Iron Condor"):
            self.assertIn(text, full)

    def test_the_pages_are_reachable_and_a_state_without_limits_keeps_the_old_layout(self):
        view, path = self.state_file(self.session())
        self.assertEqual(dashboard.route(self.journals, "/risk", path)[0], 200)
        view["real_limits"] = None
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, now=T1230)
        self.assertNotIn("<section id=today>", html)
        self.assertEqual(html.count("<section id=range>"), 1)

    def test_text_from_the_state_and_history_is_escaped(self):
        view, path = self.state_file(self.session())
        view["day"] = "<script>1"
        view["market_session"] = "<img>"
        view["real_limits"]["max_lots_allowed"] = "<svg onload=1>"
        live_run.write_state(view, path)
        html = live_ui.live_fragment(path, now=T1230)
        row = {"day": "<script>2", "reading": {"level": "<b>"}, "actual": None, "advice": {"trade_checks": 0},
               "advice_book": {"net_pnl_inr": "0"}, "paper_book": {"net_pnl_inr": "0"}, "your_fills": None,
               "direction_result": None, "range_result": None}
        for text in (html, panels_ui.history_page([row])):
            for raw in ("<script>", "<img>", "<svg onload", "<td><b></td>"):
                self.assertNotIn(raw, text)


class RangeChartTests(SessionBase):
    EXPECTED = {"spot": "26000", "conservative_points": "100", "base_points": "200", "wide_points": "400"}

    def test_the_bands_price_and_near_zones_are_drawn(self):
        svg = charts.range_svg("26050", self.EXPECTED, "25900", "26500")
        for text in ("Conservative range: 25,900 to 26,100", "Base range: 25,800 to 26,200", "Wide range: 25,600 to 26,400",
                     "now 26,050.00", "support 25,900", "resistance 26,500", "base low 25,800", "base high 26,200"):
            self.assertIn(text, svg)

    def test_a_far_zone_does_not_squeeze_the_chart_and_nothing_is_drawn_without_data(self):
        self.assertNotIn("resistance", charts.range_svg("26050", self.EXPECTED, None, "28000"))
        self.assertEqual(charts.range_svg(None, self.EXPECTED), "")
        self.assertEqual(charts.range_svg("26000", {"spot": "26000"}), "")
