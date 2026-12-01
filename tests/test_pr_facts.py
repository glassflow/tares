"""The facts of the factory's pull requests, read in the background (TR-1679): tares/pr_facts.py and
the Report figures made from them (report.pr_figures).

Checked here, with a fake reader: which pull requests get a row and which are due (a new one once,
an open one again after 15 minutes, a closed one once after it closed, a failed one after an hour),
that a pass is bounded and takes only rows it can read, that a later pass reads no more on a larger store, and what is written (the facts, the merge commit, the files, never an older
fact over a newer one). With a fake GitHub behind factory_github's transport: the GraphQL reader's
batches of 40, its pages of files, what a rate limit and a repository nobody can read look like.
Then the Report's pull request figures and its last-read line, from the table with no GitHub call,
and the daemon's loop. GitHub is never called.

Run: python tests/test_pr_facts.py [section ...]
(rows due bounded limited reads written reader figures loop)
"""
import asyncio
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = "root-token-pr-facts"
HOME = tempfile.mkdtemp(prefix="tares-test-pr-facts-")
os.environ.update({"TARES_HOME": os.path.join(HOME, "import"),
                   "TARES_CATALOG": os.path.join(HOME, "catalog.yaml"),
                   "TARES_OTLP_GRPC_PORT": "off", "TARES_AUTH_TOKEN": ROOT,
                   "TARES_EDITION": "factory",
                   "TARES_PR_SYNC_SECONDS": "off"})      # the daemon's own loops stay out of the way

import httpx
from sqlalchemy import event, insert, select, update

from tares import daemon, factory_github, factory_store, pr_facts, report
from tares.session_store.tables import pull_request_files, pull_request_reads, pull_requests

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    if cond:
        P += 1
        print(f"  ok   {label}", flush=True)
    else:
        F += 1
        print(f"  FAIL {label}  {detail}", flush=True)


T0 = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
MIN, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
REAL_NOW = pr_facts.now_utc
REPO = "example-org/web"


@contextlib.asynccontextmanager
async def cell():
    """A factory cell with a database of its own: (store, client)."""
    daemon.DATA_DIR = os.path.join(tempfile.mkdtemp(dir=HOME), "api")
    app = daemon.make_app()
    factory_github.holds.clear()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {ROOT}"}) as cx:
            yield app.state.store, cx


class Clock:
    """The pass's clock, moved by hand."""

    def __init__(self, at=T0):
        self.at = at

    def __enter__(self):
        pr_facts.now_utc = lambda: self.at
        return self

    def __exit__(self, *a):
        pr_facts.now_utc = REAL_NOW


def iso(at):
    return None if at is None else at.isoformat()


FILES = [{"path": "src/a.py", "additions": 7, "deletions": 1, "change": "modified"},
         {"path": "src/b.py", "additions": 3, "deletions": 0, "change": "added"}]


def facts(state="open", at=None, closed=None, merged_at=None, files=None, **more):
    """A pull request as a reader answers it. state: open, closed or merged."""
    files = FILES if files is None else files
    merged = state == "merged"
    if merged:
        merged_at = merged_at or T0 - HOUR
        closed = closed or merged_at
    elif state == "closed" and "no_close_time" not in more:
        closed = closed or T0 - HOUR
    return {"url": "https://github.com/example-org/web/pull/1", "branch": "work", "base": "main",
            "head": "a" * 40, "state": "open" if state == "open" else "closed", "merged": merged,
            "draft": False, "title": "A title", "author": "dev-one",
            "merged_by": "dev-two" if merged else None, "created_at": iso(T0 - DAY),
            "updated_at": iso(at or T0 - HOUR), "merged_at": iso(merged_at), "closed_at": iso(closed),
            "additions": 10, "deletions": 4, "changed_files": len(files), "commits": 2,
            "merge_commit": "c" * 40 if merged else None, "files": files, "files_more": False,
            **more}


class Hub:
    """A fake reader: what it holds by (repo, number), and every call it got."""

    def __init__(self):
        self.prs, self.calls, self.broken = {}, [], set()

    async def __call__(self, store, repo, numbers):
        self.calls.append((repo, list(numbers)))
        if repo in self.broken:
            raise RuntimeError("the reader fell over")
        key = repo.lower()
        return {n: self.prs[key, n] for n in numbers if (key, n) in self.prs}

    async def asked(self, store):
        """The numbers one pass asks for."""
        before = len(self.calls)
        await pr_facts.refresh(store, reader=self)
        return sorted(n for _, some in self.calls[before:] for n in some)


COLUMNS = ("repo_name", "project", "state", "state_seen", "created_at", "merged_at", "closed_at",
           "updated_at", "synced_at", "facts_at", "facts_error", "title", "merge_commit")


def add_rows(store, *rows):
    """Rows of the pull request table, as they are."""
    with store.sessions_db.begin() as conn:
        conn.execute(insert(pull_requests), [
            {"repo": r.get("repo", REPO), "number": r["number"],
             **{c: r.get(c) for c in COLUMNS},
             "state": r.get("state", "open"), "updated_at": r.get("updated_at", T0)}
            for r in rows])


def add_reads(store, *rows):
    """Rows of pull_request_reads, as the pass keeps them: (project, repo, repo_name, read_at, refused_at)."""
    with store.sessions_db.begin() as conn:
        conn.execute(insert(pull_request_reads), [
            dict(zip(("project", "repo", "repo_name", "read_at", "refused_at"), r)) for r in rows])


def row(store, number, repo=REPO):
    return store.pull_request(repo, number) or {}


def files_of(store, number, repo=REPO):
    f = pull_request_files
    with store.sessions_db.read() as conn:
        return [tuple(r) for r in conn.execute(
            select(f.c.path, f.c.additions, f.c.deletions, f.c.change)
            .where(f.c.repo == repo, f.c.number == number).order_by(f.c.path))]


def due_again(store, number, repo=REPO):
    p = pull_requests
    with store.sessions_db.begin() as conn:
        conn.execute(update(p).where(p.c.repo == repo, p.c.number == number).values(facts_at=None))


def project(store, uid):
    store.create_project(uid, uid, goal="g")
    store.set_project_kind(uid, "software_factory")
    return uid


# ── which pull requests get a row ─────────────────────────────────────────────
async def rows():
    print("== which pull requests get a row ==")
    async with cell() as (store, _):
        uid = project(store, "uc_rows")
        tid = store.create_ticket(uid, "tares", "t", repo=REPO)
        store.add_review(uid, tid, "https://github.com/Example-Org/Web/pull/7", "a" * 40, "pass", "ran",
                         None, "crew-reviewer", [], {}, lambda text: "bug", T0)
        store.merge_queue_add("example-org/api", "main", 8, "a" * 40, tid, uid)
        store.merge_queue_add("example-org/old", "main", 9, "a" * 40, None, "uc_gone")
        sample = store.create_ticket(uid, "tares", "sample", repo="example-org/sample")
        store.update_ticket(sample, stage="merged", pr={
            "url": "https://github.com/example-org/sample/pull/3", "number": 3,
            "repo": "example-org/sample", "state": "closed", "merged": True, "sample": True})
        assert not row(store, 7) and not row(store, 8, "example-org/api"), "the rows exist already"
        hub = Hub()
        with Clock():
            await pr_facts.refresh(store, reader=hub)
        calls = dict(hub.calls)
        ck("a pull request only a review round names gets a row and is read, by the repo's name",
           calls.get("Example-Org/Web") == [7] and row(store, 7).get("project") == uid, hub.calls)
        ck("a pull request only the merge queue names gets a row and is read",
           calls.get("example-org/api") == [8] and row(store, 8, "example-org/api").get("project") == uid,
           hub.calls)
        ck("a project that is gone gets no row", not row(store, 9, "example-org/old"), hub.calls)
        ck("a sample project's repository is never asked of GitHub",
           "example-org/sample" not in calls and bool(row(store, 3, "example-org/sample")), hub.calls)


# ── when one is due ───────────────────────────────────────────────────────────
async def due():
    print("== when a pull request is due ==")
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 1})
            hub.prs[REPO, 1] = facts()
            first, same = await hub.asked(store), await hub.asked(store)
            ck("a new pull request is read once", first == [1] and same == [], (first, same))
            clock.at = T0 + 14 * MIN
            early = await hub.asked(store)
            ck("an open one is not read again within 15 minutes", early == [], early)
            clock.at = T0 + 16 * MIN
            later = await hub.asked(store)
            ck("an open one is read again after 15 minutes", later == [1], later)
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 2})
            hub.prs[REPO, 2] = facts("merged")
            first = await hub.asked(store)
            clock.at = T0 + 3 * DAY
            again = await hub.asked(store)
            ck("a merged one is not read again", first == [2] and again == [], (first, again))
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 3})
            hub.prs[REPO, 3] = facts(at=T0 - HOUR)
            await hub.asked(store)
            store.pull_requests_seen([{"repo": REPO, "number": 3, "at": T0 + MIN, "state": "closed",
                                       "closed_at": T0 + MIN}])
            hub.prs[REPO, 3] = facts("closed", at=T0 + MIN, closed=T0 + MIN)
            clock.at = T0 + 2 * MIN
            closed = await hub.asked(store)
            ck("one that closed since its read is read again at once", closed == [3], closed)
            clock.at = T0 + 3 * DAY
            after = await hub.asked(store)
            ck("a closed one is read once after it closed", after == [], after)
            store.pull_requests_seen([{"repo": REPO, "number": 3, "at": T0 + 3 * DAY, "state": "open"}])
            hub.prs[REPO, 3] = facts(at=T0 + 3 * DAY)
            reopened = await hub.asked(store)
            store.pull_requests_seen([{"repo": REPO, "number": 3, "at": T0 + 4 * DAY, "state": "closed",
                                       "closed_at": T0 + 4 * DAY}])
            hub.prs[REPO, 3] = facts("closed", at=T0 + 4 * DAY, closed=T0 + 4 * DAY)
            clock.at = T0 + 4 * DAY + MIN
            second = await hub.asked(store)
            clock.at = T0 + 6 * DAY
            quiet = await hub.asked(store)
            ck("one reopened and closed again is read once more",
               reopened == [3] and second == [3] and quiet == [], (reopened, second, quiet))
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 4})
            hub.prs[REPO, 4] = facts()
            await hub.asked(store)
            store.pull_requests_seen([{"repo": REPO, "number": 4, "at": T0 + MIN, "state": "merged",
                                       "merged_at": T0 + MIN}])
            hub.prs[REPO, 4] = facts("merged", at=T0 + MIN, merged_at=T0 + MIN)
            clock.at = T0 + 2 * MIN
            merged = await hub.asked(store)
            ck("one merged since its read is read again at once", merged == [4], merged)
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 5})
            hub.prs[REPO, 5] = facts("closed", at=T0 + 10 * MIN, closed=T0 + 10 * MIN)
            await hub.asked(store)
            clock.at = T0 + MIN
            skew = await hub.asked(store)
            ck("a close time ahead of the cell's clock does not make it read again and again",
               skew == [] and row(store, 5).get("facts_at") == T0 + 10 * MIN,
               (skew, row(store, 5).get("facts_at")))
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 6})
            hub.prs[REPO, 6] = facts("merged", merged_at=T0, at=T0, merge_commit=None)
            await hub.asked(store)
            clock.at = T0 + 16 * MIN
            soon = await hub.asked(store)
            ck("a merged one with no merge commit is asked again after 15 minutes", soon == [6], soon)
            clock.at = T0 + 61 * MIN
            last = await hub.asked(store)
            clock.at = T0 + 3 * HOUR
            given_up = await hub.asked(store)
            ck("and no longer an hour after the merge", last == [6] and given_up == [], (last, given_up))
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 7})
            hub.prs[REPO, 7] = facts("closed", no_close_time=True)
            await hub.asked(store)
            clock.at = T0 + 16 * MIN
            lacking = await hub.asked(store)
            ck("a closed one with no close time is asked again", lacking == [7], lacking)
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            # a delivery newer than what the read saw has closed it
            add_rows(store, {"number": 8, "state": "closed", "closed_at": T0 - MIN,
                             "synced_at": T0 - MIN})
            hub.prs[REPO, 8] = facts(at=T0 - HOUR)
            first = await hub.asked(store)
            left = row(store, 8)
            second = await hub.asked(store)
            ck("a read that saw it open after a newer delivery closed it leaves it due at once",
               first == [8] and second == [8] and left.get("facts_at") is None
               and left.get("state") == "closed", (first, second, left.get("facts_at"), left.get("state")))
    async with cell() as (store, _):
        hub = Hub()
        with Clock() as clock:
            add_rows(store, {"number": 9})
            hub.prs[REPO, 9] = {"error": "GitHub has no pull request #9"}
            await hub.asked(store)
            clock.at = T0 + 16 * MIN
            soon = await hub.asked(store)
            ck("a failed read is not tried again at the next passes",
               soon == [] and row(store, 9).get("facts_error") == "GitHub has no pull request #9",
               (soon, row(store, 9).get("facts_error")))
            clock.at = T0 + 61 * MIN
            later = await hub.asked(store)
            ck("a failed read is tried again after an hour", later == [9], later)
    async with cell() as (store, _):
        hub = Hub()
        with Clock():
            add_rows(store, {"number": 10})
            first, second = await hub.asked(store), await hub.asked(store)
            left = row(store, 10)
            ck("a number the reader leaves out stays due and is not marked failed",
               first == [10] and second == [10] and left.get("facts_at") is None
               and left.get("facts_error") is None, (first, second, left))


# ── a pass is bounded ─────────────────────────────────────────────────────────
async def bounded():
    print("== a pass is bounded ==")
    async with cell() as (store, _):
        hub = Hub()
        never = list(range(1, 346))
        old = list(range(1001, 1011))       # read long ago, and newer rows than the others
        add_rows(store, *[{"number": n, "updated_at": T0 - DAY + timedelta(seconds=n)} for n in never],
                 *[{"number": n, "updated_at": T0, "facts_at": T0 - DAY} for n in old])
        for n in never + old:
            hub.prs[REPO, n] = facts()
        with Clock():
            first = await hub.asked(store)
            sizes = [len(some) for _, some in hub.calls]
            ck("a pass asks for 300", len(first) == 300, len(first))
            ck("40 to a query", max(sizes) == 40, sizes)
            ck("the never read go before the longest since a read", not set(first) & set(old),
               sorted(set(first) & set(old)))
            ck("the newest go first", hub.calls[0][1][:3] == [345, 344, 343], hub.calls[0][1][:3])
            second = await hub.asked(store)
            ck("the next pass takes the rest", sorted(first + second) == sorted(never + old),
               (len(first), len(second)))


# ── a pass takes only rows it can read ────────────────────────────────────────
async def limited():
    print("== a pass takes only rows it can read ==")
    SAMPLE = "example-org/sample"
    async with cell() as (store, _):
        uid = project(store, "uc_limited")
        for n in range(1, 31):              # a sample project's pull requests, never read
            tid = store.create_ticket(uid, "tares", f"s{n}", repo=SAMPLE)
            store.update_ticket(tid, pr={"url": f"https://github.com/{SAMPLE}/pull/{n}", "number": n,
                                         "repo": SAMPLE, "state": "open", "sample": True})
        add_rows(store,
                 *[{"number": n, "repo": SAMPLE, "updated_at": T0} for n in range(1, 31)
                   if not row(store, n, SAMPLE)],
                 # merged an hour and more before they were read, with no merge commit: given up
                 *[{"number": n, "state": "merged", "merged_at": T0 - DAY, "facts_at": T0 - DAY + 2 * HOUR,
                    "updated_at": T0} for n in range(201, 231)],
                 *[{"number": n, "updated_at": T0 - DAY + timedelta(seconds=n)} for n in range(101, 106)])
        now = T0 + 3 * DAY

        def due_now(limit):
            return [n for _, n, _ in store.pr_facts_due(now - 15 * MIN, now - HOUR, now - 15 * MIN,
                                                        HOUR, limit)]

        ck("a sample project's pull requests and the given up take none of the places",
           due_now(5) == [105, 104, 103, 102, 101], due_now(5))
        ck("the limit is the number of rows the statement returns",
           due_now(3) == [105, 104, 103] and len(due_now(1000)) == 5, (due_now(3), due_now(1000)))
        ck("a sample pull request is never due, however many places there are",
           not [n for n in due_now(1000) if n < 100], due_now(1000))

    async with cell() as (store, _):
        add_rows(store,
                 {"number": 1, "state": "merged", "merged_at": T0, "facts_at": T0 + 30 * MIN,
                  "facts_error": "GitHub did not answer for example-org/web#1"},
                 {"number": 2, "state": "open", "facts_at": T0 + 30 * MIN,
                  "facts_error": "GitHub answered 404"},
                 {"number": 3, "state": "merged", "merged_at": T0, "facts_at": T0 + 30 * MIN})
        got = {}
        for label, at in (("soon", T0 + 40 * MIN), ("mid", T0 + 50 * MIN), ("later", T0 + 100 * MIN)):
            got[label] = sorted(n for _, n, _ in store.pr_facts_due(
                at - 15 * MIN, at - HOUR, at - 15 * MIN, HOUR, 10))
        ck("one GitHub did not answer for is asked again after 15 minutes, a refusal after an hour",
           got == {"soon": [], "mid": [1, 3], "later": [1, 2, 3]}, got)

    async with cell() as (store, _):
        uid = project(store, "uc_chunks")
        tid = store.create_ticket(uid, "tares", "t", repo=REPO)
        for n in range(1, 1201):
            store.merge_queue_add(REPO, "main", n, "a" * 40, tid, uid)
        with statements(store) as seen:
            made = store.pr_facts_rows()
        most = max(len(p) for text, p in seen if text.startswith("SELECT"))
        ck("the first pass names 1200 pull requests and makes them all",
           made == 1200 and bool(row(store, 1)) and bool(row(store, 1200)), made)
        ck("no statement carries more than 500 values in an IN list",
           most <= 502, most)
        named = [t for t, _ in seen if t.startswith("SELECT") and re.search(r"FROM (reviews|merge_queue) ", t)]
        ck("the first pass reads the rounds and the queue a page at a time, each read with a LIMIT",
           len(named) == 3 and all(" LIMIT " in t for t in named), named)
        ck("a second pass makes none", store.pr_facts_rows() == 0)


# ── what a pass reads ─────────────────────────────────────────────────────────
@contextlib.contextmanager
def statements(store):
    """The statements the store runs, as (text, parameters), in order."""
    seen = []

    def on(conn, cursor, statement, parameters, context, executemany):
        seen.append((" ".join(statement.split()), parameters))

    event.listen(store.sessions_db.engine, "before_cursor_execute", on)
    try:
        yield seen
    finally:
        event.remove(store.sessions_db.engine, "before_cursor_execute", on)


async def reads():
    print("== what a pass reads ==")
    seen_by_size, old_rows = {}, {}
    for size in (2, 120):
        async with cell() as (store, _):
            uid = project(store, "uc_reads")
            hub = Hub()
            with Clock(T0 - DAY):
                for n in range(1, size + 1):
                    tid = store.create_ticket(uid, "tares", f"t{n}", repo=REPO)
                    store.update_ticket(tid, pr={"url": f"https://github.com/{REPO}/pull/{n}",
                                                 "number": n, "repo": REPO, "state": "closed",
                                                 "merged": True})
                    store.add_review(uid, tid, f"https://github.com/{REPO}/pull/{n}", "a" * 40, "pass",
                                     "ran", None, "crew-reviewer", [], {}, lambda text: "bug", T0 - DAY)
                    store.merge_queue_add(REPO, "main", n, "a" * 40, tid, uid, state="merged")
                    hub.prs[REPO, n] = facts("merged")
            queue = factory_store.queue_table
            with store.sessions_db.begin() as conn:     # written a day ago
                conn.execute(update(queue).values(updated_at=T0 - DAY))
            with Clock():
                await pr_facts.refresh(store, reader=hub)
                one = store.create_ticket(uid, "tares", "new", repo=REPO)
                store.update_ticket(one, pr={"url": f"https://github.com/{REPO}/pull/900", "number": 900,
                                             "repo": REPO, "state": "open"})
                hub.prs[REPO, 900] = facts()
                with statements(store) as seen:
                    await pr_facts.refresh(store, reader=hub, since=T0 - HOUR)
            seen_by_size[size] = seen
            old_rows[size] = hub.calls[-1][1]
    small, grown = seen_by_size[2], seen_by_size[120]
    ck("a later pass runs the same statements on a larger store",
       [s for s, _ in small] == [s for s, _ in grown],
       (len(small), len(grown), [s[:90] for s, _ in grown]))
    ck("it takes only the pull request that is due", old_rows == {2: [900], 120: [900]}, old_rows)
    selects = [(s, p) for s, p in grown if s.upper().startswith("SELECT")]
    rounds = [s for s, _ in selects if re.search(r"FROM reviews\b", s)]
    queued = [s for s, _ in selects if re.search(r"FROM merge_queue\b", s)]
    linked = [(s, p) for s, p in selects if re.search(r"FROM tickets\b", s)]
    ck("it reads the review rounds written since the last pass, not all of them",
       rounds and all("reviews.reviewed_at >=" in s for s in rounds), rounds)
    ck("it reads the merge queue rows changed since the last pass, not all of them",
       queued and all("merge_queue.updated_at >=" in s for s in queued), queued)
    chosen = [s for s, _ in selects if s.startswith("SELECT pull_requests.repo, pull_requests.number, "
                                                    "pull_requests.repo_name FROM pull_requests")]
    ck("the pull requests due come from one statement, which stops at the limit and leaves out the "
       "sample ones itself",
       len(chosen) == 1 and " LIMIT " in chosen[0]
       and re.search(r"NOT \(EXISTS \(SELECT \S+ AS anon_1 FROM tickets WHERE tickets\.pr_repo = pull_requests\.repo "
                     r"AND tickets\.pr_number = pull_requests\.number", chosen[0])
       and not [x for x, _ in linked if x not in chosen], (chosen, linked))

    async with cell() as (store, _):
        uid = project(store, "uc_since")
        tid = store.create_ticket(uid, "tares", "t", repo=REPO)

        def named(n, at):
            store.add_review(uid, tid, f"https://github.com/{REPO}/pull/{n}", "a" * 40, "pass", "ran",
                             None, "crew-reviewer", [], {}, lambda text: "bug", at)

        named(21, T0 - DAY)
        named(22, T0 - MIN)
        store.merge_queue_add(REPO, "main", 23, "a" * 40, tid, uid)
        queue = factory_store.queue_table
        with store.sessions_db.begin() as conn:
            conn.execute(update(queue).where(queue.c.pr == 23).values(updated_at=T0 - DAY))
        store.merge_queue_add(REPO, "main", 24, "a" * 40, tid, uid)
        with store.sessions_db.begin() as conn:
            conn.execute(update(queue).where(queue.c.pr == 24).values(updated_at=T0 - MIN))
        with Clock(), statements(store) as seen:
            await pr_facts.refresh(store, reader=Hub(), since=T0 - HOUR)
        looked = [s for s, _ in seen if s.startswith("SELECT projects.id FROM projects")]
        held = [s for s, _ in seen
                if s.startswith("SELECT pull_requests.repo, pull_requests.number FROM pull_requests")]
        ck("to make them it looks up only the projects and pull requests they name",
           looked and held and all("projects.id IN" in s for s in looked)
           and all("pull_requests.number IN" in s and "pull_requests.repo IN" in s for s in held),
           [s for s, _ in seen])
        later = [bool(row(store, n)) for n in (21, 22, 23, 24)]
        ck("a later pass makes the rows of what was written since the last one",
           later == [False, True, False, True], later)
        with Clock():
            await pr_facts.refresh(store, reader=Hub())
        every = [bool(row(store, n)) for n in (21, 22, 23, 24)]
        ck("the first pass after a start makes every row that is missing", every == [True] * 4, every)


# ── what is written ───────────────────────────────────────────────────────────
async def written():
    print("== what is written ==")
    async with cell() as (store, _):
        hub = Hub()
        with Clock():
            add_rows(store, {"number": 1})
            hub.prs[REPO, 1] = facts("merged", files=[
                {"path": "src/a.py", "additions": 7, "deletions": 1, "change": "MODIFIED"},
                {"path": "uv.lock", "additions": 900, "deletions": 30, "change": "added"},
                {"path": "b.py", "additions": 0, "deletions": 0, "change": "renamed"}])
            await hub.asked(store)
            r = row(store, 1)
            want = {"state": "merged", "title": "A title", "author": "dev-one", "merged_by": "dev-two",
                    "additions": 10, "deletions": 4, "changed_files": 3, "commits": 2,
                    "created_at": T0 - DAY, "merged_at": T0 - HOUR, "closed_at": T0 - HOUR,
                    "merge_commit": "c" * 40, "facts_at": T0, "facts_error": None, "state_seen": True}
            got = {k: r.get(k) for k in want}
            ck("the facts and the merge commit are kept", got == want, got)
            kept = files_of(store, 1)
            ck("each file is kept with its counts and its change in lower case", kept == [
                ("b.py", 0, 0, "renamed"), ("src/a.py", 7, 1, "modified"), ("uv.lock", 900, 30, "added")],
               kept)
            ck("with every file the files are complete", r.get("files_complete") is True,
               r.get("files_complete"))
            hub.prs[REPO, 1] = facts("merged", files=[FILES[0]])
            due_again(store, 1)
            await hub.asked(store)
            ck("a later read replaces the files whole",
               files_of(store, 1) == [("src/a.py", 7, 1, "modified")], files_of(store, 1))
            hub.prs[REPO, 1] = facts("merged", files_more=True)
            due_again(store, 1)
            await hub.asked(store)
            ck("the files are not complete when the reader says there are more",
               row(store, 1).get("files_complete") is False, row(store, 1).get("files_complete"))
            hub.prs[REPO, 1] = facts("merged", changed_files=5)
            due_again(store, 1)
            await hub.asked(store)
            ck("the files are not complete when fewer came than GitHub counts",
               row(store, 1).get("files_complete") is False, row(store, 1).get("files_complete"))
            hub.prs[REPO, 1] = facts("merged", changed_files=1, files=[
                FILES[0], {"path": "d/" + "x" * 3000, "additions": 1, "deletions": 1, "change": "added"}])
            due_again(store, 1)
            await hub.asked(store)
            ck("a path too long to index is left out and the files are not complete",
               [f[0] for f in files_of(store, 1)] == ["src/a.py"]
               and row(store, 1).get("files_complete") is False
               and row(store, 1).get("facts_error") is None,
               ([f[0][:20] for f in files_of(store, 1)], row(store, 1).get("files_complete")))
            hub.prs[REPO, 1] = {"error": "no luck"}
            due_again(store, 1)
            await hub.asked(store)
            r = row(store, 1)
            ck("a failed read keeps the facts and the files",
               r.get("title") == "A title" and r.get("merge_commit") == "c" * 40
               and [f[0] for f in files_of(store, 1)] == ["src/a.py"] and r.get("facts_error") == "no luck",
               r)
            hub.prs[REPO, 1] = facts("merged")
            due_again(store, 1)
            await hub.asked(store)
            ck("a read that works clears the error", row(store, 1).get("facts_error") is None,
               row(store, 1).get("facts_error"))

            add_rows(store, {"number": 2})
            hub.prs[REPO, 2] = facts("closed", merge_commit="d" * 40)
            await hub.asked(store)
            ck("one that did not merge gets no merge commit",
               row(store, 2).get("merge_commit") is None and row(store, 2).get("state") == "closed",
               (row(store, 2).get("merge_commit"), row(store, 2).get("state")))

            # the row holds facts newer than the read
            add_rows(store, {"number": 3, "state": "merged", "title": "New title", "synced_at": T0,
                             "merged_at": T0 - MIN, "closed_at": T0 - MIN})
            hub.prs[REPO, 3] = facts(at=T0 - HOUR, title="Old title")
            await hub.asked(store)
            r = row(store, 3)
            ck("an older read keeps the newer facts", r.get("title") == "New title", r.get("title"))
            ck("an older read fills what the row has none of",
               r.get("additions") == 10 and r.get("author") == "dev-one",
               (r.get("additions"), r.get("author")))
            ck("an older read never undoes a merge", r.get("state") == "merged", r.get("state"))
            add_rows(store, {"number": 4, "state": "open", "synced_at": T0})
            hub.prs[REPO, 4] = facts("merged", at=T0 - HOUR)
            await hub.asked(store)
            r = row(store, 4)
            ck("a read that saw it merged marks it merged though the row is newer",
               r.get("state") == "merged" and r.get("merge_commit") == "c" * 40,
               (r.get("state"), r.get("merge_commit")))
    async with cell() as (store, _):
        hub = Hub()
        with Clock():
            add_rows(store, {"number": 1}, {"number": 2})
            hub.prs[REPO, 1], hub.prs[REPO, 2] = facts(), facts()
            real = store.pr_facts_write

            def fails_for_two(repo, number, *a):
                if number == 2:
                    raise ValueError("a value the store will not take")
                return real(repo, number, *a)

            store.pr_facts_write = fails_for_two
            try:
                await pr_facts.refresh(store, reader=hub)
            except ValueError:
                pass
            store.pr_facts_write = real
            ck("a read the cell cannot keep is marked failed and the others are kept",
               row(store, 1).get("title") == "A title"
               and "could not keep" in (row(store, 2).get("facts_error") or ""),
               (row(store, 1).get("title"), row(store, 2).get("facts_error")))
    async with cell() as (store, _):
        hub = Hub()
        with Clock():
            add_rows(store, {"number": 1, "repo": "example-org/aaa"},
                     {"number": 2, "repo": "example-org/bbb"})
            hub.broken.add("example-org/aaa")
            hub.prs["example-org/bbb", 2] = facts()
            try:
                await pr_facts.refresh(store, reader=hub)
            except RuntimeError:
                pass
            a, b = row(store, 1, "example-org/aaa"), row(store, 2, "example-org/bbb")
            ck("a repository the reader fails on does not stop the others",
               b.get("title") == "A title" and a.get("facts_error") is None and a.get("facts_at") is None,
               (a, b.get("title")))
    async with cell() as (store, _):
        gone, kept = project(store, "uc_gone"), project(store, "uc_kept")
        hub = Hub()
        with Clock():
            add_rows(store, {"number": 1, "project": gone}, {"number": 2, "project": kept})
            hub.prs[REPO, 1], hub.prs[REPO, 2] = facts(), facts()
            await hub.asked(store)
            store.delete_project(gone)
            ck("a deleted project's pull request files go with it", files_of(store, 1) == [],
               files_of(store, 1))
            ck("another project's files stay", len(files_of(store, 2)) == 2, files_of(store, 2))


# ── the GitHub reader ─────────────────────────────────────────────────────────
def node(n, state="MERGED", files=None, more=None, **over):
    """A pull request as GitHub's GraphQL answers it."""
    files = [{"path": "a.py", "additions": 1, "deletions": 0, "changeType": "ADDED"}] \
        if files is None else files
    merged = state == "MERGED"
    return {"url": f"https://github.com/Example-Org/Web/pull/{n}", "state": state, "isDraft": False,
            "title": f"PR {n}", "createdAt": "2026-11-01T10:00:00Z", "updatedAt": "2026-11-02T10:00:00Z",
            "mergedAt": "2026-11-02T09:00:00Z" if merged else None,
            "closedAt": None if state == "OPEN" else "2026-11-02T09:00:00Z",
            "author": {"__typename": "Bot", "login": "dependabot"},
            "mergedBy": {"__typename": "User", "login": "dev"} if merged else None,
            "additions": 1, "deletions": 2, "changedFiles": len(files),
            "commits": {"totalCount": 3}, "baseRefName": "main", "headRefName": "work",
            "headRefOid": "h" * 40, "mergeCommit": {"oid": "abc123"},
            "files": {"pageInfo": {"hasNextPage": bool(more), "endCursor": more}, "nodes": files},
            **over}


def asked_of(body):
    return [int(n) for n in re.findall(r"p\d+: pullRequest\(number: (\d+)\)", body["query"])]


def everything(request, body):
    return httpx.Response(200, json={"data": {"repository": {
        f"p{n}": node(n) for n in asked_of(body)}}})


def github(answer=everything):
    """Put a fake GitHub behind factory_github: `answer(request, body)`. Returns the calls."""
    calls = []

    def handle(request):
        body = json.loads(request.content)
        calls.append((str(request.url), request.headers.get("authorization"), body))
        return answer(request, body)

    factory_github._transport = httpx.MockTransport(handle)
    factory_github.holds.clear()
    return calls


def refused(status=403, headers=None, message="Resource not accessible by personal access token"):
    return lambda request, body: httpx.Response(status, headers=headers or {}, json={"message": message})


GRAPHQL = "https://api.github.com/graphql"


def held_for(url=GRAPHQL):
    return factory_github.holds.get(url, 0.0) - time.monotonic()


async def reader():
    print("== the GitHub reader ==")
    real = factory_github._transport
    name = "Example-Org/Web"
    async with cell() as (store, _):
        read = pr_facts.read_batch
        calls = github()
        got = await read(store, name, [1])
        ck("with no credential every number is unreadable, and nothing is sent",
           calls == [] and got.get(1, {}).get("error", "").startswith(pr_facts.UNREADABLE)
           and "no GitHub credential" in got[1]["error"], (calls, got))

        store.upsert_github_credential("main", "tok-main")
        calls = github()
        got = await read(store, name, list(range(1, 91)))
        sizes = [len(asked_of(b)) for _, _, b in calls]
        ck("90 pull requests go in queries of at most 40", sizes == [40, 40, 10]
           and sorted(got) == list(range(1, 91)), (sizes, len(got)))
        url, auth, body = calls[0]
        ck("a query asks for one repository, given as variables",
           body["variables"] == {"owner": "Example-Org", "name": "Web"}
           and "repository(owner: $owner, name: $name)" in body["query"], body["variables"])
        wanted = ["mergeCommit { oid }", "createdAt", "mergedAt", "closedAt", "state", "isDraft",
                  "title", "author", "mergedBy", "additions deletions changedFiles",
                  "commits { totalCount }", "baseRefName", "headRefName", "url", "files(first: 100)",
                  "pageInfo", "path additions deletions changeType"]
        missing = [w for w in wanted if w not in body["query"]]
        ck("a query asks for everything that is kept", not missing, missing)
        ck("it goes to the GraphQL API with the credential",
           url == GRAPHQL and auth == "Bearer tok-main", (url, auth))
        one = got[1]
        want = {"state": "closed", "merged": True, "author": "dependabot[bot]", "merged_by": "dev",
                "merge_commit": "abc123", "commits": 3, "title": "PR 1", "base": "main",
                "branch": "work", "created_at": "2026-11-01T10:00:00Z",
                "merged_at": "2026-11-02T09:00:00Z", "closed_at": "2026-11-02T09:00:00Z",
                "additions": 1, "deletions": 2, "changed_files": 1, "files_more": False,
                "files": [{"path": "a.py", "additions": 1, "deletions": 0, "change": "added"}]}
        seen = {k: one.get(k) for k in want}
        ck("an answer becomes the facts the row takes", seen == want, seen)
        github(lambda r, b: httpx.Response(200, json={"data": {"repository": {
            "p1": node(1, "OPEN")}}}))
        one = (await read(store, name, [1]))[1]
        ck("an open one is open and has no merge commit",
           (one["state"], one["merged"], one["merge_commit"]) == ("open", False, None),
           (one["state"], one["merged"], one["merge_commit"]))

        def page(start, n):
            return [{"path": f"f{i:04d}", "additions": 1, "deletions": 0, "changeType": "MODIFIED"}
                    for i in range(start, start + n)]

        def paged(request, body):
            if "$after" in body["query"]:
                return httpx.Response(200, json={"data": {"repository": {"pullRequest": {"files": {
                    "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": page(100, 50)}}}}})
            return httpx.Response(200, json={"data": {"repository": {
                "p1": node(1, files=page(0, 100), more="c1", changedFiles=150)}}})

        calls = github(paged)
        one = (await read(store, name, [1]))[1]
        after = calls[1][2]["variables"] if len(calls) > 1 else None
        ck("files past 100 are followed to the end",
           len(one["files"]) == 150 and one["files_more"] is False and len(calls) == 2
           and after == {"owner": "Example-Org", "name": "Web", "number": 1, "after": "c1"},
           (len(one["files"]), one["files_more"], len(calls), after))

        def endless(request, body):
            if "$after" in body["query"]:
                start = int(body["variables"]["after"])
                return httpx.Response(200, json={"data": {"repository": {"pullRequest": {"files": {
                    "pageInfo": {"hasNextPage": True, "endCursor": str(start + 100)},
                    "nodes": page(start, 100)}}}}})
            return httpx.Response(200, json={"data": {"repository": {
                "p1": node(1, files=page(0, 100), more="100", changedFiles=3000)}}})

        calls = github(endless)
        one = (await read(store, name, [1]))[1]
        ck("files stop at 1,000 and say there are more",
           len(one["files"]) == 1000 and one["files_more"] is True and len(calls) == 10,
           (len(one["files"]), one["files_more"], len(calls)))

        def page_lost(request, body):
            if "$after" in body["query"]:
                return httpx.Response(502, json={})
            return httpx.Response(200, json={"data": {"repository": {
                "p1": node(1, files=page(0, 100), more="c1"), "p2": node(2)}}})

        github(page_lost)
        got = await read(store, name, [1, 2])
        ck("a page of files that does not come fails that pull request and no other",
           "did not give the files" in got.get(1, {}).get("error", "") and got.get(2, {}).get("title") == "PR 2",
           got.get(1))

        print("== rate limits ==")
        calls = github(refused(429, {"retry-after": "120"}))
        got = await read(store, name, [1, 2])
        ck("429: nothing is read and nothing is failed", got == {}, got)
        await read(store, name, [1, 2])
        ck("429: the API is held for as long as it says, so nothing more is sent",
           len(calls) == 1 and 100 < held_for() <= 120, (len(calls), held_for()))
        calls = github(refused(403, {"x-ratelimit-remaining": "0",
                                     "x-ratelimit-reset": str(int(time.time()) + 300)}, "x"))
        got = await read(store, name, [1])
        ck("403 with no calls left holds the API until the reset",
           got == {} and 250 < held_for() <= 300, (got, held_for()))
        github(refused(403, {"retry-after": "90"}, "x"))
        got = await read(store, name, [1])
        ck("403 with retry-after is a limit", got == {} and 70 < held_for() <= 90, (got, held_for()))
        github(refused(403, message="You have exceeded a secondary rate limit."))
        got = await read(store, name, [1])
        ck("a 403 that only says rate limit is a limit, held for a default wait",
           got == {} and 40 < held_for() <= 60, (got, held_for()))
        github(lambda r, b: httpx.Response(200, json={"errors": [
            {"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}))
        got = await read(store, name, [1])
        ck("GraphQL's 200 with RATE_LIMITED is a limit",
           got == {} and factory_github.held(GRAPHQL), (got, held_for()))
        github(refused(403))
        got = await read(store, name, [1])
        ck("a plain 403 is a refusal, not a limit",
           got.get(1, {}).get("error", "").startswith(pr_facts.UNREADABLE)
           and not factory_github.held(GRAPHQL), (got, held_for()))
        factory_github.holds.clear()
        factory_github.hold("x", 600)
        factory_github.hold("x", 5)
        ck("a hold is never shortened", held_for("x") > 500, held_for("x"))

        def second_limited(request, body):
            if 41 in asked_of(body):
                return httpx.Response(429, json={})
            return everything(request, body)

        calls = github(second_limited)
        got = await read(store, name, list(range(1, 91)))
        ck("a limit part way keeps what was read and stops",
           sorted(got) == list(range(1, 41)) and len(calls) == 2, (len(got), len(calls)))

        def nearly_spent(request, body):
            r = everything(request, body)
            r.headers.update({"x-ratelimit-remaining": "5", "x-ratelimit-resource": "graphql",
                              "x-ratelimit-reset": str(int(time.time()) + 600)})
            return r

        calls = github(nearly_spent)
        before = dict(factory_github.rate_remaining)
        got = await read(store, name, [1])
        again = await read(store, name, [2])
        ck("under the floor the answer is used and GraphQL is held until the reset",
           sorted(got) == [1] and again == {} and len(calls) == 1 and 550 < held_for() <= 600,
           (sorted(got), again, len(calls), held_for()))
        ck("GraphQL's remaining calls never count as the REST API's",
           factory_github.rate_remaining == before and not factory_github.rate_low(),
           factory_github.rate_remaining)

        with Clock():
            add_rows(store, {"number": 1})
            calls = github(refused(429, {"retry-after": "120"}))
            await pr_facts.refresh(store)
            await pr_facts.refresh(store)
            left = row(store, 1)
            ck("a pass under a limit marks no row failed, and the next one sends nothing",
               left.get("facts_error") is None and left.get("facts_at") is None and len(calls) == 1,
               (left.get("facts_error"), left.get("facts_at"), len(calls)))
            github()
            await pr_facts.refresh(store)
            ck("once the hold is over the daemon's reader fills the row",
               row(store, 1).get("title") == "PR 1" and row(store, 1).get("merge_commit") == "abc123"
               and files_of(store, 1) == [("a.py", 1, 0, "added")],
               (row(store, 1).get("title"), files_of(store, 1)))

        print("== what the cell cannot read ==")
        nobody = lambda r, b: httpx.Response(200, json={"data": {"repository": None}, "errors": [
            {"type": "NOT_FOUND", "path": ["repository"], "message": "Could not resolve"}]})
        github(nobody)
        got = await read(store, name, [1, 2])
        ck("a repository GitHub does not show is unreadable for every number",
           sorted(got) == [1, 2] and all(v["error"].startswith(pr_facts.UNREADABLE) for v in got.values()),
           got)
        github(refused(401, message="Bad credentials"))
        got = await read(store, name, [1])
        ck("a credential GitHub refuses leaves the repository unreadable",
           got.get(1, {}).get("error", "").startswith(pr_facts.UNREADABLE), got)
        github(lambda r, b: httpx.Response(200, json={
            "data": {"repository": {"p1": None, "p2": None}},
            "errors": [{"type": "FORBIDDEN", "path": ["repository", f"p{n}"]} for n in (1, 2)]}))
        got = await read(store, name, [1, 2])
        ck("pull requests all forbidden make the repository unreadable",
           all(v["error"].startswith(pr_facts.UNREADABLE) for v in got.values()) and len(got) == 2, got)
        github(lambda r, b: httpx.Response(200, json={
            "data": {"repository": {"p1": node(1), "p2": None, "p3": node(3)}},
            "errors": [{"type": "NOT_FOUND", "path": ["repository", "p2"]}]}))
        got = await read(store, name, [1, 2, 3])
        ck("a number GitHub has no pull request for fails alone",
           got.get(2, {}).get("error") == f"GitHub has no pull request #2 in {name}"
           and got[1]["title"] == "PR 1" and got[3]["title"] == "PR 3", got.get(2))

        def one_too_big(request, body):
            if 7 in asked_of(body):
                return httpx.Response(502, json={})
            return everything(request, body)

        github(one_too_big)
        got = await read(store, name, list(range(1, 9)))
        ck("one pull request GitHub cannot answer is marked and the rest are read",
           got.get(7, {}).get("error") == f"GitHub did not answer for {name}#7"
           and sorted(n for n, v in got.items() if "title" in v) == [1, 2, 3, 4, 5, 6, 8], got.get(7))
        calls = github(lambda r, b: httpx.Response(502, json={}))
        got = await read(store, name, list(range(1, 9)))
        ck("a GitHub that answers nothing marks nothing, after three queries",
           got == {} and len(calls) == 3, (got, len(calls)))
        got = await read(store, name, [1])
        ck("one pull request asked alone and not answered is left for later", got == {}, got)

        store.upsert_github_credential("second", "tok-second")

        def only_second(request, body):
            if request.headers["authorization"] == "Bearer tok-second":
                return everything(request, body)
            return nobody(request, body)

        calls = github(only_second)
        got = await read(store, name, [1])
        ck("the next credential is tried when one cannot see the repository",
           got.get(1, {}).get("title") == "PR 1" and len(calls) == 2, (got, [c[1] for c in calls]))
        calls = github(lambda r, b: httpx.Response(502, json={}))
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            got = await read(store, name, list(range(1, 9)))
        lines = said.getvalue().splitlines()
        ck("a GitHub that answers nothing says so in one line, whatever the credentials and halves",
           got == {} and len(calls) == 6 and len(lines) == 1 and name in lines[0] and "502" in lines[0],
           (len(calls), lines))
        store.delete_github_credential("main")
        store.upsert_github_credential("second", "tok-second",
                                       api_url="https://ghe.example.com/api/v3")
        calls = github()
        await read(store, name, [1])
        ck("GitHub Enterprise has its GraphQL beside its REST API",
           [c[0] for c in calls] == ["https://ghe.example.com/api/graphql"], [c[0] for c in calls])
    factory_github._transport = real
    factory_github.holds.clear()


# ── the Report ────────────────────────────────────────────────────────────────
TODAY = datetime.now(timezone.utc).date()
MONDAY = TODAY - timedelta(days=TODAY.weekday())


def monday(back):
    """00:00 UTC on the Monday `back` weeks before this week's."""
    return datetime.combine(MONDAY - timedelta(weeks=back), datetime.min.time(), timezone.utc)


async def figures():
    print("== the Report's pull request figures ==")
    real = factory_github._transport
    async with cell() as (store, cx):
        a, b, empty, unread = (project(store, u) for u in ("uc_a", "uc_b", "uc_empty", "uc_unread"))
        only = project(store, "uc_only")                    # pull requests and no ticket
        when = store.create_ticket(a, "tares", "t")        # a delivery in the weeks before
        store.add_ticket_history(when, a, "stage", "merged", None, None, None, monday(2) + 12 * HOUR)
        report.rebuild_all(store)

        def pr(n, created, merged=None, project_=a, repo="org/one", **more):
            return {"number": n, "repo": repo, "repo_name": repo, "project": project_,
                    "created_at": created, "merged_at": merged, "state": "merged" if merged else "open",
                    "state_seen": True, **more}

        read, later, latest = T0, T0 + HOUR, T0 + 2 * HOUR
        add_rows(
            store,
            pr(1, monday(1), monday(1), facts_at=read),
            pr(2, monday(0), facts_at=later),
            pr(3, monday(3), monday(2), facts_at=read),                     # merged in the weeks before
            pr(4, monday(5), monday(4), facts_at=read),                     # merged before those
            pr(5, monday(2), state_seen=None),                              # open only as far as anyone knows
            pr(6, monday(1), monday(0) - timedelta(seconds=1), facts_at=read),
            pr(7, monday(1), monday(0), repo="org/two", repo_name="Org/Two",
               facts_at=latest, facts_error=pr_facts.UNREADABLE + ": GitHub answered 404"),
            pr(8, monday(0), monday(0), project_=b, repo="org/b", facts_at=read),
            pr(9, monday(9), monday(9), repo="org/three", facts_at=read,
               facts_error=pr_facts.UNREADABLE + ": GitHub answered 401"),
            pr(10, monday(9), monday(9), repo="org/three", facts_at=later),  # read since
            pr(11, monday(9), monday(9), repo="org/four", facts_at=latest,
               facts_error="GitHub has no pull request #11 in org/four"),
            pr(12, monday(0), project_=unread, repo="org/new", state_seen=None),
            pr(13, monday(3), monday(2), project_=only, repo="org/only", facts_at=read))
        add_reads(store,
                  (a, "org/one", "org/one", later, None),
                  (a, "org/two", "Org/Two", None, latest),                  # refused, never read
                  (a, "org/three", "org/three", later, read),               # refused, read since
                  (b, "org/b", "org/b", read, None),
                  (only, "org/only", "org/only", read, None))
        sent = []

        def refuse(request):
            sent.append(str(request.url))
            return httpx.Response(500, json={})

        factory_github._transport = httpx.MockTransport(refuse)
        store.upsert_github_credential("main", "tok-main")
        span = {"from": monday(1).date().isoformat(), "to": TODAY.isoformat()}

        async def page(scope):
            r = await cx.get("/api/factory/report", params={**span, "scope": scope})
            assert r.status_code == 200, r.text
            return r.json()

        got = await page(f"project:{a}")
        d = got["sections"]["delivered"]
        by_week = [(w.get("prs_merged"), w.get("prs_opened")) for w in d["weeks"]]
        ck("pull requests merged and opened, week by week", by_week == [(2, 3), (1, 1)], by_week)
        ck("the range has its merged ones, and the open ones are those open now",
           (d.get("prs_merged"), d.get("prs_open")) == (3, 1), (d.get("prs_merged"), d.get("prs_open")))
        ck("and those merged in as many weeks before",
           (d.get("previous") or {}).get("prs_merged") == 1, d.get("previous"))
        facts_ = got.get("pr_facts") or {}
        ck("it says when pull request facts were last read, by a read that worked",
           facts_.get("read_at") == later.isoformat(), facts_)
        ck("it names the repository the cell cannot read, as GitHub names it, and no other",
           facts_.get("unreadable") == ["Org/Two"], facts_)
        whole = await page("factory")
        ck("the whole factory counts every project's",
           whole["sections"]["delivered"].get("prs_merged") == 4,
           whole["sections"]["delivered"].get("prs_merged"))
        none = await page(f"project:{empty}")
        d = none["sections"]["delivered"]
        ck("with no pull request in scope there is nothing to say about reads",
           none.get("pr_facts") is None and (d["prs_merged"], d["prs_open"]) == (0, 0),
           (none.get("pr_facts"), d.get("prs_merged"), d.get("prs_open")))
        new = await page(f"project:{unread}")
        ck("before the first read the page says there was none",
           new.get("pr_facts") == {"read_at": None, "unreadable": []}, new.get("pr_facts"))
        d = (await page(f"project:{only}"))["sections"]["delivered"]
        before = d.get("previous") or {}
        ck("merged pull requests in the weeks before are figures of them, with no ticket there",
           (before.get("prs_merged"), before.get("merged")) == (1, 0) and d["prs_merged"] == 0,
           (d.get("prs_merged"), d.get("previous")))
        ck("a page load calls GitHub for nothing", sent == [], sent)

        # the pass keeps, per project and repository, the last read and the last refusal (F5)
        k = project(store, "uc_kept")
        add_rows(store, pr(21, monday(0), project_=k, repo="org/kept", repo_name="Org/Kept"),
                 pr(22, monday(0), project_=k, repo="org/kept", repo_name="Org/Kept"),
                 pr(23, monday(0), repo="org/none", project_=None))

        def kept():
            q = pull_request_reads
            with store.sessions_db.read() as conn:
                return [tuple(x) for x in conn.execute(select(q.c.project, q.c.repo, q.c.repo_name, q.c.read_at,
                                                              q.c.refused_at).order_by(q.c.project, q.c.repo))
                        if x[0] == k or x[1] == "org/none"]

        store.pr_facts_failed("org/kept", [21, 22], f"{pr_facts.UNREADABLE}: GitHub answered 404", T0)
        ck("a refusal is kept for the project and repository, once, as GitHub names it",
           kept() == [(k, "org/kept", "Org/Kept", None, T0)], kept())
        store.pr_facts_failed("org/kept", [21], "GitHub has no pull request #21", T0 + HOUR)
        ck("a failure that is no refusal keeps nothing", kept() == [(k, "org/kept", "Org/Kept", None, T0)], kept())
        store.pr_facts_write("org/kept", 21, facts("open", at=T0), [], True, T0 + 2 * HOUR)
        ck("a read that works is kept beside the refusal",
           kept() == [(k, "org/kept", "Org/Kept", T0 + 2 * HOUR, T0)], kept())
        store.pr_facts_write("org/kept", 22, facts("open", at=T0), [], True, T0 + HOUR)
        store.pr_facts_failed("org/kept", [22], f"{pr_facts.UNREADABLE}: GitHub answered 404", T0 - HOUR)
        ck("each only ever moves later",
           kept() == [(k, "org/kept", "Org/Kept", T0 + 2 * HOUR, T0)], kept())
        store.pr_facts_failed("org/none", [23], f"{pr_facts.UNREADABLE}: GitHub answered 404", T0)
        ck("a pull request of no project keeps none", all(x[0] == k for x in kept()), kept())
        got_k = await page(f"project:{k}")
        ck("and the page says it: read, and the repository the cell cannot read until a read since",
           got_k.get("pr_facts") == {"read_at": (T0 + 2 * HOUR).isoformat(), "unreadable": []}, got_k.get("pr_facts"))

        # the page reads the rows of its range, not every pull request a project ever had (F5)
        add_rows(store,
                 pr(14, monday(30), monday(30), facts_at=read),
                 pr(15, monday(31), monday(29), facts_at=read),
                 pr(16, monday(33), state="closed", facts_at=read),
                 pr(17, monday(0), project_=b, repo="org/b", facts_at=read))
        with statements(store) as seen:
            again = await page(f"project:{a}")
        mine = [t for t, _ in seen if " FROM pull_requests" in t and " pull_requests.project IN" in t]
        where = mine[0] if len(mine) == 1 else ""
        ck("old pull requests change none of its figures",
           again["sections"]["delivered"] == got["sections"]["delivered"]
           and again.get("pr_facts") == got.get("pr_facts"),
           (again["sections"]["delivered"], got["sections"]["delivered"]))
        ck("one statement reads the pull request table, and its WHERE bounds the rows by what the page shows",
           len(mine) == 1 and where.count("pull_requests.project IN") == 3
           and all(x in where for x in ("pull_requests.merged_at >=", "pull_requests.merged_at <",
                                        "pull_requests.created_at >=", "pull_requests.state =")),
           mine)
        ck("what it says of the reads comes from the table the pass keeps, and not from the pull requests",
           not any("facts_at" in t or "facts_error" in t for t in mine)
           and any(" FROM pull_request_reads " in t for t, _ in seen), mine)
        if store.sessions_db.engine.dialect.name == "sqlite":
            text_, params = next((t, p_) for t, p_ in seen if t in mine)
            with store.sessions_db.read() as conn:
                plan = " ".join(str(x[3]) for x in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + text_, params))
            ck("and every part of that filter uses an index, so the table is never scanned whole",
               "SCAN pull_requests" not in plan and "pull_requests_project_merged" in plan
               and "pull_requests_project_created" in plan and "pull_requests_project_state" in plan, plan)
    factory_github._transport = real


# ── the daemon's loop ─────────────────────────────────────────────────────────
async def loop():
    print("== the loop ==")
    real, most = pr_facts.refresh, pr_facts.WAKE_MOST
    passes, given = [], []

    async def counted(store, reader=None, since=None):
        passes.append(1)
        given.append((since, pr_facts.now_utc()))
        if len(passes) == 1:
            raise RuntimeError("a pass that fails")

    pr_facts.refresh = counted

    async def runs(every, want, wait=5.0):
        passes.clear()
        given.clear()
        os.environ["TARES_PR_SYNC_SECONDS"] = every
        stop = asyncio.Event()
        task = asyncio.create_task(pr_facts.run(None, stop))
        until = time.monotonic() + wait
        while time.monotonic() < until and len(passes) < want and not task.done():
            await asyncio.sleep(0.01)
        done, died = task.done(), task.done() and task.exception() is not None
        stop.set()
        try:
            await asyncio.wait_for(task, 2)
        except Exception:
            died = True
        return len(passes), done, died

    off = [await runs(v, 1, 0.2) for v in ("off", "0", "none")]
    ck("the switch that turns off the pull request sync turns this pass off",
       off == [(0, True, False)] * 3, off)
    n, _, died = await runs("0.01", 3)
    ck("the loop makes pass after pass and lives through one that fails", n >= 3 and not died, (n, died))
    ck("it looks at every row until a pass has worked", [s for s, _ in given[:2]] == [None, None], given)
    third, before = given[2][0], given[1][1]
    ck("then only from a little before the last pass that worked",
       third is not None and abs(before - pr_facts.OPEN_AFTER - third) < MIN, (third, before))
    pr_facts.WAKE_MOST = 0.01
    n, _, _ = await runs("100000", 2)
    ck("a long interval still wakes often enough", n >= 2, n)
    pr_facts.WAKE_MOST = most
    n, done, _ = await runs("100", 1, 0.2)
    ck("the first pass waits one interval", n == 0 and not done, (n, done))
    pr_facts.refresh = real
    os.environ["TARES_PR_SYNC_SECONDS"] = "off"


async def main():
    for section in (rows, due, bounded, limited, reads, written, reader, figures, loop):
        if sys.argv[1:] and section.__name__ not in sys.argv[1:]:
            continue
        try:
            await section()
        except Exception as e:
            ck(f"section {section.__name__} ran to its end", False, f"{type(e).__name__}: {e}")


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
