# Architecture

NIFTY options analysis and paper trading, for one user on one computer. It recommends; it cannot place an order.

Python 3.8+ and the standard library only. Server-rendered pages. Files, not a database. The reasons for not adopting FastAPI, React, PostgreSQL or Pandas are in [MASTER_PLAN.md](MASTER_PLAN.md) section 6.1.

## Flow

```
Upstox (HTTPS GET, read-only token)
  └─ nifty_live      reader → recorder → candle guard, freshness check → live runner
       └─ nifty_core (no network, no clock of its own, writes only journals)
            data → indicators → expected range → option-chain analysis → market direction
                 → strategy selection → trade pricing → risk gate
                 → advice (your limits) ──→ advice book  ┐ simulated entries, stops, targets, exits
                 → paper shadow book (higher limit)      ┘
                 → journals (append-only, hash-chained)
       └─ tools      dashboard, history, reports, backtest
```

## Responsibilities

| Responsibility | Where |
|---|---|
| Market data | `nifty_live/`, `nifty_core/data/`, `nifty_core/context/` |
| Technical indicators | `nifty_core/indicators/`, `selector/analysis.py`, `regime/` |
| Expected range | `nifty_core/ranges/` |
| Direction | `nifty_core/direction/` |
| Option-chain analysis | `nifty_core/chain/` |
| Strategy selection | `nifty_core/selector/` |
| Trade pricing, scorecard, daily analysis | `nifty_core/advisory/` |
| Risk | `nifty_core/risk/`, `advisory/calculator.py` |
| Simulated execution and positions | `nifty_core/execution/`, `positions/`, `pipeline.py`, `live_session.py` |
| History and paper reports | `nifty_core/history/`, `tools/history.py`, `tools/report.py` |
| Backtest | `nifty_core/backtest/`, `tools/evaluate.py` |
| Dashboard | `tools/dashboard.py`, `live_ui.py`, `panels_ui.py`, `charts.py`, `ui_kit.py` |

## When things run

| When (IST) | What | Started by |
|---|---|---|
| Before 09:15 | Pre-market snapshot and provisional direction | `python -m nifty_live.premarket`, or the runner when it starts |
| Every 5 s | New quotes recorded, page refreshed | live runner |
| Every 5 minutes from 09:45 | Advice recalculated, both books managed | live runner |
| When the runner stops | History row, daily and weekly report | live runner |

`python -m nifty_live.serve` keeps the dashboard up and starts the runner in market hours; see [DEPLOYMENT.md](DEPLOYMENT.md).

## Storage

`data/` and `trader/` are ignored by git. **Back them up yourself**: they are the only evidence the system collects.

| Path | Content |
|---|---|
| `data/recordings/<date>/` | `chain.csv`, `candles.csv`, `context.csv`, `daily.csv`, `future_candles.csv`, `premarket.json`, `postmarket.json`, `news.json` |
| `trader/journal/live_<date>.jsonl` | decisions, advice and the shadow book |
| `trader/journal/advicebook_<date>.jsonl` | the book that follows the advice |
| `trader/history/history_real.jsonl` | one row per day (the newest row of a day wins) |
| `trader/history/fills_real.jsonl` | prices you entered yourself |
| `trader/reports/` | daily and weekly text reports (can be rebuilt) |
| `trader/backtest/` | backtest output |
| `trader/live/state.json` | what the live page reads |
| `trader/KILL` | if this file exists, no new paper entry is made |

Journals are one JSON record per line. Each record holds the hash of the one before, so an outside edit is detected (`python -m nifty_core.cli verify-journal`). Nothing in a journal is rewritten or deleted.

## Migration and rollback

There is no database, so there are no migration scripts. Format changes since the last commit (`f59c714`) only add:

| Change | Older files with the new code |
|---|---|
| New `chain.csv` columns (IV, greeks, previous OI, instrument key) | load; those values are missing, and a file keeps its own columns when appended to |
| New recording files (context, daily, future candles, pre-market) | optional |
| New journal record kinds `ADVICE`, `DAY_OUTCOME`, `MANUAL_FILL`; `RUN_START` carries assumptions | load |
| History rows carry coverage and assumptions | a row without them is shown, but not counted as a paper session |
| Optional config key `max_weekly_loss_pct` | load |

**Rolling back** was tried on 2026-12-08 by running the code of `f59c714` against files written by the new code: it verified and displayed the new journals and replayed the new recording. It **refuses the new config files** (`unknown config keys: max_weekly_loss_pct`), so `my_real_config.json` and `config/config.example.json` must go back together with the code, or lose that line.

## Environment variables

| Variable | Needed for | Meaning |
|---|---|---|
| `UPSTOX_ANALYTICS_TOKEN` | live data | Upstox read-only Analytics token. Never put it in a file in this project |
| `DASHBOARD_HOST` | hosting only | address to listen on; default `127.0.0.1` (this computer) |
| `DASHBOARD_PASSWORD` | required when the host is not `127.0.0.1` | Basic-auth password (any user name) |
| `PORT` | optional | dashboard port, default 8765 |
| `NIFTY_PAPER`, `NIFTY_*LIVE*` | never set these | any value asking for live trading stops the program |

## Configuration files

| File | Holds |
|---|---|
| `my_advice_config.json` | your real limits (the advice card and advice book) |
| `my_real_config.json` | the paper shadow book's limits |
| `config/profiles/advisory/` | which strategies and which extra rules the live runner uses |
| `config/direction_thresholds.json`, `*_thresholds.json` | rules chosen by judgement, **not validated** |
| `config/contracts/`, `config/costs/`, `config/market/nse_calendar.json` | exchange and cost facts with their sources |
| `config/market/events.json` | scheduled events, maintained by you (`python -m tools.events`) |
