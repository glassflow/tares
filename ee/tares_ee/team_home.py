# Tares enterprise licence, see ee/LICENSE
"""What a person's home shows on a cell with more than one person (TR-739).

`team_home(c, request)` answers for the person of the key; factory_api.register builds `c` (its
own readers: who a ticket or desk item belongs to, the grants waiting for
consent, the review queue) and hands the function out as `fx.team_home`. `factory_home.build`
merges what it returns into the body of GET /api/home and replaces `waiting_for_you` with it. A
cell whose only person is `local` gets `{}` here, so its home stays what TR-729 and TR-769 return.

Every item goes through `factory_home.home_item`, so the shapes, kinds and verbs are the ones
the single-person home uses. Nothing here is kept: it is all read from what the cell stores.
"""
from __future__ import annotations

from . import areas as areas_mod
from . import grants as grants_mod
from tares import factory as factory_mod, factory_home as fh, factory_waiting as fw
from tares import factory_owners as owners_mod

YOUR_CREW = {"crew": True, "name": "Your crew"}


class HomeRead:
    """One read of the home for one caller: who they are, what they cannot see, who owns what
    (factory_owners), and the crew rows, read once and only when something asks for them."""

    def __init__(self, c, request, me: dict, now, hidden: set | None = None):
        self.c, self.request, self.me, self.now = c, request, me, now
        self.store = c.store
        # `hidden` is given when there is no request to read it from (waiting_for_person)
        self.hidden = c.h.hidden_ids() if hidden is None else set(hidden)
        self.owners = owners_mod.Owners(c.store)
        self._reads: dict = {}

    def _read(self, key: str, fn):
        if key not in self._reads:
            self._reads[key] = fn()
        return self._reads[key]

    def stations(self) -> list[dict]:
        return self._read("stations", self.c.stations)

    def queue(self, keep=None) -> list[dict]:
        """The review queue, read once per request."""
        return self.c.queue(keep) if keep is not None else self._read("queue", self.c.queue)

    def handovers(self) -> dict[str, dict]:
        """{project id: hand-over} of every project handed over, one read for every builder."""
        return self._read("handovers", self.store.handovers_by_project)

    def members(self, ids: list[str]) -> dict[str, list[dict]]:
        """{project id: the people on it besides its lead}, one read for the ids asked."""
        return self._read(("members", tuple(ids)), lambda: self.store.members_by_project(ids))

    def items(self, only: str | None = None) -> list[dict]:
        """Every builder's items for everyone (all_items), built once per request; `only` is a
        project's page, whose builders read that project's rows alone (TR-1832)."""
        return self._read(("items", only), lambda: all_items(self, only))

    def projects(self) -> dict[str, dict]:
        """{project id: project row} of every project."""
        return self._read("projects", lambda: {p["id"]: p for p in self.store.list_projects()})

    def names(self) -> dict[str, str]:
        """{project id: name} of every project."""
        return {pid: p["name"] for pid, p in self.projects().items()}

    @property
    def later(self) -> set[str]:
        """The ids of the projects kept for later."""
        return {pid for pid, p in self.projects().items() if p.get("status") == "later"}

    def people(self) -> dict[str, str]:
        """{person id: name} of everyone on the cell."""
        return self._read("people", lambda: {p["id"]: p.get("name") or p["id"]
                                             for p in self.store.list_people()})

    def person(self, pid: str | None) -> dict | None:
        """{id, name} of a person by id, or None."""
        return {"id": pid, "name": self.people().get(pid) or pid} if pid else None

    def caller(self) -> dict:
        """Who "you" is when the items are split (factory_owners.mine): the person of the key (the
        root credential is `local`); an admin key also has what waits for any admin."""
        system = bool(self.c.h.is_system(self.request))
        return {"me": self.me["id"], "everything": False, "orphans": system,
                "admin": bool(system or self.c.h.is_admin(self.request))}


def _home_read(c, request, now) -> HomeRead:
    """The caller's HomeRead for this request: one per request, so Home, Projects, Tickets and a
    project's page build the team home at most once however many parts of the route ask (the
    team seams: team_home, project_waiting, team_projects). With no request there is nothing to
    keep it on, and each call reads afresh."""
    state = getattr(request, "state", None)
    got = getattr(state, "tares_home_read", None) if state is not None else None
    if got is None:
        got = HomeRead(c, request, c.work_person(request), now)
        if state is not None:
            state.tares_home_read = got
    return got


def _for_team(c, request) -> bool:
    """True when the team home answers: a cell of more than one person and a caller with a person
    (or the system). A key with no person gets the core answer: nothing is addressed to it."""
    if c.store.only_local_person():
        return False
    return not (c.h.current_person(request) is None and not c.h.is_system(request))


def _ref(person: dict | None) -> dict | None:
    """{id, name, picture} of a person; the id stands in for a name nobody set."""
    if not person or not person.get("id"):
        return None
    out = {"id": person["id"], "name": person.get("name") or person["id"]}
    if person.get("picture"):
        out["picture"] = person["picture"]
    return out


def _project(t: HomeRead, pid: str | None) -> dict | None:
    """{id, name} of a project the caller can see, else None. A project kept for later keeps its
    name: what is open there still waits for someone, on its own page too."""
    name = t.names().get(pid) if pid else None
    return {"id": pid, "name": name} if name and pid not in t.hidden else None


def _owned(t: HomeRead, item: dict, ids, pid: str | None, fell: bool) -> dict:
    """`item` tagged with the people it waits for; when it fell to a project's owner because
    nobody it names is here, the item says the project has no lead (factory_owners.tag)."""
    return owners_mod.tag(item, t.owners, ids, t.projects().get(pid) if fell and pid else None)


# Every builder makes the items of everyone on the cell, each tagged with the people it waits for
# (`for_people`, factory_owners). team_home keeps the caller's; project_waiting splits a project's
# into the caller's and the others'. No builder asks who the caller is to decide what it makes.

# ── a question a spec asked of someone ───────────────────────────────────────

def question_items(t: HomeRead, only: str | None = None) -> list[dict]:
    out = []
    for q in t.store.open_spec_questions(only):
        project = _project(t, q["project"])
        if project is None:
            continue
        to = t.owners.here(q.get("to_person_id"))
        ids = to or t.owners.project(t.projects().get(q["project"]))
        out.append(_owned(t, fh.home_item(
            "question", label="Question for you", title=f"{project['name']}, {q['id']}",
            detail=q["text"], meta="Asked " + fh.plain_ago(q["asked_at"], t.now),
            since=q["asked_at"], now=t.now, project=project, repo=q["repo"],
            from_=_ref(q["asked_by_person"]), id=f"question:{project['id']}:{q['id']}",
            ask=fw.ask_question(q["text"]), holds_up=f"the spec of {project['name']}",
            actions=[{"label": "Answer", "primary": True, "do": "answer",
                      "project": project["id"], "question": q["id"]}]), ids, q["project"], to is None))
    return out


# ── a grant that waits for someone to agree ──────────────────────────────────

def grant_items(t: HomeRead, only: str | None = None) -> list[dict]:
    rows = t.store.waiting_grant_rows(only)
    if not rows:
        return []
    refs = t.store._person_refs({g["given_by"] for g in rows})
    out = []
    for g in rows:
        wait = [w["id"] for w in grants_mod.waiting_for(t.c, g)]
        ids = [i for i in wait if i != "admin"]
        if not wait:
            continue
        # a grant on a private project the person is not on shows its words and repos, not the project
        project = _project(t, g["project"])
        giver = _ref(refs.get(g["given_by"]))
        who = giver["name"] if giver else "Someone"
        owned = grants_mod.owned_by(t.c.h.area_owner, g, t.me["id"])
        if owned:
            detail = (f"{who} gave this for {fw._and(owned)}, which you "
                      f"own. It takes effect when you agree.")
        elif t.me["id"] in ids:
            detail = (f"{who} gave this on {project['name'] if project else 'a project'}, which you "
                      "lead. It takes effect when you agree.")
        elif "admin" in wait and not ids:
            detail = "It takes effect when an admin agrees."
        else:
            names = [w["name"] for w in t.owners.who(ids)] + (["an admin"] if "admin" in wait else [])
            detail = f"{who} gave this. It takes effect when {fw._and(names)} agree{'s' if len(names) == 1 else ''}."
        since = g["given_at"] or t.now
        # the giver's words may name a private project the person is not on: say what it covers
        title = (f"A grant over {fw._and(owned) if owned else 'a repo you own'}"
                 if g["project"] in t.hidden else fw._trim(g["words"], 80))
        item = fh.home_item(
            "grant", label="Grant to agree to", title=title, detail=detail,
            meta="Asked " + fh.plain_ago(since, t.now), since=since, now=t.now, project=project,
            repo=owned[0] if len(owned) == 1 else None, from_=giver, id=f"grant:{g['id']}",
            ask=grants_mod.grant_ask(g, g["project"] in t.hidden, owned),
            actions=[{"label": "Agree", "primary": True, "do": "agree", "grant": g["id"]},
                     {"label": "Decline", "primary": False, "do": "decline", "grant": g["id"]}])
        item["for_admin"] = "admin" in wait   # any admin key may agree (grants.waits_for_me)
        out.append(owners_mod.tag(item, t.owners, ids))
    return out


# ── a desk item ──────────────────────────────────────────────────────────────

def _desk_from(t: HomeRead, d: dict, crews: dict[str, list[str]]) -> dict | None:
    """The person's own crew when the crew that asked is theirs, else the person whose crew
    asked; an item no crew is known for comes from the person who put it on the desk, else from
    the person's crew. `crews` is {station name: the people of the crews with a station of that
    name} (store.station_people), read once for the desk."""
    name = d.get("station") or d.get("asked_by") or ""
    people = crews.get(name) or []
    if t.me["id"] in people:
        return YOUR_CREW
    for pid in people:
        return _ref(t.store.get_person(pid) or {"id": pid})
    # no station known for it: a crew asked it (asked_by names a station) of this person, so it is
    # their crew's, never "from" themselves (TR-1021); else the person who put it on the desk
    who = _ref(d.get("person"))
    if who is None or who["id"] == t.me["id"]:
        return YOUR_CREW
    return _ref(t.store.get_person(who["id"])) or who


def _desk(t: HomeRead, only: str | None = None) -> list[dict]:
    """The open desk the caller may see, read once per request; `only` is a project's page."""
    return t._read(("desk", only), lambda: [d for d in t.store.open_desk(only) if d["project"] not in t.hidden])


def _station_crews(t: HomeRead, desk: list[dict], only: str | None = None) -> dict[str, list[str]]:
    """{station name: the people of the crews with a station of that name, in the Crew page's
    order}: from the stations the route has read already (Home reads them for its crew rows), else
    one read of the stations the desk names (store.station_people, a project's page its own and
    the crew's), never the Crew page's roll-up."""
    if "stations" in t._reads:
        out: dict[str, list[str]] = {}
        for s in t._reads["stations"]:
            pid = (s.get("person") or {}).get("id")
            if pid:
                out.setdefault(s["name"], []).append(pid)
        return out
    return t.store.station_people((d.get("station") or d.get("asked_by") for d in desk), only)


def desk_items(t: HomeRead, only: str | None = None) -> list[dict]:
    out = []
    desk = _desk(t, only)
    crews = _station_crews(t, desk, only) if desk else {}
    for d in desk:
        project = _project(t, d["project"])
        ids = t.owners.desk(d, t.projects().get(d["project"]))
        fell = t.owners.here(d.get("to_person_id")) is None
        since = d["created_at"]
        # the grant may hold in its project alone unless a crew station asked (as the single-person
        # home decides it)
        may_limit = bool(project) and not str(d.get("station") or "the station").startswith("crew-")
        base = dict(since=since, now=t.now, project=project, from_=_desk_from(t, d, crews),
                    id=f"desk:{d['label']}", meta="Asked " + fh.plain_ago(since, t.now),
                    title=project["name"] if project else "Every project",
                    blocking=fw.desk_blocks(d))
        if d.get("assumptions"):
            # A batch of calls: a free answer can never name them all, so the row keeps them all
            # in one step or sends the person to the page where one can be overturned.
            calls = fw.open_calls(t.store, d)
            n = len(calls)
            actions = ([{"label": "Change some", "primary": False, "href": f"/projects/{d['project']}/calls"}]
                       if project else [])
            actions.append({"label": "Keep it" if n == 1 else "Keep both" if n == 2 else "Keep all",
                            "primary": True, "do": "keep_batch", "desk": d["label"],
                            "kept": [a["label"] for a in calls]})
            item = fh.home_item("desk", label="1 crew answer to confirm" if n == 1 else f"{n} crew answers to confirm",
                                detail=d["question"], lines=fw.call_lines(calls), **base, actions=actions,
                                ask=fw.ask_calls(n, project["name"] if project else "every project"))
        elif d.get("command"):
            who = fw._role_of_station(d.get("station"))
            item = fh.home_item(
                "desk", label="Permission",
                detail=f"{who[0].upper()}{who[1:]} wants to use: `{d['command']}`", **base,
                ask=fw.ask_permission(d["command"]), holds_up=fw.holds_desk(d),
                actions=[{"label": "Answer", "primary": False, "do": "answer", "desk": d["label"],
                          "options": list(d.get("options") or [])},
                         {"label": "Allow", "primary": True, "do": "allow", "desk": d["label"], "station": d.get("station"),
                          "may_limit": may_limit}])
        else:
            item = fh.home_item(
                "desk", label="Question for you", detail=d["question"], question=fw.desk_question(d), **base,
                ask=fw.ask_question(d["question"]), holds_up=fw.holds_desk(d),
                actions=[{"label": "Answer", "primary": True, "do": "answer",
                          "desk": d["label"], "options": list(d.get("options") or [])}])
        out.append(_owned(t, item, ids, d["project"], fell))
    return out


# ── milestones whose tickets all merged (factory_waiting, tagged for the project's owner) ──

def milestone_items(t: HomeRead, only: str | None = None) -> list[dict]:
    """The single-person rule (factory_waiting.milestones_to_check, TR-1017 and TR-1021): only
    what truly needs a person, and the crew's unrecorded checks stay the crew's on a project it
    works on."""
    return [{**i, "from": YOUR_CREW}
            for i in fw.milestones_to_check(t.store, None, t.now, t.handovers(), only=only)
            if (i.get("project") or {}).get("id") not in t.hidden]


# ── pull requests the merge queue asks a person to merge ──────────────────────

def pr_items(t: HomeRead, only: str | None = None) -> list[dict]:
    return [i for i in fw.prs_to_review(t.store, None, t.now, only)
            if (i["project"] or {}).get("id") not in t.hidden]


# ── a spec ready to start ─────────────────────────────────────────────────────

def lead_items(t: HomeRead, only: str | None = None) -> list[dict]:
    """A project whose spec is complete and that nobody has started (factory_waiting.ready_to_start),
    tagged for its owner."""
    return [i for i in fw.ready_to_start(t.store, None, t.now, only)
            if (i["project"] or {}).get("id") not in t.hidden]


# ── a station stuck on a prompt in its terminal ──────────────────────────────

def station_items(t: HomeRead, only: str | None = None) -> list[dict]:
    """A station stuck on a prompt in its terminal, for its crew's person (TR-1461), read directly
    (factory_waiting.stuck_rows), never from the Crew page's roll-up."""
    rows = fw.stuck_rows(t.store, t.now, only)
    if not rows:
        return []
    return fw.station_items(rows, t.owners, t.now, t.hidden, t.projects())


BUILDERS = [question_items, grant_items, desk_items, milestone_items, pr_items,
            lead_items, station_items]


def all_items(t: HomeRead, only: str | None = None) -> list[dict]:
    """Every builder's items, for everyone on the cell, each tagged with whom it waits for.
    `only` is a project's page: each builder reads that project's rows alone (TR-1832)."""
    return fh.order_waiting([i for build in BUILDERS for i in build(t, only)], t.now)


# ═════════════════════════════════════════════════════════════════════════════
# Part two: who the person waits on, the project list, the crews, the repos they own
# ═════════════════════════════════════════════════════════════════════════════

# ── "You are waiting on": the projects the person leads with a question open for someone else ──

def waiting_on(t: HomeRead) -> list[dict]:
    """One entry per project the person owns (factory_owners: an admin also gets those with no
    lead, marked `no_lead`) that is not handed over yet and has a question open for someone else. Nothing
    else holds a project back: a project with nothing open is ready to start, and one kept for
    later is left out."""
    handed = set(t.store.handed_over_projects(to=None))   # the crew's or one session's
    everything = bool(t.c.h.is_system(t.request))   # the cell's own credential waits on every project
    out = []
    for p in t.store.list_projects(kind="software_factory", status_not_in=("done", "later"),
                                   exclude_ids=handed | t.hidden):
        if not (everything or t.c.leads(p, t.me["id"], t.owners)):
            continue
        questions = [{"id": q["id"], "to": _ref(q["to_person"]) or t.person(q["to_person_id"]),
                      "asked_at": fh._iso(fh._dt(q["asked_at"])),
                      "waited": fh.plain_wait(fh._minutes(q["asked_at"], t.now))}
                     for q in t.store.list_spec_questions(p["id"], state="open")
                     if q["to_person_id"] != t.me["id"]]
        if not questions:
            continue
        names = list(dict.fromkeys(q["to"]["name"] for q in questions))
        # a project with no lead (or whose lead left) falls to the admins: say so
        no_lead = t.owners.no_lead(p)
        actions = ([{"label": "Set a lead", "primary": False, "href": f"/projects/{p['id']}#people"}]
                   if no_lead else [])
        ref = {"id": p["id"], "name": p["name"], **({"icon": p["icon"]} if p.get("icon") else {})}
        out.append({"project": ref, "title": p["name"],
                    "detail": f"{fh._count(len(questions), 'question')} open for {fw._and(names)}.",
                    "open_questions": questions, "actions": actions, "no_lead": no_lead})
    return out


def waiting_counts(entries: list[dict]) -> list[tuple[str, int]]:
    """[(person name, how many questions the person waits on them for)], most first. People are
    told apart by id, so two people of one name stay two entries."""
    n: dict[str, int] = {}
    names: dict[str, str] = {}
    for e in entries:
        for who in (q["to"] for q in e["open_questions"]):
            names[who["id"]] = who["name"]
            n[who["id"]] = n.get(who["id"], 0) + 1
    return sorted(((names[i], k) for i, k in n.items()), key=lambda kv: (-kv[1], kv[0]))


# ── the project list: lead, members, scope, and what is the person's ─────────

PROJECT_VIEWS = ("mine", "team")


def _yours_text(t: HomeRead, tickets: list[dict], p: dict) -> tuple[int, str]:
    """(how many of the project's tickets are the person's, "1 ticket yours, 1 Kim's")."""
    mine, others = 0, {}
    for tk in tickets:
        if tk["status"] == "canceled":
            continue
        if t.c.is_mine(tk, t.me["id"], p, t.owners):
            mine += 1
            continue
        who = tk.get("assignee_person_id") or p.get("lead_person_id")
        name = t.people().get(who) if who else None
        others[name or "unassigned"] = others.get(name or "unassigned", 0) + 1
    parts = [f"{fh._count(mine, 'ticket')} yours"] if mine else []
    for i, (name, n) in enumerate(sorted(others.items(), key=lambda kv: (-kv[1], kv[0]))):
        who = f"{name}'s" if name != "unassigned" else name
        parts.append(f"{fh._count(n, 'ticket')} {who}" if not parts and i == 0 else f"{n} {who}")
    return mine, ", ".join(parts)


def _hidden_summary(stubs: list[dict]) -> str:
    n = len(stubs)
    leads = list(dict.fromkeys(s["lead"]["name"] for s in stubs if s["lead"]))
    return (f"{fh._count(n, 'private project')} you are not on"
            + (f", led by {fw._and(leads)}" if leads else ""))


def team_projects(c, request, open_ps: list[dict], tickets: dict, rows: list[dict], which: str,
                  now, waiting: list[dict] = ()) -> dict:
    """The `projects`, `counts` and `hidden_summary` keys. A project is mine when the person leads
    it, holds a ticket in it, or an item in `waiting` is in it. `rows` are the home's project rows of
    the projects the person can see (`open_ps`, with their `tickets`); a private project they are
    not on is not among them and shows only as {hidden: true, lead: {name}} in the team view."""
    if not _for_team(c, request):
        return {}
    t = _home_read(c, request, now)
    by_id = {p["id"]: p for p in open_ps}
    members = t.members([r["id"] for r in rows])
    asked = {(i["project"] or {}).get("id") for i in waiting}   # projects with something for the person
    shown = []
    for r in rows:
        p = by_id[r["id"]]
        yours, text = _yours_text(t, tickets.get(p["id"], []), p)
        lead_id = p.get("lead_person_id")
        shown.append({**r, "lead": t.person(lead_id),
                      "members": [t.person(m["person_id"]) for m in members.get(p["id"], [])
                                  if m["person_id"] != lead_id],
                      "scope": p.get("scope") or "team", "yours": yours, "yours_text": text,
                      "mine": bool(t.c.leads(p, t.me["id"], t.owners) or yours or r["id"] in asked)})
    stubs = []
    for p in t.store.list_projects(ids=t.hidden, kind="software_factory",
                                   status_not_in=("done", "later")):
        lead = t.person(p.get("lead_person_id"))
        stubs.append({"hidden": True, "lead": {"name": lead["name"]} if lead else None})
    counts = {"mine": sum(1 for r in shown if r["mine"]), "team": len(shown)}
    view = which if which in PROJECT_VIEWS else "mine"
    out = {"projects": [r for r in shown if r["mine"]] if view == "mine" else shown + stubs,
           "counts": counts}
    if stubs:
        out["hidden_summary"] = _hidden_summary(stubs)
    return out


# ── the crews: the person's own first, then the team's; the silent ones named apart ──

QUIET_MINUTES = 24 * 60


def _crew_label(t: HomeRead, crew: dict) -> str:
    if crew["person_id"] == t.me["id"]:
        return "Your crew"
    who = (_ref(crew["person"]) or {}).get("name")
    return f"{who}'s crew" if who else "A crew"


def _crew_doing(stations: list[dict], own: bool = True) -> str:
    live = [s for s in stations if s["state"] != "ended"]
    building = list(dict.fromkeys(s["project_name"] for s in live
                                  if s["state"] == "working" and s["role"] == "builder"
                                  and s.get("project_name")))
    if building:
        return "Building " + fw._and(building) + "."
    if any(s["state"] == "working" for s in live):
        return "At work."
    waiting = next((s for s in live if s["state"] == "waiting"), None)
    if waiting:
        # a station of a project carries its reason only when the reader sees that project (the
        # stations rows do that). One with no project (an orchestrator) is not tied to one, so
        # another crew's reason is not shown: it may name a project the reader cannot see
        reason = waiting.get("state_reason") if own or waiting.get("project") else None
        return reason or "Waiting for an answer."
    return "Idle." if live else "Not running."


def crews(t: HomeRead) -> tuple[list[dict], list[str]]:
    """(the crews heard from in the last 24 hours, the person's own first, then each other
    person's, newest first; the names of the crews not heard from since)."""
    own, others, quiet = [], [], []
    for cr in t.c.crews_of(t.stations()):
        label = _crew_label(t, cr)
        silent = fh._minutes(cr["last_seen"], t.now)
        if silent is None or silent > QUIET_MINUTES:
            quiet.append((cr["person_id"] != t.me["id"], label))
            continue
        row = {"id": cr["id"], "name": label, "machine": cr["machine"], "person": _ref(cr["person"]) or t.person(cr["person_id"]),
               "last_seen": fh._iso(fh._dt(cr["last_seen"])), "heard": fh.plain_ago(cr["last_seen"], t.now),
               "working": sum(1 for s in cr["stations"] if s["state"] == "working"),
               "doing": _crew_doing(cr["stations"], cr["person_id"] == t.me["id"])}
        (own if cr["person_id"] == t.me["id"] else others).append(row)
    return own + others, [label for _, label in sorted(quiet)]


# ── how far a crew may go: the team's limit and the person's own ─────────────

_UP_TO = {"L3-review": "up to merge",
          "L4-ship": "merging on its own after review and green CI"}


def crew_limit(t: HomeRead) -> dict:
    """{mine, team, text}: the autonomy of the person's crew and the team's, in words. The
    person's can be stricter than the team's, never looser (factory.stricter_than_team)."""
    team = t.c.stored("crew_settings").get("autonomy")
    team = team if team in factory_mod.AUTONOMY else "L3-review"
    mine = t.c.settings(t.request).get("autonomy")
    mine = mine if mine in factory_mod.AUTONOMY else team
    return {"mine": factory_mod.AUTONOMY[mine], "team": factory_mod.AUTONOMY[team],
            "text": f"The team allows {_UP_TO[team]}. Yours can be stricter, not looser."}


# ── the repos the person owns, and what waits on each ────────────────────────

def areas(t: HomeRead, waiting: list[dict]) -> list[dict]:
    """[{repo, note}] for the repos the person owns: how many questions wait for them there,
    from the items already built."""
    out = []
    for a in sorted(areas_mod.load(t.store), key=lambda a: a["repo"]):
        if a["person_id"] != t.me["id"]:
            continue
        mine = [i for i in waiting if (i["repo"] or "").lower() == a["repo"]]
        n_ask = sum(1 for i in mine if i["kind"] == "question")
        out.append({"repo": a["repo"], "note": fh._count(n_ask, "question") + " open" if n_ask
                    else "nothing waiting"})
    return out


# ── the whole answer ─────────────────────────────────────────────────────────

def summary(waiting: list[dict], counts: list[tuple[str, int]] | None = None) -> str:
    """"Nothing waits for you.", "1 thing waits for you.", "4 things wait for you.", then
    "You are waiting on Kim for 2." when the person waits on anyone."""
    n = len(waiting)
    first = ("Nothing waits for you." if not n else "1 thing waits for you." if n == 1
             else f"{n} things wait for you.")
    if not counts:
        return first
    return first + " You are waiting on " + fw._and([f"{name} for {k}" for name, k in counts]) + "."


def team_home(c, request, now, stations=None) -> dict:
    """The team keys of the home body for the caller, or {} for a caller the single-person home
    answers: a cell of one, or a key with no person. `stations` is the roll-up the caller already
    read (TR-1629): it is the one the build uses, so the request reads it once; without it the
    build reads its own."""
    if not _for_team(c, request):
        return {}
    t = _home_read(c, request, now)
    if stations is not None:
        t._reads.setdefault("stations", stations)
    return t._read("team_home", lambda: _team_home(t))


def _team_home(t: HomeRead) -> dict:
    waiting = owners_mod.mine(t.items(), **t.caller())
    on = waiting_on(t)
    crew_rows, quiet = crews(t)
    return {"waiting_for_you": waiting, "waiting_total": len(waiting),
            "summary": summary(waiting, waiting_counts(on)), "you_are_waiting_on": on,
            "crews": crew_rows, "crews_quiet": quiet, "crew_limit": crew_limit(t),
            "areas": areas(t, waiting)}


def waiting_for_person(c, person: dict, hidden: set, now) -> list[dict] | None:
    """What waits for `person`, as their home lists it, built with no request (a message sent to
    them, TR-1458): every item, kept by the one rule (factory_owners.mine) to those that name
    them, or wait for any admin when they are one. `hidden` is the private projects they are not
    on, so a grant there reads as their home reads it. None on a cell of one person."""
    if c.store.only_local_person():
        return None
    t = HomeRead(c, None, person, now, hidden=hidden)
    return owners_mod.mine(all_items(t), person["id"], admin=bool(person.get("is_admin")))


def project_waiting(c, request, now, project: str) -> dict | None:
    """What waits in one project on a team cell, from the builders read for that project alone
    (all_items with `only`, TR-1832): `mine` is the caller's, the ones their home lists for the
    project, so the project page and the home never disagree;
    `others` is the rest, named for the people they wait for ("Milestone to check for Kiran"),
    with nothing to press. None on a cell the single-person home answers."""
    if not _for_team(c, request):
        return None
    t = _home_read(c, request, now)
    # copies: the items are the request's own cached ones, and a caller cleans what it gets in place
    items = [dict(i) for i in t.items(project) if (i.get("project") or {}).get("id") == project]
    mine, others = fh.split_waiting(t.store, items, t.caller(), now)
    return {"mine": mine, "others": others}
