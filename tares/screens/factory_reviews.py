"""The factory Reviews page (TR-735): GET /api/factory/reviews.

Every pull request that is in review, across projects, in four lists: the ones that wait for the
caller's merge, the ones that wait for someone else's (named for them), the ones a named role of
the crew has next, and the ones nobody is on (TR-1009). Whose merge it is comes from
`factory_waiting.pr_owners` (the owner of the ticket, factory_owners). Which list is decided in one place,
`factory_waiting.review_split` (assumption A10: a pull request waits for the person when its
project's autonomy is L3-review and the reviewer passed it on its current commit), the same
function the home page's "PRs to review" reads, so the two always agree.

The rows come from the pull request table (TR-1849, `review_rows`): the rows whose ticket is in
review, each with only its own ticket's ref, title, owner and milestone, read in one statement with
how many of its milestone's tickets are still open. The wait is the row's `in_review_since` (when its
ticket last moved to review), the verdict its standing review round and CI the state on its head.
No other ticket and no ticket history is read. "With the crew" and "next to merge" come from the
merge queue's open rows (review_split), as Home's "PR to review" does. The strings are the cell's own
words around the person's own text (project, ticket and pull request titles); the page escapes
every one of them, the API sends them raw.
"""
from __future__ import annotations

from .. import read_sets as reads

import re
from urllib.parse import quote

from fastapi import Query, Request

from .. import factory as factory_mod
from .. import factory_home as fh
from .. import factory_waiting as fw
from ..session_store.pr_columns import pr_key
from .. import review_wait, status_words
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


def _verdict(r: dict) -> dict | None:
    """The row's standing review round (TR-1838) as factory_api.verdict_now gives it: whether it
    still counts is whether it was given on the pull request's head."""
    if r.get("review_round_verdict") is None:
        return None
    head = (r.get("head") or "").lower()
    mine = (r.get("review_round_head") or "").lower()
    current = (not head or not mine or factory_mod.same_commit(head, mine)) and not (
        r.get("review_round_withdrawn") or r.get("review_round_left"))      # TR-1971
    return {"verdict": r["review_round_verdict"], "head": r.get("review_round_head"),
            "round": r.get("review_round"), "current": bool(current)}


def _ci(r: dict) -> str | None:
    """CI on the pull request's head: the row's state while it is for that commit, else none read."""
    on, head = r.get("ci_head"), r.get("head")
    return r.get("ci") if not on or not head or factory_mod.same_commit(on, head) else None


def review_rows(store, hidden: set, source: str, project: str | None = None) -> list[dict]:
    """The pull requests in review as review_split and the page read them (TR-1849), from
    `store.review_pull_requests`: a row whose ticket links another pull request now, or whose
    project is hidden or gone, is left out. A pull request whose project's review gate is an
    outside tool names it in `outside_gate` (TR-857)."""
    from ..factory_api import outside_gate, warm_gates
    names = {p["id"]: p["name"] for p in store.list_projects()}
    got = [r for r in store.review_pull_requests(project or None)
           if r["project"] in names and r["project"] not in hidden
           and pr_key(r["t_pr"])[:2] == (r["repo"], r["number"])]
    if not got:
        return []
    gates: dict = {}
    warm_gates(store, [r["project"] for r in got], gates)
    ref = {id(r): factory_mod.label({"identifier": r["t_identifier"], "number": r["t_number"],
                                     "id": r["t_id"]}) for r in got}
    events = store.challenge_events_many(source, [(r["project"], ref[id(r)]) for r in got])
    out = []
    # what the outside tools are waited for (TR-1973); read only when a project here has one
    has_gate = any([outside_gate(store, r["project"], gates) for r in got])
    waits = {w["ticket"]: w for w in store.review_waits(project or None)} if has_gate else {}
    for r in got:
        uid = r["project"]
        gate, wait = outside_gate(store, uid, gates), waits.get(r["t_id"])
        said = bool(wait and gate and wait["gate"] == gate[0] and wait["head"] == (r["head"] or "").lower())
        out.append({"project": uid, "project_name": names[uid], "ticket": ref[id(r)],
                    "ticket_id": r["t_id"], "title": r["t_title"], "holder": r["t_holder"],
                    "assignee_person_id": r["t_assignee_person_id"],
                    "repo": r["t_repo"] or r["repo_name"], "pr": r["url"], "head": r["head"],
                    "number": r["number"], "pr_title": r["title"], "ci": _ci(r),
                    "milestone": r["t_milestone"], "base": r["base"],
                    "pr_state": r["state"], "pr_merged": r["state"] == "merged",
                    "waiting_since": r["in_review_since"] or r["t_updated_at"],
                    # the last open ticket of its milestone (itself among the open ones)
                    "blocks_milestone": bool(r["t_milestone"]) and (r["milestone_open"] or 0) <= 1,
                    "layer1_clean": factory_mod.challenger_layer(events[(uid, ref[id(r)])])["clean"],
                    "outside_gate": (gate or (None, None))[1],
                    "review_wait": review_wait.words(wait, gate[1]) if said else None,
                    "verdict": _verdict(r)})
    return out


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
    # every project's page reads at CELL: its statements name only the rows it shows, so the cell's
    # size does not change them (TR-1849)
    @reads.route(lambda kw: reads.PROJECT(kw["project"]) if kw.get("project") else reads.CELL)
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
        hidden = h.hidden_ids()
        if project:
            shown = next(({"id": p["id"], "name": p["name"]} for p in store.list_projects()
                          if p["id"] == project and p["id"] not in hidden), None)
        rows = review_rows(store, hidden, h.cc_source(), project) if fx else []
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
        milestones = store.milestones_in([q["project"] for q in rows if q.get("blocks_milestone")])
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
