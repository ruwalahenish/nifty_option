# API

The dashboard answers **GET only**; every other method gets 405. It computes and displays. No request changes a limit, enters a trade or approves a ticket.

Base address `http://127.0.0.1:8765`. Without `DASHBOARD_PASSWORD`, a request whose `Host` is not `127.0.0.1`, `localhost` or `[::1]` gets 403. With a password, every request needs HTTP Basic auth (any user name).

## Pages

| Path | Shows |
|---|---|
| `/` | journal list |
| `/live` | the day: overview, advice, direction, range, option chain, risk, past days, shadow book |
| `/risk` | risk calculator |
| `/history` | every saved day |
| `/report?date=YYYY-MM-DD` | the paper report of that week (default this week) |
| `/journal?name=FILE.jsonl` | one journal; only names from the journal folder |

`/risk` takes `capital`, `risk_pct`, `lots`, and to price your own spread `expiry` plus `ps_strike`, `ps_price` (put sold), `pb_strike`, `pb_price` (put bought), `cs_*` and `cb_*` (call side). The budget used is the smallest of what you enter and what your limits still allow.

## JSON

### `GET /api/analysis/today`

`{"kind": "DAILY_ANALYSIS", "day", "updated_at", "analysis": {...}}`; 404 when no live session has recorded advice.

| `analysis.` | Fields |
|---|---|
| `market` | `direction`, `confidence`, `nifty`, `india_vix`, `expected_low`, `expected_high`, `support`, `resistance`, `condition`, `data_time` |
| `recommendation` | `strategy`, `reasons`, `expiry`, `analysis_time`, `entry_from`, `entry_until`, `prices_valid_until`, `invalid_if` |
| `legs[]` | `action`, `strike`, `type`, `expiry`, `contract`, `quoted_bid`, `quoted_ask`, `limit_price` (the entry price), `estimated_fill`, `quantity` |
| `risk_reward` | `net_credit_points`, `max_profit_inr`, `max_loss_inr`, `breakevens`, `stop`, `target`, `costs_inr`, `net_reward_to_risk`, `probability_of_profit`, `exit_by` |
| `decision` | `verdict` (`TRADE` or `NO TRADE`), `waiting`, `prices_expired`, `why` |

`legs` is empty and `risk_reward` is null unless the verdict is `TRADE`. **Once `prices_valid_until` has passed, the verdict is `NO TRADE`** and `prices_expired` is true. `probability_of_profit` is a sentence saying none has been validated.

### `GET /api/history`

`{"kind": "ANALYSIS_HISTORY", "days": [row, ...], "totals": {...}}`. A row holds `day`, `reading`, `actual`, `direction_result`, `range_result`, `advice`, `advice_book`, `paper_book`, `refused_by_advice`, `your_fills`, `assumptions`.

### `GET /api/trade-readiness` and `GET /api/decision-history`

The paper shadow book's latest readiness and the day's decisions.

Errors are `{"error": "..."}` with status 404 (nothing to show, or unknown path) or 500.

## Commands

| Command | Does |
|---|---|
| `python -m nifty_live.live_run --config my_real_config.json --dashboard` | the live paper session |
| `python -m nifty_live.premarket` | pre-market report |
| `python -m nifty_live.premarket --after-close` | post-market report |
| `python -m tools.events` | review the events calendar |
| `python -m tools.history build / show / fill / void` | day rows and your fills |
| `python -m tools.report daily / weekly / analysis` | paper reports; the recorded A to E analysis |
| `python -m tools.evaluate` | backtest the recorded days |

## What is called outside

Only `https://api.upstox.com`, GET, and only these paths: `/v2/option/chain`, `/v3/historical-candle/`, `/v2/market-quote/quotes`, `/v2/instruments/search`, `/v2/market/fii`, `/v2/market/dii`, `/v2/news`. Any other path is refused before a request is made. Upstox's terms allow private use only, so do not show the dashboard to other people.
