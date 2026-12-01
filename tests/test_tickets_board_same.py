"""The Tickets board gives what it gave before TR-1850, field for field.

TR-1850 moved the board's filters, state, counts, sort and paging from Python into SQL. The route as
it was is kept in `tests/_tickets_before_1850.py` and served next to the new one at
/api/factory/tickets-before-1850. This test seeds a cell with many combinations (every stage and
status, dependencies delivered, open, canceled, missing, in another project and on the ticket
itself, Linear identifiers and T numbers, assignees on the cell, gone from it and named only by the
source, projects in every status) and asks both routes the same questions: each filter alone and
combined, each sort, and the paging edges. The answers must be equal in every field but these,
which TR-1850 changes on purpose:

- with no state the new route shows the open tickets only (neither merged nor canceled), so its
  page is the old page's list without the merged tickets, and its total is the old total less the
  merged count;
- `milestones` is the chosen project's only, and empty with no project chosen;
- `now`, the time of the answer.

The search reads the stored title, where the old route read the title after hiding the crew's
folders; no query here names a folder, so both find the same tickets (a separate check shows the
accepted difference).

Runs on SQLite, and on Postgres with TARES_TEST_PG and PYTHONPATH=tests/pg_harness.

Run: .venv/bin/python tests/test_tickets_board_same.py
"""
import asyncio
import itertools
import os
import random
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-board-same-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-board-same"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_READS_STRICT"] = "1"

import httpx

from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


PATH = "/Users/sam/code/atlas"
REPO = "example-org/atlas"
STAGES = (None, "todo", "doing", "review", "changes", "blocked", "merged", "shipped", "canceled")
STATUSES = (None, "todo", "in_progress", "done", "canceled")
STATES = ("to-do", "in-progress", "in-review", "changes-asked", "blocked", "merged", "canceled", "moving")
SORTS = ("new", "old", "ref", "open")


def seed(store):
    from sqlalchemy import update
    from tares.session_store.tables import people as people_t
    from tares.session_store.tables import tickets as tickets_t
    rnd = random.Random(1850)
    base = now_utc() - timedelta(days=30)

    def project(name, status=None, factory=True):
        uid = f"uc_{name}"
        store.create_project(uid, name, goal="A project for the test")
        if factory:
            store.set_project_kind(uid, "software_factory")
        if status:
            store.update_project(uid, status=status)
        return uid

    ps = [project("atlas"), project("beacon"), project("comet", "draft"), project("delta", "later"),
          project("ember", "done"), project("fjord")]
    other = project("gauge", factory=False)
    store.set_handover(ps[0], [{"path": PATH, "name": REPO}], None, None, now_utc())
    store.set_handover(ps[4], [{"path": "/srv/ember", "name": "example-org/ember"}], None, None, now_utc())
    ann = store.create_person("Ann Lee", "ann@example.com")
    bob = store.create_person("Bob Ray", "bob@example.com")
    gone = store.create_person("Cy Gone", "cy@example.com")
    with store.sessions_db.begin() as c:
        c.execute(update(people_t).where(people_t.c.id == gone["id"]).values(removed_at=now_utc()))
    people = [ann["id"], bob["id"], gone["id"], None, None]
    holders = [None, "atlas-build-m1", "crew-reviewer", "crew-orchestrator", "someone"]
    words = ["Add", "Fix", "Drop", "Write", "Check", "Move"]
    things = ["the header", "the footer", "100% of links", "the snake_case names", "the search box",
              "the results page", "the release notes", "the readme"]
    milestones = {}
    for i, uid in enumerate(ps[:4] + ps[4:5]):
        milestones[uid] = [store.create_milestone(uid, f"M{k + 1}: part {k + 1} of {uid}", "Done.", [])
                           for k in range(1 + i % 3)]
    milestones[ps[0]].append(store.create_milestone(ps[0], f"M9: the docs under {PATH}", "Done.", []))
    made = {uid: [] for uid in ps}
    n = 0
    combos = list(itertools.product(STAGES, STATUSES))
    for k in range(170):
        uid = ps[k % 6] if k < 150 else ps[0]
        stage, status = combos[k % len(combos)]
        ident = None
        if uid == ps[1]:
            ident = f"BEA-{rnd.randint(1, 400)}"
        elif uid == ps[3] and k % 2:
            ident = f"#{rnd.randint(1, 40)}"
        title = f"{rnd.choice(words)} {rnd.choice(things)}"
        if k == 6:
            title = f"Fix links under {PATH}/docs"
        ms = rnd.choice((milestones.get(uid) or []) + [None])
        tid = store.create_ticket(uid, "tares", title, milestone=ms, identifier=ident)
        made[uid].append(tid)
        n += 1
        vals = {"stage": stage, "status": status, "holder": rnd.choice(holders),
                "assignee_person_id": rnd.choice(people),
                "assignee_raw": "carol@elsewhere.example" if k % 11 == 0 else None,
                # distinct times across projects; a few equal ones inside a project
                "updated_at": None if k == 13 else base + timedelta(minutes=k if k % 17 else k - 6 * (k % 2))}
        if k % 9 == 0:
            vals["pr"] = {"url": f"https://github.com/{REPO}/pull/{k}", "repo": REPO, "number": k,
                          "head": "abc1234", "state": "open", "ci": "success"}
        with store.sessions_db.begin() as c:
            c.execute(update(tickets_t).where(tickets_t.c.id == tid).values(**vals))
    # dependencies: on earlier tickets of the same project (delivered, open or canceled), on a
    # ticket that does not exist, on another project's ticket, and on the ticket itself
    for uid in ps:
        ids = made[uid]
        for j, tid in enumerate(ids):
            if j < 2 or j % 3 == 0:
                continue
            deps = rnd.sample(ids[:j], min(len(ids[:j]), 1 + j % 3))
            if j % 5 == 0:
                deps.append("tk_gone000000")
            if j % 7 == 0:
                deps.append(made[ps[(ps.index(uid) + 1) % 6]][0])
            if j == 4:
                deps.append(tid)
            with store.sessions_db.begin() as c:
                c.execute(update(tickets_t).where(tickets_t.c.id == tid).values(depends_on=deps))
    # a blank dependency list the old code could leave
    with store.sessions_db.begin() as c:
        c.execute(update(tickets_t).where(tickets_t.c.id == made[ps[5]][1]).values(depends_on=None))
    # tickets to do that each wait on one kind of dependency alone: a canceled one (blocks), one
    # that does not exist (does not), a delivered one (does not), another project's open one (does
    # not: a ticket waits only on its own project's), an open one (blocks), and itself (blocks)
    def plain(title, deps, **vals):
        tid = store.create_ticket(ps[5], "tares", title)
        with store.sessions_db.begin() as c:
            c.execute(update(tickets_t).where(tickets_t.c.id == tid).values(**{
                "stage": "todo", "status": "todo", "depends_on": deps if deps != "self" else [tid],
                "updated_at": base + timedelta(days=1, minutes=len(made[ps[5]])), **vals}))
        made[ps[5]].append(tid)
        return tid
    dead = plain("Was canceled", [], status="canceled")
    done = plain("Was merged", [], stage="merged", status="done")
    live = plain("Still open", [])
    other_open = next(t for t in made[ps[0]] if t)
    with store.sessions_db.begin() as c:
        c.execute(update(tickets_t).where(tickets_t.c.id == other_open).values(stage="doing", status="in_progress"))
    for title, deps in (("Waits on the canceled one", [dead]), ("Waits on a ticket that is gone", ["tk_gone111111"]),
                        ("Waits on the merged one", [done]), ("Waits on another project", [other_open]),
                        ("Waits on the open one", [live]), ("Waits on itself", "self"),
                        ("Waits on the canceled one twice", [dead, dead])):
        plain(title, deps)
    store.create_ticket(other, "tares", "In a project of another kind")
    return ps, milestones, ann, bob, gone, n


def expected_from_old(old_full: dict, old_page: dict, limit: int, offset: int) -> dict:
    """What the new route answers with no state: the old answer's list without the merged tickets."""
    rows = [t for t in old_full["tickets"] if t["state"] != "merged"]
    total = old_full["total"] - old_full["counts"]["merged"]
    page = rows[offset:offset + limit]
    return {**old_page, "tickets": page, "total": total, "more": offset + len(page) < total}


def comparable(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in ("now", "milestones")}


async def main():
    from tares.daemon import make_app
    import _tickets_before_1850 as before
    app = make_app()
    store = app.state.store
    # the old route goes in front, ahead of the console's catch-all
    n_routes = len(app.router.routes)
    before.register(app, app.state.deps)
    added = app.router.routes[n_routes:]
    del app.router.routes[n_routes:]
    app.router.routes[0:0] = added
    async with app.router.lifespan_context(app):

        ps, milestones, ann, bob, gone, n = seed(store)
        root = {"Authorization": f"Bearer {TOKEN}"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=root, timeout=60) as cx:
            r = await cx.post("/api/keys", json={"name": "ann-key", "scopes": ["admin"],
                                                 "person": {"email": "ann@example.com"}})
            assert r.status_code == 201, r.text
            ann_h = {"Authorization": f"Bearer {r.json()['secret']}"}
            print(f"== a cell of {n} tickets in {len(ps)} factory projects, on {store.sessions_db.dialect} ==")

            async def both(params: dict, who=None):
                hd = who or ann_h
                new = await cx.get("/api/factory/tickets", params=params, headers=hd)
                old = await cx.get("/api/factory/tickets-before-1850", params=params, headers=hd)
                return new, old

            asked = {"n": 0, "bad": 0}
            shown_total = {"n": 0}

            async def same(params: dict, who=None, label=None):
                asked["n"] += 1
                new, old = await both(params, who)
                if new.status_code != old.status_code:
                    asked["bad"] += 1
                    ck(f"{label or params}: the same status", False, f"{new.status_code} / {old.status_code}")
                    return
                if new.status_code != 200:
                    return
                a, b = new.json(), old.json()
                if not params.get("state"):
                    limit, offset = int(params.get("limit", 25)), int(params.get("offset", 0))
                    full = (await cx.get("/api/factory/tickets-before-1850",
                                         params={**params, "limit": 200, "offset": 0}, headers=who or ann_h)).json()
                    assert full["total"] <= 200, "the cell must fit one old page of 200"
                    b = expected_from_old(full, b, limit, offset)
                shown_total["n"] += len(a["tickets"])
                want_ms = [] if not params.get("project") else b["milestones"]
                ok = comparable(a) == comparable(b) \
                    and a["milestones"] == want_ms
                if not ok:
                    asked["bad"] += 1
                    diff = {k: (a.get(k), b.get(k)) for k in set(a) | set(b)
                            if k not in ("now",) and a.get(k) != b.get(k)}
                    if "tickets" in diff:
                        ta, tb = diff["tickets"]
                        first = next((i for i, (x, y) in enumerate(zip(ta, tb)) if x != y), min(len(ta), len(tb)))
                        diff["tickets"] = (f"{len(ta)} vs {len(tb)}; first at {first}",
                                           ta[first:first + 1], tb[first:first + 1])
                    ck(f"{label or params}: the same answer", False, str(diff)[:1500])

            ms0 = milestones[ps[0]][0]
            people_picks = ["mine", "none", ann["id"], bob["id"], gone["id"], "nobody"]
            texts = ["add", "ADD THE", "bea-1", "t3", "zzz", "100%", "snake_", "links", "#"]

            print("== each filter alone, with every sort ==")
            for sort in SORTS:
                await same({"sort": sort}, label=f"no filter, sort {sort}")
                for p in ps:
                    await same({"project": p, "sort": sort}, label=f"project {p}, sort {sort}")
                for st in STATES:
                    await same({"state": st, "sort": sort}, label=f"state {st}, sort {sort}")
                for a in people_picks:
                    await same({"assignee": a, "sort": sort}, label=f"assignee {a}, sort {sort}")
                for q in texts:
                    await same({"q": q, "sort": sort}, label=f"q {q!r}, sort {sort}")
                await same({"project": ps[0], "milestone": ms0, "sort": sort}, label=f"milestone, sort {sort}")
                await same({"milestone": ms0, "sort": sort}, label=f"milestone with no project, sort {sort}")
            print(f"  {asked['n']} questions, {asked['bad']} answered differently")
            ck("each filter alone answers the same", asked["bad"] == 0)

            print("== combined filters ==")
            asked.update(n=0, bad=0)
            rnd = random.Random(7)
            for _ in range(260):
                params = {"sort": rnd.choice(SORTS)}
                if rnd.random() < 0.6:
                    params["project"] = rnd.choice(ps)
                    ms = milestones.get(params["project"]) or []
                    if ms and rnd.random() < 0.4:
                        params["milestone"] = rnd.choice(ms)
                if rnd.random() < 0.6:
                    params["state"] = rnd.choice(STATES)
                if rnd.random() < 0.4:
                    params["assignee"] = rnd.choice(people_picks)
                if rnd.random() < 0.3:
                    params["q"] = rnd.choice(texts)
                if rnd.random() < 0.5:
                    params["limit"] = rnd.choice((1, 3, 25, 200))
                    params["offset"] = rnd.choice((0, 1, 2, 5, 24, 25, 60))
                await same(params)
            print(f"  {asked['n']} questions, {asked['bad']} answered differently")
            ck("combined filters answer the same", asked["bad"] == 0)

            print("== paging edges ==")
            asked.update(n=0, bad=0)
            for sort in SORTS:
                for st in ("", "merged", "to-do", "blocked"):
                    tot = (await cx.get("/api/factory/tickets", params={"state": st, "sort": sort},
                                        headers=ann_h)).json()["total"]
                    for limit, offset in ((1, 0), (1, tot - 1), (1, tot), (25, max(tot - 25, 0)),
                                          (25, tot + 10), (200, 0), (7, 7), (tot or 1, 0)):
                        await same({"state": st, "sort": sort, "limit": limit, "offset": max(offset, 0)},
                                   label=f"state {st or 'none'}, sort {sort}, limit {limit}, offset {offset}")
            print(f"  {asked['n']} questions, {asked['bad']} answered differently")
            ck("every page edge answers the same", asked["bad"] == 0)

            print("== the root credential, with no person ==")
            asked.update(n=0, bad=0)
            for a in ("mine", "none", ann["id"], None):
                for sort in SORTS:
                    await same({"sort": sort, **({"assignee": a} if a else {})}, who=root,
                               label=f"root, assignee {a}, sort {sort}")
            ck("the root credential answers the same", asked["bad"] == 0, asked)

            print("== bad requests answer as before ==")
            asked.update(n=0, bad=0)
            for params in ({"state": "nonsense"}, {"sort": "random"}, {"limit": 0}, {"limit": 201},
                           {"offset": -1}, {"project": "uc_nothing"}, {"project": "uc_gauge"}):
                await same(params)
            ck("bad requests answer the same", asked["bad"] == 0)

            print("== the cell reaches every state, and the checks read rows ==")
            every = (await cx.get("/api/factory/tickets", headers=ann_h)).json()["counts"]
            ck("every state has tickets", all(every[k] > 0 for k in ("to_do", "in_progress", "in_review",
                                                                    "changes_asked", "blocked", "merged",
                                                                    "canceled")), every)
            ck("the questions read tickets", shown_total["n"] > 1000, shown_total["n"])
            blocked = (await cx.get("/api/factory/tickets", params={"state": "blocked", "limit": 200},
                                    headers=ann_h)).json()["tickets"]
            ck("a canceled dependency blocks, and says so",
               any(any(w.endswith("(canceled)") for w in t["blocked_by"]) for t in blocked))
            fj = {t["title"]: t for t in (await cx.get("/api/factory/tickets", params={
                "project": ps[5], "q": "waits on", "limit": 200}, headers=ann_h)).json()["tickets"]}
            ck("one dependency alone: canceled, open and itself block; gone, merged and another project's do not",
               {k: v["state"] for k, v in fj.items()} == {
                   "Waits on the canceled one": "blocked", "Waits on a ticket that is gone": "to do",
                   "Waits on the merged one": "to do", "Waits on another project": "to do",
                   "Waits on the open one": "blocked", "Waits on itself": "blocked",
                   "Waits on the canceled one twice": "blocked"}, {k: v["state"] for k, v in fj.items()})

            print("== what TR-1850 changes on purpose ==")
            a = (await cx.get("/api/factory/tickets", params={"limit": 200}, headers=ann_h)).json()
            ck("no state: the open tickets, none merged or canceled",
               a["tickets"] and all(t["state"] not in ("merged", "canceled") for t in a["tickets"]))
            stamps = [t["changed_at"] or "" for t in a["tickets"]]
            ck("no state: newest change first", stamps == sorted(stamps, reverse=True))
            ck("no project: no milestones to choose", a["milestones"] == [])
            path_hit = (await cx.get("/api/factory/tickets", params={"q": "sam/code", "state": "", "limit": 200},
                                     headers=ann_h)).json()
            hits = [t["title"] for t in path_hit["tickets"]] or [t["title"] for t in (await cx.get(
                "/api/factory/tickets", params={"q": "sam/code", "state": "merged"}, headers=ann_h)).json()["tickets"]]
            ck("the search reads the stored title: a folder of the crew's machine finds its ticket, "
               "which still shows the repo", hits == [f"Fix links under {REPO}/docs"]
               or path_hit["counts"]["canceled"] == 1, (hits, path_hit["counts"]))


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
