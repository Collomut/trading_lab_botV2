# Trading Lab V2 paper desk

The Railway service runs a local gradient-boosted decision model and a long-only
spot paper portfolio. It reads public Binance candles without an exchange key.
The process contains no route to an exchange order endpoint. The older command
line research modes remain available as separate entry points.

## Operations

- The canonical deployment is the **trading_lab_botV2** service in
  **responsible-clarity**. Railway builds the root Dockerfile. It runs one
  replica with the persistent volume mounted at /app/data.
- Configure DASHBOARD_TOKEN (32–256 characters), PAPER_ORIGIN, and a Trial2
  PostgreSQL DSN as PAPER_BACKUP_DATABASE_URL or DATABASE_URL. Do not commit
  values. The login uses the dashboard key already configured in Railway.
- GET /health checks the HTTP process. GET /ready additionally requires a
  recent worker heartbeat and all eight current market feeds. A feed failure
  blocks new positions while the worker continues to process available exits.
- Pause entries from the authenticated dashboard. The worker still processes
  stop, target, and time exits. The 10% peak drawdown lock persists on disk.
- The dashboard reports replay results and current paper results separately.
  Refreshing or redeploying neither resets the portfolio nor repeats an
  already-processed hourly signal.

## Execution assumptions

The model estimates net return from 13 causal features on eight hourly
Binance spot markets. It uses a BTC benchmark, market returns, range, and
volume. A separate rules engine ranks candidates and limits positions and
cash. It uses at most two positions, 15% of equity per position, 0.35% of
equity at risk per entry, and stops entries at a 2% UTC daily loss.

Entry fills use the next candle open as a paper benchmark, only if that candle
is observed within six minutes. Each side models a 10 bps fee and 5 bps
slippage. If both barriers are touched in one candle, the stop wins. Stops
account for gaps and the target is at least 1.5 times the planned net stop
risk. Positions also exit after 72 hours. Position accounting and decision persistence are in one transaction.
Hourly bars do not model exact intrabar fill time or market depth.

## Reproduce the research

Provide BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT, XRPUSDT, ADAUSDT, DOGEUSDT and
LINKUSDT CSV files named, for example, BTCUSDT_1h.csv, with timestamp_ms,
open, high, low, close, volume columns. Run:

```sh
python -m paperdesk.research PATH_TO_CSV_DIRECTORY
python -m pytest -q
```

The 2021–2024 data fits the model. 2025 selects the score threshold. The training
and validation ends have a label-horizon purge. Starting in 2026, prices are
replayed only for evaluation. The 72-hour experiment was chosen for forward
paper trading based on 2025 validation. Both experiments fell short in the
2026 replay so the comparison needs a fresh forward test. The deterministic trend baseline uses identical
execution assumptions. The costs stress uses 15 bps in fees and 10 bps in
slippage each way, plus 5 bps adverse entry. A positive threshold or expected
score is no guarantee of a realized gain.

## Backup and recovery

The worker checks local SQLite backup integrity every six hours and retains the
latest 28 files. Trial2 stores copies for 14 days in paperdesk.snapshots, with a
SHA-256 constraint and row-level security. The worker restores each copy into
a temporary database on the service and verifies SQLite integrity. The dashboard shows both timestamps
and any offsite error. Its download route requires authentication.

Download the latest snapshot from the dashboard, or export its payload and
recorded digest from Trial2 with an authorized admin connection. Restore to a
fresh file before touching an active ledger:

```sh
python -m paperdesk.restore SNAPSHOT.sqlite3 RECOVERED.sqlite3 --sha256 EXPECTED_DIGEST
```

When a digest is unavailable, omit --sha256 to verify the SQLite structure and
print the calculated digest. To recover the service, stop its only replica,
retain the existing ledger and its WAL/SHM as a recovery set, move the
verified new file into the paperdesk directory as ledger.sqlite3, and start
the replica. Verify /ready and the dashboard balance, positions, and latest
closed trade. Keep the old set until these checks pass. If downtime is long
enough that Binance cannot serve an open position's next expected hourly
bar, entries remain blocked while the missing-bar condition is investigated.
