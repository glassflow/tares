"""The session store after Postgres closes its connections (TR-1829).

The pool lends a connection without pinging it first, so after a Postgres or PgBouncer restart the
first statement on each pooled connection is the one that finds it closed. A read runs again once
on a fresh connection and answers; a write fails, as it does when a restart lands in the middle of
its transaction, and the next one works.

The connections ended are the store's own: the test checks several out at once, reads each one's
backend pid, gives them back to the pool and ends those pids (`pg_terminate_backend`) from a
connection of its own. No other connection to the database is touched.

Postgres only (TARES_TEST_PG with tests/pg_harness on PYTHONPATH); on SQLite it prints a line and
passes.

Run: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python tests/test_session_store_reconnect.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()

PASS = FAIL = 0


def ck(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


def end_pooled(store, dsn: str, n: int = 3) -> int:
    """Check `n` connections out at once, note their backend pids, give them back and end them.
    Returns how many were ended."""
    import psycopg
    from sqlalchemy import text
    engine = store.sessions_db.engine
    conns = [engine.connect() for _ in range(n)]
    pids = [c.execute(text("SELECT pg_backend_pid()")).scalar() for c in conns]
    for c in conns:
        c.rollback()
        c.close()
    with psycopg.connect(dsn, autocommit=True) as admin:
        ended = sum(bool(admin.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone()[0]) for pid in pids)
    return ended


def main() -> int:
    dsn = os.environ.get("TARES_TEST_PG")
    if not dsn:
        print("skipped: the reconnect is a Postgres case (TARES_TEST_PG is not set)")
        return 0
    from sqlalchemy.exc import DBAPIError
    from tares.store import Store
    store = Store(tempfile.mkdtemp(prefix="tares-reconnect-"))
    if store.sessions_db.dialect != "postgresql":
        # CI's sqlite job sets TARES_TEST_PG without the harness that moves the store there
        print("skipped: the reconnect is a Postgres case (the store is on SQLite)")
        return 0
    store.set_setting("reconnect.a", "1")

    print("== a read after the connections were ended ==")
    ck("three pooled connections ended", end_pooled(store, dsn) == 3)
    try:
        got = store.get_setting("reconnect.a")
        ck("the read answers, from a fresh connection", got == "1", repr(got))
    except DBAPIError as e:
        ck("the read answers, from a fresh connection", False, f"{type(e).__name__}: {e}")
    try:
        got = store.get_setting("reconnect.a")
        ck("the next read answers too", got == "1", repr(got))
    except DBAPIError as e:
        ck("the next read answers too", False, str(e))

    print("== a read whose second statement finds the connection ended ==")
    from sqlalchemy import text
    engine_store = store.sessions_db
    import psycopg
    raised = None
    try:
        with engine_store.read() as conn:
            pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
            with psycopg.connect(dsn, autocommit=True) as admin:
                admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
            conn.execute(text("SELECT 1")).scalar()
    except DBAPIError as e:
        raised = e
    ck("it raises: only the first statement of a read runs again", raised is not None)
    ck("the read after it answers", store.get_setting("reconnect.a") == "1")

    print("== a write after the connections were ended ==")
    ck("three pooled connections ended", end_pooled(store, dsn) == 3)
    raised = None
    try:
        store.set_setting("reconnect.b", "2")
    except DBAPIError as e:
        raised = e
    ck("the write raises, as one does when a restart lands mid-transaction", raised is not None)
    ck("it raised for the closed connection", raised is not None and raised.connection_invalidated,
       repr(raised))
    store.set_setting("reconnect.b", "3")
    ck("the next write works", store.get_setting("reconnect.b") == "3", repr(store.get_setting("reconnect.b")))

    print("== a write inside a read is still refused ==")
    try:
        with store.sessions_db.read() as conn:
            conn.execute(text("UPDATE settings SET value = 'x' WHERE key = 'reconnect.a'"))
        ck("refused", False)
    except RuntimeError as e:
        ck("refused", "write inside" in str(e), str(e))
    ck("nothing was written", store.get_setting("reconnect.a") == "1")
    store.close()
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
