# Tares enterprise licence, see ee/LICENSE
"""Tares asks CodeRabbit for a full review of a fix, once per commit (TR-1977, tares/review_request.py).

After it asked for changes, CodeRabbit can finish its review of the fix without a decision. Tares then posts
`@coderabbitai full review` on the pull request: once for the commit, whatever is restarted, repeated, cut
short or run at the same time, and never when the review may still decide or is not wanted. The request
changes nothing about what merges.

The real adapter, store, pull request refresh, waits and merge queue; a fake GitHub and a controlled clock.
A restart closes the store and opens it again from its files.

Run: .venv/bin/python ee/tests/test_coderabbit_full_review.py
"""
import asyncio
import contextlib
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="tares-coderabbit-full-review-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "cell")
os.environ["TARES_AUTH_TOKEN"] = "root-token"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx  # noqa: E402

from tares import factory_api, factory_github, licence, merge_queue, review_request, review_wait  # noqa: E402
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
T0 = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
CLOCK = {"m": 0.0}


def now():
    return T0 + timedelta(minutes=CLOCK["m"])


for _name, _mod in list(sys.modules.items()):
    if _name.startswith("tares") and hasattr(_mod, "now_utc"):
        _mod.now_utc = now

# ── the fake GitHub ──────────────────────────────────────────────────────────
PRS = {}            # repo -> the pull request, its reviews, checks and comments; `post`: what a comment gets
MERGES = []         # every merge call
IDS = iter(range(7001, 9000))
HEADS = iter(f"{n:x}".ljust(40, "0") for n in range(0xd00, 0xf00))
TOKENS = {"tok-main": "write"}     # token -> write, read, or comment: writes comments, cannot read checks
WHO = {"tok-main": 501, "tok-reads": 502, "tok-fine": 503, "ghs_app": 504}       # token -> its GitHub account
HOOK = {}           # (repo, method, last part of the path) -> called once, before GitHub answers that call
WROTE = []          # the token of every comment that was tried


def stamp():
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def check(head, conclusion="success", title="Finished", status="completed"):
    return {"id": next(IDS), "name": cr.CHECK_NAME, "status": status, "head_sha": head, "started_at": stamp(),
            "conclusion": conclusion if status == "completed" else None, "app": {"id": cr.APP_ID},
            "output": {"title": title}}


def say(repo, body, who, kind="User"):
    """A comment on the pull request."""
    n = next(IDS)
    PRS[repo]["comments"].append({"id": n, "body": body, "user": {"id": who, "type": kind}, "created_at": stamp(),
                                  "html_url": f"https://github.com/{repo}/pull/1#issuecomment-{n}"})


async def handler(req: httpx.Request):
    p, method = req.url.path.strip("/").split("/"), req.method
    token = req.headers["authorization"].removeprefix("Bearer ")
    if len(p) < 4 or p[0] != "repos" or f"{p[1]}/{p[2]}" not in PRS:
        return httpx.Response(404, json={})
    repo, what = f"{p[1]}/{p[2]}", p[3]
    pr, may = PRS[repo], TOKENS.get(token)
    if not may:
        return httpx.Response(404, json={})
    if what == "issues" and p[-1] == "comments":
        if meanwhile := HOOK.pop((repo, method, "comments"), lambda: None)():
            await meanwhile
        if method == "GET":
            return httpx.Response(200, json=list(pr["comments"]))
        pr["tried"].append(CLOCK["m"])
        WROTE.append(token)
        await asyncio.sleep(0.02)               # so that callers at the same time overlap
        if may == "read" or pr["post"] == 403:
            return httpx.Response(403, json={"message": "Resource not accessible"})
        if pr["post"] == 502:
            return httpx.Response(502, json={})
        body = json.loads(req.content)["body"]
        say(repo, body, WHO[token])
        if pr["post"] == "no answer":           # GitHub took it and the answer got lost
            raise httpx.ReadTimeout("lost")
        return httpx.Response(201, json=pr["comments"][-1])
    if what == "pulls" and method == "PUT" and p[-1] == "merge":
        MERGES.append((repo, CLOCK["m"]))
        pr.update(merged=True, state="closed")
        return httpx.Response(200, json={"merged": True, "sha": "c" * 40})
    if what == "pulls" and p[-1] == "reviews":
        return httpx.Response(200, json=list(pr["reviews"]))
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
            if may == "comment":
                return httpx.Response(403, json={"message": "Resource not accessible"})
        return httpx.Response(200, json={"total_count": len(runs), "check_runs": runs})
    return httpx.Response(404, json={})


factory_github._transport = httpx.MockTransport(handler)


async def rails(stage, project, payload, ticket=""):
    return []


hooks.run = rails


def finish(repo, state="", conclusion="success"):
    """CodeRabbit finishes its review of the head, with a decision or without one."""
    pr = PRS[repo]
    pr["checks"] = [c for c in pr["checks"] if c["status"] == "completed"] + [check(pr["head"], conclusion)]
    if state:
        pr["reviews"].append({"id": next(IDS), "state": state, "commit_id": pr["head"], "body": "",
                              "user": {"id": cr.BOT_USER_ID, "login": "coderabbitai[bot]", "type": "Bot"},
                              "submitted_at": stamp(), "html_url": "https://x/1"})


class Cell:
    def __init__(self):
        self.path = os.path.join(_TMP, "cell")
        self.store = Store(self.path)

    def restart(self):
        self.store.close()
        registry.load(refresh=True)
        self.store = Store(self.path)


def ticket(cell, name, gate="coderabbit"):
    """A ticket in review with pull request 1 of its own repo, on which CodeRabbit has done nothing."""
    s, uid, repo, head = cell.store, f"uc_{name}", f"Acme/{name}", next(HEADS)
    s.create_project(uid, name, goal="A project for the test")
    s.set_project_kind(uid, "software_factory")
    s.set_handover(uid, [{"path": "/w/a", "name": name}], "L4-ship", None, now(), person_id=PERSON["id"])
    s.set_project_choice(uid, "ci", "github", {}, by="test")
    s.set_project_choice(uid, "review", gate, {}, by="test")
    tid = s.create_ticket(uid, "tares", "Work", repo=repo)
    PRS[repo] = {"head": head, "state": "open", "merged": False, "draft": False, "reviews": [], "checks": [],
                 "comments": [], "post": 201, "tried": []}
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


async def fixed(cell, name, **kw):
    """A ticket CodeRabbit asked for changes on, whose builder has pushed a fix nobody has read yet."""
    uid, tid, repo = ticket(cell, name, **kw)
    finish(repo, "CHANGES_REQUESTED")
    await at(cell, 0, uid, tid)
    PRS[repo]["head"] = next(HEADS)
    return uid, tid, repo


def asked(repo):
    """The commits a full review was asked for on the pull request, in order."""
    return [c["body"].split("tares:full-review ")[1].split(" ")[0] for c in PRS[repo]["comments"]
            if "tares:full-review" in c["body"]]


def row(cell, repo, head=None):
    return cell.store.review_request("coderabbit", repo.lower(), 1, head or PRS[repo]["head"])


def wait_text(cell, uid, tid):
    return (factory_api.review_wait_of(cell.store, uid, cell.store.get_ticket(uid, tid)) or {}).get("text") or ""


def questions(cell, uid):
    return [d for d in cell.store.list_desk(None, uid) if d["asked_by"] == review_wait.ASKER]


async def main(cell):
    print("== once per commit, across polls and restarts, and then the approval merges ==")
    uid, tid, repo = await fixed(cell, "fix")
    head = PRS[repo]["head"]
    ck("the ticket went back to the builder", cell.store.get_ticket(uid, tid)["stage"] == "changes")
    PRS[repo]["checks"].append(check(head, status="in_progress", title="Review in progress"))
    await at(cell, 2, uid, tid)
    ck("nothing is asked while CodeRabbit reviews the fix", PRS[repo]["tried"] == [] and row(cell, repo) is None)
    finish(repo)
    await at(cell, 4, uid, tid)
    ck("the review ended without a decision: one full review is asked for", asked(repo) == [head], PRS[repo]["comments"])
    body = PRS[repo]["comments"][0]["body"].split("\n")
    ck("the command is alone on the first line", body[0] == "@coderabbitai full review" and body[1] == "", body)
    ck("it is on record with its link", row(cell, repo)["asked_at"] == now()
       and row(cell, repo)["url"] == PRS[repo]["comments"][0]["html_url"], row(cell, repo))
    ck("the ticket says so", "Tares asked CodeRabbit once for a full review of this commit" in wait_text(cell, uid, tid),
       wait_text(cell, uid, tid))
    for m in (6, 8, 12, 20):
        await at(cell, m, uid, tid)
        cell.restart()
    ck("later polls and restarts ask nothing more", asked(repo) == [head] and PRS[repo]["tried"] == [4], PRS[repo]["tried"])
    ans = await merge_queue.merge_ready(cell.store, f"{repo}#1")
    ck("the request alone does not open the gate", MERGES == [] and not ans["ready"], (MERGES, ans["reasons"]))
    finish(repo, "APPROVED")
    await at(cell, 22, uid, tid)
    ck("nor does the approval before it stood for 60 seconds", MERGES == [], MERGES)
    await at(cell, 23.1, uid, tid)
    ck("then the merge queue merges, once", MERGES == [(repo, 23.1)], MERGES)
    MERGES.clear()

    print("== a full review that ends without a decision too, and the next commit ==")
    uid, tid, repo = await fixed(cell, "again")
    first = PRS[repo]["head"]
    finish(repo)
    await at(cell, 2, uid, tid)
    finish(repo)
    for m in (5, 10, 29, 31.9):
        await at(cell, m, uid, tid)
    ck("is not asked for again", asked(repo) == [first] and PRS[repo]["tried"] == [2])
    ck("and the wait is as long as before", questions(cell, uid) == [])
    await at(cell, 32, uid, tid)
    q = questions(cell, uid)
    ck("a person is asked at 30 minutes, and told of the request", [d["state"] for d in q] == ["open"]
       and "Tares asked CodeRabbit once" in q[0]["context"], q)
    PRS[repo]["head"] = second = next(HEADS)
    finish(repo)
    await at(cell, 40, uid, tid)
    await at(cell, 50, uid, tid)
    ck("the next commit gets a request of its own", asked(repo) == [first, second], asked(repo))
    PRS[repo]["head"] = first
    await at(cell, 52, uid, tid)
    ck("the branch put back on the first commit: that one was asked", asked(repo) == [first, second], asked(repo))

    print("== at the same time ==")
    uid, tid, repo = await fixed(cell, "crowd")
    await at(cell, 2, uid, tid)
    two = cell.store.create_ticket(uid, "tares", "The other half", repo=repo)
    cell.store.update_ticket(two, stage="review", pr=dict(cell.store.get_ticket(uid, tid)["pr"]))
    finish(repo)
    CLOCK["m"] = 4
    await asyncio.gather(*(refresh(cell, uid, x) for _ in range(6) for x in (tid, two)))
    for m in (6, 12):
        await at(cell, m, uid, tid)
        await at(cell, m, uid, two)
    ck("twelve refreshes of two tickets on one pull request ask once", PRS[repo]["tried"] == [4]
       and len(asked(repo)) == 1, PRS[repo]["tried"])
    got = []
    for m in (4, 9, 14):
        CLOCK["m"] = m
        got.append(list(await asyncio.gather(*(asyncio.to_thread(
            cell.store.review_request_claim, "coderabbit", "acme/x", 1, "a" * 40, now(), now() - timedelta(minutes=5), 2,
            f"code-{m}-{n}") for n in range(8)))))
    ck("one of eight threads gets each try, no more than allowed, and every try has the first one's code",
       [sorted(filter(None, g)) for g in got] == [[got[0][0] or max(got[0])]] * 2 + [[]], got)
    own_lock = cell.store._swrite
    if cell.store.sessions_db.dialect == "postgresql":      # each thread as a daemon of its own: only the database decides
        cell.store._swrite = contextlib.nullcontext()
    got = [await asyncio.gather(*(asyncio.to_thread(
        cell.store.review_request_claim, "coderabbit", "acme/y", pr, f"{n}" * 40, now(), now() - timedelta(minutes=5), 2,
        "code") for n in range(8))) for pr in range(1, 6)]
    cell.store._swrite = own_lock
    ck("eight commits of one pull request at once: one of them", [g.count("code") for g in got] == [1] * 5, got)

    print("== cut short, and answers that get lost ==")
    uid, tid, repo = await fixed(cell, "crash")
    finish(repo)
    cell.store.review_request_end = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("the process stops here"))
    await at(cell, 2, uid, tid)
    cell.restart()
    ck("a stop between the comment and the record", len(asked(repo)) == 1 and row(cell, repo)["asked_at"] is None)
    for m in (4, 8, 14):
        await at(cell, m, uid, tid)
        cell.restart()
    ck("the comment is found, not posted again", PRS[repo]["tried"] == [2] and row(cell, repo)["asked_at"] is not None
       and row(cell, repo)["url"] == PRS[repo]["comments"][0]["html_url"], (PRS[repo]["tried"], row(cell, repo)))

    uid, tid, repo = await fixed(cell, "before")
    finish(repo)

    async def stops(self, *a):
        raise asyncio.CancelledError
    real, cr.CodeRabbitReview.request_review = cr.CodeRabbitReview.request_review, stops
    try:
        await at(cell, 2, uid, tid)
    except asyncio.CancelledError:
        pass
    cr.CodeRabbitReview.request_review = real
    cell.restart()
    await at(cell, 4, uid, tid)
    ck("a stop before the comment: not at once, another daemon may still be sending", asked(repo) == [])
    await at(cell, 8, uid, tid)
    ck("and asked 5 minutes later", len(asked(repo)) == 1, PRS[repo]["tried"])

    uid, tid, repo = await fixed(cell, "hangs")
    finish(repo)

    async def hangs(self, *a):
        await asyncio.sleep(60)
    cr.CodeRabbitReview.request_review, review_request.TRY_SECONDS = hangs, 0.05
    await at(cell, 2, uid, tid)
    cr.CodeRabbitReview.request_review, review_request.TRY_SECONDS = real, 120
    ck("a try that hangs is given up long before the next one", "it took too long" in wait_text(cell, uid, tid)
       and review_request.TRY_SECONDS < review_request.RETRY_MINUTES * 60, wait_text(cell, uid, tid))
    await at(cell, 8, uid, tid)
    ck("and the next one asks", len(asked(repo)) == 1)

    uid, tid, repo = await fixed(cell, "lost")
    finish(repo)
    PRS[repo]["post"] = "no answer"
    await at(cell, 2, uid, tid)
    ck("no answer: the ticket says that it is not certain", "Tares could not ask CodeRabbit" in wait_text(cell, uid, tid)
       and "did not answer" in wait_text(cell, uid, tid), wait_text(cell, uid, tid))
    for m in (4, 8, 14, 20):
        await at(cell, m, uid, tid)
    ck("GitHub had taken it: one comment", PRS[repo]["tried"] == [2] and len(asked(repo)) == 1, PRS[repo]["tried"])

    uid, tid, repo = await fixed(cell, "outage")
    finish(repo)
    PRS[repo]["post"] = 502
    await at(cell, 2, uid, tid)
    await at(cell, 4, uid, tid)
    ck("an outage: not tried on every poll", PRS[repo]["tried"] == [2])
    PRS[repo]["post"] = 201
    for m in (8, 10, 16):
        await at(cell, m, uid, tid)
    ck("tried again, and then on the pull request once", PRS[repo]["tried"] == [2, 8] and len(asked(repo)) == 1
       and "Tares asked CodeRabbit once" in wait_text(cell, uid, tid), PRS[repo]["tried"])

    print("== no right to comment ==")
    uid, tid, repo = await fixed(cell, "refused")
    finish(repo)
    PRS[repo]["post"] = 403
    for m in range(2, 32, 2):
        await at(cell, m, uid, tid)
    ck("five tries, then no more", len(PRS[repo]["tried"]) == review_request.TRIES == 5, PRS[repo]["tried"])
    ck("the ticket stays in review and names the permission", cell.store.get_ticket(uid, tid)["stage"] == "review"
       and "Pull requests: write" in wait_text(cell, uid, tid), wait_text(cell, uid, tid))
    await at(cell, 32, uid, tid)
    q = questions(cell, uid)
    ck("a person is asked at 30 minutes all the same", [d["state"] for d in q] == ["open"]
       and "Pull requests: write" in q[0]["context"], q)
    finish(repo, "APPROVED")
    await at(cell, 34, uid, tid)
    await at(cell, 36, uid, tid)
    ck("and an approval that comes anyway merges", MERGES == [(repo, 36)], MERGES)
    MERGES.clear()

    print("== whose credential writes it ==")
    TOKENS.update({"tok-reads": "read", "tok-fine": "comment", "ghs_app": "write"})
    creds = cell.store.upsert_github_credential
    creds("main", "tok-reads")
    creds("other", "tok-main")
    uid, tid, repo = await fixed(cell, "second")
    finish(repo)
    await at(cell, 2, uid, tid)
    ck("a token that may only read is passed over for the next", WROTE[-2:] == ["tok-reads", "tok-main"]
       and len(asked(repo)) == 1 and row(cell, repo)["asked_at"] is not None, (WROTE[-2:], row(cell, repo)))
    creds("main", "ghs_app")
    creds("other", "tok-fine")
    uid, tid, repo = await fixed(cell, "person")
    finish(repo)
    await at(cell, 2, uid, tid)
    ck("an App reads the review, and a person's token that cannot read checks writes the comment",
       WROTE[-1] == "tok-fine" and len(asked(repo)) == 1, (WROTE[-1], asked(repo)))
    creds("other", "ghs_app")
    uid, tid, repo = await fixed(cell, "app-only")
    finish(repo)
    for m in (2, 4, 8):
        await at(cell, m, uid, tid)
    ck("a GitHub App alone writes nothing, CodeRabbit would not act on it, and the ticket says why",
       PRS[repo]["tried"] == [] and "only acts on a person's comment" in wait_text(cell, uid, tid), wait_text(cell, uid, tid))
    await at(cell, 32, uid, tid)
    ck("and a person is asked at 30 minutes", [d["state"] for d in questions(cell, uid)] == ["open"])
    creds("main", "tok-main")
    creds("other", "tok-main")

    print("== overtaken while it is asked ==")
    for name, change in (("decided", lambda r: finish(r, "APPROVED")),
                         ("asks-more", lambda r: finish(r, "CHANGES_REQUESTED")),
                         ("runs", lambda r: PRS[r]["checks"].append(check(PRS[r]["head"], status="in_progress"))),
                         ("pushed", lambda r: PRS[r].update(head=next(HEADS))),
                         ("closed", lambda r: PRS[r].update(state="closed")),
                         ("to-draft", lambda r: PRS[r].update(draft=True))):
        uid, tid, repo = await fixed(cell, f"race-{name}")
        await at(cell, 1, uid, tid)
        finish(repo)
        old = PRS[repo]["head"]
        real = cr.CodeRabbitReview.request_review
        began = []

        async def noted(self, pr, *a):      # it happens after the verdict was read, before the request
            began.append(pr.head)
            change(pr.repo)
            return await real(self, pr, *a)
        cr.CodeRabbitReview.request_review = noted
        await at(cell, 2, uid, tid)
        cr.CodeRabbitReview.request_review = real
        ck(f"{name}: no request for that commit", began == [old] and old not in asked(repo), (began, asked(repo)))

    print("== a new commit while it is asked: one full review of that commit, not two ==")
    async def pushed(name, push, before=lambda repo: None, after=lambda: None):
        """What CodeRabbit did on 30 Dec 2026: its own review of the new commit first, the full one 3 minutes later."""
        uid, tid, repo = await fixed(cell, name)
        finish(repo)
        new = next(HEADS)
        push(repo, lambda: PRS[repo].update(head=new))
        before(repo)
        await at(cell, 2, uid, tid)
        after()
        PRS[repo].update(head=new, post=201)
        finish(repo)
        for m in (4, 6, 9):
            await at(cell, m, uid, tid)
        return uid, tid, repo, new

    def stops(repo):
        cell.store.review_request_end = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("the process stops here"))

    during = lambda repo, go: HOOK.update({(repo, "POST", "comments"): go})
    for name, args in (("while the comment is sent", (during,)),
                       ("right after it", (lambda repo, go: None,)),
                       ("while it is sent, and the process stops", (during, stops, cell.restart)),
                       ("while it is sent, and the answer gets lost",
                        (during, lambda repo: PRS[repo].update(post="no answer")))):
        uid, tid, repo, new = await pushed(f"push-{len(name)}", *args)
        ck(f"pushed {name}: the request is on its way to the new commit", PRS[repo]["tried"] == [2], PRS[repo]["tried"])
        finish(repo)                    # the full review, without a decision too
        for m in (11, 15, 21, 27, 33):
            await at(cell, m, uid, tid)
        ck("and is not repeated after it", PRS[repo]["tried"] == [2], PRS[repo]["tried"])
        await at(cell, 36, uid, tid)
        ck("a person is asked after the wait", [d["state"] for d in questions(cell, uid)] == ["open"])

    uid, tid, repo, new = await pushed("push-twice", during)
    finish(repo, "CHANGES_REQUESTED")       # the full review, on the second commit
    await at(cell, 10, uid, tid)
    PRS[repo]["head"] = third = next(HEADS)
    await at(cell, 11, uid, tid)
    finish(repo)
    await at(cell, 13, uid, tid)
    ck("a request that ran on the commit after its own holds up nothing: the third gets one at once",
       PRS[repo]["tried"] == [2, 13] and asked(repo)[1] == third, (PRS[repo]["tried"], asked(repo)))

    uid, tid, repo, new = await pushed("push-never", during)
    for m in (12, 18, 24, 30, 36):
        await at(cell, m, uid, tid)
    ck("a request that never runs: the new commit gets its own after 20 minutes, once",
       len(PRS[repo]["tried"]) == 2 and PRS[repo]["tried"][1] >= 22 and asked(repo)[1] == new, PRS[repo]["tried"])

    print("== only the review that was asked for counts as it ==")
    for name, on_old, on_new in (("earlier commit", ["cancelled", "success"], ["success"]),
                                 ("new commit", ["success"], ["cancelled", "success"]),
                                 ("new commit, after an error", ["success"], ["failure", "success"]),
                                 ("both", ["cancelled", "success"], ["cancelled", "success"])):
        uid, tid, repo = await fixed(cell, f"cancelled-{name.replace(' ', '-').replace(',', '')}")
        for m, how in zip((0.5, 1), on_old):
            CLOCK["m"] = m
            finish(repo, conclusion=how)
        await at(cell, 2, uid, tid)
        PRS[repo]["head"] = new = next(HEADS)
        for m, how in zip((2.5, 3), on_new):
            CLOCK["m"] = m
            finish(repo, conclusion=how)
        for m in (4, 6, 10):
            await at(cell, m, uid, tid)
        ck(f"a check that did not finish its review and CodeRabbit's own one ({name}): the request is still on its way",
           PRS[repo]["tried"] == [2], (PRS[repo]["tried"], asked(repo)))
        finish(repo, "CHANGES_REQUESTED")       # now the full review, on the new commit
        await at(cell, 11, uid, tid)
        PRS[repo]["head"] = third = next(HEADS)
        await at(cell, 12, uid, tid)
        finish(repo)
        await at(cell, 14, uid, tid)
        ck("and once it ran, the next commit gets one of its own", PRS[repo]["tried"] == [2, 14]
           and asked(repo)[1:] == [third], (PRS[repo]["tried"], asked(repo)))

    uid, tid, repo = await fixed(cell, "cancelled-between")
    finish(repo)
    await at(cell, 2, uid, tid)
    for m, how in ((2.5, "cancelled"), (3, "success"), (4, None), (4.5, "success")):
        CLOCK["m"] = m
        if m in (2.5, 4.5):
            PRS[repo]["head"] = next(HEADS)
        if how:
            finish(repo, conclusion=how)
        else:
            await at(cell, m, uid, tid)
    for m in (6, 10, 16):
        await at(cell, m, uid, tid)
    ck("the same on a commit between the request's and the newest: still on its way", PRS[repo]["tried"] == [2],
       (PRS[repo]["tried"], asked(repo)))

    def run(minute, how="success", pull=1, **kw):
        CLOCK["m"] = minute
        return {**check("a" * 40, how, **kw), "details_url": f"https://app.coderabbit.ai/change-stack/Acme/x/pull/{pull}"}
    sent = T0 + timedelta(minutes=5)
    for label, runs, ran in (
            ("its own review, then the one asked for", [run(3), run(6)], True),
            ("both after the request, on a newer commit", [run(9), run(6)], True),
            ("its own review alone, after the request", [run(6)], False),
            ("two reviews from before the request", [run(1), run(3)], False),
            ("cancelled, then its own", [run(6, "cancelled"), run(7)], False),
            ("cancelled before the request, then its own after it", [run(1, "cancelled"), run(7)], False),
            ("the full one cancelled", [run(3), run(6, "cancelled")], False),
            ("the full one still running", [run(3), run(6, status="in_progress")], False),
            ("cancelled, its own, then the full one", [run(1, "cancelled"), run(3), run(6)], True),
            ("another pull request's review on the same commit", [run(3), run(6, pull=2)], False),
            ("a run without a time", [run(3), {**run(6), "started_at": None}], False)):
        ck(f"{label}: the full review {'ran' if ran else 'did not run'}",
           cr.full_review_ran(runs, "Acme/x", 1, sent) is ran, runs)

    uid, tid, repo = await fixed(cell, "push-reads")
    finish(repo)
    new = next(HEADS)
    HOOK[(repo, "GET", "comments")] = lambda: PRS[repo].update(head=new)
    await at(cell, 2, uid, tid)
    ck("pushed while Tares reads comments: the earlier commit gets none", PRS[repo]["tried"] == [])
    finish(repo)
    for m in (4, 6, 12):
        await at(cell, m, uid, tid)
    ck("and the new one gets one", asked(repo) == [new], asked(repo))

    uid, tid, repo = await fixed(cell, "push-later")
    finish(repo)
    await at(cell, 2, uid, tid)
    finish(repo, "CHANGES_REQUESTED")
    await at(cell, 4, uid, tid)
    PRS[repo]["head"] = new = next(HEADS)
    await at(cell, 5, uid, tid)
    finish(repo)
    await at(cell, 7, uid, tid)
    ck("a request that ran on its own commit holds up nothing: the next fix gets one at once",
       PRS[repo]["tried"] == [2, 7] and asked(repo)[1] == new, PRS[repo]["tried"])

    print("== two commits at the same time ==")
    for name, post in (("taken", 201), ("lost", "no answer")):
        uid, tid, repo = await fixed(cell, f"both-{name}")
        await at(cell, 1, uid, tid)
        two = cell.store.create_ticket(uid, "tares", "The other half", repo=repo)
        cell.store.update_ticket(two, stage="review", pr=dict(cell.store.get_ticket(uid, tid)["pr"]))
        finish(repo)
        PRS[repo]["post"] = post

        async def other(repo=repo, uid=uid, two=two):   # before GitHub shows the first comment
            PRS[repo]["head"] = next(HEADS)
            finish(repo)
            await refresh(cell, uid, two)
        HOOK[(repo, "POST", "comments")] = other
        await at(cell, 2, uid, tid)
        PRS[repo]["post"] = 201
        for m in (4, 6, 8, 14):
            await at(cell, m, uid, tid)
            await at(cell, m, uid, two)
        ck(f"the first comment is on its way ({name}): the newer commit gets no second one",
           PRS[repo]["tried"] == [2], (PRS[repo]["tried"], asked(repo)))

    print("== another token meanwhile ==")
    TOKENS["tok-new"] = "write"
    WHO["tok-new"] = 777
    for name, push in (("same", False), ("push", True)):
        uid, tid, repo = await fixed(cell, f"rotated-{name}")
        finish(repo)
        PRS[repo]["post"] = "no answer"
        await at(cell, 2, uid, tid)
        PRS[repo]["post"] = 201
        TOKENS["tok-main"] = ""
        cell.store.upsert_github_credential("main", "tok-new")
        cell.store.upsert_github_credential("other", "tok-new")
        if push:
            PRS[repo]["head"] = next(HEADS)
            finish(repo)
        for m in (4, 8, 14, 20):
            await at(cell, m, uid, tid)
        ck(f"GitHub took the comment, its answer got lost, the token was replaced ({name}): one comment",
           PRS[repo]["tried"] == [2], (PRS[repo]["tried"], asked(repo)))
        TOKENS["tok-main"] = "write"
        cell.store.upsert_github_credential("main", "tok-main")
        cell.store.upsert_github_credential("other", "tok-main")

    print("== whose comment counts ==")
    code, other = "c" * 32, "d" * 32
    real, review_request.secrets.token_hex = review_request.secrets.token_hex, lambda n: code
    mark = "<!-- tares:full-review {} {} -->"
    ours = "@coderabbitai full review\n\nTares asks for this once.\n\n" + mark
    for n, (name, body, of, kind, counts) in enumerate((
            ("quotes it", "> " + ours.replace("\n", "\n> ") + "\n\nWhat is this?", code, "User", False),
            ("only holds the mark", "Seen in the log: " + mark, code, "User", False),
            ("ends with it", "From the ticket:\n\n" + mark, code, "User", False),
            ("is a bot's", ours, code, "Bot", False),
            ("someone wrote for this commit, with another code", ours, other, "User", False),
            ("is the request, whoever's account wrote it", ours, code, "User", True))):
        uid, tid, repo = await fixed(cell, f"mark-{n}")
        finish(repo)
        say(repo, body.format(PRS[repo]["head"], of), 999, kind)
        await at(cell, 2, uid, tid)
        ck(f"a comment that {name}: {'nothing more is sent' if counts else 'Tares asks'}",
           PRS[repo]["tried"] == ([] if counts else [2]), PRS[repo]["tried"])
    review_request.secrets.token_hex = real

    print("== no request ==")
    async def none(name, setup, label, fix=True, **kw):
        uid, tid, repo = await (fixed(cell, name, **kw) if fix else _new(name, **kw))
        setup(uid, tid, repo)
        for m in (2, 4, 10):
            await at(cell, m, uid, tid)
        ck(label, PRS[repo]["tried"] == [] and row(cell, repo) is None, (PRS[repo]["tried"], row(cell, repo)))

    async def _new(name, **kw):
        return ticket(cell, name, **kw)

    await none("first", lambda u, t, r: finish(r), "a first review without a decision", fix=False)
    await none("approved-before", lambda u, t, r: (finish(r, "APPROVED"), PRS[r].update(head=next(HEADS)), finish(r)),
               "nor when CodeRabbit had only approved an earlier commit", fix=False)
    await none("draft", lambda u, t, r: (PRS[r].update(draft=True), finish(r)), "a draft")
    await none("skipped", lambda u, t, r: finish(r, conclusion="skipped"), "a commit CodeRabbit skipped")
    await none("limited", lambda u, t, r: finish(r, conclusion="neutral"), "a review that did not finish")
    await none("silent", lambda u, t, r: None, "a commit CodeRabbit has not looked at")
    await none("dismissed", lambda u, t, r: finish(r, "DISMISSED"), "a decision someone dismissed")
    await none("agreed", lambda u, t, r: finish(r, "APPROVED"), "a commit it approved")
    MERGES.clear()
    await none("closed", lambda u, t, r: (finish(r), PRS[r].update(state="closed")), "a closed pull request")
    await none("other", lambda u, t, r: (finish(r), cell.store.set_project_choice(u, "review", "tares", {}, by="test")),
               "a project that has another reviewer now")
    uid, tid, repo = await fixed(cell, "elsewhere")
    await at(cell, 1, uid, tid)
    cell.store.update_ticket(tid, stage="doing")
    finish(repo)
    await at(cell, 2, uid, tid)
    ck("a ticket that left review", PRS[repo]["tried"] == [])
    ck("nothing merged by a request", MERGES == [], MERGES)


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
