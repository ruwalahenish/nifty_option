# Testing and security report

2026-12-08, Windows 11. `python -m unittest discover -t . -s tests`

| Interpreter | Result |
|---|---|
| Python 3.13.5 | 1,245 passed, 0 failed |
| Python 3.14.3 | 1,245 passed, 0 failed |

851 unit, 336 integration, 58 safety. Tests run offline and fail if they open a connection. 1,038 tests existed before this work; they still pass, a few of them updated where behaviour was deliberately changed.

## Checklist

| Required | Covered by |
|---|---|
| Mathematical calculations | `test_costs`, `test_spread*`, `test_expected_range`, `test_chain_analysis`, `test_backtest_metrics`, `test_black76` |
| All four outcomes | `test_release.FourOutcomesTests`, `test_selector` |
| Missing and stale data | `test_data_validation`, `test_freshness`, `test_candle_guard`, `test_selector` |
| Incorrect option-chain data | `test_data_validation`, `test_data_models`, `test_real_data` |
| Lot size and expiry | `test_contracts`, `test_market`, `test_live_recorder` |
| Risk limits | `test_risk`, `test_weekly_limit`, `test_history` (advice obeys the book) |
| Transaction costs | `test_costs` |
| Data-service errors | `test_live_recorder`, `test_release.DataServiceFailureTests` |
| Page loading and error states | `test_release.WebServerTests`, `test_live_session`, `test_dashboard*` |
| Market hours and holidays | `test_market`, `test_live_recorder`, `test_serve` |
| Database migrations and rollback | no database; see [ARCHITECTURE.md](ARCHITECTURE.md) "Migration and rollback" |
| Secrets not exposed | below |

## Checked by hand on real data

- The live runner was run in market hours with output in a temporary folder: quotes, context, option-chain analysis, direction, advice (NO TRADE), history row and reports were produced.
- Rollback: the last committed code read the new journals and recording (config files excepted).
- Report page viewed as a screenshot.

## Security check

| Check | Result |
|---|---|
| Your real token in any file of the project, in today's test outputs, or in git history | not found (1,708 files) |
| Token in error messages or recordings | scrubbed from errors; never written (tests) |
| Order or broker write calls, live-trading switches, stored credentials | none (static scan test) |
| Outbound connections | one host, GET, fixed path list |
| Page methods | GET only |
| Injected text in pages | escaped (tests) |
| File names from a request | only names listed in the journal folder |
| Third-party packages | none |
| Network exposure | this computer only; any other address needs a password |
| **Found and fixed:** another website could have read the dashboard by pointing its own name at 127.0.0.1 (DNS rebinding) | requests for other host names are now refused |
| **Found and fixed:** the JSON API kept saying TRADE after the prices had expired | now NO TRADE |

Not done: no external penetration test; no limit on password guesses and no HTTPS of its own (relevant only if hosted).

## Not tested

- `nifty_live.serve` and a Startup-folder start over a real day (its logic is tested with the runner replaced).
- A full session from 09:15 to the close with the new reports.
- The range chart's hover with a mouse.
- A TRADE recommendation on real data (none has occurred).
