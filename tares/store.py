"""The store: every read and write of the cell, in the session store (P-TR-295, Tares 2.0).

One database holds it all: `tares.sqlite` in the data directory, or the cell's Postgres when
TARES_STATE_DSN is set (`tares.session_store`). Its tables are SQLAlchemy Core definitions
(`session_store/tables.py`) made by its Alembic revisions. All reads and writes go through here; the
MCP server never touches the database directly.
"""
from __future__ import annotations

from collections.abc import Mapping

import contextlib
import hashlib
import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from .envelope import Envelope, now_utc
from .claude_usage_store import ClaudeUsageStore
from .factory import DONE_STATUSES, OPEN_STAGES
from .factory_store import FactoryStore
from . import read_sets as reads
from .read_sets import CELL, PROJECT

from sqlalchemy import (Date, Text, and_, case, cast, delete, func, insert, literal, or_, select,
                        text, update)

from . import session_ingest, session_read
from .session_store import SessionStore
from .session_store.engine import MEMORY, SQLITE_FILE
from .session_store.pr_columns import fill_pr_columns, pr_columns
from .session_store.tables import (merge_records, project_sessions, report_texts,
                                   report_weeks, session_stations, session_states)
from .session_store.tables import settings as settings_table
from .session_store.tables import api_keys as api_keys_table
from .session_store.tables import people as people_table
from .session_store.tables import project_members as members_table
from .session_store.tables import projects as projects_table
from .session_store.tables import project_docs as pdocs_table
from .session_store.tables import project_skills as pskills_table
from .session_store.tables import project_log as plog_table
from .session_store.tables import docs as docs_table
from .session_store.tables import shared_skills as shared_skills_table
from .session_store.tables import github_credentials as github_table
from .session_store.tables import model_usage as usage_table
from .session_store.tables import tickets as tickets_table
from .session_store.tables import pending_writeback as writeback_table
from .session_store.tables import session_archive_parts, session_files, session_said
from .session_store.tables import sessions as sessions_table

# the setting that remembers the deleted private projects (Store.deleted_private_projects); the hourly
# usage labels read it too (claude_usage_hourly.labels)
from . import claude_usage_hourly as hourly  # noqa: E402
from .claude_usage_hourly import DELETED_PRIVATE as _DELETED_PRIVATE  # noqa: E402
_DELETED_PRIVATE_LOCK = threading.Lock()   # two deletes at once must not lose one


def _name_digest(name: str) -> str:
    return hashlib.sha256((name or "").encode()).hexdigest()


def _digest_of(record) -> str:
    """The name's digest in one deleted private project's record (Store._deleted_records)."""
    return record["name"] if isinstance(record, dict) else record


class ReadExclude(dict):
    """One request's `exclude` ({"ids": [hidden project ids], "names": [their names], "shared":
    [...]}): the same dict, with room for what a reader works out from it, so a request that reads
    several times looks each thing up once. `records` is
    the deleted private projects' records as read when the dict was built (None: look them up). It
    belongs to the request that built it: nothing here is kept for the next one."""

    def __init__(self, exclude: dict, records: dict | None = None):
        super().__init__(exclude)
        self.records = records
        self.built: dict = {}


def _file_size(path: str) -> int:
    """Bytes on disk, 0 if the file isn't there (an in-memory db, or a WAL that's checkpointed)."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def month_name(when) -> str:
    """"October" for a date or datetime in October (English whatever the machine's locale)."""
    return _MONTHS[when.month - 1]


def day_month_words(when) -> str:
    """"1 Nov": the day a monthly budget starts again."""
    return f"{when.day} {_MONTHS[when.month - 1][:3]}"


class StoreUnavailable(RuntimeError):
    """The database could not be opened or initialized: a Postgres that does not answer or refuses
    the login, a file that cannot be opened, a full disk. Raised instead of the raw error so taresd
    can start in degraded mode (serve the console and explain itself) rather than exit with a
    traceback."""

    def __init__(self, reason: str, path: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.path = path


# How long one measure of the store's size (`Store.disk_bytes`) is used again: /health, every
# ingest and every scrape ask for it, and on Postgres it is a query
SIZE_FOR = 5.0



from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.sql.functions import FunctionElement  # noqa: E402
from sqlalchemy import Integer  # noqa: E402


class _ByteLength(FunctionElement):
    """The length of a text in bytes (UTF-8), the same on both databases."""
    type = Integer()
    inherit_cache = True


@compiles(_ByteLength, "postgresql")
def _bytes_pg(element, compiler, **kw):
    return "octet_length(%s)" % compiler.process(element.clauses, **kw)


@compiles(_ByteLength)
def _bytes_sqlite(element, compiler, **kw):
    return "length(CAST(%s AS BLOB))" % compiler.process(element.clauses, **kw)


# ── the sets the readers below answer from (TR-1828): each table read once per request ──
# The small tables, read whole: a reader picks its rows in Python, in the order of the statement
# it replaced.
BOUNCE_COLUMNS = ("bounce_count", "bounce_reason", "ladder_step")

reads.define("settings", lambda scope: select(settings_table.c.key, settings_table.c.value))
reads.define("projects", lambda scope: select(projects_table).order_by(
    projects_table.c.created_at, projects_table.c.id))
# the projects with a budget, or a budget question still marked (budget.py, TR-1684)
reads.define("budget_projects", lambda scope: select(
    *Store._project_cols(), projects_table.c.budget_asked_month, projects_table.c.budget_desk_item)
    .where(or_(projects_table.c.budget_usd.is_not(None),
               projects_table.c.budget_asked_month.is_not(None),
               projects_table.c.budget_desk_item.is_not(None)))
    .order_by(projects_table.c.created_at, projects_table.c.id))
reads.define("people", lambda scope: select(people_table).order_by(
    people_table.c.created_at, people_table.c.id))
reads.define("members", lambda scope: select(members_table).order_by(
    members_table.c.added_at, members_table.c.person_id))
reads.define("tickets", lambda scope: reads.where(select(tickets_table), "tickets", scope, tickets_table).order_by(
    *Store._ticket_order()), column="project", station_column="holder")
# docs without their bodies (a body is read for the one doc asked: rule 2's allowance), in the
# title order the database gives, and the links that put them in projects
reads.define("docs_and_links", lambda scope: select(
    *Store._doc_cols(), Store._body_size_of(docs_table.c.body).label("size"),
    pdocs_table.c.project.label("link_project"), pdocs_table.c.created_at.label("linked_at"))
    .select_from(docs_table.outerjoin(pdocs_table, pdocs_table.c.doc == docs_table.c.id))
    .order_by(docs_table.c.title, docs_table.c.id, pdocs_table.c.created_at, pdocs_table.c.project))


def _docs_of(rows: list[dict]) -> list[dict]:
    """One row per doc, in the title order the statement gave."""
    seen: dict[str, dict] = {}
    for r in rows:
        if r["id"] not in seen:
            seen[r["id"]] = {k: v for k, v in r.items() if k not in ("link_project", "linked_at")}
    return list(seen.values())


def _links_of(rows: list[dict]) -> list[dict]:
    """One row per (project, doc) link."""
    return [{"project": r["link_project"], "doc": r["id"], "created_at": r["linked_at"]}
            for r in rows if r["link_project"] is not None]


reads.derive("docs", "docs_and_links", _docs_of)
reads.derive("doc_links", "docs_and_links", _links_of)
reads.define("github_credentials", lambda scope: select(github_table).order_by(github_table.c.name))
reads.define("skills", lambda scope: select(pskills_table.c.project, pskills_table.c.skill,
                                            pskills_table.c.created_at).order_by(
    pskills_table.c.created_at, pskills_table.c.skill))


class Store(FactoryStore, ClaudeUsageStore):
    def __init__(self, data_dir: str = ".", state_dsn: str | None = None):
        # Everything is in the session store: `tares.sqlite` in `data_dir`, or the Postgres of
        # `state_dsn`. A read is the session store's own read transaction and takes no lock
        # (`_sread`). A write takes `_swrite`, one lock in this process, so a step that reads and
        # then writes, in one transaction or several, is not run in between another one's; between
        # processes the database decides (BEGIN IMMEDIATE on SQLite, the numbering locks on Postgres).
        self._sread = contextlib.nullcontext()
        self._swrite = reads.FreshLock()   # its reads are fresh: they guard a write (TR-1828)
        # ticket -> its last move of the stage since this process started: the status that asks for, the
        # ticket systems it was left waiting for, and whether it was written (see `status_written`). In
        # memory, as the requests that ask for it are; what is left after a stop is the waiting row
        self._status_moves: dict[str, dict] = {}
        # held by append across a batch's write to the session store, so a refused batch is taken
        # back before the next one is numbered
        self._sess_lock = threading.Lock()
        self._challenges_unreadable: set = set()    # challenger lines already logged as unreadable
        self._size: tuple | None = None             # (when, the sizes) of the last measure
        self.data_dir = data_dir                    # ":memory:" for a store with no file
        self.state_dsn = state_dsn
        where = "the state database" if state_dsn else (
            "memory" if data_dir == MEMORY else os.path.join(os.path.abspath(data_dir), SQLITE_FILE))
        try:
            if data_dir != MEMORY and not state_dsn:
                os.makedirs(data_dir, exist_ok=True)
            self.sessions_db = SessionStore(
                MEMORY if data_dir == MEMORY else os.path.abspath(data_dir), state_dsn or None)
            self.sessions_db.upgrade()
            self._upgrade()
        except Exception as e:
            raise StoreUnavailable(f"cannot open the database in {where}: {e}", where) from e

    def close(self) -> None:
        """Let go of the session store's connections, after the ten minute pass has stopped."""
        stop = getattr(self, "_reconcile_stop", None)
        if stop is not None:
            stop.set()          # the ten minute pass (session_ingest._cycle) ends
        th = getattr(self, "_reconcile_thread", None)
        if th is not None and th is not threading.current_thread():
            th.join(60)
        sessions_db = getattr(self, "sessions_db", None)
        if sessions_db is not None:
            sessions_db.close()

    def _upgrade(self) -> None:
        """The data upgrades every open runs; each is idempotent."""
        self._factory_upgrade()
        self._ticket_pr_columns()
        self._people_upgrade()
        self._claude_usage_reprice()

    def _ticket_pr_columns(self) -> None:
        """tickets.pr_repo and pr_number say what `pr` says (TR-1614). A release before them writes
        `pr` and knows nothing of the two columns (a cell rolled back and up again), so every start
        repairs the rows that differ."""
        with self._swrite, self.sessions_db.begin() as conn:
            fill_pr_columns(conn)

    def _people_upgrade(self) -> None:
        """The person `local` always exists: the one person of a cell with auth off, and the one
        an unbound key acts as while nobody else is on the cell."""
        with self.sessions_db.begin() as conn:
            conn.execute(self.sessions_db.upsert(people_table).values(
                id="local", name="You", email=None, emails=[], github=None, is_admin=True,
                created_at=now_utc(), created_via="boot").on_conflict_do_nothing(
                index_elements=["id"]))

    def projects_using(self, kind: str, name: str) -> list[str]:
        """The projects that include the doc (`kind` "doc") or use the skill ("skill") of that
        name, oldest first."""
        if kind not in ("doc", "skill"):
            raise ValueError(f"no project part of kind {kind!r}")
        t, col = (pdocs_table, pdocs_table.c.doc) if kind == "doc" else (
            pskills_table, pskills_table.c.skill)
        with self.sessions_db.read() as conn:
            return list(conn.execute(
                select(t.c.project).where(col == name).order_by(t.c.created_at, t.c.project)
            ).scalars())

    def ping(self) -> None:
        """Cheapest possible liveness probe for /health: one SELECT 1 in the session store. Raises
        whatever the database raises when it has gone away underneath us."""
        with self.sessions_db.read() as conn:
            conn.execute(text("SELECT 1")).scalar()

    def _sizes(self) -> dict:
        """{"db": the store's own bytes (the SQLite file, or the tables of this cell's Postgres
        schema, indexes and TOAST included, so cells sharing one database are measured apart),
        "wal": the SQLite WAL, "archive": the bytes of the archived parts, "lines": the lines the
        sessions hold}. Measured at most once every SIZE_FOR seconds: two SUMs over `sessions` and
        `session_archive_parts` (one row per session or part); `session_lines` is never read."""
        now = time.monotonic()
        if self._size is not None and now - self._size[0] < SIZE_FOR:
            return self._size[1]
        db = self.sessions_db
        with db.read() as conn:
            if db.dialect == "postgresql":
                own = int(conn.execute(text(
                    "SELECT coalesce(sum(pg_total_relation_size(c.oid)), 0) FROM pg_class c"
                    " JOIN pg_namespace n ON n.oid = c.relnamespace"
                    " WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'm')")).scalar_one())
                wal = 0
            elif self.data_dir == MEMORY:
                own = wal = 0
            else:
                f = os.path.join(os.path.abspath(self.data_dir), SQLITE_FILE)
                own, wal = _file_size(f), _file_size(f + "-wal")
            archive = int(conn.execute(select(func.coalesce(func.sum(
                session_archive_parts.c.bytes), 0))).scalar_one())
            lines = int(conn.execute(select(func.coalesce(func.sum(
                sessions_table.c.line_count), 0))).scalar_one())
        out = {"db": own, "wal": wal, "archive": archive, "lines": lines}
        self._size = (now, out)
        return out

    def disk_bytes(self) -> int:
        """What the cell stores, measured against its limit: the session store (the SQLite file and
        its WAL, or this cell's Postgres schema) plus the archive."""
        z = self._sizes()
        return z["db"] + z["wal"] + z["archive"]

    # ── ingest ──────────────────────────────────────────────────────────────
    def append(self, envelopes: list[Envelope]) -> None:
        """Store a batch: its claude_code lines in the session store (`session_ingest.record_first`,
        which raises `session_ingest.LinesNotStored` when it took none of them), and the
        challenger's lines in `challenges`. A line of no session is not kept."""
        if not envelopes:
            return
        cc = session_ingest.claude_code_lines(self, envelopes)
        if cc:
            with self._sess_lock:
                try:
                    session_ingest.record_first(self, cc)
                except session_ingest.LinesNotStored:
                    # a challenger line is sent once, with no retry, so its verdict is still
                    # written (a repeat is skipped). While the store takes no write it is lost,
                    # said in the log and counted: accepted (decision A9)
                    self._keep_challenges(envelopes)
                    raise
        self._keep_challenges(envelopes)

    def start_session_reconcile(self):
        """Start the ten minute pass over the session store (`session_ingest.start_reconcile`)."""
        return session_ingest.start_reconcile(self)

    def _keep_challenges(self, envelopes) -> None:
        # the challenger's lines go to `challenges`: after the batch's lines were stored, or when
        # the batch was refused. One that cannot be written is lost: the challenger sends a line
        # once, so it is said in the log and counted (`tares_challenges_lost_total`).
        ch = [(e.source, e.key_value or "", e.event_time, e.event_type,
               str((e.labels or {}).get("branch") or ""),
               None if (e.labels or {}).get("tares_project") is None
               else str(e.labels["tares_project"]),
               json.dumps(e.payload)) for e in envelopes if e.event_type in self.CHALLENGE_TYPES]
        if ch:
            try:
                with self._swrite:
                    self._record_challenges(ch)
            except Exception as ex:   # never fail an ingest, or hide why one was refused, for this
                self._challenges_not_kept(ch, ex)

    def projects_of_sessions(self, sessions: list[str]) -> set[str]:
        """The projects any of the sessions is linked to."""
        out: set[str] = set()
        for i in range(0, len(sessions), 500):
            with self.sessions_db.read() as conn:
                out.update(r[0] for r in conn.execute(
                    select(project_sessions.c.project).where(
                        project_sessions.c.session.in_(sessions[i:i + 500]))))
        return out

    # ── model-usage ledger (the cell's Anthropic spend meter) ─────────────────
    def record_model_usage(self, surface: str, agent: str, run_id: str, model: str, calls: int,
                           input_tokens: int, output_tokens: int,
                           cache_creation_input_tokens: int = 0,
                           cache_read_input_tokens: int = 0,
                           cost_usd: float | None = None,
                           key_source: str | None = None,
                           provider: str | None = None) -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(usage_table).values(
                id="mu_" + uuid.uuid4().hex[:12], ts=now_utc(), surface=surface, agent=agent,
                run_id=run_id, model=model, calls=calls, input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_creation_input_tokens=cache_creation_input_tokens,
                cache_read_input_tokens=cache_read_input_tokens, cost_usd=cost_usd,
                key_source=key_source or None, provider=provider or None))
        from . import metrics
        metrics.model_usage(provider, surface, calls, input_tokens, output_tokens, cost_usd)

    def model_usage_summary(self, days: int = 30) -> dict:
        """All-time totals plus a per-day tail over the ledger. The shape a credits poller needs:
        totals to enforce against, days to draw a burn-down. `uncosted_calls` counts rows whose
        model had no known price, so the cost total is understood as a floor."""
        u = usage_table
        agg = [func.coalesce(func.sum(u.c.calls), 0), func.coalesce(func.sum(u.c.input_tokens), 0),
               func.coalesce(func.sum(u.c.output_tokens), 0),
               func.coalesce(func.sum(u.c.cache_creation_input_tokens), 0),
               func.coalesce(func.sum(u.c.cache_read_input_tokens), 0), func.sum(u.c.cost_usd),
               func.coalesce(func.sum(u.c.calls).filter(u.c.cost_usd.is_(None)), 0)]

        def shape(r) -> dict:
            return {"calls": int(r[0]), "input_tokens": int(r[1]), "output_tokens": int(r[2]),
                    "cache_creation_input_tokens": int(r[3]),
                    "cache_read_input_tokens": int(r[4]),
                    "cost_usd": float(r[5]) if r[5] is not None else None,
                    "uncosted_calls": int(r[6])}

        key_source = func.coalesce(u.c.key_source, "unknown")
        provider = func.coalesce(u.c.provider, "anthropic")
        # the day a row was written, in UTC
        day = (cast(func.timezone("UTC", u.c.ts), Date) if self.sessions_db.dialect == "postgresql"
               else func.date(u.c.ts))
        since = now_utc() - timedelta(days=int(days))
        with self.sessions_db.read() as conn:
            total = conn.execute(select(*agg)).one()
            surfaces = conn.execute(select(u.c.surface, *agg).group_by(u.c.surface)).all()
            # Which key paid: the boundary a hosted trial is enforced against ('unknown' holds
            # rows from before attribution existed).
            key_sources = conn.execute(select(key_source, *agg).group_by(key_source)).all()
            # Which provider served it: rows from before providers existed were all Anthropic.
            providers = conn.execute(select(provider, *agg).group_by(provider)).all()
            daily = conn.execute(select(day.label("day"), *agg).where(u.c.ts > since)
                                 .group_by(day).order_by(day)).all()
        return {
            "total": shape(total),
            "by_surface": {r[0]: shape(r[1:]) for r in surfaces},
            "by_key_source": {r[0]: shape(r[1:]) for r in key_sources},
            "by_provider": {r[0]: shape(r[1:]) for r in providers},
            "days": [{"day": str(r[0]), **shape(r[1:])} for r in daily],
            "window_days": int(days),
        }

    # ── settings (instance config set from the console) ───────────────────────
    # `settings` lives in the session store (TR-1480). These methods take no lock, so they are safe
    # from inside one.
    def _rows(self, name: str, ask=CELL) -> "reads.Rows":
        """The rows of set `name` for `ask`: the request's set when there is one (TR-1828)."""
        return reads.rows(self.sessions_db, name, ask)

    def get_setting(self, key: str) -> str | None:
        r = self._rows("settings").one("key", key)
        return r["value"] if r else None

    def set_setting(self, key: str, value: str | None) -> None:
        with self.sessions_db.begin() as conn:
            if value is None:
                conn.execute(delete(settings_table).where(settings_table.c.key == key))
                return
            stmt = self.sessions_db.upsert(settings_table).values(
                key=key, value=value, updated_at=now_utc())
            conn.execute(stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at}))

    def change_setting(self, key: str, decide) -> str | None:
        """Read `key` and write what `decide(its value now, or None)` answers, as one step: no other
        change of the key falls between the read and the write. In this process `_swrite` holds the
        others off; between processes the database does (SQLite: `begin()` takes the one write lock
        before the read; Postgres: a lock on the key until the transaction ends). The read is the
        database's own, never a request's sets. `decide` answering None leaves the value as it is.
        Returns the value the key has afterwards. Unlike `set_setting` this takes `_swrite`: never
        call it from inside a step that holds a transaction open."""
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, f"setting:{key}")
            row = conn.execute(select(settings_table.c.value).where(settings_table.c.key == key)).first()
            current = row[0] if row else None
            new = decide(current)
            if new is None or new == current:
                return current
            stmt = self.sessions_db.upsert(settings_table).values(key=key, value=new, updated_at=now_utc())
            conn.execute(stmt.on_conflict_do_update(
                index_elements=["key"],
                set_={"value": stmt.excluded.value, "updated_at": stmt.excluded.updated_at}))
            return new

    def _set_setting_once(self, key: str, value: str) -> None:
        """Set `key` unless it already has a value: the marker of a one-time upgrade."""
        with self.sessions_db.begin() as conn:
            conn.execute(self.sessions_db.upsert(settings_table).values(
                key=key, value=value, updated_at=now_utc()).on_conflict_do_nothing(
                index_elements=["key"]))

    # ── projects ──
    def create_project(self, uid: str, name: str, status: str = "active",
                       goal: str | None = None, lead_person_id: str | None = None,
                       icon: str | None = None) -> None:
        ts = now_utc()
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(projects_table).values(
                id=uid, name=name, status=status, created_at=ts, updated_at=ts,
                goal=goal or None, lead_person_id=lead_person_id or None, scope="team",
                icon=icon or None))
        # an id made again (a delete that was undone puts it back) is no deleted project
        self._change_deleted_private(lambda d: d.pop(uid, None))

    def update_project(self, uid: str, status: str | None = None, name: str | None = None,
                       goal: str | None = "") -> None:
        """goal: "" (default) leaves it unchanged; None clears it; a string sets it."""
        vals: dict = {"updated_at": now_utc()}
        if goal != "":
            vals["goal"] = goal
        if status is not None:
            vals["status"] = status
        if name is not None:
            vals["name"] = name
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(**vals))

    @staticmethod
    def _project_row(r) -> dict:
        return {"id": r["id"], "name": r["name"], "status": r["status"], "created_at": r["created_at"],
                "updated_at": r["updated_at"], "goal": r["goal"], "kind": r["kind"],
                "lead_person_id": r["lead_person_id"], "scope": r["scope"] or "team", "icon": r["icon"],
                "budget_usd": r["budget_usd"]}

    @staticmethod
    def _project_cols():
        t = projects_table
        return (t.c.id, t.c.name, t.c.status, t.c.created_at, t.c.updated_at, t.c.goal, t.c.kind,
                t.c.lead_person_id, t.c.scope, t.c.icon, t.c.budget_usd)

    def _projects(self) -> list[dict]:
        """Every project's row, oldest first, from the request's `projects` set."""
        return self._rows("projects").all

    def list_projects(self, *, kind=None, status_in=None, status_not_in=None, ids=None,
                      exclude_ids=None) -> list[dict]:
        """Every project, oldest first, or only those that match: `kind`, a status in or not in a
        list (a project with no status is not in any list), `ids` (an empty list gives none) and
        `exclude_ids`. With no argument it is every project."""
        if ids is not None and not list(ids):
            return []
        if status_in is not None and not list(status_in):
            return []
        want = set(ids) if ids is not None else None
        notin = set(status_not_in or ())
        isin = set(status_in) if status_in is not None else None
        drop = set(exclude_ids or ())
        return [self._project_row(r) for r in self._projects()
                if (kind is None or r["kind"] == kind)
                and (isin is None or r["status"] in isin)
                and (not notin or r["status"] is None or r["status"] not in notin)
                and (want is None or r["id"] in want) and r["id"] not in drop]

    def project_names(self) -> dict[str, str]:
        """{project id: name} for every project, in one query."""
        return {r["id"]: r["name"] for r in self._projects()}

    # Licence-independent by design (TR-915): never consult licence or team here.
    def private_projects(self) -> list[dict]:
        """The private projects, as {id, name, scope}: the one small query every cell-wide read
        runs to learn whether it has anything to hide (usually it has not)."""
        return [{"id": r["id"], "name": r["name"], "scope": "private"} for r in self._projects()
                if r["scope"] == "private"]

    # ── private projects that were deleted (TR-1697) ──────────────────────────
    # Their cost counts in no total and what they recorded stays unread (TR-1708), so Tares has
    # to remember which they were: {id: {name: a digest of the name, at: when it was deleted,
    # sources: the ones only it had}}. A record from before that is the digest alone. The digest
    # is only there to know a line stamped with the name.
    def _deleted_records(self) -> dict:
        return json.loads(self.get_setting(_DELETED_PRIVATE) or "{}")

    def deleted_private_projects(self) -> dict[str, str]:
        """{id: the digest of the name} of the deleted private projects."""
        return {uid: _digest_of(r) for uid, r in self._deleted_records().items()}

    def _change_deleted_private(self, change) -> None:
        with _DELETED_PRIVATE_LOCK:
            have = self._deleted_records()
            new = dict(have)
            change(new)
            if new != have:
                self.set_setting(_DELETED_PRIVATE, json.dumps(new, sort_keys=True) if new else None)

    # Licence-independent by design (TR-915): never consult licence or team here.
    def private_and_deleted(self) -> tuple[list[dict], set[str]]:
        """`private_projects()` and the ids of the deleted private projects, in one query."""
        private, deleted, _ = self.private_and_records()
        return private, deleted

    # Licence-independent by design (TR-915): never consult licence or team here.
    def private_and_records(self) -> tuple[list[dict], set[str], dict]:
        """`private_and_deleted()` and the records it read them from (`_deleted_records`)."""
        private = self.private_projects()
        records = self._deleted_records()
        # one that is still there (its delete stopped half way) is still its members' to see
        return private, set(records) - {p["id"] for p in private}, records

    @staticmethod
    def deleted_private_ref(ref: str, deleted: dict[str, str]) -> str | None:
        """The one of `deleted` (`deleted_private_projects`) that `ref`, an id or a name, stood
        for."""
        if ref in deleted:
            return ref
        digest = _name_digest(ref)
        return next((uid for uid, d in deleted.items() if d == digest), None)

    def usage_project(self, ref: str, session: str = "") -> str | None:
        """The project a recorded line's `tares_project` (an id or a name) stands for: the one
        with that id; else the deleted private one of that name the line's `session` is tied to;
        else the one of that name there is; else the deleted private one it named."""
        p = self.get_project(ref)
        if p:
            return p["id"]
        deleted = self.deleted_private_projects()
        digest = _name_digest(ref)
        named = {uid for uid, d in deleted.items() if d == digest}
        tied = named & set(self.session_projects(session)) if named and session else set()
        if tied:
            return min(tied)
        p = self.get_project_by_name(ref)
        return p["id"] if p else self.deleted_private_ref(ref, deleted)

    def get_project(self, uid: str) -> dict | None:
        r = self._rows("projects").one("id", uid)
        return self._project_row(r) if r else None

    # ── who a project belongs to: its lead, its scope and its members (TR-623) ──
    def set_project_lead(self, uid: str, person_id: str | None) -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                lead_person_id=person_id or None))

    def set_project_icon(self, uid: str, icon: str | None) -> None:
        """Set or clear a project's icon. Not `updated_at`: an icon is not activity on the project,
        and the Projects list sorts by activity."""
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                icon=icon or None))

    def set_project_budget(self, uid: str, budget_usd: float | None) -> None:
        """Set a project's monthly budget in dollars (budget.py), or clear it with None. A budget
        is a finite number above 0. Not `updated_at`, as for the icon."""
        if budget_usd is not None:
            wrong = ValueError("a budget is a number of dollars above 0, or null to clear it")
            if isinstance(budget_usd, bool) or not isinstance(budget_usd, (int, float)):
                raise wrong
            try:
                budget_usd = float(budget_usd)
            except OverflowError:   # a whole number too long for a float
                raise wrong from None
            if not (math.isfinite(budget_usd) and budget_usd > 0):
                raise wrong
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                budget_usd=budget_usd))

    def budget_projects(self, uid: str | None = None) -> list[dict]:
        """The rows of the projects that have a budget or a budget question still marked
        (budget.py), each with `budget_asked_month` and `budget_desk_item`; `uid` gives that
        project's alone."""
        if uid is not None:
            # one project: its own row, cut in SQL, not the whole set of budgeted projects
            t = projects_table
            with self.sessions_db.read() as conn:
                found = conn.execute(select(*self._project_cols(), t.c.budget_asked_month, t.c.budget_desk_item).where(
                    t.c.id == uid, or_(t.c.budget_usd.is_not(None), t.c.budget_asked_month.is_not(None),
                                       t.c.budget_desk_item.is_not(None)))).fetchall()
            rows = [r._mapping for r in found]
        else:
            rows = self._rows("budget_projects").all
        return [{**self._project_row(r), "budget_asked_month": r["budget_asked_month"],
                 "budget_desk_item": r["budget_desk_item"]} for r in rows]

    def set_project_budget_mark(self, uid: str, month: str | None, desk_item: str | None) -> None:
        """The month ("YYYY-MM") the budget question was last asked in and its desk item; both
        None once the project is no longer over."""
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                budget_asked_month=month, budget_desk_item=desk_item))

    def set_project_scope(self, uid: str, scope: str) -> None:
        if scope not in ("team", "private"):
            raise ValueError("scope is team or private")
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                scope=scope))

    # The member list lives in the session store (TR-1608), like settings: no lock
    # is taken, so these are safe from inside one.
    def add_project_member(self, uid: str, person_id: str, added_by: str | None = None,
                           reason: str = "manual") -> bool:
        """Put a person on the project. True when the row was written: a new member, or a person
        who had joined by themselves and is now added (`manual` or `ticket`). Otherwise False,
        and a second add changes nothing: the first reason stays."""
        if reason not in ("manual", "ticket", "self"):
            raise ValueError("reason is manual, ticket or self")
        t = members_table
        row = {"added_by": added_by or None, "added_at": now_utc(), "reason": reason}
        stmt = self.sessions_db.upsert(t).values(project=uid, person_id=person_id, **row)
        key = [t.c.project, t.c.person_id]
        if reason == "self":
            stmt = stmt.on_conflict_do_nothing(index_elements=key)
        else:       # one statement, so an add racing a join still ends as an added member
            stmt = stmt.on_conflict_do_update(index_elements=key, set_=row, where=t.c.reason == "self")
        with self.sessions_db.begin() as conn:
            # RETURNING, not rowcount: Postgres reports -1 for an insert that skipped on conflict
            return conn.execute(stmt.returning(t.c.person_id)).first() is not None

    def remove_project_member(self, uid: str, person_id: str) -> bool:
        """True when they were a member (a stored one; the lead is not)."""
        with self.sessions_db.begin() as conn:
            done = conn.execute(delete(members_table).where(
                members_table.c.project == uid, members_table.c.person_id == person_id))
        return done.rowcount > 0

    @staticmethod
    def _member_row(r) -> dict:
        return {"person_id": r["person_id"], "added_by": r["added_by"], "added_at": r["added_at"],
                "reason": r["reason"]}

    # Which rows of project_members count, for every read of them: someone who joined by
    # themselves is a member while the project is a team project, and not once it is private.
    _MEMBER_ROW = or_(func.coalesce(members_table.c.reason, "") != "self",
                      ~select(projects_table.c.id).where(
                          projects_table.c.id == members_table.c.project,
                          projects_table.c.scope == "private").exists())

    def _member_rows(self, uid: str) -> list[dict]:
        """The project's rows of project_members that count (_MEMBER_ROW), oldest first."""
        private = (self._rows("projects").one("id", uid) or {}).get("scope") == "private"
        return [r for r in self._rows("members").where("project", uid)
                if (r["reason"] or "") != "self" or not private]

    def list_project_members(self, uid: str) -> list[dict]:
        """The people on the project besides its lead, oldest first: {person_id, added_by,
        added_at, reason}."""
        return [self._member_row(r) for r in self._member_rows(uid)]

    def members_by_project(self, uids: list[str]) -> dict[str, list[dict]]:
        """{project: its members as list_project_members gives them} for `uids`, in one query."""
        out: dict[str, list[dict]] = {}
        for uid in sorted({u for u in uids if u}):
            rows = self._member_rows(uid)
            if rows:
                out[uid] = [self._member_row(r) for r in rows]
        return out

    # Licence-independent by design (TR-915): never consult licence or team here.
    def is_project_member(self, uid: str, person_id: str | None) -> bool:
        """The project's lead, or a person on its member list. Someone who joined by themselves
        counts while the project is a team project."""
        return self._leads_or_on(uid, person_id, lambda r, p: (r["reason"] or "") != "self"
                                 or (p or {}).get("scope") != "private")

    # Licence-independent too: what a person who joined by themselves does not get.
    def is_added_member(self, uid: str, person_id: str | None) -> bool:
        """The project's lead, or a member someone put on it (`manual` or `ticket`), as opposed to
        one who joined by themselves. This is who gets the project's secrets."""
        return self._leads_or_on(uid, person_id, lambda r, p: (r["reason"] or "") != "self")

    # Licence-independent too: the member half of "which projects are mine" (TR-1845).
    def member_projects(self, person_id: str | None) -> set[str]:
        """The projects `person_id` is on the member list of, by is_project_member's rule (someone
        who joined by themselves counts while the project is a team project): two small reads, the
        projects and the member rows, and no ticket."""
        if not person_id:
            return set()
        private = {r["id"] for r in self._projects() if r["scope"] == "private"}
        return {r["project"] for r in self._rows("members").where("person_id", person_id)
                if (r["reason"] or "") != "self" or r["project"] not in private}

    def _leads_or_on(self, uid: str, person_id: str | None, counts) -> bool:
        """The person is the project's lead, or has a member row that `counts`."""
        if not person_id:
            return False
        p = self._rows("projects").one("id", uid)
        if p and p["lead_person_id"] == person_id:
            return True
        return any(r["person_id"] == person_id and counts(r, p)
                   for r in self._rows("members").where("project", uid))

    def set_project_kind(self, uid: str, kind: str | None) -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                kind=kind or None))

    def get_project_by_name(self, name: str) -> dict | None:
        return next((u for u in self.list_projects() if u["name"] == name), None)

    def delete_project(self, uid: str) -> None:
        milestones = [m["id"] for m in self.list_milestones(uid)]
        gone = self.get_project(uid)
        private = bool(gone) and gone["scope"] == "private"
        if private:   # remembered before anything goes, so its cost is never counted in between
            at = now_utc().isoformat()

            def remember(d):
                had = d.get(uid)   # an earlier delete (before TR-1811) may have named sources
                had = had.get("sources", []) if isinstance(had, dict) else []
                d[uid] = {"name": _name_digest(gone["name"]), "at": at, "sources": sorted(had)}
            self._change_deleted_private(remember)
        with self._swrite:
            # the state rows first: a delete that stops half way leaves session rows with no
            # project, which every reader ignores
            # its keys stop working (TR-335)
            # (the keys, members and the project's own rows are in the session store, a second
            # database: a crash between the two leaves a project whose keys are revoked and whose
            # rows remain, and a second delete finishes it; the project row goes last)
            with self.sessions_db.begin() as conn:
                conn.execute(update(api_keys_table).where(
                    api_keys_table.c.project == uid, api_keys_table.c.revoked_at.is_(None)
                ).values(revoked_at=now_utc()))
            with self.sessions_db.begin() as conn:
                conn.execute(delete(pdocs_table).where(pdocs_table.c.project == uid))
                conn.execute(delete(pskills_table).where(pskills_table.c.project == uid))
            with self.sessions_db.begin() as conn:
                conn.execute(delete(members_table).where(members_table.c.project == uid))
            self._forget_unused_skills()   # a skill another project uses stays
            self._forget_unused_docs()     # so does a doc
            with self.sessions_db.begin() as conn:
                # the write-backs waiting for its tickets go before the tickets that name them
                conn.execute(delete(writeback_table).where(writeback_table.c.ticket.in_(
                    select(tickets_table.c.id).where(tickets_table.c.project == uid))))
                conn.execute(delete(tickets_table).where(tickets_table.c.project == uid))
            self._factory_forget_project(uid)
            with self.sessions_db.begin() as conn:
                conn.execute(delete(plog_table).where(plog_table.c.project == uid))
                conn.execute(delete(projects_table).where(projects_table.c.id == uid))
        self._usage_forget_project(uid, private)   # before a team project's links go, below
        over = sorted({uid, *self.deleted_private_projects()})   # their links keep no state
        with self.sessions_db.begin() as conn:
            hourly.hold(self, conn)
            # a private project's session links stay (TR-1708): they mark what its sessions
            # recorded as not to be read, by the same tests as while it was there
            if not private:
                # the sessions that counted for it through a link count by their other links now: their
                # hourly totals are labelled again in this transaction (TR-1857)
                unlinked = conn.execute(select(project_sessions.c.session).where(
                    project_sessions.c.project == uid)).scalars().all()
                covered = hourly.lock_covered(self, conn, unlinked)
                conn.execute(delete(project_sessions).where(project_sessions.c.project == uid))
                hourly.relabel(conn, covered)
            # its weekly figures (report.py); a pass running now sees the project gone, above
            conn.execute(delete(report_weeks).where(report_weeks.c.project == uid))
            conn.execute(delete(merge_records).where(merge_records.c.project == uid))
            # a crew station's session serves every project: its state stays
            linked = select(project_sessions.c.session).where(project_sessions.c.project.not_in(over))
            conn.execute(delete(session_states).where(
                session_states.c.session.not_in(linked),
                session_states.c.session.not_in(select(session_stations.c.session))))
            conn.execute(delete(report_texts).where(report_texts.c.kind == "milestone",
                                                    report_texts.c.key.in_(milestones)))

    # ── texts Tares writes from its figures (TR-1645, report_words.py) ──
    def get_report_text(self, kind: str, key: str) -> dict | None:
        t = report_texts
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.text, t.c.source, t.c.figures, t.c.written_at).where(
                t.c.kind == kind, t.c.key == key)).first()
        return ({"kind": kind, "key": key, "text": r[0], "source": r[1],
                 "figures": json.loads(r[2]) if r[2] else {}, "written_at": r[3]} if r else None)

    def put_report_text(self, kind: str, key: str, text: str, source: str, figures: dict,
                        written_at, replace: bool = False) -> None:
        """Keep a text. The first one written for a kind and key stays, unless `replace`."""
        values = {"text": text, "source": source,
                  "figures": json.dumps(figures, ensure_ascii=False), "written_at": written_at}
        stmt = self.sessions_db.upsert(report_texts).values(kind=kind, key=key, **values)
        on = [report_texts.c.kind, report_texts.c.key]
        stmt = (stmt.on_conflict_do_update(index_elements=on, set_=values) if replace
                else stmt.on_conflict_do_nothing(index_elements=on))
        with self.sessions_db.begin() as conn:
            conn.execute(stmt)

    def list_project_skills(self, uid: str) -> list[dict]:
        """The skills the project uses, as {kind "skill", key "skill:<name>", name, created_at},
        oldest first: the `objects` of the project's card."""
        return [{"kind": "skill", "key": f"skill:{r['skill']}", "name": r["skill"],
                 "created_at": r["created_at"]} for r in self._rows("skills").where("project", uid)]

    # ── skills (TR-332): parts of the cell (P-TR-216), used by projects; validated by
    # tares/skills.py before they get here ──
    def _body_size(self, col):
        """The size of a text column in bytes (UTF-8), the same on both engines."""
        return self._body_size_of(col)

    @staticmethod
    def _body_size_of(col):
        """`_body_size` for a statement built before the dialect is known: octet_length on
        Postgres, length of the bytes on SQLite, compiled for whichever runs it."""
        return _ByteLength(col)

    def list_skills(self, project: str) -> list[dict]:
        """The skills a project uses, without their bodies: name, description, updated_at, size
        (bytes of the body)."""
        s, o = shared_skills_table, pskills_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(
                select(s.c.name, s.c.description, s.c.updated_at, self._body_size(s.c.body))
                .select_from(s.join(o, o.c.skill == s.c.name))
                .where(o.c.project == project).order_by(s.c.name)).all()
        return [{"name": r[0], "description": r[1], "updated_at": r[2], "size": int(r[3] or 0)}
                for r in rows]

    def list_all_skills(self) -> list[dict]:
        """Every skill on the cell with its body, the project that made it (`project`) and the
        projects that use it (`projects`)."""
        s, o = shared_skills_table, pskills_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(s.c.name, s.c.description, s.c.body, s.c.made_by)
                                .order_by(s.c.name)).all()
            users = conn.execute(select(o.c.skill, o.c.project)).all()
        by: dict[str, list] = {}
        for n, u in users:
            by.setdefault(n, []).append(u)
        return [{"project": r[3], "name": r[0], "description": r[1], "body": r[2],
                 "projects": sorted(by.get(r[0], []))} for r in rows]

    def get_skill(self, project: str | None, name: str) -> dict | None:
        """A skill the project uses (any project, with None)."""
        s, o = shared_skills_table, pskills_table
        with self.sessions_db.read() as conn:
            if project is not None and conn.execute(select(o.c.skill).where(
                    o.c.project == project, o.c.skill == name)).first() is None:
                return None
            r = conn.execute(select(s.c.name, s.c.description, s.c.body, s.c.created_at,
                                    s.c.updated_at).where(s.c.name == name)).first()
        return ({"name": r[0], "description": r[1], "body": r[2], "created_at": r[3],
                 "updated_at": r[4]} if r else None)

    def _use_skill(self, conn, project: str, name: str) -> bool:
        """The project uses the skill; True when it did not before. Runs in `conn`, a session
        store transaction."""
        o = pskills_table
        if conn.execute(select(o.c.skill).where(
                o.c.project == project, o.c.skill == name)).first() is not None:
            return False
        conn.execute(self.sessions_db.upsert(o).values(
            project=project, skill=name, created_at=now_utc()).on_conflict_do_nothing())
        return True

    def use_skill(self, project: str, name: str) -> bool:
        """A skill already on the cell, used by one more project. False when there is no such
        skill; the project already using it is fine."""
        with self.sessions_db.begin() as conn:
            if conn.execute(select(shared_skills_table.c.name).where(
                    shared_skills_table.c.name == name)).first() is None:
                return False
            self._use_skill(conn, project, name)
        return True

    def upsert_skill(self, project: str, name: str, description: str, body: str,
                     updated_by: str | None = None) -> bool:
        """Create or replace the skill (shared: every project that uses it sees the change), and
        have the project use it. Returns True when the project did not have it before.
        `updated_by` is who changed it, when a person did (a page, TR-753); NULL otherwise."""
        ts = now_utc()
        t = shared_skills_table
        # the write lock: on Postgres a delete_skill beside this could drop the skill just written
        with self._swrite, self.sessions_db.begin() as conn:
            ins = self.sessions_db.upsert(t).values(
                name=name, description=description, body=body, made_by=project, created_at=ts,
                updated_at=ts, updated_by=updated_by)
            conn.execute(ins.on_conflict_do_update(index_elements=["name"], set_={
                "description": ins.excluded.description, "body": ins.excluded.body,
                "updated_at": ins.excluded.updated_at, "updated_by": ins.excluded.updated_by}))
            return self._use_skill(conn, project, name)

    def delete_skill(self, project: str, name: str) -> bool:
        """The project stops using the skill; the skill goes when no project uses it any more.
        Returns whether the project had it."""
        o = pskills_table
        with self._swrite, self.sessions_db.begin() as conn:
            had = conn.execute(select(o.c.skill).where(
                o.c.project == project, o.c.skill == name)).first()
            conn.execute(delete(o).where(o.c.project == project, o.c.skill == name))
            self._forget_unused_skills(conn)
        return had is not None

    def _forget_unused_skills(self, conn=None) -> None:
        """Skills no project uses any more go. `conn`: the session store transaction to run in."""
        s, o = shared_skills_table, pskills_table
        stmt = delete(s).where(s.c.name.not_in(select(o.c.skill)))
        if conn is not None:
            conn.execute(stmt)
            return
        with self.sessions_db.begin() as c:
            c.execute(stmt)

    def skill_users(self, name: str) -> list[str]:
        return self.projects_using("skill", name)

    # ── docs and tickets (TR-403): validated by tares/docs.py before they get here ──
    @staticmethod
    def _doc_cols():
        d = docs_table
        return (d.c.id, d.c.kind, d.c.title, d.c.made_by, d.c.updated_by, d.c.created_at,
                d.c.updated_at, d.c.owner)

    @staticmethod
    def _doc_row(r, body: str | None = None) -> dict:
        out = {"id": r[0], "kind": r[1], "title": r[2], "made_by": r[3], "updated_by": r[4],
               "created_at": r[5], "updated_at": r[6], "owner": r[7]}
        if body is not None:
            out["body"] = body
        return out

    def create_doc(self, project: str | None, kind: str, title: str, body: str,
                   by: str = "", owner: str | None = None) -> str:
        """A new doc on the cell, included in `project` (None: on the cell only, for every
        project to include). `owner` (a people.id) makes it that person's own: never included in
        a project, listed only to them. Returns its id."""
        doc_id = "doc_" + uuid.uuid4().hex[:10]
        ts = now_utc()
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(docs_table).values(
                id=doc_id, kind=kind, title=title, body=body, made_by=project, updated_by=by or None,
                created_at=ts, updated_at=ts, owner=owner))
            if project:
                self._use_doc(conn, project, doc_id)
        return doc_id

    def update_doc(self, doc_id: str, kind: str | None = None, title: str | None = None,
                   body: str | None = None, by: str = "") -> None:
        vals: dict = {"updated_at": now_utc(), "updated_by": by or None}
        for col, v in (("kind", kind), ("title", title), ("body", body)):
            if v is not None:
                vals[col] = v
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(docs_table).where(docs_table.c.id == doc_id).values(**vals))

    def get_doc(self, project: str | None, doc_id: str) -> dict | None:
        """A doc the project includes (any doc, with None), with its body and the projects that
        include it."""
        links = self._rows("doc_links")
        if project is not None and not any(x["doc"] == doc_id for x in links.where("project", project)):
            return None
        # the body of the one doc asked: the second read of `docs` rule 2 allows (TR-1828)
        with self.sessions_db.read() as conn:
            r = conn.execute(select(*self._doc_cols(), docs_table.c.body).where(
                docs_table.c.id == doc_id)).first()
        if not r:
            return None
        users = sorted(x["project"] for x in links.where("doc", doc_id))
        return {**self._doc_row(r, r[8]), "projects": users}

    def personal_doc(self, person_id: str, kind: str) -> dict | None:
        """The doc of `kind` that belongs to this person, with its body, or None until they
        write the first line."""
        d = docs_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(*self._doc_cols(), d.c.body).where(
                d.c.owner == person_id, d.c.kind == kind).order_by(d.c.created_at, d.c.id)
                .limit(1)).first()
        return self._doc_row(r, r[8]) if r else None

    def doc_titles(self, project: str, doc_ids: list[str]) -> dict[str, str]:
        """The titles of those docs the project includes, in one query (TR-657); a doc the
        project does not include is absent, as get_doc gives None for it."""
        if not doc_ids:
            return {}
        mine = {r["doc"] for r in self._rows("doc_links").where("project", project)}
        by = self._rows("docs").by("id")
        return {i: by[i][0]["title"] for i in doc_ids if i in mine and i in by}

    def list_docs(self, project: str, kind: str | None = None) -> list[dict]:
        """The docs a project includes, without bodies: size in bytes instead."""
        by = self._rows("docs").by("id")
        rows = [by[x["doc"]][0] for x in self._rows("doc_links").where("project", project)
                if x["doc"] in by]
        rows = [r for r in rows if r["owner"] is None and (not kind or r["kind"] == kind)]
        rows.sort(key=lambda r: (r["created_at"], r["id"]))
        return [{**self._doc_row(self._doc_tuple(r)), "size": int(r["size"] or 0)} for r in rows]

    @staticmethod
    def _doc_tuple(r: dict) -> tuple:
        return tuple(r[c] for c in ("id", "kind", "title", "made_by", "updated_by", "created_at",
                                    "updated_at", "owner"))

    def list_cell_docs(self, viewer: str | None = None) -> list[dict]:
        """Every doc on the cell (no bodies), with the projects that include it. A personal doc
        is listed only to its person (`viewer`, a people.id): nobody else sees it, whatever their
        rights."""
        rows = [r for r in self._rows("docs") if r["owner"] is None or r["owner"] == (viewer or "")]
        by = self._rows("doc_links").by("doc")
        return [{**self._doc_row(self._doc_tuple(r)), "size": int(r["size"] or 0),
                 "projects": sorted(x["project"] for x in by.get(r["id"], []))} for r in rows]

    def _use_doc(self, conn, project: str, doc_id: str) -> None:
        """Runs in `conn`, a session store transaction."""
        conn.execute(self.sessions_db.upsert(pdocs_table).values(
            project=project, doc=doc_id, created_at=now_utc()).on_conflict_do_nothing())

    def use_doc(self, project: str, doc_id: str) -> bool:
        """A doc already on the cell, included in one more project. False when there is no such
        doc."""
        d = docs_table
        with self.sessions_db.begin() as conn:
            if conn.execute(select(d.c.id).where(d.c.id == doc_id, d.c.owner.is_(None))
                            ).first() is None:
                return False        # no such doc, or a person's own: those join no project
            self._use_doc(conn, project, doc_id)
        return True

    def remove_doc(self, project: str, doc_id: str) -> bool:
        """The project stops including the doc; the doc is deleted when no project includes it
        any more and it was made by a project (a doc made on the cell stays). A ticket of this
        project whose working doc it was loses the link. Returns whether the project had it."""
        o, t = pdocs_table, tickets_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.project == project, t.c.working_doc == doc_id)
                         .values(working_doc=None))
            had = conn.execute(select(o.c.doc).where(
                o.c.project == project, o.c.doc == doc_id)).first()
            conn.execute(delete(o).where(o.c.project == project, o.c.doc == doc_id))
            self._forget_unused_docs(conn)
        return had is not None

    def _forget_unused_docs(self, conn=None) -> None:
        """Docs a project made that no project includes any more go. `conn`: the session store
        transaction to run in."""
        d, o = docs_table, pdocs_table
        stmt = delete(d).where(d.c.made_by.is_not(None), d.c.id.not_in(select(o.c.doc)))
        if conn is not None:
            conn.execute(stmt)
            return
        with self.sessions_db.begin() as c:
            c.execute(stmt)

    @staticmethod
    def _ticket_row(r) -> dict:
        """A row of `select(tickets_table)` as callers read a ticket."""
        out = reads.own(dict(r if isinstance(r, Mapping) else r._mapping))
        del out["pr_repo"], out["pr_number"]        # the index of `pr`, not part of the ticket
        # the bounce state (TR-1847) is read by the crew's work list alone, never part of the ticket
        for k in BOUNCE_COLUMNS:
            out.pop(k, None)
        out["depends_on"] = out["depends_on"] or []
        return out

    def create_ticket(self, project: str, owner: str, title: str, status: str = "todo",
                      position: float | None = None, external_id: str | None = None,
                      identifier: str | None = None, url: str | None = None,
                      working_doc: str | None = None, milestone: str | None = None,
                      depends_on: list[str] | None = None, repo: str | None = None,
                      assignee_person_id: str | None = None,
                      assignee_raw: str | None = None) -> str:
        """A ticket at the end of the project's list unless `position` says where. It gets the
        project's next number (T1, T2, ...)."""
        with self._swrite, self.sessions_db.begin() as conn:
            return self._insert_ticket(conn, project, owner, title, status, position, external_id,
                                       identifier, url, working_doc, milestone, depends_on, repo,
                                       assignee_person_id, assignee_raw)

    def _insert_ticket(self, conn, project, owner, title, status, position, external_id,
                       identifier, url, working_doc, milestone, depends_on, repo,
                       assignee_person_id, assignee_raw) -> str:
        """The INSERT of create_ticket, in the caller's transaction."""
        t = tickets_table
        tid = "tk_" + uuid.uuid4().hex[:10]
        ts = now_utc()
        # the number first: it holds the project's row until the transaction ends, so a second
        # writer on Postgres waits here and then sees this ticket's position
        num = self._next_ticket_number(conn, project)
        if position is None:
            last = conn.execute(select(func.max(t.c.position)).where(
                t.c.project == project)).scalar()
            position = (last or 0) + 1
        conn.execute(insert(t).values(
            id=tid, project=project, owner=owner, external_id=external_id, identifier=identifier,
            url=url, title=title, status=status, position=float(position),
            working_doc=working_doc, created_at=ts, updated_at=ts, milestone=milestone,
            depends_on=depends_on or None, number=num, repo=repo,
            assignee_person_id=assignee_person_id or None, assignee_raw=assignee_raw or None))
        self._keep_milestones_done(conn, [milestone])     # a new ticket in it: open, or a finished one
        return tid

    def adopt_ticket(self, project: str, owner: str, external_id: str, title: str, status: str,
                     identifier: str, url: str, position: float | None = None,
                     working_doc: str | None = None, milestone: str | None = None,
                     depends_on: list[str] | None = None, repo: str | None = None,
                     assignee_person_id: str | None = None,
                     assignee_raw: str | None = None) -> str:
        """The Tares row of a ticket that was just made in Linear or GitHub (TR-851): the row of
        this project with this owner and external id when there is one (a retry, or a sync that got
        there first), else a new one. Look and write are one locked step, so the two never make
        two rows. A row found takes the identifier, the url and the fields given (a field left as
        None keeps its value). The assignee is set only on a new row. The syncs insert through here
        too, so a sync and a write_ticket never leave two rows for one issue. Returns the row's id."""
        t = tickets_table
        with self._swrite, self.sessions_db.begin() as conn:
            # no external id names no row (`== None` would read as IS NULL and match any)
            r = None if external_id is None else conn.execute(select(t.c.id).where(
                t.c.project == project, t.c.owner == owner, t.c.external_id == external_id
            ).order_by(t.c.created_at.nulls_last()).limit(1)).first()
            if r is None:
                return self._insert_ticket(conn, project, owner, title, status, position,
                                           external_id, identifier, url, working_doc, milestone,
                                           depends_on, repo, assignee_person_id, assignee_raw)
            tid = r[0]
            values = {"identifier": identifier, "url": url, "updated_at": now_utc()}
            for col, v in (("working_doc", working_doc), ("milestone", milestone),
                           ("repo", repo), ("position", position)):
                if v is not None:
                    values[col] = float(v) if col == "position" else v
            if depends_on is not None:
                values["depends_on"] = depends_on or None
            was_in = conn.execute(select(t.c.milestone).where(t.c.id == tid)).scalar() if milestone else None
            conn.execute(update(t).where(t.c.id == tid).values(values))
            if milestone is not None and was_in != milestone:
                self._keep_milestones_done(conn, [was_in, milestone])   # moved from one to another
        return tid

    def update_ticket(self, tid: str, touch: bool = True, why: str | None = None,
                      unless_pending: bool = False, line: dict | None = None, writeback: str | None = None,
                      **fields) -> bool:
        """Set the given columns (title, status, position, working_doc, identifier, url,
        external_id, milestone, depends_on); None clears working_doc or milestone only when passed
        explicitly. `touch=False` leaves updated_at alone: a re-read that found nothing new is
        not activity.

        A status of done or canceled closes the ticket everywhere (TR-1008): a stage still in the
        work (todo, doing, review, changes, blocked) is cleared in the same write, and the history
        says why (`why`, e.g. "Linear marked it done"). Merged and shipped stay: they are true.

        `unless_pending` (TR-845) leaves the ticket alone when a status change of it is waiting to
        reach the ticket system (a pending_writeback row), and returns False. The row is looked
        for under the same lock as the write, so one added a moment ago is seen. Returns True
        when the ticket was written.

        `writeback` (TR-1971) names the ticket system whose status has to follow this move to `stage`:
        the status wanted is left as a pending_writeback row in the same transaction, so a Tares that
        stops before the status is written finds it on its next sync. The write that lands clears it.
        A row that is there already follows every move of the stage: a retry never writes the status
        of a stage the ticket has left.

        `line` (TR-1971) is the history line of a move to `stage` (project, reason, by_station,
        by_role, at), written in the same transaction: the stage never stands without who set it."""
        allowed = {"title", "status", "position", "working_doc", "identifier", "url",
                   "external_id", "milestone", "depends_on", "holder", "stage", "stage_reason",
                   "pr", "repo", "assignee_person_id", "assignee_raw", "holder_crew_id", "holder_session"}
        t = tickets_table
        values = {"updated_at": now_utc()} if touch else {}
        if "holder" in fields:
            # a new holder names its own crew and session, or none (TR-1856): the old ones were the
            # last holder's
            fields = {"holder_crew_id": None, "holder_session": None, **fields}
        for col, v in fields.items():
            if col == "depends_on":
                v = v or None
            if col == "pr":
                # default=str: a value JSON cannot hold (a datetime) is kept as its text
                v = json.loads(json.dumps(v, default=str)) if v else None
                values["pr_repo"], values["pr_number"] = pr_columns(v)
            if col in allowed:
                values[col] = v
        closes = fields.get("status") in DONE_STATUSES and "stage" not in fields
        if closes:
            values["stage"] = case((t.c.stage.in_(("merged", "shipped")), t.c.stage), else_=None)
        with self._swrite:
            with self.sessions_db.begin() as conn:
                if unless_pending and conn.execute(select(writeback_table.c.ticket).where(
                        writeback_table.c.ticket == tid)).first() is not None:
                    return False
                was = (conn.execute(select(t.c.project, t.c.stage).where(t.c.id == tid)).first()
                       if closes else None)
                # a write that can change whether its milestone is done (TR-1839): the stage, the
                # status, the pull request (merged), or the milestone itself (the old one and the new)
                moves = bool({"status", "stage", "pr", "milestone"} & set(fields)) and bool(values)
                # a move needs the milestone it left; otherwise the write names the one it is in
                was_in = (conn.execute(select(t.c.milestone).where(t.c.id == tid)).scalar()
                          if moves and "milestone" in fields else None)
                if values and moves and "milestone" not in fields:
                    was_in = conn.execute(update(t).where(t.c.id == tid).values(values)
                                          .returning(t.c.milestone)).scalar()
                elif values:
                    conn.execute(update(t).where(t.c.id == tid).values(values))
                if values.get("pr"):        # the pull request's own row follows (TR-1833)
                    self._pr_from_ticket(conn, tid, values["pr"])
                if moves:
                    self._keep_milestones_done(conn, [was_in, fields.get("milestone", was_in)])
                if line:
                    self._history_line(conn, tid, field="stage", value=fields["stage"], **line)
                left = self._status_wanted(conn, tid, fields["stage"], writeback) if fields.get("stage") else None
            if left is not None:
                self._status_moves[tid] = {**left, "written": False}
            elif "stage" in fields:
                self._status_moves.pop(tid, None)
        if was and was[1] in OPEN_STAGES:
            self.add_ticket_history(tid, was[0], "stage", None,
                                    why or f"the ticket was marked {fields['status']}",
                                    "tares", "tares", now_utc())
        return True

    def _status_wanted(self, conn, tid: str, stage: str, integration: str | None) -> dict | None:
        """The ticket moved to `stage`, in the caller's transaction: its waiting status change is now
        this stage's, not tried yet; `integration` adds the row when there is none. Returns the status
        and the systems it waits for, None for a stage with no status."""
        from .factory import STATUS_OF_STAGE
        status, w = STATUS_OF_STAGE.get(stage), writeback_table
        if status is None:
            return None
        if integration:
            self._lock_numbering(conn, "tares_writeback")
        fresh = {"status": status, "attempts": 0, "last_error": None, "updated_at": now_utc()}
        # a row that wants this status already stays as it is, with its attempts
        waits = set(conn.execute(update(w).where(w.c.ticket == tid).values(
            **{c: case((w.c.status != status, literal(v, w.c[c].type)), else_=w.c[c]) for c, v in fresh.items()})
            .returning(w.c.integration)).scalars())
        if integration and integration not in waits:
            conn.execute(insert(w).values(ticket=tid, integration=integration, **fresh))
            waits.add(integration)
        return {"status": status, "waits": waits}

    def update_ticket_owner(self, tid: str, owner: str) -> None:
        """A project stopped using Linear or GitHub: its tickets become Tares's (TR-408)."""
        t = tickets_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == tid).values(owner=owner, updated_at=now_utc()))

    @staticmethod
    def _ticket_order():
        """The order of a project's list. NULLs last on SQLite too, as Postgres sorts."""
        return (tickets_table.c.position.nulls_last(), tickets_table.c.created_at.nulls_last(),
                tickets_table.c.number.nulls_last(), tickets_table.c.id)

    def _project_tickets(self, project: str) -> list[dict]:
        """The project's ticket rows, in the list's order, from the request's `tickets` set."""
        return self._rows("tickets", PROJECT(project)).where("project", project)

    def tickets_held_by(self, station: str) -> dict[str, list[dict]]:
        """{project: the tickets `station` holds, as list_tickets gives them}, in one read of the
        tickets at the station's scope."""
        out: dict[str, list[dict]] = {}
        for r in self._rows("tickets", reads.STATION(station)).where("holder", station):
            out.setdefault(r["project"], []).append(self._ticket_row(r))
        return out

    def list_tickets(self, project: str) -> list[dict]:
        return [self._ticket_row(r) for r in self._project_tickets(project)]

    def tickets_by_project(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its tickets as list_tickets gives them} in one query (TR-659)."""
        if not projects:
            return {}
        by = self._rows("tickets", reads.ids(projects)).by("project")
        return {p: [self._ticket_row(r) for r in by.get(p, [])] for p in projects}

    def report_tickets(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its tickets in the list's order}, each with only what the Report's pass uses
        (TR-1867): id, identifier, number, title, stage, status, milestone and pr. One statement."""
        t = tickets_table.c
        out: dict[str, list[dict]] = {p: [] for p in projects}
        q = (select(t.id, t.project, t.identifier, t.number, t.title, t.stage, t.status,
                    t.milestone, t.pr)
             .where(t.project.in_(sorted(out))).order_by(*self._ticket_order()))
        with self.sessions_db.read() as conn:
            for r in conn.execute(q):
                out[r.project].append(dict(r._mapping))
        return out

    def merge_tickets(self, projects: list[str], tickets: list[str]) -> dict[str, dict]:
        """{id: ticket} for those of the ids in `tickets` that sit in one of `projects`, each with
        only what a merge row of the Report prints (TR-1867): id, identifier, number, title and pr.
        One statement, none when no ticket is asked for."""
        if not projects or not tickets:
            return {}
        t = tickets_table.c
        q = (select(t.id, t.identifier, t.number, t.title, t.pr)
             .where(t.id.in_(tickets), t.project.in_(projects)))
        with self.sessions_db.read() as conn:
            return {r.id: dict(r._mapping) for r in conn.execute(q)}

    def open_tickets_of(self, person_id: str | None, projects: list[str], led: list[str],
                        led_private: list[str]) -> list[tuple[dict, dict]]:
        """The open tickets of `projects` that may be person `person_id`'s, in one statement of
        only those rows (TR-1847): not finished (done, canceled, merged or shipped), and assigned
        to them, or in a project they lead (`led`) with no assignee or one who is no longer on
        the cell, or in a private project they lead (`led_private`: an assignee who cannot see it
        does not count). `person_id` None: every open ticket of `projects` (a cell of one). The
        caller keeps the ones factory_owners says are theirs. Each as (the ticket as list_tickets
        gives it, its bounce state {count, reason, step}), in the list's order."""
        if not projects:
            return []
        t = tickets_table
        cond = [t.c.project.in_(sorted(set(projects))),
                or_(t.c.status.is_(None), t.c.status.not_in(DONE_STATUSES)),
                or_(t.c.stage.is_(None), t.c.stage.not_in(("merged", "shipped")))]
        if person_id is not None:
            # the same statement whatever the person leads: an empty list is the id no project has
            here = select(people_table.c.id).where(people_table.c.removed_at.is_(None))
            cond.append(or_(t.c.assignee_person_id == person_id,
                            and_(t.c.project.in_(sorted(set(led)) or [""]), or_(
                                t.c.assignee_person_id.is_(None), t.c.assignee_person_id.not_in(here))),
                            t.c.project.in_(sorted(set(led_private)) or [""])))
        with self.sessions_db.read() as conn:
            rows = [dict(r._mapping) for r in conn.execute(
                select(t).where(*cond).order_by(*self._ticket_order()))]
        return [(self._ticket_row(r), {"count": r["bounce_count"] or 0, "reason": r["bounce_reason"] or "",
                                       "step": r["ladder_step"] or 0}) for r in rows]

    def bounce_counts(self, project: str) -> dict[str, int]:
        """{ticket id: its bounce count since its last pass (TR-1847)} of the project's tickets that
        have one, from the request's `tickets` set: no statement of its own."""
        return {r["id"]: r["bounce_count"] for r in self._project_tickets(project) if r["bounce_count"]}

    def working_doc_edits(self, pairs) -> dict[tuple[str, str], object]:
        """{(project, doc id): when the doc was last edited} for the (project, doc) pairs given,
        each a working doc that project includes, in one statement of only those docs (TR-1847)."""
        want = {(p, d) for p, d in pairs if p and d}
        d, link = docs_table, pdocs_table
        # the statement runs with no pair too (the id no doc has): the crew's check-in makes the
        # same statements whatever the person holds (TR-1847)
        q = (select(link.c.project, d.c.id, d.c.updated_at).select_from(link.join(d, d.c.id == link.c.doc))
             .where(d.c.id.in_(sorted({x for _, x in want}) or [""]), d.c.kind == "working", d.c.owner.is_(None)))
        with self.sessions_db.read() as conn:
            return {(r.project, r.id): r.updated_at for r in conn.execute(q) if (r.project, r.id) in want}

    def ticket_counts(self, projects: list[str]) -> dict[str, dict[str | None, tuple[int, int]]]:
        """{project: {milestone (None for none): (done, total)}} of `projects`' tickets, counted in
        one GROUP BY: done is merged or shipped, or a done or canceled status (canceled counts as
        done here, as the crew's project list always counted it). No ticket row is read (TR-1846)."""
        if not projects:
            return {}
        t = tickets_table
        done = or_(t.c.stage.in_(("merged", "shipped")), t.c.status.in_(DONE_STATUSES))
        q = (select(t.c.project, t.c.milestone, func.count().label("total"),
                    func.sum(case((done, 1), else_=0)).label("done"))
             .where(t.c.project.in_(sorted(set(projects)))).group_by(t.c.project, t.c.milestone))
        out: dict[str, dict] = {}
        with self.sessions_db.read() as conn:
            for r in conn.execute(q):
                out.setdefault(r.project, {})[r.milestone] = (int(r.done or 0), int(r.total or 0))
        return out

    def ticket_holders(self, projects: list[str]) -> dict[str, list[str]]:
        """{project: the stations that hold one of its tickets, sorted} for `projects`, in one
        statement of the distinct holders: no ticket row is read (TR-1846)."""
        if not projects:
            return {}
        t = tickets_table
        out: dict[str, list[str]] = {}
        with self.sessions_db.read() as conn:
            for r in conn.execute(select(t.c.project, t.c.holder).distinct().where(
                    t.c.project.in_(sorted(set(projects))), t.c.holder.is_not(None), t.c.holder != "")):
                out.setdefault(r.project, []).append(r.holder)
        return {p: sorted(hs) for p, hs in out.items()}

    def ticket_counts_by_project(self, projects: list[str]) -> dict[str, dict]:
        """{project: {merged, closed, total, last_at}} for `projects`, from one grouped statement and
        no ticket rows (TR-1831): what the Projects list's bar and its "Active" read. merged is a
        merge (the stage, or the pull request's own `merged`, as factory.turn_of reads it), closed a
        done status without one, and total leaves the canceled ones out, as factory.progress counts
        them. last_at is the newest ticket change. A project with no ticket reads zeros and None."""
        out = {p: {"merged": 0, "closed": 0, "total": 0, "last_at": None} for p in projects}
        if not projects:
            return out
        t = tickets_table
        # `pr` is JSON text written by json.dumps, so a merged pull request reads `"merged": true`
        merged = or_(func.coalesce(t.c.stage, "").in_(("merged", "shipped")),
                     func.coalesce(cast(t.c.pr, Text), "").like('%"merged": true%'))
        done = func.coalesce(t.c.status, "") == "done"
        canceled = func.coalesce(t.c.status, "") == "canceled"
        q = (select(t.c.project,
                    func.sum(case((merged, 1), else_=0)),
                    func.sum(case((and_(~merged, done), 1), else_=0)),
                    func.sum(case((and_(~merged, ~done, canceled), 0), else_=1)),
                    func.max(t.c.updated_at))
             .where(t.c.project.in_(list(projects))).group_by(t.c.project))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        for project, m, c, total, last in rows:
            out[project] = {"merged": int(m or 0), "closed": int(c or 0), "total": int(total or 0),
                            "last_at": last}
        return out

    def tickets_in_work(self, projects: list[str], also=()) -> dict[str, list[dict]]:
        """{project: its tickets in review or changes, and the tickets `also` names, as list_tickets
        gives them}, plus the tickets those named ones depend on, under their own project. What the
        merge queue's tick works on (TR-1833): one statement for the tickets, a second only when a
        named ticket depends on one not read yet, so a cell's finished tickets are never read."""
        if not projects:
            return {}
        t = tickets_table
        want = list(dict.fromkeys(x for x in also if x))
        cond = t.c.stage.in_(("review", "changes"))
        if want:
            cond = or_(cond, t.c.id.in_(want))
        with self.sessions_db.read() as conn:
            rows = [self._ticket_row(r) for r in conn.execute(
                select(t).where(t.c.project.in_(list(projects)), cond).order_by(*self._ticket_order()))]
            have = {r["id"] for r in rows}
            named = set(want)
            deps = sorted({d for r in rows if r["id"] in named for d in r["depends_on"] if d not in have})
            if deps:
                rows += [self._ticket_row(r) for r in conn.execute(
                    select(t).where(t.c.id.in_(deps)).order_by(*self._ticket_order()))]
        out: dict[str, list[dict]] = {p: [] for p in projects}
        for r in rows:
            out.setdefault(r["project"], []).append(r)
        return out

    def ticket_counts_by_assignee(self, project: str) -> dict[str, int]:
        """{person id: how many of the project's tickets that are not canceled they are assigned}
        in one grouped statement, one row per person, not every ticket (TR-1842). In the order the
        project's ticket list first names each person (_ticket_order), so a page lists the holders as
        a walk over the tickets did."""
        t = tickets_table
        live = and_(t.c.project == project, t.c.assignee_person_id.is_not(None),
                    or_(t.c.status.is_(None), t.c.status != "canceled"))
        ranked = select(
            t.c.assignee_person_id.label("who"), t.c.position, t.c.created_at, t.c.number, t.c.id,
            func.row_number().over(partition_by=t.c.assignee_person_id,
                                   order_by=self._ticket_order()).label("rn"),
            func.count().over(partition_by=t.c.assignee_person_id).label("n")).where(live).subquery()
        q = (select(ranked.c.who, ranked.c.n).where(ranked.c.rn == 1)
             .order_by(ranked.c.position.nulls_last(), ranked.c.created_at.nulls_last(),
                       ranked.c.number.nulls_last(), ranked.c.id))
        with self.sessions_db.read() as conn:
            return {who: int(n) for who, n in conn.execute(q).all()}

    def get_ticket(self, project: str, ref: str) -> dict | None:
        """A ticket of the project by its id, Linear identifier (ENG-12, any case), Linear
        issue id, or number (T3, or 3)."""
        if project is None or ref is None:       # `== None` would read as IS NULL and match
            return None
        m = re.match(r"^[Tt]?(\d{1,6})$", ref.strip())
        num = int(m.group(1)) if m else -1
        rows = self._project_tickets(project)
        up = ref.upper()
        # a match by name is preferred to a match by number
        r = (next((t for t in rows if t["id"] == ref or (t["identifier"] or "").upper() == up
                   and t["identifier"] is not None or t["external_id"] == ref), None)
             or next((t for t in rows if t["number"] == num), None))
        return self._ticket_row(r) if r else None

    def ticket_for_pr(self, repo: str, number: int) -> dict | None:
        """The ticket whose pull request is `repo`#`number` (the ticket row, which names its
        project), or None. A pull request linked to several tickets gives the one still open,
        else the first."""
        try:
            number = int(number)
        except (TypeError, ValueError, OverflowError):
            return None
        # read as the columns were filled: lower case, and None for a repo or number they never hold
        want, number = pr_columns({"repo": str(repo or "").strip(), "number": number})
        if want is None or number is None:
            return None
        t = tickets_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(t.c.pr_repo == want, t.c.pr_number == number)
                                .order_by(*self._ticket_order())).all()
        found = [self._ticket_row(r) for r in rows]
        return next((x for x in found if x["stage"] not in ("merged", "shipped")), found[0] if found else None)

    def delete_ticket(self, tid: str) -> None:
        """The ticket goes, and with it the other tickets' dependency on it."""
        t = tickets_table
        with self._swrite:
            with self.sessions_db.begin() as conn:
                conn.execute(delete(writeback_table).where(writeback_table.c.ticket == tid))
                row = conn.execute(select(t.c.project, t.c.milestone).where(t.c.id == tid)).first()
                conn.execute(delete(t).where(t.c.id == tid))
                if row:
                    self._keep_milestones_done(conn, [row[1]])    # its milestone lost a ticket
                if row:
                    for oid, deps in conn.execute(select(t.c.id, t.c.depends_on).where(
                            t.c.project == row[0], t.c.depends_on.is_not(None))).all():
                        if tid in (deps or []):
                            conn.execute(update(t).where(t.c.id == oid).values(
                                depends_on=[d for d in deps if d != tid] or None))

    def link_session(self, project: str, session: str, repo: str | None = None) -> bool:
        """The Claude Code session works in the project. True when it was not linked before."""
        stmt = self.sessions_db.upsert(project_sessions).values(
            project=project, session=session, repo=repo, linked_at=now_utc()
        ).on_conflict_do_nothing(index_elements=["project", "session"])
        with self.sessions_db.begin() as conn:
            # its replies may count for this project now (TR-1857): its hourly totals are labelled again
            # in this transaction, whether the link is new or not (a driver's rowcount for an insert
            # that does nothing on conflict is not one to trust on every database)
            hourly.hold(self, conn)
            covered = hourly.lock_covered(self, conn, [session])
            new = conn.execute(stmt).rowcount == 1
            hourly.relabel(conn, covered)
        return new

    def sessions_of_projects(self, projects: list[str]) -> list[str]:
        """The sessions linked to any of the projects."""
        out: set[str] = set()
        for i in range(0, len(projects), 500):
            with self.sessions_db.read() as conn:
                out.update(r[0] for r in conn.execute(
                    select(project_sessions.c.session).where(
                        project_sessions.c.project.in_(projects[i:i + 500]))))
        return sorted(out)

    def project_sessions(self, project: str) -> list[dict]:
        """The sessions that worked in the project, newest activity first, with when they started
        and last did something, how many lines they have, and their state (working, idle, waiting,
        ended; None before the plugin reported one) with its reason and time."""
        ps, ss, st, sx = project_sessions, session_stations, session_states, sessions_table
        # the lines come from the sessions table in the same read (TR-1499)
        j = (ps.outerjoin(ss, ss.c.session == ps.c.session)
             .outerjoin(st, st.c.session == ps.c.session)
             .outerjoin(sx, and_(sx.c.session == ps.c.session,
                                 sx.c.source == "claude_code", sx.c.line_count > 0)))
        q = (select(ps.c.session, ps.c.repo, ps.c.linked_at, st.c.state, st.c.reason,
                    st.c.state_at, ss.c.station, sx.c.started_at, sx.c.last_line_at, sx.c.line_count)
             .select_from(j)
             .where(ps.c.project == project,
                    # the crew's own stations serve every project: they show on the Crew page and
                    # never count as the project's build session (a pick-up must not replace them)
                    ps.c.session.not_in(select(ss.c.session).where(
                        ss.c.role.in_(("orchestrator", "reviewer", "releaser", "comms"))))))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        seen, uniq = set(), []
        for r in rows:
            if r[0] not in seen:
                seen.add(r[0])
                uniq.append(r)
        act = {r[0]: (r[7], r[8], int(r[9] or 0)) for r in uniq}
        out = [{"session": r[0], "repo": r[1], "linked_at": r[2],
                "started_at": act.get(r[0], (None,))[0], "last_at": act.get(r[0], (None, None))[1],
                "lines": act.get(r[0], (None, None, 0))[2], "state": r[3], "state_reason": r[4],
                "state_at": r[5], "station": r[6]} for r in uniq]
        # newest activity first, sessions with no lines last
        out.sort(key=lambda s: (s["last_at"] is None, -(s["last_at"].timestamp())
                                if s["last_at"] else 0))
        return out

    def session_activity(self, source: str, sessions: list[str]) -> dict:
        """{session: (first line time, last line time, line count)} for the sessions that have
        lines on `source`, from the sessions table (TR-1471 keeps it)."""
        out = {}
        t = sessions_table
        for i in range(0, len(sessions), 500):
            chunk = sessions[i:i + 500]
            if not chunk:
                continue
            q = select(t.c.session, t.c.started_at, t.c.last_line_at, t.c.line_count).where(
                t.c.source == source, t.c.session.in_(chunk), t.c.line_count > 0)
            with self.sessions_db.read() as conn:
                for sid, first, last, n in conn.execute(q):
                    out[sid] = (first, last, int(n))
        return out

    def set_session_state(self, session: str, state: str, reason: str | None, at,
                          force: bool = False) -> None:
        """The session's state now; an older line than the one stored does not win, unless
        `force` (a take-over is a decision, not a report)."""
        stmt = self.sessions_db.upsert(session_states).values(
            session=session, state=state, reason=reason or None, state_at=at)
        stmt = stmt.on_conflict_do_update(
            index_elements=["session"],
            set_={"state": stmt.excluded.state, "reason": stmt.excluded.reason,
                  "state_at": stmt.excluded.state_at},
            where=None if force else stmt.excluded.state_at >= session_states.c.state_at)
        with self.sessions_db.begin() as conn:
            # RETURNING, not rowcount: Postgres reports -1 for an upsert its condition skipped
            if conn.execute(stmt.returning(session_states.c.session)).first() is not None:
                # whether its crew ended, or runs again (TR-1856), in the same transaction
                self._crew_after_state(conn, session, state, at)

    def session_state(self, session: str) -> dict | None:
        """The session's stored state {state, reason, state_at}, as reported (not as shown), or
        None when it never reported one."""
        with self.sessions_db.read() as conn:
            row = conn.execute(select(session_states.c.state, session_states.c.reason,
                                      session_states.c.state_at).where(
                session_states.c.session == session)).first()
        return {"state": row[0], "reason": row[1], "state_at": row[2]} if row else None

    def said_lately(self, source: str, session: str, n: int = 3) -> list[dict]:
        """The session's last `n` assistant messages (not tool calls, not empty), oldest first.
        Read from `session_said`, which keeps the last three of each session (session_ingest,
        TR-1505), so `n` above 3 gives 3."""
        t = session_said.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.text, t.at).where(
                t.source == source, t.session == session).order_by(
                t.at.desc(), t.line_key.desc()).limit(max(n, 0))).fetchall()
        return [{"text": r[0], "at": r[1]} for r in reversed(rows)]

    def files_touched(self, source: str, session: str, limit: int = 20) -> list[str]:
        """The files the session last edited or wrote (its Edit / Write / MultiEdit / NotebookEdit
        calls), most recent first, each once. Read from `session_files` (session_ingest, TR-1505)."""
        t = session_files.c
        with self.sessions_db.read() as conn:
            return [r[0] for r in conn.execute(select(t.path).where(
                t.source == source, t.session == session).order_by(
                t.last_at.desc(), t.path).limit(max(limit, 0)))]

    def last_said(self, source: str, session: str) -> str | None:
        """The last thing the session's assistant wrote (not a tool call), for a waiting
        session: what it stopped on."""
        said = self.said_lately(source, session, 1)
        return said[0]["text"] if said else None

    def session_projects(self, session: str) -> list[str]:
        with self.sessions_db.read() as conn:
            return [r[0] for r in conn.execute(select(project_sessions.c.project).where(
                project_sessions.c.session == session))]

    def get_project_linear(self, uid: str) -> dict | None:
        """The Linear project a project's tickets live in, with the last sync's state, or None."""
        r = self._rows("projects").one("id", uid)
        return reads.own(r["linear"]) if r and r["linear"] else None

    def set_project_linear(self, uid: str, linear: dict | None) -> None:
        # default=str: a value JSON cannot hold (a datetime) is kept as its text, as before
        clean = json.loads(json.dumps(linear, default=str)) if linear is not None else None
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                linear=clean))

    def linear_projects(self) -> list[tuple[str, dict]]:
        """(project id, its Linear link) for every project that uses Linear."""
        return [(r["id"], reads.own(r["linear"])) for r in self._projects() if r["linear"]]

    def get_project_github(self, uid: str) -> dict | None:
        """The GitHub repo and issue label a project's tickets live in, with the last sync's
        state, or None."""
        r = self._rows("projects").one("id", uid)
        return reads.own(r["github_issues"]) if r and r["github_issues"] else None

    def set_project_github(self, uid: str, link: dict | None) -> None:
        clean = json.loads(json.dumps(link, default=str)) if link is not None else None
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(
                github_issues=clean))

    def github_projects(self) -> list[tuple[str, dict]]:
        """(project id, its GitHub link) for every project whose tickets live in GitHub Issues."""
        return [(r["id"], reads.own(r["github_issues"])) for r in self._projects() if r["github_issues"]]

    def project_ticket_home(self, uid: str) -> str | None:
        """'linear' or 'github' when the project's tickets live there, None when they are Tares's."""
        if self.get_project_linear(uid):
            return "linear"
        if self.get_project_github(uid):
            return "github"
        return None

    # ── the default project: made the first time something has no other project ──
    DEFAULT_PROJECT_NAME = "Default"

    def default_project_id(self) -> str:
        with self._swrite:
            return self._ensure_default_project()

    def default_project_id_if_any(self) -> str | None:
        # a read only, so not under the write lock: a read under it skips the request's sets, and
        # the default project is made (under the lock) before its setting names it
        return self._default_project_if_any()

    def _default_project_if_any(self) -> str | None:
        """The default project's id when the cell has one, never creating it. Called with the
        lock held."""
        saved = self.get_setting("default_project")
        if saved and self._rows("projects").one("id", saved) is not None:
            return saved
        return None

    def _ensure_default_project(self) -> str:
        """The default project's id, creating the project if the cell has none yet. Called with
        the lock held."""
        found = self._default_project_if_any()
        if found:
            uid = found
        else:
            t = projects_table
            uid = "uc_" + uuid.uuid4().hex[:10]
            with self.sessions_db.begin() as conn:
                taken = set(conn.execute(select(t.c.name)).scalars())
                name = self.DEFAULT_PROJECT_NAME if self.DEFAULT_PROJECT_NAME not in taken \
                    else "Default project"
                ts = now_utc()
                conn.execute(insert(t).values(
                    id=uid, name=name, status="active", created_at=ts, updated_at=ts))
        self.set_setting("default_project", uid)
        return uid

    def log_project(self, uid: str, action: str, detail: str = "") -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(plog_table).values(
                project=uid, logged_at=now_utc(), action=action, detail=detail[:2000]))

    def list_project_log(self, uid: str, limit: int = 100) -> list[dict]:
        t = plog_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.logged_at, t.c.action, t.c.detail).where(
                t.c.project == uid).order_by(t.c.logged_at.desc()).limit(limit)).all()
        return [{"at": r[0], "action": r[1], "detail": r[2]} for r in rows]

    # ── GitHub credentials: a token or an App stored once ──
    # The token (and an App's private key) is held verbatim like every other connector secret;
    # redaction is the API's job. `config` holds the kind-specific fields: for `app` the app id,
    # private key, webhook secret and installations; for `app_broker` the broker URL and secret.
    def list_github_credentials(self) -> list[dict]:
        cols = ("name", "kind", "token", "api_url", "account", "created_at", "updated_at", "config")
        rows = [tuple(r[c] for c in cols) for r in self._rows("github_credentials")]
        out = []
        for r in rows:
            try:
                cfg = json.loads(r[7]) if r[7] else {}
            except (TypeError, ValueError):
                cfg = {}
            out.append({"name": r[0], "kind": r[1] or "token", "token": r[2] or "",
                        "api_url": r[3] or "", "account": r[4] or "",
                        "created_at": r[5], "updated_at": r[6],
                        "config": cfg if isinstance(cfg, dict) else {}})
        return out

    def get_github_credential(self, name: str) -> dict | None:
        return next((c for c in self.list_github_credentials() if c["name"] == name), None)

    def upsert_github_credential(self, name: str, token: str, kind: str = "token",
                                 api_url: str = "", account: str = "",
                                 config: dict | None = None) -> None:
        """Create or replace a credential. `config` None keeps the stored one (a token rotation
        does not wipe an App's installations); pass {} to clear it."""
        ts = now_utc()
        t = github_table
        # the write lock: a config kept from a read must not undo a change made after it
        with self._swrite, self.sessions_db.begin() as conn:
            if config is None:
                row = conn.execute(select(t.c.config).where(t.c.name == name)).first()
                cfg_json = row[0] if row and row[0] else None
            else:
                cfg_json = json.dumps(config) if config else None
            conn.execute(self.sessions_db.upsert(t).values(
                name=name, kind=kind, token=token or "", api_url=api_url or "",
                account=account or "", created_at=ts, updated_at=ts,
                config=cfg_json).on_conflict_do_update(
                index_elements=["name"], set_={
                    "kind": kind, "token": token or "", "api_url": api_url or "",
                    "account": account or "", "updated_at": ts, "config": cfg_json}))

    def update_github_credential_config(self, name: str, config: dict) -> None:
        """Replace only the kind-specific fields (an installation added or removed by a webhook)."""
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(github_table).where(github_table.c.name == name).values(
                config=json.dumps(config) if config else None, updated_at=now_utc()))

    def delete_github_credential(self, name: str) -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(delete(github_table).where(github_table.c.name == name))

    # ── metering ──────────────────────────────────────────────────────────────
    def usage(self) -> dict:
        """What this instance is costing on disk, for the metering endpoint (`storage_usage`). The
        run and delivery counts are 0 since agents and dispatch went (TR-1810); kept for old
        readers."""
        return {**self.storage_usage(), "agent_runs": 0, "dispatch_deliveries": 0}

    def storage_usage(self) -> dict:
        """The disk half of `usage()`, measured as `disk_bytes` measures it: `db_bytes` the session
        store (the SQLite file, or this cell's Postgres schema), `wal_bytes` its SQLite WAL,
        `archive_bytes` the archived parts, `events` the lines the sessions hold. /metrics reads
        this on every scrape: sizes and two sums, no table scan."""
        z = self._sizes()
        return {
            "db_bytes": z["db"],
            "wal_bytes": z["wal"],
            "archive_bytes": z["archive"],
            "events": z["lines"],
            # per source counts went with the source catalog's counter (TR-1811)
            "sources": [],
        }

    def key_events(self, source: str, key: str, limit: int = 200,
                   offset: int = 0) -> list[dict]:
        """One entity's events on one source, oldest first (a session read top to bottom)."""
        return self.key_events_from(source, key, limit, offset)[0]

    def key_events_from(self, source: str, key: str, limit: int = 200, offset: int = 0,
                        tail: dict | None = None) -> tuple[list[dict], str]:
        """`key_events` and where the lines came from: `table`, `archive` or `both` (the session's
        own table rows and archive, TR-1507). `tail`: the page is the session's end
        (`session_read._fetch`)."""
        rows, where = session_read.lines(self, source, key, limit, offset, tail)
        return [{"event_type": r["type"], "text": r["text"], "event_time": r["at"],
                 "labels": r["labels"]} for r in rows], where

    def key_payload_rows(self, source: str, key: str, limit: int = 200, offset: int = 0) -> list[dict]:
        """One entity's events with their lossless payload, oldest first (TR-1177: a session as a
        conversation). The payload is the transcript line as it came in."""
        return self.key_payload_rows_from(source, key, limit, offset)[0]

    def key_payload_rows_from(self, source: str, key: str, limit: int = 200, offset: int = 0,
                              tail: dict | None = None) -> tuple[list[dict], str]:
        """`key_payload_rows` and where the lines came from (see `key_events_from`)."""
        rows, where = session_read.lines(self, source, key, limit, offset, tail)
        return [{"event_type": r["type"], "text": r["text"], "event_time": r["at"],
                 "payload": r["payload"]} for r in rows], where

    def key_tool_result(self, source: str, key: str, tool_use_id: str) -> dict | None:
        """The stored line that holds one tool call's result in this entity's events, or None."""
        return self.key_tool_result_from(source, key, tool_use_id)[0]

    def key_tool_result_from(self, source: str, key: str,
                             tool_use_id: str) -> tuple[dict | None, str]:
        """`key_tool_result` and where the lines came from (see `key_events_from`)."""
        return session_read.tool_result(self, source, key, tool_use_id)

    # ── API keys (scoped credentials; only the SHA-256 of the secret is stored) ─
    # `api_keys` lives in the session store (TR-1608): these methods take no lock,
    # so find_api_key, which every authenticated request calls, no longer queues behind them.
    def insert_api_key(self, kid: str, name: str, prefix: str, hash_: str, scopes: list[str],
                       project: str | None = None, person_id: str | None = None,
                       expires_at: datetime | None = None) -> None:
        """`project` makes it a project key: it reads that project only (TR-335). `person_id`
        is the person it belongs to. From `expires_at` on, no lookup finds the key."""
        with self.sessions_db.begin() as conn:
            conn.execute(api_keys_table.insert().values(
                id=kid, name=name, prefix=prefix, hash=hash_, scopes=list(scopes),
                created_at=now_utc(), last_used_at=None, revoked_at=None,
                project=project or None, person_id=person_id or None, expires_at=expires_at))

    def list_api_keys(self, project: str | None = None) -> list[dict]:
        """Every key, newest first; with `project`, only that project's keys."""
        t = api_keys_table
        q = select(t.c.id, t.c.name, t.c.prefix, t.c.scopes, t.c.created_at, t.c.last_used_at,
                   t.c.revoked_at, t.c.project, t.c.person_id, t.c.expires_at)
        if project is not None:
            q = q.where(t.c.project == project)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(t.c.created_at.desc(), t.c.id)).all()
        # a key with no scopes gets none (least privilege), never a crash in the key list
        return [{"id": r[0], "name": r[1], "prefix": r[2], "scopes": r[3] or [],
                 "created_at": r[4], "last_used_at": r[5], "revoked_at": r[6],
                 "project": r[7], "person_id": r[8], "expires_at": r[9]} for r in rows]

    def get_api_key(self, kid: str) -> dict | None:
        t = api_keys_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.id, t.c.name, t.c.prefix, t.c.scopes, t.c.created_at,
                                    t.c.last_used_at, t.c.revoked_at, t.c.project,
                                    t.c.person_id, t.c.expires_at).where(t.c.id == kid)).first()
        if not r:
            return None
        return {"id": r[0], "name": r[1], "prefix": r[2], "scopes": r[3] or [],
                "created_at": r[4], "last_used_at": r[5], "revoked_at": r[6],
                "project": r[7], "person_id": r[8], "expires_at": r[9]}

    @staticmethod
    def _key_active():
        """The filter every key lookup applies: not revoked, not past its `expires_at`."""
        t = api_keys_table
        return and_(t.c.revoked_at.is_(None), or_(t.c.expires_at.is_(None), t.c.expires_at > now_utc()))

    # Licence-independent by design (TR-915): never consult licence or team here.
    def find_api_key(self, hash_: str) -> dict | None:
        """Active (not revoked, not expired) key by secret hash, or None."""
        t = api_keys_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.id, t.c.name, t.c.scopes, t.c.last_used_at, t.c.project,
                                    t.c.person_id).where(
                t.c.hash == hash_, self._key_active())).first()
        if not r:
            return None
        return {"id": r[0], "name": r[1], "scopes": r[2] or [], "last_used_at": r[3],
                "project": r[4], "person_id": r[5]}

    # Licence-independent by design (TR-915): never consult licence or team here.
    def caller_of_key(self, hash_: str) -> dict | None:
        """The caller a key's secret hash names, in one statement (TR-1828): the active key as
        find_api_key gives it, `person` (its bound person, as get_person gives it, or None),
        `people` (how many people the cell has) and `only_local` (only_local_person). None for no
        active key."""
        t, p = api_keys_table, people_table
        active = p.c.removed_at.is_(None)
        live = select(p.c.id).where(active)
        q = (select(t.c.id.label("key_id"), t.c.name.label("key_name"), t.c.scopes, t.c.last_used_at,
                    t.c.project, t.c.person_id, *[c.label("p_" + c.name) for c in p.c],
                    select(func.count()).select_from(live.subquery()).scalar_subquery().label("n_people"),
                    select(func.min(p.c.id)).where(active).scalar_subquery().label("first_id"))
             .select_from(t.outerjoin(p, p.c.id == t.c.person_id))
             .where(t.c.hash == hash_, self._key_active()))
        with self.sessions_db.read() as conn:
            r = conn.execute(q).first()
        if not r:
            return None
        m = r._mapping
        person = ({c.name: m["p_" + c.name] for c in p.c} if m["p_id"] is not None else None)
        return {"id": m["key_id"], "name": m["key_name"], "scopes": m["scopes"] or [],
                "last_used_at": m["last_used_at"], "project": m["project"], "person_id": m["person_id"],
                "person": self._person_row(person) if person else None,
                "people": int(m["n_people"] or 0),
                "only_local": int(m["n_people"] or 0) == 1 and m["first_id"] == "local"}

    # Licence-independent by design (TR-915): never consult licence or team here.
    def key_person_id(self, kid: str) -> str | None:
        """The person an active key is bound to, None for an unbound or unknown key (unlike a
        credential's person, this never falls back to `local`)."""
        t = api_keys_table
        with self.sessions_db.read() as conn:
            return conn.execute(select(t.c.person_id).where(
                t.c.id == kid, self._key_active())).scalar_one_or_none()

    def set_key_person(self, kid: str, person_id: str | None) -> bool:
        """Bind an active key to a person (None unbinds it). False when there is no such key."""
        t = api_keys_table
        with self.sessions_db.begin() as conn:
            done = conn.execute(update(t).where(t.c.id == kid, t.c.revoked_at.is_(None)).values(
                person_id=person_id))
        return done.rowcount > 0

    # ── People: who is on the cell. A key belongs to one; the credential names the person ─
    _PERSON_COLS = tuple(people_table.c[n] for n in (
        "id", "name", "email", "emails", "github", "is_admin", "created_at", "created_via",
        "picture", "removed_at"))
    PICTURE_MAX = 2048

    @staticmethod
    def _person_row(r) -> dict:
        return {"id": r["id"], "name": r["name"], "email": r["email"],
                "emails": list(r["emails"] or []), "github": r["github"],
                "is_admin": bool(r["is_admin"]), "created_at": r["created_at"],
                "created_via": r["created_via"], "picture": r["picture"] or None,
                "removed_at": r["removed_at"]}

    @classmethod
    def check_picture(cls, picture) -> str | None:
        """A picture address as stored: None for none (None or empty), ValueError when it is not
        one https address of at most PICTURE_MAX characters. The cell never fetches it; the
        console shows it in an img (TR-1016)."""
        if picture is None:
            return None
        if not isinstance(picture, str):
            raise ValueError("picture must be an https address")
        p = picture.strip()
        if not p:
            return None
        if len(p) > cls.PICTURE_MAX:
            raise ValueError(f"picture is at most {cls.PICTURE_MAX} characters")
        if not re.match(r"^https://[^\s/?#]+[^\s]*$", p) or any(c in p for c in "\"'<>"):
            raise ValueError("picture must be an https address")
        return p

    @staticmethod
    def _norm_email(e) -> str | None:
        e = str(e or "").strip().lower()
        return e or None

    @classmethod
    def check_email(cls, email) -> str | None:
        """The main email, lowercased: None for none (None or empty), ValueError when it is not
        a string holding an @."""
        if email is None:
            return None
        if not isinstance(email, str):
            raise ValueError("email must be an email address")
        e = cls._norm_email(email)
        if e and "@" not in e:
            raise ValueError(f"{e!r} is not an email address")
        return e

    @classmethod
    def _norm_emails(cls, emails) -> list[str]:
        """A list of addresses, lowercased, without repeats. Anything else (a bare string would
        be split into letters) or an entry without an @ raises ValueError."""
        if emails is None:
            return []
        if not isinstance(emails, list) or not all(isinstance(x, str) for x in emails):
            raise ValueError("emails must be a list of email addresses")
        out = [e for e in dict.fromkeys(cls._norm_email(x) for x in emails) if e]
        bad = next((e for e in out if "@" not in e), None)
        if bad:
            raise ValueError(f"{bad!r} is not an email address")
        return out

    def _taken_emails(self, emails: list[str], besides: str | None = None, conn=None) -> str | None:
        """The first of `emails` another person already has (as the main or an extra email)."""
        people = self._people(conn)
        for e in emails:
            for p in people:
                if p["id"] != besides and e in ([p["email"]] + p["emails"]):
                    return e
        return None

    def create_person(self, name: str, email: str | None = None, emails: list[str] | None = None,
                      github: str | None = None, is_admin: bool = False,
                      via: str = "admin") -> dict:
        """Add a person. Emails and the GitHub login are kept lowercased and are unique across
        people; a clash raises ValueError naming it."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("name is required")
        email = self.check_email(email)
        extra = self._norm_emails(emails)
        github = str(github or "").strip().lstrip("@").lower() or None
        pid = "p_" + uuid.uuid4().hex[:10]
        # the check and the insert are one transaction (one writer at a time on SQLite) and sit
        # under the write lock so two callers in this process cannot both pass the check on Postgres
        with self._swrite, self.sessions_db.begin() as conn:
            clash = self._taken_emails(([email] if email else []) + extra, conn=conn)
            if clash:
                raise ValueError(f"{clash} already belongs to another person")
            if github and any(p["github"] == github for p in self._people(conn)):
                raise ValueError(f"the GitHub login {github} already belongs to another person")
            conn.execute(people_table.insert().values(
                id=pid, name=name, email=email, emails=extra, github=github,
                is_admin=bool(is_admin), created_at=now_utc(), created_via=via))
        return self.get_person(pid)

    def get_person(self, pid: str) -> dict | None:
        r = self._rows("people").one("id", pid)
        return self._person_row(r) if r else None

    def people_by_ids(self, ids) -> dict[str, dict]:
        """{id: person, as get_person gives it} for the people among `ids`, removed ones too, in
        one read (TR-1819)."""
        by = self._rows("people").by("id")
        return {i: self._person_row(by[i][0]) for i in sorted({i for i in ids if i}) if i in by}

    def _people(self, conn=None) -> list[dict]:
        """list_people; `conn` is the caller's open session store transaction, if it has one."""
        if conn is None:
            return [self._person_row(r) for r in self._rows("people") if r["removed_at"] is None]
        q = select(*self._PERSON_COLS).where(people_table.c.removed_at.is_(None)).order_by(
            people_table.c.created_at, people_table.c.id)
        return [self._person_row(r._mapping) for r in conn.execute(q).all()]

    def list_people(self) -> list[dict]:
        """Everyone on the cell, oldest first (`local` first on a cell that has it)."""
        return self._people()

    def find_person_by_email(self, email: str) -> dict | None:
        """The person with this main or extra email, ignoring case."""
        e = self._norm_email(email)
        if not e:
            return None
        return next((p for p in self.list_people() if e in ([p["email"]] + p["emails"])), None)

    def find_person_by_github(self, login: str) -> dict | None:
        g = str(login or "").strip().lstrip("@").lower()
        if not g:
            return None
        return next((p for p in self.list_people() if p["github"] == g), None)

    def update_person(self, pid: str, **fields) -> dict | None:
        """Change name, email, emails, github, is_admin or picture (anything else is ignored). None
        when there is no such person; ValueError when an email or login belongs to someone else,
        or the picture is not an https address."""
        cur = self.get_person(pid)
        if not cur:
            return None
        new = dict(cur)
        if "name" in fields:
            new["name"] = str(fields["name"] or "").strip()
            if not new["name"]:
                raise ValueError("name cannot be empty")
        if "email" in fields:
            new["email"] = self.check_email(fields["email"])
        if "emails" in fields:
            new["emails"] = self._norm_emails(fields["emails"])
        if "github" in fields:
            new["github"] = str(fields["github"] or "").strip().lstrip("@").lower() or None
        if "is_admin" in fields:
            new["is_admin"] = bool(fields["is_admin"])
        if "picture" in fields:
            new["picture"] = self.check_picture(fields["picture"])
        with self._swrite, self.sessions_db.begin() as conn:
            clash = self._taken_emails(([new["email"]] if new["email"] else []) + new["emails"],
                                       besides=pid, conn=conn)
            if clash:
                raise ValueError(f"{clash} already belongs to another person")
            if new["github"] and any(p["github"] == new["github"] and p["id"] != pid
                                     for p in self._people(conn)):
                raise ValueError(f"the GitHub login {new['github']} already belongs to another person")
            conn.execute(update(people_table).where(people_table.c.id == pid).values(
                name=new["name"], email=new["email"], emails=new["emails"], github=new["github"],
                is_admin=new["is_admin"], picture=new["picture"]))
        return self.get_person(pid)

    def remove_person(self, pid: str) -> bool:
        """They left: off the list of people and the seat count, every key bound to them revoked, no
        longer lead of a project or assignee of an open ticket. The row stays so what they did keeps their
        name, and coming back makes a new person.
        False when there is no such person on the cell. `local` owns what has no owner: ValueError."""
        if pid == "local":
            raise ValueError("this person cannot be removed")
        cur = self.get_person(pid)
        if not cur or cur.get("removed_at"):
            return False
        with self.sessions_db.read() as conn:
            keys = list(conn.execute(select(api_keys_table.c.id).where(
                api_keys_table.c.person_id == pid, api_keys_table.c.revoked_at.is_(None))).scalars())
        for kid in keys:
            self.revoke_api_key(kid)
        t = tickets_table
        # one transaction: the guard above answers False once removed_at is set, so a crash must
        # not leave it set with the tickets still theirs
        with self._swrite, self.sessions_db.begin() as conn:
            # open tickets only: a finished one keeps the name of who did it. A NULL status or
            # stage is open (NOT IN is not true for NULL, TR-1692)
            conn.execute(update(t).where(
                t.c.assignee_person_id == pid,
                or_(t.c.status.is_(None), t.c.status.not_in(("done", "canceled"))),
                or_(t.c.stage.is_(None), t.c.stage.not_in(("merged", "shipped"))))
                .values(assignee_person_id=None))
            # what they led or held is nobody's now: it falls to the next owner in line
            # (factory_owners), and the project says it has no lead
            conn.execute(update(projects_table).where(
                projects_table.c.lead_person_id == pid).values(lead_person_id=None))
            conn.execute(update(people_table).where(people_table.c.id == pid).values(
                removed_at=now_utc()))
        return True

    def claim_local(self, email: str, name: str | None = None) -> dict | None:
        """The cell's owner arrives: `local` becomes them (their name and email) instead of a new
        person being made, so what `local` owns (projects without a lead, desk items addressed to
        no one, keys bound to no one) stays theirs. Only while `local` is unclaimed (no email)
        and nobody else has this email; None otherwise."""
        e = self.check_email(email)
        if not e:
            return None
        with self._swrite, self.sessions_db.begin() as conn:
            local = next((p for p in self._people(conn) if p["id"] == "local"), None)
            if not local or local["email"] or local["emails"]:
                return None
            if self._taken_emails([e], conn=conn):
                return None
            conn.execute(update(people_table).where(people_table.c.id == "local").values(
                name=str(name or "").strip() or e.split("@")[0], email=e))
        return self.get_person("local")

    def person_or_create(self, email: str, name: str | None = None, via: str = "key",
                         owner: bool = False) -> dict:
        """The person with this email, made first when there is none (named by `name`, else by
        the part of the email before the @). Asking twice for one email gives one person. With
        `owner` (the cell's owner, as the control plane says) an unclaimed `local` becomes them."""
        e = self.check_email(email)
        if not e:
            raise ValueError("an email is required")
        found = self.find_person_by_email(e)
        if found:
            return found
        if owner:
            claimed = self.claim_local(e, name)
            if claimed:
                return claimed
        try:
            return self.create_person(str(name or "").strip() or e.split("@")[0], email=e, via=via)
        except ValueError:
            # two callers asked for one new email at once: the other one made the person first
            found = self.find_person_by_email(e)
            if found:
                return found
            raise

    def only_local_person(self) -> bool:
        """True while `local` is the only person on the cell: a key nobody has bound still acts
        as them, so a single-user cell keeps working."""
        return [r["id"] for r in self._rows("people") if r["removed_at"] is None] == ["local"]

    def touch_api_key(self, kid: str, stale_after: float | None = None) -> None:
        """Stamp the key's last use now. With `stale_after` (seconds) only when its stamp is older
        than that, or missing: one conditional UPDATE, so two requests that both saw an old stamp
        write it once."""
        t = api_keys_table
        now = now_utc()
        q = update(t).where(t.c.id == kid)
        if stale_after is not None:
            q = q.where(or_(t.c.last_used_at.is_(None),
                            t.c.last_used_at < now - timedelta(seconds=stale_after)))
        with self.sessions_db.begin() as conn:
            conn.execute(q.values(last_used_at=now))

    def revoke_api_key(self, kid: str) -> bool:
        """Revoke the key. False when there is no active key `kid`."""
        t = api_keys_table
        with self._swrite:
            with self.sessions_db.read() as conn:
                hit = conn.execute(select(t.c.id).where(
                    t.c.id == kid, t.c.revoked_at.is_(None))).first()
            if not hit:
                return False
            with self.sessions_db.begin() as conn:
                conn.execute(update(t).where(t.c.id == kid, t.c.revoked_at.is_(None)).values(
                    revoked_at=now_utc()))
        return True
