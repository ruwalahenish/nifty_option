# Known limitations

As of 2026-12-08.

## Evidence

- **Nothing has been shown to be profitable, or accurate.** One complete recorded day exists. No paper session has been counted yet.
- The direction weights, the scorecard points, the selector thresholds and the range and strike rules were chosen by judgement and have not been fitted or tested out of sample.
- No probability of profit is shown, because none is validated.
- No TRADE recommendation has yet appeared on real data. The trade table has been checked on synthetic data only.
- Backtests need chains recorded by this system; there is no historical bid and ask to buy for free.

## Your limits

- At ₹1,000 risk per trade (1% of ₹1,00,000) nothing fitted in the two days measured ([MASTER_PLAN.md](MASTER_PLAN.md) section 0.1). Expect NO TRADE on most days, possibly on all of them.
- The advice counts the **simulated** advice book as your trading. It does not know your account, your orders or your own losses.
- Broker margin is not calculated. Check your broker's margin calculator.

## Data

- Quotes are polled every 5 seconds; the option-chain answer carries no exchange timestamp, so freshness is inferred from whether the feed changes.
- IV and previous open interest are sometimes missing from the vendor.
- GIFT NIFTY updates slowly and Nikkei and Hang Seng are delayed: pre-market indication only.
- There is no economic calendar feed. Events are only what you enter.
- Open-interest changes show positions, not who is buying or selling.

## Simulation

- Fills assume one lot trades at the quoted price plus the configured slippage. Real fills can be worse, or not happen.
- Decisions and exits happen once every 5 minutes. A stop can be passed by more than its level before it acts.
- If the program, computer or connection stops, open paper positions are not managed.
- "Missed opportunity" can only be seen where the shadow book traded.

## Scope

- NIFTY weekly options, intraday. Bull put spread, bear call spread, iron condor or no trade.
- No order placement of any kind, by design.
- One user. The dashboard has no accounts or roles.
- Tested on Windows with Python 3.13 and 3.14. Python 3.8 syntax is checked, but the tests have not been run on a 3.8 interpreter.
- The 2027 NSE calendar is missing: the runner stops working from 28 Dec 2026 until it is added.
