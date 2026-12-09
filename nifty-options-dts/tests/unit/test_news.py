"""Headlines: tagging, repeats, first-seen times, no look-ahead, the caution and the wait they cause, and collection. Offline."""
import datetime as dt
import json
import os
import tempfile

from nifty_core import news
from nifty_core.advisory import advice
from nifty_core.context import market as M
from nifty_core.direction import engine as D
from nifty_core.errors import DataValidationError
from nifty_live import context_recorder as cr
from tests._base import NoNetworkTestCase
from tests.unit.test_context_recorder import FUT, Service, T0, TOKEN
from tests.unit.test_direction import NOON, bullish_inputs, params
from tools import live_ui

RULES = news.load_rules()
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def at(hhmm, day="2026-11-05"):
    return dt.datetime.fromisoformat("%sT%s:00+05:30" % (day, hhmm))


def item(heading, published, seen=None, importance="HIGH"):
    return {"heading": heading, "published": published.isoformat(), "seen_at": (seen or published).isoformat(),
            "importance": importance, "tags": ["policy"], "source": "test"}


class TaggingTests(NoNetworkTestCase):
    def tag(self, heading):
        return news.classify(heading, RULES)

    def test_policy_geopolitical_and_stress_words_are_high_importance(self):
        self.assertEqual(self.tag("RBI keeps repo rate unchanged at 5.5%"), ("HIGH", ["policy"]))
        self.assertEqual(self.tag("Ceasefire talks collapse as missiles hit the border")[0], "HIGH")
        self.assertEqual(self.tag("Sensex plunges 900 points; markets crashed in late trade"), ("HIGH", ["market stress"]))

    def test_company_and_macro_words_are_medium_and_everything_else_low(self):
        self.assertEqual(self.tag("Reliance Q2 results beat estimates"), ("MEDIUM", ["company"]))
        self.assertEqual(self.tag("India CPI inflation eases in November")[0], "MEDIUM")
        self.assertEqual(self.tag("Infosys enters a collaboration with Titan Group on AI"), ("LOW", []))

    def test_words_match_whole_words_so_look_alikes_do_not_fire(self):
        self.assertEqual(self.tag("Analyst warning on valuations")[0], "LOW")                    # not "war"
        self.assertEqual(self.tag("Federal Bank shares rise")[0], "LOW")                         # not "fed"
        self.assertEqual(self.tag("Fed holds rates; Nifty steady")[0], "HIGH")

    def test_nothing_is_called_bullish_or_bearish(self):
        for heading in ("Sensex climbs 350 points", "Nifty tumbles 2%"):
            self.assertEqual(set(news.merge([], [(at("10:00"), heading)], at("10:01"), RULES)[0]),
                             {"heading", "published", "seen_at", "importance", "tags", "source"})

    def test_bad_rules_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            for values in ({"stale_hours": 24, "high": {}, "medium": {"a": ["x"]}},
                           {"stale_hours": 0, "high": {"a": ["x"]}, "medium": {"a": ["x"]}},
                           {"stale_hours": 24, "high": {"a": [""]}, "medium": {"a": ["x"]}}):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"schema_version": 1, "kind": "NEWS_RULES", "values": values}, fh)
                with self.assertRaises(Exception):
                    news.load_rules(path)


class MergeTests(NoNetworkTestCase):
    def test_a_repeat_is_dropped_and_keeps_its_first_seen_time(self):
        first = news.merge([], [(at("10:00"), "RBI keeps repo rate unchanged")], at("10:01"), RULES)
        again = news.merge(first, [(at("10:00"), "RBI keeps repo rate unchanged"),
                                   (at("10:02"), "repo rate unchanged, RBI keeps")], at("10:20"), RULES)
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["seen_at"], at("10:01").isoformat())

    def test_different_stories_are_both_kept_newest_first(self):
        got = news.merge([], [(at("09:00"), "TCS wins a large order"), (at("09:30"), "Infosys signs a deal")], at("10:00"), RULES)
        self.assertEqual([i["heading"] for i in got], ["Infosys signs a deal", "TCS wins a large order"])

    def test_old_items_go_and_a_publication_time_in_the_future_is_refused(self):
        old = at("10:00", "2026-11-01")
        got = news.merge([], [(old, "Old news"), (at("12:00"), "Not yet published")], at("10:01"), RULES)
        self.assertEqual(got, [])

    def test_stale_and_phase(self):
        opened, closed = at("09:15"), at("15:30")
        morning = news.describe(item("a", at("08:00")), at("10:00"), opened, closed)
        self.assertEqual((morning["phase"], morning["age_minutes"], morning["stale"]), ("pre-market", 120, False))
        self.assertEqual(news.describe(item("a", at("11:00")), at("12:00"), opened, closed)["phase"], "during market")
        self.assertEqual(news.describe(item("a", at("16:00")), at("17:00"), opened, closed)["phase"], "post-market")
        self.assertTrue(news.describe(item("a", at("10:00", "2026-11-03")), at("10:00"), opened, closed)["stale"])


class NoLookAheadTests(NoNetworkTestCase):
    def test_an_item_is_not_visible_before_it_was_received(self):
        held = [item("RBI surprise", at("10:00"), seen=at("10:05"))]
        self.assertEqual(news.visible(held, at("10:04")), [])
        self.assertEqual(len(news.visible(held, at("10:05"))), 1)

    def test_fresh_high_needs_high_importance_and_publication_in_the_window(self):
        held = [item("fresh high", at("10:00")), item("older high", at("09:30")),
                item("fresh medium", at("10:05"), importance="MEDIUM")]
        self.assertEqual([i["heading"] for i in news.fresh_high(held, at("10:10"), 30)], ["fresh high", "older high"][:1])
        self.assertEqual([i["heading"] for i in news.fresh_high(held, at("10:30"), 30)], ["fresh high"])    # exactly 30 min: in
        self.assertEqual(news.fresh_high(held, at("10:31"), 30), [])

    def test_the_context_refuses_a_malformed_item(self):
        good = item("x", at("10:00"))
        self.assertEqual(M.parse({"news": [good]}, dt.date(2026, 11, 5)).news[0]["heading"], "x")
        for bad in (dict(good, importance="SHOUTING"), dict(good, seen_at="soon"), {"heading": 1}):
            with self.assertRaises(DataValidationError):
                M.parse({"news": [bad]}, dt.date(2026, 11, 5))


class CautionAndWaitTests(NoNetworkTestCase):
    def run_with(self, held):
        inputs = bullish_inputs()
        inputs["context"] = inputs["context"]._replace(news=tuple(held))
        return D.evaluate(NOON, params(), **inputs)

    def test_a_fresh_high_headline_is_a_caution_and_a_flag_but_changes_no_vote(self):
        plain = self.run_with([])
        flagged = self.run_with([item("RBI cuts repo rate by 25 bps", NOON - dt.timedelta(minutes=10))])
        self.assertEqual([f["vote"] for f in plain["factors"]], [f["vote"] for f in flagged["factors"]])
        self.assertEqual((plain["level"], plain["score"]), (flagged["level"], flagged["score"]))
        self.assertEqual(plain["news_flags"], [])
        self.assertEqual(flagged["news_flags"][0]["heading"], "RBI cuts repo rate by 25 bps")
        self.assertTrue(any("High-importance headline at 10:05" in c for c in flagged["cautions"]))
        self.assertEqual(D.summary(flagged)["news_flags"], 1)

    def test_an_old_or_unreceived_headline_is_not_a_flag(self):
        self.assertEqual(self.run_with([item("RBI cuts repo rate", NOON - dt.timedelta(hours=2))])["news_flags"], [])
        late = item("RBI cuts repo rate", NOON - dt.timedelta(minutes=5), seen=NOON + dt.timedelta(minutes=1))
        self.assertEqual(self.run_with([late])["news_flags"], [])

    def test_the_advice_waits_while_a_headline_is_fresh(self):
        flagged = self.run_with([item("RBI cuts repo rate by 25 bps", NOON - dt.timedelta(minutes=10))])
        code, text = advice.news_veto(flagged)
        self.assertEqual(code, "NEWS_FLAG")
        self.assertIn("RBI cuts repo rate by 25 bps", text)
        self.assertIsNone(advice.news_veto(self.run_with([])))


def news_service(headlines, calls):
    class WithNews(Service):
        def __call__(self, url, headers, timeout):
            if "/v2/news" in url:
                calls.append(url)
                if "news" in self.fail:
                    return 500, b"down"
                rows = [{"heading": h, "published_time": str(int(p.timestamp() * 1000))} for p, h in headlines]
                return 200, json.dumps({"status": "success", "data": {"NSE_EQ|INE002A01018": rows}}).encode()
            return super(WithNews, self).__call__(url, headers, timeout)
    return WithNews()


class CollectionTests(NoNetworkTestCase):
    HEADLINES = [(T0 - dt.timedelta(minutes=5), "RBI cuts repo rate by 25 bps"),
                 (T0 - dt.timedelta(hours=1), "Infosys signs a deal with Titan")]

    def test_headlines_are_fetched_every_ten_minutes_tagged_and_kept(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), news_service(self.HEADLINES, calls), news_rules=RULES)
            c.start()
            c.poll(T0)
            c.poll(T0 + dt.timedelta(minutes=5))
            self.assertEqual(len(calls), 1)                                   # not at every poll
            c.poll(T0 + dt.timedelta(minutes=10))
            self.assertEqual(len(calls), 2)
            self.assertEqual([(i["importance"], i["seen_at"]) for i in c.news],
                             [("HIGH", T0.isoformat()), ("LOW", T0.isoformat())])    # the first-seen time survives a refetch
            self.assertEqual(len(c.section()["news"]), 2)
            M.parse(c.section(), T0.date())                                   # and the scenario accepts it
            with open(os.path.join(d, cr.NEWS_FILE), encoding="utf-8") as fh:
                self.assertEqual(len(json.load(fh)), 2)

    def test_a_restart_keeps_what_was_already_seen(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            first = cr.ContextRecorder(TOKEN, d, T0.date(), news_service(self.HEADLINES, calls), news_rules=RULES)
            first.start()
            first.poll(T0)
            again = cr.ContextRecorder(TOKEN, d, T0.date(), news_service(self.HEADLINES, calls), news_rules=RULES)
            again.start()
            again.poll(T0 + dt.timedelta(minutes=30))
            self.assertEqual({i["seen_at"] for i in again.news}, {T0.isoformat()})

    def test_a_news_failure_is_reported_and_never_raised(self):
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), news_service([], []).__class__(fail=("news",)), news_rules=RULES)
            c.start()
            c.poll(T0)
            self.assertIn("news failed", c.problem)
            self.assertEqual(c.news, [])

    def test_without_rules_nothing_is_fetched_and_the_section_has_no_news(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), news_service(self.HEADLINES, calls))
            c.start()
            c.poll(T0)
            self.assertEqual(calls, [])
            self.assertNotIn("news", c.section())

    def test_a_forced_refresh_after_the_close_is_taken_at_once(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), news_service(self.HEADLINES, calls), news_rules=RULES)
            c.start()
            c.poll(T0)
            c.refresh_news(T0 + dt.timedelta(minutes=1), force=True)
            self.assertEqual(len(calls), 2)


class PageTests(NoNetworkTestCase):
    def test_the_headline_table_shows_age_and_tag_and_says_it_is_not_scored(self):
        shown = [dict(item("RBI cuts repo rate", at("10:05")), age_minutes=10, phase="during market", stale=False),
                 dict(item("Old story", at("09:00", "2026-11-03")), importance="LOW", tags=[], age_minutes=3000,
                      phase="pre-market", stale=True)]
        html = live_ui._news_fold(shown)
        self.assertIn("RBI cuts repo rate", html)
        self.assertIn("HIGH", html)
        self.assertIn("10 min", html)
        self.assertIn("(stale)", html)
        self.assertIn("Not scored", html)
        self.assertNotIn("bullish headline", html)

    def test_an_empty_list_says_so_instead_of_inventing_news(self):
        self.assertIn("No headline has been received", live_ui._news_fold([]))
