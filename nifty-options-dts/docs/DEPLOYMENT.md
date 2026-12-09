# Deployment

Recommended: your own Windows computer. The recordings stay with you and the dashboard stays private.

## One-time setup

1. Python 3.8 or newer. Nothing to install.
2. Create an Upstox Analytics token (it cannot trade; valid one year) and store it for your user:
   ```powershell
   setx UPSTOX_ANALYTICS_TOKEN "<your token>"
   ```
   Open a new terminal afterwards. Renew it before it expires.
3. In `my_advice_config.json` set your real capital and limits.
4. Run the tests: `python -m unittest discover -t . -s tests`

## Each trading day

Start between 09:15 and 09:30, from the project folder, and leave it running until 15:40:

```powershell
python -m nifty_live.live_run --config my_real_config.json --dashboard
```

Open `http://127.0.0.1:8765/live`. The computer must not sleep. At the close it saves the day and both reports, and keeps the dashboard up until you press Ctrl+C. **Close it before the next day.**

Optional, before the open: `python -m nifty_live.premarket`.

## Start by itself at sign-in

`nifty_live.serve` keeps the dashboard up and starts the runner whenever the market is open, so nothing has to be closed or restarted between days. Press `Win+R`, run `shell:startup`, and create `nifty-paper.cmd` there:

```bat
cd /d D:\Henish-QA\mbiap\DTS\nifty-options-dts
python -m nifty_live.serve --config my_real_config.json
```

On a holiday the runner says so and stops; `serve` tries again each minute, which is harmless. Do not also run `live_run` by hand while this is running.

## Keeping a free Render service awake

A free Render web service goes to sleep after about 15 minutes without a request, and the runner stops with it. `GET /healthz` returns the text `ok`. It needs no password and shows nothing, so an outside pinger can call it. Point a free pinger at `https://<your-service>.onrender.com/healthz`:

- **cron-job.org** (free): create a job for that URL, time zone Asia/Kolkata, every 10 minutes, Monday to Friday, 09:00 to 15:50.
- **UptimeRobot** (free): an HTTP(S) monitor on that URL; its 5-minute interval runs around the clock, which is fine.

Waking a sleeping service takes about a minute, and the runner then starts by itself. Files written on the free plan are lost when the service restarts or is redeployed, so the journals and recordings of a day are not kept for long there. A local computer keeps them.

## After the market

```powershell
python -m tools.report daily
python -m tools.report weekly
python -m tools.history fill --side SELL --strike 26000 --type PE --expiry 2026-12-15 --price 54.5 --quantity 65
```

The last line is only for prices you really traded at.

## Upkeep

| When | Do |
|---|---|
| Each week | `python -m tools.events`, and review scheduled events |
| Each week | copy `data/` and `trader/` somewhere safe |
| **Before 28 Dec 2026** | add the 2027 NSE holidays to `config/market/nse_calendar.json`. Without them the runner refuses to run |
| When NSE or your broker changes a lot size, tick or charge | update `config/contracts/` or `config/costs/` with the source |
| Before the token expires | create a new one |

## Hosting (not recommended)

`render.yaml` starts `nifty_live.serve` on a public address. Before using it:

- Set `DASHBOARD_PASSWORD` to a long random value. There is no limit on guesses.
- Use HTTPS only: Basic auth over plain HTTP sends the password readably. The same applies to opening the dashboard to your home network.
- A free plan may not keep files across restarts, which would lose recordings, journals and history.
- Upstox's terms do not allow showing its data to others.

## Stopping and recovering

- Stop new paper entries: create the file `trader/KILL`.
- Ctrl+C stops the session. A paper position still open then is no longer managed; it is recorded as such and not judged in the reports.
- Restarting the same day carries the day's trades and loss limits forward.
- A damaged journal refuses new records: keep it, move it aside, and start again. Nothing repairs it silently.
