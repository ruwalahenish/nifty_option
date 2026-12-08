"""Daily history: what was recommended, what happened, and the prices you actually got.

    python -m tools.history build [--date D]     work out the day's row from its journals and recording, and save it
    python -m tools.history show                 every saved day, with the counts so far
    python -m tools.history fill --side SELL --strike 26000 --type PE --expiry 2026-12-15 --price 54.5 --quantity 65
    python -m tools.history void 3               cancel fill number 3 (nothing is ever deleted)

The live runner runs `build` when it stops. Saved rows and fills are append-only journals in trader/history/. A row
describes SIMULATED books; your own results appear only if you enter your fills. Not financial advice.
"""
import argparse
import csv
import datetime as dt
import json
import os
import sys
from decimal import Decimal, InvalidOperation

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from nifty_core import pipeline                                    # noqa: E402
from nifty_core.data.models import CE, PE, Candle, OptionContract  # noqa: E402
from nifty_core.errors import NiftyError                           # noqa: E402
from nifty_core.history import outcome                             # noqa: E402
from nifty_core.journal import journal as journal_mod              # noqa: E402
from nifty_core.market.ist import ist_datetime, to_ist             # noqa: E402

HISTORY_DIR = os.path.join(PROJECT, "trader", "history")
JOURNAL_DIR = os.path.join(PROJECT, "trader", "journal")
RECORDINGS = os.path.join(PROJECT, "data", "recordings")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ROW_TIME = dt.time(15, 40)


def rows_path(history_dir):
    return os.path.join(history_dir, "history_real.jsonl")


def fills_path(history_dir):
    return os.path.join(history_dir, "fills_real.jsonl")


def read_candles(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return [Candle(to_ist(dt.datetime.fromisoformat(r["start"])), 5, r["open"], r["high"], r["low"], r["close"])
                for r in csv.DictReader(fh)]


def live_fills(history_dir, day=None):
    """Your fills still standing (not voided), each with its number; of one day when `day` is given."""
    records = [r for r in journal_mod.read_records(fills_path(history_dir)) if r["kind"] == "MANUAL_FILL"]
    voided = {r["payload"]["void"] for r in records if "void" in r["payload"]}
    out = [dict(r["payload"], number=r["seq"]) for r in records
           if "void" not in r["payload"] and r["seq"] not in voided]
    return [f for f in out if day is None or f["date"] == day.isoformat()]


class _Path(object):
    def __init__(self, path):
        self.path = path


def _assumptions(path, day):
    """What the newest run of `day` in this journal said it assumed; {} for a missing or older journal."""
    found = {}
    for r in journal_mod.read_records(path):
        if r["kind"] == "RUN_START" and r["payload"].get("day") == day.isoformat():
            found = r["payload"].get("assumptions") or found
    return found


def build_day(day, journal_dir=JOURNAL_DIR, recordings=RECORDINGS, history_dir=HISTORY_DIR, ctx=None, day_dir=None):
    """The day's row, saved. None when the day has no live journal. `day_dir`: that day's recording folder, when it is
    not recordings/<date>."""
    live = os.path.join(journal_dir, "live_%s.jsonl" % day.isoformat())
    if not os.path.exists(live):
        return None
    ctx = ctx or pipeline.load_context(None, "real_readonly", "advisory")
    advice = [r["payload"] for r in journal_mod.read_records(live)
              if r["kind"] == "ADVICE" and r["payload"]["decision_time"][:10] == day.isoformat()]
    book = os.path.join(journal_dir, "advicebook_%s.jsonl" % day.isoformat())
    paper_trades = pipeline.restore_trades(_Path(live), day)
    book_trades = pipeline.restore_trades(_Path(book), day) if os.path.exists(book) else []
    fills = outcome.fill_result(live_fills(history_dir, day), ctx.cost_engine)
    day_dir = day_dir or os.path.join(recordings, day.isoformat())
    row = outcome.build(day, advice, read_candles(os.path.join(day_dir, "candles.csv")),
                        paper_trades, book_trades, ctx.direction_params.flat_day_pct, fills,
                        {"shadow_book": _assumptions(live, day), "advice_book": _assumptions(book, day)})
    journal_mod.Journal(rows_path(history_dir), "real", "history").append(
        "DAY_OUTCOME", ist_datetime(day, ROW_TIME), row)
    return row


def saved_rows(history_dir=HISTORY_DIR):
    """The newest saved row of each day, oldest day first."""
    latest = {}
    for r in journal_mod.read_records(rows_path(history_dir)):
        if r["kind"] == "DAY_OUTCOME":
            latest[r["payload"]["day"]] = r["payload"]
    return [latest[day] for day in sorted(latest)]


def describe(row):
    reading, actual, advice = row["reading"], row["actual"], row["advice"]

    def word(x):
        return "-" if x is None else str(x).replace("_", " ")
    out = ["%s%s" % (row["day"], "" if actual and actual["complete"] else "  (incomplete day: not judged)")]
    if reading:
        out.append("  Reading at %s: %s (confidence %s) at %s" % (
            reading["time"][11:16], word(reading["level"]), reading["confidence"], reading["spot"]))
    else:
        out.append("  Reading: none")
    if actual:
        moved = "" if actual["move_points"] is None else "; after the reading %s points (%s%%)" % (
            actual["move_points"], actual["move_pct"])
        out.append("  Market: open %s high %s low %s close %s%s" % (
            actual["open"], actual["high"], actual["low"], actual["close"], moved))
    out.append("  Direction: %s    Range: %s" % (word(row["direction_result"]), word(row["range_result"])))
    first = advice["first_trade"]
    if first:
        legs = ", ".join("%s %s %s at %s" % (l["action"], l["strike"], l["type"], l["limit_price"]) for l in first["legs"])
        out.append("  Recommended at %s: %s (%s), max loss INR %s" % (
            first["time"][11:16], first["strategy"], legs, first["max_loss_inr"]))
    else:
        why = ", ".join("%s x%d" % kv for kv in list(advice["no_trade_reasons"].items())[:3])
        out.append("  Recommended: no trade (%d checks%s)" % (advice["checks"], ": " + why if why else ""))
    for name, key in (("Advice book", "advice_book"), ("Shadow book", "paper_book")):
        out.append("  %s (simulated): %d trade(s), net INR %s" % (name, len(row[key]["trades"]), row[key]["net_pnl_inr"]))
    for item in row["refused_by_advice"]:
        out.append("  Shadow book traded at %s while the advice refused: net INR %s" % (
            item["opened_at"][11:16], item["net_pnl_inr"]))
    mine = row.get("your_fills")
    if mine:
        out.append("  Your fills: %d, %s" % (len(mine["fills"]), "still open: %s" % ", ".join(mine["open_contracts"])
                   if mine["open_contracts"] else "net INR %s after estimated costs" % mine["net_pnl_inr"]))
    return "\n".join(out)


def describe_totals(rows):
    t = outcome.totals(rows)
    return ("%d day(s). Direction right on %d of %d judged. Move within the expected range on %d of %d. "
            "Recommendations on %d day(s). Simulated net: advice book INR %s, shadow book INR %s.\n"
            "Too few days prove nothing; the plan asks for 30 to 60 sessions." % (
                t["days"], t["direction_correct"], t["direction_judged"], t["within_base_range"], t["range_judged"],
                t["days_with_a_recommendation"], t["advice_book_net_inr"], t["paper_book_net_inr"]))


def add_fill(a, history_dir, now, ctx=None):
    ctx = ctx or pipeline.load_context(None, "real_readonly", "advisory")
    expiry = dt.date.fromisoformat(a.expiry)
    lot = ctx.specs.lot_size(expiry, ctx.data_mode).value
    if a.quantity <= 0 or a.quantity % lot:
        raise SystemExit("error: the quantity must be a multiple of the lot size %d" % lot)
    contract = OptionContract("NIFTY", expiry, a.strike, a.type)
    try:
        price = Decimal(a.price)
    except InvalidOperation:
        price = None
    if price is None or not price.is_finite() or price <= 0:
        raise SystemExit("error: the price must be a number above zero")
    day = dt.date.fromisoformat(a.date) if a.date else now.date()
    at = ist_datetime(day, dt.time.fromisoformat(a.time)) if a.time else now
    record = journal_mod.Journal(fills_path(history_dir), "real", "fills").append("MANUAL_FILL", at, {
        "date": day.isoformat(), "time": a.time, "side": a.side, "contract": contract.symbol, "price": a.price,
        "quantity": a.quantity, "note": a.note})
    return "fill %d saved: %s %d %s at %s on %s" % (record["seq"], a.side, a.quantity, contract.symbol, a.price, day)


def rebuild(day, a):
    """A fill changes its day's result, so that day's row is worked out again."""
    if build_day(day, a.journal_dir, a.recordings, a.history_dir):
        print("the history row of %s was updated" % day)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m tools.history", description=__doc__.split("\n")[0])
    p.add_argument("--history-dir", default=HISTORY_DIR)
    p.add_argument("--journal-dir", default=JOURNAL_DIR)
    p.add_argument("--recordings", default=RECORDINGS)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("build").add_argument("--date", default=None)
    sub.add_parser("show").add_argument("--json", action="store_true")
    f = sub.add_parser("fill", help="record a price you actually traded at")
    f.add_argument("--side", required=True, choices=("BUY", "SELL"))
    f.add_argument("--strike", required=True, type=int)
    f.add_argument("--type", required=True, choices=(CE, PE))
    f.add_argument("--expiry", required=True, help="YYYY-MM-DD")
    f.add_argument("--price", required=True)
    f.add_argument("--quantity", required=True, type=int, help="units, a multiple of the lot size")
    f.add_argument("--date", default=None, help="default today")
    f.add_argument("--time", default=None, help="HH:MM IST, default now")
    f.add_argument("--note", default=None)
    sub.add_parser("void").add_argument("number", type=int)
    a = p.parse_args(argv)
    now = dt.datetime.now(IST)
    try:
        if a.command == "build":
            day = dt.date.fromisoformat(a.date) if a.date else now.date()
            row = build_day(day, a.journal_dir, a.recordings, a.history_dir)
            print(describe(row) if row else "No live journal for %s: nothing to build." % day)
        elif a.command == "show":
            rows = saved_rows(a.history_dir)
            if a.json:
                print(json.dumps({"days": rows, "totals": outcome.totals(rows)}, indent=1))
            else:
                print("\n\n".join([describe(r) for r in rows] + [describe_totals(rows)]) if rows else "No history yet.")
        elif a.command == "fill":
            print(add_fill(a, a.history_dir, now))
            rebuild(dt.date.fromisoformat(a.date) if a.date else now.date(), a)
        else:
            standing = {x["number"]: x for x in live_fills(a.history_dir)}
            if a.number not in standing:
                raise SystemExit("error: there is no standing fill number %d" % a.number)
            journal_mod.Journal(fills_path(a.history_dir), "real", "fills").append("MANUAL_FILL", now, {"void": a.number})
            print("fill %d cancelled" % a.number)
            rebuild(dt.date.fromisoformat(standing[a.number]["date"]), a)
    except (NiftyError, ValueError) as e:
        sys.exit("error: %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
