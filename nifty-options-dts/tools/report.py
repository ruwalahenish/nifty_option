"""Paper reports and the day's structured analysis.

    python -m tools.report daily [--date D]            one day: range against actual, signals, results, assumptions
    python -m tools.report weekly [--date D]           the week of that day, then everything so far
    python -m tools.report analysis [--date D] [--at HH:MM]
                                                       the A to E analysis as it was recorded

The live runner writes the daily and weekly report to trader/reports/ when it stops. Read-only apart from those files
and from building a day's history row that is still missing. PAPER ONLY. Not financial advice.
"""
import argparse
import datetime as dt
import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from nifty_core import pipeline                                    # noqa: E402
from nifty_core.advisory import daily                              # noqa: E402
from nifty_core.errors import NiftyError                           # noqa: E402
from nifty_core.history import report                              # noqa: E402
from nifty_core.journal import journal as journal_mod              # noqa: E402
from tools import history as history_tool                          # noqa: E402

REPORTS_DIR = os.path.join(PROJECT, "trader", "reports")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def absent_days(rows, day, today, calendar=None):
    """Trading days of `day`'s week, before `today`, that have no saved row."""
    calendar = calendar or pipeline.load_context(None, "real_readonly", "advisory").calendar
    saved = {r["day"] for r in rows}
    first, last = report.week_of(day)
    out, d = [], first
    while d <= last and d < today:
        try:
            trading = calendar.session(d) is not None
        except NiftyError:                      # a year without a verified calendar: nothing can be said about it
            trading = False
        if trading and d.isoformat() not in saved:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _save(reports_dir, name, text):
    os.makedirs(reports_dir, exist_ok=True)
    path = os.path.join(reports_dir, name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text + "\n")
    return path


def write_daily(day, history_dir, reports_dir):
    """(text, path) of the day's report, or None when the day has no saved row."""
    rows = history_tool.saved_rows(history_dir)
    row = next((r for r in rows if r["day"] == day.isoformat()), None)
    if row is None:
        return None
    text = report.daily_text(row, [r for r in rows if r["day"] <= row["day"]])
    return text, _save(reports_dir, "daily_%s.txt" % day.isoformat(), text)


def write_weekly(day, history_dir, reports_dir, today, calendar=None):
    rows = history_tool.saved_rows(history_dir)
    text = report.weekly_text(rows, day, absent_days(rows, day, today, calendar))
    return text, _save(reports_dir, "weekly_%s.txt" % report.week_of(day)[0].isoformat(), text)


def recorded_analysis(journal_dir, day, at=None):
    """The A to E text of the latest advice of `day` (at or before `at`, "HH:MM"), or None."""
    path = os.path.join(journal_dir, "live_%s.jsonl" % day.isoformat())
    records = [r["payload"] for r in journal_mod.read_records(path)
               if r["kind"] == "ADVICE" and r["payload"]["decision_time"][:10] == day.isoformat()
               and (at is None or r["payload"]["decision_time"][11:16] <= at)]
    if not records:
        return None
    advice = records[-1]
    head = "RECORDED ANALYSIS of %s %s. A record of what was said then, not a current price." % (
        day.isoformat(), advice["decision_time"][11:16])
    return head + "\n\n" + daily.text(daily.structured(advice))


def _say(text):
    """Print without failing on a character this console cannot show (a rupee sign in a Windows code page)."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "replace").decode(encoding, "replace"))


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m tools.report", description=__doc__.split("\n")[0])
    p.add_argument("what", choices=("daily", "weekly", "analysis"))
    p.add_argument("--date", default=None, help="YYYY-MM-DD, default today")
    p.add_argument("--at", default=None, metavar="HH:MM", help="analysis only: the latest one at or before this time")
    p.add_argument("--history-dir", default=history_tool.HISTORY_DIR)
    p.add_argument("--journal-dir", default=history_tool.JOURNAL_DIR)
    p.add_argument("--recordings", default=history_tool.RECORDINGS)
    p.add_argument("--reports-dir", default=REPORTS_DIR)
    a = p.parse_args(argv)
    today = dt.datetime.now(IST).date()
    try:
        day = dt.date.fromisoformat(a.date) if a.date else today
        if a.what == "analysis":
            if a.at is not None:
                a.at = dt.time.fromisoformat(a.at).strftime("%H:%M")
            text = recorded_analysis(a.journal_dir, day, a.at)
            _say(text or "No analysis was recorded for %s." % day)
            return 0
        if a.what == "daily":
            if not any(r["day"] == day.isoformat() for r in history_tool.saved_rows(a.history_dir)):
                history_tool.build_day(day, a.journal_dir, a.recordings, a.history_dir)
            made = write_daily(day, a.history_dir, a.reports_dir)
            if made is None:
                print("No live journal for %s: there is nothing to report." % day)
                return 0
        else:
            made = write_weekly(day, a.history_dir, a.reports_dir, today)
        _say(made[0] + "\n\nsaved: " + made[1])
    except (NiftyError, ValueError) as e:
        sys.exit("error: %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
