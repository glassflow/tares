"""One fresh review per commit, asked of an outside review tool that ended its review undecided (TR-1977).

After a tool such as CodeRabbit asks for changes and the builder pushes a fix, it can finish its review of
the fix without a decision, because its earlier comments are still open. A full review of the commit
decides. The tool's verdict says when that is so (`askable`), and Tares asks right after the sync read it.

Once per commit: a row of `review_requests` for the tool, the pull request and the commit is written before
anything is sent, so refreshes at the same time, two tickets on one pull request and a restart send one
request. The row holds a random code that the request carries. When a try is cut short or gets no clear
answer, the next one, RETRY_MINUTES later, first looks for that code on the pull request, so it finds the
request whichever account wrote it. After TRIES tries Tares stops.

One at a time per pull request: the tool reviews the commit the pull request has when it starts, so a request
for an earlier commit can still be on its way to this one. No try starts while one for another commit may be
running, and the tool's `request_review` gets the earlier requests to see whether one is still to come.

It decides nothing. A request that fails leaves the wait and its question to a person as they are
(review_wait.py), and only the tool's approval lets a pull request merge (merge_ready).
"""
from __future__ import annotations

import asyncio
import secrets
from datetime import timedelta

from . import review_wait
from .envelope import now_utc
from .integrations.review import GateUnreadable
from .integrations.types import PRRef

TRIES = 5
RETRY_MINUTES = 5
TRY_SECONDS = 120       # a try ends well before the next may start, so two never run at once


def _key(name: str, pr: PRRef) -> tuple[str, str, int, str]:
    return name, pr.repo.lower(), pr.number, pr.head


def _claim(store, name: str, pr: PRRef, mark: tuple) -> tuple[str, list[dict]]:
    """The code of the request when this caller asks now, else "", and the pull request's rows for other
    commits. The ticket still waits for this tool's review of this commit."""
    from . import factory_api       # here: factory_api imports this module
    now = now_utc()
    with store._swrite:
        cur = store.get_ticket(pr.project_uid, pr.ticket)
        if (factory_api.rounds_mark(store, pr.ticket) != mark
                or review_wait._over(cur, {"repo": pr.repo, "pr": pr.number, "head": pr.head})
                or (factory_api.read_outside_gate(store, pr.project_uid) or ("",))[0] != name):
            return "", []
        code = store.review_request_claim(*_key(name, pr), now, now - timedelta(minutes=RETRY_MINUTES), TRIES,
                                          secrets.token_hex(16))
        return code, [r for r in store.review_requests_of(*_key(name, pr)[:3]) if r["head"] != pr.head]


async def ask(store, tool, name: str, pr: PRRef, mark: tuple) -> None:
    """Ask `tool`, the gate `name`, for a fresh review of `pr.head`, if nobody did yet. `mark` is
    factory_api.rounds_mark from before the tool was read."""
    if not hasattr(tool, "request_review"):
        return
    code, earlier = await asyncio.to_thread(_claim, store, name, pr, mark)
    if not code:
        return
    url = said = ""
    try:
        url = await asyncio.wait_for(tool.request_review(pr, code, earlier), TRY_SECONDS)
    except Exception as e:  # noqa: BLE001 - tried again later
        said = (str(e) if isinstance(e, GateUnreadable) else "it took too long"
                if isinstance(e, asyncio.TimeoutError) else f"{type(e).__name__} while it was asked")
        print(f"[tares] {name} could not be asked for a review of {pr.repo}#{pr.number}: {said}", flush=True)
    await asyncio.to_thread(lambda: store.review_request_end(
        *_key(name, pr), asked_at=now_utc() if url else None, url=url, said=said[:300]))


def words(store, name: str, title: str, repo: str, pr: int, head: str) -> str:
    """What became of the request for this commit, for the words of its wait."""
    row = store.review_request(name, repo.lower(), pr, head)
    if row and row["asked_at"]:
        return f"Tares asked {title} once for a full review of this commit"
    return f"Tares could not ask {title} for a full review: {row['said']}" if row and row["said"] else ""
