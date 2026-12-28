"""The status writes of one ticket land in the order of its moves, in Linear and in GitHub Issues (TR-1971).

Every case holds a request at one exact place (after it read the ticket, before it has the ticket's write lock,
or while the ticket system answers) and lets newer ones pass it, so nothing depends on timing. The same cases run
against a fake Linear and a fake GitHub: two direct writes, a direct write and a retry, every order of three
requests, a write that fails late, a restart, an issue a person moved (before the first write, or while a late one was on its way), and the requests that must still go out.

Run: python tests/test_tickets_order.py
"""
import asyncio
import itertools
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from _env import scrub_os_environ
scrub_os_environ()

from sqlalchemy import update

from tares import github_tickets as gt
from tares import factory_api, linear
from tares.envelope import now_utc
from tares.integrations import tickets
from tares.integrations.builtin.tickets_github import TicketsGithub
from tares.integrations.builtin.tickets_linear import TicketsLinear
from tares.integrations.types import Status
from tares.session_store.tables import tickets as tickets_table
from tares.store import Store

ok = fail = 0


def ck(label, cond, detail=""):
    global ok, fail
    ok, fail = ok + bool(cond), fail + (not cond)
    print(f"  {'ok  ' if cond else 'FAIL'} {label}" + ("" if cond else f"  {str(detail)[:400]}"), flush=True)


# ── the two fakes: one issue each, and what was written to it ─────────────────
ISSUE = {}      # state: todo, in_progress, in_review, done, canceled
SENT = []       # the status each write to the issue gave it
GATE = {}       # "write" -> (reached, go): the next write waits there; "down" -> the next write fails
NAMES = {"todo": ("Todo", "unstarted"), "in_progress": ("In Progress", "started"), "in_review": ("In Review", "started"),
         "done": ("Done", "completed"), "canceled": ("Canceled", "canceled")}
NODES = [{"id": k, "name": n, "type": t, "position": i} for i, (k, (n, t)) in enumerate(NAMES.items())]


async def at_the_gate(error):
    if "write" in GATE:
        reached, go = GATE.pop("write")
        reached.set()
        await go.wait()
    if GATE.pop("down", None):
        raise error("the system is down")


async def linear_query(store, gql, variables=None, conn=None):
    if "mutation" in gql:
        await at_the_gate(linear.LinearError)
        ISSUE["state"] = variables["state"]
        SENT.append(ISSUE["state"])
        return {"issueUpdate": {"success": True}}
    return {"issue": {"id": variables["id"], "state": next(n for n in NODES if n["id"] == ISSUE["state"]),
                      "team": {"id": "tm", "name": "Team", "states": {"nodes": NODES}}}}


linear.query = linear_query


class FakeGithub(TicketsGithub):
    """The real integration on one issue: closed, or open with or without the in progress label."""
    async def _ctx(self, uid):
        return None

    async def _ensure_label(self, ctx, name, color):
        return None

    async def _rest(self, ctx, method, path, body=None, allow=(), **kw):
        s = ISSUE["state"]
        if method != "GET":
            await at_the_gate(gt.GitHubTicketsError)
            if method == "PATCH":
                ISSUE["state"] = ("done" if body["state"] == "closed" else
                                  "in_progress" if ISSUE.get("label") else "todo")
            else:
                ISSUE["label"] = method == "POST"
                ISSUE["state"] = "in_progress" if ISSUE["label"] else "todo"
            SENT.append(ISSUE["state"])
            return {}
        label = ISSUE.get("label") or s in ("in_progress", "in_review")
        return {"number": 1, "state": "closed" if s in ("done", "canceled") else "open", "title": "Work",
                "state_reason": {"done": "completed", "canceled": "not_planned"}.get(s),
                "labels": [{"name": gt.IN_PROGRESS}] if label else []}


tmp = tempfile.mkdtemp(prefix="tares-tickets-order-")
_n = [0]


def shows(system, status):
    """The status as the system can show it: GitHub has no In Review."""
    return "in_progress" if system == "github" and status == "in_review" else status


class World:
    """A cell with one ticket that lives in `system`, whose issue shows `status`."""

    def __init__(self, system, stage="doing", status="in_progress"):
        _n[0] += 1
        self.system, self.home = system, os.path.join(tmp, f"c{_n[0]}")
        self.cls = TicketsLinear if system == "linear" else FakeGithub
        os.makedirs(self.home)
        self.store = Store(self.home)
        self.store.create_project("p1", "Invoices")
        self.tid = self.store.create_ticket("p1", system, "Work", external_id="i1", identifier="GH-1", status=status)
        self.store.update_ticket(self.tid, stage=stage)
        ISSUE.clear()
        ISSUE["state"] = status
        if system == "github":
            ISSUE["label"] = status == "in_progress"
        SENT.clear()
        GATE.clear()

    def backend(self, store=None):
        return self.cls(store or self.store)

    def ticket(self):
        return self.store.get_ticket("p1", self.tid)

    def move(self, stage, row=False):
        """The ticket moves, as a route or a refresh moves it; `row` leaves the status waiting with the move."""
        self.store.update_ticket(self.tid, stage=stage, **({"writeback": self.system} if row else {}))
        return self.ticket()

    def row(self):
        r = self.store.get_pending_writeback(self.tid)
        return r and (r["status"], r["attempts"])

    def is_(self, status):
        return ISSUE["state"] == shows(self.system, status)

    def seen(self):
        return ISSUE["state"], SENT, self.row()


BEFORE_LOCK = {}        # task -> (reached, go): it waits there right before it takes the write lock
_real_lock = tickets.write_lock


class AtTheLock:
    def __init__(self, lock):
        self.lock = lock

    async def __aenter__(self):
        held = BEFORE_LOCK.pop(asyncio.current_task(), None)
        if held:
            held[0].set()
            await held[1].wait()
        await self.lock.acquire()

    async def __aexit__(self, *a):
        self.lock.release()


tickets.write_lock = lambda ticket: AtTheLock(_real_lock(ticket))


async def held_retry(w):
    """A sync's retry that has read what waits and stands right before the ticket's write lock."""
    task = asyncio.create_task(w.backend().retry_pending("p1"))
    reached, go = BEFORE_LOCK[task] = asyncio.Event(), asyncio.Event()
    await reached.wait()
    return task, go


class Held:
    """A backend whose next look at the ticket waits, once it has it, until `go`."""

    def __init__(self, w):
        self.b, self.read, self.free = w.backend(), threading.Event(), threading.Event()
        real = self.b._ticket

        def look(*a):
            t = real(*a)
            if not self.read.is_set():
                self.read.set()
                self.free.wait(20)
            return t
        self.b._ticket = look

    async def reached(self):
        assert await asyncio.to_thread(self.read.wait, 20)

    def go(self):
        self.free.set()


async def write(w, stage, status):
    """A move and the write of its status, start to end."""
    await w.backend().set_status(w.move(stage), status)


async def direct(system):
    print(f"== {system}: an older direct write is overtaken ==")
    w = World(system, stage="review", status="in_review" if system == "linear" else "in_progress")
    old = Held(w)
    late = asyncio.create_task(old.b.set_status(w.move("changes"), Status.in_progress))
    await old.reached()
    await write(w, "review", Status.in_review)
    old.go()
    await late
    ck("changes, then review: the issue is not taken back to in progress", w.is_("in_review") and w.row() is None, w.seen())

    w = World(system)
    old = Held(w)
    late = asyncio.create_task(old.b.set_status(w.move("review"), Status.in_review))
    await old.reached()
    await write(w, "merged", Status.done)
    n = len(SENT)
    old.go()
    await late
    ck("review, then merged: the issue stays done, and nothing more is written", w.is_("done") and len(SENT) == n
       and w.row() is None, w.seen())

    w = World(system)
    asked = w.move("review")        # the whole request is late: it has not even read the ticket yet
    await write(w, "merged", Status.done)
    await w.backend().set_status(asked, Status.in_review)
    ck("a request that only starts after the newer one is done is out of date too", w.is_("done"), w.seen())

    w = World(system)
    reached, go = GATE["write"] = asyncio.Event(), asyncio.Event()
    first = asyncio.create_task(w.backend().set_status(w.move("merged"), Status.done))
    await reached.wait()
    w.store.update_ticket(w.tid, stage="changes")
    asked = w.ticket()
    w.store.update_ticket(w.tid, stage="shipped")
    waits = asyncio.create_task(w.backend().set_status(asked, Status.in_progress))
    for _ in range(5):
        await asyncio.sleep(0.01)
    go.set()
    await asyncio.gather(first, waits)
    ck("one that waited for the lock is looked at again when it has it", w.is_("done"), w.seen())


async def orders(system):
    print(f"== {system}: three requests at once, in every order ==")
    moves = (("changes", Status.in_progress), ("review", Status.in_review), ("merged", Status.done))
    for row in (False, True):
        bad = []
        for order in itertools.permutations(range(3)):
            w = World(system, stage="todo", status="todo")
            held = [Held(w) for _ in moves]
            tasks = []
            for h, (stage, status) in zip(held, moves):
                tasks.append(asyncio.create_task(h.b.set_status(w.move(stage, row), status)))
                await h.reached()
            for i in order:
                held[i].go()
                await tasks[i]
            if not w.is_("done") or w.row() is not None:
                bad.append((order, w.seen()))
        ck(f"the last move wins in all six{', with a row left by each move' if row else ''}", not bad, bad)


async def retries(system):
    print(f"== {system}: a retry and a direct write ==")
    w = World(system)
    old = Held(w)
    late = asyncio.create_task(old.b.set_status(w.move("changes"), Status.in_progress))
    await old.reached()
    w.move("merged", row=True)
    ck("the newer move is written by the retry", await w.backend().retry_pending("p1") == 1 and w.is_("done"), w.seen())
    n = len(SENT)
    old.go()
    await late
    ck("the older direct write does not reopen the issue", w.is_("done") and len(SENT) == n and w.row() is None, w.seen())

    w = World(system)
    w.move("changes", row=True)
    late, go = await held_retry(w)
    await write(w, "merged", Status.done)
    go.set()
    ck("an older retry finds its status written and does nothing", await late == 0 and w.is_("done") and w.row() is None,
       w.seen())

    w = World(system, stage="todo", status="todo")
    w.move("changes", row=True)
    late, go = await held_retry(w)
    w.store.update_ticket_owner(w.tid, "tares")     # the project let go of the system meanwhile
    go.set()
    ck("a retry whose ticket left the system meanwhile writes nothing, and its row goes", await late == 0 and SENT == []
       and w.row() is None, w.seen())

    w = World(system, stage="todo", status="todo")
    w.move("changes", row=True)
    got = await asyncio.gather(*(w.backend().retry_pending("p1") for _ in range(4)))
    ck("four retries at once write it once", sum(got) == 1 and w.is_("in_progress") and len(SENT) == 1, (got, w.seen()))


async def failures(system):
    print(f"== {system}: an older write that fails late ==")
    for row in (False, True):
        w = World(system, stage="todo", status="todo")
        reached, go = GATE["write"] = asyncio.Event(), asyncio.Event()
        GATE["down"] = True
        late = asyncio.create_task(w.backend().set_status(w.move("changes", row), Status.in_progress))
        await reached.wait()
        new = asyncio.create_task(w.backend().set_status(w.move("merged"), Status.done))
        await asyncio.sleep(0.05)
        go.set()
        await asyncio.gather(late, new)
        ck(f"the newer status lands, and no row asks for the older one{' (a row was there)' if row else ''}",
           w.is_("done") and w.row() is None, w.seen())
        await w.backend().retry_pending("p1")
        ck("so the next sync takes nothing back", w.is_("done"), w.seen())

    w = World(system)
    asked = w.move("changes")
    await write(w, "merged", Status.done)
    factory_api._keep(w.store, asked, system, Status.in_progress, "the ticket system is slow to answer")
    ck("nor does a route that stopped waiting leave one", w.row() is None, w.seen())
    w = World(system)
    asked = w.move("merged")
    factory_api._keep(w.store, asked, system, Status.done, "the ticket system is slow to answer")
    ck("a status the ticket still asks for is kept", w.row() == ("done", 1), w.seen())

    w = World(system)       # what an older Tares could leave: the row of a stage the ticket is no longer in
    w.store.pending_writeback_fail(w.tid, system, "in_progress", "down", now_utc())
    with w.store.sessions_db.begin() as conn:
        conn.execute(update(tickets_table).where(tickets_table.c.id == w.tid).values(stage="merged"))
    await w.backend().retry_pending("p1")
    ck("a row left for an earlier stage is retried as the stage of now, and goes", w.is_("done") and w.row() is None, w.seen())


async def restart(system):
    print(f"== {system}: Tares stops in between ==")
    w = World(system, stage="todo", status="todo")
    old = Held(w)
    late = asyncio.create_task(old.b.set_status(w.move("changes", row=True), Status.in_progress))
    await old.reached()
    w.move("merged", row=True)      # and Tares stops before it writes this one
    old.go()
    await late
    ck("the older request writes nothing, and the newer status still waits", SENT == [] and w.row() == ("done", 0), w.seen())
    w.store.close()
    w.store = Store(w.home)
    ck("the next start writes it, once", await w.backend().retry_pending("p1") == 1 and w.is_("done") and SENT == ["done"]
       and w.row() is None, w.seen())
    ck("and then has nothing left to do", await w.backend().retry_pending("p1") == 0 and SENT == ["done"], w.seen())


async def by_hand(system):
    print(f"== {system}: what a person decided stands ==")
    for there in ("done", "canceled", "todo"):
        w = World(system, stage="review", status="in_review" if system == "linear" else "in_progress")
        w.store.update_ticket(w.tid, status="in_progress")
        old = Held(w)
        late = asyncio.create_task(old.b.set_status(w.move("changes", row=True), Status.in_progress))
        await old.reached()
        await w.backend().retry_pending("p1")               # the sync wrote it already
        ISSUE.update(state=there, label=False)              # then a person moved the issue, and the sync read that
        w.store.update_ticket(w.tid, status=there, unless_pending=True, why="moved by hand")
        n = len(SENT)
        old.go()
        await late
        ck(f"an issue moved to {there} is not moved again by the late request", ISSUE["state"] == there and len(SENT) == n
           and w.row() is None, w.seen())


async def first_write(system):
    print(f"== {system}: a person moved the issue after the move, before its first write ==")
    for there in ("done", "canceled", "todo"):
        w = World(system, stage="review")
        asked = w.move("changes", row=True)
        ISSUE.update(state=there, label=False)
        await w.backend().set_status(asked, Status.in_progress)
        ck(f"an issue moved to {there} stays there, and nothing waits any more", ISSUE["state"] == there and SENT == []
           and w.row() is None, w.seen())
        w.store.update_ticket(w.tid, status=there, unless_pending=True, why="moved by hand")
        ck("so the next sync brings that into the ticket", w.ticket()["status"] == there, w.ticket()["status"])

    w = World(system, stage="todo", status="todo")
    asked = w.move("changes", row=True)
    late = asyncio.create_task(w.backend().set_status(asked, Status.in_progress))
    reached, go = BEFORE_LOCK[late] = asyncio.Event(), asyncio.Event()
    await reached.wait()
    await w.backend().retry_pending("p1")               # a sync was first and wrote it
    ISSUE.update(state="done", label=False)             # then a person closed the issue; no sync has read that yet
    n = len(SENT)
    go.set()
    await late
    ck("a status a sync wrote meanwhile is not written again over a person's move", w.is_("done") and len(SENT) == n, w.seen())

    w = World(system, stage="review")
    asked = w.move("changes", row=True)
    async with _real_lock(w.tid):       # another write of the ticket is on its way, longer than a route waits
        wait, factory_api.STATUS_WAIT = factory_api.STATUS_WAIT, 0.05
        await route_writes(w, asked)
        factory_api.STATUS_WAIT = wait
        ck("a route that stops waiting does not count as a try: nothing was sent yet", w.row() == ("in_progress", 0), w.seen())
        ISSUE.update(state="done", label=False)
    await asyncio.gather(*list(factory_api._WRITING))
    ck("so a person's move meanwhile stands there too", w.is_("done") and SENT == [] and w.row() is None, w.seen())

    w = World(system, stage="review")
    w.store.update_ticket(w.tid, status="todo")         # the sync had read todo before the move
    ISSUE.update(state="todo", label=False)
    asked = w.move("changes", row=True)
    GATE["down"] = True
    await w.backend().set_status(asked, Status.in_progress)
    ck("a write that was tried and failed is kept as one", w.row() == ("in_progress", 1), w.seen())
    ISSUE.update(state="done", label=False)
    await w.backend().set_status(w.ticket(), Status.in_progress)
    ck("and from then on Tares's status stands, as before", w.is_("in_progress") and w.row() is None, w.seen())

    w = World(system, stage="review")
    asked = w.move("changes")           # a move that leaves nothing waiting: a person's, the queue's, no outside reviewer
    ISSUE.update(state="done", label=False)
    await w.backend().set_status(asked, Status.in_progress)
    ck("a move with nothing waiting writes its status, as before", w.is_("in_progress"), w.seen())

    w = World(system, stage="review")
    asked = w.move("merged", row=True)
    ISSUE.update(state="todo", label=False)
    await w.backend().set_status(asked, Status.done)
    ck("a merge closes the issue all the same", w.is_("done") and w.row() is None, w.seen())


async def written_already(system):
    print(f"== {system}: a sync wrote the move's status, a person moved the issue, and only then the direct write goes on ==")

    async def by_a_sync(w, there="done"):
        got = await w.backend().retry_pending("p1")
        ISSUE.update(state=there, label=False)      # by a person; no sync has read it yet
        return got

    for there in ("done", "canceled", "todo"):
        w = World(system, stage="todo", status="todo")
        old = Held(w)                               # it has read the ticket, and not yet what waits
        late = asyncio.create_task(old.b.set_status(w.move("changes", row=True), Status.in_progress))
        await old.reached()
        landed = await by_a_sync(w, there)
        n = len(SENT)
        old.go()
        await late
        ck(f"held before it looks at what waits: an issue moved to {there} stays there", landed == 1 and ISSUE["state"] == there
           and len(SENT) == n and w.row() is None, w.seen())

    w = World(system, stage="todo", status="todo")
    asked = w.move("changes", row=True)
    await by_a_sync(w)
    await w.backend().set_status(asked, Status.in_progress)
    ck("held before it starts at all", w.is_("done"), w.seen())
    await w.backend().set_status({"id": w.tid, "project": "p1"}, Status.in_progress)
    ck("and asked by the ticket's id alone", w.is_("done"), w.seen())

    w = World(system)
    asked = w.move("merged", row=True)
    await by_a_sync(w, "todo")
    await w.backend().set_status(asked, Status.done)
    ck("a merge that was written and then reopened by a person is not closed again", ISSUE["state"] == "todo", w.seen())

    w = World(system, stage="todo", status="todo")
    w.move("review", row=True)                      # Tares stopped here, say, so it still waits
    asked = w.move("changes")                       # and then the queue sends it back: the row follows
    await by_a_sync(w)
    await w.backend().set_status(asked, Status.in_progress)
    ck("a move that only took a waiting status along", w.is_("done"), w.seen())
    w = World(system, stage="todo", status="todo")
    w.move("changes", row=True)
    asked = w.move("blocked")                       # another stage with the same status
    await by_a_sync(w)
    await w.backend().set_status(asked, Status.in_progress)
    ck("also to a stage with the same status", w.is_("done"), w.seen())

    w = World(system, stage="todo", status="todo")
    asked = w.move("changes")
    factory_api._keep(w.store, asked, system, Status.in_progress, "the ticket system is slow to answer", False)
    await by_a_sync(w)
    await w.backend().set_status(asked, Status.in_progress)
    ck("a write its route stopped waiting for, which a sync made meanwhile", w.is_("done"), w.seen())

    w = World(system, stage="todo", status="todo")
    asked = w.move("changes", row=True)
    await by_a_sync(w)
    await write(w, "doing", Status.in_progress)     # a person takes it up in Tares, which writes the same status
    ISSUE.update(state="done", label=False)         # and then the issue is closed
    await w.backend().set_status(asked, Status.in_progress)
    ck("a request of an earlier move, after a later one with the same status was written", w.is_("done"), w.seen())

    w = World(system, stage="todo", status="todo")
    asked = w.move("changes")
    await w.backend().set_status(asked, Status.in_progress)
    factory_api._keep(w.store, asked, system, Status.in_progress, "the ticket system is slow to answer", False)
    ISSUE.update(state="done", label=False)
    await w.backend().retry_pending("p1")
    ck("a route that stopped waiting right when the write landed leaves nothing to retry", w.is_("done") and w.row() is None,
       w.seen())

    for name, stage, row in (("a person's move", "doing", False), ("the same stage again", "changes", False)):
        w = World(system, stage="todo", status="todo")
        w.move("changes", row=True)
        await by_a_sync(w)
        await w.backend().set_status(w.move(stage, row), Status.in_progress)
        ck(f"a new move after that is a new request, and goes out as before: {name}", w.is_("in_progress"), w.seen())
    w = World(system, stage="todo", status="todo")
    w.move("changes", row=True)
    await w.backend().retry_pending("p1")
    await w.backend().set_status(w.move("review", row=True), Status.in_review)
    await w.backend().set_status(w.move("changes", row=True), Status.in_progress)
    ck("each later move with a row is written too", w.is_("in_progress") and w.row() is None
       and (system == "github" or SENT == ["in_progress", "in_review", "in_progress"]), w.seen())


async def route_writes(w, asked):
    """The write as a route makes it, with this file's integration in the place of the real one."""
    real = factory_api.integrations_registry.get
    factory_api.integrations_registry.get = lambda slot, name: w.cls if name == w.system else real(slot, name)
    try:
        await factory_api._write(w.store, asked, w.system, Status.in_progress)
    finally:
        factory_api.integrations_registry.get = real


async def goes_out(system):
    print(f"== {system}: what still goes out ==")
    w = World(system, stage="todo", status="todo")
    old = Held(w)
    late = asyncio.create_task(old.b.set_status(w.move("changes"), Status.in_progress))
    await old.reached()
    old.go()
    await late
    ck("a late request nobody overtook", w.is_("in_progress"), w.seen())
    w = World(system, stage="review")
    asked = w.move("merged")
    w.store.update_ticket(w.tid, status="todo", unless_pending=True)
    ISSUE.update(state="todo", label=False)
    await w.backend().set_status(asked, Status.done)
    ck("a merge, also when somebody put the issue back to todo", w.is_("done"), w.seen())
    w = World(system, stage="merged", status="done")
    w.store.update_ticket(w.tid, status="done")
    await write(w, "doing", Status.in_progress)
    ck("a closed ticket a person takes up again", w.is_("in_progress"), w.seen())
    w = World(system, stage="todo", status="todo")
    w.store.update_ticket(w.tid, stage=None)
    await w.backend().set_status({"id": w.tid, "project": "p1"}, Status.in_progress)
    ck("a ticket with no stage, asked by its id alone", w.is_("in_progress"), w.seen())
    w = World(system)
    w.move("changes")
    w.move("review")
    await w.backend().set_status(w.move("changes"), Status.in_progress)
    ck("a stage the ticket came back to", w.is_("in_progress"), w.seen())


async def main():
    for system in ("linear", "github"):
        for case in (direct, orders, retries, failures, restart, by_hand, first_write, written_already, goes_out):
            await case(system)


asyncio.run(main())
print(f"\n{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
