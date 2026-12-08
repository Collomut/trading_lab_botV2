"""Durable portfolio accounting and validated, online SQLite snapshots."""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from paperdesk.strategy import START_CASH

SCHEMA = """
create table if not exists account (
  id integer primary key check(id=1),
  cash real not null check(cash>=-0.00000001),
  peak real not null,
  day integer not null,
  day_open real not null,
  paused integer not null default 0,
  drawdown_locked integer not null default 0,
  last_bar integer,
  heartbeat integer,
  feed text not null default 'Starting',
  backup_at integer,
  offsite_at integer,
  backup_error text
);
create table if not exists positions (
  symbol text primary key,
  started integer not null,
  last_checked integer not null,
  units real not null check(units>0),
  price real not null,
  cost real not null,
  stop real not null,
  target real not null,
  mark real not null,
  score real not null
);
create table if not exists trades (
  id integer primary key,
  symbol text not null,
  opened integer not null,
  closed integer not null,
  units real not null,
  entry real not null,
  exit real not null,
  spent real not null,
  proceeds real not null,
  pnl real not null,
  reason text not null,
  unique(symbol, opened)
);
create table if not exists signals (
  symbol text not null,
  bar integer not null,
  mark real not null,
  score real,
  reason text not null,
  features text,
  primary key(symbol, bar)
);
create index if not exists signals_bar on signals(bar);
create table if not exists events (
  id integer primary key,
  time integer not null,
  event text not null
);
"""


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.execute("pragma synchronous=full")
        self.db.executescript(SCHEMA)
        self.db.execute("insert or ignore into account(id,cash,peak,day,day_open) values(1,?,?,0,?)",
                        (START_CASH, START_CASH, START_CASH))

    @contextmanager
    def transaction(self):
        self.db.execute("begin immediate")
        try:
            yield self.db
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()

    def snapshot(self, now):
        directory = self.path.parent / "backups"
        directory.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.fromtimestamp(now / 1000, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        final = directory / f"paper-{stamp}.sqlite3"
        temporary = final.with_suffix(".part")
        try:
            with sqlite3.connect(temporary) as copy:
                self.db.backup(copy)
                if copy.execute("pragma integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity check failed")
            copy.close()
            temporary.chmod(0o600)
            os.replace(temporary, final)
        finally:
            temporary.unlink(missing_ok=True)
        for old in sorted(directory.glob("paper-*.sqlite3"), reverse=True)[28:]:
            old.unlink(missing_ok=True)
        self.db.execute("update account set backup_at=?, backup_error=null where id=1", (now,))
        return final

    def latest_snapshot(self):
        return max((self.path.parent / "backups").glob("paper-*.sqlite3"), default=None)


def set_signal(db, symbol, bar, mark, score, reason, vector=None):
    db.execute("insert or ignore into signals values(?,?,?,?,?,?)",
               (symbol, bar, mark, score, reason, json.dumps(vector) if vector else None))
