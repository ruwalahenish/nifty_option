"""Statistics of simulated trades, the conditions of a day, and walk-forward selection between rule variants.

A trade is a dict with day, closed_at, strategy, gross_inr, costs_inr, net_inr and risk_inr (text or Decimal).
Conditions describe a day AFTER it happened, only to group results; no decision ever reads them.
"""
from decimal import Decimal

ZERO = Decimal(0)
# two-sided 95% Student t, by degrees of freedom 1..29; larger samples use 1.96
T95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131, 2.120,
       2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045)
# a day's conditions
TREND_BODY, SIDEWAYS_BODY, TREND_RANGE_PCT = Decimal("0.5"), Decimal("0.25"), Decimal("0.5")
VIX_HIGH, VIX_LOW = Decimal("18"), Decimal("13")
RANGE_HIGH_PCT, RANGE_LOW_PCT = Decimal("1.2"), Decimal("0.6")
GAP_PCT = Decimal("0.25")


def _round(x, places="0.01"):
    return None if x is None else str(Decimal(str(x)).quantize(Decimal(places)))


def wilson(wins, n, z=1.96):
    """95% interval of a win rate, in percent."""
    if not n:
        return None
    p = wins / float(n)
    centre = p + z * z / (2 * n)
    spread = z * ((p * (1 - p) + z * z / (4.0 * n)) / n) ** 0.5
    return [_round(100 * (centre - spread) / (1 + z * z / n), "0.1"),
            _round(100 * (centre + spread) / (1 + z * z / n), "0.1")]


def mean_interval(values):
    """95% interval of the average of `values` (needs two or more). Assumes the trades are independent."""
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / (n - 1)
    t = T95[n - 2] if n - 2 < len(T95) else 1.96
    half = t * (float(variance) / n) ** 0.5
    return [_round(float(mean) - half), _round(float(mean) + half)]


def drawdown(nets):
    """The largest fall of the running total from its highest point so far (starting at zero), as a positive amount."""
    total = peak = worst = ZERO
    for net in nets:
        total += net
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def losing_streak(nets):
    longest = current = 0
    for net in nets:
        current = current + 1 if net < 0 else 0
        longest = max(longest, current)
    return longest


def stats(trades, capital=None):
    """Every measure over `trades`, ordered by closing time. Values are JSON-safe; an undefined one is None."""
    ordered = sorted(trades, key=lambda t: t["closed_at"])
    nets = [Decimal(t["net_inr"]) for t in ordered]
    wins, losses = [x for x in nets if x > 0], [x for x in nets if x < 0]
    n, gross_won, gross_lost = len(nets), sum(wins, ZERO), -sum(losses, ZERO)
    risks = [Decimal(t["risk_inr"]) for t in ordered if t.get("risk_inr") is not None]
    avg_win = gross_won / len(wins) if wins else None
    avg_loss = -gross_lost / len(losses) if losses else None
    worst = drawdown(nets)
    return {
        "trades": n, "wins": len(wins), "losses": len(losses), "breakeven": n - len(wins) - len(losses),
        "win_rate_pct": _round(Decimal(100 * len(wins)) / n, "0.1") if n else None,
        "win_rate_95_pct": wilson(len(wins), n),
        "average_profit_inr": _round(avg_win), "average_loss_inr": _round(avg_loss),
        "reward_to_risk_realised": _round(avg_win / -avg_loss) if wins and losses else None,
        "profit_factor": _round(gross_won / gross_lost) if losses else None,
        "expectancy_inr": _round(sum(nets, ZERO) / n) if n else None,
        "expectancy_95_inr": mean_interval(nets),
        "expectancy_per_rupee_risked": _round(sum(nets, ZERO) / sum(risks, ZERO), "0.001") if risks and sum(risks) else None,
        "gross_inr": _round(sum((Decimal(t["gross_inr"]) for t in ordered), ZERO)),
        "costs_inr": _round(sum((Decimal(t["costs_inr"]) for t in ordered), ZERO)),
        "net_inr": _round(sum(nets, ZERO)),
        "largest_loss_inr": _round(min(losses)) if losses else None,
        "max_drawdown_inr": _round(worst),
        "max_drawdown_pct_of_capital": _round(worst / Decimal(capital) * 100) if capital else None,
        "max_consecutive_losses": losing_streak(nets)}


def verdict(measures, minimum):
    """What the sample supports saying. Never more than that."""
    n, interval = measures["trades"], measures["expectancy_95_inr"]
    if not n:
        return "NO TRADES: nothing can be said about profit or loss."
    if n < minimum:
        return "TOO FEW TRADES (%d of the %d needed): no performance statement is made." % (n, minimum)
    if Decimal(interval[0]) > 0:
        return ("ABOVE ZERO ON THIS SAMPLE: the 95%% interval of the average trade is INR %s to %s. This is past data, not "
                "a forecast." % tuple(interval))
    if Decimal(interval[1]) < 0:
        return "LOSING ON THIS SAMPLE: the 95%% interval of the average trade is INR %s to %s." % tuple(interval)
    return ("NO EDGE SHOWN: the average trade cannot be told apart from zero (95%% interval INR %s to %s)." %
            tuple(interval))


def day_conditions(candles, previous_close, vix, is_expiry):
    """{"trend", "volatility", "volatility_basis", "gap", "expiry"} of a finished day from its candles."""
    open_, close = candles[0].open, candles[-1].close
    high, low = max(c.high for c in candles), min(c.low for c in candles)
    spread = high - low
    body = abs(close - open_) / spread if spread else ZERO
    range_pct = spread / open_ * 100
    trend = ("TRENDING" if body >= TREND_BODY and range_pct >= TREND_RANGE_PCT else
             "SIDEWAYS" if body <= SIDEWAYS_BODY else "MIXED")
    if vix is not None:
        volatility, basis = ("HIGH" if vix >= VIX_HIGH else "LOW" if vix <= VIX_LOW else "NORMAL"), "India VIX"
    else:
        volatility = "HIGH" if range_pct >= RANGE_HIGH_PCT else "LOW" if range_pct <= RANGE_LOW_PCT else "NORMAL"
        basis = "day range"
    gap = "UNKNOWN"
    if previous_close:
        move = (open_ - previous_close) / previous_close * 100
        gap = "GAP_UP" if move >= GAP_PCT else "GAP_DOWN" if move <= -GAP_PCT else "NO_GAP"
    return {"trend": trend, "volatility": volatility, "volatility_basis": basis, "gap": gap,
            "expiry": "EXPIRY" if is_expiry else "NON_EXPIRY"}


def groups(trades, conditions, capital=None):
    """{dimension: {value: {"days", "trades", "measures"}}}; `conditions` is {day: day_conditions}."""
    out = {"strategy": {}}
    for name in sorted({t["strategy"] for t in trades}):
        picked = [t for t in trades if t["strategy"] == name]
        out["strategy"][name] = {"days": len({t["day"] for t in picked}), "trades": len(picked),
                                 "measures": stats(picked, capital)}
    for dimension in ("trend", "volatility", "gap", "expiry"):
        out[dimension] = {}
        for value in sorted({c[dimension] for c in conditions.values()}):
            days = {day for day, c in conditions.items() if c[dimension] == value}
            picked = [t for t in trades if t["day"] in days]
            out[dimension][value] = {"days": len(days), "trades": len(picked), "measures": stats(picked, capital)}
    return out


def walk_forward(days, by_variant, train, test, min_train_trades=5, capital=None):
    """Choose a variant on `train` days, judge it on the `test` days that follow, move on by `test` days.

    by_variant: {name: trades}; the first name is the configured one and is kept when no variant has enough trades to be
    compared. Only the test (out-of-sample) trades are measured. Returns None when there are not train + test days."""
    days = sorted(days)
    if train < 1 or test < 1 or len(days) < train + test:
        return None
    configured = next(iter(by_variant))
    folds, out_of_sample, start = [], [], 0
    while start + train < len(days):
        learn, judge = set(days[start:start + train]), days[start + train:start + train + test]
        scores = {}
        for name, trades in by_variant.items():
            seen = [Decimal(t["net_inr"]) for t in trades if t["day"] in learn]
            if len(seen) >= min_train_trades:
                scores[name] = sum(seen, ZERO) / len(seen)
        chosen = max(scores, key=lambda k: (scores[k], k == configured)) if scores else configured
        picked = [t for t in by_variant[chosen] if t["day"] in set(judge)]
        out_of_sample += picked
        folds.append({"train": [min(learn), max(learn)], "test": [judge[0], judge[-1]], "chosen": chosen,
                      "in_sample_average_inr": _round(scores.get(chosen)), "test_trades": len(picked),
                      "test_net_inr": _round(sum((Decimal(t["net_inr"]) for t in picked), ZERO))})
        start += test
    return {"folds": folds, "variants_compared": len(by_variant), "measures": stats(out_of_sample, capital)}
