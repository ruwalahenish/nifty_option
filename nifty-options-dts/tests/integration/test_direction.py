"""Direction and scorecard in the running system: the advice rule, the paper book's record, the page and pre-market."""
import datetime
import json
import os
import shutil
import tempfile
from decimal import Decimal as Dec
from unittest import mock

from nifty_core import pipeline
from nifty_core.direction import engine as D
from nifty_core.journal import journal as J
from nifty_core.live_session import LiveSession
from nifty_core.market.ist import parse_ist
from nifty_core.selector import params as SP
from nifty_live import context_recorder, live_run, premarket
from nifty_live import upstox_reader as ur
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_adaptive_pipeline import DAY, Base
from tests.integration.test_advisory import advisory_ctx
from tests.integration.test_pipeline import big_cfg
from tests.unit.test_selector import values
from tools import live_ui

T1230 = parse_ist("%s 12:30" % DAY)
STEP = datetime.timedelta(seconds=10)
TOKEN = "TESTTOKEN-not-a-real-secret"


def with_level(level):
    """The real engine's reading with only the level replaced, so the rule can be tested on a fixture."""
    real = D.evaluate

    def fake(*args, **kw):
        out = real(*args, **kw)
        out["level"] = level
        return out
    return mock.patch.object(D, "evaluate", fake)


class RuleTests(Base):
    def advice(self, level, rule=True):
        scen = sc.scenario("sideways")
        ctx = advisory_ctx()._replace(advice_direction_rule=rule)
        runner = pipeline.DayRunner(sc.provider("sideways"), scen.day, ctx, os.path.join(self.dir, "trader"),
                                    J.Journal(self.path, "fixture", "d1"), auto_entry=True, advice_cfg=big_cfg())
        runner.start(T1230)
        with with_level(level):
            runner.tick(T1230)
            runner.tick(T1230 + STEP)
        return runner, [x["payload"] for x in self.records("ADVICE")][-1]

    def test_the_advisory_profile_turns_the_rule_on(self):
        self.assertTrue(pipeline.load_context(big_cfg(), "fixture", "advisory").advice_direction_rule)
        self.assertFalse(pipeline.load_context(big_cfg(), "fixture", "adaptive").advice_direction_rule)

    def test_a_condor_is_refused_on_a_strongly_one_sided_day_while_the_paper_book_still_trades(self):
        runner, advice = self.advice(D.STRONG_BULLISH)
        self.assertEqual(advice["status"], "NO_TRADE")
        self.assertEqual(advice["reasons"][0]["code"], "AGAINST_DIRECTION")
        self.assertEqual(runner.entries, 1)
        decision = self.decisions()[-1]
        self.assertIs(decision["direction_agrees"], False)
        self.assertEqual(decision["direction"]["level"], D.STRONG_BULLISH)

    def test_a_neutral_day_lets_the_condor_through(self):
        _, advice = self.advice(D.NEUTRAL)
        self.assertEqual(advice["status"], "TRADE", advice["reasons"])
        self.assertTrue(advice["direction_must_agree"])

    def test_when_the_direction_cannot_be_judged_there_is_no_advice_to_trade(self):
        _, advice = self.advice(D.UNAVAILABLE)
        self.assertEqual((advice["status"], advice["reasons"][0]["code"]), ("NO_TRADE", "DIRECTION_UNAVAILABLE"))

    def test_without_the_rule_the_direction_changes_nothing(self):
        _, advice = self.advice(D.STRONG_BEARISH, rule=False)
        self.assertEqual(advice["status"], "TRADE")

    def test_the_scorecard_has_nine_factors_and_says_what_it_is_not(self):
        _, advice = self.advice(D.NEUTRAL)
        cards = {c["strategy"]: c for c in advice["scorecard"]}
        condor = cards["Iron Condor"]
        self.assertEqual(len(condor["factors"]), 9)
        points = {f["name"]: f["points"] for f in condor["factors"]}
        self.assertEqual(points["Directional alignment"], 2)
        self.assertEqual(points["Technical confirmation"], 2)
        self.assertIsNone(points["Expected-range alignment"])                # no India VIX in the fixture
        judged = [v for v in points.values() if v is not None]
        self.assertEqual(condor["judged"], len(judged))
        self.assertEqual(condor["score"], int(100 * sum(judged) / (2 * len(judged))))
        self.assertEqual(len(cards), 2)                                       # the credit spread too, though it fails


class PageTests(Base):
    def page(self, change=None):
        scen = sc.scenario("sideways")
        ctx = advisory_ctx()
        ctx = ctx._replace(selector_params=SP.build_params(values(entry_confirmations=1)))
        session = LiveSession(ctx, os.path.join(self.dir, "trader"), J.Journal(self.path, "fixture", "p"), scen.day,
                              auto_entry=True, advice_cfg=big_cfg())
        session.step(T1230, scen)
        view = session.snapshot(T1230)
        view.update(mode="LIVE", written_at=T1230.isoformat())
        if change:
            change(view)
        path = os.path.join(self.dir, "state.json")
        live_run.write_state(view, path)
        return view, live_ui.live_fragment(path, now=T1230)

    def test_the_page_shows_direction_and_scorecard(self):
        view, html = self.page()
        self.assertIsNotNone(view["direction"])
        for text in ("Market direction", "Every factor", "not a forecast", "Scorecard of each strategy",
                     "not a probability of winning"):
            self.assertIn(text, html)

    def test_headlines_and_other_vendor_text_are_escaped(self):
        def poison(view):
            view["premarket"] = {"collected_at": "%sT08:45:00+05:30" % DAY, "gift_nifty": {"last": "<b>", "prev_close": "1"},
                                 "global": {"<script>x</script>": None}, "flows": {},
                                 "news": [{"published": "<script>", "heading": "<script>alert(1)</script>"}],
                                 "problems": ["<script>y</script>"]}
        _, html = self.page(poison)
        self.assertIn("Pre-market snapshot", html)
        self.assertNotIn("<script>", html)


def vendor(url, headers, timeout):
    stamp = int(parse_ist("2026-12-07 00:00").timestamp() * 1000)
    if "/market-quote/" in url:
        data = {key.replace("|", ":"): {"instrument_token": key, "last_price": 101.0, "net_change": 1.0,
                                        "last_trade_time": str(int(parse_ist("2026-12-08 08:40").timestamp() * 1000))}
                for _, key in context_recorder.KEYS}
    elif "/market/" in url:
        segment = "NSE_FO|INDEX_FUTURES" if "INDEX_FUTURES" in url else "NSE_EQ|CASH"
        data = {segment: [{"time_stamp": stamp, "buy_amount": 120.5, "sell_amount": 100.0,
                           "total_long_contracts": 10, "total_short_contracts": 30}]}
    elif "/news" in url:
        recent = int(parse_ist("2026-12-07 18:00").timestamp() * 1000)
        old = int(parse_ist("2026-11-20 18:00").timestamp() * 1000)
        data = {"a": [{"heading": "New", "published_time": recent}, {"heading": "Old", "published_time": old}],
                "b": [{"heading": "New", "published_time": recent}]}
    elif "/instruments/search" in url:
        data = [{"underlying_key": ur.NIFTY_KEY, "instrument_type": "FUT", "expiry": "2026-12-29", "instrument_key": "F"}]
    elif "/intraday/" in url:
        data = {"candles": [["2026-12-08T09:20:00+05:30", 2, 3, 1, 2, 900, 0], ["2026-12-08T09:15:00+05:30", 2, 3, 1, 2, 800, 0],
                            ["2026-12-07T15:25:00+05:30", 2, 3, 1, 2, 700, 0]]}
    else:
        data = {"candles": [["2026-12-07T00:00:00+05:30", 10, 12, 9, 11], ["2026-12-04T00:00:00+05:30", 9, 11, 8, 10]]}
    return 200, json.dumps({"status": "success", "data": data}).encode()


class PreMarketTests(NoNetworkTestCase):
    def setUp(self):
        super(PreMarketTests, self).setUp()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_the_report_is_provisional_and_saved(self):
        events = os.path.join(self.dir, "events.json")
        with open(events, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1, "kind": "EVENT_CALENDAR", "reviewed_through": None, "reviewed_on": None,
                       "events": []}, fh)
        text, doc = premarket.build(TOKEN, self.dir, parse_ist("2026-12-08 08:45"), events, vendor)
        for part in ("PRE-MARKET REPORT", "DIRECTION (provisional)", "confidence LOW", "GIFT NIFTY: 101.00 (+1.00%",
                     "FII cash: net +20 crore on 2026-12-07", "Previous day 2026-12-07: close 11", "Headlines (not scored)",
                     "WARNING:"):
            self.assertIn(part, text)
        self.assertNotIn(TOKEN, text + json.dumps(doc))
        self.assertIn("Events today: NOT KNOWN (calendar not reviewed)", text)
        self.assertNotIn("UNKNOWN EVENTS", text)
        self.assertEqual([n["heading"] for n in doc["news"]], ["New"])        # once, and only the recent one
        self.assertEqual(premarket.load(self.dir), doc)

    def test_the_post_market_report_has_todays_flows_the_headlines_since_the_close_and_tomorrows_events(self):
        events = os.path.join(self.dir, "events.json")
        with open(events, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1, "kind": "EVENT_CALENDAR", "reviewed_through": "2026-12-31", "reviewed_on": "2026-12-01",
                       "events": [{"date": "2026-12-09", "name": "US CPI", "impact": "MEDIUM"},
                                  {"date": "2026-12-09", "name": "Fed decision", "impact": "HIGH"}]}, fh)

        def after(url, headers, timeout):
            if "/news" in url:
                held = [("Before close", "2026-12-08 12:00"), ("After close", "2026-12-08 16:10")]
                data = {"a": [{"heading": h, "published_time": int(parse_ist(t).timestamp() * 1000)} for h, t in held]}
                return 200, json.dumps({"status": "success", "data": data}).encode()
            if "/market/" in url and "INDEX_FUTURES" not in url:
                stamp = int(parse_ist("2026-12-08 00:00").timestamp() * 1000)
                row = {"time_stamp": stamp, "buy_amount": 300.0, "sell_amount": 100.0}
                return 200, json.dumps({"status": "success", "data": {"NSE_EQ|CASH": [row]}}).encode()
            return vendor(url, headers, timeout)
        with self.assertRaises(SystemExit):                                     # before the close it refuses
            premarket.postmarket(TOKEN, self.dir, parse_ist("2026-12-08 14:00"), events, after)
        text, doc = premarket.postmarket(TOKEN, self.dir, parse_ist("2026-12-08 16:30"), events, after)
        for part in ("POST-MARKET REPORT", "close was 15:40", "FII cash: net +200 crore on 2026-12-08",
                     "Next trading day 2026-12-09: Fed decision (HIGH), US CPI (MEDIUM)", "After close"):
            self.assertIn(part, text)
        self.assertNotIn("Before close", text)
        self.assertNotIn("not published yet", text)
        self.assertNotIn(TOKEN, text + json.dumps(doc))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "postmarket.json")))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "premarket.json")))   # the pre-market snapshot is untouched

    def test_a_snapshot_from_before_the_open_is_kept(self):
        first = premarket.ensure(TOKEN, self.dir, parse_ist("2026-12-08 08:45"), datetime.time(9, 15), vendor)
        later = premarket.ensure(TOKEN, self.dir, parse_ist("2026-12-08 11:00"), datetime.time(9, 15), vendor)
        self.assertEqual(later, first)

    def test_a_failed_collection_neither_replaces_a_good_snapshot_nor_sticks(self):
        def down(url, headers, timeout):
            return 500, b"no"
        before, after = datetime.time(9, 15), parse_ist("2026-12-08 11:00")
        empty = premarket.ensure(TOKEN, self.dir, parse_ist("2026-12-08 08:30"), before, down)
        self.assertEqual(empty["global"], {})
        good = premarket.ensure(TOKEN, self.dir, after, before, vendor)               # taken again, although late
        self.assertTrue(good["global"])
        os.remove(os.path.join(self.dir, "premarket.json"))
        early = premarket.ensure(TOKEN, self.dir, parse_ist("2026-12-08 08:30"), before, vendor)
        self.assertEqual(premarket.ensure(TOKEN, self.dir, parse_ist("2026-12-08 09:00"), before, down), early)

    def test_a_failing_service_is_listed_not_filled_in(self):
        def down(url, headers, timeout):
            return 500, b"no"
        doc = premarket.collect(TOKEN, parse_ist("2026-12-08 08:45"), down)
        self.assertEqual((doc["gift_nifty"], doc["global"], doc["flows"], doc["news"]), (None, {}, {}, []))
        self.assertEqual(len(doc["problems"]), 5)

    def test_future_candles_keep_volume_and_only_todays_completed_ones(self):
        recorder = context_recorder.ContextRecorder(TOKEN, self.dir, datetime.date(2026, 12, 8), vendor)
        recorder.start()
        recorder.write_future_bars(parse_ist("2026-12-08 09:22"))
        self.assertEqual([(b["start"][11:16], b["volume"]) for b in recorder.section()["future_bars"]], [("09:15", 800)])
        self.assertTrue(os.path.exists(os.path.join(self.dir, "future_candles.csv")))
