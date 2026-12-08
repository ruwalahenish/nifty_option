"""The chain analysis in the running system: recorded files, a restart, the journaled advice and the live page."""
import copy
import datetime
import json
import os
import shutil
import tempfile
from decimal import Decimal as Dec

from nifty_core import pipeline
from nifty_core.journal import journal as J
from nifty_core.live_session import LiveSession
from nifty_core.market.ist import parse_ist
from nifty_live import live_run, recorder
from tests import _scenarios as sc
from tests._base import NoNetworkTestCase
from tests.integration.test_adaptive_pipeline import DAY, Base
from tests.integration.test_advisory import advisory_ctx
from tests.integration.test_pipeline import big_cfg
from tests.unit.test_live_recorder import CHAIN, TOKEN
from tools import csv_to_scenario, live_ui

T1230 = parse_ist("%s 12:30" % DAY)
RECORD_DAY = datetime.date(2026, 11, 5)


def with_extras():
    doc = copy.deepcopy(CHAIN)
    for item in doc["data"]:
        item["expiry"] = "2026-11-17"                      # a real expiry, so the snapshot validates
        for side in ("call_options", "put_options"):
            item[side]["option_greeks"] = {"iv": 12.5, "delta": 0.5}
            item[side]["market_data"]["prev_oi"] = 400
    return lambda url, headers, timeout: (200, json.dumps(doc).encode())


class RecordedDataTests(NoNetworkTestCase):
    def setUp(self):
        super(RecordedDataTests, self).setUp()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ctx = pipeline.load_context(big_cfg())
        self.docs = []

    def record(self, hhmm):
        t = parse_ist("%s %s" % (RECORD_DAY, hhmm))
        recorder.record_snapshot(TOKEN, self.dir, t, "current_week", 2000, with_extras(),
                                 sink=lambda stamp, spot, rows: self.docs.append(live_run.chain_doc(stamp, spot, rows)))

    def test_iv_and_previous_oi_are_the_same_live_and_from_the_csv(self):
        self.record("10:00")
        with open(os.path.join(self.dir, "candles.csv"), "w", encoding="utf-8") as fh:
            fh.write(",".join(recorder.CANDLE_FIELDS) + "\n")
        converted = csv_to_scenario.build(RECORD_DAY.isoformat(), "x", os.path.join(self.dir, "candles.csv"),
                                          os.path.join(self.dir, "chain.csv"))
        self.assertEqual(self.docs, converted["chains"])
        first = converted["chains"][0]["quotes"][0]
        self.assertEqual((first["iv"], first["previous_oi"]), ("12.5", 400))

    def test_a_restart_recovers_the_first_settled_snapshot_of_the_day(self):
        self.assertIsNone(live_run.baseline_from_recording(self.dir, RECORD_DAY, self.ctx))
        for hhmm in ("09:16", "09:21", "09:26"):
            self.record(hhmm)
        found = live_run.baseline_from_recording(self.dir, RECORD_DAY, self.ctx)
        self.assertEqual(found, self.docs[1])
        self.assertIsNone(live_run.baseline_from_recording(self.dir, datetime.date(2026, 11, 6), self.ctx))

    def test_a_damaged_snapshot_is_never_kept_as_the_baseline(self):
        for hhmm in ("09:21", "09:26"):
            self.record(hhmm)
        path = os.path.join(self.dir, "chain.csv")
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        lines[1] = lines[1].replace("2026-11-17", "not-a-date", 1)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write("\n".join(lines))
        self.assertEqual(live_run.baseline_from_recording(self.dir, RECORD_DAY, self.ctx), self.docs[1])

    def test_the_baseline_goes_before_the_newest_snapshots_and_the_newest_stays_newest(self):
        for hhmm in ("09:21", "10:00", "10:05", "10:10"):
            self.record(hhmm)
        with open(os.path.join(self.dir, "candles.csv"), "w", encoding="utf-8") as fh:
            fh.write("start,open,high,low,close,volume\n")
        built = live_run.build_live_scenario(self.dir, RECORD_DAY, self.ctx, self.docs[1:], baseline=self.docs[0])
        self.assertEqual([c.snapshot_time.strftime("%H:%M") for c in built.chains], ["09:21", "10:00", "10:05", "10:10"])
        # while the baseline is still among the newest snapshots it is not added a second time
        built = live_run.build_live_scenario(self.dir, RECORD_DAY, self.ctx, self.docs[:2], baseline=self.docs[0])
        self.assertEqual(len(built.chains), 2)


class SessionTests(Base):
    def session(self):
        scen = sc.scenario("sideways")
        session = LiveSession(advisory_ctx(), os.path.join(self.dir, "trader"), J.Journal(self.path, "fixture", "c"),
                              scen.day, auto_entry=True, advice_cfg=big_cfg())
        session.step(T1230, scen)
        return session

    def page(self, view):
        view.update(mode="LIVE", written_at=T1230.isoformat())
        path = os.path.join(self.dir, "state.json")
        live_run.write_state(view, path)
        return live_ui.live_fragment(path, now=T1230)

    def test_the_view_the_page_and_the_journaled_advice_carry_the_analysis(self):
        view = self.session().snapshot(T1230)
        analysis = view["chain_analysis"]
        self.assertTrue(analysis["rows"])
        self.assertTrue(analysis["resistance_zones"] and analysis["support_zones"])
        advice = self.records("ADVICE")[-1]["payload"]
        self.assertEqual(advice["chain"]["support_zones"], analysis["support_zones"])
        self.assertNotIn("rows", advice["chain"])                      # the journal keeps the summary only
        html = self.page(view)
        for text in ("Option chain analysis", "Resistance zones (call OI)", "Support zones (put OI)", "Put-call ratio",
                     "Strike by strike", "not evidence of direction", "Totals cover strikes"):
            self.assertIn(text, html)

    def test_hostile_text_in_the_state_file_is_escaped(self):
        view = self.session().snapshot(T1230)
        view["chain_analysis"]["observations"] = ["<script>alert(1)</script>"]
        view["chain_analysis"]["rows"][0]["ce"] = dict(view["chain_analysis"]["rows"][0]["ce"] or {},
                                                       liquid=False, why_not=["'><script>x</script>"])
        html = self.page(view)
        self.assertNotIn("<script>", html)

    def test_a_state_without_the_analysis_still_renders(self):
        view = self.session().snapshot(T1230)
        view["chain_analysis"] = None
        self.assertNotIn("Option chain analysis", self.page(view))
