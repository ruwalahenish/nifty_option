"""The dashboard panels for market overview, risk and past days, and the history and risk-calculator pages.

Rendering only: the figures come from the live state, the saved history and nifty_core.advisory.calculator. Everything
that reaches the page is escaped. PAPER analysis only. Not financial advice.
"""
import datetime
from decimal import Decimal

from nifty_core.history import outcome, report
from tools.ui_kit import _dec, _hhmmss, _money, _table, badge, esc, fold, kpi, page

NA = "<span class=mute>n/a</span>"


def _section(key, title, sub, inner):
    return ("<section id=%s><div class=sec-head><h2>%s</h2><span class=sub>%s</span></div>%s</section>" % (
        key, esc(title), sub, inner))


def _inr(value):
    d = _dec(value)
    return "-" if d is None else esc("{:,.2f}".format(d))


def _words(value):
    return "-" if value in (None, "") else esc(str(value).replace("_", " "))


# ---------------------------------------------------------------- 1 market overview
def overview_section(st):
    """NIFTY, its change, India VIX, session, GIFT NIFTY, previous close, the future's VWAP and the market's condition."""
    market, expected = st.get("market") or {}, st.get("expected_range") or {}
    previous, vix = expected.get("previous_day") or {}, expected.get("vix") or {}
    future, premarket = expected.get("future") or {}, st.get("premarket") or {}
    spot, close = _dec(market.get("spot")), _dec(previous.get("close"))
    change = NA
    if spot is not None and close:
        move = spot - close
        change = "<span class='%s'>%+.2f (%+.2f%%)</span>" % ("pos" if move > 0 else "neg" if move < 0 else "", move,
                                                               move / close * 100)
    gift, gift_note = NA, "pre-market indication"
    quote = premarket.get("gift_nifty") or {}
    last, before = _dec(quote.get("last")), _dec(quote.get("prev_close"))
    if last is not None and before:
        gift = "<span class=num>%+.2f%%</span>" % ((last / before - 1) * 100)
        gift_note = "at %s, collected %s" % (esc(quote.get("last")), _hhmmss(premarket.get("collected_at")))
    vwap = future.get("vwap")
    condition = str((st.get("advice") or {}).get("market") or "").split(";")[0]
    kind, _, detail = condition.partition(" (")
    level = (st.get("direction") or {}).get("level")
    tiles = [
        kpi("NIFTY", "<span class=num>%s</span>" % esc(market.get("spot") or "-"),
            "quote age %s s" % esc(market.get("data_age_seconds")) if market else "no quote yet"),
        kpi("Change today", change, "from previous close %s" % esc(previous.get("close") or "n/a")),
        kpi("India VIX", esc(vix.get("value")) if vix else NA, "as of %s" % _hhmmss(vix.get("as_of")) if vix else ""),
        kpi("Market", _words(st.get("market_session")), "session of %s" % esc(st.get("day"))),
        kpi("GIFT NIFTY", gift, gift_note),
        kpi("Future VWAP", esc(vwap) if vwap else NA,
            "future %s, %s it" % (esc(future.get("last")), "above" if future.get("above_vwap") else "at or below")
            if vwap else "the index itself has no volume"),
        kpi("Trend", _words(kind.split(",")[0].upper()),
            "%s direction reading: %s" % (esc(detail.partition("), ")[2].replace("_", " ")) + "." if "), " in detail else "",
                                          _words(level).lower()))]
    return _section("today", "Market today", "as of %s" % _hhmmss(st.get("updated_at")),
                    "<div class=tiles>%s</div>" % "".join(tiles))


# ---------------------------------------------------------------- 6 risk
def risk_section(st):
    """The configured limits, how much of them is used, and whether today's setup fits."""
    limits = st.get("real_limits")
    if not limits:
        return ""
    used = limits.get("day_loss_used_inr")
    rows = [["Risk per trade", "INR %s" % _inr(limits.get("risk_per_trade_inr")),
             "%s%% of INR %s" % (esc(limits.get("risk_per_trade_pct")), _inr(limits.get("account_capital_inr")))],
            ["Daily loss", "INR %s" % _inr(limits.get("max_daily_loss_inr")),
             "not known" if used is None else "INR %s used" % _inr(used)],
            ["Weekly loss", "INR %s" % _inr(limits.get("max_weekly_loss_inr")),
             "not known" if used is None else "INR %s used" % _inr(limits.get("week_loss_used_inr"))],
            ["Trades per day", esc(limits.get("max_trades_per_day")),
             "not known" if used is None else "%s made, %s lot(s) open" % (
                 esc(limits.get("trades_today")), esc(limits.get("open_lots")))],
            ["Lots at once", esc(limits.get("max_lots_allowed")), "ceiling"]]
    advice = st.get("advice") or {}
    trade, cheapest = advice.get("trade"), advice.get("cheapest_setup_risk_inr")
    if advice.get("status") == "TRADE" and trade:
        verdict = "The recommended trade can lose up to INR %s, against INR %s allowed per trade." % (
            _inr(trade.get("max_loss_net_inr")), _inr(limits.get("risk_per_trade_inr")))
    elif cheapest is not None and _dec(cheapest) > _dec(limits.get("risk_per_trade_inr")):
        verdict = "The cheapest setup seen at the last check would risk INR %s, above your INR %s per trade." % (
            _inr(cheapest), _inr(limits.get("risk_per_trade_inr")))
    else:
        verdict = "There is no trade to size right now."
    inner = ("<div class=card><p>%s</p>%s<p><a href='/risk'>Open the risk calculator</a></p><p class=fine>The use shown is "
             "the simulated advice book's, counted as if its trades were yours. The system does not know your account."
             "</p></div>" % (verdict, _table(["Limit", "Allowed", "Used or basis"], rows)))
    return _section("risk", "Risk", "your configured limits", inner)


# ---------------------------------------------------------------- 7 past days
def _range_text(reading):
    spot, base = _dec((reading or {}).get("spot")), _dec((reading or {}).get("base_points"))
    return "-" if spot is None or base is None else "%s to %s" % (esc(spot - base), esc(spot + base))


def _recommended(advice):
    first = (advice or {}).get("first_trade")
    if not first:
        return "No trade"
    return "%s<span class=sub>%s</span>" % (esc(first.get("strategy")), esc(", ".join(
        "%s %s %s at %s" % (l.get("action"), l.get("strike"), l.get("type"), l.get("limit_price"))
        for l in first.get("legs") or [])))


def _your_result(fills):
    if not fills:
        return "-"
    return "open" if fills.get("open_contracts") else _money(fills.get("net_pnl_inr"))


def _days_table(rows):
    body = []
    for r in rows:
        reading, actual = r.get("reading") or {}, r.get("actual") or {}
        judged = "incomplete" if not actual.get("complete") else "%s / %s" % (
            _words(r.get("direction_result")), _words(r.get("range_result")))
        body.append([esc(r.get("day")), _words(reading.get("level")), _range_text(reading),
                     "%s <span class=mute>%s</span>" % (esc(actual.get("close") or "-"), esc(actual.get("move_points") or "")),
                     judged, _recommended(r.get("advice")), _money((r.get("advice_book") or {}).get("net_pnl_inr")),
                     _your_result(r.get("your_fills"))])
    return _table(["Day", "Direction", "Expected range", "Close, move", "Direction / range", "Recommended",
                   "Advice book INR", "Your INR"], body, num=(6, 7))


def _totals_text(rows):
    t = outcome.totals(rows)
    return ("%d day(s) saved. Direction right on %d of %d judged; move within the expected range on %d of %d. A few days "
            "prove nothing." % (t["days"], t["direction_correct"], t["direction_judged"], t["within_base_range"],
                                t["range_judged"]))


def past_days_section(rows, shown=10):
    if rows is None:
        return ""
    if not rows:
        inner = "<div class='card flat'><span class=mute>No day has been saved yet. One is saved when the runner stops.</span></div>"
    else:
        inner = ("<div class=card><p>%s</p>%s<p><a href='/history'>Every day, with reasons and prices</a> &middot; "
                 "<a href='/report'>Weekly paper report</a></p></div>" % (
                     esc(_totals_text(rows)), _days_table(rows[::-1][:shown])))
    return _section("pastdays", "Past days", "what was said and what happened", inner)


def _day_card(r):
    reading, actual = r.get("reading") or {}, r.get("actual") or {}
    advice, first = r.get("advice") or {}, (r.get("advice") or {}).get("first_trade") or {}
    facts = [["Direction", "%s, confidence %s, at %s" % (_words(reading.get("level")), _words(reading.get("confidence")),
                                                          _hhmmss(reading.get("time"))) if reading else "-"],
             ["Expected range", _range_text(reading)],
             ["Actual movement", "open %s, high %s, low %s, close %s" % tuple(
                 esc(actual.get(k)) for k in ("open", "high", "low", "close")) if actual else "not recorded"],
             ["Prediction", "direction %s, range %s" % (_words(r.get("direction_result")), _words(r.get("range_result")))
              if actual.get("complete") else "not judged: the day's recording is incomplete"],
             ["Recommended", _recommended(advice)]]
    if first:
        facts.append(["Why", esc("; ".join(first.get("why") or []))])
        facts.append(["Maximum loss", "INR %s" % _inr(first.get("max_loss_inr"))])
    else:
        facts.append(["Why not", esc(", ".join("%s x%s" % kv for kv in (advice.get("no_trade_reasons") or {}).items())
                                     .replace("_", " ").lower()) or "no check was made"])
    for title, key in (("Advice book (simulated)", "advice_book"), ("Shadow book (simulated)", "paper_book")):
        book = r.get(key) or {}
        facts.append([title, "%d trade(s), net INR %s" % (len(book.get("trades") or []), _inr(book.get("net_pnl_inr")))])
    fills = r.get("your_fills") or {}
    facts.append(["Your execution prices", esc(", ".join("%s %s %s at %s" % (
        f.get("side"), f.get("quantity"), f.get("contract"), f.get("price")) for f in fills.get("fills") or []))
        or "none recorded"])
    if fills:
        facts.append(["Your result", "still open" if fills.get("open_contracts") else
                      "net INR %s after estimated costs" % _inr(fills.get("net_pnl_inr"))])
    return "<div class=card><h2>%s</h2>%s</div>" % (esc(r.get("day")), _table(["What", "Record"], facts))


def history_page(rows):
    body = "<p><a href='/live'>&larr; live page</a></p><h1>Past days</h1>"
    if not rows:
        return page("Past days", body + "<div class=card>No day has been saved yet.</div>")
    body += "<div class=card><p>%s</p>%s</div>" % (esc(_totals_text(rows)), _days_table(rows[::-1]))
    return page("Past days", body + "".join(_day_card(r) for r in rows[::-1]))


# ---------------------------------------------------------------- the weekly paper report
def _book_row(name, week, ever):
    def cell(t):
        return "%d trade(s), %d won, %d lost, net INR %s" % (t["trades"], t["won"], t["lost"], _inr(t["net_inr"]))
    return [esc(name), cell(week), cell(ever)]


def _signal_card(found):
    out = []
    for key, title in (("false", "False signals"), ("missed", "Missed opportunities"), ("avoided", "Losses avoided")):
        items = "".join("<li>%s</li>" % esc(t) for t in found[key]) or "<li class=mute>none</li>"
        out.append("<h3>%s (%d)</h3><ul>%s</ul>" % (title, len(found[key]), items))
    return ("<div class=card>%s<p class=fine>Only setups the paper shadow book actually traded can show up as missed or "
            "avoided. All results are simulated.</p></div>" % "".join(out))


def report_page(rows, day, absent):
    """The week of `day` beside everything so far."""
    first, last = report.week_of(day)
    week_rows = report.in_week(rows, day)
    week, ever = report.summary(week_rows), report.summary(rows)
    body = ("<p><a href='/live'>&larr; live page</a></p><h1>Paper report, week %s to %s</h1>"
            "<p><a href='/report?date=%s'>&larr; previous week</a> &middot; <a href='/report?date=%s'>next week &rarr;</a></p>"
            % (first, last, first - datetime.timedelta(days=7), first + datetime.timedelta(days=7)))
    body += "<div class=card><p><b>%s</b></p><p>Advice book, all days: %s</p></div>" % (
        esc(report.progress_text(ever["sessions"])), esc(ever["verdict"]))
    days = [[esc(r["day"]), esc(report.session_problem(r) or "counted"), _words(r.get("direction_result")),
             esc(report.range_text(r)), _money(r["advice_book"]["net_pnl_inr"]), _money(r["paper_book"]["net_pnl_inr"])]
            for r in week_rows]
    days += [[esc(d), "no record: the runner did not save this day", "-", "-", "-", "-"] for d in absent]
    body += "<div class=card>%s</div>" % (_table(
        ["Day", "Session", "Direction", "Range: predicted and actual", "Advice book INR", "Shadow book INR"],
        sorted(days), num=(4, 5)) if days else "<span class=mute>No day of this week has been saved.</span>")

    def share(s, key, of):
        return "%d of %d" % (s[key], s[of])
    facts = [["Days saved / counted", "%d / %d" % (week["days"], week["sessions"]),
              "%d / %d" % (ever["days"], ever["sessions"])],
             ["Direction right", share(week, "direction_correct", "direction_judged"),
              share(ever, "direction_correct", "direction_judged")],
             ["Move within the base range"] + ["%d of %d" % (
                 s["range_bands"]["WITHIN_CONSERVATIVE"] + s["range_bands"]["WITHIN_BASE"], s["range_judged"])
                 for s in (week, ever)],
             ["Days with a recommendation", str(week["days_with_a_recommendation"]),
              str(ever["days_with_a_recommendation"])],
             _book_row("Advice book (simulated)", week["advice_book"], ever["advice_book"]),
             _book_row("Shadow book (simulated)", week["paper_book"], ever["paper_book"])]
    body += "<div class=card>%s</div>" % _table(["What", "This week", "All days"], facts)
    return page("Paper report", body + _signal_card(week["signals"]))


# ---------------------------------------------------------------- 6 the calculator page
OWN_FIELDS = (("Put side (bull put)", "ps_strike", "Sell strike"), ("", "ps_price", "at price"),
              ("", "pb_strike", "Buy strike (lower)"), ("", "pb_price", "at price"),
              ("Call side (bear call)", "cs_strike", "Sell strike"), ("", "cs_price", "at price"),
              ("", "cb_strike", "Buy strike (higher)"), ("", "cb_price", "at price"))


def _input(name, label, values):
    return "<label>%s<input name=%s value='%s' inputmode=decimal maxlength=20 autocomplete=off></label>" % (
        esc(label), name, esc(values.get(name, "")))


def calculator_page(values, result, trade_text, notes, errors):
    """`values`: what is in the form; `result`: calculator.calculate or None; `trade_text`: which trade was priced."""
    own = "".join("<h3>%s</h3><div class=calc>%s</div>" % (esc(title), "".join(
        _input(name, label, values) for _, name, label in OWN_FIELDS[i:i + 4]))
        for i, title in ((0, "Put side (bull put)"), (4, "Call side (bear call)")))
    form = ("<form method=get action='/risk' class=card><div class=calc>%s%s%s</div>%s<button type=submit>Calculate</button>"
            "<p class=fine>Leave the spread fields empty to size the current recommendation. Fill one side for a spread, "
            "both for an iron condor.</p></form>" % (
                _input("capital", "Available capital, INR", values), _input("risk_pct", "Risk per trade, %", values),
                _input("lots", "Number of lots", values),
                fold("own", "Price your own spread", "<div class=calc>%s</div>%s" % (
                    _input("expiry", "Expiry, YYYY-MM-DD", values), own), open_=any(values.get(f[1]) for f in OWN_FIELDS))))
    body = "<p><a href='/live'>&larr; live page</a></p><h1>Risk calculator</h1>" + form
    body += "".join("<div class='alert warn'><span class=ic aria-hidden=true>!</span><div>%s</div></div>" % esc(t)
                    for t in errors + notes)
    if result is not None:
        body += _result(result, trade_text)
    body += ("<p class=fine>It computes only. It cannot change a limit, place an order or approve anything. Net figures "
             "include estimated brokerage, taxes and slippage.</p>")
    return page("Risk calculator", body)


def _result(r, trade_text):
    rows = [["Maximum risk you entered", "INR %s" % _inr(r["entered_budget_inr"])],
            ["Your configured per-trade limit", "INR %s" % _inr(r["system_limit_inr"])],
            ["Maximum permissible risk now", "<b>INR %s</b> <span class=mute>set by %s</span>" % (
                _inr(r["budget_inr"]), esc(r["limited_by"]))]]
    trade = r["trade"]
    out = ""
    if trade is not None:
        fits = not trade["exceeds"]
        out = "<div class=card><div class=hero-head>%s<span class=asof>%s</span></div>%s</div>" % (
            badge("WITHIN THE LIMITS" if fits else "EXCEEDS THE RISK BUDGET", "ok" if fits else "bad", big=True),
            esc(trade_text),
            "<p class=fine>Within the limits is not a recommendation.</p>" if fits else
            "<ul>%s</ul>" % "".join("<li>%s</li>" % esc(t) for t in trade["exceeds"]))
        rows += [["Maximum loss per lot", "INR %s" % _inr(trade["loss_per_lot_inr"])],
                 ["Permitted position size", "<b>%d lot(s)</b>" % trade["permitted_lots"]],
                 ["Maximum profit, %d lot(s) (%d units)" % (trade["lots"], trade["units"]),
                  "INR %s" % _inr(trade["max_profit_inr"])],
                 ["Maximum loss, %d lot(s)" % trade["lots"], "INR %s" % _inr(trade["max_loss_inr"])],
                 ["Transaction costs (entry and exit)", "INR %s" % _inr(trade["costs_inr"])],
                 ["Slippage allowance", "INR %s" % _inr(trade["slippage_inr"])],
                 ["Net credit and width", "%s points on a %s point width" % (
                     esc(trade["net_credit_points"]), esc(trade["width_points"]))]]
    elif r["no_new_trade"]:
        out = "<div class=card>%s<ul>%s</ul></div>" % (
            badge("NO NEW TRADE", "bad", big=True), "".join("<li>%s</li>" % esc(t) for t in r["no_new_trade"]))
    return out + "<div class=card>%s</div>" % _table(["Figure", "Value"], rows)
