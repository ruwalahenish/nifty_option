"""ATR, 15-minute bars, the market context and the three expected-range estimates, with hand-worked figures. Offline."""
import datetime as dt
import json
import os
import tempfile
from collections import namedtuple
from decimal import Decimal as Dec

from nifty_core.context import market
from nifty_core.data.models import Candle
from nifty_core.errors import DataValidationError
from nifty_core.indicators import core as indicators
from nifty_core.market.ist import parse_ist
from nifty_core.ranges import engine as ranges
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tools import csv_to_scenario

Bar = namedtuple("Bar", "high low close")
CHAIN = sc.provider("sideways").get_option_chain(as_of=parse_ist("2026-09-23 12:30"))
AS_OF = parse_ist("2026-09-23 12:30")
DAY = AS_OF.date()


def daily(n=20, high=26200, low=26000, close=26100):
    """n daily candles ending on the previous trading day, each with a true range of high - low."""
    days, d = [], sc.calendar().previous_trading_day(DAY)
    for _ in range(n):
        days.append(d)
        d = sc.calendar().previous_trading_day(d)
    return [{"date": d.isoformat(), "open": str(close), "high": str(high), "low": str(low), "close": str(close)}
            for d in reversed(days)]


def section(vix="15.87", vix_time="2026-09-23T12:29:55+05:30", days=None):
    return {"vix": [{"time": vix_time, "value": vix}],
            "future": [{"time": vix_time, "value": str(CHAIN.spot + 100), "vwap": str(CHAIN.spot + 40)}],
            "daily": daily() if days is None else days}


def build(**kw):
    return ranges.build(market.parse(section(**kw), DAY), CHAIN, AS_OF, sc.calendar())


class AtrTests(NoNetworkTestCase):
    def test_wilder_average_true_range(self):
        bars = [Bar(Dec(10), Dec(8), Dec(9)), Bar(Dec(12), Dec(9), Dec(11)),       # true range 3
                Bar(Dec(11), Dec(10), Dec(10)),                                    # 1
                Bar(Dec(15), Dec(14), Dec(14))]                                    # gap up: 15 - 10 = 5
        self.assertEqual(indicators.true_ranges(bars), [Dec(3), Dec(1), Dec(5)])
        self.assertEqual(indicators.atr(bars, 2), Dec("3.5"))                      # (3+1)/2 = 2, then (2+5)/2
        self.assertIsNone(indicators.atr(bars, 4))

    def test_fifteen_minute_bars_use_only_complete_groups(self):
        start = parse_ist("2026-09-23 09:15")
        five = [Candle(start + dt.timedelta(minutes=5 * i), 5, 100 + i, 105 + i, 95 + i, 101 + i)
                for i in (0, 1, 2, 3, 5, 6, 7)]                                     # 09:35 missing, 09:45 still forming
        got = indicators.fifteen_minute_bars(five, dt.time(9, 15))
        self.assertEqual([c.start.strftime("%H:%M") for c in got], ["09:15"])
        self.assertEqual((got[0].open, got[0].high, got[0].low, got[0].close, got[0].interval_minutes),
                         (Dec(100), Dec(107), Dec(95), Dec(103), 15))


class ContextTests(NoNetworkTestCase):
    def test_nothing_received_after_the_decision_time_is_used(self):
        later = [{"time": "2026-09-23T12:30:05+05:30", "value": "40"}]
        context = market.parse({"vix": section()["vix"] + later}, DAY)
        self.assertEqual(market.current(context.vix, AS_OF).value, Dec("15.87"))

    def test_an_old_value_is_not_current(self):
        context = market.parse(section(vix_time="2026-09-23T12:20:00+05:30"), DAY)
        self.assertIsNone(market.current(context.vix, AS_OF))

    def test_the_days_own_candle_is_refused_as_history(self):
        row = dict(daily()[-1], date=DAY.isoformat())
        with self.assertRaises(DataValidationError):
            market.parse({"daily": [row]}, DAY)


class ExpectedRangeTests(NoNetworkTestCase):
    def test_vix_gives_the_base_and_atr_bounds_the_other_two(self):
        got = build()                                    # VIX 15.87 = about 1% of spot a day (15.87 / sqrt(252))
        base = Dec(got["base_points"])
        self.assertAlmostEqual(float(base), float(CHAIN.spot) * 0.1587 / 252 ** 0.5, places=1)
        self.assertEqual(got["atr"]["atr14"], "200.00")
        self.assertEqual(Dec(got["conservative_points"]), min(base, Dec(100)))
        self.assertEqual(Dec(got["wide_points"]), max(2 * base, Dec(200)))
        self.assertEqual((got["future"]["premium_points"], got["future"]["above_vwap"]), ("100.00", True))
        json.dumps(got)

    def test_the_straddle_is_shown_with_its_square_root_assumption(self):
        got = build()["straddle"]
        self.assertGreater(got["sessions_left"], 0)
        self.assertAlmostEqual(float(got["one_day_points"]),
                               float(got["points_to_expiry"]) / got["sessions_left"] ** 0.5, places=1)

    def test_missing_inputs_are_named_never_filled_in(self):
        got = ranges.build(market.EMPTY, CHAIN, AS_OF, sc.calendar())
        self.assertEqual((got["base_points"], got["conservative_points"], got["atr"]), (None, None, None))
        self.assertTrue(any("India VIX" in p for p in got["problems"]))

    def test_stale_daily_history_is_not_used_for_the_atr(self):
        got = build(days=daily()[:-1])                   # ends two sessions ago
        self.assertIsNone(got["atr"])
        self.assertIsNone(got["wide_points"])
        self.assertIsNotNone(got["base_points"])

    def test_too_little_history_gives_no_fourteen_day_atr(self):
        got = build(days=daily(n=8))
        self.assertEqual((got["atr"]["atr5"], got["atr"]["atr14"], got["wide_points"]), ("200.00", None, None))


class RecordingTests(NoNetworkTestCase):
    def test_a_recordings_context_files_become_the_context_section(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "context.csv"), "w", encoding="utf-8") as fh:
                fh.write("time,name,last,average_price,last_trade_time\n"
                         "2026-09-23T12:00:00+05:30,india_vix,14.5,,2026-09-23T11:59:59+05:30\n"
                         "2026-09-23T12:00:00+05:30,nifty_future,26288,26165.75,\n"
                         "2026-09-23T12:00:00+05:30,gift_nifty,26300,,\n")
            with open(os.path.join(d, "daily.csv"), "w", encoding="utf-8") as fh:
                fh.write("name,date,open,high,low,close\nnifty,2026-09-22,1,3,1,2\nindia_vix,2026-09-22,1,3,1,2\n")
            got = csv_to_scenario.context_section(os.path.join(d, "context.csv"), os.path.join(d, "daily.csv"))
            self.assertIsNone(csv_to_scenario.context_section(os.path.join(d, "none.csv"), None))
        parsed = market.parse(got, DAY)
        self.assertEqual((len(parsed.vix), len(parsed.future), len(parsed.daily)), (1, 1, 1))
        self.assertEqual(parsed.future[0].vwap, Dec("26165.75"))
