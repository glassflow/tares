"""The session store's metrics on /metrics (TR-1829): how long a read waited for a connection
(`tares_db_pool_wait_seconds`), how many connections are lent out (`tares_db_pool_in_use`, Postgres),
the statements and round trips of each route (`tares_db_statements_total{route}`,
`tares_db_round_trips_total{route}`), and the statements that ran on the event loop
(`tares_db_on_loop_statements_total`). Also the pool's size from TARES_DB_POOL.

On SQLite and on Postgres (TARES_TEST_PG with tests/pg_harness on PYTHONPATH). On Postgres a read
runs at AUTOCOMMIT, so a route that only reads makes as many round trips as it runs statements;
a write adds its BEGIN and its COMMIT.

Run: .venv/bin/python tests/test_db_metrics.py
"""
import asyncio
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()
os.environ["TARES_HOME"] = tempfile.mkdtemp(prefix="tares-db-metrics-")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "db-metrics-token"
for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "TARES_CATALOG"):
    os.environ.pop(var, None)

import httpx  # noqa: E402

PASS = FAIL = 0


def ck(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


def sample(body: str, name: str, **labels) -> float | None:
    for line in body.splitlines():
        if not line.startswith(name + "{") and not line.startswith(name + " "):
            continue
        m = re.match(r"^(\S+?)(\{(.*)\})? (\S+)$", line)
        if not m:
            continue
        got = dict(re.findall(r'(\w+)="([^"]*)"', m.group(3) or ""))
        if all(got.get(k) == v for k, v in labels.items()):
            return float(m.group(4))
    return None


def pool_size_from_env():
    print("== TARES_DB_POOL ==")
    from tares.session_store.engine import DEFAULT_POOL, pool_size
    ck("the default is 10,10", pool_size("") == DEFAULT_POOL == (10, 10), str(pool_size("")))
    ck("size,overflow is read", pool_size("4,6") == (4, 6))
    for bad in ("4", "a,b", "0,3", "3,-1", "1,2,3"):
        ck(f"{bad!r} gives the default", pool_size(bad) == DEFAULT_POOL, str(pool_size(bad)))


async def main():
    pool_size_from_env()
    from tares.daemon import make_app
    from tares import session_store
    app = make_app()
    store = app.state.store
    pg = store.sessions_db.dialect == "postgresql"
    print(f"== on {store.sessions_db.dialect} ==")
    if pg:
        pool = store.sessions_db.engine.pool
        ck("the pool is 10 and 10 more", (pool.size(), pool._max_overflow) == (10, 10),
           f"{pool.size()}, {pool._max_overflow}")
        ck("no ping before a checkout", not pool._pre_ping)
        ck("a connection is replaced after 5 minutes", pool._recycle == 300, str(pool._recycle))
    root = {"Authorization": f"Bearer {TOKEN}"}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=root, timeout=30) as cx:
            before = (await cx.get("/metrics")).text
            waits = sample(before, "tares_db_pool_wait_seconds_count") or 0
            for _ in range(3):
                r = await cx.get("/api/people")
                ck("GET /api/people answers", r.status_code == 200, r.text[:200])
            r = await cx.post("/api/keys", json={"name": "metrics-key", "scopes": ["read"]})
            ck("POST /api/keys answers", r.status_code in (200, 201), r.text[:200])
            body = (await cx.get("/metrics")).text
            ck("the pool wait is observed for each checkout",
               (sample(body, "tares_db_pool_wait_seconds_count") or 0) >= waits + 3,
               str(sample(body, "tares_db_pool_wait_seconds_count")))
            stmts = sample(body, "tares_db_statements_total", route="/api/people")
            trips = sample(body, "tares_db_round_trips_total", route="/api/people")
            ck("the statements of /api/people are counted under its route", (stmts or 0) >= 3, str(stmts))
            if pg:
                ck("a route that reads makes a round trip per statement", trips == stmts, f"{trips} {stmts}")
                wstmts = sample(body, "tares_db_statements_total", route="/api/keys")
                wtrips = sample(body, "tares_db_round_trips_total", route="/api/keys")
                ck("a write adds its BEGIN and COMMIT", wtrips is not None and wstmts is not None
                   and wtrips >= wstmts + 2, f"{wtrips} {wstmts}")
                ck("the connections lent out are a gauge",
                   sample(body, "tares_db_pool_in_use") is not None)
            else:
                ck("on SQLite the round trips are at least the statements", (trips or 0) >= (stmts or 0))
            ck("the statements on the event loop are a counter",
               sample(body, "tares_db_on_loop_statements_total") is not None)
            ck("the requests ran no statement on the event loop",
               not [w for w in session_store.ON_LOOP if "guard.py" in w or "routes/" in w],
               str(session_store.ON_LOOP))

            # a statement on the loop is counted, and named
            print("== a statement on the event loop ==")
            n = sample(body, "tares_db_on_loop_statements_total") or 0
            here: list = []
            token = session_store.ON_LOOP_HERE.set(here)
            try:
                store.get_setting("nothing")       # this coroutine runs on the loop
            finally:
                session_store.ON_LOOP_HERE.reset(token)
            body = (await cx.get("/metrics")).text
            ck("it is counted", (sample(body, "tares_db_on_loop_statements_total") or 0) >= n + 1,
               str(sample(body, "tares_db_on_loop_statements_total")))
            ck("it is named by the code that ran it",
               bool(here) and all("test_db_metrics.py" in w for w in here), str(here))
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
