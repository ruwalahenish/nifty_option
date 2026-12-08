"""The scheduled-events calendar: an unreviewed day blocks entries; a reviewed day lists exactly its events."""
import datetime as dt
import io
import json
import os
import tempfile
from contextlib import redirect_stdout

from nifty_core.market import events
from tests._base import NoNetworkTestCase
from tools import events as events_cli

DAY = dt.date(2026, 11, 5)


def doc(through=None, listed=()):
    return {"schema_version": 1, "kind": "EVENT_CALENDAR", "reviewed_through": through, "reviewed_on": None,
            "events": list(listed)}


class EventCalendarTests(NoNetworkTestCase):
    def test_the_shipped_file_is_valid(self):
        self.assertIsNone(events.load().problem)

    def test_an_unreviewed_day_gets_a_high_impact_placeholder(self):
        for through in (None, "2026-11-04"):
            got = events.scenario_events(events.parse(doc(through)), DAY)
            self.assertEqual([e["impact"] for e in got], ["HIGH"])
            self.assertIn("UNKNOWN EVENTS", got[0]["name"])

    def test_a_reviewed_day_lists_only_its_own_events(self):
        cal = events.parse(doc("2026-11-30", [{"date": "2026-11-05", "name": "RBI policy", "impact": "HIGH"},
                                              {"date": "2026-11-06", "name": "CPI", "impact": "MEDIUM"}]))
        self.assertEqual(events.scenario_events(cal, DAY),
                         [{"when": "2026-11-05", "name": "RBI policy", "impact": "HIGH"}])
        self.assertEqual(events.scenario_events(cal, dt.date(2026, 11, 9)), [])
        self.assertIsNone(events.gap_text(cal, DAY))

    def test_a_missing_or_broken_file_blocks_instead_of_passing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "events.json")
            self.assertIsNotNone(events.load(path).problem)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(doc("2026-12-31", [{"date": "soon", "name": "x", "impact": "HIGH"}]), fh)
            cal = events.load(path)
            self.assertIsNotNone(cal.problem)
            self.assertEqual(events.scenario_events(cal, DAY)[0]["impact"], "HIGH")

    def test_the_command_adds_events_and_records_the_review(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "events.json")
            with redirect_stdout(io.StringIO()):
                events_cli.main(["--file", path, "add", "2026-11-05", "RBI policy"])
                events_cli.main(["--file", path, "add", "2026-11-05", "RBI policy"])        # listed once
                events_cli.main(["--file", path, "reviewed-through", "2026-11-30"])
            cal = events.load(path)
            self.assertEqual(cal.events, ((DAY, "RBI policy", "HIGH"),))
            self.assertTrue(events.reviewed(cal, DAY))
