"""The background pull request sync chooses its projects and pull requests from the pull request
table, not by walking every ticket (TR-1848).

Two parts, GitHub a fake (factory_github.read_pr and compare are replaced):
 - the same answers as before: one cell's worth of cases is built twice, in two stores. On the first
   the sync as it was (a copy of the old step A, `projects_with_open_prs`, and the old step B,
   `_refresh`, kept below) runs one pass; on the second the sync as it is. The projects chosen, the
   GitHub reads and what each ticket ends with (stage, pull request, history, reviews) must be the
   same. The cases: a `factory/<ref>` branch found for a ticket with no pull request, and one not
   linked because another project's ticket in the work has that ref in that repo; a merge done
   outside Tares seen by the sync's own read, and one seen first by a GitHub delivery; a new commit
   after a verdict that asked for changes (back to review); the outside review tool's verdict; a
   finished ticket whose pull request is still open, and one merged with its size never read; and
   the projects not chosen (all finished, a pull request closed, no repo at all). One difference
   is on purpose: a finished ticket's closed pull request is not read again (the refresh reads the
   open rows), checked as such.
 - growth: a pass on a cell with ten tickets and on the same cell with 2000 finished tickets and 30
   finished projects makes the same statements (the sync's own, counted through SQLAlchemy's cursor
   events, numbers blanked), and reads the same ticket rows.

Run: .venv/bin/python tests/test_pr_sync_from_table.py
With Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python tests/test_pr_sync_from_table.py
"""
import asyncio
import json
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

_TMP = tempfile.mkdtemp(prefix="tares-pr-sync-table-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "home")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

from sqlalchemy import Text, event, select, type_coerce

from tares import factory as factory_mod
from tares import factory_api, factory_github
from tares.integrations import registry
from tares.integrations.review import ReviewGate
from tares.integrations.types import Verdict
from tares.session_store.tables import tickets as tickets_table
from tares.store import Store, now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── GitHub, faked ──────────────────────────────────────────────────────────────────────────────

GH = {}          # (repo, number) -> what GitHub says of the pull request now
READS = []       # (repo, number) of every pull request read


def sha(n, v=0):
    return (f"{n:04d}{v:04d}" + "ab" * 20)[:40]


async def fake_read(store, repo, number, prev=None):
    READS.append((repo, int(number)))
    g = GH.get((repo, int(number)), {})
    return {**(prev or {}), "repo": repo, "number": int(number), "checked_at": now_utc().isoformat(),
            "error": None, "state": g.get("state", "open"), "merged": g.get("merged", False),
            "head": g.get("head", sha(int(number))), "base": "main",
            "branch": g.get("branch", f"factory/x{number}"), "changed_files": 2, "additions": 5,
            "deletions": 1, "commits": 1, "ci": "success"}


async def fake_compare(store, repo, base, head):
    return {"ok": True, "behind_by": 0}


factory_github.read_pr = fake_read
factory_github.compare = fake_compare


class FakeReview(ReviewGate):
    name = "fakerev"
    title = "Fake review"

    def __init__(self, store=None):
        self.store = store

    async def verdict(self, pr):
        return Verdict(state="approved", head=pr.head, by="Fake", summary="Looks good")


registry.load()
registry._loaded[("review", "fakerev")] = FakeReview


# ── the sync as it was before TR-1848, kept to compare with ─────────────────────────────────────

def old_projects_with_open_prs(store) -> list[str]:
    out = []
    ids = [p["id"] for p in store.list_projects(kind="software_factory")]
    for uid, tickets in store.tickets_by_project(ids).items():
        has_repo = any((t.get("pr") or {}).get("repo") for t in tickets)
        for t in tickets:
            pr = t.get("pr") or {}
            if (pr.get("repo") and not pr.get("merged") and pr.get("state") != "closed"
                    and factory_mod.state_of(t) not in ("merged", "canceled")):
                out.append(uid)
                break
            if has_repo and not pr and t.get("stage") in ("doing", "review", "changes", "blocked"):
                out.append(uid)
                break
    return out


def old_ref_elsewhere(store, uid, repo, ref) -> bool:
    if repo is None:
        return False
    t = tickets_table
    with store.sessions_db.consistent_read() as conn:
        there = {r.project for r in conn.execute(select(t.c.project, t.c.pr).where(
            t.c.project != uid,
            type_coerce(t.c.pr, Text).contains(json.dumps(repo), autoescape=True)))
            if (r.pr or {}).get("repo") == repo}
        rows = conn.execute(select(t.c.project, t.c.number, t.c.identifier, t.c.stage).where(
            t.c.project.in_(sorted(there)))).all() if there else []
    for project, number, ident, stage in rows:
        lab = ident or (f"T{number}" if number else "")
        if lab.upper() == ref.upper() and stage in ("doing", "review", "changes", "blocked"):
            return True
    return False


async def old_refresh(store, uid) -> None:
    def prelude():
        tickets = store.list_tickets(uid)
        repos = {t["pr"]["repo"] for t in tickets if t["pr"] and t["pr"].get("repo")}
        if repos:
            seen = store.factory_branch_prs(repos)
            for t in tickets:
                if t["pr"] or t["stage"] not in ("doing", "review", "changes", "blocked"):
                    continue
                lab = factory_mod.label(t).upper()
                hit = next(((r, n) for (r, ref), (_, n) in seen.items() if ref == lab), None)
                if hit and not old_ref_elsewhere(store, uid, hit[0], factory_mod.label(t)):
                    t["pr"] = {"repo": hit[0], "number": hit[1], "checked_at": None,
                               "linked_by": "branch"}
                    store.update_ticket(t["id"], pr=t["pr"])
        linked = [t for t in tickets if t["pr"] and t["pr"].get("repo")]
        lasts = store.last_reviews([t["id"] for t in linked])
        gate = factory_api.outside_gate(store, uid)
        return linked, lasts, gate
    linked, lasts, gate = await asyncio.to_thread(prelude)
    sem = asyncio.Semaphore(4)
    await asyncio.gather(*(factory_api._refresh_one(store, uid, t, sem, gate, lasts.get(t["id"]))
                           for t in linked), return_exceptions=True)


# ── the cases ──────────────────────────────────────────────────────────────────────────────────

def stale():
    return (now_utc() - timedelta(hours=2)).isoformat()


def fresh():
    return now_utc().isoformat()


def project(store, name, review=None):
    uid = "uc_" + re.sub(r"[^a-z0-9]", "", name)
    store.create_project(uid, name, goal="A project for the test")
    store.set_project_kind(uid, "software_factory")
    store.set_handover(uid, [{"path": "/w/a", "name": name}], None, None, now_utc())
    if review:
        store.set_project_choice(uid, "review", review, {}, by="test")
    return uid


def ticket(store, uid, title, stage="review", status=None, pr=None):
    tid = store.create_ticket(uid, "tares", title, repo=(pr or {}).get("repo"))
    fields = {"stage": stage}
    if status:
        fields["status"] = status
    if pr is not None:
        fields["pr"] = pr
    store.update_ticket(tid, **fields)
    return tid


def snap(repo, n, **kw):
    return {"repo": repo, "number": n, "url": f"https://github.com/{repo}/pull/{n}", "state": "open",
            "merged": False, "head": sha(n), "base": "main", "branch": f"factory/x{n}",
            "checked_at": stale(), "changed_files": 2, **kw}


def build(store):
    """Every case, the same in each store; titles are unique, so the two stores' tickets pair up."""
    GH.clear()
    # a factory/<ref> branch for a ticket in the work with no pull request
    one = project(store, "branch-found")
    ticket(store, one, "branch: merged earlier", stage="merged", status="done",
           pr=snap("acme/one", 1, merged=True, state="closed", checked_at=fresh()))
    loose = ticket(store, one, "branch: in the work, no pull request", stage="doing")
    ref = factory_mod.label(store.get_ticket(one, loose))
    store.record_pr_events([{"delivery_id": "d-one", "repo": "acme/one", "number": 2,
                             "branch": f"factory/{ref}", "action": "opened", "at": now_utc()}])
    GH[("acme/one", 2)] = {"branch": f"factory/{ref}"}
    # the same ref in the work in another project in the same repo: neither is linked by name
    x, y = project(store, "shared-x"), project(store, "shared-y")
    for uid, n in ((x, 10), (y, 11)):
        ticket(store, uid, f"shared {uid}: merged earlier", stage="merged", status="done",
               pr=snap("acme/shared", n, merged=True, state="closed", checked_at=fresh()))
    xs = ticket(store, x, "shared x: in the work", stage="doing")
    ys = ticket(store, y, "shared y: in the work", stage="doing")
    ref_x, ref_y = (factory_mod.label(store.get_ticket(u, t)) for u, t in ((x, xs), (y, ys)))
    assert ref_x == ref_y, (ref_x, ref_y)
    store.record_pr_events([{"delivery_id": "d-shared", "repo": "acme/shared", "number": 12,
                             "branch": f"factory/{ref_x}", "action": "opened", "at": now_utc()}])
    # a merge done outside Tares, seen by the sync's own read; next to it a finished ticket whose
    # pull request is still open, one merged whose size was never read, and one closed
    m = project(store, "merged-outside")
    ticket(store, m, "outside: in review", pr=snap("acme/m", 3))
    GH[("acme/m", 3)] = {"state": "closed", "merged": True}
    ticket(store, m, "outside: done, pull request still open", stage="doing", status="done",
           pr=snap("acme/m", 30))
    ticket(store, m, "outside: merged, size never read", stage="merged",
           pr={k: v for k, v in snap("acme/m", 31, merged=True, state="closed").items()
               if k != "changed_files"})
    GH[("acme/m", 31)] = {"state": "closed", "merged": True}
    ticket(store, m, "outside: done, closed", stage="doing", status="canceled",
           pr=snap("acme/m", 32, state="closed"))
    GH[("acme/m", 32)] = {"state": "closed"}
    # a merge done outside Tares that a GitHub delivery saw first: the row says merged, the
    # ticket's own pull request still says open
    w = project(store, "merged-delivery")
    ticket(store, w, "delivery: in review", pr=snap("acme/w", 4))
    store.pull_requests_seen([{"repo": "acme/w", "number": 4, "at": now_utc(), "state": "merged",
                               "head": sha(4), "branch": "factory/x4", "base": "main"}])
    GH[("acme/w", 4)] = {"state": "closed", "merged": True}
    # a new commit after the verdict asked for changes: back to review
    c = project(store, "new-commit")
    ct = ticket(store, c, "commit: changes asked", stage="changes", pr=snap("acme/c", 5))
    store.add_review(c, ct, "https://github.com/acme/c/pull/5", sha(5), "changes", "Fix the test", "",
                     "reviewer", [{"severity": "P1", "file": "a.py", "line": 1, "blocking": True,
                                   "text": "The test fails"}], {}, factory_mod.finding_kind, now_utc())
    GH[("acme/c", 5)] = {"head": sha(5, 1)}
    # the outside review tool's verdict
    v = project(store, "outside-verdict", review="fakerev")
    ticket(store, v, "verdict: in review", pr=snap("acme/v", 6))
    # not chosen: every ticket finished (one done with its pull request still open), a pull request
    # closed, no pull request repo at all
    d = project(store, "all-finished")
    ticket(store, d, "finished: merged", stage="merged", status="done",
           pr=snap("acme/d", 7, merged=True, state="closed", checked_at=fresh()))
    ticket(store, d, "finished: done, still open", stage="review", status="done", pr=snap("acme/d", 8))
    k = project(store, "closed")
    ticket(store, k, "closed: in review", pr=snap("acme/k", 9, state="closed", checked_at=fresh()))
    n = project(store, "no-repo")
    ticket(store, n, "no repo: in the work", stage="doing")


def outcome(store) -> dict:
    """Each ticket by title: its stage, its pull request (no times), its history and its reviews."""
    out = {}
    names = {p["id"]: p["name"] for p in store.list_projects()}
    for p in store.list_projects(kind="software_factory"):
        for t in store.list_tickets(p["id"]):
            pr = {k: v for k, v in (t["pr"] or {}).items() if k not in ("checked_at", "updated_at")}
            hist = [(h["field"], h["value"], h.get("reason")) for h in store.ticket_history(t["id"])]
            revs = [(r["by"], r["verdict"]) for r in store.ticket_reviews(t["id"])]
            # whether its pull request's row waits from the ticket's last move to review (TR-1849)
            row = store.pull_request(pr["repo"], pr["number"]) if pr.get("repo") and pr.get("number") else None
            moved = max((h["at"] for h in store.ticket_history(t["id"])
                         if h["field"] == "stage" and h["value"] == "review"), default=None)
            out[t["title"]] = {"project": names[p["id"]], "stage": t["stage"], "pr": pr,
                               "history": hist, "reviews": revs,
                               "waits_from_move": row is not None and moved is not None
                               and row.get("in_review_since") == moved}
    return out


HOMES = []


def new_store(name):
    home = tempfile.mkdtemp(prefix=f"tares-pr-sync-table-{name}-")
    HOMES.append(home)
    s = Store(home)
    s.upsert_github_credential("main", "tok-main")
    return s


async def same_answers():
    print("== the same projects, reads and outcomes as the sync before ==")
    runs = {}
    for name, choose, refresh in (("old", old_projects_with_open_prs, old_refresh),
                                  ("new", factory_api.projects_with_open_prs, factory_api._refresh)):
        store = new_store(name)
        build(store)
        if name == "new":
            ck("on the same cell the old and the new step A choose the same projects",
               old_projects_with_open_prs(store) == factory_api.projects_with_open_prs(store),
               (old_projects_with_open_prs(store), factory_api.projects_with_open_prs(store)))
        names = {p["id"]: p["name"] for p in store.list_projects()}
        chosen = await asyncio.to_thread(choose, store)
        READS.clear()
        for uid in chosen:
            await refresh(store, uid)
        runs[name] = {"chosen": [names[u] for u in chosen], "reads": sorted(set(READS)),
                      "outcome": outcome(store)}
        store.close()
    old, new = runs["old"], runs["new"]
    ck("step A: the same projects, in the same order", old["chosen"] == new["chosen"],
       (old["chosen"], new["chosen"]))
    ck("the projects chosen are the ones with work to sync",
       new["chosen"] == ["branch-found", "shared-x", "shared-y", "merged-outside", "merged-delivery",
                         "new-commit", "outside-verdict"], new["chosen"])
    gone = ("acme/m", 32)       # a finished ticket's closed pull request: not read again, on purpose
    ck("the old sync read a finished ticket's closed pull request again; the new one does not",
       gone in old["reads"] and gone not in new["reads"], (old["reads"], new["reads"]))
    ck("step B: every other GitHub read the same", [r for r in old["reads"] if r != gone] == new["reads"],
       (old["reads"], new["reads"]))
    o, nw = dict(old["outcome"]), dict(new["outcome"])
    o.pop("outside: done, closed")
    nw.pop("outside: done, closed")
    diff = [k for k in sorted(set(o) | set(nw)) if o.get(k) != nw.get(k)]
    ck("step B: every ticket ends the same (stage, pull request, history, reviews)", not diff,
       [(k, o.get(k), nw.get(k)) for k in diff][:2])
    got = new["outcome"]
    ck("a factory/<ref> branch is linked to the ticket with no pull request, and read",
       got["branch: in the work, no pull request"]["pr"].get("number") == 2
       and got["branch: in the work, no pull request"]["pr"].get("linked_by") == "branch"
       and ("acme/one", 2) in new["reads"], got["branch: in the work, no pull request"])
    ck("a ref another project has in the work in that repo is not linked",
       not got["shared x: in the work"]["pr"] and not got["shared y: in the work"]["pr"])
    ck("a merge outside Tares marks the ticket merged",
       got["outside: in review"]["stage"] == "merged"
       and ("stage", "merged", "GitHub shows the pull request merged") in got["outside: in review"]["history"],
       got["outside: in review"])
    ck("so does one a GitHub delivery saw first", got["delivery: in review"]["stage"] == "merged",
       got["delivery: in review"])
    ck("a finished ticket's open pull request, and a merged one with no size, are read again",
       ("acme/m", 30) in new["reads"] and ("acme/m", 31) in new["reads"], new["reads"])
    ck("a new commit after changes asked moves the ticket back to review",
       got["commit: changes asked"]["stage"] == "review"
       and ("stage", "review", "new commits pushed after the verdict") in got["commit: changes asked"]["history"],
       got["commit: changes asked"])
    ck("and its pull request waits from that move (in_review_since, TR-1849)",
       got["commit: changes asked"]["waits_from_move"], got["commit: changes asked"])
    ck("the outside review tool's verdict is kept", ("fakerev", "pass") in got["verdict: in review"]["reviews"],
       got["verdict: in review"])
    ck("nothing of the projects not chosen is read",
       not [r for r in new["reads"] if r[0] in ("acme/d", "acme/k")], new["reads"])


# ── growth ─────────────────────────────────────────────────────────────────────────────────────

def seed(store, finished: int, finished_projects: int):
    """An active project: one ticket in review on an open pull request, one changes asked on
    another, eight in the work (one with no pull request), plus `finished` merged tickets; and
    `finished_projects` finished projects of ten merged tickets each."""
    uid = project(store, "active")
    ticket(store, uid, "in review", pr=snap("acme/a", 1, checked_at=fresh()))
    ticket(store, uid, "changes", stage="changes", pr=snap("acme/a", 2, checked_at=fresh()))
    for i in range(7):
        ticket(store, uid, f"work {i}", stage="doing", pr=snap("acme/a", 10 + i, checked_at=fresh()))
    ticket(store, uid, "work, no pull request", stage="doing")
    for i in range(finished):
        ticket(store, uid, f"done {i}", stage="merged", status="done",
               pr=snap("acme/a", 1000 + i, merged=True, state="closed", checked_at=fresh()))
    for j in range(finished_projects):
        p = project(store, f"finished-{j}")
        store.update_project(p, status="finished")
        for i in range(10):
            ticket(store, p, f"old {j}.{i}", stage="merged", status="done",
                   pr=snap(f"acme/f{j}", i + 1, merged=True, state="closed", checked_at=fresh()))
    return uid


async def measure(store):
    """The statements one pass of the sync's own steps makes (step A, then step B of each project
    chosen), numbers blanked, and the ticket rows step B reads."""
    seen, rows = [], [0]
    eng = store.sessions_db.engine
    real_row = Store._ticket_row

    def on(conn, cursor, statement, parameters, context, executemany):
        seen.append(re.sub(r"\b\d+\b", "N", " ".join(statement.split())))

    def counted(r):
        rows[0] += 1
        return real_row(r)

    async def one_pass():
        for uid in await asyncio.to_thread(factory_api.projects_with_open_prs, store):
            await factory_api._refresh(store, uid)

    await one_pass()                    # once to settle, then the one measured
    event.listen(eng, "before_cursor_execute", on)
    Store._ticket_row = staticmethod(counted)
    try:
        await one_pass()
    finally:
        Store._ticket_row = staticmethod(real_row)
        event.remove(eng, "before_cursor_execute", on)
    return seen, rows[0]


async def growth():
    print("== growth: ten tickets against two thousand finished ones and thirty finished projects ==")
    out = {}
    for name, finished, done_projects in (("small", 0, 0), ("big", 2000, 30)):
        store = new_store(name)
        seed(store, finished, done_projects)
        chosen = factory_api.projects_with_open_prs(store)
        stmts, rows = await measure(store)
        out[name] = (stmts, rows, chosen)
        print(f"  {name}: {len(stmts)} statements, {rows} ticket rows read, {len(chosen)} projects chosen")
        store.close()
    ck("only the active project is chosen", len(out["small"][2]) == len(out["big"][2]) == 1,
       (out["small"][2], out["big"][2]))
    ck("the sync makes the same statements", out["small"][0] == out["big"][0],
       [x for x in out["big"][0] if x not in out["small"][0]][:3] or (len(out["small"][0]), len(out["big"][0])))
    ck("and reads the same ticket rows: the ones not finished", out["small"][1] == out["big"][1] == 10,
       (out["small"][1], out["big"][1]))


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
    await same_answers()
    await growth()


try:
    asyncio.run(main())
finally:
    drop_schemas()
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
