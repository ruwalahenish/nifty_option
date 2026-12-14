"""The simple test of a skipped trade leaves at the loss limit, the target or the closing time, and says when it cannot."""
import datetime as dt
from decimal import Decimal as Dec
from types import SimpleNamespace
from unittest import mock

from tests._base import NoNetworkTestCase
from tools import scoreboard

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
START = dt.datetime(2026, 12, 14, 10, 0, tzinfo=IST)
CTX = SimpleNamespace(cfg=SimpleNamespace(slippage_points_per_leg=Dec("0.5"), data_stale_after_seconds=60,
                                          flat_by_ist="15:15"))
# sold 25 points of credit after slippage: loss limit when buying back costs 40, target when it costs 13
TRADE = {"net_credit_points_estimated": "25", "stop": {"buy_back_at_points": "40"},
         "target": {"buy_back_at_points": "13"}, "transaction_costs_inr": "100", "quantity": 65,
         "legs": [{"action": "SELL", "strike": "26200", "type": "CE", "expiry": "2026-12-22"},
                  {"action": "BUY", "strike": "26250", "type": "CE", "expiry": "2026-12-22"}]}


class Chains:
    """{"HH:MM": (ask of the sold option, bid of the bought one)}; a time that is not listed has an old chain."""
    def __init__(self, prices):
        self.prices = prices

    def get_option_chain(self, as_of):
        pair = self.prices.get(as_of.strftime("%H:%M"))
        if pair is None:
            return SimpleNamespace(snapshot_time=as_of - dt.timedelta(minutes=5), get=lambda contract: None)

        def quote(contract):
            price = Dec(str(pair[0] if str(contract.strike) == "26200" else pair[1]))
            return SimpleNamespace(bid=price, ask=price)
        return SimpleNamespace(snapshot_time=as_of, get=quote)


class SimulateTests(NoNetworkTestCase):
    def run_prices(self, prices):
        ticks = [dt.datetime.combine(START.date(), dt.time(*map(int, at.split(":"))), IST) for at in sorted(prices)]
        with mock.patch.object(scoreboard.pipeline, "tick_times", return_value=ticks):
            return scoreboard.simulate(Chains(prices), CTX, TRADE, START)

    def test_the_loss_limit_ends_it_with_slippage_and_costs(self):
        # buy back at 50-9 = 41, filled 50.5-8.5 = 42: (25-42)*65 - 100
        ending, net = self.run_prices({"10:05": (30, 8), "10:10": (50, 9), "10:15": (10, 1)})
        self.assertEqual((ending, net), ("loss limit reached", Dec("-1205.00")))

    def test_the_target_ends_it(self):
        ending, net = self.run_prices({"10:05": (20, 8)})          # 12 to buy back, 13 filled: (25-13)*65 - 100
        self.assertEqual((ending, net), ("profit target reached", Dec("680.00")))

    def test_the_closing_time_ends_it(self):
        ending, net = self.run_prices({"15:10": (30, 8), "15:15": (30, 8)})
        self.assertEqual((ending, net), ("end-of-day closing time", Dec("30.00")))          # (25-23)*65 - 100

    def test_it_is_not_finished_when_the_prices_end_first(self):
        self.assertEqual(self.run_prices({"10:05": (30, 8)}), (None, None))

    def test_the_entry_minute_itself_is_not_used(self):
        self.assertEqual(self.run_prices({"10:00": (50, 9)}), (None, None))
