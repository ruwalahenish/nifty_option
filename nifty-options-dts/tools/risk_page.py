"""Answers GET /risk: reads the query, the live state and your limits file, and calls the calculator. Read-only."""
import datetime
import os
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs

from nifty_core import config as config_mod
from nifty_core import pipeline
from nifty_core.advisory import calculator
from nifty_core.errors import NiftyError
from tools import panels_ui
from tools.live_ui import load_live_state

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADVICE_CONFIG = os.path.join(PROJECT, "my_advice_config.json")
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
MAX_FIELD, MAX_LOTS_ASKED = 20, 100
SIDES = (("ps", "SELL", "PE"), ("pb", "BUY", "PE"), ("cs", "SELL", "CE"), ("cb", "BUY", "CE"))


def _number(values, name, label, top, errors, whole=False):
    try:
        value = Decimal(values.get(name, ""))
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or not 0 < value <= top or (whole and value != int(value)):
        errors.append("%s must be %s between 0 and %s." % (label, "a whole number" if whole else "a number", top))
        return None
    return int(value) if whole else value


def _own_legs(values, errors):
    """The legs typed into the form, or [] when the spread fields are empty."""
    legs = []
    for key, action, option_type in SIDES:
        strike, price = values.get(key + "_strike"), values.get(key + "_price")
        if strike and price:
            legs.append({"action": action, "type": option_type, "strike": strike, "price": price})
        elif strike or price:
            errors.append("A leg needs both its strike and its price.")
    return legs


def render(query, live_state, now=None, config_path=None, ctx=None):
    """The calculator page for the query string `query`."""
    now = now or datetime.datetime.now(IST)
    given = {k: v[0].strip()[:MAX_FIELD] for k, v in parse_qs(query).items()}
    errors, notes = [], []
    state = load_live_state(live_state)
    today = state is not None and state.get("day") == now.date().isoformat() and state.get("mode", "LIVE") == "LIVE"
    limits = state.get("real_limits") if today else None
    if limits is None:
        try:
            cfg = config_mod.load_config(config_path or ADVICE_CONFIG)
        except NiftyError as e:
            return panels_ui.calculator_page(given, None, "", [], [
                "Your limits could not be read, so nothing is calculated: %s" % e])
        limits = calculator.limits_from(cfg)
        notes.append("No live session today: today's and this week's losses are not known and are not counted.")
    values = dict(given)
    values.setdefault("capital", limits["account_capital_inr"])
    values.setdefault("risk_pct", limits["risk_per_trade_pct"])
    values.setdefault("lots", "1")
    capital = _number(values, "capital", "Capital", Decimal("1000000000"), errors)
    risk_pct = _number(values, "risk_pct", "Risk percentage", Decimal(100), errors)
    lots = _number(values, "lots", "Number of lots", MAX_LOTS_ASKED, errors, whole=True)
    if errors:
        return panels_ui.calculator_page(values, None, "", notes, errors)
    if risk_pct > Decimal(limits["risk_per_trade_pct"]):
        notes.append("You entered %s%% risk; your configured limit is %s%% and stays in force." % (
            risk_pct, limits["risk_per_trade_pct"]))

    legs, expiry, trade_text = _own_legs(values, errors), values.get("expiry"), "your own spread"
    advice = (state.get("advice") or {}) if today else {}
    if not legs and not errors:
        trade = advice.get("trade") if advice.get("status") == "TRADE" else None
        if trade:
            legs = [{"action": l["action"], "type": l["type"], "strike": l["strike"], "price": l["limit_price"]}
                    for l in trade["legs"]]
            expiry, trade_text = trade["expiry"], "the recommendation of %s" % str(advice.get("decision_time"))[11:19]
            try:
                expired = now > datetime.datetime.fromisoformat(advice["prices_valid_until"])
            except (KeyError, ValueError, TypeError):
                expired = True
            if expired:
                notes.append("The recommendation's prices have expired. These figures are for understanding, not for trading.")
        else:
            notes.append("There is no current recommendation. Fill in a spread to price it.")

    result = None
    try:
        priced = None
        if legs and not errors:
            ctx = ctx or pipeline.load_context(None, "real_readonly", "advisory")
            if not expiry:
                raise ValueError("give the expiry date of your spread")
            day = datetime.date.fromisoformat(expiry)
            if day < now.date():
                raise ValueError("that expiry has passed")
            slippage = Decimal(limits["slippage_points_per_leg"])

            def priced(n):
                structure = calculator.structure_of(legs, day, n, ctx.specs, ctx.data_mode, now.date())
                return calculator.money_of(structure, ctx.cost_engine, slippage, now.date())
        result = calculator.calculate(capital, risk_pct, lots, limits, priced)
    except (NiftyError, ValueError, ArithmeticError) as e:
        errors.append("That trade cannot be priced: %s" % e)
        result = calculator.calculate(capital, risk_pct, lots, limits)
    return panels_ui.calculator_page(values, result, trade_text, notes, errors)
