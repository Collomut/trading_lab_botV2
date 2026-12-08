"""Hosted paper worker. It reads candles and writes only the local simulated ledger."""

import asyncio
import hashlib
import logging
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

from aiohttp import ClientError

from paperdesk.ledger import set_signal
from paperdesk.restore import restore
from paperdesk.strategy import (
    Bar, HOUR, MAX_POSITIONS, RANGE_SCALE, SYMBOLS, WINDOW, exit_price, features, plan, sell_rate, units,
)

logger = logging.getLogger(__name__)
MARKET_URL = "https://data-api.binance.vision/api/v3/klines"
POLL_SECONDS = 45
BACKUP_INTERVAL = 6 * HOUR
TRIAL2 = "fgzbwxrczynucjmvkdzy"


def timestamp():
    return time.time_ns() // 1_000_000


async def read_bars(client, symbol):
    async with client.get(MARKET_URL, params={"symbol": symbol, "interval": "1h", "limit": 240},
                          allow_redirects=False) as response:
        response.raise_for_status()
        raw = await response.json()
    bars = [Bar(int(row[0]), *(float(x) for x in row[1:6])) for row in raw]
    if len(bars) < WINDOW + 1 or any(a.time >= b.time for a, b in zip(bars, bars[1:])):
        raise ValueError("Incomplete Binance market response")
    return bars


class Desk:
    def __init__(self, ledger, model, research):
        self.ledger = ledger
        self.model = model
        self.research = research
        self.market = {}
        self.completed_candles = {}

    def tick(self, feeds, now):
        current_hour = now // HOUR * HOUR
        lookups = {symbol: {bar.time: i for i, bar in enumerate(bars)} for symbol, bars in feeds.items()}
        usable = {symbol for symbol, lookup in lookups.items()
                  if current_hour in lookup and current_hour - HOUR in lookup}
        self.market = {symbol: feeds[symbol][lookups[symbol][current_hour]].close for symbol in usable}
        self.completed_candles = {
            symbol: tuple(bar for bar in feeds[symbol] if bar.time < current_hour)[-168:]
            for symbol in usable
        }
        with self.ledger.transaction() as db:
            account = db.execute("select * from account where id=1").fetchone()
            positions = {p["symbol"]: p for p in db.execute("select * from positions")}
            cash = account["cash"]
            closed = set()
            gaps = set()
            for symbol, position in positions.items():
                bars, lookup = feeds.get(symbol, []), lookups.get(symbol, {})
                next_bar = position["last_checked"] + HOUR
                if symbol not in usable or next_bar < current_hour and next_bar not in lookup:
                    gaps.add(symbol)
                    continue
                while next_bar < current_hour:
                    if next_bar not in lookup:
                        gaps.add(symbol)
                        break
                    bar = bars[lookup[next_bar]]
                    result = exit_price(bar, position["stop"], position["target"],
                                        (bar.time - position["started"]) // HOUR + 1)
                    if result:
                        price, reason = result
                        proceeds = price * position["units"] * sell_rate()
                        spent = position["cost"] * position["units"]
                        cash += proceeds
                        db.execute(
                            """insert into trades(symbol,opened,closed,units,entry,exit,spent,proceeds,pnl,reason)
                            values (?,?,?,?,?,?,?,?,?,?)""",
                            (symbol, position["started"], bar.time + HOUR, position["units"],
                             position["price"], price, spent, proceeds, proceeds - spent, reason))
                        db.execute("delete from positions where symbol=?", (symbol,))
                        closed.add(symbol)
                        break
                    db.execute("update positions set last_checked=? where symbol=?", (next_bar, symbol))
                    next_bar += HOUR
                if symbol not in closed:
                    db.execute("update positions set mark=? where symbol=?", (self.market[symbol], symbol))
            for symbol in closed:
                del positions[symbol]
            equity = cash + sum(p["units"] * self.market.get(symbol, p["mark"]) * sell_rate()
                                for symbol, p in positions.items())
            full_feed = len(usable) == len(SYMBOLS) and not gaps
            peak = max(account["peak"], equity) if full_feed else account["peak"]
            todays_key = current_hour // (24 * HOUR)
            day_changed = full_feed and account["day"] != todays_key
            day = todays_key if day_changed else account["day"]
            day_open = equity if day_changed else account["day_open"]
            locked = bool(account["drawdown_locked"] or (full_feed and equity < peak * 0.9))
            if locked and not account["drawdown_locked"]:
                db.execute("insert into events(time,event) values(?,?)", (now, "Drawdown lock engaged"))
            feed_status = "Current" if full_feed else f"Degraded · {len(usable)}/{len(SYMBOLS)} current markets"
            if gaps:
                feed_status += " · open position needs missing candles"
            db.execute("""update account set cash=?, peak=?, day=?, day_open=?, drawdown_locked=?,
                       heartbeat=?, feed=? where id=1""", (cash, peak, day, day_open, locked, now, feed_status))
            signal_bar = current_hour - HOUR
            if not full_feed or (account["last_bar"] is not None and account["last_bar"] >= signal_bar):
                return
            btc = feeds["BTCUSDT"]
            btc_index = lookups["BTCUSDT"][signal_bar]
            scores = []
            for symbol in SYMBOLS:
                index = lookups[symbol][signal_bar]
                vector = features(feeds[symbol], btc, index, btc_index)
                mark = feeds[symbol][index].close
                if vector is None:
                    set_signal(db, symbol, signal_bar, mark, None, "Need gap-free lookback")
                else:
                    scores.append((self.model.score(vector), symbol, vector, mark))
            for score, symbol, vector, mark in sorted(scores, key=lambda row: (-row[0], row[1])):
                if score < self.model.threshold:
                    reason = "Below model threshold"
                elif account["paused"] or locked or equity < day_open * 0.98:
                    reason = "New positions paused by risk control"
                elif now - current_hour > 6 * 60_000:
                    reason = "Missed the paper entry window"
                elif symbol in positions or symbol in closed or len(positions) >= MAX_POSITIONS:
                    reason = "Position or portfolio limit"
                else:
                    current = feeds[symbol][lookups[symbol][current_hour]]
                    price, stop, target, cost, downside = plan(current.open, vector[7] * RANGE_SCALE)
                    amount = units(cash, equity, cost, downside)
                    if amount * cost >= 10:
                        db.execute("insert into positions values(?,?,?,?,?,?,?,?,?,?)",
                                   (symbol, current_hour, signal_bar, amount, price, cost, stop, target,
                                    current.close, score))
                        positions[symbol] = None
                        cash -= amount * cost
                        reason = "Paper buy"
                    else:
                        reason = "Cash or sizing limit"
                set_signal(db, symbol, signal_bar, mark, score, reason, vector)
            db.execute("update account set cash=?, last_bar=? where id=1", (cash, signal_bar))
            db.execute("delete from signals where bar < ?", (signal_bar - 90 * 24 * HOUR,))


def offsite_backup(dsn, path, stamp):
    import psycopg

    target = urlsplit(dsn)
    username = unquote(target.username or "")
    if target.scheme not in ("postgres", "postgresql") or not (
        target.hostname == f"db.{TRIAL2}.supabase.co"
        or ((target.hostname or "").endswith(".pooler.supabase.com") and username.endswith(f".{TRIAL2}"))
    ):
        raise ValueError("Offsite backup target is outside Trial2")
    payload = Path(path).read_bytes()
    with psycopg.connect(dsn, connect_timeout=5, sslmode="require") as connection:
        connection.execute("set local statement_timeout='8000ms'")
        connection.execute(
            """insert into paperdesk.snapshots(created_at,digest,payload)
            values(to_timestamp(%s / 1000.0),%s,%s) on conflict do nothing""",
            (stamp, hashlib.sha256(payload).hexdigest(), payload))
        connection.execute("""delete from paperdesk.snapshots where created_at <
                           now() - interval '14 days'""")
        stored = connection.execute(
            "select digest,payload from paperdesk.snapshots where created_at=to_timestamp(%s/1000.0)",
            (stamp,)).fetchone()
        if not stored or stored[0] != hashlib.sha256(payload).hexdigest():
            raise ValueError("Offsite snapshot verification failed")
    with tempfile.TemporaryDirectory(prefix="paperdesk-restore-") as directory:
        source = Path(directory) / "snapshot.sqlite3"
        source.write_bytes(stored[1])
        restore(source, Path(directory) / "recovered.sqlite3", stored[0])
    logger.info("Trial2 snapshot restored and integrity verified")


async def run_worker(desk, client, backup_dsn):
    verified_stamp = None
    while True:
        try:
            results = await asyncio.gather(*(read_bars(client, symbol) for symbol in SYMBOLS), return_exceptions=True)
            feeds = {}
            for symbol, result in zip(SYMBOLS, results):
                if isinstance(result, list):
                    feeds[symbol] = result
                elif isinstance(result, (ClientError, ValueError, TimeoutError)):
                    logger.warning("Market request failed for %s (%s)", symbol, type(result).__name__)
                else:
                    raise result
            now = timestamp()
            desk.tick(feeds, now)
            backups = desk.ledger.db.execute("select backup_at,offsite_at from account").fetchone()
            if not backups["backup_at"] or now - backups["backup_at"] >= BACKUP_INTERVAL:
                desk.ledger.snapshot(now)
                backups = desk.ledger.db.execute("select backup_at,offsite_at from account").fetchone()
            if backup_dsn and verified_stamp != backups["backup_at"]:
                try:
                    await asyncio.to_thread(offsite_backup, backup_dsn, desk.ledger.latest_snapshot(), backups["backup_at"])
                    desk.ledger.db.execute("update account set offsite_at=?, backup_error=null where id=1",
                                           (backups["backup_at"],))
                    verified_stamp = backups["backup_at"]
                except Exception as exc:
                    logger.warning("Trial2 backup unavailable (%s)", type(exc).__name__)
                    desk.ledger.db.execute("update account set backup_error='Trial2 backup unavailable' where id=1")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Paper cycle failed")
        await asyncio.sleep(POLL_SECONDS)
