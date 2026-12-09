"""The release checklist that no earlier test file covers: the four outcomes under the advisory profile, data-service
failures, the page's error states, what the web server refuses, the paper reports end to end, and older records. Offline.
"""
import base64
import contextlib
import datetime
import io
import json
import os
import tempfile
import urllib.error
from unittest import mock

from nifty_core import pipeline
from nifty_core.advisory import trade as trade_table
from nifty_core.selector import engine as E
from nifty_live import live_run, recorder, upstox_reader as ur
from tests import _scenarios as sc
from tests import _selector_helpers as H
from tests._base import NoNetworkTestCase
from tests.integration.test_advisory import T1230
from tests.integration.test_history import SessionBase
from tests.unit.test_live_recorder import TOKEN, FakeTransport
from tests.unit.test_selector import HV
from tools import dashboard, history, report


class FourOutcomesTests(NoNetworkTestCase):
    """Bull put, bear call, iron condor and no trade, from the profile the live runner uses."""

    def decide(self, name, offsets, **override):
        ctx = pipeline.load_context(sc.config(), "fixture", "advisory")._replace(advice_short_outside_range=False)
        return H.decide(name, "12:30", offsets, H.params(**override), context=ctx), ctx

    def test_a_steady_rise_gives_a_bull_put_and_a_steady_fall_a_bear_call(self):
        for slope, kind, side in ((4, "BULL_PUT_CREDIT", "PE"), (-4, "BEAR_CALL_CREDIT", "CE")):
            sel, ctx = self.decide("bullish_trend", H.trending(slope, 3), **HV)
            self.assertEqual((sel.outcome, sel.selected, sel.setup["kind"]), (E.TRADE, E.CREDIT, kind))
            table = trade_table.build(sel, ctx.cfg)
            self.assertEqual([(leg["action"], leg["type"]) for leg in table["legs"]], [("BUY", side), ("SELL", side)])

    def test_a_quiet_day_gives_an_iron_condor(self):
        sel, ctx = self.decide("sideways", None)
        self.assertEqual((sel.outcome, sel.selected), (E.TRADE, E.CONDOR))
        self.assertEqual(len(trade_table.build(sel, ctx.cfg)["legs"]), 4)

    def test_abnormal_volatility_gives_no_trade(self):
        sel, ctx = self.decide("high_volatility", None)
        self.assertEqual(sel.outcome, E.NO_TRADE)
        self.assertTrue(sel.reasons)
        self.assertIsNone(sel.candidate)


class DataServiceFailureTests(NoNetworkTestCase):
    def failure(self, status, body):
        with self.assertRaises(ur.UpstoxReadError) as caught:
            ur.get_option_chain(TOKEN, transport=lambda url, headers, timeout: (status, body))
        self.assertNotIn(TOKEN, str(caught.exception))
        return str(caught.exception)

    def test_server_errors_bad_answers_and_empty_chains_are_refused(self):
        self.assertIn("HTTP 500", self.failure(500, b"boom"))
        self.assertIn("HTTP 429", self.failure(429, b"slow down"))
        self.assertIn("not JSON", self.failure(200, b"<html>"))
        self.assertIn("did not report success", self.failure(200, b'{"status": "error"}'))
        self.assertIn("empty", self.failure(200, b'{"status": "success", "data": []}'))

    def test_a_lost_connection_is_a_read_error_not_a_crash(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")):
            with self.assertRaises(ur.UpstoxReadError) as caught:
                ur.get_option_chain(TOKEN)
        self.assertIn("network error", str(caught.exception))
        self.assertIsNone(caught.exception.status)

    def test_the_token_is_never_written_to_a_recording(self):
        now = datetime.datetime(2026, 11, 5, 9, 31, tzinfo=recorder.IST)
        with tempfile.TemporaryDirectory() as folder:
            recorder.record_snapshot(TOKEN, folder, now, "current_week", 1000, FakeTransport())
            recorder.write_candles(TOKEN, folder, now, FakeTransport())
            names = os.listdir(folder)
            self.assertEqual(sorted(names), ["candles.csv", "chain.csv"])
            for name in names:
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    self.assertNotIn(TOKEN, fh.read())


class _Socket(object):
    """Enough of a socket for BaseHTTPRequestHandler, so the server is tested without opening one."""

    def __init__(self, request):
        self.request, self.sent = request, b""

    def makefile(self, mode, *args):
        return io.BytesIO(self.request)

    def sendall(self, data):
        self.sent += data


def ask(handler, path, method="GET", **headers):
    lines = ["%s %s HTTP/1.1" % (method, path)] + ["%s: %s" % (k.replace("_", "-"), v) for k, v in headers.items()]
    sock = _Socket(("\r\n".join(lines) + "\r\n\r\n").encode())
    handler(sock, ("127.0.0.1", 1), None)
    head, _, body = sock.sent.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode("latin-1"), body.decode("utf-8")


class WebServerTests(NoNetworkTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = os.path.join(folder.name, "journal")
        os.makedirs(self.dir)
        self.handler = dashboard.make_handler(self.dir, os.path.join(folder.name, "state.json"))
        environ = mock.patch.dict(os.environ, {})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("DASHBOARD_PASSWORD", None)

    def test_pages_load_before_there_is_any_data(self):
        for path, expected in (("/", "No journals"), ("/live", "No live session yet"),
                               ("/history", "No day has been saved"), ("/report", "0 of the 30 needed"),
                               ("/risk", "Risk calculator")):
            status, head, body = ask(self.handler, path, Host="127.0.0.1:8765")
            self.assertEqual(status, 200, path)
            self.assertIn(expected, body, path)
            for header in ("X-Content-Type-Options: nosniff", "X-Frame-Options: DENY", "Cache-Control: no-store"):
                self.assertIn(header, head)

    def test_another_site_name_pointing_here_is_refused(self):
        for host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example"):
            status, _, body = ask(self.handler, "/live", Host=host)
            self.assertEqual((status, body), (403, ""), host)
        for host in ("localhost:8765", "[::1]:8765", "127.0.0.1"):
            self.assertEqual(ask(self.handler, "/live", Host=host)[0], 200, host)

    def test_with_a_password_every_request_needs_it(self):
        os.environ["DASHBOARD_PASSWORD"] = "correct horse"
        self.assertEqual(ask(self.handler, "/live", Host="my.host")[0], 401)
        wrong = "Basic " + base64.b64encode(b"me:wrong").decode()
        self.assertEqual(ask(self.handler, "/api/history", Host="my.host", Authorization=wrong)[0], 401)
        right = "Basic " + base64.b64encode(b"me:correct horse").decode()
        self.assertEqual(ask(self.handler, "/live", Host="my.host", Authorization=right)[0], 200)

    def test_the_health_check_answers_without_a_password_and_shows_nothing(self):
        os.environ["DASHBOARD_PASSWORD"] = "correct horse"
        for method in ("GET", "HEAD"):
            status, head, body = ask(self.handler, "/healthz", method, Host="my.host")
            self.assertEqual(status, 200, method)
            self.assertEqual(body, "ok" if method == "GET" else "", method)
        self.assertEqual(ask(self.handler, "/live", Host="my.host")[0], 401)       # everything else still needs it
        self.assertEqual(ask(self.handler, "/live", "HEAD", Host="my.host")[0], 405)

    def test_writes_are_refused(self):
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            self.assertEqual(ask(self.handler, "/live", method, Host="localhost")[0], 405)

    def test_a_damaged_history_file_is_said_plainly(self):
        folder = os.path.join(os.path.dirname(self.dir), "history")
        os.makedirs(folder)
        with open(history.rows_path(folder), "w", encoding="utf-8") as fh:
            fh.write("{ not json\n")
        for path in ("/history", "/report"):
            status, _, body = ask(self.handler, path, Host="localhost")
            self.assertEqual(status, 200)
            self.assertIn("cannot be read", body)
        status, head, body = ask(self.handler, "/api/history", Host="localhost")
        self.assertEqual(status, 500)
        self.assertIn("application/json", head)
        self.assertIn("error", json.loads(body))

    def test_a_nonsense_report_date_shows_this_week(self):
        for query in ("/report?date=<script>x</script>", "/report?date=9999-12-31", "/report?date="):
            status, body = dashboard.route(self.dir, query)
            self.assertEqual(status, 200, query)
            self.assertNotIn("<script>x", body)


class ReportEndToEndTests(SessionBase):
    def test_the_runner_stops_and_leaves_a_row_and_both_reports(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        recording = os.path.join(self.dir, "recording")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            live_run.save_history(self.scen.day, self.journals, recording, self.ctx)
        self.assertIn("reports:", out.getvalue(), out.getvalue())
        reports = os.path.join(self.dir, "reports")
        with open(os.path.join(reports, "daily_%s.txt" % self.scen.day), encoding="utf-8") as fh:
            daily = fh.read()
        self.assertIn("Counts as a paper session: no", daily)                 # one check is not a day
        self.assertIn("Advice book: slippage", daily)
        self.assertEqual(sum(1 for n in os.listdir(reports) if n.startswith("weekly_")), 1)
        rows = history.saved_rows(os.path.join(self.dir, "history"))
        self.assertEqual(rows[0]["assumptions"]["shadow_book"]["slippage_points_per_leg"],
                         str(self.ctx.cfg.slippage_points_per_leg))
        status, body = dashboard.route(self.journals, "/report?date=%s" % self.scen.day)
        self.assertEqual(status, 200)
        for text in ("Paper report, week", "Missed opportunities", "Advice book (simulated)"):
            self.assertIn(text, body)

    def test_the_recorded_analysis_prints_the_five_sections_with_the_entry_price(self):
        s = self.session()
        text = report.recorded_analysis(self.journals, self.scen.day)
        for part in ("RECORDED ANALYSIS", "A. MARKET", "B. STRATEGY: Iron Condor", "C. TRADE LEGS", "Entry price",
                     "D. RISK AND REWARD", "E. DECISION: TRADE"):
            self.assertIn(part, text)
        self.assertIn(s.runner.last_advice["trade"]["legs"][0]["limit_price"], text)
        self.assertIsNone(report.recorded_analysis(self.journals, self.scen.day, "09:00"))

    def test_the_scorecard_says_why_each_strategy_was_accepted_or_rejected(self):
        view, path = self.state_file(self.session())
        cards = {c["key"]: c for c in view["advice"]["scorecard"]}
        self.assertEqual(cards[E.CONDOR]["decision"], "ACCEPTED")
        self.assertEqual(cards[E.CREDIT]["decision"], "REJECTED")
        for card in cards.values():
            self.assertTrue(card["decision_reasons"])
            self.assertNotIn("_blockers", card)

    def test_a_row_saved_before_this_version_still_shows_everywhere(self):
        s = self.session()
        s.finish(T1230 + datetime.timedelta(minutes=1))
        folder = os.path.join(self.dir, "history")
        row = history.build_day(self.scen.day, self.journals, self.dir, folder, ctx=self.ctx)
        del row["assumptions"]
        del row["advice"]["coverage"]
        with mock.patch.object(history, "saved_rows", return_value=[row]):
            for path in ("/history", "/report?date=%s" % self.scen.day):
                self.assertEqual(dashboard.route(self.journals, path)[0], 200, path)
            made = report.write_daily(self.scen.day, folder, os.path.join(self.dir, "reports"))
        self.assertIn("not recorded", made[0])
