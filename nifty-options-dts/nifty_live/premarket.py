"""The pre-market report: GIFT NIFTY, global indices, yesterday, India VIX, FII / DII, headlines and today's events.

    python -m nifty_live.premarket            collect, print and save data/recordings/<today>/premarket.json

Read-only. Run it before 09:15. The direction it prints is PROVISIONAL (stage PRE_MARKET, confidence LOW): the market's
own first 15 minutes decide. A snapshot taken before the open is never overwritten by a later one. Nothing is filled in:
what the service did not send is listed as missing. Headlines are shown as received and are not scored.
"""
import argparse
import datetime as dt
import json
import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from nifty_core import pipeline                                                # noqa: E402
from nifty_core.data.fixture_provider import FixtureProvider, parse_scenario   # noqa: E402
from nifty_core.direction import engine as direction_engine                    # noqa: E402
from nifty_core.errors import NiftyError                                       # noqa: E402
from nifty_core.market import events as events_mod                             # noqa: E402
from nifty_core.market.ist import FixedClock, ist_datetime                                   # noqa: E402
from nifty_live import context_recorder, recorder                              # noqa: E402
from nifty_live import upstox_reader as ur                                     # noqa: E402

FILE = "premarket.json"
POST_FILE = "postmarket.json"
NEWS_DAYS, NEWS_LINES = 3, 8
NEWS_KEYS = context_recorder.NEWS_KEYS
FLOWS = (("fii_cash", "fii", "NSE_EQ|CASH"), ("dii_cash", "dii", "NSE_EQ|CASH"),
         ("fii_index_futures", "fii", "NSE_FO|INDEX_FUTURES"))


def _quote(q):
    if q is None or not q["last"]:
        return None
    when = q["last_trade_time"]
    return {"last": q["last"], "prev_close": q["prev_close"] or None,
            "last_trade_time": None if when is None else when.replace(microsecond=0).isoformat()}


def collect(token, now, transport=None, after_close=False, news_since=None):
    """One snapshot as a JSON-safe dict. A part that fails is listed in "problems" and left empty. `after_close` also
    takes the flows of today (published after the close); `news_since` limits the headlines to those after that time."""
    doc = {"collected_at": now.replace(microsecond=0).isoformat(), "gift_nifty": None, "india_vix": None, "global": {},
           "flows": {}, "news": [], "problems": []}
    keys = dict((name, key) for name, key in context_recorder.KEYS)
    try:
        quotes = ur.get_quotes(token, list(keys.values()), transport)
        doc["gift_nifty"] = _quote(quotes.get(keys["gift_nifty"]))
        doc["india_vix"] = _quote(quotes.get(keys["india_vix"]))
        for name in direction_engine.GLOBAL_NAMES:
            found = _quote(quotes.get(keys[name]))
            if found is not None:
                doc["global"][name] = found
        missing = sorted(n for n, k in keys.items() if n != "nifty" and _quote(quotes.get(k)) is None)
        if missing:
            doc["problems"].append("no quote for %s" % ", ".join(missing))
    except ur.UpstoxReadError as e:
        doc["problems"].append("market quotes failed: %s" % e)
    today = now.date().isoformat()
    for name, who, segment in FLOWS:
        try:
            rows = [r for r in ur.get_flows(token, who, segment, transport) if after_close or r["date"] < today]
            if rows:
                doc["flows"][name] = rows[0]
            else:
                doc["problems"].append("no %s figures" % name.replace("_", " "))
        except ur.UpstoxReadError as e:
            doc["problems"].append("%s failed: %s" % (name.replace("_", " "), e))
    try:
        since = news_since or now - dt.timedelta(days=NEWS_DAYS)
        doc["news"] = [{"published": when.replace(microsecond=0).isoformat(), "heading": heading}
                       for when, heading in ur.get_news(token, NEWS_KEYS, transport) if since <= when <= now][:NEWS_LINES]
    except ur.UpstoxReadError as e:
        doc["problems"].append("news failed: %s" % e)
    return doc


def load(out_dir):
    try:
        with open(os.path.join(out_dir, FILE), "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        dt.datetime.fromisoformat(doc["collected_at"])
        return doc
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(doc, out_dir):
    save_as(doc, out_dir, FILE)


def save_as(doc, out_dir, name):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, name)
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(path + ".tmp", path)


def _has_markets(doc):
    return doc is not None and bool(doc.get("gift_nifty") or doc.get("global"))


def ensure(token, out_dir, now, session_open, transport=None):
    """The day's snapshot: refreshed before the open; after it, an existing one is kept and a missing one is taken late
    (its collected_at says so, and nothing earlier in the day may use it). A snapshot without any market quote never
    replaces one that has them, and is taken again next time."""
    existing = load(out_dir)
    if existing is not None and existing["collected_at"][:10] != now.date().isoformat():
        existing = None
    if _has_markets(existing) and now.time() >= session_open:
        return existing
    doc = collect(token, now, transport)
    if _has_markets(existing) and not _has_markets(doc):
        return existing
    save(doc, out_dir)
    return doc


def _move(q):
    if not q or not q.get("prev_close"):
        return "not available"
    last, previous = float(q["last"]), float(q["prev_close"])
    return "%.2f (%+.2f%%, last trade %s)" % (last, (last / previous - 1) * 100,
                                              (q.get("last_trade_time") or "unknown")[:16].replace("T", " "))


def _net(row):
    if not row or not row.get("buy_amount") or not row.get("sell_amount"):
        return "not available"
    return "net %+.0f crore on %s" % (float(row["buy_amount"]) - float(row["sell_amount"]), row["date"])


def report(doc, direction, daily, events, warnings):
    """The report as printable text."""
    out = ["NIFTY PRE-MARKET REPORT, collected %s" % doc["collected_at"][:16].replace("T", " ")]
    out += ["WARNING: %s" % w for w in warnings]
    if daily:
        last = daily[-1]
        out.append("Previous day %s: close %s, high %s, low %s, range %s points" % (
            last.date, last.close, last.high, last.low, last.high - last.low))
    else:
        out.append("Previous day: not available")
    out.append("GIFT NIFTY: %s" % _move(doc.get("gift_nifty")))
    out.append("India VIX: %s" % _move(doc.get("india_vix")))
    for name in direction_engine.GLOBAL_NAMES:
        out.append("%s: %s" % (name.replace("_", " "), _move(doc["global"].get(name))))
    flows = doc.get("flows") or {}
    out.append("FII cash: %s    DII cash: %s" % (_net(flows.get("fii_cash")), _net(flows.get("dii_cash"))))
    futures = flows.get("fii_index_futures") or {}
    if futures.get("total_long_contracts") and futures.get("total_short_contracts"):
        out.append("FII index futures on %s: %s long, %s short contracts" % (
            futures["date"], futures["total_long_contracts"], futures["total_short_contracts"]))
    out.append("(FII / DII amounts read as rupees crore from their size; the service's documentation says INR.)")
    listed = ", ".join("%s (%s)" % (e.name, e.impact) for e in events if not events_mod.is_unknown(e))
    if any(events_mod.is_unknown(e) for e in events):
        out.append("Events today: NOT KNOWN (calendar not reviewed)%s" % (", entered so far: " + listed if listed else ""))
    else:
        out.append("Events today: %s" % (listed or "none"))
    out.append("")
    out.append("DIRECTION (provisional): %s, confidence %s, score %s" % (
        direction["level"].replace("_", " "), direction["confidence"], direction["score"]))
    for title, key in (("For", "supporting"), ("Against", "conflicting"), ("Neutral", "neutral"),
                       ("Not judged", "unavailable"), ("Cautions", "cautions"), ("Wrong if", "invalidation")):
        out += ["  %-10s %s" % (title, line) for line in direction[key]]
    out.append("  %s" % direction["note"])
    if doc.get("news"):
        out.append("")
        out.append("Headlines (not scored):")
        out += ["  %s  %s" % (n["published"][:16].replace("T", " "), n["heading"]) for n in doc["news"]]
    out += ["Missing: %s" % p for p in doc.get("problems") or []]
    return "\n".join(out)


def build(token, out_dir, now, events_file, transport=None, ctx=None):
    """(report text, snapshot). Also saves the daily candles, as the recorder does."""
    day = now.date()
    ctx = ctx or pipeline.load_context(None, "real_readonly", "advisory")
    session = ctx.calendar.session(day)
    if session is None:
        raise SystemExit("There is no trading session on %s." % day)
    market = context_recorder.ContextRecorder(token, out_dir, day, transport)
    market.start()
    doc = ensure(token, out_dir, now, session.open, transport)
    warnings = [] if market.problem is None else [market.problem]
    if now.time() >= session.open:
        warnings.append("the market has already opened, so this is not a pre-market reading. The live page has the "
                        "current direction.")
    events = events_mod.load(events_file)
    gap = events_mod.gap_text(events, day)
    if gap:
        warnings.append(gap)
    scenario = parse_scenario({"schema_version": 1, "scenario": "premarket_%s" % day, "underlying": "NIFTY",
                               "date": day.isoformat(), "interval_minutes": 5, "data_label": "RECORDED_REAL",
                               "candles": [], "chains": [], "events": events_mod.scenario_events(events, day),
                               "context": {"daily": market.daily, "premarket": doc}},
                              ctx.specs, ctx.calendar, ctx.data_mode)
    direction = direction_engine.at(FixtureProvider(scenario, FixedClock(now)), ctx, now)
    return report(doc, direction, scenario.context.daily, scenario.events, warnings), doc


def postmarket(token, out_dir, now, events_file, transport=None, ctx=None):
    """(report text, snapshot) after the close: the day's flows (published after the close), the headlines since the
    close, the closing quotes and the next trading day's events. Saved as postmarket.json. A description, not a forecast."""
    day = now.date()
    ctx = ctx or pipeline.load_context(None, "real_readonly", "advisory")
    session = ctx.calendar.session(day)
    if session is None:
        raise SystemExit("There is no trading session on %s." % day)
    closed = ist_datetime(day, session.close)
    if now < closed:
        raise SystemExit("The market has not closed yet (closes %s). Use the pre-market report or the live page." % session.close)
    doc = collect(token, now, transport, after_close=True, news_since=closed)
    save_as(doc, out_dir, POST_FILE)
    nxt = ctx.calendar.next_trading_day(day)
    events = events_mod.load(events_file)
    return post_report(doc, closed, nxt, events), doc


def post_report(doc, closed, nxt, events):
    out = ["NIFTY POST-MARKET REPORT, collected %s (close was %s)" % (doc["collected_at"][:16].replace("T", " "),
                                                                    closed.strftime("%H:%M"))]
    out.append("India VIX: %s" % _move(doc.get("india_vix")))
    out.append("GIFT NIFTY: %s" % _move(doc.get("gift_nifty")))
    flows = doc.get("flows") or {}
    for name, label in (("fii_cash", "FII cash"), ("dii_cash", "DII cash")):
        row = flows.get(name)
        out.append("%s: %s%s" % (label, _net(row), "" if not row or row["date"] == doc["collected_at"][:10]
                                 else " (today's figure is not published yet)"))
    out.append("(FII / DII amounts read as rupees crore from their size; the service's documentation says INR.)")
    gap = events_mod.gap_text(events, nxt)
    listed = ", ".join("%s (%s)" % (name, impact) for d, name, impact in events.events if d == nxt)
    out.append("Next trading day %s: %s" % (nxt, "events NOT KNOWN (%s)" % gap if gap else (listed or "no scheduled events")))
    if doc.get("news"):
        out += ["", "Headlines since the close (not scored):"]
        out += ["  %s  %s" % (n["published"][:16].replace("T", " "), n["heading"]) for n in doc["news"]]
    else:
        out.append("No headline since the close.")
    out += ["Missing: %s" % p for p in doc.get("problems") or []]
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m nifty_live.premarket", description=__doc__.split("\n")[0])
    p.add_argument("--out-dir", default=None, help="recording folder (default data/recordings/<today>)")
    p.add_argument("--events-file", default=events_mod.DEFAULT_PATH)
    p.add_argument("--after-close", action="store_true", help="the post-market report instead (today's flows, headlines since the close, tomorrow's events)")
    a = p.parse_args(argv)
    now = recorder.now_ist()
    out_dir = a.out_dir or os.path.join(PROJECT, "data", "recordings", now.date().isoformat())
    try:
        text, _ = (postmarket if a.after_close else build)(ur.token_from_env(), out_dir, now, a.events_file)
    except (ur.UpstoxReadError, NiftyError) as e:
        sys.exit("refused: %s" % e)
    print(text.encode(sys.stdout.encoding or "utf-8", "replace").decode(sys.stdout.encoding or "utf-8", "replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
