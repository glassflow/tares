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

from tares import factory, factory_api, factory_github, linear, merge_queue
from tares.integrations import hooks, registry
from tares.integrations.builtin.tickets_linear import TicketsLinear
from tares.integrations.review import GateUnreadable, ReviewGate
from tares.integrations.types import Verdict
from tares.screens.factory_reviews import review_rows
from tares.session_store.tables import pull_requests, review_findings, reviews
from tares.store import Store, now_utc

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


def asks_unread(head, rid):
    """Changes asked for by a review whose findings the tool could not read: one that stands for them."""
    v = asks(head, rid, UNREAD)
    v.unread = "Rabbit's comments could not be read"
    return v


UNREAD = "Rabbit asked for changes and its comments could not be read. Read the review (https://x)"


# ── the fake Linear, for the tickets that live there ─────────────────────────
STATES_LINEAR = [{"id": f"s-{t}-{n}", "name": name, "type": t, "position": n} for n, (name, t) in enumerate(
    (("Todo", "unstarted"), ("In Progress", "started"), ("In Review", "started"), ("Done", "completed"),
     ("Canceled", "canceled")))]
ISSUES = {}         # project in Linear -> its one issue
MOVED = []          # (issue, the state's name), every move Linear made
HOLD = {}           # issue -> an Event its next move waits for


def in_state(name):
    return next(s for s in STATES_LINEAR if s["name"] == name)


async def linear_query(store, gql, variables=None, conn=None):
    by_id = {i["id"]: i for i in ISSUES.values()}
    if "mutation" in gql:
        if variables["id"] in HOLD:
            await HOLD.pop(variables["id"]).wait()
        state = next(s for s in STATES_LINEAR if s["id"] == variables["state"])
        by_id[variables["id"]]["state"] = state
        MOVED.append((variables["id"], state["name"]))
        return {"issueUpdate": {"success": True}}
    if "team {" in gql:
        return {"issue": {"id": variables["id"], "state": by_id[variables["id"]]["state"],
                          "team": {"id": "tm", "name": "Team", "states": {"nodes": STATES_LINEAR}}}}
    if "projectMilestones" in gql:
        return {"project": {"projectMilestones": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}
    return {"project": {"issues": {"nodes": [ISSUES[variables["id"]]], "pageInfo": {"hasNextPage": False}}}}


linear.query = linear_query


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

    def ticket(name, autonomy="L4-ship", owner="tares", **fields):
        """A ticket in review with pull request 1 of its own repo; Rabbit reviews its project."""
        uid, repo, a = f"uc_{name}", f"acme/{name}", next(heads)
        store.create_project(uid, name, goal="A project for the test")
        store.set_project_kind(uid, "software_factory")
        store.set_handover(uid, [{"path": "/w/a", "name": name}], autonomy, None, now_utc(),
                           person_id=person["id"])
        store.set_project_choice(uid, "ci", "github", {}, by="test")
        store.set_project_choice(uid, "review", "rabbit", {}, by="test")
        tid = store.create_ticket(uid, owner, "Work", repo=repo, **fields)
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

    def in_linear(name):
        """A ticket in review as `ticket` makes one, that lives in Linear, where it is In Review."""
        n, iss = len(ISSUES) + 1, f"i-{name}"
        ISSUES[f"lp-{name}"] = {"id": iss, "identifier": f"LIN-{n}", "title": "Work", "sortOrder": 1.0,
                                "url": f"https://linear.app/x/{iss}", "state": in_state("In Review")}
        uid, tid, repo, a = ticket(f"lin-{name}", owner="linear", status="in_progress", external_id=iss,
                                   identifier=f"LIN-{n}", position=1.0)
        store.set_project_linear(uid, {"id": f"lp-{name}", "name": name})
        store.set_project_choice(uid, "tickets", "linear", {}, by="test")
        return uid, tid, repo, a, iss

    async def cut_off(uid, tid):
        """A read of the pull request in a Tares that stops right before it writes the ticket's status."""
        real, cut = factory_api.write_status, []

        async def stops(*a, **k):
            cut.append(a[3])
            raise RuntimeError("Tares stopped here")
        factory_api.write_status = stops
        try:
            await look(uid, tid)
        except RuntimeError:
            pass
        factory_api.write_status = real
        return cut

    async def started_again(uid, times=1):
        """What the next start does: the ticket sync, on a store opened from the same files."""
        again = Store(os.environ["TARES_HOME"], state_dsn=os.getenv("TARES_STATE_DSN") or None)
        try:
            for _ in range(times):
                await TicketsLinear(again).sync(uid)
        finally:
            again.close()

    def moves(iss):
        return [s for i, s in MOVED if i == iss]

    def waiting(tid):
        row = store.get_pending_writeback(tid)
        return row and (row["integration"], row["status"], row["attempts"])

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

        print("== Tares stops between a move and the status it writes in Linear ==")
        store.set_choice("tickets", "linear", {}, "test", default=False)
        uid, tid, repo, a, iss = in_linear("kept")
        Rabbit.says[repo] = asks(a, "201", "wrong total")
        await look(uid, tid)
        ck("not stopped: the issue moves once and nothing is left waiting", moves(iss) == ["In Progress"]
           and waiting(tid) is None and store.get_ticket(uid, tid)["stage"] == "changes", (moves(iss), waiting(tid)))
        uid, tid, repo, a, iss = in_linear("cut")
        Rabbit.says[repo] = asks(a, "202", "wrong total")
        ck("the move is on record, the status is not written", await cut_off(uid, tid) == ["changes"] and moves(iss) == []
           and store.get_ticket(uid, tid)["stage"] == "changes")
        await look(uid, tid, times=3)
        await started_again(uid, times=2)
        ck("after a restart the issue is moved, once", moves(iss) == ["In Progress"] and waiting(tid) is None,
           (moves(iss), waiting(tid)))
        ck("with one round, one move and one bounce", len(rounds(tid)) == 1 and store.bounce_of(tid)["count"] == 1
           and stages(tid) == [("changes", "rabbit")], (rounds(tid), stages(tid)))
        Rabbit.says[repo] = approves(a, "203")
        ck("the way back to review, stopped at the same place", await cut_off(uid, tid) == ["review"])
        await started_again(uid)
        ck("is made up for too", moves(iss) == ["In Progress", "In Review"] and waiting(tid) is None
           and store.get_ticket(uid, tid)["stage"] == "review", (moves(iss), waiting(tid)))
        uid, tid, repo, a, iss = in_linear("left")
        Rabbit.says[repo] = asks(a, "204", "wrong total")
        await look(uid, tid)
        store.set_project_choice(uid, "review", "tares", {}, by="test")
        ck("another reviewer is chosen, which brings it back to review, stopped there", await cut_off(uid, tid) == ["review"])
        await started_again(uid)
        ck("and that is made up for", moves(iss) == ["In Progress", "In Review"], moves(iss))

        print("== what was decided after the move stands ==")
        uid, tid, repo, a, iss = in_linear("later")
        Rabbit.says[repo] = asks(a, "211", "wrong total")
        await cut_off(uid, tid)
        store.update_ticket(tid, stage="merged")        # merged meanwhile; its status was cut off as well
        await started_again(uid)
        ck("a later stage: its status is written, never the older one", moves(iss) == ["Done"] and waiting(tid) is None,
           (moves(iss), waiting(tid)))
        for name, there in (("closed", "Done"), ("dropped", "Canceled"), ("putback", "Todo")):
            uid, tid, repo, a, iss = in_linear(name)
            Rabbit.says[repo] = asks(a, "212", "wrong total")
            await cut_off(uid, tid)
            ISSUES[f"lp-{name}"]["state"] = in_state(there)     # by a person, in Linear, while Tares was down
            await started_again(uid)
            t = store.get_ticket(uid, tid)
            ck(f"an issue a person moved to {there} stays there, and the ticket follows", moves(iss) == []
               and waiting(tid) is None and t["status"] == {"Done": "done", "Canceled": "canceled", "Todo": "todo"}[there]
               and (t["stage"] is None or there == "Todo"), (moves(iss), waiting(tid), t["status"], t["stage"]))
        for name, there in (("shut", "Done"), ("shut-c", "Canceled"), ("shut-t", "Todo")):
            uid, tid, repo, a, iss = in_linear(name)
            Rabbit.says[repo] = asks(a, "215", "wrong total")
            real = factory_api.write_status

            async def moved_first(*args, there=there, name=name):
                ISSUES[f"lp-{name}"]["state"] = in_state(there)     # by a person, between the move and its first write
                await real(*args)
            factory_api.write_status = moved_first
            await look(uid, tid)
            factory_api.write_status = real
            ck(f"without a stop too: an issue moved to {there} before the first write is not moved back", moves(iss) == []
               and waiting(tid) is None, (moves(iss), waiting(tid)))
        for name, there in (("synced", "Done"), ("synced-t", "Todo")):
            uid, tid, repo, a, iss = in_linear(name)
            Rabbit.says[repo] = asks(a, "216", "wrong total")
            real = factory_api.write_status

            async def synced_first(*args, uid=uid, there=there, name=name):
                again = Store(os.environ["TARES_HOME"], state_dsn=os.getenv("TARES_STATE_DSN") or None)
                await TicketsLinear(again).retry_pending(uid)       # a sync writes it before the refresh does
                again.close()
                ISSUES[f"lp-{name}"]["state"] = in_state(there)     # then a person moves the issue
                await real(*args)
            factory_api.write_status = synced_first
            await look(uid, tid)
            factory_api.write_status = real
            ck(f"nor when a sync wrote it first and the issue was moved to {there} after that", moves(iss) == ["In Progress"]
               and waiting(tid) is None, (moves(iss), waiting(tid)))
        uid, tid, repo, a, iss = in_linear("race")
        Rabbit.says[repo] = asks(a, "213", "wrong total")
        await cut_off(uid, tid)
        HOLD[iss] = gate = asyncio.Event()
        late = asyncio.create_task(started_again(uid))
        for _ in range(500):
            if iss not in HOLD:
                break
            await asyncio.sleep(0.01)
        store.update_ticket(tid, stage="review")        # someone puts it back while the retry is on its way
        new = asyncio.create_task(factory_api.write_status(store, uid, store.get_ticket(uid, tid), "review"))
        await asyncio.sleep(0.2)
        gate.set()
        await asyncio.gather(late, new)
        ck("a retry that is on its way does not land over a newer stage", moves(iss)[-1:] == ["In Review"]
           and waiting(tid) is None, (moves(iss), waiting(tid)))
        uid, tid, repo, a = ticket("tares-own")
        Rabbit.says[repo] = asks(a, "214", "wrong total")
        await cut_off(uid, tid)
        ck("a ticket of Tares's own has nothing to retry", waiting(tid) is None, waiting(tid))

        print("== the findings could not be read when the tool asked for changes ==")

        def shown(tid):
            return [(f["label"], f["text"], f["state"]) for r in rounds(tid) for f in r["findings"]]

        def fix(tid, label):
            with store.sessions_db.begin() as conn:
                conn.execute(update(review_findings).where(review_findings.c.ticket == tid, review_findings.c.number
                             == int(label[1:])).values(state="fixed"))

        uid, tid, repo, a = ticket("unread")
        Rabbit.says[repo] = asks_unread(a, "301")
        await look(uid, tid, times=3)
        await look(uid, tid)
        ck("one round with one finding that points at the review, and the round says what is missing",
           shown(tid) == [("F1", UNREAD, "open")] and "could not be read" in (rounds(tid)[0]["not_verified"] or ""),
           rounds(tid))
        Rabbit.says[repo] = asks(a, "301", "wrong total", "no test")
        await look(uid, tid, times=6)
        await look(uid, tid)
        ck("once they can be read they are on the same round, each once, and the stand-in is gone",
           len(rounds(tid)) == 1 and shown(tid) == [("F1", "wrong total", "open"), ("F2", "no test", "open")]
           and rounds(tid)[0]["not_verified"] is None, rounds(tid))
        ck("the store takes them once, whoever asks", not store.fill_review(rounds(tid)[0]["id"], [
            {"severity": "P2", "file": "", "line": 0, "blocking": True, "text": "again"}], factory.finding_kind, now_utc())
           and len(shown(tid)) == 2, shown(tid))
        ck("no second bounce and no second move, and the bounce gives the finding as its reason",
           (store.bounce_of(tid)["count"], store.bounce_of(tid)["reason"]) == (1, "wrong total")
           and stages(tid) == [("changes", "rabbit")], (store.bounce_of(tid), stages(tid)))
        ck("nothing merges on it", (await merge_queue.merge_ready(store, f"{repo}#1"))["review"]["state"] != "approved")
        fix(tid, "F1")
        await look(uid, tid, times=2)
        Rabbit.says[repo] = asks_unread(a, "301")
        await look(uid, tid)
        ck("a finding fixed since stays fixed, and a read that fails again takes nothing away",
           shown(tid) == [("F1", "wrong total", "fixed"), ("F2", "no test", "open")], shown(tid))

        uid, tid, repo, a = ticket("unread-fixed")
        Rabbit.says[repo] = asks_unread(a, "302")
        await look(uid, tid)
        fix(tid, "F1")
        Rabbit.says[repo] = asks(a, "302", "wrong total")
        await look(uid, tid, times=2)
        ck("a stand-in somebody marked fixed keeps that, and the findings come after it",
           shown(tid) == [("F1", UNREAD, "fixed"), ("F2", "wrong total", "open")], shown(tid))

        uid, tid, repo, a = ticket("unread-taken")
        Rabbit.says[repo] = asks_unread(a, "303")
        await look(uid, tid)
        store.update_ticket(tid, stage="doing", line={"project": uid, "reason": "", "by_station": "b", "by_role": "builder",
                                                      "at": now_utc()})
        Rabbit.says[repo] = asks(a, "303", "wrong total")
        await look(uid, tid, times=2)
        ck("a ticket its builder took meanwhile gets them too, and stays where it is",
           shown(tid) == [("F1", "wrong total", "open")] and store.get_ticket(uid, tid)["stage"] == "doing"
           and store.bounce_of(tid)["count"] == 1, (shown(tid), store.get_ticket(uid, tid)["stage"]))
        n = len(Rabbit.calls)
        await look(uid, tid)
        ck("and with nothing missing the tool is not asked about it any more", len(Rabbit.calls) == n)

        uid, tid, repo, a = ticket("unread-again")
        Rabbit.says[repo] = asks_unread(a, "304")
        await look(uid, tid)
        Rabbit.says[repo] = approves(a, "305")
        await look(uid, tid)
        Rabbit.says[repo] = asks(a, "304", "wrong total")
        await look(uid, tid, times=2)
        ck("the same review back after an approval of the commit brings the findings it lacked, once",
           open_(tid) == ["wrong total"] and len(rounds(tid)) == 3, rounds(tid))

        uid, tid, repo, a = ticket("unread-other")
        Rabbit.says[repo] = asks_unread(a, "306")
        await look(uid, tid)
        Rabbit.says[repo] = asks(a, "307", "another thing")
        await look(uid, tid)
        ck("another review of the tool does not fill in the first one's", open_(tid) == sorted([UNREAD, "another thing"])
           and rounds(tid)[0]["not_verified"], rounds(tid))


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
