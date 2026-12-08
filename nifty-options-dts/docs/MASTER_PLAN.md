# NIFTY Options Intelligence: analysis and implementation plan

Status, 2026-12-08: **M0 to M10 are implemented** (see section 9). What remains is collecting 30 to 60 paper sessions. Sections 0 to 4 describe the system as it was before that work.

Decisions (section 11, recommendations accepted): strict real limit with a separate paper shadow book at ₹2,500 per trade; only bull put, bear call, iron condor and No Trade; runs on your own computer. Capital was not given: ₹1,00,000 is used, editable in `my_advice_config.json`.

This extends [PLAN.md](../PLAN.md). The existing safety decisions (paper only, no order path, no naked shorts, worst case including costs as the risk gate) stay as they are.

## 0. Findings to read first

### 0.1 Your risk limits leave almost no tradable setup

Measured with the project's own cost engine on the recorded chains of 2026-11-05 and 2026-11-06: 45 five-minute slots a day (09:45 to 13:30), expiry 2026-11-09, lot 65, 0.5 point slippage per leg. Worst case means maximum loss plus costs plus slippage for one lot. Short strikes at least 0.25% from spot for spreads and 0.35% for condors, widths 50 or 100.

| Structure | Cheapest worst case, median slot | Slots under ₹1,000 | under ₹1,500 | under ₹2,500 |
|---|---|---|---|---|
| Bull put spread | ₹2,241 to ₹2,282 | 0 of 90 | 0 of 90 | 90 of 90 |
| Bear call spread | ₹2,199 to ₹2,213 | 0 of 90 | 0 of 90 | 90 of 90 |
| Iron condor | ₹1,315 to ₹1,437 | 0 of 90 | 52 of 90 | 90 of 90 |

- 1% of ₹50,000 to ₹1,00,000 is ₹500 to ₹1,000. **Nothing fitted, in any slot.**
- 50 points is the smallest strike gap, so the width cannot be narrowed further.
- These figures are optimistic: they skip the selector's market conditions. Placing short strikes further out (for example outside the expected range) collects less credit and **raises** the worst case per lot.
- This is two days of one expiry. It shows the order of magnitude, not a long-run frequency.
- Broker margin for a hedged short position is **not modelled**. Check your broker's margin calculator; ₹50,000 may not be enough to hold one condor.

### 0.2 Defects that affect safety or data accuracy

| # | Defect | Where | Effect |
|---|---|---|---|
| D1 | No 2027 trading calendar | `config/market/nse_calendar.json` | From **2026-12-28** the live runner refuses to run: the expiry it picks that day is 2027-01-05. NSE's 2027 circular did not turn up in a search on 2026-12-08. **Still open** |
| D2 | Live mode passes an empty event list | `nifty_live/live_run.py`, `build_live_scenario` | The high-impact-event block can never fire live (RBI policy, Budget and so on) |
| D3 | Quote timestamps are this computer's poll time | `nifty_live/live_run.py`, `chain_doc` | The 60 s staleness check cannot detect frozen data from the vendor. The Upstox chain endpoint sends no timestamp |
| D4 | Recorder stops at 15:30 | `nifty_live/recorder.py`, `CLOSE` | The contract file says F&O closes at 15:40 from 2026-08-03. The last 10 minutes are not recorded. Entries and the 15:15 flat-by are unaffected |
| D5 | README describes an older system | `README.md` | It says debit spreads only, no credential, real data blocked |

### 0.3 There is no performance evidence yet

On this machine there are two partial recorded days (2026-11-05 and 06) and none later. The live journals hold one paper entry, which was closed administratively when the runner restarted. Nothing can be said about profitability either way.

## 1. Existing architecture

Python 3.8+, standard library only, about 11,000 lines of source. 1,038 tests pass (run on 2026-12-08, Python 3.13.5).

```
Upstox (GET only: option chain, 5-min index candles)
   └─ nifty_live: upstox_reader → recorder (CSV) → candle_guard → live_run
        └─ nifty_core
             data (read-only provider) → regime → selector (4 strategies or NO TRADE)
             → risk (APPROVED / BLOCKED) → execution (simulated) → positions → journal (JSONL, hash chain)
        └─ tools: dashboard (GET-only, server-rendered HTML and SVG), backtest (replay), csv_to_scenario
```

| Area | Today |
|---|---|
| Frontend | Server-rendered pages: journal list, journal detail, live page. No framework |
| Backend | In-process Python; `http.server`; two JSON endpoints (`/api/trade-readiness`, `/api/decision-history`) |
| Database | None. Append-only JSONL journals, a state file, CSV recordings |
| Auth | Loopback only by default; Basic auth required for any other bind address |
| Scheduling | `nifty_live/serve.py` starts the runner in market hours |
| Configuration | Versioned JSON with source and verification date; one environment token, `UPSTOX_ANALYTICS_TOKEN` |
| Deployment | `render.yaml`, free plan |
| Tests | unit, integration, safety (network tripwire, no order path, standard library only) |

## 2. Inventory and classification

| Module | Does | Class |
|---|---|---|
| `guards/` | Paper-only guard, kill switch, forbidden identifiers | KEEP |
| `instruments/`, `legs.py`, `selector/structures.py` | Validated spreads and condors; sell at bid, buy at ask; wing coverage | KEEP, REUSE |
| `costs/` | Brokerage, STT, exchange, GST, SEBI, stamp duty, dated | KEEP, REUSE |
| `contracts.py`, `versioned.py`, `market/` | Lot size, tick, expiry, session, holidays | KEEP (add 2027 data) |
| `execution/`, `positions/`, `approval.py` | Simulated fills, stop, target, flat-by | KEEP |
| `journal/` | Hash-chained records and reports | KEEP; MODIFY report metrics |
| `risk/` | Per-trade and daily limits, trade count, no averaging | MODIFY (weekly limit) |
| `config.py` | Validated settings | MODIFY (optional weekly-limit key) |
| `selector/engine.py` | Required conditions plus weighted confirmations | MODIFY (strategy set, new inputs, factor scores) |
| `selector/analysis.py` | Trend, volatility, momentum, support, resistance | REUSE |
| `selector/readiness.py`, `exits.py` | Readiness view, history, level-based exits | REUSE |
| `regime/` | Data gates, volatility brake, direction votes | KEEP |
| `strategy/`, `intraday/` | Debit spreads, breakout playbook, other profiles | KEEP (not offered in the new profile) |
| `data/` | Provider interface, models, validation | MODIFY (IV, previous OI, market context) |
| `nifty_live/` | Reader, recorder, runner | MODIFY (D2, D3, D4, new endpoints) |
| `tools/dashboard.py`, `live_ui.py`, `charts.py`, `ui_kit.py` | Pages and charts | MODIFY, REUSE |
| `tools/backtest.py` | Replays recorded days | MODIFY (metrics) |
| `pricing/black76.py`, fixtures | Synthetic test data | KEEP |
| `../day-trader-skill` | Read-only reference, checked by a test | KEEP |

**ADD:** ATR and VWAP; expected range; option-chain analysis; five-level direction; market context (VIX, futures, previous day, global); pre-market report; daily recommendation record; outcome tracking; risk calculator; weekly report; event file.

## 3. REMOVE

Only one item: the duplicated line `from nifty_live import candle_guard` in `nifty_live/live_run.py`. The second import has no effect; no dependency, API or data change.

Debit spreads and the iron butterfly are **not** removed. Other profiles, the CLI and many tests use them. The new `advisory` profile will not offer them.

## 4. Gap analysis

| Requirement | State | Missing or wrong |
|---|---|---|
| 1 Trading profile | Partial | Capital is ₹2,50,000, daily limit 2%, two extra strategies |
| 2 Pre-market data | Missing | All of it |
| 2 Live data | Partial | Have spot, LTP, bid/ask and size, OI, volume, 5-min candles. No futures, VIX, OI change, IV, VWAP, 15-min, ATR. See D3 |
| 3 Direction | Partial | Index candles only. No five levels, no direction score. The selector's "day average" is not VWAP |
| 4 Expected range | Missing | All three methods |
| 5 Option-chain analysis | Missing | OI and volume are used only as liquidity filters |
| 6 Strategy selection | Mostly done | Strategy set; D2 |
| 7 Executable prices | Mostly done | Freshness proof (D3); incomplete-recommendation state |
| 8 Risk | Partial | Weekly limit |
| 9 Scoring | Partial | Not broken into the nine factors |
| 10 Dashboard | Partial | No direction, range, VIX, risk calculator or analysis history |
| 11 Backtesting | Skeleton | No metrics, regimes breakdown or walk-forward; little data |
| 12 Paper trading | Mostly done | Range versus actual, false and missed signals, weekly report |
| 14 Daily output | Partial | Needs one fixed structured record |
| 15 Tests and docs | Strong | New areas; D5 |

Technical debt: two overlapping market classifiers (`regime` and `selector/analysis`); session times written twice (recorder constants and contract file). The new direction engine will consume both classifiers rather than add a third.

## 5. Market data

**Recommendation: stay with Upstox.** The existing read-only Analytics token is documented as free, valid one year, and unable to place orders. I did not price Zerodha Kite Connect or Dhan because Upstox covers the need.

| Data | Upstox source | Notes |
|---|---|---|
| IV, greeks, previous OI, PCR | `/v2/option/chain` (already called) | Fields are currently discarded. Users report occasional zero IV or null previous OI: treat as missing |
| Exchange timestamp, last trade time, depth | `/v2/market-quote/quotes` | Fixes D3: re-quote the chosen legs before showing a trade |
| India VIX | key `NSE_INDEX\|India VIX` | Quote and candles |
| NIFTY futures, volume | instrument master, quote and candles | Needed for premium and VWAP |
| Previous day, daily history | V3 historical candles | For ATR |
| GIFT NIFTY | `GLOBAL_INDEX\|SGX NIFTY` | Updates every 120 s: pre-market indication only |
| S&P, Nasdaq, Dow, Nikkei, Hang Seng | `GLOBAL_INDEX` keys `^GSPC`, `IXIX`, `^DJI`, `^N225`, `^HSI` | Verified. `IXIX` is US Tech 100, a stand-in for the Nasdaq. Nikkei and Hang Seng are 15 minutes delayed |
| FII / DII | `/v2/market/fii`, `/v2/market/dii` | From April 2026 |
| News | `/v2/news` | Past 7 days by instrument. Shown as headlines, not scored |
| Holidays | `/v2/market/holidays` | Cross-check against the NSE circular |
| Economic calendar | **none found** | A dated file that you maintain |

Limits and terms, from Upstox's documentation: 50 requests a second, 500 a minute, 2,000 per 30 minutes, per API (the 5 s poll is within this). Data may be stored and used for your own private analysis, backtests and paper trading. It may not be shown to other people, so the dashboard must stay private to you.

**Historical option data is the main limitation.** Expired-contract candles need the paid Upstox Plus plan (price not stated on the pages read), contain no bid/ask, and users report gaps. Realistic option backtesting therefore depends on chains recorded from now on.

Sources: [Analytics token](https://upstox.com/developer/api-documentation/analytics-token/), [option chain](https://upstox.com/developer/api-documentation/get-pc-option-chain), [full quote](https://upstox.com/developer/api-documentation/get-full-market-quote/), [rate limits](https://upstox.com/developer/api-documentation/rate-limiting/), [usage policy](https://upstox.com/developer/api-documentation/api-usage-policy/), [expired instruments](https://upstox.com/developer/api-documentation/expired-instruments).

## 6. Proposed changes

### 6.1 Architecture: no new stack

Keep Python, the standard library, server-rendered pages and JSONL. FastAPI, React, PostgreSQL, Pandas and TA-Lib would replace working, tested code for one user and one instrument, and would break the standard-library safety test. ATR and VWAP are a few lines each.

### 6.2 Backend (new packages under `nifty_core/`)

| Package | Content |
|---|---|
| `context/` | Immutable VIX, futures, previous-day, global and flow data, each with source and timestamp |
| `indicators/` | ATR 5/10/14 (daily), futures VWAP, 15-minute bars built from 5-minute |
| `ranges/` | Expected range |
| `chain/` | PCR, OI walls and changes, IV changes, liquidity map |
| `direction/` | Five levels, bullish, bearish and conflicting evidence, invalidation levels |
| `advisory/` | The single daily record (requirement 14) |

**Expected range (to approve).** Show the three methods separately and never average them. VIX move = spot × VIX/100 × √(1/252). The ATM straddle is the move to expiry; a one-day figure divides it by √(sessions left) and is labelled an assumption. Base = VIX move. Conservative = the smaller of base and ATR14/2. Wide = the larger of 2 × base and ATR14. Short strikes must lie outside the base range.

**Scores.** Direction and strategy scores count agreeing evidence. They are labelled "not a probability". No probability of profit is shown (including the vendor's `pop` field) until it is calibrated out of sample.

**Stops and targets** apply to the whole position's net value, not to single legs. A per-leg stop could close the protective leg and leave a naked short.

### 6.3 Data and storage

No database and no migration. Scenario schema version 2 adds optional context fields; version 1 files keep loading. The recorder adds columns (IV, greeks, previous OI, exchange time). New journal record kinds: `DAILY_ANALYSIS`, `DAY_OUTCOME`, `MANUAL_FILL`. Older journals stay valid.

### 6.4 API and command line

Add `GET /api/analysis/today`, `GET /api/history`, `GET /risk?capital=&risk_pct=&lots=` (computes only; it cannot change a limit). Add CLI commands `premarket`, `advise`, and `record-fill` for your actual execution prices. The dashboard stays GET-only. The two existing endpoints do not change.

### 6.5 Frontend

Extend the live page into the seven sections of requirement 10, reusing `ui_kit.py` and `charts.py`. Add a hover range chart in SVG.

## 7. Testing and regression

- The 1,038 existing tests stay green after every step.
- Hand-worked examples for ATR, VWAP, expected range, PCR and costs.
- Each of the four outcomes; stale, missing, zero-IV and crossed-quote data; lot size and expiry; daily and weekly limits; holiday and 2027 boundary.
- Recorded vendor responses as test inputs. No network in tests.
- Look-ahead tests for every new engine (appending later data must not change an earlier result).
- A step that updates the read-only path allow-list also updates its safety test.

## 8. Dependencies and possible breaking changes

- 2027 calendar depends on NSE publishing it.
- The new weekly-limit key is optional, so existing config files still load.
- Existing profiles keep their behaviour. `advisory` is new.
- Changing capital or limits changes the config fingerprint in journals, by design.
- Render's free plan does not keep files across restarts (my understanding; not re-checked today). Recordings and journals there would be lost.

## 9. Steps

Each step ends with the test run and a short report.

| Step | Scope | Needs |
|---|---|---|
| M0 | D1 to D5 and the duplicate import | **Done**, except the 2027 holiday data (a warning now shows) |
| M1 | Record the extra data (IV, previous OI, VIX, futures, timestamps) | **Done**. Not yet used in decisions |
| M2 | Limits, weekly loss, `advisory` profile, shadow book | **Done** |
| M3 | Indicators and expected range | **Done**. Changes from section 6: the short-strike rule applies to the advice only (the paper book records it); the scenario format stays version 1 with an optional `context` object. See [LIVE_PAPER.md](LIVE_PAPER.md) |
| M4 | Option-chain analysis | **Done**. Describes only; the selector starts using it in M5. See [LIVE_PAPER.md](LIVE_PAPER.md) |
| M5 | Direction engine, pre-market report, factor scores | **Done**. The direction can only block advice; the paper book records it. The scorecard decides nothing. See [LIVE_PAPER.md](LIVE_PAPER.md) |
| M6 | Daily record, exact trade table, outcome tracking | **Done**. Adds an advice book that follows the recommendations in simulation, `python -m tools.history`, and two read-only endpoints. Weekly reports are M9. See [LIVE_PAPER.md](LIVE_PAPER.md) |
| M7 | Dashboard and risk calculator | **Done**. Seven sections, `/risk` and `/history` pages. The advice now obeys the daily, weekly, trade-count and one-lot limits of the advice book. See [LIVE_PAPER.md](LIVE_PAPER.md) |
| M8 | Backtest metrics and walk-forward | **Done** as a framework: `python -m tools.evaluate`. It has no result yet, for want of recorded days. See [BACKTESTING.md](BACKTESTING.md) |
| M9 | Paper reports; then 30 to 60 sessions | **Reports done**: `python -m tools.report`, `/report`. **0 sessions collected so far** |
| M10 | Regression, security check, documentation | **Done**. See [TEST_REPORT.md](TEST_REPORT.md), [ARCHITECTURE.md](ARCHITECTURE.md), [API.md](API.md), [DEPLOYMENT.md](DEPLOYMENT.md), [LIMITATIONS.md](LIMITATIONS.md) |

### Original prompt, Phases 9 to 15

Checked requirement by requirement on 2026-12-08. The prompt's phases are numbered differently from the steps above.

| Phase | State |
|---|---|
| 9 Scoring | Nine factors, score, explanations; accept and reject reasons added. Rule-based; further factors plug into one list |
| 10 Dashboard | All seven sections |
| 11 Backtesting | Framework complete; **no result**, too few recorded days |
| 12 Paper trading | Daily and weekly reports, range against actual, false signals and missed opportunities added; **sessions still to be run** |
| 13 Architecture | Existing stack kept (section 6.1); responsibilities separate; scheduling by the runner or `serve` |
| 14 Daily output | All fields; two gaps fixed (entry price in the printed legs; expired prices no longer read as TRADE) |
| 15 Testing and deployment | Tests and documents listed under M10 |

## 10. Assumptions I will use unless you say otherwise

- ATR is computed on daily candles.
- Paper entry stays automatic; no real order is ever possible.
- Economic events are a file you maintain, with a "not checked today" warning when it is out of date, and No Trade until it is confirmed.
- Existing thresholds stay unchanged until there is data to judge them. They are not validated.

## 11. Questions

1. **Capital and risk.** Which capital figure, and what happens to the 1% limit given section 0.1? Recommended: keep your real limit strict (the advice will usually be No Trade, and will say how much risk the cheapest setup needed), and run a separately labelled paper-only shadow book at ₹2,500 per trade to collect evidence.
2. **Strategies.** Offer only bull put, bear call, iron condor and No Trade in the new profile? Recommended: yes.
3. **Where it runs.** Is there a computer that can run it every market day, or must it be hosted? Recommended: your own computer; free hosting would lose the recordings.
