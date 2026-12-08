"""Scheduled market events (RBI policy, Union Budget, US Fed, CPI, ...), maintained by hand in config/market/events.json.

An empty list is not the same as "nothing is scheduled". The file therefore says how far it has been REVIEWED
(`reviewed_through`). For a day beyond that date, or when the file cannot be read, one HIGH-impact placeholder event is
reported, so the ordinary event rule refuses new entries until a person has looked. Reading only. PAPER trading only.
"""
import datetime
import os
from collections import namedtuple

from ..errors import ConfigError, NiftyError
from ..versioned import ROOT, load_json
from ..data.models import IMPACTS

DEFAULT_PATH = os.path.join(ROOT, "config", "market", "events.json")
HOW_TO = 'add the dates, then run: python -m tools.events reviewed-through YYYY-MM-DD'

EventCalendar = namedtuple("EventCalendar", "reviewed_through reviewed_on events problem")


def _day(text, what):
    try:
        return datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise ConfigError("%s is not a YYYY-MM-DD date: %r" % (what, text))


def parse(doc):
    """The calendar from its JSON document. Raises ConfigError on anything malformed."""
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or doc.get("kind") != "EVENT_CALENDAR":
        raise ConfigError('an event calendar needs "schema_version": 1 and "kind": "EVENT_CALENDAR"')
    through = doc.get("reviewed_through")
    events = []
    for i, e in enumerate(doc.get("events") or []):
        if not isinstance(e, dict) or not e.get("name"):
            raise ConfigError("events[%d] needs a date, a name and an impact" % i)
        if e.get("impact") not in IMPACTS:
            raise ConfigError("events[%d].impact must be one of %s" % (i, ", ".join(IMPACTS)))
        events.append((_day(e.get("date"), "events[%d].date" % i), str(e["name"]), e["impact"]))
    return EventCalendar(None if through is None else _day(through, "reviewed_through"), doc.get("reviewed_on"),
                         tuple(sorted(events)), None)


def load(path=None):
    """The calendar, never raising: a file that cannot be used comes back with `problem` set and nothing reviewed."""
    path = path or DEFAULT_PATH
    try:
        return parse(load_json(path, "event calendar"))
    except NiftyError as e:
        return EventCalendar(None, None, (), str(e))


UNKNOWN = "UNKNOWN EVENTS: "


def is_unknown(event):
    """True for the placeholder that stands for "the calendar was not reviewed": it is not a scheduled event."""
    return event.name.startswith(UNKNOWN)


def reviewed(calendar, day):
    return calendar.reviewed_through is not None and day <= calendar.reviewed_through


def gap_text(calendar, day):
    """Why `day` is not covered, or None when it is."""
    if calendar.problem:
        return "the event calendar cannot be read: %s" % calendar.problem
    if reviewed(calendar, day):
        return None
    until = "never" if calendar.reviewed_through is None else "only through %s" % calendar.reviewed_through
    return "the event calendar has been reviewed %s, not for %s (%s)" % (until, day, HOW_TO)


def scenario_events(calendar, day):
    """The day's events in the scenario format, plus the placeholder when the day has not been reviewed."""
    out = [{"date": d, "name": name, "impact": impact} for d, name, impact in calendar.events if d == day]
    gap = gap_text(calendar, day)
    if gap is not None:
        out.append({"date": day, "name": UNKNOWN + gap, "impact": "HIGH"})
    return [{"when": e["date"].isoformat(), "name": e["name"], "impact": e["impact"]} for e in out]
