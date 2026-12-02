"""The commits on each repository's default branch and how each got there (TR-1681,
tares/main_commits.py).

Over a real temporary Store with a fake page reader: one queue merge, one pull request a person
merged and one direct push give three rows of three kinds; only the first-parent line is kept; a
direct push with an old commit date is found; a later read stops at what is kept; a queue record or
a pull request GitHub ties late changes the kind, and nothing is written twice; the page cap says
since when the list is whole; a read that fails keeps what was kept; which repositories are read and
when a pass stops; the Report's section (counts per week, weeks not read, a hidden project's pull
request, the CSV). Then the default GraphQL reader against a stand-in for GitHub.

Run: python tests/test_main_commits.py
"""
import asyncio
import contextlib
import csv
import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime, time, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from _env import scrub_os_environ
scrub_os_environ()

TMP = tempfile.mkdtemp(prefix="tares-test-main-commits-")
os.environ.update({"TARES_HOME": os.path.join(TMP, "home"), "TARES_PR_SYNC_SECONDS": "120"})

import httpx
from sqlalchemy import event, insert, select, update

from tares import factory_github, main_commits, merge_ledger, report
from tares.envelope import now_utc
from tares.main_commits import Commit, Page
from tares.session_store.tables import main_commits as commits_table
from tares.session_store.tables import main_reads, pull_requests
from tares.store import Store

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


NOW = now_utc().replace(microsecond=0)
TODAY = NOW.date()
MONDAY = TODAY - timedelta(days=TODAY.weekday())


def ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def sha(name: str) -> str:
    return name.ljust(40, "_")


def commit(name, days, parent=None, prs=(), author="ada", subject=None):
    return Commit(sha(name), ago(days), author, subject or f"Commit {name}",
                  sha(parent) if parent else None, tuple(prs))


def line(*specs):
    """A straight history, newest first, from (name, days, extra) with the newest first; the last
    one's parent is `base`, a commit that is not in the list."""
    out = []
    for i, spec in enumerate(specs):
        name, days, *rest = spec
        parent = specs[i + 1][0] if i + 1 < len(specs) else "base"
        out.append(commit(name, days, parent, **(rest[0] if rest else {})))
    return out


class Fake:
    """GitHub's default branches: `log` newest first, as GitHub lists them (side branches
    included), cut by `since` and handed out `size` at a time."""

    def __init__(self, size=100):
        self.repos, self.errors, self.calls, self.size = {}, {}, [], size

    def set(self, repo, log, head=None):
        self.repos[repo.lower()] = (list(log), head or (log[0].sha if log else ""))

    def push(self, repo, *new):
        """New commits on top, newest first; the first becomes the head."""
        log, _ = self.repos[repo.lower()]
        self.set(repo, [*new, *log])

    async def __call__(self, store, repo, since, cursor):
        self.calls.append((repo, since, cursor))
        if repo.lower() in self.errors:
            return self.errors[repo.lower()]
        log, head = self.repos.get(repo.lower(), ([], ""))
        log = [c for c in log if since is None or c.at >= since]
        start = int(cursor or 0)
        end = start + self.size
        return Page(branch="main", head=head, commits=log[start:end],
                    cursor=str(end) if end < len(log) else None)


_n = 0


def new_store() -> Store:
    global _n
    _n += 1
    return Store(os.path.join(TMP, f"s{_n}"))


def project(s, uid, *repos, private=False):
    s.create_project(uid, uid, goal="g")
    s.set_handover(uid, [{"path": f"/w/{uid}/{i}", "name": r} for i, r in enumerate(repos)],
                   None, None, NOW)
    if private:
        s.set_project_scope(uid, "private")


def pr_row(s, uid, repo, n, **columns):
    """A pull request a ticket of `uid` links, as the cell keeps it."""
    tid = s.create_ticket(uid, "tares", f"pull request {n}")
    s.update_ticket(tid, pr={"url": f"https://github.com/{repo}/pull/{n}", "repo": repo,
                             "number": n})
    if columns:
        with s.sessions_db.begin() as conn:
            conn.execute(update(pull_requests).where(
                pull_requests.c.repo == repo.lower(), pull_requests.c.number == n)
                .values(**columns))
    return tid


def queued(s, repo, n, merged_sha, outside=False, row=None):
    merge_ledger.save(s, {"id": row or f"q-{repo}-{n}", "project_uid": "uc_a", "ticket": "t",
                          "repo": repo, "pr": n},
                      merged_at=NOW, merged_sha=merged_sha, outside=outside)


def rows(s, repo="o/app") -> dict:
    """{short name: row} of the commits kept for a repository."""
    t = commits_table
    with s.sessions_db.read() as conn:
        got = conn.execute(select(t).where(t.c.repo == repo.lower())).mappings().all()
    return {r["sha"].rstrip("_"): dict(r) for r in got}


def read(s, repo="o/app") -> dict | None:
    with s.sessions_db.read() as conn:
        r = conn.execute(select(main_reads).where(main_reads.c.repo == repo.lower())).mappings().first()
    return dict(r) if r else None


def kinds(s, repo="o/app") -> dict:
    return {k: (v["kind"], v["pr"]) for k, v in rows(s, repo).items()}


async def said(coro):
    """(result, what was printed) of a coroutine."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = await coro
    return result, out.getvalue()


@contextlib.contextmanager
def statements(s, start):
    """The statements run on the session store that begin with `start`."""
    seen = []

    def note(conn, cursor, statement, params, context, executemany):
        if " ".join(statement.split()).upper().startswith(start.upper()):
            seen.append(statement)
    event.listen(s.sessions_db.engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(s.sessions_db.engine, "before_cursor_execute", note)


# three commits, one of each kind; `base` below them is older than the first read goes back
def three():
    return [commit("c3", 1, "c2", author="bo", subject="Change the header by hand"),
            commit("c2", 2, "c1", prs=(2,), author="cy", subject="Add a page (#2)"),
            commit("c1", 3, "base", prs=(1,), author="crew", subject="Add the cart (#1)"),
            commit("base", 7 * 30)]


async def kinds_and_walk():
    print("== a queue merge, a pull request a person merged, a direct push ==")
    s = new_store()
    project(s, "uc_a", "o/App")
    queued(s, "o/App", 1, sha("c1"))
    queued(s, "o/App", 2, sha("c2"), outside=True)      # the ledger saw a person's merge
    gh = Fake()
    gh.set("o/App", three())
    await main_commits.tick(s, gh)
    got = rows(s)
    ck("three rows", sorted(got) == ["c1", "c2", "c3"], sorted(got))
    ck("of three kinds, the queue's and the person's with their pull request",
       kinds(s) == {"c1": ("queue", 1), "c2": ("pr", 2), "c3": ("push", None)}, kinds(s))
    c3 = got.get("c3") or {}
    ck("each keeps its sha, time, author and first line",
       (c3.get("sha"), c3.get("at"), c3.get("author"), c3.get("subject"))
       == (sha("c3"), ago(1), "bo", "Change the header by hand"), c3)
    r = read(s) or {}
    ck("the first read asks for 26 weeks, once",
       len(gh.calls) == 1 and gh.calls[0][0] == "o/App" and gh.calls[0][2] is None
       and abs((gh.calls[0][1] - ago(7 * 26)).total_seconds()) < 3600, gh.calls)
    ck("and says since when the list is whole, with no error",
       r.get("read_from") == gh.calls[0][1] and r.get("error") is None
       and r.get("repo_name") == "o/App" and r.get("read_at") is not None, r)

    print("== a second read ==")
    gh.calls.clear()
    first_from = r.get("read_from")
    with statements(s, "INSERT INTO main_commits") as wrote:
        await main_commits.tick(s, gh)
    ck("asks once, with no date", len(gh.calls) == 1 and gh.calls[0][1] is None, gh.calls)
    ck("keeps each commit once: only the older one on the same page is added",
       sorted(rows(s)) == ["base", "c1", "c2", "c3"] and len(wrote) == 1,
       (sorted(rows(s)), len(wrote)))
    ck("and since when the list is whole stays", (read(s) or {}).get("read_from") == first_from)
    with statements(s, "INSERT INTO main_commits") as wrote:
        await main_commits.tick(s, gh)
    ck("a read that finds nothing new writes no commit", not wrote, wrote)

    print("== a direct push with an old commit date ==")
    gh.calls.clear()
    gh.push("o/App", commit("old", 7 * 40, "c3", author="dee", subject="Written long ago"))
    await main_commits.tick(s, gh)
    ck("is found on the next read", kinds(s).get("old") == ("push", None), kinds(s))
    ck("in one call", len(gh.calls) == 1, gh.calls)

    print("== only the first-parent line ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake()
    gh.set("o/app", [commit("m1", 1, "p1", prs=(7,)),
                     commit("b2", 2, "b1", prs=(7,)),
                     commit("b1", 3, "p1", prs=(7,)),
                     commit("p1", 4, "base")])
    # the merge commit's second parent is not in the reader's answer: parent is the first one
    await main_commits.tick(s, gh)
    ck("a merge commit counts once, and the commits it brought in are not kept",
       kinds(s) == {"m1": ("pr", 7), "p1": ("push", None)}, kinds(s))
    gh = Fake(size=2)
    gh.set("o/app", [commit("m2", 0.5, "m1"), commit("b9", 0.6, "b8"),
                     commit("m1", 1, "p1", prs=(7,)), commit("p1", 4, "base")])
    await main_commits.tick(s, gh)
    ck("a later read passes the side commits over and stops at the kept line",
       sorted(rows(s)) == ["m1", "m2", "p1"] and len(gh.calls) == 1, (sorted(rows(s)), gh.calls))

    print("== a kind that is known late ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake()
    gh.set("o/app", line(("e3", 1), ("e2", 2, {"prs": (12,)}), ("e1", 3)))
    await main_commits.tick(s, gh)
    ck("before it is known", kinds(s) == {"e3": ("push", None), "e2": ("pr", 12),
                                          "e1": ("push", None)}, kinds(s))
    queued(s, "O/APP", 12, sha("e2"))             # the queue's record comes after the read
    gh.set("o/app", line(("e3", 1, {"prs": (13,)}), ("e2", 2, {"prs": (12,)}), ("e1", 3)))
    with statements(s, "INSERT INTO main_commits") as wrote:
        await main_commits.tick(s, gh)
    ck("a queue record written after the read makes it the queue's, GitHub's late link a pull "
       "request's", kinds(s) == {"e3": ("pr", 13), "e2": ("queue", 12), "e1": ("push", None)},
       kinds(s))
    ck("in one write, and no row twice", len(wrote) == 1 and len(rows(s)) == 3, len(wrote))

    print("== what the cell knows about a commit ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    pr_row(s, "uc_a", "o/app", 21, merge_commit=sha("f1"), base="main", state="merged")
    pr_row(s, "uc_a", "o/app", 22, merge_commit=sha("f2"), base="release", state="merged")
    pr_row(s, "uc_a", "o/app", 23, merge_commit=sha("f3"), base="main", state="closed")
    queued(s, "o/app", 24, None)                  # the queue's merge whose commit is not known
    queued(s, "o/app", 25, sha("f5"))             # and one GitHub ties to no pull request
    queued(s, "o/app", 26, sha("f6"), outside=None, row="unknown-who")
    queued(s, "o/other", 27, sha("f7"))           # another repository's record
    gh = Fake()
    gh.set("o/app", line(("f1", 1), ("f2", 2), ("f3", 3), ("f4", 4, {"prs": (24,)}), ("f5", 5),
                         ("f6", 6, {"prs": (26,)}), ("f7", 7)))
    await main_commits.tick(s, gh)
    ck("a merged pull request into the default branch the cell knows by its merge commit",
       kinds(s)["f1"] == ("pr", 21), kinds(s)["f1"])
    ck("not one into another branch, nor one that did not merge",
       kinds(s)["f2"] == ("push", None) and kinds(s)["f3"] == ("push", None), kinds(s))
    ck("the queue's by the pull request's number, or by the commit it made",
       kinds(s)["f4"] == ("queue", 24) and kinds(s)["f5"] == ("queue", 25), kinds(s))
    ck("a merge nobody knows who made is not the queue's", kinds(s)["f6"] == ("pr", 26),
       kinds(s)["f6"])
    ck("another repository's record is not this one's", kinds(s)["f7"] == ("push", None),
       kinds(s)["f7"])

    print("== a commit with no author ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake()
    gh.set("o/app", [commit("n1", 1, "base", author=None)])
    await main_commits.tick(s, gh)
    ck("is kept, with none", rows(s)["n1"]["author"] is None, rows(s))
    weeks2 = [MONDAY - timedelta(weeks=1), MONDAY]
    got = main_commits.report(s, {"uc_a": {}}, ["uc_a"], weeks2)
    table = main_commits.csv_text(s, {"uc_a": {}}, ["uc_a"], weeks2, report._csv_cell)
    ck("and the CSV says it is not recorded",
       got["rows"][0]["author"] is None and ",not recorded," in table, table)


async def stops_and_caps():
    print("== a later read stops at what is kept ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    old = [(f"k{i:02d}", 20 - i) for i in range(9, -1, -1)]       # k09 newest
    gh = Fake(size=2)
    gh.set("o/app", line(*old))
    await main_commits.tick(s, gh)
    ck("a first read walks every page", len(rows(s)) == 10 and len(gh.calls) == 5,
       (len(rows(s)), len(gh.calls)))
    gh.calls.clear()
    gh.push("o/app", commit("l1", 5, "k09"))
    await main_commits.tick(s, gh)
    ck("one new commit takes one call", len(gh.calls) == 1 and len(rows(s)) == 11, gh.calls)
    gh.calls.clear()
    gh.push("o/app", commit("l4", 1, "l3"), commit("l3", 2, "l2"), commit("l2", 3, "l1"))
    await main_commits.tick(s, gh)
    ck("three new ones take two pages of two, and no more",
       len(gh.calls) == 2 and len(rows(s)) == 14, (gh.calls, len(rows(s))))

    print("== a repository with nothing in the first read's weeks ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake(size=2)
    gh.set("o/app", line(("q3", 300), ("q2", 301), ("q1", 302), ("q0", 303)))
    await main_commits.tick(s, gh)
    ck("keeps no commit and says since when it looked",
       not rows(s) and (read(s) or {}).get("read_from") is not None, rows(s))
    gh.calls.clear()
    await main_commits.tick(s, gh)
    ck("and a later read does not walk its whole history", len(gh.calls) == 1, gh.calls)

    print("== a repository with no commit ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake()
    await main_commits.tick(s, gh)
    ck("is read, with nothing in it",
       not rows(s) and (read(s) or {}).get("error") is None
       and (read(s) or {}).get("read_from") is not None, read(s))

    print("== the page cap ==")
    cap = main_commits.PAGE_CAP
    main_commits.PAGE_CAP = 2
    try:
        s = new_store()
        project(s, "uc_a", "o/app")
        gh = Fake(size=2)
        gh.set("o/app", line(*old))
        _, out = await said(main_commits.tick(s, gh))
        ck("a first read stops at it", len(gh.calls) == 2 and sorted(rows(s))
           == ["k06", "k07", "k08", "k09"], (len(gh.calls), sorted(rows(s))))
        ck("and the list is whole since the oldest commit walked only",
           (read(s) or {}).get("read_from") == rows(s)["k06"]["at"], read(s))
        ck("it is logged", "filled 2 pages" in out, out)
        gh.calls.clear()
        gh.push("o/app", *[commit(f"z{i}", 5 - i * 0.5, f"z{i - 1}" if i > 1 else "k09")
                           for i in range(6, 0, -1)])
        await main_commits.tick(s, gh)
        ck("a later read that cannot reach what is kept moves it forward",
           len(gh.calls) == 2 and (read(s) or {}).get("read_from") == rows(s)["z3"]["at"],
           (len(gh.calls), read(s)))
        ck("and keeps what it had", "k06" in rows(s) and "z3" in rows(s) and "z2" not in rows(s),
           sorted(rows(s)))
    finally:
        main_commits.PAGE_CAP = cap

    print("== a repository that cannot be read ==")
    s = new_store()
    project(s, "uc_a", "o/app", "o/web")
    gh = Fake(size=1)
    gh.set("o/app", line(("u1", 2)))
    gh.set("o/web", line(("w1", 2)))
    await main_commits.tick(s, gh)
    before, kept = read(s), rows(s)
    gh.errors["o/app"] = Page(error="GitHub shows no such repository to this credential")
    gh.push("o/web", commit("w2", 1, "w1"))
    _, out = await said(main_commits.tick(s, gh))
    after = read(s)
    ck("records why", after["error"] == "GitHub shows no such repository to this credential", after)
    ck("keeps the commits and since when they are whole",
       rows(s) == kept and after["read_from"] == before["read_from"], (rows(s), after))
    ck("with the time of the try", after["read_at"] > before["read_at"], (before, after))
    ck("and the time of the last read that worked",
       after["read_to"] == before["read_to"] == before["read_at"], (before, after))
    ck("the others are still read", "w2" in rows(s, "o/web"), rows(s, "o/web"))
    ck("it is logged", out.count("the commits on main of o/app were not read") == 1, out)
    _, out = await said(main_commits.tick(s, gh))
    ck("once, not on every pass", "o/app" not in out, out)
    del gh.errors["o/app"]
    await main_commits.tick(s, gh)
    ck("a read that works again clears it", read(s)["error"] is None, read(s))

    gh.push("o/app", commit("u3", 0.5, "u2"), commit("u2", 1, "u1"))

    async def second_page_fails(store, repo, since, cursor):
        if repo == "o/app" and cursor:
            return Page(error="GitHub answered 502")
        return await gh(store, repo, since, cursor)
    await said(main_commits.tick(s, second_page_fails))
    ck("a failure on a later page keeps nothing of that read, so no gap is left",
       rows(s) == kept and read(s)["error"] == "GitHub answered 502", (rows(s), read(s)))

    async def raising(store, repo, since, cursor):
        if repo == "o/app":
            raise RuntimeError("boom")
        return await gh(store, repo, since, cursor)
    _, out = await said(main_commits.tick(s, raising))
    ck("a reader that raises is recorded the same way",
       "RuntimeError" in (read(s)["error"] or "") and "RuntimeError" in out, (read(s), out))

    s = new_store()
    project(s, "uc_a", "o/app")
    gh = Fake()
    gh.errors["o/app"] = Page(error="GitHub answered 500")
    await said(main_commits.tick(s, gh))
    await said(main_commits.tick(s, gh))
    ck("a repository never read says why and claims no week",
       read(s)["read_from"] is None and read(s)["error"] == "GitHub answered 500"
       and gh.calls[1][1] is not None, (read(s), gh.calls))


async def which_repos():
    print("== which repositories ==")
    s = new_store()
    gh = Fake()
    await main_commits.tick(s, gh)
    ck("none listed, none read",
       main_commits.repos_to_read(s) == [] and not gh.calls, gh.calls)
    got = main_commits.report(s, {}, [], [MONDAY])
    ck("and the Report's section is empty",
       got["repos"] == [] and got["total"] == 0 and got["rows"] == []
       and len(main_commits.csv_text(s, {}, [], [MONDAY], report._csv_cell).splitlines()) == 1, got)

    project(s, "uc_a", "o/App", "", "not a repo")
    project(s, "uc_b", "O/APP", "https://github.com/o/web.git")
    project(s, "uc_demo", "o/sample", "o/web")
    s.set_setting(main_commits.SAMPLE_SETTING,       # the demo seed's marker names uc_demo
                  json.dumps({"state": "done", "projects": ["uc_demo"]}))
    got, out = await said(asyncio.to_thread(main_commits.repos_to_read, s))
    ck("each name once, whatever its case, and an entry with no name left out",
       sorted(x.lower() for x in got) == ["o/app", "o/web"], got)
    ck("an entry that is no repository is said", "'not a repo'" in out, out)
    ck("a repository only a sample project lists is not read",
       "o/sample" not in [x.lower() for x in got], got)
    s.set_setting(main_commits.SAMPLE_SETTING, json.dumps({"state": "done"}))
    ck("a marker that names no project leaves every repository in",
       "o/sample" in [x.lower() for x in main_commits.repos_to_read(s)])
    s.set_setting(main_commits.SAMPLE_SETTING,
                  json.dumps({"state": "done", "projects": ["uc_demo"]}))
    await main_commits.tick(s, gh)
    ck("so it is never asked about",
       sorted(c[0].lower() for c in gh.calls) == ["o/app", "o/web"], gh.calls)

    print("== when a pass stops ==")
    s = new_store()
    project(s, "uc_a", "o/aaa", "o/bbb", "o/ccc")
    gh = Fake()
    for name in ("o/aaa", "o/bbb", "o/ccc"):
        gh.set(name, line((name[-1] * 3, 1)))
    gh.errors["o/aaa"] = Page(error="GitHub's rate limit is spent; trying again later",
                              limited=True)
    _, out = await said(main_commits.tick(s, gh))
    ck("a spent rate limit ends it", [c[0] for c in gh.calls] == ["o/aaa"]
       and "waits for the next pass" in out, (gh.calls, out))
    gh.calls.clear()
    del gh.errors["o/aaa"]
    await main_commits.tick(s, gh)
    ck("the next one starts with those never tried",
       [c[0] for c in gh.calls] == ["o/bbb", "o/ccc", "o/aaa"], gh.calls)

    s = new_store()
    project(s, "uc_a", "o/bad", "o/good")
    gh = Fake()
    gh.set("o/bad", [Commit(sha("d1"), ago(1), "a", object(), None)])     # no database holds it
    gh.set("o/good", line(("g1", 1)))
    _, out = await said(main_commits.tick(s, gh))
    ck("one repository's failure never stops the others",
       "g1" in rows(s, "o/good") and "o/bad failed" in out, out)

    print("== the daemon's loop ==")
    s = new_store()
    project(s, "uc_a", "o/app")
    calls, stop = [], asyncio.Event()

    async def once(store, repo, since, cursor):
        calls.append(repo)
        stop.set()
        return Page()
    await asyncio.wait_for(main_commits.run(s, stop, every=60, first=0, reader=once), 60)
    ck("reads, and ends when told to", calls == ["o/app"], calls)
    for off in ("0", "off"):
        calls.clear()
        os.environ["TARES_PR_SYNC_SECONDS"] = off
        _, out = await said(asyncio.wait_for(main_commits.run(
            s, asyncio.Event(), every=0.01, first=0, reader=once), 60))
        ck(f"off with the pull request sync ({off})",
           not calls and "TARES_PR_SYNC_SECONDS is off" in out, (calls, out))
    os.environ["TARES_PR_SYNC_SECONDS"] = "120"


def report_read():
    print("== the Report's section ==")
    s = new_store()
    project(s, "uc_a", "o/App", "o/never", "o/denied")
    project(s, "uc_hid", "o/app", "o/secret", private=True)
    pr_row(s, "uc_a", "o/app", 5)
    pr_row(s, "uc_hid", "o/app", 7)
    weeks = [MONDAY - timedelta(weeks=n) for n in (3, 2, 1, 0)]

    def at(week, days=0, hours=12):
        return datetime.combine(weeks[week] + timedelta(days=days), time(hours),
                                timezone.utc)

    def row(name, when, kind, pr=None, subject=None, author="ada", repo="o/app"):
        return {"repo": repo, "sha": sha(name), "at": when, "author": author,
                "subject": subject or f"Commit {name}", "pr": pr, "kind": kind}
    # read since Wednesday of the second week: the first is not read, the second is
    since = at(1, days=2, hours=0)
    with s.sessions_db.begin() as conn:
        conn.execute(insert(main_reads), [
            {"repo": "o/app", "repo_name": "o/App", "read_from": since, "read_to": NOW,
             "read_at": NOW, "error": None},
            {"repo": "o/denied", "repo_name": "o/denied", "read_from": None, "read_to": None,
             "read_at": NOW, "error": "GitHub answered 404"},
            {"repo": "o/secret", "repo_name": "o/secret", "read_from": since, "read_to": NOW,
             "read_at": NOW, "error": None}])
        conn.execute(insert(commits_table), [
            row("a0", at(0), "push"),                          # in a week not read
            row("a1", at(1, days=3), "queue", 1),
            row("a2", at(1, days=4), "pr", 5, subject="=SUM(1) is not a total"),
            row("a3", at(2), "push", subject="By hand", author="@mallory"),
            row("a4", at(2, days=1), "pr", 7, subject="Hidden work"),
            row("a5", at(2, days=2), "queue", 7, subject="Hidden work, queued"),
            row("a6", at(2, days=3), "pr", 99, subject="A pull request the cell does not know"),
            row("a7", at(3, hours=0), "queue", 2),
            row("z0", at(0) - timedelta(weeks=1), "push"),     # before the range
            row("s1", at(2), "push", repo="o/secret", subject="Secret push")])

    mine = {"uc_a": {}}
    with statements(s, "SELECT") as asked:
        got = main_commits.report(s, mine, ["uc_a"], weeks)
    own = [q for q in asked if "main_reads" in q or "main_commits" in q]
    ck("in three statements of its own", len(own) == 3, len(own))
    by = {r["repo"]: r for r in got["repos"]}
    ck("the repositories of the projects in scope, as written, and no other",
       list(by) == ["o/App", "o/denied", "o/never"], list(by))
    app = by["o/App"]
    ck("counts per week, with a week before the first read as not read",
       [(w["week"], w["queue"], w["pr"], w["push"]) for w in app["weeks"]]
       == [(weeks[0].isoformat(), None, None, None), (weeks[1].isoformat(), 1, 1, 0),
           (weeks[2].isoformat(), 0, 1, 1), (weeks[3].isoformat(), 1, 0, 0)], app["weeks"])
    ck("and over the range", (app["queue"], app["pr"], app["push"]) == (2, 2, 1), app)
    ck("since when and when it was read",
       app["read_from"] == since.isoformat() and app["read_at"] == NOW.isoformat()
       and app["error"] is None, app)
    ck("a repository that cannot be read says why and counts nothing",
       by["o/denied"]["error"] == "GitHub answered 404" and by["o/denied"]["queue"] is None
       and all(w["push"] is None for w in by["o/denied"]["weeks"]), by["o/denied"])
    ck("one not read yet says nothing",
       by["o/never"]["read_at"] is None and by["o/never"]["error"] is None
       and by["o/never"]["push"] is None, by["o/never"])
    ck("the commits outside the queue, newest first",
       [r["sha"] for r in got["rows"]] == [sha("a6"), sha("a3"), sha("a2")]
       and got["total"] == 3, [r["sha"][:2] for r in got["rows"]])
    ck("each with its repository, time, author, first line, kind and pull request",
       got["rows"][2] == {"repo": "o/App", "sha": sha("a2"), "at": at(1, days=4).isoformat(),
                          "author": "ada", "subject": "=SUM(1) is not a total", "kind": "pr",
                          "kind_words": "Pull request merged outside the queue", "pr": 5,
                          "url": f"https://github.com/o/app/commit/{sha('a2')}"},
       got["rows"][2])
    ck("a hidden project's pull request is neither listed nor counted",
       "Hidden work" not in json.dumps(got), "named")
    ck("a direct push is shown, and so is a pull request the cell does not know",
       [r["kind"] for r in got["rows"][:2]] == ["pr", "push"], got["rows"][:2])
    ck("nothing of a repository only a hidden project lists",
       "secret" not in json.dumps(got).lower(), "named")
    with statements(s, "SELECT") as asked:
        text = main_commits.csv_text(s, mine, ["uc_a"], weeks, report._csv_cell)
    own = [q for q in asked if "main_reads" in q or "main_commits" in q]
    ck("the CSV is its own request, of one statement on the commits", len(own) == 1, len(own))
    ck("and the page's read carries none of it", "csv" not in got, sorted(got))
    table = list(csv.reader(io.StringIO(text)))
    ck("the CSV holds them all, under its header",
       table[0] == ["Committed at (UTC)", "Repository", "Commit", "Author", "First line", "Kind",
                    "Pull request"]
       and [x[2] for x in table[1:]] == [sha("a6"), sha("a3"), sha("a2")], table)
    ck("a text a spreadsheet would run is quoted",
       table[3][4] == "'=SUM(1) is not a total" and table[2][3] == "'@mallory"
       and table[2][6] == "none" and table[3][6] == "5", table)

    both = main_commits.report(s, {"uc_a": {}, "uc_hid": {}}, ["uc_a", "uc_hid"], weeks)
    both_csv = main_commits.csv_text(s, {"uc_a": {}, "uc_hid": {}}, ["uc_a", "uc_hid"], weeks,
                                     report._csv_cell)
    app = {r["repo"].lower(): r for r in both["repos"]}
    ck("who can open the project sees its commits and its repository",
       (app["o/app"]["queue"], app["o/app"]["pr"], app["o/app"]["push"]) == (3, 3, 1)
       and app["o/secret"]["push"] == 1 and "Hidden work" in both_csv, app.get("o/app"))

    with s.sessions_db.begin() as conn:
        conn.execute(update(pull_requests).where(pull_requests.c.number == 5)
                     .values(url="https://ghe.example.com/O/App/pull/5"))
        conn.execute(update(pull_requests).where(pull_requests.c.number == 7).values(url=None))
    got = main_commits.report(s, mine, ["uc_a"], weeks)
    ck("a commit's page is on the host the repository's pull requests are on",
       got["rows"][0]["url"] == f"https://ghe.example.com/O/App/commit/{sha('a6')}",
       got["rows"][0]["url"])
    with s.sessions_db.begin() as conn:
        conn.execute(update(pull_requests).values(url=None))
    got = main_commits.report(s, mine, ["uc_a"], weeks)
    ck("and there is no link when none is known", got["rows"][0]["url"] is None, got["rows"][0])

    with s.sessions_db.begin() as conn:
        conn.execute(insert(commits_table),
                     [row(f"m{i:03d}x", at(2, hours=1) + timedelta(seconds=i), "push")
                      for i in range(150)])
    got = main_commits.report(s, mine, ["uc_a"], weeks)
    with statements(s, "SELECT") as asked:
        got = main_commits.report(s, mine, ["uc_a"], weeks)
    listing = [q for q in asked if "main_commits" in q and "LIMIT" in q]
    ck("the newest 100 are listed, cut in the statement, and the total is counted",
       got["total"] == 153 and len(got["rows"]) == 100 and len(listing) == 1,
       (got["total"], len(got["rows"]), len(listing)))
    text = main_commits.csv_text(s, mine, ["uc_a"], weeks, report._csv_cell)
    ck("and the CSV has every one while they fit its cap",
       len(list(csv.reader(io.StringIO(text)))) == 154 and got["csv_limit"] == main_commits.CSV_CAP,
       len(text.splitlines()))
    with statements(s, "SELECT") as asked:
        text = main_commits.csv_text(s, mine, ["uc_a"], weeks, report._csv_cell, cap=120)
    rows = list(csv.reader(io.StringIO(text)))
    cut = [q for q in asked if "main_commits" in q and "LIMIT" in q]
    ck("past its cap the CSV is cut in the statement, the newest first, and its last line says so",
       len(cut) == 1 and len(rows) == 1 + 120 + 1 and rows[-1][0].startswith("truncated: the newest 120")
       and len(rows[-1]) == 1 and rows[1][2] == got["rows"][0]["sha"], (len(cut), len(rows), rows[-1]))
    exact = list(csv.reader(io.StringIO(main_commits.csv_text(
        s, mine, ["uc_a"], weeks, report._csv_cell, cap=153))))
    ck("a file of exactly the cap says nothing of truncation",
       len(exact) == 154 and not exact[-1][0].startswith("truncated"), len(exact))

    # the reads have failed since the second week: what came after is not known to be empty
    with s.sessions_db.begin() as conn:
        conn.execute(update(main_reads).where(main_reads.c.repo == "o/app")
                     .values(read_to=at(1, days=5), error="GitHub answered 502"))
    got = main_commits.report(s, mine, ["uc_a"], weeks)
    app = {r["repo"]: r for r in got["repos"]}["o/App"]
    ck("a week that starts after the last read that worked is not read",
       [w["push"] for w in app["weeks"]] == [None, 0, None, None]
       and (app["queue"], app["pr"], app["push"]) == (1, 1, 0)
       and [r["sha"] for r in got["rows"]] == [sha("a2")], (app["weeks"], got["total"]))
    text = main_commits.csv_text(s, mine, ["uc_a"], weeks, report._csv_cell)
    ck("the 150 pushes of the unread weeks crowd out nothing, in the page or in the CSV",
       got["total"] == 1 and [x[2] for x in list(csv.reader(io.StringIO(text)))[1:]] == [sha("a2")],
       (got["total"], len(text.splitlines())))


_BOUND = re.compile(r"%\(\w+\)s(?:::(?:TIMESTAMP WITH TIME ZONE|[A-Z]+))?")


def shape(statement: str) -> str:
    """A statement on one line, each bound value a `?` (on Postgres too) and each list of them
    folded into one."""
    one = _BOUND.sub("?", " ".join(statement.split()))
    return re.sub(r"\(\?(?:, \?)*\)", "(?)", one)


async def reads_do_not_grow():
    print("== the same statements however much the cell keeps ==")
    weeks = [MONDAY - timedelta(weeks=n) for n in (3, 2, 1, 0)]
    passes, sections = [], []
    for size in (3, 300):
        s = new_store()
        project(s, "uc_a", "o/app")
        for n in range(1, size + 1):
            pr_row(s, "uc_a", "o/app", n, state="merged", base="main", merge_commit=sha(f"o{n}"))
            queued(s, "o/app", n, sha(f"o{n}"))
        gh = Fake()
        gh.set("o/app", line(*[(f"h{i:03d}", 2 + i * 0.001) for i in range(size)]))
        await main_commits.tick(s, gh)
        gh.push("o/app", commit("new", 1, "h000", prs=(1,)))
        with statements(s, "") as asked:
            await main_commits.tick(s, gh)
        passes.append([shape(q) for q in asked])
        ck(f"the new commit is the queue's, by its pull request ({size} kept)",
           kinds(s)["new"] == ("queue", 1), kinds(s).get("new"))
        with statements(s, "") as asked:
            got = main_commits.report(s, {"uc_a": {}}, ["uc_a"], weeks)
        sections.append([shape(q) for q in asked])
        ck(f"and the Report counts every commit kept ({size} kept)",
           sum(got["repos"][0][k] for k in main_commits.KINDS) == size + 1
           and got["total"] == size, (got["repos"][0], got["total"]))
    small, large = passes
    ck("a pass makes the same statements with 300 commits, records and pull requests as with 3",
       small == large, (len(small), len(large), sorted(set(large) ^ set(small))))
    ck("and reads no ticket",
       not [q for q in large if re.search(r"\b(FROM|JOIN) tickets\b", q)],
       [q for q in large if "tickets" in q])
    asked = {t: [q for q in large if q.startswith("SELECT") and f"FROM {t}" in q]
             for t in ("merge_records", "pull_requests", "main_commits")}
    ck("merge records are read only for the commits and pull requests of the page",
       len(asked["merge_records"]) == 1 and "merge_records.merged_sha IN (?)"
       in asked["merge_records"][0] and "merge_records.pr IN (?)" in asked["merge_records"][0],
       asked["merge_records"])
    ck("pull requests only by the commits of the page",
       len(asked["pull_requests"]) == 1
       and "pull_requests.merge_commit IN (?)" in asked["pull_requests"][0],
       asked["pull_requests"])
    ck("kept commits only by their id, or one to say there is any",
       len(asked["main_commits"]) == 2
       and all("main_commits.sha IN (?)" in q or "LIMIT" in q for q in asked["main_commits"]),
       asked["main_commits"])
    small, large = sections
    ck("the Report's section makes the same statements too", small == large,
       (len(small), len(large), sorted(set(large) ^ set(small))))
    ck("and reads no ticket either",
       not [q for q in large if re.search(r"\b(FROM|JOIN) tickets\b", q)])
    own = [q for q in large if "main_commits" in q]
    ck("it counts the commits grouped in SQL and lists only those outside the queue",
       len(own) == 2 and "GROUP BY" in own[0] and "main_commits.kind != ?" in own[1], own)


def node(name, days=1, parent="base", login="ada", git="Ada L", prs=(), subject="Do it"):
    return {"oid": sha(name), "committedDate": ago(days).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "messageHeadline": subject,
            "author": {"user": {"login": login} if login else None, "name": git},
            "parents": {"nodes": [{"oid": sha(parent)}] if parent else []},
            "associatedPullRequests": {"nodes": list(prs)}}


def tied(n, merged=True, base="main", repo="o/app"):
    return {"number": n, "merged": merged, "baseRefName": base,
            "repository": {"nameWithOwner": repo}}


def answer(nodes, head="g1", more=None, name="o/app", branch="main"):
    return {"data": {"repository": {"nameWithOwner": name, "defaultBranchRef": {
        "name": branch, "target": {"oid": sha(head), "history": {
            "pageInfo": {"hasNextPage": bool(more), "endCursor": more or "end"},
            "nodes": nodes}}}}}}


async def github():
    print("== the GraphQL reader ==")
    factory_github.rate_remaining.clear()
    asked, replies = [], []

    def handler(req: httpx.Request):
        asked.append((str(req.url), req.headers.get("authorization"),
                      json.loads(req.content)))
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply
    factory_github._transport = httpx.MockTransport(handler)

    def ok(body, status=200, left="4000", **headers):
        return httpx.Response(status, json=body,
                              headers={"x-ratelimit-remaining": left, **headers})
    s = new_store()
    project(s, "uc_a", "o/app")
    page = await main_commits.read_page(s, "o/app", None, None)
    ck("no credential: said, and GitHub is not asked",
       page.error == main_commits.NO_CREDENTIAL and not asked, page)
    s.upsert_github_credential("gh", "ghp_x")
    replies[:] = [ok(answer([
        node("g1", parent="g2", prs=[tied(1, merged=False), tied(2, base="release"),
                                     tied(3, repo="fork/app"), None, tied(4, repo="O/App")]),
        node("g2", parent="g3", login=None),
        node("g3", parent=None, login=None, git=None)], more="CUR"), left="321")]
    since = datetime(2026, 5, 4, 3, 2, 1, tzinfo=timezone.utc)
    page = await main_commits.read_page(s, "o/app", since, None)
    url, auth, sent = asked[-1]
    ck("asks GitHub's GraphQL API with the credential",
       url == "https://api.github.com/graphql" and auth == "Bearer ghp_x", (url, auth))
    ck("for the repository's default branch since the date",
       sent["variables"] == {"owner": "o", "name": "app", "cursor": None,
                             "since": "2026-05-04T03:02:01Z"}
       and "defaultBranchRef" in sent["query"] and "first: 100" in sent["query"],
       sent["variables"])
    ck("the page: the branch, its head and where the next one starts",
       (page.error, page.branch, page.head, page.cursor) == (None, "main", sha("g1"), "CUR"), page)
    ck("keeps only merged pull requests of this repository into the default branch",
       page.commits[0].prs == (4,), page.commits[0].prs)
    ck("the author is the login, else the git name, else nobody",
       [c.author for c in page.commits] == ["ada", "Ada L", None],
       [c.author for c in page.commits])
    ck("a commit has its sha, time, first line and first parent",
       (page.commits[0].sha, page.commits[0].at, page.commits[0].subject,
        page.commits[0].parent, page.commits[2].parent)
       == (sha("g1"), ago(1), "Do it", sha("g2"), None), page.commits[0])
    ck("GraphQL's count of calls never reaches the REST one the merge queue reads",
       factory_github.rate_remaining == {} and not factory_github.holds,
       (factory_github.rate_remaining, factory_github.holds))

    replies[:] = [ok(answer([node("g1", prs=[tied(8, repo="new/name")])], name="new/name"))]
    page = await main_commits.read_page(s, "o/app", None, "CUR")
    ck("a renamed repository answers to both names, with no further page",
       page.commits[0].prs == (8,) and page.cursor is None
       and asked[-1][2]["variables"]["cursor"] == "CUR"
       and asked[-1][2]["variables"]["since"] is None, page)

    async def failing(reply):
        factory_github.holds.clear()
        replies[:] = [reply]
        return await main_commits.read_page(s, "o/app", None, None)
    page = await failing(ok({"errors": [{"type": "NOT_FOUND",
                                         "message": "Could not resolve to a Repository"}],
                             "data": {"repository": None}}))
    ck("GraphQL errors come back as words",
       page.error == "GitHub: Could not resolve to a Repository" and not page.limited, page)
    page = await failing(ok({"data": {"repository": None}}))
    ck("a repository the credential cannot see",
       page.error == "GitHub shows no such repository to this credential", page)
    page = await failing(ok({"data": {"repository": {"nameWithOwner": "o/app",
                                                     "defaultBranchRef": None}}}))
    ck("an empty repository is no error",
       page.error is None and page.head == "" and page.commits == [], page)
    for label, reply in (
            ("429", ok({"message": "slow down"}, status=429)),
            ("403 with nothing left", ok({"message": "Forbidden"}, status=403, left="0")),
            ("403 with retry-after", ok({}, status=403, **{"retry-after": "60"})),
            ("403 saying so", ok({"message": "You have exceeded a secondary rate limit"},
                                 status=403)),
            ("the GraphQL error", ok({"errors": [{"type": "RATE_LIMITED", "message": "x"}]}))):
        page = await failing(reply)
        ck(f"the rate limit: {label}",
           page.limited and page.error == "GitHub's rate limit is spent; trying again later", page)
    page = await failing(ok({"message": "Forbidden"}, status=403))
    ck("a 403 that is not the rate limit",
       page.error == "GitHub answered 403: Forbidden" and not page.limited, page)
    page = await failing(ok({"message": "Bad credentials"}, status=401))
    ck("a refused credential", page.error == "GitHub answered 401: Bad credentials", page)
    page = await failing(httpx.Response(502, text="<html>"))
    ck("a server error", page.error == "GitHub answered 502", page)
    page = await failing(httpx.Response(200, text="not json"))
    ck("an answer that is not JSON", page.error == "GitHub's answer could not be read", page)
    page = await failing(ok(answer([{"oid": sha("g1")}])))
    ck("a commit with no date", page.error == "GitHub's answer could not be read", page)
    page = await failing(httpx.ConnectError("refused"))
    ck("no connection", page.error == "GitHub could not be reached (ConnectError)", page)

    s.upsert_github_credential("gh2", "ghp_y",
                               api_url="https://ghe.example.com/api/v3")
    asked.clear()
    replies[:] = [ok({"message": "Bad credentials"}, status=401), ok(answer([node("g1")]))]
    page = await main_commits.read_page(s, "o/app", None, None)
    ck("each credential is tried until one can read",
       page.error is None and [a[1] for a in asked] == ["Bearer ghp_x", "Bearer ghp_y"], asked)
    ck("a GitHub Enterprise credential uses its own GraphQL address",
       asked[-1][0] == "https://ghe.example.com/api/graphql", asked[-1][0])
    replies[:] = [ok({}, status=429), ok({"message": "Bad credentials"}, status=401)]
    page = await main_commits.read_page(s, "o/app", None, None)
    ck("when none can, a spent rate limit is what is said", page.limited, page)

    for label, address in (("the GraphQL address", "https://api.github.com/graphql"),
                           ("the REST address", factory_github.API)):
        factory_github.holds.clear()
        factory_github.hold(address, 60)
        s = new_store()
        project(s, "uc_a", "o/app")
        s.upsert_github_credential("gh", "ghp_x")
        asked.clear()
        page = await main_commits.read_page(s, "o/app", None, None)
        ck(f"a hold on {label}: GitHub is not asked", page.limited and not asked, (page, asked))

    factory_github.holds.clear()
    s = new_store()
    project(s, "uc_a", "o/bbb", "o/ccc")
    s.upsert_github_credential("gh", "ghp_x")
    asked.clear()
    replies[:] = [ok(answer([node("y2", parent="y1")], name="o/bbb", more="2"), left="5")]
    _, out = await said(main_commits.tick(s))
    ck("few calls left: no further page, and nothing else read",
       len(asked) == 1 and not rows(s, "o/bbb") and "rate limit" in read(s, "o/bbb")["error"]
       and read(s, "o/ccc") is None and "waits for the next pass" in out,
       (len(asked), read(s, "o/bbb"), read(s, "o/ccc"), out))
    await said(main_commits.tick(s))
    ck("and the next pass asks nothing while the hold lasts", len(asked) == 1, len(asked))

    factory_github.holds.clear()
    s = new_store()
    project(s, "uc_a", "o/app")
    s.upsert_github_credential("gh", "ghp_x")
    replies[:] = [ok(answer([node("g1", parent="g2", prs=[tied(4)])], more="2")),
                  ok(answer([node("g2", days=2)]))]
    await main_commits.tick(s)
    ck("a pass with the default reader keeps what GitHub lists",
       kinds(s) == {"g1": ("pr", 4), "g2": ("push", None)} and read(s)["error"] is None,
       (kinds(s), read(s)))
    factory_github._transport = None
    factory_github.holds.clear()


async def main():
    await kinds_and_walk()
    await stops_and_caps()
    await which_repos()
    report_read()
    await reads_do_not_grow()
    await github()
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
