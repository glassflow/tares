# Tares enterprise licence, see ee/LICENSE
"""A person is asked when CodeRabbit does not decide in time (TR-1973, tares/review_wait.py).

The project's wait (30 minutes, or its own setting) runs from the first read that finds the pull request
ready for a review: open, not a draft, its ticket in review. One desk item per commit, never early, kept
across restarts and concurrent refreshes, withdrawn when the wait is over. It never lets a pull request
merge, whatever a person answers.

The real adapter, store, pull request refresh, merge queue and HTTP routes; a fake GitHub and a controlled
clock. A restart closes the store and opens it again from its files.

Run: .venv/bin/python ee/tests/test_coderabbit_timeout.py
"""
import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="tares-coderabbit-timeout-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "cell")
os.environ["TARES_AUTH_TOKEN"] = "root-token"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx  # noqa: E402

from tares import factory, factory_api, factory_github, licence, merge_queue, review_wait  # noqa: E402
from tares.integrations import hooks, registry  # noqa: E402
from tares.store import Store  # noqa: E402
from tares_ee.integrations import coderabbit as cr  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── the clock, in minutes ────────────────────────────────────────────────────
T0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
CLOCK = {"m": 0.0}


def now():
    return T0 + timedelta(minutes=CLOCK["m"])


for _name, _mod in list(sys.modules.items()):
    if _name.startswith("tares") and hasattr(_mod, "now_utc"):
        _mod.now_utc = now

# ── the fake GitHub ──────────────────────────────────────────────────────────
PRS = {}            # repo -> {head, state, merged, draft, reviews, checks, answer}; answer: a status for its reviews
ASKED = []          # every merge call
SLOW = {}           # repo -> an Event the next read of the reviews waits for, with the answer it already has
IDS = iter(range(7001, 8000))
HEADS = iter(f"{n:x}".ljust(40, "0") for n in range(0xd00, 0xf00))


def check(head, conclusion="success", title="Finished", status="completed"):
    return {"id": next(IDS), "name": cr.CHECK_NAME, "status": status, "head_sha": head,
            "started_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "conclusion": conclusion if status == "completed" else None,
            "app": {"id": cr.APP_ID}, "output": {"title": title}}


async def handler(req: httpx.Request):
    p, method = req.url.path.strip("/").split("/"), req.method
    if len(p) < 4 or p[0] != "repos" or f"{p[1]}/{p[2]}" not in PRS:
        return httpx.Response(404, json={})
    repo, what = f"{p[1]}/{p[2]}", p[3]
    pr = PRS[repo]
    if what == "pulls" and method == "PUT" and p[-1] == "merge":
        ASKED.append((repo, CLOCK["m"]))
        pr.update(merged=True, state="closed")
        return httpx.Response(200, json={"merged": True, "sha": "c" * 40})
    if what == "pulls" and p[-1] == "reviews":
        got = httpx.Response(pr["answer"], json={}) if pr["answer"] else httpx.Response(200, json=list(pr["reviews"]))
        if repo in SLOW:
            await SLOW.pop(repo).wait()
        return got
    if what == "pulls" and p[-1] in ("files", "comments"):
        return httpx.Response(200, json=[])
    if what == "pulls" and len(p) == 5:
        return httpx.Response(200, json={
            "number": 1, "title": "PR", "state": pr["state"], "merged": pr["merged"], "draft": pr["draft"],
            "html_url": f"https://github.com/{repo}/pull/1",
            "head": {"sha": pr["head"], "ref": "factory/T1", "repo": {"full_name": repo}},
            "base": {"ref": "main", "repo": {"full_name": repo}}, "mergeable": True, "mergeable_state": "clean"})
    if what == "compare":
        return httpx.Response(200, json={"behind_by": 0, "ahead_by": 1, "files": []})
    if what == "git":
        return httpx.Response(204)
    if what == "commits" and p[-1] == "status":
        return httpx.Response(200, json={"statuses": []})
    if what == "commits" and p[-1] == "check-runs":
        runs = [{"id": 1, "name": "build", "status": "completed", "conclusion": "success", "head_sha": p[4]}]
        runs += [{**r, "pull_requests": [{"number": 1, "url": f"https://api.github.com/repos/{repo}/pulls/1"}]}
                 for r in pr["checks"] if r["head_sha"] == p[4]]
        if "check_name" in req.url.params:
            runs = runs[1:]
        return httpx.Response(200, json={"total_count": len(runs), "check_runs": runs})
    return httpx.Response(404, json={})


factory_github._transport = httpx.MockTransport(handler)


async def rails(stage, project, payload, ticket=""):
    return []


hooks.run = rails


def decide(repo, state="APPROVED"):
    """CodeRabbit finishes its check on the head and submits a review."""
    pr = PRS[repo]
    pr["checks"] = [check(pr["head"])]
    pr["reviews"].append({"id": next(IDS), "state": state, "commit_id": pr["head"], "body": "",
                          "user": {"id": cr.BOT_USER_ID, "login": "coderabbitai[bot]", "type": "Bot"},
                          "submitted_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "html_url": "https://x/1"})


class Cell:
    def __init__(self):
        self.path = os.path.join(_TMP, "cell")
        self.store = Store(self.path)

    def restart(self):
        self.store.close()
        registry.load(refresh=True)
        self.store = Store(self.path)


def ticket(cell, name, gate="coderabbit", settings=None, draft=False):
    """A ticket in review with pull request 1 of its own repo, on which CodeRabbit has done nothing."""
    s, uid, repo, head = cell.store, f"uc_{name}", f"acme/{name}", next(HEADS)
    s.create_project(uid, name, goal="A project for the test")
    s.set_project_kind(uid, "software_factory")
    s.set_handover(uid, [{"path": "/w/a", "name": name}], "L4-ship", None, now(), person_id=PERSON["id"])
    s.set_project_choice(uid, "ci", "github", {}, by="test")
    s.set_project_choice(uid, "review", gate, settings or {}, by="test")
    tid = s.create_ticket(uid, "tares", "Work", repo=repo)
    PRS[repo] = {"head": head, "state": "open", "merged": False, "draft": draft, "reviews": [], "checks": [],
                 "answer": 0}
    s.update_ticket(tid, stage="review", pr={"url": f"https://github.com/{repo}/pull/1", "number": 1, "repo": repo,
                                             "head": head})
    CLOCK["m"] = 0
    return uid, tid, repo


async def refresh(cell, uid, tid):
    s = cell.store
    t = s.get_ticket(uid, tid)
    await factory_api._refresh_one(s, uid, {**t, "pr": {**t["pr"], "checked_at": None}}, asyncio.Semaphore(4),
                                   factory_api.outside_gate(s, uid), s.last_reviews([tid]).get(tid))


async def at(cell, minute, uid, tid):
    """One pass of the pull request sync at `minute`: the refresh, the waits, the merge queue."""
    CLOCK["m"] = minute
    await refresh(cell, uid, tid)
    review_wait.tick(cell.store)
    await merge_queue.tick(cell.store)


def items(cell, uid):
    """Every desk item Tares filed for a review wait of the project, open or closed, oldest first."""
    return sorted((d for d in cell.store.list_desk(None, uid) if d["asked_by"] == review_wait.ASKER),
                  key=lambda d: d["number"])


def states(cell, uid):
    return [d["state"] for d in items(cell, uid)]


def began(cell, tid):
    row = cell.store.review_wait(tid)
    return None if row is None or row["ended_at"] else (row["started_at"] - T0).total_seconds() / 60


async def main(cell):
    print("== never early, once, across polls, concurrent refreshes and restarts ==")
    uid, tid, repo = ticket(cell, "slow")
    head = PRS[repo]["head"]
    for m in (0, 2, 10, 29, 29.99):
        await at(cell, m, uid, tid)
    ck("no item before 30 minutes", items(cell, uid) == [] and began(cell, tid) == 0, (items(cell, uid), began(cell, tid)))
    cell.restart()
    await at(cell, 29.995, uid, tid)
    ck("a restart neither starts the wait again nor ends it", items(cell, uid) == [] and began(cell, tid) == 0)
    CLOCK["m"] = 30
    await asyncio.gather(*(refresh(cell, uid, tid) for _ in range(6)))
    ck("at 30 minutes six refreshes at once ask one question", states(cell, uid) == ["open"], items(cell, uid))
    d = items(cell, uid)[0]
    ck("it names the pull request, the commit and the cause, and the person", d["question"] ==
       f"CodeRabbit has not decided on pull request #1 at {head[:7]}" and f"{repo}#1 has waited 30 minutes" in d["context"]
       and "CodeRabbit has not reported on this commit" in d["context"] and d["to_person_id"] == PERSON["id"]
       and d["blocking"] and d["tickets"] == [factory.label(cell.store.get_ticket(uid, tid))], d)
    ck("and says what to do, and that an answer does not merge", "Open the pull request on GitHub" in d["recommendation"]
       and "An answer here does not merge the pull request" in d["context"], d)
    for m in (31, 60, 200):
        await at(cell, m, uid, tid)
        cell.restart()
    ck("later polls and restarts add none", states(cell, uid) == ["open"])
    ck("nothing merged", ASKED == [], ASKED)

    print("== answering it, and the gate ==")
    cell.store.add_decision(uid, d["id"], d["question"], "Yes, merge it", "Yes, merge", False, "project", False, None,
                            False, d["tickets"], now(), person_id=PERSON["id"])
    cell.store.close_desk_item(d["id"], "answered", None, now())
    for m in (201, 260, 400):
        await at(cell, m, uid, tid)
    ans = await merge_queue.merge_ready(cell.store, f"{repo}#1")
    ck("a person's yes merges nothing and the gate still holds", ASKED == [] and not ans["ready"]
       and any("is not reviewed yet" in r for r in ans["reasons"]), (ASKED, ans["reasons"]))
    ck("and the answered question is not asked again on this commit", states(cell, uid) == ["answered"])

    print("== a verdict after the warning ==")
    uid, tid, repo = ticket(cell, "late")
    await at(cell, 0, uid, tid)
    await at(cell, 31, uid, tid)
    ck("asked", states(cell, uid) == ["open"])
    CLOCK["m"] = 40
    decide(repo)
    await at(cell, 40, uid, tid)
    ck("the approval withdraws it", states(cell, uid) == ["withdrawn"] and began(cell, tid) is None
       and items(cell, uid)[0]["reason"] == "CodeRabbit decided on the commit", items(cell, uid))
    ck("the time already waited does not count for the 60 seconds", ASKED == [])
    await at(cell, 40.9, uid, tid)
    ck("nothing merges before the approval stood for 60 seconds", ASKED == [])
    await at(cell, 41, uid, tid)
    ck("then the merge queue merges, once", ASKED == [(repo, 41)], ASKED)
    ASKED.clear()

    uid, tid, repo = ticket(cell, "asks")
    await at(cell, 0, uid, tid)
    await at(cell, 31, uid, tid)
    CLOCK["m"] = 40
    decide(repo, "CHANGES_REQUESTED")
    await at(cell, 40, uid, tid)
    ck("so does a request for changes, and the ticket goes back to the builder", states(cell, uid) == ["withdrawn"]
       and cell.store.get_ticket(uid, tid)["stage"] == "changes")
    await at(cell, 200, uid, tid)
    ck("a commit with a verdict is not waited for", states(cell, uid) == ["withdrawn"] and began(cell, tid) is None)
    PRS[repo].update(head=next(HEADS))
    await at(cell, 210, uid, tid)
    await at(cell, 239, uid, tid)
    ck("the builder's next commit has a wait of its own", began(cell, tid) == 210 and states(cell, uid) == ["withdrawn"])
    await at(cell, 240, uid, tid)
    ck("and a question of its own", states(cell, uid) == ["withdrawn", "open"]
       and PRS[repo]["head"][:7] in items(cell, uid)[1]["question"], items(cell, uid))

    print("== the merge queue sees the verdict first ==")
    uid, tid, repo = ticket(cell, "direct")
    await at(cell, 0, uid, tid)
    await at(cell, 31, uid, tid)
    decide(repo)
    await merge_queue.merge_ready(cell.store, f"{repo}#1")
    ck("its own read withdraws the question too", states(cell, uid) == ["withdrawn"], items(cell, uid))

    print("== a dismissed verdict ==")
    uid, tid, repo = ticket(cell, "taken")
    await at(cell, 0, uid, tid)
    await at(cell, 30, uid, tid)
    first = items(cell, uid)[0]["id"]
    decide(repo)
    CLOCK["m"] = 30.5
    await refresh(cell, uid, tid)
    PRS[repo]["reviews"][-1]["state"] = "DISMISSED"
    for m in (31, 33, 62):
        await at(cell, m, uid, tid)
    ck("the wait starts again from the first read after it", began(cell, tid) == 33 and states(cell, uid) == ["withdrawn"],
       (began(cell, tid), states(cell, uid)))
    await at(cell, 63, uid, tid)
    got = items(cell, uid)
    ck("the commit's one question opens again, with the new cause", [x["id"] for x in got] == [first]
       and got[0]["state"] == "open" and "was dismissed" in got[0]["context"] and got[0]["closed_at"] is None, got)
    ck("nothing merged", not any(r == repo for r, _ in ASKED), ASKED)

    print("== drafts ==")
    uid, tid, repo = ticket(cell, "draft", draft=True)
    for m in (0, 31, 90):
        await at(cell, m, uid, tid)
    ck("a draft is not waited for, however old", items(cell, uid) == [] and began(cell, tid) is None)
    cell.restart()
    PRS[repo]["draft"] = False
    await at(cell, 95, uid, tid)
    ck("made ready after 95 minutes, with a restart between: no question", items(cell, uid) == [] and began(cell, tid) == 95)
    cell.restart()
    await at(cell, 124, uid, tid)
    ck("none before 30 minutes of being ready", items(cell, uid) == [])
    await at(cell, 125, uid, tid)
    ck("one at 30 minutes of being ready", states(cell, uid) == ["open"])
    PRS[repo]["draft"] = True
    await at(cell, 130, uid, tid)
    ck("a draft again: withdrawn", states(cell, uid) == ["withdrawn"] and began(cell, tid) is None)

    uid, tid, repo = ticket(cell, "draft-skipped", draft=True)
    PRS[repo]["checks"] = [check(PRS[repo]["head"], "skipped", "Review skipped")]     # what it does on a draft
    for m in (0, 31):
        await at(cell, m, uid, tid)
    ck("nor is a draft CodeRabbit skipped", items(cell, uid) == [] and began(cell, tid) is None, items(cell, uid))

    print("== a question someone closed ==")
    uid, tid, repo = ticket(cell, "put-away")
    await at(cell, 0, uid, tid)
    await at(cell, 30, uid, tid)
    cell.store.close_desk_item(items(cell, uid)[0]["id"], "withdrawn", "I am on it", now())
    for m in (32, 90):
        await at(cell, m, uid, tid)
    ck("stays closed while the same wait goes on", states(cell, uid) == ["withdrawn"] and began(cell, tid) == 0)

    for m, draft in ((92, True), (94, False), (124, False), (160, False)):
        PRS[repo]["draft"] = draft
        await at(cell, m, uid, tid)
    ck("and in a later wait on the same commit", states(cell, uid) == ["withdrawn"] and began(cell, tid) == 94
       and items(cell, uid)[0]["reason"] == "I am on it", items(cell, uid))

    print("== two tickets with the same pull request ==")
    uid, tid, repo = ticket(cell, "shared")
    two = cell.store.create_ticket(uid, "tares", "The other half", repo=repo)
    cell.store.update_ticket(two, stage="review", pr=dict(cell.store.get_ticket(uid, tid)["pr"]))
    for m in (0, 30, 40):
        await at(cell, m, uid, tid)
        await at(cell, m, uid, two)
    ck("one question for the commit", states(cell, uid) == ["open"] and began(cell, two) == 0, items(cell, uid))
    cell.store.update_ticket(tid, stage="doing")
    await at(cell, 42, uid, two)
    await at(cell, 44, uid, two)
    ck("when its ticket leaves review the other one asks", states(cell, uid) == ["withdrawn", "open"], items(cell, uid))

    print("== the reviewer's setting cannot be read once ==")
    uid, tid, repo = ticket(cell, "unread-choice")
    await at(cell, 0, uid, tid)
    await at(cell, 30, uid, tid)
    real = cell.store.get_project_choice
    cell.store.get_project_choice = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("busy"))
    review_wait.tick(cell.store)
    cell.store.get_project_choice = real
    await at(cell, 32, uid, tid)
    ck("the wait and its question stay", states(cell, uid) == ["open"] and began(cell, tid) == 0,
       (states(cell, uid), began(cell, tid)))

    print("== the end of a wait ==")
    for name, change, why in (
            ("closed", lambda s, u, t, r: PRS[r].update(state="closed"), "the pull request is closed"),
            ("merged", lambda s, u, t, r: PRS[r].update(state="closed", merged=True), "the pull request is merged"),
            ("switched", lambda s, u, t, r: s.set_project_choice(u, "review", "tares", {}, by="test"),
             "the project has another reviewer"),
            ("moved", lambda s, u, t, r: s.update_ticket(t, stage="doing"), "the ticket is not in review")):
        uid, tid, repo = ticket(cell, name)
        await at(cell, 0, uid, tid)
        await at(cell, 30, uid, tid)
        was = states(cell, uid)
        change(cell.store, uid, tid, repo)
        await at(cell, 32, uid, tid)
        got = items(cell, uid)
        ck(f"{name}: the question is withdrawn and says why", was == ["open"] and [x["state"] for x in got] == ["withdrawn"]
           and got[0]["reason"] == why and began(cell, tid) is None, got)
    uid, tid = "uc_switched", next(t["id"] for t in cell.store.list_tickets("uc_switched"))
    cell.store.set_project_choice(uid, "review", "coderabbit", {}, by="test")
    await at(cell, 100, uid, tid)
    await at(cell, 129, uid, tid)
    ck("back to CodeRabbit on the same commit: a wait from then", began(cell, tid) == 100
       and states(cell, uid) == ["withdrawn"], (began(cell, tid), states(cell, uid)))
    await at(cell, 130, uid, tid)
    ck("and still one question for the commit", states(cell, uid) == ["open"])
    uid, tid, repo = ticket(cell, "pushed")
    await at(cell, 0, uid, tid)
    await at(cell, 30, uid, tid)
    old = PRS[repo]["head"]
    PRS[repo]["head"] = next(HEADS)
    await at(cell, 32, uid, tid)
    ck("a new commit withdraws the old commit's question", states(cell, uid) == ["withdrawn"]
       and old[:7] in items(cell, uid)[0]["question"] and items(cell, uid)[0]["reason"] == "the pull request has a new commit"
       and began(cell, tid) == 32, items(cell, uid))

    print("== an older answer that comes last ==")
    uid, tid, repo = ticket(cell, "overtaken")
    await at(cell, 0, uid, tid)
    CLOCK["m"] = 30
    SLOW[repo] = gate = asyncio.Event()
    slow = asyncio.create_task(refresh(cell, uid, tid))
    while repo in SLOW:
        await asyncio.sleep(0.01)
    decide(repo)
    await refresh(cell, uid, tid)
    gate.set()
    await slow
    ck("asks nothing: the verdict had come", items(cell, uid) == [] and began(cell, tid) is None, items(cell, uid))

    print("== what holds it up: slow, skipped, denied, not read ==")
    said = {}
    for name, setup, kind, words, do in (
            ("running", lambda pr: pr.update(checks=[check(pr["head"], status="in_progress", title="Review in progress")]),
             "slow", "Waiting for CodeRabbit. CodeRabbit is reviewing this commit", "Open the pull request on GitHub"),
            ("skipped", lambda pr: pr.update(checks=[check(pr["head"], "skipped", "Review skipped")]),
             "skipped", "CodeRabbit has not decided. CodeRabbit skipped this commit", "Ask CodeRabbit for a new review"),
            ("limited", lambda pr: pr.update(checks=[check(pr["head"], "neutral", "Review rate limited")]),
             "skipped", "review limit stopped the review", "Ask CodeRabbit for a new review"),
            ("denied", lambda pr: pr.update(answer=403), "denied", "Tares has no access to CodeRabbit's review",
             "Settings, GitHub"),
            ("outage", lambda pr: pr.update(answer=502), "unreadable", "CodeRabbit's review could not be read. GitHub "
             "answered HTTP 502", "Tares keeps reading")):
        uid, tid, repo = ticket(cell, f"why-{name}")
        setup(PRS[repo])
        for m in (0, 15, 30, 45):
            await at(cell, m, uid, tid)
        got = items(cell, uid)
        t = cell.store.get_ticket(uid, tid)
        shown = factory_api.review_wait_of(cell.store, uid, t) or {}
        said[name] = shown.get("lead")
        ck(f"{name}: one question with its cause and what to do", [x["state"] for x in got] == ["open"]
           and words in got[0]["context"] and do in got[0]["recommendation"], got)
        ck(f"{name}: the ticket says the same", shown.get("kind") == kind and words in shown["text"]
           and shown["desk_item"] == got[0]["id"], shown)
    ck("the four read differently", len({said[n] for n in ("running", "skipped", "denied", "outage")}) == 4, said)
    PRS[repo].update(answer=403)
    await at(cell, 50, uid, tid)
    got = items(cell, uid)
    ck("another cause changes the question's words and adds none", [x["state"] for x in got] == ["open"]
       and "has no access" in got[0]["context"] and "Settings, GitHub" in got[0]["recommendation"], got)
    PRS[repo].update(answer=0)
    decide(repo)
    await at(cell, 55, uid, tid)
    ck("the outage over and approved: withdrawn", states(cell, uid) == ["withdrawn"])
    ASKED.clear()

    print("== the project's own wait ==")
    uid, tid, repo = ticket(cell, "own", settings={"wait_minutes": "60"})
    for m in (0, 30, 59):
        await at(cell, m, uid, tid)
    ck("60 minutes: nothing at 30 or 59", items(cell, uid) == [])
    await at(cell, 60, uid, tid)
    ck("asked at 60, and it says 60", states(cell, uid) == ["open"] and "waited 60 minutes" in items(cell, uid)[0]["context"])
    uid, tid, repo = ticket(cell, "crew", gate="tares")
    for m in (0, 31, 300):
        await at(cell, m, uid, tid)
    ck("a project with the Tares reviewer has no wait", cell.store.review_wait(tid) is None and items(cell, uid) == [])

    print("== cut short ==")
    uid, tid, repo = ticket(cell, "crash")
    await at(cell, 0, uid, tid)
    CLOCK["m"] = 30
    real, cell.store.get_desk_item = cell.store.get_desk_item, lambda *a: (_ for _ in ()).throw(RuntimeError("cut"))
    await refresh(cell, uid, tid)        # the question is written, the process stops right after
    cell.store.get_desk_item = real
    cell.restart()
    await at(cell, 31, uid, tid)
    await at(cell, 32, uid, tid)
    ck("a stop right after the question was filed asks no second one", states(cell, uid) == ["open"], items(cell, uid))

    ck("only the approved pull requests merged", {r for r, _ in ASKED} <= {"acme/direct", "acme/why-outage"}, ASKED)

    print("== the pages, over HTTP ==")
    cell.store.close()
    from tares.daemon import make_app
    app = make_app()
    cell.store = app.state.store
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t",
            headers={"Authorization": "Bearer root-token"}) as cx:
        for name, lead in (("running", "Waiting for CodeRabbit"), ("skipped", "CodeRabbit has not decided"),
                           ("denied", "Tares has no access to CodeRabbit's review")):
            uid = f"uc_why-{name}"
            t = cell.store.list_tickets(uid)[0]
            ref = factory.label(t)
            page = (await cx.get(f"/api/factory/projects/{uid}/tickets/{ref}")).json()
            ck(f"{name}: the ticket page says it", lead in ((page.get("review_wait") or {}).get("text") or ""), page)
            rows = (await cx.get("/api/factory/reviews", params={"project": uid})).json()
            row = [r for k in ("waiting_for_you", "waiting_for_others", "with_the_crew", "nobody_on_it") for r in rows[k]]
            ck(f"{name}: so does the Reviews page", len(row) == 1 and lead in (row[0]["why"] or ""), row)

        print("== a station blocks the ticket while the question is open ==")
        uid, tid, repo = ticket(cell, "stuck")
        await at(cell, 0, uid, tid)
        await at(cell, 30, uid, tid)
        was, ref = states(cell, uid), factory.label(cell.store.get_ticket(uid, tid))
        r = await cx.post(f"/api/projects/{uid}/tickets/{ref}/stage",
                          json={"stage": "blocked", "reason": "Needs the production key"})
        await at(cell, 32, uid, tid)
        still = cell.store.list_desk("open", uid)
        ck("its reason is asked, and only that is left on the desk", was == ["open"] and r.status_code == 200
           and len(still) == 1 and "Needs the production key" in still[0]["question"], (r.text[:200], still))


licensed.install_test_root()
os.environ["TARES_LICENSE"] = licensed.test_licence()
licence._cache = ("x", 0.0, licence.state(os.environ["TARES_LICENSE"], 1, source="env"))
registry.load(refresh=True)
cell = Cell()
PERSON = cell.store.create_person("Priya", email="priya@example.com")
cell.store.upsert_github_credential("main", "tok-main")
cell.store.set_choice("ci", "github", {}, "test", default=False)
cell.store.set_choice("review", "coderabbit", {}, "test", default=False)


asyncio.run(main(cell))
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
