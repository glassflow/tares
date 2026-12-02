# Tares enterprise licence, see ee/LICENSE
"""How many statements each factory page runs (TR-1501), and what each page answers.

A licensed factory cell with a team's worth of work: 25 projects of 10 tickets each (with history),
3 of them handed to a crew, 40 crew sessions over 6 stations, and one person who signs in with a key
(next to the cell's own `local` person, so the team parts of the pages run). That person reads the
pages the console opens on: Home, the Projects list, one project, one ticket, and the two raw ticket
routes (and Setup, its progress, the Crew page and the Report, counted only). Every statement a route runs is
counted, through SQLAlchemy's cursor events on the session store (a SQLite transaction's BEGIN is a
statement there). A route that runs more than its BUDGET fails the test.

(The entities page went with entity counts, TR-1810; the event reads of the source catalog, and the
check of what a deleted private project adds to them, with the catalog, TR-1811.)

The pages answer the same thing on every run: the clock is frozen, ids are numbered in the order they
appear, and the bodies are compared with ee/tests/fixtures/factory_pages_golden.json. A later change
that must move a body re-records it with `--write-golden` and says why in its PR.

Run: .venv/bin/python ee/tests/test_factory_query_budget.py [--write-golden]
Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_factory_query_budget.py
"""
import asyncio
import contextvars
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)
LICENCE_LINE = "Tares enterprise licence, see ee/LICENSE"   # the golden file is JSON, so the line is a key
GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "factory_pages_golden.json")
WRITE_GOLDEN = "--write-golden" in sys.argv


def _licence() -> str:
    """A licence that is valid on any day the test runs: the clock below is frozen, so one issued
    and ending on fixed dates."""
    kit = licensed.kit
    root_priv, _ = kit.keypair(kit.ROOT_PHRASE)
    iss_priv, iss_pub = kit.keypair(kit.ISSUER_PHRASE)
    cert = kit.issuer_cert(root_priv, iss_pub, "2099-01-01")
    return kit.sign(iss_priv, cert, "Test Org", 5, ("enterprise",), "2020-01-01T00:00:00Z",
                    "2099-01-01", "lic_ee_budget")


os.environ["TZ"] = "UTC"      # the golden file is one zone's
time.tzset()

_TMP = tempfile.mkdtemp(prefix="tares-query-budget-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = _licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-query-budget"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares.envelope import Envelope

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)

# The budget is shared by every lane of the project factory-perf-m1: any later ticket whose change
# moves a count updates BUDGET in its own PR and says why; only TR-1472 and TR-1503 lower it on
# purpose.
#
# Statements per route for the cell seeded below, by the backend the store is on (SQLite, or Postgres
# when TARES_TEST_PG is set): the count measured plus 2 percent, rounded up. Each backend has its own
# entry, so a change that moves one can move only that one. The history of each count, ticket by
# ticket from TR-1472 to TR-1819, is in this file's git log; since TR-1815 everything is in the session
# store, so on SQLite every read is a transaction of its own and costs its BEGIN, and on Postgres a
# statement is a round trip.
# TR-1828: each table is read once per request, as a set, so the counts fell to about one statement
# per table a page reads.
# TR-1837: the project and ticket pages no longer read every crew session to say who holds a ticket.
# TR-1842: the project page's People counts are one grouped statement of their own; TR-1843 moves
# them, and the secrets, to the People and access tab's own reads. TR-1839: the Milestones box counts
# its current milestone from that milestone's own tickets, one statement. The ticket page's pull
# request refresh writes the ticket's pr, and a pr write checks whether its milestone is now done
# (a merged pull request can finish it): one more statement there.
# TR-1832: each waiting builder reads its own rows (a project's page its own project's), so Home,
# Projects and the project page read less again.
# TR-1831: Projects reads only the projects, their hand-overs, members and people, and one grouped
# count of the tickets: no waiting list, no stations, no ticket rows. TR-1838: the project page reads
# its rows of the pull request table, one statement more. TR-1835: the waiting list reads only what
# waits (grants, spec questions, the desk with its crew).
# TR-1857: Home reads neither the Claude plan nor the 7-day usage by project (18 and 36 before).
# TR-1684 adds the one read of the budgeted projects (29 on SQLite before).
_TODAY = {"home": 15, "projects": 8, "project": 20, "ticket": 23, "raw_tickets": 6, "raw_ticket": 13}
# The Projects list with 12 finished projects added to the cell: the same statements as the same page
# without them (TR-1831: every project's tickets are counted in one grouped statement).
DONE_PROJECTS = 12
_SQLITE = {**_TODAY, "home": 30, "projects": 15, "project": 40, "ticket": 44, "raw_tickets": 11,
           "raw_ticket": 25}
# Setup, its progress and Crew had no entry before TR-1634 and TR-1633; their counts are kept the
# same way. TR-1856: the Crew tab reads the crews and people, not the stations (33 and 17 before).
# TR-1858: the Crew tab has no standup line, so it reads no ticket, milestone or history (29 and 15 before).
# TR-1857: the Crew tab reads the person's one saved plan reading and their crews' hourly totals, no
# search of the session meters and no join to the stations or project links (19 and 10 before).
# TR-1867: the Report, on a cell that has every kind of figure it shows (reviews, merge records, a
# merged queue row with no record, desk questions, decisions). TR-1679: two statements more, the
# pull request figures and the reads the facts pass keeps. TR-1681: the section of the commits outside
# the queue, three statements more (four on SQLite): the repos' reads, the counts grouped, the listed commits.
BUDGET = {"sqlite": {**_SQLITE, "setup": 23, "setup_progress": 21, "crew": 13, "report": 31},
          "postgres": {**_TODAY, "setup": 12, "setup_progress": 11, "crew": 7, "report": 17}}

FLOOR = 0.9   # a count under this share of its budget means BUDGET is stale: the PR that saved the queries lowers it

ROUTES = [
    ("home", "/api/home"),
    ("projects", "/api/factory/projects"),
    ("project", "/api/factory/projects/{uid}"),
    ("ticket", "/api/factory/projects/{uid}/tickets/{ref}"),
    ("raw_tickets", "/api/projects/{uid}/tickets"),
    ("raw_ticket", "/api/projects/{uid}/tickets/{ref}"),
]
# counted against BUDGET like the routes above, with no body in the golden file
SETUP_ROUTES = [
    ("setup", "/api/factory/setup"),
    ("setup_progress", "/api/factory/setup/progress"),
]
# counted the same way, with no body in the golden file
CREW_ROUTES = [
    ("crew", "/api/factory/crew"),
]
# counted the same way, once the cell has figures to report (report_growth, which seeds them after
# the routes above are measured, so their counts and bodies do not move)
REPORT_ROUTES = [
    ("report", "/api/factory/report?from={from_}"),
]

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── the counting stand-in ────────────────────────────────────────────────────────────────────
_COUNTER: contextvars.ContextVar = contextvars.ContextVar("query_counter", default=None)


def _hit(n: int = 1) -> None:
    c = _COUNTER.get()
    if c is not None:
        c[0] += n


def install_counters(store) -> str:
    """Count every statement the store runs from now on. Returns the backend: sqlite or postgres.
    The counter is a context variable, so only the route being measured counts, whichever thread
    it runs a statement on (the daemon's threads copy the context of the request that started
    them), and a background thread of the daemon does not."""
    from sqlalchemy import event
    event.listen(store.sessions_db.engine, "before_cursor_execute", lambda *a, **kw: _hit())
    return "postgres" if store.sessions_db.dialect == "postgresql" else "sqlite"


# ── a fixed clock, and bodies that read the same on every run ───────────────────────────────────
def freeze_clock() -> None:
    """Every `now_utc` the package imported answers NOW, so the words that say how long ago
    something was (and the times a body holds) are the same on every run."""
    for name, mod in list(sys.modules.items()):
        if name.split(".")[0] in ("tares", "tares_ee") and getattr(mod, "now_utc", None) is not None:
            mod.now_utc = lambda: NOW


_ID = re.compile(r"\b([a-z]{1,6})_([0-9a-f]{8,32})\b")


def steady(body):
    """The body with each generated id (tk_1a2b..., ms_..., per_...) replaced by its prefix and the
    order it first appears in, the same id by the same number."""
    seen: dict[str, str] = {}
    n: dict[str, int] = {}

    def sub(m):
        if m.group(0) not in seen:
            n[m.group(1)] = n.get(m.group(1), 0) + 1
            seen[m.group(0)] = f"{m.group(1)}_{n[m.group(1)]}"
        return seen[m.group(0)]

    def walk(v):
        if isinstance(v, str):
            return _ID.sub(sub, v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {walk(k): walk(x) for k, x in v.items()}
        return v
    return walk(body)


def ago(**kw):
    return NOW - timedelta(**kw)


def seed(store):
    """25 projects of 10 tickets each with history, 3 handed over, 40 sessions over 6 stations."""
    stages = ["merged", "review", "changes", "doing", "blocked", None, None, "doing", "review", None]
    by_project = {}
    for i in range(25):
        uid = f"uc_budget{i:02d}"
        store.create_project(uid, f"Budget project {i:02d}", goal=f"Goal of project {i:02d}")
        store.set_project_kind(uid, "software_factory")
        repo = f"example-org/budget-{i:02d}"
        m1 = store.create_milestone(uid, "M1: first pages", "The pages are live.",
                                    [{"check": "open the home page", "expect": "it loads"}])
        m2 = store.create_milestone(uid, "M2: search", "Search works.", [])
        tickets = []
        for j in range(10):
            stage = stages[j]
            done = stage == "merged"
            holder = f"budget{i % 3:02d}-build-m1" if stage in ("doing", "changes") else None
            tid = store.create_ticket(uid, "tares", f"Ticket {j:02d} of project {i:02d}",
                                      milestone=m1 if j < 5 else m2, repo=repo)
            fields = {"stage": stage, "status": "done" if done else ("in_progress" if stage else "todo"),
                      "holder": holder}
            if stage in ("review", "changes", "merged"):
                fields["pr"] = {"url": f"https://github.com/{repo}/pull/{j + 1}", "repo": repo,
                                "number": j + 1, "head": f"aaaaaaa{j:04d}",
                                "state": "closed" if done else "open", "merged": done,
                                "ci": "success" if stage != "changes" else "failure"}
            store.update_ticket(tid, **fields)
            for k, (field, value) in enumerate((("status", "todo"), ("stage", "doing"), ("holder", holder),
                                                ("stage", stage))):
                store.add_ticket_history(tid, uid, field, value, None, holder or "crew-orchestrator",
                                         "builder", ago(days=3, hours=-k))
            tickets.append(tid)
        by_project[uid] = tickets
        # each project moved at its own minute, so the list's order does not hang on a tie
        stamp = ago(minutes=i * 3)
        from sqlalchemy import update
        from tares.session_store.tables import tickets as tickets_t
        from tares.session_store.tables import projects as projects_t
        with store.sessions_db.begin() as c:
            c.execute(update(tickets_t).where(tickets_t.c.project == uid).values(updated_at=stamp))
            c.execute(update(projects_t).where(projects_t.c.id == uid).values(
                created_at=ago(days=30, minutes=i), updated_at=stamp))
        if i < 3:
            store.set_handover(uid, [{"path": f"/Users/sam/code/budget-{i:02d}", "name": repo}],
                               None, None, ago(days=2))
    stations = [("crew-orchestrator", "orchestrator", ""), ("crew-reviewer", "reviewer", "crew-orchestrator"),
                ("crew-releaser", "releaser", "crew-orchestrator")] + [
        (f"budget{k:02d}-build-m1", "builder", "crew-orchestrator") for k in range(3)]
    envs = []
    for n in range(40):
        station, role, parent = stations[n % 6]
        sid = f"sess-{n:02d}"
        store.set_session_station(sid, station, role, parent, f"uc_budget{n % 3:02d}" if role == "builder" else None,
                                  ago(hours=n % 5 + 1))
        for e in range(2):
            t = ago(hours=n % 5, minutes=e * 7 + n)
            envs.append(Envelope("claude_code", "claude_code", sid, "assistant", f"line {e} of {sid}",
                                 t, {"session_id": sid}, {"session_id": sid}, t))
    store.append(envs)
    return by_project


async def done_projects(store, sam, call, base):
    """12 finished projects of 5 tickets (assigned to sam, to the cell's own person and to no one, one
    canceled) join the cell. The Projects list counts every project's tickets in one grouped
    statement and reads no ticket row (TR-1831): it runs the same statements with them as without."""
    sam_id = store.find_person_by_email("sam-budget@example.com")["id"]
    local_id = next(p["id"] for p in store.list_people() if p["id"] != sam_id)
    who = [sam_id, local_id, None]
    for i in range(DONE_PROJECTS):
        uid = f"uc_budgetdone{i:02d}"
        store.create_project(uid, f"Finished project {i:02d}", goal=f"Done goal {i:02d}",
                             status="done")
        store.set_project_kind(uid, "software_factory")
        for j in range(5):
            tid = store.create_ticket(uid, "tares", f"Done ticket {j} of {i:02d}", repo=f"example-org/done-{i:02d}",
                                      assignee_person_id=who[(i + j) % 3])
            store.update_ticket(tid, stage="merged", status="canceled" if j == 4 else "done")
        store.set_handover(uid, [{"path": f"/Users/sam/code/done-{i:02d}", "name": f"example-org/done-{i:02d}"}],
                           None, None, ago(days=9))
        store.finish_handover(uid, "done", None, "crew", ago(days=1, hours=i))

    read = [0]
    real_tickets = store.tickets_by_project

    def counted_tickets(ids):
        read[0] += 1
        return real_tickets(ids)

    counter = [0]
    token = _COUNTER.set(counter)
    store.tickets_by_project = counted_tickets
    try:
        resp = await call(sam, "/api/factory/projects")
    finally:
        store.tickets_by_project = real_tickets
        _COUNTER.reset(token)
    after = counter[0]
    ck("the Projects list with finished projects answers 200", resp.status_code == 200, resp.text[:200])
    done_rows = [p for p in resp.json()["projects"] if p["state"] == "done"]
    print(f"  without finished projects: {base} statements; with {DONE_PROJECTS}: {after} statements")
    ck(f"all {DONE_PROJECTS} finished projects are listed", len(done_rows) == DONE_PROJECTS, len(done_rows))
    from tares import factory as factory_mod
    prog = {p["id"]: factory_mod.progress(store.list_tickets(p["id"])) for p in done_rows}
    ck("a finished project's bar counts as factory.progress does",
       all((p["tickets"]["merged"], p["tickets"]["closed"], p["tickets"]["total"])
           == tuple(prog[p["id"]][k] for k in ("merged", "closed", "total")) for p in done_rows),
       [p["tickets"] for p in done_rows][:3])
    ck(f"finished projects add no statement ({after} against {base})", after == base, (after, base))
    ck("no ticket row is read", read[0] == 0, read[0])


# The Crew tab does not read the handed-over projects at all since its standup line went (TR-1858; before
# that the standup read them together, TR-1633): this many more of them, half open and half finished in
# the last day, add no statement.
CREW_MORE = 8


async def crew_growth(store, sam, call):
    sam_id = store.find_person_by_email("sam-budget@example.com")["id"]

    def add(i):
        """A handed-over project with a ticket merged, in review and blocked, a milestone and an
        open question for sam; every other one finished an hour ago."""
        uid = f"uc_budgetcrew{i:02d}"
        store.create_project(uid, f"Crew project {i:02d}", goal=f"Goal {i:02d}")
        store.set_project_kind(uid, "software_factory")
        mid = store.create_milestone(uid, "M1: the page", "It loads.", [])
        for stage in ("merged", "review", "blocked"):
            tid = store.create_ticket(uid, "tares", f"A {stage} ticket of {i:02d}", milestone=mid)
            store.update_ticket(tid, stage=stage, status="done" if stage == "merged" else "in_progress")
            store.add_ticket_history(tid, uid, "stage", stage, None, "crew-orchestrator", "builder",
                                     ago(hours=2))
        store.set_handover(uid, [{"path": f"/Users/sam/code/crew-{i:02d}", "name": f"example-org/crew-{i:02d}"}],
                           None, None, ago(days=2), person_id=sam_id)
        store.add_desk_item(uid, "Which colour?", "", [], "blue", "", "", [], True, "crew", [],
                            ago(hours=1), to_person_id=sam_id)
        if i % 2:
            store.finish_handover(uid, "done", None, "crew", ago(hours=1), person_id=sam_id)

    async def measure():
        counter = [0]
        token = _COUNTER.set(counter)
        try:
            resp = await call(sam, "/api/factory/crew")
        finally:
            _COUNTER.reset(token)
        return resp, counter[0]

    add(0)
    add(1)   # one open and one finished already there, so the names of people are read both times
    before_resp, before = await measure()
    for i in range(2, 2 + CREW_MORE):
        add(i)
    after_resp, after = await measure()
    ck("the Crew page answers 200 with more handed-over projects",
       before_resp.status_code == 200 and after_resp.status_code == 200, after_resp.text[:200])
    ck("the Crew page has no standup line (TR-1858)", "standup" not in after_resp.json(), sorted(after_resp.json()))
    print(f"  crew: {before} statements; with {CREW_MORE} more handed-over projects: {after}")
    ck(f"{CREW_MORE} more handed-over projects add no statement ({after} against {before})", after == before,
       (after, before))


# The Report reads only what it shows (TR-1867): the page, and the background pass behind it, run the
# same statements however many projects, tickets, weeks and merges the cell has, and walk no
# project's ticket rows.
REPORT_PROJECTS = (3, 12)     # the projects with report figures, before and after the cell grows
REPORT_WEEKS = (3, 30)        # the weeks their tickets are spread over, before and after


async def report_growth(store, sam, call) -> int:
    """Seed report figures, count the page and the pass, grow all of projects, tickets, weeks and
    merges, count both again. Returns the page's count on the smaller cell, for BUDGET."""
    from tares import merge_ledger, report
    sam_id = store.find_person_by_email("sam-budget@example.com")["id"]

    def add(i, weeks, tickets):
        """A handed-over project of `tickets` merged and reviewed tickets over the last `weeks`
        weeks, each with a merge record, plus one merged queue row with no record, an open and an
        answered question and a decision."""
        uid, repo = f"uc_budgetreport{i:02d}", f"example-org/report-{i:02d}"
        store.create_project(uid, f"Report project {i:02d}", goal=f"Goal {i:02d}")
        store.set_project_kind(uid, "software_factory")
        store.set_handover(uid, [{"path": f"/Users/sam/code/report-{i:02d}", "name": repo}], None, None,
                           ago(weeks=weeks + 1), person_id=sam_id)
        for n in range(1, tickets + 1):
            at = ago(weeks=(n - 1) % weeks, hours=1)
            tid = store.create_ticket(uid, "tares", f"Report ticket {n} of {i:02d}", repo=repo)
            store.update_ticket(tid, stage="merged", status="done", pr={
                "url": f"https://github.com/{repo}/pull/{n}", "repo": repo, "number": n, "head": "abc1234",
                "state": "closed", "merged": True, "ci": "success"})
            for field, value, before in (("status", "todo", 5), ("stage", "doing", 4), ("stage", "review", 3),
                                         ("stage", "merged", 1)):
                store.add_ticket_history(tid, uid, field, value, None, "crew-orchestrator", "builder",
                                         at - timedelta(hours=before))
            store.add_review(uid, tid, str(n), "abc1234", "pass", "ran the tests", "", "crew-reviewer",
                             [{"severity": "P2", "file": "a.py", "line": 1, "blocking": False,
                               "text": "the new path has no test"}], {}, lambda text: "tests",
                             at - timedelta(hours=2))
            row = store.merge_queue_add(repo, "main", n, "abc1234", tid, uid)
            store.merge_queue_update(row["id"], state="merged")
            merge_ledger.save(store, row, level="L3-review", ci_state="success", rounds=1, outside=False,
                              approver_id=sam_id, merged_at=at)
        # a queue row that says merged with no record of it: the ledger asks which rows have one
        row = store.merge_queue_add(repo, "main", tickets + 1, "abc1234", tid, uid)
        store.merge_queue_update(row["id"], state="merged")
        for state in ("open", "answered"):
            item = store.add_desk_item(uid, f"Which {state} way?", "", [], "this", "", "", [tid], True, "crew",
                                       [], ago(hours=6), to_person_id=sam_id)
            if state == "answered":
                store.close_desk_item(item["id"], "answered", None, ago(hours=5))
                store.add_decision(uid, item["id"], "Which way?", "this", "", False, "project", False, None,
                                   False, [tid], ago(hours=5), person_id=sam_id)

    async def count(weeks):
        """(the pass's statements, the page's, the page's body, the ticket walks of both) over a
        range of `weeks` weeks. The pass counted is one with nothing new to write."""
        report.rebuild_all(store)
        walked = [0]
        real = store.tickets_by_project

        def counted(ids):
            walked[0] += 1
            return real(ids)

        passed, page = [0], [0]
        store.tickets_by_project = counted
        try:
            token = _COUNTER.set(passed)
            try:
                report.rebuild_all(store)
            finally:
                _COUNTER.reset(token)
            path = REPORT_ROUTES[0][1].format(from_=ago(weeks=weeks - 1).date().isoformat())
            token = _COUNTER.set(page)
            try:
                resp = await call(sam, path)
            finally:
                _COUNTER.reset(token)
        finally:
            store.tickets_by_project = real
        ck(f"GET {REPORT_ROUTES[0][1]} answers 200", resp.status_code == 200, resp.text[:300])
        return passed[0], page[0], resp.json(), walked[0]

    def figures(body):
        s = body["sections"]
        return {"weeks": len(body["range"]["weeks"]), "merged": body["range"]["merged"],
                "merges": s["merges"]["total"], "levels": len(s["merges"]["levels"]),
                "stuck": s["time"]["stuck"]["tickets"]["count"] if s["time"]["stuck"] else 0,
                "costed": sum(w["merged"] for w in s["cost"]["by_ticket"]["weeks"]) if s["cost"]["by_ticket"] else 0,
                "recurring": len(s["review"]["recurring"]["rows"]) if s["review"]["recurring"] else 0,
                "decided": sum(r["decisions_total"] for r in s["architecture"]["repos"])
                + s["architecture"]["unplaced"]["decisions_total"]}

    few, many = REPORT_PROJECTS
    short, long = REPORT_WEEKS
    for i in range(few):
        add(i, short, 4)
    pass_before, before, body, walked_before = await count(short)
    small = figures(body)
    for i in range(few, many):
        add(i, long, 40)
    pass_after, after, body, walked_after = await count(long)
    large = figures(body)
    print(f"  report figures before: {small}\n  report figures after:  {large}")
    print(f"  page: {before} statements, then {after}; pass: {pass_before} statements, then {pass_after}")
    ck("the Report has merges, merged tickets, recurring findings and decisions to show",
       all(small[k] > 0 for k in ("merged", "merges", "levels", "recurring", "decided")), small)
    ck("the cell grew in weeks, merged tickets, merges and decisions",
       all(large[k] > small[k] for k in ("weeks", "merged", "merges", "levels", "decided")), (small, large))
    ck(f"the Report page runs the same statements on the larger cell ({after} against {before})",
       0 < before == after, (before, after))
    ck(f"the Report's pass runs the same statements on the larger cell ({pass_after} against {pass_before})",
       0 < pass_before == pass_after, (pass_before, pass_after))
    ck("neither the page nor the pass walks a project's ticket rows", walked_before == walked_after == 0,
       (walked_before, walked_after))
    return before


_EVENTS_SCAN = re.compile(r"\bFROM\s+events\b", re.IGNORECASE)


async def main():
    from tares.daemon import make_app
    freeze_clock()
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {TOKEN}"}
    bodies, counts = {}, {}

    async def call(hdr, path):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr, timeout=60) as cx:
            return await cx.get(path)

    async with app.router.lifespan_context(app):
        r = await httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                    headers=root).post("/api/keys", json={
                                        "name": "sam-laptop", "scopes": ["admin"],
                                        "person": {"email": "sam-budget@example.com", "name": "Sam"}})
        assert r.status_code in (200, 201), r.text
        sam = {"Authorization": f"Bearer {r.json()['secret']}"}
        by_project = seed(store)
        ck("one person beside local, so the team parts run", not store.only_local_person())
        backend = install_counters(store)
        print(f"backend: {backend}")
        uid = "uc_budget00"
        ref = store.get_ticket(uid, by_project[uid][1])["id"]   # a ticket in review with a pull request
        # how often a request builds the team home (TR-1472: at most once, whichever page)
        from tares_ee import team_home as th
        builds = {"read": 0, "home": 0}
        real_init, real_home = th.HomeRead.__init__, th._team_home

        def counted_init(self, *a, **kw):
            builds["read"] += 1
            return real_init(self, *a, **kw)

        def counted_home(t):
            builds["home"] += 1
            return real_home(t)
        th.HomeRead.__init__, th._team_home = counted_init, counted_home
        # how often a request reads the stations roll-up (TR-1629: Home reads it once), and how often
        # with the totals over every session (TR-1634: Setup never)
        real_rollup = store.station_rollup

        def counted_rollup(*a, **kw):
            builds["rollup"] += 1
            builds["totals"] += bool(kw.get("totals", True))
            return real_rollup(*a, **kw)
        store.station_rollup = counted_rollup
        built = {}
        for name, tmpl in ROUTES + SETUP_ROUTES + CREW_ROUTES:
            path = tmpl.format(uid=uid, ref=ref)
            counter = [0]
            builds["read"] = builds["home"] = builds["rollup"] = builds["totals"] = 0
            token = _COUNTER.set(counter)
            try:
                resp = await call(sam, path)
            finally:
                _COUNTER.reset(token)
            built[name] = dict(builds)
            ck(f"GET {tmpl} answers 200", resp.status_code == 200, f"{resp.status_code} {resp.text[:200]}")
            counts[name] = counter[0]
            if (name, tmpl) in ROUTES:
                bodies[name] = steady(resp.json())
            print(f"  {name:<12} {counter[0]:>5} statements   {path}")
        print("== finished projects on a team cell (TR-1503) ==")
        await done_projects(store, sam, call, counts["projects"])
        print("== Crew does not grow with the handed-over projects (TR-1633) ==")
        await crew_growth(store, sam, call)
        print("== the Report does not grow with the cell (TR-1867) ==")
        empty = [0]
        token = _COUNTER.set(empty)
        try:
            resp = await call(sam, "/api/factory/report")
        finally:
            _COUNTER.reset(token)
        ck("a Report with nothing recorded yet answers 200, with no merge",
           resp.status_code == 200 and resp.json()["sections"]["merges"]["total"] == 0, resp.text[:300])
        counts["report"] = await report_growth(store, sam, call)
        ck(f"a Report with nothing recorded yet runs no more statements ({empty[0]} against {counts['report']})",
           0 < empty[0] <= counts["report"], (empty[0], counts["report"]))
        print("== event reads after a private project is deleted (TR-1716) ==")

    print("== the team home is built once per request ==")
    th.HomeRead.__init__, th._team_home = real_init, real_home
    store.station_rollup = real_rollup
    ck("Home reads the stations roll-up once (TR-1629)", built["home"]["rollup"] == 1, str(built["home"]))
    ck("Projects reads no stations roll-up and builds no team home (TR-1831)",
       (built["projects"]["rollup"], built["projects"]["read"], built["projects"]["home"]) == (0, 0, 0),
       str(built["projects"]))
    for name, _ in SETUP_ROUTES:
        b = built[name]
        ck(f"{name} reads who runs once, with no totals, and no team home (TR-1634)",
           (b["rollup"], b["totals"], b["read"], b["home"]) == (1, 0, 0, 0), str(b))
    print("  roll-up reads per route:", {n: b["rollup"] for n, b in built.items()})
    for name, _ in ROUTES:
        ck(f"{name}: the team home is read once at most ({built[name]['read']} reads, "
           f"{built[name]['home']} builds)", built[name]["read"] <= 1 and built[name]["home"] <= 1,
           str(built[name]))
    ck("home builds it (the counter sees a build)", built["home"]["read"] == 1, str(built["home"]))
    for name in ("home", "projects"):
        ck(f"{name} runs under 200 statements at 25 projects", counts[name] < 200, counts[name])


    print("== the budget ==")
    budget = BUDGET[backend]
    for name, _ in ROUTES + SETUP_ROUTES + CREW_ROUTES + REPORT_ROUTES:
        ck(f"{name} runs statements the counter can see", counts[name] > 0, counts[name])
        ck(f"{name}: {counts[name]} statements, budget {budget.get(name)}",
           name in budget and counts[name] <= budget[name],
           f"{counts[name]} over a budget of {budget.get(name)}")
        # a floor, so a counter that stops seeing statements, or a saving that is not written down, fails
        ck(f"{name}: {counts[name]} statements is not far under the budget (lower BUDGET when a change saves queries)",
           name in budget and counts[name] >= math.floor(budget[name] * FLOOR),
           f"{counts[name]} is under {FLOOR:.0%} of the budget {budget.get(name)}: lower BUDGET")
    print("  a budget at this run's counts plus 2 percent:", {k: math.ceil(v * 1.02) for k, v in counts.items()})

    print("== the bodies ==")
    if WRITE_GOLDEN:
        os.makedirs(os.path.dirname(GOLDEN), exist_ok=True)
        with open(GOLDEN, "w") as f:
            json.dump({"_licence": LICENCE_LINE, **bodies}, f, indent=1, sort_keys=True)
            f.write("\n")
        print(f"  wrote {GOLDEN}")
    else:
        with open(GOLDEN) as f:
            want = json.load(f)
        ck("the golden file keeps its licence line (tests/test_ee_headers.py reads it)",
           want.get("_licence") == LICENCE_LINE, want.get("_licence"))
        for name, _ in ROUTES:
            same = json.loads(json.dumps(bodies[name], sort_keys=True)) == want.get(name)
            ck(f"{name} answers what the golden file has", same, "differs: run with --write-golden "
               "to see the diff in git, and say why the body moved")
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
