"""The factory Tickets list (TR-806): GET /api/factory/tickets.

One page of the tickets of every software-factory project, and what the filters need: how many
tickets sit in each state (`counts`, for the project, milestone, assignee and search chosen,
whatever the state), the projects to choose from (in the Projects page's order, each with its
count), the chosen project's milestones, the people to choose, and how many canceled tickets are
hidden. The filters, the counts, the sort and the paging are SQL (`tickets_board.py`, TR-1850): a
load reads the page's rows and the tickets they depend on, never every ticket. Who holds a ticket
comes from its station's name (TR-1837); no crew session is read.

Query: `project` (an id), `milestone` (an id), `state` ("to do", "in progress", "in review",
"changes asked", "blocked", "merged", "canceled" or "moving", which is the three that move now:
in progress, in review and changes asked), `q` (text in the ref or the title), `sort` ("new",
"old", "ref" or "open": every ticket not merged first, then the merged ones, newest first in each),
`assignee` (a person's id, "mine" for the caller, or "none" for a ticket nobody on the cell is
assigned), `limit` (25 by default, 200 at most) and `offset`. With no `state` the page shows the
open tickets, neither merged nor canceled (TR-1850); merged and canceled ones show when `state`
asks for them. `q` matches the stored title, before the crew's folders are hidden. The Board and Swimlanes layouts ask for `sort=open&limit=200`, so a cell with many merged
tickets still shows every open one, and cap each column themselves.

A ticket carries its assignee (TR-1240): `assignee` is {id, name} of the person on the cell, or
None; `assignee_raw` is the name the source gave while it matches nobody here. `assignees` lists the
people tickets are assigned to, for the chosen project, and `me` is the caller's person id (None
for the root credential and a key with no person), so the page can offer "Mine".

Every string is worded for people, as on the project page (`factory_project`): a state is "in
review", who works on a ticket is "Builder for M2", never the name of a station, a time is "3 days
ago". The crew's folders stay on the crew's machine: a title that names one shows the repo.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import HTTPException, Request

from .. import factory as factory_mod
from .. import tickets_board as board
from ..envelope import now_utc
from ..factory_home import _dt, plain_ago
from .factory_project import Turns, _pr_out, _review_out, who_words
from .factory_projects import order_key, when_of
from ..deps import Deps

# the states a person can pick, in the order the page lists them, with the key each counts under
STATES = ("to do", "in progress", "in review", "changes asked", "blocked", "merged", "canceled")
KEYS = {"to do": "to_do", "in progress": "in_progress", "in review": "in_review",
        "changes asked": "changes_asked", "blocked": "blocked", "merged": "merged",
        "canceled": "canceled"}
MOVING = ("in progress", "in review", "changes asked")
SORTS = ("new", "old", "ref", "open")
DEFAULT_LIMIT, MAX_LIMIT = 25, 200
NOT_TAKEN = "Not picked up yet"


def _state_param(raw: str | None) -> str | None:
    """"in-progress", "in_progress" and "In progress" all mean "in progress"; None for no state."""
    if raw is None or not raw.strip():
        return None
    s = re.sub(r"[-_\s]+", " ", raw.strip().lower())
    if s == "moving" or s in STATES:
        return s
    raise HTTPException(400, "state is one of: " + ", ".join(STATES) + ", moving")


def register(app, h: Deps):
    store = h.store
    @app.get("/api/factory/tickets")
    def factory_tickets(project: str | None = None, milestone: str | None = None,
                        state: str | None = None, q: str | None = None, sort: str = "new",
                        assignee: str | None = None,
                        limit: int = DEFAULT_LIMIT, offset: int = 0, *, request: Request):
        """{tickets, total, offset, limit, more, counts, projects, milestones, assignees, me,
        hidden_canceled, now}. See the module note for the query."""
        want = _state_param(state)
        project, milestone, assignee = project or None, milestone or None, assignee or None
        me = (h.current_person(request) or {}).get("id")
        # "mine" for a caller with no person matches nothing: no ticket is theirs
        pick_person = me if assignee == "mine" else assignee
        if sort not in SORTS:
            raise HTTPException(400, "sort is one of: " + ", ".join(SORTS))
        if not 1 <= limit <= MAX_LIMIT:
            raise HTTPException(400, f"limit is 1 to {MAX_LIMIT}")
        if offset < 0:
            raise HTTPException(400, "offset is 0 or more")
        now = now_utc()
        hidden = h.hidden_ids()
        # a draft, a project being specced, lists its tickets like any other (TR-1832)
        projects = [p for p in store.list_projects()
                    if p.get("kind") == "software_factory" and p["id"] not in hidden]
        if project is not None and project not in {p["id"] for p in projects}:
            raise HTTPException(404, f"no factory project {project!r}")
        ids = [p["id"] for p in projects]
        shown = [project] if project is not None else ids
        needle = (q or "").strip().lower()
        pick = dict(milestone=milestone, assignee=assignee, person=pick_person, needle=needle)
        # the counts, the people to choose, each project's count and newest change, the page's rows
        # and what they depend on, in one statement (TR-1850)
        got = board.load(store, ids, shown, want=want, sort=sort, limit=limit, offset=offset, **pick)
        page, deps = got["page"], got["depends"]

        # the projects in the order of the Projects page: draft, open, later, finished, newest
        # first within each, from the projects' own rows (TR-1831)
        handovers = store.handovers_by_project(ids)
        stats = got["projects"]
        projects.sort(key=lambda p: order_key(p, when_of(p, _dt((stats.get(p["id"]) or (0, None))[1]),
                                                         handovers.get(p["id"]))))
        by_id = {p["id"]: p for p in projects}

        def cleaner(pid):
            # the crew's folders stay on the crew's machine: a title that names one shows the repo
            hidden = {}
            for r in (handovers.get(pid) or {}).get("repos") or []:
                base = factory_mod.hidden_key(r.get("path"))
                if base:
                    hidden[base] = r.get("name") or factory_mod.folder_name(base) or "the repo"

            def clean(text):
                return factory_mod.hide_paths(text, hidden)
            return clean

        people = {p["id"]: p["name"] for p in store.list_people()}
        # the milestones of the chosen project, for its dropdown, and of the projects on the page,
        # for each row's label; none of any other project
        on_page = {t["project"] for _, t in page}
        milestones_of = store.milestones_in(sorted(on_page | set([project] if project else [])))

        states = got["states"]
        counts = {"total": 0, "moving": 0, **{k: 0 for k in KEYS.values()}}
        for st, n in states.items():
            counts[KEYS[st]] += n
            if st != "canceled":
                counts["total"] += n
            if st in MOVING:
                counts["moving"] += n
        if want is None:
            total = sum(n for st, n in states.items() if st not in ("merged", "canceled"))
        elif want == "moving":
            total = counts["moving"]
        else:
            total = counts[KEYS[want]]

        reviews = store.last_reviews([t["id"] for _, t in page])
        turns = Turns(store, handovers)
        out = []
        for st, t in page:
            p = by_id[t["project"]]
            ms_rows = milestones_of.get(p["id"]) or []
            numbers = {m["id"]: f"M{i + 1}" for i, m in enumerate(ms_rows)}
            names = {m["id"]: m["name"] for m in ms_rows}
            clean = cleaner(p["id"])
            pid = t.get("assignee_person_id")
            who_is = {"id": pid, "name": people[pid]} if pid and pid in people else None
            raw = None if who_is else (t.get("assignee_raw") or None)
            waits = board.blocked_by(t, deps)
            ref = factory_mod.label(t)
            ms = t.get("milestone")
            row = {
                "ref": ref, "title": clean(t["title"]), "state": st, "state_key": KEYS[st],
                "project": {"id": p["id"], "name": p["name"]},
                "milestone": ({"id": ms, "number": numbers.get(ms), "name": clean(names.get(ms))}
                              if ms in numbers else None),
                "who": None if factory_mod.finished(t) else (who_words(t.get("holder"), numbers.get(ms))
                                                             or NOT_TAKEN),
                "assignee": who_is, "assignee_raw": raw,
                "pr": _pr_out(t), "blocked_by": waits,
                "changed": plain_ago(t.get("updated_at"), now) or None,
                "changed_at": _iso(t.get("updated_at")),
                "href": f"/projects/{quote(p['id'], safe='')}/tickets/{quote(ref, safe='')}"}
            row["review"] = _review_out(reviews.get(t["id"]), t)
            row.update(turns.of(p["id"], t, waits, reviews.get(t["id"])))
            out.append(row)

        assigned = {pid: n for pid, n in got["assigned"].items() if pid in people}
        return {"tickets": out, "total": total, "offset": offset, "limit": limit,
                "more": offset + len(out) < total, "counts": counts,
                "projects": [{"id": p["id"], "name": p["name"],
                              "count": (stats.get(p["id"]) or (0, None))[0]}
                             for p in projects],
                "milestones": [{"id": m["id"], "project": project, "number": f"M{i + 1}",
                                "name": cleaner(project)(m["name"])}
                               for i, m in enumerate(milestones_of.get(project) or [])]
                if project is not None else [],
                "assignees": sorted(({"id": pid, "name": people[pid], "count": n}
                                     for pid, n in assigned.items()),
                                    key=lambda a: (a["id"] != me, a["name"].lower())),
                "me": me,
                "hidden_canceled": counts["canceled"] if want != "canceled" else 0,
                "now": now.isoformat()}


def _iso(ts) -> str | None:
    t = _dt(ts)
    return t.isoformat() if t else None
