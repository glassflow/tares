"""The factory Projects list (TR-733, TR-1831): GET /api/factory/projects.

Every software-factory project is one row, from the project's own rows: its status (Draft, Open,
Later, Done), its repos from the hand-over, when it last moved or was closed, its lead and members,
and its tickets counted in one grouped statement. The cell's other projects are left out. The list
is sorted Draft, Open, Later, Done, newest first within each. Nothing on it reads the waiting list,
the crew's stations or a ticket row, and the route runs the same statements however many projects
and tickets the cell has.

Run: .venv/bin/python tests/test_factory_projects_page.py
"""
import asyncio
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-projects-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-projects"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx
from sqlalchemy import event

from tares import factory_home as fh
from tares.screens import factory_projects as fp

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def done_days(since):
    """What a project finished between `since` and now can read: two days if UTC midnight passed."""
    now = datetime.now(timezone.utc)
    return {"Done " + fp.plain_date(t, now) for t in (since, now)}


def units():
    print("== the helpers ==")
    now = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
    ck("plain_date: day and month, the year only for another year",
       [fp.plain_date(datetime(2026, 10, 20, 9, tzinfo=timezone.utc), now),
        fp.plain_date("2026-01-05T00:00:00Z", now), fp.plain_date("2025-12-31T23:00:00Z", now),
        fp.plain_date(None, now)] == ["20 Oct", "5 Jan", "31 Dec 2025", ""],
       [fp.plain_date("2025-12-31T23:00:00Z", now)])
    # the database hands a time back in the machine's own zone; the day on the page is the UTC day
    east, new_year = timezone(timedelta(hours=2)), "2027-01-01T00:30:00+01:00"
    said = [fp.plain_date(datetime(2026, 10, 21, 1, 30, tzinfo=east), now),
            fp.plain_date("2026-10-19T20:00:00-05:00", now), fp.plain_date(new_year, now),
            fp.plain_date("2026-06-01T12:00:00Z", datetime.fromisoformat(new_year))]
    ck("plain_date: the UTC day and year, whatever zone the time arrives in",
       said == ["20 Oct", "20 Oct", "31 Dec", "1 Jun"], said)
    ck("the order: draft, open, later, done", sorted(fp.ORDER, key=fp.ORDER.get) == ["draft", "open", "later", "done"])
    ck("the state is the project's own status",
       [fp.state_of({"status": s}) for s in ("draft", "active", None, "later", "done")]
       == ["draft", "open", "open", "later", "done"])
    t1, t2 = datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 10, 5, tzinfo=timezone.utc)
    ck("an open project moved when its newest ticket did, or its own row, whichever is later",
       fp.when_of({"status": "active", "updated_at": t1}, t2, None) == t2
       and fp.when_of({"status": "active", "updated_at": t2}, t1, None) == t2
       and fp.when_of({"status": "active"}, None, None) is None)
    ck("a finished project reads its close: the hand-over's finish, else its own update, never a ticket",
       fp.when_of({"status": "done", "updated_at": t1}, t2, {"finished": {"at": "2026-10-03T00:00:00Z"}})
       == datetime(2026, 10, 3, tzinfo=timezone.utc)
       and fp.when_of({"status": "done", "updated_at": t1}, t2, None) == t1)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    mk = lambda token=TOKEN: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t",
        headers={"Authorization": f"Bearer {token}"} if token else {})

    statements = []

    @event.listens_for(store.sessions_db.engine, "before_cursor_execute")
    def _count(conn, cursor, sql, params, context, many):
        statements.append(sql)

    async with app.router.lifespan_context(app):
        async with mk() as cx:
            print("== a cell with no factory project ==")
            r = await cx.get("/api/factory/projects")
            a = r.json()
            ck("the list answers, empty", r.status_code == 200 and a["projects"] == []
               and a["counts"] == {"all": 0, "draft": 0, "open": 0, "later": 0, "done": 0} and "now" in a, r.text)
            ck("a cell of one person has no team part", "team" not in a, sorted(a))

            async def make(name, goal, kind="software_factory", status="active"):
                r = await cx.post("/api/projects", json={"template": "custom", "name": name, "objects": [],
                                                         "goal": goal, **({"kind": kind} if kind else {})})
                assert r.status_code < 300, r.text
                uid = r.json()["id"]
                if status != "draft":
                    store.update_project(uid, status=status)
                time.sleep(0.02)   # a later project is newer
                return uid

            async def stage(uid, n, stg):
                r = await cx.post(f"/api/projects/{uid}/tickets/T{n}/stage", json={"stage": stg})
                assert r.status_code == 200, r.text
                time.sleep(0.02)

            async def hand(uid, *repos):
                r = await cx.post(f"/api/projects/{uid}/handover",
                                  json={"repos": [{"path": "/w/" + x.split("/")[1], "name": x} for x in repos]})
                assert r.status_code == 200, r.text

            def tickets(uid, n):
                return [store.create_ticket(uid, "test", f"Task {i + 1}") for i in range(n)]

            # oldest first, so the newest activity is the project made last
            pnot = await make("project-n", "Not a factory project", kind=None)
            tickets(pnot, 2)
            started = datetime.now(timezone.utc)
            pdone_b = await make("project-e", "Closed by hand, never handed to the crew")
            tickets(pdone_b, 1)
            await stage(pdone_b, 1, "merged")
            await cx.post(f"/api/projects/{pdone_b}/finish", json={"words": "done"})
            pdone_a = await make("project-d", "Old work, finished")
            tickets(pdone_a, 2)
            await hand(pdone_a, "example-org/service-a")
            await stage(pdone_a, 1, "merged")
            await stage(pdone_a, 2, "merged")
            r = await cx.post(f"/api/projects/{pdone_a}/finish", json={"words": "done"})
            assert r.status_code == 200, r.text
            plater = await make("project-l", "Kept for later", status="later")
            tickets(plater, 1)
            pdraft = await make("project-s", "Being specced", status="draft")
            tickets(pdraft, 2)
            pquiet = await make("project-q", "Nothing yet")
            pbusy = await make("project-b", "Ship the docs site")
            ids = tickets(pbusy, 6)
            await hand(pbusy, "example-org/docs-site", "example-org/service-a")
            await stage(pbusy, 1, "merged")
            await stage(pbusy, 2, "doing")
            # done with no merge, canceled, and a pull request merged while the stage lags
            store.update_ticket(ids[2], status="done")
            store.update_ticket(ids[3], status="canceled")
            store.update_ticket(ids[4], pr={"repo": "example-org/docs-site", "number": 7, "merged": True})

            print("== which projects ==")
            a = (await cx.get("/api/factory/projects")).json()
            by = {p["name"]: p for p in a["projects"]}
            names = [p["name"] for p in a["projects"]]
            ck("a project of another kind is left out, the finished ones are in",
               "project-n" not in by and {"project-d", "project-e"} <= set(by) and len(by) == 6, names)
            ck("every key of a row", all(set(p) == {"id", "name", "icon", "goal", "state", "state_label", "tickets",
               "repo_names", "last_activity_at", "meta"} for p in a["projects"]),
               sorted(a["projects"][0]))
            ck("the answer's keys", set(a) == {"projects", "counts", "now"}, sorted(a))

            print("== the state of each, from its own status ==")
            states = {n: p["state"] for n, p in by.items()}
            ck("each project's state", states == {
                "project-s": "draft", "project-b": "open", "project-q": "open", "project-l": "later",
                "project-d": "done", "project-e": "done"}, states)
            ck("a tag on a draft, later and done row; an open one has none",
               {n: p["state_label"] for n, p in by.items()} == {
                   "project-s": "Draft", "project-b": "", "project-q": "", "project-l": "Later",
                   "project-d": "Done", "project-e": "Done"}, {n: p["state_label"] for n, p in by.items()})
            ck("the counts are by state and add up", a["counts"] == {
                "all": 6, "draft": 1, "open": 2, "later": 1, "done": 2}, a["counts"])
            ck("draft, open, later, done; newest first within each", names == [
                "project-s", "project-b", "project-q", "project-l", "project-d", "project-e"], names)

            print("== a row in words ==")
            b = by["project-b"]
            ck("the bar's counts: a merge (also by its pull request), a close, the canceled left out",
               b["tickets"] == {"merged": 2, "closed": 1, "total": 5, "label": "2 merged, 1 closed of 5"}, b["tickets"])
            ck("no ticket yet", by["project-q"]["tickets"] == {"merged": 0, "closed": 0, "total": 0,
                                                              "label": "No tickets yet"}, by["project-q"]["tickets"])
            ck("the repos from the hand-over, in full", b["repo_names"] == ["example-org/docs-site", "example-org/service-a"]
               and by["project-q"]["repo_names"] == [], b["repo_names"])
            ck("an open, a later and a draft row say how long ago they moved",
               b["meta"] == "Active just now" and by["project-l"]["meta"] == "Active just now"
               and by["project-s"]["meta"] == "Active just now", [b["meta"], by["project-l"]["meta"]])
            d, e = by["project-d"], by["project-e"]
            days = done_days(started)
            ck("a finished project says when it was closed", d["meta"] in days and e["meta"] in days
               and d["repo_names"] == ["example-org/service-a"], (days, d, e))

            print("== activity ==")
            older = (datetime.now(timezone.utc) - timedelta(days=3))
            from tares.session_store.tables import tickets as tt, projects as pt
            from sqlalchemy import update
            with store.sessions_db.begin() as conn:
                conn.execute(update(pt).where(pt.c.id.in_([pbusy, pquiet])).values(updated_at=older))
                conn.execute(update(tt).where(tt.c.project == pbusy).values(updated_at=older))
            store.update_ticket(ids[5], stage_reason="touched")   # the newest ticket change moves it
            a = (await cx.get("/api/factory/projects")).json()
            by = {p["name"]: p for p in a["projects"]}
            ck("a ticket change counts as the project's activity", by["project-b"]["meta"] == "Active just now"
               and by["project-q"]["meta"] == "Active 3 days ago", [by["project-b"]["meta"], by["project-q"]["meta"]])
            ck("and the newest moves first", [p["name"] for p in a["projects"] if p["state"] == "open"]
               == ["project-b", "project-q"])
            when = by["project-d"]["meta"]
            store.update_ticket(store.list_tickets(pdone_a)[0]["id"], stage_reason="touched after the close")
            a = (await cx.get("/api/factory/projects")).json()
            ck("a ticket touched after the close does not move a finished project",
               {p["name"]: p for p in a["projects"]}["project-d"]["meta"] == when)

            print("== what it reads ==")
            saved = list(fh.WAITING_BUILDERS)

            def no_builder(*a, **k):
                raise AssertionError("the Projects list built a waiting list")
            fh.WAITING_BUILDERS[:] = [no_builder]
            real = (store.tickets_by_project, store.list_tickets)

            def no_rows(*a, **k):
                raise AssertionError("the Projects list read ticket rows")
            store.tickets_by_project = store.list_tickets = no_rows
            fx = app.state.deps.fx
            real_stations = fx.stations
            fx.stations = no_rows
            try:
                statements.clear()
                r = await cx.get("/api/factory/projects")
                small = list(statements)
                ck("no waiting list, no ticket rows and no stations read", r.status_code == 200, r.text[:300])
                for i in range(20):
                    uid = f"uc_more{i:02d}"
                    store.create_project(uid, f"more-{i:02d}", goal="Another")
                    store.set_project_kind(uid, "software_factory")
                    for _ in range(5):
                        store.create_ticket(uid, "test", "More")
                    if i % 2:
                        store.update_project(uid, status="done")
                statements.clear()
                r = await cx.get("/api/factory/projects")
                ck("20 more projects and 100 more tickets: the same statements",
                   r.status_code == 200 and len(r.json()["projects"]) == 26 and len(statements) == len(small),
                   (len(small), len(statements)))
            finally:
                fh.WAITING_BUILDERS[:] = saved
                store.tickets_by_project, store.list_tickets = real
                fx.stations = real_stations

            print("== a cell of more than one person ==")
            kim = store.create_person("Kim", email="kim@example.org")
            store.set_project_lead(pbusy, kim["id"])
            a = (await cx.get("/api/factory/projects")).json()
            row = next(p for p in a["projects"] if p["id"] == pbusy)
            ck("the team part comes, with no line while no private project is hidden",
               a.get("team") == {}, a.get("team"))
            ck("each row says who leads it, who is on it and its scope",
               row["lead"] == {"id": kim["id"], "name": "Kim"} and row["members"] == [] and row["scope"] == "team"
               and all({"lead", "members", "scope"} <= set(p) for p in a["projects"]), row)

            print("== the token ==")
            ck("the list is behind the token", (await mk(None).get("/api/factory/projects")).status_code == 401)


units()
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
