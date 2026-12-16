"""An outside review tool's verdict on a ticket and in the merge queue (TR-1971).

The tool can change its mind on the same commit, answer while a commit is pushed or another reviewer
is chosen, and be asked by several refreshes at once. What is checked: each review is recorded once,
a verdict taken back stops counting, nothing merges without an approval that stands on the very
commit, and an old approval never becomes one of the crew's reviewer.

One in-process cell with the real store, pull request refresh, merge queue and GitHub CI source.
GitHub is a stateful fake behind `factory_github._transport`; the tool is a review gate of its own.

Run: .venv/bin/python tests/test_outside_review.py
"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-outside-review-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = "root-token-outside-review"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"      # the daemon's own loop stays out of the way

import httpx
from sqlalchemy import select, update

from tares import factory, factory_api, factory_github, merge_queue
from tares.integrations import hooks, registry
from tares.integrations.review import GateUnreadable, ReviewGate
from tares.integrations.types import Verdict
from tares.screens.factory_reviews import review_rows
from tares.session_store.tables import pull_requests, reviews
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── the fake GitHub ──────────────────────────────────────────────────────────
PRS = {}            # repo -> {head, state, merged}; one pull request, number 1, per repo
MERGES = []         # (repo, sha), every merge GitHub made
REFUSED = []        # (repo, sha), every merge it refused because the head had moved
BEHIND = {}         # repo -> commits the base has that the head lacks
CI = {}             # head -> the conclusion of its check, success when not here
FILES = [{"filename": "a.py", "status": "modified", "patch": "@@ -1,3 +1,3 @@\n keep\n-old\n+new"}]


def handler(req: httpx.Request):
    p = req.url.path.strip("/").split("/")
    method = req.method
    if len(p) < 4 or p[0] != "repos":
        return httpx.Response(404, json={})
    repo = f"{p[1]}/{p[2]}"
    pr = PRS.get(repo)
    if p[3] == "pulls" and method == "GET" and len(p) == 5 and pr:
        return httpx.Response(200, json={
            "number": 1, "title": "PR", "state": pr["state"], "merged": pr["merged"],
            "draft": False, "html_url": f"https://github.com/{repo}/pull/1",
            "head": {"sha": pr["head"], "ref": "factory/T1", "repo": {"full_name": repo}},
            "base": {"ref": "main"}, "mergeable": True, "mergeable_state": "clean"})
    if p[3] == "pulls" and method == "GET" and p[-1] == "files":
        return httpx.Response(200, json=FILES)
    if p[3] == "pulls" and method == "PUT" and p[-1] == "update-branch":
        return httpx.Response(202, json={"message": "Updating pull request branch."})
    if p[3] == "pulls" and method == "PUT" and p[-1] == "merge":
        sha = json.loads(req.content or b"{}").get("sha")
        if sha != pr["head"]:
            REFUSED.append((repo, sha))
            return httpx.Response(409, json={"message": "Head branch was modified. Review and try the merge again."})
        MERGES.append((repo, sha))
        pr.update(merged=True, state="closed")
        return httpx.Response(200, json={"merged": True, "message": "merged"})
    if p[3] == "compare" and method == "GET":
        return httpx.Response(200, json={"behind_by": BEHIND.get(repo, 0), "ahead_by": 1, "files": FILES})
    if p[3] == "git" and method == "DELETE":
        return httpx.Response(204, json={})
    if p[3] == "commits" and p[-1] == "status":
        return httpx.Response(200, json={"statuses": []})
    if p[3] == "commits" and p[-1] == "check-runs":
        return httpx.Response(200, json={"check_runs": [
            {"name": "build", "status": "completed", "conclusion": CI.get(p[4], "success")}]})
    return httpx.Response(404, json={})


factory_github._transport = httpx.MockTransport(handler)


# ── the outside tool ─────────────────────────────────────────────────────────
class Rabbit(ReviewGate):
    name = "rabbit"
    title = "Rabbit"
    says = {}       # repo -> a Verdict, an Exception, or a function(pr) that gives one
    calls = []

    def __init__(self, store=None):
        pass

    async def verdict(self, pr):
        Rabbit.calls.append(pr.repo)
        await asyncio.sleep(0)
        got = Rabbit.says[pr.repo]
        got = got(pr) if callable(got) else got
        if isinstance(got, Exception):
            raise got
        return got


INSTALLED = {"on": True}
_real_get = registry.get
registry.get = lambda slot, name: ((Rabbit if INSTALLED["on"] else None) if (slot, name) == ("review", "rabbit")
                                   else _real_get(slot, name))


def approves(head, rid="1"):
    return Verdict("approved", head=head, by="Rabbit", summary="ok", review_id=rid, url=f"https://x/{rid}")


def asks(head, rid, *findings):
    return Verdict("changes", head=head, by="Rabbit", summary=f"{len(findings)} problems",
                   findings=list(findings), review_id=rid, url=f"https://x/{rid}")


def says_none(head, cause, words="nothing"):
    return Verdict("none", head=head, by="Rabbit", summary=words, cause=cause)


RAILS = {}          # repo -> a function called while the guardrails are read for the merge itself


def STATES(repo):
    return [r["state"] for r in CELL["store"].merge_queue_list(repo, "main")]


CELL = {}


async def rails(stage, project, payload, ticket=""):
    act = RAILS.get(payload.get("repo"))
    if act and "merging" in STATES(payload["repo"]):
        act()
    return []


hooks.run = rails


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = CELL["store"] = app.state.store
    store.upsert_github_credential("main", "tok-main")
    store.set_choice("ci", "github", {}, "test", default=False)    # a project may choose it
    person = store.create_person("Priya", email="priya@example.com")
    heads = iter(f"{n:x}".ljust(40, "0") for n in range(0xb00, 0xd00))

    def ticket(name, autonomy="L4-ship"):
        """A ticket in review with pull request 1 of its own repo; Rabbit reviews its project."""
        uid, repo, a = f"uc_{name}", f"acme/{name}", next(heads)
        store.create_project(uid, name, goal="A project for the test")
        store.set_project_kind(uid, "software_factory")
        store.set_handover(uid, [{"path": "/w/a", "name": name}], autonomy, None, now_utc(),
                           person_id=person["id"])
        store.set_project_choice(uid, "ci", "github", {}, by="test")
        store.set_project_choice(uid, "review", "rabbit", {}, by="test")
        tid = store.create_ticket(uid, "tares", "Work", repo=repo)
        PRS[repo] = {"head": a, "state": "open", "merged": False}
        store.update_ticket(tid, stage="review", pr={
            "url": f"https://github.com/{repo}/pull/1", "number": 1, "repo": repo, "head": a})
        Rabbit.says[repo] = says_none(a, "not_started")
        return uid, tid, repo, a

    async def look(uid, tid, times=1):
        """The pull request is read again, `times` at once."""
        async def one():
            t = store.get_ticket(uid, tid)
            t = {**t, "pr": {**t["pr"], "checked_at": None}}
            gate = factory_api.outside_gate(store, uid)
            await factory_api._refresh_one(store, uid, t, asyncio.Semaphore(8), gate,
                                           store.last_reviews([tid]).get(tid))
        await asyncio.gather(*(one() for _ in range(times)))
        return store.get_ticket(uid, tid)

    async def tick(n=1):
        for _ in range(n):
            await merge_queue.tick(store)

    def rounds(tid):
        return store.ticket_reviews(tid)

    def now_of(uid, tid):
        return factory_api.verdict_now(store.get_ticket(uid, tid), store.last_reviews([tid]).get(tid))

    def merged(repo):
        return [s for r, s in MERGES if r == repo]

    def open_(tid):
        return sorted(f["text"] for f in store.open_findings(tid))

    def stages(tid):
        return [(h["value"], h["by"]) for h in store.ticket_history(tid) if h["field"] == "stage"]

    def raw(table, *where):
        with store.sessions_db.read() as conn:
            return [dict(r._mapping) for r in conn.execute(select(table).where(*where))]

    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t",
            headers={"Authorization": "Bearer root-token-outside-review"}) as cx:
        print("== an approval, once, whoever asks ==")
        uid, tid, repo, a = ticket("once")
        Rabbit.says[repo] = approves(a, "11")
        await look(uid, tid, times=8)
        await look(uid, tid)
        got = rounds(tid)
        ck("eight refreshes at once and one more: one round", len(got) == 1, got)
        ck("it names the tool and the tool's own review", (got[0]["gate"], got[0]["source_id"], got[0]["source_url"],
                                                           got[0]["verdict"], got[0]["head"])
           == ("rabbit", "11", "https://x/11", "pass", a), got)
        ck("the store does not hold it under the word of the crew's own pass, so that a version without `gate` "
           "cannot take it for one", raw(reviews, reviews.c.ticket == tid)[0]["verdict"] == factory.OUTSIDE_PASS != "pass")
        ck("it counts", now_of(uid, tid)["current"])
        row = raw(pull_requests, pull_requests.c.ticket == tid)[0]
        ck("the pull request's row holds it", (row["review"], row["review_round_gate"], row["review_round_withdrawn"])
           == ("approved", "rabbit", None), row)

        print("== taken back on the same commit ==")
        Rabbit.says[repo] = says_none(a, "not_started")
        await look(uid, tid)
        ck("an answer that only says there is nothing yet takes nothing back", now_of(uid, tid)["current"])
        Rabbit.says[repo] = GateUnreadable("transient", "no answer")
        await look(uid, tid)
        ck("nor does a tool that cannot be read", now_of(uid, tid)["current"])
        Rabbit.says[repo] = says_none(a, "dismissed", "The review was dismissed")
        await look(uid, tid, times=4)
        got = rounds(tid)
        ck("the round stays, marked withdrawn", len(got) == 1 and got[0]["withdrawn_at"] and got[0]["verdict"] == "pass", got)
        v = now_of(uid, tid)
        ck("and no longer counts", not v["current"] and "Rabbit took its verdict back" in v["note"], v)
        ck("the ticket stays in review", store.get_ticket(uid, tid)["stage"] == "review")
        ck("the history says so once", [h["reason"] for h in store.ticket_history(tid) if h["field"] == "review"]
           == ["The review was dismissed"])
        ck("the Reviews page does not count it", not review_rows(store, set(), "x", uid)[0]["verdict"]["current"])
        ck("the project page says why", not store.project_pull_requests(uid)[0]["review_round_withdrawn"] is None)
        page = (await cx.get(f"/api/factory/projects/{uid}/tickets/{tid}")).json()
        ck("the ticket page shows the round as taken back, by the tool",
           [(r["verdict_text"], r["by"]) for r in page.get("reviews", [])] == [("taken back", "Rabbit")], page)
        await tick(2)
        ck("nothing merges", merged(repo) == [])
        Rabbit.says[repo] = approves(a, "12")
        await look(uid, tid, times=3)
        ck("a new approval is a new round, and counts", [(r["source_id"], bool(r["withdrawn_at"])) for r in rounds(tid)]
           == [("11", True), ("12", False)] and now_of(uid, tid)["current"], rounds(tid))
        await tick(3)
        ck("it merges the approved commit, once", merged(repo) == [a], MERGES)

        print("== changes asked, then approved on the same commit ==")
        uid, tid, repo, a = ticket("asked")
        Rabbit.says[repo] = asks(a, "21", "wrong total", "no test")
        await look(uid, tid, times=6)
        t = await look(uid, tid)
        ck("one round, its findings once, the ticket in changes", len(rounds(tid)) == 1 and t["stage"] == "changes"
           and open_(tid) == ["no test", "wrong total"], (rounds(tid), t["stage"]))
        ck("one move", stages(tid) == [("changes", "rabbit")], stages(tid))
        ck("one bounce", store.bounce_of(tid)["count"] == 1, store.bounce_of(tid))
        Rabbit.says[repo] = asks(a, "22", "also this")
        await look(uid, tid, times=3)
        ck("another review of the tool is another round with its own findings",
           len(rounds(tid)) == 2 and open_(tid) == ["also this", "no test", "wrong total"], rounds(tid))
        await tick()
        Rabbit.says[repo] = approves(a, "23")
        t = await look(uid, tid, times=3)
        ck("approved on the same commit: back in review, its findings fixed, the bounces cleared",
           t["stage"] == "review" and not t.get("stage_reason") and open_(tid) == [] and store.bounce_of(tid)["count"] == 0
           and stages(tid)[-1] == ("review", "rabbit"), (t["stage"], open_(tid), stages(tid)))
        await tick(3)
        ck("and it merges", merged(repo) == [a], merged(repo))

        print("== the ticket was in the queue when the tool asked for changes ==")
        uid, tid, repo, a = ticket("queued", "L3-review")
        Rabbit.says[repo] = approves(a, "31")
        await look(uid, tid)
        await tick()
        ck("it waits for a person", [r["state"] for r in store.merge_queue_list(repo, "main")] == ["waiting_approval"])
        Rabbit.says[repo] = asks(a, "32", "late finding")
        await look(uid, tid)
        await tick()
        ck("the row is sent back", [r["state"] for r in store.merge_queue_list(repo, "main")] == ["sent_back"])
        Rabbit.says[repo] = approves(a, "33")
        await look(uid, tid)
        await tick()
        ck("approved again on the same commit: it waits for a person again",
           [r["state"] for r in store.merge_queue_list(repo, "main")] == ["waiting_approval"],
           store.merge_queue_list(repo, "main"))

        print("== changes asked, then dismissed ==")
        uid, tid, repo, a = ticket("dropped")
        Rabbit.says[repo] = asks(a, "41", "x")
        await look(uid, tid)
        Rabbit.says[repo] = says_none(a, "dismissed", "The review was dismissed")
        t = await look(uid, tid)
        ck("back in review, with no verdict", t["stage"] == "review" and not now_of(uid, tid)["current"], t["stage"])
        await tick(2)
        ck("and nothing merges", merged(repo) == [])

        print("== a stage someone else set ==")
        uid, tid, repo, a = ticket("hands")
        Rabbit.says[repo] = asks(a, "51", "x")
        await look(uid, tid)
        store.update_ticket(tid, stage="review")
        store.add_ticket_history(tid, uid, "stage", "review", "look again", "builder-1", "builder", now_utc())
        t = await look(uid, tid)
        ck("a ticket its builder put back in review stays there, with no second round",
           t["stage"] == "review" and len(rounds(tid)) == 1, (t["stage"], len(rounds(tid))))
        await tick()
        ck("and does not merge while the tool still asks for changes", merged(repo) == [])
        store.update_ticket(tid, stage="changes")
        store.add_ticket_history(tid, uid, "stage", "changes", "by hand", "reviewer-1", "reviewer", now_utc())
        Rabbit.says[repo] = approves(a, "52")
        asked = len(Rabbit.calls)
        t = await look(uid, tid)
        ck("a ticket someone else sent to changes is not moved by the tool", t["stage"] == "changes"
           and len(Rabbit.calls) == asked, (t["stage"], stages(tid)))
        uid, tid, repo, a = ticket("cut")
        store.add_review(uid, tid, None, a, "changes", "x", "", "rabbit", [], {}, factory.finding_kind, now_utc(),
                         gate="rabbit", source_id="61")
        Rabbit.says[repo] = asks(a, "61", "x")
        t = await look(uid, tid)
        ck("a round whose move was cut short: the move is made, with no second round",
           t["stage"] == "changes" and len(rounds(tid)) == 1, (t["stage"], len(rounds(tid))))

        print("== a push while the tool is asked ==")
        uid, tid, repo, a = ticket("push")
        b = next(heads)

        def push(pr):
            PRS[repo]["head"] = b
            store.update_ticket(tid, pr={**store.get_ticket(uid, tid)["pr"], "head": b})
            return approves(pr.head, "71")
        Rabbit.says[repo] = push
        await look(uid, tid)
        ck("the verdict for the commit before is not recorded", rounds(tid) == [], rounds(tid))
        Rabbit.says[repo] = lambda pr: approves(pr.head, "72")
        await look(uid, tid)
        seen = {"n": 0}
        c = next(heads)

        def push_before_merge(pr):      # the last read before the merge call is the second of a tick
            seen["n"] += 1
            if seen["n"] == 3:
                PRS[repo]["head"] = c
            return approves(pr.head, "72") if pr.head == b else says_none(pr.head, "not_started")
        Rabbit.says[repo] = push_before_merge
        await tick(3)
        ck("a push right before the merge call: GitHub is asked for the approved commit only, and refuses",
           merged(repo) == [] and {s for r, s in REFUSED if r == repo} == {b}, (seen, MERGES, REFUSED))

        print("== taken back while CI and the guardrails are read ==")
        uid, tid, repo, a = ticket("late")
        Rabbit.says[repo] = approves(a, "81")
        await look(uid, tid)
        RAILS[repo] = lambda: Rabbit.says.update({repo: says_none(a, "dismissed", "The review was dismissed")})
        await tick()
        ck("the gate read again before the merge call stops it", merged(repo) == [], MERGES)
        ck("the row says why", [r["reason"] for r in store.merge_queue_list(repo, "main")]
           == [f"Rabbit no longer approves {a[:7]}: The review was dismissed"], store.merge_queue_list(repo, "main"))
        RAILS[repo] = lambda: Rabbit.says.update({repo: GateUnreadable("transient", "GitHub did not answer")})
        Rabbit.says[repo] = approves(a, "82")
        await tick()
        ck("a gate that cannot be read then stops it too", merged(repo) == [])
        RAILS[repo] = lambda: store.set_project_choice(uid, "review", "tares", {}, by="test")
        Rabbit.says[repo] = approves(a, "83")
        await tick()
        ck("and so does another reviewer chosen then", merged(repo) == [])
        RAILS.pop(repo)

        print("== another reviewer is chosen ==")
        uid, tid, repo, a = ticket("switch")

        def switched(pr):
            store.set_project_choice(uid, "review", "tares", {}, by="test")
            return approves(pr.head, "91")
        Rabbit.says[repo] = switched
        await look(uid, tid)
        ck("an approval that arrives after the switch is not recorded", rounds(tid) == [])
        store.set_project_choice(uid, "review", "rabbit", {}, by="test")
        Rabbit.says[repo] = approves(a, "91")
        await look(uid, tid)
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        await look(uid, tid)
        v = now_of(uid, tid)
        ck("an approval from before the switch stays on record and no longer counts", len(rounds(tid)) == 1
           and rounds(tid)[0]["verdict"] == "pass" and not v["current"] and "no longer reviews" in v["note"], v)
        ans = await merge_queue.merge_ready(store, f"{repo}#1")
        ck("the Tares gate has no review of it", ans["review"]["state"] == "none" and not ans["ready"], ans["review"])
        await tick(3)
        ck("nothing merges on it", merged(repo) == [])
        store.add_review(uid, tid, None, a, "pass", "read it", "", "reviewer-1", [], {}, factory.finding_kind, now_utc())
        ck("the crew's own pass counts", now_of(uid, tid)["current"])
        await tick(3)
        ck("and merges it", merged(repo) == [a])

        uid, tid, repo, a = ticket("switchback")
        Rabbit.says[repo] = asks(a, "95", "x")
        await look(uid, tid)
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        t = await look(uid, tid)
        ck("changes asked by a tool that no longer reviews: back in review for the crew's reviewer",
           t["stage"] == "review" and stages(tid)[-1] == ("review", "github"), stages(tid))
        ck("what it found stays on the ticket", open_(tid) == ["x"])
        store.set_project_choice(uid, "review", "rabbit", {}, by="test")
        for _ in range(4):
            t = await look(uid, tid)
        ck("the tool chosen again: changes again, the same findings not twice, and it stays there",
           t["stage"] == "changes" and open_(tid) == ["x"] and [s for s, _ in stages(tid)] == ["changes", "review", "changes"],
           (t["stage"], open_(tid), stages(tid)))
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        await look(uid, tid)
        store.add_review(uid, tid, None, a, "changes", "read it", "", "reviewer-1", [], {}, factory.finding_kind, now_utc())
        store.set_project_choice(uid, "review", "rabbit", {}, by="test")
        for _ in range(4):
            t = await look(uid, tid)
        ck("also with a round of the crew's in between", t["stage"] == "changes" and open_(tid) == ["x"]
           and len(rounds(tid)) == 3, (t["stage"], open_(tid), stages(tid)))
        INSTALLED["on"] = False
        t = await look(uid, tid)
        INSTALLED["on"] = True
        ck("a tool that is no longer installed lets go as well", t["stage"] == "review", stages(tid))

        uid, tid, repo, a = ticket("cifail")
        Rabbit.says[repo] = approves(a, "97")
        await look(uid, tid)
        CI[a] = "failure"
        await tick(2)
        ck("failing CI sends it back", store.get_ticket(uid, tid)["stage"] == "changes", stages(tid))
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        t = await look(uid, tid)
        ck("a switch does not undo what the queue sent back", t["stage"] == "changes", stages(tid))

        print("== a store that was downgraded and upgraded again ==")
        uid, tid, repo, a = ticket("lost")
        Rabbit.says[repo] = approves(a, "98")
        await look(uid, tid)
        with store.sessions_db.begin() as conn:
            conn.execute(update(reviews).where(reviews.c.ticket == tid).values(gate=None))
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        ans = await merge_queue.merge_ready(store, f"{repo}#1")
        ck("a round that lost the name of its tool is no pass", rounds(tid)[0]["verdict"] != "pass"
           and ans["review"]["state"] == "none", (rounds(tid), ans["review"]))

        print("== the branch is brought up to date while the reviewer is switched ==")
        uid, tid, repo, a = ticket("carry")
        Rabbit.says[repo] = approves(a, "99")
        await look(uid, tid)
        BEHIND[repo] = 2
        await tick()
        ck("the queue updates the branch", [r["state"] for r in store.merge_queue_list(repo, "main")] == ["waiting_ci"])
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        PRS[repo]["head"], BEHIND[repo] = next(heads), 0
        await tick(3)
        ck("it writes no pass of its own over the tool's approval", [r["by"] for r in rounds(tid)] == ["rabbit"], rounds(tid))
        ck("and nothing merges", merged(repo) == [] and store.merge_queue_list(repo, "main") == [],
           store.merge_queue_list(repo, "main"))
        ck("the ticket says why", "has not passed" in [h for h in store.ticket_history(tid)
                                                       if h["field"] == "merge_queue"][-1]["reason"])


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
