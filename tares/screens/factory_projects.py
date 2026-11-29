"""The factory Projects list (TR-733, TR-1831): GET /api/factory/projects.

Every software-factory project is one row. A project the cell made for another kind of use (the
Default, or one made before project kinds) is left out. A row says only what the project's own rows
hold: its status (Draft, Open, Later or Done, from `projects.status`), its repos from the hand-over,
when it last moved (or, once closed, when it was closed), who leads it and who is on it, and its
tickets counted in one grouped statement. Nothing on it is worked out from the waiting list, the
crew's stations or the tickets' rows, so the route makes the same statements however many projects
and tickets the cell has.

The page filters by state in the browser, so the answer carries all the rows and the count of each
state. A private project the caller is not on has no row: one line under the open projects says how
many there are and who leads them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import Request

from ..envelope import now_utc
from .. import status_words
from ..factory_home import _count, _dt, plain_ago
from ..factory_waiting import _and
from ..deps import Deps

STATES = ("draft", "open", "later", "done")
# the order of the list: being specced first, then open, kept for later and finished last
ORDER = {s: i for i, s in enumerate(STATES)}
LABEL = {"draft": status_words.PROJECT_DRAFT, "open": "", "later": status_words.PROJECT_LATER,
         "done": status_words.PROJECT_DONE}
_EPOCH = datetime.fromtimestamp(0, timezone.utc)


def plain_date(ts, now) -> str:
    """"20 Oct", and the year after it for a day in another year; "" without a time. The day is the
    UTC day: a time can come back in the machine's own zone."""
    t, n = _dt(ts), _dt(now)
    if t is None:
        return ""
    t = t.astimezone(timezone.utc)
    day = f"{t.day} {t.strftime('%b')}"
    return day if n is None or t.year == n.astimezone(timezone.utc).year else f"{day} {t.year}"


def state_of(p: dict) -> str:
    """The project's own status as the list groups it: draft, open, later or done."""
    s = p.get("status")
    return s if s in ("draft", "later", "done") else "open"


def when_of(p: dict, last_ticket_at, handover: dict | None) -> datetime | None:
    """The time the list shows and sorts by: for a finished project when it was closed (the
    hand-over's finish, else the project's own update; a ticket touched after the close does not
    move it), for any other the newer of the project's own update and its newest ticket change."""
    if state_of(p) == "done":
        return _dt(((handover or {}).get("finished") or {}).get("at")) or _dt(p.get("updated_at"))
    stamps = [t for t in (_dt(p.get("updated_at")), _dt(last_ticket_at)) if t]
    return max(stamps) if stamps else None


def order_key(p: dict, at: datetime | None) -> tuple:
    """Draft, Open, Later, Done; newest first within each."""
    return ORDER[state_of(p)], -(at or _EPOCH).timestamp()


def hidden_summary(store, hidden) -> str | None:
    """"2 private projects you are not on, led by Lee and Kiran": the open private projects the
    caller cannot see, from their status and lead alone. None when there are none."""
    stubs = store.list_projects(ids=hidden, kind="software_factory", status_not_in=("done", "later")) \
        if hidden else []
    if not stubs:
        return None
    names = {x["id"]: x.get("name") or x["id"] for x in store.list_people()}
    leads = list(dict.fromkeys(names.get(p["lead_person_id"]) or p["lead_person_id"]
                               for p in stubs if p.get("lead_person_id")))
    return (f"{_count(len(stubs), 'private project')} you are not on"
            + (f", led by {_and(leads)}" if leads else ""))


def register(app, h: Deps):
    store = h.store

    @app.get("/api/factory/projects")
    def factory_projects(request: Request):
        """{projects: [row], counts: {all, draft, open, later, done}, now, team?}. Sorted Draft,
        Open, Later, Done, newest first within each (a finished project by when it was closed).
        `team` comes on a cell of more than one person: {hidden_summary?}."""
        now = now_utc()
        hidden = h.hidden_ids()
        projects = store.list_projects(kind="software_factory", exclude_ids=hidden)
        ids = [p["id"] for p in projects]
        handovers = store.handovers_by_project(ids)
        counts = store.ticket_counts_by_project(ids)
        team = not store.only_local_person()
        members = store.members_by_project(ids) if team else {}
        people = {x["id"]: x for x in store.list_people()} if team else {}

        def person(pid):
            if not pid:
                return None
            x = people.get(pid) or {}
            out = {"id": pid, "name": x.get("name") or pid}
            if x.get("picture"):
                out["picture"] = x["picture"]
            return out

        rows = []
        for p in projects:
            c, ho, state = counts[p["id"]], handovers.get(p["id"]), state_of(p)
            at = when_of(p, c["last_at"], ho)
            if state == "done":
                meta = f"{status_words.PROJECT_DONE} {plain_date(at, now)}" if at else ""
            else:
                ago = plain_ago(at, now)
                meta = "Active " + ago if ago else ""
            row = {
                "id": p["id"], "name": p["name"], "icon": p.get("icon"), "goal": p.get("goal") or "",
                "state": state, "state_label": LABEL[state],
                "tickets": {"merged": c["merged"], "closed": c["closed"], "total": c["total"],
                            "label": status_words.count_line(c)},
                # the person's own names, so they travel apart from the words around them
                "repo_names": list(dict.fromkeys(str(r["name"]) for r in (ho or {}).get("repos") or []
                                                 if r.get("name"))),
                "last_activity_at": at.astimezone(timezone.utc).isoformat() if at else None,
                "meta": meta}
            if team:      # who leads it and who is on it, on a cell of more than one person
                lead = p.get("lead_person_id")
                row.update(lead=person(lead), scope=p.get("scope") or "team",
                           members=[person(m["person_id"]) for m in members.get(p["id"], [])
                                    if m["person_id"] != lead])
            rows.append(row)
        by = {p["id"]: p for p in projects}
        rows.sort(key=lambda r: order_key(by[r["id"]], _dt(r["last_activity_at"])))
        body = {"projects": rows,
                "counts": {"all": len(rows), **{s: sum(r["state"] == s for r in rows) for s in STATES}},
                "now": now.isoformat()}
        if team:
            line = hidden_summary(store, hidden)
            body["team"] = {"hidden_summary": line} if line else {}
        return body
