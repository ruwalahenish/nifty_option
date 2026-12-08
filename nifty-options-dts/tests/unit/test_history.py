"""The history row and the user's own fills: pure functions, hand-made records. Offline."""
import datetime
import json
from decimal import Decimal as Dec

from nifty_core import pipeline
from nifty_core.advisory import daily
from nifty_core.data.models import Candle
from nifty_core.history import outcome
from nifty_core.market.ist import parse_ist
from tests._base import NoNetworkTestCase
from tests.integration.test_pipeline import big_cfg

DAY = datetime.date(2026, 12, 8)


def advice(at, level="BULLISH", status="NO_TRADE", spot="26000", stage="LIVE", trade=None):
    return {"decision_time": "2026-12-08T%s:00+05:30" % at, "status": status, "trade": trade,
            "reasons": [{"code": "NOTHING", "text": "nothing qualified"}],
            "direction": {"level": level, "stage": stage, "confidence": "LOW", "score": "0.30"},
            "expected_range": {"spot": spot, "conservative_points": "100", "base_points": "180", "wide_points": "320"}}


def bar(at, low, high, close):
    return Candle(parse_ist("2026-12-08 %s" % at), 5, close, high, low, close)


def day_of(close, low="25950", high="26100", last="15:25"):
    return [bar("10:00", low, high, "26000"), bar(last, str(min(Dec(close), Dec("26000"))),
                                                  str(max(Dec(close), Dec("26000"))), close)]


def row(records, candles, paper=(), book=(), fills=None):
    return outcome.build(DAY, records, candles, list(paper), list(book), Dec("0.25"), fills)


class OutcomeTests(NoNetworkTestCase):
    def test_the_reading_is_the_first_live_one_from_0945_not_the_best_one(self):
        records = [advice("09:30", "BEARISH"), advice("09:45", "UNAVAILABLE"), advice("09:50", "BULLISH"),
                   advice("11:00", "BEARISH")]
        out = row(records, day_of("26200"))
        self.assertEqual((out["reading"]["time"][11:16], out["reading"]["level"]), ("09:50", "BULLISH"))
        self.assertEqual((out["market_went"], out["direction_result"]), ("UP", "CORRECT"))

    def test_a_move_inside_the_flat_band_is_flat(self):
        # 0.25% of 26000 is 65 points
        self.assertEqual(row([advice("09:45", "NEUTRAL")], day_of("26065"))["direction_result"], "CORRECT")
        self.assertEqual(row([advice("09:45", "BULLISH")], day_of("26065"))["direction_result"], "WRONG")
        self.assertEqual(row([advice("09:45", "STRONG_BEARISH")], day_of("25900"))["direction_result"], "CORRECT")

    def test_the_range_band_holds_the_largest_move_either_way(self):
        out = row([advice("09:45")], day_of("26000", low="25850", high="26090"))
        self.assertEqual(out["actual"]["largest_move_points"], "150")
        self.assertEqual(out["range_result"], "WITHIN_BASE")
        self.assertEqual(row([advice("09:45")], day_of("26400"))["range_result"], "BEYOND_WIDE")

    def test_candles_before_the_reading_do_not_count_towards_it(self):
        candles = [bar("09:15", "25000", "27000", "26000")] + day_of("26010")
        out = row([advice("09:45")], candles)
        self.assertEqual(out["range_result"], "WITHIN_CONSERVATIVE")
        self.assertEqual(out["actual"]["low"], "25000")

    def test_an_incomplete_day_is_not_judged(self):
        out = row([advice("09:45")], day_of("26300", last="13:00"))
        self.assertFalse(out["actual"]["complete"])
        self.assertEqual((out["direction_result"], out["range_result"]), (None, None))
        self.assertEqual(out["actual"]["move_points"], "300")

    def test_without_records_or_candles_nothing_is_invented(self):
        out = row([], [])
        self.assertEqual((out["reading"], out["actual"], out["direction_result"]), (None, None, None))
        self.assertEqual(out["advice"]["checks"], 0)

    def test_a_shadow_entry_the_advice_refused_is_listed_with_its_result(self):
        trade = {"opened_at": "2026-12-08T10:00:05+05:30", "exit_reason": "TARGET", "net": "812.50", "legs": []}
        out = row([advice("10:00")], day_of("26000"), paper=[trade])
        self.assertEqual(out["refused_by_advice"], [{
            "opened_at": trade["opened_at"], "net_pnl_inr": "812.50", "exit_reason": "TARGET", "administrative": False,
            "advice_code": "NOTHING", "advice_said": "nothing qualified"}])
        self.assertEqual(out["paper_book"]["net_pnl_inr"], "812.50")
        self.assertEqual(out["advice_book"]["net_pnl_inr"], "0.00")

    def test_totals_give_counts_and_skip_unjudged_days(self):
        rows = [row([advice("09:45")], day_of("26200")), row([advice("09:45")], day_of("25800")),
                row([advice("09:45")], day_of("26200", last="12:00"))]
        t = outcome.totals(rows)
        self.assertEqual((t["days"], t["direction_judged"], t["direction_correct"], t["range_judged"]), (3, 2, 1, 2))
        json.dumps(rows)


class FillTests(NoNetworkTestCase):
    def setUp(self):
        super(FillTests, self).setUp()
        self.costs = pipeline.load_context(big_cfg(), "fixture", "advisory").cost_engine

    def fill(self, side, price, contract="NIFTY26121526000PE", quantity=75):
        return {"date": "2026-11-10", "side": side, "contract": contract, "price": price, "quantity": quantity}

    def test_a_closed_round_trip_is_priced_after_costs(self):
        out = outcome.fill_result([self.fill("SELL", "60"), self.fill("BUY", "40")], self.costs)
        self.assertEqual(out["gross_pnl_inr"], "1500.00")
        self.assertGreater(Dec(out["costs_inr"]), 0)
        self.assertEqual(Dec(out["net_pnl_inr"]), Dec("1500") - Dec(out["costs_inr"]))

    def test_while_a_contract_is_open_no_profit_is_stated(self):
        out = outcome.fill_result([self.fill("SELL", "60"), self.fill("BUY", "40", quantity=150)], self.costs)
        self.assertEqual(out["open_contracts"], ["NIFTY26121526000PE"])
        self.assertIsNone(out["net_pnl_inr"])

    def test_no_fills_means_no_result(self):
        self.assertIsNone(outcome.fill_result([], self.costs))


class DailyAnalysisTests(NoNetworkTestCase):
    def test_a_no_trade_record_has_no_legs_and_no_risk_figures(self):
        out = daily.structured(advice("10:00"))
        self.assertEqual((out["decision"]["verdict"], out["recommendation"]["strategy"]), ("NO TRADE", "No Trade"))
        self.assertEqual((out["legs"], out["risk_reward"]), ([], None))
        self.assertEqual((out["market"]["expected_low"], out["market"]["expected_high"]), ("25820", "26180"))
        printed = daily.text(out)
        for heading in ("A. MARKET", "B. STRATEGY", "C. TRADE LEGS", "D. RISK AND REWARD", "E. DECISION: NO TRADE"):
            self.assertIn(heading, printed)
        self.assertIn("India VIX: not available", printed)

    def test_a_trade_record_without_its_trade_table_is_not_actionable(self):
        out = daily.structured(advice("10:00", status="TRADE"))
        self.assertEqual((out["decision"]["verdict"], out["legs"]), ("NO TRADE", []))

    def test_without_a_record_there_is_nothing(self):
        self.assertIsNone(daily.structured(None))
        self.assertEqual(daily.text(None), "No analysis has been recorded.")
