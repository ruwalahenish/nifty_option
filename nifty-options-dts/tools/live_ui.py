"""The Live page of the paper-trading dashboard: what the system is doing, why, and what it is waiting for.

Layout, top to bottom
    top bar      sticky: mode, data freshness, the readiness status (always visible) and in-page navigation
    overview     the readiness status, the next action in one sentence, a progress stepper, key facts and the day's numbers
    position     an open paper position with its unrealised P&L, or the ticket waiting for a human yes
    readiness    the checklist (market conditions, execution steps, optional confirmations) beside the expected entry
    strategies   the strategies the profile offers, side by side
    history      every decision of the day
    market       the price chart, the option chain, closed trades and events (the last three fold away)

This module only RENDERS what the backend decided (nifty_core.selector.readiness and the live session). It computes no trading
logic. The page is swapped in place every second by a small script that keeps collapsible sections as the reader left them.
PAPER trading only. Not financial advice.
"""
import datetime
import json
import os
import re

from tools import charts, panels_ui, plain_ui
from tools.plain_ui import STALE_AFTER_SECONDS, SUGGESTION_OLD_AFTER_SECONDS
from tools.ui_kit import (_dec, _hhmmss, _money, _table, badge, bar, esc, fold, kpi, money, page, pill, segbar, stepper)

MAX_STATE_BYTES = 8 * 1024 * 1024
HEX16 = re.compile(r"^[0-9a-f]{16}$")

STATUS_TONE = {"TRADE EXECUTED": "ok", "READY TO EXECUTE": "ok", "READY FOR RISK VALIDATION": "info",
               "WAITING FOR CONFIRMATION": "warn", "WAITING FOR SIGNAL": "info", "NO VALID STRATEGY": "mute",
               "EXECUTION BLOCKED": "bad"}
STATE_TONE = {"SELECTED": "ok", "QUALIFIES": "info", "BLOCKED": "warn", "NOT YET": "mute"}
DIRECTION = {"BULLISH": ("▲", "pos"), "BEARISH": ("▼", "neg"), "NEUTRAL": ("◆", "")}

LIVE_SCRIPT = """<script>
(function () {
  var box = document.getElementById('live'), conn = document.getElementById('conn'), bad = 0, last = box.innerHTML;
  // The page is replaced every second. Keep each collapsible section as the reader left it, and do not touch the page when
  // nothing changed, so text selection and scrolling are never disturbed.
  function opened() { var o = {}; box.querySelectorAll('details[data-k]').forEach(function (d) { o[d.getAttribute('data-k')] = d.open; }); return o; }
  function tick() {
    if (document.hidden) { return; }
    fetch('/live?fragment=1', {cache: 'no-store'})
      .then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.text(); })
      .then(function (t) {
        bad = 0; conn.hidden = true;
        if (t === last) { return; }
        var keep = opened(), y = window.scrollY;
        box.innerHTML = t; last = t;
        box.querySelectorAll('details[data-k]').forEach(function (d) { var k = d.getAttribute('data-k'); if (k in keep) { d.open = keep[k]; } });
        window.scrollTo(0, y);
      })
      .catch(function () { bad += 1; if (bad >= 3) { conn.hidden = false; } });
  }
  setInterval(tick, 1000);
})();
</script>"""


def load_live_state(path):
    """The live runner's state file as a dict, or None when it is missing, too large or not valid JSON."""
    try:
        if os.path.getsize(path) > MAX_STATE_BYTES:
            return None
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("kind") == "LIVE_PAPER_STATE" else None


def _cap(text):
    text = str(text or "")
    return text[:1].upper() + text[1:]


def _status_badge(status, big=False):
    return badge(status or "-", STATUS_TONE.get(status, "mute"), big=big)


def _direction(text):
    word = str(text or "")
    for key, (icon, cls) in DIRECTION.items():
        if word.startswith(key):
            return "<span class='%s'>%s %s</span>" % (cls, icon, esc(word))
    return "<span class=mute>%s</span>" % esc(word or "-")


# ---------------------------------------------------------------- checklist, entry, strategies
def _rows(rows):
    if not rows:
        return "<p class=mute>none</p>"
    return "<ul class=cl>%s</ul>" % "".join(
        "<li>%s<div><b>%s</b><span class=detail>%s</span></div></li>" % (pill(r.get("status")), esc(_cap(r.get("name"))), esc(r.get("detail")))
        for r in rows)


def _checklist(ready):
    rows = ready.get("checklist") or []

    def group(r):
        return r.get("group") or ("market" if r.get("required") else "extra")
    top = [r for r in rows if group(r) in ("gate", "market")]
    steps = [r for r in rows if group(r) == "execution"]
    extras = [r for r in rows if group(r) == "extra"]
    countable = [r for r in extras if r.get("status") != "N/A"]
    met = sum(1 for r in countable if r.get("status") == "PASSED")
    out = "<h3>Market and data conditions</h3>" + _rows(top)
    out += "<h3>Execution steps</h3>" + _rows(steps)
    if extras:
        out += fold("extras", "Optional confirmations", _rows(extras), meta="%d of %d met" % (met, len(countable)))
    return out


def _entry_card(ready):
    entry = ready.get("entry")
    if not entry:
        return ""
    reg = ready.get("regime") or {}
    out = "<h2>Expected entry</h2>"
    if not entry.get("available"):
        out += ("<div class=empty><span class=ic aria-hidden=true>⊘</span><div><b>%s</b><span class=mute>%s</span></div></div>" % (
            esc(entry.get("label")), esc(entry.get("reason"))))
        zones = entry.get("watch") or []
        if zones:
            out += "<h3>Where price has to be</h3>" + charts.band_svg(zones, reg.get("spot"), reg.get("day_low"), reg.get("day_high"))
            out += "<ul class=cl>%s</ul>" % "".join(
                "<li class=plain><div><b>%s</b><span class=detail>%s</span></div></li>" % (esc(z.get("label")), esc(z.get("rule")))
                for z in zones)
        for key in ("note", "timeframe"):
            if entry.get(key):
                out += "<p class=fine>%s</p>" % esc(entry[key])
        return out
    net = entry.get("net") or {}
    worst, limit = _dec(entry.get("worst_case_inr")), _dec(entry.get("risk_limit_inr"))
    out += "<p class=mute>%s &middot; priced at %s &middot; expiry %s</p>" % (esc(entry.get("label")), _hhmmss(entry.get("priced_at")), esc(entry.get("expiry")))
    legs = "".join(
        "<tr><td><span class='side %s'>%s</span></td><td>%s</td><td class=r>%s %s</td><td class=r>%s</td><td class=r>%s</td><td class=r>%s</td></tr>" % (
            esc(l.get("action")), esc(l.get("action")), esc(l.get("contract")), esc(l.get("strike")), esc(l.get("type")),
            esc(l.get("price")), esc(l.get("bid")), esc(l.get("ask"))) for l in entry.get("legs", []))
    out += ("<div class=tbl><table class=legs><tr><th>Action</th><th>Contract</th><th class=r>Strike</th><th class=r>Premium</th>"
            "<th class=r>Bid</th><th class=r>Ask</th></tr>%s</table></div>" % legs)
    out += ("<div class=tiles>"
            "<div class=tile><span>NIFTY at the decision</span><b>%s</b></div>"
            "<div class=tile><span>Net %s</span><b>%s pts</b><small class=mute>INR %s</small></div>"
            "<div class=tile><span>Reward-to-risk</span><b>%s</b></div>"
            "<div class=tile><span>Worst case / limit</span><b>%s</b><small class=mute>of INR %s</small>%s</div></div>" % (
                esc(entry.get("underlying")), esc(net.get("kind")), esc(net.get("points")), esc(net.get("inr")),
                esc(entry.get("reward_to_risk")), esc(entry.get("worst_case_inr")), esc(entry.get("risk_limit_inr")),
                bar(int(worst), int(limit), "ok" if worst <= limit * 7 // 10 else "warn") if worst is not None and limit else ""))
    out += ("<div class=tiles><div class='tile bad'><span>Stop-loss</span><small>%s</small></div>"
            "<div class='tile good'><span>Target</span><small>%s</small></div></div>" % (esc(entry.get("stop_loss")), esc(entry.get("target"))))
    out += "<p class=fine><b>Time exit:</b> %s</p>" % esc(entry.get("time_exit"))
    if entry.get("trigger"):
        out += fold("trigger", "Entry trigger: what must hold", "<ol>%s</ol>" % "".join("<li>%s</li>" % esc(t) for t in entry["trigger"]),
                    meta="%d conditions" % len(entry["trigger"]))
    for key in ("timeframe", "note"):
        if entry.get(key):
            out += "<p class=fine>%s</p>" % esc(entry[key])
    return out


def _strategies_section(ready):
    rows = ready.get("strategies") or []
    if not rows:
        return ""
    cards = []
    for s in rows:
        state = s.get("state") or ""
        key = next((k for k in STATE_TONE if state.startswith(k)), "NOT YET")
        tone = STATE_TONE[key]
        cls = " sel" if key == "SELECTED" else " blk" if key == "BLOCKED" else ""
        total, done = s.get("required_total") or 0, s.get("required_passed") or 0
        first = s.get("first_failed")
        label, _, rest = state.partition(" (")                     # "QUALIFIES (below the minimum confidence)": badge + small print
        cards.append(
            "<div class='card strat%s'><h3>%s</h3>%s%s%s<p class=fine>%s of %s required conditions met%s</p><p>%s</p></div>" % (
                cls, esc(s.get("strategy")), badge(label, tone), ("<span class=fine> %s</span>" % esc(rest.rstrip(")"))) if rest else "",
                bar(done, total, "ok" if total and done == total else ""),
                esc(done), esc(total), (" &middot; confidence %s" % esc(s.get("confidence"))) if s.get("confidence") is not None else "",
                esc("%s: %s" % (_cap(first["name"]), first["detail"])) if first else "Every required condition holds."))
    heading = {2: "Both strategies", 4: "All four strategies"}.get(len(rows), "Strategies")
    return ("<section id=strategies><div class=sec-head><h2>%s</h2><span class=sub>how close each one is to qualifying</span></div>"
            "<div class=strats>%s</div></section>" % (heading, "".join(cards)))


def _legend(legend):
    if not legend:
        return ""
    items = "".join("<span>%s%s</span>" % (pill(k), esc(v)) for k, v in legend.items())
    return fold("legend", "What the statuses mean", "<div class=legend>%s</div>" % items)


def _hero_card(ready, next_check):
    reg = ready.get("regime") or {}
    counts = ready.get("counts") or {}
    status = ready.get("status")
    asof = "as of %s" % _hhmmss(reg.get("as_of")) + (" &middot; next check %s" % _hhmmss(next_check) if next_check else "")
    p, f, w = counts.get("PASSED", 0), counts.get("FAILED", 0) + counts.get("ERROR", 0), counts.get("PENDING", 0)
    main = ready.get("next_action_main") or ready.get("next_action")
    fine = ready.get("disclaimer") or ""
    out = "<div class='card%s'>" % (" accent" if status in ("READY TO EXECUTE", "TRADE EXECUTED") else "")
    out += "<div class=hero-head><span class=fine style='text-transform:uppercase;letter-spacing:.06em'>Trade Readiness</span>%s<span class=asof>%s</span></div>" % (
        _status_badge(status, big=True), asof)
    out += "<p class=lead><span class=mute style='font-weight:600'>Next:</span> %s</p>" % esc(main)
    out += stepper(ready.get("progress"))
    out += ("<div class=facts>"
            "<div class=fact><span>Market regime</span><b>%s</b></div>"
            "<div class=fact><span>%s</span><b>%s</b></div>"
            "<div class=fact><span>Direction</span><b>%s</b></div>"
            "<div class=fact><span>Conditions</span><b>%d passed &middot; %d failed &middot; %d pending</b>%s</div></div>" % (
                esc(_cap((reg.get("structure") or "-").replace("_", " ").lower())),
                "Selected strategy" if ready.get("evaluated_selected") else "Closest to qualifying",
                esc(ready.get("evaluated_strategy") or "-"), _direction(ready.get("direction")), p, f, w, segbar(p, f, w)))
    if reg.get("summary"):
        out += "<p class='fine' style='margin-top:12px'>%s</p>" % esc(reg["summary"])
    if fine:
        out += "<p class=fine>%s</p>" % esc(fine)
    return out + "</div>"


def _readiness_section(ready, legend):
    return ("<section id=readiness><div class=sec-head><h2>What the system is waiting for</h2><span class=sub>Checklist: %s &middot; %s</span></div>"
            "<div class=two><div class=card><h2>Checklist: %s</h2>%s</div><div class=card>%s</div></div>%s</section>" % (
                esc(ready.get("evaluated_strategy") or "-"),
                "selected" if ready.get("evaluated_selected") else "closest to qualifying",
                esc(ready.get("evaluated_strategy") or "-"), _checklist(ready), _entry_card(ready), _legend(legend)))


def _readiness_card(ready, legend=None, next_check=None):
    """Hero, checklist, expected entry and the four strategies as one block (the live page lays them out separately)."""
    if not ready:
        return ""
    return _hero_card(ready, next_check) + _readiness_section(ready, legend) + _strategies_section(ready)


def _technical_alerts(ready):
    out = ""
    for issue in (ready or {}).get("technical") or []:
        tone = "" if issue.get("kind") in ("DATA", "EXPIRY", "SAFETY") else " warn"
        out += "<div class='alert%s'><span class=ic aria-hidden=true>!</span><div><b>%s</b> &mdash; %s</div></div>" % (
            tone, esc(issue.get("kind")), esc(issue.get("text")))
    return out


# ---------------------------------------------------------------- history
def _history_card(history):
    """Every decision of the day: what was evaluated, the price, what held, why not, whether it later became valid, whether it traded."""
    if not history:
        return ""

    def row(h):
        later = ("yes, at %s" % _hhmmss(h["later_valid_at"])) if h.get("later_valid_at") else "-"
        expected = ", ".join(x for x in (h.get("expected") or []) if x)
        failed = ("not met: " + ", ".join(h["failed_names"])) if h.get("failed_names") else ""
        return ("<tr><td class=num>%s</td><td><b>%s</b><span class=sub>%s%s</span></td><td>%s</td><td class='n'>%s</td>"
                "<td>%s passed<span class=sub>%s</span></td><td class=why>%s</td><td>%s</td><td>%s</td></tr>" % (
                    _hhmmss(h.get("at")), esc(h.get("strategy") or "-"), esc(_cap((h.get("regime") or "-").replace("_", " ").lower())),
                    (" &middot; " + esc(expected)) if expected else "", _status_badge(h.get("status")), esc(h.get("price") or "-"),
                    esc(h.get("passed")), esc(failed), esc(h.get("reason")), esc(later),
                    "<b class=pos>yes</b>" if h.get("traded") else "no"))
    head = ("<tr><th>Time</th><th>Strategy evaluated</th><th>Readiness</th><th class=n>NIFTY</th><th>Conditions</th><th>Why</th>"
            "<th>Later valid?</th><th>Traded</th></tr>")
    ordered = list(history)[::-1]
    recent, older = ordered[:8], ordered[8:30]
    table = "<div class=tbl><table class=hist>%s%s</table></div>" % (head, "".join(row(h) for h in recent))
    if older:
        table += fold("history-more", "Earlier decisions", "<div class=tbl><table class=hist>%s%s</table></div>" % (
            head, "".join(row(h) for h in older)), meta="%d more" % len(older))
    return ("<section id=history><div class=sec-head><h2>Decision history</h2><span class=sub>%d decision%s today &middot; newest first</span></div>"
            "<div class=card>%s</div></section>" % (len(history), "" if len(history) == 1 else "s", table))


# ---------------------------------------------------------------- older cards (profiles without readiness)
def _setup_rules_card(setup):
    """The opening-range rules behind the latest decision, one row per rule with its value, its limit and whether it
    passed, so a breakout the system did not trade can be explained at a glance. Empty when there is nothing to show."""
    checks = (setup or {}).get("checks") or []
    if not checks:
        return ""
    rows = "".join("<li>%s<div><b>%s</b><span class=detail>value %s &middot; needs %s</span></div></li>" % (
        pill("PASSED" if c.get("ok") else "FAILED"), esc(_cap(str(c.get("rule") or "").replace("_", " "))), esc(c.get("value")),
        esc(c.get("limit"))) for c in checks)
    side = "long (up-breakout)" if (setup or {}).get("side") == "BULL" else "short (down-breakout)"
    return "<section><div class=sec-head><h2>Setup rules (%s)</h2></div><div class=card><ul class=cl>%s</ul></div></section>" % (esc(side), rows)


def _selector_card(sel):
    """How the adaptive selector judged each of the four strategies (used when a decision carries no readiness block)."""
    if not sel or not sel.get("evaluations"):
        return ""
    rows = []
    for ev in sel["evaluations"]:
        chosen = ev.get("strategy") == sel.get("selected_title")
        failed = next((c for c in ev.get("conditions", []) if c.get("required") and not c.get("passed")), None)
        status = ("<b>SELECTED</b>, confidence %s" % esc(ev.get("confidence"))) if chosen else (
            "eligible, confidence %s" % esc(ev.get("confidence")) if ev.get("eligible") else "not eligible")
        rows.append([esc(ev.get("strategy")), status, "" if failed is None else "%s: %s" % (esc(failed.get("name")), esc(failed.get("detail")))])
    head = "<p>%s</p>" % esc(sel.get("market")) if sel.get("market") else ""
    wait = sel.get("awaiting_confirmation")
    if wait:
        head += "<p class=mute>Pick %s of %s consecutive slots needed before entry.</p>" % (esc(wait.get("have")), esc(wait.get("need")))
    return ("<section><div class=sec-head><h2>Strategy selector</h2></div><div class=card>%s%s</div></section>" % (
        head, _table(["strategy", "status", "first thing that failed"], rows)))


# ---------------------------------------------------------------- position, ticket, market
def _legs_table(legs):
    rows = [[esc(leg.get("contract")), "<span class='side %s'>%s</span>" % (esc(leg.get("side")), esc(leg.get("side"))), esc(leg.get("units")),
             esc(leg.get("entry")), esc(leg.get("bid") or "-"), esc(leg.get("ask") or "-"), esc(leg.get("mark") or "-"),
             _money(leg.get("leg_gross_inr"))] for leg in legs]
    return _table(["contract", "side", "units", "paper entry", "bid", "ask", "exit mark", "leg P&L INR"], rows, (2, 3, 4, 5, 6, 7))


def _open_position_card(pos):
    u = pos.get("unrealized")
    body = "<div class=hero-head><b style='font-size:16px'>%s</b>%s<span class=asof>%s lot(s) &middot; entered %s &middot; defined risk INR %s</span></div>" % (
        esc(pos.get("strategy")), badge(pos.get("state"), "info"), esc(pos.get("lots")), _hhmmss(pos.get("entry_time")), esc(pos.get("defined_risk_inr")))
    body += _legs_table(pos.get("legs", []))
    if u:
        body += ("<div class=tiles>"
                 "<div class=tile><span>Unrealised gross</span><b>%s</b></div>"
                 "<div class=tile><span>Entry costs paid</span><b>%s</b></div>"
                 "<div class=tile><span>Exit costs (estimate)</span><b>%s</b></div>"
                 "<div class=tile><span>UNREALISED net P&amp;L (simulated)</span><b>%s</b></div></div>" % (
                     _money(u.get("gross_pnl_inr")), esc(u.get("actual_entry_costs_inr")), esc(u.get("estimated_exit_costs_inr")),
                     _money(u.get("net_pnl_inr"))))
        body += charts.gauge_svg(u.get("net_pnl_inr"), pos.get("stop_at_net_inr"), pos.get("target_at_net_inr"))
    else:
        body += "<div class='alert warn'><span class=ic aria-hidden=true>!</span><div>Mark unavailable right now: %s</div></div>" % esc(
            "; ".join(pos.get("mark_problems") or ["no quote"]))
    if pos.get("exit_reason"):
        waiting = " &mdash; waiting: " + esc(", ".join(pos["pending_reasons"])) if pos.get("pending_reasons") else ""
        body += "<p class=fine>Exit decided: %s (attempt %s)%s</p>" % (esc(pos.get("exit_reason")), esc(pos.get("exit_attempts")), waiting)
    return "<div class=card>%s</div>" % body


def _ticket_cards(st):
    out = ""
    for t in st.get("pending_tickets") or []:
        fp = str(t.get("fingerprint", ""))
        cmd = ("python -m nifty_live.live_run answer %s yes" % fp) if HEX16.match(fp) else "(fingerprint missing)"
        out += ("<div class='card accent'><h2>Ticket waiting for your reply</h2><pre>%s</pre>"
                "<p>Valid until <b>%s</b> (%s s after it was made); after that it is released and nothing is entered. "
                "To approve exactly this paper order, run in a terminal:</p><pre>%s</pre>"
                "<p class=fine>This page cannot approve anything.</p></div>" % (
                    esc(t.get("text")), _hhmmss(t.get("expires_at")), esc(st.get("approval_window_seconds")), esc(cmd)))
    return out


def _chart_card(st):
    price = charts.spot_svg(st.get("spot_series"), st.get("candle_closes"), st.get("levels"))
    if not price:
        return ""
    return "<div class=card><h2>NIFTY today%s</h2>%s</div>" % (
        ", with the opening range and breakout triggers" if st.get("levels") else "", price)


def _market_section(st):
    out = _chart_card(st)
    if st.get("chain_view"):
        out += fold("chain", "Option chain around the money (live quotes)", charts._chain_table(st["chain_view"]),
                    meta="expiry %s" % esc((st["chain_view"] or {}).get("expiry")))
    pts = []
    for row in st.get("curve") or []:
        v = _dec(row[1]) if isinstance(row, list) and len(row) == 2 else None
        if v is not None:
            pts.append((row[0], v))
    if len(pts) >= 2 and any(v != 0 for _, v in pts):
        pts = pts[::max(1, len(pts) // 600)]
        out += "<div class=card><h2>Today's P&amp;L (realised + unrealised)</h2>%s</div>" % charts.equity_svg(pts)
    closed = st.get("closed_trades") or []
    out += fold("closed", "Closed paper trades today", _table(
        ["entered", "closed", "contracts", "exit reason", "gross INR", "net INR"],
        [[_hhmmss(c.get("entry_time")), _hhmmss(c.get("closed_at")),
          esc(" / ".join("%s %s" % (leg.get("side"), leg.get("contract")) for leg in c.get("legs", []))),
          esc(c.get("exit_reason")), _money(c.get("gross_pnl_inr")), _money(c.get("net_pnl_inr"))] for c in closed], (4, 5)),
        open_=bool(closed), meta="%d trade%s" % (len(closed), "" if len(closed) == 1 else "s"))
    events = (st.get("events") or [])[-15:][::-1]
    if events:
        out += fold("events", "Recent events", _table(["time", "event"], [[_hhmmss(e.get("at")), esc(e.get("text"))] for e in events]),
                    meta="latest %d" % len(events))
    return "<section id=market><div class=sec-head><h2>Market and activity</h2></div>%s</section>" % out


# ---------------------------------------------------------------- the page
def _empty_state(state_path):
    return ("<div class=card><h2>No live session yet</h2><p class=mute>No live session is writing <code>%s</code>. Start one during market hours:</p>"
            "<pre>python -m nifty_live.live_run --config my_real_config.json --dashboard</pre>"
            "<p class=mute>or preview it any time on a simulated clock:</p><pre>python -m nifty_live.live_run --replay "
            "data/recordings/YYYY-MM-DD --config my_real_config.json --dashboard</pre></div>" % esc(state_path))


def _range_section(expected, chart=""):
    """The three estimates side by side, and the three ranges around spot. Nothing is averaged."""
    if not expected:
        return ""
    spot = _dec(expected.get("spot"))
    rows = []
    for label, key in (("Conservative", "conservative_points"), ("Base", "base_points"), ("Wide", "wide_points")):
        points = _dec(expected.get(key))
        known = points is not None and spot is not None
        rows.append([label, "&plusmn; %s" % esc(points) if known else "<span class=mute>n/a</span>",
                     esc(spot - points) if known else "-", esc(spot + points) if known else "-"])
    vix, straddle, atr = expected.get("vix"), expected.get("straddle"), expected.get("atr")
    methods = [
        ["India VIX", esc(vix.get("one_day_points")) if vix else "-",
         "VIX %s as of %s" % (esc(vix.get("value")), _hhmmss(vix.get("as_of"))) if vix else "not available"],
        ["ATM straddle", esc(straddle.get("one_day_points")) if straddle else "-",
         "%s points to expiry %s, divided by the square root of %s sessions (an assumption)" % (
             esc(straddle.get("points_to_expiry")), esc(straddle.get("expiry")), esc(straddle.get("sessions_left")))
         if straddle else "not available"],
        ["14-day ATR (high to low)", esc(atr.get("atr14") or "-") if atr else "-",
         "ATR 5: %s &middot; ATR 10: %s &middot; daily candles to %s" % (
             esc(atr.get("atr5")), esc(atr.get("atr10")), esc(atr.get("last_candle"))) if atr else "not available"]]
    out = ["<section id=range><div class=sec-head><h2>Expected range today</h2><span class=sub>around spot %s</span></div>"
           "<div class=card>" % esc(expected.get("spot")), chart,
           _table(["Range", "Points", "Low", "High"], rows), _table(["Method", "One-day points", "From"], methods)]
    facts = []
    previous, future = expected.get("previous_day"), expected.get("future")
    if previous:
        facts.append("Previous day %s: high %s, low %s, close %s" % (
            previous.get("date"), previous.get("high"), previous.get("low"), previous.get("close")))
    if future:
        facts.append("NIFTY future %s, premium %s points" % (future.get("last"), future.get("premium_points")))
        if future.get("vwap"):
            facts.append("future %s its day VWAP %s" % ("above" if future.get("above_vwap") else "at or below",
                                                        future.get("vwap")))
    if facts:
        out.append("<p>%s</p>" % esc(" · ".join(facts)))
    for problem in expected.get("problems") or []:
        out.append("<p class=fine>Missing: %s.</p>" % esc(problem))
    out.append("<p class=fine>%s</p></div></section>" % esc(expected.get("note")))
    return "".join(out)


def _in_lakh(value, signed=False):
    d = _dec(value)
    if d is None:
        return "-"
    return ("%+.2f" if signed else "%.2f") % (d / 100000)


def _zone_text(zones):
    return ", ".join("%s (%s lakh, %s points away)" % (z.get("strike"), _in_lakh(z.get("oi")), z.get("points_from_spot"))
                     for z in zones or []) or "none found"


def _strike_list(items, field="oi_change"):
    return ", ".join("%s (%s)" % (i.get("strike"), _in_lakh(i.get(field), field == "oi_change"))
                     for i in items or []) or "none"


def _quote_cells(side, mirrored):
    """OI, change, volume, IV, bid / ask for one option; the call side is shown in the mirrored order."""
    s = side or {}
    iv = esc(s.get("iv") or "-")
    if s.get("iv_change") is not None:
        iv += " <span class=mute>(%s%s)</span>" % ("" if s["iv_change"].startswith("-") else "+", esc(s["iv_change"]))
    price = "%s / %s" % (esc(s.get("bid") or "-"), esc(s.get("ask") or "-"))
    if s.get("liquid") is False:
        price = "<span class=mute title='%s'>%s *</span>" % (esc(", ".join(s.get("why_not") or [])), price)
    cells = [_in_lakh(s.get("oi")), _in_lakh(s.get("oi_change"), True), _in_lakh(s.get("volume")), iv, price]
    return cells if mirrored else cells[::-1]


def _chain_section(a):
    """Option-chain analysis. It describes positioning; it is not a direction call."""
    if not a:
        return ""
    out = ["<section id=chain><div class=sec-head><h2>Option chain analysis</h2><span class=sub>expiry %s &middot; "
           "at-the-money %s &middot; as of %s</span></div><div class=card>" % (
               esc(a.get("expiry")), esc(a.get("atm_strike")), _hhmmss(a.get("as_of")))]
    iv = a.get("atm_iv") or {}
    since = " (change since %s: call %s, put %s)" % (
        _hhmmss(iv.get("since")), iv.get("call_change") or "-", iv.get("put_change") or "-") if iv.get("since") else ""
    facts = [("Put-call ratio", "open interest %s, volume %s" % (a.get("pcr_oi") or "-", a.get("pcr_volume") or "-")),
             ("Resistance zones (call OI)", _zone_text(a.get("resistance_zones"))),
             ("Support zones (put OI)", _zone_text(a.get("support_zones"))),
             ("At-the-money IV", "call %s, put %s%s" % (iv.get("call") or "-", iv.get("put") or "-", since)),
             ("Call OI added, lakh", _strike_list(a.get("call_additions"))),
             ("Put OI added, lakh", _strike_list(a.get("put_additions"))),
             ("Call OI unwound, lakh", _strike_list(a.get("call_unwinding"))),
             ("Put OI unwound, lakh", _strike_list(a.get("put_unwinding"))),
             ("Most traded calls, lakh", _strike_list(a.get("call_volume_leaders"), "volume")),
             ("Most traded puts, lakh", _strike_list(a.get("put_volume_leaders"), "volume"))]
    out.append(_table(["What", "Strikes and figures"], [[esc(k), esc(v)] for k, v in facts]))
    if a.get("implied_forward"):
        out.append("<p class=fine>At-the-money call and put prices imply a forward of %s against spot %s. The data "
                   "service's call and put IV can differ for that reason alone: compare each side with its own earlier "
                   "value, not one with the other.</p>" % (esc(a["implied_forward"]), esc(a.get("spot"))))
    if a.get("observations"):
        out.append("<ul>%s</ul>" % "".join("<li>%s</li>" % esc(t) for t in a["observations"]))
    heads = ["OI", "Change", "Volume", "IV", "Bid / ask"]
    rows = []
    for r in a.get("rows") or []:
        strike = "<b>%s</b>" % esc(r.get("strike")) if r.get("atm") else esc(r.get("strike"))
        rows.append(_quote_cells(r.get("ce"), True) + [strike] + _quote_cells(r.get("pe"), False))
    detail = _table(["Call " + h for h in heads] + ["Strike"] + ["Put " + h for h in heads[::-1]], rows)
    detail += ("<p class=fine>OI, change and volume are in lakh (100,000) units. Change is against the previous day's close. "
               "* does not pass the liquidity limits.</p>")
    out.append(fold("chain-detail", "Strike by strike", detail, meta="%d strikes" % len(rows)))
    for problem in a.get("problems") or []:
        out.append("<p class=fine>Missing: %s.</p>" % esc(problem))
    covered = a.get("strikes_covered") or ["-", "-"]
    out.append("<p class=fine>%s Totals cover strikes %s to %s only.</p></div></section>" % (
        esc(a.get("note")), esc(covered[0]), esc(covered[1])))
    return "".join(out)


LEVEL_TONE = {"STRONG_BULLISH": "ok", "BULLISH": "ok", "NEUTRAL": "info", "BEARISH": "warn", "STRONG_BEARISH": "warn"}
VOTE_WORD = {1: "bullish", -1: "bearish", 0: "neutral"}


def _move_cell(quote):
    q = quote or {}
    last, previous = _dec(q.get("last")), _dec(q.get("prev_close"))
    if last is None or not previous:
        return "not available"
    when = str(q.get("last_trade_time") or "")[:16].replace("T", " ")
    return "%s (%+.2f%%) <span class=mute>%s</span>" % (esc(q.get("last")), (last / previous - 1) * 100, esc(when))


def _premarket_fold(doc):
    if not doc:
        return ""
    rows = [["GIFT NIFTY", _move_cell(doc.get("gift_nifty"))], ["India VIX", _move_cell(doc.get("india_vix"))]]
    rows += [[esc(name.replace("_", " ")), _move_cell(q)] for name, q in sorted((doc.get("global") or {}).items())]
    flows = doc.get("flows") or {}
    for key, label in (("fii_cash", "FII cash, net crore"), ("dii_cash", "DII cash, net crore")):
        row = flows.get(key) or {}
        buy, sell = _dec(row.get("buy_amount")), _dec(row.get("sell_amount"))
        rows.append([label, "not available" if buy is None or sell is None else "%+.0f <span class=mute>%s</span>" % (
            buy - sell, esc(row.get("date")))])
    futures = flows.get("fii_index_futures") or {}
    if futures.get("total_long_contracts"):
        rows.append(["FII index futures", "%s long, %s short <span class=mute>%s</span>" % (
            esc(futures.get("total_long_contracts")), esc(futures.get("total_short_contracts")), esc(futures.get("date")))])
    inner = _table(["Item", "Value"], rows)
    if doc.get("news"):
        inner += "<p class=fine><b>Headlines (not scored)</b></p><ul>%s</ul>" % "".join(
            "<li>%s <span class=mute>%s</span></li>" % (esc(n.get("heading")), esc(str(n.get("published"))[:16].replace("T", " ")))
            for n in doc["news"])
    inner += "".join("<p class=fine>Missing: %s.</p>" % esc(p) for p in doc.get("problems") or [])
    inner += "<p class=fine>FII / DII amounts are read as rupees crore from their size; the service's documentation says INR.</p>"
    return fold("premarket", "Pre-market snapshot", inner, meta="collected %s" % _hhmmss(doc.get("collected_at")))


NEWS_TONE = {"HIGH": "warn", "MEDIUM": "info", "LOW": "mute"}


def _news_fold(items):
    """Headlines with their age and keyword tag. Never a bullish or bearish label: nothing validates one."""
    if not items:
        return fold("news", "Headlines", "<p class=fine>No headline has been received yet, or none is recent. "
                    "Headlines come from the largest index stocks only (the index has no feed) and are fetched every ten "
                    "minutes.</p>", meta="none")
    rows = []
    for i in items:
        age = i.get("age_minutes", 0)
        rows.append([esc(str(i.get("published"))[11:16]), esc("%d min" % age if age < 120 else "%d h" % (age // 60)),
                     badge(i.get("importance", "LOW"), NEWS_TONE.get(i.get("importance"), "mute")),
                     esc(i.get("phase")), esc(", ".join(i.get("tags") or []) or "-"),
                     esc(i.get("heading")) + (" <span class=mute>(stale)</span>" if i.get("stale") else "")])
    high = sum(1 for i in items if i.get("importance") == "HIGH" and i.get("age_minutes", 999) <= 30)
    inner = _table(["Published", "Age", "Importance", "When", "Tag", "Headline"], rows)
    inner += ("<p class=fine>Not scored: a headline is shown with its age and a keyword tag (config/news_rules.json), never as "
              "bullish or bearish. The time the event itself happened is not sent, and the headline may already be in the "
              "price. Source: the vendor's news feed for the largest index stocks. A HIGH headline in the last 30 minutes "
              "keeps the advice at NO TRADE.</p>")
    return fold("news", "Headlines", inner, meta="%d, %d fresh high-importance" % (len(items), high))


def _market_direction_section(direction, premarket, news=None):
    """The five-level reading with its evidence. A description of what is known, not a forecast."""
    if not direction:
        return ""
    level = str(direction.get("level") or "UNAVAILABLE")
    out = ["<section id=direction><div class=sec-head><h2>Market direction</h2><span class=sub>as of %s%s</span></div>"
           "<div class=card><div class=hero-head>%s<span class=asof>confidence %s &middot; score %s &middot; %s%% of the "
           "evidence available</span></div>" % (
               _hhmmss(direction.get("as_of")), " &middot; provisional" if direction.get("provisional") else "",
               badge(level.replace("_", " "), LEVEL_TONE.get(level, "mute"), big=True), esc(direction.get("confidence")),
               esc(direction.get("score")), esc(direction.get("coverage_pct")))]
    lean = level not in ("NEUTRAL", "UNAVAILABLE")
    for title, key in (("Supporting" if lean else "Neutral evidence", "supporting"),
                       ("Conflicting" if lean else "Pulling either way", "conflicting"), ("Cautions", "cautions"),
                       ("This reading is wrong if", "invalidation")):
        if direction.get(key):
            out.append("<p class=fine><b>%s</b></p><ul>%s</ul>" % (
                title, "".join("<li>%s</li>" % esc(t) for t in direction[key])))
    rows = [[esc(f.get("name")), esc(VOTE_WORD.get(f.get("vote"), "not judged")), esc(f.get("weight")), esc(f.get("detail"))]
            for f in direction.get("factors") or []]
    out.append(fold("direction-factors", "Every factor", _table(["Factor", "Vote", "Weight", "Detail"], rows, num=(2,)),
                    meta="%d factors" % len(rows)))
    out.append(_premarket_fold(premarket))
    out.append(_news_fold(news))
    out.append("<p class=fine>%s</p></div></section>" % esc(direction.get("note")))
    return "".join(out)


def _scorecard_fold(cards):
    if not cards:
        return ""
    inner = []
    for card in cards:
        rows = [[esc(f.get("name")), "-" if f.get("points") is None else "%s / 2" % esc(f.get("points")),
                 esc(f.get("detail"))] for f in card.get("factors") or []]
        score = ("not scored (no setup)" if card.get("score") is None else
                 "%s of 100 on %s of 9 factors" % (esc(card.get("score")), esc(card.get("judged"))))
        why = "".join("<li>%s</li>" % esc(t) for t in card.get("decision_reasons") or [])
        inner.append("<p><b>%s</b>: %s &middot; %s</p>%s%s" % (
            esc(card.get("strategy")), esc(card.get("decision") or ("qualifies" if card.get("eligible") else
                                                                    "does not qualify")), score,
            "<ul class=fine>%s</ul>" % why if why else "", _table(["Factor", "Points", "Why"], rows)))
    inner.append("<p class=fine>A checklist score, not a probability of winning. It explains a setup; it does not decide.</p>")
    return fold("advice-score", "Scorecard of each strategy", "".join(inner), meta="nine factors")


ADVICE_TONE = {"TRADE": "ok", "WAITING_CONFIRMATION": "warn", "NO_TRADE": "mute"}


def _trade_table(trade, entry_window):
    """The exact trade: observed quotes, the limit to use and the expected fill kept apart; exits for the whole position."""
    rows = "".join(
        "<tr><td><span class='side %s'>%s</span></td><td>%s %s</td><td>%s</td><td class=r>%s</td><td class=r>%s</td>"
        "<td class=r><b>%s</b></td><td class=r>%s</td><td class=r>%s</td></tr>" % tuple(esc(l.get(k)) for k in (
            "action", "action", "strike", "type", "expiry", "quoted_bid", "quoted_ask", "limit_price",
            "estimated_fill", "quantity")) for l in trade.get("legs") or [])
    stop, target = trade.get("stop") or {}, trade.get("target") or {}
    out = ["<div class=tbl><table class=legs><tr><th>Action</th><th>Strike</th><th>Expiry</th><th class=r>Bid seen</th>"
           "<th class=r>Ask seen</th><th class=r>Limit price</th><th class=r>Expected fill</th><th class=r>Quantity</th></tr>"
           "%s</table></div>" % rows]
    out.append("<p>Net credit %s points at the quotes, %s expected after slippage &middot; breakeven %s</p>" % (
        esc(trade.get("net_credit_points_quoted")), esc(trade.get("net_credit_points_estimated")),
        esc(" / ".join(trade.get("breakevens_at_expiry") or []))))
    out.append("<p><b>Max loss INR %s</b> &middot; max profit INR %s &middot; reward to risk %s &middot; both after costs "
               "(INR %s) and slippage (INR %s)</p>" % tuple(esc(trade.get(k)) for k in (
                   "max_loss_net_inr", "max_profit_net_inr", "net_reward_to_risk", "transaction_costs_inr",
                   "slippage_allowance_inr")))
    out.append("<p class=fine><b>Stop:</b> buy the whole position back at %s points (loss about INR %s before costs)</p>"
               "<p class=fine><b>Target:</b> buy it back at %s points (profit about INR %s before costs)</p>"
               "<p class=fine><b>Time exit:</b> %s IST &middot; <b>Invalid on:</b> %s</p>" % (
                   esc(stop.get("buy_back_at_points")), esc(stop.get("loss_inr")), esc(target.get("buy_back_at_points")),
                   esc(target.get("profit_inr")), esc(trade.get("time_exit")), esc(trade.get("invalidation"))))
    window = " Entry window %s IST." % " to ".join(esc(x) for x in entry_window) if entry_window else ""
    out.append("<p class=fine>%s%s No probability of profit is shown: none has been validated. After you trade, record "
               "what you really got with <code>python -m tools.history fill</code>.</p>" % (esc(trade.get("note")), window))
    return "".join(out)


def _advice_book(book):
    """What following the advice has done today. Always simulated."""
    if not book:
        return ""
    trades = book.get("trades") or []
    if not trades:
        return "<p class=fine><b>Advice book (simulated):</b> no entry today.</p>"
    rows = [[esc(t.get("strategy")), _hhmmss(t.get("entry_time")),
             esc(", ".join("%s %s" % (l.get("side"), l.get("contract")) for l in t.get("legs") or [])),
             esc((t.get("exit_reason") or "closed").replace("_", " ")) if t.get("closed") else "open",
             _money(t.get("net_pnl_inr"))] for t in trades]
    return ("<p class=fine><b>Advice book (simulated):</b> the paper trades from following this card. Not your account.</p>"
            + _table(["Strategy", "Entered", "Legs", "State", "Net INR"], rows, num=(4,)))


CHOICES = (("Bull Put Spread", "a market rising or holding up"), ("Bear Call Spread", "a market falling or capped"),
           ("Iron Condor", "a market staying in a range"))


def _choice_rows(advice, current, blocked=None):
    """One row per strategy the system may suggest, and No Trade: TAKE, WAIT or NO, with the reason. `current`: the
    advice may be acted on now; otherwise nothing is marked TAKE or WAIT. `blocked`: why a strategy that passed the check
    cannot be taken any more; it replaces that row's reason, which would otherwise still say it qualifies."""
    cards = advice.get("scorecard") or []
    condor = next((c for c in cards if c.get("strategy") == "Iron Condor"), None)
    credit = next((c for c in cards if c is not condor), None)
    reasons = [r.get("text") for r in advice.get("reasons") or []]
    first = reasons[0] if reasons else "-"
    picked = advice.get("strategy") if advice.get("status") in ("TRADE", "WAITING_CONFIRMATION") else None
    rows, taken, waiting = [], False, False
    for name, suits in CHOICES:
        card = condor if name == "Iron Condor" else credit
        title = str((card or {}).get("strategy") or "")
        why = ((card or {}).get("decision_reasons") or [first])[0]
        if name != "Iron Condor" and ("Bull Put" in title or "Bear Call" in title) and name.split()[0] not in title:
            why = "the market points the other way"
        verdict, tone = "NO", "mute"
        is_pick = bool(picked) and picked.startswith(name.replace(" Spread", ""))
        if blocked and is_pick:
            why = blocked
        if current and is_pick:
            taken, waiting = advice.get("status") == "TRADE", advice.get("status") != "TRADE"
            verdict, tone = ("TAKE", "ok") if taken else ("WAIT", "warn")
            why = "it passes every rule at your limits" if verdict == "TAKE" else first
        rows.append([name, suits, badge(verdict, tone), why])
    rows.append(["No Trade", "everything else", badge("NO" if taken else "TAKE", "mute" if taken else "ok"),
                 "a strategy above qualifies" if taken else "until the pick is confirmed" if waiting
                 else "nothing else can be taken now"])
    return [[esc(r[0]), "<span class=mute>%s</span>" % esc(r[1]), r[2], esc(r[3])] for r in rows]


def _advice_card(advice, paper_limits, moment, book=None, session=None, next_check=None):
    """The strategy to take right now at the user's real limits. Nothing is shown as usable once its prices have expired,
    the market is shut, or the checks have stopped."""
    status = advice.get("status")
    limits = advice.get("limits") or {}
    expired = False
    if status == "TRADE":
        try:
            expired = moment > datetime.datetime.fromisoformat(advice["prices_valid_until"])
        except (KeyError, ValueError, TypeError):
            expired = True
    old = False
    try:
        age = (moment - datetime.datetime.fromisoformat(advice["decision_time"])).total_seconds()
        old = age > SUGGESTION_OLD_AFTER_SECONDS
    except (KeyError, ValueError, TypeError):
        pass
    shut = session in ("CLOSED", "NOT OPEN YET")
    usable = status == "TRADE" and not expired and bool(advice.get("trade"))
    name = advice.get("strategy")
    title = {"TRADE": "TRADE", "WAITING_CONFIRMATION": "WAIT", "NO_TRADE": "NO TRADE"}.get(status, status or "-")
    tone = "warn" if expired else ADVICE_TONE.get(status, "mute")
    if shut:
        title, tone = ("MARKET CLOSED" if session == "CLOSED" else "NOT OPEN YET"), "mute"
        headline = "Nothing to take: the market is %s." % ("closed" if session == "CLOSED" else "not open yet")
    elif old:
        title, tone = "OUT OF DATE", "warn"
        headline = "Nothing to take: the last check is more than 10 minutes old."
    elif usable:
        headline = "Take now: %s" % name
    elif status == "TRADE":
        headline = ("Do not take it now: the prices for %s have expired." % name if expired
                    else "Take no trade: the exact trade could not be worked out.")
    elif status == "WAITING_CONFIRMATION":
        headline = "Wait: %s is not confirmed yet." % name
    else:
        headline = "Take no trade right now."
    current = not (shut or old) and (usable or status == "WAITING_CONFIRMATION")
    blocked = None
    if status == "TRADE" and not current:
        if shut:
            blocked = "it passed the last check, but the market is %s" % ("closed" if session == "CLOSED" else "not open yet")
        elif old:
            blocked = "it passed the last check, but that is more than 10 minutes old"
        elif expired:
            title = "EXPIRED"
            blocked = "it passed the check at %s, but those prices have expired" % _hhmmss(advice.get("decision_time"))
        else:
            blocked = "it passed the check, but the exact trade could not be worked out"
    out = ["<section id=advice><div class=sec-head><h2>Strategy suggestion: right now</h2><span class=sub>%s</span></div>"
           "<div class='card%s'><div class=hero-head><span class=fine style='text-transform:uppercase;letter-spacing:.06em'>"
           "Advice at your real limits</span>%s<span class=asof>checked at %s &middot; risk per trade INR %s</span></div>"
           "<p class=lead>%s</p>" % (
               "next check at %s" % _hhmmss(next_check) if next_check and not shut else "checked every 5 minutes",
               " accent" if usable and not (shut or old) else "", badge(title, tone, big=True),
               _hhmmss(advice.get("decision_time")), esc(limits.get("risk_per_trade_inr")), esc(headline))]
    out.append(_table(["Strategy", "Suits", "Now", "Why"], _choice_rows(advice, current, blocked)))
    reasons = advice.get("reasons") or []
    if status == "TRADE" and not (shut or old):
        setup, rules, trade = advice.get("setup") or {}, advice.get("exit_rules") or {}, advice.get("trade")
        out.append("<p><b>%s</b> &middot; expiry %s &middot; %s lot (%s units)</p>" % (
            esc(name), esc(setup.get("expiry")), esc(setup.get("lots")), esc(setup.get("units"))))
        if book:
            out.append("<p class=fine>This is the card's spread, which the <b>advice book</b> follows. The <b>shadow book</b> "
                       "further down picks its own, so its strikes can differ.</p>")
        if expired:
            out.append("<div class='alert warn'><span class=ic aria-hidden=true>!</span><div><b>These prices have "
                       "expired.</b> Do not act on them: wait for the next 5-minute check.</div></div>")
        else:
            out.append("<p class=fine>Prices valid until %s IST.</p>" % _hhmmss(advice.get("prices_valid_until")))
        if trade:
            out.append(_trade_table(trade, advice.get("entry_window")))
        else:
            out.append("<div class='alert warn'><span class=ic aria-hidden=true>!</span><div><b>The exact trade could not "
                       "be worked out.</b> This is not something to act on.</div></div>")
        out.append(fold("advice-why", "Why, entry conditions and early exits", "<ul>%s</ul>" % "".join(
            "<li>%s</li>" % esc(t) for t in [r.get("text") for r in reasons] + list(advice.get("trigger") or [])
            + ["Early exit: %s" % x for x in rules.get("early_exit") or []])))
    else:
        if reasons:
            out.append("<p class=fine><b>At the last check</b></p><ul>%s</ul>" % "".join(
                "<li>%s</li>" % esc(r.get("text")) for r in reasons[:4]))
    floor, limit = advice.get("smallest_spread"), _dec(limits.get("risk_per_trade_inr"))
    if floor and limit is not None and not usable and _dec(floor.get("risk_inr")) is not None and _dec(floor["risk_inr"]) > limit:
        out.append("<p class=fine><b>Can any spread or condor fit your limit?</b> No. The smallest in the chain right now is the %s %s "
                   "(expiry %s): it risks INR %s in the worst case, with costs and slippage, against your INR %s limit (out-of-the-money shorts, one strike wide, one lot). One "
                   "lot is the smallest size, so while prices stay like this nothing can be suggested at this limit.</p>" % (esc(floor.get("strategy")), esc(floor.get("strikes")),
                                                    esc(floor.get("expiry")), esc(floor.get("risk_inr")), esc(limit)))
    out.append(_advice_book(book))
    out.append(_scorecard_fold(advice.get("scorecard")))
    out.append("<p class=fine>%s</p><p class=fine>The <b>paper shadow book</b> further down (INR %s risk per trade) is "
               "kept for learning. It is not advice for your money.</p></div></section>" % (
                   esc(advice.get("note")), esc((paper_limits or {}).get("risk_per_trade_inr"))))
    return "".join(out)


def _range_chart(st):
    """The range chart with the price now and the nearest open-interest support and resistance."""
    chain = st.get("chain_analysis") or {}

    def nearest(key):
        zones = chain.get(key) or []
        near = sorted(zones, key=lambda z: abs(_dec(z.get("points_from_spot")) or 0))
        return near[0].get("strike") if near else None
    return charts.range_svg((st.get("market") or {}).get("spot"), st.get("expected_range"),
                            nearest("support_zones"), nearest("resistance_zones"))


def _past_days(journal_dir):
    """The saved history rows beside the journal folder, or None when there is no folder to look in."""
    if not journal_dir:
        return None
    from tools import history                     # here: the history tool imports the trading core
    try:
        return history.saved_rows(os.path.join(os.path.dirname(os.path.abspath(journal_dir)), "history"))
    except Exception:                             # a damaged history file must not take the live page down
        return None


def live_fragment(state_path, journal_dir=None, now=None):
    """The inside of the Live page. The page swaps it in place every second, so the figures move without a reload."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    st = load_live_state(state_path)
    if st is None:
        return "<h1>Live paper session</h1>" + _empty_state(state_path)
    mode = st.get("mode", "LIVE")
    chips = ("<span class='chip live'>LIVE quotes</span>" if mode == "LIVE" else "<span class='chip replay'>REPLAY &middot; simulated clock</span>")
    if st.get("entry_mode") == "AUTO":
        chips += " <span class='chip live'>AUTO paper entry &amp; exit</span>"
    elif st.get("entry_mode") == "MANUAL":
        chips += " <span class=chip>entries need your yes</span>"
    try:
        age = (now - datetime.datetime.fromisoformat(st["written_at"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        age = None
    stale = mode == "LIVE" and st.get("status") != "FINISHED" and (age is None or age > STALE_AFTER_SECONDS)
    poll = st.get("poll_seconds")
    fresh = mode != "LIVE" or (age is not None and age <= max(4 * (poll or 30), 20))
    d = st.get("last_decision") or {}
    ready = d.get("readiness")
    nxt = (st.get("slots") or {}).get("next")
    market, totals = st.get("market") or {}, st.get("totals")

    advisory = st.get("real_limits") is not None        # advice at real limits: the seven sections come first
    links = [("direction", "Direction"), ("range", "Range"), ("chain", "Chain")]
    paper = [("position", "Position"), ("readiness", "Readiness"), ("strategies", "Strategies"), ("history", "Decisions"),
             ("market", "Activity")]
    if advisory:                                        # one plain summary; the technical sections are folded away
        links = []
    else:
        links = ([("advice", "Advice")] + links[:1] + [("overview", "Overview")] + paper[:3] + links[1:] + paper[3:])
    present = {"advice": st.get("advice"), "direction": st.get("direction"), "range": st.get("expected_range"),
               "chain": st.get("chain_analysis"), "strategies": ready, "pastdays": journal_dir}
    nav = "".join("<a href='#%s'>%s</a>" % (i, label) for i, label in links if i not in present or present[i])
    topbar = ("<div class=topbar><div class=tb-brand><a href='/' title='All journals' aria-label='All journals'>&larr;</a> NIFTY paper trader</div>"
              "<nav class=tb-nav aria-label='Sections'>%s</nav><div class=tb-right><span><span class='dot%s'></span>%s</span>%s</div></div>"
              "<div class=meta-row>%s<span>%s &middot; %s &middot; market time %s</span></div>" % (
                  nav, "" if fresh else " off",
                  "replay clock" if mode != "LIVE" else (("updated %s s ago" % int(age) + (" &middot; polling every %s s" % poll if poll else "")) if age is not None else "updating"),
                  # beside a suggestion, the shadow book's status must not read as the suggestion
                  _status_badge(ready.get("status")) if ready and not advisory else "", chips,esc(st.get("label")), esc(st.get("day")), _hhmmss(st.get("updated_at"))))
    body = topbar
    if stale:
        body += ("<div class=alert><span class=ic aria-hidden=true>!</span><div><b>NOT UPDATING.</b> The live runner has not written for %s. "
                 "It may have stopped; everything below is the last known state and is not current.</div></div>" % (
                     "a while" if age is None else "%d s" % age))
    if st.get("problem"):
        body += "<div class='alert warn'><span class=ic aria-hidden=true>!</span><div>%s</div></div>" % esc(st["problem"])
    for warning in st.get("warnings") or []:
        body += "<div class='alert warn'><span class=ic aria-hidden=true>!</span><div>%s</div></div>" % esc(warning)
    if st.get("kill_switch"):
        body += "<div class=alert><span class=ic aria-hidden=true>!</span><div><b>KILL switch is on.</b> No new paper entry will be made.</div></div>"
    body += _technical_alerts(ready)
    if advisory:
        body += plain_ui.summary(st, now, journal_dir)
    details_from = len(body)                            # everything below is for someone who wants the workings
    if st.get("advice"):
        moment = now
        if mode != "LIVE":                                  # a replay runs on its own clock
            try:
                moment = datetime.datetime.fromisoformat(st["updated_at"])
            except (KeyError, ValueError, TypeError):
                moment = now
        body += _advice_card(st["advice"], st.get("limits"), moment, st.get("advice_book"), st.get("market_session"), nxt)
    elif advisory:
        body += ("<section id=advice><div class=sec-head><h2>Strategy suggestion: right now</h2></div><div class='card flat'>"
                 "<span class=mute>No suggestion yet: the first one is made at the first 5-minute check (%s).</span></div>"
                 "</section>" % _hhmmss((st.get("slots") or {}).get("first")))
    if advisory:
        body += panels_ui.overview_section(st)
    body += _market_direction_section(st.get("direction"), st.get("premarket"), st.get("news"))
    if advisory:
        body += _range_section(st.get("expected_range"), _range_chart(st)) + _chain_section(st.get("chain_analysis"))
        body += panels_ui.risk_section(st) + panels_ui.past_days_section(_past_days(journal_dir))
        body += ("<section id=shadow><div class=sec-head><h2>Paper shadow book</h2><span class=sub>a separate learning "
                 "book at INR %s risk per trade; not advice for your money</span></div></section>" % (
                     "{:,.0f}".format(_dec((st.get("limits") or {}).get("risk_per_trade_inr")) or 0)))

    tiles = [kpi("NIFTY spot", "<span class=num>%s</span>" % esc(market.get("spot") or "-"),
                 "quote age %s s" % esc(market.get("data_age_seconds")) if market else "", wide=True)]
    if totals:
        day_total = totals.get("day_total_inr")
        tiles.append(kpi("Day P&L", _money(day_total) if day_total is not None else "<span class=mute>n/a</span>",
                         "realised %s &middot; unrealised %s" % (_money(totals.get("realised_net_inr")), _money(totals.get("unrealised_net_inr")))))
        tiles.append(kpi("Trades today", esc("%s / %s" % (totals.get("trades_today"), (st.get("limits") or {}).get("max_trades_per_day"))),
                         "%s closed" % esc(totals.get("completed_trades"))))
    kpis = "<div class=kpis>%s</div>" % "".join(tiles)

    if ready:
        body += "<section id=overview><div class=hero>%s%s</div></section>" % (_hero_card(ready, nxt), kpis)
    else:
        decision = ""
        if d:
            why = "<p class=mute>%s</p>" % esc(" | ".join(d.get("reasons") or [])) if d.get("reasons") else ""
            decision = ("<div class=card><div class=hero-head><span class=fine style='text-transform:uppercase;letter-spacing:.06em'>Latest decision</span>%s"
                        "<span class=asof>at %s &middot; regime %s &middot; strategy %s</span></div>%s</div>" % (
                            _status_badge(d.get("status")), _hhmmss(d.get("decision_time")), esc(d.get("regime")), esc(d.get("strategy_outcome")), why))
        else:
            decision = "<div class=card><span class=mute>No decision yet. The first one is made at the first slot (%s).</span></div>" % _hhmmss((st.get("slots") or {}).get("first"))
        body += "<section id=overview><div class=hero>%s%s</div></section>" % (decision, kpis)
    body += "<p class=fine style='margin:10px 0 0'>%s</p>" % esc(st.get("note"))

    opens = st.get("open_positions") or []
    heading = ("<h2>Shadow book: open paper position</h2><span class=sub>for learning; its strikes can differ from the "
               "card at the top</span>" if advisory else "<h2>Open paper position</h2>")
    body += "<section id=position><div class=sec-head>%s</div>%s%s</section>" % (
        heading, _ticket_cards(st), "".join(_open_position_card(p) for p in opens) if opens else
        "<div class='card flat'><span class=mute>No open position. A trade appears here, with its live unrealised P&amp;L, as soon as one is entered.</span></div>")
    if ready:
        body += _readiness_section(ready, st.get("readiness_legend"))
        body += _strategies_section(ready)
    else:
        body += _setup_rules_card(d.get("setup")) + _selector_card(d.get("selector"))
    if not advisory:
        body += _range_section(st.get("expected_range"), _range_chart(st))
        body += _chain_section(st.get("chain_analysis"))
    body += _history_card(st.get("decision_history"))
    body += _market_section(st)

    name = st.get("journal_name")
    if journal_dir and name and name in _journals(journal_dir):
        body += "<p><a href='/journal?name=%s'>Full journal of this session</a></p>" % esc(name)
    lim = st.get("limits") or {}
    window = lim.get("entry_window") or ["-", "-"]
    body += ("<p class=fine>Limits: risk per trade INR %s &middot; max daily loss INR %s &middot; flat by %s &middot; entries %s&ndash;%s IST. "
             "Fills are simulated with adverse slippage and costs. Realised statistics on the journal pages stay hidden until 30 completed real "
             "paper trades; the figures here are a live view only. This page updates every second.</p>" % (
                 esc(lim.get("risk_per_trade_inr")), esc(lim.get("max_daily_loss_inr")), esc(lim.get("flat_by_ist")), esc(window[0]), esc(window[1])))
    if advisory:
        body = (body[:details_from] + "<details data-k=advanced><summary style='cursor:pointer;font-weight:700;"
                "padding:14px 0;text-align:center'>Show advanced details (for experienced traders)</summary>"
                + body[details_from:] + "</details>")
    return body


def _journals(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(n for n in os.listdir(folder) if n.endswith(".jsonl") and os.path.isfile(os.path.join(folder, n)))


def render_live(state_path, journal_dir=None, now=None):
    """The full Live page: the fragment plus one small script that re-fetches the fragment every second (GET only). With
    scripts off, a plain meta refresh does the same more slowly."""
    inner = live_fragment(state_path, journal_dir, now)
    body = ("<div id=conn class='alert' hidden><span class=ic aria-hidden=true>!</span><div>Lost the connection to the dashboard server. "
            "The figures below are not updating.</div></div><div id=live>%s</div>%s" % (inner, LIVE_SCRIPT))
    return page("Live paper session", body, head_extra='<noscript><meta http-equiv="refresh" content="3"></noscript>')
