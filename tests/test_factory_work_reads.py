"""The crew's check-in reads only what the crew needs (TR-1846, TR-1847).

A core cell (no licence) with the root credential (the person `local`) and one more person. Covers:

- the hand-over row says who got the project (TR-1847): a crew's hand-over is the crew's, a build in
  one person's own session (`POST /api/projects/{id}/session`) is the session's; the session's project
  is never in the crew's project list, the crew's work list or the merge queue, and is no longer
  "Ready to start"; handing it to the crew later makes it the crew's;
- every write that bounces a ticket keeps its bounce state on the ticket, and the one that passes it
  clears it (TR-1847): a review asking for changes or blocking (the review route), the merge queue
  sending it back (`merge_queue.send_back`), the third bounce (step 3, its `ladder` row), the fifth
  (step 5, its row and the desk question), a pass (step 0, count and reason gone, the step-5 question
  withdrawn while it is open), and a later bounce counting from 1; `my_work` lists as bouncing what
  the ticket rows say, with no ticket history and no review read;
- `my_work`'s parts read only the person's own rows: no ticket history, no review, no ticket of
  another person, no answered spec question and no other person's desk item; an accepted milestone
  leaves `milestones_ready_to_check`;
- `/api/crew/projects` reads no ticket row unless asked for progress, and with `progress=1` gives the
  same counts and milestone the crew's list always gave.

Run: .venv/bin/python tests/test_factory_work_reads.py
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

TMP = tempfile.mkdtemp(prefix="tares-work-reads-")
os.environ["TARES_HOME"] = os.path.join(TMP, "t")
os.environ["TARES_CATALOG"] = os.path.join(TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = AUTH = "root-token-work-reads"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx
from sqlalchemy import event

from tares import team as team_mod

team_mod._set_ee_for_tests(None)   # no ee team, whatever is installed on this machine

from tares import factory as factory_mod
from tares import factory_waiting, merge_queue
from tares.daemon import make_app
from tares.envelope import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


NONE = {"count": 0, "reason": "", "step": 0}
HEAD = "abc1234def5678"


async def main():
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {AUTH}"}
    statements: list = []
    event.listen(store.sessions_db.engine, "before_cursor_execute",
                 lambda conn, cur, stmt, params, ctx, many: statements.append(stmt))

    def mk():
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=root,
                                 timeout=30)

    def project(name, handed=True):
        uid = "uc_" + re.sub(r"\W", "", name.lower())
        store.create_project(uid, name, goal="A project for the test")
        store.set_project_kind(uid, "software_factory")
        store.update_project(uid, status="active")
        if handed:
            store.set_handover(uid, [{"path": f"/w/{uid}", "name": f"acme/{uid}"}], None, None, now_utc())
        return uid

    def ticket(uid, title, stage="review", **kw):
        tid = store.create_ticket(uid, "tares", title, **kw)
        store.update_ticket(tid, stage=stage, status="in_progress" if stage != "todo" else "todo",
                            pr={"url": f"https://github.com/acme/{uid}/pull/1", "number": 1, "repo": f"acme/{uid}"})
        return tid

    async def work():
        async with mk() as cx:
            r = await cx.get("/api/crew/my-work")
        assert r.status_code == 200, r.text
        return r.json()

    async def crew_list(progress=False):
        async with mk() as cx:
            r = await cx.get("/api/crew/projects" + ("?progress=1" if progress else ""))
        assert r.status_code == 200, r.text
        return r.json()

    async def review(uid, tid, verdict, text=None, blocking=True):
        body = {"head": HEAD, "verdict": verdict, "verified": "Ran the tests",
                "findings": [{"severity": "P2" if blocking else "P3", "blocking": blocking, "text": text}] if text else []}
        if verdict == "pass":       # a pass marks what is still open fixed, as the reviewer does
            body["resolved"] = {f["label"]: "fixed" for f in store.open_findings(tid)}
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{uid}/tickets/{tid}/reviews", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    async def send_back(uid, tid, reason, kind="conflict"):
        store.update_ticket(tid, stage="review")
        await merge_queue.send_back(store, {"project_uid": uid, "ticket": tid, "head": HEAD}, kind, reason)

    def ladder_rows(tid):
        return [h["value"] for h in store.ticket_history(tid) if h["field"] == "ladder"]

    def asked(uid, state="open"):
        return [d for d in store.list_desk(state, uid) if d["asked_by"] == "merge-queue"]

    async with app.router.lifespan_context(app):
        print("== the hand-over says who got the project (TR-1847) ==")
        crew_p = project("Crewed")
        crew_t = ticket(crew_p, "The crew's ticket", stage="todo")
        solo = project("Solo", handed=False)
        solo_t = ticket(solo, "Built alone", stage="todo")
        solo_r = ticket(solo, "In review alone")
        ck("Solo is ready to start before anyone starts it",
           any(i["id"].endswith(solo) for i in factory_waiting.ready_to_start(store, None, now_utc())),
           [i["id"] for i in factory_waiting.ready_to_start(store, None, now_utc())])
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{solo}/session", json={})
        ck("starting a build in one session writes the hand-over row, the session's",
           r.status_code == 200 and (r.json()["handover"] or {}).get("handed_to") == "session", r.text)
        ck("a crew's hand-over is the crew's", store.get_handover(crew_p)["handed_to"] == "crew")
        ck("Solo is no longer ready to start: either kind of hand-over started it",
           not any(i["id"].endswith(solo) for i in factory_waiting.ready_to_start(store, None, now_utc())))
        ck("the crew's open hand-overs leave the session's out",
           solo not in store.handed_over_projects(finished=False) and crew_p in store.handed_over_projects(finished=False)
           and solo in store.handed_over_projects(to=None))
        cl = await crew_list()
        ck("the crew's project list leaves it out, under projects and releasing",
           [p["id"] for p in cl["projects"]] == [crew_p] and cl["releasing"] == [], cl)
        wk = await work()
        ck("the crew's work list leaves it out", [x["ticket"] for x in wk["ready"]] == ["T1"]
           and all(x["project"] == "Crewed" for x in wk["ready"] + wk["in_progress"]), wk["ready"])
        g = merge_queue._gather(store)
        ck("and the merge queue does not take it", solo not in g["projects"] and crew_p in g["projects"],
           sorted(g["projects"]))
        ck("crew_has says the same", not factory_waiting.crew_has(store, store.get_project(solo))
           and factory_waiting.crew_has(store, store.get_project(crew_p)))
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{solo}/handover", json={"repos": [{"path": "/w/solo", "name": "acme/solo"}]})
        ck("handing it to the crew later makes it the crew's", r.status_code == 200
           and store.get_handover(solo)["handed_to"] == "crew" and solo in [p["id"] for p in (await crew_list())["projects"]],
           r.text[:300])
        store.take_over(solo, "back to me", None, now_utc())
        store.release_takeover(solo, now_utc())
        cl = await crew_list()
        ck("taken back and released, it is off the crew's lists again", solo not in [p["id"] for p in cl["projects"]]
           and solo not in [p["id"] for p in cl["releasing"]], cl)

        print("== the bounce state, kept by the writes that bounce and pass (TR-1847) ==")
        up = project("Bouncy")
        t = ticket(up, "Keeps coming back")
        label = factory_mod.label(store.get_ticket(up, t))
        await review(up, t, "changes", "Fix the parser")
        ck("a review asking for changes is a bounce, its blocking finding the reason",
           store.bounce_of(t) == {"count": 1, "reason": "Fix the parser", "step": 0}, store.bounce_of(t))
        await review(up, t, "block", "Do not touch payments")
        ck("a review that blocks is one too", store.bounce_of(t) == {"count": 2, "reason": "Do not touch payments", "step": 0},
           store.bounce_of(t))
        ck("two bounces: not bouncing yet", (await work())["bouncing"] == [])
        await send_back(up, t, "Conflicts with main in a.py")
        ck("the queue sending it back is the third: step 3, its reason kept",
           store.bounce_of(t) == {"count": 3, "reason": "Conflicts with main in a.py", "step": 3}, store.bounce_of(t))
        ck("step 3 writes its ladder row at once, and no desk question", ladder_rows(t) == ["3"] and asked(up) == [],
           (ladder_rows(t), asked(up)))
        statements.clear()
        wk = await work()
        seen = [" ".join(s.split()) for s in statements]
        ck("my_work lists it as bouncing from the ticket rows",
           wk["bouncing"] == [{"project": "Bouncy", "ticket": label, "title": "Keeps coming back", "holder": "",
                               "stage": "changes", "count": 3, "ladder": 3, "reason": "Conflicts with main in a.py"}],
           wk["bouncing"])
        ck("with no ticket history and no review read",
           not [s for s in seen if re.search(r"\b(FROM|JOIN) \"?(ticket_history|reviews|review_findings)\b", s, re.I)],
           [s[:120] for s in seen if "history" in s or "review" in s])
        await review(up, t, "changes", "Still wrong")
        await send_back(up, t, "CI is failing on abc1234: lint", kind="ci_failure")
        d = asked(up)
        ck("the fifth bounce: step 5, its row, and the one desk question",
           store.bounce_of(t)["step"] == 5 and store.bounce_of(t)["count"] == 5 and ladder_rows(t) == ["3", "5"]
           and len(d) == 1 and d[0]["question"] == f"{label} has come back 5 times: CI is failing on abc1234: lint. What should happen?",
           (store.bounce_of(t), ladder_rows(t), d))
        ck("my_work says step 5", [(b["count"], b["ladder"]) for b in (await work())["bouncing"]] == [(5, 5)])
        await review(up, t, "pass")
        ck("a pass clears it: no count, no reason, step 0", store.bounce_of(t) == NONE, store.bounce_of(t))
        ck("the ticket leaves bouncing at once", (await work())["bouncing"] == [])
        gone = asked(up, "withdrawn")
        ck("the step-5 question, still unanswered, is withdrawn by the pass",
           asked(up) == [] and len(gone) == 1 and gone[0]["reason"] == merge_queue.PASSED, gone)
        await review(up, t, "changes", "Broke it again")
        ck("a later bounce counts from 1", store.bounce_of(t) == {"count": 1, "reason": "Broke it again", "step": 0},
           store.bounce_of(t))
        async with mk() as cx:
            r = await cx.get(f"/api/projects/{up}/tickets/{t}")
        ck("the ticket's own answer carries none of it", r.status_code == 200
           and not {"bounce_count", "bounce_reason", "ladder_step"} & set(r.json().get("ticket", r.json())), sorted(r.json()))

        print("== my_work reads only the person's own rows (TR-1847) ==")
        other = store.create_person("Kiran", email="kiran@example.com")
        led = project("Led")
        store.set_project_lead(led, "local")
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{led}/milestones", json={"name": "Shipped"})
            ms_a = r.json()["id"]
            r = await cx.post(f"/api/projects/{led}/milestones", json={"name": "Also shipped"})
            ms_b = r.json()["id"]
        a1 = ticket(led, "Done in A", stage="todo", milestone=ms_a)
        b1 = ticket(led, "Done in B", stage="todo", milestone=ms_b)
        store.update_ticket(a1, stage="merged", status="done")
        store.update_ticket(b1, stage="merged", status="done")
        theirs = ticket(led, "Kiran's own", stage="todo", assignee_person_id=other["id"])
        wk = await work()
        row = next(x for x in wk["led_projects"] if x["project"] == "Led")
        ck("both done milestones wait for their checks", row["milestones_ready_to_check"] == ["Shipped", "Also shipped"], row)
        ck("a ticket assigned to someone else is not the person's", "Kiran's own" not in [x["title"] for x in wk["ready"]])
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{led}/milestones/{ms_a}/accept", json={"words": "fine as it is"})
        wk = await work()
        row = next(x for x in wk["led_projects"] if x["project"] == "Led")
        ck("an accepted milestone leaves milestones_ready_to_check",
           row["milestones_ready_to_check"] == ["Also shipped"], (r.status_code, r.text[:200], row))
        statements.clear()
        await work()
        seen = [" ".join(s.split()) for s in statements]
        # the ready-to-finish read (TR-1949) asks whether a led project has an open ticket outside a
        # milestone, in a NOT EXISTS: no ticket row comes back from it
        loose = [s for s in seen if "AS loose_open" in s]
        tk = [s for s in seen if re.search(r"\bFROM tickets\b", s) and s not in loose]
        ck("the tickets are read in at most two statements: the person's open ones, then what they depend on",
           1 <= len(tk) <= 2 and "assignee_person_id" in tk[0], tk)
        ck("the led milestones and ready_to_finish are one statement, its tickets only in an EXISTS",
           len(loose) == 1 and "EXISTS (SELECT tickets.id FROM tickets" in loose[0], loose)
        ck("no ticket history, review, every desk item or every spec question is read",
           not [s for s in seen if re.search(r"\b(FROM|JOIN) \"?(ticket_history|reviews|review_findings)\b", s)]
           and all("desk_items.state =" in s for s in seen if re.search(r"\bFROM desk_items\b", s))
           and all("spec_questions.state =" in s for s in seen if re.search(r"\bFROM spec_questions\b", s)),
           [s[:160] for s in seen if "desk_items" in s or "spec_questions" in s or "history" in s])
        # TR-1949: the led projects' milestones come with their acceptance in one statement, the done
        # ones to check and ready_to_finish worked out from them. Only the shape is checked here: the
        # accept above queues a milestone summary whose own read of the milestone can land in this
        # window, and the round-trip test (strict read scope) already holds my_work to one milestones read
        ms_reads = [s for s in seen if re.search(r"\bFROM milestones\b", s)]
        ck("and no milestone's tickets are walked: the led milestones come with their acceptance",
           "LEFT OUTER JOIN milestone_acceptances" in (loose or [""])[0]
           and not [x for x in ms_reads if re.search(r"JOIN tickets\b", x)], [x[:160] for x in ms_reads])

        print("== /api/crew/projects reads no ticket unless asked for progress (TR-1846) ==")
        statements.clear()
        cl = await crew_list()
        ck("without progress no statement reads the tickets",
           not [s for s in statements if re.search(r"\bFROM tickets\b", s)], [s[:160] for s in statements if "tickets" in s])
        ck("and the answer has no progress", all("tickets_done" not in p for p in cl["projects"]), cl["projects"][:1])
        statements.clear()
        cl = await crew_list(progress=True)
        counted = [s for s in statements if re.search(r"\bFROM tickets\b", s)]
        ck("with progress, one count of the tickets, grouped", len(counted) == 1 and "GROUP BY" in counted[0]
           and "count(" in counted[0].lower(), counted)
        led_row = next(p for p in cl["projects"] if p["id"] == led)
        ck("counts every ticket of the project, done ones included",
           (led_row["tickets_done"], led_row["tickets_total"]) == (2, 3) and led_row["milestone"] is None, led_row)
        bouncy = next(p for p in cl["projects"] if p["id"] == up)
        ck("a project with no milestone has no milestone it is on",
           (bouncy["tickets_done"], bouncy["tickets_total"], bouncy["milestone"]) == (0, 1, None), bouncy)
        ck("and the session's project is not there either", solo not in [p["id"] for p in cl["projects"]])
        _ = (crew_t, solo_t, solo_r, theirs)

    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


if __name__ == "__main__":
    asyncio.run(main())
