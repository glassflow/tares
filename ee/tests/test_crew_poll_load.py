# Tares enterprise licence, see ee/LICENSE
"""The crew's polling and the console's tabs at once, against Postgres a network away (TR-1828, TR-1829).

The cell is the factory seed (`factory_seed.seed`). Every round trip to Postgres goes through the
proxy of `tests/pg_wire.py`, which holds it back so that one round trip costs about ROUND_TRIP_MS, as
a cloud cell's database through PgBouncer does (the proxy's own cost is measured first and taken off
the delay; the run prints what one round trip cost). Two loads run, LOAD_SECONDS each:

- factory-like: 9 crew stations, each making one watch tick (the 6 calls of TICK, one after another)
  a minute, at times of its own, and 3 console tabs that read a page every 15 seconds;
- stress: 12 stations that tick together every 2 seconds, and 2 tabs every 5 seconds.

Each request records its time, the time it waited for a connection of the pool, and its status; a
timer measures how late the event loop runs (its lag). The in-process caches are cleared before every
tab's read, so a page is read as a cache would miss it.

It fails on any 5xx. The timings are measured and printed but do not fail it: on a shared CI runner the
same code reads 5 ms one run and 12 the next, so a millisecond limit there says nothing about the code.
With --enforce-timing (a quiet machine, by hand) these become limits:
- stress: the pool wait p95 over STRESS_POOL_WAIT_P95 or the event loop lag p95 over STRESS_LOOP_LAG_P95;
- factory-like: a route's p95 over its entry in FACTORY_P95 times SLACK and times how much slower this
  machine is than the one the entries were taken on (`calibrate` of test_factory_page_times, never
  under 1), or a route with no entry.
Speed is judged by round trips (test_factory_round_trips) and on a cell, not by CI's clock.

Postgres only: without TARES_TEST_PG it prints a line and passes.

Run: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_crew_poll_load.py
"""
import asyncio
import collections
import contextvars
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

ROUND_TRIP_MS = 2.0
LOAD_SECONDS = 20.0
STRESS_POOL_WAIT_P95 = 5.0          # ms
STRESS_LOOP_LAG_P95 = 10.0          # ms, the plan's target; a limit only with --enforce-timing
SLACK = 1.5                         # how far over its FACTORY_P95 entry a route may read on a slower machine

TICK = ("/api/crew/context/asks", "/api/crew/settings", "/api/desk", "/api/grants", "/api/crew/projects",
        "/api/crew/pace")
TABS = ("/api/home", "/api/factory/crew", "/api/factory/projects/{p}", "/api/factory/tickets?sort=open&limit=200")

# p95 in ms of each route under the factory-like load: the run on tares2/TR-1821, before the pool,
# the ping and the event loop changed (TR-1829), so no route reads slower than it did. A PR that
# moves one says why.
FACTORY_P95: dict = {
    "/api/crew/context/asks": 48,
    "/api/crew/pace": 78,
    "/api/crew/projects": 832,
    "/api/crew/settings": 45,
    "/api/desk": 83,
    "/api/factory/crew": 408,
    "/api/factory/projects/{p}": 722,
    "/api/grants": 46,
    "/api/home": 617,
}

P = F = 0


ENFORCE_TIMING = "--enforce-timing" in sys.argv


def timing(label, cond, detail=""):
    """A timing limit: a check with --enforce-timing, else a printed measurement that fails nothing."""
    if ENFORCE_TIMING:
        ck(label, cond, detail)
    else:
        print(("  ok   " if cond else "  over ") + label + ("" if cond else f"  {detail}") + "  (timing, not a gate)")


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def pct(values, q):
    v = sorted(values)
    return v[min(len(v) - 1, int(q * len(v)))] if v else 0.0


def proxy_cost(pg_wire, target: str) -> float:
    """ms one round trip costs through the proxy when it adds no delay."""
    import psycopg
    w = pg_wire.start(target)
    try:
        with psycopg.connect(w.dsn, autocommit=True, prepare_threshold=None) as c:
            c.execute("SELECT 1")
            t = time.perf_counter()
            for _ in range(200):
                c.execute("SELECT 1")
            return (time.perf_counter() - t) * 1000 / 200
    finally:
        w.stop()


async def main() -> int:
    target = os.environ.get("TARES_TEST_PG")
    if not target:
        print("skipped: the load is run on Postgres only (TARES_TEST_PG is not set)")
        return 0
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(REPO, "tests"))
    import pg_wire
    base = proxy_cost(pg_wire, target)
    wire = pg_wire.start(target, delay_ms=max(0.0, ROUND_TRIP_MS - base))
    import sitecustomize                         # tests/pg_harness: the cell's schema, through the proxy
    sitecustomize.DSN = wire.dsn
    import httpx
    import test_factory_page_times as pt
    import factory_seed as fs
    import fake_lore
    from sqlalchemy import text

    pt.guard_network()
    pt.fake_services(fake_lore.FakeLore())
    from tares.daemon import make_app
    fs.freeze_clock()
    app = make_app()
    store = pt.STORE = app.state.store
    req: contextvars.ContextVar = contextvars.ContextVar("load_request", default=None)
    pool = store.sessions_db.engine.pool
    get = pool._do_get

    def timed_get():
        t = time.perf_counter()
        try:
            return get()
        finally:
            r = req.get()
            if r is not None:
                r["wait"] += time.perf_counter() - t
    pool._do_get = timed_get
    async with app.router.lifespan_context(app):
        root = {"Authorization": f"Bearer {pt.TOKEN}"}
        cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=120)
        r = await cx.post("/api/keys", headers=root, json={"name": "sam-laptop", "scopes": ["admin"],
                                                           "person": {"email": "sam-times@example.com", "name": "Sam"}})
        assert r.status_code in (200, 201), r.text
        sam = {"Authorization": f"Bearer {r.json()['secret']}"}
        made = fs.seed(store, log=lambda *_: None)
        caches = pt.caches()
        cx.headers.update(sam)
        ids = await pt.fixtures(cx, made)
        with store.sessions_db.read() as c:
            c.execute(text("SELECT 1"))
            t = time.perf_counter()
            for _ in range(100):
                c.execute(text("SELECT 1"))
            per = (time.perf_counter() - t) * 10
        print(f"one round trip through the proxy: {per:.2f} ms (the proxy alone {base:.2f} ms); "
              f"pool {pool.size()} + {pool._max_overflow}")

        async def call(path: str, recs: dict):
            rec = {"wait": 0.0}
            tok = req.set(rec)
            t = time.perf_counter()
            try:
                resp = await cx.get(path)
                status = resp.status_code
            except Exception:  # noqa: BLE001 - a request that raised counts as a 5xx
                status = 599
            finally:
                req.reset(tok)
            recs[path.replace(ids["p"], "{p}")].append((time.perf_counter() - t) * 1000)
            recs[("wait", path.replace(ids["p"], "{p}"))].append(rec["wait"] * 1000)
            recs[("status", path.replace(ids["p"], "{p}"))].append(status)

        async def run(name, stations, tick_every, aligned, tabs, tab_every):
            recs: dict = collections.defaultdict(list)
            lag: list = []
            rnd = random.Random(7)
            stop = time.perf_counter() + LOAD_SECONDS

            async def loop_lag():
                while True:
                    t = time.perf_counter()
                    await asyncio.sleep(0.005)
                    lag.append((time.perf_counter() - t - 0.005) * 1000)

            async def station():
                if not aligned:
                    # a tick a minute at a time of its own: in a 20 second run about a third tick
                    wait = rnd.uniform(0, tick_every)
                    if wait >= stop - time.perf_counter():
                        return                     # its tick falls after the run
                    await asyncio.sleep(wait)
                while time.perf_counter() < stop:
                    for p in TICK:
                        await call(p, recs)
                    await asyncio.sleep(min(tick_every, max(0.0, stop - time.perf_counter())))

            async def tab(i):
                page = TABS[i % len(TABS)].format(**ids)
                await asyncio.sleep(rnd.uniform(0, tab_every) if not aligned else 0)
                while time.perf_counter() < stop:
                    for _, clear in caches:
                        clear()
                    await call(page, recs)
                    await asyncio.sleep(min(tab_every, max(0.0, stop - time.perf_counter())))

            lt = asyncio.create_task(loop_lag())
            t0 = wire.counts()["round_trips"]
            w0 = time.perf_counter()
            await asyncio.gather(*[station() for _ in range(stations)], *[tab(i) for i in range(tabs)])
            wall = time.perf_counter() - w0
            lt.cancel()
            trips = wire.counts()["round_trips"] - t0
            routes = [k for k in recs if isinstance(k, str)]
            total = sum(len(recs[k]) for k in routes)
            print(f"\n== {name}: {stations} stations, {tabs} tabs, {wall:.0f} s: {total} requests "
                  f"({total / wall:.1f}/s), {trips / wall:.0f} round trips/s ==")
            out = {}
            waits_all = []
            for k in sorted(routes):
                ms = recs[k]
                wt = recs[("wait", k)]
                waits_all += wt
                bad = sum(s >= 500 for s in recs[("status", k)])
                out[k] = {"n": len(ms), "p50": pct(ms, .5), "p95": pct(ms, .95), "wait_p95": pct(wt, .95), "bad": bad}
                print(f"  {k:<44} n={len(ms):>4} p50 {pct(ms, .5):>6.0f} p95 {pct(ms, .95):>6.0f} ms | "
                      f"pool wait p95 {pct(wt, .95):>6.1f} ms | 5xx {bad}")
            res = {"routes": out, "wait_p95": pct(waits_all, .95), "lag_p95": pct(lag, .95), "lag_max": max(lag or [0])}
            print(f"  pool wait p95 {res['wait_p95']:.1f} ms; event loop lag p95 {res['lag_p95']:.1f} ms, "
                  f"max {res['lag_max']:.0f} ms")
            return res

        factory = await run("factory-like", 9, 60.0, False, 3, 15.0)
        stress = await run("stress", 12, 2.0, True, 2, 5.0)
        await cx.aclose()
    wire.stop()

    print()
    for name, res in (("factory-like", factory), ("stress", stress)):
        for k, v in res["routes"].items():
            ck(f"{name}: {k} answered no 5xx", v["bad"] == 0, f"{v['bad']} of {v['n']}")
    timing(f"stress: pool wait p95 {stress['wait_p95']:.1f} ms under {STRESS_POOL_WAIT_P95} ms",
       stress["wait_p95"] < STRESS_POOL_WAIT_P95)
    timing(f"stress: event loop lag p95 {stress['lag_p95']:.1f} ms under {STRESS_LOOP_LAG_P95} ms",
       stress["lag_p95"] < STRESS_LOOP_LAG_P95)
    speed = max(1.0, min(pt.calibrate() for _ in range(3)) / pt.CALIBRATION_REF)
    for k, v in factory["routes"].items():
        lim = FACTORY_P95.get(k)
        if lim is None:
            timing(f"factory-like: {k} has a recorded p95", False, f"measured {v['p95']:.0f} ms")
            continue
        timing(f"factory-like: {k} p95 {v['p95']:.0f} ms within {lim} ms x {SLACK} x speed {speed:.2f}",
           v["p95"] <= lim * SLACK * speed)
    if "--record" in sys.argv:
        print("FACTORY_P95 = {")
        for k, v in factory["routes"].items():
            print(f'    "{k}": {round(v["p95"])},')
        print("}")
    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
