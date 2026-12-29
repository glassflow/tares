# Tares enterprise licence, see ee/LICENSE
"""A CodeRabbit approval has to stand for 60 seconds before a pull request merges on it (TR-1971).

CodeRabbit has withdrawn its own approval 13 and 40 seconds after giving it (TR-1969). The wait runs
from when Tares first saw that approval of that commit, which is on the ticket's review round, so it
survives polling and a restart. Right before the merge call the pull request's head and the review are
read again.

The real adapter, store, pull request refresh and merge queue; a fake GitHub and a controlled clock.
A restart closes the store and opens it again from its files.

Run: .venv/bin/python ee/tests/test_coderabbit_wait.py
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="tares-coderabbit-wait-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "home")

import httpx  # noqa: E402
from sqlalchemy import event  # noqa: E402

from tares import factory, factory_api, factory_github, licence, merge_queue  # noqa: E402
from tares.integrations import hooks, registry  # noqa: E402
from tares.store import Store  # noqa: E402
from tares_ee.integrations import coderabbit as cr  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── the clock ────────────────────────────────────────────────────────────────
T0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=timezone.utc)
CLOCK = {"s": 0.0}


def now():
    return T0 + timedelta(seconds=CLOCK["s"])


for _name, _mod in list(sys.modules.items()):
    if _name.startswith("tares") and hasattr(_mod, "now_utc"):
        _mod.now_utc = now


# ── the fake GitHub ──────────────────────────────────────────────────────────
PRS = {}            # repo -> {head, state, merged, reviews, down, checks}; checks is None for one finished check
MERGES = []         # (repo, sha, second), every merge GitHub made
ASKED = []          # (repo, sha), every merge call, also a refused one
ON_READ = {}        # repo -> a function called at each read of the reviews
SLOW = {}           # repo -> an Event the next read of the reviews waits for, with the answer it already has


def check(head, number=1, status="completed", started="2026-12-16T09:00:00Z", rid=2):
    """A check run of CodeRabbit for a pull request, as GitHub gives it."""
    return {"id": rid, "name": cr.CHECK_NAME, "status": status, "head_sha": head, "started_at": started,
            "conclusion": "success" if status == "completed" else None, "app": {"id": cr.APP_ID},
            "output": {"title": "Finished" if status == "completed" else "Review in progress"}, "pull": number}


async def handler(req: httpx.Request):
    p, method = req.url.path.strip("/").split("/"), req.method
    if len(p) < 4 or p[0] != "repos" or f"{p[1]}/{p[2]}" not in PRS:
        return httpx.Response(404, json={})
    repo, what = f"{p[1]}/{p[2]}", p[3]
    pr = PRS[repo]
    if what == "pulls" and method == "PUT" and p[-1] == "merge":
        sha = json.loads(req.content or b"{}").get("sha")
        ASKED.append((repo, sha))
        if sha != pr["head"]:
            return httpx.Response(409, json={"message": "Head branch was modified."})
        MERGES.append((repo, sha, CLOCK["s"]))
        pr.update(merged=True, state="closed")
        return httpx.Response(200, json={"merged": True, "sha": "c" * 40})
    if what == "pulls" and p[-1] == "reviews":
        if repo in ON_READ:
            ON_READ[repo]()
        got = httpx.Response(502, json={}) if pr["down"] else httpx.Response(200, json=pr["reviews"])
        if repo in SLOW:
            await SLOW.pop(repo).wait()
        return got
    if what == "pulls" and p[-1] == "comments" and "comments" in pr:
        return pr["comments"]
    if what == "pulls" and p[-1] in ("files", "comments"):
        return httpx.Response(200, json=[])
    if what == "pulls" and len(p) == 5:
        return httpx.Response(200, json={
            "number": 1, "title": "PR", "state": pr["state"], "merged": pr["merged"], "draft": False,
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
        runs += [{**r, "pull_requests": [{"number": r["pull"], "url": f"https://api.github.com/repos/{repo}/pulls/{r['pull']}"}]}
                 for r in (pr["checks"] if pr["checks"] is not None else [check(p[4])])]
        if "check_name" in req.url.params:
            runs = runs[1:]
        return httpx.Response(200, json={"total_count": len(runs), "check_runs": runs})
    return httpx.Response(404, json={})


factory_github._transport = httpx.MockTransport(handler)


async def rails(stage, project, payload, ticket=""):
    return []


hooks.run = rails
IDS = iter(range(7001, 8000))
HEADS = iter(f"{n:x}".ljust(40, "0") for n in range(0xd00, 0xe00))


def approve(repo, state="APPROVED"):
    """CodeRabbit submits a review on the head; its id."""
    pr = PRS[repo]
    rid = next(IDS)
    pr["reviews"].append({"id": rid, "state": state, "commit_id": pr["head"], "body": "",
                          "user": {"id": cr.BOT_USER_ID, "login": "coderabbitai[bot]", "type": "Bot"},
                          "submitted_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "html_url": f"https://x/{rid}"})
    return str(rid)


def dismiss(repo):
    """GitHub rewrites a dismissed review in place."""
    PRS[repo]["reviews"][-1]["state"] = "DISMISSED"


class Cell:
    def __init__(self):
        self.path = os.path.join(_TMP, "cell")
        self.store = Store(self.path)

    def restart(self):
        self.store.close()
        registry.load(refresh=True)
        self.store = Store(self.path)


def ticket(cell, name, gate="coderabbit", autonomy="L4-ship"):
    """A ticket in review with pull request 1 of its own repo."""
    s, uid, repo, head = cell.store, f"uc_{name}", f"acme/{name}", next(HEADS)
    s.create_project(uid, name, goal="A project for the test")
    s.set_project_kind(uid, "software_factory")
    s.set_handover(uid, [{"path": "/w/a", "name": name}], autonomy, None, now(), person_id=PERSON["id"])
    s.set_project_choice(uid, "ci", "github", {}, by="test")
    s.set_project_choice(uid, "review", gate, {}, by="test")
    tid = s.create_ticket(uid, "tares", "Work", repo=repo)
    PRS[repo] = {"head": head, "state": "open", "merged": False, "reviews": [], "down": False, "checks": None}
    s.update_ticket(tid, stage="review", pr={"url": f"https://github.com/{repo}/pull/1", "number": 1, "repo": repo,
                                             "head": head})
    CLOCK["s"] = 0
    return uid, tid, repo


async def at(cell, second, uid, tid):
    """One pass of the pull request sync at `second`: the refresh, then the merge queue."""
    CLOCK["s"] = second
    s = cell.store
    t = s.get_ticket(uid, tid)
    await factory_api._refresh_one(s, uid, {**t, "pr": {**t["pr"], "checked_at": None}}, asyncio.Semaphore(4),
                                   factory_api.outside_gate(s, uid), s.last_reviews([tid]).get(tid))
    await merge_queue.tick(s)


def merged(repo):
    return [(sha, sec) for r, sha, sec in MERGES if r == repo]


def rounds(cell, tid):
    return [(r["source_id"], r["verdict"], r["head"], (r["at"] - T0).total_seconds(), bool(r["withdrawn_at"]))
            for r in cell.store.ticket_reviews(tid)]


async def reason(cell, repo):
    return "; ".join((await merge_queue.merge_ready(cell.store, f"{repo}#1"))["reasons"])


async def main(cell):
    print("== an approval that stands ==")
    uid, tid, repo = ticket(cell, "stands")
    head = PRS[repo]["head"]
    rid = approve(repo)
    for s in (0, 5, 13, 30, 40, 59, 59.9):
        await at(cell, s, uid, tid)
    ck("nothing merges before 60 seconds", merged(repo) == [], MERGES)
    ck("one round holds the review id, the full head and when it was first seen, however often it is read",
       rounds(cell, tid) == [(rid, "pass", head, 0.0, False)], rounds(cell, tid))
    said = await reason(cell, repo)
    ck("the reason says what it waits for", said == f"CodeRabbit approved {head[:7]}; Tares merges once the approval "
       "has stood for 60 seconds", said)
    await at(cell, 60, uid, tid)
    ck("at 60 seconds the approved commit merges, once", merged(repo) == [(head, 60)], MERGES)
    await at(cell, 70, uid, tid)
    ck("and only once", len(merged(repo)) == 1)

    for sec in (13, 40):
        print(f"== withdrawn after {sec} seconds ==")
        uid, tid, repo = ticket(cell, f"gone{sec}")
        approve(repo)
        await at(cell, 0, uid, tid)
        CLOCK["s"] = sec
        dismiss(repo)
        for s in (sec, 59, 60, 61, 300):
            await at(cell, s, uid, tid)
        ck("seen while waiting: never merged", merged(repo) == [] and rounds(cell, tid)[0][4], rounds(cell, tid))
        uid, tid, repo = ticket(cell, f"late{sec}")
        approve(repo)
        await at(cell, 0, uid, tid)
        CLOCK["s"] = sec
        dismiss(repo)
        await at(cell, 120, uid, tid)
        ck("seen only at the next sync, past the 60 seconds: never merged", merged(repo) == [], MERGES)
        again = approve(repo)
        await at(cell, 130, uid, tid)
        await at(cell, 189, uid, tid)
        ck("a new approval waits from when it was first seen itself", merged(repo) == []
           and rounds(cell, tid)[-1][0] == again and rounds(cell, tid)[-1][3] == 130, rounds(cell, tid))
        await at(cell, 190, uid, tid)
        ck("and merges after its own 60 seconds", [s for _, s in merged(repo)] == [190], MERGES)

    print("== replaced by another approval of the same commit ==")
    uid, tid, repo = ticket(cell, "again")
    first = approve(repo)
    await at(cell, 0, uid, tid)
    CLOCK["s"] = 50
    second = approve(repo)
    await at(cell, 50, uid, tid)
    await at(cell, 60, uid, tid)
    await at(cell, 109, uid, tid)
    ck("the first one's wait does not count for it", merged(repo) == []
       and [(r[0], r[3]) for r in rounds(cell, tid)] == [(first, 0), (second, 50)], rounds(cell, tid))
    await at(cell, 110, uid, tid)
    ck("60 seconds after the second it merges", [s for _, s in merged(repo)] == [110], MERGES)

    print("== a request for changes takes its place ==")
    uid, tid, repo = ticket(cell, "asks")
    approve(repo)
    await at(cell, 0, uid, tid)
    CLOCK["s"] = 40
    approve(repo, "CHANGES_REQUESTED")
    await at(cell, 60, uid, tid)
    ck("nothing merges and the ticket goes to changes", merged(repo) == []
       and cell.store.get_ticket(uid, tid)["stage"] == "changes", cell.store.get_ticket(uid, tid)["stage"])

    print("== a new commit during the wait ==")
    uid, tid, repo = ticket(cell, "push")
    old = PRS[repo]["head"]
    approve(repo)
    await at(cell, 0, uid, tid)
    new = PRS[repo]["head"] = next(HEADS)
    await at(cell, 60, uid, tid)
    ck("the approval of the commit before does not count", merged(repo) == [])
    CLOCK["s"] = 70
    approve(repo)
    await at(cell, 70, uid, tid)
    await at(cell, 129, uid, tid)
    ck("the new commit's approval has a wait of its own", merged(repo) == [])
    await at(cell, 130, uid, tid)
    ck("then the new commit merges, never the old one", merged(repo) == [(new, 130)] and (repo, old) not in ASKED, MERGES)

    print("== a restart during the wait ==")
    uid, tid, repo = ticket(cell, "restart")
    rid = approve(repo)
    await at(cell, 0, uid, tid)
    await at(cell, 30, uid, tid)
    cell.restart()
    await at(cell, 31, uid, tid)
    await at(cell, 59, uid, tid)
    ck("the wait goes on from the first sight", merged(repo) == [] and [(r[0], r[3]) for r in rounds(cell, tid)]
       == [(rid, 0)], rounds(cell, tid))
    cell.restart()
    await at(cell, 60, uid, tid)
    ck("and is over at 60 seconds, not later", [s for _, s in merged(repo)] == [60], MERGES)
    uid, tid, repo = ticket(cell, "down")
    approve(repo)
    await at(cell, 0, uid, tid)
    cell.store.close()
    dismiss(repo)
    cell.restart()
    await at(cell, 600, uid, tid)
    ck("withdrawn while Tares was down: never merged", merged(repo) == [])

    print("== the last read before the merge call ==")

    def last_read(uid, repo, act):
        """`act` runs at the second read of the reviews after the queue took the claim: the last one."""
        seen = {"n": 0}

        def on_read():
            if any(r["state"] == "merging" for r in cell.store.merge_queue_list(repo, "main")):
                seen["n"] += 1
                if seen["n"] == 2:
                    act()
        ON_READ[repo] = on_read
        return seen

    for name, act, words in (
            ("dismissed", lambda repo: dismiss(repo), "no longer approves"),
            ("replaced", lambda repo: approve(repo), "has stood for 60 seconds"),
            ("moved", lambda repo: PRS[repo].update(head=next(HEADS)), "new commit"),
            ("unread", lambda repo: PRS[repo].update(down=True), "could not be read")):
        uid, tid, repo = ticket(cell, f"last-{name}")
        approve(repo)
        await at(cell, 0, uid, tid)
        seen = last_read(uid, repo, lambda: act(repo))
        await at(cell, 60, uid, tid)
        got = [(r["state"], r["reason"]) for r in cell.store.merge_queue_list(repo, "main")]
        ck(f"{name}: GitHub is not asked to merge, and the row says why", seen["n"] >= 2
           and not [x for x in ASKED if x[0] == repo] and len(got) == 1 and got[0][0] == "queued" and words in got[0][1],
           (seen, got))
        ON_READ.pop(repo)
    await at(cell, 100, uid, tid)
    ck("while GitHub cannot confirm the review it stays held", merged(repo) == [])
    PRS[repo]["down"] = False
    await at(cell, 110, uid, tid)
    ck("once it can, the same approval merges without a new wait", [s for _, s in merged(repo)] == [110], MERGES)

    print("== a person's yes ==")
    uid, tid, repo = ticket(cell, "person", autonomy="L3-review")
    approve(repo)
    await at(cell, 0, uid, tid)
    await at(cell, 59, uid, tid)
    ck("nobody is asked during the wait", cell.store.merge_queue_list(repo, "main") == [])
    await at(cell, 60, uid, tid)
    ck("the person is asked after it", [r["state"] for r in cell.store.merge_queue_list(repo, "main")]
       == ["waiting_approval"], cell.store.merge_queue_list(repo, "main"))

    print("== first seen by the queue, not by the refresh ==")
    uid, tid, repo = ticket(cell, "queue")
    rid = approve(repo)
    CLOCK["s"] = 7
    await asyncio.gather(*(merge_queue.merge_ready(cell.store, f"{repo}#1") for _ in range(5)))
    ck("the wait starts there, with one round", [(r[0], r[3]) for r in rounds(cell, tid)] == [(rid, 7)], rounds(cell, tid))

    print("== what does not open the gate does not reach the merge call ==")

    def other_check(repo, head):
        PRS[repo]["checks"] = [check(head, number=22)]

    def overlap(repo, head):
        PRS[repo]["checks"] = [check(head, status="in_progress", started="2026-12-16T09:00:00Z", rid=2),
                               check(head, started="2026-12-16T09:01:00Z", rid=3)]

    def untimed(repo, head):
        approve(repo, "CHANGES_REQUESTED")
        del PRS[repo]["reviews"][-1]["submitted_at"]

    def untimed_dismissal(repo, head):
        approve(repo, "DISMISSED")
        del PRS[repo]["reviews"][-1]["submitted_at"]

    for name, act in (("the only finished check is for pull request 22", other_check),
                      ("an earlier review of the commit still runs", overlap),
                      ("changes asked for after the approval, without a time", untimed),
                      ("a dismissal after the approval, without a time", untimed_dismissal)):
        for when in ("from the start", "after the approval was seen"):
            uid, tid, repo = ticket(cell, f"p1-{act.__name__.replace('_', '-')}-{when.split()[0]}")
            approve(repo)
            if when == "from the start":
                act(repo, PRS[repo]["head"])
            await at(cell, 0, uid, tid)
            if when != "from the start":
                act(repo, PRS[repo]["head"])
            for s in (60, 180, 600):
                await at(cell, s, uid, tid)
            ck(f"{name}, {when}: no merge call", [x for x in ASKED if x[0] == repo] == [], ASKED[-1:])
    PRS[repo]["reviews"].pop()
    await at(cell, 720, uid, tid)
    ck("the same pull request with complete data merges", [s for _, s in merged(repo)] == [720], MERGES[-1:])

    print("== a slow read of an approval that was replaced meanwhile ==")

    async def refresh(second, uid, tid):
        CLOCK["s"] = second
        t = cell.store.get_ticket(uid, tid)
        await factory_api._refresh_one(cell.store, uid, {**t, "pr": {**t["pr"], "checked_at": None}}, asyncio.Semaphore(4),
                                       factory_api.outside_gate(cell.store, uid), cell.store.last_reviews([tid]).get(tid))

    async def ready(second, uid, tid):
        CLOCK["s"] = second
        return await merge_queue.merge_ready(cell.store, f"{cell.store.get_ticket(uid, tid)['repo']}#1")

    async def paused(read, uid, tid, repo):
        """`read` started at second 0, stopped once GitHub has answered it."""
        gate = SLOW[repo] = asyncio.Event()
        going = asyncio.create_task(read(0, uid, tid))
        while repo in SLOW:
            await asyncio.sleep(0.01)
        return going, gate

    for slow, quick in ((refresh, ready), (ready, refresh), (refresh, refresh), (ready, ready)):
        names = f"{slow.__name__} slow, {quick.__name__} quick"
        for before in (False, True):
            uid, tid, repo = ticket(cell, f"slow-{slow.__name__}-{quick.__name__}-{before}".lower())
            a = approve(repo)
            if before:
                await refresh(0, uid, tid)
            going, gate = await paused(slow, uid, tid, repo)
            CLOCK["s"] = 1
            b = approve(repo)
            other = asyncio.create_task(quick(1, uid, tid))
            await asyncio.wait({other}, timeout=5)       # done at once, unless it waits for the slow one
            CLOCK["s"] = 5
            gate.set()
            await asyncio.gather(going, other)
            ck(f"{names}{', the first approval on record' if before else ''}: the late answer is not recorded",
               [(r[0], r[3]) for r in rounds(cell, tid)] == ([(a, 0)] if before else []) + [(b, 1)], rounds(cell, tid))
            for s in (10, 30, 60.9):
                await at(cell, s, uid, tid)
            held = merged(repo) == []
            got = await ready(61, uid, tid)
            ck("at second 61 its one round is from second 1 and its wait is over, not before", held and got["ready"]
               and [r[3] for r in rounds(cell, tid) if r[0] == b] == [1], (got["reasons"], rounds(cell, tid)))
            c = approve(repo)
            await refresh(62, uid, tid)
            got = await ready(121, uid, tid)
            ck("a new approval after it has a timer of its own", not got["ready"] and rounds(cell, tid)[-1][0] == c
               and rounds(cell, tid)[-1][3] == 62 and (await ready(122, uid, tid))["ready"], rounds(cell, tid))

    print("== a crash while the ticket moves ==")

    class Crash(Exception):
        pass

    def crash_on(stage):
        """The next line of the ticket history about a move to `stage` fails, as a process that ends
        there would: what was committed before it stays."""
        hit = []

        def stop(conn, cursor, statement, params, context, many):
            if statement.startswith("INSERT INTO ticket_history") and "'stage'" in repr(params) and repr(stage) in repr(params):
                hit.append(1)
                raise Crash()
        event.listen(cell.store.sessions_db.engine, "before_cursor_execute", stop)
        return hit

    def moves(tid):
        return [h["value"] for h in cell.store.ticket_history(tid) if h["field"] == "stage"]

    async def crashed(second, uid, tid, hit):
        try:
            await refresh(second, uid, tid)
        except Crash:
            pass
        assert hit, "the fault was not reached"
        cell.restart()

    uid, tid, repo = ticket(cell, "crash-changes")
    approve(repo, "CHANGES_REQUESTED")
    await crashed(0, uid, tid, crash_on("changes"))
    ck("the stage and who moved it are written together or not at all",
       (cell.store.get_ticket(uid, tid)["stage"], moves(tid)) in (("review", []), ("changes", ["changes"])),
       (cell.store.get_ticket(uid, tid)["stage"], moves(tid)))
    await refresh(10, uid, tid)
    ck("after a restart the ticket is in changes, with one round", cell.store.get_ticket(uid, tid)["stage"] == "changes"
       and moves(tid) == ["changes"] and len(rounds(cell, tid)) == 1, (moves(tid), rounds(cell, tid)))
    CLOCK["s"] = 20
    approve(repo)
    await refresh(20, uid, tid)
    await refresh(30, uid, tid)
    ck("an approval of the same commit brings it back to review, once",
       cell.store.get_ticket(uid, tid)["stage"] == "review" and moves(tid) == ["changes", "review"],
       (cell.store.get_ticket(uid, tid)["stage"], moves(tid)))
    await at(cell, 80, uid, tid)
    ck("and it merges after its wait", [s for _, s in merged(repo)] == [80], MERGES[-1:])

    uid, tid, repo = ticket(cell, "crash-review")
    approve(repo, "CHANGES_REQUESTED")
    await refresh(0, uid, tid)
    CLOCK["s"] = 10
    approve(repo)
    await crashed(10, uid, tid, crash_on("review"))
    await refresh(20, uid, tid)
    await refresh(30, uid, tid)
    ck("a crash on the way back: it is in review after the next read, moved once",
       cell.store.get_ticket(uid, tid)["stage"] == "review" and moves(tid) == ["changes", "review"]
       and len(rounds(cell, tid)) == 2, (cell.store.get_ticket(uid, tid)["stage"], moves(tid), rounds(cell, tid)))

    for who, role in (("priya", "person"), ("reviewer-1", "reviewer"), ("merge queue", "merge_queue")):
        uid, tid, repo = ticket(cell, f"by-{role.replace('_', '-')}")
        cell.store.update_ticket(tid, stage="changes", stage_reason="please fix")
        cell.store.add_ticket_history(tid, uid, "stage", "changes", "please fix", who, role, now())
        approve(repo)
        await refresh(0, uid, tid)
        cell.restart()
        await refresh(10, uid, tid)
        ck(f"a ticket sent to changes by {who} stays there", cell.store.get_ticket(uid, tid)["stage"] == "changes"
           and moves(tid) == ["changes"] and rounds(cell, tid) == [], moves(tid))

    print("== GitHub refuses the review's comments, and gives them after a restart ==")
    uid, tid, repo = ticket(cell, "refused")
    rid = approve(repo, "CHANGES_REQUESTED")
    PRS[repo]["comments"] = httpx.Response(403, json={"message": "Resource not accessible by integration"})
    for s in (0, 120):
        await at(cell, s, uid, tid)
    r = cell.store.ticket_reviews(tid)
    ck("the request is on record with one finding that points at the review, and says what is missing",
       len(r) == 1 and [f["state"] for f in r[0]["findings"]] == ["open"] and f"https://x/{rid}" in r[0]["findings"][0]["text"]
       and "could not read" in (r[0]["not_verified"] or "") and cell.store.get_ticket(uid, tid)["stage"] == "changes", r)
    bot = {"id": cr.BOT_USER_ID, "login": "coderabbitai[bot]", "type": "Bot"}
    PRS[repo]["comments"] = httpx.Response(200, json=[
        {"id": n, "pull_request_review_id": int(rid), "user": bot, "path": f"src/{w}.py", "line": n, "body": f"**{w}**",
         "html_url": f"https://x/c{n}"} for n, w in ((11, "total"), (12, "date"))])
    cell.restart()
    for s in (240, 360):
        await at(cell, s, uid, tid)
    r = cell.store.ticket_reviews(tid)
    ck("both findings are on that round then, once, with their file and line",
       len(r) == 1 and [(f["label"], f["text"].split(" (")[0], f["state"]) for f in r[0]["findings"]]
       == [("F1", "src/total.py:11: total", "open"), ("F2", "src/date.py:12: date", "open")] and r[0]["not_verified"] is None, r)
    ck("with one bounce and one move, and nothing merges", cell.store.bounce_of(tid)["count"] == 1
       and moves(tid) == ["changes"] and merged(repo) == [], (cell.store.bounce_of(tid), moves(tid)))
    approve(repo)
    for s in (480, 545):
        await at(cell, s, uid, tid)
    ck("an approval closes them and the commit merges after its wait", cell.store.open_findings(tid) == []
       and [s for _, s in merged(repo)] == [545], (cell.store.open_findings(tid), merged(repo)))

    print("== a project with the Tares reviewer ==")
    uid, tid, repo = ticket(cell, "crew", gate="tares")
    approve(repo)
    cell.store.add_review(uid, tid, None, PRS[repo]["head"], "pass", "read it", "", "reviewer-1", [], {},
                          factory.finding_kind, now())
    await at(cell, 0, uid, tid)
    ck("merges at once on its own reviewer's pass", [s for _, s in merged(repo)] == [0], MERGES)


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
cell.store.close()
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
