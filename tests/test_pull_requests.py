"""Pull requests have a table of their own, and the merge queue finds them there (TR-1833).

One in-process cell, GitHub a fake behind `factory_github._transport`. Covered:
 - the writers of a pull request's row: a ticket linked to it by set_stage (with its GitHub read),
   the PR refresh's branch match and its re-read (`factory_api._refresh`, `_refresh_one`), a merge
   (`mark_merged`), GitHub's pull_request deliveries (a new commit, merged, closed; an older delivery
   does not undo a newer one; a pull request no ticket links gets no row), a review round
   (`add_review`), and the recorded checks of a project whose CI is local;
 - the merge queue's entry step on the table: a ready pull request is queued, one not reviewed waits,
   one reviewed whose CI fails goes back to its builder; after a new commit it enters for the new
   head; one merged outside Tares or closed without merging is not looked at, nor is a milestone
   branch, with no GitHub read for any of the three;
 - growth: a tick on a cell with 2000 finished tickets makes the same statements as on a cell with
   ten, and its gather reads the same tickets.

Run: .venv/bin/python tests/test_pull_requests.py
With Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python tests/test_pull_requests.py
"""
import asyncio
import os
import re
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-pull-requests-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-pull-requests"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx
from sqlalchemy import event

from tares import factory as factory_mod
from tares import factory_api, factory_github, github_events, github_webhook, merge_queue
from tares.envelope import Envelope
from tares.integrations import hooks, registry
from tares.integrations.ci import CISource
from tares.integrations.review import ReviewGate
from tares.integrations.types import CIState, Verdict
from tares.store import Store, now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


PRS = {}            # (repo, number) -> {head, branch, base, state, merged, draft}
CALLS = []          # (method, path) of every GitHub call
NOT_APPROVED = set()
CI_FAIL = set()


def sha(n, v=0):
    return (f"{n:04d}{v:04d}" + "ab" * 20)[:40]


def handler(req: httpx.Request):
    path, method = req.url.path, req.method
    CALLS.append((method, path))
    hdr = {"x-ratelimit-remaining": "4000"}
    p = path.strip("/").split("/")
    if len(p) < 4 or p[0] != "repos":
        return httpx.Response(404, json={}, headers=hdr)
    repo = f"{p[1]}/{p[2]}"
    if p[3] == "pulls" and method == "GET" and len(p) == 5:
        pr = PRS.get((repo, int(p[4])))
        if pr is None:
            return httpx.Response(404, json={}, headers=hdr)
        return httpx.Response(200, headers=hdr, json={
            "number": int(p[4]), "title": "PR", "state": pr["state"], "merged": pr["merged"],
            "draft": pr["draft"], "html_url": f"https://github.com/{repo}/pull/{p[4]}",
            "head": {"sha": pr["head"], "ref": pr["branch"], "repo": {"full_name": repo}},
            "base": {"ref": pr["base"]}, "mergeable": True, "mergeable_state": "clean"})
    if p[3] == "pulls" and method == "GET" and p[-1] == "files":
        return httpx.Response(200, json=[], headers=hdr)
    if p[3] == "commits":
        key = "statuses" if p[-1] == "status" else "check_runs"
        return httpx.Response(200, json={key: []}, headers=hdr)
    if p[3] == "compare":
        return httpx.Response(200, json={"behind_by": 0, "ahead_by": 1, "files": []}, headers=hdr)
    return httpx.Response(404, json={}, headers=hdr)


factory_github._transport = httpx.MockTransport(handler)


class FakeReview(ReviewGate):
    name = "fakerev"
    title = "Fake review"

    def __init__(self, store=None):
        self.store = store

    async def verdict(self, pr):
        if (pr.repo, pr.number) in NOT_APPROVED:
            return Verdict(state="none", head=pr.head)
        return Verdict(state="approved", head=pr.head, by="Fake", summary="Looks good")


class FakeCI(CISource):
    name = "fakeci"
    title = "Fake CI"

    def __init__(self, store=None):
        self.store = store

    async def state(self, pr, required):
        if (pr.repo, pr.number) in CI_FAIL:
            return CIState(state="failure", head=pr.head, failing=["test"])
        return CIState(state="success", head=pr.head)


async def no_rails(stage, project, payload, ticket=""):
    return []


hooks.run = no_rails


def setup_project(store, person, name, review="fakerev", ci="fakeci"):
    uid = "uc_" + re.sub(r"[^a-z0-9]", "", name)
    store.create_project(uid, name, goal="A project for the test")
    store.set_project_kind(uid, "software_factory")
    store.set_handover(uid, [{"path": "/w/a", "name": name}], "L4-ship", None, now_utc(),
                       person_id=person["id"])
    if review:
        store.set_project_choice(uid, "review", review, {}, by="test")
    store.set_project_choice(uid, "ci", ci, {}, by="test")
    return uid


def linked(store, uid, repo, n, stage="review", branch=None, title=None):
    """A ticket in `stage` linked to repo#n, as a builder's set_stage leaves it."""
    tid = store.create_ticket(uid, "tares", title or f"T {repo}#{n}", repo=repo)
    PRS[(repo, n)] = {"head": sha(n), "branch": branch or f"factory/{tid}", "base": "main",
                      "state": "open", "merged": False, "draft": False}
    store.update_ticket(tid, stage=stage, pr={"url": f"https://github.com/{repo}/pull/{n}",
                                              "number": n, "repo": repo, "head": sha(n),
                                              "branch": PRS[(repo, n)]["branch"]})
    return tid


def deliver(store, repo, n, action, head, branch, state="open", merged=False, at=None, base="main"):
    """A GitHub App pull_request delivery, through the webhook's after_store."""
    at = at or now_utc()
    payload = {"action": action, "repository": {"full_name": repo}, "pull_request": {
        "number": n, "state": state, "merged": merged, "draft": False, "title": "PR",
        "head": {"sha": head, "ref": branch}, "base": {"ref": base},
        "html_url": f"https://github.com/{repo}/pull/{n}", "updated_at": at.isoformat()}}
    built = github_events.build("pull_request", payload)
    env = Envelope(source="github", source_type="event_stream", key_value=built["key"],
                   event_type="pull_request", text=built["text"], event_time=built["event_time"],
                   payload=payload, labels=built["labels"])
    github_webhook.after_store(store, "github", [env])


def calls_for(repo, n):
    return [c for c in CALLS if f"/repos/{repo}/pulls/{n}" in c[1]]


async def writers(app, store, person):
    from tares.daemon import make_app  # noqa: F401 - the app is built by the caller
    root = {"Authorization": f"Bearer {TOKEN}"}
    cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=root)
    uid = setup_project(store, person, "writers")

    print("== set_stage with a pull request writes its row ==")
    tid = store.create_ticket(uid, "tares", "Link me", repo="o/Writers")
    store.update_ticket(tid, stage="doing")
    PRS[("o/Writers", 1)] = {"head": sha(1), "branch": "factory/T1", "base": "main", "state": "open",
                             "merged": False, "draft": True}
    r = await cx.post(f"/api/projects/{uid}/tickets/{tid}/stage",
                      json={"stage": "review", "pr": "o/Writers#1"})
    row = store.pull_request("o/writers", 1)
    ck("the stage call answers", r.status_code == 200, r.text[:300])
    ck("the row names the project and the ticket, and GitHub's facts",
       row and row["project"] == uid and row["ticket"] == tid and row["repo"] == "o/writers"
       and row["repo_name"] == "o/Writers" and row["branch"] == "factory/T1" and row["base"] == "main"
       and row["head"] == sha(1) and row["state"] == "open" and row["draft"] is True
       and row["synced_at"] is not None, row)
    ck("the same pull request any case of the repo is the same row", store.pull_request("O/WRITERS", 1) == row)

    print("== the refresh: a branch match, then a re-read ==")
    t2 = store.create_ticket(uid, "tares", "Match me", repo="o/Writers")
    store.update_ticket(t2, stage="doing")
    lab = factory_mod.label(store.get_ticket(uid, t2))
    PRS[("o/Writers", 2)] = {"head": sha(2), "branch": f"factory/{lab}", "base": "main",
                             "state": "open", "merged": False, "draft": False}
    store.record_pr_events([{"delivery_id": "d-2", "repo": "o/Writers", "number": 2,
                             "branch": f"factory/{lab}", "action": "opened", "at": now_utc()}])
    await factory_api._refresh(store, uid)
    row = store.pull_request("o/Writers", 2)
    ck("the branch match links the ticket and makes its row, read from GitHub",
       row and row["ticket"] == t2 and row["project"] == uid and row["head"] == sha(2)
       and row["branch"] == f"factory/{lab}", row)
    PRS[("o/Writers", 2)]["head"] = sha(2, 1)
    cur = store.get_ticket(uid, t2)
    store.update_ticket(t2, pr={**cur["pr"], "checked_at": (now_utc() - timedelta(hours=2)).isoformat()})
    await factory_api._refresh(store, uid)
    ck("a re-read of a stale pull request moves the row to its new head",
       store.pull_request("o/Writers", 2)["head"] == sha(2, 1), store.pull_request("o/Writers", 2))

    print("== a merge seen by Tares ==")
    t = store.get_ticket(uid, t2)
    await factory_api.mark_merged(store, uid, t, "test", pr={**t["pr"], "merged": True, "state": "closed",
                                                            "checked_at": now_utc().isoformat()})
    ck("mark_merged leaves the row merged", store.pull_request("o/Writers", 2)["state"] == "merged")

    print("== GitHub's deliveries ==")
    deliver(store, "o/Writers", 1, "synchronize", sha(1, 5), "factory/T1")
    ck("a new commit moves the head", store.pull_request("o/Writers", 1)["head"] == sha(1, 5))
    deliver(store, "o/Writers", 1, "synchronize", sha(1, 3), "factory/T1",
            at=now_utc() - timedelta(minutes=10))
    ck("an older delivery arriving late does not undo it", store.pull_request("o/Writers", 1)["head"] == sha(1, 5))
    old = (now_utc() - timedelta(minutes=5)).isoformat()
    t1 = store.get_ticket(uid, tid)
    store.update_ticket(tid, pr={**t1["pr"], "head": sha(1, 2), "checked_at": old})
    ck("nor does a ticket's older read", store.pull_request("o/Writers", 1)["head"] == sha(1, 5))
    deliver(store, "o/Writers", 1, "ready_for_review", sha(1, 5), "factory/T1")
    ck("ready for review: no longer a draft", store.pull_request("o/Writers", 1)["draft"] is False)
    t3 = linked(store, uid, "o/Writers", 3)
    deliver(store, "o/Writers", 3, "closed", sha(3), PRS[("o/Writers", 3)]["branch"], state="closed")
    ck("closed without merging is closed", store.pull_request("o/Writers", 3)["state"] == "closed")
    t4 = linked(store, uid, "o/Writers", 4)
    deliver(store, "o/Writers", 4, "closed", sha(4), PRS[("o/Writers", 4)]["branch"], state="closed",
            merged=True)
    ck("closed and merged is merged", store.pull_request("o/Writers", 4)["state"] == "merged")
    deliver(store, "o/Writers", 99, "opened", sha(99), "feature/x")
    ck("a pull request no ticket links gets no row", store.pull_request("o/Writers", 99) is None)

    print("== a review round ==")
    store.add_review(uid, t3, "u", sha(3), "pass", "ok", "", "crew-reviewer", [], {},
                     factory_mod.finding_kind, now_utc())
    row = store.pull_request("o/Writers", 3)
    ck("a pass is the verdict approved on that head", row["review"] == "approved"
       and row["review_head"] == sha(3) and row["review_at"] is not None, row)
    store.add_review(uid, t3, "u", sha(3, 1), "block", "no", "", "crew-reviewer",
                     [{"severity": "P1", "file": "a", "line": 1, "blocking": True, "text": "x"}], {},
                     factory_mod.finding_kind, now_utc())
    row = store.pull_request("o/Writers", 3)
    ck("a block is changes on its head", row["review"] == "changes" and row["review_head"] == sha(3, 1), row)

    print("== recorded checks, on a project whose CI is local ==")
    lu = setup_project(store, person, "local ci", ci="local")
    store.set_required_checks(lu, ["pytest -q"], by="test")
    lt = linked(store, lu, "o/Local", 5)
    r = await cx.post(f"/api/projects/{lu}/tickets/{lt}/checks",
                      json={"command": "pytest -q", "result": "2 failed", "commit": sha(5)})
    row = store.pull_request("o/Local", 5)
    ck("the check call answers", r.status_code == 201, r.text[:300])
    ck("a failed required check makes CI failure on the head",
       row["ci"] == "failure" and row["ci_head"] == sha(5) and row["ci_at"] is not None, row)
    r = await cx.post(f"/api/projects/{lu}/tickets/{lt}/checks",
                      json={"command": "pytest -q", "result": "3 passed", "commit": sha(5)})
    row = store.pull_request("o/Local", 5)
    ck("a passing one moves it on (no session recording backs it yet: pending)",
       row["ci"] == "pending" and row["ci_head"] == sha(5), row)
    other = linked(store, uid, "o/Writers", 6)
    await cx.post(f"/api/projects/{uid}/tickets/{other}/checks",
                  json={"command": "pytest -q", "result": "1 passed", "commit": sha(6)})
    ck("a project on another CI keeps no CI from its checks", store.pull_request("o/Writers", 6)["ci"] is None)

    print("== a deleted project's rows go ==")
    store.delete_project(lu)
    ck("its pull request rows are deleted", store.pull_request("o/Local", 5) is None)
    await cx.aclose()
    del t4


async def review_fixes(store, person):
    print("== a pull request entered this tick waits for the ticket it depends on ==")
    uid = setup_project(store, person, "deps")
    repo = "o/Deps"
    first = store.create_ticket(uid, "tares", "A goes first", repo=repo)
    store.update_ticket(first, stage="doing")
    after = linked(store, uid, repo, 20)
    store.update_ticket(after, depends_on=[first])
    CALLS.clear()
    await merge_queue.tick(store)
    rows = {r["pr"]: r for r in store.merge_queue_list(repo, "main")}
    merges = [c for c in CALLS if c[0] == "PUT" and c[1].endswith("/pulls/20/merge")]
    ck("B enters and waits for A: no merge call", 20 in rows and not merges
       and "Waiting for" in (rows[20]["reason"] or "") and rows[20]["state"] == "queued",
       (rows.get(20), merges))

    print("== two tickets on one pull request ==")
    uid = setup_project(store, person, "shared")
    repo = "o/Shared"
    b = linked(store, uid, repo, 7)
    a = store.create_ticket(uid, "tares", "A, canceled", repo=repo)
    store.update_ticket(a, status="canceled", pr={**store.get_ticket(uid, b)["pr"],
                                                 "checked_at": now_utc().isoformat()})
    ck("a finished ticket's re-read leaves the link on the ticket still in the work",
       store.pull_request(repo, 7)["ticket"] == b, store.pull_request(repo, 7))
    repo2 = "o/Shared2"
    a2 = store.create_ticket(uid, "tares", "A, doing", repo=repo2)
    PRS[(repo2, 8)] = {"head": sha(8), "branch": "factory/x8", "base": "main", "state": "open",
                       "merged": False, "draft": False}
    snap = {"url": f"https://github.com/{repo2}/pull/8", "number": 8, "repo": repo2, "head": sha(8),
            "branch": "factory/x8"}
    store.update_ticket(a2, stage="doing", pr=snap)
    b2 = store.create_ticket(uid, "tares", "B, review", repo=repo2)
    store.update_ticket(b2, stage="review", pr=snap)
    await merge_queue.tick(store)
    ck("B enters whichever ticket wrote the pull request last",
       {r["pr"]: r["ticket"] for r in store.merge_queue_list(repo, "main")}.get(7) == b
       and {r["pr"]: r["ticket"] for r in store.merge_queue_list(repo2, "main")}.get(8) == b2,
       (store.merge_queue_list(repo, "main"), store.merge_queue_list(repo2, "main")))

    print("== a delivery and a read in the same second ==")
    uid = setup_project(store, person, "clock")
    repo = "o/Clock"
    t = linked(store, uid, repo, 30)
    store.update_ticket(t, pr={**store.get_ticket(uid, t)["pr"], "head": sha(30, 1),
                               "updated_at": "2026-11-29T10:00:00Z",
                               "checked_at": "2026-11-29T10:00:00.900000+00:00"})
    from datetime import datetime, timezone
    sec = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
    deliver(store, repo, 30, "synchronize", sha(30, 2), PRS[(repo, 30)]["branch"], at=sec)
    ck("a delivery GitHub stamped in the same second as the read is taken",
       store.pull_request(repo, 30)["head"] == sha(30, 2), store.pull_request(repo, 30))
    deliver(store, repo, 30, "synchronize", sha(30, 3), PRS[(repo, 30)]["branch"],
            at=sec - timedelta(seconds=1))
    ck("one a second older is not", store.pull_request(repo, 30)["head"] == sha(30, 2))

    print("== one key rule ==")
    from sqlalchemy import select as sel
    from tares.session_store.tables import tickets as tt
    with store.sessions_db.read() as c:
        keys = {(r[0], r[1]) for r in c.execute(sel(tt.c.pr_repo, tt.c.pr_number).where(
            tt.c.pr_repo.is_not(None)))}
    from tares.session_store.tables import pull_requests as pt
    with store.sessions_db.read() as c:
        rows = {(r[0], r[1]) for r in c.execute(sel(pt.c.repo, pt.c.number))}
    ck("every row's key is a ticket's pr_repo and pr_number", rows <= keys, rows - keys)
    ck("a lookup keys as the tickets do", store.pull_request("O/CLOCK", 30) is not None
       and store.pull_request(" o/Clock", 30) is None)


async def entry(store, person):
    uid = setup_project(store, person, "entry")
    repo = "o/Entry"
    ready = linked(store, uid, repo, 10)
    waits = linked(store, uid, repo, 11)
    NOT_APPROVED.add((repo, 11))
    failing = linked(store, uid, repo, 12)
    CI_FAIL.add((repo, 12))
    outside = linked(store, uid, repo, 13)
    closed = linked(store, uid, repo, 14)
    stone = linked(store, uid, repo, 15, branch="factory-modular/m1")
    deliver(store, repo, 13, "closed", sha(13), PRS[(repo, 13)]["branch"], state="closed", merged=True)
    PRS[(repo, 13)].update(state="closed", merged=True)
    deliver(store, repo, 14, "closed", sha(14), PRS[(repo, 14)]["branch"], state="closed")
    PRS[(repo, 14)].update(state="closed")
    CALLS.clear()
    print("== the tick, from the table ==")
    await merge_queue.tick(store)
    rows = {r["pr"]: r for r in store.merge_queue_list(repo, "main")}
    ck("a ready pull request is queued, or merged at L4-ship", 10 in rows and rows[10]["ticket"] == ready, rows)
    ck("one not reviewed waits: no row", 11 not in rows)
    ck("its row keeps the verdict and the CI merge_ready read",
       store.pull_request(repo, 11)["review"] == "none" and store.pull_request(repo, 11)["ci"] == "success",
       store.pull_request(repo, 11))
    sent = [h for h in store.ticket_history(failing) if h["field"] == "send_back"]
    ck("one reviewed whose CI fails goes back to its builder",
       12 not in rows and sent and store.get_ticket(uid, failing)["stage"] == "changes", sent)
    ck("merged outside Tares: no row and no GitHub read",
       13 not in rows and not calls_for(repo, 13), calls_for(repo, 13))
    ck("closed without merging: no row and no GitHub read",
       14 not in rows and not calls_for(repo, 14), calls_for(repo, 14))
    ck("a milestone branch: no row and no GitHub read", 15 not in rows and not calls_for(repo, 15),
       calls_for(repo, 15))
    print("== a new commit ==")
    PRS[(repo, 11)]["head"] = sha(11, 1)
    deliver(store, repo, 11, "synchronize", sha(11, 1), PRS[(repo, 11)]["branch"])
    NOT_APPROVED.discard((repo, 11))
    await merge_queue.tick(store)
    rows = {r["pr"]: r for r in store.merge_queue_list(repo, "main")}
    ck("reviewed on its new head, it enters for that head",
       11 in rows and rows[11]["head"] == sha(11, 1), rows.get(11))
    del waits, outside, closed, stone


def seed_cell(store, person, name, finished):
    """A crew project with one ticket in review on a pull request, nine tickets in the work, and
    `finished` merged tickets with merged pull requests."""
    uid = setup_project(store, person, name)
    repo = f"o/{name}"
    linked(store, uid, repo, 1)
    NOT_APPROVED.add((repo, 1))          # it waits, so every tick does the same
    for i in range(9):
        t = store.create_ticket(uid, "tares", f"work {i}", repo=repo)
        store.update_ticket(t, stage="doing")
    for i in range(finished):
        t = store.create_ticket(uid, "tares", f"done {i}", repo=repo)
        store.update_ticket(t, stage="merged", status="done", pr={
            "repo": repo, "number": 1000 + i, "url": f"https://github.com/{repo}/pull/{1000 + i}",
            "merged": True, "state": "closed", "head": sha(i), "branch": f"factory/D{i}",
            "checked_at": now_utc().isoformat()})
    return uid


async def measure(store):
    """The statements one tick makes, with the numbers in them blanked."""
    seen = []
    eng = store.sessions_db.engine

    def on(conn, cursor, statement, parameters, context, executemany):
        seen.append(re.sub(r"\b\d+\b", "N", " ".join(statement.split())))
    await merge_queue.tick(store)           # once to settle, then the one measured
    event.listen(eng, "before_cursor_execute", on)
    try:
        await merge_queue.tick(store)
    finally:
        event.remove(eng, "before_cursor_execute", on)
    return seen


async def growth(person_of):
    print("== growth: ten tickets against two thousand finished ones ==")
    out = {}
    for name, finished in (("small", 0), ("big", 2000)):
        home = tempfile.mkdtemp(prefix=f"tares-pr-growth-{name}-")
        store = Store(home)
        HOMES.append(home)
        person = person_of(store)
        seed_cell(store, person, name, finished)
        g = merge_queue._gather(store)
        stmts = await measure(store)
        out[name] = (stmts, sum(len(v) for v in g["tickets"].values()))
        print(f"  {name}: {len(stmts)} statements, {out[name][1]} tickets gathered")
        store.close()
    ck("the tick makes the same statements", out["small"][0] == out["big"][0],
       [x for x in out["big"][0] if x not in out["small"][0]][:3])
    ck("and gathers the same tickets", out["small"][1] == out["big"][1] == 1,
       (out["small"][1], out["big"][1]))


HOMES = [os.environ["TARES_HOME"]]


def drop_schemas():
    dsn = os.environ.get("TARES_TEST_PG")
    if not dsn:
        return
    import psycopg
    names = []
    for h in HOMES:
        note = os.path.join(h, ".pgschema")
        if os.path.exists(note):
            names.append(open(note).read().strip())
    with psycopg.connect(dsn, autocommit=True) as c:
        for n in names:
            if re.fullmatch(r"t_[0-9a-f]{16}", n):
                c.execute(f"DROP SCHEMA IF EXISTS {n} CASCADE")


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    registry.load()
    registry._loaded[("review", "fakerev")] = FakeReview
    registry._loaded[("ci", "fakeci")] = FakeCI
    store.upsert_github_credential("main", "tok-main")
    person = store.create_person("Priya", email="priya@example.com")
    async with app.router.lifespan_context(app):
        await writers(app, store, person)
        await entry(store, person)
        await review_fixes(store, person)

    def person_of(s):
        s.upsert_github_credential("main", "tok-main")
        return s.create_person("Priya", email="priya@example.com")
    await growth(person_of)


try:
    asyncio.run(main())
finally:
    drop_schemas()
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
