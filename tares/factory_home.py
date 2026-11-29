"""GET /api/home on a factory cell (TR-729): the frame of the factory home in one call.

A headline, the things that wait for the person, the open projects, the crew, the Claude plan and
the connected tools, all worded for people: every string is shown as it is, so durations are in
plain words ("6 days", never "9007 min") and tests/test_factory_home.py checks the body against
tares/words.py.

The helpers below are shared by the screens that show part of this (`ctx.fx` is the crew readers
from factory_api.register). `WAITING_BUILDERS` is the list of functions that make the waiting
items; TR-769 fills it, so does every other ticket that adds a kind of item.
"""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import datetime, timedelta, timezone

from . import claude_usage
from . import factory as factory_mod
from . import factory_owners as owners_mod
from . import status_words
from . import crew_onboarding, start_steps
from .envelope import now_utc

# Home is kept for CACHE_SECONDS per caller: the one exception to "nothing read is kept between
# requests" (TR-1828, rule 4). Without it Home misses its 250 ms under the factory-like load
# (ee/tests/test_crew_poll_load.py); the plan's PR 3, Home's sets in one statement, is what would
# take it away. A change a person makes clears it (`clear_cache`), so they see it on the next read.
CACHE_SECONDS = 5

# the kinds of waiting item; `permission` is a desk item asking to run a command, `signoff` a
# project ready to close; `grant` (a grant waiting for your consent) and `desk` (a desk item
# addressed to you) come with teams; `rule` is a rule the crew proposes (TR-1275)
KINDS = ("prs_to_review", "ready_to_start", "calls_to_confirm", "question", "permission",
         "milestone_to_check", "signoff", "grant", "desk", "rule", "terminal")
# what a button does on the page when it is not a link
ACTIONS = ("copy", "keep_assumptions", "keep_batch", "allow", "answer", "agree", "decline", "close", "later",
           "approve_merge", "accept_milestone")

STATE_LABEL = status_words.PROJECT_STATE
_STATE_ORDER = {"waiting_on_you": 0, "building": 1, "not_started": 2, "ready_to_close": 3}

ROLE_LINE = {"orchestrator": "Hands out work and brings you what needs you.",
             "reviewer": "Reviews every pull request before you see it.",
             "releaser": "Tags, deploys and checks each release.",
             "builder": "Builds the tickets of its project."}
ROLE_NAME = {"orchestrator": "Orchestrator", "reviewer": "Reviewer", "releaser": "Releaser"}
_ALWAYS_ON = ("orchestrator", "reviewer", "releaser")
_WORKING_STAGES = ("doing", "review", "changes")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_STALE_MINUTES = 60   # an orchestrator silent this long is "not heard from"

# the functions that make waiting items: (store, fx, now) -> [home_item(...), ...]
WAITING_BUILDERS: list = []


# ── words ─────────────────────────────────────────────────────────────────────

def _dt(v) -> datetime | None:
    """A datetime, aware (UTC), from a datetime or an ISO string; None for anything else."""
    if isinstance(v, str) and v:
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(v, datetime):
        return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def _iso(v) -> str | None:
    """An ISO string in UTC. In one offset, because the console orders `since` as text, and a time
    can be read back in the machine's own offset (SQLite's `closed_at`) or in UTC."""
    t = _dt(v)
    return t.astimezone(timezone.utc).isoformat() if t else None


_count = status_words._count
plain_wait = status_words.plain_wait   # the words live in status_words; screens import it from here


def _minutes(ts, now) -> int | None:
    t, n = _dt(ts), _dt(now)
    return max(0, int((n - t).total_seconds() // 60)) if t and n else None


def plain_ago(ts, now) -> str:
    """How long before `now` a time was: "27 minutes ago", or "just now"; "" without a time."""
    m = _minutes(ts, now)
    if m is None:
        return ""
    w = plain_wait(m)
    return w if w == "just now" else w + " ago"


# ── the waiting items ─────────────────────────────────────────────────────────

def home_item(kind: str, *, label: str, title: str, detail: str, meta: str, since, now,
              actions: list[dict], project: dict | None = None, repo: str | None = None,
              from_: dict | None = None, id: str | None = None,
              tickets: list[str] | None = None, blocking: bool = False,
              question: dict | None = None, lines: list[str] | None = None,
              ask: str | None = None, holds_up: str | None = None,
              checks: dict | None = None) -> dict:
    """One thing that waits for the person, in the shape every list of waiting items uses.
    `project` and `from_` are {id, name} (`from_` is {crew: True, name: "Your crew"} for the
    crew); `since` is when it began to wait. An action is a link (`href`) or something the page
    does (`do`, one of ACTIONS), never both. `id` is made from the kind, the project and the title
    unless the builder gives a stable one. `tickets` names the tickets the item is about (the
    pull requests to review), empty for an item about no ticket. `lines` are short lines shown one
    under the other below the detail (the calls in a "crew answers to confirm" item). `ask` is the
    decision in one line that starts with its verb ("Merge PR 336", "Check M1 of atlas"), what a
    feed card leads with (TR-1447); a question's ask is the question itself. `holds_up` names
    what waits on the answer ("T4 and 2 more tickets", "M2: billing hooks"), None when nothing
    does (TR-1448). `checks` is a pull request's CI and drift (TR-1449): {ci: passing, failing,
    running, none or None unread; behind_by: commits its base has that it lacks, None unread;
    line: the two in one sentence}, None on every other item."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; one of: " + ", ".join(KINDS))
    acts = []
    for a in actions:
        if a.get("href") and a.get("do"):
            raise ValueError(f"action {a.get('label')!r} has both href and do; it is one or the other")
        if a.get("do") and a["do"] not in ACTIONS:
            raise ValueError(f"unknown action {a['do']!r}; one of: " + ", ".join(ACTIONS))
        acts.append({**a, "primary": bool(a.get("primary"))})
    pid = (project or {}).get("id") or ""
    key = hashlib.sha1(f"{title}\n{repo or ''}".encode()).hexdigest()[:10]
    return {"id": id or f"{kind}:{pid}:{key}", "kind": kind, "label": label, "title": title,
            "detail": detail, "meta": meta, "project": project, "repo": repo, "from": from_,
            "since": _iso(since), "waited": plain_wait(_minutes(since, now)), "actions": acts,
            "tickets": list(tickets or []),
            # holds crew work up until the person answers (TR-1021); `older` is set by order_waiting
            "blocking": bool(blocking), "older": False,
            # a desk question's own options and the crew's recommendation, answerable on the row
            "question": question, "lines": list(lines or []),
            "ask": ask, "holds_up": holds_up, "checks": checks,
            # whom it waits for (factory_owners.tag): the people, whether any admin may act, and
            # whether it fell to the admins because its project has no lead
            "for_people": [], "for_admin": False, "no_lead": False,
            # the desk questions this row stands for beside its own id, as labels (D7), so a link
            # to one (#desk-D7) finds the row (TR-1669)
            "desk_labels": []}


OLDER_DAYS = 7


def order_waiting(items: list[dict], now) -> list[dict]:
    """What waits for the person in the order that matters (TR-1021): what holds the crew up
    first, then the rest, then what has waited more than OLDER_DAYS and holds nothing up (marked
    `older`, folded on the page). A project ready to close comes last among the rest. Oldest
    first within each."""
    # a merge question the merge queue put on the desk, when a pull request's item already
    # carries its Merge for the same people, shows once: on the pull request (TR-1450)
    gone = {lab for i in items for lab in i.pop("absorbs", None) or ()}
    if gone:
        items[:] = [i for i in items if not (i["kind"] in ("question", "desk")
                                             and i["id"].split(":", 1)[-1] in gone)]
    for i in items:
        age = _minutes(i.get("since"), now)
        i["older"] = (not i.get("blocking")) and age is not None and age > OLDER_DAYS * 24 * 60
    items.sort(key=lambda i: (not i.get("blocking"), i["older"], i["kind"] == "signoff",
                              _dt(i["since"]) or now))
    return items


def waiting_items(store, fx, now, hidden=(), only: str | None = None) -> list[dict]:
    """Every builder's items in the order of order_waiting. `hidden` is the ids of the projects
    the caller may not see (private ones they are not on): their items are left out. `only` is a
    project's page: each builder reads that project's rows alone and makes its items only
    (TR-1832)."""
    items = [i for build in WAITING_BUILDERS
             for i in (build(store, fx, now) if only is None else build(store, fx, now, only=only))
             if not hidden or ((i.get("project") or {}).get("id") not in hidden)]
    return order_waiting(items, now)


def with_icons(store, items: list[dict]) -> list[dict]:
    """The waiting items, each item whose project has an icon carrying it, for the page to show
    beside the name. One read of the projects, and none when nothing waits."""
    if not items:
        return items
    icons = {p["id"]: p["icon"] for p in store.list_projects() if p.get("icon")}
    return [{**i, "project": {**i["project"], "icon": icons[i["project"]["id"]]}}
            if i.get("project") and i["project"]["id"] in icons else i for i in items]


# ── projects ──────────────────────────────────────────────────────────────────

_ASKS = ("permission", "question", "desk")   # the crew is held up until the person answers


def project_state(p: dict, tickets: list[dict], handover: dict | None, waiting: list[dict]) -> str:
    """building, waiting_on_you, not_started or ready_to_close, in this order of precedence."""
    prog = factory_mod.progress(tickets)
    if factory_mod.ready_to_close(p, tickets):
        return "ready_to_close"
    if prog["merged"] == 0 and prog["closed"] == 0 and prog["doing"] == 0:
        return "not_started"
    mine = [w for w in waiting if (w.get("project") or {}).get("id") == p["id"]]
    # a ticket whose pull request waits for the person's merge is not the crew's work any more
    yours = {ref for w in mine if w["kind"] == "prs_to_review" for ref in w.get("tickets") or ()}
    doing = sum(1 for t in tickets if factory_mod.state_of(t) in ("in progress", "in review", "changes asked")
                and factory_mod.label(t) not in yours)
    if (mine and doing == 0) or any(w["kind"] in _ASKS for w in mine):
        return "waiting_on_you"
    return "building"


def _short(repo: str | None) -> str | None:
    return repo.rsplit("/", 1)[-1] if repo else None


def _current_milestone(milestones: list[dict], tickets: list[dict]) -> dict | None:
    """The first milestone with a ticket not done (canceled counts as done), as the project page
    reads it."""
    def done(t):
        return t["stage"] in ("merged", "shipped") or t["status"] in factory_mod.DONE_STATUSES
    for m in milestones:
        if any(not done(t) for t in tickets if t["milestone"] == m["id"]):
            return m
    return None


def project_row(p: dict, tickets: list[dict], handover: dict | None, waiting: list[dict],
                stations: list[dict], now, milestones: list[dict] | None = None) -> dict:
    """A project as the home page and the projects page list it. `milestones` is the project's
    milestones in order (store.milestones_by_project); without them the row has no milestone line."""
    state = project_state(p, tickets, handover, waiting)
    prog = factory_mod.progress(tickets)
    names = [_short(r.get("name")) for r in (handover or {}).get("repos") or []]
    names = [n for n in names if n]
    if not names:
        names = [_short(t.get("repo") or (t.get("pr") or {}).get("repo")) for t in tickets]
    repos = list(dict.fromkeys(n for n in names if n))
    builders = sum(1 for s in stations if s["role"] == "builder" and s["project"] == p["id"]
                   and s["state"] != "ended")
    at = _dt(factory_mod.activity_at(p.get("updated_at"), tickets))
    ago = plain_ago(at, now)
    milestones = milestones or []
    if state == "ready_to_close":
        milestone = "Ready to close"
    elif state == "not_started" and milestones:
        milestone = _count(len(milestones), "milestone")
    else:
        cur = _current_milestone(milestones, tickets)
        milestone = (f"Now on {cur['name']}" if cur
                     else _count(len(milestones), "milestone") if milestones else None)
    meta = [_count(builders, "builder")] if builders else []
    meta += [", ".join(repos)] if repos else []
    meta += ["active " + ago] if ago else []
    return {"id": p["id"], "name": p["name"], "icon": p.get("icon"), "goal": p.get("goal") or "",
            "state": state,
            "state_label": STATE_LABEL[state], "milestone": milestone,
            # merged only for a merge; queued (waits on a ticket) and stuck (a station stopped) apart
            "tickets": {**{k: prog[k] for k in ("merged", "closed", "queued", "stuck", "total")},
                        "label": status_words.count_line(prog)},
            "repos": repos, "builders": builders, "last_activity_at": _iso(at),
            "last_activity": ago or None, "meta": " · ".join(meta),
            # whether this caller may close it is the screen's to add (caller_owns)
            "can_close": state == "ready_to_close"}


# ── the crew ──────────────────────────────────────────────────────────────────

ROLE_LABEL = {"orchestrator": "Orchestrator", "reviewer": "Reviewer", "releaser": "Releaser",
              "builder": "Builder", "helper": "Helper"}


def heard_ago(ts, now) -> str:
    """Like `plain_ago`, but to the second under a minute: "12 seconds ago", "1 minute ago"."""
    t, n = _dt(ts), _dt(now)
    if t is None or n is None:
        return ""
    secs = max(0, int((n - t).total_seconds()))
    if secs < 1:
        return "just now"
    if secs < 60:
        return _count(secs, "second") + " ago"
    return plain_ago(t, n)


def _state_text(state: str, since, now) -> str:
    """The state in words with its duration: "Working", "Idle for 8 minutes", "Waiting for you",
    "Not heard from in 2 hours", "Ended 1 day ago"."""
    w = status_words.STATION
    if state == "working":
        return w["working"]
    if state == "waiting":
        return w["waiting"]
    m = _minutes(since, now)
    span = plain_wait(m) if m is not None else None
    if state == "ended":
        return w["ended"] if not span else (f"{w['ended']} just now" if span == "just now" else f"{w['ended']} {span} ago")
    if state == "not heard":
        return w["not_heard"] if not span or span == "just now" else f"{w['not_heard']} in {span}"
    if not span:
        return w["idle"]
    return f"{w['idle']} for less than a minute" if span == "just now" else f"{w['idle']} for {span}"


def crew_member(station: dict, tickets_by_holder: dict[str, list[dict]], desk_open: int,
                now, by_name: dict[str, dict] | None = None) -> dict:
    """One station as the crew card shows it. `tickets_by_holder` is {station name: its tickets};
    `by_name` ({station name: station}) lets `helpers` skip the helpers that ended."""
    role, state = station["role"], station["state"]
    name = (f"Builder, {station.get('project_name')}" if role == "builder" and station.get("project_name")
            else ROLE_NAME.get(role) or station["name"])
    shown = "not heard" if state == "quiet" else state
    held = next((t for t in tickets_by_holder.get(station["name"], [])
                 if t.get("stage") in _WORKING_STAGES), None)
    if state == "working" and held:
        doing = f"Working on {held['title']}"
    elif state == "waiting" and station.get("state_reason"):
        doing = station["state_reason"]
    elif role == "orchestrator" and state == "idle" and not desk_open:
        doing = "Desk empty."
    else:
        doing = ROLE_LINE.get(role, "")
    since = station.get("last_at") if shown == "not heard" else (station.get("state_at")
                                                                 or station.get("last_at"))
    pct = ((station.get("context") or {}).get("pct"))
    pct = round(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None
    kids = [c for c in (station.get("children") or [])
            if not by_name or ((by_name.get(c) or {}).get("role") == "helper"
                               and (by_name.get(c) or {}).get("state") != "ended")]
    return {"station": station["name"], "role": role, "name": name, "state": shown,
            "since": plain_ago(since, now), "doing": doing, "memory_pct": pct,
            "memory": f"memory {pct}% full" if pct is not None else None,
            "role_label": ROLE_LABEL.get(role) or "Helper",
            "state_text": _state_text(shown, since, now),
            "heard": heard_ago(station.get("last_at"), now),
            "memory_text": f"Memory {pct}% full" if pct is not None else None,
            "helpers": len(kids)}


def _how_far(settings: dict) -> dict:
    releases = settings.get("releaser") is not False
    autonomy = settings.get("autonomy") or "L3-review"
    text = ("Merges on its own after review and green CI" if autonomy == "L4-ship"
            else "Up to merge")
    return {"autonomy": autonomy, "releases": releases,
            "text": text if releases else text + ", no releases"}


def _crew(stations: list[dict], settings: dict, open_ids: dict, tickets: dict, desk_open: int,
          now) -> dict:
    orch = next((s for s in stations if s["role"] == "orchestrator"), None)
    running = bool(orch and orch["state"] != "ended")
    heard = _dt(orch["last_at"]) if running else None
    silent = _minutes(heard, now)
    if not running:
        summary = "Not running"
    elif silent is not None and silent > _STALE_MINUTES:
        summary = "Not heard from in " + plain_wait(silent)
    else:
        summary = ("Running, last heard " + plain_ago(heard, now)) if heard else "Running"
    by_holder: dict[str, list[dict]] = {}
    for ts in tickets.values():
        for t in ts:
            if t.get("holder"):
                by_holder.setdefault(t["holder"], []).append(t)
    by_name = {s["name"]: s for s in stations}
    keep = [s for s in stations if s["state"] != "ended" and (
        (s["role"] in _ALWAYS_ON and not (s["role"] == "releaser" and settings.get("releaser") is False))
        or (s["role"] == "builder" and s["project"] in open_ids))]
    keep.sort(key=lambda s: (_ALWAYS_ON.index(s["role"]) if s["role"] in _ALWAYS_ON else 9, s["name"]))
    return {"running": running, "heard_at": _iso(heard), "heard": plain_ago(heard, now) or None,
            "where": None, "summary": summary,
            "members": [crew_member(s, by_holder, desk_open, now, by_name) for s in keep],
            "how_far": _how_far(settings), "desk_open": desk_open}


def _headline(crew: dict, projects: list[dict], finished: int, working: int, waiting: list[dict],
              silent: int | None) -> str:
    if not projects and not finished:
        return "No projects yet. Start one and hand it to the crew."
    if not crew["running"]:
        part = "The crew is not running."
    elif silent is not None and silent > _STALE_MINUTES:
        part = f"The crew has not been heard from in {plain_wait(silent)}."
    elif working:
        part = f"The crew is working on {_count(working, 'ticket')}."
    elif crew["desk_open"]:
        part = f"The crew is idle, {_count(crew['desk_open'], 'question')} on its desk."
    else:
        part = "The crew is idle with nothing on its desk."
    if not waiting:
        return part + " Nothing waits for you."
    # how long it has waited is told by what holds the crew up; a finished project waiting to be
    # closed does not count, however long it has been ready
    held = [w for w in waiting if w["kind"] != "signoff"]
    n = len(waiting)
    if not held:
        return part + (" 1 thing waits for you." if n == 1 else f" {n} things wait for you.")
    waited = "less than a minute" if held[0]["waited"] == "just now" else held[0]["waited"]
    if n == 1:
        return part + f" 1 thing waits for you, for {waited}."
    return part + f" {n} things wait for you, the oldest for {waited}."


# ── the plan and the tools ────────────────────────────────────────────────────

_LIMITS = {"session": "Current 5 hours", "weekly_all": "This week"}


def _resets(at: datetime | None, now: datetime) -> str | None:
    if not at:
        return None
    at, now = at.astimezone(timezone.utc), now.astimezone(timezone.utc)
    return at.strftime("%H:%M") if at.date() == now.date() else _DAYS[at.weekday()]


def _plan_title(store, owner: str | None, fx, request) -> str:
    """Whose plan the section says it is. On a cell of one person it is theirs. Otherwise it is
    "Your" only for the person who sent the reading, the person's name for anyone else, and
    neutral when the cell cannot tell (TR-1020)."""
    if store.only_local_person():
        return "Your Claude plan"
    if owner is None:
        return "Claude plan"
    read_caller = getattr(fx, "caller_person", None)
    caller = read_caller(request) if read_caller is not None and request is not None else None
    if caller and caller.get("id") == owner:
        return "Your Claude plan"
    name = (store.get_person(owner) or {}).get("name")
    return f"{name}'s Claude plan" if name else "Claude plan"


def _plan(store, now: datetime, names: dict, hidden, fx=None, request=None,
          week: list | None = None) -> dict:
    """The plan's limits and who used it this week. `hidden` is the ids of the projects the caller
    cannot see: their cost is no part of any share. `week` is the 7-day usage by project, hidden
    ones left out, when the caller has it already (Crew shows it twice)."""
    plan = claude_usage.plan(store)
    if week is None:
        week = claude_usage.week_by_project(store, now, hidden)
    limits = []
    shown = [x for x in (plan or {}).get("limits") or [] if x["kind"] in _LIMITS]
    for x in shown:
        at = None if x.get("reset") else claude_usage._when(x.get("resets_at"))
        pct = 0 if x.get("reset") else round(x.get("percent") or 0)
        resets = _resets(at, now)
        limits.append({"kind": x["kind"], "label": _LIMITS[x["kind"]], "pct": pct, "resets": resets,
                       "resets_at": _iso(at),
                       "text": f"{pct}% used" + (f" · resets {resets}" if resets else "")})
    shares = [f"{names[r['project']]} {round(r['share'] * 100)}%"
              for r in week
              if r["kind"] == "project" and r["project"] in names and (r["share"] or 0) >= 0.05]
    return {"known": plan is not None, "limits": limits,
            "share_text": "This week: " + ", ".join(shares) if shares else None,
            "title": _plan_title(store, claude_usage.plan_person(shown), fx, request)}


# ── the page ──────────────────────────────────────────────────────────────────

def _start_ctx(onboarding: dict) -> start_steps.StartCtx:
    """What the Start checklist needs (`onboarding` is the block of this home)."""
    c, g, m, crew = onboarding["choices"], onboarding["github"], onboarding["machine"], onboarding["crew"]
    parts = [crew_onboarding.choices_text(c) if c["chosen"] else "", g["text"]]
    return start_steps.StartCtx(
        choices_made=c["chosen"], github_connected=g["connected"],
        setup_text=". ".join(t for t in parts if t),
        cli_version=m["version"], machine_name=m["name"], crew_up=crew["up"],
        crew_text=("Running on " + m["name"]) if crew["up"] and m["name"] else "Running" if crew["up"] else "")


def _onboarding(store, fx, request, mine: list, settings: dict) -> dict:
    """The `onboarding` block for the caller: their crew's choices, GitHub, their machine's report
    and who runs among their own crew's stations (`mine`)."""
    mk = getattr(fx, "machine_key", None)
    who = (getattr(fx, "caller_person", lambda r: None)(request) or {}).get("id") if request is not None else None
    return crew_onboarding.payload(store, mine, settings,
                                   mk(request) if mk else crew_onboarding.machine_key(), who)


def _start_steps(onboarding: dict) -> list:
    """The Start checklist's steps for an `onboarding` block."""
    return start_steps.factory_steps(_start_ctx(onboarding))


def setup_state(store, fx=None, request=None) -> tuple[dict, list]:
    """The caller's (`onboarding`, Start steps) without building the home (TR-1634): what Setup
    reads. `onboarding` is what `home` answers, from the same function. The steps are the
    factory's; a person joining gets other steps in `home`'s `start` (`_start`), with the same
    three terminal commands, which are all Setup reads of them. Never kept between calls."""
    fx = for_caller(fx, request)
    stations = fx.station_states() if fx else []
    settings = fx.settings() if fx else factory_mod.crew_effective(factory_mod.CREW_DEFAULTS)
    onboarding = _onboarding(store, fx, request, _cut(fx, "own_stations", request, stations), settings)
    return onboarding, _start_steps(onboarding)


def _start(store, onboarding: dict, joiner: dict, me: str | None, who: str) -> dict:
    """The caller's Start checklist, hidden or not for `who`. A person joining (`joiner`) gets the
    new member's steps, and what the team already set as `team` (TR-1314)."""
    if not joiner["joining"]:
        return start_steps.checklist(store, _start_steps(onboarding), who)
    from .factory_api import CREW_SETTING   # factory_api imports this module
    ctx = _start_ctx(onboarding)
    # the record's presence counts: an empty one accepts the team's choices and keeps following them
    ctx.own_settings_set = store.get_setting(f"{CREW_SETTING}:{me}") is not None
    ctx.member_of_project = any(x["id"] == me for p in joiner["team"]["projects"]
                                for x in (p["lead"], *p["members"]) if x)
    return {**start_steps.checklist(store, start_steps.joiner_steps(ctx), who),
            "team": {"settings_text": crew_onboarding.choices_text(joiner["team_settings"]),
                     "github": onboarding["github"]["text"]}}


def _cut(fx, name: str, request, rows, *more):
    """`rows` cut to the caller by the team interface's filter `name` (own_stations, own_desk,
    own_tickets). Unchanged on a cell of one person, without a request, or for an `fx` with no
    such filter."""
    fn = getattr(fx, name, None)
    return fn(request, rows, *more) if fn is not None and request is not None else rows


def _caller(store, fx, request) -> dict:
    """Who "you" is for factory_owners.mine: {me, everything, admin}. A cell of one person and a
    call with no request see every item as theirs; the root credential is `local` with the admin
    scope; a key with no person on a cell of several people has nothing addressed to it."""
    if request is None or fx is None or store.only_local_person():
        return {"me": "local", "everything": True, "admin": True, "orphans": True}
    if getattr(fx, "is_system", lambda r: False)(request):
        # the root credential works as `local` with the admin scope: what it may act on
        return {"me": "local", "everything": False, "admin": True, "orphans": True}
    me = (getattr(fx, "caller_person", lambda r: None)(request) or {}).get("id")
    return {"me": me, "everything": False, "admin": bool(getattr(fx, "is_admin", lambda r: False)(request)),
            "orphans": False}


def team_of(fx, request, now, stations=None) -> dict:
    """The team home for the caller (`fx.team_home`), or {} on a cell of one person and for a call
    with no request. A route reads it once and hands it to caller_waiting and the team parts.
    `stations` is the roll-up the route already read, which the team home then does not read again."""
    if fx is not None and request is not None and hasattr(fx, "team_home"):
        return fx.team_home(request, now, stations=stations)
    return {}


def caller_waiting(store, fx, now, request, hidden, team: dict | None = None) -> list[dict]:
    """THE list of what waits for the caller, which every screen that says "Waiting for you" or
    "Waiting for you" reads (the home, Projects, Tickets, a project's page): every builder's items
    kept to those whose `for_people` (factory_owners, one rule) names the caller. On a team cell
    the team home builds them (it adds spec questions and grants); without a licence the core
    builders do, by the same rule. `team` is a `fx.team_home` answer the caller already read."""
    if team is None:
        team = team_of(fx, request, now)
    if team:
        return team["waiting_for_you"]
    return owners_mod.mine(waiting_items(store, fx, now, hidden), **_caller(store, fx, request))


def project_waiting(store, fx, now, request, project: str) -> tuple[list[dict], list[dict]]:
    """(what waits for the caller in `project`, what waits there for other people, named for
    them). Both come from one build of the items: the first is caller_waiting's items of the
    project, so a project page and the home agree."""
    fn = getattr(fx, "project_waiting", None)
    got = fn(request, project, now) if fn is not None and request is not None else None
    if got is not None:
        return got["mine"], got["others"]
    hidden = fx.hidden_ids() if fx is not None and hasattr(fx, "hidden_ids") else set()
    items = [w for w in waiting_items(store, fx, now, hidden, only=project)
             if (w.get("project") or {}).get("id") == project]
    return split_waiting(store, items, _caller(store, fx, request), now)


def caller_owns(store, fx, request, project: dict, owners=None, who: dict | None = None) -> bool:
    """The caller owns the project's work (factory_owners: its lead, else the admins), so Close
    and its person checks are theirs; the system credential and a cell of one own everything.
    `who` is the caller `_caller` resolved, which a list asks once for all its rows."""
    who = who or _caller(store, fx, request)
    if who["everything"]:
        return True
    o = owners or owners_mod.Owners(store)
    ids = o.project(project)
    return bool(who["me"]) and (who["me"] in ids or (who["orphans"] and o.orphan(ids)))


def split_waiting(store, items: list[dict], caller: dict, now) -> tuple[list[dict], list[dict]]:
    """`items` split into (the caller's, the others' said for them)."""
    mine = owners_mod.mine(items, **caller)
    ids = {i["id"] for i in mine}
    rest = [i for i in items if i["id"] not in ids]
    return mine, order_waiting(owners_mod.for_others(owners_mod.Owners(store), rest), now)


def joiner_block(store, fx, request, stations: list[dict], settings: dict,
                 caller: dict | None = None, mine: list[dict] | None = None) -> dict:
    """Whether the caller is joining a factory someone else already set up (TR-1719): a person
    other than the owner, on a cell whose own crew settings name an autonomy, where another
    person's crew has reported. {joining, team_settings, team_crews, own_crew_up}; the owner and a
    key with no person get nothing about a team. `stations` are the ones the caller may see;
    `caller` (`_caller`) and `mine` (the caller's own of them) are passed by a caller of this who
    has read them already."""
    from .factory_api import CREW_SETTING, stored_crew_setting   # factory_api imports this module
    me = (caller or _caller(store, fx, request))["me"]
    if mine is None:
        mine = _cut(fx, "own_stations", request, stations)
    # own_stations leaves the rows of a key with no person uncut, so none of them counts as its own
    up = me is not None and crew_onboarding.crew_view(mine, settings, "")["up"]
    out = {"joining": False, "team_settings": None, "team_crews": 0, "own_crew_up": up}
    if me is None or me == "local":
        return out
    # the cell's saved row, not `settings`: a person's own values are never the team's
    cell = stored_crew_setting(store, CREW_SETTING)
    others = {(s.get("person") or {}).get("id") for s in stations if s.get("last_at") is not None}
    others -= {None, me}
    if cell["autonomy"]:
        out["team_settings"] = {k: cell[k] for k in ("autonomy", "releaser", "builders_max", "challenger")}
    out["team_crews"] = len(others)
    out["joining"] = bool(cell["autonomy"]) and bool(others)
    return out


def joiner_team(store, stations: list[dict], open_ps: list[dict], me: str) -> dict:
    """What a person joining sees of the team (TR-1646): {people, projects}. `stations` and
    `open_ps` are the ones the caller may see. The unclaimed `local` is listed among the people
    only once a station of theirs has reported, and never as a lead or a member."""
    rows: dict = {}
    for s in stations:
        rows.setdefault((s.get("person") or {}).get("id"), []).append(s)
    people, named = [], {}
    for p in store.list_people():
        pid, own = p["id"], rows.get(p["id"], [])
        claimed = owners_mod.claimed(p)
        heard = max(filter(None, (_dt(s.get("last_at")) for s in own)), default=None)
        if not claimed and heard is None:
            continue
        name = (p.get("name") or "Someone") if claimed else "Local"
        if claimed:
            named[pid] = {"id": pid, "name": name}
        people.append({"id": pid, "name": name, "is_admin": bool(p.get("is_admin")), "you": pid == me,
                       "crew_running": any(s.get("state") in crew_onboarding.RUNNING for s in own),
                       "last_heard": _iso(heard)})

    def by_name(row):
        return row["name"].lower(), row["id"]

    people.sort(key=lambda r: (not r["is_admin"], not r["crew_running"], *by_name(r)))
    members = store.members_by_project([p["id"] for p in open_ps])
    projects = []
    for p in sorted(open_ps, key=by_name):
        lead = p.get("lead_person_id")
        on = [named[m["person_id"]] for m in members.get(p["id"], [])
              if m["person_id"] != lead and m["person_id"] in named]
        projects.append({"id": p["id"], "name": p["name"], "lead": named.get(lead),
                         "members": sorted(on, key=by_name)})
    return {"people": people, "projects": projects}


def home(store, fx, now, credential_key: str = "open", request=None, hidden=None) -> dict:
    """Everything the home page shows, from one read of the projects, their tickets, the stations,
    the plan and the desk. On a cell with more than one person, `fx.team_home(request)` adds what
    is addressed to the caller's person (TR-739); its keys replace the single-person ones.
    `joiner` says whether the caller is joining a factory someone else set up (TR-1719); if so,
    `start` holds a new member's steps and `joiner.team` the people and open projects (TR-1646).
    `hidden` is the caller's hidden project ids when the caller of this has read them already."""
    fx = for_caller(fx, request)
    stations = fx.stations() if fx else []
    settings = fx.settings() if fx else factory_mod.crew_effective(factory_mod.CREW_DEFAULTS)
    team = team_of(fx, request, now, stations)
    # a private project the caller is not on is left out of every count and name
    if hidden is None:
        hidden = fx.hidden_ids() if fx else set()
    projects = store.list_projects(kind="software_factory", exclude_ids=hidden)
    # a project kept for later is off the home until someone starts it
    open_ps = [p for p in projects if p["status"] not in ("done", "later")]
    later_count = sum(1 for p in projects if p["status"] == "later")
    ids = [p["id"] for p in open_ps]
    tickets = store.tickets_by_project(ids)
    milestones = store.milestones_by_project(ids)
    desk = [d for d in store.list_desk("open", None) if d.get("project") not in hidden]
    waiting = with_icons(store, caller_waiting(store, fx, now, request, hidden, team))
    if team:
        team = {**team, "waiting_for_you": waiting}
    # a person's home never counts another person's desk item, licence or not (core, TR-1048)
    mine_desk = _cut(fx, "own_desk", request, desk)
    owners = owners_mod.Owners(store)
    who = _caller(store, fx, request)
    handovers = store.handovers_by_project(ids)
    rows = []
    for p in open_ps:
        row = project_row(p, tickets[p["id"]], handovers.get(p["id"]), waiting, stations, now,
                          milestones[p["id"]])
        row["can_close"] = row["can_close"] and caller_owns(store, fx, request, p, owners, who)
        rows.append(row)
    rows.sort(key=lambda r: (_STATE_ORDER[r["state"]],
                             -(_dt(r["last_activity_at"]) or datetime.fromtimestamp(0, timezone.utc)).timestamp()))
    if team:   # the team's project list: lead, members, scope, Mine and Team (TR-739)
        team = {**team, **fx.team_projects(request, open_ps, tickets, rows, projects_view(request), now,
                                                  team["waiting_for_you"])}
    # on a team cell "Your crew" is the caller's own crew; the others are the side column's rows
    # and so are its open questions and the count of tickets at work: the caller's person's, not the cell's
    mine = _cut(fx, "own_stations", request, stations)
    own = _cut(fx, "own_tickets", request, tickets, open_ps)
    desk_open = len(mine_desk)
    # What a builder is working on: the caller's own tickets first, because station names repeat
    # between people's crews, then any other ticket it holds in a project the caller may see.
    held = {pid: own.get(pid, []) + [t for t in ts if t not in own.get(pid, [])] for pid, ts in tickets.items()}
    crew = _crew(mine, settings, {p["id"] for p in open_ps}, held, desk_open, now)
    orch = next((s for s in mine if s["role"] == "orchestrator"), None)
    silent = _minutes(orch["last_at"], now) if orch and crew["running"] else None
    working = sum(factory_mod.progress(ts)["doing"] for ts in own.values())
    joiner = joiner_block(store, fx, request, stations, settings, who, mine)
    if joiner["joining"]:
        joiner["team"] = joiner_team(store, stations, open_ps, who["me"])
    onboarding = _onboarding(store, fx, request, mine, settings)
    # `edition` is a fixed value kept for the console until its edition code goes (TR-1817)
    body = {"edition": "factory",
            "headline": _headline(crew, rows, len(projects) - len(open_ps), working, waiting, silent),
            "waiting_for_you": waiting, "waiting_total": len(waiting), "projects": rows,
            "finished_count": len(projects) - len(open_ps) - later_count, "later_count": later_count,
            "crew": crew,
            "plan": _plan(store, now, {p["id"]: p["name"] for p in projects}, hidden, fx, request),
            # how a project is planned with the crew: the home's empty Projects list shows it
            "plan_command": start_steps.SPEC_COMMAND,
            "start": _start(store, onboarding, joiner, who["me"],
                            "console" if credential_key == "open" else credential_key),
            "onboarding": onboarding,
            "joiner": joiner,
            "now": now.isoformat()}
    body.update(team)
    return body


def projects_view(request) -> str:
    """The `projects` query of GET /api/home: "team" or "mine" (the default, also for any other
    value)."""
    q = getattr(request, "query_params", None)
    return "team" if q is not None and q.get("projects") == "team" else "mine"


_cache: dict = {}
_cache_lock = threading.Lock()
_GEN = [0]      # bumped by clear_cache, so a read that was building then does not store


def credential_name(request) -> str:
    """The name of the request's credential ("open" with auth off): whose Start checklist."""
    cred = getattr(getattr(request, "state", None), "credential", None) or {}
    return cred.get("name") or "open"


def _cache_key(store, request) -> tuple:
    """One kept body per cell, caller and project view. The caller is the credential (its name, its
    person and its own id), whether it is an admin, and whether it asked to read as the public
    (x-tares-viewer, which hides every private project from the cell's own credential): two keys of
    one name, or a key rebound to another person, never share a body addressed to one of them.
    `drop_cache` reads the first three."""
    state = getattr(request, "state", None)
    cred = getattr(state, "credential", None) or {}
    headers = getattr(request, "headers", None) or {}
    return (id(store), cred.get("name") or "open", (cred.get("person") or {}).get("id"),
            cred.get("id"), "admin" in (getattr(state, "scopes", None) or []),
            headers.get("x-tares-viewer") == "public", projects_view(request))


def clear_cache() -> None:
    """Forget every kept Home, so the next read shows a change made just now."""
    with _cache_lock:
        _GEN[0] += 1
        _cache.clear()


def drop_cache(store, request) -> None:
    """Forget the kept Home of the request's credential, so its next read shows a change made just
    now (the start block's hide and show)."""
    with _cache_lock:
        key = _cache_key(store, request)
        for k in [k for k in _cache if k[:3] == key[:3]]:   # every project view of it
            _cache.pop(k, None)


def _cached(store, request, make, hidden=frozenset()) -> dict:
    """`make()`, Home for this caller, kept for CACHE_SECONDS. `hidden` is the ids of the projects
    the caller cannot see: part of the key, as one credential can read with more or less in view."""
    key = (*_cache_key(store, request), frozenset(hidden))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        gen = _GEN[0]
    out = make()
    with _cache_lock:
        # a clear_cache() that landed while this was building means the body may be stale
        if gen == _GEN[0]:
            _cache[key] = (time.monotonic(), out)
    return out




def for_caller(fx, request):
    """`fx` with the crew's settings and pacing read for the caller (a person's own over the
    cell's default), so a screen shows what the caller saved. Unchanged without a request."""
    bind = getattr(fx, "for_request", None)
    return bind(request) if bind is not None and request is not None else fx


def build(store, fx=None, request=None, now=None) -> dict:
    """GET /api/home: `home()` kept for CACHE_SECONDS per caller (the page polls every 15). A
    caller who passes `now` (a test) gets a fresh read."""
    if now is not None:
        return home(store, fx, now, request=request)
    name = credential_name(request)     # whose Start checklist
    hidden = fx.hidden_ids() if fx else set()
    return _cached(store, request, lambda: home(store, fx, now_utc(), name, request, hidden), hidden)


# the builders of the waiting items register themselves on import (TR-769)
from . import factory_waiting  # noqa: F401,E402
