"""The top of the Live page in plain words: what to do now, what the trade means, and what today's practice trades did.

It reads the same state as the rest of the page and shows only the advice card and the advice book. It computes no trading
logic. PAPER trading only. Not financial advice.
"""
import datetime
import json
import os
import re

from tools.ui_kit import _dec, _hhmmss, _table, esc, fold

STALE_AFTER_SECONDS = 120                # the runner writes every few seconds; older than this, it has stopped
SUGGESTION_OLD_AFTER_SECONDS = 600       # a check is made every 5 minutes; twice that means they have stopped
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
START_COMMAND = "python -m nifty_live.serve --config my_real_config.json"
CONTRACT = re.compile(r"^NIFTY\d{6}(\d+)(CE|PE)$")
MARKET_WORDS = {"STRONG_BULLISH": "going up strongly", "BULLISH": "going up", "NEUTRAL": "no clear direction",
                "BEARISH": "going down", "STRONG_BEARISH": "going down strongly"}
AGAINST = "The trade would go against the way the market is moving."
NO_DATA = "The market data is not good enough right now."
PLAIN_REASONS = {
    "ADVICE_BOOK_LIMIT": "Today's limit leaves no room for another trade.",
    "NEEDS_MORE_RISK": "The cheapest suitable trade could lose more than your limit.",
    "AGAINST_DIRECTION": AGAINST, "PRICE_AGAINST_SPREAD": AGAINST,
    "OPENING_RANGE_BROKEN": "The market has broken out of its morning range.",
    "DIRECTION_UNAVAILABLE": NO_DATA, "DATA_NOT_USABLE": NO_DATA,
    "NEWS_FLAG": "Important news just came out. Waiting for the market to settle."}
NO_SETUP = "The market does not suit a safe trade right now."
ENDINGS = {"STOP_LOSS": "loss limit reached", "PROFIT_TARGET": "profit target reached",
           "FORCED_FLAT_BY": "end-of-day closing time", "MANUAL_PAPER_EXIT": "closed by hand",
           "DATA_SAFETY": "price data was not reliable", "REGIME_INVALIDATION": "the market changed",
           "SETUP_INVALIDATED": "the reason for the trade was gone", "RUNNER_STOPPED": "the system was stopped"}
BOARD_FILE = "scoreboard.json"            # written by tools/scoreboard.py in trader/history/
NEEDS = {
    "trend": "NIFTY to show a clear direction",
    "momentum not against the trend": "the last few minutes to stop moving against the day's direction",
    "premium worth selling": "option prices high enough to be worth selling",
    "volatility not expanding": "the sudden jumps to calm down",
    "volatility low or normal": "the sudden jumps to calm down",
    "range-bound": "NIFTY to stay inside a narrow range",
    "no directional momentum": "NIFTY to stop pushing up or down",
    "price mid-range": "NIFTY to come back to the middle of today's range",
    "tradable structure": "option prices that pay enough for the risk, within your limit",
    "trading permitted now": "reliable market data",
    "option chain usable": "reliable market data"}
SHAPES = (("Bull Put", "a trade that gains if NIFTY stays above a level"),
          ("Bear Call", "a trade that gains if NIFTY stays below a level"),
          ("Iron Condor", "a trade that gains if NIFTY stays between two levels"),
          ("Credit Spread", "a trade on one side of the price"))
TONE_COLOURS = {"ok": "good", "warn": "warn", "bad": "bad", "mute": "mute"}
WORDS = (("Call", "An option that gains value when NIFTY goes up."),
         ("Put", "An option that gains value when NIFTY goes down."),
         ("Strike", "The NIFTY level written on the option, such as 26200."),
         ("Sell one, buy another", "You collect money for the one you sell. The one you buy limits how much you can lose."),
         ("Most you can lose", "The worst case for the whole trade, including charges."),
         ("Practice trade", "A trade with pretend money, to test the advice. No order is placed."))


def _rupees(value, signed=False):
    d = _dec(value)
    if d is None:
        return "-"
    sign = "−" if d < 0 else "+" if signed and d > 0 else ""
    return "%s₹%s" % (sign, "{:,.0f}".format(abs(d)))


def _when(text):
    try:
        return datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _option(contract):
    """NIFTY26122226200CE -> ("26200", "Call")."""
    m = CONTRACT.match(str(contract or ""))
    return (str(contract), "") if not m else (m.group(1), "Call" if m.group(2) == "CE" else "Put")


def in_simple_words(sold):
    """What a spread needs from NIFTY, from the options sold: [(strike, "Call" or "Put")]."""
    above = [strike for strike, kind in sold if kind == "Put"]
    below = [strike for strike, kind in sold if kind == "Call"]
    if above and below:
        return "This trade gains if NIFTY stays between %s and %s." % (above[0], below[0])
    if below:
        return "This trade gains if NIFTY stays below %s." % below[0]
    if above:
        return "This trade gains if NIFTY stays above %s." % above[0]
    return ""


def _lines(items, numbered=False):
    tag = "ol" if numbered else "ul"
    return "<%s style='text-align:left;margin:12px auto;max-width:460px;font-size:17px'>%s</%s>" % (
        tag, "".join("<li style='margin:6px 0'>%s</li>" % i for i in items), tag)


def _meaning(sentence):
    return "<p style='font-size:18px;margin:14px 0 0'><b>%s</b></p>" % esc(sentence) if sentence else ""


def _trade_steps(trade):
    """The suggested trade: what it means, the orders in order, and the money."""
    orders, sold = [], []
    for leg in trade.get("legs") or []:
        option = (leg.get("strike"), "Call" if leg.get("type") == "CE" else "Put")
        if leg.get("action") == "SELL":
            sold.append(option)
        orders.append("<b>%s %s %s</b> at ₹%s or %s (quantity %s)" % (
            esc(leg.get("action")), esc(option[0]), option[1], esc(leg.get("limit_price")),
            "less" if leg.get("action") == "BUY" else "more", esc(leg.get("quantity"))))
    stop, target = trade.get("stop") or {}, trade.get("target") or {}
    facts = ["Most you can lose: <b>%s</b>" % _rupees(trade.get("max_loss_net_inr")),
             "Most you can make: <b>%s</b>" % _rupees(trade.get("max_profit_net_inr")),
             "Get out early if the loss reaches about %s, or take the profit at about %s (both before charges)" % (
                 _rupees(stop.get("loss_inr")), _rupees(target.get("profit_inr"))),
             "Close it by %s in any case. Expiry date: %s" % (esc(trade.get("time_exit")), esc(trade.get("expiry")))]
    return (_meaning(in_simple_words(sold)) + "<p style='margin:12px 0 0'>Place the buy order first, then the sell:</p>"
            + _lines(orders, numbered=True) + _lines(facts))


def _open_trade(trade):
    legs, sold = [], []
    for leg in trade.get("legs") or []:
        strike, kind = _option(leg.get("contract"))
        if leg.get("side") == "SELL":
            sold.append((strike, kind))
        legs.append("%s <b>%s %s</b> at ₹%s" % ("Sold" if leg.get("side") == "SELL" else "Bought", esc(strike), kind,
                                                 esc(leg.get("entry"))))
    return (_meaning(in_simple_words(sold)) + _lines(legs)
            + "<p style='font-size:20px'>Result so far: <b>%s</b> (practice money)</p>"
            % _rupees(trade.get("net_pnl_inr"), signed=True))


def _trades(st):
    return (st.get("advice_book") or {}).get("trades") or []


def decide(st, now):
    """(word, tone, sentence, extra html): the one thing to show. The first matching line wins."""
    live = st.get("mode", "LIVE") == "LIVE"
    moment = now if live else (_when(st.get("updated_at")) or now)
    written = _when(st.get("written_at"))
    age = None if written is None else (now - written).total_seconds()
    session = st.get("market_session")
    open_trades = [t for t in _trades(st) if not t.get("closed")]
    advice = st.get("advice") or {}
    status = advice.get("status")

    if live and (st.get("status") == "FINISHED" or age is None or age > STALE_AFTER_SECONDS):
        if session == "CLOSED" and st.get("day") == moment.astimezone(IST).date().isoformat():
            return "MARKET CLOSED", "mute", "Nothing to do until the next trading day.", ""
        watched = " A practice trade is open and nothing is watching it." if open_trades else ""
        return ("NOT RUNNING", "bad", "Start the system in a terminal." + watched,
                "<p><code>%s</code></p>" % esc(START_COMMAND))
    if session == "CLOSED":
        return "MARKET CLOSED", "mute", "Nothing to do until the next trading day.", ""
    if session == "NOT OPEN YET":
        return "MARKET NOT OPEN", "mute", "The first check is made after the market opens.", ""

    until, decided = _when(advice.get("prices_valid_until")), _when(advice.get("decision_time"))
    old = decided is None or (moment - decided).total_seconds() > SUGGESTION_OLD_AFTER_SECONDS
    if status == "TRADE" and not old and until is not None and moment <= until and advice.get("trade"):
        return ("SUGGESTED TRADE", "ok", "These prices are good for %d more seconds." % (until - moment).total_seconds(),
                _trade_steps(advice["trade"]))
    if open_trades:
        return ("TRADE OPEN", "warn", "Do nothing. The system closes its practice trade by itself: at the loss limit, "
                "at the profit target, or at the end of the day.", "".join(_open_trade(t) for t in open_trades))
    if not advice:
        return "WAIT", "mute", "The first check is at %s." % _hhmmss((st.get("slots") or {}).get("first"))[:5], ""
    if old:
        return "DO NOTHING", "mute", "The last check is too old to use.", ""
    if status == "TRADE":
        return "DO NOTHING", "mute", "The last suggestion is out of date. Wait for the next check.", ""
    if status == "WAITING_CONFIRMATION":
        return "WAIT", "warn", "Something looks possible. The system wants one more check before suggesting it.", ""
    reasons = advice.get("reasons") or []
    return ("DO NOTHING", "mute", PLAIN_REASONS.get(reasons[0].get("code") if reasons else None, NO_SETUP), "")


def _market(st):
    """NIFTY, which way it is going, the next check, and how far it usually moves in a day."""
    out = []
    spot = _dec((st.get("market") or {}).get("spot"))
    if spot is not None:
        out.append("NIFTY <b>%s</b>" % "{:,.0f}".format(spot))
    level = (st.get("direction") or {}).get("level")
    out.append("Market today: <b>%s</b>" % MARKET_WORDS.get(level, "not known yet"))
    nxt = (st.get("slots") or {}).get("next")
    if nxt and st.get("market_session") == "OPEN" and st.get("status") != "FINISHED":
        out.append("Next check: <b>%s</b>" % _hhmmss(nxt)[:5])
    html = "<p style='font-size:17px;margin:14px 0 4px'>%s</p>" % " &nbsp;|&nbsp; ".join(out)
    usual = _dec((st.get("expected_range") or {}).get("base_points"))
    if spot is not None and usual is not None:
        html += "<p class=mute style='margin:0'>A normal day's move from here is about %s points: %s to %s.</p>" % (
            "{:,.0f}".format(usual), "{:,.0f}".format(spot - usual), "{:,.0f}".format(spot + usual))
    return html


def _today(st):
    """Every practice trade made from the advice today."""
    rows = []
    for t in _trades(st):
        options = [(leg.get("side"),) + _option(leg.get("contract")) for leg in t.get("legs") or []]
        rows.append([_hhmmss(t.get("entry_time"))[:5],
                     esc(", ".join("%s %s %s" % ("sold" if side == "SELL" else "bought", strike, kind)
                                   for side, strike, kind in options)),
                     esc(ENDINGS.get(t.get("exit_reason"), "closed") if t.get("closed") else "still open"),
                     esc(_rupees(t.get("net_pnl_inr"), signed=True))])
    if not rows:
        return "<h2 style='margin-top:22px'>Today's practice trades</h2><p class=mute>None yet.</p>"
    total = sum((_dec(t.get("net_pnl_inr")) or 0 for t in _trades(st)), 0)
    return ("<h2 style='margin-top:22px'>Today's practice trades</h2>"
            + _table(["Time", "Trade", "How it ended", "Result after charges"], rows, num=(3,))
            + "<p>Total today: <b>%s</b> (practice money)</p>" % esc(_rupees(total, signed=True)))


def _closest(advice):
    """From the last check: the trade with the fewest conditions still missing, and what those are."""
    options = []
    for card in advice.get("scorecard") or []:
        names = [str(text).split(":", 1)[0] for text in card.get("decision_reasons") or []]
        shape = next((words for key, words in SHAPES if key in str(card.get("strategy"))), None)
        needs = list(dict.fromkeys(NEEDS[n] for n in names if n in NEEDS))
        if shape and needs and all(n in NEEDS for n in names):
            options.append((len(needs), shape, needs))
    if not options:
        return ""
    _, shape, needs = min(options, key=lambda o: o[0])
    return "%s. Still needed: %s." % (shape, "; and ".join(needs))


def waiting_for(st):
    """What would have to change before a trade is suggested, from the rule that stopped the last check. Or ""."""
    advice = st.get("advice") or {}
    reasons = advice.get("reasons") or []
    if not reasons or advice.get("status") == "TRADE":
        return ""
    code = reasons[0].get("code")
    if any(str(text).startswith("time window:") for card in advice.get("scorecard") or []
           for text in card.get("decision_reasons") or []):
        return "the next trading day: no new trade is started this late."
    limits = st.get("real_limits") or {}
    if code == "ADVICE_BOOK_LIMIT":
        if limits.get("open_lots"):
            return "the open practice trade to close."
        made, most = limits.get("trades_today"), limits.get("max_trades_per_day")
        if made is not None and most is not None and made >= most:
            return "the next trading day: all %s trades allowed today are used." % most
        left = [_dec(limits.get(cap)) - _dec(limits.get(used)) for cap, used in (
            ("max_daily_loss_inr", "day_loss_used_inr"), ("max_weekly_loss_inr", "week_loss_used_inr"))
            if _dec(limits.get(cap)) is not None and _dec(limits.get(used)) is not None]
        if left:
            return "a trade that risks %s or less (what is left of your limit), or else the next trading day." % _rupees(
                max(min(left), 0))
        return "the next trading day."
    if code == "AWAITING_CONFIRMATION":
        nxt = (st.get("slots") or {}).get("next")
        return "the %s check to choose the same trade again." % (_hhmmss(nxt)[:5] if nxt else "next")
    if code == "NEEDS_MORE_RISK":
        return "a cheaper trade: the cheapest one now risks %s and your limit is %s." % (
            _rupees(advice.get("cheapest_setup_risk_inr")), _rupees(limits.get("risk_per_trade_inr")))
    if code in ("AGAINST_DIRECTION", "PRICE_AGAINST_SPREAD"):
        return "the market's direction to agree with the trade."
    if code == "OPENING_RANGE_BROKEN":
        return "NIFTY to stop breaking out of its morning range."
    if code == "NEWS_FLAG":
        return "half an hour to pass after the news."
    if code in ("DIRECTION_UNAVAILABLE", "DATA_NOT_USABLE"):
        return "reliable market data."
    return _closest(advice)


def load_board(history_dir):
    """{"days": {date: rows}} of skipped trades; empty when there is no readable file."""
    try:
        with open(os.path.join(history_dir, BOARD_FILE), "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {"days": {}}
    return doc if isinstance(doc, dict) and isinstance(doc.get("days"), dict) else {"days": {}}


def _skipped(board):
    """The scoreboard: trades the system refused, grouped by the rule that refused them."""
    head = "<h2 style='margin-top:22px'>Skipped trades: what would have happened?</h2>"
    groups = {}
    for rows in board["days"].values():
        for row in rows:
            g = groups.setdefault(row.get("why"), [0, 0, 0, 0])          # trades, won, lost, total net
            g[0] += 1
            net = _dec(row.get("net_inr"))
            if net is not None:
                g[1 if net > 0 else 2] += 1
                g[3] += net
    if not groups:
        return head + "<p class=mute>No results yet. They are worked out after the market closes.</p>"
    table = _table(["Why it was skipped", "Trades", "Would have won", "Would have lost", "Total after charges"],
                   [[esc(why), str(g[0]), str(g[1]), str(g[2]), esc(_rupees(g[3], signed=True)) if g[1] + g[2] else "&ndash;"]
                    for why, g in sorted(groups.items(), key=lambda item: -item[1][0])], num=(1, 2, 3, 4))
    return (head + table + "<p class=fine>From %d day(s), pretend money, simple test. A plus total means that rule cost "
            "you money; a minus total means it saved you money. A trade that has not finished has no result yet. Do not change "
            "any rule before about 30 days.</p>"
            % len(board["days"]))


def _practice_note(st):
    """A warning when the daily loss limit is as big as the whole account, which means it is switched off."""
    limits = st.get("real_limits") or {}
    daily, capital = _dec(limits.get("max_daily_loss_inr")), _dec(limits.get("account_capital_inr"))
    if daily is None or capital is None or daily < capital:
        return ""
    return ("<p class=warn style='text-align:center'><b>Practice mode: there is no daily loss limit. Do not copy these "
            "trades with real money.</b></p>")


def summary(st, now, journal_dir=None):
    word, tone, sentence, extra = decide(st, now)
    waiting = waiting_for(st) if word in ("DO NOTHING", "WAIT") else ""
    if waiting:
        extra += "<p style='font-size:16px;margin:12px 0 0'><b>Waiting for:</b> %s</p>" % esc(waiting)
    board = None if not journal_dir else load_board(os.path.join(os.path.dirname(os.path.abspath(journal_dir)), "history"))
    colour = TONE_COLOURS[tone]
    return ("<section id=now style='max-width:720px;margin:18px auto'>"
            "<div class=card style='text-align:center;padding:24px 18px;border:3px solid var(--%s)'>"
            "<div class=fine style='text-transform:uppercase;letter-spacing:.08em'>What to do now</div>"
            "<div style='font-size:38px;font-weight:800;line-height:1.2;color:var(--%s)'>%s</div>"
            "<p style='font-size:18px;margin:8px 0 0'>%s</p>%s</div>"
            "%s<div style='text-align:center'>%s</div>%s%s%s"
            "<p class=fine>Practice only: no order is ever placed, and these rules have not been proven to make money.</p>"
            "</section>") % (
                colour, colour, esc(word), esc(sentence), extra, _practice_note(st), _market(st), _today(st),
                _skipped(board) if board is not None else "",
                fold("words", "What do these words mean?", "<ul>%s</ul>" % "".join(
                    "<li><b>%s:</b> %s</li>" % (esc(term), esc(meaning)) for term, meaning in WORDS)))
