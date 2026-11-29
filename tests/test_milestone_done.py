"""A milestone records when it is done (TR-1839): milestones.done_at.

A milestone is done when it has a ticket that is not canceled and every such ticket is merged or
closed (factory.milestone_done, the project page's rule). `done_at` is set when that becomes true and
cleared when it stops being true, and only the ticket writes that can change it touch it: a ticket
made in the milestone (a new open one, or a finished one), a stage, status or pull request that
changes (merged, closed, canceled, reopened), a ticket moved in or out, one deleted, and the row a
Linear or GitHub sync adopts. One function works it out (FactoryStore._keep_milestones_done). Then the
project Overview's Milestones box reads it: the current milestone is the first with no done_at, and
the Milestones tab (GET /api/factory/projects/{id}/milestones) says the same.

Run: .venv/bin/python tests/test_milestone_done.py
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-milestone-done-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-milestone-done"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares import factory as factory_mod

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def rule():
    print("== the rule ==")
    done = factory_mod.milestone_done
    ck("no ticket: not done", done([]) is False)
    ck("only canceled tickets: not done", done([{"status": "canceled"}]) is False)
    ck("merged by its stage, closed by its status, a canceled one left out: done",
       done([{"stage": "merged", "status": "in_progress"}, {"status": "done"}, {"status": "canceled"}]) is True)
    ck("merged by its pull request: done", done([{"stage": "review", "status": "in_progress", "pr": {"merged": True}}]) is True)
    ck("shipped: done", done([{"stage": "shipped"}]) is True)
    ck("one in review: not done", done([{"stage": "merged"}, {"stage": "review", "status": "in_progress"}]) is False)
    ck("one to do: not done", done([{"stage": "merged"}, {"status": "todo"}]) is False)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store

    def done_at(mid):
        return next(m for m in store.list_milestones(uid) if m["id"] == mid).get("done_at")

    async with app.router.lifespan_context(app):
        uid = "uc_msdone"
        store.create_project(uid, "ms-done", goal="Milestones that know they are done")
        store.set_project_kind(uid, "software_factory")
        m1 = store.create_milestone(uid, "M1: base", "The base is in.", [])
        m2 = store.create_milestone(uid, "M2: more", "More is in.", [])
        m3 = store.create_milestone(uid, "M3: rest", "", [])

        print("== each write that can change it ==")
        ck("a new milestone is not done", done_at(m1) is None)
        a = store.create_ticket(uid, "tares", "One", milestone=m1)
        b = store.create_ticket(uid, "tares", "Two", milestone=m1)
        ck("a ticket made in it, to do: still not done", done_at(m1) is None)
        store.update_ticket(a, stage="merged")
        ck("one of two merged: not done", done_at(m1) is None)
        store.update_ticket(b, status="done")
        first = done_at(m1)
        ck("the last open one closed: done, with a time", first is not None, first)
        store.update_ticket(a, title="One, renamed")
        ck("a write that cannot change it leaves the time as it was", done_at(m1) == first, [done_at(m1), first])
        store.update_ticket(b, status="todo")
        ck("a ticket in it reopened: not done any more", done_at(m1) is None)
        store.update_ticket(b, status="canceled")
        ck("the open one canceled: done again (a canceled ticket is left out)", done_at(m1) is not None)
        c = store.create_ticket(uid, "tares", "Three", milestone=m1)
        ck("a new open ticket joins it: not done", done_at(m1) is None)
        store.update_ticket(c, milestone=m2)
        ck("that ticket moved out to M2: M1 done again, and M2 not done", done_at(m1) is not None and done_at(m2) is None)
        store.update_ticket(c, stage="review", status="in_progress",
                            pr={"number": 5, "url": "https://github.com/example-org/x/pull/5", "merged": True})
        ck("its pull request merged: M2 done", done_at(m2) is not None)
        store.update_ticket(c, milestone=None)
        ck("taken out of every milestone: M2 has no ticket left and is not done", done_at(m2) is None)
        d = store.create_ticket(uid, "tares", "Four", milestone=m2, status="done")
        ck("a finished ticket made in an empty milestone: done", done_at(m2) is not None)
        e = store.create_ticket(uid, "tares", "Five", milestone=m2)
        ck("an open ticket made beside it: not done", done_at(m2) is None)
        store.delete_ticket(e)
        ck("the open ticket deleted: done again", done_at(m2) is not None)
        store.delete_ticket(d)
        ck("its last ticket deleted: not done", done_at(m2) is None)

        print("== a sync's adopt writes through the same function ==")
        x = store.adopt_ticket(uid, "linear", "lin-1", "From Linear", "done", "LX-1", "https://linear.app/x/LX-1",
                               milestone=m3)
        ck("a done issue adopted into M3: done", done_at(m3) is not None)
        y = store.adopt_ticket(uid, "linear", "lin-2", "Open in Linear", "todo", "LX-2", "https://linear.app/x/LX-2")
        ck("an issue with no milestone leaves M3 as it is", done_at(m3) is not None)
        store.adopt_ticket(uid, "linear", "lin-2", "Open in Linear", "todo", "LX-2", "https://linear.app/x/LX-2",
                           milestone=m3)
        ck("the sync moves the open issue into M3: not done", done_at(m3) is None)
        store.update_ticket(y, status="done", why="Linear marked it done")
        ck("Linear marks it done: done", done_at(m3) is not None)
        store.update_ticket(x, status="todo", why="Linear reopened it")
        ck("Linear reopens one: not done", done_at(m3) is None)

        print("== the Overview's box and the Milestones tab read it ==")
        store.update_ticket(x, status="done")        # M1 and M3 done, M2 empty
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            ov = (await cx.get(f"/api/factory/projects/{uid}")).json()
            tab = (await cx.get(f"/api/factory/projects/{uid}/milestones")).json()["milestones"]
        ck("the box's current milestone is the first with no done_at: M2",
           ov["milestones_now"]["id"] == m2 and ov["milestones_now"]["number"] == "M2"
           and ov["milestones_now"]["counts"]["label"] == "No tickets yet" and ov["milestones_total"] == 3, ov["milestones_now"])
        ck("the tab says the same of each", [(m["number"], m["done"]) for m in tab]
           == [("M1", True), ("M2", False), ("M3", True)], [(m["number"], m["done"]) for m in tab])
        store.create_ticket(uid, "tares", "Six", milestone=m2, status="done")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            ov = (await cx.get(f"/api/factory/projects/{uid}")).json()
        ck("every milestone done: the box shows the last, as before",
           ov["milestones_now"]["id"] == m3 and ov["milestones_now"]["done"] is True, ov["milestones_now"])


rule()
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
