"""GET-only reader for a few Upstox market-data endpoints. PAPER project: no order endpoint is reachable from here.

* One host (api.upstox.com), HTTPS, method GET, and only these paths: the option chain, candles (intraday and daily),
  the market quote, the instrument search, FII / DII activity and news. Any other path is refused before a request
  is made.
* The token comes from the environment variable UPSTOX_ANALYTICS_TOKEN (an Analytics token cannot trade). It is never
  printed, logged or stored, and it is scrubbed from error messages.
"""
import datetime as dt
import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

ALLOWED_HOST = "api.upstox.com"
ALLOWED_PATH_PREFIXES = ("/v2/option/chain", "/v3/historical-candle/", "/v2/market-quote/quotes",
                         "/v2/instruments/search", "/v2/market/fii", "/v2/market/dii", "/v2/news")
TOKEN_ENV = "UPSTOX_ANALYTICS_TOKEN"
NIFTY_KEY = "NSE_INDEX|Nifty 50"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


class UpstoxReadError(Exception):
    def __init__(self, message, status=None):
        super(UpstoxReadError, self).__init__(message)
        self.status = status


def token_from_env(environ=None):
    value = (environ if environ is not None else os.environ).get(TOKEN_ENV, "").strip()
    if not value:
        raise UpstoxReadError("environment variable %s is not set" % TOKEN_ENV)
    return value


def _urllib_transport(url, headers, timeout):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except (http.client.HTTPException, OSError):
            body = b""                                # the status is what matters: a refused token must still be seen
        return e.code, body
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        # HTTPException covers a reply cut short or garbled, which is not an OSError
        raise UpstoxReadError("network error: %s" % getattr(e, "reason", e))


def _get_json(path, query, token, transport, timeout=15):
    if not any(path.startswith(p) for p in ALLOWED_PATH_PREFIXES):
        raise UpstoxReadError("path %r is not on the read-only allow-list" % path)
    url = "https://%s%s%s" % (ALLOWED_HOST, path, ("?" + urllib.parse.urlencode(query)) if query else "")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json",
               "User-Agent": "nifty-options-dts-recorder/1.0 (read-only market data)"}
    status, body = (transport or _urllib_transport)(url, headers, timeout)
    if status != 200:
        text = body.decode("utf-8", "replace").replace(token, "***")[:200] if body else ""
        raise UpstoxReadError("HTTP %s from the data service: %s" % (status, text), status)
    try:
        doc = json.loads(body.decode("utf-8"))
    except ValueError:
        raise UpstoxReadError("the data service sent something that is not JSON")
    if doc.get("status") != "success":
        raise UpstoxReadError("the data service did not report success")
    return doc.get("data")


def _text_price(x):
    """A quoted price as text, or '' when absent or not positive (a missing quote must stay missing)."""
    try:
        d = Decimal(str(x))
    except (InvalidOperation, ValueError):
        return ""
    return format(d, "f") if d > 0 else ""


def _text_qty(x):
    try:
        n = int(x)
    except (TypeError, ValueError):
        return ""
    return str(n) if n > 0 else ""


def _text_count(x):
    try:
        n = int(x)
    except (TypeError, ValueError):
        return ""
    return str(n) if n >= 0 else ""


def _text_number(x):
    """Any finite number as text (it may be negative or zero), or '' when absent."""
    if x is None or isinstance(x, bool):
        return ""
    try:
        d = Decimal(str(x))
    except (InvalidOperation, ValueError):
        return ""
    return format(d, "f") if d.is_finite() else ""


def get_option_chain(token, expiry="current_week", underlying=NIFTY_KEY, transport=None):
    """Return (spot_text, rows). Each row is a dict with the chain.csv fields (without snapshot_time / timestamp)."""
    data = _get_json("/v2/option/chain", {"instrument_key": underlying, "expiry_date": expiry}, token, transport)
    rows, spot = [], None
    for item in data or []:
        if spot is None:
            spot = _text_price(item.get("underlying_spot_price"))
        for side, kind in (("call_options", "CE"), ("put_options", "PE")):
            leg = item.get(side) or {}
            md = leg.get("market_data") or {}
            greeks = leg.get("option_greeks") or {}
            iv = _text_price(greeks.get("iv"))             # a zero IV means the service has none: it stays missing
            rows.append({"expiry": item.get("expiry"), "strike": int(Decimal(str(item["strike_price"]))), "type": kind,
                         "bid": _text_price(md.get("bid_price")), "ask": _text_price(md.get("ask_price")),
                         "ltp": _text_price(md.get("ltp")), "bid_qty": _text_qty(md.get("bid_qty")),
                         "ask_qty": _text_qty(md.get("ask_qty")), "volume": _text_count(md.get("volume")),
                         "open_interest": _text_count(md.get("oi")), "iv": iv,
                         "delta": _text_number(greeks.get("delta")) if iv else "",
                         "gamma": _text_number(greeks.get("gamma")) if iv else "",
                         "theta": _text_number(greeks.get("theta")) if iv else "",
                         "vega": _text_number(greeks.get("vega")) if iv else "",
                         "prev_oi": _text_count(md.get("prev_oi")), "instrument_key": str(leg.get("instrument_key") or "")})
    if not spot or not rows:
        raise UpstoxReadError("the option chain came back empty")
    return spot, rows


def get_candles(token, minutes=5, underlying=NIFTY_KEY, transport=None):
    """Today's index candles, oldest first, as (start, open, high, low, close, volume-or-'') text tuples."""
    path = "/v3/historical-candle/intraday/%s/minutes/%d" % (urllib.parse.quote(underlying, safe=""), minutes)
    data = _get_json(path, None, token, transport) or {}
    out = []
    for c in data.get("candles", []):
        out.append((str(c[0]), _text_price(c[1]), _text_price(c[2]), _text_price(c[3]), _text_price(c[4]),
                    _text_qty(c[5]) if len(c) > 5 else ""))               # the index sends 0: left empty
    out.sort(key=lambda r: r[0])
    return out


def _exchange_time(ms_text):
    """The service's last-trade time (milliseconds since 1970) as an IST datetime, or None."""
    try:
        ms = int(ms_text)
    except (TypeError, ValueError):
        return None
    return dt.datetime.fromtimestamp(ms / 1000.0, IST) if ms > 0 else None


def get_quotes(token, keys, transport=None):
    """Full market quotes for several instruments in ONE request: {instrument_key: dict}. `last_trade_time` is the
    exchange's own time (IST) and is the only clock here that does not come from this computer."""
    data = _get_json("/v2/market-quote/quotes", {"instrument_key": ",".join(keys)}, token, transport) or {}
    out = {}
    for q in data.values():
        key = q.get("instrument_token")
        if key not in keys:
            continue
        ohlc = q.get("ohlc") or {}
        last, change = _text_price(q.get("last_price")), _text_number(q.get("net_change"))
        previous = format(Decimal(last) - Decimal(change), "f") if last and change else ""
        out[key] = {"last": last, "prev_close": previous, "open": _text_price(ohlc.get("open")),
                    "high": _text_price(ohlc.get("high")), "low": _text_price(ohlc.get("low")),
                    "average_price": _text_price(q.get("average_price")), "volume": _text_count(q.get("volume")),
                    "oi": _text_count(q.get("oi")), "last_trade_time": _exchange_time(q.get("last_trade_time"))}
    return out


def find_nifty_future(token, today, transport=None):
    """(instrument_key, expiry date) of the nearest NIFTY index future that has not expired before `today`."""
    data = _get_json("/v2/instruments/search", {"query": "NIFTY", "exchanges": "NSE", "segments": "FO",
                                                "instrument_types": "FUT", "records": 30}, token, transport) or []
    found = []
    for item in data:
        if item.get("underlying_key") != NIFTY_KEY or item.get("instrument_type") != "FUT":
            continue
        try:
            expiry = dt.date.fromisoformat(item["expiry"])
        except (KeyError, TypeError, ValueError):
            continue
        if expiry >= today and item.get("instrument_key"):
            found.append((expiry, item["instrument_key"]))
    if not found:
        raise UpstoxReadError("no NIFTY future was found by the instrument search")
    expiry, key = min(found)
    return key, expiry


def get_daily_candles(token, first, last, underlying=NIFTY_KEY, transport=None):
    """Completed daily candles from `first` to `last` (dates), oldest first, as (date, open, high, low, close) text."""
    path = "/v3/historical-candle/%s/days/1/%s/%s" % (urllib.parse.quote(underlying, safe=""), last.isoformat(),
                                                       first.isoformat())
    data = _get_json(path, None, token, transport) or {}
    out = [(str(c[0])[:10], _text_price(c[1]), _text_price(c[2]), _text_price(c[3]), _text_price(c[4]))
           for c in data.get("candles", [])]
    return sorted(out)


def get_flows(token, who, segment, transport=None):
    """Daily FII or DII activity for one segment, newest first, as dicts. `who` is "fii" or "dii". No start date is sent:
    the service treats its "from" parameter as the LAST day (seen 2026-12-08), unlike its documentation."""
    data = _get_json("/v2/market/%s" % who, {"data_type": segment, "interval": "1D"}, token, transport) or {}
    out = []
    for row in data.get(segment) or []:
        when = _exchange_time(row.get("time_stamp"))
        if when is None:
            continue
        out.append(dict({k: _text_number(row.get(k)) for k in ("buy_amount", "sell_amount", "total_long_contracts",
                                                                "total_short_contracts")}, date=when.date().isoformat()))
    return sorted(out, key=lambda r: r["date"], reverse=True)


def get_news(token, keys, transport=None):
    """Headlines of the past week for up to 30 instruments, newest first: (published datetime, heading)."""
    data = _get_json("/v2/news", {"category": "instrument_keys", "instrument_keys": ",".join(keys), "page_size": 50},
                     token, transport) or {}
    seen = {}
    for items in data.values():
        for item in items or []:
            if not isinstance(item, dict):
                continue
            when, heading = _exchange_time(item.get("published_time")), str(item.get("heading") or "").strip()
            if when is not None and heading:
                seen[heading] = max(when, seen.get(heading, when))
    return sorted(((when, heading) for heading, when in seen.items()), reverse=True)
