"""The Tickets board's reads (TR-1850): the filters, the state, the counts, the sort and the page in SQL.

The board (`screens/factory_tickets.py`) shows one page of the cell's tickets. It used to read every
ticket of every project and filter, count, sort and page them in Python. Here each of those is a
condition or an order in SQL, and `load` reads in one statement only:

- the grouped counts: how many tickets sit in each state for the filters but the state, how many
  each person is assigned in the chosen project, and each project's count and newest change, for
  the dropdown;
- the page's own rows, 25 or up to 200;
- the tickets those rows depend on, by id, for "blocked" and "waits for".

The database still looks through the tickets the filters keep, to count and sort them, but sends
only those rows (the index on project and last change keeps the sort cheap).

A ticket's state is `factory.state_of` written as a CASE. "Blocked" is not stored: a ticket to do is
blocked when one of the tickets its `depends_on` lists, in its own project, is not delivered (done,
merged or shipped), as `factory.readiness` says. That is an EXISTS over the dependency list, which
is JSON text: `json_each` on SQLite, `jsonb_array_elements_text` on Postgres. A dependency that no
longer exists does not block; a canceled one does.

The statement has the same shape whatever the cell holds: a list of project ids is one IN (...), and
the page's dependencies are read by a subquery on the page, never by a list of ids.
"""
from __future__ import annotations

from sqlalchemy import (BigInteger, Text, and_, case, cast, false, func, literal, or_, select, true, type_coerce)

from . import factory as factory_mod
from . import read_sets as reads
from .session_store.tables import people as people_table
from .session_store.tables import projects as projects_table
from .session_store.tables import tickets as tickets_table

MERGED_STAGES = ("merged", "shipped")
MOVING = ("in progress", "in review", "changes asked")
OPEN_OUT = ("merged", "canceled")       # what the default view leaves out
_DIGITS = "0123456789"


def _s(col):
    return func.coalesce(col, "")


def delivered(t):
    """factory.delivered: done, merged or shipped."""
    return or_(_s(t.c.status) == "done", _s(t.c.stage).in_(MERGED_STAGES))


def _waits(t, dialect: str):
    """EXISTS a ticket of `t`'s own project that `t` depends on and that is not delivered."""
    dep = tickets_table.alias("dep")
    text = cast(t.c.depends_on, Text)
    # a list, else none: the old code could leave a blank in a JSON column
    arr = case((func.substr(func.trim(text), 1, 1) == "[", text), else_=literal("[]", Text))
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import JSONB
        each = func.jsonb_array_elements_text(cast(arr, JSONB)).table_valued("value").alias("each_dep")
    else:
        each = func.json_each(arr).table_valued("value").alias("each_dep")
    return (select(literal(1)).select_from(each.join(dep, dep.c.id == each.c.value))
            .where(dep.c.project == t.c.project, ~delivered(dep)).exists())


def state_of(t, dialect: str):
    """factory.state_of in SQL: merged, canceled, blocked, in progress, in review, changes asked or
    to do."""
    stage, status = _s(t.c.stage), _s(t.c.status)
    return case(
        (or_(stage.in_(MERGED_STAGES), status == "done"), "merged"),
        (status == "canceled", "canceled"),
        (stage == "blocked", "blocked"),
        (stage == "doing", "in progress"),
        (stage == "review", "in review"),
        (stage == "changes", "changes asked"),
        (status == "in_progress", "in progress"),
        (_waits(t, dialect), "blocked"),
        else_="to do")


def ref_of(t):
    """factory.label in SQL: the identifier, else T<number>, else the id."""
    return case((_s(t.c.identifier) != "", t.c.identifier),
                (func.coalesce(t.c.number, 0) != 0, literal("T", Text) + cast(t.c.number, Text)),
                else_=t.c.id)


def _trailing_number(text):
    """The number a ref ends in (the digits at its end, after any spaces), 0 for none."""
    x = func.rtrim(text)
    digits = func.substr(x, func.length(func.rtrim(x, _DIGITS)) + 1)
    return case((digits == "", 0), (func.length(digits) > 18, 10 ** 18),
                else_=cast(digits, BigInteger))


def ref_number(t):
    return case((_s(t.c.identifier) != "", _trailing_number(t.c.identifier)),
                (func.coalesce(t.c.number, 0) != 0, t.c.number),
                else_=_trailing_number(t.c.id))


def _live_people():
    return select(people_table.c.id).where(people_table.c.removed_at.is_(None))


def _filters(t, projects, milestone, assignee, person, needle):
    """The conditions of every filter but the state."""
    cond = [t.c.project.in_(sorted(set(projects)))]
    if milestone is not None:
        cond.append(t.c.milestone == milestone)
    if assignee == "none":
        # nobody on the cell: no assignee, or one who is no longer here
        cond.append(or_(t.c.assignee_person_id.is_(None), t.c.assignee_person_id.not_in(_live_people())))
    elif assignee is not None:
        cond.append(false() if person is None else
                    and_(t.c.assignee_person_id == person, t.c.assignee_person_id.in_(_live_people())))
    if needle:
        cond.append(or_(func.lower(ref_of(t)).contains(needle, autoescape=True),
                        func.lower(_s(t.c.title)).contains(needle, autoescape=True)))
    return cond


def _state_pick(col, want):
    if want is None:
        return col.not_in(OPEN_OUT)
    if want == "moving":
        return col.in_(MOVING)
    return col == want


def load(store, every: list[str], shown: list[str], *, want=None, milestone=None, assignee=None,
         person=None, needle: str = "", sort: str = "new", limit: int = 25, offset: int = 0) -> dict:
    """What the board shows, in one statement of five parts (`read_sets.parts_statement`):

    - states: {state: n}, the tickets of `shown` the filters keep, by state;
    - assigned: {person id: n}, the tickets of `shown` that are not canceled, by assignee (a person
      no longer on the cell included: the caller keeps the people it knows);
    - projects: {project: (count, newest change)} for `every` project of the dropdown, the count
      leaving out the canceled tickets, the newest change counting them;
    - page: [(state, ticket as list_tickets gives it)], one page of the tickets of `shown` the filters
      and the state keep (`want` None: the open ones, neither merged nor canceled), in the sort's
      order. new and old: by last change (none counts as the oldest); ref: by project name, then the
      number the ref ends in; open: the ones not merged first, newest change first in each. Ties go
      by project, then the project's list order;
    - depends: {ticket id: {id, project, identifier, number, status, stage}} of the tickets the
      page's rows depend on (blocked_by reads them).

    The page is a CTE the last two parts read; each row carries its place, as a UNION ALL keeps no
    order."""
    out = {"states": {}, "assigned": {}, "projects": {}, "page": [], "depends": {}}
    if not every or not shown:
        return out
    t = tickets_table
    dialect = store.sessions_db.dialect
    cond = _filters(t, shown, milestone, assignee, person, needle)
    not_canceled = or_(t.c.status.is_(None), t.c.status != "canceled")

    sub = (select(t, state_of(t, dialect).label("st"), ref_number(t).label("ref_n"),
                  func.lower(_s(projects_table.c.name)).label("project_name"))
           .select_from(t.join(projects_table, projects_table.c.id == t.c.project))
           .where(*cond).subquery("board_rows"))
    s = sub.c
    tie = (s.project, s.position.asc().nulls_last(), s.created_at.asc().nulls_last(),
           s.number.asc().nulls_last(), s.id)
    if sort == "old":
        order = (s.updated_at.asc().nulls_first(), *tie)
    elif sort == "ref":
        order = (s.project_name, s.ref_n, *tie)
    elif sort == "open":
        order = (case((s.st == "merged", 1), else_=0), s.updated_at.desc().nulls_last(), *tie)
    else:
        order = (s.updated_at.desc().nulls_last(), *tie)
    cols = [c for c in sub.c if c.name not in ("ref_n", "project_name")]
    page_cte = (select(*cols, type_coerce(func.row_number().over(order_by=order), BigInteger).label("place"))
                .where(_state_pick(s.st, want)).order_by(*order).limit(limit).offset(offset)
                .cte("board_page"))

    dep = tickets_table.alias("dep")
    text = cast(page_cte.c.depends_on, Text)
    arr = case((func.substr(func.trim(text), 1, 1) == "[", text), else_=literal("[]", Text))
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import JSONB
        each = func.jsonb_array_elements_text(cast(arr, JSONB)).table_valued("value").alias("page_dep")
    else:
        each = func.json_each(arr).table_valued("value").alias("page_dep")
    wanted = select(each.c.value).select_from(page_cte.join(each, true()))

    by_state = select(state_of(t, dialect).label("st")).where(*cond).subquery("board_states")
    parts = [
        ("states", select(by_state.c.st, func.count().label("n")).group_by(by_state.c.st)),
        ("assigned", select(t.c.assignee_person_id.label("who"), func.count().label("n"))
         .where(t.c.project.in_(sorted(set(shown))), t.c.assignee_person_id.is_not(None), not_canceled)
         .group_by(t.c.assignee_person_id)),
        ("projects", select(t.c.project, func.sum(case((not_canceled, 1), else_=0)).label("n"),
                            func.max(t.c.updated_at).label("last"))
         .where(t.c.project.in_(sorted(set(every)))).group_by(t.c.project)),
        ("page", select(page_cte)),
        ("depends", select(dep.c.id, dep.c.project, dep.c.identifier, dep.c.number, dep.c.status,
                           dep.c.stage).where(dep.c.id.in_(wanted))),
    ]
    with store.sessions_db.read() as conn:
        got = reads.split(conn.execute(reads.parts_statement(parts)).all(), parts)
    out["states"] = {r.st: int(r.n) for r in got["states"]}
    out["assigned"] = {r.who: int(r.n) for r in got["assigned"]}
    out["projects"] = {r.project: (int(r.n or 0), r.last) for r in got["projects"]}
    names = [c.name for c in page_cte.c]
    rows = sorted((dict(zip(names, r)) for r in got["page"]), key=lambda r: r["place"])
    for r in rows:
        del r["place"]
        st = r.pop("st")
        out["page"].append((st, store._ticket_row(r)))
    out["depends"] = {r.id: {"id": r.id, "project": r.project, "identifier": r.identifier,
                             "number": r.number, "status": r.status, "stage": r.stage}
                      for r in got["depends"]}
    return out


def blocked_by(t: dict, deps: dict[str, dict]) -> list[str]:
    """factory.readiness's blocked_by for one ticket, from its dependencies read by id: the labels
    of the ones in its own project not delivered, a canceled one as "T2 (canceled)". None for a
    finished ticket."""
    if factory_mod.finished(t):
        return []
    out = []
    for d in t.get("depends_on") or []:
        w = deps.get(d) if isinstance(d, str) else None
        if w is None or w["project"] != t["project"] or factory_mod.delivered(w):
            continue
        out.append(factory_mod.label(w) + (" (canceled)" if w.get("status") == "canceled" else ""))
    return out
