"""EMA 20, running VWAP and its crossings, the stricter opening-range breakout, the one opening-range length, and the
direction evidence that blocks a strategy. Every expected figure is worked by hand. Offline."""
import datetime
import inspect
import os
from decimal import Decimal as Dec

from nifty_core.advisory import advice
from nifty_core.data.models import Candle
from nifty_core.direction import engine as D
from nifty_core.indicators import core as indicators
from nifty_core.intraday import params as intraday_params
from nifty_core.selector import analysis as selector_analysis
from nifty_core.selector import structures
from tests._base import NoNetworkTestCase
from tests.unit.test_direction import NOON, OPEN, bullish_inputs, candles, params, votes

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STEP = datetime.timedelta(minutes=5)


def bar(i, high, low, close, volume=None, open_=None):
    return Candle(OPEN + i * STEP, 5, Dec(close) if open_ is None else Dec(open_), Dec(high), Dec(low), Dec(close), volume)


class EmaAndVwapTests(NoNetworkTestCase):
    def test_ema_is_seeded_with_the_average_then_smoothed(self):
        got = indicators.ema([Dec(v) for v in (1, 2, 3, 4, 5)], 3)
        self.assertEqual(got, [None, None, Dec(2), Dec(3), Dec(4)])        # seed 2; k = 0.5: 4x.5+2x.5 = 3, 5x.5+3x.5 = 4
        self.assertEqual(indicators.ema([Dec(1), Dec(2)], 3), [None, None])

    def test_running_vwap_weights_by_volume_and_starts_afresh(self):
        bars = [bar(0, 10, 10, 10, 100), bar(1, 20, 20, 20, 300), bar(2, 5, 5, 5, None)]
        self.assertEqual(indicators.running_vwap(bars), [Dec(10), Dec(17.5), None])     # (1000 + 6000) / 400
        self.assertEqual(indicators.running_vwap(bars[1:2]), [Dec(20)])                 # a new day knows nothing of the last

    def test_vwap_crossings_count_changes_of_side(self):
        prices = (100, 102, 98, 103, 97)                                   # running VWAP 100, 101, 100, 100.75, 100
        bars = [bar(i, p, p, p, 10) for i, p in enumerate(prices)]
        self.assertEqual(indicators.vwap_crossings(bars, 12), 3)           # on it, above, below, above, below
        self.assertEqual(indicators.vwap_crossings(bars, 2), 1)            # only the last two bars
        self.assertEqual(indicators.vwap_crossings([bar(i, 100 + i, 100 + i, 100 + i, 10) for i in range(5)], 12), 0)


class EmaVoteTests(NoNetworkTestCase):
    def vote(self, n, step):
        cs = candles("26000", step, n=n)
        return D._ema({"candles": cs}, params())

    def test_it_waits_for_enough_candles(self):
        vote, detail = self.vote(22, 3)
        self.assertIsNone(vote)
        self.assertIn("needs 23", detail)

    def test_price_above_a_rising_ema_is_bullish_and_below_a_falling_one_bearish(self):
        self.assertEqual(self.vote(30, 3)[0], 1)
        self.assertEqual(self.vote(30, -3)[0], -1)

    def test_a_flat_ema_is_not_a_vote(self):
        self.assertEqual(self.vote(30, 0)[0], 0)


class OpeningRangeVoteTests(NoNetworkTestCase):
    """Range 25,995 - 26,005 (six flat candles); the buffer 0.03% puts the breakout level at 26,012.80."""
    def judge(self, closes, volumes=None, wicks=None, with_volume=True):
        cs = candles("26000", 0, n=6, spread=5)
        bars = [bar(i, 26005, 25995, 26000, 100) for i in range(6)]
        for j, close in enumerate(closes):
            i = 6 + j
            high = (wicks or {}).get(j, max(close, 26000) + 2)
            cs.append(bar(i, high, min(close, 26000) - 2, close, open_=26000))
            bars.append(bar(i, high, min(close, 26000) - 2, close, (volumes or [100] * len(closes))[j]))
        return D._opening_range({"candles": cs, "future_bars": bars if with_volume else []}, params())

    def test_a_close_beyond_the_range_on_volume_is_a_breakout(self):
        vote, detail = self.judge([26020], [200])
        self.assertEqual(vote, 1)
        self.assertIn("2.00 times", detail)
        self.assertEqual(self.judge([25980], [200])[0], -1)

    def test_a_close_inside_the_buffer_or_a_wick_is_not(self):
        self.assertEqual(self.judge([26010], [300])[0], 0)                  # above 26,005 but not by the buffer
        vote, detail = self.judge([26000], [300], wicks={0: 26040})         # the wick went out, the close did not
        self.assertEqual(vote, 0)
        self.assertIn("inside", detail)

    def test_a_breakout_without_volume_is_not_confirmed(self):
        vote, detail = self.judge([26020], [110])
        self.assertEqual(vote, 0)
        self.assertIn("not confirmed", detail)
        vote, detail = self.judge([26020], with_volume=False)
        self.assertEqual(vote, 0)
        self.assertIn("cannot be checked", detail)

    def test_a_failed_breakout_and_a_whipsaw_are_not_votes(self):
        vote, detail = self.judge([26020, 26000], [300, 100])
        self.assertEqual(vote, 0)
        self.assertIn("failed", detail)
        vote, detail = self.judge([26020, 25980], [300, 300])
        self.assertEqual(vote, 0)
        self.assertIn("whipsaw", detail)

    def test_nothing_is_judged_until_the_thirty_minutes_are_complete(self):
        vote, detail = D._opening_range({"candles": candles("26000", 0, n=5), "future_bars": []}, params())
        self.assertIsNone(vote)
        self.assertIn("30 minutes", detail)


class ChoppyDayTests(NoNetworkTestCase):
    def test_repeated_vwap_crossings_cap_a_strong_reading_and_the_confidence(self):
        clean = D.evaluate(NOON, params(), **bullish_inputs())
        self.assertEqual((clean["level"], clean["confidence"], clean["vwap_crossings"]), (D.STRONG_BULLISH, "HIGH", 0))
        inputs = bullish_inputs()
        zigzag = tuple(bar(i, 26110, 26090, 26110 if i % 2 else 26090, 100) for i in range(12))
        inputs["context"] = inputs["context"]._replace(future_bars=zigzag)
        r = D.evaluate(NOON, params(), **inputs)
        self.assertGreaterEqual(r["vwap_crossings"], 3)
        self.assertNotEqual(r["level"], D.STRONG_BULLISH)
        self.assertEqual(r["confidence"], "LOW")
        self.assertTrue(any("changed side of the day's VWAP" in line for line in r["cautions"]))


class OneOpeningRangeTests(NoNetworkTestCase):
    def test_direction_selector_and_the_orb_setup_use_the_same_length(self):
        shared = indicators.OPENING_RANGE_CANDLES
        self.assertEqual(D.OPENING_RANGE_CANDLES, shared)
        self.assertEqual(inspect.signature(selector_analysis.analyse).parameters["opening_range_candles"].default, shared)
        setup = intraday_params.load_params(os.path.join(PROJECT, "config", "profiles", "intraday", "setup_thresholds.json"))
        self.assertEqual(setup.opening_range_candles, shared)


class EvidenceThatBlocksTests(NoNetworkTestCase):
    def direction(self, **votes_):
        return {"level": "NEUTRAL", "score": "0.00", "unavailable": [],
                "factors": [{"key": k, "vote": v} for k, v in votes_.items()]}

    def test_a_spread_needs_vwap_and_ema_not_both_against_it(self):
        bull = structures.KIND_BULL_PUT
        self.assertEqual(advice.direction_veto(bull, self.direction(vwap=-1, ema=-1))[0], "PRICE_AGAINST_SPREAD")
        self.assertIsNone(advice.direction_veto(bull, self.direction(vwap=-1, ema=0)))
        self.assertIsNone(advice.direction_veto(bull, self.direction(vwap=-1, ema=None)))
        bear = structures.KIND_BEAR_CALL
        self.assertEqual(advice.direction_veto(bear, self.direction(vwap=1, ema=1))[0], "PRICE_AGAINST_SPREAD")
        self.assertIsNone(advice.direction_veto(bear, self.direction(vwap=-1, ema=-1)))

    def test_a_condor_is_blocked_by_a_confirmed_breakout_only(self):
        condor = structures.KIND_IRON_CONDOR
        for vote in (1, -1):
            self.assertEqual(advice.direction_veto(condor, self.direction(opening_range=vote))[0], "OPENING_RANGE_BROKEN")
        self.assertIsNone(advice.direction_veto(condor, self.direction(opening_range=0)))
