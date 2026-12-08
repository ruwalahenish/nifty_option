"""Backtest measures worked out by hand. Offline."""
from decimal import Decimal as Dec

from nifty_core.backtest import metrics
from nifty_core.data.models import Candle
from nifty_core.market.ist import parse_ist
from tests._base import NoNetworkTestCase


def trade(net, day="2026-11-02", at="10:00", strategy="IRON_CONDOR", risk="1000", costs="0"):
    return {"day": day, "closed_at": "%sT%s:00+05:30" % (day, at), "strategy": strategy, "net_inr": str(net),
            "gross_inr": str(Dec(str(net)) + Dec(costs)), "costs_inr": costs, "risk_inr": risk}


def five():
    return [trade(n, at="1%d:00" % i, costs="10") for i, n in enumerate((100, -50, -30, 200, -10))]


class StatsTests(NoNetworkTestCase):
    def test_every_measure_by_hand(self):
        m = metrics.stats(five(), capital=Dec("10000"))
        self.assertEqual((m["trades"], m["wins"], m["losses"], m["win_rate_pct"]), (5, 2, 3, "40.0"))
        self.assertEqual((m["average_profit_inr"], m["average_loss_inr"]), ("150.00", "-30.00"))
        self.assertEqual((m["profit_factor"], m["reward_to_risk_realised"]), ("3.33", "5.00"))
        self.assertEqual((m["expectancy_inr"], m["net_inr"], m["costs_inr"], m["gross_inr"]),
                         ("42.00", "210.00", "50.00", "260.00"))
        self.assertEqual(m["expectancy_per_rupee_risked"], "0.042")
        # running total 100, 50, 20, 220, 210: the largest fall is from 100 to 20
        self.assertEqual((m["max_drawdown_inr"], m["max_drawdown_pct_of_capital"]), ("80.00", "0.80"))
        self.assertEqual((m["max_consecutive_losses"], m["largest_loss_inr"]), (2, "-50.00"))

    def test_the_intervals_by_hand(self):
        m = metrics.stats(five())
        self.assertEqual(m["expectancy_95_inr"], ["-89.21", "173.21"])     # t = 2.776 for 4 degrees of freedom
        self.assertEqual(m["win_rate_95_pct"], ["11.8", "76.9"])           # Wilson, 2 of 5

    def test_the_order_of_closing_counts_not_the_order_given(self):
        self.assertEqual(metrics.stats(five()[::-1]), metrics.stats(five()))

    def test_what_cannot_be_computed_is_none(self):
        empty = metrics.stats([])
        self.assertIsNone(empty["win_rate_pct"])
        self.assertIsNone(empty["expectancy_95_inr"])
        winners = metrics.stats([trade(10), trade(20, at="11:00")])
        self.assertIsNone(winners["profit_factor"])                        # no loss: not "infinite"
        self.assertIsNone(winners["average_loss_inr"])

    def test_the_verdict_never_says_more_than_the_sample(self):
        say = lambda nets: metrics.verdict(metrics.stats([trade(n, at="10:%02d" % i) for i, n in enumerate(nets)]), 30)
        self.assertTrue(say([]).startswith("NO TRADES"))
        self.assertTrue(say([500] * 29).startswith("TOO FEW TRADES (29 of the 30"))
        self.assertTrue(say([100, 110] * 15).startswith("ABOVE ZERO ON THIS SAMPLE"))
        self.assertIn("not a forecast", say([100, 110] * 15))
        self.assertTrue(say([-100, -90] * 15).startswith("LOSING"))
        self.assertTrue(say([500, -480] * 15).startswith("NO EDGE SHOWN"))


def candles(open_, high, low, close):
    return [Candle(parse_ist("2026-11-02 09:15"), 5, open_, open_, open_, open_),
            Candle(parse_ist("2026-11-02 15:25"), 5, close, high, low, close)]


class ConditionTests(NoNetworkTestCase):
    def conditions(self, ohlc, previous=None, vix=None, expiry=False):
        return metrics.day_conditions(candles(*[str(x) for x in ohlc]), None if previous is None else Dec(previous),
                                      None if vix is None else Dec(vix), expiry)

    def test_trend_gap_volatility_and_expiry(self):
        c = self.conditions((20000, 20250, 19990, 20240), previous="19900", vix="19", expiry=True)
        self.assertEqual((c["trend"], c["gap"], c["volatility"], c["expiry"]),
                         ("TRENDING", "GAP_UP", "HIGH", "EXPIRY"))
        c = self.conditions((20000, 20040, 19970, 20005), previous="20100", vix="12")
        self.assertEqual((c["trend"], c["gap"], c["volatility"], c["expiry"]),
                         ("SIDEWAYS", "GAP_DOWN", "LOW", "NON_EXPIRY"))

    def test_without_vix_or_previous_close_it_says_what_it_used(self):
        c = self.conditions((20000, 20300, 19900, 20150))             # body 150 of a 400 range
        self.assertEqual((c["volatility"], c["volatility_basis"], c["gap"], c["trend"]),
                         ("HIGH", "day range", "UNKNOWN", "MIXED"))

    def test_groups_count_the_days_of_each_condition_even_without_trades(self):
        days = {"2026-11-02": self.conditions((20000, 20250, 19990, 20240)),
                "2026-11-03": self.conditions((20000, 20040, 19970, 20005))}
        out = metrics.groups([trade(50)], days)
        self.assertEqual((out["trend"]["TRENDING"]["trades"], out["trend"]["SIDEWAYS"]["trades"]), (1, 0))
        self.assertEqual(out["trend"]["SIDEWAYS"]["days"], 1)
        self.assertEqual(out["strategy"]["IRON_CONDOR"]["measures"]["net_inr"], "50.00")


DAYS = ["2026-11-%02d" % d for d in (2, 3, 4, 5, 6, 9)]


def every_day(*nets):
    return [trade(n, day=d) for d, n in zip(DAYS, nets)]


class WalkForwardTests(NoNetworkTestCase):
    def run_it(self, a, b, **kw):
        return metrics.walk_forward(DAYS, {"configured": a, "other": b}, 2, 2, min_train_trades=2, **kw)

    def test_the_choice_is_made_on_earlier_days_and_judged_on_later_ones(self):
        out = self.run_it(every_day(10, 10, -5, -5, 100, 100), every_day(20, 20, -50, -50, 1, 1))
        first, second = out["folds"]
        self.assertEqual((first["chosen"], first["train"], first["test"]),
                         ("other", [DAYS[0], DAYS[1]], [DAYS[2], DAYS[3]]))
        self.assertEqual((first["test_net_inr"], second["chosen"], second["test_net_inr"]),
                         ("-100.00", "configured", "200.00"))
        self.assertEqual((out["measures"]["trades"], out["measures"]["net_inr"]), (4, "100.00"))
        self.assertEqual(out["variants_compared"], 2)

    def test_later_days_cannot_change_an_earlier_choice(self):
        before = self.run_it(every_day(10, 10, -5, -5, 100, 100), every_day(20, 20, -50, -50, 1, 1))
        after = self.run_it(every_day(10, 10, 999, 999, 100, 100), every_day(20, 20, -999, -999, 1, 1))
        self.assertEqual(before["folds"][0]["chosen"], after["folds"][0]["chosen"])

    def test_with_too_few_trades_to_compare_the_configured_rules_stay(self):
        out = self.run_it(every_day(1, 1, 1, 1, 1, 1), [trade(500, day=DAYS[0])])
        self.assertEqual([f["chosen"] for f in out["folds"]], ["configured", "configured"])

    def test_a_tie_keeps_the_configured_rules(self):
        out = self.run_it(every_day(1, 1, 1, 1, 1, 1), every_day(1, 1, 1, 1, 1, 1))
        self.assertEqual(out["folds"][0]["chosen"], "configured")

    def test_it_needs_a_training_and_a_testing_window(self):
        self.assertIsNone(metrics.walk_forward(DAYS, {"a": []}, 5, 2))
        self.assertIsNone(metrics.walk_forward(DAYS, {"a": []}, 0, 2))
