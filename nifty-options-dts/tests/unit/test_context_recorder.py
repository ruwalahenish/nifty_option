"""The market context beside the chain: one batched quote call, only changes written, failures never raised."""
import csv
import datetime as dt
import json
import os
import tempfile

from nifty_live import context_recorder as cr, recorder, upstox_reader as ur
from tests._base import NoNetworkTestCase
from tests.unit.test_live_recorder import CHAIN, TOKEN, FakeTransport
from tools import csv_to_scenario

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
T0 = dt.datetime(2026, 11, 5, 11, 0, tzinfo=IST)
FUT = "NSE_FO|900"
TRADED_MS = str(int((T0 - dt.timedelta(seconds=2)).timestamp() * 1000))


class Service(object):
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, url, headers, timeout):
        self.calls.append(url)
        if any(part in url for part in self.fail):
            return 500, b"down"
        if "/instruments/search" in url:
            data = [{"instrument_key": "NSE_FO|901", "expiry": "2026-12-29", "instrument_type": "FUT",
                     "underlying_key": ur.NIFTY_KEY},
                    {"instrument_key": "NSE_FO|950", "expiry": "2026-11-10", "instrument_type": "FUT",
                     "underlying_key": "NSE_INDEX|Nifty Next 50"},
                    {"instrument_key": FUT, "expiry": "2026-11-24", "instrument_type": "FUT",
                     "underlying_key": ur.NIFTY_KEY}]
        elif "/market-quote/quotes" in url:
            data = dict(("x%d" % i, {"instrument_token": key, "last_price": 100.5, "net_change": -2.0,
                                     "last_trade_time": TRADED_MS, "average_price": 99.9,
                                     "ohlc": {"open": 101, "high": 102, "low": 99}})
                        for i, key in enumerate([k for _, k in cr.KEYS[:2]] + [FUT]))
        else:
            data = {"candles": [["2026-11-04T00:00:00+05:30", 1, 2, 0.5, 1.5, 0, 0],
                                ["2026-11-03T00:00:00+05:30", 1, 2, 0.5, 1.2, 0, 0]]}
        return 200, json.dumps({"status": "success", "data": data}).encode()


def read(folder, name):
    with open(os.path.join(folder, name), encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


class ContextRecorderTests(NoNetworkTestCase):
    def test_it_records_changes_only_and_returns_the_exchange_time(self):
        service = Service()
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), service)
            c.start()
            self.assertEqual((c.future_key, c.future_expiry), (FUT, dt.date(2026, 11, 24)))
            self.assertEqual(c.poll(T0), T0 - dt.timedelta(seconds=2))
            c.poll(T0 + dt.timedelta(seconds=5))
            rows = read(d, "context.csv")
            self.assertEqual(sorted(r["name"] for r in rows), ["india_vix", "nifty", "nifty_future"])
            self.assertEqual((rows[0]["last"], rows[0]["prev_close"]), ("100.5", "102.5"))
            self.assertIn("gift_nifty", c.problem)                   # what was not sent is named, never filled in
            self.assertEqual([r["date"] for r in read(d, "daily.csv") if r["name"] == "nifty"],
                             ["2026-11-03", "2026-11-04"])

    def test_service_failures_are_reported_and_never_raised(self):
        with tempfile.TemporaryDirectory() as d:
            c = cr.ContextRecorder(TOKEN, d, T0.date(), Service(fail=("api.upstox.com",)))
            c.start()
            self.assertIsNone(c.poll(T0))
            self.assertIn("failed", c.problem)
            self.assertFalse(os.path.exists(os.path.join(d, "context.csv")))


class ExtraColumnTests(NoNetworkTestCase):
    def test_greeks_are_recorded_and_a_missing_iv_stays_missing(self):
        _, rows = ur.get_option_chain(TOKEN, "2026-11-10", transport=FakeTransport())
        self.assertEqual((rows[0]["iv"], rows[0]["delta"], rows[0]["instrument_key"]), ("", "", "NSE_FO|1"))
        doc = {"status": "success", "data": [{"expiry": "2026-11-10", "strike_price": 25000.0,
               "underlying_spot_price": 25055.3, "put_options": {"market_data": {"bid_price": 40, "ask_price": 41},
                                                                 "option_greeks": {"iv": 12.5, "delta": -0.4}}}]}
        _, rows = ur.get_option_chain(TOKEN, "2026-11-10",
                                      transport=lambda url, headers, timeout: (200, json.dumps(doc).encode()))
        put = [r for r in rows if r["type"] == "PE"][0]
        self.assertEqual((put["iv"], put["delta"]), ("12.5", "-0.4"))

    def test_a_file_started_with_the_old_columns_stays_aligned(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "chain.csv"), "w", encoding="utf-8", newline="") as fh:
                fh.write(",".join(csv_to_scenario.CHAIN_COLUMNS) + "\n")
            recorder.record_snapshot(TOKEN, d, T0, "2026-11-10", 1000, FakeTransport())
            rows = read(d, "chain.csv")
        self.assertEqual(len(rows), len(CHAIN["data"]))
        self.assertEqual(set(rows[0]), set(csv_to_scenario.CHAIN_COLUMNS))
        self.assertEqual(rows[0]["timestamp"], T0.isoformat())
