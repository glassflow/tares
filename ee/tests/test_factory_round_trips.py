# Tares enterprise licence, see ee/LICENSE
"""How many round trips to Postgres each route makes, counted on the wire (TR-1828, TR-1829).

A route's time on a cloud cell is mostly its round trips to the database: at 2 ms each, one after
another, 100 of them are 200 ms of waiting. A statement counter in the app sees only the statements;
this test puts a proxy (`tests/pg_wire.py`) between the app and Postgres and counts every request the
app sends and waits on, which includes a pool's ping, BEGIN and COMMIT.

The cell is the factory seed (`factory_seed.seed`, the row counts of the real factory cell). One person
who signs in with an admin key reads every route in ROUTES: the console's routes (the ROUTES of
`test_factory_page_times.py`, plus a few the console opens that it does not time) and the routes the
crew calls (CREW_ROUTES). Each route is called twice, with the in-process caches cleared before each
call, and the lower count is kept, so that a background job's statements do not land in a route's
count. Per route it records:

- statements: what SQLAlchemy runs on the session store's engine for that request;
- round trips: what the proxy counted, by kind (ping, begin, commit, rollback, statement);
- tables: the session store's tables the statements name after FROM or JOIN.

The rules:
- BUDGET holds each route's (statements, round trips). Over either fails. Far under fails too, so the
  budget follows the code: a route more than SLACK under its round trips asks for the budget to be lowered.
- No pool ping: a route whose round trips hold a ping fails.
- Round trips are the statements plus 2 for each transaction block (its BEGIN and COMMIT), nothing else.
- The growth run: the same routes on a second cell (GROWN: 4 times the projects, every one handed over,
  20 more people). A route whose count differs between the two cells fails, unless GROWS names it with
  the reason it grows; an entry in GROWS for a route that no longer grows fails.

Postgres only: without TARES_TEST_PG it prints a line and passes. The two cells are seeded and read in
two child processes at once (`--cell factory` and `--cell grown`), each writing its counts to a file.
`--record` prints BUDGET and GROWS as measured, for a PR that moves a count (it says why).

Run: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_factory_round_trips.py
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

SLACK = 0.10          # a route this far under its budget's round trips asks for the budget to be lowered
SLACK_MIN = 2         # and by at least this many

# Routes of the console that test_factory_page_times does not time, which TR-1828 counts.
MORE_CONSOLE_ROUTES = [
    ("home_team", "/api/home?projects=team", lambda d: d["projects"]),
    ("project_tickets_list", "/api/factory/tickets?project={p}&limit=25", lambda d: d["tickets"]),
    ("reviews_project", "/api/factory/reviews?project={p}", lambda d: isinstance(d, dict)),
    ("report_plain", "/api/factory/report", lambda d: isinstance(d, dict)),
    ("factory_integrations", "/api/factory/integrations", lambda d: isinstance(d, dict)),
]

# The routes the crew calls (TR-1827's table "Called by the crew").
CREW_ROUTES = [
    ("crew_context_asks", "/api/crew/context/asks", lambda d: "asks" in d),
    ("crew_settings", "/api/crew/settings", lambda d: isinstance(d, dict)),
    ("crew_desk", "/api/desk", lambda d: isinstance(d, (dict, list))),
    ("crew_grants", "/api/grants", lambda d: isinstance(d, (dict, list))),
    ("crew_projects", "/api/crew/projects", lambda d: isinstance(d, (dict, list))),
    ("crew_pace", "/api/crew/pace", lambda d: "level" in d),
    ("crew_monitoring_headers", "/api/factory/monitoring/headers", lambda d: isinstance(d, dict)),
    ("crew_launch", "/api/factory/stations/{station}/launch?role=builder&project={p}", lambda d: d["command"]),
    ("crew_review_queue", "/api/review-queue", lambda d: isinstance(d, (dict, list))),
    ("crew_ticket_messages", "/api/projects/{p}/tickets/{t}/messages", lambda d: isinstance(d, (dict, list))),
    ("crew_ticket", "/api/projects/{p}/tickets/{t}", lambda d: isinstance(d, dict)),
    ("crew_tickets", "/api/projects/{p}/tickets", lambda d: isinstance(d, (dict, list))),
    ("crew_brief", "/api/projects/{p}/tickets/{t}/brief", lambda d: isinstance(d, dict)),
    ("crew_builder_brief", "/api/projects/{p}/tickets/{t}/builder-brief", lambda d: isinstance(d, dict)),
    ("crew_my_work", "/api/crew/my-work", lambda d: isinstance(d, dict)),
    ("crew_standup", "/api/crew/standup", lambda d: isinstance(d, dict)),
    ("crew_milestones", "/api/projects/{p}/milestones", lambda d: isinstance(d, dict)),
    ("crew_project_docs", "/api/projects/{p}/docs", lambda d: isinstance(d, (dict, list))),
    ("crew_crew", "/api/crew", lambda d: isinstance(d, (dict, list))),
    ("crew_desk_answered", "/api/desk/answered", lambda d: isinstance(d, (dict, list))),
    ("crew_merge_ready", "/api/factory/merge-ready", lambda d: isinstance(d, (dict, list))),
    ("crew_release_ready", "/api/factory/release-ready", lambda d: isinstance(d, (dict, list))),
    ("crew_integrations_effective", "/api/factory/integrations/effective", lambda d: isinstance(d, dict)),
    ("crew_project", "/api/projects/{p}", lambda d: isinstance(d, dict)),
    ("crew_project_crew", "/api/projects/{p}/crew", lambda d: isinstance(d, dict)),
]

# Routes whose count is allowed to be different on the two cells, each with why. It must be empty once
# every route reads each table once (TR-1828, PR 2).
GROWS: dict = {
    "home": "72 round trips on the factory cell, 74 on the grown one: it reads per row (TR-1828, PR 2)",
    "projects": "68 round trips on the factory cell, 71 on the grown one: it reads per row (TR-1828, PR 2)",
    "project": "82 round trips on the factory cell, 84 on the grown one: it reads per row (TR-1828, PR 2)",
    "project_big": "82 round trips on the factory cell, 84 on the grown one: it reads per row (TR-1828, PR 2)",
    "milestone_summary": "108 round trips on the factory cell, 78 on the grown one: it reads per row (TR-1828, PR 2)",
    "project_merge_queue": "42 round trips on the factory cell, 44 on the grown one: it reads per row (TR-1828, PR 2)",
    "project_tickets": "68 round trips on the factory cell, 71 on the grown one: it reads per row (TR-1828, PR 2)",
    "ticket_big": "36 round trips on the factory cell, 35 on the grown one: it reads per row (TR-1828, PR 2)",
    "tickets": "70 round trips on the factory cell, 72 on the grown one: it reads per row (TR-1828, PR 2)",
    "tickets_list": "70 round trips on the factory cell, 71 on the grown one: it reads per row (TR-1828, PR 2)",
    "reviews": "35 round trips on the factory cell, 42 on the grown one: it reads per row (TR-1828, PR 2)",
    "report": "41 round trips on the factory cell, 89 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew": "42 round trips on the factory cell, 41 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_member": "57 round trips on the factory cell, 150 on the grown one: it reads per row (TR-1828, PR 2)",
    "docs": "39 round trips on the factory cell, 132 on the grown one: it reads per row (TR-1828, PR 2)",
    "doc": "42 round trips on the factory cell, 135 on the grown one: it reads per row (TR-1828, PR 2)",
    "settings": "111 round trips on the factory cell, 238 on the grown one: it reads per row (TR-1828, PR 2)",
    "projects_list": "73 round trips on the factory cell, 259 on the grown one: it reads per row (TR-1828, PR 2)",
    "setup": "87 round trips on the factory cell, 121 on the grown one: it reads per row (TR-1828, PR 2)",
    "home_team": "72 round trips on the factory cell, 74 on the grown one: it reads per row (TR-1828, PR 2)",
    "project_tickets_list": "68 round trips on the factory cell, 71 on the grown one: it reads per row (TR-1828, PR 2)",
    "report_plain": "41 round trips on the factory cell, 89 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_grants": "5 round trips on the factory cell, 4 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_projects": "96 round trips on the factory cell, 76 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_tickets": "101 round trips on the factory cell, 71 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_builder_brief": "33 round trips on the factory cell, 34 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_my_work": "48 round trips on the factory cell, 99 on the grown one: it reads per row (TR-1828, PR 2)",
    "crew_milestones": "106 round trips on the factory cell, 76 on the grown one: it reads per row (TR-1828, PR 2)",
}

# (statements, round trips) of each route on the factory seed, Postgres. Filled from a run with --record.
BUDGET: dict = {
    "whoami": (2, 2),
    "licence": (3, 3),
    "health": (1, 1),
    "capabilities": (18, 18),
    "brain": (8, 8),
    "setup_progress": (48, 64),
    "home": (62, 72),
    "answers": (5, 5),
    "answer_item": (5, 5),
    "projects": (56, 68),
    "project": (70, 82),
    "project_big": (70, 82),
    "milestone_summary": (106, 108),
    "other_project_summary": (11, 11),
    "project_github": (8, 10),
    "project_merge_queue": (36, 42),
    "project_docs": (13, 13),
    "project_doc_open": (13, 13),
    "project_tickets": (56, 68),
    "ticket": (22, 26),
    "ticket_big": (32, 36),
    "tickets": (58, 70),
    "tickets_list": (58, 70),
    "reviews": (27, 35),
    "report": (37, 41),
    "crew": (38, 42),
    "crew_member": (53, 57),
    "crew_tool": (17, 21),
    "docs": (39, 39),
    "doc": (42, 42),
    "people": (11, 11),
    "brain_available": (5, 5),
    "brain_available_folders": (7, 7),
    "brain_folders": (6, 6),
    "brain_updates": (5, 5),
    "brain_decisions": (5, 5),
    "settings": (109, 111),
    "people_list": (3, 3),
    "settings_providers": (9, 9),
    "settings_usage": (2, 2),
    "settings_usage_model": (7, 7),
    "settings_claude_usage": (11, 11),
    "settings_keys": (30, 30),
    "projects_list": (73, 73),
    "areas": (6, 6),
    "slack_channels": (3, 3),
    "setup": (71, 87),
    "setup_github_repos": (3, 3),
    "github_integrations": (4, 4),
    "github_install_link": (4, 4),
    "me_slack": (5, 5),
    "slack_bot_token": (5, 5),
    "slack_signing_secret": (4, 4),
    "home_team": (62, 72),
    "project_tickets_list": (56, 68),
    "reviews_project": (29, 37),
    "report_plain": (37, 41),
    "factory_integrations": (42, 84),
    "crew_context_asks": (4, 4),
    "crew_settings": (5, 5),
    "crew_desk": (9, 9),
    "crew_grants": (5, 5),
    "crew_projects": (82, 96),
    "crew_pace": (8, 10),
    "crew_monitoring_headers": (9, 11),
    "crew_launch": (22, 26),
    "crew_review_queue": (12, 20),
    "crew_ticket_messages": (9, 9),
    "crew_ticket": (14, 18),
    "crew_tickets": (99, 101),
    "crew_brief": (22, 28),
    "crew_builder_brief": (29, 33),
    "crew_my_work": (48, 48),
    "crew_standup": (16, 16),
    "crew_milestones": (104, 106),
    "crew_project_docs": (10, 10),
    "crew_crew": (26, 30),
    "crew_desk_answered": (7, 7),
    "crew_merge_ready": (2, 2),
    "crew_release_ready": (2, 2),
    "crew_integrations_effective": (23, 51),
    "crew_project": (9, 9),
    "crew_project_crew": (19, 21),
}


def routes():
    import test_factory_page_times as pt
    return pt.ROUTES + MORE_CONSOLE_ROUTES + CREW_ROUTES


# ── the cell in a child process ────────────────────────────────────────────────────────────────

def grown_shape(base: dict) -> dict:
    """The factory shape with 4 times the projects (and their tickets and milestones), every project
    with tickets handed over, and 20 more people."""
    import copy
    s = copy.deepcopy(base)
    t, mix = s["tables"], s["mix"]
    for k in ("projects", "tickets", "milestones"):
        t[k] *= 4
    mix["project_status"] = {k: v * 4 for k, v in mix["project_status"].items()}
    # the 2 projects of other kinds stay 2: the rest of the 4 times are factory projects
    mix["project_status"]["active"] -= 6
    t["projects"] -= 6
    mix["projects_with_tickets"] *= 4
    t["handovers"] = mix["projects_with_tickets"]
    mix["handovers_finished"] = t["handovers"]      # every finished project with tickets, and the open ones
    t["people"] += 20
    return s


def table_names() -> set:
    from tares.session_store import tables
    return set(tables.metadata.tables)


_NAMED = re.compile(r'\b(?:FROM|JOIN)\s+"?([a-z_][a-z0-9_]*)"?', re.I)


def tables_of(statements: list, known: set) -> list:
    return sorted({m.group(1) for s in statements for m in _NAMED.finditer(s) if m.group(1) in known})


async def read_cell(which: str, out_path: str) -> None:
    import pg_wire
    target = os.environ["TARES_TEST_PG"]
    wire = pg_wire.start(target)
    import sitecustomize                         # tests/pg_harness: every Store's schema goes through the proxy
    sitecustomize.DSN = wire.dsn
    import contextvars
    import httpx
    import test_factory_page_times as pt
    import factory_seed as fs
    import fake_lore
    from sqlalchemy import event
    from tares import session_store

    pt.guard_network()
    lore = fake_lore.FakeLore()
    pt.fake_services(lore)
    from tares.daemon import make_app
    fs.freeze_clock()
    app = make_app()
    store = pt.STORE = app.state.store
    counter: contextvars.ContextVar = contextvars.ContextVar("round_trip_statements", default=None)

    def seen(conn, cursor, statement, parameters, context, executemany):
        got = counter.get()
        if got is not None:
            got.append(statement)

    known = table_names()
    root = {"Authorization": f"Bearer {pt.TOKEN}"}
    result = {"cell": which, "routes": {}}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=root,
                                     timeout=120) as cx:
            r = await cx.post("/api/keys", json={"name": "sam-laptop", "scopes": ["admin"],
                                                 "person": {"email": "sam-times@example.com", "name": "Sam"}})
            assert r.status_code in (200, 201), r.text
            sam = {"Authorization": f"Bearer {r.json()['secret']}"}
        t0 = time.time()
        shape = fs.SHAPE if which == "factory" else grown_shape(fs.SHAPE)
        made = fs.seed(store, shape=shape, log=lambda *_: None)
        result["seed_seconds"] = round(time.time() - t0)
        result["rows"] = {k: v for k, v in fs.counts(store, shape).items()
                          if k in ("projects", "tickets", "handovers", "people", "desk_items", "reviews",
                                   "review_findings", "merge_queue", "docs", "milestones", "sessions")}
        from sqlalchemy import func, select
        from tares.session_store.tables import handovers
        with store.sessions_db.read() as c:
            result["rows"]["handovers_finished"] = c.execute(
                select(func.count()).select_from(handovers).where(handovers.c.finished_at.is_not(None))).scalar()
        caches = pt.caches()

        async def quiet_wire(still: float = 0.3, longest: float = 30.0) -> None:
            """Return once the proxy has carried no round trip for `still` seconds (at most `longest`)."""
            end = time.time() + longest
            last, since = wire.counts()["round_trips"], time.time()
            while time.time() < end:
                await asyncio.sleep(0.05)
                now = wire.counts()["round_trips"]
                if now != last:
                    last, since = now, time.time()
                elif time.time() - since >= still:
                    return

        event.listen(store.sessions_db.engine, "before_cursor_execute", seen)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=sam,
                                     timeout=300) as cx:
            ids = await pt.fixtures(cx, made)
            # the crew's autonomy, which a station's launch spec needs (the seed sets none)
            r = await cx.put("/api/crew/settings", json={"autonomy": "L4-ship"})
            assert r.status_code == 200, r.text[:300]
            for name, template, has in routes():
                path = template.format(**ids)
                best = None
                seen: set = set()
                for attempt in range(3):
                    # two tries, and a third when they differ: a background job's statement on the wire
                    # lands in one try, never in the lowest of three
                    if attempt == 2 and len(seen) == 1:
                        break
                    for _, clear in caches:
                        clear()
                    # wait until nothing else is on the wire: the daemon's start-up jobs and a job a
                    # call started run on their own connections, and the proxy counts every round
                    # trip it carries, so a call measured while they still write takes their BEGINs,
                    # COMMITs and statements as its own (whoami, the first route, read 36 for 2)
                    await quiet_wire()
                    stmts: list = []
                    here: list = []
                    loop_token = session_store.ON_LOOP_HERE.set(here)
                    token = counter.set(stmts)
                    before = wire.counts()
                    try:
                        resp = await cx.get(path)
                    finally:
                        counter.reset(token)
                        session_store.ON_LOOP_HERE.reset(loop_token)
                    await asyncio.sleep(0.02)
                    trips = wire.since(before, wire.counts())
                    # the pool's ping is a SELECT 1 on the wire, as is /health's own statement: the
                    # pings are what reached Postgres beyond the statements the app ran
                    trips["ping"] = trips["ping"] + trips["statement"] - len(stmts)
                    trips["statement"] = len(stmts)
                    bad = pt.answers_with_content(resp, has)
                    on_loop = sorted(set(here))
                    rec = {"path": path, "status": resp.status_code, "bad": bad, "on_loop": on_loop,
                           "statements": len(stmts),
                           "round_trips": trips["round_trips"], "wire": trips, "tables": tables_of(stmts, known)}
                    seen.add((rec["round_trips"], rec["statements"]))
                    if best is None or (rec["round_trips"], rec["statements"]) < (best["round_trips"], best["statements"]):
                        best = rec
                result["routes"][name] = best
                print(f"  [{which}] {name:<28} {best['statements']:>4} statements {best['round_trips']:>4} round trips",
                      flush=True)
    # the app's own places: the test's seed and fixtures write from its coroutine on purpose
    result["on_loop_anywhere"] = {w: n for w, n in session_store.ON_LOOP.items()
                                  if "factory_seed.py" not in w and "test_factory_" not in w}
    wire.stop()
    with open(out_path, "w") as f:
        json.dump(result, f, indent=1, default=str)


# ── the parent: two cells, then the rules ──────────────────────────────────────────────────────

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def run_cells() -> dict:
    tmp = tempfile.mkdtemp(prefix="tares-round-trips-")
    procs = {}
    for which in ("factory", "grown"):
        out = os.path.join(tmp, f"{which}.json")
        procs[which] = (subprocess.Popen([sys.executable, os.path.abspath(__file__), "--cell", which, out]), out)
    cells = {}
    for which, (proc, out) in procs.items():
        code = proc.wait()
        if code != 0 or not os.path.exists(out):
            ck(f"the {which} cell was seeded and read", False, f"exit {code}")
            continue
        with open(out) as f:
            cells[which] = json.load(f)
    return cells


def record(cells: dict) -> None:
    base, grown = cells["factory"]["routes"], cells.get("grown", {}).get("routes", {})
    print("BUDGET = {")
    for name, r in base.items():
        print(f'    "{name}": ({r["statements"]}, {r["round_trips"]}),')
    print("}")
    print("GROWS = {")
    for name, r in base.items():
        g = grown.get(name)
        if g and (g["statements"], g["round_trips"]) != (r["statements"], r["round_trips"]):
            print(f'    "{name}": "{r["round_trips"]} round trips on the factory cell, {g["round_trips"]} on the grown one",')
    print("}")


def check(cells: dict) -> None:
    base = cells["factory"]
    print(f"factory cell: {base['rows']} (seeded in {base['seed_seconds']} s)")
    if "grown" in cells:
        print(f"grown cell: {cells['grown']['rows']} (seeded in {cells['grown']['seed_seconds']} s)")
    ck("the factory cell has 21 projects handed over, 14 of them finished",
       base["rows"]["handovers"] == 21 and base["rows"]["handovers_finished"] == 14, str(base["rows"]))
    names = [r[0] for r in routes()]
    ck("ROUTES names each route once", len(names) == len(set(names)))
    ck("BUDGET names only routes of ROUTES", set(BUDGET) <= set(names), str(sorted(set(BUDGET) - set(names))))
    ck("GROWS names only routes of ROUTES", set(GROWS) <= set(names), str(sorted(set(GROWS) - set(names))))
    print(f"\n  {'route':<28} {'statements':>10} {'trips':>6} {'ping':>5} {'blocks':>6}  {'budget':>9}  tables")
    for name in names:
        r = base["routes"].get(name)
        if r is None:
            ck(f"{name} was read", False)
            continue
        w = r["wire"]
        b = BUDGET.get(name)
        print(f"  {name:<28} {r['statements']:>10} {r['round_trips']:>6} {w['ping']:>5} {w['begin']:>6}  "
              f"{(str(b[0]) + '/' + str(b[1])) if b else '-':>9}  {len(r['tables'])}: {', '.join(r['tables'])}")
    print()
    for name in names:
        r = base["routes"].get(name)
        if r is None:
            continue
        w = r["wire"]
        ck(f"{name} answers 200 with content", r["bad"] is None, f"{r['path']} {r['bad']}")
        ck(f"{name} makes no pool ping", w["ping"] == 0, f"{w['ping']} pings in {r['round_trips']} round trips")
        ck(f"{name} runs no statement on the event loop", not r["on_loop"], "; ".join(r["on_loop"]))
        ck(f"{name}: round trips are its statements plus 2 per transaction block",
           r["round_trips"] == r["statements"] + w["begin"] + w["commit"] + w["rollback"]
           and w["begin"] == w["commit"] + w["rollback"],
           f"{r['round_trips']} round trips, {r['statements']} statements, wire {w}")
        b = BUDGET.get(name)
        if b is None:
            ck(f"{name} has a budget", False, f"measured ({r['statements']}, {r['round_trips']}); --record prints them")
            continue
        ck(f"{name}: {r['statements']} statements within {b[0]}", r["statements"] <= b[0])
        ck(f"{name}: {r['round_trips']} round trips within {b[1]}", r["round_trips"] <= b[1])
        floor = b[1] - max(SLACK_MIN, int(b[1] * SLACK))
        ck(f"{name}: {r['round_trips']} round trips not far under {b[1]}", r["round_trips"] >= floor,
           f"lower its budget to ({r['statements']}, {r['round_trips']})")
    if base.get("on_loop_anywhere"):
        print("\n  statements on the event loop during the run (a route's or a background job's), by where:")
        for where, n in sorted(base["on_loop_anywhere"].items(), key=lambda x: -x[1]):
            print(f"    {n:>5}  {where}")
    grown = cells.get("grown")
    if grown is None:
        return
    print("\n  growth: factory cell / grown cell (round trips)")
    for name in names:
        r, g = base["routes"].get(name), grown["routes"].get(name)
        if r is None or g is None:
            continue
        same = (r["statements"], r["round_trips"]) == (g["statements"], g["round_trips"])
        if not same:
            print(f"  {name:<28} {r['round_trips']:>5} / {g['round_trips']:<5}  {GROWS.get(name, 'not in GROWS')}")
        if name in GROWS:
            ck(f"{name} still grows, as GROWS says", not same, "remove it from GROWS")
        else:
            ck(f"{name} makes the same round trips on both cells", same,
               f"{r['statements']}/{r['round_trips']} on the factory cell, {g['statements']}/{g['round_trips']} on the grown one")


def main() -> int:
    if not os.environ.get("TARES_TEST_PG"):
        print("skipped: the round trips are counted on Postgres only (TARES_TEST_PG is not set)")
        return 0
    cells = run_cells()
    if "factory" not in cells:
        return 1
    if "--record" in sys.argv:
        record(cells)
    check(cells)
    print(f"\n{P} passed, {F} failed")
    return 1 if F else 0


if __name__ == "__main__":
    if "--cell" in sys.argv:
        i = sys.argv.index("--cell")
        sys.path.insert(0, HERE)
        sys.path.insert(0, os.path.join(REPO, "tests"))
        asyncio.run(read_cell(sys.argv[i + 1], sys.argv[i + 2]))
        sys.exit(0)
    sys.path.insert(0, HERE)
    sys.exit(main())
