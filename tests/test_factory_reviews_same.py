"""The Reviews page reads the pull request table and gives what it gave before (TR-1849).

GET /api/factory/reviews used to build its rows from every ticket in review (`fx.queue()`), their
history (when each entered review), every ticket of their milestones and every ticket of their
projects (for the owners). It now reads the `pull_requests` rows whose ticket is in review, with only
those tickets, and the wait from the row's `in_review_since`. This test keeps the old route's code
(OLD below, as it was at 2.0.0-rc.1), serves it beside the new one, and compares the two answers
field for field after each change to the cell: the four lists, their order, the waits, the
milestone notes, the people a pull request waits for and the autonomy sentence, for every project
and for each project alone, as the root credential and as a person. The clock of both is the same.

The cases: each of the four lists; the project filter (each project, an unknown one, a hidden one);
holds up a milestone (the last open ticket, and one with an open sibling, a done one and a canceled
one); closed without merging; the reviewer stopped it; taken back and handed back; never handed
over; finished; L4-ship; the merge queue merging it, a yes for its head (next to merge) and its ask
(Home's "PR to review", which must be among the page's waiting for you); waits from the history (a
move to review, changes, a move back) and from the ticket's last change when it has none; a pull
request linked after its ticket moved to review; a new commit after a pass. The one difference on
purpose: a ticket in review with no pull request was a row with no pull request, and is none now.

Run: .venv/bin/python tests/test_factory_reviews_same.py
"""
import asyncio
import os
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-reviews-same-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-reviews-same"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx
from fastapi import Query, Request

from tares import factory as factory_mod
from tares import factory_home as fh
from tares import factory_waiting as fw
from tares import merge_queue as mq
from tares import read_sets as reads
from tares.screens import factory_reviews as fr
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── OLD: the route as it was before TR-1849 ───────────────────────────────────────────────────

def old_pr_owners(store, rows, o=None):
    o = o or fh.owners_mod.Owners(store)
    pids = sorted({q["project"] for q in rows})
    if not pids:
        return {}
    projects = {p["id"]: p for p in store.list_projects(ids=pids)}
    tickets = {(pid, factory_mod.label(t)): t for pid, ts in store.tickets_by_project(pids).items() for t in ts}
    return {(q["project"], q["ticket"]): o.ticket(tickets.get((q["project"], q["ticket"])) or {},
                                                  projects.get(q["project"]))
            for q in rows}


def register_old(app, h):
    store = h.store

    @reads.route(lambda kw: reads.PROJECT(kw["project"]) if kw.get("project") else reads.OPEN)
    def old_reviews(request: Request, project: str = Query("")):
        now = fr.now_utc()
        fx = fh.for_caller(h.fx, request)
        shown = None
        if project:
            hidden = h.hidden_ids()
            shown = next(({"id": p["id"], "name": p["name"]} for p in store.list_projects()
                          if p["id"] == project and p["id"] not in hidden), None)
        rows = fx.queue() if fx else []
        if project:
            rows = [q for q in rows if q["project"] == project]
        waits, theirs, nobody = fw.review_split(store, fx, rows)
        o = fh.owners_mod.Owners(store)
        owners = old_pr_owners(store, waits, o)
        for q in waits:
            q["for_people"] = list(owners[(q["project"], q["ticket"])])
        caller = fh._caller(store, fx, request)
        mine = fh.owners_mod.mine(waits, **caller)
        ids = {(q["project"], q["ticket"]) for q in mine}
        others = [q for q in waits if (q["project"], q["ticket"]) not in ids]
        key = lambda q: (fh._dt(q.get("waiting_since")) or now, q["project_name"], q["ticket"])
        milestones = {pid: store.list_milestones(pid)
                      for pid in sorted({q["project"] for q in rows if q.get("blocks_milestone")})}
        from tares.merge_queue import autonomy_of
        level = (autonomy_of(store, shown["id"]) if shown
                 else (fx.settings() or {}).get("autonomy") if fx else None) or fw.DEFAULT_AUTONOMY
        _row = fr._row
        return {"waiting_for_you": [_row(q, now, milestones) for q in sorted(mine, key=key)],
                "waiting_for_others": [{**_row(q, now, milestones), "for_people": o.who(q["for_people"])}
                                       for q in sorted(others, key=key)],
                "with_the_crew": [_row(q, now, milestones) for q in sorted(theirs, key=key)],
                "nobody_on_it": [_row(q, now, milestones) for q in sorted(nobody, key=key)],
                "autonomy_text": fr.AUTONOMY_TEXT.get(level, fr.AUTONOMY_TEXT[fw.DEFAULT_AUTONOMY]),
                "project": shown, "now": now.isoformat()}

    # ahead of the console's catch-all
    app.add_api_route("/api/test/old-reviews", old_reviews, methods=["GET"])
    app.router.routes.insert(0, app.router.routes.pop())


LISTS = ("waiting_for_you", "waiting_for_others", "with_the_crew", "nobody_on_it")


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    register_old(app, app.state.deps)
    clock = {"now": now_utc()}
    fr.now_utc = lambda: clock["now"]
    mk = lambda token=TOKEN: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t",
        headers={"Authorization": f"Bearer {token}"} if token else {})

    def ago(**kw):
        return clock["now"] - timedelta(**kw)

    def set_ticket(tid, **values):
        from sqlalchemy import update
        from tares.session_store.tables import tickets as tickets_t
        with store.sessions_db.begin() as c:
            c.execute(update(tickets_t).where(tickets_t.c.id == tid).values(**values))

    def project(name):
        uid = f"uc_{name.replace('-', '')}"
        store.create_project(uid, name, goal="A project for the test")
        store.set_project_kind(uid, "software_factory")
        return uid

    def hand(uid, autonomy=None):
        store.set_handover(uid, [{"path": "/w/a", "name": "example-org/service-a"}], autonomy, None, now_utc())

    def pr_of(n, head="aaaaaaa1111", ci="success", **more):
        return {"url": f"https://github.com/example-org/service-a/pull/{n}", "number": n,
                "repo": "example-org/service-a", "head": head, "ci": ci, "title": f"PR {n}", **more}

    def in_review(uid, title, n, verdict="pass", *, head="aaaaaaa1111", reviewed="aaaaaaa1111",
                  ci="success", milestone=None, assignee=None, entered=None, **waited):
        """A ticket in review with pull request `n` and the reviewer's verdict on `reviewed`. Its
        wait is `entered` (a time the history records the move to review at), else the ticket's
        last change, `waited` ago."""
        tid = store.create_ticket(uid, "tares", title, milestone=milestone, repo="example-org/service-a",
                                  assignee_person_id=assignee)
        store.update_ticket(tid, stage="review", pr=pr_of(n, head, ci))
        if entered is not None:
            store.add_ticket_history(tid, uid, "stage", "review", None, "crew-build", "builder", entered)
        if verdict:
            store.add_review(uid, tid, None, reviewed, verdict, "ran the tests", None, "crew-reviewer", [],
                             {}, factory_mod.finding_kind, now_utc())
        set_ticket(tid, updated_at=ago(**(waited or {"hours": 1})))
        return tid

    cases = []

    async def same(cx_list, label, queries=None):
        """Every query on both routes, the same answer, field for field."""
        fh.clear_cache()
        clock["now"] = now_utc()
        qs = queries if queries is not None else [""] + [f"?project={p}" for p in PROJECTS] + ["?project=nope"]
        bad = []
        seen = {k: 0 for k in LISTS}
        for who, cx in cx_list:
            for q in qs:
                a = await cx.get("/api/factory/reviews" + q)
                b = await cx.get("/api/test/old-reviews" + q)
                if a.status_code != 200 or b.status_code != 200:
                    bad.append((who, q, a.status_code, b.status_code, a.text[:200], b.text[:200]))
                    continue
                if a.json() != b.json():
                    na, nb = a.json(), b.json()
                    for k in sorted(set(na) | set(nb)):
                        if na.get(k) == nb.get(k):
                            continue
                        x, y = na.get(k), nb.get(k)
                        if isinstance(x, list) and isinstance(y, list):
                            refs = lambda rows: [(r["project"]["name"], r["ticket"]["title"]) for r in rows]
                            if refs(x) != refs(y):
                                bad.append((who, q, k, "new", refs(x), "old", refs(y)))
                            else:
                                one = next((a_, b_) for a_, b_ in zip(x, y) if a_ != b_)
                                bad.append((who, q, k, {f: (one[0].get(f), one[1].get(f)) for f in
                                                        set(one[0]) | set(one[1]) if one[0].get(f) != one[1].get(f)},
                                            one[0]["ticket"]["title"]))
                        else:
                            bad.append((who, q, k, x, y))
                for k in LISTS:
                    seen[k] += len(a.json().get(k) or [])
        cases.append(label)
        ck(f"{label}: the same answer from both, {len(qs)} queries each for "
           f"{', '.join(w for w, _ in cx_list)} ({', '.join(f'{k} {v}' for k, v in seen.items())})", not bad, bad[:2])
        return seen

    async def lists(cx, q=""):
        return (await cx.get("/api/factory/reviews" + q)).json()

    def titles(d, k):
        return [r["ticket"]["title"] for r in d[k]]

    async with app.router.lifespan_context(app):
        async with mk() as root:
            # people: the caller Sam, and Kiran, whose tickets wait for him
            sam = store.create_person("Sam", "sam@example.com", is_admin=True)
            kiran = store.create_person("Kiran", "kiran@example.com")
            r = await root.post("/api/keys", json={"name": "sam-laptop", "scopes": ["admin"],
                                                   "person": {"email": "sam@example.com", "name": "Sam"}})
            assert r.status_code in (200, 201), r.text
            async with mk(r.json()["secret"]) as as_sam:
                callers = [("root", root), ("Sam", as_sam)]

                px, py, pn, pt, pf, pl = (project(n) for n in (
                    "project-x", "project-y", "project-n", "project-t", "project-f", "project-l"))
                PROJECTS[:] = [px, py, pn, pt, pf, pl]
                for p_ in (px, py, pt, pf):
                    hand(p_)
                hand(pl, "L4-ship")
                ms_last = store.create_milestone(px, "1. Foundations")
                ms_open = store.create_milestone(px, "Faster lists")
                ms_done = store.create_milestone(py, "Setup")
                ms_gone = store.create_milestone(py, "Wrap up")
                await same(callers, "nothing in review")

                print("== each list ==")
                x_pass = in_review(px, "Add the footer", 11, milestone=ms_last, days=6)
                done = store.create_ticket(px, "tares", "Done before", milestone=ms_last)
                store.update_ticket(done, stage="merged", status="done")
                x_kiran = in_review(px, "Add the sitemap", 12, assignee=kiran["id"], hours=3)
                x_sam = in_review(px, "Add the search box", 13, assignee=sam["id"], ci=None, minutes=10)
                x_older = in_review(px, "Add the news page", 14, head="bbbbbbb2222ff", days=2)
                x_changes = in_review(px, "Add the header", 15, verdict="changes", hours=30)
                x_none = in_review(px, "Add the archive", 16, verdict=None, ci="pending", minutes=8)
                x_red = in_review(px, "Add the badge", 17, ci="failure", hours=5, milestone=ms_open)
                store.create_ticket(px, "tares", "Still to do", milestone=ms_open)
                y_hold = in_review(py, "Batch the lists", 21, milestone=ms_done, hours=50)
                canceled = store.create_ticket(py, "tares", "Not needed", milestone=ms_done)
                store.update_ticket(canceled, status="canceled")
                y_two = in_review(py, "Tidy the lists", 22, milestone=ms_gone, hours=4)
                y_three = in_review(py, "Sort the lists", 23, milestone=ms_gone, verdict=None, hours=2)
                n_pass = in_review(pn, "Own session pass", 31, hours=2)
                n_open = in_review(pn, "Own session open", 32, verdict=None, hours=1)
                t_pass = in_review(pt, "Taken pass", 41, hours=7)
                t_open = in_review(pt, "Taken open", 42, verdict="changes", hours=6)
                f_pass = in_review(pf, "Finished pass", 51, hours=9)
                l_pass = in_review(pl, "Ship it", 61, hours=8)
                l_wait = in_review(pl, "Ship it later", 62, ci="pending", hours=8)
                seen = await same(callers, "every kind of pull request in review, crew at L3-review")
                ck("each of the four lists has rows", all(seen[k] for k in LISTS), seen)
                a = await lists(root)
                ck("Kiran's passed pull request waits for him, not the root credential",
                   "Add the sitemap" in titles(a, "waiting_for_others")
                   and [p["name"] for r in a["waiting_for_others"] for p in r["for_people"]
                        if r["ticket"]["title"] == "Add the sitemap"] == ["Kiran"], a["waiting_for_others"])
                ck("the last open ticket of a milestone holds it up, also with a canceled sibling",
                   {r["ticket"]["title"]: r["holds_up"] for k in LISTS for r in a[k]
                    if r["holds_up"]} == {"Add the footer": "Holds up 1. Foundations",
                                          "Batch the lists": "Holds up M1: Setup"}, a)

                print("== the people ==")
                store.update_ticket(x_pass, assignee_person_id=kiran["id"])
                await same(callers, "an owner changes")
                store.set_project_lead(px, kiran["id"])
                await same(callers, "the project gets a lead")

                print("== nobody is on it ==")
                store.take_over(pt, "I will finish it", None, now_utc())
                await same(callers, "taken back")
                store.release_takeover(pt, now_utc())
                await same(callers, "handed back")
                store.take_over(pt, "Mine again", None, now_utc())
                store.update_project(pf, status="done")
                await same(callers, "finished")
                store.update_ticket(x_changes, pr=pr_of(15, state="closed", merged=False))
                a = await lists(root)
                ck("closed without merging is nobody's",
                   "Add the header" in titles(a, "nobody_on_it"), titles(a, "nobody_on_it"))
                await same(callers, "closed without merging")
                x_block = in_review(px, "Add the blocker", 18, verdict="block", hours=1)
                a = await lists(root)
                ck("the reviewer stopped it: nobody's", "Add the blocker" in titles(a, "nobody_on_it"))
                await same(callers, "the reviewer stopped it")

                print("== the merge queue ==")
                row = store.merge_queue_add("example-org/service-a", "main", 11, "aaaaaaa1111", x_pass, px,
                                            state="merging")
                await same(callers, "the merge queue merges it")
                store.merge_queue_delete(row["id"])
                row = store.merge_queue_add("example-org/service-a", "main", 13, "aaaaaaa1111", x_sam, px)
                store.merge_queue_update(row["id"], approved_head="aaaaaaa1111")
                a = await lists(root)
                ck("a yes for its head: next to merge, with the crew",
                   [r["turn"] for r in a["with_the_crew"] if r["ticket"]["title"] == "Add the search box"]
                   == ["next_to_merge"], a["with_the_crew"])
                await same(callers, "next to merge")
                store.merge_queue_delete(row["id"])
                ask = store.merge_queue_add("example-org/service-a", "main", 21, "aaaaaaa1111", y_hold, py)
                mq._ask(store, ask, store.get_ticket(py, y_hold))
                await same(callers, "the queue asks for a merge")
                fh.clear_cache()
                # the queue's question is for an admin of the cell, Sam (the hand-over names nobody)
                home = [i for i in (await as_sam.get("/api/home")).json()["waiting_for_you"]
                        if i["kind"] == "prs_to_review"]
                a = await lists(as_sam)
                ck("Home's PR to review is among this page's waiting for you",
                   home and {(i["project"]["id"], i["tickets"][0]) for i in home}
                   <= {(r["project"]["id"], r["ticket"]["ref"]) for r in a["waiting_for_you"]},
                   (home, a["waiting_for_you"]))

                print("== L4-ship ==")
                r = await root.put("/api/crew/settings", json={"autonomy": "L4-ship"})
                assert r.status_code == 200, r.text
                await same(callers, "crew at L4-ship")
                r = await root.put("/api/crew/settings", json={"autonomy": "L3-review"})

                print("== the waits ==")
                h_tid = in_review(px, "From the history", 19, entered=ago(hours=20), minutes=1)
                a = await lists(root)
                ck("a move to review in the history is the wait, not the last change",
                   [r["waited"] for k in LISTS for r in a[k] if r["ticket"]["title"] == "From the history"]
                   == ["20 hours"], a)
                await same(callers, "a wait from the history")
                store.add_ticket_history(h_tid, px, "stage", "changes", None, "crew-reviewer", "reviewer", ago(hours=10))
                store.add_ticket_history(h_tid, px, "stage", "review", None, "crew-build", "builder", ago(hours=4))
                await same(callers, "changes, then back to review")
                store.add_ticket_history(h_tid, px, "stage", "review", None, "crew-build", "builder", ago(hours=30))
                await same(callers, "an older move written late")
                late = store.create_ticket(px, "tares", "Linked late", repo="example-org/service-a")
                store.update_ticket(late, stage="review")
                store.add_ticket_history(late, px, "stage", "review", None, "crew-build", "builder", ago(hours=12))
                store.update_ticket(late, pr=pr_of(20))
                a = await lists(root)
                ck("a pull request linked after its ticket moved to review waits from the move",
                   [r["waited"] for k in LISTS for r in a[k] if r["ticket"]["title"] == "Linked late"]
                   == ["12 hours"], a)
                await same(callers, "a pull request linked after the move")
                store.update_ticket(x_older, pr=pr_of(14, head="aaaaaaa1111"))
                store.update_ticket(x_red, pr=pr_of(17, head="ccccccc3333", ci="success"))
                await same(callers, "a new commit after a pass, and CI green on it")

                print("== the project filter ==")
                store.update_project(py, status="done")
                await same(callers, "a finished project with pull requests in review")
                hidden = getattr(app.state.deps, "hidden_ids")
                app.state.deps.hidden_ids = lambda: {pn}
                try:
                    a = await lists(root)
                    ck("a hidden project's pull requests are on no list",
                       not any(r["project"]["id"] == pn for k in LISTS for r in a[k]))
                    await same(callers, "a hidden project")
                finally:
                    app.state.deps.hidden_ids = hidden

                print("== what the page reads ==")
                import re
                from sqlalchemy import event
                for q in ("", f"?project={px}"):
                    got = []
                    keep = lambda conn, cur, stmt, *a: got.append(" ".join(stmt.split()))
                    event.listen(store.sessions_db.engine, "before_cursor_execute", keep)
                    try:
                        r = await as_sam.get("/api/factory/reviews" + q)
                    finally:
                        event.remove(store.sessions_db.engine, "before_cursor_execute", keep)
                    named = [x for x in got if re.search(r"\b(FROM|JOIN) tickets\b", x)]
                    ck(f"reviews{q or ' (every project)'}: no ticket history, and the tickets only in the one "
                       "statement of the pull requests in review (theirs, and their milestones' open count)",
                       r.status_code == 200 and not any("ticket_history" in x for x in got)
                       and len(named) == 1 and "FROM pull_requests JOIN tickets" in named[0]
                       and "tickets.stage =" in named[0], named or got)

                print("== tickets leave review ==")
                store.update_ticket(x_none, status="done", why="Linear marked it Done")
                store.update_ticket(n_open, stage="merged")
                set_ticket(y_three, status="canceled")
                await same(callers, "done in its home, merged, canceled with its stage kept")

                print("== the one deliberate change ==")
                bare = store.create_ticket(px, "tares", "In review, no pull request")
                store.update_ticket(bare, stage="review")
                a, b = await lists(root), (await root.get("/api/test/old-reviews")).json()
                has = lambda d: any(r["ticket"]["title"] == "In review, no pull request" for k in LISTS for r in d[k])
                ck("a ticket in review with no pull request was a row with no pull request; it is none now",
                   has(b) and not has(a), (has(a), has(b)))

    print(f"\n{len(cases)} states compared")


PROJECTS: list = []
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
