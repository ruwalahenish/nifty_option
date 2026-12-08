"""Option-chain analysis: figures worked out by hand on a five-strike chain, and nothing taken from the future."""
import copy
import datetime
import json
from decimal import Decimal as Dec

from nifty_core import pipeline
from nifty_core.chain import analysis as A
from nifty_core.data.fixture_provider import FixtureProvider
from nifty_core.data.models import CE, PE, OptionChain, OptionContract, OptionQuote
from nifty_core.market.ist import parse_ist
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_pipeline import big_cfg

EXPIRY = datetime.date(2026, 11, 10)
UNITS = 75
# strike: (open interest, previous-day open interest, volume)
CALLS = {25900: (100000, 120000, 5000), 25950: (200000, 200000, 5000), 26000: (300000, 250000, 40000),
         26050: (900000, 600000, 30000), 26100: (500000, 550000, 20000)}
PUTS = {25900: (1000000, 700000, 20000), 25950: (600000, 700000, 10000), 26000: (400000, 300000, 30000),
        26050: (150000, 150000, 5000), 26100: (50000, 60000, 5000)}


def params():
    return pipeline.load_context(big_cfg()).strategy_params


def chain(at="2026-11-05 10:00", spot="26010", calls=None, puts=None, iv=("12.50", "12.40"), previous=True, wide=()):
    stamp = parse_ist(at)
    quotes = []
    for kind, table, atm_iv in ((CE, calls or CALLS, iv[0]), (PE, puts or PUTS, iv[1])):
        for strike, (oi, prev, volume) in table.items():
            bid, ask = ("10", "12") if (strike, kind) in wide else ("100", "101")
            quotes.append(OptionQuote(OptionContract("NIFTY", EXPIRY, strike, kind), stamp, bid=bid, ask=ask,
                                      bid_qty=1000, ask_qty=1000, volume=volume, open_interest=oi,
                                      iv=atm_iv if strike == 26000 else None, previous_oi=prev if previous else None))
    return OptionChain("NIFTY", stamp, spot, quotes, "FIXTURE_SYNTHETIC")


def pairs(items, field="oi"):
    return [(int(Dec(i["strike"])), i[field]) for i in items]


class FigureTests(NoNetworkTestCase):
    def setUp(self):
        super(FigureTests, self).setUp()
        self.base = chain("2026-11-05 09:20", iv=("12.00", "13.00"))
        self.a = A.analyse(chain(wide=((26100, PE),)), EXPIRY, params(), UNITS, self.base)

    def test_atm_itm_and_otm(self):
        self.assertEqual(Dec(self.a["atm_strike"]), 26000)
        found = {int(Dec(r["strike"])): (r["call_is"], r["put_is"], r["atm"]) for r in self.a["rows"]}
        self.assertEqual(found[25950], ("ITM", "OTM", False))
        self.assertEqual(found[26000], ("ATM", "ATM", True))
        self.assertEqual(found[26050], ("OTM", "ITM", False))

    def test_totals_and_put_call_ratios(self):
        self.assertEqual(self.a["totals"], {"call_oi": 2000000, "put_oi": 2200000, "call_oi_change": 280000,
                                            "put_oi_change": 290000, "call_volume": 100000, "put_volume": 70000})
        self.assertEqual((self.a["pcr_oi"], self.a["pcr_volume"]), ("1.10", "0.70"))

    def test_highest_open_interest_additions_and_unwinding(self):
        self.assertEqual(pairs(self.a["highest_call_oi"]), [(26050, 900000), (26100, 500000), (26000, 300000)])
        self.assertEqual(pairs(self.a["highest_put_oi"]), [(25900, 1000000), (25950, 600000), (26000, 400000)])
        self.assertEqual(pairs(self.a["call_additions"], "oi_change"), [(26050, 300000), (26000, 50000)])
        self.assertEqual(pairs(self.a["call_unwinding"], "oi_change"), [(26100, -50000), (25900, -20000)])
        self.assertEqual(pairs(self.a["put_additions"], "oi_change"), [(25900, 300000), (26000, 100000)])
        self.assertEqual(pairs(self.a["put_unwinding"], "oi_change"), [(25950, -100000), (26100, -10000)])

    def test_volume_concentration(self):
        self.assertEqual(pairs(self.a["call_volume_leaders"], "share_pct"),
                         [(26000, "40.00"), (26050, "30.00"), (26100, "20.00")])

    def test_zones_are_calls_above_spot_and_puts_below_it(self):
        resistance, support = self.a["resistance_zones"], self.a["support_zones"]
        self.assertEqual([(int(Dec(z["strike"])), Dec(z["points_from_spot"])) for z in resistance],
                         [(26050, 40), (26100, 90)])
        self.assertEqual([(int(Dec(z["strike"])), Dec(z["points_from_spot"])) for z in support],
                         [(25900, 110), (25950, 60)])

    def test_the_implied_forward_comes_from_call_minus_put_at_the_money(self):
        self.assertEqual(self.a["implied_forward"], "26000.00")           # equal call and put mids at 26000

    def test_iv_and_its_change_since_the_earlier_snapshot(self):
        self.assertEqual(self.a["atm_iv"], {"call": "12.50", "put": "12.40", "call_change": "0.50",
                                            "put_change": "-0.60", "since": "2026-11-05T09:20:00+05:30"})

    def test_liquidity_uses_the_selector_limits_and_names_the_reason(self):
        top = [r for r in self.a["rows"] if Dec(r["strike"]) == 26100][0]
        self.assertTrue(top["ce"]["liquid"])
        self.assertFalse(top["pe"]["liquid"])
        self.assertEqual(top["pe"]["why_not"], ["WIDE_SPREAD"])
        self.assertEqual(top["pe"]["spread_pct"], "18.18")

    def test_without_a_lot_size_liquidity_is_unknown_not_passed(self):
        a = A.analyse(chain(), EXPIRY, params(), None, None)
        self.assertIsNone(a["rows"][0]["ce"]["liquid"])

    def test_observations_stay_neutral_and_serialise(self):
        text = " ".join(self.a["observations"])
        self.assertIn("between the largest put wall 25900", text)
        self.assertIn("call open interest changed by +2.80 lakh and put open interest by +2.90 lakh", text)
        for word in ("bullish", "bearish", "buy ", "sell "):
            self.assertNotIn(word, text.lower())
        self.assertIn("not evidence of direction", self.a["note"])
        self.assertEqual(self.a["problems"], [])
        json.dumps(self.a)


class SignalTests(NoNetworkTestCase):
    def say(self, **kw):
        return " ".join(A.analyse(chain(**kw), EXPIRY, params())["observations"])

    def test_above_the_call_wall_is_only_a_possible_breakout_when_calls_unwind(self):
        unwinding = dict(CALLS)
        unwinding[26050] = (900000, 1000000, 30000)
        self.assertIn("possible breakout", self.say(spot="26080", calls=unwinding))
        self.assertIn("a breakout is not confirmed", self.say(spot="26080"))

    def test_below_the_put_wall_is_only_a_possible_breakdown_when_puts_unwind(self):
        unwinding = dict(PUTS)
        unwinding[25900] = (1000000, 1200000, 20000)
        self.assertIn("possible breakdown", self.say(spot="25880", puts=unwinding))
        self.assertIn("a breakdown is not confirmed", self.say(spot="25880"))


class EdgeTests(NoNetworkTestCase):
    def test_a_wall_on_the_last_recorded_strike_is_flagged(self):
        at_the_top = dict(CALLS)
        at_the_top[26100] = (2000000, 550000, 20000)
        text = " ".join(A.analyse(chain(calls=at_the_top), EXPIRY, params())["observations"])
        self.assertIn("largest call open interest is at 26100, the highest strike in this data", text)
        # the put wall of the standard chain already sits on the lowest strike
        self.assertIn("largest put open interest is at 25900, the lowest strike in this data", text)
        self.assertNotIn("the highest strike", " ".join(A.analyse(chain(), EXPIRY, params())["observations"]))


class MissingDataTests(NoNetworkTestCase):
    def test_absent_values_stay_absent_and_are_listed(self):
        a = A.analyse(chain(iv=(None, None), previous=False), EXPIRY, params(), UNITS)
        self.assertIsNone(a["totals"]["call_oi_change"])
        self.assertEqual((a["call_additions"], a["put_unwinding"]), ([], []))
        self.assertEqual(a["atm_iv"]["call"], None)
        self.assertIn("no previous-day open interest in this data, so changes cannot be shown", a["problems"])
        self.assertIn("no implied volatility in this data", a["problems"])
        self.assertFalse(any("previous close" in t for t in a["observations"]))

    def test_an_expiry_with_no_quote_gives_nothing(self):
        self.assertIsNone(A.analyse(chain(), datetime.date(2026, 11, 17), params()))


class TimeTests(NoNetworkTestCase):
    def test_the_baseline_is_the_first_settled_snapshot_before_the_latest(self):
        c = {t: chain("2026-11-05 " + t) for t in ("09:15", "09:20", "10:00", "10:05")}
        day = [c[t] for t in sorted(c)]
        self.assertIs(A.baseline_of(day, c["10:00"]), c["09:20"])
        self.assertIs(A.baseline_of(day, c["09:20"]), c["09:15"])
        self.assertIsNone(A.baseline_of(day, c["09:15"]))
        self.assertIsNone(A.baseline_of([chain("2026-11-04 10:00")], c["10:00"]))        # never another day's

    def test_nothing_after_the_asked_time_changes_the_answer(self):
        whole = sc.scenario("sideways")
        ctx = pipeline.load_context(big_cfg())
        at = parse_ist("%s 12:30" % whole.day)
        cut = copy.copy(whole)
        cut.chains = tuple(c for c in whole.chains if c.snapshot_time <= at)
        self.assertLess(len(cut.chains), len(whole.chains))
        full = A.at(FixtureProvider(whole), ctx, at)
        self.assertEqual(full, A.at(FixtureProvider(cut), ctx, at))
        self.assertEqual(full["as_of"], at.isoformat())
        self.assertIsNone(A.at(FixtureProvider(whole), ctx, parse_ist("%s 09:16" % whole.day)))
