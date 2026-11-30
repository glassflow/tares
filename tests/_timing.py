"""Wall-clock limits in tests (TR-1840), and the slack the page-times test allows (TR-1607).

CI tests do not gate on wall-clock time: on a shared runner the same code reads very differently from
run to run, so a millisecond limit there only makes a PR red at random. Speed is judged by counts in CI
(statements, round trips, git calls, process starts) and by measuring on a cell. A test that still
measures a time reports it through `timing()`: the measurement is printed, marked "timing, not a gate",
and fails nothing. With `--enforce-timing` on the command line, or TARES_ENFORCE_TIMING=1 in the
environment, the limit is a check again, for a run by hand on a quiet machine.

Use: sys.path.insert(0, <the tests folder>); from _timing import timing
     timing(ck, "label", measured < LIMIT, "detail")    # ck is the test's own check function
"""
import os
import sys

ENFORCE = "--enforce-timing" in sys.argv or os.environ.get("TARES_ENFORCE_TIMING") == "1"

# How much a measured time may exceed what it is held to, by state backend (the page-times test,
# ee/tests/test_factory_page_times.py). Postgres gets more: a round trip to the database (a container
# here, a service on CI) varies from run to run. The page-times test gives it to the routes in its OVER
# list only.
SLACK = {"sqlite": 1.25, "postgres": 1.5}


def timing(ck, label, cond, detail=""):
    """A wall-clock limit: a check with --enforce-timing (or TARES_ENFORCE_TIMING=1), else a printed
    measurement that fails nothing."""
    if ENFORCE:
        ck(label, cond, detail)
    else:
        print(("  ok   " if cond else "  over ") + label + ("" if cond else f"  {detail}") + "  (timing, not a gate)")


def statements_of(engine, fn) -> list:
    """The SQL statements fn() runs on a SQLAlchemy engine from this thread, in order (a background
    loop's statements, on other threads, are not counted): the count a test gates on instead of a time."""
    import threading
    from sqlalchemy import event
    me, seen = threading.get_ident(), []

    def on(conn, cursor, sql, *a):
        if threading.get_ident() == me:
            seen.append(sql)
    event.listen(engine, "before_cursor_execute", on)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", on)
    return seen
