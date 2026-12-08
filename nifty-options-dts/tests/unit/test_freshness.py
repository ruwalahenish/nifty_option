"""A frozen or delayed feed must look old, whatever the time at which this computer asked."""
import csv
import datetime as dt
import os
import tempfile

from nifty_live import candle_guard, freshness, live_run, recorder
from tests._base import NoNetworkTestCase
from tests.unit.test_live_recorder import TOKEN, FakeTransport

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 11, 5, 11, 0, tzinfo=IST)
SEC = dt.timedelta(seconds=1)


def rows(bid="150.1"):
    return [{"strike": 25000, "type": "CE", "bid": bid, "ask": "151", "ltp": "150.5", "bid_qty": "75",
             "ask_qty": "75", "volume": "10"}]


class FreshnessTests(NoNetworkTestCase):
    def test_unchanged_quotes_keep_the_time_they_were_first_seen(self):
        f = freshness.FeedFreshness(60)
        self.assertEqual(f.quoted_at(T0, "25055", rows()), T0)
        self.assertEqual(f.quoted_at(T0 + 90 * SEC, "25055", rows()), T0)
        self.assertEqual(f.quoted_at(T0 + 95 * SEC, "25055", rows("150.2")), T0 + 95 * SEC)

    def test_a_lagging_exchange_clock_dates_the_quotes(self):
        f = freshness.FeedFreshness(60)
        self.assertEqual(f.quoted_at(T0, "25055", rows(), T0 - 5 * SEC), T0)
        self.assertEqual(f.quoted_at(T0 + 5 * SEC, "25056", rows(), T0 - 300 * SEC), T0 - 300 * SEC)

    def test_a_quote_is_never_dated_in_the_future(self):
        f = freshness.FeedFreshness(60)
        self.assertEqual(f.quoted_at(T0, "25055", rows(), T0 + 2 * SEC), T0)

    def test_new_entries_are_refused_without_proof_of_a_current_feed(self):
        f = freshness.FeedFreshness(60)
        f.quoted_at(T0, "25055", rows())
        self.assertIsNone(f.problem(T0 + SEC, T0))
        self.assertIn("no exchange time", f.problem(T0, None))
        self.assertIn("behind", f.problem(T0 + 90 * SEC, T0))
        self.assertIn("not changed", f.problem(T0 + 90 * SEC, T0 + 89 * SEC))

    def test_the_slot_gate_skips_only_what_the_candle_guard_let_through(self):
        f = freshness.FeedFreshness(60)
        go, wait = candle_guard.Verdict(candle_guard.GO, "final"), candle_guard.Verdict(candle_guard.WAIT, "settling")
        self.assertEqual(live_run.feed_gate(go, f, T0, T0).state, candle_guard.GO)
        self.assertEqual(live_run.feed_gate(go, f, T0, None).state, candle_guard.SKIP)
        self.assertIs(live_run.feed_gate(wait, f, T0, None), wait)

    def test_the_recording_keeps_the_old_quote_time_while_nothing_changes(self):
        f = freshness.FeedFreshness(60)
        with tempfile.TemporaryDirectory() as d:
            for t in (T0, T0 + 30 * SEC):
                recorder.record_snapshot(TOKEN, d, t, "2026-11-10", 1000, FakeTransport(), freshness=f)
            with open(os.path.join(d, "chain.csv"), encoding="utf-8") as fh:
                got = list(csv.DictReader(fh))
        self.assertEqual({r["snapshot_time"] for r in got}, {T0.isoformat(), (T0 + 30 * SEC).isoformat()})
        self.assertEqual({r["timestamp"] for r in got}, {T0.isoformat()})
