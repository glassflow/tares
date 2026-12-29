"""The factory project page (TR-734): GET /api/factory/projects/{uid}.

One answer for the whole page: where the project stands (spec, build, review or done), what
waits for the person on this project, how many tickets are in each state (`counts`), the few
that move now (`moving`: changes asked, in review, in progress, blocked, at most 5, with
`moving_total` for how many there are), the ticket that goes next, the current milestone (the
first not done, by its `done_at`) with its count line and how many milestones there are, how many
crew answers wait and how many decisions there are (with the first of each), the project's
documents, and where the tickets live. The full ticket list is the project's Tickets page, which
`tickets_href` opens. The tickets are read once. `budget` is this month against the project's
monthly budget (budget.kept_status's entry, from the spend the budget pass keeps; null with no
budget) and `can_edit_budget` says whether the caller may change it
(PUT /api/projects/{uid}/budget).

Three tabs read their own (they are not in the Overview's answer): GET .../{uid}/people, People and
access (TR-1843); GET .../{uid}/calls, Crew questions: the decisions and the crew answers with their
full text (TR-1844); and GET .../{uid}/milestones, each milestone as a compact row (a number, a
bar's worth of counts, the acceptance checks and a link to its tickets, no ticket lists) (TR-1839).

Every string is worded for people: a builder is "Builder for M1", never the name of its
station; a time is "3 days ago"; a ticket is "in review", never a stage key. The only folder
path that could reach the answer is the crew's hand-over repo path, and it is kept out: free
text that names one shows the repo instead. Who holds a ticket comes from its station's name
(`role_of`): no page reads the crew's sessions to say it (TR-1837).

`stage_of` and `who_words` are used by the ticket page (TR-760) as well.

GET /api/factory/projects/{uid}/github is the project's GitHub page: every pull request its
tickets opened, by repo, open, merged or closed without merging, with CI, the review, the size of
the change and who merged it, as GitHub said when Tares last read it. It and the page's Pull
requests box read the pull request table (`pull_requests`, TR-1838), never the project's tickets
to find them.
"""
from __future__ import annotations

import re

from fastapi import HTTPException, Request

from .. import budget as budget_mod
from .. import factory as factory_mod
from .. import factory_api
from .. import factory_github, github_hosts
from .. import factory_home as fh
from .. import factory_waiting as fw
from .. import licence
from .. import read_sets as reads
from ..session_store.pr_columns import pr_key
from .. import status_words
from .. import team as team_mod
from ..envelope import now_utc
from ..factory_home import plain_ago
from ..deps import Deps

# ── words ─────────────────────────────────────────────────────────────────────

STAGE_LABEL = {"spec": "Spec", "build": "Build", "review": "Review", "done": "Done"}
# the project's own status, nothing worked out from its tickets (TR-1831): an open one has no tag
STATE_LABEL = {"open": "", "draft": status_words.PROJECT_DRAFT, "later": status_words.PROJECT_LATER,
               "finished": status_words.PROJECT_DONE}

# a ticket's state in words, by its stage key
_STAGE_WORD = factory_mod.STAGE_WORD
_VERDICT_WORD = status_words.VERDICT
_CI_WORD = status_words.CI
# the crew's roles as a person says them, as the author of a call: "by the builder"
_ROLE_BY = {"orchestrator": "the orchestrator", "reviewer": "the reviewer", "releaser": "the releaser",
            "builder": "the builder", "helper": "a helper"}
_ROLE_WHO = {"orchestrator": "Lead", "reviewer": "Reviewer", "releaser": "Releaser",
             "builder": "Builder", "helper": "Helper"}
# the documents the page lists, in reading order, and the word for each
_DOC_LABEL = {"spec": "Spec", "plan": "Plan", "agents": "Rules", "memory": "Memory",
              "note": "Notes", "working": "Working notes"}
_PR_NUMBER = re.compile(r"/pull/(\d+)")
# the states that move now, in the order the page lists them, and the key each state counts under
_MOVING = ("changes asked", "in review", "in progress", "blocked")
_MOVING_CAP = 5
# a count group (factory.count_of) as the page's counts key it; work under way splits by its state
_COUNT_KEY = {"todo": "to_do", "in progress": "in_progress", "in review": "in_review",
              "changes asked": "changes_asked"}


def stage_of(has_start: bool, tickets: list[dict], finished: bool = False) -> str:
    """Where a project stands: "spec", "build", "review" or "done" (the console's phaseOf() in
    the platform pages, deleted in TR-1820, said the same; this is now the only copy).

    No starting prompt, or no ticket that is not canceled: spec. Every such ticket finished
    (factory.finished: done, or merged or shipped by its stage): done.
    The last ticket of the plan verifies and opens the pull request, so when it is the only one
    left (in a plan of more than one) the build is in review. Otherwise build. A project the
    crew's hand-over closed (`finished`) is done whatever its tickets say."""
    if finished:
        return "done"
    live = [t for t in tickets if t.get("status") != "canceled"]
    if not has_start or not live:
        return "spec"
    left = [t for t in live if not factory_mod.finished(t)]
    if not left:
        return "done"
    if len(left) == 1 and left[0]["id"] == live[-1]["id"] and len(live) > 1:
        return "review"
    return "build"


def role_of(station: str | None) -> str | None:
    """A station's role from its name (TR-1837): crew-reviewer is the reviewer, crew-builder-2 and
    any -build station a builder, crew-orchestrator the lead. None for a name that names no role."""
    name = str(station or "").strip()
    if name.startswith("crew-"):
        return name[len("crew-"):].split("-", 1)[0] or None
    if "-build" in name:
        return "builder"
    return None


def who_words(holder: str | None, milestone: str | None = None) -> str | None:
    """Who holds a ticket in plain words: "Builder for M1" (`milestone` is the ticket's own, "M1"),
    "Reviewer", "Lead", from the station's name (role_of); "The crew" for a name that names no
    role. None without a holder. Never the station's name."""
    name = str(holder or "").strip()
    if not name:
        return None
    role = role_of(name)
    word = _ROLE_WHO.get(role or "")
    if word is None:
        return "The crew"
    return f"{word} for {milestone}" if role == "builder" and milestone else word


def ticket_state(t: dict, blocked_by: list[str]) -> str:
    """A ticket's state in words: factory.state_of, the one rule every screen reads."""
    return factory_mod.state_of(t, blocked_by)


class Turns:
    """Whose turn each ticket is (factory.turn_of), for screens that list tickets of one or more
    projects. Reads the project's autonomy once per project and the open merge queue once. A
    screen that has read the hand-overs of its projects (store.handovers_by_project) gives them as
    `handovers`, so a list of many projects reads no hand-over again (TR-1819)."""

    def __init__(self, store, handovers: dict | None = None):
        self.store, self._level, self._handovers, self._memo = store, {}, handovers, {}
        self._queue = {r["ticket"]: r for r in store.merge_queue_open() if r.get("ticket")}

    def level(self, uid: str) -> str:
        if uid not in self._level:
            from ..merge_queue import autonomy_of   # merge_queue imports the screens' modules
            self._level[uid] = autonomy_of(self.store, uid, self._handovers, self._memo)
        return self._level[uid]

    def of(self, uid: str, t: dict, blocked_by: list[str], last: dict | None,
           queue_state: str | None = None) -> dict:
        """{turn, turn_label, whose} for a ticket; `blocked_by` the refs it waits on
        (factory.readiness), `last` its last review (store.last_reviews). `queue_state` is for a
        screen that holds the ticket's queue row itself; otherwise its open row is looked up."""
        key = factory_mod.turn_of(t, blocked_by, factory_api.verdict_now(t, last), self.level(uid),
                                  queue_state or factory_mod.queue_state_of(
                                      self._queue.get(t["id"]), (t.get("pr") or {}).get("head")))
        label = status_words.TURN[key]
        if key == "queued" and blocked_by:
            label += " after " + ", ".join(blocked_by)
        return {"turn": key, "turn_label": label, "whose": status_words.TURN_WHOSE[key]}


def _pr_out(t: dict) -> dict | None:
    pr = t.get("pr") or {}
    url = pr.get("url")
    number = pr.get("number")
    if number is None and url:
        m = _PR_NUMBER.search(str(url))
        number = int(m.group(1)) if m else None
    if number is None and not url:
        return None
    if pr.get("merged") or (not pr.get("state") and t.get("stage") in ("merged", "shipped")):
        text = "merged"
    elif pr.get("state") == "closed":
        text = "closed without merging"
    else:
        ci = _CI_WORD.get(pr.get("ci") or "")
        text = "open, " + ci[:1].lower() + ci[1:] if ci else "open"   # "open, checks passed"
    return {"number": number, "url": url, "state_text": text}


_PR_STATE_LABEL = status_words.PR_STATE
_PR_ORDER = {"open": 0, "draft": 0, "merged": 1, "closed": 2}


def pr_state(t: dict) -> str | None:
    """open, draft, merged or closed (without merging) for a ticket's pull request; None for a
    ticket with none. Merged also when the ticket says so and GitHub was never read (_pr_out)."""
    pr = t.get("pr") or {}
    if not (pr.get("url") or pr.get("number")):
        return None
    if pr.get("merged") or (not pr.get("state") and t.get("stage") in ("merged", "shipped")):
        return "merged"
    if pr.get("state") == "closed":
        return "closed"
    return "draft" if pr.get("draft") else "open"


def hidden_paths(handover: dict | None) -> dict[str, str]:
    """The crew's folders, each to the repo name free text shows instead."""
    hidden = {}
    for r in (handover or {}).get("repos") or []:
        if r.get("path"):
            name = r.get("name") or factory_mod.folder_name(r["path"]) or "the repo"
            base = factory_mod.hidden_key(r["path"])
            if base:                                  # with or without a trailing slash
                hidden[base] = name
    return hidden


def repo_names(handover: dict | None) -> list[str]:
    """The names of the repos handed over, each once, in the hand-over's order."""
    names = []
    for r in (handover or {}).get("repos") or []:
        name = r.get("name") or (factory_mod.folder_name(r["path"]) if r.get("path") else None)
        if name and name not in names:
            names.append(name)
    return names


def cleaner(handover: dict | None):
    hidden = hidden_paths(handover)

    def clean(text):
        return factory_mod.hide_paths(text, hidden)
    return clean


def pr_card(t: dict, ref: str, uid: str, review: str | None, now, clean=str) -> dict:
    """One pull request on the GitHub page, worded for people."""
    pr = t.get("pr") or {}
    state = pr_state(t)
    number = pr.get("number")
    if number is None and pr.get("url"):
        m = _PR_NUMBER.search(str(pr["url"]))
        number = int(m.group(1)) if m else None
    repo = pr.get("repo") or (factory_github.parse_pr(pr.get("url") or "") or (None,))[0]
    if state == "merged":
        when = plain_ago(pr.get("merged_at"), now)
        when = " ".join(x for x in ("merged", when, f"by {pr['merged_by']}" if pr.get("merged_by") else "") if x)
    elif state == "closed":
        when = " ".join(x for x in ("closed", plain_ago(pr.get("closed_at"), now)) if x)
    else:
        when = " ".join(x for x in ("opened", plain_ago(pr.get("created_at"), now),
                                    f"by {pr['author']}" if pr.get("author") else "") if x)
    size = None
    if pr.get("changed_files") is not None:
        size = {"files": pr["changed_files"], "additions": pr.get("additions") or 0,
                "deletions": pr.get("deletions") or 0, "commits": pr.get("commits")}
    return {"number": number, "url": pr.get("url") or (github_hosts.pr_url(repo, number)
                                                       if repo and number else None),
            "repo": repo, "title": clean(pr.get("title") or t["title"]), "ticket": ref,
            "ticket_title": clean(t["title"]), "ticket_href": f"/projects/{uid}/tickets/{ref}",
            "state": state, "state_label": _PR_STATE_LABEL[state],
            "ci": None if state in ("merged", "closed") else _CI_WORD.get(pr.get("ci") or ""),
            "review": review, "branch": pr.get("branch"), "base": pr.get("base"),
            "head": (pr.get("head") or "")[:7] or None, "when": when, "size": size,
            "error": pr.get("error"), "_at": str(pr.get("merged_at") or pr.get("closed_at")
                                                  or pr.get("created_at") or "")}


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def row_ticket(row: dict, ticket: dict) -> tuple[dict, dict | None]:
    """A `pull_requests` row (TR-1838) as what pr_card reads: a ticket (`ticket`: its id, ref
    fields, title and stage) whose `pr` holds the row's facts as a GitHub read gives them, and the
    ticket's standing review round as last_reviews gives it. The state: merged or closed as GitHub
    said; open (or a draft) as it said, or with no state when GitHub never said one, so the ticket's
    stage says merged as before. CI only while it is on the head."""
    head = row.get("head")
    st = row.get("state")
    ci = row.get("ci")
    if ci and row.get("ci_head") and head and not factory_mod.same_commit(row["ci_head"], head):
        ci = None                                       # CI of an older commit
    pr = {"number": row.get("number"), "url": row.get("url"), "repo": row.get("repo_name") or row.get("repo"),
          "title": row.get("title"), "author": row.get("author"), "merged_by": row.get("merged_by"),
          "branch": row.get("branch"), "base": row.get("base"), "head": head,
          "created_at": _iso(row.get("created_at")), "merged_at": _iso(row.get("merged_at")),
          "closed_at": _iso(row.get("closed_at")),
          "additions": row.get("additions"), "deletions": row.get("deletions"),
          "changed_files": row.get("changed_files"), "commits": row.get("commits"),
          "ci": ci, "draft": bool(row.get("draft")), "merged": st == "merged",
          "state": (None if not row.get("state_seen") and st not in ("merged", "closed")
                    else "closed" if st in ("merged", "closed") else "open"),
          "error": row.get("read_error"), "checked_at": _iso(row.get("read_at"))}
    t = {**ticket, "pr": pr}
    last = None
    if row.get("review_round") is not None:
        last = {"verdict": row.get("review_round_verdict"), "head": row.get("review_round_head") or "",
                "round": row["review_round"], "at": None, "gate": row.get("review_round_gate"),
                "withdrawn_at": row.get("review_round_withdrawn"), "gate_left": bool(row.get("review_round_left"))}
    return t, last


def recent_prs(items: list[tuple[dict, dict | None]], uid: str, now, clean=str, n: int = 3) -> list[dict]:
    """The `n` pull requests the project's tickets opened last (newest first; a PR GitHub never
    dated goes by its number). `items` are (ticket, its standing review round), as row_ticket
    gives them, in the ticket list's order."""
    with_pr = [x for x in items if pr_state(x[0])]
    with_pr.sort(key=lambda x: (str((x[0]["pr"] or {}).get("created_at") or ""),
                                (x[0]["pr"] or {}).get("number") or 0), reverse=True)
    out = []
    for t, last in with_pr[:n]:
        c = pr_card(t, factory_mod.label(t), uid, _review_out(last, t), now, clean)
        c.pop("_at")
        out.append(c)
    return out


def pr_items(rows: list[dict], tickets: list[dict]) -> list[tuple[dict, dict | None]]:
    """The project's pull request rows as row_ticket gives them, with their tickets from `tickets`
    (the page's own read), in the ticket list's order. A row whose ticket is not among them (in
    another project) is left out, as the tab's join leaves it out."""
    at = {t["id"]: i for i, t in enumerate(tickets)}
    by_id = {t["id"]: t for t in tickets}
    mine = sorted((r for r in rows if r.get("ticket") in by_id and links_it(by_id[r["ticket"]].get("pr"), r)),
                  key=lambda r: at[r["ticket"]])
    return [row_ticket(r, by_id[r["ticket"]]) for r in mine]


def links_it(pr, row: dict) -> bool:
    """Whether a ticket's `pr` is still the pull request of `row`: a ticket that links another one
    now, or none, has no card for this one (TR-1838)."""
    key, number, _ = pr_key(pr)
    return (key, number) == (row.get("repo"), row.get("number"))


def _review_out(last: dict | None, t: dict) -> str | None:
    v = factory_api.verdict_now(t, last)
    if not v:
        return None
    word = _VERDICT_WORD.get(v["verdict"], v["verdict"])
    if v["current"]:
        return f"round {v['round']}: {word}"
    if last.get("gate") and not factory_api._older_head(t.get("pr") or {}, last):
        return f"round {v['round']}: {word}, then {v['note']}"
    return f"round {v['round']}: {word}, then the pull request changed"


def register(app, h: Deps):
    store = h.store

    def join_flags(p: dict, request: Request, added: list[str]) -> tuple[bool, bool]:
        """(can_join, ask_lead) for the caller: someone who is neither the project's lead nor on its
        member list may join a team project with a key that writes, and asks the lead of a private
        one. Both false without the ee team (the routes behind them answer 402)."""
        me = h.current_person(request) or {}
        scopes = getattr(request.state, "scopes", None)
        admin = scopes is None or "admin" in scopes
        team = team_mod.enabled()
        outside = bool(team and me.get("id") and me["id"] != p.get("lead_person_id") and me["id"] not in added)
        private = p.get("scope") == "private"
        return outside and not private and (admin or "ingest" in scopes), outside and private

    def page_project(uid: str) -> dict:
        """The project a page of it is about: 404 for a project that is not a software factory
        project, and for a private project the caller is not on. A draft opens like any other
        (TR-1832)."""
        p = store.get_project(uid)
        if (p is None or p.get("kind") != "software_factory" or not h.can_see(p)):
            raise HTTPException(404, f"no factory project {uid!r}")
        return p

    def project_people(p: dict, request: Request) -> dict:
        """Who is on the project (top right of the page): its lead and its members, each {id,
        name, picture, tickets}. A member is anyone added to the project or holding an open ticket
        in it. Also whether the caller may set the lead (an admin, or the lead) and add members
        (the lead), and the people who can be picked. A member who joined by themselves carries
        `joined`: they have no secrets until the lead adds them (never the person `local`). For a
        person who is neither the lead nor on the member list: `can_join` (a team project, and a
        key that writes) or `ask_lead` (a private one). All are false on a cell without an
        enterprise licence: the routes behind them answer 402 there, so the page shows no control.
        The ticket counts, and who holds a ticket without being added, come from one grouped
        statement, not a walk over the project's tickets (TR-1842)."""
        counts = store.ticket_counts_by_assignee(p["id"])
        rows = store.list_project_members(p["id"])
        # the lead, the members and the assignees in one read, not one read each (TR-1819)
        known = store.people_by_ids([p.get("lead_person_id"), *counts,
                                     *(m["person_id"] for m in rows)])

        def card(x):
            return ({"id": x["id"], "name": x["name"] or x.get("email") or x["id"],
                     "picture": x.get("picture")} if x else None)

        def ref(pid):
            return card((known.get(pid) or store.get_person(pid)) if pid else None)
        lead = ref(p.get("lead_person_id"))
        if lead:
            lead["tickets"] = counts.get(lead["id"], 0)
        added = [m["person_id"] for m in rows]
        # `local` is the one person of a cell with auth off and has the secrets however they joined
        joined = {m["person_id"] for m in rows if m["reason"] == "self" and m["person_id"] != "local"}
        ids = added + [i for i in counts if i not in added]
        members = [{**r, "tickets": counts.get(r["id"], 0),
                    **({"joined": True} if r["id"] in joined else {})}
                   for r in (ref(i) for i in ids)
                   if r and (not lead or r["id"] != lead["id"])]
        me = h.current_person(request) or {}
        scopes = getattr(request.state, "scopes", None)
        admin = scopes is None or "admin" in scopes
        is_lead = bool(lead and me.get("id") == lead["id"])
        # the cell's first person before anyone signed in (no email, named "You") is nobody to pick
        everyone = [card(x) for x in store.list_people()
                    if not (x["id"] == "local" and not x.get("email"))]
        team = team_mod.enabled()   # the ee team loaded and the licence allows it; a key alone is not enough
        can_join, ask_lead = join_flags(p, request, added)
        return {"lead": lead, "members": members, "can_join": can_join, "ask_lead": ask_lead,
                "can_set_lead": team and (admin or is_lead),
                "can_add": team and (is_lead or h.is_system(request)),
                "you": me.get("id"), "people": everyone if (team and (admin or is_lead)) else []}

    @app.get("/api/factory/projects/{uid}/milestones")
    @reads.route(reads.PROJECT, "uid")
    def factory_project_milestones(uid: str, request: Request):
        """The Milestones tab's own read (TR-1839): each milestone of the project with its counts,
        its checks and their latest results, whether it is accepted, needs a person or can be
        accepted, and whom its person checks wait for. Done is the milestone's own `done_at`."""
        p = page_project(uid)
        clean = cleaner(store.get_handover(uid))
        tickets = store.list_tickets(uid)
        milestones = store.list_milestones(uid)
        rd = factory_mod.readiness(tickets)
        group = {t["id"]: factory_mod.count_of(t, rd[t["id"]]["blocked_by"]) for t in tickets}
        of: dict[str, list[dict]] = {}
        for t in tickets:
            of.setdefault(t.get("milestone"), []).append(t)
        # whom the project's checks wait for, by the one rule (factory_owners): its lead, else the
        # admins; the caller answers them only when they are among them
        owners = fh.owners_mod.Owners(store)
        check_for = owners.who(owners.project(p))
        yours = fh.caller_owns(store, fh.for_caller(h.fx, request), request, p, owners)
        results = store.milestone_check_results([m["id"] for m in milestones])
        crew_with_it = fw.crew_has(store, p)
        accepted = store.milestone_acceptances([m["id"] for m in milestones])
        out_ms = []
        for i, m in enumerate(milestones):
            ts = [t for t in of.get(m["id"], []) if group[t["id"]] != "canceled"]
            merged = sum(1 for t in ts if group[t["id"]] == "merged")
            closed = sum(1 for t in ts if group[t["id"]] == "closed")
            mc = {"total": len(ts), "merged": merged, "closed": closed,
                  **{k: sum(1 for t in ts if group[t["id"]] == k) for k in ("queued", "stuck")}}
            res = results.get(m["id"]) or {}
            st = factory_mod.milestone_state(m, of.get(m["id"], []), res, accepted.get(m["id"]), crew_with_it)
            out_ms.append({"id": m["id"], "number": f"M{i + 1}", "name": m["name"],
                           "goal": clean(m["goal"]),
                           # done: every ticket finished, merged or closed without a merge, as the
                           # milestone recorded it when its last open ticket finished
                           "done": bool(m.get("done_at")),
                           "counts": {"total": len(ts), "merged": merged, "closed": closed,
                                      "label": status_words.count_line(mc)},
                           # each check with who it is for and its latest result (TR-1017)
                           "checks": [{"n": j + 1, "check": clean(c.get("check")),
                                       "expect": clean(c.get("expect")),
                                       "for": c.get("for") or "crew",
                                       "result": (res.get(j) or {}).get("result"),
                                       "note": clean((res.get(j) or {}).get("note")) or None,
                                       "by": clean((res.get(j) or {}).get("by_name")) or None}
                                      for j, c in enumerate(m["checks"])],
                           "accepted": st["accepted"], "needs_person": st["needs_person"],
                           # accept as it is: the crew never recorded its checks and none is for you
                           "can_accept": st["needs_person"] and not st["person_open"] and yours,
                           # the person checks wait for these people; `yours` when the caller is one
                           "checks_for": check_for, "yours": yours,
                           "tickets_href": f"/projects/{uid}/tickets?milestone={m['id']}"})
        return {"id": p["id"], "milestones": out_ms}

    @app.get("/api/factory/projects/{uid}/calls")
    @reads.route(reads.PROJECT, "uid")
    def factory_project_calls(uid: str, request: Request):
        """The Crew questions tab's own read (TR-1844): the project's decisions, newest first; the
        crew answers still open, in their own order; and the ones kept or changed, newest first,
        with their full text. The tickets an answer names are read by id, only those."""
        p = page_project(uid)
        now = now_utc()
        clean = cleaner(store.get_handover(uid))
        # the answer chosen, and the person's words only when they add something (TR-1018)
        decisions = [{"question": clean(d["question"]),
                      **{k: clean(v) if v else None for k, v in factory_mod.decision_words(d).items()},
                      "when": plain_ago(d["at"], now), "at": fh._iso(d["at"])}
                     for d in store.list_decisions(uid)]
        answers = store.list_assumptions(uid)
        refs = store.ticket_labels(uid, [x for a in answers if a["state"] in ("open", "kept", "overturned")
                                         for x in a["tickets"]])
        calls, calls_past = [], []
        for a in answers:
            by = _ROLE_BY.get(a.get("made_role") or "", "the crew")
            c = {"ref": a["label"], "question": clean(a["question"]),
                 "choice": clean(a["choice"]), "why": clean(a["why"]),
                 "made": f"by {by}, {plain_ago(a['made_at'], now)}".rstrip(", "),
                 "tickets": [refs[x] for x in a["tickets"] if x in refs]}
            if a["state"] == "open":
                calls.append(c)
            elif a["state"] in ("kept", "overturned"):
                # the record on the calls page: what the person did with it, newest first
                calls_past.append({**c, "state": a["state"], "words": clean(a["words"]) if a.get("words") else None,
                                   "decided": plain_ago(a["decided_at"], now) if a.get("decided_at") else "",
                                   "at": fh._iso(a.get("decided_at"))})
        calls_past.sort(key=lambda c: c["at"] or "", reverse=True)
        return {"id": p["id"], "name": p["name"], "decisions": decisions, "calls": calls,
                "calls_past": calls_past, "now": fh._iso(now)}

    @app.get("/api/factory/projects/{uid}/people")
    @reads.route(reads.PROJECT, "uid")
    def factory_project_people(uid: str, request: Request):
        """The People and access page's own read (TR-1843): the lead, the members with their ticket
        counts, what the caller may change, and the people to pick from (project_people). Its
        secrets come from GET /api/projects/{id}/secrets, for a member only."""
        p = page_project(uid)
        return {"id": p["id"], "people": project_people(p, request)}

    @app.get("/api/factory/projects/{uid}")
    @reads.route(reads.PROJECT, "uid")
    def factory_project(uid: str, request: Request):
        """The whole Overview in one read (404 for a project that is not a software factory
        project). A draft, a project being specced, opens like any other (TR-1832)."""
        p = page_project(uid)
        now = now_utc()
        tickets = store.list_tickets(uid)
        milestones = store.list_milestones(uid)
        handover = store.get_handover(uid)
        rd = factory_mod.readiness(tickets)
        reviews = store.last_reviews([t["id"] for t in tickets])
        turns = Turns(store, {uid: handover} if handover else {})
        number = {m["id"]: f"M{i + 1}" for i, m in enumerate(milestones)}

        # the crew's folders stay on the crew's machine: free text that names one shows the repo
        clean = cleaner(handover)

        def ticket_out(t: dict) -> dict:
            done = factory_mod.finished(t)
            blocked_by = [] if done else rd[t["id"]]["blocked_by"]
            ref = factory_mod.label(t)
            return {"ref": ref, "title": clean(t["title"]), "state": ticket_state(t, blocked_by),
                    "who": None if done else who_words(t.get("holder"), number.get(t.get("milestone"))),
                    "pr": _pr_out(t), "review": _review_out(reviews.get(t["id"]), t),
                    "blocked_by": blocked_by, "href": f"/projects/{uid}/tickets/{ref}",
                    **turns.of(uid, t, blocked_by, reviews.get(t["id"]))}

        states = {t["id"]: ticket_state(t, rd[t["id"]]["blocked_by"]) for t in tickets}
        group = {t["id"]: factory_mod.count_of(t, rd[t["id"]]["blocked_by"]) for t in tickets}
        counts = {"total": len(tickets), **dict.fromkeys(
            ("to_do", "in_progress", "in_review", "changes_asked", "queued", "stuck", "merged",
             "closed", "canceled"), 0)}
        for t in tickets:
            g = group[t["id"]]
            counts[_COUNT_KEY.get(states[t["id"]], "in_progress") if g == "doing" else _COUNT_KEY.get(g, g)] += 1
        counts["label"] = status_words.count_line(factory_mod.progress(tickets))
        # the tickets that move now: changes asked, then in review, in progress, blocked; each
        # state in the project's own order
        movers = sorted((t for t in tickets if states[t["id"]] in _MOVING),
                        key=lambda t: _MOVING.index(states[t["id"]]))
        moving = [ticket_out(t) for t in movers[:_MOVING_CAP]]

        # Close is for whoever owns the project's work (factory_owners)
        yours = fh.caller_owns(store, fh.for_caller(h.fx, request), request, p, fh.owners_mod.Owners(store))
        # the Milestones box: the milestones in order with when each was done, and the first not
        # done (else the last) counted from its own tickets, never a walk over the project's
        # tickets; no check results, acceptances or states, which are the Milestones tab's (TR-1839)
        current = next(((i, m) for i, m in enumerate(milestones) if not m.get("done_at")),
                       (len(milestones) - 1, milestones[-1]) if milestones else None)
        milestones_now = None
        if current:
            i, m = current
            mine = store.milestone_ticket_states(m["id"])
            got = [factory_mod.count_of(t, (rd.get(t["id"]) or {}).get("blocked_by") or []) for t in mine]
            got = [g for g in got if g != "canceled"]
            mc = {"total": len(got), **{k: got.count(k) for k in ("merged", "closed", "queued", "stuck")}}
            milestones_now = {"id": m["id"], "number": f"M{i + 1}", "name": m["name"],
                              "done": bool(m.get("done_at")),
                              "counts": {"total": mc["total"], "merged": mc["merged"], "closed": mc["closed"],
                                         "label": status_words.count_line(mc)}}

        # the ticket that goes next: the first ready one that has not started. Moving now lists
        # the tickets being worked on and the ones that wait, so next is never one of those.
        moving_ids = {t["id"] for t in movers}
        pick = next((t for t in tickets if not factory_mod.finished(t) and t["id"] not in moving_ids
                     and rd[t["id"]]["ready"]), None)
        nxt = ({"ticket": factory_mod.label(pick), "title": clean(pick["title"]),
                "why": "ready, nothing it depends on is open"} if pick is not None else None)

        # what waits for the caller here is what their home lists for this project; on a team
        # cell what waits for someone else is under "Waiting for others", named for them, with
        # nothing to press, and does not make the project "Waiting for you" (fh.project_waiting)
        waiting, others = fh.project_waiting(store, fh.for_caller(h.fx, request), now, request, uid)
        for w in [*waiting, *others]:        # ids, links and what a button does stay as they are
            for k in ("label", "title", "detail", "meta"):
                if isinstance(w.get(k), str):
                    w[k] = clean(w[k])
            w["actions"] = [{**a, "label": clean(a["label"])} if isinstance(a.get("label"), str) else a
                            for a in w.get("actions") or []]
        gids = set(h.global_ids().values())
        own = [d for d in store.list_docs(uid) if d["id"] not in gids]
        has_start = any(d["kind"] == "start" for d in own)
        closed = bool((handover or {}).get("finished")) or p.get("status") == "done"
        stage = stage_of(has_start, tickets, closed)
        later = p.get("status") == "later"
        state = ("finished" if closed else "later" if later
                 else "draft" if p.get("status") == "draft" else "open")
        # Later is for a project nobody has handed to the crew yet (or the crew finished)
        with_crew = bool(handover) and not (handover or {}).get("finished")

        # the Crew questions box and the sidebar's count: two one-row reads of this project, no
        # answer's full text and no ticket (TR-1844); the tab reads the rest itself
        calls_open, calls_first = store.open_calls_head(uid)
        decisions_total, newest = store.decisions_head(uid)
        decisions_first = (clean(factory_mod.decision_words(newest)["answer"]) or None) if newest else None

        # the card shows the four the project is about, one of each (the first written); every
        # document, working notes and notes too, is on the project's docs page
        first: dict[str, dict] = {}
        for d in sorted((d for d in own if d["kind"] in _DOC_LABEL), key=lambda d: str(d["created_at"])):
            first.setdefault(d["kind"], d)
        docs = [{"id": first[k]["id"], "title": clean(first[k]["title"]), "kind_label": _DOC_LABEL[k],
                 "updated": plain_ago(first[k]["updated_at"], now),
                 "href": f"/projects/{uid}/docs?doc={first[k]['id']}"}
                for k in ("spec", "plan", "agents", "memory") if k in first]
        docs_total = sum(1 for d in own if d["kind"] in _DOC_LABEL)

        # the sidebar's count of People and access: the lead and the people added, no ticket read;
        # who holds a ticket without being added is listed on that page, not counted here (TR-1843)
        added = [m["person_id"] for m in store.list_project_members(uid)]
        lead_id = p.get("lead_person_id")
        people_count = (1 if lead_id else 0) + sum(1 for x in added if x != lead_id)
        can_join, _ = join_flags(p, request, added)
        me = h.current_person(request)
        leads = h.is_admin(request) or bool(me and me["id"] == lead_id
                                            and "ingest" in (getattr(request.state, "scopes", None) or []))
        # the Pull requests box and the sidebar count: the project's rows of the pull request table,
        # with the tickets the page read already (TR-1838)
        prs = pr_items(store.project_pull_requests(uid), tickets)
        home = store.project_ticket_home(uid)
        link = (store.get_project_linear(uid) if home == "linear"
                else store.get_project_github(uid) if home == "github" else None)
        return {"id": p["id"], "name": p["name"], "icon": p.get("icon"),
                # changing the icon is an edit of the project (PUT /api/projects/{id}): admin
                "can_edit_icon": h.is_admin(request),
                # this month against the monthly budget, null with none (budget.py): the spend
                # the budget pass keeps, no usage query
                "budget": budget_mod.kept_status(store, [p], now).get(uid),
                # setting it (PUT /api/projects/{id}/budget): an admin, or the project's lead with
                # a key that writes
                "can_edit_budget": leads,
                # choosing who reviews its pull requests (/api/projects/{id}/integrations/review): the same people
                "can_edit_review": leads,
                "goal": clean(p.get("goal")),
                "stage": stage, "stage_label": STAGE_LABEL[stage],
                "state": state, "state_label": STATE_LABEL[state],
                "waiting": waiting, "waiting_others": others, "counts": counts, "moving": moving, "moving_total": len(movers),
                "tickets_href": f"/projects/{uid}/tickets", "next": nxt,
                # how many pull requests the GitHub page lists, and how many in each state
                "prs_total": sum(1 for t, _ in prs if pr_state(t)),
                "prs_counts": {"open": sum(pr_state(t) in ("open", "draft") for t, _ in prs),
                               "merged": sum(pr_state(t) == "merged" for t, _ in prs),
                               "closed": sum(pr_state(t) == "closed" for t, _ in prs)},
                # the three newest pull requests, as the GitHub page words them
                "prs_recent": recent_prs(prs, uid, now, clean),
                # the Milestones box and the sidebar's count (TR-1839); the tab reads the rest itself
                "milestones_now": milestones_now, "milestones_total": len(milestones),
                # Crew questions: how many answers wait, the first one's question, how many decisions
                # and the newest one's answer (the box's line when nothing waits)
                "calls_open": calls_open, "calls_first": clean(calls_first) if calls_first else None,
                "decisions_total": decisions_total, "decisions_first": decisions_first, "docs": docs, "docs_total": docs_total,
                "linked": {"tickets_in": {"linear": "Linear", "github": "GitHub"}.get(home or ""),
                           "url": (link or {}).get("url")},
                "later": later, "can_later": not later and not closed and not with_crew,
                "people_count": people_count, "can_join": can_join,
                # the repos handed over to the crew, by name only: their folders stay on the crew's machine
                "repos": repo_names(handover),
                "now": fh._iso(now)}

    @app.get("/api/factory/projects/{uid}/github")
    @reads.route(reads.PROJECT, "uid")
    def factory_project_github(uid: str, request: Request):
        """The project's GitHub page: its pull requests by repo (the open ones first, then merged,
        then closed without merging, newest first in each), from the pull request state kept so
        far: the page makes no GitHub call, the background sync and a ticket's own read keep it
        current (TR-1474)."""
        p = store.get_project(uid)
        if p is None or p.get("kind") != "software_factory" or not h.can_see(p):
            raise HTTPException(404, f"no factory project {uid!r}")
        now = now_utc()
        # one read: the project's rows of the pull request table, each with its ticket's ref, title
        # and stage (TR-1838); no other ticket and no review is read
        items = [row_ticket(r, {"id": r["ticket"], "identifier": r["ticket_identifier"],
                                "number": r["ticket_number"], "title": r["ticket_title"],
                                "stage": r["ticket_stage"]})
                 for r in store.project_pull_request_cards(uid) if links_it(r["ticket_pr"], r)]
        handover = store.get_handover(uid) or {}
        clean = cleaner(handover)
        cards = [pr_card(t, factory_mod.label(t), uid, _review_out(last, t), now, clean)
                 for t, last in items if pr_state(t)]
        order = [r.get("name") for r in handover.get("repos") or [] if r.get("name")]
        by_repo: dict[str, list[dict]] = {}
        for c in cards:
            by_repo.setdefault(c["repo"] or "", []).append(c)
        repos = []
        for name in sorted(by_repo, key=lambda n: (not n, order.index(n.rsplit("/", 1)[-1])
                                                   if n.rsplit("/", 1)[-1] in order else len(order), n)):
            prs = sorted(by_repo[name], key=lambda c: c["_at"], reverse=True)
            prs.sort(key=lambda c: _PR_ORDER[c["state"]])
            for c in prs:
                c.pop("_at")
            merged = [c for c in prs if c["state"] == "merged"]
            repos.append({"name": name or None,
                          "url": github_hosts.repo_url(name) if name else None,
                          "counts": {"open": sum(c["state"] in ("open", "draft") for c in prs),
                                     "merged": len(merged),
                                     "closed": sum(c["state"] == "closed" for c in prs)},
                          "added": sum((c["size"] or {}).get("additions", 0) for c in merged),
                          "removed": sum((c["size"] or {}).get("deletions", 0) for c in merged),
                          "prs": prs})
        # the last read that worked; a failed read says why instead
        checked = max((str((t.get("pr") or {}).get("checked_at") or "") for t, _ in items
                       if pr_state(t) and not (t.get("pr") or {}).get("error")), default="")
        errors = [c["error"] for c in cards if c["error"]]
        shared = errors[0] if errors and len(set(errors)) == 1 else None
        for c in cards:          # one reason for all of them is said once, at the top
            if shared and c["error"] == shared:
                c["error"] = None
        return {"id": p["id"], "name": p["name"], "icon": p.get("icon"), "repos": repos,
                "counts": {k: sum(r["counts"][k] for r in repos) for k in ("open", "merged", "closed")},
                "checked": plain_ago(checked, now) if checked else None,
                "github_error": (errors[0][:1].upper() + errors[0][1:] + ".") if shared
                                else (f"{len(errors)} could not be read, each says why." if errors else None),
                "now": fh._iso(now)}
