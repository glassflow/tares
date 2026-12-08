"""The factory Crew page (TR-736, TR-1856): GET /api/factory/crew and the reads its parts make.

Above the tabs, whose crews the page is about (GET /api/factory/crew/people): the reader by default, another
person, or every crew; the Crew, Autonomy and Grants tabs follow it. The tabs: Crew, a line per crew from the
crews table alone and what the plan has left; an opened crew reads its members (GET
/api/factory/crew/{crew_id}), each station from its newest session, found by index, never by a walk over
the crew's sessions. Autonomy (GET /api/factory/crew/autonomy, TR-1859): the chosen person's crew
settings, or the team's ceiling for every crew, read from the settings alone. Rules the crew proposes: the
open rule proposals (GET /api/factory/crew/rules). Standup (TR-1858), an admin's: the morning status settings
(GET /api/factory/crew/standup, saved and sent through PUT /api/factory/settings/morning and POST
/api/factory/settings/morning/send) and every standup that went out (GET /api/factory/crew/standup/sends).
Every string is shown as it is, so the states, the times and the roles are
worded for people. A station's own name (what `tares factory crew attach` takes) rides along as
`station`, only so the page can ask for its detail; the page never shows it.

What a member did lately, and the command that opens it in a terminal, come from the routes that
already exist (GET /api/crew/{station}, POST /api/crew/{station}/context, and POST
/api/crew/{station}/end for "Mark as ended"). The one write route of its own is "Mark crew as ended"
(POST /api/factory/crew/{crew_id}/end), which ends every station's newest session, those the caller
does not see included. The Autonomy tab saves through PUT /api/crew/settings (a person's own) and PUT
/api/crew/settings/team (the team's ceiling, an admin's, tares/factory_api.py). The Grants tab (GET
/api/factory/crew/grants, TR-1860) adds and revokes through POST /api/grants and POST
/api/grants/{gid}/revoke.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import HTTPException, Request

from .. import claude_usage
from .. import factory_home
from .. import factory as factory_mod
from .. import morning_status as morning_mod
from .. import read_sets as reads
from .. import team as team_mod
from ..factory_store import GRANT_NO_DAY
from ..envelope import now_utc
from ..factory_api import (CREW_SETTING, caller, cell_wide, crew_settings, own_crew_ids, readable_offers,
                           stored_crew_setting, team_requires)
from ..integrations import resolve
from ..factory_home import (_STALE_MINUTES, _count, _dt, _how_far, _iso, _minutes, _resets, crew_member,
                            for_caller, heard_ago, plain_wait)
from .factory_docs import ago
from .factory_settings import challenger_note
from ..deps import Deps

_SHOWN_ROLES = ("orchestrator", "reviewer", "releaser", "builder")
_NO_PROJECT = {"id": None, "name": "Not on a project yet"}
_MAX_BY_PROJECT = 6
_LIMITS = {"session": "Current 5 hours", "weekly_all": "This week"}   # the plan's limits the page shows
NO_READING = "No Claude plan reading from this crew yet."
NOTHING_YET = "Nothing to show from this crew's plan yet."   # a reading with no limit shown, and no week
GRANTS_PAGE = 50   # the Grants tab's page (TR-1860)
SENDS_PAGE = 20    # the Standup tab's page of standups sent (TR-1858)
_DESK_ANSWER = re.compile(r"^(D\d+)(?:\s+\S{1,20})?$")   # a grant that only answers a desk question


def _cost(usd) -> str:
    try:
        c = float(usd)
    except (TypeError, ValueError):
        return ""
    return "under $1 at API prices" if c < 1 else f"${round(c)} at API prices"


RUNTIME_TITLE = {"claude_code": "Claude Code", "codex": "Codex", "github_copilot": "GitHub Copilot CLI"}
RECORDED = {"codex": "Codex", "github_copilot": "Copilot"}   # stations a crew's recorder sends, as a sentence names each
STOPPED = "the crew stopped it: "   # how the crew words an end it caused (tares/crew/codex_record.py, TR-1600)


_HELD_STAGES = ("doing", "changes", "review")


def _pr_number(url: str) -> int | None:
    """The number in a GitHub pull request's address (".../pull/41"), else None."""
    tail = url.split("/pull/", 1)[1] if "/pull/" in url else ""
    digits = tail.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    return int(digits) if digits.isdigit() else None


def _held_ticket(held: list[dict]) -> dict | None:
    """The ticket a builder holds, for its row on the Crew page (TR-1899): its ref, title, stage, where it
    opens and its pull request. The one it works on first, then one sent back, then one in review; None
    when it holds none. `held` is the builder's rows from `tickets_held_in`, so this reads nothing."""
    t = next((x for s in _HELD_STAGES for x in held if x.get("stage") == s), None)
    if t is None:
        return None
    ref = factory_mod.label(t)
    pr = t.get("pr") if isinstance(t.get("pr"), dict) else {}
    number = pr.get("number")
    # the url is what a builder reported: only a web address goes to the page, which makes it a link
    raw = str(pr.get("url") or "")
    url = raw if raw.lower().startswith(("http://", "https://")) else None
    if number is None and url:
        number = _pr_number(url)
    return {"ref": ref, "title": t["title"], "stage": t["stage"],
            "href": f"/projects/{t['project']}/tickets/{ref}",
            "repo": pr.get("repo") or t.get("repo") or None,
            "pr": {"number": number, "url": url} if number is not None else None}


def _runtime_text(s: dict) -> str:
    """What a station runs on, as the card says it (TR-1600): the runtime, then its model when one is known. A
    Codex station started with no model named runs on the one its account gives."""
    runtime = s.get("runtime") or "claude_code"
    title = RUNTIME_TITLE.get(runtime, runtime)
    if s.get("model"):
        return f"{title}, {s['model']}"
    return f"{title}, its account's default model" if runtime in RECORDED else title


def _usage_text(s: dict) -> str | None:
    """What a Codex station's current session used (TR-1856: its newest session only, no total across
    sessions), and that a count Codex did not give is unknown, never 0 (TR-1600). The same for a station on
    GitHub Copilot CLI (TR-1885). None for Claude Code, whose use the Usage page shows."""
    name = RECORDED.get(s.get("runtime") or "claude_code")
    if not name:
        return None
    u = s.get("usage") or {}
    if not u.get("replies") or not u.get("tokens"):
        return f"Usage unknown: {name} has given no token counts yet."
    return f"{u['tokens']:,} tokens this session"


# What the team allows, in the words of the team line (as ee/tares_ee/team_home.py's crew_limit says it).
_UP_TO = {"L3-review": "up to merge", "L4-ship": "merging on its own after review and green CI"}
PACE_ON = "Pacing is on. The crew slows down before the plan's limits."
PACE_OFF = "Pacing is off. The crew keeps starting builders whatever the plan has left."


def _autonomy(settings: dict) -> dict:
    """The Autonomy tab's controls (TR-1859), from crew settings already merged: the same controls and
    words as Settings, How it works had. Pacing says only whether it is on: the tab reads no plan."""
    far = _how_far(settings)
    n = settings.get("builders_max")
    n = n if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20 else 3
    release_profile = bool(" ".join(str(settings.get("release_profile") or "").split()))
    if release_profile:
        releases = ("The crew may ship a finished milestone when you say so." if far["releases"]
                    else "The crew does not ship. Merged work waits.")
    else:
        releases = "Releases wait for you." if far["releases"] else "No releases."
    return {"how_far": {"value": far["autonomy"], "releases": far["releases"]},
            "release_profile": release_profile, "releases_text": releases,
            "builders_max": n, "builders_text": f"Up to {_count(n, 'builder')} at once",
            "challenger": bool(settings.get("challenger")), "pace": bool(settings.get("pace")),
            "pace_text": PACE_ON if settings.get("pace") else PACE_OFF}


def _pacing(pace: dict, now) -> str | None:
    """A sentence while the plan's limits press on the crew; null when pacing is off or the plan
    has room."""
    if not (pace or {}).get("on") or not pace.get("level"):
        return None
    causes = []
    for kind, p in (("session", pace.get("session_pct")), ("weekly_all", pace.get("weekly_pct"))):
        if isinstance(p, (int, float)) and not isinstance(p, bool) and p >= factory_mod.PACE_SLOW[kind]:
            causes.append(("the 5-hour window" if kind == "session" else "this week's limit") + f" is at {p:g}%")
    if not causes:
        return None
    do = ("builders finish their step and wait, and no new builder starts" if pace["level"] == 2
          else "no new builder starts")
    until = _resets(_dt(pace.get("until")), now) if pace.get("until") else None
    return f"Pacing: {' and '.join(causes)}, so {do}" + (f" until {until}." if until else ".")


def register(app, h: Deps):
    store = h.store
    fx = h.fx

    def by_project(names: dict, week: list[dict]) -> list[dict]:
        out = []
        for r in week:
            if r.get("project") not in names or r.get("share") is None:
                continue
            if round(r["share"] * 100) < 1:
                continue
            out.append({"name": names[r["project"]], "share_text": f"{round(r['share'] * 100)}%",
                        "cost_text": _cost(r.get("cost_usd")), "_share": r["share"]})
        out.sort(key=lambda x: -x["_share"])
        return [{k: v for k, v in x.items() if k != "_share"} for x in out[:_MAX_BY_PROJECT]]

    def plan_limits(plan: dict | None, now) -> list[dict]:
        """The 5-hour window and the week of a plan as the section says them."""
        out = []
        for x in (plan or {}).get("limits") or []:
            if x["kind"] not in _LIMITS:
                continue
            at = None if x.get("reset") else claude_usage._when(x.get("resets_at"))
            pct = 0 if x.get("reset") else round(x.get("percent") or 0)
            resets = _resets(at, now)
            out.append({"kind": x["kind"], "label": _LIMITS[x["kind"]], "pct": pct, "resets": resets,
                        "resets_at": _iso(at), "text": f"{pct}% used" + (f", resets {resets}" if resets else "")})
        return out

    def plan_of(person: str, crews: list[dict], me, names: dict, hidden, now) -> dict:
        """One person's Claude plan (TR-1857): the limits of their own saved reading, titled with their
        name or "Your", and what their crews spent over 7 days by project, from the hourly totals of
        those crews alone."""
        name = next(((c.get("person") or {}).get("name") for c in crews if (c.get("person") or {}).get("name")), None)
        if me and person == me:
            title = "Your Claude plan"
        else:
            title = f"{name}'s Claude plan" if name else "Claude plan"
        plan = claude_usage.plan_for(store, person)
        week = claude_usage.crews_week(store, [c["id"] for c in crews], now, hidden) or []
        limits, spent = plan_limits(plan, now), by_project(names, week)
        # "no reading" only when there is none at all: a reading with neither the window nor the week
        # (a model's own week from /usage) is a reading, and shows no limit; with no week either, the
        # section says there is nothing to show yet rather than draw an empty card
        empty = NO_READING if plan is None else NOTHING_YET if not limits and not spent else None
        return {"person": person, "title": title, "known": plan is not None, "limits": limits,
                "empty_text": empty, "by_project": spent}

    def viewer(request) -> str | None:
        """Whose crews are "your crews": the caller's person, `local` with auth off and for the system
        credential (its recordings are filed under `local`), none for a key with no person."""
        person = h.current_person(request) if request is not None else None
        if person:
            return person["id"]
        if request is None or h.auth_off() or h.is_system(request):
            return "local"
        return None

    def crew_line(c: dict, me: str | None, now, many: set) -> dict:
        """A crew as its closed line shows it (TR-1856): whose it is, its name and machine, and when it was
        last active, from the crews table alone. `ended` is the crew's own mark (`crews.ended_at`)."""
        person = c.get("person") or {}
        pid = person.get("id") or c.get("person_id")
        seen = c.get("last_seen")
        return {"id": c["id"], "person": {"id": pid, "name": person.get("name") or None},
                "machine": c.get("machine") or "", "name": c.get("name") or "",
                "mine": bool(me) and pid == me, "machine_shown": pid in many,
                "ended": c.get("ended_at") is not None,
                "last_active": f"Last active {heard_ago(seen, now)}" if seen is not None else "Not active yet",
                "last_seen": seen.isoformat() if isinstance(seen, datetime) else None}

    def rules_open(hidden: set) -> int:
        """How many rule proposals the Rules tab lists for the caller (TR-1856): a count by the index on
        (state, created_at) when the caller sees every project, else the tab's own rule over the open
        proposals (readable_offers, TR-1724), which reads their tickets, so the count is that of the list."""
        if not hidden:
            return store.open_rule_count()
        return len(readable_offers(h, store.list_rule_proposals("open"), hidden, store.list_projects()))

    def whose(request, person: str = "", crew: str = "") -> dict:
        """Whose crews the page is about (TR-1856, TR-1859), from `crews` and `people` alone: {me, crews,
        by_person, people, chosen, opened}. `people` is the reader first (when they are a person, even with
        no crew yet), then every other person with a crew, by name; `local` is never listed as another.
        `chosen` is the person asked for when listed, or `all`; else, for a link to one crew (`crew`), that
        crew's person when listed, or `all`; else the reader, or `all` for a reader who is no person (the
        cell's own credential, `local`, on a cell with people; on a cell of one `local` is the reader)."""
        me = viewer(request)
        crews = store.list_crews()
        by_person: dict = {}
        for c in crews:
            by_person.setdefault(c.get("person_id"), []).append(c)
        people = []
        if me:
            people.append({"id": me, "name": None, "crews": len(by_person.get(me, [])), "you": True})
        # every other person with a crew, by name; the cell's own `local` is never listed as another
        others = [{"id": pid, "name": (cs[0].get("person") or {}).get("name") or None, "crews": len(cs),
                   "you": False} for pid, cs in by_person.items() if pid not in (me, "local", None)]
        people += sorted(others, key=lambda x: (str(x["name"] or "~").lower(), str(x["id"])))
        asked = (person or "").strip()
        listed = {x["id"] for x in people}
        opened = next((c for c in crews if c["id"] == (crew or "").strip()), None)
        if asked == "all" or (asked and asked in listed):
            chosen = asked
        elif opened is not None:
            # a link to one crew (Home's "Open in Crew"): its person's crews, else every crew when that
            # person is not listed (the cell's own `local`, for anyone else)
            chosen = opened["person_id"] if opened["person_id"] in listed else "all"
        elif me == "local" and not store.only_local_person():
            # the cell's own credential on a cell with people is no person: every crew (TR-1859)
            chosen = "all"
        else:
            chosen = me or "all"
        return {"me": me, "crews": crews, "by_person": by_person, "people": people, "chosen": chosen,
                "opened": opened}

    def build(request, person: str = "", crew: str = "") -> dict:
        """The Crew tab (TR-1856): the chosen person's crew lines, and that person's Claude plan (TR-1857).
        It reads `crews` and `people`, the person's one saved plan reading and their crews' hourly totals
        of the last 7 days, never a session of a crew line, and nothing of the standup (TR-1858)."""
        now = now_utc()
        fx_ = for_caller(fx, request)
        w = whose(request, person, crew)
        me, crews, by_person, chosen, opened = w["me"], w["crews"], w["by_person"], w["chosen"], w["opened"]
        picked = crews if chosen == "all" else by_person.get(chosen, [])
        many = {pid for pid, cs in by_person.items() if len(cs) > 1}
        lines = [crew_line(c, me, now, many) for c in picked]
        # the running crews, then the ended ones, each newest activity first
        lines.sort(key=lambda c: (c["ended"], -(datetime.fromisoformat(c["last_seen"]).timestamp()
                                                 if c["last_seen"] else float("-inf")), c["id"]))
        hidden = h.hidden_ids()
        # whose plan: the chosen person's, or under All crews the one person they all belong to (TR-1857);
        # none for crews of more than one person, and none for a person with no crew
        owners = {c.get("person_id") for c in picked}
        person = next(iter(owners)) if picked and len(owners) == 1 else None
        plan = pacing = None
        if person is not None:
            names = {p["id"]: p["name"] for p in store.list_projects(kind="software_factory", exclude_ids=hidden)}
            plan = plan_of(person, picked, me, names, hidden, now)
            pacing = _pacing(fx_.pace() if me and person == me else fx_.pace_of(person), now)
        elif me and any(c.get("person_id") == me for c in picked):
            # All crews of more than one person: no plan, but the caller's own crews among them still say
            # when the caller's plan paces them
            pacing = _pacing(fx_.pace(), now)
        shown = {c["id"] for c in lines}
        return {"person": chosen, "mine": bool(me) and chosen == me, "crews_total": len(crews), "crews": lines,
                "open_crew": opened["id"] if opened is not None and opened["id"] in shown else None,
                "rules_open": rules_open(hidden),
                "pacing": pacing, "plan": plan,
                "now": now.isoformat()}

    def build_people(request, person: str = "", crew: str = "") -> dict:
        """The person dropdown above the Crew page's tabs (TR-1859): whose crews, from `crews` and `people`."""
        w = whose(request, person, crew)
        return {"person": w["chosen"], "people": w["people"], "crews_total": len(w["crews"]),
                "now": now_utc().isoformat()}

    def build_autonomy(request, person: str = "", crew: str = "") -> dict:
        """The Autonomy tab (TR-1859): the crew settings of the person the dropdown chose (by its own rule,
        `whose`), or the team's ceiling for every crew. It reads the crews and people the dropdown reads and
        the settings (the cell's default and that person's own); no session and no plan."""
        now = now_utc()
        w = whose(request, person, crew)
        me, chosen = w["me"], w["chosen"]
        named = {x["id"]: x["name"] for x in w["people"]}
        if chosen == "all" or (chosen == "local" and not store.only_local_person()):
            # every crew, or the cell's own credential on a cell with people: its settings are the team's
            kind = "team"
        elif chosen == me:
            kind = "mine"
        else:
            kind = "person"
        team = stored_crew_setting(store, CREW_SETTING)
        # an unset team autonomy is no limit (TR-1859 review): no team line, nothing locked, no choice picked
        up_to = _UP_TO.get(team.get("autonomy"))
        locked = {"merge_on_its_own": None, "second_check_off": None}
        if kind == "team":
            settings = crew_settings(store, None)
            can_change = h.is_admin(request)
            out = {"title": "The team's ceiling",
                   "lead": ("Every person's crews start from these settings. Who merges and the second check "
                            "are the most any crew may do: a person can choose stricter, never looser. The "
                            "rest is a default each person can change for their own crews."),
                   "team_line": None, "read_only": None if can_change else "Only an admin can change these."}
        elif kind == "person":
            name = named.get(chosen)
            settings = crew_settings(store, {"id": chosen})
            can_change = False
            team_line = f"The team allows {up_to}. Theirs can be stricter, not looser." if up_to else None
            out = ({"title": f"{name}'s autonomy", "lead": f"These apply to all of {name}'s crews.",
                    "team_line": team_line, "read_only": f"Only {name} can change these."} if name else
                   {"title": "Their autonomy", "lead": "These apply to all their crews.",
                    "team_line": team_line, "read_only": "Only they can change these."})
        else:
            settings = for_caller(fx, request).settings()
            if me == "local":
                # the cell's own person on a cell of one changes the cell's default (writes_default in
                # factory_api.py): there is no team above it
                can_change = cell_wide(h.is_system(request), h.current_person(request), lambda: h.is_admin(request))
            else:
                scopes = getattr(request.state, "scopes", None)
                can_change = scopes is None or bool({"ingest", "admin"} & set(scopes))
                # what the team's ceiling holds the person to: those choices are off, and say why
                if team.get("autonomy") == "L3-review":
                    locked["merge_on_its_own"] = "The team requires you to approve each merge."
                if team.get("challenger"):
                    locked["second_check_off"] = "The team requires the second check."
            out = {"title": "Your autonomy", "lead": "These apply to all your crews.",
                   "team_line": (None if me == "local" or not up_to
                                 else f"The team allows {up_to}. Yours can be stricter, not looser."),
                   "read_only": None if can_change else "Your key can look but not change these."}
        controls = _autonomy(settings)
        if kind == "team" and team.get("autonomy") not in factory_mod.AUTONOMY:
            # the team set no autonomy: none of the two is its choice yet, and picking one saves it
            controls["how_far"]["value"] = None
        # A Codex crew has no second check (TR-1853): the row says so, and the team's value can hold the reader
        # to it, as Settings, How it works said
        try:
            runtime = resolve.effective("runtime", None, store=store).integration or "claude_code"
        except Exception:   # noqa: BLE001 - a factory with no runtime choice runs on Claude Code
            runtime = "claude_code"
        required = False
        if kind == "mine":
            caller_ = h.current_person(request)
            own = bool(caller_ and caller_.get("id") and caller_.get("id") != "local")
            required = "challenger" in team_requires(store, caller_, own and h.is_system(request))
        controls.update(runtime=runtime, challenger_required=required,
                        challenger_note=challenger_note(runtime, controls["challenger"], required))
        return {"person": chosen, "whose": kind, **out, "can_change": can_change, "locked": locked,
                **controls, "now": now.isoformat()}

    def all_quiet(every: list[dict]) -> bool:
        """Every station of the crew that has not ended is quiet, and one is (TR-1856): read from all of
        its stations, those hidden from the caller and the helpers included, as "Mark crew as ended"
        ends them all."""
        live = [x for x in every if x["state"] != "ended"]
        return bool(live) and all(x["state"] == "quiet" for x in live)

    def quiet_words(text: str, s: dict) -> str:
        """A quiet member says what it was last doing (TR-1856): "Not heard from in 1 week, last seen
        working", from the state its session last reported."""
        last = s.get("stored_state")
        return f"{text}, last seen {last}" if last in ("working", "idle", "waiting") else text

    def build_crew(request, crew: dict) -> dict:
        """One opened crew (TR-1856): its orchestrator, reviewer, releaser and the builders on it now,
        each from its station's newest session, and what each builder works on from the tickets its crew
        and session hold."""
        now = now_utc()
        fx_ = for_caller(fx, request)
        hidden = h.hidden_ids()
        read = fx.crew_stations(crew)
        stations = read["rows"]
        settings = fx_.settings()
        projects = {p["id"]: p for p in store.list_projects(kind="software_factory", exclude_ids=hidden)}
        by_name = {s["name"]: s for s in stations}
        shown = [s for s in stations if s.get("role") in _SHOWN_ROLES
                 and not (s["role"] == "builder" and s["state"] == "ended")]   # no finished builder
        # what the builders work on: the open tickets this crew holds in their current sessions
        builders = {s["session"]: s["name"] for s in shown if s["role"] == "builder" and s.get("session")}
        by_holder: dict[str, list[dict]] = {}
        for t in store.tickets_held_in(crew["id"], list(builders)):
            name = builders.get(t["holder_session"])
            if name and t["holder"] == name and t["project"] in projects:
                by_holder.setdefault(name, []).append(t)
        # the caller's own open desk (factory_owners), never another person's questions
        open_desk = store.list_desk("open", None)
        desk_open = len(fx_.own_desk(request, [d for d in open_desk if d.get("project") not in hidden]))
        me = viewer(request)
        team = not store.only_local_person() and not h.is_system(request)
        owner = (crew.get("person") or {}).get("id") or crew.get("person_id")
        person = h.current_person(request) if request is not None else None
        may_end = h.is_system(request) or (bool(person) and (owner == person["id"] or h.is_admin(request)))

        def member(s: dict) -> dict:
            m = crew_member(s, by_holder, desk_open, now, by_name)
            person = s.get("person") or {}
            if team and m["state"] == "waiting" and person.get("id") and person["id"] != me:
                # another person's crew waits for them, not for the caller
                m = {**m, "state_text": f"Waiting for {person.get('name') or 'its person'}"}
            doing, ended = m["doing"], s["state"] == "ended"
            reason = str(s.get("state_reason") or "")
            stopped = ended and reason.startswith(STOPPED)
            if stopped:   # not its work done: the crew stopped it, and says why (its guard, a turn not compared)
                doing = "Stopped by the crew: " + reason[len(STOPPED):]
            elif ended:
                doing = "Finished its work."
            elif s["role"] == "builder" and s["state"] == "idle":
                held = next((t for t in by_holder.get(s["name"], [])
                             if t.get("stage") in ("review", "changes")), None)
                if held:
                    doing = (f"Waiting for the review of {held['title']}" if held["stage"] == "review"
                             else f"Changes asked on {held['title']}")
            quiet = m["state"] == "not heard"
            return {"station": m["station"], "crew": s.get("crew_id"), "role_label": m["role_label"],
                    "state": "waiting for you" if m["state"] == "waiting" else m["state"],
                    "state_text": quiet_words(m["state_text"], s) if quiet else m["state_text"],
                    "doing": doing, "heard": m["heard"] or None,
                    "memory_pct": None if ended else m["memory_pct"],
                    "memory_text": None if ended else m["memory_text"], "helpers": m["helpers"],
                    "runtime": s.get("runtime") or "claude_code", "runtime_text": _runtime_text(s),
                    "usage_text": _usage_text(s), "stopped": stopped, "can_end": quiet and may_end,
                    "ticket": (None if ended or s["role"] != "builder"
                               else _held_ticket(by_holder.get(s["name"], [])))}

        def first(role: str):
            s = next((x for x in shown if x["role"] == role), None)
            return member(s) if s else None

        groups: dict = {}
        for s in sorted((x for x in shown if x["role"] == "builder"), key=lambda x: x["name"]):
            pid = s.get("project")
            p = projects.get(pid)
            key = pid if p is not None else None
            groups.setdefault(key, {"project": {"id": p["id"], "name": p["name"], "icon": p.get("icon")}
                                    if p else _NO_PROJECT, "members": []})["members"].append(member(s))
        groups_list = sorted(groups.values(), key=lambda g: (g["project"]["id"] is None,
                                                             str(g["project"]["name"]).lower()))
        orch = next((s for s in shown if s["role"] == "orchestrator"), None)
        if orch is None:
            summary = "Not started"
        elif orch["state"] == "ended":
            summary = "Not running"
        else:
            silent = _minutes(orch.get("last_at"), now)
            heard = heard_ago(orch.get("last_at"), now)
            if orch["state"] == "quiet" or (silent is not None and silent > _STALE_MINUTES):
                summary = quiet_words("Not heard from in " + plain_wait(silent) if silent else "Not heard from", orch)
            elif orch["state"] == "working":
                summary = f"Working, last heard {heard}" if heard else "Working"
            else:
                summary = f"Running, last heard {heard}" if heard else "Running"
        releaser = None if settings.get("releaser") is False else first("releaser")
        quiet = all_quiet(read["all"])
        return {"id": crew["id"], "ended": crew.get("ended_at") is not None, "summary": summary,
                "talk_to": first("orchestrator"), "reviewer": first("reviewer"), "releaser": releaser,
                "builders": groups_list, "all_quiet": quiet, "can_end": quiet and may_end,
                "now": now.isoformat()}

    def build_rules(request) -> dict:
        """The Rules tab (TR-1856): the open rule proposals, read by their state, and where an accepted
        rule goes. It reads no crew and no session."""
        now = now_utc()
        hidden = h.hidden_ids()
        projects = store.list_projects()
        all_names = {p["id"]: p["name"] for p in projects}
        proposals = []
        for r in readable_offers(h, store.list_rule_proposals("open"), hidden, projects):
            tickets = [str(t) for t in r.get("tickets") or []]
            one = r.get("scope") == "project"
            where = f"For {all_names.get(r.get('project'), 'its project')}" if one else "For every project"
            proposals.append({"id": r["id"], "text": r["text"], "from": "the reviewer",
                              "when": ago(r["created_at"], now), "for": where, "tickets": tickets,
                              "project": ({"id": r["project"], "name": all_names[r["project"]]}
                                          if one and r.get("project") in all_names else None)})
        agents = h.global_ids(False).get("agents")
        return {"rule_proposals": proposals, "rules_href": f"/docs?doc={agents}" if agents else "/docs",
                "now": now.isoformat()}

    def grants_view_of(request, person: str, crew: str = "") -> tuple[str, str | None, bool]:
        """Whose grants the Grants tab shows (TR-1860): the person the dropdown chose, by its own rule
        (`whose`, as the Crew and Autonomy tabs choose: `?person=`, a link to one crew `?crew=`, the
        reader), as (`chosen`, the person whose personal grants are listed or None, `editable`). `all`
        (every crew, and the cell's own credential on a cell with people) is the team's and the projects'
        grants, read only but for an admin; another person's view adds their personal grants, read
        only; the reader's own adds theirs, and they add and revoke as POST /api/grants and its revoke
        allow. A key that may only read (no write or admin scope) changes nothing anywhere: those
        routes refuse it."""
        w = whose(request, person, crew)
        me, chosen = w["me"], w["chosen"]
        scopes = getattr(request.state, "scopes", None)
        writes = scopes is None or bool({"ingest", "admin"} & set(scopes))
        if chosen == "all" or (chosen == "local" and not store.only_local_person()):
            return "all", None, writes and h.is_admin(request)
        if chosen == me:
            return me, me, writes
        return chosen, chosen, False

    def grant_line(g: dict, out: dict, names: dict, leads: dict, me_pid, admin: bool, editable: bool,
                   whose: str, questions: dict, now) -> dict:
        """One grant as the tab shows it: its words, where it holds, when it was given or who it waits
        for, the question it answered, and whether the caller may revoke it here."""
        if g["kind"] == "team":
            where = "For every project"
        elif g["kind"] == "project":
            where = f"In {names.get(g['project']) or 'a project'}"
        else:
            where = f"Only on {whose} machine" + (f", in {names[g['project']]}" if g.get("project") in names else "")
        if g["state"] == "waiting":
            who = ", ".join(w.get("name") or w.get("id") or "" for w in out.get("waiting_for") or [])
            state_text = f"waiting for {who}" if who else "waiting, not in effect"
        else:
            when = g.get("given_at")
            state_text = ("given " + ("today" if when.date() >= now.date() else ago(when, now))) if when else ""
        may = admin or bool(me_pid and me_pid in (g["given_by"], g["holder_person_id"])) or (
            g["kind"] == "project" and bool(me_pid) and leads.get(g["project"]) == me_pid)
        line = {"id": g["id"], "text": g["words"], "kind": g["kind"], "project": names.get(g["project"]),
                "scope_text": where, "given": g["given_at"].date().isoformat() if g.get("given_at") else None,
                "state": g["state"], "state_text": state_text,
                "can_revoke": editable and may}
        a = _DESK_ANSWER.match(g["words"].strip())
        if a and questions.get(a.group(1)):
            line["question"] = questions[a.group(1)]
        return line

    def build_grants(request, person: str = "", before: str = "", crew: str = "") -> dict:
        """The Grants tab (TR-1860): one page of the grants in effect and waiting, newest first, and
        how many there are, in one statement of the grants table; then the questions of only the
        grants on the page that answer a desk label. No read per project, of every decision or of
        a crew or session."""
        now = now_utc()
        chosen, holder, editable = grants_view_of(request, person, crew)
        hidden = h.hidden_ids()
        cursor = None
        if before:
            try:
                at, n = before.rsplit("|", 1)
                cursor = (datetime.fromisoformat(at.replace("Z", "+00:00")), int(n))
            except ValueError:
                h.err(ValueError("before is the next_before of the page before"))
        rows, total = store.grants_page(holder, hidden, GRANTS_PAGE, cursor)
        # a grant still waiting with nobody left to wait for takes effect, as GET /api/grants settles it
        team, c = team_mod.get(), h.team_reader()
        rows = [team.settle_grant(c, g, request) if g["state"] == "waiting" else g for g in rows]
        projects = store.list_projects()
        names = {p["id"]: p["name"] for p in projects}
        leads = {p["id"]: p.get("lead_person_id") for p in projects}
        labels = [m.group(1)[1:] for m in (_DESK_ANSWER.match(g["words"].strip()) for g in rows) if m]
        questions = store.desk_questions(labels, hidden) if labels else {}
        outs = {o["id"]: o for o in h.team_reader().grants_view(rows)} if rows else {}
        mine = h.current_person(request)
        me_pid = mine["id"] if mine else None
        admin = h.is_admin(request)
        refs = store._person_refs([holder]) if holder else {}
        if chosen == "all":
            title, whose = "What the team allowed", "its holder's"
        elif holder == viewer(request):   # the reader's own, whether or not their key may change them
            title, whose = "What you allowed", "your"
        else:
            name = (refs.get(holder) or {}).get("name") or "this person"
            title, whose = f"What {name} allowed", f"{name}'s"
        lines = [grant_line(g, outs.get(g["id"], {}), names, leads, me_pid, admin, editable, whose, questions, now)
                 for g in rows]
        last = rows[-1] if rows and len(rows) == GRANTS_PAGE else None
        # "Add a grant" makes a grant for every project, which only an admin gives (as on Settings before)
        return {"person": chosen, "title": title, "editable": editable,
                "can_add": editable and admin, "grants": lines, "total": total,
                "next_before": (f"{(last.get('given_at') or GRANT_NO_DAY).isoformat()}|{last['id'][1:]}"
                                if last is not None else None),
                "now": now.isoformat()}

    @app.get("/api/factory/crew")
    @reads.route(reads.OPEN)
    def get_crew_page(request: Request, person: str = "", crew: str = ""):
        """The Crew tab of the Crew page (TR-1856). `person` is whose crews `crews` holds, as GET
        /api/factory/crew/people chooses it: the one asked (`?person=<id>`, or `all` for every crew),
        else the caller's when they are a person, even with no crew yet (TR-1859), else `all`; `mine` is
        true when that is the caller's own. `crews_total` counts every crew on the cell. Each crew line is {id, person {id, name}, machine,
        name, mine, machine_shown, ended, last_active, last_seen}, from the crews table alone: the running
        ones first, then those whose stations all ended (`ended`), each newest activity first.
        `last_active` is "Last active 3 hours ago"; `machine_shown` is true when that person has more than
        one crew. A line reads no station, so a crew whose stations all worked only in projects the caller
        cannot see keeps its line (name, person, machine, last active, never a project); opened, it shows
        only the members the caller may see. What a crew's members do is read when it is opened: GET /api/factory/crew/{crew_id}.
        `rules_open` counts the open rule proposals (the Rules tab's own read is GET
        /api/factory/crew/rules). `plan` is the Claude plan of the person whose crews are shown (TR-1857):
        {person, title ("Your Claude plan", "Kim's Claude plan"), known, limits (the 5-hour window and the
        week from that person's newest reading, each {kind, label, pct, resets, resets_at, text}),
        empty_text ("No Claude plan reading from this crew yet." while there is none, "Nothing to show from
        this crew's plan yet." for a reading with no limit shown and no week, else null),
        by_project (what that person's crews spent over 7 days, the largest first, each {name,
        share_text, cost_text})}; null under All crews when the crews belong to more than one person,
        and for a person with no crew. `pacing` is a sentence while that person's plan presses on
        their crews under their settings, else null; under All crews of more than one person it is the
        caller's own, when the caller has crews among them.
        The standup is the Standup tab's (GET /api/factory/crew/standup): nothing of it is read here.
        `crew=<id>` (a link to one crew, such as Home's "Open in Crew") chooses that crew's person when
        `person` names none, every crew when that person is not listed, and gives the crew back as
        `open_crew`, for the page to open; else `open_crew` is null. Read afresh on every call (TR-1828)."""
        return build(request, person, crew)

    @app.get("/api/factory/crew/rules")
    @reads.route(reads.OPEN)
    def get_crew_rules(request: Request):
        """The Rules tab of the Crew page (TR-1856): `rule_proposals`, the open ones oldest first, each
        {id, text, from, when, for, tickets, project ({id, name} for a rule of one project, else null)}, and
        `rules_href`, the shared rules (AGENTS.md) on Docs and memory, where an accepted rule for every
        project is added; one for a project goes to that project's AGENTS.md. Reads no crew or session."""
        return build_rules(request)

    @app.get("/api/factory/crew/people")
    @reads.route(reads.OPEN)
    def get_crew_people(request: Request, person: str = "", crew: str = ""):
        """The person dropdown above the Crew page's tabs (TR-1859), which the Crew, Autonomy and Grants
        tabs follow. `people` is whose crews the page can show: the caller first ({id, name null, crews,
        you true}) when the caller is a person (`local` with auth off or for the cell's own credential),
        even with no crew yet, then every other person with a crew by name ({id, name, crews, you
        false}); `local` is never listed as another person. `person` is the one chosen: the one asked
        (`?person=<id>` when listed, or `all`), else the caller, else `all` for a caller who is no person.
        `crew=<id>` (a link to one crew) chooses that crew's person when `person` names none, as GET
        /api/factory/crew does. `crews_total` counts every crew on the cell. Reads `crews` and `people` only."""
        return build_people(request, person, crew)

    @app.get("/api/factory/crew/autonomy")
    @reads.route(reads.OPEN)
    def get_crew_autonomy(request: Request, person: str = "", crew: str = ""):
        """The Autonomy tab of the Crew page (TR-1859), for the person the dropdown chooses (`person` and
        `crew` as GET /api/factory/crew/people takes them, by the same rule). `whose` is `mine` (the caller's
        own settings, for all their crews, changed with PUT /api/crew/settings), `person` (another
        person's, read only) or `team` (All crews, a caller who is no person, or the cell's own credential
        on a cell with people: the team's ceiling, the cell's default every person is held to, changed by
        an admin with PUT /api/crew/settings/team). `person` is the id shown, or `all`. `title`, `lead`,
        `team_line` (null for the team, for the cell's own person on a cell of one, whose settings are the
        team's, and while the team set no autonomy, which is no limit) and `read_only` (why the controls are off, or null) are sentences; `can_change` says
        whether the caller may save. `locked` says which of the caller's own choices the team's ceiling
        forbids, each a sentence or null: `merge_on_its_own` (the team has each merge approved) and
        `second_check_off` (the team requires the second check). The controls: `how_far` {value,
        releases} (on the team's view `value` is null while the team set no autonomy: neither is picked), `release_profile`, `releases_text`, `builders_max`, `builders_text`, `challenger`,
        `pace`, `pace_text`, and for the Second check row on a factory whose crews start on Codex (TR-1853)
        `runtime`, `challenger_required` (the team's value holds the caller to it) and `challenger_note` (what
        it being on means there, or null). Reads the crews and people (the dropdown's rule), the settings and
        the factory's runtime choice; never a session or the plan."""
        return build_autonomy(request, person, crew)

    @app.get("/api/factory/crew/grants")
    @reads.route(reads.OPEN)
    def get_crew_grants(request: Request, person: str = "", before: str = "", crew: str = ""):
        """The Grants tab of the Crew page (TR-1860): what the crew may do without asking again.
        `person` (and `crew`, a link to one crew) follows the person dropdown, chosen as GET
        /api/factory/crew/people chooses it: the caller's own (the default whenever the caller is a
        person) lists the team's grants, every project's the caller can see and the caller's personal
        ones, and the caller adds and revokes as POST /api/grants and POST /api/grants/{gid}/revoke
        allow; another person's id adds that person's personal grants instead, read only; `all` lists
        the team's and the projects' grants, which only an admin changes there. The response is
        {person, title, editable, can_add, grants, total, next_before}: `grants` is one page of 50,
        newest first, each {id, text, kind, project, scope_text ("For every project", "In <project>",
        "Only on your machine"), given, state (active or waiting), state_text ("given 3 days ago",
        "waiting for <name>"), question (when the words only answer a desk question), can_revoke};
        `total` counts them all; `next_before` is passed as `before` for the next page, null on the
        last. A private project the caller cannot see shows none of its grants. Reads the crews and
        people the dropdown reads, and no session."""
        return build_grants(request, person, before, crew)

    def send_line(r: dict) -> dict:
        """One standup that went out, as the Standup tab lists it."""
        if r.get("trigger") == "now":
            how = f"Send one now, by {r['person_name']}" if r.get("person_name") else "Send one now"
        else:
            how = "The morning timer"
        where = []
        if r.get("slack_channel"):
            where.append(f"Slack, channel {r['slack_channel']}")
        emails = [e.get("email") for e in r.get("email_to") or [] if e.get("email")]
        if emails:
            where.append("Email to " + ", ".join(emails))
        failed = [morning_mod.failure_words(f) for f in r.get("failures") or []]
        if r.get("reason"):
            failed.insert(0, r["reason"])
        at = r.get("sent_at")
        return {"id": r["id"], "sent_at": at.isoformat() if isinstance(at, datetime) else None,
                "started_by": "now" if r.get("trigger") == "now" else "timer",
                "how": how, "where": where or ["Nowhere"], "failed": failed,
                "ok": bool(morning_mod.sent_to(r)) and not r.get("reason"), "text": r.get("text")}

    def build_sends(before: str = "") -> dict:
        """One page of the standups sent, newest first, from one statement on `standup_sends`."""
        after = None
        if before:
            at, _, rid = before.partition("|")
            try:
                when = datetime.fromisoformat(at[:-1] + "+00:00" if at.endswith("Z") else at)
            except ValueError:
                raise HTTPException(400, "before is not a place in the list") from None
            after = (when if when.tzinfo else when.replace(tzinfo=timezone.utc), rid)
        rows = store.standup_sends(before=after, limit=SENDS_PAGE + 1)
        more, rows = len(rows) > SENDS_PAGE, rows[:SENDS_PAGE]
        last = rows[-1] if rows else None
        return {"sends": [send_line(r) for r in rows],
                # UTC with Z: a "+" in an address that is not encoded reads as a space
                "next_before": (f"{last['sent_at'].astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')}|{last['id']}"
                                if more and last else None)}

    @app.get("/api/factory/crew/standup")
    def get_crew_standup(request: Request):
        """The Standup tab of the Crew page (TR-1858), an admin's (403 for anyone else): the morning
        status as Settings had it. `morning` is {enabled, to_slack, to_email, channel, recipients,
        time, timezone, email_available, last_result}, `last_result` the newest standup sent ("Last
        sent Monday 09:00 to Slack and 2 people.", in the time zone saved now) or ""; `slack_connected`
        says whether Slack can be picked. Saved with PUT /api/factory/settings/morning and sent with
        POST /api/factory/settings/morning/send. Reads the setting and the newest row of
        `standup_sends`; no ticket, project or history."""
        h.require_admin(request)
        return {"morning": h.morning.page(), "slack_connected": bool(h.morning.slack_connected())}

    @app.get("/api/factory/crew/standup/sends")
    def get_crew_standup_sends(request: Request, before: str = ""):
        """Every standup that went out (TR-1858), an admin's (403 for anyone else): `sends` is a page
        of 20, newest first by when it went, each {id, sent_at, started_by (timer or now), how ("The
        morning timer", "Send one now, by Alex"), where (["Slack, channel C1", "Email to a@x.com"]),
        failed (each destination that failed, with its error line, or why the report could not be
        put together), ok (it reached at least one place), text (the markdown that went out, null
        when the report could not be put together)}. `next_before` is passed as `before` for the
        next page, null on the last. One statement on `standup_sends` (with the name of who pressed
        Send one now); nothing else is read and no report is built again."""
        h.require_admin(request)
        return build_sends(before)

    @app.get("/api/factory/crew/{crew_id}")
    @reads.route(reads.OPEN)
    def get_crew_members(request: Request, crew_id: str):
        """One crew, opened on the Crew page (TR-1856): `talk_to`, `reviewer` and `releaser` are a member
        or null (not started, or no releaser by choice); `builders` are the builders on the crew now,
        grouped by project, helpers counted under the builder that started them. No finished builder is
        read or shown. A member is {station, crew, role_label, state (working, idle, waiting for you, not
        heard, ended), state_text, doing, heard, memory_pct, memory_text, helpers, runtime, runtime_text,
        usage_text, stopped, can_end}; a quiet member's `state_text` says what it was last doing ("Not
        heard from in 1 week, last seen working") and `can_end` is true when the caller may mark it ended
        (the crew's own person or an admin). `summary` says whether the crew runs; `all_quiet` is true
        when every station of the crew that has not ended is quiet, those hidden from the caller and the
        helpers included, and `can_end` when the caller may then mark the crew ended (POST
        /api/factory/crew/{crew_id}/end). Each station is read from its newest session alone, one row per
        station name. 404 for a crew the cell does not have."""
        crew = store.get_crew(crew_id)
        if crew is None:
            raise HTTPException(404, "no such crew")
        return build_crew(request, crew)

    @app.post("/api/factory/crew/{crew_id}/end")
    def end_crew(request: Request, crew_id: str):
        """"Mark crew as ended" (TR-1856): every station of the crew whose newest session has not ended
        has it marked ended, the stations hidden from the caller and the helpers included, so the crew
        moves under the ended crews at once. Only while every one of them is quiet (409 otherwise: a
        station still runs; 404 for a crew with no station); a crew whose stations have all ended already
        gets its mark. Only for the crew's own person or an admin (the system credential too); a key with
        no person is refused. A session that is still alive turns its row back with its next line.
        Answers the opened crew, as GET /api/factory/crew/{crew_id} does."""
        why = factory_mod.may(caller(request), "end_station")   # the role check POST /api/crew/{name}/end runs
        if why:
            raise HTTPException(403, why)
        crew = store.get_crew(crew_id)
        if crew is None:
            raise HTTPException(404, "no such crew")
        fx.may_end(request, crew, "this crew belongs to another person: only its owner or an admin marks it ended")
        every = fx.crew_stations(crew, whole=True)["all"]
        if not every:
            raise HTTPException(404, "this crew has no stations")
        if all(x["state"] == "ended" for x in every):
            # nothing runs, yet the crew has no mark (it ended before the mark existed, or a race): the
            # ended rule marks it now
            if crew.get("ended_at") is None:
                store.settle_crew(crew_id, now_utc())
                factory_home.clear_cache()
            return build_crew(request, store.get_crew(crew_id) or crew)
        if not all_quiet(every):
            raise HTTPException(409, "a station of this crew is still running: only a crew whose stations "
                                     "are all quiet is marked ended")
        at = now_utc()
        for x in every:
            if x["state"] != "ended" and x["session"]:
                store.set_session_state(x["session"], "ended", "marked ended", at, force=True)
        factory_home.clear_cache()   # Home shows it ended on the next read
        crew = store.get_crew(crew_id) or crew
        return build_crew(request, crew)

    @app.get("/api/factory/crew/{crew_id}/{station}/sessions")
    def get_station_sessions(request: Request, crew_id: str, station: str, limit: int = 50,
                             before: str = ""):
        """The sessions that played one station before its current one (TR-1500), newest first, for
        the page that opens a member's earlier sessions. `crew_id` is the member's `crew` (a crew's
        id; `-` for a station with no crew) and `station` its name. `limit` is 1 to 200 (default
        50); `before` is a time from a page's `next_before`, to read the page after it. The
        response is
        {station, crew_id, earlier_count, projects, sessions, next_before}: `earlier_count` is
        every earlier session the station has, `projects` the ids of the projects the caller may see
        it worked in (every session of the station, this page or not), `sessions` this page, each {session, started_at, last_at, lines, state
        ("replaced"), projects}, and `next_before` the time to pass as `before` for the next page,
        null on the last. A page never splits sessions that share one time, so it can hold more
        than `limit`. The station's current session is not listed; it is on the row GET
        /api/factory/crew gives. A project the caller cannot see is left out of `projects` and
        `sessions[].projects`; a station that only worked in such projects, or does not exist,
        answers 404. A session that worked in such a project is not counted or listed, also one
        that worked in other projects too, unless the station is in the caller's own crew
        (TR-1704). Same auth as GET /api/factory/crew."""
        if not 1 <= limit <= 200:
            h.err(ValueError("limit is 1 to 200"))
        at = None
        if before:
            try:
                at = datetime.fromisoformat(before.replace("Z", "+00:00"))
            except ValueError:
                h.err(ValueError("before is a time from a page's next_before"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
        hidden = h.hidden_ids()
        own = own_crew_ids(h, store.list_crews()) if hidden else set()
        res = store.station_earlier(h.cc_source(), None if crew_id == "-" else crew_id, station,
                                    limit, at, hidden=hidden, own=own)
        if res is None or (res["projects"] and set(res["projects"]) <= hidden):
            raise HTTPException(404, "no such station")
        by = store.projects_by_session([s["session"] for s in res["sessions"]])
        return {"station": station, "crew_id": None if crew_id == "-" else crew_id,
                "earlier_count": res["earlier_count"],
                "projects": [u for u in res["projects"] if u not in hidden],
                "sessions": [{"session": s["session"], "started_at": s["started_at"],
                              "last_at": s["last_at"], "lines": s["lines"], "state": "replaced",
                              "projects": [u for u in by.get(s["session"], []) if u not in hidden]}
                             for s in res["sessions"]],
                "next_before": res["next_before"]}
