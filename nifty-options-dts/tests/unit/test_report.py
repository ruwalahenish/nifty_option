"""Paper reports: which days count, false signals, missed opportunities, and what is never claimed. Offline."""
import datetime
from decimal import Decimal as Dec

from nifty_core.history import outcome, report
from tests._base import NoNetworkTestCase
from tests.unit.test_history import advice, day_of

MONDAY = datetime.date(2026, 12, 7)
DAY = datetime.date(2026, 12, 8)


def watched(first="09:45", last="15:15", skip=()):
    """One advice record for every 5-minute check from `first` to `last`; those in `skip` had unusable data."""
    t = datetime.datetime.combine(DAY, datetime.time.fromisoformat(first))
    end = datetime.datetime.combine(DAY, datetime.time.fromisoformat(last))
    out = []
    while t <= end:
        record = advice(t.strftime("%H:%M"))
        if t.strftime("%H:%M") in skip:
            record["reasons"] = [{"code": "DATA_NOT_USABLE", "text": "the feed is frozen"}]
        out.append(record)
        t += datetime.timedelta(minutes=5)
    return out


def trade(net, at="10:00", exit_reason="TARGET", administrative=False):
    return {"opened_at": "2026-12-08T%s:00+05:30" % at, "exit_reason": exit_reason, "net": net, "legs": [],
            "administrative": administrative}


def row(records=None, close="26000", paper=(), book=(), **kw):
    return outcome.build(DAY, watched() if records is None else records, day_of(close, **kw), list(paper), list(book),
                         Dec("0.25"), assumptions={"advice_book": {"slippage_points_per_leg": "0.5",
                                                                   "risk_per_trade_inr": "1000.00"}})


class SessionTests(NoNetworkTestCase):
    def test_a_day_watched_to_the_close_counts(self):
        r = row()
        self.assertEqual(r["advice"]["coverage"]["usable_checks"], 67)
        self.assertEqual(r["advice"]["coverage"]["expected_checks"], 67)
        self.assertIsNone(report.session_problem(r))

    def test_a_late_start_an_early_stop_a_bad_feed_or_missing_candles_do_not(self):
        self.assertIn("first check was at 10:05", report.session_problem(row(watched(first="10:05"))))
        self.assertIsNone(report.session_problem(row(watched(first="10:00"))))
        self.assertIn("last check was at 14:00", report.session_problem(row(watched(last="14:00"))))
        frozen = [w["decision_time"][11:16] for w in watched()][10:30]            # 20 of 67 unusable: 70% left
        self.assertIn("47 of 67", report.session_problem(row(watched(skip=frozen))))
        self.assertIn("do not reach the close", report.session_problem(row(last="13:00")))

    def test_two_checks_in_one_slot_count_once_and_an_older_row_is_not_counted(self):
        twice = watched() + watched()
        self.assertEqual(row(twice)["advice"]["coverage"]["usable_checks"], 67)
        old = row()
        del old["advice"]["coverage"]
        self.assertIn("not recorded", report.session_problem(old))
        self.assertEqual(report.summary([old])["sessions"], 0)


class SignalTests(NoNetworkTestCase):
    def test_a_losing_recommendation_and_a_wrong_direction_are_false_signals(self):
        found = report.signals(row(close="25800", book=[trade("-640.00", exit_reason="STOP_LOSS")]))
        self.assertEqual(len(found["false"]), 2)
        self.assertIn("lost INR 640.00 (exit: stop loss)", found["false"][0])
        self.assertIn("read as bullish, but the market went down", found["false"][1])

    def test_refused_entries_are_split_into_missed_and_avoided(self):
        r = row(close="26200", paper=[trade("500.00", "10:00"), trade("-300.00", "11:00"),
                                      trade("900.00", "12:00", administrative=True)])
        found = report.signals(r)
        self.assertEqual((len(found["missed"]), len(found["avoided"]), found["false"]), (1, 1, []))
        self.assertIn("gained INR 500.00", found["missed"][0])
        self.assertIn("nothing qualified", found["missed"][0])
        self.assertIn("lost INR 300.00", found["avoided"][0])

    def test_a_position_closed_because_the_runner_stopped_is_not_judged(self):
        r = row(book=[trade("-100.00", exit_reason="RUNNER_STOPPED", administrative=True), trade("200.00", "11:00")])
        book = report.summary([r])["advice_book"]
        self.assertEqual((book["trades"], book["won"], book["lost"], book["net_inr"], book["not_judged"]),
                         (1, 1, 0, "200.00", 1))


class TextTests(NoNetworkTestCase):
    def test_the_daily_report_compares_the_range_and_states_its_assumptions(self):
        r = row(close="26100", low="25900", high="26150")
        text = report.daily_text(r, [r])
        for part in ("Counts as a paper session: yes", "1 of the 30 needed", "predicted 25820 to 26180 at 09:45",
                     "the day traded 25900 to 26150 and closed 26100", "within base", "False signals: 0",
                     "slippage 0.5 points", "simulated"):
            self.assertIn(part, text)

    def test_no_performance_statement_is_made_from_few_trades(self):
        r = row(book=[trade("900.00")])
        s = report.summary([r])
        self.assertIn("TOO FEW TRADES (1 of the 30 needed)", s["verdict"])
        self.assertNotIn("%", report.weekly_text([r], DAY))

    def test_the_week_holds_its_own_days_and_names_the_missing_ones(self):
        before = row()
        before["day"] = "2026-12-04"                       # the Friday before
        text = report.weekly_text([before, row()], DAY, ["2026-12-07"])
        self.assertIn("week 2026-12-07 to 2026-12-11", text)
        self.assertIn("THIS WEEK: 1 day(s) saved, 1 counted", text)
        self.assertIn("2026-12-07  no record", text)
        self.assertNotIn("2026-12-04  ", text)
        self.assertIn("ALL DAYS SO FAR: 2 saved, 2 counted", text)
        self.assertEqual(report.week_of(datetime.date(2026, 12, 13))[0], MONDAY)

    def test_enough_sessions_is_still_not_called_proof(self):
        self.assertIn("not the same as showing", report.progress_text(30))
        self.assertIn("29 of the 30 needed", report.progress_text(29))
