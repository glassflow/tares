"""The commits on each repository's default branch and how each got there (TR-1681).

The merge ledger (merge_ledger.py) says what every merge through the queue went through. This says
what did not go through it. A background pass (`run`, started by daemon.py) lists, for every
repository on a project's hand-over list, the commits of its default branch since the last read, and
gives each one of three kinds:

- `queue`: the merge queue made it, or its pull request;
- `pr`: a merged pull request into the default branch brought it in, merged by somebody else;
- `push`: neither, so it was pushed straight to the branch.

Only the branch's first-parent line is kept: a merge commit counts once, and the commits it brought
in are part of it. `main_reads` says from when and up to when that line is whole for a repository,
so that the Report (`report`) never counts a week it was not read for as an empty one.

This module owns `main_commits` and `main_reads` of the session store.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Awaitable, Callable

import httpx
from sqlalchemy import and_, case, func, or_, select

from . import factory_github, merge_ledger, pr_facts
from .envelope import now_utc
from .factory import DocError, repo_ok
from .session_store.tables import main_commits, main_reads, pull_requests

HORIZON = timedelta(weeks=26)   # how far back a repository's first read goes
PAGE_CAP = 50                   # the pages of 100 commits one read of a repository may take
EVERY = 900                     # seconds between two passes
FIRST_AFTER = 60                # and from the daemon's start to the first
LISTED = 100                    # the Report lists this many, newest first
CSV_CAP = 10_000                # the CSV holds this many, newest first; past it, a last line says so
KINDS = ("queue", "pr", "push")
SAMPLE_SETTING = "report_demo_seed"     # the demo seed's marker: how far it got, and its projects
KIND_WORDS = {"pr": "Pull request merged outside the queue", "push": "Direct push"}
NO_CREDENTIAL = "no GitHub credential on this Tares can read it (Settings, GitHub)"
_KEPT = ("at", "author", "subject", "pr", "kind")       # what a stored commit says
_COLUMNS = ("Committed at (UTC)", "Repository", "Commit", "Author", "First line", "Kind",
            "Pull request")


@dataclass
class Commit:
    sha: str
    at: datetime                 # the commit's own date, not the time it was pushed
    author: str | None
    subject: str
    parent: str | None           # its first parent
    prs: tuple[int, ...] = ()    # the merged pull requests into the default branch GitHub ties to it


@dataclass
class Page:
    """One page of the default branch's history, or why it could not be read."""
    branch: str = ""             # the default branch's name
    head: str = ""               # and its newest commit; empty for a repository with no commit
    commits: list[Commit] = field(default_factory=list)
    cursor: str | None = None    # where the next page starts; None: this was the last
    error: str | None = None     # in plain words
    limited: bool = False        # GitHub's rate limit stopped it


# (store, repository, since, cursor) -> Page. It never raises.
Reader = Callable[[object, str, "datetime | None", "str | None"], Awaitable[Page]]


# ── reading GitHub ───────────────────────────────────────────────────────────
_QUERY = """query($owner: String!, $name: String!, $cursor: String, $since: GitTimestamp) {
  repository(owner: $owner, name: $name) { nameWithOwner
    defaultBranchRef { name target { oid ... on Commit {
      history(first: 100, after: $cursor, since: $since) {
        pageInfo { hasNextPage endCursor }
        nodes { oid committedDate messageHeadline author { user { login } name }
                parents(first: 1) { nodes { oid } }
                associatedPullRequests(first: 5) {
                  nodes { number merged baseRefName repository { nameWithOwner } } } } } } } } } }"""


def _commit(node: dict, branch: str, names: set[str]) -> Commit:
    """One history node. Raises on a node with no sha or date."""
    author = node.get("author") or {}
    parents = (node.get("parents") or {}).get("nodes") or []
    prs = tuple(
        int(p["number"])
        for p in (node.get("associatedPullRequests") or {}).get("nodes") or []
        if p and p.get("merged") and p.get("baseRefName") == branch
        and str((p.get("repository") or {}).get("nameWithOwner") or "").lower() in names)
    sha = str(node["oid"])
    at = datetime.fromisoformat(str(node["committedDate"]).replace("Z", "+00:00"))
    return Commit(sha, at.astimezone(timezone.utc),
                  (author.get("user") or {}).get("login") or author.get("name") or None,
                  str(node.get("messageHeadline") or ""),
                  str(parents[0]["oid"]) if parents else None, prs)


def _page(data: dict, repo: str) -> Page:
    repository = data.get("repository")
    if not repository:
        return Page(error="GitHub shows no such repository to this credential")
    ref = repository.get("defaultBranchRef")
    if not ref:
        return Page()                              # no commit yet
    branch = str(ref.get("name") or "")
    target = ref.get("target") or {}
    history = target.get("history")
    if history is None:
        return Page(error="GitHub gave no history for the default branch")
    # a renamed repository answers to both names
    names = {repo.lower(), str(repository.get("nameWithOwner") or "").lower()}
    info = history.get("pageInfo") or {}
    return Page(branch=branch, head=str(target.get("oid") or ""),
                commits=[_commit(n, branch, names) for n in history.get("nodes") or []],
                cursor=info.get("endCursor") if info.get("hasNextPage") else None)


async def _ask(token: str, api: str, repo: str, variables: dict) -> Page:
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
               "X-GitHub-Api-Version": "2022-11-28"}
    limited = Page(error="GitHub's rate limit is spent; trying again later", limited=True)
    if factory_github.held(api):                   # a limit on the REST side stops these reads too
        return limited
    try:
        async with httpx.AsyncClient(timeout=20, transport=factory_github._transport,
                                     headers=headers) as cx:
            # the pull request facts' call: it asks nothing while the address is held, and holds it
            # when GitHub says to wait or few calls are left (GraphQL counts apart from REST)
            r = await pr_facts._post(cx, pr_facts.graphql_url(api),
                                     {"query": _QUERY, "variables": variables})
    except pr_facts._Limited:
        return limited
    except Exception as e:  # noqa: BLE001 - said in the page, which the pass keeps and logs
        return Page(error=f"GitHub could not be reached ({type(e).__name__})")
    try:
        body = r.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    errors = [e for e in body.get("errors") or [] if isinstance(e, dict)]
    said = "; ".join(str(e.get("message")) for e in errors)
    message = str(body.get("message") or "")
    if r.status_code != 200:
        return Page(error=f"GitHub answered {r.status_code}" + (f": {message}" if message else ""))
    if errors:
        return Page(error=f"GitHub: {said}")
    try:
        return _page(body["data"], repo)
    except (AttributeError, KeyError, TypeError, ValueError):
        return Page(error="GitHub's answer could not be read")


async def read_page(store, repo: str, since: datetime | None, cursor: str | None) -> Page:
    """One page from GitHub's GraphQL API, with the cell's own credentials, each tried until one
    can read the repository."""
    try:
        tokens = await factory_github._tokens(store, repo)
    except Exception as e:  # noqa: BLE001
        return Page(error=f"the GitHub credentials could not be read ({type(e).__name__})")
    owner, name = repo.split("/", 1)
    variables = {"owner": owner, "name": name, "cursor": cursor,
                 "since": since.strftime("%Y-%m-%dT%H:%M:%SZ") if since else None}
    page, limited = Page(error=NO_CREDENTIAL), None
    for token, api in tokens:
        page = await _ask(token, api, repo, variables)
        if page.error is None:
            return page
        limited = page if page.limited else limited
    return limited or page


# ── which repositories ───────────────────────────────────────────────────────
_refused: set[str] = set()      # list entries already said to be no repository


def _listed(handovers: dict[str, dict]) -> dict[str, tuple[str, set[str]]]:
    """{lower-case owner/name: (the name as written, the projects listing it)} of the hand-over
    repository lists. An entry with no GitHub name is a folder alone and is left out."""
    out: dict[str, tuple[str, set[str]]] = {}
    for project, handover in sorted(handovers.items()):
        for entry in handover.get("repos") or []:
            written = str(entry.get("name") or "").strip()
            try:
                name = repo_ok(written)
            except DocError:
                if written not in _refused:
                    _refused.add(written)
                    print(f"[tares] {written!r} on a project's repository list is not owner/name, "
                          "so its commits are not read", flush=True)
                continue
            if name:
                out.setdefault(name.lower(), (name, set()))[1].add(project)
    return out


def repos_to_read(store) -> list[str]:
    """The repositories a pass reads, the one tried longest ago first (never tried before that), so
    a pass cut short by the rate limit starves none. One that only sample projects list is not on
    GitHub and is never asked about, as the pull request sync never asks about sample data."""
    listed = _listed(store.handovers_by_project(None))
    # the projects the demo seed wrote, as its marker names them: no ticket is read to find them
    sample = set(json.loads(store.get_setting(SAMPLE_SETTING) or "{}").get("projects") or ())
    names = {key: name for key, (name, projects) in listed.items() if projects - sample}
    if not names:
        return []
    with store.sessions_db.read() as conn:
        tried = dict(conn.execute(select(main_reads.c.repo, main_reads.c.read_at).where(
            main_reads.c.repo.in_(list(names)))).all())
    never = datetime.min.replace(tzinfo=timezone.utc)
    return [names[k] for k in sorted(names, key=lambda k: (tried.get(k) or never, k))]


# ── one repository ───────────────────────────────────────────────────────────
def _before(store, key: str) -> tuple[dict | None, bool]:
    """The repository's read row (None: never tried) and whether any commit of it is kept."""
    c = main_commits
    with store.sessions_db.read() as conn:
        read = conn.execute(select(main_reads).where(main_reads.c.repo == key)).mappings().first()
        any_kept = conn.execute(select(c.c.sha).where(c.c.repo == key).limit(1)).first()
    return (dict(read) if read else None), any_kept is not None


def _kept(store, key: str, page: list[Commit]) -> dict[str, dict]:
    """The stored commits among a page's and their first parents, by sha: all a read compares
    with, so a pass never loads a repository's whole history."""
    shas = sorted({s for c in page for s in (c.sha, c.parent) if s})
    if not shas:
        return {}
    c = main_commits
    with store.sessions_db.read() as conn:
        rows = conn.execute(select(c).where(c.c.repo == key, c.c.sha.in_(shas))).mappings().all()
    return {r["sha"]: dict(r) for r in rows}


def classify(commit: Commit, queued_shas: dict[str, int], queued_prs: set[int],
             merged: dict[str, int]) -> tuple[str, int | None]:
    """(kind, pull request number) of a commit. `queued_shas` and `queued_prs` are what the merge
    queue merged, by the commit it made and by number; `merged` is {merge commit: number} of the
    merged pull requests into the default branch that this cell knows."""
    queued = next((n for n in commit.prs if n in queued_prs), None)
    if commit.sha in queued_shas or queued is not None:
        return "queue", queued_shas.get(commit.sha, queued)
    if commit.prs:
        return "pr", commit.prs[0]
    if commit.sha in merged:     # GitHub did not tie it to the pull request yet; the cell knows it
        return "pr", merged[commit.sha]
    return "push", None


def _save(store, key: str, repo: str, commits: list[Commit], branch: str,
          stored: dict[str, dict], read_from: datetime, now: datetime) -> None:
    """Classify the commits read and write the ones that are new or say something else now, with
    the read itself, in one transaction."""
    shas = [c.sha for c in commits]
    merged = store.merge_commits(key, branch, shas)
    queue = merge_ledger.queue_merges(store, key, shas, sorted({n for c in commits for n in c.prs}))
    queued_shas = {q["merged_sha"]: q["pr"] for q in queue if q["merged_sha"]}
    queued_prs = {q["pr"] for q in queue}
    changed = []
    for c in commits:
        kind, pr = classify(c, queued_shas, queued_prs, merged)
        row = {"repo": key, "sha": c.sha, "at": c.at, "author": c.author, "subject": c.subject,
               "pr": pr, "kind": kind}
        old = stored.get(c.sha)
        if old is None or any(old[k] != row[k] for k in _KEPT):
            changed.append(row)
    insert = store.sessions_db.upsert(main_commits)
    put = insert.on_conflict_do_update(index_elements=["repo", "sha"],
                                       set_={k: insert.excluded[k] for k in _KEPT})
    what = {"repo_name": repo, "read_from": read_from, "read_to": now, "read_at": now,
            "error": None}
    read = store.sessions_db.upsert(main_reads).values(repo=key, **what).on_conflict_do_update(
        index_elements=["repo"], set_=what)
    with store.sessions_db.begin() as conn:
        if changed:
            conn.execute(put, changed)
        conn.execute(read)


def _failed(store, key: str, repo: str, error: str, before: dict | None, now: datetime) -> None:
    """Keep why a read failed. The commits read before, `read_from` and `read_to` stay as they
    are. Logged when the reason is new, not on every pass."""
    what = {"repo_name": repo, "read_at": now, "error": error}
    put = store.sessions_db.upsert(main_reads).values(repo=key, **what).on_conflict_do_update(
        index_elements=["repo"], set_=what)
    with store.sessions_db.begin() as conn:
        conn.execute(put)
    if (before or {}).get("error") != error:
        print(f"[tares] the commits on main of {repo} were not read: {error}", flush=True)


async def read_repo(store, repo: str, reader: Reader = read_page) -> bool:
    """Read one repository's default branch and keep what is new. A first read goes back HORIZON;
    a later one asks with no date, since a pushed commit can carry an old one, and goes back until
    it meets a commit already kept. True when GitHub's rate limit stopped it."""
    key, now = repo.lower(), now_utc()
    before, any_kept = await asyncio.to_thread(_before, store, key)
    stored: dict[str, dict] = {}
    known_from = (before or {}).get("read_from")
    since = None if known_from else (now - HORIZON).replace(microsecond=0)
    unread: dict[str, Commit] = {}      # fetched and not (or not yet) on the first-parent line
    chain: list[Commit] = []
    branch, wanted, cursor, pages, joined, capped = "", None, None, 0, False, False
    while True:
        try:
            page = await reader(store, repo, since, cursor)
        except Exception as e:  # noqa: BLE001 - a reader answers an error; one that raised too
            page = Page(error=f"the read failed ({type(e).__name__}: {e})")
        if page.error:
            await asyncio.to_thread(_failed, store, key, repo, page.error, before, now)
            return page.limited
        pages += 1
        if pages == 1:
            branch, wanted = page.branch, page.head or None
        unread.update((c.sha, c) for c in page.commits)
        stored.update(await asyncio.to_thread(_kept, store, key, page.commits))
        while wanted in unread:
            commit = unread.pop(wanted)
            chain.append(commit)
            joined = joined or commit.sha in stored
            wanted = commit.parent
        if known_from and (joined or wanted in stored):
            break                       # the rest is kept already
        if known_from and not any_kept and chain and chain[-1].at < known_from:
            break                       # nothing is kept to meet, and this is old enough
        if wanted is None or page.cursor is None:
            break                       # the first commit, or nothing further back to ask for
        if pages >= PAGE_CAP:
            capped = True
            break
        cursor = page.cursor
    read_from = known_from or since
    if capped and chain:                # claim no more than the line walked
        read_from = max(chain[-1].at, read_from)
        print(f"[tares] the commits on main of {repo} filled {PAGE_CAP} pages; they are kept "
              f"since {read_from:%Y-%m-%d %H:%M} UTC", flush=True)
    await asyncio.to_thread(_save, store, key, repo, chain, branch, stored, read_from, now)
    return False


# ── the background pass ──────────────────────────────────────────────────────
async def tick(store, reader: Reader = read_page, stop: asyncio.Event | None = None) -> None:
    """One pass over every repository."""
    for repo in await asyncio.to_thread(repos_to_read, store):
        if stop is not None and stop.is_set():
            return
        try:
            limited = await read_repo(store, repo, reader)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - one repository never stops the others
            print(f"[tares] reading the commits on main of {repo} failed: "
                  f"{type(e).__name__}: {e}", flush=True)
            continue
        if limited:
            print("[tares] reading the commits on main waits for the next pass: GitHub's rate "
                  "limit", flush=True)
            return


async def run(store, stop: asyncio.Event, every: float = EVERY, first: float = FIRST_AFTER,
              reader: Reader = read_page) -> None:
    """The daemon's pass. Off when the pull request sync is off (TARES_PR_SYNC_SECONDS)."""
    if os.getenv("TARES_PR_SYNC_SECONDS", "120").strip().lower() in ("off", "0", "none"):
        print("[tares] the commits on main are not read: TARES_PR_SYNC_SECONDS is off", flush=True)
        return
    delay = first
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
            return
        except asyncio.TimeoutError:
            pass
        delay = every
        try:
            await tick(store, reader, stop)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"[tares] reading the commits on main failed: {type(e).__name__}: {e}",
                  flush=True)


# ── the Report's section ─────────────────────────────────────────────────────
def _commit_url(pr_url: str | None, key: str, sha: str) -> str | None:
    """The commit's page, on the host that a stored pull request of the same repository is on
    (github.com or an Enterprise one). None when no such address is known."""
    m = re.match(r"^(https://[^/\s]+/([^/\s]+/[^/\s]+))/pull/\d+", pr_url or "")
    return f"{m.group(1)}/commit/{sha}" if m and m.group(2).lower() == key else None


def _picked(visible: dict[str, dict], keys: list[str], weeks: list[date]):
    """What both the page and its CSV read the commits through: the tables joined, the week of a
    commit as an index into `weeks`, and the conditions. A commit counts when it is of a listed
    repository, in the range, in a week its repository was read (a week that ends before the
    repository's `read_from`, or starts after its last read that worked, `read_to`, was not read),
    and its pull request belongs to none of the projects the caller cannot open. The read weeks
    are part of the statement, so no row is fetched to be thrown away."""
    c, r, p = main_commits, main_reads, pull_requests
    starts = [datetime.combine(w, time(), timezone.utc) for w in weeks]
    ends = [at + timedelta(days=7) for at in starts]
    newest_first = list(reversed(list(enumerate(starts))))
    index = case(*[(c.c.at >= at, i) for i, at in newest_first])
    week_start = case(*[(c.c.at >= at, at) for i, at in newest_first])
    week_end = case(*[(c.c.at >= at, ends[i]) for i, at in newest_first])
    shown = c.join(r, r.c.repo == c.c.repo).outerjoin(
        p, and_(p.c.repo == c.c.repo, p.c.number == c.c.pr))
    wanted = (c.c.repo.in_(keys), c.c.at >= starts[0], c.c.at < ends[-1],
              r.c.read_from < week_end, week_start <= r.c.read_to,
              or_(p.c.project.is_(None), p.c.project == "", p.c.project.in_(list(visible))))
    return shown, index, wanted


def report(store, visible: dict[str, dict], ids: list[str], weeks: list[date]) -> dict:
    """The Report's section of commits outside the merge queue, for the repositories the projects
    `ids` list, over the weeks of the Mondays `weeks`. A commit whose pull request belongs to a
    project outside `visible` is neither listed nor counted. A week that ends before the
    repository's `read_from`, or starts after its last read that worked (`read_to`), has null
    counts: it was not read, which is not the same as empty.
    `rows` are the newest LISTED commits of kind pr or push, cut in SQL, and `total` is how many
    there are, summed from the counts. The page carries no CSV: `csv_text` answers it on a request
    of its own. Three statements however many commits and repositories there are: how each
    repository's reads stand, the counts grouped in SQL, and the commits listed (the queue's
    are only counted)."""
    listed = _listed(store.handovers_by_project(ids))
    keys = sorted(listed)
    reads: dict = {}
    grouped: list = []
    commits: list = []
    if keys:
        c, r, p = main_commits, main_reads, pull_requests
        a_url = (select(p.c.url).where(p.c.repo == r.c.repo, p.c.url.like("https://%"))
                 .order_by(p.c.number.desc()).limit(1).correlate(r).scalar_subquery())
        shown, index, wanted = _picked(visible, keys, weeks)
        each = select(c.c.repo, index.label("week"), c.c.kind).select_from(shown).where(
            *wanted).subquery()
        with store.sessions_db.read() as conn:
            reads = {x["repo"]: x for x in conn.execute(select(
                r.c.repo, r.c.read_from, r.c.read_to, r.c.read_at, r.c.error,
                a_url.label("pr_url"))
                .where(r.c.repo.in_(keys))).mappings()}
            grouped = conn.execute(
                select(each.c.repo, each.c.week, each.c.kind, func.count())
                .group_by(each.c.repo, each.c.week, each.c.kind)).all()
            commits = conn.execute(
                select(c.c.repo, c.c.sha, c.c.at, c.c.author, c.c.subject, c.c.pr, c.c.kind)
                .select_from(shown).where(*wanted, c.c.kind != "queue")
                .order_by(c.c.at.desc(), c.c.repo, c.c.sha).limit(LISTED)).mappings().all()
    read_weeks = {}                     # repository -> the Mondays that were read
    for key, x in reads.items():
        start, end = x["read_from"], x["read_to"]
        read_weeks[key] = {w for w in weeks if start is not None and end is not None
                           and start < datetime.combine(w + timedelta(days=7), time(), timezone.utc)
                           and datetime.combine(w, time(), timezone.utc) <= end}
    counts = Counter({(key, weeks[i], kind): n for key, i, kind, n in grouped})
    rows = [{"repo": listed[x["repo"]][0], "sha": x["sha"], "at": x["at"].isoformat(),
             "author": x["author"], "subject": x["subject"], "kind": x["kind"],
             "kind_words": KIND_WORDS[x["kind"]], "pr": x["pr"],
             "url": _commit_url(reads[x["repo"]]["pr_url"], x["repo"], x["sha"])}
            for x in commits]
    repos = []
    for key in keys:
        x = reads.get(key)
        seen = read_weeks.get(key, set())
        by_week = [{"week": w.isoformat(),
                    **{k: counts[key, w, k] if w in seen else None for k in KINDS}}
                   for w in weeks]
        repos.append({
            "repo": listed[key][0],
            "read_from": x["read_from"].isoformat() if x and x["read_from"] else None,
            "read_at": x["read_at"].isoformat() if x and x["read_at"] else None,
            "error": x["error"] if x else None,
            **{k: sum(counts[key, w, k] for w in seen) if seen else None for k in KINDS},
            "weeks": by_week})
    total = sum(n for (_, _, kind), n in counts.items() if kind != "queue")
    return {"repos": repos, "total": total, "rows": rows, "csv_limit": CSV_CAP}


def csv_text(store, visible: dict[str, dict], ids: list[str], weeks: list[date],
             cell: Callable, cap: int = CSV_CAP) -> str:
    """The commits of kind pr or push that `report` counts for the same arguments, newest first,
    as CSV, each value through `cell`: at most `cap`, cut in the statement (it asks for one more, to
    know there are more), and when there are more a last line says the file stops there. Two
    statements however many there are: the lists of the projects, and the commits."""
    listed = _listed(store.handovers_by_project(ids))
    keys = sorted(listed)
    out = io.StringIO()
    write = csv.writer(out).writerow
    write(_COLUMNS)
    if keys:
        c = main_commits
        shown, _, wanted = _picked(visible, keys, weeks)
        with store.sessions_db.read() as conn:
            commits = conn.execute(
                select(c.c.repo, c.c.sha, c.c.at, c.c.author, c.c.subject, c.c.pr, c.c.kind)
                .select_from(shown).where(*wanted, c.c.kind != "queue")
                .order_by(c.c.at.desc(), c.c.repo, c.c.sha).limit(cap + 1)).mappings().all()
            for x in commits[:cap]:
                write([cell(v) for v in (
                    x["at"].isoformat(), listed[x["repo"]][0], x["sha"],
                    x["author"] or "not recorded", x["subject"], KIND_WORDS[x["kind"]],
                    x["pr"] or "none")])
            if len(commits) > cap:
                write([f"truncated: the newest {cap} commits are in this file, choose a shorter range for the rest"])
    return out.getvalue()
