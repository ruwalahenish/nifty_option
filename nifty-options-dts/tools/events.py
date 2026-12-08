"""Keep the scheduled-events calendar (config/market/events.json). No entry is made on a day it has not been reviewed for.

    python -m tools.events status
    python -m tools.events add 2026-02-01 "Union Budget" --impact HIGH
    python -m tools.events reviewed-through 2026-01-31     # "I have entered every event up to and including this date"

Take the dates from the publishers: RBI (monetary policy), India Budget, MOSPI (CPI, GDP), the US Federal Reserve.
HIGH impact blocks new entries for that day; MEDIUM and LOW are recorded only. PAPER trading only.
"""
import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

from nifty_core.errors import NiftyError                      # noqa: E402
from nifty_core.market import events as events_mod            # noqa: E402
from nifty_core.market.ist import IST                         # noqa: E402
from nifty_core.versioned import load_json                    # noqa: E402


def _read(path):
    if not os.path.exists(path):
        return {"schema_version": 1, "kind": "EVENT_CALENDAR", "reviewed_through": None, "reviewed_on": None, "events": []}
    doc = load_json(path, "event calendar")
    events_mod.parse(doc)                       # never rewrite a file that is already wrong
    return doc


def _write(path, doc):
    events_mod.parse(doc)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _date(text):
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD, got %r" % text)


def main(argv=None):
    p = argparse.ArgumentParser(prog="tools.events", description="Keep the scheduled-events calendar.")
    p.add_argument("--file", default=events_mod.DEFAULT_PATH)
    sub = p.add_subparsers(dest="command")
    sub.add_parser("status", help="what is listed and how far it has been reviewed")
    add = sub.add_parser("add", help="add one event")
    add.add_argument("date", type=_date)
    add.add_argument("name")
    add.add_argument("--impact", choices=("LOW", "MEDIUM", "HIGH"), default="HIGH")
    done = sub.add_parser("reviewed-through", help="confirm every event up to this date has been entered")
    done.add_argument("date", type=_date)
    a = p.parse_args(argv)
    today = dt.datetime.now(IST).date()
    try:
        doc = _read(a.file)
        if a.command == "add":
            entry = {"date": a.date.isoformat(), "name": a.name, "impact": a.impact}
            if entry not in doc["events"]:
                doc["events"] = sorted(doc["events"] + [entry], key=lambda e: (e["date"], e["name"]))
                _write(a.file, doc)
            print("listed: %(date)s %(impact)s %(name)s" % entry)
        elif a.command == "reviewed-through":
            doc["reviewed_through"], doc["reviewed_on"] = a.date.isoformat(), today.isoformat()
            _write(a.file, doc)
            print("reviewed through %s (confirmed on %s)" % (a.date, today))
        else:
            calendar = events_mod.parse(doc)
            print("reviewed through: %s" % (calendar.reviewed_through or "never"))
            coming = [e for e in calendar.events if e[0] >= today]
            for day, name, impact in coming:
                print("  %s %-6s %s" % (day, impact, name))
            if not coming:
                print("  no event listed from %s onwards" % today)
            print(events_mod.gap_text(calendar, today) or "today is covered")
    except NiftyError as e:
        sys.exit("error: %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
