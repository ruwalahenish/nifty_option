"""Daily and weekly paper reports, from the saved history rows. Pure: it is handed the rows and returns data and text.

SESSION       A day counts toward the 30 to 60 paper sessions only when its candles reach the close, the first check was
              made by 10:00, the last at or after 15:15, and at least 80% of the 5-minute checks from 09:45 to 15:15 had
              usable data. A half-watched day is not evidence.
FALSE SIGNAL  a recommendation the advice book followed to a loss, or a direction reading that turned out wrong.
MISSED        the paper shadow book gained on an entry made while the advice said no. AVOIDED: it lost on one.
              Only setups the shadow book actually traded can be seen; any other missed move is unknown.
A position that was closed because the runner stopped is not judged either way. Every figure is SIMULATED.
"""
import datetime
from decimal import Decimal

from ..backtest import metrics
from . import outcome

SESSIONS_NEEDED, SESSIONS_WANTED = 30, 60
MIN_TRADES = 30
FIRST_CHECK_BY, LAST_CHECK_FROM = datetime.time(10, 0), datetime.time(15, 15)
USABLE_PCT = 80
BANDS = ("WITHIN_CONSERVATIVE", "WITHIN_BASE", "WITHIN_WIDE", "BEYOND_WIDE")
ZERO = Decimal(0)


def _clock(text):
    return datetime.datetime.fromisoformat(text).time()


def _words(value):
    return "-" if value in (None, "") else str(value).replace("_", " ")


def session_problem(row):
    """Why the day does not count as a paper session, or None when it does."""
    coverage = (row.get("advice") or {}).get("coverage")
    if not (row.get("actual") or {}).get("complete"):
        return "the day's candles do not reach the close"
    if not coverage or not coverage.get("first_check"):
        return "how much of the day was watched was not recorded"
    if _clock(coverage["first_check"]) >= datetime.time(10, 5):
        return "the first check was at %s, after %s" % (
            coverage["first_check"][11:16], FIRST_CHECK_BY.strftime("%H:%M"))
    if _clock(coverage["last_check"]) < LAST_CHECK_FROM:
        return "the last check was at %s, before %s" % (coverage["last_check"][11:16], LAST_CHECK_FROM.strftime("%H:%M"))
    if coverage["usable_checks"] * 100 < USABLE_PCT * coverage["expected_checks"]:
        return "only %d of %d checks had usable data" % (coverage["usable_checks"], coverage["expected_checks"])
    return None


def judged_trades(row, book):
    """The trades of `book` that were managed to their own exit."""
    return [t for t in (row.get(book) or {}).get("trades") or [] if not t.get("administrative")]


def signals(row):
    """{"false", "missed", "avoided"}: one plain sentence for each, of one day."""
    day, false, missed, avoided = row["day"], [], [], []
    for t in judged_trades(row, "advice_book"):
        if Decimal(t["net_pnl_inr"]) < 0:
            false.append("%s %s: the recommendation followed at %s lost INR %s (exit: %s)" % (
                day, "TRADE", t["opened_at"][11:16], -Decimal(t["net_pnl_inr"]), _words(t.get("exit_reason")).lower()))
    if row.get("direction_result") == outcome.WRONG:
        false.append("%s DIRECTION: read as %s, but the market went %s" % (
            day, _words(row["reading"]["level"]).lower(), str(row.get("market_went")).lower()))
    for item in row.get("refused_by_advice") or []:
        if item.get("administrative"):
            continue
        net = Decimal(item["net_pnl_inr"])
        if net > 0:
            missed.append("%s %s: the shadow book gained INR %s while the advice said no: %s" % (
                day, item["opened_at"][11:16], net, item.get("advice_said")))
        elif net < 0:
            avoided.append("%s %s: the shadow book lost INR %s while the advice said no: %s" % (
                day, item["opened_at"][11:16], -net, item.get("advice_said")))
    return {"false": false, "missed": missed, "avoided": avoided}


def _book_totals(rows, book):
    trades = [t for r in rows for t in judged_trades(r, book)]
    nets = [Decimal(t["net_pnl_inr"]) for t in trades]
    exits = {}
    for t in trades:
        exits[t.get("exit_reason")] = exits.get(t.get("exit_reason"), 0) + 1
    unjudged = sum(len((r.get(book) or {}).get("trades") or []) for r in rows) - len(trades)
    return {"trades": len(trades), "won": sum(1 for n in nets if n > 0), "lost": sum(1 for n in nets if n < 0),
            "net_inr": str(sum(nets, ZERO).quantize(Decimal("0.01"))), "exits": dict(sorted(exits.items(), key=str)),
            "not_judged": unjudged, "nets": nets}


def summary(rows):
    """Counts over the days in `rows`. Never a rate without its count."""
    totals = outcome.totals(rows)
    books = {name: _book_totals(rows, name) for name in ("advice_book", "paper_book")}
    advice_nets = books["advice_book"]["nets"]
    verdict = metrics.verdict({"trades": len(advice_nets), "expectancy_95_inr": metrics.mean_interval(advice_nets)},
                              MIN_TRADES)
    for book in books.values():
        del book["nets"]
    found = {"false": [], "missed": [], "avoided": []}
    for row in rows:
        for key, lines in signals(row).items():
            found[key].extend(lines)
    mine = [Decimal(r["your_fills"]["net_pnl_inr"]) for r in rows
            if (r.get("your_fills") or {}).get("net_pnl_inr") is not None]
    return {"days": len(rows), "sessions": sum(1 for r in rows if session_problem(r) is None),
            "direction_judged": totals["direction_judged"], "direction_correct": totals["direction_correct"],
            "range_judged": totals["range_judged"],
            "range_bands": {b: sum(1 for r in rows if r.get("range_result") == b) for b in BANDS},
            "days_with_a_recommendation": totals["days_with_a_recommendation"], "advice_book": books["advice_book"],
            "paper_book": books["paper_book"], "verdict": verdict, "signals": found,
            "your_days_with_a_result": len(mine), "your_net_inr": str(sum(mine, ZERO)) if mine else None}


def progress_text(sessions):
    if sessions < SESSIONS_NEEDED:
        return ("Paper sessions counted: %d of the %d needed (up to %d wanted). Do not treat the recommendations as "
                "reliable yet." % (sessions, SESSIONS_NEEDED, SESSIONS_WANTED))
    return ("Paper sessions counted: %d (needed %d, wanted %d). Enough to look at, which is not the same as showing the "
            "system works: read the results themselves." % (sessions, SESSIONS_NEEDED, SESSIONS_WANTED))


def range_text(row):
    """The predicted range beside what the market then did."""
    reading, actual = row.get("reading") or {}, row.get("actual") or {}
    if not reading or reading.get("base_points") is None:
        return "no range was predicted"
    spot, base = Decimal(reading["spot"]), Decimal(reading["base_points"])
    text = "predicted %s to %s at %s" % (spot - base, spot + base, reading["time"][11:16])
    if not actual:
        return text + "; the actual movement was not recorded"
    text += "; the day traded %s to %s and closed %s" % (actual["low"], actual["high"], actual["close"])
    if row.get("range_result") is None:
        return text + " (not judged)"
    return text + "; largest move after the reading %s points: %s" % (
        actual["largest_move_points"], _words(row["range_result"]).lower())


def _book_line(name, t):
    exits = ", ".join("%s x%d" % (_words(k).lower(), v) for k, v in t["exits"].items())
    text = "%s (simulated): %d trade(s), %d won, %d lost, net INR %s" % (
        name, t["trades"], t["won"], t["lost"], t["net_inr"])
    if exits:
        text += "; exits: " + exits
    if t["not_judged"]:
        text += "; %d not judged (the runner stopped)" % t["not_judged"]
    return text


def _assumption_lines(row):
    out = []
    for key, name in (("advice_book", "Advice book"), ("shadow_book", "Shadow book")):
        a = (row.get("assumptions") or {}).get(key)
        if a:
            out.append("  %s: slippage %s points on every leg; risk per trade INR %s" % (
                name, a.get("slippage_points_per_leg"), a.get("risk_per_trade_inr")))
    return out or ["  not recorded for this day"]


def _signal_lines(found):
    out = []
    for key, title in (("false", "False signals"), ("missed", "Missed opportunities"), ("avoided", "Losses avoided")):
        out.append("%s: %d" % (title, len(found[key])))
        out += ["  - %s" % line for line in found[key]]
    return out


def _summary_lines(s):
    judged, bands = s["direction_judged"], s["range_bands"]
    out = ["Direction right on %d of %d judged day(s)" % (s["direction_correct"], judged),
           "Range: %s" % (", ".join("%s %d" % (_words(b).lower(), bands[b]) for b in BANDS)
                          if s["range_judged"] else "no day judged"),
           "A recommendation appeared on %d day(s)" % s["days_with_a_recommendation"],
           _book_line("Advice book", s["advice_book"]), _book_line("Shadow book", s["paper_book"])]
    if s["your_net_inr"] is not None:
        out.append("Your own recorded fills: net INR %s over %d day(s), after estimated costs" % (
            s["your_net_inr"], s["your_days_with_a_result"]))
    return out


def daily_text(row, all_rows):
    problem = session_problem(row)
    out = ["PAPER REPORT, %s" % row["day"],
           "Counts as a paper session: %s" % ("yes" if problem is None else "no, " + problem),
           progress_text(summary(all_rows)["sessions"]), "",
           "Range: %s" % range_text(row),
           "Direction: %s%s" % (_words((row.get("reading") or {}).get("level")).lower(),
                                " -> %s" % row["direction_result"].lower() if row.get("direction_result") else "")]
    advice = row.get("advice") or {}
    first = advice.get("first_trade")
    if first:
        out.append("Recommended at %s: %s, expiry %s, max loss INR %s" % (
            first["time"][11:16], first["strategy"], first["expiry"], first["max_loss_inr"]))
        out += ["  %s %s %s at %s" % (l["action"], l["strike"], l["type"], l["limit_price"]) for l in first["legs"]]
    else:
        why = ", ".join("%s x%d" % (_words(k).lower(), v) for k, v in list(advice.get("no_trade_reasons", {}).items())[:3])
        out.append("Recommended: no trade%s" % (" (%s)" % why if why else ""))
    out += [_book_line("Advice book", _book_totals([row], "advice_book")),
            _book_line("Shadow book", _book_totals([row], "paper_book")), ""]
    out += _signal_lines(signals(row))
    out += ["", "Assumptions:"] + _assumption_lines(row)
    return "\n".join(out + ["", "Paper analysis only: every fill is simulated. Not financial advice."])


def week_of(day):
    """Monday and Friday of the week `day` is in."""
    monday = day - datetime.timedelta(days=day.weekday())
    return monday, monday + datetime.timedelta(days=4)


def in_week(rows, day):
    first, last = week_of(day)
    return [r for r in rows if first.isoformat() <= r["day"] <= last.isoformat()]


def weekly_text(all_rows, day, absent=()):
    """The week of `day`, then everything so far. `absent`: trading days of that week that have no saved row."""
    first, last = week_of(day)
    week, ever = in_week(all_rows, day), summary(all_rows)
    out = ["PAPER REPORT, week %s to %s" % (first, last), progress_text(ever["sessions"]), "",
           "THIS WEEK: %d day(s) saved, %d counted as sessions" % (len(week), summary(week)["sessions"])]
    for row in week:
        problem = session_problem(row)
        out.append("  %s  %s  advice book INR %s  shadow book INR %s%s" % (
            row["day"], _words(row.get("direction_result") or "NOT_JUDGED").lower(), row["advice_book"]["net_pnl_inr"],
            row["paper_book"]["net_pnl_inr"], "" if problem is None else "  (not counted: %s)" % problem))
    out += ["  %s  no record: the runner did not save this trading day" % d for d in absent]
    if week:
        s = summary(week)
        out += [""] + _summary_lines(s) + [""] + _signal_lines(s["signals"])
    out += ["", "ALL DAYS SO FAR: %d saved, %d counted" % (ever["days"], ever["sessions"])]
    out += _summary_lines(ever) + ["Advice book: %s" % ever["verdict"]]
    return "\n".join(out + ["", "Paper analysis only: every fill is simulated. Not financial advice."])
