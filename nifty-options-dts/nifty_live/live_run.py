"""Live PAPER trading run: poll Upstox read-only, record every snapshot, paper-trade on it, feed the local dashboard.

    python -m nifty_live.live_run --config my_real_config.json --dashboard      # during market hours
    python -m nifty_live.live_run answer FINGERPRINT yes                         # reply to the ticket you were shown
    python -m nifty_live.live_run --replay data/recordings/2026-11-05 --config my_real_config.json --dashboard
    python -m nifty_live.live_run --replay bullish_trend --dashboard             # offline preview on a fixture

Then open http://127.0.0.1:8765/live

* Quotes come from the read-only Upstox Analytics token (env UPSTOX_ANALYTICS_TOKEN). Nothing is ever sent anywhere
  else: fills are SIMULATED, there is no order path, and the dashboard cannot approve anything.
* Do not run the plain recorder at the same time: this command records the same files itself.
* A ticket is entered only after you reply "yes" to that exact ticket, and only while its approval is fresh
  (config data_stale_after_seconds, 60 s by default). An unanswered ticket is released.
* Decisions and exits are made once per five-minute slot (as in a replay); the dashboard's unrealised P&L refreshes at
  every poll. If this program stops while a paper position is open, that position is not managed any more.
PAPER trading only. Not financial advice.
"""
import argparse
import collections
import csv
import datetime as dt
import decimal
import json
import os
import re
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
if PROJECT not in sys.path:
    sys.path.insert(0, PROJECT)

from nifty_core import config as config_mod                                    # noqa: E402
from nifty_core.chain import analysis as chain_analysis                        # noqa: E402
from nifty_core.context import market as market_context                        # noqa: E402
from nifty_core import news as news_mod                                        # noqa: E402
from nifty_core import pipeline                                                # noqa: E402
from nifty_core.data.fixture_provider import load_scenario_file, parse_scenario   # noqa: E402
from nifty_core.errors import JournalError, NiftyError                                       # noqa: E402
from nifty_core.journal import journal as journal_mod                          # noqa: E402
from nifty_core.market import events as events_mod                         # noqa: E402
from nifty_core.live_session import LiveSession                                # noqa: E402
from nifty_live import candle_guard                                            # noqa: E402
from nifty_live import context_recorder                                        # noqa: E402
from nifty_live import freshness                                               # noqa: E402
from nifty_live import premarket                                               # noqa: E402
from nifty_live import recorder                                                # noqa: E402
from nifty_live import upstox_reader as ur                                     # noqa: E402
from tools import csv_to_scenario                                              # noqa: E402
from tools import history as history_tool                                      # noqa: E402
from tools import report as report_tool                                        # noqa: E402
from tools import scoreboard as scoreboard_tool                                  # noqa: E402

TRADER_DIR = os.path.join(PROJECT, "trader")
LIVE_DIR = os.path.join(TRADER_DIR, "live")
STATE_PATH = os.path.join(LIVE_DIR, "state.json")
ANSWERS_PATH = os.path.join(LIVE_DIR, "answers.jsonl")
JOURNAL_DIR = os.path.join(TRADER_DIR, "journal")
FIXTURE_DIR = os.path.join(PROJECT, "tests", "fixtures", "scenarios")
DEFAULT_CONFIG = os.path.join(PROJECT, "config", "config.example.json")
DEFAULT_ADVICE_CONFIG = os.path.join(PROJECT, "my_advice_config.json")    # your REAL limits, for the advice card
DEFAULT_POLL_SECONDS = 5             # one snapshot every 5 s; decisions are still once per 5-minute slot
SPOT_LOG_POINTS = 120                # about 10 minutes of snapshots at the default poll
KEEP_CHAINS = 3                      # the pipeline reads only the newest snapshot; a few are kept for safety
LIVE_MIN_POLL_SECONDS = 5            # fastest live poll; the quote-staleness limit is 60 s, so 5-10 s is comfortable
SLOW_RETRY_AFTER = 10                # failed snapshots in a row after which the runner asks less often
SLOW_RETRY_SECONDS = 30
CALENDAR_WARNING_DAYS = 45           # how far ahead the exchange calendar is checked for a missing year
HEX16 = re.compile(r"^[0-9a-f]{16}$")
ENTRY_MODE_TEXT = {
    "auto": ("ENTRY MODE: AUTOMATIC. A setup that passes every rule and fits the risk limits is entered as a PAPER trade "
             "without asking you, and exits are automatic too. Create the file trader/KILL to stop new entries."),
    "manual": "ENTRY MODE: MANUAL. Every entry waits for your reply: python -m nifty_live.live_run answer <fingerprint> yes"}


# ---------------------------------------------------------------- shared files
def write_state(view, path=STATE_PATH):
    """Replace the dashboard state file in one step. A reader never sees a half-written file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(view, fh, default=str)
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return True
        except OSError:                                  # the dashboard has the file open for a moment: try again
            time.sleep(0.05)
    return False


def read_state(path=STATE_PATH):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


class AnswerInbox(object):
    """Replies written by `live_run answer`, read once each. Replies that existed before this run started are ignored."""

    def __init__(self, path=ANSWERS_PATH):
        self.path = path
        self._offset = os.path.getsize(path) if os.path.exists(path) else 0

    def new(self):
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, "rb") as fh:
            fh.seek(self._offset)
            data = fh.read()
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self._offset += end + 1
        for line in data[:end + 1].decode("utf-8", "replace").splitlines():
            try:
                row = json.loads(line)
                out.append((str(row["fingerprint"]), str(row["reply"])))
            except (ValueError, KeyError, TypeError):
                continue
        return out


def cmd_answer(argv):
    p = argparse.ArgumentParser(prog="live_run answer", description="Reply to ONE waiting paper ticket, word for word.")
    p.add_argument("fingerprint", help="the 16-character fingerprint printed with the ticket")
    p.add_argument("reply", nargs="+", help='your reply; only one that starts with "yes" counts')
    p.add_argument("--answers-file", default=ANSWERS_PATH)
    p.add_argument("--state-file", default=STATE_PATH)
    a = p.parse_args(argv)
    fp = a.fingerprint.strip().lower()
    if not HEX16.match(fp):
        sys.exit("error: the fingerprint is 16 hex characters, as printed on the ticket (got %r)" % a.fingerprint)
    state = read_state(a.state_file)
    waiting = [t["fingerprint"] for t in (state or {}).get("pending_tickets", [])]
    if fp not in waiting:
        print("note: no ticket with this fingerprint is waiting right now (waiting: %s). Your reply is still recorded, "
              "and it will not enter anything unless that ticket is still open." % (", ".join(waiting) or "none"))
    os.makedirs(os.path.dirname(os.path.abspath(a.answers_file)), exist_ok=True)
    with open(a.answers_file, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"fingerprint": fp, "reply": " ".join(a.reply),
                             "written_at": recorder.now_ist().isoformat()}) + "\n")
    print("reply recorded for ticket %s. The running session applies it within a second if the ticket is still fresh." % fp)
    return 0


# ---------------------------------------------------------------- data
def _text(value):
    value = (value or "").strip()
    return value if value != "" else None


def _whole(value):
    value = _text(value)
    return None if value is None else int(value)


def _quote_doc(stamp, r):
    quote = {
        "expiry": _text(r["expiry"]), "strike": _whole(str(r["strike"])), "type": _text(r["type"]),
        "bid": _text(r["bid"]), "ask": _text(r["ask"]), "ltp": _text(r["ltp"]), "bid_qty": _whole(r["bid_qty"]),
        "ask_qty": _whole(r["ask_qty"]), "volume": _whole(r["volume"]), "open_interest": _whole(r["open_interest"]),
        "timestamp": r.get("timestamp") or stamp}
    for field, value in (("iv", _text(r.get("iv"))), ("previous_oi", _whole(r.get("prev_oi")))):
        if value is not None:
            quote[field] = value
    return quote


def chain_doc(stamp, spot, rows):
    """One snapshot as the scenario format wants it (the same text-to-field rules as tools/csv_to_scenario.py)."""
    return {"snapshot_time": stamp, "spot": _text(spot), "quotes": [_quote_doc(stamp, r) for r in rows]}


def read_candles(out_dir):
    path = os.path.join(out_dir, "candles.csv")
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        return [{"start": _text(r["start"]), "open": _text(r["open"]), "high": _text(r["high"]), "low": _text(r["low"]),
                 "close": _text(r["close"]), "volume": _whole(r.get("volume"))} for r in csv.DictReader(fh)]


def usable_context(section, day):
    """(section, None), or (None, why) when the vendor's context cannot be validated. A bad context value must not stop
    the session: positions still have to be managed."""
    try:
        market_context.parse(section, day)
    except NiftyError as e:
        return None, "the market context is not used: %s" % e
    return section, None


def usable_baseline(doc, day, ctx):
    """True when this snapshot can serve as the day's comparison point: at or after 09:20 and valid on its own. A bad
    one must never be kept, because it would then spoil every later poll."""
    try:
        if dt.datetime.fromisoformat(doc["snapshot_time"]).time() < chain_analysis.BASELINE_FROM:
            return False
        parse_scenario({"schema_version": 1, "scenario": "baseline", "underlying": "NIFTY", "date": day.isoformat(),
                        "interval_minutes": 5, "data_label": "RECORDED_REAL", "candles": [], "chains": [doc],
                        "events": []}, ctx.specs, ctx.calendar, ctx.data_mode)
    except (NiftyError, ValueError):
        return False
    return True


def baseline_from_recording(out_dir, day, ctx):
    """After a restart: the first usable snapshot of today already in chain.csv, or None. Reads only up to it."""
    path = os.path.join(out_dir, "chain.csv")
    if not os.path.exists(path):
        return None
    prefix, group = day.isoformat(), []
    with open(path, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            stamp = row.get("snapshot_time") or ""
            if group and stamp != group[0]["snapshot_time"]:
                doc = _recorded_doc(group)
                if doc is not None and usable_baseline(doc, day, ctx):
                    return doc
                group = []
            if stamp.startswith(prefix):
                group.append(row)
    doc = _recorded_doc(group) if group else None
    return doc if doc is not None and usable_baseline(doc, day, ctx) else None


def _recorded_doc(rows):
    try:
        return chain_doc(rows[0]["snapshot_time"], rows[0]["spot"], rows)
    except (KeyError, ValueError):                       # a half-written or damaged row
        return None


def build_live_scenario(out_dir, day, ctx, recent, events=(), context=None, baseline=None):
    """Validated scenario from today's candles file and the newest snapshots kept IN MEMORY by the loop (`recent`).
    Nothing grows with the day, so polling every few seconds stays cheap; chain.csv still holds everything for a replay."""
    chains = list(recent)[-KEEP_CHAINS:]
    if baseline is not None and chains and baseline["snapshot_time"] < chains[0]["snapshot_time"]:
        chains.insert(0, baseline)                       # only for the chain analysis: decisions read the newest one
    doc = {"schema_version": 1, "scenario": "nifty_live_%s" % day, "description": "live session, newest snapshots",
           "underlying": "NIFTY", "date": day.isoformat(), "interval_minutes": 5, "data_label": "RECORDED_REAL",
           "candles": read_candles(out_dir), "chains": chains, "events": list(events), "metadata": {}}
    if context is not None:
        doc["context"] = context
    return parse_scenario(doc, ctx.specs, ctx.calendar, ctx.data_mode)


def calendar_warnings(calendar, day):
    """Say early that a calendar year is missing, instead of failing on the first day that needs it."""
    ahead = day + dt.timedelta(days=CALENDAR_WARNING_DAYS)
    if calendar.covered(ahead):
        return []
    return ["The NSE trading calendar for %d is not in config/market/nse_calendar.json. This program will refuse to run once it "
            "needs a date in that year (an expiry in %d can come up before 31 December). Add it from the NSE holiday "
            "circular." % (ahead.year, ahead.year)]


def feed_gate(verdict, fresh, now, exchange_time):
    """A slot the candle guard lets through is still skipped for new entries when the feed cannot be shown to be current."""
    if verdict.state == candle_guard.GO:
        problem = fresh.problem(now, exchange_time)
        if problem is not None:
            return candle_guard.Verdict(candle_guard.SKIP, problem)
    return verdict


def after_failed_snapshot(error, failures, interval):
    """(why the session must stop or None, seconds to wait before the next poll). Only a refused token ends the session:
    a network or service fault can pass, and stopping would leave the rest of the day, and any open paper position,
    unwatched."""
    if error.status in (401, 403):
        return "stopping: the token was refused", interval
    return None, interval if failures < SLOW_RETRY_AFTER else max(interval, SLOW_RETRY_SECONDS)


def ensure_candles_file(out_dir):
    path = os.path.join(out_dir, "candles.csv")
    if not os.path.exists(path):
        os.makedirs(out_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(",".join(recorder.CANDLE_FIELDS) + "\n")


def scenario_from_recording(folder, day, ctx):
    doc = csv_to_scenario.build(day.isoformat(), "recorded_%s" % day, os.path.join(folder, "candles.csv"),
                                os.path.join(folder, "chain.csv"), context_path=os.path.join(folder, "context.csv"),
                                daily_path=os.path.join(folder, "daily.csv"),
                                future_path=os.path.join(folder, "future_candles.csv"),
                                premarket_path=os.path.join(folder, "premarket.json"))
    return parse_scenario(doc, ctx.specs, ctx.calendar, ctx.data_mode)


def _scenario_path(arg):
    if os.path.exists(arg):
        return arg
    cand = os.path.join(FIXTURE_DIR, arg if arg.endswith(".json") else arg + ".json")
    if os.path.exists(cand):
        return cand
    raise SystemExit("error: no scenario file or recording folder %r" % arg)


# ---------------------------------------------------------------- dashboard thread
def start_dashboard(port, journal_dir, state_path):
    from http.server import ThreadingHTTPServer
    from tools import dashboard
    server = ThreadingHTTPServer((dashboard.bind_host(), port), dashboard.make_handler(os.path.abspath(journal_dir), state_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("dashboard: http://%s:%d/live   (read-only)" % (dashboard.bind_host(), port))
    return server


# ---------------------------------------------------------------- the loop
class Runner(object):
    """Glue between a clock, a source of data and the session. Used by both the live loop and the replay."""

    def __init__(self, ctx, day, journal, mode, state_path=STATE_PATH, inbox=None, out=print, auto_entry=False,
                 advice_cfg=None, prior_week_loss=decimal.Decimal(0), book_journal=None,
                 book_week_loss=decimal.Decimal(0)):
        self.session = LiveSession(ctx, TRADER_DIR, journal, day, auto_entry=auto_entry, advice_cfg=advice_cfg,
                                   prior_week_loss=prior_week_loss, book_journal=book_journal,
                                   book_week_loss=book_week_loss)
        self.mode, self.state_path, self.inbox, self.out = mode, state_path, inbox or AnswerInbox(), out
        self._announced = set()
        self.problem = None
        self.warnings = []
        self.poll_seconds = None

    def publish(self, now):
        view = self.session.snapshot(now)
        view["mode"] = self.mode
        view["written_at"] = recorder.now_ist().isoformat()
        view["problem"] = self.problem
        view["warnings"] = list(self.warnings)
        view["poll_seconds"] = self.poll_seconds
        return write_state(view, self.state_path)

    def announce_tickets(self, now):
        runner = self.session.runner
        for fp, p in ((runner.pending if runner else None) or {}).items():
            if fp in self._announced:
                continue
            self._announced.add(fp)
            window = self.session.ctx.cfg.data_stale_after_seconds
            self.out("\n" + p.ticket.text)
            self.out("  >>> To approve exactly this paper order within %d s, in another terminal:\n"
                     "      python -m nifty_live.live_run answer %s yes\n" % (window, fp))

    def apply_replies(self, now):
        for fp, reply in self.inbox.new():
            status = self.session.answer(fp, reply, now)
            self.out("%s reply for %s -> %s" % (now.strftime("%H:%M:%S"), fp, status))
            self.publish(now)

    def step(self, now, scenario, slot_gate=None):
        for line in self.session.step(now, scenario, slot_gate):
            self.out("%s %s" % (now.strftime("%H:%M:%S"), line))
        self.announce_tickets(now)
        self.publish(now)

    def finish(self, now):
        summary = self.session.finish(now)
        self.publish(now)
        if summary is not None:
            self.out("session finished: entries %d | completed paper trades %d | critical exceptions %d | "
                     "realised net P&L INR %s" % (summary.entries, summary.exits, summary.criticals, summary.net_pnl_inr))
        return summary


def advice_config(a, ctx):
    """The user's real limits for the advice card, or None. Never used to enter anything."""
    path = a.advice_config
    if path is None:
        path = DEFAULT_ADVICE_CONFIG if os.path.exists(DEFAULT_ADVICE_CONFIG) else "none"
    if path == "none" or ctx.selector_params is None:
        return None
    return config_mod.load_config(path)._replace(data_mode=ctx.data_mode)


def books_text(cfg, advice_cfg):
    paper = cfg.risk_per_trade_inr.quantize(decimal.Decimal("1"))
    if advice_cfg is None:
        return "No advice card (no advice config, or the profile has no selector). Paper risk per trade: INR %s." % paper
    return ("ADVICE at your real limits: INR %s risk per trade. PAPER trades are a SHADOW BOOK at INR %s per trade, "
            "for learning only." % (advice_cfg.risk_per_trade_inr.quantize(decimal.Decimal("1")), paper))


def save_history(day, journal_dir, out_dir, ctx):
    """Today's history row and the day's and week's reports. A failure here loses nothing: build them again later."""
    trader = os.path.dirname(os.path.abspath(journal_dir))
    history_dir, reports_dir = os.path.join(trader, "history"), os.path.join(trader, "reports")
    try:
        row = history_tool.build_day(day, journal_dir, history_dir=history_dir, ctx=ctx, day_dir=out_dir)
        if row:
            print("\nTODAY\n" + history_tool.describe(row))
            _, daily_path = report_tool.write_daily(day, history_dir, reports_dir)
            _, weekly_path = report_tool.write_weekly(day, history_dir, reports_dir, day + dt.timedelta(days=1),
                                                      ctx.calendar)
            print("\nreports: %s\n         %s" % (daily_path, weekly_path))
    except (NiftyError, OSError, ValueError, KeyError) as e:
        print("the day's history row could not be saved (%s). Run: python -m tools.history build" % e)
    try:
        scoreboard_tool.update(day, journal_dir, out_dir)
    except (NiftyError, OSError, ValueError, KeyError, ArithmeticError) as e:
        print("the skipped-trades scoreboard could not be updated (%s). Run: python -m tools.scoreboard" % e)


def run_live(a):
    cfg = config_mod.load_config(a.config)
    if cfg.data_mode != "real_readonly":
        sys.exit('error: live quotes are real data, so the config needs "data_mode": "real_readonly" (for example '
                 "my_real_config.json). Use --replay to preview with synthetic fixtures.")
    try:
        token = ur.token_from_env()
    except ur.UpstoxReadError as e:
        sys.exit("%s.\nOpen a NEW terminal after `setx`, or in this one run:\n  $env:%s = "
                 "[Environment]::GetEnvironmentVariable('%s','User')" % (e, ur.TOKEN_ENV, ur.TOKEN_ENV))
    t = recorder.now_ist()
    day = t.date()
    try:
        ctx = pipeline.load_context(cfg, cfg.data_mode, a.profile)
    except NiftyError as e:
        sys.exit("refused: %s" % e)
    if ctx.calendar.session(day) is None:
        sys.exit("%s is not an NSE trading day. Use --replay to preview." % day)
    if not recorder.in_session(t):
        sys.exit("The market is closed (%s IST). Start between 09:15 and 15:40 on a trading day, or use --replay."
                 % t.strftime("%a %H:%M"))
    try:
        expiry = recorder.resolve_expiry(token, a.expiry, today=day, min_days=ctx.strategy_params.min_days_to_expiry)
    except ur.UpstoxReadError as e:
        sys.exit("could not choose an expiry: %s" % e)
    if not ctx.calendar.covered(dt.date.fromisoformat(expiry)):
        sys.exit("refused: the expiry to be traded is %s, but there is no verified NSE calendar for %s. Add it to "
                 "config/market/nse_calendar.json from the NSE holiday circular." % (expiry, expiry[:4]))
    out_dir = a.out_dir or os.path.join(PROJECT, "data", "recordings", day.isoformat())
    journal = journal_mod.Journal(os.path.join(a.journal_dir, "live_%s.jsonl" % day.isoformat()), "real",
                                  "live-%s-%s" % (day.isoformat(), t.strftime("%H%M%S")))
    try:
        advice_cfg = advice_config(a, ctx)
        week_loss = pipeline.week_loss_before(a.journal_dir, day)
        book_journal, book_week_loss = None, decimal.Decimal(0)
        if advice_cfg is not None:                      # the book that follows the advice, at the real limits
            book_journal = journal_mod.Journal(os.path.join(a.journal_dir, "advicebook_%s.jsonl" % day.isoformat()),
                                               "real", "advice-%s" % t.strftime("%H%M%S"))
            book_week_loss = pipeline.week_loss_before(a.journal_dir, day, "advicebook")
    except NiftyError as e:
        sys.exit("refused: %s" % e)
    runner = Runner(ctx, day, journal, "LIVE", a.state_file, auto_entry=a.entry_mode == "auto", advice_cfg=advice_cfg,
                    prior_week_loss=week_loss, book_journal=book_journal, book_week_loss=book_week_loss)
    print("PAPER trading only: real Upstox quotes (read-only), SIMULATED fills, expiry %s. Recording to %s.\n"
          "Journal: %s. Ctrl+C stops the session." % (expiry, out_dir, journal.path))
    print(ENTRY_MODE_TEXT[a.entry_mode])
    print(books_text(cfg, advice_cfg))
    if week_loss:
        print("Paper loss on earlier days this week: INR %s (counts against the weekly limit)." % week_loss)
    server = start_dashboard(a.port, a.journal_dir, a.state_file) if a.dashboard else None
    interval = max(a.interval, LIVE_MIN_POLL_SECONDS)
    runner.poll_seconds = interval
    recent = collections.deque(maxlen=KEEP_CHAINS)
    spot_log = collections.deque(maxlen=SPOT_LOG_POINTS)         # (time, spot) per snapshot: an independent price for the candle guard
    guard = candle_guard.CandleGuard()
    try:
        news_rules = news_mod.load_rules()
    except NiftyError as e:
        sys.exit("refused: %s" % e)
    context = context_recorder.ContextRecorder(token, out_dir, day, news_rules=news_rules)
    context.start()
    session = ctx.calendar.session(day)
    if session is not None:                       # the day's global markets and GIFT NIFTY, for the direction reading
        try:
            context.premarket = premarket.ensure(token, out_dir, recorder.now_ist(), session.open)
        except OSError as e:
            print("WARNING: the pre-market snapshot could not be saved: %s" % e)
    fresh = freshness.FeedFreshness(cfg.data_stale_after_seconds)
    standing = calendar_warnings(ctx.calendar, day)
    failures, said = 0, []

    opening = [baseline_from_recording(out_dir, day, ctx)]       # today's first snapshot, kept across a restart

    def remember(stamp, spot, rows):
        recent.append(chain_doc(stamp, spot, rows))
        if opening[0] is None and usable_baseline(recent[-1], day, ctx):
            opening[0] = recent[-1]
        spot_log.append((dt.datetime.fromisoformat(stamp), decimal.Decimal(str(spot))))
    try:
        while True:
            t = recorder.now_ist()
            exchange_time = context.poll(t)
            events_now = events_mod.load(a.events_file)             # re-read, so an edit applies without a restart
            runner.warnings = standing + [w for w in (events_mod.gap_text(events_now, day),
                                                      context.problem and "context data: %s" % context.problem) if w]
            if runner.warnings != said:
                for line in runner.warnings:
                    if line not in said:
                        print("%s WARNING: %s" % (t.strftime("%H:%M:%S"), line))
                said = list(runner.warnings)
            wait = interval
            try:
                recorder.record_snapshot(token, out_dir, t, expiry, a.window, sink=remember, freshness=fresh,
                                         exchange_time=exchange_time)
                failures, runner.problem = 0, None
            except ur.UpstoxReadError as e:
                failures += 1
                runner.problem = "snapshot failed (%d in a row): %s" % (failures, e)
                print("%s %s" % (t.strftime("%H:%M:%S"), runner.problem))
                stop, wait = after_failed_snapshot(e, failures, interval)
                if stop:
                    print(stop)
                    break
            due = [s for s in runner.session.slots if s <= t]
            # re-read the candles at every poll while a slot is still pending, so a provisional last candle is replaced
            # by its final values; the guard below decides when the slot may be handled
            if (due and due[-1] != runner.session.last_slot) or not os.path.exists(os.path.join(out_dir, "candles.csv")):
                try:
                    recorder.write_candles(token, out_dir, t)
                    context.write_future_bars(t)
                except ur.UpstoxReadError as e:
                    runner.problem = "candles failed: %s" % e
                    print("%s %s" % (t.strftime("%H:%M:%S"), runner.problem))
                ensure_candles_file(out_dir)
            market, why_not = usable_context(context.section(), day)
            if why_not is not None and why_not not in runner.warnings:
                runner.warnings.append(why_not)
            try:
                runner.step(t, build_live_scenario(out_dir, day, ctx, recent, events_mod.scenario_events(events_now, day),
                                                   market, opening[0]),
                            slot_gate=lambda slot, now=t, seen=exchange_time: feed_gate(
                                guard.check(slot, now, read_candles(out_dir), tuple(spot_log)), fresh, now, seen))
            except JournalError as e:
                if runner.session.runner is None:                   # the session could not even open: retrying is pointless
                    print("%s the journal refused this run: %s" % (t.strftime("%H:%M:%S"), e))
                    break
                runner.problem = "journal problem, nothing decided this poll: %s" % e
                print("%s %s" % (t.strftime("%H:%M:%S"), runner.problem))
                runner.publish(t)
            except NiftyError as e:
                runner.problem = "data problem, nothing decided this poll: %s" % e
                print("%s %s" % (t.strftime("%H:%M:%S"), runner.problem))
                runner.publish(t)
            if not recorder.in_session(recorder.now_ist()):
                break
            wake = time.monotonic() + wait
            while time.monotonic() < wake:                  # replies are applied within a second, not at the next poll
                time.sleep(0.5)
                runner.apply_replies(recorder.now_ist())
    except KeyboardInterrupt:
        print("stopped by you")
    t = recorder.now_ist()
    if runner.session.runner is not None and runner.session.runner.pm.active() and t.time() < recorder.CLOSE:
        print("WARNING: a paper position is still open and is no longer being managed.")
    runner.finish(t)
    context.refresh_news(recorder.now_ist(), force=True)          # the closing headlines, kept for the next session
    save_history(day, a.journal_dir, out_dir, ctx)
    if server is not None:
        print("The dashboard stays up. Ctrl+C to quit.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


def replay_times(scenario, ctx, day):
    """Simulated clock for a replay: every recorded snapshot plus every five-minute slot, in order."""
    snaps = [c.snapshot_time for c in scenario.chains]
    first, last = min(snaps), max(snaps)
    times = set(snaps)
    times.update(pipeline.tick_times(ctx, day))
    # a partial recording stops one slot after its last snapshot instead of running on to the close
    return sorted(x for x in times if first <= x <= last + dt.timedelta(minutes=pipeline.TICK_MINUTES))


def run_replay(a):
    cfg = config_mod.load_config(a.config)
    ctx = pipeline.load_context(cfg, cfg.data_mode, a.profile)
    src = a.replay
    if os.path.isdir(src):
        day = dt.date.fromisoformat(os.path.basename(os.path.normpath(src)))
        scenario = scenario_from_recording(src, day, ctx)
    else:
        scenario = load_scenario_file(_scenario_path(src), ctx.specs, ctx.calendar, ctx.data_mode)
        day = scenario.day
    synthetic = scenario.data_label == "FIXTURE_SYNTHETIC"
    if synthetic != (cfg.data_mode == "fixture"):
        sys.exit("error: the data is labelled %s but the config data_mode is %r (use \"fixture\" for synthetic "
                 "fixtures and \"real_readonly\" for recorded real data)" % (scenario.data_label, cfg.data_mode))
    if not scenario.chains:
        sys.exit("error: %s holds no option-chain snapshots" % src)
    source = journal_mod.data_source_for_label(scenario.data_label)
    stamp = dt.datetime.now().strftime("%H%M%S")
    journal = journal_mod.Journal(os.path.join(a.journal_dir, "liveview_%s_%s.jsonl" % (scenario.name, stamp)),
                                  source, "liveview-%s-%s" % (scenario.name, stamp))
    advice_cfg = advice_config(a, ctx)
    runner = Runner(ctx, day, journal, "REPLAY", a.state_file, auto_entry=a.entry_mode == "auto", advice_cfg=advice_cfg)
    print(ENTRY_MODE_TEXT[a.entry_mode])
    print(books_text(cfg, advice_cfg))
    print("REPLAY of %s on a simulated clock (%s). Journal: %s" % (scenario.name, scenario.data_label, journal.path))
    server = start_dashboard(a.port, a.journal_dir, a.state_file) if a.dashboard else None
    times = replay_times(scenario, ctx, day)
    last = times[-1]
    try:
        for now in times:
            last = now
            if a.until and now.strftime("%H:%M") > a.until:
                break
            runner.step(now, scenario)
            wake = time.monotonic() + a.speed
            while time.monotonic() < wake:
                time.sleep(min(0.25, max(a.speed, 0.01)))
                runner.apply_replies(now)
        runner.finish(last)
    except KeyboardInterrupt:
        print("stopped by you")
    if server is not None:
        print("Replay finished. The dashboard stays up. Ctrl+C to quit.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


def build_parser():
    p = argparse.ArgumentParser(description="Live PAPER trading on read-only Upstox quotes, with a local dashboard. "
                                "Simulated fills only; nothing is ever sent to a broker.")
    p.add_argument("--config", default=DEFAULT_CONFIG, help="config JSON (live needs data_mode real_readonly)")
    p.add_argument("--advice-config", default=None, metavar="FILE|none",
                   help="your real limits, for the advice card (default my_advice_config.json when it exists)")
    p.add_argument("--profile", default="advisory", help="entry-rule profile in config/profiles/: advisory (default: bull "
                   "put spread, bear call spread, iron condor or no trade), adaptive (the same rules, also offering debit "
                   "spreads and the iron butterfly), intraday (one fixed setup: opening-range breakout entered on a retest), human (votes on trend, "
                   "looser), or default (the strict reference thresholds)")
    p.add_argument("--entry-mode", choices=("auto", "manual"), default="auto",
                   help="auto (default): paper entries and exits are automatic; manual: each entry waits for your yes")
    p.add_argument("--interval", type=int, default=DEFAULT_POLL_SECONDS, help="seconds between live polls (default %d, minimum %d)" % (
        DEFAULT_POLL_SECONDS,
                   LIVE_MIN_POLL_SECONDS))
    p.add_argument("--expiry", default="auto", help="auto, a keyword such as next_week, or YYYY-MM-DD")
    p.add_argument("--window", type=int, default=1000, help="keep strikes within this many points of spot")
    p.add_argument("--out-dir", default=None, help="recording folder (default data/recordings/<date>)")
    p.add_argument("--events-file", default=events_mod.DEFAULT_PATH,
                   help="scheduled events (see python -m tools.events); no new entry on a day not reviewed")
    p.add_argument("--journal-dir", default=JOURNAL_DIR)
    p.add_argument("--state-file", default=STATE_PATH)
    p.add_argument("--dashboard", action="store_true", help="also serve the read-only dashboard from this process")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    p.add_argument("--replay", default=None, metavar="FIXTURE_OR_RECORDING",
                   help="preview on a simulated clock: a fixture name, a scenario JSON, or data/recordings/<date>")
    p.add_argument("--speed", type=float, default=3.0, help="replay only: seconds per simulated step")
    p.add_argument("--until", default=None, metavar="HH:MM", help="replay only: stop at this simulated time")
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "answer":
        return cmd_answer(argv[1:])
    a = build_parser().parse_args(argv)
    try:
        return run_replay(a) if a.replay else run_live(a)
    except NiftyError as e:
        sys.exit("refused: %s" % e)


if __name__ == "__main__":
    sys.exit(main())
