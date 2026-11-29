"""What waits for the person on a factory cell (TR-769): the builders of `waiting_for_you`.

One function per kind of item, each `(store, fx, now, only=None) -> [home_item(...)]`. They are
listed in `factory_home.WAITING_BUILDERS` when this module is imported, which factory_home does at
its end. Each builder asks for its own rows and nothing else (TR-1832): Home reads them for the
whole cell, once per builder; a project's page passes `only`, its project, and each builder reads
that project's rows alone, so the list costs the same however big the cell is.

Everything is built from what the cell already stores: the merge queue, the projects and their
hand-overs, the desk, the spec questions, the milestones and the stations stopped at a prompt.
Nothing is kept for them.
"""
from __future__ import annotations

import re
from urllib.parse import urlencode

from . import factory as factory_mod
from . import read_sets as reads
from . import factory_home as fh
from . import factory_owners as owners_mod

# the role words a person reads ("The reviewer wants to use ..."), by the role the crew keeps
_ROLE_WORD = {"orchestrator": "the orchestrator", "reviewer": "the reviewer",
              "releaser": "the releaser", "builder": "the builder", "helper": "a helper"}
_TRACKER = {"linear": " in Linear", "github": " in GitHub"}
_SHOWN_CHOICES = 3


def _open_projects(store, only: str | None = None) -> list[dict]:
    """The open software-factory projects; one kept for later waits for nobody until it starts.
    `only` (a project's page) keeps that project alone; so does a request about one project
    (TR-1828): the page shows only its items, each built from its own project's rows."""
    return _in_scope(store.list_projects(kind="software_factory", status_not_in=("done", "later")), only)


def _in_scope(projects: list[dict], only: str | None = None) -> list[dict]:
    if only is None:
        ctx = reads.current()
        only = ctx.scope.project if ctx is not None and ctx.scope.kind == "project" else None
    return projects if only is None else [p for p in projects if p["id"] == only]


def _for(waited: str) -> str:
    """A wait as a phrase that reads after "Waiting": a span, or "less than a minute"."""
    return "less than a minute" if waited == "just now" else waited


def _list(parts: list[str]) -> str:
    """"a", "a, and b", "a, b, and c": the shape the item texts use."""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + ", and " + parts[-1]


def _and(parts: list[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _role_of_station(name: str | None) -> str:
    """The role word of a station by its name: crew-reviewer is the reviewer, a project's
    build station the builder; anything else is the crew."""
    n = (name or "").strip().lower()
    if n.startswith("crew-"):
        return _ROLE_WORD.get(n[5:].split("-", 1)[0], "the crew")
    if "-build" in n:
        return _ROLE_WORD["builder"]
    return "the crew"


def _trim(text: str, n: int = 140) -> str:
    """At most n characters, cut at a word boundary with an ellipsis (TR-1021), never mid-word."""
    t = " ".join(str(text or "").split()).rstrip(".,;: ")
    if len(t) <= n:
        return t
    cut = t[: n - 1]
    cut = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return cut.rstrip(".,;:-( ") + "…"


def ask_question(text: str) -> str:
    """A question's ask is the question itself, on one line (TR-1447)."""
    return _trim(text, 140)


def ask_permission(command: str) -> str:
    """A permission's ask is what the crew wants to run (TR-1447)."""
    return "Allow `" + _trim(command, 120) + "`"


def ask_calls(n: int, project: str) -> str:
    """Keep the crew's call on atlas; Keep 2 calls on atlas (TR-1447). A desk batch whose calls
    were decided one by one has none left open: its ask keeps the batch, without a count."""
    if n == 1:
        return f"Keep the crew's call on {project}"
    return f"Keep {n} calls on {project}" if n > 1 else f"Keep the crew's calls on {project}"


def ask_prs(rows: list[dict], project: str) -> str:
    """Merge PR 336, or Merge 2 PRs on atlas (TR-1447). A pull request Tares has not read the
    number of yet goes by its ticket's title."""
    if len(rows) > 1:
        return f"Merge {len(rows)} PRs on {project}"
    r = rows[0]
    return f"Merge PR {r['number']}" if r.get("number") else "Merge " + _trim(r["title"], 100)


def holds_tickets(refs: list[str]) -> str | None:
    """T4; T4 and T5; T4 and 2 more tickets: what waits, by name (TR-1448)."""
    if not refs:
        return None
    if len(refs) <= 2:
        return _and(refs)
    return f"{refs[0]} and {len(refs) - 1} more tickets"


def holds_desk(d: dict) -> str | None:
    """What a desk item holds up (TR-1448): what the crew said it blocks, else the tickets it
    names, else, for a refused command, the work of the station that ran it."""
    said = _trim(str(d.get("blocks") or ""), 140)
    if said:
        return said
    named = holds_tickets([str(t) for t in d.get("tickets") or [] if str(t).strip()])
    if named:
        return named
    if d.get("command"):
        return f"{_role_of_station(d.get('station'))}'s work"
    return None


_NUMBERED = re.compile(r"^\s*(?:M\s*)?\d+\s*[.:)\-]", re.I)


def milestone_ask(project_name: str, i: int) -> str:
    """The ask of a milestone to check, as Home shows it and as its answer records it: one
    definition, so Answered today repeats the words the person saw (TR-1451)."""
    return f"Check M{i} of {project_name}"


def milestone_name(milestones: list[dict], mid: str | None) -> str | None:
    """A milestone as people read it: its own name when already numbered ("1. Foundations",
    "M2: Search"), else "M3: Name" with its place in the project's list, "M3" without a name."""
    for i, m in enumerate(milestones, 1):
        if m["id"] == mid:
            name = str(m.get("name") or "").strip()
            if not name:
                return f"M{i}"
            return name if _NUMBERED.match(name) else f"M{i}: {name}"
    return None


def _ref(project: dict) -> dict:
    return {"id": project["id"], "name": project["name"]}


def desk_blocks(d: dict) -> bool:
    """A desk item holds crew work up (TR-1021): asked as blocking, naming what it blocks, or a
    station's refused command."""
    return bool(d.get("blocking") or d.get("blocks") or d.get("command"))


def desk_question(d: dict) -> dict | None:
    """A question's own options and the crew's recommendation, for answering on the row
    (TR-1021); None for a question without options."""
    opts = [str(o) for o in (d.get("options") or []) if str(o).strip()]
    if not opts or d.get("command"):
        return None
    return {"desk": d["label"], "options": opts,
            "recommendation": _trim(d.get("recommendation") or "", 400) or None,
            # why the crew suggests it, so the feed can say so beside the answer (P-TR-273)
            "why": _trim(str(d.get("why") or ""), 400) or None,
            "blocks": _trim(str(d.get("blocks") or ""), 140) or None}


# ── pull requests the reviewer passed ─────────────────────────────────────────

DEFAULT_AUTONOMY = "L3-review"


def handover_of(store, project: str, handovers: dict | None = None) -> dict | None:
    """The project's hand-over: from `handovers` ({project id: hand-over}, one read of every
    project's) when the caller has it, else read now."""
    return store.get_handover(project) if handovers is None else handovers.get(project)


def effective_autonomy(store, fx, project: str, crew: str | None = None,
                       handovers: dict | None = None) -> str:
    """The autonomy a project's pull requests are merged at: the one its hand-over set, else the
    crew's, else L3-review. `crew` is the crew's setting when the caller has read it already."""
    own = (handover_of(store, project, handovers) or {}).get("autonomy")
    if crew is None and fx is not None:
        crew = (fx.settings() or {}).get("autonomy")
    return own or crew or DEFAULT_AUTONOMY


# why a pull request in review is with nobody, in the words the Reviews page shows (TR-1009)
NOBODY = {
    "finished": "The project is finished, so the crew no longer works on it",
    "not_handed": "The project was never handed to the crew",
    "taken": "You took this project over from the crew",
    "closed": "The pull request was closed without merging",
    "blocked": "The reviewer stopped it; it needs your decision",
}


def _crew_has(q: dict, level: str) -> str | None:
    """Who in the crew has a pull request next, in words, or None when nobody in the crew does.
    Checked, never assumed: the reviewer for a commit not reviewed yet, the builder for changes
    asked or failing CI, CI while it runs, the crew's merge at L4-ship. When the project's review
    gate is an outside tool (`outside_gate` on the row, TR-857) the crew reviewer is not waited
    for: the wait is for that tool, by its name."""
    v = q.get("verdict") or {}
    kind, current = v.get("verdict"), bool(v.get("current"))
    outside = q.get("outside_gate")
    if kind == "block" and current:
        return None
    if kind == "changes" and current:
        return (f"The builder works on the changes {outside} asked for" if outside
                else "The builder works on the changes the reviewer asked for")
    if q.get("ci") == "failure":
        return "The builder fixes the failing CI"
    if not (kind == "pass" and current):
        return f"Waiting for {outside}" if outside else "The reviewer reviews it"
    if q.get("ci") == "pending":
        return ("CI is still running; the crew merges it when CI passes" if level != DEFAULT_AUTONOMY
                else "CI is still running; it waits for your merge when CI passes")
    if level != DEFAULT_AUTONOMY:
        return "The crew merges it"
    return None


def review_turn(q: dict, level: str, queue_state: str | None = None) -> str:
    """factory.turn_of for a row of the review queue: a pull request in review with the reviewer's
    verdict on it, what CI said, its project's level and its open merge queue row's state. The
    split below and the Reviews page's words both read this, so a pull request under "waiting for
    you" always reads Ready for you."""
    t = {"stage": "review", "pr": {"ci": q.get("ci")}}
    return factory_mod.turn_of(t, None, q.get("verdict"), level, queue_state)


def review_split(store, fx, rows: list[dict] | None = None, handovers: dict | None = None
                 ) -> tuple[list[dict], list[dict], list[dict]]:
    """THE rule for who has each pull request in review (assumption A10, TR-1009): the queue rows
    (`fx.queue()`) split into (waits for the person, with the crew, nobody is on it), each row
    with `why` in words. A pull request waits for a person when the merge queue merges its
    project at L3-review (merge_queue.autonomy_of: the hand-over's level, else the crew of whoever
    handed it over, under the cell's ceiling; never the viewer's) and the reviewer passed it on its
    current commit and CI does not run or fail on it (review_turn: Ready for you); which person
    is pr_owners' (the ticket's owner). Unless its project is finished or
    the pull request was closed without merging. It is with the crew only when the crew has the
    project (handed over, not finished, not taken back) and a named role has the next step
    (`_crew_has`). Everything else is nobody's, with the reason (`NOBODY`). The Home page and
    the Reviews page both read this and pr_owners and nowhere else, so their lists are always the
    same. `fx` gives the queue; `handovers` is a read of every hand-over the caller has already."""
    if fx is None:
        return [], [], []
    from .merge_queue import autonomy_of   # merge_queue imports this module
    rows = fx.queue() if rows is None else rows
    projects = {p["id"]: p for p in store.list_projects()}
    if handovers is None:
        handovers = store.handovers_by_project({q["project"] for q in rows})
    memo: dict = {}     # the crew settings read for the levels, once each
    level: dict[str, str] = {}
    held: dict[str, str | None] = {}
    mine, theirs, nobody = [], [], []
    # the merge queue's open rows by pull request: one the queue is merging is the crew's now
    merging = {(r["repo"], r["pr"]): r for r in store.merge_queue_open()}
    for q in rows:
        pid = q["project"]
        if pid not in level:
            # the level the merge queue merges this project at (its hand-over, else the crew of
            # whoever handed it over): the same for every viewer, so Home and Reviews agree
            level[pid] = autonomy_of(store, pid, handovers, memo)
            ho = handovers.get(pid)
            p = projects.get(pid) or {}
            held[pid] = ("finished" if p.get("status") == "done" or (ho or {}).get("finished")
                         else "not_handed" if not ho
                         else "taken" if (ho.get("takeover") and not ho["takeover"].get("released_at"))
                         else None)
        q = {**q, "turn": review_turn(q, level[pid], factory_mod.queue_state_of(
            merging.get((q.get("repo"), q.get("number"))), q.get("head")))}
        # closed or finished: nobody's, whatever the review says
        gone = ("closed" if q.get("pr_state") == "closed" and not q.get("pr_merged")
                else "finished" if held[pid] == "finished" else None)
        if gone:
            nobody.append({**q, "why": NOBODY[gone]})
        elif q["turn"] == "ready_for_you":
            mine.append({**q, "why": None})
        elif held[pid]:      # never handed over, or taken back: the crew does not have it
            nobody.append({**q, "why": NOBODY[held[pid]]})
        elif q["turn"] == "merging":
            theirs.append({**q, "why": "The crew merges it"})
        elif q["turn"] == "next_to_merge":
            theirs.append({**q, "why": "Approved; the merge queue merges it when its turn comes"})
        elif (has := _crew_has(q, level[pid])):
            theirs.append({**q, "why": has})
        else:
            nobody.append({**q, "why": NOBODY["blocked"]})
    return mine, theirs, nobody


def pr_owners(store, rows: list[dict], o=None) -> dict[tuple[str, str], tuple[str, ...]]:
    """{(project, ticket ref): the people} a pull request in review waits for: the owner of its
    ticket (factory_owners, the one rule). The home's "PRs to review" and the Reviews page read
    this and nowhere else, so who merges a pull request is the same on both."""
    o = o or owners_mod.Owners(store)
    pids = sorted({q["project"] for q in rows})
    if not pids:
        return {}
    projects = {p["id"]: p for p in store.list_projects(ids=pids)}
    tickets = {(pid, factory_mod.label(t)): t for pid, ts in store.tickets_by_project(pids).items() for t in ts}
    return {(q["project"], q["ticket"]): o.ticket(tickets.get((q["project"], q["ticket"])) or {},
                                                  projects.get(q["project"]))
            for q in rows}


CI_WORD = {"success": "passing", "failure": "failing", "pending": "running", "none": "none"}


def pr_checks(q: dict) -> dict:
    """A pull request's CI and drift in a word, a number and a sentence (TR-1449), from what Tares
    read last: {ci, behind_by, line}. None where it has not been read."""
    ci = CI_WORD.get(q.get("ci") or "")
    behind, base = q.get("behind_by"), q.get("base") or "main"
    said = {"passing": "Checks pass.", "failing": "Checks fail.", "running": "Checks are still running.",
            "none": "No checks ran."}.get(ci or "", "Checks not read yet.")
    if isinstance(behind, int) and behind > 0:
        said += f" {base} has {fh._count(behind, 'commit')} this branch lacks."
    elif behind == 0:
        said += f" Up to date with {base}."
    return {"ci": ci, "behind_by": behind if isinstance(behind, int) else None, "line": said}


# the merge queue's question (merge_queue._ask): "Merge PR #12 (Add search) at 1a2b3c4?"
_MERGE_ASK = re.compile(r"^Merge PR #\d+ \((?P<title>.*)\) at [0-9a-fA-F]+\?$", re.S)


def merge_title(d: dict) -> str:
    """The pull request's title as the merge queue's question names it, else the question."""
    m = _MERGE_ASK.match(str(d.get("question") or ""))
    return m.group("title") if m else str(d.get("question") or "")


def prs_to_review(store, fx, now, only: str | None = None) -> list[dict]:
    """Each pull request the merge queue asks a person to merge (TR-1832): its row waits for
    approval (`waiting_approval`, L3-review) with its question open on the desk. The tick
    (`merge_queue._enter`) already decided it is ready: the reviewer passed it on its current
    commit, CI is green and the project merges at L3-review. The item and the queue's question
    are one item: its Merge approves the row in one tap, and the question shows no more
    (`absorbs`, read by order_waiting). It waits for whoever the question is for. `only` (a
    project's page) reads that project's rows alone; the desk rows are the ones desk_items reads."""
    rows = store.merge_queue_waiting(only)
    if not rows:
        return []
    desk = {d["id"]: d for d in store.open_desk(only)}
    projects = {p["id"]: p for p in store.list_projects()}
    o = owners_mod.Owners(store)
    out = []
    for r in rows:
        d, p = desk.get(r.get("desk_item")), projects.get(r.get("project_uid"))
        if d is None or p is None:
            continue
        pid, name = p["id"], p["name"]
        ref = next((str(x) for x in d.get("tickets") or () if str(x).strip()), None) or r.get("ticket") or ""
        title = merge_title(d)
        since = d.get("created_at") or r.get("updated_at") or now
        ids = o.desk(d, p)
        fell = o.here(d.get("to_person_id")) is None
        item = owners_mod.tag(fh.home_item(
            "prs_to_review", label="PR to review", title=f"{name}, {_trim(title, 80)}",
            detail=f"{ref}, {_trim(title, 80)}, PR {r['pr']}.",
            meta="Waiting " + _for(fh.plain_wait(fh._minutes(since, now))) + (" · " + r["repo"] if r.get("repo") else ""),
            since=since, now=now, project=_ref(p), repo=r.get("repo"), id=f"prs_to_review:{pid}:{ref}",
            ask=f"Merge PR {r['pr']}", checks=pr_checks({"ci": "success", "base": r.get("base")}),
            actions=[{"label": "Merge", "primary": True, "do": "approve_merge", "queue": r["id"]},
                     {"label": "Review", "primary": False, "href": f"/reviews?project={pid}"}],
            blocking=True, tickets=[ref]), o, ids, p if fell else None)
        item["absorbs"] = [d["label"]]
        # the desk question this row stands for, so a link to it (#desk-Dn) finds the row
        item["desk_labels"] = [d["label"]]
        out.append(item)
    return out


# ── projects ready to hand to the crew ────────────────────────────────────────

def ready_to_start(store, fx, now, only: str | None = None) -> list[dict]:
    """The projects whose spec is complete and that nobody has started building (TR-1832): status
    `active` and no hand-over row. A project leaves `draft` when its starting prompt is written
    and no spec question on it is open (factory_projects.settle_spec), so the status says it all:
    no docs, tickets or questions are read. A crew's hand-over and a one-session build
    (`tares factory session`) both write the hand-over row, so either takes it off the list."""
    projects = [p for p in _in_scope(store.list_projects(kind="software_factory", status_in=("active",)), only)]
    if not projects:
        return []
    handed = set(store.handed_over_projects(to=None))     # the crew's or a session's: either started it
    o = owners_mod.Owners(store)
    out = []
    for p in projects:
        if p["id"] in handed:
            continue
        since = p.get("updated_at") or p.get("created_at") or now
        out.append(owners_mod.tag(fh.home_item(
            "ready_to_start", label="Ready to start", title=p["name"],
            detail="Its spec and plan are written. Nobody has started building it.",
            meta="Spec finished " + fh.plain_ago(since, now), since=since, now=now,
            project=_ref(p), id=f"ready_to_start:{p['id']}", ask=f"Hand {p['name']} to the crew",
            actions=[{"label": "Read the spec", "primary": False, "href": f"/projects/{p['id']}"},
                     {"label": "Later", "primary": False, "do": "later", "project": p["id"]},
                     {"label": "Copy the hand-over command", "primary": True, "do": "copy",
                      "text": f"/tares:ship {p['name']}"}]), o, o.project(p), p))
    return out


# ── the calls of a desk batch ──────────────────────────────────────────────────

def call_lines(calls: list[dict]) -> list[str]:
    """The choices a row shows of its calls, and how many more there are."""
    n = len(calls)
    shown = [_trim(a["choice"]) for a in calls[:_SHOWN_CHOICES]]
    if n > _SHOWN_CHOICES:
        shown.append(f"{n - _SHOWN_CHOICES} more")
    return shown


def open_calls(store, d: dict) -> list[dict]:
    """The assumptions of a desk batch nobody has decided yet, from the project's assumptions
    (read once for the request: a project's page reads its own anyway)."""
    found = (store.get_assumption(d["project"], x) for x in d.get("assumptions") or ())
    return [a for a in found if a and a["state"] == "open"]


# ── questions and permission requests on the desk ─────────────────────────────

def desk_items(store, fx, now, only: str | None = None) -> list[dict]:
    """The open desk: a question for the person, a batch of the crew's answers to confirm (it
    names assumptions), or a permission request (it has a command). `only` (a project's page)
    reads that project's items alone."""
    # a batch of crew answers of no project that holds nothing up waits on no page: the Crew page
    # leaves it out (it lists only what holds something up), so Home sends nobody there for it
    rows = [d for d in store.open_desk(only) if d.get("blocking") or not d.get("assumptions") or d["project"]]
    if not rows:
        return []
    projects = {p["id"]: p for p in store.list_projects()}
    names = {pid: p["name"] for pid, p in projects.items()}
    o = owners_mod.Owners(store)
    out = []
    for d in rows:
        pid = d["project"] if d["project"] in names else None
        ids = o.desk(d, projects.get(pid))
        # addressed to nobody who is here: it fell to the project's owner, who should know why
        fell = projects.get(pid) if pid and o.here(d.get("to_person_id")) is None else None
        project = {"id": pid, "name": names[pid]} if pid else None
        # a question about a project opens on its page; one for every project, on the crew page
        href = f"/projects/{pid}#desk-{d['label']}" if pid else f"/crew#desk-{d['label']}"
        answer = {"label": "Answer", "primary": not d.get("command"), "href": href}
        if d.get("command"):
            who = _role_of_station(d.get("station"))
            # the grant may hold in its project alone unless a crew station asked: the crew serves
            # every project (the Crew page decides the same way, by the station's name)
            may_limit = bool(pid) and not str(d.get("station") or "the station").startswith("crew-")
            # the command is the crew's own text, in backticks so the page can show it in a
            # monospace span
            out.append(owners_mod.tag(fh.home_item(
                "permission", label="Permission", title=names[pid] if pid else "Every project",
                detail=f"{who[0].upper()}{who[1:]} wants to use: `{d['command']}`",
                meta="Asked by the crew, " + fh.plain_ago(d["created_at"], now),
                since=d["created_at"], now=now, project=project, id=f"permission:{d['label']}",
                blocking=True, ask=ask_permission(d["command"]), holds_up=holds_desk(d),
                actions=[{**answer, "primary": False},
                         {"label": "Allow", "primary": True, "do": "allow", "desk": d["label"], "station": d.get("station"),
                          "may_limit": may_limit}]), o, ids, fell))
        elif d.get("assumptions") and pid:
            # the crew's answers it bundled into one question: kept in one step, or changed on
            # the project's Crew questions page
            calls = open_calls(store, d)
            n = len(calls)
            out.append(owners_mod.tag(fh.home_item(
                "question", label="1 crew answer to confirm" if n == 1 else f"{n} crew answers to confirm",
                title=names[pid], detail=d["question"], lines=call_lines(calls),
                meta="Asked by the crew, " + fh.plain_ago(d["created_at"], now),
                since=d["created_at"], now=now, project=project, id=f"question:{d['label']}",
                blocking=desk_blocks(d), ask=ask_calls(n, names[pid]), holds_up=holds_desk(d),
                actions=[{"label": "Change some", "primary": False, "href": f"/projects/{pid}/calls"},
                         {"label": "Keep it" if n == 1 else "Keep both" if n == 2 else "Keep all",
                          "primary": True, "do": "keep_batch", "desk": d["label"],
                          "kept": [a["label"] for a in calls]}]), o, ids, fell))
        else:
            out.append(owners_mod.tag(fh.home_item(
                "question", label="Question for you", title=names[pid] if pid else "Every project",
                detail=d["question"], meta="Asked by the crew, " + fh.plain_ago(d["created_at"], now),
                since=d["created_at"], now=now, project=project, id=f"question:{d['label']}",
                blocking=desk_blocks(d), question=desk_question(d), ask=ask_question(d["question"]),
                holds_up=holds_desk(d),
                actions=[answer]), o, ids, fell))
    return out


# ── milestones whose tickets all merged ───────────────────────────────────────

def crew_has(store, project: dict, handovers: dict | None = None) -> bool:
    """The project is with a crew that will run its checks (TR-1021): handed over, not finished
    and not taken back. `handovers` is a read of every hand-over the caller has already."""
    if project.get("status") == "done":
        return False
    ho = handover_of(store, project["id"], handovers)
    if not ho or ho.get("finished") or ho.get("handed_to") != "crew":
        return False      # a project one person builds in their own session is not the crew's (TR-1847)
    return not (ho.get("takeover") and not ho["takeover"].get("released_at"))


def _milestone_states(store, projects: list[dict], handovers: dict | None = None
                      ) -> dict[str, list[tuple[int, dict, dict, list[dict]]]]:
    """{project id: [(position, milestone, factory.milestone_state, its tickets)]} in three queries
    (and the hand-overs, unless the caller gives them)."""
    ids = [p["id"] for p in projects]
    if handovers is None:
        handovers = store.handovers_by_project(ids)
    tickets, milestones = store.tickets_by_project(ids), store.milestones_by_project(ids)
    mids = [m["id"] for ms in milestones.values() for m in ms]
    results, accepted = store.milestone_check_results(mids), store.milestone_acceptances(mids)
    out: dict[str, list] = {}
    for p in projects:
        has = crew_has(store, p, handovers)
        for i, m in enumerate(milestones.get(p["id"]) or [], 1):
            mine = [t for t in tickets.get(p["id"]) or [] if t["milestone"] == m["id"]]
            st = factory_mod.milestone_state(m, mine, results.get(m["id"]), accepted.get(m["id"]), has)
            out.setdefault(p["id"], []).append((i, m, st, mine))
    return out


def milestones_to_check(store, fx, now, handovers: dict | None = None, only: str | None = None) -> list[dict]:
    """Per open project, each milestone that needs the person (TR-1017): every ticket merged,
    not accepted, nothing failed, and a check marked for a person still open, or crew checks the
    crew never recorded (a milestone from before results were kept), which the person may accept
    as it is. A milestone whose checks passed is accepted without asking; a failed check is the
    crew's work. `only` (a project's page) reads that project's rows alone."""
    projects = _open_projects(store, only)
    if not projects:
        return []
    states = _milestone_states(store, projects, handovers)
    o = owners_mod.Owners(store)
    out = []
    for p in projects:
        rows = states.get(p["id"]) or []
        for i, m, st, mine in rows:
            if not st["needs_person"]:
                continue
            live = [t for t in mine if t["status"] != "canceled"]
            since = max((t["updated_at"] for t in live if t.get("updated_at")),
                        key=lambda t: fh._dt(t) or now, default=m["updated_at"])
            if st["person_open"]:
                n = len(st["person_open"])
                detail = (f"Every ticket of this milestone merged. {fh._count(n, 'check')} "
                          f"{'needs' if n == 1 else 'need'} you to try {'it' if n == 1 else 'them'}.")
            else:
                n = len(st["crew_unrun"])
                detail = (f"Every ticket of this milestone merged, but the crew has not recorded "
                          f"{'its check' if n == 1 else f'its {n} checks'}. Accept it as it is, or ask the crew.")
            out.append(owners_mod.tag(fh.home_item(
                "milestone_to_check", label="Milestone to check", title=f"{p['name']}, {m['name']}",
                detail=detail, meta="Merged " + fh.plain_ago(since, now), since=since, now=now,
                project=_ref(p), id=f"milestone_to_check:{p['id']}:{m['id']}",
                ask=milestone_ask(p["name"], i),
                # the next milestone starts when this one is accepted; one accepted already waits on nothing
                holds_up=milestone_name([r[1] for r in rows], next(
                    (r[1]["id"] for r in rows[i:] if not r[2]["accepted"]), None)),
                # accepting is one tap (TR-1450); trying the checks first is the page's
                actions=[{"label": "Accept", "primary": True, "do": "accept_milestone",
                          "project": p["id"], "milestone": m["id"]},
                         {"label": "Check it", "href": f"/projects/{p['id']}#milestone-{m['id']}"}]),
                o, o.project(p), p))
    return out


# ── rules the crew proposes ───────────────────────────────────────────────────

def rules_to_decide(store, fx, now, only: str | None = None) -> list[dict]:
    """Each open rule proposal (TR-443): a finding that kept coming back in review, offered as a
    rule. Accept and Reject live on the Crew page; Home says one waits (TR-1275). A proposal about
    one project carries it, so a private project's proposal stays with that project's people, and
    one about a private project that was deleted is left out (TR-1713). The tickets it came from
    are not named here: the Crew page leaves out the ones a caller may not see."""
    names = {p["id"]: p["name"] for p in store.list_projects()}
    offers = store.list_rule_proposals("open", only)
    gone = set()
    if any(rp.get("project") and rp["project"] not in names for rp in offers):
        gone = store.private_and_deleted()[1]
    out = []
    for rp in offers:
        if rp.get("project") in gone:
            continue
        pid = rp.get("project") if rp.get("project") in names else None
        out.append(fh.home_item(
            "rule", label="Rule proposed", title=names[pid] if pid else "Every project",
            detail=rp["text"], meta="Proposed by the crew, " + fh.plain_ago(rp["created_at"], now),
            since=rp["created_at"], now=now, project={"id": pid, "name": names[pid]} if pid else None,
            repo=rp.get("repo"), id=f"rule:{rp['id']}",
            ask="Decide on a rule: " + _trim(rp["text"], 100),
            actions=[{"label": "Accept or reject", "primary": True, "href": "/crew#rules"}]))
    return out


# ── a station stuck on a prompt in its terminal ───────────────────────────────

def stuck_rows(store, now, only: str | None = None) -> list[dict]:
    """The stations stopped at a prompt in their terminal (store.stuck_stations: each one's newest
    session, read directly, never the Crew page's roll-up), as station_items reads them. A prompt
    left unanswered past the Crew page's window shows as quiet there, so it is not here either.
    Each names its own project, else the one its session last named (`projects`): station_items
    says nothing of the project or the reason to a reader who cannot see it, nor of a session that
    worked in a project since deleted (`gone`). `only` (a
    project's page) reads the stations of that project alone; a station with no project (the
    orchestrator, the reviewer) then never shows, as before."""
    names = {p["id"]: p["name"] for p in store.list_projects()}
    out = []
    for st in store.stuck_stations(only):
        if factory_mod.shown_state("waiting", st.get("last_at"), now) != "waiting":
            continue
        st["project_name"] = names.get(st.get("project"))
        out.append(st)
    return out


def station_items(stations: list[dict], owners, now, hidden=frozenset(),
                  projects: dict | None = None) -> list[dict]:
    """Each station that waits on its person in its terminal (TR-1461): a permission prompt, a
    question or a dialog Claude Code put up (the plugin reports `waiting` for those only; a turn
    that ended is `idle`). The item is a link to the station on the Crew page, never yes or no:
    the answer is typed where the prompt is. It is the crew's person's, and it goes when the
    station works again. Its id names the waiting spell (its start), so a new prompt is a new item.

    `stations` are stuck_rows(); `hidden` the projects the reader may not see: a station on one of
    them says nothing of its reason or project. `projects` ({id: row}) lets a station whose crew
    has nobody here fall to its project's owner."""
    out = []
    for st in stations:
        if st.get("state") != "waiting":
            continue
        since = st.get("state_at") or st.get("last_at")
        on = {st.get("project"), *(st.get("projects") or ())} - {None}
        # a session that worked in a project since deleted says nothing of it (TR-1708)
        secret = bool(on & set(hidden)) or bool(st.get("gone"))
        pid = None if secret else st.get("project")
        project = {"id": pid, "name": st.get("project_name") or pid} if pid else None
        reason = None if secret else str(st.get("state_reason") or "").strip()
        name, cid = st["name"], st.get("crew_id") or ""
        ids = owners.here((st.get("person") or {}).get("id"))
        fell = ids is None
        if fell:
            ids = owners.project((projects or {}).get(pid))
        stamp = int(since.timestamp()) if hasattr(since, "timestamp") else str(since or "")
        link = "/crew?" + urlencode({"member": name, **({"crew": cid} if cid else {})})
        out.append(owners_mod.tag(fh.home_item(
            "terminal", label="In its terminal", title=project["name"] if project else "Every project",
            detail=f"{_trim(reason, 300)}." if reason else "It waits for you in its terminal.",
            meta="Asked in its terminal" + (", " + fh.plain_ago(since, now) if since else ""),
            since=since, now=now, project=project, id=f"terminal:{cid}:{name}:{stamp}",
            blocking=True, ask=f"Answer {name} in its terminal", holds_up=name,
            actions=[{"label": "Open in Crew", "primary": True, "href": link}]),
            owners, ids, (projects or {}).get(pid) if fell and pid else None))
    return out


def stations_waiting(store, fx, now, only: str | None = None) -> list[dict]:
    """station_items over the stations stopped at a prompt (stuck_rows), as the caller may see
    them."""
    rows = stuck_rows(store, now, only)
    if not rows:
        return []
    hidden = fx.hidden_ids() if fx is not None and hasattr(fx, "hidden_ids") else set()
    projects = {p["id"]: p for p in store.list_projects()}
    return station_items(rows, owners_mod.Owners(store), now, hidden, projects)


fh.WAITING_BUILDERS.extend([prs_to_review, ready_to_start, desk_items, milestones_to_check,
                            rules_to_decide, stations_waiting])
