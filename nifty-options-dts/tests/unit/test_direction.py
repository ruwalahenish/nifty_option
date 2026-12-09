"""The direction engine: each factor's vote on hand-built inputs, the five levels, and nothing taken from the future."""
import copy
import datetime
import json
from decimal import Decimal as Dec

from nifty_core.context import market as M
from nifty_core.data.models import Candle
from nifty_core.direction import engine as D
from nifty_core.direction import params as DP
from nifty_core.errors import ConfigError, DataValidationError
from nifty_core.market.ist import parse_ist
from tests._base import NoNetworkTestCase

DAY = datetime.date(2026, 11, 5)
OPEN = parse_ist("2026-11-05 09:15")
NOON = parse_ist("2026-11-05 10:15")


def params(**changes):
    values = {name: getattr(DP.load_params(), name) for name in DP.FIELDS}
    values.update(changes)
    return DP.build_params(values)


def candles(first_open, step, n=12, spread=5, volume=None, start=OPEN):
    """n 5-minute candles each closing `step` points beyond its open."""
    out, price = [], Dec(first_open)
    for i in range(n):
        close = price + step
        out.append(Candle(start + datetime.timedelta(minutes=5 * i), 5, price, max(price, close) + spread,
                          min(price, close) - spread, close, None if volume is None else volume[i]))
        price = close
    return out


def daily(*closes):
    out = []
    for i, (low, high, close) in enumerate(closes):
        date = DAY - datetime.timedelta(days=len(closes) - i)
        out.append(M.Daily(date, Dec(close), Dec(high), Dec(low), Dec(close)))
    return tuple(out)


def observation(value, vwap=None, prev_close=None, at=NOON):
    return M.Observation(at, Dec(value), None if vwap is None else Dec(vwap), at,
                         None if prev_close is None else Dec(prev_close))


def chain(spot, call_change=100000, put_change=400000, pcr="1.40", call_wall="26500", put_wall="25500"):
    return {"spot": spot, "pcr_oi": pcr, "totals": {"call_oi_change": call_change, "put_oi_change": put_change},
            "highest_call_oi": [{"strike": call_wall, "oi_change": -1}], "highest_put_oi": [{"strike": put_wall, "oi_change": -1}],
            "atm_iv": {"call_change": None, "put_change": None}}


def premarket(gift=("26100", "26000"), move="+1", at="2026-11-05T08:45:00+05:30"):
    def quote(last, previous, when="2026-11-05T01:30:00+05:30"):
        return {"last": last, "prev_close": previous, "last_trade_time": when}
    world = {name: quote(str(100 + Dec(move)), "100") for name in D.GLOBAL_NAMES}
    return {"collected_at": at, "gift_nifty": quote(gift[0], gift[1], "2026-11-05T08:44:00+05:30"), "global": world}


def bullish_inputs():
    volumes = [100] * 9 + [200] * 3
    context = M.MarketContext(
        (), (observation("26220", vwap="26100", prev_close="26010"),),      # premium 58 now against 10 yesterday
        daily(("25800", "26000", "25900"), ("25850", "26020", "26000")),
        tuple(candles("26100", 5, volume=volumes)), premarket())
    return {"candles": candles("26090", 6), "chain": chain("26162"), "context": context, "regime_label": "BULLISH"}


def mirrored_inputs():
    volumes = [100] * 9 + [200] * 3
    context = M.MarketContext(
        (), (observation("25860", vwap="25900", prev_close="26050"),),
        daily(("26000", "26200", "26100"), ("25980", "26150", "26000")),
        tuple(candles("25920", -5, volume=volumes)), premarket(("25900", "26000"), "-1"))
    return {"candles": candles("25910", -6), "chain": chain("25838", 400000, 100000, "0.60"), "context": context,
            "regime_label": "BEARISH"}


def votes(result):
    return {f["key"]: f["vote"] for f in result["factors"]}


class VoteTests(NoNetworkTestCase):
    def test_everything_bullish_is_strong_bullish(self):
        r = D.evaluate(NOON, params(), **bullish_inputs())
        got = votes(r)
        for key in ("gap", "global", "previous_day", "day_levels", "vwap", "opening_range", "structure", "day_trend",
                    "volume", "futures_premium", "oi_change", "pcr"):
            self.assertEqual(got[key], 1, "%s: %s" % (key, r["factors"]))
        self.assertEqual(got["oi_walls"], 0)                                   # spot is between the walls
        self.assertEqual((r["level"], r["confidence"], r["stage"]), (D.STRONG_BULLISH, "HIGH", D.LIVE))
        self.assertEqual(r["coverage_pct"], 92)                    # the EMA needs 23 candles and 12 exist
        self.assertIsNone(got["ema"])
        self.assertEqual(r["score"], "0.96")                       # 22 of the 23 weight (the walls are neutral)
        self.assertTrue(any("VWAP" in line for line in r["invalidation"]))
        json.dumps(r)

    def test_the_mirror_image_is_strong_bearish(self):
        r = D.evaluate(NOON, params(), **mirrored_inputs())
        self.assertEqual(r["level"], D.STRONG_BEARISH, r["factors"])
        self.assertTrue(any(line.startswith("The future trading above") for line in r["invalidation"]))

    def test_open_interest_is_not_counted_against_price(self):
        inputs = bullish_inputs()
        inputs["chain"] = chain("26162", 400000, 100000, "0.60")        # reads bearish while price is up
        got = votes(D.evaluate(NOON, params(), **inputs))
        self.assertEqual((got["oi_change"], got["pcr"]), (0, 0))

    def test_conflicting_evidence_is_neutral_and_shows_both_sides(self):
        up, down = bullish_inputs(), mirrored_inputs()
        up["candles"], up["regime_label"] = down["candles"], "BEARISH"
        r = D.evaluate(NOON, params(strong_score=Dec("0.9"), level_score=Dec("0.8")), **up)
        self.assertEqual(r["level"], D.NEUTRAL)
        self.assertTrue(r["conflicting"])

    def test_missing_data_is_left_out_and_too_little_is_unavailable(self):
        r = D.evaluate(NOON, params(), candles=candles("26000", 6))
        self.assertEqual(r["level"], D.UNAVAILABLE)
        self.assertIsNone(votes(r)["vwap"])
        self.assertTrue(any("VWAP" in line for line in r["unavailable"]))
        self.assertEqual(r["confidence"], "LOW")


class StageTests(NoNetworkTestCase):
    def test_pre_market_is_provisional_low_and_never_strong(self):
        inputs = bullish_inputs()
        r = D.evaluate(parse_ist("2026-11-05 09:00"), params(), context=inputs["context"])
        self.assertEqual((r["stage"], r["level"], r["confidence"], r["provisional"]), (D.PRE_MARKET, D.BULLISH, "LOW", True))
        self.assertEqual(sorted(votes(r)), ["gap", "global", "previous_day"])
        self.assertIn("GIFT NIFTY", r["factors"][0]["detail"])

    def test_a_gap_alone_never_makes_a_strong_reading(self):
        inputs = bullish_inputs()
        inputs["candles"] = candles("26300", 0, n=12)                       # gapped up, then nothing happened
        inputs["context"] = inputs["context"]._replace(future=(observation("26300", vwap="26300", prev_close="26010"),))
        inputs["regime_label"] = "SIDEWAYS"
        r = D.evaluate(NOON, params(strong_score=Dec("0.25")), **inputs)
        self.assertEqual(r["level"], D.BULLISH)

    def test_the_first_fifteen_minutes_are_still_provisional(self):
        inputs = bullish_inputs()
        r = D.evaluate(parse_ist("2026-11-05 09:25"), params(), **inputs)
        self.assertEqual((r["stage"], r["confidence"]), (D.OPENING, "LOW"))
        self.assertNotIn("opening_range", votes(r))

    def test_nothing_after_the_asked_time_is_used(self):
        inputs = bullish_inputs()
        at = parse_ist("2026-11-05 09:45")
        early = D.evaluate(at, params(), **inputs)
        cut = copy.copy(inputs)
        cut["candles"] = [c for c in inputs["candles"] if c.end <= at]
        cut["context"] = inputs["context"]._replace(future_bars=tuple(b for b in inputs["context"].future_bars if b.end <= at))
        self.assertEqual(early, D.evaluate(at, params(), **cut))
        self.assertIsNone(votes(early)["vwap"])                            # the future quote arrives at 10:15

    def test_a_snapshot_collected_later_or_gone_stale_is_ignored(self):
        context = M.MarketContext((), (), (), (), premarket(at="2026-11-05T11:00:00+05:30"))
        self.assertIsNone(votes(D.evaluate(NOON, params(), candles=candles("26000", 6), context=context))["global"])
        old = premarket()
        for q in old["global"].values():
            q["last_trade_time"] = "2026-10-20T01:30:00+05:30"
        context = M.MarketContext((), (), (), (), old)
        self.assertIsNone(votes(D.evaluate(NOON, params(), candles=candles("26000", 6), context=context))["global"])


class RuleAndParamTests(NoNetworkTestCase):
    def test_against(self):
        self.assertTrue(D.against("BULL", D.BEARISH))
        self.assertTrue(D.against("BEAR", D.STRONG_BULLISH))
        self.assertFalse(D.against("BULL", D.NEUTRAL))
        self.assertTrue(D.against(None, D.STRONG_BEARISH))                  # a condor on a strongly one-sided day
        self.assertFalse(D.against(None, D.BULLISH))

    def test_bad_thresholds_are_refused(self):
        for change in ({"level_score": Dec("0.6")}, {"weight_gap": -1}, {"gap_pct": 0}, {"pcr_low": Dec("2")}):
            with self.assertRaises(ConfigError, msg=change):
                params(**change)

    def test_context_validation(self):
        bar = {"start": "2026-11-04T09:15:00+05:30", "open": "1", "high": "2", "low": "1", "close": "2", "volume": 5}
        with self.assertRaises(DataValidationError):
            M.parse({"future_bars": [bar]}, DAY)                            # another day's bar
        with self.assertRaises(DataValidationError):
            M.parse({"premarket": {"collected_at": "yesterday"}}, DAY)
        parsed = M.parse({"future": [{"time": "2026-11-05T10:00:00+05:30", "value": "2", "prev_close": "1"}]}, DAY)
        self.assertEqual(parsed.future[0].prev_close, Dec("1"))
