"""Record the market context next to the option chain: NIFTY, India VIX, the near NIFTY future, GIFT NIFTY, global indices
and the recent daily candles. Read-only, one extra request per poll. PAPER trading only.

    <out_dir>/context.csv   a row each time an instrument's value or last-trade time changes
    <out_dir>/daily.csv     completed daily candles of NIFTY and India VIX before today (written once per run)
    <out_dir>/future_candles.csv   the future's completed 5-minute candles today, with volume (the index has none)

A failure here never stops the chain recording: it is kept in `problem` and shown to the operator. Nothing is filled in:
a value the service did not send stays empty. `poll` returns the future's exchange time, which the live runner uses to
prove the feed is current.
"""
import csv
import datetime as dt
import json
import os

from nifty_core import news as news_mod
from nifty_live import upstox_reader as ur

FUTURE = "nifty_future"
NEWS_FILE = "news.json"
NEWS_REFRESH_SECONDS = 600            # headlines change slowly: one request every ten minutes, not every poll
# headlines are fetched for the largest index constituents: the index itself has no news feed (it returns nothing)
NEWS_KEYS = ("NSE_EQ|INE002A01018", "NSE_EQ|INE040A01034", "NSE_EQ|INE090A01021", "NSE_EQ|INE009A01021",
             "NSE_EQ|INE467B01029", "NSE_EQ|INE397D01024", "NSE_EQ|INE154A01025", "NSE_EQ|INE018A01030",
             "NSE_EQ|INE062A01020")
KEYS = (("nifty", ur.NIFTY_KEY), ("india_vix", "NSE_INDEX|India VIX"), ("gift_nifty", "GLOBAL_INDEX|SGX NIFTY"),
        ("sp500", "GLOBAL_INDEX|^GSPC"), ("us_tech_100", "GLOBAL_INDEX|IXIX"), ("dow_jones", "GLOBAL_INDEX|^DJI"),
        ("nikkei_225", "GLOBAL_INDEX|^N225"), ("hang_seng", "GLOBAL_INDEX|^HSI"))
VALUE_FIELDS = ("last", "prev_close", "open", "high", "low", "average_price", "volume", "oi")
CONTEXT_COLUMNS = ("time", "name", "instrument_key") + VALUE_FIELDS + ("last_trade_time",)
DAILY_COLUMNS = ("name", "date", "open", "high", "low", "close")
DAILY_LOOKBACK_DAYS = 120                 # calendar days, about 80 sessions: the 14-day ATR has settled by then
DAILY_RETRY_SECONDS = 300
BAR_COLUMNS = ("start", "open", "high", "low", "close", "volume")


class ContextRecorder(object):
    def __init__(self, token, out_dir, today, transport=None, news_rules=None):
        self.token, self.out_dir, self.today, self.transport = token, out_dir, today, transport
        self.news_rules = news_rules        # None: headlines are not collected (the pre-market report does it itself)
        self.news = []                      # tagged headlines with the time each was first seen
        self._news_at, self._news_problem = None, None
        self.future_key, self.future_expiry = None, None
        self.exchange_time = None           # last trade time of the future, as last received
        self.latest = {}                    # name -> the newest quote dict
        self.received = {}                  # name -> when it was received (ISO text)
        self.daily = []                     # past NIFTY daily candles, as the scenario format wants them
        self.future_bars = []               # today's 5-minute candles of the future, same format
        self.premarket = None               # the day's pre-market snapshot (nifty_live.premarket), when there is one
        self._daily_tried = None
        self.problem = None
        self._daily_problem = None
        self._written = {}

    def start(self):
        """Find the near future and save the daily candles. Never raises for a data-service problem."""
        self._find_future()
        self._try_daily()
        self._load_news()

    def _load_news(self):
        """After a restart: the headlines already seen today keep their first-seen times."""
        if self.news_rules is None:
            return
        try:
            with open(os.path.join(self.out_dir, NEWS_FILE), "r", encoding="utf-8") as fh:
                self.news = list(news_mod.parse(json.load(fh)))
        except (OSError, ValueError):
            self.news = []

    def refresh_news(self, t, force=False):
        """Fetch the headlines (at most every NEWS_REFRESH_SECONDS unless `force`), tag and de-duplicate them, keep them."""
        if self.news_rules is None:
            return
        if not force and self._news_at is not None and (t - self._news_at).total_seconds() < NEWS_REFRESH_SECONDS:
            return
        self._news_at = t
        try:
            fetched = ur.get_news(self.token, NEWS_KEYS, self.transport)
        except ur.UpstoxReadError as e:
            self._news_problem = "news failed: %s" % e
            return
        self._news_problem = None
        self.news = news_mod.merge(self.news, fetched, t, self.news_rules)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            path = os.path.join(self.out_dir, NEWS_FILE)
            with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as fh:
                fh.write(news_mod.dumps(self.news) + "\n")
            os.replace(path + ".tmp", path)
        except OSError as e:
            self._news_problem = "news could not be saved: %s" % e

    def _try_daily(self):
        try:
            self._write_daily()
            self._daily_problem = None
        except ur.UpstoxReadError as e:
            self._daily_problem = "daily candles failed: %s" % e

    def _find_future(self):
        try:
            self.future_key, self.future_expiry = ur.find_nifty_future(self.token, self.today, self.transport)
        except ur.UpstoxReadError as e:
            self.problem = "the NIFTY future could not be found: %s" % e

    def _write_daily(self):
        first, last = self.today - dt.timedelta(days=DAILY_LOOKBACK_DAYS), self.today - dt.timedelta(days=1)
        rows = []
        for name, key in KEYS[:2]:
            rows += [(name,) + candle for candle in ur.get_daily_candles(self.token, first, last, key, self.transport)]
        self.daily = [dict(zip(DAILY_COLUMNS[1:], r[1:])) for r in rows if r[0] == "nifty"]
        os.makedirs(self.out_dir, exist_ok=True)
        with open(os.path.join(self.out_dir, "daily.csv"), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(DAILY_COLUMNS)
            w.writerows(rows)

    def poll(self, t):
        """Fetch one batch of quotes, append what changed, and return the future's exchange time (or None)."""
        if self.future_key is None:
            self._find_future()
        if not self.daily:                                  # failed at the start: try again, but not at every poll
            if self._daily_tried is None:
                self._daily_tried = t
            elif (t - self._daily_tried).total_seconds() >= DAILY_RETRY_SECONDS:
                self._daily_tried = t
                self._try_daily()
        self.refresh_news(t)
        names = dict((key, name) for name, key in KEYS)
        if self.future_key is not None:
            names[self.future_key] = FUTURE
        try:
            quotes = ur.get_quotes(self.token, list(names), self.transport)
        except ur.UpstoxReadError as e:
            self.problem = "market quotes failed: %s" % e
            return self.exchange_time                 # the old time ages, so the staleness rule catches a lasting failure
        changed = []
        for key, quote in quotes.items():
            name = names[key]
            self.latest[name] = quote
            self.received[name] = t.replace(microsecond=0).isoformat()
            when = quote["last_trade_time"]
            signature = (quote["last"], when)
            if self._written.get(name) == signature:
                continue
            self._written[name] = signature
            row = dict((f, quote[f]) for f in VALUE_FIELDS)
            row.update(time=t.replace(microsecond=0).isoformat(), name=name, instrument_key=key,
                       last_trade_time="" if when is None else when.replace(microsecond=0).isoformat())
            changed.append(row)
        if changed:
            self._append(changed)
        if FUTURE in self.latest:
            self.exchange_time = self.latest[FUTURE]["last_trade_time"]
        missing = sorted(set(names.values()) - set(names[k] for k in quotes))
        if self.future_key is not None:
            said = [("no quote for %s" % ", ".join(missing)) if missing else None, self._daily_problem, self._news_problem]
            self.problem = "; ".join(p for p in said if p) or None
        return self.exchange_time

    def write_future_bars(self, t):
        """Fetch the future's candles, keep the completed ones. A failure is reported in `problem` and nothing else."""
        if self.future_key is None:
            return
        try:
            candles = ur.get_candles(self.token, 5, self.future_key, self.transport)
        except ur.UpstoxReadError as e:
            self.problem = "future candles failed: %s" % e
            return
        done = [c for c in candles if c[0][:10] == self.today.isoformat()
                and dt.datetime.fromisoformat(c[0]) + dt.timedelta(minutes=5) <= t and all(c[1:5])]
        self.future_bars = [dict(zip(BAR_COLUMNS, c[:5]), volume=int(c[5]) if c[5] else None) for c in done]
        os.makedirs(self.out_dir, exist_ok=True)
        with open(os.path.join(self.out_dir, "future_candles.csv"), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(BAR_COLUMNS)
            w.writerows(done)

    def section(self):
        """What is known now, as the scenario's "context" section."""
        out = {"vix": [], "future": [], "daily": list(self.daily), "future_bars": list(self.future_bars)}
        if self.premarket is not None:
            out["premarket"] = self.premarket
        if self.news_rules is not None:
            out["news"] = list(self.news)
        for name, series in (("india_vix", "vix"), (FUTURE, "future")):
            quote = self.latest.get(name)
            if quote is None or not quote["last"]:
                continue
            when = quote["last_trade_time"]
            out[series].append({"time": self.received[name], "value": quote["last"],
                                "vwap": (quote["average_price"] or None) if series == "future" else None,
                                "prev_close": quote["prev_close"] or None,
                                "exchange_time": None if when is None else when.replace(microsecond=0).isoformat()})
        return out

    def _append(self, rows):
        os.makedirs(self.out_dir, exist_ok=True)
        path = os.path.join(self.out_dir, "context.csv")
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=CONTEXT_COLUMNS, lineterminator="\n")
            if new:
                w.writeheader()
            w.writerows(rows)
