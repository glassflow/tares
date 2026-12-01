"""The session store: the cell's one database (P-TR-295, Tares 2.0).

SQLAlchemy Core (no ORM) and Alembic. SQLite (`tares.sqlite` in the data directory) locally, the
cell's Postgres when TARES_STATE_DSN is set. Each table is made by an Alembic revision.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import logging
import os
import threading
import time
from collections.abc import Iterator

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, event, func, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.dialects.postgresql import insert as _pg_insert
from sqlalchemy.dialects.sqlite import insert as _sqlite_insert

from .. import metrics
from .. import read_sets as reads
from .engine import MEMORY, make_engine

log = logging.getLogger("tares.session_store")

VERSION_TABLE = "session_store_version"
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext('tares_session_store_migrate'))"


# Statements that ran on the event loop's own thread (TR-1829): while one waits for Postgres, the
# daemon answers no other request. Each place is kept once, by the code that ran it, with how many
# times; the metric counts them and a test asserts there are none.
ON_LOOP: dict[str, int] = {}
_ON_LOOP_MAX = 200
# A list a caller sets to hear every on-loop statement of its own context (a test, around one
# request): unlike ON_LOOP it is never capped, so a seed's places cannot hide a route's.
ON_LOOP_HERE: contextvars.ContextVar = contextvars.ContextVar("tares_on_loop_here", default=None)


# The checkout holding the tares package (tares/, ee/ and tests/ sit under it), whatever its
# folders are called; an install's site-packages is left out below.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + os.sep


def _where() -> str:
    """The innermost frames of Tares code that ran the statement, outside the session store."""
    import traceback
    frames = [f for f in traceback.extract_stack()
              if (f.filename.startswith(_ROOT) or "/tares_ee/" in f.filename)
              and "site-packages" not in f.filename
              and "/session_store/" not in f.filename and "read_sets.py" not in f.filename]
    return " < ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(frames[-4:]))


def _began(conn) -> None:
    """A transaction on Postgres is a BEGIN and a COMMIT on the wire; a read at AUTOCOMMIT is none."""
    if conn.get_execution_options().get("isolation_level") != "AUTOCOMMIT":
        metrics.db_transaction()


def _connect(engine):
    """A connection from the pool, with the time it waited for one (a new connection's own connect
    time counts as waiting too)."""
    t0 = time.perf_counter()
    conn = engine.connect()
    metrics.db_pool_wait(time.perf_counter() - t0)
    return conn


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _seen(conn, cursor, statement, parameters, context, executemany) -> None:
    reads.statement(statement)      # a write ends what the request has read (TR-1828)
    metrics.db_statement()
    if _on_loop():
        where = _where()
        here = ON_LOOP_HERE.get()
        if here is not None:
            here.append(where)
        if where in ON_LOOP or len(ON_LOOP) < _ON_LOOP_MAX:
            if where not in ON_LOOP:
                # debug, not warning: the store's own start-up reads run on the loop, and a line on
                # stderr there changes what `tares factory` prints (the parity scenarios)
                log.debug("a database statement ran on the event loop: %s", where)
            ON_LOOP[where] = ON_LOOP.get(where, 0) + 1
        metrics.db_on_loop()


# The revisions of the Tares 1.x session store, squashed into 0001_baseline for 2.0 (TR-1816). A
# database at one of them holds the 1.x tables and is converted by the 2.0 migration script, never
# upgraded here; at "0001_base" it is a 1.x one too (2.0's first revision is "0001_baseline").
OLD_REVISIONS = frozenset((
    "0001_base", "0002_session_tables", "0003_sessions", "0004_session_facts", "0005_session_turns",
    "0006_session_lines", "0007_session_archive", "0008_report_weeks", "0009_report_texts",
    "0010_session_command_outcome", "0011_session_station_runtime", "0012_core_settings",
    "0013_session_origin", "0014_core_people", "0015_session_moves", "0016_session_usage_hourly",
    "0017_project_tables", "0018_ticket_tables", "0019_ticket_pr_columns", "0020_review_tables",
    "0021_crew_tables", "0022_integration_tables", "0023_brain_tables", "0024_merge_ledger",
    "0025_integration_keys_pr_events", "0026_drop_catalog_sources", "0027_drop_move_bookkeeping"))


_READ_VERBS = ("select", "with", "show", "explain", "values", "table")


def _refuse_write(conn, cursor, statement, parameters, context, executemany):
    """A Postgres `read()` runs at AUTOCOMMIT (TR-1819), where a write would commit on its own and
    nothing would roll it back: any statement that is not a read raises instead of running."""
    if statement.lstrip().lstrip("(").split(None, 1)[0].lower() not in _READ_VERBS:
        raise RuntimeError(f"a write inside SessionStore.read(): {statement.split(None, 1)[0]}; "
                           "write in begin() instead")
    return statement, parameters


_RUNS = ("execute", "scalar", "scalars", "exec_driver_sql")


class _Read:
    """The connection a Postgres `read()` hands its block: AUTOCOMMIT, a write refused before it
    runs (no transaction would undo it), and one retry (TR-1829). The pool does not ping a connection
    before it lends it, so the first statement is what finds one that Postgres or PgBouncer closed
    (a restart, an idle timeout). When that statement fails with a dropped connection, it runs again
    once on a fresh connection: nothing ran before it and a read holds no transaction, so the block
    goes on as if the first connection had been good. A drop after the first statement raises, as
    a write's does."""

    def __init__(self, engine):
        self._engine = engine
        self._conn = None
        self._first = True
        self._open()

    def _open(self) -> None:
        conn = _connect(self._engine).execution_options(isolation_level="AUTOCOMMIT")
        event.listen(conn, "before_cursor_execute", _refuse_write, retval=True)
        self._conn = conn

    def _run(self, name: str, *args, **kwargs):
        first, self._first = self._first, False
        try:
            return getattr(self._conn, name)(*args, **kwargs)
        except DBAPIError as e:
            if not (first and e.connection_invalidated):
                raise
            log.info("a read found its connection closed; running it again on a fresh one")
            self._drop()
            self._open()
            return getattr(self._conn, name)(*args, **kwargs)

    def __getattr__(self, name):
        if name in _RUNS:
            return functools.partial(self._run, name)
        return getattr(self._conn, name)

    def _drop(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            event.remove(conn, "before_cursor_execute", _refuse_write)
        except Exception:  # noqa: BLE001 - an invalidated connection may have lost its listeners
            pass
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - closing a dead connection only returns it to the pool
            pass

    def close(self) -> None:
        self._drop()


class OldStore(RuntimeError):
    """The database is a Tares 1.x one: the store refuses to start on it (the daemon serves its
    degraded page with this reason) instead of running against tables it does not have."""


class SessionStore:
    def __init__(self, data_dir: str, state_dsn: str | None = None):
        self.engine = make_engine(data_dir, state_dsn)
        event.listen(self.engine, "before_cursor_execute", _seen)
        if self.engine.dialect.name == "postgresql":
            event.listen(self.engine, "begin", _began)
            pool = self.engine.pool
            metrics.set_db_pool(lambda: pool.checkedout() if hasattr(pool, "checkedout") else 0)
        # An in-memory SQLite is one shared connection (StaticPool): two threads in a transaction
        # at once would interleave on it, so they take turns. A file or Postgres needs no lock.
        self._turns = threading.RLock() if data_dir == MEMORY and not state_dsn else None

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name        # "sqlite" or "postgresql"

    @contextlib.contextmanager
    def begin(self) -> Iterator[Connection]:
        """One transaction: commits when the block ends, rolls back when it raises. While it is
        open on a thread, `writing()` is true there: a read the request's sets would keep reads
        afresh instead, as its rows may not be the ones that commit (TR-1830)."""
        with self._turns or contextlib.nullcontext():
            reads.WRITING.n = getattr(reads.WRITING, "n", 0) + 1
            try:
                with _connect(self.engine) as conn, conn.begin():
                    yield conn
            finally:
                reads.WRITING.n -= 1

    @staticmethod
    def writing() -> bool:
        """A `begin()` is open on this thread."""
        return getattr(reads.WRITING, "n", 0) > 0

    @contextlib.contextmanager
    def read(self) -> Iterator[Connection]:
        """One read-only transaction; never write in it. On SQLite it does not take the write lock,
        so it does not queue behind a writer and no writer queues behind it (WAL gives it the last
        committed state, the same one from its first query to its end). On Postgres it is a plain
        transaction like `begin()`, each statement seeing what had committed when it ran; a read
        whose queries must agree uses `consistent_read()`. That is what each statement sees on its
        own too, so on Postgres the read runs its statements without a BEGIN and a COMMIT around
        them: two round trips fewer per read, which a page of many reads feels (TR-1819)."""
        with self._turns or contextlib.nullcontext():
            if self.dialect == "postgresql":
                conn = _Read(self.engine)
                try:
                    yield conn
                finally:
                    conn.close()
                return
            with _connect(self.engine) as conn:
                conn = conn.execution_options(deferred=True)
                with conn.begin():
                    yield conn

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[Connection]:
        """One transaction whose statements all see the same data. On SQLite it takes the write
        lock, like `begin()`, so a read-only caller uses `consistent_read()` instead. Postgres
        would let a row committed between two statements show in the second only, so the
        transaction runs at REPEATABLE READ: set for this transaction only, which is what
        PgBouncer in transaction mode allows."""
        with self._turns or contextlib.nullcontext():
            with _connect(self.engine) as conn:
                if self.dialect == "postgresql":
                    conn = conn.execution_options(isolation_level="REPEATABLE READ")
                with conn.begin():
                    yield conn

    def consistent_read(self):
        """`snapshot()` without SQLite's write lock, for a read that joins several queries and
        writes nothing: SQLite's deferred transaction already sees one state from its first read to
        its end."""
        return self.snapshot() if self.dialect == "postgresql" else self.read()

    def upsert(self, table):
        """An INSERT for `table` that takes `.on_conflict_do_update(...)` and
        `.on_conflict_do_nothing()`, in the dialect the store runs on."""
        return (_pg_insert if self.dialect == "postgresql" else _sqlite_insert)(table)

    def greatest(self, a, b):
        """The larger of two values, a NULL one ignored (Postgres `greatest`; SQLite's scalar
        `max` gives NULL for a NULL argument, so the other value is the fallback)."""
        if self.dialect == "postgresql":
            return func.greatest(a, b)
        return func.coalesce(func.max(a, b), a, b)

    def least(self, a, b):
        """The smaller of two values, a NULL one ignored (Postgres `least`; SQLite's scalar `min`
        gives NULL for a NULL argument, so the other value is the fallback)."""
        if self.dialect == "postgresql":
            return func.least(a, b)
        return func.coalesce(func.min(a, b), a, b)

    def close(self) -> None:
        self.engine.dispose()

    def _config(self) -> Config:
        cfg = Config()          # no alembic.ini: everything is set here
        here = os.path.dirname(os.path.abspath(__file__))
        cfg.set_main_option("script_location", os.path.join(here, "migrations").replace("%", "%%"))
        return cfg

    def upgrade(self) -> None:
        """Bring the store to the newest revision, in one transaction. On Postgres a transaction
        level advisory lock first, so cells starting together migrate one at a time (and it lets
        go with the transaction, which PgBouncer's transaction mode needs). A database written by
        a newer image (a revision this code does not know, after a rollback) is left as it is."""
        cfg = self._config()
        with self.engine.begin() as conn:
            if self.dialect == "postgresql":
                conn.execute(text(_LOCK_SQL))
            current = MigrationContext.configure(
                conn, opts={"version_table": VERSION_TABLE, "version_table_schema": None}
            ).get_current_revision()
            known = {r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions()}
            if current in OLD_REVISIONS:
                raise OldStore(
                    f"this database was written by Tares 1.x (revision {current}); Tares 2.0 starts "
                    "only on a converted one. Run the 2.0 migration script on it first "
                    "(scripts/migrate_to_2.py in the Tares repo, see scripts/MIGRATE_TO_2.md), "
                    "or keep running Tares 1.61")
            if current is not None and current not in known:
                log.warning("session store is at revision %s, which this version does not know; "
                            "leaving it as it is", current)
                return
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
