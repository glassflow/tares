"""One read of each table per request (tares/reads.py, TR-1828).

On the store, inside a read context:
- a set is read once per request, however many readers ask and however often;
- a narrower scope inside the request's (one project of OPEN) is answered without a statement;
- an ask the scope does not cover raises under TARES_READS_STRICT=1, and runs its own statement
  without it;
- a write empties the context: what was read before it is read again after it; a read inside an
  open write transaction keeps nothing; a POST, PUT or DELETE has no context at all;
- the readers answer the same with a context and without one (a background job, the CLI);
- a reader hands out its own copy: a caller that changes what it got changes no one else's.
On the daemon: every request has a context, auth on or off; two requests share nothing, so a read
after a write in another request shows the write.

Both backends: SQLite, and Postgres with TARES_TEST_PG and tests/pg_harness on PYTHONPATH.

Run: .venv/bin/python tests/test_reads.py
"""
import asyncio
import contextlib
import contextvars
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="tares-reads-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx  # noqa: E402
from sqlalchemy import event  # noqa: E402

from tares import read_sets as reads  # noqa: E402
from tares.session_store.tables import settings as store_settings  # noqa: E402
from tares.store import Store  # noqa: E402

PASS = FAIL = 0


def ck(label, cond, detail: object = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


class Counter:
    """The statements the store's engine runs while it is open (BEGIN, on SQLite, left out)."""

    def __init__(self, store):
        self.engine, self.n, self.sql = store.sessions_db.engine, 0, []

    def _seen(self, conn, cursor, statement, *a):
        if statement.strip().upper() not in ("BEGIN", "BEGIN IMMEDIATE", "COMMIT"):
            self.n += 1
            self.sql.append(statement)

    def __enter__(self):
        event.listen(self.engine, "before_cursor_execute", self._seen)
        return self

    def __exit__(self, *exc):
        event.remove(self.engine, "before_cursor_execute", self._seen)


@contextlib.contextmanager
def request(scope=reads.CELL):
    """A read context as the middleware opens one for a request, at `scope`."""
    ctx = reads.Reads(scope)
    token = reads._CTX.set(ctx)
    try:
        yield ctx
    finally:
        ctx.off()
        reads._CTX.reset(token)


def seed(store):
    for i in range(4):
        uid = f"uc_r{i}"
        store.create_project(uid, f"Reads {i}", goal="goal")
        store.set_project_kind(uid, "software_factory")
        m = store.create_milestone(uid, "M1", "it works", [])
        for j in range(3):
            tid = store.create_ticket(uid, "tares", f"Ticket {j} of {i}", milestone=m)
            store.update_ticket(tid, stage="review" if j == 0 else "doing", status="in_progress")
            store.add_ticket_history(tid, uid, "stage", "review", None, "builder", "builder", None)
    store.update_project("uc_r3", status="done")
    for t in store.list_tickets("uc_r3"):       # nothing left in review: OPEN does not cover it
        store.update_ticket(t["id"], stage="merged", status="done")
    store.set_setting("reads.a", "1")
    store.set_setting("reads.b", "2")


def store_cases(store):
    print(f"== the store ({store.sessions_db.dialect}) ==")

    with Counter(store) as c, request():
        a, b, a2 = store.get_setting("reads.a"), store.get_setting("reads.b"), store.get_setting("reads.a")
        names = store.project_names()
        p0 = store.get_project("uc_r0")
    ck("settings are read once per request, as a set", c.n == 2 and (a, b, a2) == ("1", "2", "1"),
       (c.n, c.sql))
    ck("and the projects once, for every reader of them", names["uc_r0"] == "Reads 0" and p0["id"] == "uc_r0")

    with Counter(store) as c, request(reads.OPEN):
        mine = store.list_tickets("uc_r1")
        first = c.n
        for uid in ("uc_r0", "uc_r1", "uc_r2"):
            store.list_tickets(uid)
        store.tickets_by_project(["uc_r0", "uc_r2"])
        after = c.n
    ck("at OPEN the tickets of the open projects are one statement (with the projects for its scope)",
       first <= 2 and len(mine) == 3, (first, c.sql))
    ck("a narrower ask inside OPEN is answered without a statement", after == first, (first, after))

    with Counter(store) as c, request(reads.PROJECT("uc_r2")):
        store.list_tickets("uc_r2")
        store.list_milestones("uc_r2")
        n = c.n
        store.get_ticket("uc_r2", "T1")
        store.ticket_history(store.list_tickets("uc_r2")[0]["id"])
        store.list_tickets("uc_r2")
    ck("at PROJECT one project's tickets and milestones are one statement each", n == 2, (n, c.sql))
    ck("a ticket of the project adds none; its history two (the history, and the people it names)",
       c.n == 4, (c.n, c.sql))

    os.environ["TARES_READS_STRICT"] = "1"
    try:
        with request(reads.PROJECT("uc_r2")):
            raised = None
            try:
                store.list_tickets("uc_r1")
            except reads.OutsideScope as e:
                raised = e
        ck("an ask outside the request's scope raises under the test flag", raised is not None)
        with request(reads.OPEN):
            raised = None
            try:
                store.list_tickets("uc_r3")      # a finished project is not OPEN's
            except reads.OutsideScope as e:
                raised = e
        ck("a finished project's tickets are outside OPEN", raised is not None)
    finally:
        os.environ.pop("TARES_READS_STRICT", None)
    with Counter(store) as c, request(reads.OPEN):
        got = store.list_tickets("uc_r3")
    ck("without the flag it is answered by a statement of its own", len(got) == 3 and c.n >= 1, c.n)

    with Counter(store) as c, request():
        store.get_setting("reads.a")
        store.set_setting("reads.a", "9")
        got = store.get_setting("reads.a")
        n_after = c.n
        again = store.get_setting("reads.a")
    ck("a write empties the context: the read after it sees the write", got == "9", got)
    ck("and what is read after the write is kept until the next one", c.n == n_after and again == "9",
       (n_after, c.n, again))
    store.set_setting("reads.a", "1")

    with Counter(store) as c, request():
        with store.sessions_db.begin() as conn:
            conn.execute(store_settings.update().where(store_settings.c.key == "reads.a").values(value="new"))
            inside = store.get_setting("reads.a")     # another connection: the old value
        n = c.n
        after = store.get_setting("reads.a")
    ck("a read inside an open write transaction is not kept: after the commit the write shows",
       after == "new" and c.n > n, (inside, after, n, c.n))
    store.set_setting("reads.a", "1")

    with Counter(store) as c, request():
        store.get_setting("reads.b")
        n = c.n
        with store._swrite:          # a check that guards a write reads what is there now
            store.get_setting("reads.b")
            store.get_setting("reads.b")
        inside = c.n - n
        store.get_setting("reads.b")
    ck("under the store's write lock every read is fresh, and nothing is kept",
       inside == 2 and c.n == n + 2, (n, inside, c.n))

    print("== the same answers with a context and without ==")
    def answers():
        return {
            "projects": store.list_projects(),
            "open": store.list_projects(kind="software_factory", status_not_in=("done",)),
            "names": store.project_names(),
            "tickets": [store.list_tickets(f"uc_r{i}") for i in range(4)],
            "by_project": store.tickets_by_project([f"uc_r{i}" for i in range(4)]),
            "ticket": store.get_ticket("uc_r1", "T2"),
            "milestones": store.milestones_by_project([f"uc_r{i}" for i in range(4)]),
            "people": store.list_people(),
            "handovers": store.handovers_by_project(),
            "review": store.review_tickets(),
            "entered": store.entered_stage([t["id"] for i in range(4) for t in store.list_tickets(f"uc_r{i}")],
                                           "review"),
            "desk": store.list_desk("open"),
            "docs": store.list_cell_docs(),
            "choice": store.get_choice("tickets"),
        }
    plain = answers()
    for scope in (reads.CELL, reads.OPEN):
        with request(scope):
            within = answers()
        for k in plain:
            ck(f"{k}: the same at {scope!r} as with no context", within[k] == plain[k], (within[k], plain[k]))

    held = store.list_tickets("uc_r0")[0]
    store.update_ticket(held["id"], holder="crew-builder")
    with request(reads.STATION("crew-builder")) as ctx:
        ctx.rows(store.sessions_db, "tickets", reads.STATION("crew-builder"))
        part = [len(g) for g in ctx.read_rows(store.sessions_db, "tickets")]
        got = store.milestone_statuses([held["milestone"]])
    store.update_ticket(held["id"], holder=None)
    ck("a milestone's tickets are not answered from a station's set, which holds only some of them",
       part == [1] and len(got) == 3, (part, got))

    print("== a reader's answer is its caller's own ==")
    with request(reads.OPEN):
        t = store.list_tickets("uc_r0")
        t[0]["title"] = "changed by a caller"
        t[0]["depends_on"].append("x")
        p = store.get_project("uc_r0")
        p["name"] = "changed too"
        ck("a caller that changes a ticket it got changes no other reader's",
           store.list_tickets("uc_r0")[0]["title"] != "changed by a caller"
           and "x" not in store.list_tickets("uc_r0")[0]["depends_on"])
        ck("nor a project's", store.get_project("uc_r0")["name"] == "Reads 0")


async def daemon_cases():
    print("== the daemon ==")
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    seen: list = []

    from tares.routes import health  # noqa: F401  (the app is built; a route reads the context)
    real = store.get_setting

    def watch(key):
        seen.append(reads.current())
        return real(key)
    store.get_setting = watch
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     timeout=30) as cx:
            seen.clear()
            r = await cx.get("/api/settings/slack-bot-token")
            ck("auth off: a request has a read context", r.status_code == 200 and any(seen), (r.status_code, seen))
            first = [s for s in seen if s]
            seen.clear()
            await cx.get("/api/settings/slack-bot-token")
            ck("two requests share none", first and not any(s is first[0] for s in seen if s))
            ck("a request's context is closed when it ends", first and not first[0].on)
            seen.clear()
            await cx.put("/api/settings/slack-bot-token", json={"token": "xoxb-reads"})
            ck("a PUT has no read context: what it checks is read from the database",
               seen and not any(seen), seen)
            store.get_setting = real
            before = (await cx.get("/api/projects")).json()["projects"]
            r = await cx.post("/api/projects", json={"template": "custom", "name": "Made between reads",
                                                    "goal": "it shows"})
            after = (await cx.get("/api/projects")).json()["projects"]
            ck("a read after another request's write shows the write: nothing is kept between requests",
               r.status_code in (200, 201) and len(after) == len(before) + 1, (r.status_code, len(before), len(after)))


def reading_cases(store):
    print("== reading(): a request that is not a GET reads through sets (TR-1675) ==")
    with Counter(store) as c, reads.reading() as ctx:
        a, a2 = store.get_setting("reads.a"), store.get_setting("reads.a")
        seen = contextvars.copy_context()        # background work started inside takes a copy of it
        ck("inside it, a read is kept and served again", a == a2 and c.n == 1, c.n)
    ck("after it, the context is off and keeps nothing", not ctx.on and not ctx.kept and reads.current() is None)
    with Counter(store) as c:
        got = seen.run(store.get_setting, "reads.a")
    ck("background work that outlives it reads the database itself, not the kept rows", got == "1" and c.n == 1, c.n)


def main():
    store = Store(os.path.join(_TMP, "store"))
    seed(store)
    store_cases(store)
    reading_cases(store)
    store.close()
    asyncio.run(daemon_cases())
    print(f"\n{PASS} passed, {FAIL} failed")
    return FAIL


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
