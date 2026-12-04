"""What waits for you on the factory home (TR-769): the `waiting_for_you` of GET /api/home.

Five kinds (and the rule proposals of TR-1275), built from what the cell stores, oldest first: pull
requests the merge queue asks you to merge, projects ready to start (TR-1832: active, no hand-over),
questions and permission requests on the desk (a batch of the crew's answers among them), and
milestones whose tickets all merged, to accept (TR-1948: from the milestone's own `done_at`, no ticket read). Each ends when the person
answers it (or the work moves on), and nothing is kept for them. The same texts, action shapes
and ids are checked as the page reads them, and the whole body against the words list.

The cost of a read is a count: home() runs the same statements after 50 more projects and their
waiting items. Its time is printed, not a gate (TR-1840).

Run: .venv/bin/python tests/test_factory_home_waiting.py [--enforce-timing]
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
from _timing import statements_of, timing
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-home-waiting-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-waiting"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from tares import factory as factory_mod
from tares import factory_api
from tares import factory_home as fh
from tares import factory_waiting as fw
from tares import merge_queue as mq
from tares import words
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    fx = factory_api.register(FastAPI(), SimpleNamespace(store=store, cc_source=lambda: "claude_code", hidden_ids=lambda: set()))
    cx_ = lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                    headers={"Authorization": f"Bearer {TOKEN}"})

    def ago(**kw):
        return now_utc() - timedelta(**kw)

    def back(table, key, col, **kw):
        sql = f"UPDATE {table} SET {col} = :at WHERE id = :key"
        if table == "tickets":                   # in the session store (TR-1612)
            from sqlalchemy import update
            from tares.session_store.tables import tickets as tickets_t
            with store.sessions_db.begin() as conn:
                conn.execute(update(tickets_t).where(tickets_t.c.id == key).values({col: ago(**kw)}))
            return
        with store.sessions_db.begin() as conn:  # every other table is in the session store too
            conn.execute(text(sql), {"at": ago(**kw), "key": key})

    def project(name, factory=True, goal="A project for the test", status="draft"):
        # a project starts as a draft (TR-1832); one whose spec is complete is active
        uid = f"uc_{name.replace('-', '')}"
        store.create_project(uid, name, goal=goal, status=status)
        if factory:
            store.set_project_kind(uid, "software_factory")
        return uid

    def ticket(uid, title, owner="tares", milestone=None, repo=None, **fields):
        tid = store.create_ticket(uid, owner, title, milestone=milestone, repo=repo)
        if fields:
            store.update_ticket(tid, **fields)
        return tid

    def spec(uid, **kw):
        did = store.create_doc(uid, "spec", "Spec", "What to build.")
        back("docs", did, "created_at", **kw)

    def merge_ask(uid, tid, number, **kw):
        """The merge queue's row for the ticket, waiting for the person's yes with its question
        on the desk (merge_queue._ask), asked `kw` ago."""
        t = store.get_ticket(uid, tid)
        row = store.merge_queue_add("example-org/docs-site", "main", number, "aaaaaaa1111", tid, uid)
        mq._ask(store, row, t)
        row = next(r for r in store.merge_queue_open() if r["id"] == row["id"])
        back("desk_items", row["desk_item"], "created_at", **kw)
        return row

    def in_review(uid, title, head, verdict, **kw):
        tid = ticket(uid, title, repo="example-org/docs-site", stage="review",
                     pr={"url": f"https://github.com/example-org/docs-site/pull/{len(title)}",
                         "repo": "example-org/docs-site", "head": head}, **kw.pop("fields", {}))
        store.add_review(uid, tid, None, "aaaaaaa1111", verdict, "ran the tests", None,
                         "crew-reviewer", [], {}, factory_mod.finding_kind, now_utc())
        return tid

    async def get_home():
        fh._cache.clear()
        async with cx_() as cx:
            r = await cx.get("/api/home")
        assert r.status_code == 200, r.text
        return r.json()

    def by_kind(h):
        out = {}
        for i in h["waiting_for_you"]:
            out.setdefault(i["kind"], []).append(i)
        return out

    async with app.router.lifespan_context(app):
        print("== an empty cell ==")
        h = await get_home()
        ck("nothing waits", h["waiting_for_you"] == [] and h["waiting_total"] == 0, h["waiting_for_you"])
        ck("the builders are registered once", [f.__name__ for f in fh.WAITING_BUILDERS] == [
            "prs_to_review", "ready_to_start", "desk_items", "milestones_to_accept",
            "rules_to_decide", "stations_waiting"],
           [f.__name__ for f in fh.WAITING_BUILDERS])

        # project-x: two pull requests the merge queue asks the person to merge, two in review it
        # has not queued, a permission request from its builder
        px = project("project-x", status="active")
        store.set_handover(px, [{"path": "/w/docs-site", "name": "example-org/docs-site"}], None, None,
                           now_utc())
        async with cx_() as cx:
            r = await cx.post(f"/api/projects/{px}/milestones", json={"name": "M1: pages"})
        mx = store.milestones_by_project([px]).get(px, [{}])[0].get("id") if r.status_code < 300 else None
        t1 = in_review(px, "Add the footer", "aaaaaaa1111", "pass", fields={"milestone": mx})
        t2 = in_review(px, "Add the sitemap", "aaaaaaa1111", "pass")
        t3 = in_review(px, "Add the search box", "aaaaaaa1111", "changes")
        t4 = in_review(px, "Add the news page", "bbbbbbb2222", "pass")
        ticket(px, "Add the header", milestone=mx, stage="merged", status="done")
        back("tickets", t1, "updated_at", days=3)
        back("tickets", t2, "updated_at", hours=5)
        back("tickets", t3, "updated_at", days=6)
        back("tickets", t4, "updated_at", days=6)
        q1 = merge_ask(px, t1, 14, days=3)
        q2 = merge_ask(px, t2, 15, hours=5)
        pq = store.add_desk_item(
            px, "project-x-build-m1 was refused a command. Allow it?", "", [],
            "project-x-build-m1 may read the status of a commit", "it needs it to wait for CI", "",
            [], False, "crew-orchestrator", [], ago(days=4),
            station="project-x-build-m1", command="gh api repos/example-org/docs-site/statuses/abc")

        # project-y: its spec is complete (active), not handed over
        py = project("project-y", status="active")
        back("projects", py, "updated_at", days=2)
        spec(py, days=2)
        ticket(py, "Export the posts", owner="github")
        ticket(py, "Import the posts", owner="github")

        # project-z: the crew decided two things without the person; one more is already kept
        pz = project("project-z")
        a1 = store.add_assumption(pz, "Which date format?", "ISO dates", "it sorts", "", [],
                                  "z-build-m1", "builder", ago(hours=26))
        a2 = store.add_assumption(pz, "Which logger?", "the standard one", "no new package", "",
                                  [], "crew-reviewer", "reviewer", ago(hours=20))
        a3 = store.add_assumption(pz, "Which port?", "8080", "the default", "", [], "z-build-m1",
                                  "builder", ago(days=9))
        store.decide_assumption(a3["id"], "kept", None, None, now_utc())
        batch = store.add_desk_item(pz, "Keep these assumptions?", "", [], "keep both",
                                    "they are defaults", "", [], False, "crew-orchestrator",
                                    ["A1", "A2"], ago(hours=1))

        # project-w: a question on the desk, a milestone whose tickets all merged
        pw = project("project-w")
        async with cx_() as cx:
            await cx.post(f"/api/projects/{pw}/milestones", json={
                "name": "M1: styles", "checks": [{"check": "open the page", "expect": "it looks right"},
                                                 {"check": "resize it", "expect": "it fits"}]})
            await cx.post(f"/api/projects/{pw}/milestones", json={"name": "M2: search"})
            await cx.post(f"/api/projects/{pw}/milestones", json={"name": "M3: dropped"})
        mws = {m["name"].split(":")[0]: m["id"] for m in store.milestones_by_project([pw])[pw]}
        w1 = ticket(pw, "Tokens", milestone=mws["M1"], stage="merged", status="done")
        w2 = ticket(pw, "Spacing", milestone=mws["M1"], stage="merged", status="done")
        w3 = ticket(pw, "Dropped idea", milestone=mws["M1"], status="canceled")
        ticket(pw, "Search box", milestone=mws["M2"])
        ticket(pw, "Old idea", milestone=mws["M3"], status="canceled")
        back("tickets", w1, "updated_at", hours=8)
        back("tickets", w2, "updated_at", hours=6)
        back("tickets", w3, "updated_at", hours=1)
        store.add_desk_item(pw, "Which colour for the links?", "", ["blue", "green"], "blue",
                            "it reads best", "", [], False, "crew-orchestrator", [], ago(hours=10))
        # no project: a permission request of a crew station and a question for every project
        store.add_desk_item(None, "crew-reviewer was refused a command. Allow it?", "", [],
                            "crew-reviewer may comment on a pull request", "it posts its verdict",
                            "", [], False, "crew-orchestrator", [], ago(minutes=40),
                            station="crew-reviewer", command="gh pr comment 12 --body ok")
        store.add_desk_item(None, "Where do the release notes go?", "", [], "the changelog",
                            "it is there already", "", [], False, "crew-orchestrator", [],
                            ago(minutes=20))
        # an answered question never shows
        gone = store.add_desk_item(pw, "Which font?", "", [], "serif", "it reads well", "", [], False,
                                   "crew-orchestrator", [], ago(days=7))
        store.close_desk_item(gone["id"], "answered", None, now_utc())

        # what must show nothing: a closed project and a project that is not a factory one
        pd = project("project-d", status="active")
        spec(pd, days=30)
        ticket(pd, "Old work", stage="merged", status="done")
        store.add_assumption(pd, "Old question?", "old choice", "old", "", [], "d-build",
                             "builder", ago(days=30))
        store.set_handover(pd, [{"path": "/w/d", "name": "example-org/d"}], None, None, now_utc())
        async with cx_() as cx:
            r = await cx.post(f"/api/projects/{pd}/finish", json={"words": "done"})
        ck("project-d is closed", r.status_code == 200, r.text)
        pp = project("plain-project", factory=False)
        spec(pp, days=30)
        ticket(pp, "A task")
        store.add_assumption(pp, "Which?", "this one", "why", "", [], "x", "builder", ago(days=30))
        ck("plain-project is not a factory project", store.get_project(pp).get("kind") != "software_factory")

        print("== the whole list ==")
        h = await get_home()
        w = h["waiting_for_you"]
        got = [(i["kind"], (i["project"] or {}).get("name")) for i in w]
        # TR-1021: what holds the crew up first (the refused commands, the PRs waiting for your
        # merge), then the rest, oldest first in each
        ck("nine items, what holds the crew up first, five kinds", got == [
            ("permission", "project-x"), ("prs_to_review", "project-x"), ("prs_to_review", "project-x"),
            ("permission", None),
            ("ready_to_start", "project-y"), ("question", "project-w"),
            ("question", "project-z"), ("question", None), ("milestone_to_accept", "project-w")], got)
        ck("waiting_total counts them", h["waiting_total"] == 9, h["waiting_total"])
        ck("every item has the shape of the frame", all(set(i) == {
            "id", "kind", "label", "title", "detail", "meta", "project", "repo", "from", "since",
            "waited", "actions", "tickets", "blocking", "older", "question", "lines", "ask", "holds_up",
            "checks", "for_people", "for_admin", "no_lead", "desk_labels"} for i in w))
        ck("their ids are all different", len({i["id"] for i in w}) == 9, [i["id"] for i in w])
        # the milestone waits from its done_at, which the ticket writes set at the time they ran
        ck("waited is in words, oldest first within each group", [i["waited"] for i in w] == [
            "4 days", "3 days", "5 hours", "40 minutes", "2 days", "10 hours", "1 hour", "20 minutes", "just now"],
           [i["waited"] for i in w])
        ck("the headline says how many and for how long",
           h["headline"].endswith("9 things wait for you, the oldest for 4 days."), h["headline"])
        k = by_kind(h)

        print("== pull requests to review ==")
        pr, pr2 = k["prs_to_review"]
        ck("one item per pull request the merge queue asks the person to merge (TR-1832)",
           len(k["prs_to_review"]) == 2 and pr["label"] == "PR to review"
           and pr["title"] == "project-x, Add the footer"
           and pr["detail"] == "T1, Add the footer, PR 14."
           and pr2["detail"] == "T2, Add the sitemap, PR 15.", k["prs_to_review"])
        ck("it says how long and where", pr["meta"] == "Waiting 3 days · example-org/docs-site"
           and pr["repo"] == "example-org/docs-site" and pr["id"] == f"prs_to_review:{px}:T1"
           and pr["tickets"] == ["T1"], pr)
        ck("the queue asks only once checks pass", pr["checks"] == {
            "ci": "passing", "behind_by": None, "line": "Checks pass."}, pr["checks"])
        ck("no other item carries checks", all(i["checks"] is None for i in w if i["kind"] != "prs_to_review"))
        ck("merge in one tap, or review it", pr["actions"] == [
            {"label": "Merge", "primary": True, "do": "approve_merge", "queue": q1["id"]},
            {"label": "Review", "primary": False, "href": f"/reviews?project={px}"}], pr["actions"])
        ck("the item stands for the queue's question, which is not a second item",
           pr["desk_labels"] == [store.get_desk_item(q1["desk_item"])["label"]]
           and all(i["id"] != f"question:{pr['desk_labels'][0]}" for i in w), pr["desk_labels"])
        ck("the pull requests the queue has not asked about are not in it",
           "search box" not in pr["detail"] and "news page" not in pr["detail"])

        print("== ready to start ==")
        rs = k["ready_to_start"][0]
        ck("an active project nobody started (TR-1832)", len(k["ready_to_start"]) == 1 and rs["label"] == "Ready to start"
           and rs["title"] == "project-y" and rs["detail"] ==
           "Its spec and plan are written. Nobody has started building it."
           and rs["meta"] == "Spec finished 2 days ago" and rs["id"] == f"ready_to_start:{py}", rs)
        ck("three actions: read the spec, keep it for later, copy the command", rs["actions"] == [
            {"label": "Read the spec", "primary": False, "href": f"/projects/{py}"},
            {"label": "Later", "primary": False, "do": "later", "project": py},
            {"label": "Copy the hand-over command", "primary": True, "do": "copy",
             "text": "/tares:ship project-y"}], rs["actions"])
        ck("a draft is never ready to start", all(i["project"]["id"] not in (pz, pw) for i in k["ready_to_start"]))

        print("== crew answers to confirm, as their desk question ==")
        cc = next(i for i in k["question"] if i["project"] and i["project"]["id"] == pz)
        ck("the batch on the desk, the kept call left out (TR-1832)",
           "calls_to_confirm" not in k and cc["label"] == "2 crew answers to confirm" and cc["title"] == "project-z"
           and cc["detail"] == "Keep these assumptions?" and cc["lines"] == ["ISO dates", "the standard one"]
           and cc["id"] == f"question:{batch['label']}", cc)
        ck("change some on the page, or keep them all in one click", cc["actions"] == [
            {"label": "Change some", "primary": False, "href": f"/projects/{pz}/calls"},
            {"label": "Keep both", "primary": True, "do": "keep_batch", "desk": batch["label"],
             "kept": ["A1", "A2"]}], cc["actions"])

        print("== the desk ==")
        qb = fw.desk_question({"label": "D9", "options": ["a", "b"], "recommendation": "a",
                                   "why": "it is cheaper", "blocks": "T1"})
        ck("a question with options sends its options, the crew's answer, why, and what it holds up",
           qb == {"desk": "D9", "options": ["a", "b"], "recommendation": "a", "why": "it is cheaper", "blocks": "T1"}, qb)
        ck("a question without a why sends none", fw.desk_question({"label": "D9", "options": ["a"]})["why"] is None)
        qs = {i["id"]: i for i in k["question"]}
        q = qs[next(i for i in qs if i.startswith("question:D") and (qs[i]["project"] or {}).get("id") == pw)]
        ck("a question for a project: its text, who asked, one primary link", q["label"] == "Question for you"
           and q["title"] == "project-w" and q["detail"] == "Which colour for the links?"
           and q["meta"] == "Asked by the crew, 10 hours ago" and q["project"]["id"] == pw
           and q["actions"] == [{"label": "Answer", "primary": True,
                                 "href": f"/projects/{pw}#desk-{q['id'].split(':')[1]}"}], q)
        qn = next(i for i in qs.values() if not i["project"])
        ck("a question for every project says so, and Home answers it in place (TR-1856)",
           qn["title"] == "Every project" and qn["detail"] == "Where do the release notes go?"
           and qn["actions"] == [{"label": "Answer", "primary": True, "do": "answer",
                                  "desk": qn["id"].split(":")[1], "options": []}], qn)
        ck("no Home item links to the Crew page's questions",
           not [x for i in w for x in i["actions"] if str(x.get("href") or "").startswith("/crew#desk-")], w)
        perms = {i["project"]["name"] if i["project"] else None: i for i in k["permission"]}
        px_perm = perms["project-x"]
        ck("a permission request names who wants what, in a monospace span", px_perm["label"] == "Permission"
           and px_perm["title"] == "project-x"
           and px_perm["detail"] == "The builder wants to use: `gh api repos/example-org/docs-site/statuses/abc`"
           and px_perm["meta"] == "Asked by the crew, 4 days ago", px_perm)
        ck("answer, and allow in one click", px_perm["actions"] == [
            {"label": "Answer", "primary": False, "href": f"/projects/{px}#desk-{px_perm['id'].split(':')[1]}"},
            {"label": "Allow", "primary": True, "do": "allow", "desk": pq["label"], "station": "project-x-build-m1",
             "may_limit": True}],
           px_perm["actions"])
        cp = perms[None]
        ck("a crew station's request is the reviewer's, for every project", cp["title"] == "Every project"
           and cp["detail"] == "The reviewer wants to use: `gh pr comment 12 --body ok`", cp)
        ck("a request for every project is answered in place too, and allowed in one click",
           cp["actions"][0] == {"label": "Answer", "primary": False, "do": "answer",
                                "desk": cp["id"].split(":")[1], "options": []}
           and cp["actions"][1]["do"] == "allow", cp["actions"])
        ck("a crew station's grant cannot be limited to one project, a builder's can",
           cp["actions"][-1].get("may_limit") is False and px_perm["actions"][-1]["may_limit"] is True)
        ck("the answered question is not there", all("Which font?" not in i["detail"] for i in w))

        print("== a milestone to accept (TR-1948) ==")
        ms_items = k.get("milestone_to_accept") or []
        ck("one item, for the milestone whose tickets all merged; one with a ticket to do is not",
           [i["id"] for i in ms_items] == [f"milestone_to_accept:{pw}:{mws['M1']}"], [i["id"] for i in ms_items])
        mi = ms_items[0] if ms_items else {}
        ck("it says what it is", mi.get("label") == "Milestone to accept"
           and mi.get("title") == "project-w, M1: styles"
           and mi.get("detail") == "Every ticket of this milestone is merged."
           and (mi.get("meta") or "").startswith("Done "), mi)
        ck("Accept accepts it in one tap; Milestones opens its row",
           mi.get("actions") == [{"label": "Accept", "primary": True, "do": "accept_milestone",
                                  "project": pw, "milestone": mws["M1"]},
                                 {"label": "Milestones", "href": f"/projects/{pw}/milestones#milestone-{mws['M1']}",
                                  "primary": False}],
           mi.get("actions"))
        ck("its ask names the milestone and the project", mi.get("ask") == "Accept M1: styles of project-w", mi.get("ask"))
        ck("it waits for the project's lead (the person local here)", mi.get("for_people") == ["local"], mi.get("for_people"))

        print("== the ask: the decision, verb first (TR-1447) ==")
        asks = {i["id"]: i["ask"] for i in w}
        ck("every item has an ask", all(isinstance(x, str) and x for x in asks.values()), asks)
        ck("a PR item merges its pull request", pr["ask"] == "Merge PR 14", pr["ask"])
        ck("one PR is merged by its number, else by its ticket's title",
           fw.ask_prs([{"number": 336, "title": "Add the footer"}], "x") == "Merge PR 336"
           and fw.ask_prs([{"number": None, "title": "Add the footer"}], "x") == "Merge Add the footer")
        ck("a project ready to start is handed over", rs["ask"] == "Hand project-y to the crew", rs["ask"])
        ck("calls are kept, by count", cc["ask"] == "Keep 2 calls on project-z"
           and fw.ask_calls(1, "atlas") == "Keep the crew's call on atlas"
           and fw.ask_calls(0, "atlas") == "Keep the crew's calls on atlas", cc["ask"])
        ck("a question's ask is the question", q["ask"] == "Which colour for the links?", q["ask"])
        ck("a permission's ask is what the crew wants to run",
           px_perm["ask"] == "Allow `gh api repos/example-org/docs-site/statuses/abc`", px_perm["ask"])

        print("== what it holds up (TR-1448) ==")
        ck("a PR item and a project to start name nothing they hold up",
           pr["holds_up"] is None and rs["holds_up"] is None, (pr["holds_up"], rs["holds_up"]))
        ck("a refused command holds its station's work",
           px_perm["holds_up"] == "the builder's work", px_perm["holds_up"])
        ck("calls and a question that names nothing hold nothing",
           cc["holds_up"] is None and q["holds_up"] is None, (cc["holds_up"], q["holds_up"]))
        ck("a desk item says what it blocks, else the tickets it names",
           fw.holds_desk({"blocks": "the login flow", "tickets": ["T4"]}) == "the login flow"
           and fw.holds_desk({"blocks": "", "tickets": ["T4", "T5"]}) == "T4 and T5"
           and fw.holds_desk({"blocks": None, "tickets": [], "command": None}) is None)
        ck("many tickets are counted", fw.holds_tickets(["T4", "T5", "T6"]) == "T4 and 2 more tickets")

        print("== who it is not for ==")
        names = {(i["project"] or {}).get("name") for i in w}
        ck("a closed project and a project that is not a factory one show nothing",
           "project-d" not in names and "plain-project" not in names, names)

        print("== the words ==")
        ck("no forbidden word or dash in any item", words.offenders_in(w) == [], words.offenders_in(w))
        ck("the whole body is clean", words.offenders_in(h) == [], words.offenders_in(h))
        ck("no scheduled kind: only the five", {i["kind"] for i in w} == {
            "prs_to_review", "ready_to_start", "question", "permission", "milestone_to_accept"})

        print("== a long batch of calls ==")
        refs = ["A1", "A2"]
        for n, c in enumerate(("a very long choice " * 12, "choice three", "choice four")):
            refs.append(store.add_assumption(pz, f"Q{n}?", c, "why", "", [], "z-build-m1", "builder",
                                             ago(hours=2))["label"])
        big = store.add_desk_item(pz, "Keep these five?", "", [], "keep them", "defaults", "", [], False,
                                  "crew-orchestrator", refs, ago(minutes=50))
        cc = next(i for i in by_kind(await get_home())["question"] if i["id"] == f"question:{big['label']}")
        ck("five calls: three shown, one line each, the rest counted, keep all", cc["label"] == "5 crew answers to confirm"
           and len(cc["lines"]) == 4 and cc["lines"][-1] == "2 more" and cc["lines"][2].endswith("choice a…")
           and cc["actions"][1]["label"] == "Keep all" and len(cc["actions"][1]["kept"]) == 5, cc)
        ck("the long choice is cut", len(cc["lines"][2]) <= 140, len(cc["lines"][2]))
        store.close_desk_item(big["id"], "withdrawn", None, now_utc())

        print("== what the person does ends it ==")
        async with cx_() as cx:
            for ref in ("A1", "A2", "A4", "A5", "A6"):
                r = await cx.post(f"/api/projects/{pz}/assumptions/{ref}/state", json={"state": "kept"})
                assert r.status_code == 200, r.text
            k = by_kind(await get_home())
            left = next(i for i in k["question"] if i["id"] == f"question:{batch['label']}")
            ck("kept one by one, the desk batch stays open with nothing left to keep",
               store.get_desk_item(batch["id"])["state"] == "open" and left["lines"] == []
               and left["label"] == "0 crew answers to confirm", left)
            r = await cx.post(f"/api/desk/{pq['label']}/allow", json={
                "words": "project-x-build-m1 may read the status of a commit", "scope": "project"})
            ck("allowing the permission", r.status_code == 200, r.text)
            k = by_kind(await get_home())
            ck("allowed, the permission is gone; the crew's stays",
               [i["project"] for i in k["permission"]] == [None], k.get("permission"))
            for i in k["question"]:
                d = store.get_desk_item(i["id"].split(":")[1])
                store.close_desk_item(d["id"], "answered", None, now_utc())
            k = by_kind(await get_home())
            ck("answered questions are gone", "question" not in k)
            store.set_handover(py, [{"path": "/w/y", "name": "example-org/y"}], None, None, now_utc())
            k = by_kind(await get_home())
            ck("handed over, the project is no longer ready to start", "ready_to_start" not in k)
            mq.approve(store, next(r for r in store.merge_queue_open() if r["id"] == q1["id"]), None)
            prs = by_kind(await get_home())["prs_to_review"]
            ck("approved, the merge queue has it: one pull request left",
               len(prs) == 1 and prs[0]["detail"] == "T2, Add the sitemap, PR 15."
               and prs[0]["meta"].startswith("Waiting 5 hours"), prs)
            mq.approve(store, next(r for r in store.merge_queue_open() if r["id"] == q2["id"]), None)
            ck("approved too, it is gone", "prs_to_review" not in by_kind(await get_home()))
            r = await cx.post(f"/api/projects/{pw}/milestones/{mws['M1']}/accept", json={})
            ck("accepting the milestone", r.status_code == 200, r.text)
            ck("accepted, it is gone at once", "milestone_to_accept" not in by_kind(await get_home()))
            for tw in store.tickets_by_project([pw])[pw]:
                if tw["status"] == "todo":
                    store.update_ticket(tw["id"], status="canceled")
            r = await cx.post(f"/api/projects/{pw}/finish", json={"words": "done"})
            ck("closing the project ends what waited on it", r.status_code == 200
               and pw not in {(i["project"] or {}).get("id") for i in (await get_home())["waiting_for_you"]}, r.text)
        h = await get_home()
        ck("one permission is left, for every project", [i["kind"] for i in h["waiting_for_you"]] == ["permission"]
           and h["headline"].endswith("1 thing waits for you, for 40 minutes."), h["headline"])

        print("== no project to close (TR-1832) ==")
        pv = project("project-v", status="active")
        ticket(pv, "Build it", stage="merged", status="done")
        pu = project("project-u", status="active")
        ticket(pu, "Build it", stage="merged", status="done")
        ticket(pu, "Still open")
        k = by_kind(await get_home())
        ck("a project whose work is all merged asks nothing: closing is on its Settings",
           "signoff" not in k and pv not in {(i["project"] or {}).get("id") for i in (await get_home())["waiting_for_you"]
                                              if i["kind"] != "ready_to_start"}, sorted(k))
        async with cx_() as cx:
            r = await cx.post(f"/api/projects/{pv}/finish", json={"words": "Closed from the project page"})
        ck("the person closes it", r.status_code == 200 and store.get_project(pv)["status"] == "done", r.text)

        store.add_desk_item(pu, "crew-reviewer was refused a command. Allow it?", "", [],
                            "crew-reviewer may comment on a pull request", "it posts its verdict",
                            "", [], False, "crew-orchestrator", [], ago(minutes=5),
                            station="crew-reviewer", command="gh pr comment 12 --body ok")
        cu = [i for i in by_kind(await get_home())["permission"] if (i["project"] or {}).get("name") == "project-u"]
        ck("a crew station's request inside a project still cannot be limited to it",
           len(cu) == 1 and cu[0]["actions"][-1]["may_limit"] is False, cu)

        print("== rule proposals (TR-1275) ==")
        pr_ = project("project-r")
        rp1 = store.upsert_rule_proposal("example-org/docs-site", "missing_test", pr_, "repo",
                                         "Every change to the parser comes with a test.", ["t1"], ago(hours=3))
        rp2 = store.upsert_rule_proposal("example-org/api", "no_log", None, "all",
                                         "A fallback logs once.", [], ago(hours=1))
        rp3 = store.upsert_rule_proposal("example-org/api", "decided", None, "all", "Already decided.", [], ago(hours=2))
        store.decide_rule_proposal(rp3["id"], "accepted", None, now_utc())
        rules = {i["id"]: i for i in by_kind(await get_home()).get("rule", [])}
        ck("each open proposal is a rule item, a decided one is not",
           sorted(rules) == sorted([f"rule:{rp1['id']}", f"rule:{rp2['id']}"]), sorted(rules))
        r1 = rules.get(f"rule:{rp1['id']}", {})
        ck("the row: label, the project as title, the rule as detail, who proposed it and when",
           r1.get("label") == "Rule proposed" and r1.get("title") == "project-r"
           and r1.get("detail") == "Every change to the parser comes with a test."
           and r1.get("meta") == "Proposed by the crew, 3 hours ago" and r1.get("project", {}).get("id") == pr_
           and r1.get("repo") == "example-org/docs-site" and r1.get("blocking") is False, r1)
        ck("a proposal for every project says so and has no project",
           rules.get(f"rule:{rp2['id']}", {}).get("title") == "Every project"
           and rules.get(f"rule:{rp2['id']}", {}).get("project") is None, rules.get(f"rule:{rp2['id']}"))
        ck("its one action is a primary link to the rules on Crew", all(i["actions"] == [
            {"label": "Accept or reject", "primary": True, "href": "/crew?tab=rules"}] for i in rules.values()),
           [i["actions"] for i in rules.values()])
        ck("a proposal about a project the person may not see is left out",
           f"rule:{rp1['id']}" not in {i["id"] for i in fh.waiting_items(store, fx, now_utc(), {pr_})}
           and f"rule:{rp2['id']}" in {i["id"] for i in fh.waiting_items(store, fx, now_utc(), {pr_})})
        ck("rule is a kind the home knows", "rule" in fh.KINDS)
        ck("the rule rows pass the words check", words.offenders_in(list(rules.values())) == [],
           words.offenders_in(list(rules.values())))
        store.decide_rule_proposal(rp1["id"], "rejected", None, now_utc())
        store.decide_rule_proposal(rp2["id"], "accepted", None, now_utc())
        ck("deciding them ends the items", "rule" not in by_kind(await get_home()))

        print("== the cost of a read ==")
        before = len(store.list_projects())
        small = statements_of(store.sessions_db.engine, lambda: fh.home(store, fx, now_utc()))
        for i in range(50):
            uid = project(f"load-{i:02d}", status="active")
            for j in range(4):
                ticket(uid, f"Task {j}")
            if i % 3 == 0:
                spec(uid, days=1)
            if i % 2 == 0:
                store.add_assumption(uid, "Which?", "this one", "why", "", [], "b", "builder",
                                     ago(hours=3))
            if i % 5 == 0:
                in_review(uid, f"Change {i}", "aaaaaaa1111", "pass")
            if i % 4 == 0:
                store.add_desk_item(uid, f"Question {i}?", "", [], "yes", "why", "", [], False,
                                    "crew-orchestrator", [], ago(hours=4))
        n = len(fh.waiting_items(store, fx, now_utc()))
        ck("many items are waiting while it is timed", n >= 40, n)
        # the count is the gate (TR-1840): a waiting list that asks once per project or item grows with the cell
        big = statements_of(store.sessions_db.engine, lambda: fh.home(store, fx, now_utc()))
        ck(f"home() runs the same {len(small)} statements over {len(store.list_projects())} projects and {n} waiting "
           f"items as over {before} projects", len(big) == len(small) and len(small) > 0,
           f"{len(small)} then {len(big)}: " + " | ".join(" ".join(x.split())[:120] for x in big[len(small):][:3]))
        took = []
        for _ in range(20):
            t0 = time.perf_counter()
            fh.home(store, fx, now_utc())
            took.append((time.perf_counter() - t0) * 1000)
        p95 = sorted(took)[18]
        print(f"       home() over 55 projects, {n} waiting: p95 {p95:.0f} ms, slowest {max(took):.0f} ms")
        # a report, not a gate (TR-1840): a laptop takes 100 to 250 ms, a GitHub runner anywhere from 180
        # to 315 ms for the same code (TR-1467). One more query per project is caught by the statement
        # count above; --enforce-timing makes the 500 ms a check, on a quiet machine by hand.
        timing(ck, "p95 under 500 ms", p95 < 500, f"{p95:.0f} ms")
        h2 = fh.waiting_items(store, fx, now_utc())
        key = lambda i: (not i["blocking"], i["older"], i["kind"] == "signoff", i["since"])
        ck("a time written with another offset is given in UTC",
           fh._iso("2026-11-25T21:28:44+01:00") == "2026-11-25T20:28:44+00:00", fh._iso("2026-11-25T21:28:44+01:00"))
        ck("every since is in UTC, wherever it was read from",
           all(i["since"].endswith("+00:00") for i in h2), [i["since"] for i in h2 if not i["since"].endswith("+00:00")][:3])
        ck("the list is still in order: what holds the crew up, then the rest",
           [key(i) for i in h2] == sorted(key(i) for i in h2), [(i["kind"], i["blocking"]) for i in h2])


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
