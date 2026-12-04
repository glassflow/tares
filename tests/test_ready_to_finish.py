"""A led project is ready to finish once every milestone is accepted (TR-1949).

`/api/crew/my-work` marks each of the person's led projects `ready_to_finish`: at least one
milestone, every milestone accepted, and no open ticket outside a milestone (Ashish, 2026-12-04).
The orchestrator's idle wake turns it into a `fin:` key and asks "Is the project done?". It is one
statement, the same one that lists the milestones to check, whatever the number of tickets: the
tickets are asked about only in an EXISTS, and none comes back.

Run: .venv/bin/python tests/test_ready_to_finish.py
"""
import asyncio
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _env import scrub_os_environ
scrub_os_environ()

TMP = tempfile.mkdtemp(prefix="tares-ready-to-finish-")
os.environ["TARES_HOME"] = os.path.join(TMP, "t")
os.environ["TARES_CATALOG"] = os.path.join(TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = AUTH = "root-token-ready-to-finish"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx
from sqlalchemy import event

from tares import team as team_mod

team_mod._set_ee_for_tests(None)   # no ee team, whatever is installed on this machine

from tares.daemon import make_app
from tares.envelope import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    app = make_app()
    async with app.router.lifespan_context(app):
        await run(app)
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


async def run(app):
    store = app.state.store
    root = {"Authorization": f"Bearer {AUTH}"}
    statements: list = []
    event.listen(store.sessions_db.engine, "before_cursor_execute",
                 lambda conn, cur, stmt, params, ctx, many: statements.append(stmt))

    def mk():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=root,
                                 timeout=30)

    def project(name):
        uid = "uc_" + re.sub(r"\W", "", name.lower())
        store.create_project(uid, name, goal="A project for the test")
        store.set_project_kind(uid, "software_factory")
        store.update_project(uid, status="active")
        store.set_handover(uid, [{"path": f"/w/{uid}", "name": f"acme/{uid}"}], None, None, now_utc())
        return uid

    async def milestone(uid, name):
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{uid}/milestones", json={"name": name})
        assert r.status_code < 300, r.text
        return next(m["id"] for m in store.milestones_by_project([uid])[uid] if m["name"] == name)

    def ticket(uid, title, milestone=None, stage="merged", status="done"):
        tid = store.create_ticket(uid, "tares", title, milestone=milestone)
        store.update_ticket(tid, stage=stage, status=status)
        return tid

    async def accept(uid, mid):
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{uid}/milestones/{mid}/accept", json={})
        assert r.status_code == 200, r.text

    async def ready():
        async with mk() as cx:
            r = await cx.get("/api/crew/my-work")
        assert r.status_code == 200, r.text
        return {p["project"]: p.get("ready_to_finish") for p in r.json()["led_projects"]}

    shop = project("Shop")
    m1 = await milestone(shop, "M1 Core")
    m2 = await milestone(shop, "M2 Search")
    ticket(shop, "Core", m1)
    ticket(shop, "Search", m2)
    bare = project("Bare")        # no milestone at all
    ticket(bare, "Loose one")

    got = await ready()
    ck("every led project carries the flag", set(got) == {"Shop", "Bare"} and all(v is False for v in got.values()), str(got))
    await accept(shop, m1)
    ck("one milestone of two accepted: not ready", (await ready())["Shop"] is False)
    await accept(shop, m2)
    ck("every milestone accepted: ready", (await ready())["Shop"] is True)
    ck("a project with no milestone is never ready", (await ready())["Bare"] is False)

    loose = ticket(shop, "A loose end", stage="todo", status="todo")
    ck("an open ticket outside any milestone: not ready", (await ready())["Shop"] is False)
    store.update_ticket(loose, stage="review", status="in_progress")
    ck("...also while it is in review", (await ready())["Shop"] is False)
    store.update_ticket(loose, stage="merged", status="done")
    ck("merged, it no longer holds the project", (await ready())["Shop"] is True)
    store.update_ticket(loose, stage="todo", status="todo")
    store.update_ticket(loose, status="canceled")
    ck("canceled holds nothing either", (await ready())["Shop"] is True)
    shipped = ticket(shop, "Shipped one", stage="shipped", status="in_progress")
    ck("a shipped ticket outside a milestone is finished", (await ready())["Shop"] is True)
    _ = shipped

    print("the cost")
    for i in range(30):
        ticket(shop, f"Done {i}")                 # finished, outside any milestone
        ticket(shop, f"Core {i}", m1)
    statements.clear()
    got = await ready()
    seen = [" ".join(s.split()) for s in statements]
    # only my_work's read is counted: the accepts above queue milestone summaries, whose own read of
    # a milestone can land in this window (the round-trip test holds my_work to one milestones read)
    fin = [s for s in seen if "AS loose_open" in s]
    ck("still ready with many finished tickets", got["Shop"] is True, str(got))
    ck("ready_to_finish is one statement, with the milestones", len(fin) == 1 and "FROM milestones" in fin[0], str(fin))
    ck("...whose tickets are only in an EXISTS", fin and "AS loose_open" in fin[0]
       and "EXISTS (SELECT tickets.id FROM tickets" in fin[0]
       and fin[0].count("FROM tickets") == 1, str(fin))


if __name__ == "__main__":
    asyncio.run(main())
