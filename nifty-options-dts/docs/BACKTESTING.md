# Backtesting

PAPER only. Simulated fills. Not financial advice.

```
python -m tools.evaluate                     # every complete recorded day
python -m tools.evaluate --slippage 2        # stress test: 2 points of slippage on every leg
python -m tools.evaluate --train 20 --test 5 # walk-forward window sizes, in days
```

The report is printed and saved with its journals in `trader/backtest/run_<time>/`.

## What is replayed

Each recorded day runs through the same session code as the live runner: the advice, the advice book at your limits (`my_advice_config.json`) and the paper shadow book (`my_real_config.json`). Entries and exits are automatic and simulated. The week's loss limit carries across days.

| Realism | How |
|---|---|
| Bid-ask spread | sell at the recorded bid, buy at the recorded ask. Never the last traded price |
| Slippage | the configured points against you on every leg |
| Costs | brokerage, STT, exchange and SEBI charges, IPFT, stamp duty, GST, leg by leg |
| No look-ahead | each decision sees only what was recorded up to that moment |
| Stale or missing quotes | never used. An exit waits for a fresh one |
| A position that could not be closed | counted as the loss of its whole defined risk |

## What is measured

Win rate (with its 95% interval), average profit and loss, profit factor, expectancy (with its interval) and per rupee risked, average profit over average loss, maximum drawdown, longest losing run, largest loss, costs and net result. The same by strategy, and by the day's conditions:

| Condition | Definition |
|---|---|
| Trending / sideways / mixed | open to close at least half the day's range and range at least 0.5% / at most a quarter / otherwise |
| High / normal / low volatility | India VIX at the first reading, 18 or more / between / 13 or less; without VIX, day range 1.2% or more / 0.6% or less |
| Gap up / down | open at least 0.25% above / below the previous close |
| Expiry | a NIFTY weekly or monthly expiry day |

Conditions are worked out after the day and only group results. No decision reads them. The report also gives how often the direction reading was right and the move stayed within the expected range.

**Below 30 completed trades no statistic is shown and no statement is made** about real data. Above that, the verdict says only whether the 95% interval of the average trade is above zero, below zero or neither.

## Rule study and walk-forward

The direction rule and the range rule of the advice were chosen by judgement, not measured. The study replays the advice with and without them **at the paper limit**, because at a small real limit the advice rarely trades and there would be nothing to compare. No limit of yours changes.

Walk-forward picks the variant with the best average over the training days, then judges it only on the days that follow. With too few trades to compare, the configured rules stay. Picking the best row of the full-period table afterwards is overfitting; only the out-of-sample line is evidence.

## Which days count

A day is left out, with the reason, when its recording starts after 10:00 or ends before 15:25 (`--include-incomplete` keeps it). Scheduled events are applied only when `config/market/events.json` lists them.

## Limits of this test

* It needs days recorded by this program. Historical option bid and ask are not available free, so nothing earlier can be tested.
* Record every trading day. A sample of only the days that looked interesting is biased.
* Positions are checked every five minutes, as in live paper. A stop is not watched between checks.
* Fills assume the quoted price is still there when the order arrives.
* The intervals treat trades as independent. Trades in the same week are not quite.
* The thresholds and weights have not been fitted or validated. Past results do not predict future results.
* Days recorded before India VIX and the future were captured cannot be traded by the advice rules; the report says so.

For a replay that enters only the tickets you approve, use `tools/backtest.py` ([END_TO_END.md](END_TO_END.md)).
