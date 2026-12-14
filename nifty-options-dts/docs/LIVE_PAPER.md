# Live paper trading with a dashboard

PAPER only. Real Upstox quotes (read-only token), SIMULATED fills, nothing is ever sent to a broker, and the dashboard cannot
approve or change anything. Not financial advice.

**Entry mode.** `live_run` defaults to `--entry-mode auto`: a setup that passes every rule and fits the risk limits is entered
as a paper trade without asking you, and exits are automatic. Use `--entry-mode manual` to make every entry wait for your
"yes" (described below). The main `nifty_core.cli` tools still have no automatic approval and no flag for one.

## Two books: advice and the paper shadow book

| | Advice card | Paper shadow book |
|---|---|---|
| Answers | would I trade this with my money? | what happens if the rules are followed often enough to learn from? |
| Limits from | `my_advice_config.json` (`--advice-config`, `none` to hide) | `--config`, for example `my_real_config.json` |
| Risk per trade / daily / weekly | INR 2,500 / no limit / no limit (practice mode) | INR 2,500 / no limit / no limit (practice mode) |
| Enters anything | never | simulated paper fills only |

**Practice mode (from 2026-12-14).** To measure how much these rules lose before choosing limits, both files have
`max_daily_loss_pct` and `max_weekly_loss_pct` at 100 and `max_trades_per_day` at 20. The risk per trade and the one-lot
limit are unchanged, and the page says it is in practice mode. **Put the limits back before any real money.** They were:

| | `max_daily_loss_pct` | `max_weekly_loss_pct` | `max_trades_per_day` |
|---|---|---|---|
| `my_advice_config.json` | 2.5 | 3.0 | 2 |
| `my_real_config.json` | 2.0 | 3.0 | 2 |

The advice is TRADE, WAIT or NO TRADE. When nothing fits, it says how much risk the cheapest qualifying structure needed;
the limit is never raised to make a trade fit. Prices are executable ones (sell at the bid, buy at the ask) and are marked
expired after `data_stale_after_seconds` (60 s). The daily loss, weekly loss, trade count and one-lot limits are applied to
the advice book as if its trades were yours. It does not know about trades you place yourself, so it cannot apply your own
losses. The shadow book's weekly loss is read from this week's `live_*.jsonl` journals.

Broker margin is not modelled. Check your broker's margin calculator before acting on anything.

## Expected range

Three estimates are shown side by side and never averaged. They are sizes of ordinary movement either side of spot, not a
forecast of direction and not a probability.

| Estimate | One-day figure |
|---|---|
| India VIX | spot x VIX/100 x sqrt(1/252) |
| At-the-money straddle | call plus put mid price, divided by sqrt(sessions to expiry, today included). The division is an assumption |
| 14-day ATR | Wilder's average true range of past daily candles. A high-to-low figure |

| Range | Points either side of spot |
|---|---|
| Base | the VIX figure |
| Conservative | the smaller of base and ATR14/2 |
| Wide | the larger of 2 x base and ATR14 |

An estimate with a missing or old input shows as not available, with the reason. VIX and the future must be at most 300 s
old, and the daily candles must end on the previous session.

**Short strikes outside the range.** In the `advisory` profile the **advice** only offers a structure whose short strikes
are at least the base figure from spot; without a current VIX it says NO TRADE. The **paper book** does not apply the rule;
each of its decisions records `short_strikes_outside_range`, so the rule can be judged on results. Both are settings in
`config/profiles/advisory/profile.json`.

What it costs, on very little data (price, liquidity and risk rules only, market conditions ignored):

| Recorded data | Credit spreads | Iron condor, worst case of the cheapest |
|---|---|---|
| 5 and 6 November 2026, 2 to 4 days to expiry | outside the range: none passed in 92 checks | INR 2,039 to 2,481 (inside: 1,202 to 1,650) |
| 8 December 2026 at 12:00, 7 days to expiry | bull put none, bear call from INR 2,248 | about INR 1,750 (inside: about 1,140) |

## Option chain analysis

The "Option chain analysis" section describes the expiry in play. It blocks and selects nothing: the entry rules are unchanged
by it, and each journaled advice keeps a short summary (put-call ratios, zones, at-the-money IV).

| Figure | How it is worked out |
|---|---|
| Resistance zones | the two strikes at or above spot with the most call open interest |
| Support zones | the two strikes at or below spot with the most put open interest |
| OI added, unwound | against the previous day's close, as the data service reports it |
| IV change | against the first snapshot of today at or after 09:20; if you start the runner later, since it started (the time is shown) |
| Put-call ratio | put divided by call, once for open interest and once for volume |
| Implied forward | at-the-money strike plus call mid minus put mid |
| `*` beside a bid / ask | the quote fails the selector's own spread, volume, open-interest or quoted-size limit |

- Open interest does not say who bought and who sold. It is not evidence of direction on its own.
- A price beyond the largest wall is called a *possible* breakout or breakdown only if open interest there is falling.
- Totals and zones cover only the recorded strikes (about 1,000 points either side). When the largest wall sits on the last
  of them, the page says there may be more beyond it.
- Call and put IV at one strike can differ because the service's pricing basis differs from the market's forward. On
  8 December 2026 at 12:16 it showed 15.50 and 12.65 at 26050; priced off the implied forward both were about 13.9.

## Market direction

Five levels: strong bullish, bullish, neutral, bearish, strong bearish, or unavailable when less than half of the evidence
can be judged. Each factor votes +1, -1 or 0; the score is the weighted average of the factors that could be judged. It
counts agreeing evidence. **It is not a probability, and the thresholds and weights are not validated on market data.**
They are in `config/direction_thresholds.json`.

| Factor | Weight | Bullish when (bearish is the mirror) |
|---|---|---|
| Gap, or GIFT NIFTY before the open | 1 | 0.3% or more above the previous close |
| Global markets (S&P 500, US Tech 100, Dow, Nikkei, Hang Seng) | 1 | average up 0.5% or more and most of them up |
| Previous day | 1 | closed up, in the top third of its range |
| Previous day's high and low | 2 | spot above the previous high |
| Future against its day VWAP | 3 | 0.05% or more above it |
| EMA 20 of today's 5-minute closes | 2 | last close above it and the EMA up 0.02% or more over 3 candles (needs 23 candles: first judged at 11:10) |
| Opening 30-minute range | 3 | a 5-minute **close** above it by 0.03%, on volume 1.2 times the earlier bars, not already failed |
| Highs and lows of the last three 15-minute bars | 3 | both rising |
| Today's trend (the selector and regime classifiers) | 3 | either reads bullish and neither bearish |
| Future volume | 2 | last 15 minutes 1.2 times the day's average, price up |
| Future premium against yesterday's | 1 | wider by 0.1% of spot |
| Largest open-interest strikes | 1 | spot above the call wall while it unwinds |
| Open-interest additions | 1 | puts added 1.5 times calls |
| Put-call ratio (open interest) | 1 | above 1.2 |

- The three open-interest factors count only when price is on the same side of today's open.
- **Opening range.** One length everywhere (30 minutes, 6 candles: direction, selector levels and the intraday setup). A wick, a
  close inside the buffer, a close beyond both edges (a whipsaw), a breakout that came back inside, or a breakout without
  volume votes 0. A retest is an entry-timing rule of the `intraday` profile, not part of this reading. The index has no
  volume, so volume is the NIFTY future's. The baseline is the mean of the earlier bars of the same day, which the heavy
  opening bars inflate: a known weakness (see `AUDIT_2026-12-09.md`, AUD-07).
- **EMA 20** is computed from today's candles only (seeded with the average of the first 20), so it starts at the 20th candle
  and is judged from the 23rd. The previous session's candles are not used.
- **VWAP crossings.** If the future's close changed side of its running VWAP 3 or more times in the last 12 bars, a bullish or
  bearish reading is capped at "not strong" with confidence LOW, and a caution says so. This is the "choppy day" check.
- Before 09:30 the reading is provisional with confidence LOW. "Strong" also needs two of today's price factors to agree,
  so a gap alone never produces it.
- India VIX, IV changes and scheduled events are shown as cautions: they say how large moves may be, not which way.
- **News is tagged, never scored.** Headlines (largest index stocks only; the vendor has no index feed) are fetched every ten
  minutes and tagged by keyword (`config/news_rules.json`) with their age and whether they came out before, during or after
  the session. A HIGH-importance headline in the last 30 minutes keeps the advice at NO TRADE until it is older; nothing
  reads a headline as bullish or bearish. The event's own time is not sent, and it may already be in the price. FII / DII
  activity is shown, not scored.

**What it changes.** In the `advisory` profile (`advice_direction_must_agree`), advice is NO TRADE when a bull put goes
against a bearish reading, a bear call against a bullish one, a condor against a strong reading, a credit spread when the
future's VWAP and the EMA 20 are both against it, a condor after a confirmed opening-range breakout, or when the direction
is unavailable. It can only block a trade, never create one. The paper shadow book is not blocked; each of its decisions
records the direction and `direction_agrees`, so the rule can be judged on evidence later.

## Scorecard

Under the advice card, the credit spread and the iron condor are each scored on nine factors (directional alignment,
technical confirmation, option chain, expected range, IV and premium, liquidity, risk and reward, event risk, data
quality): 2, 1, 0 or not judged. Each strategy is also marked ACCEPTED, WAITING or REJECTED, with the reasons. The
score explains a setup. It is not a probability of winning and it decides nothing.

## The exact trade

A recommendation lists every leg with its action, strike, expiry and quantity (lot size from the contract data times lots), and three prices that are never mixed:

| Price | Meaning |
|---|---|
| Bid seen, ask seen | what the chain showed at the decision time |
| Limit price | the order to place: sell at the bid, buy at the ask. Never the last traded price |
| Expected fill | the limit price with the configured slippage against you |

Bought legs are listed first. Maximum loss, maximum profit and reward to risk are after transaction costs and slippage. Stop and target are what it costs to buy the **whole position** back, because a stop on one leg could close the bought leg and leave a naked short. No probability of profit is shown: none has been validated. A recommendation whose trade table cannot be built is shown as not usable.

The same analysis in five fixed sections (market, strategy, legs, risk and reward, decision) is at `http://127.0.0.1:8765/api/analysis/today`.

## The advice book

A second simulated book follows the recommendations at your real limits, with the same entry confirmation, direction rule, range rule, daily and weekly loss limits and exits. It enters by itself, in `trader/journal/advicebook_<date>.jsonl`, so the advice can be judged apart from the paper shadow book. It is not your account: no order is placed anywhere.

The advice card obeys this book's use of your limits. While it holds a position, after its second trade of the day, or once the day's or week's loss limit leaves no room, the card says NO TRADE and why, **even if you did not take the earlier trade**.

## Daily history and your own fills

When the runner stops it saves one row for the day in `trader/history/`:

| In the row | How it is decided |
|---|---|
| Reading | the first live direction at or after 09:45, fixed in advance so a day cannot be scored with its best reading |
| Direction | right or wrong against the close; a move within `flat_day_pct` (0.25%) of the reading's price counts as flat |
| Range | which expected-range band held the largest move from the reading's price |
| Recommendation | strategy, strikes, limit prices, maximum loss and reasons, or why there was none |
| Both books | their simulated trades and net result |
| Refused entries | shadow-book trades made while the advice said no, with what they made or lost |

A day whose recording ends before 15:25 is saved but not judged.

```
python -m tools.history show                  # every day, with counts
python -m tools.history build --date 2026-12-08   # work a day out again
python -m tools.history fill --side SELL --strike 26000 --type PE --expiry 2026-12-15 --price 54.5 --quantity 65
python -m tools.history void 3                # cancel fill number 3; nothing is deleted
```

If you trade, record your fills: they are the only actual prices the system can know. A profit is stated for them only when every contract was bought and sold in equal quantity on that day, after estimated costs. The saved days are also at `/api/history`. Replays are not added to the history.

## Paper reports

When the runner stops it also writes `trader/reports/daily_<date>.txt` and `weekly_<monday>.txt`. The weekly one is on the dashboard at `/report`.

```bash
python -m tools.report daily --date 2026-12-09
python -m tools.report weekly
python -m tools.report analysis --at 10:30     # the five-section analysis as recorded
```

| In a report | Meaning |
|---|---|
| Counts as a paper session | candles reach the close, first check by 10:00, last at or after 15:15, and at least 80% of the 67 checks from 09:45 to 15:15 had usable data. Target: 30 sessions, better 60 |
| Range | predicted at the 09:45 reading, beside what the day then did |
| False signal | a recommendation the advice book followed to a loss, or a wrong direction reading |
| Missed opportunity | the shadow book gained on an entry made while the advice said no |
| Loss avoided | it lost on one |
| Assumptions | slippage and risk per trade each book ran with |

Positions closed because the runner stopped are not judged. No performance statement is made below 30 advice-book trades.

## Pre-market report

```
python -m nifty_live.premarket
```

Run it before 09:15. It prints GIFT NIFTY, India VIX, global indices, the previous day, FII / DII, headlines for the largest
index stocks, today's events and a provisional direction, and saves `data/recordings/<date>/premarket.json`. A snapshot
taken before the open is not overwritten later. If you do not run it, the live runner takes one when it starts. FII / DII
amounts are read as rupees crore from their size; the service's documentation says INR.

## Post-market report

```
python -m nifty_live.premarket --after-close
```

Run it after 15:40. It prints the closing India VIX and GIFT NIFTY, today's FII / DII figures (published after the close;
it says so when they are not out yet), headlines since the close and the next trading day's events, and saves
`data/recordings/<date>/postmarket.json`. It refuses before the close. It describes; it does not forecast.

## Before the first run of a week: scheduled events

No new entry (either book) and no TRADE advice is made on a day the events calendar has not been reviewed for.

```
python -m tools.events status
python -m tools.events add YYYY-MM-DD "RBI policy" --impact HIGH
python -m tools.events reviewed-through YYYY-MM-DD     # you have entered every event up to this date
```

## Is the data current?

The option chain has no timestamp of its own. A new entry is decided only when the NIFTY future's last trade (the exchange's
clock) is within 60 s of this computer's clock and the chain has changed within 60 s. Otherwise the slot is skipped with the
reason, and unchanged quotes are dated by when they were first seen. Keep the computer's clock synchronised.

## What is recorded

`data/recordings/<date>/`: `chain.csv` (quotes, plus IV, greeks, previous OI and instrument key), `candles.csv`,
`context.csv` (NIFTY, India VIX, near future, GIFT NIFTY, S&P 500, US Tech 100, Dow, Nikkei, Hang Seng, written when they
change) and `daily.csv` (120 days of NIFTY and VIX). VIX, the future and the daily candles feed the expected range. The
global indices are recorded for later analysis and do not yet affect anything.

## Start it (market hours, Mon-Fri 09:15-15:40 IST)

```
$env:UPSTOX_ANALYTICS_TOKEN = "..."          # an Analytics token: it cannot trade
python -m nifty_live.live_run --config my_real_config.json --dashboard
```

Open **http://127.0.0.1:8765/live**. `my_real_config.json` is a copy of `config/config.example.json` with
`"data_mode": "real_readonly"` (see `REAL_DATA.md`). Do not run `nifty_live.recorder` at the same time: `live_run` records the
same files (`data/recordings/<date>/chain.csv`, `candles.csv`) itself, so you can still replay the day afterwards with
`run-day`.

Without `--dashboard`, run `python tools/dashboard.py` in a second terminal instead; it reads the same state file.

## How live it is

- `live_run` polls Upstox every **5 s** by default (`--interval`, minimum 5 s). Each poll refreshes the spot, the option quotes,
  the unrealised P&L and the open-position marks. Snapshots are kept in memory, so fast polling stays cheap; every snapshot is
  still written to `data/recordings/<date>/chain.csv` for a later replay (about 30 MB a day at 5 s; the disk of a free Render
  instance is not persistent). Decisions and exits are still made once per 5-minute slot, whatever the poll rate.
- The page re-fetches its content **every second** and swaps it in place: no reload, no flicker, and the "last data written N s
  ago" figure and the green dot keep moving. The dot turns red (and a banner appears) if the runner stops writing or the
  dashboard server cannot be reached. With scripts turned off it falls back to a plain 3-second reload.
- The one script on the page only does a `GET` of the page fragment; there are still no forms, buttons or inputs.
- Quotes and candles come from Upstox REST polling, not a streaming feed, so "live" means as fresh as the last poll.

## What the Live page shows

With the advisory profile and your limits file, the page starts in plain words: **what to do now** (do nothing, wait, the
suggested trade, or the practice trade that is open), what the trade needs from NIFTY, today's practice trades from the
advice book, and the meaning of the option words used. Under "do nothing" or "wait" a **Waiting for** line says what would
have to change, taken from the rule that stopped the last check. A **Skipped trades** table shows what the trades the
advice refused would have done, grouped by the rule; it is worked out when the runner stops, or with
`python -m tools.scoreboard`. Everything else is folded under **Show advanced details**, which
holds seven sections in this order:

| Section | Shows |
|---|---|
| Strategy suggestion: right now | what to take now (or no trade), each strategy marked TAKE, WAIT or NO with the reason, and every leg of a trade. A trade's prices are usable for 60 seconds, then the card reads EXPIRED. Nothing is offered once they expire, when the market is shut, or when checks have stopped |
| Market today | NIFTY and its change, India VIX, whether the market is open, GIFT NIFTY (with the time it was collected), the future's VWAP, and the market condition |
| Market direction | the reading and its evidence |
| Expected range | a chart of the three ranges with the price now and the nearest open-interest support and resistance (hover to read a band), then the figures |
| Option chain analysis | open interest, changes, volume, IV, bid / ask, zones |
| Risk | your limits, how much is used, and whether the current setup fits |
| History | the last saved days; `/history` shows every day with reasons and prices |

The paper shadow book follows below them.

### Risk calculator

`http://127.0.0.1:8765/risk` takes capital, risk percentage and number of lots, and shows the permissible risk, maximum loss per lot, permitted lots, maximum profit and loss, transaction costs and whether the budget is exceeded. It sizes the current recommendation, or a spread or iron condor you type in. It can only be stricter than your limits: entering a larger percentage does not raise them, and an uncovered short cannot be priced. With no live session that day it reads `my_advice_config.json` and says that today's losses are unknown.

| Block | Meaning |
|---|---|
| NIFTY spot, quote age | latest recorded snapshot and how old it is |
| NIFTY chart | the day's price, every live tick, with the opening range, the long/short trigger levels and the day average drawn as lines (intraday profile) |
| Market direction | the five-level reading, its evidence, cautions, what would invalidate it, and the pre-market snapshot |
| Option chain analysis | open interest, its change, volume, IV, bid / ask and zones; see "Option chain analysis" above |
| Option chain | the 5 strikes either side of the money for the expiry in play: last, bid and ask for calls and puts, the at-the-money row in bold, and BUY / SELL marks on the legs of an open paper position |
| Day P&L / Unrealised / Realised | **unrealised** is shown from the first poll after an entry, refreshed every poll (default 5 s). It is a simulated mark to liquidation: long leg at bid minus slippage, short leg at ask plus slippage, minus the actual entry costs and estimated exit costs. It is labelled "not evidence of profitability". |
| Open paper position | both legs: paper entry price, current bid/ask, exit mark, per-leg P&L, and a gauge between the stop level and the profit-target level (from `config/position_thresholds.json`) |
| Ticket waiting for your reply | the exact ticket and the one command that approves it |
| Latest decision, events, closed trades, P&L curve | what the engines decided and why, and what happened since the start |

If the runner stops writing for two minutes the page says **NOT UPDATING** and shows the last known state. If a quote is
missing, stale or one-sided the mark shows "unavailable" with the reason; a price is never invented.

## Entry rules: profiles

`live_run` defaults to `--profile advisory`: the strategy selector reads the market and picks a bull put spread, a bear call
spread or an iron condor, or no trade. `--profile adaptive` uses the same rules and also offers debit spreads and the iron
butterfly (see [STRATEGY_SELECTOR.md](STRATEGY_SELECTOR.md), section 7). The Live page shows how each strategy was judged and
what failed. `--profile intraday` keeps the single opening-range breakout setup entered on a retest
(`INTRADAY_PLAYBOOK.md`); the older `--profile human` (vote-based trend, below) and `--profile default` (strict) are still available.

### The page, top to bottom

A sticky **top bar** keeps the readiness status, data freshness and in-page navigation in view. **Overview** is the readiness status
with the next action in one sentence, a progress stepper (market signal, confirmation, risk check, executed), the key facts and the
day's numbers. Then the **open position** (or a ticket waiting for your yes), **what the system is waiting for** (the checklist beside
the expected entry), **the strategies**, the **decision history**, and **market and activity** (chart, option chain, closed trades,
events; the last three fold away). Every status is a word plus an icon, never colour alone. The page works on a phone, follows your
light or dark setting, and needs no internet. It refreshes every second and keeps any section you opened as you left it.

### Trade Readiness (adaptive profile)

Under *Latest decision* the Live page shows **Trade Readiness**: the status, the market regime, the strategy being evaluated, its
direction, the next action in plain language, the checklist, the expected entry (or ENTRY NOT AVAILABLE and why), the strategies
side by side, and below it the **Decision history** of the day. See [STRATEGY_SELECTOR.md](STRATEGY_SELECTOR.md), section 8. The same
data is available as JSON at `/api/trade-readiness` and `/api/decision-history`.

### The "human" profile

The original thresholds were deliberately strict (a trend needed 60 minutes of candles and a 0.30% move from the open, with
every filter passing), so on most days nothing qualified. `--profile human` (`config/profiles/human/`) reads the tape the way a discretionary
trader does. Use `--profile default` for the strict reference rules (the replay tools and tests use those unless you pass
`--profile`).

| Rule | strict (default files) | human |
|---|---|---|
| Candles before a direction is called | 12 (10:15) | 9 (10:00) |
| Move from the open that counts as direction | 0.30% | 0.15% |
| Day-range zones (bull above / bear below) | 65% / 35% | 60% / 40% |
| Momentum / structure windows | 4 of last 6 / 12 candles | 3 of last 5 / 9 candles |
| "Too volatile" brakes (one bar / stdev) | 0.50% / 0.10% | 0.80% / 0.15% |
| Spread widths tried | 100, 150 | 50, 100, 150 |
| Long strike out of the money | 0-1 steps | 0-2 steps |
| Option liquidity (bid-ask / volume / OI) | 3% / 5,000 / 20,000 | 5% / 2,000 / 10,000 |

To start entries at 10:00, set `"entry_window_start_ist": "10:00"` in your config (the human profile classifies from then).

Unchanged, in every profile: still 3 of 4 evidence items agreeing with none against, no trade on sideways / high-volatility /
no-data days, no trade around HIGH-impact events, fresh two-sided quotes, debit at most 65% of the width, the per-trade risk
limit (1% of capital), the daily loss limit, 2 trades a day, exits, the kill switch, paper only, and your "yes" for every entry.

**Sized to the budget.** The strategy ranks the spreads that pass (lowest bid-ask friction first). The pipeline now offers them
to the risk gate in that order and takes the first one that fits the per-trade limit, instead of giving up when the
top-ranked (usually the widest) is too big. The journal records which higher-ranked spreads were passed over.

## How a trade happens

In **auto** mode (default) steps 2-4 are skipped: the ticket is journaled, an `APPROVAL` record with `source`
`auto_paper_entry` (and no human reply) is written, and the paper entry follows at once. Everything else below is the same:
the strategy rules, the per-trade and daily risk limits, 2 trades a day, one position at a time, the kill switch (create
`trader/KILL` to stop new entries; open positions are still managed and closed) and the simulated fill checks. Manual mode:

1. Every five minutes (slots from 10:15 to the close, as in a replay) the pipeline runs: regime, strategy, risk gate.
2. If a candidate passes, a **ticket** appears on the page and in the runner's terminal, with its 16-character fingerprint.
3. You approve that exact order in another terminal:
   `python -m nifty_live.live_run answer FINGERPRINT yes`
   Your reply is recorded word for word. Only a reply that starts with "yes" and matches the ticket counts (same rules as
   `--answer` in `run-day`).
4. The reply is applied within a second, but only while the approval is fresh: `data_stale_after_seconds` (60 by default)
   after the ticket was made. A late reply is refused (`APPROVAL_STALE`) and an unanswered ticket is released. Nothing is
   ever entered automatically.
5. After entry the position is managed at each slot with the same exit rules as a replay (stop, target, regime change, data
   safety, flat-by 15:15). The `KILL` file in `trader/` still blocks new entries.

## Differences from a replay, on purpose

- Decisions and exits happen once per slot, at the real time the slot is processed. Between slots only the display refreshes,
  so a stop level can be crossed on screen a few minutes before the exit happens.
- A ticket waits at most one approval window. In a replay it is answered at its own decision time.
- Journal: `trader/journal/live_<date>.jsonl`, same hash chain and `report`/`verify-journal` tools. New record kind `MARK`
  (unrealised P&L at each slot while a position is open) and follow-up `DECISION` records (`ENTERED`, `DECLINED`,
  `ENTRY_NOT_FILLED`, `TICKET_EXPIRED`) that resolve a ticket.
- The journal report still hides realised statistics until 30 completed real paper trades; the Live page is a live view, not
  a performance statement.

## Limits to know

- **Restarting is safe, but a position left open is not resumed.** If `live_run` stops (Ctrl+C, a crash, a closed laptop, a
  killed process) while a paper position is open, nothing manages it. When you start `live_run` again the same day it reads
  today's journal, closes that position **administratively** at its last recorded mark (or at minus its entry costs if no
  mark was recorded), journals it as an `EXIT` with reason `RUNNER_STOPPED` and `administrative: true` (not a simulated exit
  fill), and carries every earlier trade of the day into the risk ledger. So the 2-trades-a-day and daily-loss limits and the
  "this spread was already traded" check continue; restarting cannot reset them. The Live page lists such trades with their
  reason. Do not run two sessions at once on the same journal.
- **A network or service fault does not end the session.** The runner keeps trying, every 30 s after 10 failures in a
  row, and takes no new entry while the data is old. An open paper position cannot be marked or closed on fresh prices
  until the data returns. A refused token (HTTP 401 or 403) still stops it.
- Polling is REST every 30 s, not a websocket stream. Sparse or missing snapshots make quotes stale and the mark unavailable.
- Real quotes can be wider and thinner than the fill model assumes; fills here are optimistic about size.

## Preview without the market

```
python -m nifty_live.live_run --replay data/recordings/2026-11-05 --config my_real_config.json --dashboard --speed 1
python -m nifty_live.live_run --replay bullish_trend --dashboard          # synthetic fixture, fixture-mode config
```

A replay uses a simulated clock (the page says so), writes its own `liveview_*.jsonl` journal, and takes your reply the same
way (`answer`). The synthetic fixtures only have four chain snapshots a day, so the mark is blank between them; use a real
recording to see it move. With the default fixture config the risk gate usually blocks the fixture candidates; the tests use a
larger virtual capital.
