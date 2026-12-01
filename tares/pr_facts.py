"""The facts of the factory's pull requests, read in the background (TR-1679), so that a page shows
them without asking GitHub.

`refresh` is one pass. It makes the row of a pull request that a review round or the merge queue
names and the table does not hold (on the first pass after a start every one named, then those of the
rounds and queue rows written since the last pass), takes the rows that are due (an open one every 15 minutes, a
closed one once after it closed, a failed one after an hour; store.pr_facts_due), asks the reader
for up to BATCH of one repository at a time and writes what came back: the facts, the merge commit
and the files. `read_batch` is the reader the daemon uses, GitHub's GraphQL API. A rate limit stops
the reads and marks nothing as failed (factory_github.note_limit and held).
"""
from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta

import httpx

from . import factory_github as gh
from .envelope import now_utc
from .factory_store import PR_UNANSWERED, PR_UNREADABLE

BATCH = 40                                  # pull requests in one query
PASS_MOST = 300                             # a pass asks for no more than this many
OPEN_AFTER = timedelta(minutes=15)
RETRY_AFTER = timedelta(hours=1)            # a read GitHub refused is asked again after this
ANSWER_AGAIN = timedelta(minutes=15)        # one GitHub did not answer (a blip) is asked sooner
MERGE_COMMIT_LATE = timedelta(hours=1)      # how long a merged one is asked again for its commit
FILES_MOST = 1000                           # of one pull request
WAKE_MOST = 300                             # seconds between passes, at most
PATH_BYTES = 2600                           # repo and path together: Postgres indexes about 2700
UNREADABLE = PR_UNREADABLE                  # starts the error of a repository the cell cannot read

_FIELDS = """url state isDraft title createdAt updatedAt mergedAt closedAt
  author { __typename login } mergedBy { __typename login }
  additions deletions changedFiles commits { totalCount }
  baseRefName headRefName headRefOid mergeCommit { oid }
  files(first: 100) { pageInfo { hasNextPage endCursor } nodes { path additions deletions changeType } }"""

_MORE_FILES = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    files(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { path additions deletions changeType } } } } }"""


class _Limited(Exception):
    """GitHub asked to be left alone."""


def _why(e: Exception) -> str:
    """An exception in one line: httpx and SQLAlchemy put more lines under the first."""
    return f"{type(e).__name__}: {(str(e).splitlines() or [''])[0]}"


def graphql_url(api: str) -> str:
    """The GraphQL address that goes with a REST API base (GitHub Enterprise has /api/graphql)."""
    return api[:-len("v3")] + "graphql" if api.endswith("/api/v3") else api + "/graphql"


def _query(numbers: list[int]) -> str:
    asked = " ".join(f"p{int(n)}: pullRequest(number: {int(n)}) {{ ...pr }}" for n in numbers)
    return ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
            f"{asked} }} }} fragment pr on PullRequest {{ {_FIELDS} }}")


async def _post(cx: httpx.AsyncClient, url: str, body: dict) -> httpx.Response:
    """One GraphQL call, unless the API is held. Raises _Limited when the answer says to wait.
    GraphQL counts its calls apart from the REST ones, so what is left of them never goes into
    factory_github.rate_remaining; under the floor it holds this address until the reset."""
    if gh.held(url):
        raise _Limited()
    r = await cx.post(url, json=body)
    if gh.note_limit(url, r):
        raise _Limited()
    try:
        left = int(r.headers.get("x-ratelimit-remaining", ""))
    except ValueError:
        return r
    if left < gh.RATE_FLOOR:
        try:
            wait = float(r.headers.get("x-ratelimit-reset", "")) - time.time()
        except ValueError:
            wait = None
        gh.hold(url, wait)
    return r


def _login(who) -> str | None:
    """The login, as the REST reads store it: a bot's ends in [bot]."""
    if not isinstance(who, dict) or not who.get("login"):
        return None
    return str(who["login"]) + ("[bot]" if who.get("__typename") == "Bot" else "")


def _facts(node: dict) -> dict:
    """A GraphQL pull request in factory_github.read_pr's keys (without its files)."""
    merged = node.get("state") == "MERGED"
    return {
        "url": node.get("url"), "branch": node.get("headRefName"), "base": node.get("baseRefName"),
        "head": node.get("headRefOid"), "state": "open" if node.get("state") == "OPEN" else "closed",
        "merged": merged, "draft": bool(node.get("isDraft")), "title": node.get("title"),
        "author": _login(node.get("author")), "merged_by": _login(node.get("mergedBy")),
        "created_at": node.get("createdAt"), "updated_at": node.get("updatedAt"),
        "merged_at": node.get("mergedAt"), "closed_at": node.get("closedAt"),
        "additions": node.get("additions"), "deletions": node.get("deletions"),
        "changed_files": node.get("changedFiles"),
        "commits": (node.get("commits") or {}).get("totalCount"),
        "merge_commit": (node.get("mergeCommit") or {}).get("oid") if merged else None,
    }


async def _files(cx: httpx.AsyncClient, url: str, variables: dict, page) -> tuple[list[dict], bool]:
    """(files, more) of one pull request: the page the batch brought and the pages after it, up to
    FILES_MOST. `more` when GitHub holds files that are not in the list. Raises when a page does
    not come."""
    files: list[dict] = []
    while True:
        if not isinstance(page, dict):
            raise ValueError("no page of files")
        files += [{"path": f.get("path"), "additions": f.get("additions"),
                   "deletions": f.get("deletions"),
                   "change": str(f.get("changeType") or "").lower() or None}
                  for f in page.get("nodes") or [] if isinstance(f, dict)]
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return files[:FILES_MOST], len(files) > FILES_MOST
        if len(files) >= FILES_MOST:
            return files[:FILES_MOST], True
        r = await _post(cx, url, {"query": _MORE_FILES,
                                  "variables": {**variables, "after": info.get("endCursor")}})
        r.raise_for_status()
        page = ((((r.json().get("data") or {}).get("repository") or {})
                 .get("pullRequest")) or {}).get("files")


async def _ask(tokens: list[tuple[str, str]], repo: str, numbers: list[int],
               trouble: list[str]) -> dict | None:
    """One query, trying each credential in turn: {number: facts or {"error": why}}, without the
    numbers it did not read. {} under a rate limit. None when GitHub did not manage the query,
    and why goes into `trouble`."""
    owner, _, name = repo.partition("/")
    variables = {"owner": owner, "name": name}
    refused, unanswered = "no GitHub credential on this Tares can read it (Settings, GitHub)", ""
    for tok, api in tokens:
        url = graphql_url(api)
        try:
            async with httpx.AsyncClient(timeout=30, transport=gh._transport,
                                         headers=gh._headers(tok)) as cx:
                r = await _post(cx, url, {"query": _query(numbers), "variables": variables})
                if r.status_code in (401, 403, 404):
                    refused = f"GitHub answered {r.status_code}"
                    continue
                r.raise_for_status()
                body = r.json()
                errors = [e for e in body.get("errors") or [] if isinstance(e, dict)]
                repository = (body.get("data") or {}).get("repository")
                if not isinstance(repository, dict):
                    kinds = {e.get("type") for e in errors}
                    if kinds & {"NOT_FOUND", "FORBIDDEN"}:
                        refused = "GitHub does not show it to the cell's credential"
                        continue
                    raise ValueError(str((errors[0] if errors else {}).get("message")
                                         or "no repository in the answer")[:300])
                of: dict[str, list[dict]] = {}          # the errors of each pull request
                for e in errors:
                    path = e.get("path") or []
                    if len(path) > 1 and path[0] == "repository":
                        of.setdefault(path[1], []).append(e)
                if all(repository.get(f"p{n}") is None
                       and any(e.get("type") == "FORBIDDEN" for e in of.get(f"p{n}", []))
                       for n in numbers):
                    refused = "GitHub does not let the cell's credential read its pull requests"
                    continue
                out: dict = {}
                for n in numbers:
                    node, errs = repository.get(f"p{n}"), of.get(f"p{n}", [])
                    if not isinstance(node, dict):
                        kinds = {e.get("type") for e in errs}
                        if "NOT_FOUND" in kinds:
                            out[n] = {"error": f"GitHub has no pull request #{n} in {repo}"}
                        elif "FORBIDDEN" in kinds:
                            out[n] = {"error": f"GitHub does not let the cell read {repo}#{n}"}
                        continue
                    try:
                        files, more = await _files(cx, url, {**variables, "number": n},
                                                   node.get("files"))
                    except _Limited:
                        continue
                    except Exception as e:
                        out[n] = {"error": f"GitHub did not give the files of {repo}#{n}"}
                        print(f"[tares] pull request facts: the files of {repo}#{n} did not come: "
                              f"{_why(e)}", flush=True)
                        continue
                    out[n] = {**_facts(node), "files": files, "files_more": more}
                return out
        except _Limited:
            return {}
        except Exception as e:
            unanswered = _why(e)
    if unanswered:
        trouble.append(unanswered)
        return None
    return {n: {"error": f"{UNREADABLE}: {refused}"} for n in numbers}


async def _halving(tokens, repo: str, numbers: list[int], trouble: list[str],
                   one_of_many: bool = False) -> dict:
    """_ask, and when GitHub does not manage a query, the same in halves, so that one pull request
    too big to answer does not keep the others from being read. It is marked as failed once it is
    asked alone while the others were answered (`one_of_many`). When both halves fail, GitHub is
    down rather than one pull request, and nothing is marked."""
    got = await _ask(tokens, repo, numbers, trouble)
    if got is not None:
        return got
    if len(numbers) == 1:
        error = f"{PR_UNANSWERED} {repo}#{numbers[0]}"
        return {numbers[0]: {"error": error}} if one_of_many else {}
    halves = numbers[:len(numbers) // 2], numbers[len(numbers) // 2:]
    answers = [await _ask(tokens, repo, half, trouble) for half in halves]
    if all(a is None for a in answers):
        return {}
    out: dict = {}
    for half, answer in zip(halves, answers):
        out.update(answer if answer is not None
                   else await _halving(tokens, repo, half, trouble, one_of_many=True))
    return out


async def read_batch(store, repo: str, numbers: list[int]) -> dict[int, dict]:
    """These pull requests of one repository as GitHub has them, up to BATCH in one query:
    {number: facts or {"error": why}}. Facts are factory_github.read_pr's keys, with `files`
    ({path, additions, deletions, change}) and `files_more`. A number that is not in the answer was
    not read: a rate limit, or a GitHub that did not answer. An error that starts with UNREADABLE
    says that no credential of this cell reads the repository."""
    tokens = await gh._tokens(store, repo)
    out: dict = {}
    for i in range(0, len(numbers), BATCH):
        some, trouble = numbers[i:i + BATCH], []
        got = await _halving(tokens, repo, some, trouble)
        if trouble:             # one line for these, however many credentials and halves asked
            print(f"[tares] pull request facts: GitHub did not answer for {repo} "
                  f"({len(some)} pull requests asked): {trouble[0]}", flush=True)
        if not got:
            break
        out.update(got)
    return out


def _count(v) -> int | None:
    return v if type(v) is int and 0 <= v < 2 ** 63 else None


def _kept(repo: str, pr: dict) -> tuple[list[dict], bool]:
    """(the files to keep, whether they are all of the pull request's). A path the table cannot
    hold or index is left out, and the files are then not all of them."""
    files, dropped = {}, False
    for f in pr.get("files") or []:
        path = f.get("path")
        try:
            fits = (isinstance(path, str) and path and "\x00" not in path
                    and len(repo.encode()) + len(path.encode()) <= PATH_BYTES)
        except UnicodeEncodeError:
            fits = False
        if not fits:
            dropped = True
            continue
        files[path] = {"path": path, "additions": _count(f.get("additions")),
                       "deletions": _count(f.get("deletions")),
                       "change": str(f.get("change") or "").lower() or None}
    total = pr.get("changed_files")
    complete = ("files" in pr and not dropped and not pr.get("files_more")
                and (type(total) is not int or len(files) >= total))
    return list(files.values()), complete


def _write(store, repo: str, numbers: list[int], got: dict, read_at) -> None:
    """What the reader answered for these numbers of one repository, into the store."""
    failed: dict[str, list[int]] = {}
    for n in numbers:
        pr = got.get(n)
        if pr is None:
            continue                    # not read: due again at the next pass
        if pr.get("error"):
            failed.setdefault(str(pr["error"]), []).append(n)
            continue
        try:
            files, complete = _kept(repo, pr)
            store.pr_facts_write(repo, n, pr, files, complete, read_at)
        except Exception as e:
            print(f"[tares] pull request facts: {repo}#{n} was not kept: {_why(e)}", flush=True)
            failed.setdefault(f"the cell could not keep this read: {type(e).__name__}", []).append(n)
    for error, of in failed.items():
        store.pr_facts_failed(repo, of, error, read_at)


async def refresh(store, reader=read_batch, since=None) -> None:
    """One pass over the pull requests that are due, at most PASS_MOST of them (the store's
    statement stops there), a repository's together. `reader(store, repo, numbers)` answers
    {number: facts or {"error": why}}."""
    await asyncio.to_thread(store.pr_facts_rows, since)
    now = now_utc()
    due = await asyncio.to_thread(store.pr_facts_due, now - OPEN_AFTER, now - RETRY_AFTER,
                                  now - ANSWER_AGAIN, MERGE_COMMIT_LATE, PASS_MOST)
    repos: dict[str, tuple[str, list[int]]] = {}
    for repo, number, name in due:
        repos.setdefault(repo, (name, []))[1].append(number)
    for repo, (name, numbers) in repos.items():
        for i in range(0, len(numbers), BATCH):
            some = numbers[i:i + BATCH]
            read_at = now_utc()                 # before the call: what it saw is no newer
            try:
                got = await reader(store, name, some) or {}
            except Exception as e:              # one repository's failure never stops the others
                print(f"[tares] pull request facts: {name} was not read: {_why(e)}", flush=True)
                break
            await asyncio.to_thread(_write, store, repo, some, got, read_at)


async def run(store, stop: asyncio.Event) -> None:
    """The daemon's loop: a pass every TARES_PR_SYNC_SECONDS (120) and at least every WAKE_MOST
    seconds, so a closed pull request is read within minutes. "off" turns it off, as it does the
    pull request sync. The first pass waits one interval. It never stops on an error. Each pass
    looks for new rows from OPEN_AFTER before the last one that worked, the first at all of them."""
    every = os.getenv("TARES_PR_SYNC_SECONDS", "120").strip().lower()
    if every in ("off", "0", "none"):
        return
    since = None                                # every round and queue row, once
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=min(float(every), WAKE_MOST))
            return
        except asyncio.TimeoutError:
            pass
        began = now_utc()
        try:
            await refresh(store, since=since)
            since = began - OPEN_AFTER          # a margin for a write that was slow to commit
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[tares] pull request facts failed: {_why(e)}", flush=True)
