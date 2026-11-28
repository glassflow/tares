"""The factory Reviews page (TR-735): GET /api/factory/reviews.

Every pull request that is in review, across projects, in four lists: the ones that wait for the
caller's merge, the ones that wait for someone else's (named for them), the ones a named role of
the crew has next, and the ones nobody is on (TR-1009). Whose merge it is comes from
`factory_waiting.pr_owners` (the owner of the ticket, factory_owners). Which list is decided in one place,
`factory_waiting.review_split` (assumption A10: a pull request waits for the person when its
project's autonomy is L3-review and the reviewer passed it on its current commit), the same
function the home page's "PRs to review" reads, so the two always agree.

The rows come from the review queue (`h.fx.queue()`), read once. The strings are the cell's own
words around the person's own text (project, ticket and pull request titles); the page escapes
every one of them, the API sends them raw.
"""
from __future__ import annotations

from .. import read_sets as reads

import re
from urllib.parse import quote

from fastapi import Query, Request

from .. import factory_home as fh
from .. import factory_waiting as fw
from .. import status_words
from ..envelope import now_utc
from ..deps import Deps

AUTONOMY_TEXT = {
    "L3-review": "You merge every pull request after the crew's review.",
    "L4-ship": "The crew merges after its review and green CI.",
}
# the dot of a CI sentence: ok (green), bad (red), go (amber, still going), none (grey)
_CI_TONE = {"success": "ok", "failure": "bad", "pending": "go"}
CI = {k: (status_words.CI[k], tone) for k, tone in _CI_TONE.items()}
NO_CI = (status_words.NO_CI, "none")
_PULL = re.compile(r"/pull/(\d+)")


def review_words(verdict: dict | None) -> str:
    """What the reviewer said, in a sentence."""
    v = verdict or {}
    kind, rnd = v.get("verdict"), v.get("round")
    suffix = f", round {rnd}" if rnd else ""
    if kind == "pass":
        return f"Passed{suffix}" if v.get("current") else "Passed on an older commit"
    if kind == "changes":
        return f"Changes asked{suffix}"
    if kind == "block":
        return status_words.reviewer_stopped() + suffix
    return "Not reviewed yet"


def milestone_words(milestones: list[dict], mid: str | None) -> str | None:
    """"Holds up 1. Foundations" for a milestone already named with its number (1. / M2: / 3)),
    else "Holds up M3: Name" with the number of its place in the project's list."""
    name = fw.milestone_name(milestones, mid)
    return f"Holds up {name}" if name else None


def _number(q: dict):
    if q.get("number"):
        return q["number"]
    m = _PULL.search(q.get("pr") or "")
    return int(m.group(1)) if m else None


def _row(q: dict, now, milestones: dict[str, list[dict]]) -> dict:
    ci, ci_state = CI.get(q.get("ci"), NO_CI)
    since = fh._dt(q.get("waiting_since"))
    pid = q["project"]
    return {
        "project": {"id": pid, "name": q["project_name"]},
        "ticket": {"ref": q["ticket"], "title": q["title"],
                   "href": f"/projects/{quote(pid, safe='')}/tickets/{quote(q['ticket'], safe='')}"},
        "pr": {"number": _number(q), "url": q.get("pr"), "title": q.get("pr_title"),
               "repo": q.get("repo")},
        "waited": fh.plain_wait(fh._minutes(since, now)),
        "since": since.isoformat() if since else None,
        "review": review_words(q.get("verdict")),
        "ci": ci, "ci_state": ci_state,
        "holds_up": (milestone_words(milestones.get(pid) or [], q.get("milestone"))
                     if q.get("blocks_milestone") else None),
        # the challenger found something blocking and nobody has answered it
        "codex_open": not q.get("layer1_clean", True),
        # who has it next ("The reviewer reviews it"), or why nobody does; null when it waits
        # for the person (TR-1009)
        "why": q.get("why"),
        # whose turn it is (factory.turn_of, through factory_waiting.review_turn)
        "turn": q["turn"], "turn_label": status_words.TURN[q["turn"]],
        "whose": status_words.TURN_WHOSE[q["turn"]],
    }


def register(app, h: Deps):
    store = h.store
    @app.get("/api/factory/reviews")
    @reads.route(lambda kw: reads.PROJECT(kw["project"]) if kw.get("project") else reads.OPEN)
    def factory_reviews(request: Request, project: str = Query("")):
        """{waiting_for_you: [row], waiting_for_others: [row], with_the_crew: [row], nobody_on_it:
        [row], autonomy_text, project, now}. A pull request that waits for a person's merge is the
        caller's when its ticket is theirs (factory_owners), else under waiting_for_others with
        `for_people` [{id, name}]. Every list has the longest waiting first; a crew row's `why` names who has
        it next, a nobody row's says why nobody does (factory_waiting.review_split).
        `?project=<id>` keeps one project's pull requests; an id
        the cell does not know gives three empty lists. `project` is {id, name} of the filter, or
        null."""
        now = now_utc()
        fx = fh.for_caller(h.fx, request)
        shown = None
        if project:
            hidden = h.hidden_ids()
            shown = next(({"id": p["id"], "name": p["name"]} for p in store.list_projects()
                          if p["id"] == project and p["id"] not in hidden), None)
        rows = fx.queue() if fx else []
        if project:
            rows = [q for q in rows if q["project"] == project]
        waits, theirs, nobody = fw.review_split(store, fx, rows)
        # of those that wait for a person's merge, the caller's, and the others' named for them
        # (factory_owners: the owner of each ticket, the rule the home reads too)
        o = fh.owners_mod.Owners(store)
        owners = fw.pr_owners(store, waits, o)
        for q in waits:
            q["for_people"] = list(owners[(q["project"], q["ticket"])])
        caller = fh._caller(store, fx, request)
        mine = fh.owners_mod.mine(waits, **caller)
        ids = {(q["project"], q["ticket"]) for q in mine}
        others = [q for q in waits if (q["project"], q["ticket"]) not in ids]
        key = lambda q: (fh._dt(q.get("waiting_since")) or now, q["project_name"], q["ticket"])
        milestones = {pid: store.list_milestones(pid)
                      for pid in sorted({q["project"] for q in rows if q.get("blocks_milestone")})}
        # for one project the sentence follows the level its list is split by (the merge queue's);
        # for every project, the viewer's own crew's how-far (what the projects they hand over get)
        from ..merge_queue import autonomy_of
        level = (autonomy_of(store, shown["id"]) if shown
                 else (fx.settings() or {}).get("autonomy") if fx else None) or fw.DEFAULT_AUTONOMY
        return {"waiting_for_you": [_row(q, now, milestones) for q in sorted(mine, key=key)],
                "waiting_for_others": [{**_row(q, now, milestones), "for_people": o.who(q["for_people"])}
                                       for q in sorted(others, key=key)],
                "with_the_crew": [_row(q, now, milestones) for q in sorted(theirs, key=key)],
                "nobody_on_it": [_row(q, now, milestones) for q in sorted(nobody, key=key)],
                "autonomy_text": AUTONOMY_TEXT.get(level, AUTONOMY_TEXT[fw.DEFAULT_AUTONOMY]),
                "project": shown, "now": now.isoformat()}
