"""Two places the data can live, behind one small set of calls, so app/store.py has one copy of every rule.

SQLite in memory is the default: nothing to set up, and a restart clears it. PostgreSQL is used when DATABASE_URL is set."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

MIGRATIONS = Path(__file__).parent / "migrations"
POOL_SIZE = 5  # connections. None is held while the model is thinking, so a few serve many chats.
SETTING_UP = 20261230  # any fixed number. It names the lock that lets one server at a time set the database up.

SCHEMA = """
CREATE TABLE worlds (id INTEGER PRIMARY KEY);
INSERT INTO worlds VALUES (1);
CREATE TABLE users (id INTEGER PRIMARY KEY, role TEXT NOT NULL CHECK (role IN ('homeowner', 'pro')), name TEXT NOT NULL);
CREATE TABLE pros (user_id INTEGER PRIMARY KEY REFERENCES users, world_id INTEGER NOT NULL REFERENCES worlds, trade TEXT NOT NULL,
  rating REAL NOT NULL, license_status TEXT NOT NULL DEFAULT 'not checked');
CREATE TABLE services (pro_id INTEGER REFERENCES pros, job TEXT NOT NULL, low INTEGER NOT NULL CHECK (low > 0),
  high INTEGER NOT NULL, PRIMARY KEY (pro_id, job), CHECK (low <= high AND 3 * high <= 5 * low));
CREATE TABLE slots (id INTEGER PRIMARY KEY, pro_id INTEGER NOT NULL REFERENCES pros, starts_at TEXT NOT NULL,
  UNIQUE (pro_id, starts_at));
CREATE TABLE conversations (id INTEGER PRIMARY KEY, world_id INTEGER NOT NULL REFERENCES worlds,
  homeowner_id INTEGER NOT NULL REFERENCES users, emergency TEXT);
CREATE TABLE proposals (id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations,
  job TEXT NOT NULL, slot_id INTEGER NOT NULL REFERENCES slots,
  low INTEGER NOT NULL, high INTEGER NOT NULL, expires_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'replaced', 'booked')));
CREATE TABLE bookings (id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL UNIQUE REFERENCES proposals,
  slot_id INTEGER NOT NULL UNIQUE REFERENCES slots, homeowner_id INTEGER NOT NULL REFERENCES users, booked_at TEXT NOT NULL);
"""


class Tx(Protocol):
    """One transaction. All of it is kept, or none of it."""

    def all(self, sql: str, args: tuple = ()) -> list[Any]: ...
    def one(self, sql: str, args: tuple = ()) -> Any: ...
    def run(self, sql: str, args: tuple = ()) -> int: ...  # how many rows it touched
    def many(self, sql: str, rows: list[tuple]) -> None: ...


class SQLite:
    """One connection, so one lock: whoever comes second waits. Fine in memory, where every call is instant."""

    LOCK_ROW = ""  # the lock above already keeps everyone else out
    Clash = sqlite3.IntegrityError

    def __init__(self, path: str = ":memory:"):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        with self.lock, self.db:
            yield self

    @staticmethod
    def _args(args: tuple) -> tuple:
        return tuple(a.isoformat() if isinstance(a, datetime) else a for a in args)

    def all(self, sql: str, args: tuple = ()) -> list[Any]:
        return self.db.execute(sql, self._args(args)).fetchall()

    def one(self, sql: str, args: tuple = ()) -> Any:
        return next(iter(self.all(sql, args)), None)

    def run(self, sql: str, args: tuple = ()) -> int:
        return self.db.execute(sql, self._args(args)).rowcount

    def many(self, sql: str, rows: list[tuple]) -> None:
        self.db.executemany(sql, [self._args(r) for r in rows])


class Postgres:
    """A pool of connections, so people don't wait for each other. Rows are locked one chat at a time, by whoever changes them."""

    LOCK_ROW = " FOR UPDATE"

    def __init__(self, url: str, size: int = POOL_SIZE):
        import psycopg  # only needed when DATABASE_URL is set
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self.Clash = psycopg.IntegrityError
        self.Down = psycopg.OperationalError
        # Prepared statements are off, because they break behind the connection poolers some hosts put in front.
        self.pool = ConnectionPool(url, min_size=1, max_size=size, open=False, timeout=15, check=ConnectionPool.check_connection,
                                   kwargs={"row_factory": dict_row, "prepare_threshold": None, "connect_timeout": 10})
        try:
            self.pool.open(wait=True, timeout=30)
            self.migrate()
        except BaseException:
            self.pool.close()
            raise

    def close(self) -> None:
        self.pool.close()

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        with self.pool.connection() as connection:  # commits at the end, or undoes everything after an error
            yield _PostgresTx(connection)

    @contextmanager
    def only_one_server(self) -> Iterator[Tx]:
        """Two servers starting together take turns here. The lock goes away with the transaction, even in a crash."""
        with self.transaction() as tx:
            tx.one("SELECT pg_advisory_xact_lock(?)", (SETTING_UP,))
            yield tx

    def migrate(self, folder: Path = MIGRATIONS) -> list[str]:
        """Runs each numbered SQL file once, in order. A file that fails leaves the database as it was."""
        with self.only_one_server() as tx:
            tx.run("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            done = {row["name"] for row in tx.all("SELECT name FROM schema_migrations")}
            new = [f for f in sorted(folder.glob("*.sql")) if f.name not in done]
            for file in new:
                tx.run(file.read_text())
                tx.run("INSERT INTO schema_migrations (name) VALUES (?)", (file.name,))
        return [f.name for f in new]


class _PostgresTx:
    def __init__(self, connection: Any):
        self.connection = connection

    def _do(self, sql: str, args: tuple) -> Any:
        return self.connection.execute(sql.replace("?", "%s"), args) if args else self.connection.execute(sql)

    def all(self, sql: str, args: tuple = ()) -> list[Any]:
        return self._do(sql, args).fetchall()

    def one(self, sql: str, args: tuple = ()) -> Any:
        return self._do(sql, args).fetchone()

    def run(self, sql: str, args: tuple = ()) -> int:
        return self._do(sql, args).rowcount

    def many(self, sql: str, rows: list[tuple]) -> None:
        with self.connection.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows)
