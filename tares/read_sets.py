"""One read of each table per request (TR-1828): sets, scopes and the read context.

A page of the console or a call of the crew is built by calling the store's readers many times: a
setting here, a project there, the tickets of each project a loop walks over. On a cell whose
database is across a network each of those calls was a round trip. This module makes a request read
each table it needs once, as a set, and answers every later question about that table from what it
read.

- A **set** is a named read of one table (`SETS`): one select, built from a **scope**, never from rows
  another read returned, so no set waits for another.
- A **scope** says which rows of a work table a request is about: the whole table (`CELL`), the work of
  the projects not finished (`OPEN`), of the projects handed to a crew (`HANDED`), one project
  (`PROJECT(uid)`), one ticket (`TICKET(uid, id)`), one station (`STATION(name)`). It becomes a SQL
  condition (a constant or a subquery). The small tables are always read whole.
- The **read context** (`Reads`, one per request, in a context variable) loads a set the first time
  the request asks for it and keeps it until the request ends. A route says its scope with
  `@route(...)`; a route that says none reads at `CELL`, where a work table is read only for the one
  project or ticket it asks about.

The store's readers keep their names and their answers: each asks `rows()` for its table and picks
what it returns from the set, in the order the set was read, as its own statement did. With no
context (a background job, the CLI, a test that calls the store) a reader runs the set's statement
at the scope its own arguments give, and keeps nothing.

Only a GET or HEAD request has a context: a POST, PUT or DELETE reads the database itself, so a
check that guards a write never sees rows read before a lock or an await. A POST that builds its
answer from a GET's reads and writes nothing before it answers opens one with `reading()`. Nothing
read is kept between requests, and a statement of a request that is not a read empties its context:
nothing loaded before it is served again, and a later ask reads afresh (and is kept until the next
write).
A read inside an open write transaction reads the database itself and keeps nothing.

An ask the request's scope does not cover (a `CELL` route asking for the tickets of every project)
runs its own statement, and is how a wrong scope shows: with TARES_READS_STRICT=1 (the tests) it
raises instead; otherwise it is logged once per place.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import functools
import inspect
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Callable

log = logging.getLogger("tares.read_sets")


class OutsideScope(RuntimeError):
    """An ask the request's scope does not cover (raised with TARES_READS_STRICT=1)."""


def strict() -> bool:
    return os.environ.get("TARES_READS_STRICT", "") == "1"


# ── scopes ─────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Scope:
    kind: str                        # cell, open, handed, project, ticket, station
    project: str | None = None
    ticket: str | None = None
    station: str | None = None

    def __repr__(self) -> str:
        arg = ", ".join(str(len(x)) + " of them" if isinstance(x, tuple) else str(x)
                        for x in (self.project, self.ticket, self.station) if x)
        return f"{self.kind.upper()}({arg})" if arg else self.kind.upper()


CELL = Scope("cell")
OPEN = Scope("open")
HANDED = Scope("handed")


def PROJECT(uid: str) -> Scope:  # noqa: N802 - a scope reads like a constant
    return Scope("project", project=uid)


def TICKET(uid: str, tid: str) -> Scope:  # noqa: N802
    return Scope("ticket", project=uid, ticket=tid)


def STATION(name: str) -> Scope:  # noqa: N802
    return Scope("station", station=name)


DONE = ("done",)       # the statuses of a finished project: OPEN is every other one
SHUT = ("done", "canceled")   # the statuses of a ticket no longer in review


def is_open(project: dict) -> bool:
    """A project OPEN covers by its own row: one that is not finished."""
    return (project.get("status") or "") not in DONE


def in_review(ticket: dict) -> bool:
    """A ticket in review (factory.state_of's rule, TR-1008): stage review, status not finished."""
    return ticket.get("stage") == "review" and ticket.get("status") not in SHUT


def open_projects():
    """The ids of the projects OPEN covers, as a subquery: every project not finished, and a
    finished one that still has a ticket in review (the review queue lists those)."""
    from sqlalchemy import or_, select
    from .session_store.tables import projects, tickets
    reviewing = select(tickets.c.project).where(tickets.c.stage == "review", or_(
        tickets.c.status.is_(None), tickets.c.status.not_in(SHUT)))
    return select(projects.c.id).where(or_(projects.c.status.is_(None), projects.c.status.not_in(DONE),
                                           projects.c.id.in_(reviewing)))


def handed_projects():
    """The ids of the projects HANDED covers, as a subquery: every project handed to a crew, not
    the ones a person builds in their own session (TR-1847)."""
    from sqlalchemy import select
    from .session_store.tables import handovers
    return select(handovers.c.project).where(handovers.c.handed_to == "crew")


# ── sets ───────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Set:
    """A named read of one table. `select(scope)` is its statement at a scope. A small set (no
    `column`) is read whole at every scope. A work set names the column that holds the project
    (`column`) and, for one whose rows belong to a ticket, the ticket's (`ticket_column`); its
    statement filters by the scope. `narrow(scope, q)` may cut the rows further at the wide scopes
    (OPEN, HANDED), such as the latest review of each ticket; an ask that needs the rows it cuts
    is not covered by them."""
    name: str
    select: Callable
    column: str | None = None
    ticket_column: str | None = None
    station_column: str | None = None
    narrows: bool = False           # its statement cuts rows at OPEN and HANDED
    key_column: str | None = None   # what a `keys(...)` ask lists: the rows of those milestones or tickets


SETS: dict[str, Set] = {}


def define(name: str, select: Callable, column: str | None = None, ticket_column: str | None = None,
           station_column: str | None = None, narrows: bool = False, key_column: str | None = None) -> Set:
    s = Set(name, select, column, ticket_column, station_column, narrows, key_column)
    SETS[name] = s
    return s


def condition(s: Set, scope: Scope, table):
    """The scope as a condition on `table` (None: every row)."""
    if s.column is None or scope.kind == "cell":
        return None
    col = table.c[s.column]
    if scope.kind == "open":
        return col.in_(open_projects())
    if scope.kind == "handed":
        return col.in_(handed_projects())
    if scope.kind == "ticket" and s.ticket_column:
        return table.c[s.ticket_column] == scope.ticket
    if scope.kind in ("project", "ticket"):
        return col == scope.project
    if scope.kind == "station" and s.station_column:
        return table.c[s.station_column] == scope.station
    if scope.kind == "ids":                                   # an ask for a list of projects
        return col.in_(list(scope.project))
    if scope.kind == "keys":                                  # an ask for the rows of a list of keys
        return table.c[s.key_column].in_(list(scope.project))
    return None


def where(q, name: str, scope: Scope, table):
    """`q` with the scope's condition on `table`, for a set's statement."""
    cond = condition(SETS[name], scope, table)
    return q if cond is None else q.where(cond)


# ── what a set read gives ──────────────────────────────────────────────────────────────────────

_UNCHANGING = (str, int, float, bool, bytes, type(None), datetime, date, Decimal)


def own(v):
    """A copy a caller may change (what the request memo of TR-1631 handed out). Faster than deepcopy for rows
    of dicts and lists."""
    kind = type(v)
    if kind in _UNCHANGING:
        return v
    if kind is dict:
        return {k: own(x) for k, x in v.items()}
    if kind is list:
        return [own(x) for x in v]
    if kind is tuple:
        return tuple(map(own, v))
    if kind is set:
        return {own(x) for x in v}
    return copy.deepcopy(v)


class Row:
    """A row of a set read by attribute (`r.project`), for a reader that read SQLAlchemy rows so."""
    __slots__ = ("_d",)

    def __init__(self, d: dict):
        self._d = d

    def __getattr__(self, name):
        try:
            return self._d[name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def _mapping(self) -> dict:
        return self._d


class Rows:
    """The rows of one set read, in the order its statement gave them, as dicts. They are shared
    by every reader of the request: a reader copies (`own`) what it hands out."""

    def __init__(self, rows: list[dict]):
        self.all = rows
        self._by: dict = {}
        self._lock = threading.Lock()

    def by(self, column: str) -> dict:
        """{value: [rows]} for one column, in the set's order, built once."""
        got = self._by.get(column)
        if got is None:
            with self._lock:
                got = self._by.get(column)
                if got is None:
                    got = {}
                    for r in self.all:
                        got.setdefault(r[column], []).append(r)
                    self._by[column] = got
        return got

    def where(self, column: str, value) -> list[dict]:
        return self.by(column).get(value, [])

    def one(self, column: str, value) -> dict | None:
        got = self.by(column).get(value)
        return got[0] if got else None

    def __iter__(self):
        return iter(self.all)

    def __len__(self) -> int:
        return len(self.all)


def _fetch(db, s: Set, scope: Scope) -> Rows:
    q = s.select(scope)
    _IN_SET.on = True
    try:
        with db.read() as conn:
            return Rows([dict(r._mapping) for r in conn.execute(q)])
    finally:
        _IN_SET.on = False


# ── several grouped reads in one statement ─────────────────────────────────────────────────────

class _PartRow(tuple):
    """A row of one part of `parts_statement`: by position, and by its select's column names."""
    _names: dict = {}

    def __getattr__(self, name):
        try:
            return self[self._names[name]]
        except KeyError:
            raise AttributeError(name) from None


def parts_statement(parts: list):
    """One statement for several selects that read different shapes (`parts`: [(name, select)]):
    each part's columns sit in columns of their own, NULL in the other parts' rows, so the
    UNION ALL is one round trip whatever the shapes (TR-1828). `split` gives the rows back."""
    from sqlalchemy import cast, literal, null, select, union_all
    from sqlalchemy.types import NullType
    layout = [[(f"p{i}_{j}", c.type) for j, c in enumerate(q.selected_columns)]
              for i, (_, q) in enumerate(parts)]
    selects = []
    for i, (_, q) in enumerate(parts):
        sub = q.subquery()
        own = list(sub.c)
        cols = [literal(i).label("part")]
        for k, lay in enumerate(layout):
            for j, (label, typ) in enumerate(lay):
                if k == i:
                    cols.append(own[j].label(label))
                elif isinstance(typ, NullType):
                    cols.append(null().label(label))     # no type to cast to: the database's own
                else:
                    cols.append(cast(null(), typ).label(label))
        selects.append(select(*cols).select_from(sub))
    return union_all(*selects)


def split(rows, parts: list) -> dict:
    """{part name: its rows} from `parts_statement`'s rows, each row as its own select gave it."""
    out = {name: [] for name, _ in parts}
    spans, at = [], 1
    for name, q in parts:
        cols = list(q.selected_columns)
        names = {}
        for j, c in enumerate(cols):
            key = getattr(c, "key", None) or getattr(c, "name", None)
            if isinstance(key, str):
                names.setdefault(key, j)
        row_type = type(f"Row_{name}", (_PartRow,), {"_names": names})
        spans.append((name, at, at + len(cols), row_type))
        at += len(cols)
    for r in rows:
        name, lo, hi, row_type = spans[r[0]]
        out[name].append(row_type(r[lo:hi]))
    return out


# ── the read context ───────────────────────────────────────────────────────────────────────────

_CTX: contextvars.ContextVar = contextvars.ContextVar("tares_reads", default=None)
_WARNED: set = set()


class Reads:
    """What one request read, by set. Opened for every GET and HEAD request (`ReadsMiddleware`) at
    CELL; a route's `route(...)` sets its scope. A write empties it."""

    def __init__(self, scope: Scope = CELL):
        self.scope = scope
        self.on = True
        self.kept: dict = {}           # (store id, set name, scope) -> Rows
        self._lock = threading.RLock()
        self.misses: list = []         # asks the scope did not cover: (set name, scope asked)
        self.loads: list = []          # every statement a set ran: (set name, scope)
        self.writes = 0                # how many writes the request ran
        self.in_view: set = set()      # a CELL route: the projects it read a list of work rows for

    def off(self) -> None:
        """The request ended: nothing is served or kept any more."""
        self.on = False
        self.kept.clear()

    def wrote(self) -> None:
        """A write ran: nothing loaded before it is served again. A read inside the write's
        transaction reads the database itself and keeps nothing (`WRITING`); a read after the
        transaction is read afresh and kept until the next write. A GET that refreshes what it
        shows first (a ticket's pull request) keeps reading through sets after that write."""
        with self._lock:
            self.kept.clear()
            self.writes += 1

    @staticmethod
    def _canon(s: Set, sc: Scope) -> Scope | None:
        """The scope a set is kept under: a small set always CELL; a ticket's rows of a set that
        holds a project's rows are the project's; a station's rows only of a set that has them."""
        if s.column is None:
            return CELL
        if sc.kind == "ticket" and not s.ticket_column:
            return PROJECT(sc.project)
        if sc.kind == "station" and not s.station_column:
            return None
        return sc

    def covers(self, db, s: Set, ask: Scope) -> Scope | None:
        """The scope to answer `ask` from (the request's, or for a CELL route the one project or
        ticket it asks about), or None when the ask is outside the request's scope."""
        if s.column is None:
            return CELL
        ask = self._canon(s, ask)
        r = self._canon(s, self.scope)
        if ask is None:
            return None
        if ask == r:
            return r
        if r is None or r.kind in ("cell", "station"):
            # a CELL route reads a work table once, for the project, ticket or list of them it names
            return ask if ask.kind in ("project", "ticket", "keys", "ids") else None
        if r.kind == "project":
            return r if ask.kind == "ids" and set(ask.project) <= {r.project} else None
        if r.kind == "ticket":
            return None
        # OPEN or HANDED: the ask's projects must all be among the scope's
        if ask.kind == "cell" or (s.narrows and ask.kind in ("project", "ticket", "ids")):
            return None                    # a whole work table; rows a narrowed set cut
        want = ({ask.project} if ask.kind in ("project", "ticket") else set(ask.project) if ask.kind == "ids"
                else None)
        if want is None or not want <= self.scope_ids(db):
            return None
        return r

    def scope_ids(self, db) -> set:
        """The ids of the projects of an OPEN or HANDED scope, from the small sets."""
        if self.scope.kind == "open":
            # the tickets set at OPEN holds every ticket of its projects, so the finished projects
            # with a ticket in review are the ones among its rows
            return ({p["id"] for p in self.rows(db, "projects", CELL) if is_open(p)}
                    | {t["project"] for t in self.rows(db, "tickets", OPEN) if in_review(t)})
        if self.scope.kind == "handed":
            return {h["project"] for h in self.rows(db, "handovers", CELL) if h["handed_to"] == "crew"}
        return set()

    @staticmethod
    def _ids_of(sc: Scope) -> set | None:
        if sc.kind in ("project", "ticket"):
            return {sc.project}
        if sc.kind == "ids":
            return set(sc.project)
        return None

    def _kept_superset(self, db, s: Set, ask: Scope) -> Rows | None:
        """Rows the request already read for a list of projects that holds every project `ask`
        names (a board read every project's tickets; the waiting list asks for the open ones)."""
        want = self._ids_of(self._canon(s, ask) or ask)
        if want is None or s.column is None:
            return None
        for key, got in list(self.kept.items()):
            if len(key) != 3 or not isinstance(key[2], Scope):
                continue                           # a derived set or the stations' meters
            dbid, name, sc = key
            if dbid == id(db) and name == s.name:
                have = self._ids_of(sc)
                if have is not None and want <= have and sc.kind != "ticket":
                    return got
        return None

    def read_rows(self, db, name: str, whole: bool = False) -> list:
        """Every Rows of set `name` the request has read, whatever it was asked at. `whole` keeps
        only the sets that hold whole projects: not one ticket's, nor one station's."""
        return [got for key, got in list(self.kept.items())
                if len(key) == 3 and key[0] == id(db) and key[1] == name and isinstance(key[2], Scope)
                and not (whole and key[2].kind in ("ticket", "station"))]

    def rows(self, db, name: str, ask: Scope = CELL) -> Rows:
        s = SETS[name]
        at = self.covers(db, s, ask)
        if at is None or (at.kind in ("project", "ids") and at != self._canon(s, self.scope)):
            wider = self._kept_superset(db, s, ask)
            if wider is not None:
                return wider
            if at is not None and self.in_view and s.column is not None:
                # a CELL route: the projects it read work rows of are the ones it is about, so a
                # set asked for some of them is read for all of them, once
                want = self._ids_of(at)
                if want is not None and want <= self.in_view and at.kind != "ticket":
                    at = Scope("ids", project=tuple(sorted(self.in_view)))
        if at is None:
            self._miss(name, ask)
            return _fetch(db, s, ask)
        key = (id(db), name, at)
        got = self.kept.get(key)
        if got is not None:
            return got
        with self._lock:
            got = self.kept.get(key)
            if got is not None:
                return got
            if (self._canon(s, self.scope) is None or self.scope.kind == "cell") and s.column is not None \
                    and at.kind in ("project", "ticket", "keys", "ids"):
                # a CELL route reads a work table for one project or ticket only
                other = [k for k in self.kept if k[:2] == (id(db), name)]
                if other:
                    self._miss(name, ask)
            got = _fetch(db, s, at)
            self.loads.append((name, at))
            if at.kind == "ids" and self.scope.kind in ("cell", "station"):
                self.in_view |= set(at.project)
            if os.environ.get("TARES_READS_TRACE"):
                import sys
                print(f"READS load {name} at {at!r} from {_caller()}", file=sys.stderr, flush=True)
            if self.on:
                self.kept[key] = got
            return got

    def _miss(self, name: str, ask: Scope) -> None:
        self.misses.append((name, ask))
        msg = f"{name} asked at {ask!r} by a request read at {self.scope!r}"
        if os.environ.get("TARES_READS_TRACE"):
            import sys
            print(f"READS miss {msg} from {_caller()}", file=sys.stderr, flush=True)
        if strict():
            raise OutsideScope(msg)
        where = f"{name}:{ask.kind}:{self.scope.kind}"
        if where not in _WARNED:
            _WARNED.add(where)
            log.info("a read outside the request's scope: %s", msg)


def _caller() -> str:
    import traceback
    frames = [f for f in traceback.extract_stack() if "/tares" in f.filename and "site-packages" not in f.filename
              and not f.filename.endswith(("read_sets.py", "/store.py", "factory_store.py", "claude_usage_store.py"))]
    return " < ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(frames[-4:]))


DERIVED: dict[str, tuple[str, Callable]] = {}


def derive(name: str, base: str, make: Callable) -> None:
    """A set made in Python from another set's rows (`make(rows) -> list[dict]`): two shapes of one
    statement, such as the docs and the links that put them in projects, read as one join."""
    DERIVED[name] = (base, make)


_FRESH = threading.local()


class FreshLock:
    """A lock under which every read is fresh: a reader asks the database, not the request's sets,
    and keeps nothing (TR-1828). For a check that guards a write (the seats before a person is
    added, a setting read and written back): a set read before the lock was taken may be older
    than a write another request made while this one waited for it."""

    def __init__(self):
        self._lock = threading.RLock()

    def __enter__(self):
        self._lock.acquire()
        _FRESH.depth = getattr(_FRESH, "depth", 0) + 1
        return self

    def __exit__(self, *exc):
        _FRESH.depth -= 1
        self._lock.release()
        return False

    def acquire(self, *a, **kw):
        return self._lock.acquire(*a, **kw)

    def release(self):
        self._lock.release()


# How many write transactions (`SessionStore.begin()`) are open on this thread. A read inside one
# reads the database itself and keeps nothing: what it sees may not be what commits (TR-1830).
WRITING = threading.local()


def current() -> Reads | None:
    got = _CTX.get()
    if got is None or not got.on or getattr(_FRESH, "depth", 0) or getattr(WRITING, "n", 0):
        return None
    return got


def rows(db, name: str, ask: Scope = CELL) -> Rows:
    """The rows of set `name` that `ask` covers: from the request's read when there is one, else
    one statement at `ask`, kept nowhere."""
    ctx = current()
    if name in DERIVED:
        base, make = DERIVED[name]
        if ctx is None:
            return Rows(make(_fetch(db, SETS[base], ask).all))
        key = (id(db), name, "derived", ask)
        got = ctx.kept.get(key)
        src = ctx.rows(db, base, ask)
        if got is None or got[0] is not src:      # made again when its base was read again
            got = (src, Rows(make(src.all)))
            if ctx.on:
                ctx.kept[key] = got
        return got[1]
    if ctx is None:
        return _fetch(db, SETS[name], ask)
    return ctx.rows(db, name, ask)


def keys(values) -> Scope:
    """An ask for the rows of a list of keys (milestone or ticket ids) when no scope says which
    projects they are in."""
    return Scope("keys", project=tuple(sorted({v for v in values if v})))


def ids(projects) -> Scope:
    """An ask for a list of projects (the readers that take one)."""
    ps = tuple(sorted({p for p in projects if p}))
    if len(ps) == 1:
        return PROJECT(ps[0])
    return Scope("ids", project=ps)


# ── the write watcher ──────────────────────────────────────────────────────────────────────────

_READS = re.compile(r"\s*(select|begin|commit|rollback|savepoint|release|pragma|with)\b", re.I)
_CHANGES = re.compile(r"\b(insert|update|delete|merge)\b", re.I)    # inside a WITH


_IN_SET = threading.local()


def statement(sql: str) -> None:
    """Every statement the session store runs passes here: the first that is not a read ends the
    request's context."""
    ctx = _CTX.get()
    if os.environ.get("TARES_READS_TRACE") and ctx is not None and not getattr(_IN_SET, "on", False):
        import sys
        print(f"READS other {' '.join(sql.split())[:90]} from {_caller()}", file=sys.stderr, flush=True)
    if ctx is None or not ctx.on:
        return
    head = _READS.match(sql)
    if head is None or (head.group(1).lower() == "with" and _CHANGES.search(sql)):
        ctx.wrote()


# ── the request ────────────────────────────────────────────────────────────────────────────────

class ReadsMiddleware:
    """Pure ASGI middleware: one read context per HTTP request, closed when it ends. Installed on
    every app, auth on or off."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # only a read request reads through sets: a POST, PUT or DELETE checks what it is about to
        # change against the database itself, never against rows it read before a lock or an await
        if scope["type"] != "http" or scope.get("method") not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        ctx = Reads()
        token = _CTX.set(ctx)
        try:
            await self.app(scope, receive, send)
        finally:
            ctx.off()             # a thread the request started must not go on using it
            _CTX.reset(token)


@contextlib.contextmanager
def reading():
    """A read context for a request that is not a GET and builds its answer from a GET's reads (the
    Report's "Write again", TR-1675), so it asks the database no more often than the GET does. Never
    around a body that checks something and then changes it."""
    ctx = Reads()
    token = _CTX.set(ctx)
    try:
        yield ctx
    finally:
        ctx.off()             # background work the body started must not go on using it
        _CTX.reset(token)


@functools.lru_cache(maxsize=None)
def _signature(fn):
    return inspect.signature(fn, eval_str=True)


def route(scope, arg: str | None = None, ticket_arg: str | None = None):
    """Declare the scope a route reads at: `route(OPEN)`, `route(HANDED)`, `route(PROJECT, "uid")`,
    `route(TICKET, "uid", "ref")`, `route(STATION, "name")`. `scope` is a Scope, one of the
    functions PROJECT, TICKET or STATION with the name of the parameter it takes, or a function of
    the route's parameters that gives the scope (a list that one project narrows)."""
    def deco(fn):
        def scoped(kwargs) -> Scope:
            if isinstance(scope, Scope):
                return scope
            if scope is TICKET:
                # a ticket's page reads its project's rows: bounded by the project, and known
                # before the ticket is (TR-1828)
                return PROJECT(kwargs.get(arg)) if kwargs.get(arg) else CELL
            if scope in (PROJECT, STATION):
                return scope(kwargs.get(arg)) if kwargs.get(arg) else CELL
            return scope(kwargs)         # a route whose scope follows its query: a function of them

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def wrapped(*a, **kw):
                ctx = _CTX.get()
                if ctx is not None:
                    ctx.scope = scoped(kw)
                return await fn(*a, **kw)
        else:
            @functools.wraps(fn)
            def wrapped(*a, **kw):
                ctx = _CTX.get()
                if ctx is not None:
                    ctx.scope = scoped(kw)
                return fn(*a, **kw)
        wrapped.__signature__ = _signature(fn)
        wrapped.reads_scope = scope
        return wrapped
    return deco


