# Tares enterprise licence, see ee/LICENSE
"""The crew's polling and the console's tabs at once, against Postgres a network away (TR-1828, TR-1829).

The cell is the factory seed (`factory_seed.seed`). Every round trip to Postgres goes through the
proxy of `tests/pg_wire.py`, which holds it back so that one round trip costs about ROUND_TRIP_MS, as
a cloud cell's database through PgBouncer does (the proxy's own cost is measured first and taken off
the delay; the run prints what one round trip cost). Two loads run:

- factory-like, FACTORY_SECONDS: 9 crew stations, each making one watch tick (the 6 calls of TICK, one
  after another) a minute, at times of its own, and 3 console tabs that read a page every 15 seconds,
  each tab moving to the next page of TABS on every read;
- stress, LOAD_SECONDS: 12 stations that tick together every 2 seconds, and 2 tabs every 5 seconds.

Each request records its time, the time it waited for a connection of the pool, and its status; a
timer measures how late the event loop runs (its lag). The in-process caches are cleared before every
tab's read, so a page is read as a cache would miss it.

It fails on any 5xx. The timings are measured and printed but do not fail it: on a shared CI runner the
same code reads 5 ms one run and 12 the next, so a millisecond limit there says nothing about the code.
With --enforce-timing (a quiet machine, by hand) these become limits:
- stress: the pool wait p95 over STRESS_POOL_WAIT_P95 or the event loop lag p95 over STRESS_LOOP_LAG_P95;
- either: a store call that waited THREAD_WAIT_MAX or more for one of the loop's worker threads while
  every one was busy (the calls holding them are printed: a background job that fills them stalls every
  request; a long wait with threads free is printed too, but it is the interpreter lock, not the pool);
- factory-like: a polled crew route's p95 over POLLED_P95 (100 ms), a console tab's over CONSOLE_P95
  (250 ms), each times how much slower this machine is than the one the limits were set on
  (`calibrate` of test_factory_page_times, never under 1). A route in FACTORY_OVER is held to its
  measured p95 times SLACK instead.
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
LOAD_SECONDS = 20.0                 # the stress load
FACTORY_SECONDS = 90.0              # the factory-like load: long enough for each tab page to be read several times
STRESS_POOL_WAIT_P95 = 5.0          # ms
STRESS_LOOP_LAG_P95 = 10.0          # ms, the plan's target; a limit only with --enforce-timing
THREAD_WAIT_MAX = 100.0             # ms a store call may wait for a worker thread; a limit only with --enforce-timing
SLACK = 1.5                         # how far over its FACTORY_OVER p95 a route may read on a slower machine

TICK = ("/api/crew/context/asks", "/api/crew/settings", "/api/desk", "/api/grants", "/api/crew/projects",
        "/api/crew/pace")
TABS = ("/api/home", "/api/factory/crew", "/api/factory/projects/{p}", "/api/factory/tickets?sort=open&limit=200")

# The factory-like load's limits (TARES-2-DB-PLAN.md, PR 2): a route the crew polls answers within
# POLLED_P95 at the p95, a console tab within CONSOLE_P95, times how much slower this machine is.
POLLED_P95 = 100
CONSOLE_P95 = 250
# Routes over their limit today, with the highest p95 measured in four runs (ms) and why; each is held to that p95 times
# SLACK instead. The time left is the Python that turns the sets' rows into the page, not round trips
# (TR-1830 says so in its report).
FACTORY_OVER = {
    "/api/crew/projects": (169, "9 round trips; the rest is building every hand-over's repos and "
                                "progress from the tickets of every project"),
    "/api/factory/projects/{p}": (316, "28 round trips; the rest is the stations' roll-up and the "
                                       "waiting list built from the sets in Python"),
    "/api/home": (544, "27 round trips; read here as a miss of its 5 s cache, which stays as the one "
                       "exception to rule 4 because of this (plan, PR 3, second case)"),
    "/api/factory/tickets?sort=open&limit=200": (319, "25 round trips; the rest is 200 ticket cards "
                                                      "built in Python"),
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

    import concurrent.futures

    class TimedExecutor(concurrent.futures.ThreadPoolExecutor):
        """The loop's worker threads (asyncio.to_thread), timing how long a request's store call
        waits for a free one."""
        running: dict = {}
        held: list = []

        def submit(self, fn, /, *args, **kwargs):
            rec, t = req.get(), time.perf_counter()
            inner = getattr(fn, "args", None)
            name = getattr(inner[0], "__qualname__", repr(inner[0])) if inner else repr(fn)

            def timed():
                start = time.perf_counter()
                if rec is not None:
                    rec["thread"] += start - t
                if start - t >= THREAD_WAIT_MAX / 1000:
                    TimedExecutor.held.append((start - t, sorted(
                        (f"{n} {(start - s0) * 1000:.0f} ms" for n, s0 in list(TimedExecutor.running.values())),
                        key=lambda x: x)))
                key = object()
                TimedExecutor.running[key] = (name, start)
                try:
                    return fn(*args, **kwargs)
                finally:
                    TimedExecutor.running.pop(key, None)
            return super().submit(timed)
    workers = TimedExecutor()
    asyncio.get_running_loop().set_default_executor(workers)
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
            rec = {"wait": 0.0, "thread": 0.0}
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
            recs[("thread", path.replace(ids["p"], "{p}"))].append(rec["thread"] * 1000)
            recs["slow"].append((time.perf_counter(), path.replace(ids["p"], "{p}"),
                                 (time.perf_counter() - t) * 1000, rec["thread"] * 1000, rec["wait"] * 1000))
            recs[("status", path.replace(ids["p"], "{p}"))].append(status)

        async def run(name, stations, tick_every, aligned, tabs, tab_every, seconds):
            recs: dict = collections.defaultdict(list)
            lag: list = []
            rnd = random.Random(7)
            stop = time.perf_counter() + seconds

            async def loop_lag():
                while True:
                    t = time.perf_counter()
                    await asyncio.sleep(0.005)
                    lag.append((time.perf_counter() - t - 0.005) * 1000)

            async def station():
                if not aligned:
                    # a tick a minute at a time of its own
                    wait = rnd.uniform(0, tick_every)
                    if wait >= stop - time.perf_counter():
                        return                     # its tick falls after the run
                    await asyncio.sleep(wait)
                while time.perf_counter() < stop:
                    for p in TICK:
                        await call(p, recs)
                    await asyncio.sleep(min(tick_every, max(0.0, stop - time.perf_counter())))

            async def tab(i):
                # each tab moves to the next page on every read, so every page is read by every tab
                # and gets several samples, not one
                k = i
                await asyncio.sleep(rnd.uniform(0, tab_every) if not aligned else 0)
                while time.perf_counter() < stop:
                    for _, clear in caches:
                        clear()
                    await call(TABS[k % len(TABS)].format(**ids), recs)
                    k += 1
                    await asyncio.sleep(min(tab_every, max(0.0, stop - time.perf_counter())))

            from tares import session_store
            session_store.ON_LOOP.clear()          # the seed's places would fill it and hide the load's
            on_loop_before = {}
            lt = asyncio.create_task(loop_lag())
            t0 = wire.counts()["round_trips"]
            w0 = time.perf_counter()
            await asyncio.gather(*[station() for _ in range(stations)], *[tab(i) for i in range(tabs)])
            wall = time.perf_counter() - w0
            lt.cancel()
            trips = wire.counts()["round_trips"] - t0
            routes = [k for k in recs if isinstance(k, str) and k != "slow"]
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
                      f"pool wait p95 {pct(wt, .95):>6.1f} ms | thread wait p95 {pct(recs[('thread', k)], .95):>6.1f} "
                      f"ms | 5xx {bad}")
            held = list(TimedExecutor.held)
            for w, names in TimedExecutor.held:
                print(f"  a call waited {w * 1000:.0f} ms for a worker thread; the {len(names)} running: "
                      + "; ".join(names[:40]))
            TimedExecutor.held.clear()
            for at, k, ms, th, wt in recs["slow"]:
                if ms > (POLLED_P95 if k in TICK else CONSOLE_P95) and k not in FACTORY_OVER:
                    print(f"  slow at {at - w0:6.1f} s: {k} {ms:.0f} ms (thread wait {th:.0f}, pool wait {wt:.0f})")
            res = {"routes": out, "held": held, "max_workers": workers._max_workers, "wait_p95": pct(waits_all, .95), "lag_p95": pct(lag, .95), "lag_max": max(lag or [0]),
                   "on_loop": {w: n - on_loop_before.get(w, 0) for w, n in session_store.ON_LOOP.items()
                               if n > on_loop_before.get(w, 0)}}
            for where, n in sorted(res["on_loop"].items(), key=lambda x: -x[1]):
                print(f"  on the event loop: {n:>4}  {where}")
            print(f"  pool wait p95 {res['wait_p95']:.1f} ms; event loop lag p95 {res['lag_p95']:.1f} ms, "
                  f"max {res['lag_max']:.0f} ms")
            return res

        factory = await run("factory-like", 9, 60.0, False, 3, 15.0, FACTORY_SECONDS)
        stress = await run("stress", 12, 2.0, True, 2, 5.0, LOAD_SECONDS)
        await cx.aclose()
    wire.stop()

    print()
    for name, res in (("factory-like", factory), ("stress", stress)):
        for k, v in res["routes"].items():
            ck(f"{name}: {k} answered no 5xx", v["bad"] == 0, f"{v['bad']} of {v['n']}")
    for name, res in (("factory-like", factory), ("stress", stress)):
        ck(f"{name}: no statement ran on the event loop (a route's or a background job's)",
           not res["on_loop"], "; ".join(f"{n}x {w}" for w, n in res["on_loop"].items()))
    for name, res in (("factory-like", factory), ("stress", stress)):
        # only a wait while every worker thread was busy is the pool running out; a wait with threads
        # free is the interpreter lock held by one long call, which the lines above print
        full = [w for w, names in res["held"] if len(names) >= res["max_workers"]]
        worst = max(full, default=0.0)
        timing(f"{name}: no store call waited {THREAD_WAIT_MAX} ms or more for a worker thread while all "
               f"{res['max_workers']} were busy " + (f"(the longest {worst * 1000:.0f} ms)" if worst else "(none did)"),
               worst * 1000 < THREAD_WAIT_MAX)
    timing(f"stress: pool wait p95 {stress['wait_p95']:.1f} ms under {STRESS_POOL_WAIT_P95} ms",
       stress["wait_p95"] < STRESS_POOL_WAIT_P95)
    timing(f"stress: event loop lag p95 {stress['lag_p95']:.1f} ms under {STRESS_LOOP_LAG_P95} ms",
       stress["lag_p95"] < STRESS_LOOP_LAG_P95)
    speed = max(1.0, min(pt.calibrate() for _ in range(3)) / pt.CALIBRATION_REF)
    for k, v in factory["routes"].items():
        if k in FACTORY_OVER:
            lim = FACTORY_OVER[k][0] * SLACK
            timing(f"factory-like: {k} p95 {v['p95']:.0f} ms within its measured {FACTORY_OVER[k][0]} ms "
                   f"x {SLACK} x speed {speed:.2f} (over its target)", v["p95"] <= lim * speed)
            continue
        lim = POLLED_P95 if k in TICK else CONSOLE_P95
        timing(f"factory-like: {k} p95 {v['p95']:.0f} ms within {lim} ms x speed {speed:.2f}",
               v["p95"] <= lim * speed)
    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
