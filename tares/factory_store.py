"""Storage for the software factory on Tares (P-TR-176, M2 onward), mixed into Store.

Validation lives in tares/factory.py; these methods trust what they are handed. The tables are in
the session store (session_store/tables.py); a write takes the store's `_swrite`, like the rest of
Store.
"""
from __future__ import annotations

from collections.abc import Mapping

import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import (Integer, Text, and_, bindparam, case, cast, delete, false, func, insert,
                        literal, null, or_, select, true, type_coerce, union, union_all, update)
from sqlalchemy import literal_column
from sqlalchemy import text as sql_text

from . import claude_usage_hourly as hourly
from .claude_usage_store import CREW_ROLES as CREW_USAGE_ROLES
from . import metrics
from .envelope import now_utc
from .integrations import SLOTS
from . import read_sets as reads
from .session_store.pr_columns import CARD as PR_CARD, card_facts, pr_columns, pr_key
from .session_store.tables import (project_sessions, session_commands, session_messages,
                                   session_states, session_stations, session_turns, session_usage,
                                   session_meters, session_usage_hourly)
from .session_store.tables import sessions as sessions_table
from .session_store.tables import pr_events as pr_events_table
from .session_store.tables import pull_requests as prs_table
from .session_store.tables import integration_keys as integration_keys_table
from .session_store.tables import ticket_history as history_table
from .session_store.tables import ticket_numbers as numbers_table
from .session_store.tables import tickets as tickets_table
from .session_store.tables import milestones as milestones_table
from .session_store.tables import milestone_check_results as milestone_results_table
from .session_store.tables import milestone_acceptances as acceptances_table
from .session_store.tables import ticket_checks as checks_table
from .session_store.tables import challenges as challenges_table
from .session_store.tables import reviews as reviews_table
from .session_store.tables import review_findings as findings_table
from .session_store.tables import rule_proposals as proposals_table
from .session_store.tables import assumptions as assumptions_table
from .session_store.tables import desk_items as desk_table
from .session_store.tables import decisions as decisions_table
from .session_store.tables import handovers as handovers_table
from .session_store.tables import handover_overrides as overrides_table
from .session_store.tables import grants as grants_table
from .session_store.tables import pending_memory as pending_table
from .session_store.tables import crews as crews_table
from .session_store.tables import spec_questions as questions_table
from .session_store.tables import people as people_table
from .session_store.tables import signoffs as signoffs_table
from .session_store.tables import answers as answers_table
from .session_store.tables import waiting_told as told_table
from .session_store.tables import guardrail_rules as rules_table
from .session_store.tables import guardrail_pairs as pairs_table
from .session_store.tables import integration_choices as choices_table
from .session_store.tables import integration_connections as connections_table
from .session_store.tables import project_integrations as picks_table
from .session_store.tables import pending_writeback as writeback_table
from .session_store.tables import project_secrets as secrets_table
from .session_store.tables import project_required_checks as required_table
from .session_store.tables import merge_queue as queue_table
from .session_store.tables import review_waits as waits_table
from .session_store.tables import review_requests as requests_table
from .session_store.tables import project_merge_method as method_table
from .session_store.tables import repo_maps as maps_table
from .session_store.tables import repo_map_history as map_history_table
from .session_store.tables import brain_repos as brain_table
from .session_store.tables import brain_repo_folders as brain_folders_table
from .session_store.tables import brain_repo_updates as brain_updates_table
from .session_store.tables import brain_calls as brain_calls_table
from .session_store.tables import standup_sends as standup_sends_table
from .session_store.types import UTCDateTime

log = logging.getLogger("tares.factory_store")


def _loggable(x) -> str:
    """A stored name or key for a log line: control characters written out, so a newline in a
    stored row cannot start a forged line."""
    return re.sub(r"[\x00-\x1f\x7f]", lambda m: repr(m.group())[1:-1], str(x))


def _no_nul(v):
    """Free text for a text column: Postgres takes no NUL byte in text, so a string is kept without
    it, on both engines. Anything else comes back as it is."""
    return v.replace("\x00", "") if isinstance(v, str) else v


# A real challenger line nests a few levels. The bound is far under where the parser, a copy or the
# response encoder raises RecursionError, which varies with the Python version and the call stack.
CHALLENGE_MAX_DEPTH = 100


def challenge_json(text):
    """`json.loads` for a challenger line's payload. One nested more than CHALLENGE_MAX_DEPTH
    objects and lists deep raises ValueError, as text that is not JSON does (TR-1712)."""
    try:
        o = json.loads(text)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    level = [o]
    for _ in range(CHALLENGE_MAX_DEPTH + 1):     # level by level: no recursion here
        level = [x for x in level if isinstance(x, (dict, list))]
        if not level:
            return o
        level = [v for x in level for v in (x.values() if isinstance(x, dict) else x)]
    raise ValueError("nested too deeply")


# The slots a project may choose for itself; the others are the factory's alone (TR-839).
PROJECT_SLOTS = ("tickets", "review", "ci")

# a station row lists this many of its earlier sessions; the rest are read a page at a time (TR-1500)
EARLIER_KEPT = 5
# what joins the columns of a station's newest row into the one value its lookup returns (TR-1856)
_HEAD_SEP = "\x1f"
# the stored states of a session that no longer runs: ended, or replaced by a fresh session (TR-1856)
ENDED_STATES = ("ended", "replaced")


def _json_value(v):
    """A JSON column's value as read: the parsed value of its text, None for text that is not JSON."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v
# where a grant with no given_at sorts on the Crew page's Grants tab, and the cursor that reaches it (TR-1860)
GRANT_NO_DAY = datetime(1970, 1, 1, tzinfo=timezone.utc)
# the monitoring integrations kept in the tracing settings (TR-866)
MONITORING_NAMES = ("off", "rius", "otlp")

# Words that say "a session" and not a station: shown without parentheses next to a person's name.
GENERIC_BY = ("", "a session", "claude code session", "github")


def by_label(person: dict | None, by: str | None) -> str | None:
    """How a record of who did it reads: "Kiran (crew-builder-1)" for a person acting through a
    station, the person's name alone when nothing names a station, and what was stored (the
    station, the caller's name) when no person stood behind the call."""
    name = (person or {}).get("name")
    by = (by or "").strip()
    if not name:
        return by or None
    return name if by in GENERIC_BY or by == name else f"{name} ({by})"


class MapChanged(Exception):
    """A repo map was written since the writer read it; `.current` is the map now (None: none)."""

    def __init__(self, current: dict | None):
        super().__init__("the repo map changed since it was read")
        self.current = current



# the bounce ladder (TR-1092): the bounces at which a ticket climbs a step, the orchestrator's and then
# the desk's; the merge queue's own pass is written under this name (factory.MERGE_QUEUE)
BOUNCE_LADDER = (3, 5)
BOUNCE_REASON_KEPT = 2000
MERGE_QUEUE_BY = "merge-queue"

# ── the sets of the small factory tables (TR-1828): each read whole, once per request ──
reads.define("crews", lambda scope: select(crews_table).order_by(
    crews_table.c.last_seen.desc().nulls_last(), crews_table.c.id))
reads.define("handovers", lambda scope: select(handovers_table).order_by(
    handovers_table.c.handed_at.asc().nulls_last(), handovers_table.c.project))
reads.define("overrides", lambda scope: select(overrides_table).order_by(
    overrides_table.c["at"].asc().nulls_last(), overrides_table.c.handed_by.asc().nulls_last(),
    overrides_table.c.person_id.asc().nulls_last(), overrides_table.c.reason.asc().nulls_last()))

reads.define("integrations", lambda scope: union_all(
    select(literal("connection").label("kind"), connections_table.c.slot, connections_table.c.name,
           connections_table.c.settings, connections_table.c.updated_at, connections_table.c.updated_by),
    select(literal("default").label("kind"), choices_table.c.slot, choices_table.c.name,
           null().label("settings"), choices_table.c.updated_at, choices_table.c.updated_by)))
reads.define("questions", lambda scope: select(questions_table).order_by(
    questions_table.c.asked_at.asc().nulls_last(), questions_table.c.project,
    cast(func.substr(questions_table.c.id, 2), Integer)))
reads.define("grants", lambda scope: select(grants_table))
reads.define("guardrail_rules", lambda scope: select(rules_table))
reads.define("guardrail_pairs", lambda scope: select(pairs_table))
reads.define("project_integrations", lambda scope: select(picks_table))
reads.define("required_checks", lambda scope: select(required_table))
reads.define("merge_methods", lambda scope: select(method_table))

# ── the work tables (TR-1828): read at the request's scope, by project ──
def _work_set(name: str, table, *order, base=None):
    """A work set's statement: `base` (every column of `table`) at the scope, in `order`."""
    return lambda scope: reads.where(base if base is not None else select(table), name, scope,
                                     table).order_by(*order)


reads.define("milestones", lambda scope: reads.where(select(milestones_table), "milestones", scope,
                                                     milestones_table).order_by(*FactoryStore._ms_order()),
             column="project")
reads.define("milestone_results", _work_set(
    "milestone_results", milestone_results_table, milestone_results_table.c.checked_at.asc().nulls_last(),
    milestone_results_table.c.id), column="project", key_column="milestone")
reads.define("milestone_acceptances", _work_set(
    "milestone_acceptances", acceptances_table, acceptances_table.c.milestone),
    column="project", key_column="milestone")


def _latest_reviews(scope):
    """The newest round of each ticket's reviews, and the newest of the merge queue's own, at the
    scope: the rounds `last_reviews` chooses the standing one from (TR-657). The same window on
    both databases."""
    from .factory import MERGE_QUEUE
    r = reviews_table
    ranked = reads.where(select(
        r, func.row_number().over(
            partition_by=[r.c.ticket, case((r.c.by_station == MERGE_QUEUE, 1), else_=0)],
            order_by=r.c.round.desc().nulls_last()).label("rn")), "latest_reviews", scope, r).subquery()
    return select(*[c for c in ranked.c if c.name != "rn"]).where(ranked.c.rn == 1).order_by(
        ranked.c.round.asc().nulls_last(), ranked.c.id)


reads.define("ticket_history", _work_set("ticket_history", history_table,
                                         history_table.c.changed_at.nulls_last()),
             column="project", ticket_column="ticket", key_column="ticket")
reads.define("stage_history", lambda scope: reads.where(
    select(history_table.c.ticket, history_table.c.value, history_table.c.changed_at).where(
        history_table.c.field == "stage"), "stage_history", scope, history_table),
    column="project", ticket_column="ticket", key_column="ticket")
reads.define("ticket_checks", _work_set("ticket_checks", checks_table, checks_table.c.checked_at.desc().nulls_last(),
                                        checks_table.c.id.desc()),
             column="project", ticket_column="ticket", key_column="ticket")
reads.define("reviews", _work_set("reviews", reviews_table, reviews_table.c.round.asc().nulls_last(),
                                  reviews_table.c.id),
             column="project", ticket_column="ticket", key_column="ticket")
reads.define("latest_reviews", _latest_reviews, column="project", ticket_column="ticket", key_column="ticket")


def _latest_findings(scope):
    """The findings of the latest reviews at the scope (raised in one, or fixed in one): what
    `last_reviews` shows of a standing round, without every finding of every round."""
    latest = _latest_reviews(scope).subquery()
    f = findings_table
    return select(f).where(or_(f.c.review.in_(select(latest.c.id)), f.c.fixed_in.in_(select(latest.c.id)))
                           ).order_by(f.c.number.asc().nulls_last(), f.c.id)


reads.define("latest_findings", _latest_findings, column="project", ticket_column="ticket",
             key_column="ticket")
reads.define("findings", _work_set("findings", findings_table, findings_table.c.number.asc().nulls_last(),
                                   findings_table.c.id),
             column="project", ticket_column="ticket", key_column="ticket")

reads.define("assumptions", _work_set("assumptions", assumptions_table,
                                      assumptions_table.c.number.asc().nulls_last()), column="project")
reads.define("open_assumptions", lambda scope: select(assumptions_table).where(
    assumptions_table.c.state == "open").order_by(
    assumptions_table.c.made_at.asc().nulls_last(), assumptions_table.c.project.asc().nulls_last(),
    assumptions_table.c.number.asc().nulls_last()))
reads.define("open_desk", lambda scope: select(desk_table).where(desk_table.c.state == "open").order_by(
    desk_table.c.blocking.desc().nulls_last(), desk_table.c.created_at.asc().nulls_last(),
    desk_table.c.number.asc().nulls_last()))


def _decisions(scope):
    """A project's decisions and the cell-wide ones (asked with no project), each with its desk
    item's number, newest first."""
    d, k = decisions_table, desk_table
    q = select(d, k.c.number.label("desk_number")).select_from(d.outerjoin(k, k.c.id == d.c.desk_item))
    cond = reads.condition(reads.SETS["decisions"], scope, d)
    if cond is not None:
        q = q.where(or_(cond, d.c.project.is_(None)))
    return q.order_by(d.c.decided_at.desc().nulls_last())


reads.define("decisions", _decisions, column="project")

# every repo's chosen decision folders (a small table: a few folders per connected repo), so the
# brain's list reads them once for all its repos
reads.define("brain_folders", lambda scope: select(
    brain_folders_table.c.repo, brain_folders_table.c.path, brain_folders_table.c.chosen_by,
    brain_folders_table.c.chosen_at).order_by(brain_folders_table.c.repo, brain_folders_table.c.path))

reads.define("open_merges", lambda scope: select(queue_table).where(
    queue_table.c.state.in_(FactoryStore.MERGE_OPEN)).order_by(*FactoryStore._mq_order()))

# ── what waits for a person (TR-1832) ──
# Home reads the waiting list's rows of the whole cell (the small sets above); a project's page reads
# only its project's, from these, so its waiting list costs the same however big the cell is.
def _waiting_set(name: str, table, base, *order):
    return lambda scope: reads.where(base, name, scope, table).order_by(*order)


reads.define("open_desk_of", _waiting_set(
    "open_desk_of", desk_table, select(desk_table).where(desk_table.c.state == "open"),
    desk_table.c.blocking.desc().nulls_last(), desk_table.c.created_at.asc().nulls_last(),
    desk_table.c.number.asc().nulls_last()), column="project")
reads.define("open_questions_of", _waiting_set(
    "open_questions_of", questions_table, select(questions_table).where(questions_table.c.state == "open"),
    questions_table.c.asked_at.asc().nulls_last(), questions_table.c.project,
    cast(func.substr(questions_table.c.id, 2), Integer)), column="project")
# what waits of the whole cell (Home): only the open questions and the waiting project grants (TR-1835)
reads.define("open_questions", lambda scope: select(questions_table).where(questions_table.c.state == "open").order_by(
    questions_table.c.asked_at.asc().nulls_last(), questions_table.c.project,
    cast(func.substr(questions_table.c.id, 2), Integer)))
reads.define("waiting_grants", lambda scope: select(grants_table).where(
    grants_table.c.state == "waiting", grants_table.c.kind == "project").order_by(grants_table.c.id))
reads.define("waiting_grants_of", _waiting_set(
    "waiting_grants_of", grants_table, select(grants_table).where(
        grants_table.c.state == "waiting", grants_table.c.kind == "project"), grants_table.c.id),
    column="project")
reads.define("waiting_merges_of", lambda scope: reads.where(select(queue_table).where(
    queue_table.c.state == "waiting_approval"), "waiting_merges_of", scope, queue_table).order_by(
    *FactoryStore._mq_order()), column="project_uid")


def _stuck_stations(name: str):
    """The sessions stopped at a prompt in their terminal (`waiting`, TR-1461) that are their
    station's newest session, by the order the Crew page's roll-up keeps (its newest line, else
    when it was first seen, then the session id): an old session left waiting, whose station has
    started a new one since, is not stuck. Each with its station, crew, crew's person and when it
    last wrote. One statement; the project's page names its project (session_stations.project)."""
    def make(scope):
        from .session_map import SOURCE
        ss, st, sx, cr, ps = session_stations, session_states, sessions_table, crews_table, project_sessions
        s2, x2 = ss.alias("newer"), sx.alias("newer_lines")
        # the project the session last named (project_sessions): a station with none of its own
        # says nothing of its reason to a reader who cannot see that project
        named = (select(ps.c.project).where(ps.c.session == ss.c.session)
                 .order_by(ps.c.linked_at.desc()).limit(1).scalar_subquery())
        # the session worked in a project since deleted: its reason may name it, so it is not told
        from .session_store.tables import projects as projects_t
        gone = (select(ps.c.session).where(ps.c.session == ss.c.session,
                                           ps.c.project.not_in(select(projects_t.c.id)))).exists()

        def lines(t, s):
            return and_(t.c.session == s.c.session, t.c.source == SOURCE, t.c.line_count > 0)
        last = func.coalesce(sx.c.last_line_at, ss.c.seen_at)
        last2 = func.coalesce(x2.c.last_line_at, s2.c.seen_at)
        newer = (select(s2.c.session).select_from(s2.outerjoin(x2, lines(x2, s2)))
                 .where(s2.c.station == ss.c.station, s2.c.session != ss.c.session,
                        or_(s2.c.crew_id == ss.c.crew_id, and_(s2.c.crew_id.is_(None), ss.c.crew_id.is_(None))),
                        or_(last2 > last, and_(last2 == last, s2.c.session > ss.c.session),
                            and_(last.is_(None), last2.is_not(None)))))
        q = (select(ss.c.session, ss.c.station, ss.c.role, ss.c.project, ss.c.crew_id, st.c.reason,
                    st.c.state_at, last.label("last_at"), cr.c.person_id, named.label("named"),
                    gone.label("gone"))
             .select_from(st.join(ss, ss.c.session == st.c.session).outerjoin(sx, lines(sx, ss))
                          .outerjoin(cr, cr.c.id == ss.c.crew_id))
             .where(st.c.state == "waiting", ~newer.exists()))
        return reads.where(q, name, scope, ss).order_by(st.c.state_at.asc().nulls_last(), ss.c.session)
    return make


reads.define("stuck_stations", _stuck_stations("stuck_stations"))
reads.define("stuck_stations_of", _stuck_stations("stuck_stations_of"), column="project")

reads.define("project_sessions", _work_set("project_sessions", project_sessions,
                                           project_sessions.c.linked_at, project_sessions.c.session),
             column="project")


# a project's pull requests (TR-1838): the rows that name a ticket, for the project page, which has
# the tickets already; and the same rows with only their tickets' ref, title, stage and pull request,
# read by id in the same statement, for the project's Pull requests tab, which reads no other ticket.
# A row whose ticket links another pull request now is the reader's to leave out
# (screens/factory_project.links_it): the row keeps its ticket until another ticket's link takes it
def _pull_requests(scope):
    p = prs_table
    return reads.where(select(p).where(p.c.ticket.is_not(None)), "pull_requests", scope, p).order_by(
        p.c.repo, p.c.number)


def _pull_request_cards(scope):
    p, t = prs_table, tickets_table
    q = (select(p, t.c.identifier.label("ticket_identifier"), t.c.number.label("ticket_number"),
                t.c.title.label("ticket_title"), t.c.stage.label("ticket_stage"), t.c.pr.label("ticket_pr"))
         .join(t, and_(t.c.id == p.c.ticket, t.c.project == p.c.project)))
    # in the order of the project's ticket list, as the cards were made from it
    return reads.where(q, "pull_request_cards", scope, p).order_by(
        t.c.position.nulls_last(), t.c.created_at.nulls_last(), t.c.number.nulls_last(), t.c.id,
        p.c.repo, p.c.number)


reads.define("pull_requests", _pull_requests, column="project")
reads.define("pull_request_cards", _pull_request_cards, column="project")

class FactoryStore:
    """Methods Store gains for the factory. Expects self.sessions_db and self._swrite."""

    # ── the person behind a record (TR-619) ───────────────────────────────────
    def _person_refs(self, ids) -> dict[str, dict]:
        """{id: {id, name}} for the people among `ids`. Call without the lock held."""
        by = self._rows("people").by("id")
        return {i: {"id": i, "name": by[i][0]["name"]} for i in sorted({i for i in ids if i}) if i in by}

    def _with_people(self, rows: list[dict], by_key: str | None = "by") -> list[dict]:
        """Each row's `person_id` becomes `person` ({id, name} or None), and `by_label` says who
        did it in words (the person, and the station when there is one). `by_key` is the row's
        own name for the station; None adds the person alone."""
        refs = self._person_refs(r.get("person_id") for r in rows)
        for r in rows:
            r["person"] = refs.get(r.pop("person_id", None))
            if by_key:
                r["by_label"] = by_label(r["person"], r.get(by_key))
        return rows

    # ── upgrade and clean-up ──────────────────────────────────────────────────
    def _lock_numbering(self, conn, key: str) -> None:
        """Until the transaction of `conn` ends, a second process doing the same read-then-write
        under `key` waits. SQLite needs nothing: `begin()` already holds the one write lock."""
        if self.sessions_db.dialect == "postgresql":
            conn.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})

    def _merge_split_crews(self) -> None:
        """A person's crew recorded without its machine, before the cell had a licence, and the same
        crew recorded with one since are one crew (TR-1223): its sessions move to the crew with the
        machine and the bare record goes. Only when the person has exactly one crew of that name with
        a machine; with several it can't be told which. One transaction."""
        t = crews_table
        with self.sessions_db.begin() as conn:
            hourly.hold(self, conn)   # the hourly totals' gate first, then the crews' lock (TR-1857)
            self._lock_numbering(conn, "tares_crews")
            groups: dict = {}
            for r in conn.execute(select(t)).fetchall():
                groups.setdefault((r.person_id, r.name), []).append(r)
            merges = []
            for crews in groups.values():
                bare = [c for c in crews if not c.machine]
                named = [c for c in crews if c.machine]
                if len(named) == 1 and bare:
                    merges.append((named[0], bare))
            # the sessions that change crew, read and locked before anything is written, so their
            # hourly totals are labelled with the crew they moved to in this same transaction
            moved = conn.execute(select(session_stations.c.session).where(session_stations.c.crew_id.in_(
                [b.id for _, bare in merges for b in bare]))).scalars().all() if merges else []
            covered = hourly.lock_covered(self, conn, moved)
            for keep, bare in merges:
                firsts = [c.first_seen for c in [keep, *bare] if c.first_seen is not None]
                lasts = [c.last_seen for c in [keep, *bare] if c.last_seen is not None]
                for b in bare:
                    conn.execute(update(session_stations).where(session_stations.c.crew_id == b.id)
                                 .values(crew_id=keep.id))
                    conn.execute(delete(t).where(t.c.id == b.id))
                conn.execute(update(t).where(t.c.id == keep.id).values(
                    first_seen=min(firsts) if firsts else None,
                    last_seen=max(lasts) if lasts else None))
            hourly.relabel(conn, covered)

    def _first_override_entries(self) -> None:
        """An override kept before the log existed is its first entry (TR-640). One with no time of
        its own takes the hand-over's, else now, so a log entry always has a time, and the
        hand-over is stamped the same way: get_handover compares the two times to say it was
        overridden. One transaction."""
        h, o = handovers_table, overrides_table
        now = literal(now_utc(), UTCDateTime())
        with self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_override_log")
            conn.execute(insert(o).from_select(
                ["project", "at", "reason", "person_id", "handed_by"],
                select(h.c.project, func.coalesce(h.c.override_at, h.c.handed_at, now),
                       h.c.override_reason, func.coalesce(h.c.override_person_id, h.c.person_id),
                       h.c.handed_by)
                .where(h.c.override_reason.is_not(None), h.c.project.not_in(
                    select(o.c.project).where(o.c.project.is_not(None))))))
            conn.execute(update(h).where(h.c.override_reason.is_not(None), h.c.override_at.is_(None))
                         .values(override_at=func.coalesce(h.c.handed_at, now)))

    def _factory_upgrade(self) -> None:
        """Tickets from before numbers get them, in plan order, per project. Sessions that played
        a station before crews existed (TR-628) join the crew `crew` of the person `local`."""
        with self.sessions_db.read() as conn:
            bare = conn.execute(select(session_stations.c.session).where(
                session_stations.c.crew_id.is_(None)).limit(1)).first()
        if bare:
            cid = self._crew_id("crew", "local", "", now_utc())
            with self.sessions_db.begin() as conn:
                hourly.hold(self, conn)
                joined = conn.execute(select(session_stations.c.session).where(
                    session_stations.c.crew_id.is_(None))).scalars().all()
                covered = hourly.lock_covered(self, conn, joined)
                for i in range(0, len(joined), 500):   # those read and locked, a chunk at a time
                    conn.execute(update(session_stations).where(
                        session_stations.c.session.in_(joined[i:i + 500]), session_stations.c.crew_id.is_(None))
                        .values(crew_id=cid))
                hourly.relabel(conn, covered)   # their usage counts for that crew (TR-1857)
        self._merge_split_crews()
        self._first_override_entries()
        t, n = tickets_table, numbers_table
        with self.sessions_db.begin() as conn:
            for project in conn.execute(select(t.c.project).where(
                    t.c.number.is_(None), t.c.project.is_not(None)).distinct()).scalars().all():
                top = conn.execute(select(func.max(t.c.number)).where(
                    t.c.project == project)).scalar() or 0
                todo = conn.execute(select(t.c.id).where(
                    t.c.project == project, t.c.number.is_(None)
                ).order_by(*self._ticket_order())).scalars().all()
                for i, tid in enumerate(todo, top + 1):
                    conn.execute(update(t).where(t.c.id == tid).values(number=i))
                ins = self.sessions_db.upsert(n).values(project=project, last=top + len(todo))
                conn.execute(ins.on_conflict_do_update(index_elements=["project"], set_={
                    "last": self.sessions_db.greatest(n.c.last, ins.excluded["last"])}))
        self._credentials_to_factory()

    def _credentials_to_factory(self) -> None:
        """Credentials live only at the factory (TR-1380). Each step is idempotent, so a start with
        nothing to move changes nothing:

          1. an integration_choices row from before holds the integration settings: they become
             that integration's connection (unless it already has one) and the row keeps only the
             pointer. Monitoring has none: it lives in the tracing settings.
          2. a project's own row keeps its non-secret, non-address fields. The secrets and
             addresses it held move to the factory connection of the same integration, only when
             that integration has none yet; the project's copy goes either way. The integration
             always ends up with a connection (empty if no row held anything to move, made after
             all the rows that did), so the project's pick stays connected. An integration that is not installed has no schema,
             so every key counts as a secret.
          3. a guardrail pair's integration settings move the same way, and the pair keeps none.
             Pairs of one scope and project that are then the same (hook, integration, on_fail)
             are one: the oldest stays.

        Sealed project secrets (TR-775) are not touched. One transaction. Lock held, or no other
        thread yet."""
        from .integrations import registry

        def moves(slot: str, name: str, key: str) -> bool:
            cls = registry.get(slot, name)
            if cls is None:
                return True
            kinds = {f.name: f.kind for f in cls.settings_schema}
            return kinds.get(key, "secret") in ("secret", "url")

        def connect(conn, slot: str, name: str, settings: dict, at, by, origin: str = "") -> None:
            """Make the connection unless there is one. When there is, the settings given are
            dropped: each key whose value differs from the kept one is logged, by integration,
            origin and key name only, never the value."""
            t = connections_table
            kept = conn.execute(select(t.c.settings).where(t.c.slot == slot, t.c.name == name)).first()
            if kept is not None:
                have = self._load_settings(kept[0])
                for k in sorted(k for k, v in settings.items() if have.get(k) != v):
                    log.warning("integration upgrade: %s %s: %s from %s differs from the connection "
                                "kept at the factory and is dropped", slot, _loggable(name), _loggable(k),
                                _loggable(origin or "a row"))
                return
            conn.execute(insert(t).values(slot=slot, name=name, settings=settings, updated_at=at,
                                          updated_by=by))

        at = now_utc()
        bare: list = []
        choices, picks, pairs = choices_table, picks_table, pairs_table
        with self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            for slot, name, raw, up_at, up_by in conn.execute(
                    select(choices.c.slot, choices.c.name, choices.c.settings, choices.c.updated_at,
                           choices.c.updated_by)
                    .where(choices.c.slot != "monitoring").order_by(choices.c.slot)).fetchall():
                have = self._load_settings(raw)
                connect(conn, slot, name, have, up_at or at, up_by or "upgrade",
                        "the factory's earlier choice")
                if have:
                    conn.execute(update(choices).where(choices.c.slot == slot).values(settings={}))
            for uid, slot, name, raw in conn.execute(
                    select(picks.c.project_uid, picks.c.slot, picks.c.name, picks.c.settings)
                    .order_by(picks.c.project_uid, picks.c.slot)).fetchall():
                have = self._load_settings(raw)
                gone = {k: v for k, v in have.items() if moves(slot, name, k)}
                if not gone:
                    # the pick needs a connection to stand on, made below once every row that holds
                    # something to move has had its turn: an empty one made now would win over it
                    bare.append((slot, name))
                    continue
                connect(conn, slot, name, gone, at, "upgrade", f"project {uid}")
                conn.execute(update(picks).where(picks.c.project_uid == uid, picks.c.slot == slot)
                             .values(settings={k: v for k, v in have.items() if k not in gone}))
            seen: set = set()
            for pid, scope, uid, hook, name, raw, on_fail, made in sorted(
                    conn.execute(select(pairs.c.id, pairs.c.scope, pairs.c.project_uid, pairs.c.hook,
                                        pairs.c.integration, pairs.c.settings, pairs.c.on_fail,
                                        pairs.c.created_at)).fetchall(),
                    key=lambda r: int(r[0][2:])):
                have = self._load_settings(raw)
                if have:
                    connect(conn, "guardrails", name, have, made or at, "upgrade", f"guardrail pair {pid}")
                    conn.execute(update(pairs).where(pairs.c.id == pid).values(settings={}))
                key = (scope, uid, hook, name, on_fail or "block")
                if key in seen:
                    conn.execute(delete(pairs).where(pairs.c.id == pid))
                seen.add(key)
            for slot, name in bare:
                connect(conn, slot, name, {}, at, "upgrade")

    def _next_ticket_number(self, conn, project: str) -> int:
        """The project's next ticket number, never one given out before. One statement in the
        caller's transaction, so two writers cannot get the same number: the second waits for the
        project's row until the first commits, and adds to what it finds there."""
        t, n = tickets_table, numbers_table
        after_tickets = select(func.coalesce(func.max(t.c.number), 0) + 1).where(
            t.c.project == project).scalar_subquery()
        ins = self.sessions_db.upsert(n).values(project=project, last=after_tickets)
        return conn.execute(ins.on_conflict_do_update(index_elements=["project"], set_={
            "last": self.sessions_db.greatest(n.c.last + 1, ins.excluded["last"])
        }).returning(n.c.last)).scalar_one()

    def _factory_forget_project(self, uid: str) -> None:
        """A project is deleted: its factory rows go. Lock held."""
        with self.sessions_db.begin() as conn:
            conn.execute(delete(numbers_table).where(numbers_table.c.project == uid))
            for t in (history_table, milestones_table, checks_table, milestone_results_table,
                      acceptances_table, reviews_table, findings_table, assumptions_table,
                      desk_table, grants_table, decisions_table, handovers_table, overrides_table,
                      questions_table, signoffs_table, rules_table, secrets_table,
                      required_table, method_table, prs_table):
                conn.execute(delete(t).where(t.c.project == uid))
            for t in (pairs_table, picks_table, queue_table, waits_table):
                conn.execute(delete(t).where(t.c.project_uid == uid))
            conn.execute(delete(pending_table).where(pending_table.c.scope == uid))
        self._secrets_changed()

    # ── milestones (TR-411) ───────────────────────────────────────────────────
    @staticmethod
    def _ms_row(r) -> dict:
        m = reads.own(dict(r if isinstance(r, Mapping) else r._mapping))
        return {**m, "goal": m["goal"] or "", "checks": m["checks"] or []}

    @staticmethod
    def _keep_milestones_done(conn, milestones) -> None:
        """Set or clear `done_at` of `milestones` from their tickets, in the caller's write
        transaction (TR-1839): the one place a milestone's done state is worked out. Done is
        factory.milestone_done (every ticket that is not canceled merged or closed); a milestone
        that becomes done keeps the moment it first did until it stops being done. Every ticket
        write that can change it calls this for the milestones it touched: a ticket made in one, a
        stage, status or pull request that changed, a ticket moved in or out, one deleted."""
        from .factory import milestone_done
        ids = sorted({m for m in milestones if m})
        if not ids:
            return
        t, m = tickets_table, milestones_table
        # the milestones with their done_at and their tickets, in one statement; a write only when
        # one of them changes
        was: dict[str, object] = {}
        by: dict[str, list[dict]] = {}
        for r in conn.execute(select(m.c.id, m.c.done_at, t.c.id.label("ticket"), t.c.stage, t.c.status, t.c.pr)
                              .select_from(m.outerjoin(t, t.c.milestone == m.c.id)).where(m.c.id.in_(ids))).all():
            was[r.id] = r.done_at
            if r.ticket is not None:
                by.setdefault(r.id, []).append({"stage": r.stage, "status": r.status, "pr": r.pr})
        done = [i for i in was if milestone_done(by.get(i, [])) and was[i] is None]
        undone = [i for i in was if not milestone_done(by.get(i, [])) and was[i] is not None]
        if done:
            conn.execute(update(m).where(m.c.id.in_(done)).values(done_at=now_utc()))
        if undone:
            conn.execute(update(m).where(m.c.id.in_(undone)).values(done_at=None))

    def milestone_ticket_states(self, milestone: str) -> list[dict]:
        """The tickets of one milestone with only what counts them (id, stage, status, pull
        request), in one statement of that milestone's rows: the Overview's Milestones box counts
        its current milestone from these, not from a walk over the project's tickets (TR-1839)."""
        t = tickets_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.id, t.c.stage, t.c.status, t.c.pr)
                                .where(t.c.milestone == milestone)).all()
        return [{"id": r.id, "stage": r.stage, "status": r.status, "pr": r.pr} for r in rows]

    @staticmethod
    def _ms_order():
        t = milestones_table
        return (t.c.position.asc().nulls_last(), t.c.created_at.asc().nulls_last(), t.c.id)

    @staticmethod
    def _insert_milestone(conn, project: str, name: str, goal: str, checks: list[dict] | None,
                          position: float | None, owner: str, external_id: str | None,
                          target: date | None = None) -> str:
        """A new row, after the project's last when no position is given. In the caller's
        transaction."""
        t = milestones_table
        if position is None:
            last = conn.execute(select(func.max(t.c.position)).where(
                t.c.project == project)).scalar()
            position = (last or 0) + 1
        mid = "ms_" + uuid.uuid4().hex[:10]
        ts = now_utc()
        conn.execute(insert(t).values(
            id=mid, project=project, owner=owner, external_id=external_id, name=name,
            goal=goal or "", checks=checks or [], position=float(position), target=target,
            created_at=ts, updated_at=ts))
        return mid

    def create_milestone(self, project: str, name: str, goal: str = "",
                         checks: list[dict] | None = None, position: float | None = None,
                         owner: str = "tares", external_id: str | None = None,
                         target: date | None = None) -> str:
        with self._swrite, self.sessions_db.begin() as conn:
            return self._insert_milestone(conn, project, name, goal, checks, position, owner,
                                          external_id, target)

    def adopt_milestone(self, project: str, owner: str, external_id: str, name: str,
                        goal: str | None, checks: list[dict] | None = None,
                        position: float | None = None, new_goal: str = "") -> str:
        """The Tares row of a milestone that was just made in Linear or GitHub (TR-851): the row of
        this project with this owner and external id, else the project's Tares-owned milestone of
        the same name (written before the milestone existed there), else a new one. Look and write
        are one locked step. A row found takes the owner, the external id and the goal and checks
        given (a position only when given). `new_goal` is the goal of a new row when `goal` is None,
        so a sync can fill a new row from the tracker without touching a found one. The syncs
        insert through here too. Returns the row's id."""
        t = milestones_table
        with self._swrite, self.sessions_db.begin() as conn:
            found = None
            if external_id is not None:      # `== None` would match every row without one
                found = conn.execute(select(t.c.id).where(
                    t.c.project == project, t.c.owner == owner,
                    t.c.external_id == external_id).order_by(*self._ms_order()).limit(1)).scalar()
            if found is None:
                # the name is compared here: SQLite's lower() changes ASCII letters only
                low = name.lower()
                found = next((r.id for r in conn.execute(select(t.c.id, t.c.name).where(
                    t.c.project == project, t.c.owner == "tares").order_by(*self._ms_order()))
                    if r.name is not None and r.name.lower() == low), None)
            if found is None:
                return self._insert_milestone(conn, project, name,
                                              goal if goal is not None else new_goal, checks,
                                              position, owner, external_id)
            values: dict = {"owner": owner, "external_id": external_id, "updated_at": now_utc()}
            if goal is not None:
                values["goal"] = goal
            if checks is not None:
                values["checks"] = checks
            if position is not None:
                values["position"] = float(position)
            conn.execute(update(t).where(t.c.id == found).values(values))
            return found

    def update_milestone(self, mid: str, **fields) -> None:
        allowed = {"name", "goal", "checks", "position", "owner", "external_id", "target"}
        values: dict = {"updated_at": now_utc()}
        for col, v in fields.items():
            if col not in allowed:
                continue
            values[col] = (v or []) if col == "checks" else v
        t = milestones_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == mid).values(values))

    def record_milestone_check(self, project: str, milestone: str, idx: int, result: str,
                               note: str | None, by_kind: str, by_name: str | None,
                               person_id: str | None, at) -> None:
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(milestone_results_table).values(
                id="mc_" + uuid.uuid4().hex[:10], project=project, milestone=milestone,
                idx=int(idx), result=result, note=note or None, by_kind=by_kind,
                by_name=by_name or None, person_id=person_id or None, checked_at=at))

    def milestone_check_results(self, milestones: list[str]) -> dict[str, dict[int, dict]]:
        """{milestone: {index: the latest result {result, note, by_kind, by_name, at}}}."""
        if not milestones:
            return {}
        want = set(milestones)
        rows = [reads.Row(r) for r in self._rows("milestone_results", self._milestone_projects(milestones))
                if r["milestone"] in want]
        out: dict[str, dict[int, dict]] = {}
        for r in rows:
            out.setdefault(r.milestone, {})[int(r.idx)] = {
                "result": r.result, "note": r.note, "by_kind": r.by_kind, "by_name": r.by_name,
                "person_id": r.person_id, "at": r.checked_at}
        return out

    def accept_milestone(self, project: str, milestone: str, by_name: str | None,
                         person_id: str | None, at) -> None:
        t = acceptances_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.milestone == milestone))
            conn.execute(insert(t).values(
                milestone=milestone, project=project, by_name=by_name or None,
                person_id=person_id or None, accepted_at=at))

    def milestone_acceptances(self, milestones: list[str]) -> dict[str, dict]:
        if not milestones:
            return {}
        want = set(milestones)
        return {r["milestone"]: {"by": r["by_name"], "person_id": r["person_id"], "at": r["accepted_at"]}
                for r in self._rows("milestone_acceptances", self._milestone_projects(milestones))
                if r["milestone"] in want}

    def _milestone_projects(self, milestones) -> "reads.Scope":
        """The ask for the projects of `milestones`: their projects, found in the request's
        `milestones` set (the rows these milestones came from), else every project, read once."""
        return self._projects_of("milestones", milestones)

    def _projects_of(self, name: str, keys) -> "reads.Scope":
        """The ask for the rows that belong to `keys` (milestone or ticket ids): their projects,
        found in the request's `name` set, or in what it read of it already, else the keys."""
        ctx = reads.current()
        if ctx is None:
            return reads.keys(keys)
        found = ([self._rows(name, ctx.scope)] if ctx.scope.kind in ("open", "handed", "project")
                 else ctx.read_rows(self.sessions_db, name))
        project: dict = {}
        for rows in found:
            for k, rs in rows.by("id").items():
                project.setdefault(k, rs[0]["project"])
        if keys and all(k in project for k in keys):
            if ctx.scope.kind in ("open", "handed", "project"):
                return reads.ids(project[k] for k in keys)
            # a CELL route: every project the request read these rows of, so a later ask about
            # another of them is answered from this one read
            return reads.ids(set(project.values()))
        return reads.keys(keys)

    def _ticket_projects(self, tickets) -> "reads.Scope":
        """The ask for the rows of `tickets` in a table of ticket rows: their projects, found in the
        request's `tickets` set, else the tickets themselves."""
        return self._projects_of("tickets", tickets)

    def list_milestones(self, project: str) -> list[dict]:
        return [self._ms_row(r) for r in
                self._rows("milestones", reads.PROJECT(project)).where("project", project)]

    def milestones_in(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its milestones in order} for `projects`, in one statement of only their rows,
        the same statement however many projects it names (the crew's project list, TR-1846)."""
        if not projects:
            return {}
        m = milestones_table
        out: dict[str, list[dict]] = {}
        with self.sessions_db.read() as conn:
            for r in conn.execute(select(m).where(m.c.project.in_(sorted(set(projects))))
                                  .order_by(m.c.project, *self._ms_order())):
                out.setdefault(r.project, []).append(self._ms_row(r))
        return out

    def milestones_to_check(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its milestones that are done (`done_at`, TR-1839) and not accepted, in order}
        for `projects`, in one statement of only those rows: no ticket is read (TR-1847)."""
        m, a = milestones_table, acceptances_table
        # the statement runs with no project too (the id no project has), so the crew's check-in
        # makes the same statements whatever the person leads
        q = (select(m).where(m.c.project.in_(sorted(set(projects)) or [""]), m.c.done_at.is_not(None),
                             ~select(a.c.milestone).where(a.c.milestone == m.c.id).exists())
             .order_by(m.c.project, *self._ms_order()))
        out: dict[str, list[dict]] = {}
        with self.sessions_db.read() as conn:
            for r in conn.execute(q):
                out.setdefault(r.project, []).append(self._ms_row(r))
        return out

    def led_milestones(self, projects: list[str]) -> tuple[dict[str, list[dict]], set[str]]:
        """(to check, ready to finish) for the crew's led projects, in one statement (TR-1949):
        to check is {project: its milestones done (`done_at`) and not accepted, in order}, as
        milestones_to_check gives it; ready to finish is the projects with at least one milestone,
        every one accepted, and no open ticket outside a milestone (open: not done or canceled,
        and not merged or shipped, as factory.finished says). The milestone rows come with their
        acceptance and a NOT EXISTS over the project's tickets with no milestone, in the same form
        as the open-ticket read of `my_work`; no ticket row comes back."""
        from .factory import DONE_STATUSES
        m, a, t = milestones_table, acceptances_table, tickets_table
        loose = (select(t.c.id).where(
            t.c.project == m.c.project, t.c.milestone.is_(None),
            or_(t.c.status.is_(None), t.c.status.notin_(DONE_STATUSES)),
            or_(t.c.stage.is_(None), t.c.stage.notin_(("merged", "shipped")))).exists())
        q = (select(m, a.c.milestone.label("accepted_ms"), loose.label("loose_open"))
             .select_from(m.outerjoin(a, a.c.milestone == m.c.id))
             .where(m.c.project.in_(sorted(set(projects)) or [""]))
             .order_by(m.c.project, *self._ms_order()))
        rows: dict[str, list] = {}
        with self.sessions_db.read() as conn:
            for r in conn.execute(q):
                rows.setdefault(r.project, []).append(r)
        to_check: dict[str, list[dict]] = {}
        ready: set[str] = set()
        for project, rs in rows.items():
            for r in rs:
                if r.done_at is not None and r.accepted_ms is None:
                    to_check.setdefault(project, []).append(
                        self._ms_row({k: v for k, v in r._mapping.items() if k not in ("accepted_ms", "loose_open")}))
            if all(r.accepted_ms is not None for r in rs) and not any(r.loose_open for r in rs):
                ready.add(project)
        return to_check, ready

    def milestones_by_project(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its milestones in order} in one query (the home page)."""
        if not projects:
            return {}
        by = self._rows("milestones", reads.ids(projects)).by("project")
        return {p: [self._ms_row(r) for r in by.get(p, [])] for p in projects}

    def get_milestone(self, project: str, ref: str) -> dict | None:
        """A milestone of the project by id, Linear id, or name (any case)."""
        ref = (ref or "").strip()
        if not ref:
            return None
        # matched here, not in SQL: SQLite's lower() changes ASCII letters only
        low = ref.lower()
        return next((m for m in self.list_milestones(project)
                     if m["id"] == ref or m["external_id"] == ref
                     or (m["name"] is not None and m["name"].lower() == low)), None)

    # ── crews (TR-628) ────────────────────────────────────────────────────────
    def _crew_id(self, name: str, person_id: str, machine: str, at) -> str:
        """The id of the crew (person, name, machine), made on first sight; last_seen moves up
        to `at`. One transaction, so two writers cannot both make the crew."""
        t = crews_table

        def seen(conn, cid, last) -> None:
            if at is not None and (last is None or at > last):
                conn.execute(update(t).where(t.c.id == cid).values(last_seen=at))

        with self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_crews")
            pick, adopt = self._choose_crew(conn, person_id, name, machine)
            if pick is not None:
                if adopt:   # a crew without a machine takes the one this line names
                    conn.execute(update(t).where(t.c.id == pick.id).values(machine=machine))
                seen(conn, pick.id, pick.last_seen)
                return pick.id
            cid = "c_" + uuid.uuid4().hex[:10]
            conn.execute(insert(t).values(id=cid, name=name, person_id=person_id, machine=machine,
                                          first_seen=at, last_seen=at))
            return cid

    @staticmethod
    def _choose_crew(conn, person_id: str, name: str, machine: str):
        """(the crew row (id, last_seen, machine) a line of (person, name, machine) belongs to, or None;
        whether that crew, recorded without a machine, takes this one): the one rule of which crew is
        which, shared by a station line (`_crew_id`) and an assign (`find_crew`). The exact match first.
        Else a crew recorded without its machine (a cell with no licence keeps none) and the same crew
        named with one (once a licence is on, or off again) are one crew (TR-1223): the line joins the
        person's only other crew of that name, and a crew without a machine takes the one this line
        names. With several machines it can't be told which one it was: None."""
        t = crews_table
        r = conn.execute(select(t.c.id, t.c.last_seen, t.c.machine).where(
            t.c.person_id == person_id, t.c.name == name, t.c.machine == machine)).first()
        if r:
            return r, False
        others = conn.execute(select(t.c.id, t.c.last_seen, t.c.machine).where(
            t.c.person_id == person_id, t.c.name == name)).fetchall()
        bare = [o for o in others if not o.machine]
        named = [o for o in others if o.machine]
        if machine and bare and not named:
            return bare[0], True
        if not machine and len(named) == 1:
            return named[0], False
        return None, False

    def find_crew(self, person_id: str, name: str, machine: str) -> str | None:
        """The id of the crew a line of (person, name, machine) would be filed under (`_choose_crew`),
        or None; never makes or changes one (TR-1856: an assign names the holder's crew by it)."""
        with self.sessions_db.read() as conn:
            pick, _ = self._choose_crew(conn, person_id, (name or "").strip() or "crew", (machine or "").strip())
        return pick.id if pick is not None else None

    def resolve_crew(self, name: str | None, person_id: str | None, machine: str | None,
                     at) -> str:
        """The crew a station line belongs to: the crew's name (`crew` when the line names none),
        the person whose recording it is (`local` when it carries none) and the machine ('' when
        unknown). Made on first sight."""
        with self._swrite:
            return self._crew_id((name or "").strip() or "crew", person_id or "local",
                                 (machine or "").strip(), at)

    def list_crews(self) -> list[dict]:
        """Every crew the cell has seen, with its person's name, newest activity first."""
        rows = self._rows("crews").all
        refs = self._person_refs(r["person_id"] for r in rows)
        return [{"id": r["id"], "name": r["name"], "machine": r["machine"] or "",
                 "first_seen": r["first_seen"], "last_seen": r["last_seen"], "ended_at": r["ended_at"],
                 "person_id": r["person_id"],
                 "person": refs.get(r["person_id"]) or {"id": r["person_id"], "name": None}}
                for r in rows]

    # ── stations (TR-418, TR-420) ─────────────────────────────────────────────
    def set_session_station(self, session: str, station: str, role: str, parent: str,
                            project: str | None, at, crew_id: str | None = None,
                            runtime: str | None = None, model: str | None = None) -> None:
        """`runtime` and `model` (TR-1600): what a Codex station's lines say it runs on; a Claude
        Code session's lines name neither, and a later line that does not name one keeps the last."""
        t = session_stations
        stmt = self.sessions_db.upsert(t).values(
            session=session, station=station, role=role or None, parent=parent or None,
            project=project, seen_at=at, crew_id=crew_id, runtime=runtime or None, model=model or None)
        x = stmt.excluded
        stmt = stmt.on_conflict_do_update(index_elements=["session"], set_={
            "station": x.station, "role": x.role, "parent": x.parent,
            "project": func.coalesce(x.project, t.c.project),
            "crew_id": func.coalesce(x.crew_id, t.c.crew_id),
            "runtime": func.coalesce(x.runtime, t.c.runtime),
            "model": func.coalesce(x.model, t.c.model)})
        with self.sessions_db.begin() as conn:
            # the session's usage counts for its crew, and the station's project, from here on and back to
            # its first reply (TR-1857): its hourly totals are labelled again in this transaction, under
            # the gate and its lock, taken before anything is read or written
            hourly.hold(self, conn)
            covered = hourly.lock_covered(self, conn, [session])
            new = conn.execute(select(t.c.session).where(t.c.session == session)).first() is None
            conn.execute(stmt)
            if crew_id:
                self._station_reported(conn, session, station, crew_id, new)
            hourly.relabel(conn, covered)

    def _station_reported(self, conn, session: str, station: str, crew_id: str, new: bool) -> None:
        """A station's session reported in (TR-1856). Its crew runs again when that session is the
        station's newest and has not ended, and a session reporting for the first time, when it is the
        station's newest, takes over the open tickets its station holds in that crew, so the Crew page
        finds them by crew and session."""
        cr, st, tk = crews_table, session_states, tickets_table
        nw = session_stations.alias("newest")
        newest = (select(nw.c.session).where(nw.c.crew_id == crew_id, nw.c.station == station,
                                             nw.c.seen_at.is_not(None))
                  .order_by(nw.c.seen_at.desc()).limit(1).scalar_subquery())
        conn.execute(update(cr).where(
            cr.c.id == crew_id, cr.c.ended_at.is_not(None), newest == session,
            ~select(st.c.session).where(st.c.session == session, st.c.state.in_(ENDED_STATES)).exists())
            .values(ended_at=None))
        if new:   # a late first line of an older session takes nothing over: only the station's newest
            conn.execute(update(tk).where(
                newest == session, tk.c.holder_crew_id == crew_id, tk.c.holder == station,
                or_(tk.c.status.is_(None), tk.c.status.not_in(("done", "canceled"))),
                or_(tk.c.stage.is_(None), tk.c.stage.not_in(("merged", "shipped"))))
                .values(holder_session=session))

    def session_station(self, session: str) -> dict | None:
        t = session_stations
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.station, t.c.role, t.c.parent, t.c.project).where(
                t.c.session == session)).first()
        return {"station": r[0], "role": r[1], "parent": r[2], "project": r[3]} if r else None

    def newest_session_line_at(self, source: str = "claude_code"):
        """When the newest line of a Claude Code session on `source` was written, from the sessions
        table; None when the cell holds none. A Codex station's lines share the source and are left
        out (its station row says runtime codex), and so are those of a station on GitHub Copilot CLI."""
        sx, ss = sessions_table, session_stations
        q = (select(func.max(sx.c.last_line_at))
             .select_from(sx.outerjoin(ss, ss.c.session == sx.c.session))
             .where(sx.c.source == source, or_(ss.c.runtime.is_(None), ss.c.runtime.notin_(("codex", "github_copilot")))))
        with self.sessions_db.read() as conn:
            return conn.execute(q).scalar()

    def station_sessions(self, source: str) -> list[dict]:
        """Every session that played a station, with its station, role, parent and project, when
        it started and last did something (from its lines on `source`), its state, and the
        project it last named (project_sessions, a deleted private one left out), newest
        activity first."""
        ss, st, sx = session_stations, session_states, sessions_table
        named = self._named_project(self.deleted_private_projects())
        # the lines come from the sessions table in the same read (TR-1499)
        j = (ss.outerjoin(st, st.c.session == ss.c.session)
             .outerjoin(sx, and_(sx.c.session == ss.c.session, sx.c.source == source,
                                 sx.c.line_count > 0)))
        q = (select(ss.c.session, ss.c.station, ss.c.role, ss.c.parent, ss.c.project, ss.c.seen_at,
                    st.c.state, st.c.reason, st.c.state_at, named, ss.c.crew_id, sx.c.started_at,
                    sx.c.last_line_at, sx.c.line_count, ss.c.runtime, ss.c.model)
             .select_from(j))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        out = []
        for r in rows:
            first, last, n = r[11], r[12], int(r[13] or 0)
            out.append({"session": r[0], "station": r[1], "role": r[2], "parent": r[3],
                        "project": r[4] or r[9], "seen_at": r[5], "started_at": first or r[5],
                        "last_at": last or r[5], "lines": n, "state": r[6],
                        "state_reason": r[7], "state_at": r[8], "crew_id": r[10],
                        "runtime": r[14], "model": r[15]})
        out.sort(key=lambda s: s["last_at"].timestamp() if s["last_at"] else float("-inf"),
                 reverse=True)
        return out

    def stuck_stations(self, project: str | None = None) -> list[dict]:
        """The stations stopped at a prompt in their terminal, one row each (its newest session,
        `_stuck_stations`): {session, name, role, project, crew_id, state, state_reason, state_at,
        last_at, projects (its own, else the one its session last named), gone (it worked in a
        project since deleted), person}. `project` keeps those whose station works on it (a project's page);
        None reads the whole cell (Home)."""
        rows = (self._rows("stuck_stations_of", reads.PROJECT(project)) if project
                else self._rows("stuck_stations"))
        refs = self._person_refs(r["person_id"] for r in rows)
        return [{"session": r["session"], "name": r["station"], "role": r["role"],
                 "project": r["project"], "crew_id": r["crew_id"], "state": "waiting",
                 "state_reason": r["reason"], "state_at": r["state_at"], "last_at": r["last_at"],
                 # the Crew page's rule: its own project, else the one its session last named
                 "projects": [r["project"] or r["named"]] if (r["project"] or r["named"]) else [],
                 "gone": bool(r["gone"]),
                 "person": (refs.get(r["person_id"]) or {"id": r["person_id"], "name": None})
                 if r["person_id"] else None}
                for r in rows]

    def station_people(self, names, project: str | None = None) -> dict[str, list[str]]:
        """{station name: the people of the crews that have a station of that name}, each crew's
        once, by crew id: who asked a desk question a station put there. `project` (a project's
        page) keeps the stations of that project and those of none (the orchestrator, the
        reviewer)."""
        names = sorted({n for n in names if n})
        if not names:
            return {}
        ss, cr = session_stations, crews_table
        q = (select(ss.c.station, cr.c.id, cr.c.person_id).distinct()
             .select_from(cr.join(ss, ss.c.crew_id == cr.c.id)).where(ss.c.station.in_(names))
             .order_by(ss.c.station, cr.c.id))
        if project:
            q = q.where(or_(ss.c.project == project, ss.c.project.is_(None)))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        out: dict[str, list[str]] = {}
        for name, _, person in rows:
            if person:
                out.setdefault(name, []).append(person)
        return out

    @staticmethod
    def _named_project(left_out=()):
        """The project a session_stations row's session last named, as a subquery of that row,
        the ids in `left_out` passed over."""
        ss, ps = session_stations, project_sessions
        q = select(ps.c.project).where(ps.c.session == ss.c.session)
        if left_out:
            q = q.where(ps.c.project.not_in(sorted(left_out)))
        return q.order_by(ps.c.linked_at.desc()).limit(1).scalar_subquery()

    def _station_projects(self):
        """A query of (crew id, station, project), each once: the station's project of each of its
        sessions, else the one the session last named. A deleted private project stays in it,
        unlike in a session row's own project: what hides a station by these goes on hiding it
        (TR-1708)."""
        ss = session_stations
        return select(ss.c.crew_id, ss.c.station,
                      func.coalesce(ss.c.project, self._named_project())).distinct()

    def sessions_tied_to(self, sessions: list[str], projects) -> set[str]:
        """Of `sessions`, the ones that played a station whose own project, or else the one the
        session last named, is in `projects`, a deleted private one counted (TR-1708)."""
        ss = session_stations
        tied = func.coalesce(ss.c.project, self._named_project()).in_(sorted(projects))
        out: set[str] = set()
        for i in range(0, len(sessions), 500):
            with self.sessions_db.read() as conn:
                out.update(conn.execute(select(ss.c.session).where(
                    ss.c.session.in_(list(sessions[i:i + 500])), tied)).scalars())
        return out

    def _station_join(self, source: str):
        """The sessions a station played, with their state and, once the sessions table has caught
        up, their lines on `source`: (join, the session row's project when the station has none of
        its own, last activity)."""
        ss, st, sx = session_stations, session_states, sessions_table
        named = self._named_project(self.deleted_private_projects())
        j = (ss.outerjoin(st, st.c.session == ss.c.session)
             .outerjoin(sx, and_(sx.c.session == ss.c.session, sx.c.source == source,
                                 sx.c.line_count > 0)))
        return j, named, func.coalesce(sx.c.last_line_at, ss.c.seen_at)

    @staticmethod
    def _joined_row(r) -> dict:
        """A station_sessions row from the columns `station_rollup` and `station_earlier` select."""
        first, last, n = r[11], r[12], int(r[13] or 0)
        return {"session": r[0], "station": r[1], "role": r[2], "parent": r[3],
                "project": r[4] or r[9], "seen_at": r[5], "started_at": first or r[5],
                "last_at": last or r[5], "lines": n, "state": r[6],
                "state_reason": r[7], "state_at": r[8], "crew_id": r[10],
                "runtime": getattr(r, "runtime", None), "model": getattr(r, "model", None)}

    def _hidden_session(self, hidden, own):
        """The condition, on a session_stations row, that the caller must not read its session
        (TR-1704): it worked in a project in `hidden`, the ones the caller cannot see
        (`_sessions_in`), and its crew is not one of `own`, the caller's own crews, whose
        sessions they read whole. A session that also worked elsewhere is hidden whole."""
        if not hidden:
            return false()
        ss = session_stations
        found = self._sessions_in(hidden).cte("hidden_sessions")
        return and_(ss.c.session.in_(select(found.c.session)),
                    ss.c.crew_id.is_(None) | ss.c.crew_id.not_in(sorted(own)))

    def station_rollup(self, source: str, keep: int = EARLIER_KEPT,
                       hidden=frozenset(), own=frozenset(), totals: bool = True) -> list[dict]:
        """One row per station (crew id and name), however many sessions played it (TR-1500):
        `cur` the newest session (as station_sessions gives it), `earlier` the `keep` most recent
        before it, `earlier_count` how many there are in all, and the totals over every session:
        `projects` (sorted), `usage` (None when none of them has any) and `coordination_calls`.
        `usage` leaves out the replies that count for a project in `hidden` (the ones the caller
        cannot see, TR-1696). `earlier`, `earlier_count` and `coordination_calls` leave out the
        sessions the caller must not read (`_hidden_session`, TR-1704); `cur` is the newest
        session all the same, and `cur_hidden` says it is one of those, for the caller of this to
        blank. `projects` covers every session.
        These are grouped queries, so the answer stays the size of the stations.
        `totals` False reads only who runs (TR-1634): `crew_id`, `station`, `cur` and `projects`,
        no earlier session and no total."""
        if not totals:
            keep = 0
        ss, sx = session_stations, sessions_table
        j, named, last = self._station_join(source)
        unread = case((self._hidden_session(hidden, own), 1), else_=0)
        every = (select(ss.c.session, ss.c.station, ss.c.role, ss.c.parent, ss.c.project,
                        ss.c.seen_at, session_states.c.state, session_states.c.reason,
                        session_states.c.state_at, named.label("named"), ss.c.crew_id,
                        sx.c.started_at, sx.c.last_line_at, sx.c.line_count,
                        sx.c.coordination_calls, last.label("last"), unread.label("unread"),
                        ss.c.runtime, ss.c.model)
                 .select_from(j).subquery())
        key = (every.c.crew_id, every.c.station)
        newest = (every.c.last.desc().nulls_last(), every.c.session.desc())
        ranked = select(
            every, func.row_number().over(partition_by=key, order_by=newest).label("rank"),
            # the place among the sessions of the same kind, the readable ones or the others
            func.row_number().over(partition_by=(*key, every.c.unread),
                                   order_by=newest).label("kind_rank")).subquery()
        # the newest session, and enough readable ones for `keep` before it
        top = (select(ranked)
               .where(or_(ranked.c.rank == 1,
                          and_(ranked.c.unread == 0, ranked.c.kind_rank <= keep + 1)))
               .order_by(ranked.c.rank))
        read = every.c.unread == 0
        sums = select(*key, func.count().filter(read),
                      func.sum(every.c.coordination_calls).filter(read)).group_by(*key)
        worked = self._station_projects()
        spent = self._station_spend(hidden) if totals else None
        m = session_meters
        meters = select(m.c.session, m.c.status, m.c.status_at, m.c.context, m.c.context_at,
                        m.c.context_asked_at).where(
            m.c.session.in_(select(ranked.c.session).where(ranked.c.rank == 1)))
        parts = [("top", top), ("worked", worked), ("meters", meters)]
        if totals:
            parts += [("sums", sums), ("spent", spent)]
        # one statement for the parts, so they agree on the stations (TR-1828): it was four in a
        # transaction, and the meters of the current sessions one more
        with self.sessions_db.read() as conn:
            got = reads.split(conn.execute(reads.parts_statement(parts)).all(), parts)
        top_rows = sorted(got["top"], key=lambda r: r.rank)
        worked_rows, sum_rows, spent_rows = got["worked"], got.get("sums", []), got.get("spent", [])
        self._keep_station_meters(got["meters"], {r.session for r in top_rows if r.rank == 1})
        out: dict[tuple, dict] = {}
        for r in top_rows:   # a station's newest comes first
            g = out.setdefault((r[10], r[1]), {"crew_id": r[10], "station": r[1], "sessions": [],
                                               "cur_hidden": bool(r.unread),
                                               "projects": set(), "usage": None})
            g["sessions"].append(self._joined_row(r))
        for cid, name, n, coord in sum_rows:   # `n` counts the readable sessions
            g = out[(cid, name)]
            g.update(earlier_count=int(n) - (0 if g["cur_hidden"] else 1),
                     coordination_calls=int(coord or 0))
        for cid, name, project in worked_rows:
            if project:
                out[(cid, name)]["projects"].add(project)
        for cid, name, *cols in spent_rows:
            out[(cid, name)]["usage"] = self._totals(cols)
        for g in out.values():
            rows = g.pop("sessions")
            g.update(cur=rows[0], earlier=rows[1:keep + 1], projects=sorted(g["projects"]))
        return list(out.values())

    def _keep_station_meters(self, rows, sessions: set) -> None:
        """The meters of the stations' current sessions, read with the roll-up: `session_meters`
        answers from them for the rest of the request."""
        ctx = reads.current()
        if ctx is not None:
            ctx.kept[(id(self.sessions_db), "station_meters")] = (
                sessions, {r.session: r for r in rows})

    def projects_by_session(self, sessions: list[str]) -> dict[str, list[str]]:
        """The projects each session worked in (its station's project and every one it is linked
        to), sorted; a session that worked in none is left out."""
        out: dict[str, set[str]] = {}
        ss, ps = session_stations, project_sessions
        for i in range(0, len(sessions), 500):
            chunk = list(sessions[i:i + 500])
            with self.sessions_db.read() as conn:
                for sid, project in conn.execute(
                        select(ss.c.session, ss.c.project).where(ss.c.session.in_(chunk))):
                    if project:
                        out.setdefault(sid, set()).add(project)
                for sid, project in conn.execute(
                        select(ps.c.session, ps.c.project).where(ps.c.session.in_(chunk))):
                    out.setdefault(sid, set()).add(project)
        return {k: sorted(v) for k, v in out.items()}

    def _station_spend(self, hidden):
        """A query of (crew id, station, then `_total_cols`' seven sums) over the sessions each
        station played, the replies that count for a project in `hidden` left out."""
        ss, u, h = session_stations, session_usage, session_usage_hourly
        if hourly.ready(self):    # the kept hourly totals, not every usage row (TR-1632)
            if hidden:   # an hour holds the project its replies were stamped with, "" for none
                t = select(h.c.session, h.c.replies, h.c.input_tokens, h.c.output_tokens,
                           h.c.cache_write_tokens, h.c.cache_read_tokens, h.c.cost_usd,
                           h.c.unpriced, func.nullif(h.c.project, "").label("project")
                           ).subquery("hours")
            else:
                t = h
            q = select(ss.c.crew_id, ss.c.station, func.sum(t.c.replies),
                       func.sum(t.c.input_tokens), func.sum(t.c.output_tokens),
                       func.sum(t.c.cache_write_tokens), func.sum(t.c.cache_read_tokens),
                       func.sum(t.c.cost_usd), func.sum(t.c.unpriced))
        else:
            t = u
            q = select(ss.c.crew_id, ss.c.station, *self._total_cols(u))
        if hidden:   # that join starts at the replies, so the ones of no station are put out
            replies, project, _ = self._replies_by_project(t)
            q = q.select_from(replies).where(ss.c.session.is_not(None),
                                             self._outside(project, hidden))
        else:
            q = q.select_from(ss.join(t, t.c.session == ss.c.session))
        return q.group_by(ss.c.crew_id, ss.c.station)

    def unread_among(self, sessions: list[str], hidden, own) -> set[str]:
        """`_hidden_session` for session ids, a station's or not (TR-1710): those of `sessions`
        the caller must not read. A session that is no station's has no crew, so none of `own`
        covers it."""
        found = self.sessions_in(sessions, hidden)
        if not found or not own:
            return found
        t, ids = session_stations, sorted(found)
        for i in range(0, len(ids), 500):
            with self.sessions_db.read() as conn:
                found -= set(conn.execute(select(t.c.session).where(
                    t.c.session.in_(ids[i:i + 500]), t.c.crew_id.in_(sorted(own)))).scalars())
        return found

    def station_earlier(self, source: str, crew_id: str | None, station: str, limit: int = 50,
                        before=None, hidden=frozenset(), own=frozenset()) -> dict | None:
        """The sessions that played one station before its current one, newest first, `limit` at
        a time (TR-1500): {"earlier_count", "projects" (every project the station worked in),
        "sessions" (rows as station_sessions gives them), "next_before"}. `before` (a datetime)
        keeps those last active before it; `next_before` is the last one's time to pass as
        `before` for the next page, None on the last. A page never splits sessions that share one
        time. The sessions the caller must not read (`_hidden_session`, TR-1704) are not counted,
        listed or paged over; `projects` covers every session. None when no such station has
        reported."""
        ss, sx = session_stations, sessions_table
        j, named, last = self._station_join(source)
        mine = and_(ss.c.station == station,
                    ss.c.crew_id.is_(None) if crew_id is None else ss.c.crew_id == crew_id)
        cols = (ss.c.session, ss.c.station, ss.c.role, ss.c.parent, ss.c.project, ss.c.seen_at,
                session_states.c.state, session_states.c.reason, session_states.c.state_at,
                named, ss.c.crew_id, sx.c.started_at, sx.c.last_line_at, sx.c.line_count)
        order = (last.desc().nulls_last(), ss.c.session.desc())
        with self.sessions_db.read() as conn:
            n = conn.execute(select(func.count()).select_from(ss).where(mine)).scalar_one()
            if not n:
                return None
            cur = conn.execute(select(ss.c.session).select_from(j).where(mine)
                               .order_by(*order).limit(1)).scalar_one()
            projects = sorted(p for *_, p in conn.execute(self._station_projects().where(mine)) if p)
            earlier = (mine, ss.c.session != cur, ~self._hidden_session(hidden, own))
            total = (conn.execute(select(func.count()).select_from(ss).where(*earlier)).scalar_one()
                     if hidden else n - 1)
            q = select(*cols).select_from(j).where(*earlier)
            if before is not None:
                q = q.where(last < before)
            rows = [self._joined_row(r) for r in conn.execute(q.order_by(*order).limit(limit + 1))]
            page, more = rows[:limit], len(rows) > limit
            if more and rows[limit]["last_at"] == page[-1]["last_at"]:
                # sessions that share the last one's time all belong to this page
                tied = conn.execute(q.where(last == page[-1]["last_at"])
                                    .order_by(*order)).all()
                page = [r for r in page if r["last_at"] != page[-1]["last_at"]] + [
                    self._joined_row(r) for r in tied]
        return {"earlier_count": total, "projects": projects, "sessions": page,
                "next_before": page[-1]["last_at"] if more else None}

    # ── a crew's stations by index (TR-1856) ──────────────────────────────────
    @staticmethod
    def _crew_station_names(crew_id: str):
        """A recursive CTE of the station names `crew_id` has had, one row each, walked up the index on
        (crew_id, station, seen_at) from the lowest name: each step is the smallest name greater than the
        one before, one index entry, so the walk reads as many entries as the crew has names, however
        many sessions played them. The last row's name is NULL (the step that found none)."""
        sk = session_stations.alias("skip")
        first = (select(sk.c.station).where(sk.c.crew_id == crew_id, sk.c.station.is_not(None))
                 .order_by(sk.c.station.asc()).limit(1).scalar_subquery())
        names = select(first.label("station")).cte("crew_stations", recursive=True)
        above = (select(sk.c.station).where(sk.c.crew_id == crew_id, sk.c.station > names.c.station)
                 .order_by(sk.c.station.asc()).limit(1).scalar_subquery())
        return names.union_all(select(above.label("station")).where(names.c.station.is_not(None)))

    _HEAD_COLUMNS = ("session", "role", "parent", "project", "runtime", "model")

    def _crew_head_rows(self, conn, crew_id: str) -> list[dict]:
        """The newest session_stations row of each station name of `crew_id` (TR-1856), in one recursive
        statement: the walk of `_crew_station_names`, then for each name its newest row, the one with the
        latest seen_at, by a lookup of the index that stops at its first entry. A lookup returns one
        value, so the row's columns come back joined into one text (`_HEAD_COLUMNS`, NUL-free values
        split on a unit separator): one read of the row, never a join a planner may turn into a scan of
        the table. Two sessions of a name that share their seen_at: the lookup takes one of them."""
        nw = session_stations.alias("newest")
        names = self._crew_station_names(crew_id)
        sep = type_coerce(literal(_HEAD_SEP), Text)

        def newest(value):
            return (select(value).where(nw.c.crew_id == crew_id, nw.c.station == names.c.station,
                                        nw.c.seen_at.is_not(None))
                    .order_by(nw.c.seen_at.desc()).limit(1).scalar_subquery())

        packed = None
        for col in self._HEAD_COLUMNS:
            part = func.coalesce(nw.c[col], type_coerce(literal(""), Text))
            packed = part if packed is None else packed + sep + part
        q = select(names.c.station, newest(nw.c.seen_at).label("seen_at"), newest(packed).label("head")).where(
            names.c.station.is_not(None))
        out = []
        for station, seen_at, head in conn.execute(q):
            if head is None:
                continue
            row = dict(zip(self._HEAD_COLUMNS, (v or None for v in str(head).split(_HEAD_SEP))))
            out.append({**row, "station": station, "seen_at": seen_at, "crew_id": crew_id})
        return out

    def crew_heads(self, source: str, crew_id: str) -> list[dict]:
        """Each station of the crew `crew_id` with its newest session (TR-1856), reading one session_stations
        row per station name and never the crew's other sessions (`_crew_head_rows`), then those sessions'
        state, lines, meters and project links in one statement of only their rows: the rows as
        station_sessions gives them, with `stored_state` (the state as the session reported it),
        `own_project` (the station row's own project), `named_any` (the project the session last named,
        a deleted private one counted: what decides whether a caller sees the station, TR-629, TR-1708)
        and `meters`."""
        st, sx, m, ps = session_states, sessions_table, session_meters, project_sessions
        with self.sessions_db.read() as conn:
            heads = self._crew_head_rows(conn, crew_id)
            ids = sorted({h["session"] for h in heads if h["session"]})
            if not ids:
                return []
            parts = [("states", select(st.c.session, st.c.state, st.c.reason, st.c.state_at).where(st.c.session.in_(ids))),
                     ("lines", select(sx.c.session, sx.c.started_at, sx.c.last_line_at, sx.c.line_count).where(
                         sx.c.session.in_(ids), sx.c.source == source, sx.c.line_count > 0)),
                     ("meters", select(m.c.session, m.c.status, m.c.status_at, m.c.context, m.c.context_at,
                                       m.c.context_asked_at).where(m.c.session.in_(ids))),
                     ("links", select(ps.c.session, ps.c.project, ps.c.linked_at).where(ps.c.session.in_(ids)))]
            got = reads.split(conn.execute(reads.parts_statement(parts)).all(), parts)
        states = {r.session: r for r in got["states"]}
        lines = {r.session: r for r in got["lines"]}
        meters = {r.session: r for r in got["meters"]}
        links: dict[str, list] = {}
        for r in got["links"]:
            links.setdefault(r.session, []).append(r)
        deleted = set(self.deleted_private_projects()) if links else set()
        out = []
        for h in sorted(heads, key=lambda h: h["station"]):
            sid = h["session"]
            stt, ln, mt = states.get(sid), lines.get(sid), meters.get(sid)
            named = sorted(links.get(sid, []), key=lambda r: (r.linked_at is not None, r.linked_at), reverse=True)
            named_any = named[0].project if named else None
            kept = next((r.project for r in named if r.project not in deleted), None)
            first, last, n = (ln.started_at, ln.last_line_at, int(ln.line_count or 0)) if ln else (None, None, 0)
            out.append({"session": sid, "station": h["station"], "role": h["role"], "parent": h["parent"],
                        "project": h["project"] or kept, "seen_at": h["seen_at"],
                        "started_at": first or h["seen_at"], "last_at": last or h["seen_at"], "lines": n,
                        "state": stt.state if stt else None, "state_reason": stt.reason if stt else None,
                        "state_at": stt.state_at if stt else None, "crew_id": crew_id,
                        "runtime": h["runtime"], "model": h["model"],
                        "stored_state": stt.state if stt else None, "own_project": h["project"],
                        "named_any": named_any, "linked": sorted({r.project for r in links.get(sid, [])}),
                        "meters": ({"status": _json_value(mt.status), "status_at": mt.status_at,
                                    "context": _json_value(mt.context), "context_at": mt.context_at,
                                    "context_asked_at": mt.context_asked_at} if mt else None)})
        return out

    def _crew_after_state(self, conn, session: str, state: str, at) -> None:
        """A session's state was written, on `conn`, in the transaction that wrote it (TR-1856). A
        station's session that ended may have been its crew's last one running: the crew is marked ended
        then, at `at`, by one statement that marks it only while no station's newest session still runs
        (the walk of `_crew_station_names`, one index entry and one state per station name): the one
        place the rule "a crew is ended when every station's newest session is" is decided. Any other
        state of a station's newest session means the crew runs: one statement clears the mark where
        there is one; a late line of an older session leaves it. A session of no crew changes nothing."""
        ss, cr, st = session_stations, crews_table, session_states
        crew = select(ss.c.crew_id).where(ss.c.session == session).scalar_subquery()
        if state not in ENDED_STATES:
            # only the station's newest session brings the crew back: a late line of an older one does
            # not (the same index lookup as below)
            me = session_stations.alias("me")
            nw = session_stations.alias("newest")
            station = select(me.c.station).where(me.c.session == session).scalar_subquery()
            newest = (select(nw.c.session).where(nw.c.crew_id == crew, nw.c.station == station,
                                                 nw.c.seen_at.is_not(None))
                      .order_by(nw.c.seen_at.desc()).limit(1).scalar_subquery())
            conn.execute(update(cr).where(cr.c.id == crew, cr.c.ended_at.is_not(None), newest == session)
                         .values(ended_at=None))
            return
        self._mark_crew_ended(conn, crew, at)

    def _mark_crew_ended(self, conn, crew, at) -> None:
        """Mark the crew `crew` (its id, or an expression of it) ended at `at` when no station's newest
        session still runs (TR-1856). The crew's row is locked first, so two stations ending at once
        take turns: the second sees the first's end and marks the crew (on SQLite the write lock does
        this already)."""
        cr, st = crews_table, session_states
        conn.execute(select(cr.c.id).where(cr.c.id == crew).with_for_update())
        names = self._crew_station_names(crew)
        nw = session_stations.alias("newest")
        newest = (select(nw.c.session).where(nw.c.crew_id == crew, nw.c.station == names.c.station,
                                             nw.c.seen_at.is_not(None))
                  .order_by(nw.c.seen_at.desc()).limit(1).correlate(names).scalar_subquery())
        its_state = select(st.c.state).where(st.c.session == newest).correlate(names).scalar_subquery()
        # a name whose rows have no seen_at has no newest session (crew_heads skips it too): it runs nothing
        running = (select(literal(1)).select_from(names)
                   .where(names.c.station.is_not(None), newest.is_not(None),
                          func.coalesce(its_state, type_coerce(literal(""), Text)).not_in(ENDED_STATES)))
        conn.execute(update(cr).where(cr.c.id == crew, cr.c.ended_at.is_(None), ~running.exists())
                     .values(ended_at=at or now_utc()))

    def settle_crew(self, crew_id: str, at) -> None:
        """Run the ended rule for the crew `crew_id` now (TR-1856): a crew whose stations all ended
        without its mark (ended before the mark existed, or a race lost) gets it."""
        with self.sessions_db.begin() as conn:
            self._mark_crew_ended(conn, crew_id, at)

    def crew_named(self, person_id: str, name: str, machine: str) -> str | None:
        """The id of the crew (person, name, machine), as resolve_crew files a station line under it, or
        None when there is none. Never makes one."""
        t = crews_table
        with self.sessions_db.read() as conn:
            return conn.execute(select(t.c.id).where(
                t.c.person_id == person_id, t.c.name == name, t.c.machine == machine)).scalar()

    def crews_named(self, person_id: str, name: str) -> list[str]:
        """The ids of the person's crews of that name, on any machine (TR-1856)."""
        t = crews_table
        with self.sessions_db.read() as conn:
            return list(conn.execute(select(t.c.id).where(t.c.person_id == person_id, t.c.name == name)
                                     .order_by(t.c.id)).scalars())

    def crews_with_station(self, station: str) -> list[str]:
        """The ids of the crews not ended that have had a station of that name (TR-1856): for each such
        crew, one lookup of the index on (crew_id, station, seen_at), never every row of that name."""
        ss, cr = session_stations, crews_table
        has = select(ss.c.session).where(ss.c.crew_id == cr.c.id, ss.c.station == station).limit(1)
        with self.sessions_db.read() as conn:
            return list(conn.execute(select(cr.c.id).where(cr.c.ended_at.is_(None), has.exists())
                                     .order_by(cr.c.id)).scalars())

    def station_live_session(self, crew_id: str, station: str) -> str | None:
        """The newest session of the crew's station when it has not ended, else None: one index lookup
        (TR-1856)."""
        ss, st = session_stations, session_states
        q = (select(ss.c.session, st.c.state).select_from(ss.outerjoin(st, st.c.session == ss.c.session))
             .where(ss.c.crew_id == crew_id, ss.c.station == station, ss.c.seen_at.is_not(None))
             .order_by(ss.c.seen_at.desc()).limit(1))
        with self.sessions_db.read() as conn:
            r = conn.execute(q).first()
        return r.session if r is not None and r.state not in ENDED_STATES else None

    def tickets_held_in(self, crew_id: str, sessions: list[str]) -> list[dict]:
        """The open tickets the crew's stations hold in `sessions` (TR-1856), from the index on
        (holder_crew_id, holder_session): each as list_tickets gives a ticket, in the order the tickets
        were last changed, newest first. The Crew page names each builder's ticket
        and its pull request from these rows (TR-1899), so it reads no other."""
        if not sessions:
            return []
        t = tickets_table
        q = (select(t)
             .where(t.c.holder_crew_id == crew_id, t.c.holder_session.in_(sorted(set(sessions))),
                    or_(t.c.status.is_(None), t.c.status.not_in(("done", "canceled"))),
                    or_(t.c.stage.is_(None), t.c.stage.not_in(("merged", "shipped"))))
             .order_by(t.c.updated_at.desc().nulls_last(), t.c.id))
        with self.sessions_db.read() as conn:
            return [self._ticket_row(r) for r in conn.execute(q)]

    def heads_usage(self, sessions: list[str]) -> dict[str, dict]:
        """For a crew's current sessions (TR-1856): {session: {"replies": {project or None: [replies,
        tokens]}, "linked": [projects]}}, the replies grouped by the project each was stamped with, and
        the projects the session is linked to (a deleted private one kept, for what it hides). Two
        statements of only those sessions' rows, neither of them a read of session_stations: the caller
        has each session's station row already, and decides from it which project a reply counts for
        (`reply_project`)."""
        sessions = sorted({x for x in sessions if x})
        if not sessions:
            return {}
        u, ps = session_usage, project_sessions
        tokens = (func.coalesce(u.c.input_tokens, 0) + func.coalesce(u.c.output_tokens, 0)
                  + func.coalesce(u.c.cache_write_tokens, 0) + func.coalesce(u.c.cache_read_tokens, 0))
        out: dict[str, dict] = {x: {"replies": {}, "linked": []} for x in sessions}
        with self.sessions_db.read() as conn:
            for sid, project, n, total in conn.execute(
                    select(u.c.session, u.c.project, func.count(), func.sum(tokens))
                    .where(u.c.session.in_(sessions)).group_by(u.c.session, u.c.project)):
                out[sid]["replies"][project] = [int(n or 0), int(total or 0)]
            for sid, project in conn.execute(select(ps.c.session, ps.c.project).where(ps.c.session.in_(sessions))
                                              .order_by(ps.c.session, ps.c.project)):
                out[sid]["linked"].append(project)
        return out

    @staticmethod
    def reply_project(stamped, station_project, role, linked, deleted) -> str | None:
        """The project a reply counts for, by `_replies_by_project`'s rule, from what the caller has read:
        the one it was stamped with, else its station's project, else, for a session that is no crew
        station's, the lowest project it is linked to that is not in `deleted` (the deleted private
        ones, read once by the caller), else none."""
        if stamped or station_project:
            return stamped or station_project
        if role in CREW_USAGE_ROLES:
            return None
        return min((p for p in linked if p not in deleted), default=None)

    def ticket_holder(self, ticket: str) -> tuple:
        """(holder_crew_id, holder_session) the ticket records of its holder (TR-1856), each None when unknown."""
        t = tickets_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.holder_crew_id, t.c.holder_session).where(t.c.id == ticket)).first()
        return (r[0], r[1]) if r else (None, None)

    def get_crew(self, crew_id: str) -> dict | None:
        """One crew by its id, as list_crews gives it, or None: a read of that one row (TR-1856)."""
        t = crews_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(t.c.id == crew_id)).first() if crew_id else None
        if r is None:
            return None
        r = r._mapping
        ref = self._person_refs([r["person_id"]]).get(r["person_id"])
        return {"id": r["id"], "name": r["name"], "machine": r["machine"] or "", "first_seen": r["first_seen"],
                "last_seen": r["last_seen"], "ended_at": r["ended_at"], "person_id": r["person_id"],
                "person": ref or {"id": r["person_id"], "name": None}}

    def open_rule_count(self, hidden=frozenset()) -> int:
        """How many rule proposals are open, by the index on (state, created_at) (TR-1856); those of a
        project in `hidden` are not counted."""
        t = proposals_table
        q = select(func.count()).select_from(t).where(t.c.state == "open")
        if hidden:
            q = q.where(or_(t.c.project.is_(None), t.c.project.not_in(sorted(hidden))))
        with self.sessions_db.read() as conn:
            return int(conn.execute(q).scalar() or 0)

    # ── the ledger's history (TR-427) ─────────────────────────────────────────
    def add_ticket_history(self, ticket: str, project: str, field: str, value: str | None,
                           reason: str | None, by_station: str | None, by_role: str | None,
                           at, person_id: str | None = None, holder_crew_id: str | None = None,
                           holder_session: str | None = None) -> None:
        """`holder_crew_id` and `holder_session` go on a `holder` line (TR-1856): the crew whose station
        took the ticket, and that station's session when it had one."""
        with self._swrite, self.sessions_db.begin() as conn:
            self._history_line(conn, ticket, project, field, value, reason, by_station, by_role, at,
                               person_id, holder_crew_id, holder_session)

    @staticmethod
    def _history_line(conn, ticket: str, project: str, field: str, value: str | None, reason: str | None,
                      by_station: str | None, by_role: str | None, at, person_id: str | None = None,
                      holder_crew_id: str | None = None, holder_session: str | None = None) -> None:
        """`add_ticket_history` in the caller's transaction."""
        conn.execute(insert(history_table).values(
            ticket=ticket, project=project, changed_at=at, field=field, value=value,
            reason=reason or None, by_station=by_station or None, by_role=by_role or None,
            person_id=person_id or None, holder_crew_id=holder_crew_id or None,
            holder_session=holder_session or None))
        if field == "stage" and value == "review" and at is not None:
            # the ticket moved to review: its pull requests wait from now (TR-1849), the
            # latest move as the history says, so a move written with an older time keeps it
            p = prs_table
            at = literal(at, UTCDateTime())
            conn.execute(update(p).where(p.c.ticket == ticket).values(in_review_since=case(
                (or_(p.c.in_review_since.is_(None), p.c.in_review_since < at), at),
                else_=p.c.in_review_since)))

    def ticket_history(self, ticket: str) -> list[dict]:
        rows = self._rows("ticket_history", self._ticket_projects([ticket])).where("ticket", ticket)
        return self._with_people([{"at": r["changed_at"], "field": r["field"], "value": r["value"],
                                   "reason": r["reason"], "by": r["by_station"], "role": r["by_role"],
                                   "person_id": r["person_id"]} for r in rows])

    def entered_stage(self, tickets: list[str], stage: str) -> dict:
        """{ticket: when it last moved to `stage`} in one query (TR-648). Tickets that never
        did are absent."""
        if not tickets:
            return {}
        want = set(tickets)
        out: dict = {}
        for r in self._rows("stage_history", self._ticket_projects(tickets)):
            if r["ticket"] in want and r["value"] == stage:
                was = out.setdefault(r["ticket"], None)      # max() of no time is None, as in SQL
                if r["changed_at"] is not None and (was is None or r["changed_at"] > was):
                    out[r["ticket"]] = r["changed_at"]
        return out

    def review_tickets(self) -> list[tuple[str, dict]]:
        """Every ticket in review with its project's name, in the order the projects were made
        and then the list's own order, in one query (TR-648). "In review" is factory.state_of's:
        stage review and a status that is not done or canceled (TR-1008)."""
        made = {r["id"]: (r["name"], r["created_at"]) for r in self._rows("projects")}
        ctx = reads.current()
        if ctx is not None and ctx.scope.kind in ("project", "open"):
            # every ticket in review is in the request's tickets set: a project's page reads its
            # own, and OPEN covers every project with a ticket in review (TR-1828)
            rows = [reads.Row(r) for r in self._rows("tickets", ctx.scope) if reads.in_review(r)]
        else:
            t = tickets_table
            with self.sessions_db.read() as conn:
                rows = conn.execute(select(t).where(t.c.stage == "review", or_(
                    t.c.status.is_(None), t.c.status.not_in(("done", "canceled"))))).all()
        rows = [r for r in rows if r.project in made]

        def order(r):
            return tuple((v is None, v) if v is not None else (True, 0) for v in (
                made[r.project][1], r.position, r.created_at))
        rows.sort(key=order)
        return [(made[r.project][0], self._ticket_row(r._mapping)) for r in rows]

    def milestone_statuses(self, milestones: list[str]) -> list[dict]:
        """Project, milestone, id and status of every ticket in these milestones (TR-648)."""
        if not milestones:
            return []
        want = set(milestones)
        ctx = reads.current()
        if ctx is not None and ctx.scope.kind in ("open", "handed", "project"):
            # a milestone's tickets are all in one project, so a set that holds one of them holds
            # them all: the milestones it holds are answered from it
            rows = [r for r in self._rows("tickets", ctx.scope) if r["milestone"] in want]
            if {r["milestone"] for r in rows} == want:
                return [{"project": r["project"], "milestone": r["milestone"], "id": r["id"],
                         "status": r["status"]} for r in rows]
        elif ctx is not None and ctx.on:
            # a CELL route (the Tickets board) that read the tickets of a list of projects: each set
            # holds whole projects, so a milestone found in one has all its tickets there (one
            # ticket's or one station's set holds only some, and is passed over)
            for got in ctx.read_rows(self.sessions_db, "tickets", whole=True):
                rows = [r for r in got if r["milestone"] in want]
                if {r["milestone"] for r in rows} == want:
                    return [{"project": r["project"], "milestone": r["milestone"], "id": r["id"],
                             "status": r["status"]} for r in rows]
        t = tickets_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.project, t.c.milestone, t.c.id, t.c.status).where(
                t.c.milestone.in_(list(milestones)))).all()
        return [{"project": r[0], "milestone": r[1], "id": r[2], "status": r[3]} for r in rows]

    def history_between(self, since, until) -> list[dict]:
        """Every ticket change in [since, until), oldest first, for every project (the standup)."""
        h = history_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(
                h.c.ticket, h.c.project, h.c.changed_at, h.c.field, h.c.value, h.c.reason,
                h.c.by_station, h.c.person_id
            ).where(h.c.changed_at >= since, h.c.changed_at < until)
                .order_by(h.c.changed_at)).all()
        return self._with_people([{"ticket": r[0], "project": r[1], "at": r[2], "field": r[3],
                                   "value": r[4], "reason": r[5], "by": r[6], "person_id": r[7]}
                                  for r in rows])

    # ── the records of many projects, for the Report's pass (report.py, TR-1666, TR-1867) ──
    @staticmethod
    def _of(column, projects: list[str] | None) -> list:
        """The condition that keeps the rows of `projects`, none when it is None."""
        return [] if projects is None else [column.in_(sorted(set(projects)))]

    def all_stage_changes(self, projects: list[str] | None = None) -> list[dict]:
        """Every stage change of every ticket of `projects` (None: of every row), deleted tickets
        too, each ticket's together and oldest first. `value` None is a stage taken off."""
        t = history_table.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.ticket, t.project, t.changed_at, t.value)
                                .where(t.field == "stage", *self._of(t.project, projects))
                                .order_by(t.ticket, t.changed_at.asc().nulls_last())).fetchall()
        return [{"ticket": r[0], "project": r[1], "at": r[2], "value": r[3]} for r in rows]

    def all_holder_changes(self, projects: list[str] | None = None) -> list[dict]:
        """Every holder change of every ticket of `projects` (None: of every row), deleted tickets
        too, each ticket's together and oldest first. `value` is the station that holds the ticket
        from then on, None for nobody."""
        t = history_table.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.ticket, t.project, t.changed_at, t.value)
                                .where(t.field == "holder", *self._of(t.project, projects))
                                .order_by(t.ticket, t.changed_at.asc().nulls_last())).fetchall()
        return [{"ticket": r[0], "project": r[1], "at": r[2], "value": r[3]} for r in rows]

    def all_reviews(self, projects: list[str] | None = None) -> list[dict]:
        """Every review round of every ticket of `projects` (None: of every row), each ticket's
        together and in round order."""
        t = reviews_table.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.id, t.project, t.ticket, t.round, t.verdict, t.by_station,
                                       t.reviewed_at, t.gate)
                                .where(*self._of(t.project, projects))
                                .order_by(t.ticket, t.round.asc().nulls_last(),
                                          t.reviewed_at.asc().nulls_last())).fetchall()
        return [{"id": r[0], "project": r[1], "ticket": r[2], "round": r[3],
                 "verdict": self._verdict_out(r[4], r[7]), "by": r[5], "at": r[6]} for r in rows]

    def all_review_findings(self, projects: list[str] | None = None) -> list[dict]:
        """Every finding of every review of `projects` (None: of every row), with its kind as
        stored."""
        t = findings_table.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.project, t.severity, t.blocking, t.kind, t.state,
                                       t.fixed_in, t.found_at)
                                .where(*self._of(t.project, projects))).fetchall()
        return [{"project": r[0], "severity": r[1], "blocking": bool(r[2]), "kind": r[3],
                 "state": r[4], "fixed_in": r[5], "found_at": r[6]} for r in rows]

    def factory_branch_prs(self, repos: set[str]) -> dict[tuple[str, str], tuple[str, int]]:
        """{(repo, ticket ref upper case): (repo, number)} for the pull requests the GitHub App's
        webhook saw on a `factory/<ref>` branch in one of `repos`, newest first wins (TR-410; from
        `pr_events` since TR-1807)."""
        from .factory_github import branch_ref
        if not repos:
            return {}
        t = pr_events_table
        q = (select(t.c.repo, t.c.branch, t.c.number)
             .where(t.c.repo.in_(sorted(repos)), t.c.branch.like("factory/%"))
             .order_by(t.c.at.desc()).limit(1000))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        out: dict[tuple[str, str], tuple[str, int]] = {}
        for repo, branch, number in rows:
            ref = branch_ref(branch or "")
            if ref:
                out.setdefault((repo, ref.upper()), (repo, int(number)))
        return out

    def record_pr_events(self, rows: list[dict], keep_days: int = 30) -> int:
        """Keep the pull_request events of a delivery (github_webhook.pr_rows); a delivery already
        kept adds nothing. Rows older than `keep_days` go in the same write. Returns rows added."""
        if not rows:
            return 0
        t = pr_events_table
        cutoff = now_utc() - timedelta(days=keep_days)
        with self.sessions_db.begin() as conn:
            res = conn.execute(self.sessions_db.upsert(t).on_conflict_do_nothing(
                index_elements=["delivery_id"]), rows)
            conn.execute(delete(t).where(t.c.at < cutoff))
        return max(int(res.rowcount or 0), 0)

    def put_integration_key(self, key: str, integration: str, credential: str | None,
                            source: str | None) -> None:
        """The webhook key `key` belongs to `integration`'s `credential`; events go under `source`."""
        t = integration_keys_table
        with self.sessions_db.begin() as conn:
            # one key per credential: a recreated App's old key stops working
            conn.execute(delete(t).where(or_(t.c.key == key, and_(t.c.integration == integration,
                                                                  t.c.credential == credential))))
            conn.execute(insert(t).values(key=key, integration=integration, credential=credential,
                                          source=source, created_at=now_utc()))

    def delete_integration_keys(self, integration: str, credential: str) -> None:
        """Every webhook key of `integration`'s `credential` stops working."""
        t = integration_keys_table
        with self.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.integration == integration, t.c.credential == credential))

    def integration_key(self, key: str) -> dict | None:
        """The row of webhook key `key`, or None."""
        t = integration_keys_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.key, t.c.integration, t.c.credential, t.c.source)
                             .where(t.c.key == key)).first()
        return None if r is None else {"key": r[0], "integration": r[1], "credential": r[2],
                                       "source": r[3]}

    def integration_key_for(self, integration: str, credential: str) -> dict | None:
        """The webhook key of `integration`'s `credential`, or None."""
        t = integration_keys_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t.c.key, t.c.source).where(
                t.c.integration == integration, t.c.credential == credential)).first()
        return None if r is None else {"key": r[0], "source": r[1]}

    def integration_key_sources(self, integration: str) -> set[str]:
        """The names the events of `integration`'s webhook keys go under."""
        t = integration_keys_table
        with self.sessions_db.read() as conn:
            return {r for r in conn.execute(select(t.c.source).where(
                t.c.integration == integration)).scalars() if r}

    def factory_ref_elsewhere(self, uid: str, repo: str, ref: str) -> bool:
        """Another project has a ticket called `ref` in the work whose PRs live in `repo`: a
        branch named after the ref could be either's, so it is not linked by name. One statement
        that answers only the other projects' tickets in the work (TR-1848), never their finished
        ones; a project's PRs live in `repo` when one of its tickets links a pull request there
        (any case of the repo, as tickets.pr_repo keeps it)."""
        if repo is None:                 # a pull request with no `repo` is not in "no repo"
            return False
        key, _ = pr_columns({"repo": repo, "number": 1})
        if key is None:
            return False
        t, t2 = tickets_table, tickets_table.alias("in_repo")
        q = select(t.c.number, t.c.identifier).where(
            t.c.project != uid, t.c.stage.in_(self.IN_THE_WORK),
            select(literal(1)).where(t2.c.project == t.c.project, t2.c.pr_repo == key).exists())
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        return any((ident or (f"T{number}" if number else "")).upper() == ref.upper()
                   for number, ident in rows)

    def _station_of(self, sessions: set) -> dict:
        """{session: station} for the sessions among `sessions` that played one."""
        sessions = sorted(s for s in sessions if s)
        out = {}
        for i in range(0, len(sessions), 500):
            chunk = sessions[i:i + 500]
            with self.sessions_db.read() as conn:
                out.update((r[0], r[1]) for r in conn.execute(select(
                    session_stations.c.session, session_stations.c.station).where(
                    session_stations.c.session.in_(chunk))))
        return out

    def protocol_messages(self, source: str, limit: int = 3000) -> list[dict]:
        """The crew's recorded protocol messages (TR-429): SendMessage calls whose text starts
        `[TF:<TYPE>]`, oldest first, with the sending station (from its session) and the one it
        was sent to. Read from `session_messages`, where each call was written once as its line was
        stored (session_ingest, TR-1477); the sender is looked up now, so a station renamed later
        shows under its new name."""
        t, ss = session_messages.c, session_stations
        # the sender's station in the same statement (a session plays one station, TR-1828)
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.session, t.at, t.to_station, t.type, t.text, ss.c.station)
                                .select_from(session_messages.outerjoin(ss, ss.c.session == t.session))
                                .where(t.source == source)
                                .order_by(t.at.desc(), t.tool_use_id.desc()).limit(limit)).fetchall()
        stations = {r[0]: r[5] for r in rows if r[5] is not None}
        out = []
        for sid, at, to, typ, text, _ in reversed(rows):
            m = re.match(r"\s*\[TF:([A-Z_]+)\]\s*(.*)", text or "")
            out.append({"at": at, "session": sid, "from": stations.get(sid) or "", "to": to or "",
                        "type": typ, "text": text or "",
                        "first_line": m.group(2).splitlines()[0][:300] if m and m.group(2) else ""})
        return out

    def coordination_calls(self, source: str, sessions: list[str]) -> dict[str, int]:
        """Per session, how many tool calls only coordinate the crew (TR-683, factory.is_coordination),
        read from the sessions table, where each line was counted as it was stored (session_ingest).
        Sessions with none are left out."""
        t = sessions_table
        out: dict[str, int] = {}
        for i in range(0, len(sessions), 500):
            chunk = sessions[i:i + 500]
            if not chunk:
                continue
            q = select(t.c.session, t.c.coordination_calls).where(
                t.c.source == source, t.c.session.in_(chunk), t.c.coordination_calls > 0)
            with self.sessions_db.read() as conn:
                out.update((sid, int(n)) for sid, n in conn.execute(q))
        return out

    # ── assumptions (TR-433) ──────────────────────────────────────────────────
    @staticmethod
    def _as_row(r) -> dict:
        return {"person_id": r.person_id, "id": r.id, "project": r.project, "number": r.number,
                "label": f"A{r.number}", "question": r.question, "choice": r.choice, "why": r.why,
                "affects": r.affects or "", "tickets": list(r.tickets or []), "state": r.state,
                "words": r.words, "batch": r.batch, "made_by": r.made_by,
                "made_role": r.made_role, "made_at": r.made_at, "decided_at": r.decided_at}

    def add_assumption(self, project: str, question: str, choice: str, why: str, affects: str,
                       tickets: list[str], made_by: str, made_role: str, at,
                       person_id: str | None = None) -> dict:
        aid = "as_" + uuid.uuid4().hex[:10]
        t = assumptions_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, f"tares_assumption_number:{project}")
            n = (conn.execute(select(func.max(t.c.number)).where(
                t.c.project == project)).scalar() or 0) + 1
            conn.execute(insert(t).values(
                id=aid, project=project, number=n, question=question, choice=choice, why=why,
                affects=affects or None, tickets=tickets or None, state="open",
                made_by=made_by or None, made_role=made_role or None, made_at=at,
                person_id=person_id or None))
            r = conn.execute(select(t).where(t.c.id == aid)).one()
        return self._with_people([self._as_row(r)], "made_by")[0]

    def list_assumptions(self, project: str, state: str | None = None,
                         ticket: str | None = None) -> list[dict]:
        rows = [r for r in self._rows("assumptions", reads.PROJECT(project)).where("project", project)
                if not state or r["state"] == state]
        out = [self._as_row(reads.Row(r)) for r in rows]
        out = [a for a in out if ticket in a["tickets"]] if ticket else out
        return self._with_people(out, "made_by")

    def open_assumptions_of(self, projects) -> list[dict]:
        """The open assumptions of `projects`, in one read of their assumptions (TR-1835): a
        project's page reads its own anyway."""
        want = {p for p in projects if p}
        if not want:
            return []
        rows = [r for r in self._rows("assumptions", reads.ids(want))
                if r["project"] in want and r["state"] == "open"]
        return self._with_people([self._as_row(reads.Row(r)) for r in rows], "made_by")

    def open_assumptions(self) -> list[dict]:
        """Every open assumption of every project in one query, oldest first (the home page)."""
        return [self._as_row(reads.Row(r)) for r in self._rows("open_assumptions")]

    def open_calls_head(self, project: str) -> tuple[int, str | None]:
        """(how many of the project's crew answers are open, the first one's question), in one
        statement of one row: the first in list_assumptions' order (by number). For the project
        Overview's Crew questions box, which reads no answer's full text (TR-1844)."""
        t = assumptions_table
        q = (select(t.c.question, func.count().over().label("n"))
             .where(t.c.project == project, t.c.state == "open")
             .order_by(t.c.number.asc().nulls_last()).limit(1))
        with self.sessions_db.read() as conn:
            r = conn.execute(q).first()
        return (int(r.n), r.question) if r else (0, None)

    def decisions_head(self, project: str) -> tuple[int, dict | None]:
        """(how many decisions the project has, the newest one's {words, choice}), in one statement
        of one row, as list_decisions(project) orders them (newest first). A decision asked with no
        project is none of the project's (TR-1844)."""
        d = decisions_table
        q = (select(d.c.words, d.c.choice, func.count().over().label("n"))
             .where(d.c.project == project)
             .order_by(d.c.decided_at.desc().nulls_last()).limit(1))
        with self.sessions_db.read() as conn:
            r = conn.execute(q).first()
        return (int(r.n), {"words": r.words, "choice": r.choice}) if r else (0, None)

    def ticket_labels(self, project: str, ids) -> dict[str, str]:
        """{ticket id: how it is named (factory.label)} for the tickets of the project among `ids`,
        read by id only: the refs a list of crew answers names, not every ticket (TR-1844)."""
        want = sorted({i for i in ids if i})
        if not want:
            return {}
        t = tickets_table
        q = select(t.c.id, t.c.identifier, t.c.number).where(t.c.project == project, t.c.id.in_(want))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        return {r.id: r.identifier or (f"T{r.number}" if r.number else r.id) for r in rows}

    def get_assumption(self, project: str, ref: str) -> dict | None:
        m = re.match(r"^[Aa]?(\d{1,6})$", (ref or "").strip())
        num = int(m.group(1)) if m else -1
        r = next((x for x in self._rows("assumptions", reads.PROJECT(project)).where("project", project)
                  if x["id"] == ref or x["number"] == num), None)
        return self._with_people([self._as_row(reads.Row(r))], "made_by")[0] if r else None

    def decide_assumption(self, aid: str, state: str, words: str | None, batch: str | None,
                          at) -> None:
        t = assumptions_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == aid).values(
                state=state, words=words, batch=batch, decided_at=at))

    # ── checks (TR-435) ───────────────────────────────────────────────────────
    def add_check(self, project: str, ticket: str, command: str, result: str, commit: str,
                  broke_test: str, by_station: str, by_session: str, at,
                  person_id: str | None = None) -> str:
        cid = "ck_" + uuid.uuid4().hex[:10]
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(checks_table).values(
                id=cid, project=project, ticket=ticket, command=command, result=result,
                commit_sha=commit or None, broke_test=broke_test or None,
                by_station=by_station or None, by_session=by_session or None, checked_at=at,
                person_id=person_id or None))
        return cid

    def ticket_checks(self, ticket: str, limit: int = 50) -> list[dict]:
        rows = self._rows("ticket_checks", self._ticket_projects([ticket])).where("ticket", ticket)[:limit]
        return self._with_people([{"id": r["id"], "command": r["command"], "result": r["result"],
                                   "commit": r["commit_sha"], "broke_test": r["broke_test"],
                                   "by": r["by_station"], "at": r["checked_at"], "person_id": r["person_id"]}
                                  for r in reversed(rows)])

    # ── reviews (TR-441) ──────────────────────────────────────────────────────
    def add_review(self, project: str, ticket: str, pr: str | None, head: str, verdict: str,
                   verified: str, not_verified: str, by: str, findings: list[dict],
                   resolved: dict[str, str], kind_of, at, person_id: str | None = None,
                   gate: str | None = None, source_id: str = "", source_url: str = "") -> dict:
        """A review round: earlier findings marked fixed or still open as `resolved` says
        ({F<n> or id: fixed|open}), the new findings numbered on from the ticket's last. `gate` is
        the outside review tool that gave it, with the tool's own review (TR-1971)."""
        from .factory import OUTSIDE_PASS
        rid = "rv_" + uuid.uuid4().hex[:10]
        r, f = reviews_table, findings_table
        with self._swrite, self.sessions_db.begin() as conn:
            rnd = (conn.execute(select(func.max(r.c.round)).where(
                r.c.ticket == ticket)).scalar() or 0) + 1
            conn.execute(insert(r).values(
                id=rid, project=project, ticket=ticket, round=rnd, pr=pr, head=head,
                verdict=OUTSIDE_PASS if gate and verdict == "pass" else verdict,
                verified=verified, not_verified=not_verified or None,
                by_station=by or None, reviewed_at=at, person_id=person_id or None,
                gate=gate or None, source_id=source_id or None, source_url=source_url or None))
            for ref, st in (resolved or {}).items():
                m = re.match(r"^[Ff]?(\d{1,6})$", str(ref).strip())
                conn.execute(update(f).where(
                    f.c.ticket == ticket,
                    or_(f.c.id == str(ref), f.c.number == (int(m.group(1)) if m else -1))
                ).values(state=st, fixed_in=rid if st == "fixed" else None))
            n = conn.execute(select(func.max(f.c.number)).where(f.c.ticket == ticket)).scalar() or 0
            new = self._new_findings(project, ticket, rid, n, findings, kind_of, at)
            if new:
                conn.execute(insert(f), new)
            self._pr_review(conn, ticket, verdict, head, at)
            self._pr_round(conn, ticket)
            # the ticket's bounce state, with the review that changes it (TR-1847): one asking for
            # changes or blocking is a bounce; a pass clears it, but the merge queue's own pass
            # (the reviewed changes carried onto a moved base) is no review of its own
            bounce = None
            if verdict in ("changes", "block"):
                pick = next((x for x in findings if x.get("blocking")), findings[0] if findings else None)
                bounce = self._bounce(conn, ticket, (pick or {}).get("text") or "")
            elif verdict == "pass" and by != MERGE_QUEUE_BY:
                bounce = self._clear_bounce(conn, ticket)
        return {"id": rid, "round": rnd, "bounce": bounce}

    def fill_review(self, review: str, findings: list[dict], kind_of, at) -> bool:
        """The findings of an outside tool's round that could not be read when it was recorded
        (`not_verified` says so) can be read now (TR-1971): they go on that round, once. The finding
        that stood for them becomes the first one while it is open; one that was marked fixed since
        keeps that and the findings come after it. No round, bounce or stage changes. False when
        nothing was missing."""
        r, f, t = reviews_table, findings_table, tickets_table
        with self._swrite, self.sessions_db.begin() as conn:
            row = conn.execute(select(r.c.ticket, r.c.project).where(
                r.c.id == review, r.c.gate.is_not(None), r.c.not_verified.is_not(None)).with_for_update()).first()
            if row is None or not findings:
                return False
            conn.execute(update(r).where(r.c.id == review).values(not_verified=None))
            stood = conn.execute(select(f.c.id, f.c.state, f.c.text).where(f.c.review == review)
                                 .order_by(f.c.number)).first()
            rest = list(findings)
            if stood is not None and stood.state == "open":
                x = rest.pop(0)
                conn.execute(update(f).where(f.c.id == stood.id).values(
                    severity=x["severity"], file=x["file"] or None, line=x["line"] or None,
                    blocking=x["blocking"], text=x["text"], kind=kind_of(x["text"])))
            n = conn.execute(select(func.max(f.c.number)).where(f.c.ticket == row.ticket)).scalar() or 0
            if rest:
                conn.execute(insert(f), self._new_findings(row.project, row.ticket, review, n, rest, kind_of, at))
            if stood is not None:       # the reason the bounce gave was the stand-in's
                pick = next((x for x in findings if x.get("blocking")), findings[0])
                conn.execute(update(t).where(t.c.id == row.ticket, t.c.bounce_reason
                                             == (stood.text or "")[:BOUNCE_REASON_KEPT])
                             .values(bounce_reason=pick["text"][:BOUNCE_REASON_KEPT]))
        return True

    @staticmethod
    def _new_findings(project: str, ticket: str, review: str, last: int, findings: list[dict], kind_of, at) -> list[dict]:
        """The rows of a round's new findings, numbered on from the ticket's `last`."""
        return [{"id": "rf_" + uuid.uuid4().hex[:10], "project": project, "ticket": ticket,
                 "review": review, "number": last + i, "severity": x["severity"],
                 "file": x["file"] or None, "line": x["line"] or None,
                 "blocking": x["blocking"], "text": x["text"], "kind": kind_of(x["text"]),
                 "state": "open", "fixed_in": None, "found_at": at}
                for i, x in enumerate(findings, 1)]

    def withdraw_review(self, review: str, at) -> bool:
        """The outside tool took the verdict of this round back (TR-1971): the round stays, marked
        with when, and the ticket's pull request holds no verdict. False when the round is not an
        outside tool's or was withdrawn already."""
        r = reviews_table
        with self._swrite, self.sessions_db.begin() as conn:
            row = conn.execute(select(r.c.ticket, r.c.head).where(
                r.c.id == review, r.c.gate.is_not(None), r.c.withdrawn_at.is_(None))).first()
            if row is None:
                return False
            conn.execute(update(r).where(r.c.id == review).values(withdrawn_at=at))
            self._pr_review(conn, row.ticket, "", row.head, at)
            self._pr_round(conn, row.ticket)
        return True

    # ── the bounce state (TR-1847) ────────────────────────────────────────────
    # A ticket keeps how many times it came back since its last pass, the last one's reason and
    # the ladder step it reached. The writes that bounce it (a review asking for changes or
    # blocking, the merge queue sending it back) and the pass that clears it keep these columns;
    # nothing counts them again from the reviews and the history.
    @staticmethod
    def ladder_of(count: int, step: int = 0) -> int:
        """The ladder step `count` bounces reach (BOUNCE_LADDER), never below `step`."""
        return max([x for x in BOUNCE_LADDER if count >= x] + [step or 0])

    def _bounce(self, conn, ticket: str, reason: str) -> dict | None:
        """One more bounce of `ticket`, in the caller's write transaction: {count, step, was,
        reason}, `was` the step before it. None when there is no such ticket."""
        t = tickets_table
        row = conn.execute(select(t.c.bounce_count, t.c.ladder_step).where(t.c.id == ticket)
                           .with_for_update()).first()
        if row is None:
            return None
        n, was = (row.bounce_count or 0) + 1, row.ladder_step or 0
        step = self.ladder_of(n, was)
        reason = (reason or "")[:BOUNCE_REASON_KEPT]
        conn.execute(update(t).where(t.c.id == ticket).values(
            bounce_count=n, bounce_reason=reason or None, ladder_step=step))
        return {"count": n, "step": step, "was": was, "reason": reason}

    def _clear_bounce(self, conn, ticket: str) -> dict | None:
        """The ticket passed: its count, reason and step go back to none. {count: 0, step: 0, was,
        reason: ""}, `was` the step it had; None when there is no such ticket or nothing to clear."""
        t = tickets_table
        row = conn.execute(select(t.c.bounce_count, t.c.ladder_step).where(t.c.id == ticket)
                           .with_for_update()).first()
        if row is None or not (row.bounce_count or row.ladder_step):
            return None
        conn.execute(update(t).where(t.c.id == ticket).values(
            bounce_count=0, bounce_reason=None, ladder_step=0))
        return {"count": 0, "step": 0, "was": row.ladder_step or 0, "reason": ""}

    def add_bounce(self, ticket: str, reason: str) -> dict | None:
        """The merge queue sent `ticket` back (a conflict, failing CI, a blocking guardrail): one
        more bounce, as `_bounce` answers it."""
        with self._swrite, self.sessions_db.begin() as conn:
            return self._bounce(conn, ticket, reason)

    def bounce_of(self, ticket: str) -> dict:
        """{count, reason, step} of the ticket's bounce state; zeros for a ticket with none."""
        t = tickets_table
        with self.sessions_db.read() as conn:
            row = conn.execute(select(t.c.bounce_count, t.c.bounce_reason, t.c.ladder_step)
                               .where(t.c.id == ticket)).first()
        return {"count": (row.bounce_count or 0) if row else 0,
                "reason": (row.bounce_reason or "") if row else "",
                "step": (row.ladder_step or 0) if row else 0}

    @staticmethod
    def _finding_cols():
        f = findings_table.c
        return (f.id, f.review, f.number, f.severity, f.file, f.line, f.blocking, f.text, f.kind,
                f.state, f.fixed_in)

    @staticmethod
    def _finding_row(f) -> dict:
        return {"id": f.id, "review": f.review, "label": f"F{f.number}", "severity": f.severity,
                "file": f.file, "line": f.line, "blocking": bool(f.blocking), "text": f.text,
                "kind": f.kind, "state": f.state, "fixed_in": f.fixed_in}

    def ticket_reviews(self, ticket: str) -> list[dict]:
        ask = self._ticket_projects([ticket])
        revs = self._rows("reviews", ask).where("ticket", ticket)
        finds = [self._finding_row(reads.Row(x)) for x in self._rows("findings", ask).where("ticket", ticket)]
        out, known = [], {}
        for rv in revs:
            mine = [x for x in finds if x["review"] == rv["id"]]
            fixed_here = [x["label"] for x in finds if x["fixed_in"] == rv["id"]]
            out.append({**self._review_out(rv, known), "person_id": rv["person_id"], "findings": mine,
                        "fixed": fixed_here})
        return self._with_people(out)

    @staticmethod
    def _verdict_out(stored: str | None, gate: str | None) -> str | None:
        """The stored verdict as readers take it. Without `gate` (a downgrade dropped the column) an
        outside approval stays a word that nothing takes for a pass."""
        from .factory import OUTSIDE_PASS
        return "pass" if gate and stored == OUTSIDE_PASS else stored

    def gate_left(self, project: str | None, gate: str | None, known: dict | None = None) -> bool:
        """Whether `gate`, the outside tool that gave a round, no longer reviews the project (another
        reviewer was chosen, it was removed, or the licence ended): its rounds are history then and
        count for nothing (TR-1971). Resolved only for a round an outside tool gave, and once per
        project for a caller that passes `known`."""
        if not gate:
            return False
        known = {} if known is None else known
        if project not in known:
            from .integrations import resolve
            known[project] = resolve.effective("review", project, store=self).integration
        return known[project] != gate

    def _review_out(self, rv: dict, known: dict | None = None) -> dict:
        """A review row as its readers take it. `gate` is the outside tool that gave it, if any;
        `withdrawn_at` when that tool took it back, `gate_left` whether the tool no longer reviews
        the project."""
        return {"id": rv["id"], "round": rv["round"], "pr": rv["pr"], "head": rv["head"],
                "verdict": self._verdict_out(rv["verdict"], rv["gate"]), "verified": rv["verified"],
                "not_verified": rv["not_verified"], "by": rv["by_station"], "at": rv["reviewed_at"],
                "gate": rv["gate"], "source_id": rv["source_id"], "source_url": rv["source_url"],
                "withdrawn_at": rv["withdrawn_at"], "gate_left": self.gate_left(rv["project"], rv["gate"], known)}

    def _pr_out(self, row: dict, known: dict) -> dict:
        """A pull request row with its standing round as _review_out gives one."""
        r = reads.own(row)
        r["review_round_verdict"] = self._verdict_out(r.get("review_round_verdict"), r.get("review_round_gate"))
        r["review_round_left"] = self.gate_left(r.get("project"), r.get("review_round_gate"), known)
        return r

    def last_reviews(self, tickets: list[str]) -> dict[str, dict]:
        """Each ticket's standing review round (`factory.standing_round`), shaped like an element
        of ticket_reviews(), in two queries for any number of tickets (TR-657). Tickets never
        reviewed are absent."""
        if not tickets:
            return {}
        from .factory import standing_round
        want = set(tickets)
        ask = self._ticket_projects(tickets)
        revs = [rv for rv in self._rows("latest_reviews", ask) if rv["ticket"] in want]
        # per ticket the newest round of the merge queue and the newest of everyone else, so the
        # one that stands is among them
        newest: dict[str, list[dict]] = {}
        for rv in revs:
            newest.setdefault(rv["ticket"], []).append(
                {"id": rv["id"], "by": rv["by_station"], "verdict": self._verdict_out(rv["verdict"], rv["gate"])})
        standing = {standing_round(v)["id"] for v in newest.values()}
        revs = [rv for rv in revs if rv["id"] in standing]
        if not revs:
            return {}
        ids = {rv["id"] for rv in revs}
        finds = [self._finding_row(reads.Row(x)) for x in self._rows("latest_findings", ask)
                 if x["review"] in ids or x["fixed_in"] in ids]
        known: dict = {}
        return {rv["ticket"]: {**self._review_out(rv, known),
                               "findings": [x for x in finds if x["review"] == rv["id"]],
                               "fixed": [x["label"] for x in finds if x["fixed_in"] == rv["id"]]}
                for rv in revs}

    def open_findings(self, ticket: str) -> list[dict]:
        return [f for r in self.ticket_reviews(ticket) for f in r["findings"] if f["state"] == "open"]

    def repo_findings(self, repo: str, since) -> list[dict]:
        """Every reviewer finding on tickets whose PR lives in `repo` since `since`, with the
        ticket and project (TR-443). Each row also carries the ticket's own project, identifier and
        number (what factory.label needs), so a caller names the tickets without reading each.
        Oldest first."""
        if repo is None:
            return []
        f, t = findings_table, tickets_table
        # the repo is inside the ticket's `pr`. The tickets that may have it are found through the
        # index of `pr_repo` (lower case, NULL for a name it never holds); `pr` itself decides
        want = pr_columns({"repo": repo})[0]
        # two plain reads, not one snapshot: a finding whose ticket the first did not see is left
        # out below, as one from another repo is (TR-1828)
        with self.sessions_db.read() as conn:
            mine = {tk.id: tk for tk in conn.execute(
                select(t.c.id, t.c.project, t.c.identifier, t.c.number, t.c.pr)
                .where(t.c.pr_repo == want))
                if isinstance(tk.pr, dict) and tk.pr.get("repo") == repo}
            if not mine:
                return []
            rows = conn.execute(select(
                f.c.ticket, f.c.project, f.c.kind, f.c.text, f.c.severity, f.c.found_at)
                .where(f.c.found_at >= since)
                .order_by(f.c.found_at, f.c.ticket, f.c.number)).fetchall()
        return [{"ticket": r.ticket, "project": r.project, "kind": r.kind, "text": r.text,
                 "severity": r.severity, "at": r.found_at,
                 "ticket_project": mine[r.ticket].project,
                 "ticket_identifier": mine[r.ticket].identifier,
                 "ticket_number": mine[r.ticket].number} for r in rows if r.ticket in mine]

    def findings_since(self, projects: list[str], since) -> list[dict]:
        """Every finding of `projects` found since `since`, oldest first, as {ticket, project,
        kind}: what recurs, for the Report's pass, in one statement however many repos there are
        (TR-1867)."""
        f = findings_table.c
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(f.ticket, f.project, f.kind)
                                .where(f.found_at >= since, *self._of(f.project, projects))
                                .order_by(f.found_at, f.ticket, f.number)).fetchall()
        return [{"ticket": r[0], "project": r[1], "kind": r[2]} for r in rows]

    # ── what the recording says (TR-440, TR-442) ──────────────────────────────
    CHALLENGE_TYPES = ("challenge_commit", "challenge_waived", "challenge_plan")

    def challenge_events(self, source: str, project: str, ref: str) -> list[dict]:
        """The Codex challenger's reviews and waivers on a ticket's branch (factory/<ref>...) in
        the project `project` (its id), oldest first. A line stamped with the project's name (any
        case) or id counts; an unstamped one only from a session tied to the project."""
        return self.challenge_events_many(source, [(project, ref)])[(project, ref)]

    def challenge_events_many(self, source: str, tickets: list[tuple[str, str]]
                              ) -> dict[tuple[str, str], list[dict]]:
        """{(project id, ref): challenge_events} for every pair asked, from one read of the
        challenger's lines (and one each for the projects' names and sessions, when a line
        matched), however many tickets are asked. Each list is as challenge_events gives it."""
        pairs = list(dict.fromkeys(tickets))
        out: dict[tuple[str, str], list[dict]] = {p: [] for p in pairs}
        refs = sorted({ref for _, ref in pairs})
        t = challenges_table
        rows = []
        # the challenger's lines on these branches, in one statement of the same shape however many
        # refs are asked (the refs go in as one JSON list, TR-1849); the projects' names and sessions
        # from the request's sets (TR-1828)
        if refs:
            with self.sessions_db.read() as conn:
                rows = conn.execute(self._challenge_lines(source, refs)).fetchall()
        if not rows:
            return out
        # a line can match refs in two chunks: keep it once, oldest first as before
        rows = list({(r[0], r[1], r[3], r[4], r[5]): r for r in rows}.values())
        rows.sort(key=lambda r: r[0])
        projects = sorted({p for p, _ in pairs})
        by = self._rows("projects").by("id")
        names = {p: by[p][0]["name"] for p in projects if p in by}
        sessions: dict[str, set] = {}
        want = set(projects)
        for r in self._rows("project_sessions", reads.ids(projects)):
            if r["project"] in want:
                sessions.setdefault(r["project"], set()).add(r["session"])
        by_ref: dict[str, list] = {}
        for ref in refs:
            by_ref[ref] = [r for r in rows if r[4] == f"factory/{ref}"
                           or (r[4] or "").startswith(f"factory/{ref}-")]
        for project, ref in pairs:
            stamps = {str(project).lower(), str(names.get(project, project)).lower()}
            for at, typ, payload, sid, _branch, stamped in by_ref[ref]:
                if stamped is not None:
                    if str(stamped).lower() not in stamps:
                        continue
                elif sid not in sessions.get(project, ()):
                    continue
                o = self._challenge_payload(payload, source, sid, at, typ, _branch)
                ch = o.get("challenge") if isinstance(o.get("challenge"), dict) else {}
                out[(project, ref)].append({"at": at, "type": typ, "session": sid, "challenge": ch})
        return out

    def _challenge_lines(self, source: str, refs: list[str]):
        """The lines of `source` on these refs' branches, factory/<ref> and factory/<ref>-..., as one
        statement of the same shape whatever the number of refs (TR-1849: a page's statements must
        not grow with the cell). The refs go in as one bound JSON list and drive the join, so the
        database looks up each ref's branches through ix_challenges_branch (TR-1705) and never reads
        every line of the source. It may give more (SQLite's range) or other-case ones (LIKE): the
        caller keeps the exact branches, and a line two refs match comes twice (the caller keeps it
        once)."""
        import json as _json
        t = challenges_table
        arr = literal(_json.dumps(sorted(set(refs))))
        if self.sessions_db.dialect == "sqlite":
            each = func.json_each(arr).table_valued("value").alias("each_ref")
            # SQLite compares bytes, so factory/<ref> up to factory/<ref>. holds every <ref>-... branch
            on = and_(t.c.source == source, t.c.branch >= literal("factory/") + each.c.value,
                      t.c.branch < literal("factory/") + each.c.value + literal("."))
        else:
            from sqlalchemy.dialects.postgresql import JSONB
            each = func.jsonb_array_elements_text(cast(arr, JSONB)).table_valued("value").alias("each_ref")
            # not a range on Postgres: there the database's collation orders text, which need not be
            # by bytes
            on = and_(t.c.source == source, or_(
                t.c.branch == literal("factory/") + each.c.value,
                t.c.branch.like(literal("factory/") + each.c.value + literal("-%"))))
        return (select(t.c.event_time, t.c.event_type, t.c.payload, t.c.key_value, t.c.branch,
                       t.c.tares_project)
                .select_from(each.join(t, on))
                .order_by(t.c.event_time, t.c.key_value, t.c.event_type, t.c.branch))

    def _challenge_branches(self, source: str, refs: list[str]):
        """The lines of `source` on these refs' branches, factory/<ref> and factory/<ref>-...
        It may give more (SQLite) or other-case ones (SQLite's LIKE): the caller keeps the exact
        branches."""
        t = challenges_table
        if self.sessions_db.dialect == "sqlite":
            # a range, one for each ref, with the source in it: SQLite compares bytes, so
            # factory/<ref> up to factory/<ref>. holds every <ref>-... branch, and both columns of
            # ix_challenges_branch are used. Its LIKE ignores case and would use the source alone
            return or_(*(and_(t.c.source == source, t.c.branch >= f"factory/{ref}",
                              t.c.branch < f"factory/{ref}.") for ref in refs))
        # not a range on Postgres: there the database's collation orders text, which need not be
        # by bytes
        wanted = []
        for ref in refs:
            wanted += [t.c.branch == f"factory/{ref}", t.c.branch.like(f"factory/{ref}-%")]
        return and_(t.c.source == source, or_(*wanted))

    def _challenge_payload(self, text, source, session, at, typ, branch) -> dict:
        """A challenger line's stored payload as an object. {} when there is none, when it is JSON
        but not an object, or when it is not JSON or is nested too deeply (`challenge_json`), which
        is also logged, once for each line while this process runs, by its ids alone."""
        if not text or not text.strip():
            return {}
        try:
            o = challenge_json(text)
        except ValueError:
            line = (source, session, at, typ, branch)
            if line not in self._challenges_unreadable:
                self._challenges_unreadable.add(line)
                log.warning("a challenger line's payload is not JSON or is nested too deeply, read "
                            "as empty: source %s session %s type %s branch %s at %s",
                            *(_loggable(x)[:120] for x in
                              (source, session or "unknown", typ, branch, at.isoformat())))
            return {}
        return o if isinstance(o, dict) else {}

    def _record_challenges(self, rows: list[tuple]) -> None:
        """Keep the challenger's lines (source, key, time, type, branch, project, payload as JSON
        text) in `challenges`, the payload as given: one that is not JSON, or is nested too deeply,
        is read as {}.
        Idempotent: a line already kept is skipped."""
        names = ("source", "key_value", "event_time", "event_type", "branch", "tares_project",
                 "payload")
        for i in range(0, len(rows), 500):
            chunk = [dict(zip(names, r)) for r in rows[i:i + 500]]
            with self.sessions_db.begin() as conn:
                conn.execute(self.sessions_db.upsert(challenges_table).on_conflict_do_nothing(),
                             chunk)

    def _challenges_not_kept(self, rows: list[tuple], ex: Exception) -> None:
        """Say that `_record_challenges` could not write `rows` (its shape): session and commit
        ids and the error's type only, never the payload or the error's text, which can quote the
        verdict. They are lost and counted."""
        named = []
        for row in rows[:20]:
            try:
                sha = challenge_json(row[6])["challenge"].get("sha")
            except (ValueError, TypeError, KeyError, AttributeError):
                sha = None
            named.append(f"session {_loggable(row[1] or 'unknown')[:80]} commit "
                         f"{_loggable(sha or 'none')[:40]}")
        metrics.challenges_lost(len(rows))
        log.warning("%d challenger line(s) lost, the sessions database did not take them (%s): %s",
                    len(rows), type(ex).__name__, "; ".join(named))

    def recorded_commands(self, source: str, sessions: list[str], limit: int = 6000, ends: bool = False) -> list[dict]:
        """The shell commands the sessions ran (their subagents included), each with what it
        printed and whether it failed, oldest first: what a builder's claimed checks are
        compared with. Read from `session_commands`, where each call was written as its line was
        stored and its result added when that arrived (session_ingest, TR-1477). A command whose
        result has not arrived shows no output and no failure. A Codex station's command (TR-1595)
        also says how it ended (`outcome`), its real exit code and its folder: one that did not
        end (`started`, `unknown`) is told apart from one that ended, and one Codex failed to run
        or declined counts as failed."""
        if not sessions:
            return []
        t = session_commands.c
        rows = []
        for i in range(0, len(sessions), 500):
            with self.sessions_db.read() as conn:
                rows += conn.execute(select(t.at, t.session, t.command, t.output_tail, t.exit_code,
                                            t.outcome, t.cwd, t.result_at)
                                     .where(t.source == source, t.session.in_(sessions[i:i + 500]),
                                            t.command.is_not(None), t.at.is_not(None))
                                     .order_by(t.at.desc(), t.tool_use_id.desc())
                                     .limit(limit // 2)).fetchall()
        rows = sorted(rows, key=lambda r: r[0], reverse=True)[:limit // 2]
        # With `ends`, every row also says whether its result arrived (`ended`) and the code it ended with
        # (`exit_code`; a Claude Code result says only ok or error: 0 or 1): what a step of a chain needs to back
        # a claim (factory.match_check, TR-1598). Without, the rows are what they always were.
        return [{"at": at, "session": sid, "command": command or "", "output": tail or "",
                 "is_error": bool(code) or outcome in ("failed", "declined"),
                 **({"outcome": outcome, "exit_code": code, "cwd": cwd} if outcome else {}),
                 **({"ended": result_at is not None, "exit_code": code} if ends else {})}
                for at, sid, command, tail, code, outcome, cwd, result_at in reversed(rows)]

    # ── repo maps (TR-681) ────────────────────────────────────────────────────
    def get_repo_map(self, repo: str) -> dict | None:
        repo = repo.lower()   # GitHub names a repo the same whatever the case
        t, hist = maps_table, map_history_table
        # the map and its latest history in one statement: a brief reads both (TR-1828)
        parts = [("map", select(t.c.body, t.c.updated_at, t.c.updated_by).where(t.c.repo == repo)),
                 ("history", select(hist.c.changed_at, hist.c.by_station, hist.c.project, hist.c.note)
                  .where(hist.c.repo == repo).order_by(hist.c.changed_at.desc().nulls_last())
                  .limit(self.MAP_HISTORY_KEPT))]
        with self.sessions_db.read() as conn:
            got = reads.split(conn.execute(reads.parts_statement(parts)).all(), parts)
        ctx = reads.current()
        if ctx is not None:
            # newest first, a line with no time last, as the history's own statement orders them
            history = (sorted((r for r in got["history"] if r[0] is not None), key=lambda r: r[0],
                              reverse=True) + [r for r in got["history"] if r[0] is None])
            ctx.kept[(id(self.sessions_db), "repo_map_history", repo)] = [
                {"at": r[0], "by": r[1], "project": r[2], "note": r[3]} for r in history]
        r = got["map"][0] if got["map"] else None
        return {"repo": repo, "body": r[0], "updated_at": r[1], "updated_by": r[2]} if r else None

    MAP_HISTORY_KEPT = 10        # the history lines get_repo_map reads with the map

    def set_repo_map(self, repo: str, body: str, note: str, by: str, project: str | None,
                     at, base: str = "") -> bool:
        """Replace the repo's map and add a line to its history, as one write. `base` is the
        version of the map the writer read (factory.map_version, "" when there was none): another
        version in place raises MapChanged, so a stale copy cannot overwrite a newer map. False,
        and nothing written, when the map is the one already there."""
        from .factory import map_version
        repo = repo.lower()
        body, note, by, project = (_no_nul(v) for v in (body, note, by, project))
        t = maps_table
        with self._swrite, self.sessions_db.begin() as conn:
            # a second process reading the same version waits here, then sees what this one wrote
            self._lock_numbering(conn, f"tares_repo_map:{repo}")
            cur = conn.execute(select(t.c.body, t.c.updated_at, t.c.updated_by)
                               .where(t.c.repo == repo)).first()
            if cur and cur[0] == body:
                return False
            if map_version(cur[0] if cur else None) != (base or ""):
                raise MapChanged({"repo": repo, "body": cur[0], "updated_at": cur[1],
                                  "updated_by": cur[2]} if cur else None)
            stmt = self.sessions_db.upsert(t).values(repo=repo, body=body, updated_at=at,
                                                     updated_by=by)
            conn.execute(stmt.on_conflict_do_update(index_elements=[t.c.repo], set_={
                c: stmt.excluded[c] for c in ("body", "updated_at", "updated_by")}))
            conn.execute(insert(map_history_table).values(repo=repo, changed_at=at, by_station=by,
                                                          project=project, note=note))
        return True

    def repo_map_history(self, repo: str, limit: int = 10) -> list[dict]:
        """Newest first."""
        ctx = reads.current()
        kept = ctx.kept.get((id(self.sessions_db), "repo_map_history", repo.lower())) if ctx else None
        if kept is not None and limit <= self.MAP_HISTORY_KEPT:
            return reads.own(kept[:limit])      # read with the map (get_repo_map)
        t = map_history_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.changed_at, t.c.by_station, t.c.project, t.c.note)
                                .where(t.c.repo == repo.lower())
                                .order_by(t.c.changed_at.desc().nulls_last())
                                .limit(limit)).fetchall()
        return [{"at": r[0], "by": r[1], "project": r[2], "note": r[3]} for r in rows]

    # ── rule proposals (TR-443) ───────────────────────────────────────────────
    def upsert_rule_proposal(self, repo: str, kind: str, project: str | None, scope: str,
                             text: str, tickets: list[str], at) -> dict | None:
        """Offer a rule for (repo, kind) unless one was already offered; an open offer gets its
        ticket list refreshed. None when it was decided before (never offered again)."""
        t = proposals_table
        with self._swrite, self.sessions_db.begin() as conn:
            cur = conn.execute(select(t.c.id, t.c.state).where(
                t.c.repo == repo, t.c.kind == kind)
                .order_by(t.c.created_at.asc().nulls_last(), t.c.id)).first()
            if cur and cur.state != "open":
                return None
            if cur:
                conn.execute(update(t).where(t.c.id == cur.id).values(
                    tickets=tickets, scope=scope, project=project, text=text))
                pid = cur.id
            else:
                pid = "rp_" + uuid.uuid4().hex[:10]
                conn.execute(insert(t).values(
                    id=pid, repo=repo, kind=kind, project=project, scope=scope, text=text,
                    tickets=tickets, state="open", created_at=at, decided_at=None))
        return self.get_rule_proposal(pid)

    @staticmethod
    def _proposal_row(r) -> dict:
        return {**r._mapping, "tickets": r.tickets or []}

    def get_rule_proposal(self, pid: str) -> dict | None:
        t = proposals_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(t.c.id == pid)).first()
        return self._proposal_row(r) if r else None

    def list_rule_proposals(self, state: str | None = "open", project: str | None = None) -> list[dict]:
        """The rule proposals in `state`, oldest first; `project` keeps that project's alone."""
        t = proposals_table
        q = select(t).order_by(t.c.created_at.asc().nulls_last(), t.c.id)
        if state:
            q = q.where(t.c.state == state)
        if project:
            q = q.where(t.c.project == project)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).fetchall()
        return [self._proposal_row(r) for r in rows]

    def decide_rule_proposal(self, pid: str, state: str, text: str | None, at) -> None:
        t = proposals_table
        values: dict = {"state": state, "decided_at": at}
        if text is not None:
            values["text"] = text
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == pid).values(values))

    def station_session_ids(self, station: str) -> list[str]:
        """The sessions that played `station` or a helper it started."""
        t = session_stations
        with self.sessions_db.read() as conn:
            return [r[0] for r in conn.execute(select(t.c.session).where(
                (t.c.station == station) | (t.c.parent == station)))]

    # ── the desk (TR-449..452) ────────────────────────────────────────────────
    def _dk_row(self, r) -> dict:
        # `closed_at` reads in this machine's zone on SQLite, as it was written before TR-1616:
        # /api/desk/answered and the crew's idle wake compare it as text with a time they kept
        closed = r.closed_at
        if closed is not None and self.sessions_db.dialect == "sqlite":
            closed = closed.astimezone()
        return {"id": r.id, "number": r.number, "label": f"D{r.number}", "project": r.project,
                "question": r.question, "context": r.context or "", "options": reads.own(r.options or []),
                "recommendation": r.recommendation, "why": r.why, "blocks": r.blocks or "",
                "tickets": reads.own(r.tickets or []), "blocking": bool(r.blocking),
                "asked_by": r.asked_by, "assumptions": reads.own(r.assumptions or []),
                "state": r.state, "reason": r.reason, "created_at": r.created_at,
                "closed_at": closed, "station": r.station, "command": r.command,
                "person_id": r.person_id, "to_person_id": r.to_person_id,
                "crew_id": getattr(r, "crew_id", None), "crew_person_id": getattr(r, "crew_person_id", None),
                "filed_by": getattr(r, "filed_by", None)}

    def _dk_people(self, rows: list[dict]) -> list[dict]:
        """Desk rows with `person` (who asked) and `to_person` ({id, name} or None, who it is
        addressed to) filled in; `to_person_id` stays."""
        rows = self._with_people(rows, "asked_by")
        refs = self._person_refs(r.get("to_person_id") for r in rows)
        for r in rows:
            r["to_person"] = refs.get(r["to_person_id"])
        return rows

    def add_desk_item(self, project: str | None, question: str, context: str, options: list[str],
                      recommendation: str, why: str, blocks: str, tickets: list[str],
                      blocking: bool, asked_by: str, assumptions: list[str], at,
                      station: str | None = None, command: str | None = None,
                      person_id: str | None = None, to_person_id: str | None = None,
                      crew_id: str | None = None, crew_person_id: str | None = None,
                      filed_by: str | None = None, review_wait_of: str | None = None) -> dict:
        """`crew_id` and `crew_person_id` are the crew whose station asks and its person
        (crew_of_station), kept so the waiting list says whom a question comes from (TR-1835).
        `filed_by` is the role of the station that filed it (`orchestrator` for its own
        desk_add), None for an item Tares files itself (TR-1947). `review_wait_of` is the ticket
        whose review wait asks: its row names the item in the same write (TR-1973)."""
        did = "dk_" + uuid.uuid4().hex[:10]
        t = desk_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_desk_number")
            n = (conn.execute(select(func.max(t.c.number))).scalar() or 0) + 1
            conn.execute(insert(t).values(
                id=did, number=n, project=project, question=question, context=context or None,
                options=options or [], recommendation=recommendation, why=why,
                blocks=blocks or None, tickets=tickets or [], blocking=blocking,
                asked_by=asked_by or None, assumptions=assumptions or [], state="open",
                created_at=at, station=station or None, command=command or None,
                person_id=person_id or None, to_person_id=to_person_id or None,
                crew_id=crew_id or None, crew_person_id=crew_person_id or None,
                filed_by=filed_by or None))
            if review_wait_of:
                conn.execute(update(waits_table).where(waits_table.c.ticket == review_wait_of)
                             .values(asked_at=at, desk_item=did))
        return self.get_desk_item(did)

    def crew_of_station(self, station: str | None, person_id: str | None,
                        crew_name: str | None = None) -> tuple[str | None, str | None]:
        """(crew id, its person) of the crew whose station `station` is asking (TR-1835): the
        asking key's own crew of that name (`crew_name`) with that station, else any of its crews
        with it, else any crew with it, the one that saw it last first. (None, None) when no crew
        has a station of that name."""
        if not station:
            return None, None
        ss, cr = session_stations, crews_table
        q = (select(cr.c.id, cr.c.person_id, cr.c.name, func.max(ss.c.seen_at).label("seen"))
             .select_from(cr.join(ss, ss.c.crew_id == cr.c.id)).where(ss.c.station == station)
             .group_by(cr.c.id, cr.c.person_id, cr.c.name))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).all()
        if not rows:
            return None, None
        me = person_id or "local"

        def rank(r):
            seen = r.seen.timestamp() if hasattr(r.seen, "timestamp") else 0.0
            return (r.person_id != me, bool(crew_name) and r.name != crew_name, -seen, r.id)
        best = min(rows, key=rank)
        return best.id, best.person_id

    def get_desk_item(self, ref: str) -> dict | None:
        m = re.match(r"^[Dd]?(\d{1,6})$", (ref or "").strip())
        num = int(m.group(1)) if m else -1
        hit = next((x for x in self._rows("open_desk") if x["id"] == ref or x["number"] == num), None)
        if hit is not None:                      # an open item, from the request's open desk
            return self._dk_people([self._dk_row(reads.Row(hit))])[0]
        t = desk_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(
                or_(t.c.id == ref, t.c.number == (int(m.group(1)) if m else -1)))).first()
        return self._dk_people([self._dk_row(r)])[0] if r else None

    def open_desk(self, project: str | None = None) -> list[dict]:
        """The open desk items for the waiting list (TR-1832): `project`'s alone, read for it (a
        project's page), else every project's (list_desk's set)."""
        if not project:
            return self.list_desk("open", None)
        return self._dk_people([self._dk_row(reads.Row(r))
                                for r in self._rows("open_desk_of", reads.PROJECT(project))])

    def list_desk(self, state: str | None = "open", project: str | None = None,
                  closed_since=None) -> list[dict]:
        """Desk items by state and project; `closed_since` (a datetime) keeps only the items closed at or after it."""
        if state == "open" and closed_since is None:
            # the open items of every project, from the request's set: what Home, Projects and the
            # crew's desk ask for, many times a request
            return self._dk_people([self._dk_row(reads.Row(r)) for r in self._rows("open_desk")
                                    if not project or r["project"] == project])
        t = desk_table
        q = select(t)
        if state:
            q = q.where(t.c.state == state)
        if project:
            q = q.where(t.c.project == project)
        if closed_since is not None:
            q = q.where(t.c.closed_at >= closed_since)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(
                t.c.blocking.desc().nulls_last(), t.c.created_at.asc().nulls_last(),
                t.c.number.asc().nulls_last())).fetchall()
        return self._dk_people([self._dk_row(r) for r in rows])

    def open_desk_asked_by(self, projects: list[str], asked_by: str, items: list[str]) -> list[dict]:
        """The open desk items of `projects` that `asked_by` asked or whose id is in `items`: the
        budget pass's own questions and the ones its projects' marks name (TR-1684). Cut in SQL on
        the (state, project) index, so what comes back is a few rows however long the open desk is."""
        if not projects:
            return []
        t = desk_table
        keep = t.c.asked_by == asked_by
        if items:
            keep = or_(keep, t.c.id.in_(items))
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(
                t.c.state == "open", t.c.project.in_(projects), keep).order_by(
                t.c.created_at.asc().nulls_last(), t.c.number.asc().nulls_last())).fetchall()
        return self._dk_people([self._dk_row(r) for r in rows])

    def report_desk(self, projects: list[str]) -> list[dict]:
        """The desk items of `projects` and of no project, in list_desk's order, each with only
        what the Report's pass uses (TR-1867). One statement."""
        t = desk_table.c
        q = (select(t.number, t.project, t.question, t.tickets, t.blocking, t.state,
                    t.created_at, t.closed_at, t.to_person_id)
             .where(or_(t.project.is_(None), t.project.in_(sorted({*projects, ""}))))
             .order_by(t.blocking.desc().nulls_last(), t.created_at.asc().nulls_last(),
                       t.number.asc().nulls_last()))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).fetchall()
        return [{**r._mapping, "label": f"D{r.number}", "tickets": r.tickets or [],
                 "blocking": bool(r.blocking)} for r in rows]

    def open_desk_for(self, person_id: str | None, owned: list[str], owned_private: list[str],
                      no_project: bool) -> list[dict]:
        """The open desk items that may be person `person_id`'s, in one statement of only those
        rows (TR-1847), as list_desk gives them: addressed to them; or addressed to nobody on the
        cell in a project they own (`owned`), or with no project when they are who an orphan falls
        to (`no_project`); or in a private project they own (`owned_private`: an addressee who
        cannot see it does not count). `person_id` None: every open item (a cell of one). The
        caller keeps the ones factory_owners says are theirs."""
        t = desk_table
        cond = [t.c.state == "open"]
        if person_id is not None:
            # the same statement whatever the person owns: an empty list is the id no project has
            here = select(people_table.c.id).where(people_table.c.removed_at.is_(None))
            nobody = or_(t.c.to_person_id.is_(None), t.c.to_person_id.not_in(here))
            theirs = or_(t.c.project.in_(sorted(set(owned)) or [""]),
                         and_(t.c.project.is_(None), bindparam("no_project", bool(no_project))))
            cond.append(or_(t.c.to_person_id == person_id, and_(nobody, theirs),
                            t.c.project.in_(sorted(set(owned_private)) or [""])))
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(*cond).order_by(
                t.c.blocking.desc().nulls_last(), t.c.created_at.asc().nulls_last(),
                t.c.number.asc().nulls_last())).fetchall()
        return self._dk_people([self._dk_row(r) for r in rows])

    def answered_in(self, desk_ids: list) -> dict:
        """{desk item id: "session" | "console"} for the items among `desk_ids` that have a decision: "session"
        when the answer was found in a person's recorded session (a station recorded it through /answer, as the
        orchestrator does for what its person typed), "console" when it was given any other way (/reply,
        /allow, the feed). One statement (TR-1896)."""
        ids = sorted({i for i in desk_ids if i})
        if not ids:
            return {}
        d = decisions_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(d.c.desk_item, d.c.matched).where(d.c.desk_item.in_(ids))).fetchall()
        return {r.desk_item: ("session" if r.matched else "console") for r in rows}

    def close_desk_item(self, did: str, state: str, reason: str | None, at,
                        only_open: bool = False) -> None:
        """`only_open`: an item that is no longer open stays as it is, for a close that may meet an
        answer given since the desk was read (budget.py)."""
        t = desk_table
        cond = [t.c.id == did] + ([t.c.state == "open"] if only_open else [])
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(*cond).values(state=state, reason=reason, closed_at=at))

    def add_decision(self, project: str | None, desk_item: str, question: str, words: str,
                     choice: str, standing: bool, scope: str, matched: bool, session: str | None,
                     granted: bool, tickets: list[str], at, via: str | None = None,
                     person_id: str | None = None) -> dict:
        did = "dc_" + uuid.uuid4().hex[:10]
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(decisions_table).values(
                id=did, project=project, desk_item=desk_item, question=question, words=words,
                choice=choice or None, standing=standing, scope=scope, matched=matched,
                session=session, granted=granted, tickets=tickets or [], decided_at=at, via=via,
                person_id=person_id or None))
        return next(d for d in self.list_decisions(project, all_=True) if d["id"] == did)

    def list_decisions(self, project: str | None, all_: bool = False) -> list[dict]:
        """A project's decisions, newest first; with `all_`, the cell-wide ones (asked with no
        project) too. `project` None: every decision on the cell."""
        ask = reads.PROJECT(project) if project else reads.CELL
        rows = [reads.Row(r) for r in self._rows("decisions", ask)
                if not project or r["project"] == project or (all_ and r["project"] is None)]
        return self._with_people(
            [{"id": r.id, "project": r.project, "desk_item": r.desk_item, "question": r.question,
              "words": r.words, "choice": r.choice, "standing": bool(r.standing),
              "scope": r.scope, "matched": bool(r.matched), "session": r.session,
              "granted": bool(r.granted), "tickets": list(r.tickets or []), "at": r.decided_at,
              "label": f"D{r.desk_number}" if r.desk_number else None, "via": r.via,
              "person_id": r.person_id}
             for r in rows], None)

    def decisions_between(self, projects: list[str], since, until) -> list[dict]:
        """The decisions of `projects` made from `since` up to, not including, `until`, newest
        first, in one read (the Report). A decision asked with no project is none of theirs."""
        if not projects:
            return []
        d = decisions_table
        q = select(d.c.project, d.c.question, d.c.words, d.c.choice, d.c.tickets, d.c.decided_at,
                   d.c.person_id).where(
            d.c.project.in_(list(projects)), d.c.decided_at >= since, d.c.decided_at < until)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(d.c.decided_at.desc(), d.c.id.desc())).fetchall()
        return self._with_people(
            [{"project": r.project, "question": r.question, "words": r.words, "choice": r.choice,
              "tickets": r.tickets or [], "at": r.decided_at, "person_id": r.person_id}
             for r in rows], None)

    ANSWER_VIA =("console", "feed", "session", "message")

    def add_answer(self, item: str, kind: str, project: str | None, ask: str, choice: str | None,
                   said: str, via: str, person_id: str | None, at) -> dict:
        """One answer to what waited for a person (TR-1451). `choice` is yes or no where the item
        has two ways, else None; `said` is the words or the option given, as given."""
        if choice not in (None, "yes", "no"):
            raise ValueError("choice is yes, no or nothing")
        if via not in self.ANSWER_VIA:
            raise ValueError("via is one of " + ", ".join(self.ANSWER_VIA))
        aid = "an_" + uuid.uuid4().hex[:10]
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(answers_table).values(
                id=aid, item=item, kind=kind, project=project, ask=ask, choice=choice, said=said,
                via=via, person_id=person_id or None, answered_at=at))
        return {"id": aid, "item": item, "kind": kind, "project": project, "ask": ask,
                "choice": choice, "said": said, "via": via, "at": at,
                "person": self._person_refs([person_id]).get(person_id)}

    def told_items(self, person_id: str) -> set[str]:
        """The waiting items `person_id` was told about, or that were there when telling began
        (TR-1458). Empty for a person whose list was never read; `*` once it was."""
        t = told_table
        with self.sessions_db.read() as conn:
            return set(conn.execute(select(t.c.item).where(t.c.person_id == person_id)).scalars())

    def mark_waiting_told(self, person_id: str, items: list[str], sent: bool, at) -> None:
        """Record `items` as told to `person_id`: `sent` when a message went, False when they were
        only seen (already waiting, or the person had it switched off). An item already recorded
        keeps its first row."""
        if not items:
            return
        with self._swrite, self.sessions_db.begin() as conn:
            for item in dict.fromkeys(items):
                conn.execute(self.sessions_db.upsert(told_table).values(
                    person_id=person_id, item=item, told_at=at, sent=sent).on_conflict_do_nothing())

    def forget_waiting_told(self, person_id: str, items: list[str]) -> None:
        """Undo mark_waiting_told for `items` whose message Slack refused for now (busy, down): the
        next read finds them new and sends them. A row that already names its message stays."""
        if not items:
            return
        t = told_table
        with self._swrite, self.sessions_db.begin() as conn:
            for item in dict.fromkeys(items):
                conn.execute(delete(t).where(t.c.person_id == person_id, t.c.item == item,
                                             t.c.ts.is_(None)))

    def set_told_message(self, person_id: str, items: list[tuple[str, str]], channel: str, ts: str) -> None:
        """The Slack message (`channel`, `ts`) that told `person_id` about `items`, each (id, ask) in
        the order the message shows them (TR-1460), so an answer can edit it later, after a restart too."""
        t = told_table
        with self._swrite, self.sessions_db.begin() as conn:
            for seq, (item, ask) in enumerate(items):
                conn.execute(update(t).where(t.c.person_id == person_id, t.c.item == item)
                             .values(channel=channel, ts=ts, seq=seq, ask=ask))

    def open_told(self, person_id: str) -> list[dict]:
        """The items a message told `person_id` about that it does not yet say were answered."""
        t = told_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.item, t.c.channel, t.c.ts).where(
                t.c.person_id == person_id, t.c.ts.is_not(None), t.c.closed.is_(None))).fetchall()
        return [{"item": r.item, "channel": r.channel, "ts": r.ts} for r in rows]

    def told_message(self, person_id: str, channel: str, ts: str) -> list[dict]:
        """Every item one message told about, in its order, with the line it closed with (or None)."""
        if channel is None or ts is None:     # no message: `== None` would read the unsent rows
            return []
        t = told_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.item, t.c.ask, t.c.closed).where(
                t.c.person_id == person_id, t.c.channel == channel, t.c.ts == ts
            ).order_by(t.c.seq.asc().nulls_last())).fetchall()
        return [{"item": r.item, "ask": r.ask, "closed": r.closed} for r in rows]

    def close_told(self, person_id: str, closed: dict[str, str]) -> None:
        """Record that the message now says `closed[item]` for each item: it is not edited again."""
        t = told_table
        with self._swrite, self.sessions_db.begin() as conn:
            for item, line in closed.items():
                conn.execute(update(t).where(t.c.person_id == person_id, t.c.item == item)
                             .values(closed=line))

    def last_answer(self, items: list[str]) -> dict | None:
        """The newest answer recorded under any of `items` (one item's ids, see answers.item_ids), with
        who gave it ({id, name} or None), or None when it was never answered."""
        if not items:
            return None
        t = answers_table
        with self.sessions_db.read() as conn:
            row = conn.execute(select(t).where(t.c.item.in_(list(items))).order_by(
                t.c.answered_at.desc().nulls_last()).limit(1)).first()
        if not row:
            return None
        return {"item": row.item, "choice": row.choice, "said": row.said, "via": row.via,
                "at": row.answered_at,
                "person": self._person_refs([row.person_id]).get(row.person_id)}

    def list_answers(self, since, hidden: list[str] | None = None, person: str | None = None,
                     own: str | None = None, items: list[str] | None = None) -> list[dict]:
        """The answers given since `since`, newest first, at most 500 (TR-1451). `hidden` leaves out
        those of these projects, except `own`'s grants (a grant's id and ask never name its project, so
        the caller's answer to one over a repo they own stays theirs; any other kind would); `person` keeps
        that person's own; `items` only the answers to these home items. All filter in the query, before
        the limit, so a busy day of other people's answers never pushes the caller's out."""
        t = answers_table
        q = select(t).where(t.c.answered_at >= since)
        if hidden:
            shown = [t.c.project.is_(None), t.c.project.not_in(list(hidden))]
            if own:
                shown.append(and_(t.c.person_id == own, t.c.kind == "grant"))
            q = q.where(or_(*shown))
        if person is not None:
            q = q.where(t.c.person_id == person)
        if items:
            q = q.where(t.c.item.in_(list(items)))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(t.c.answered_at.desc().nulls_last()).limit(500)).fetchall()
        return self._with_people(
            [{"id": r.id, "item": r.item, "kind": r.kind, "project": r.project, "ask": r.ask,
              "choice": r.choice, "said": r.said, "via": r.via, "person_id": r.person_id,
              "at": r.answered_at} for r in rows], None)

    def person_turns(self, source: str, sessions: list[str] | None, since,
                     person: str | None = None) -> list[dict]:
        """What a person typed (user turns that are not tool results, not a subagent's) in
        `sessions` (every session when None) since `since`, newest first (TR-450). With `person`,
        only turns whose recording carries that `tares_person` (TR-620), in any session; the
        person `local` also owns the recordings that carry none (the system credential's)
        (TR-634). Read from `session_turns`, where each turn was written once as its line was
        stored (session_ingest, TR-1505)."""
        t = session_turns.c
        q = select(t.session, t.at, t.text).where(t.source == source, t.at >= since)
        if person:
            q = q.where(or_(t.person == person, t.person.is_(None)) if person == "local"
                        else t.person == person)
        if sessions is not None:
            if not sessions:
                return []
            q = q.where(t.session.in_(list(sessions)))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(t.at.desc(), t.session.desc(), t.line_key.desc())
                                .limit(2000)).fetchall()
        return [{"session": r[0], "at": r[1], "text": r[2] or ""} for r in rows]

    def role_sessions(self, role: str) -> list[str]:
        with self.sessions_db.read() as conn:
            return [r[0] for r in conn.execute(select(session_stations.c.session).where(
                session_stations.c.role == role))]

    # ── hand-over to the crew (TR-425) ────────────────────────────────────────
    def set_handover(self, project: str, repos: list[dict], autonomy: str | None,
                     by: str | None, at, person_id: str | None = None,
                     crew: str | None = None, override_reason: str | None = None,
                     to: str = "crew") -> None:
        """Record the hand-over: `repos` is the whole list (the caller merges it with the one
        already kept); `repo` keeps the first path for older readers. `crew` is the name of the
        crew of whoever handed it over (TR-633). `override_reason` is why the project lead handed
        it over without every area owner's sign-off (TR-636); a later hand-over with none keeps it, and
        stays attributed to `person_id` of the hand-over that gave it. Every override is also
        appended to a log (`list_handover_overrides`), so a later one does not replace it. `to`
        says who got the project (TR-1847): `crew`, or `session` for a build in one person's own
        session; a later hand-over to the crew makes it the crew's."""
        if to not in ("crew", "session"):
            raise ValueError("a project is handed to the crew or to a session")
        first = next((r["path"] for r in repos if r.get("path")), None)
        t = handovers_table
        ins = self.sessions_db.upsert(t).values(
            project=project, repo=first, handed_by=by or None, handed_at=at, repos=repos,
            autonomy=autonomy or None, person_id=person_id or None, crew=crew or None,
            override_reason=override_reason or None,
            override_at=at if override_reason else None,
            override_person_id=(person_id or None) if override_reason else None, handed_to=to)
        new = ins.excluded
        ins = ins.on_conflict_do_update(index_elements=["project"], set_={
            "repo": new.repo, "handed_by": new.handed_by, "person_id": new.person_id,
            "crew": new.crew, "handed_to": new.handed_to,
            "override_reason": func.coalesce(new.override_reason, t.c.override_reason),
            "override_at": func.coalesce(new.override_at, t.c.override_at),
            "override_person_id": func.coalesce(new.override_person_id, t.c.override_person_id),
            "finished_person_id": null(), "taken_person_id": null(),
            "handed_at": new.handed_at, "repos": new.repos, "autonomy": new.autonomy,
            "finished_at": null(), "finished_words": null(), "finished_decision": null(),
            "finished_by": null(), "taken_at": null(), "taken_words": null(),
            "taken_by": null(), "released_at": null()})
        # the hand-over and its entry in the override log are saved together or not at all
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(ins)
            if override_reason:
                conn.execute(insert(overrides_table).values(
                    project=project, at=at, reason=override_reason, person_id=person_id or None,
                    handed_by=by or None))

    def list_handover_overrides(self, project: str) -> list[dict]:
        """Every hand-over the lead pushed through without all sign-offs, oldest first:
        {at, reason, person, by_label}."""
        return self._handover_overrides([project]).get(project, [])

    def _handover_overrides(self, projects: list[str]) -> dict[str, list[dict]]:
        """{project: its overrides, oldest first} for `projects`, in one query."""
        if not projects:
            return {}
        want = set(projects)
        rows = [r for r in self._rows("overrides") if r["project"] in want]
        refs = self._person_refs(r["person_id"] for r in rows)
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["project"], []).append(
                {"at": r["at"], "reason": r["reason"], "person": refs.get(r["person_id"]),
                 "by_label": by_label(refs.get(r["person_id"]), r["handed_by"])})
        return out

    def handed_over_projects(self, finished: bool | None = None,
                             taken: bool | None = None, to: str | None = "crew") -> list[str]:
        """The projects handed to the crew; `finished` False: only the open ones, True: only the
        ones the person said are done. `taken` False: only the ones the crew still has, True: only
        the ones the person took over (TR-520). `to` None also gives the projects a person builds
        in their own session (TR-1847), which a hand-over row records too."""
        return [r["project"] for r in self._rows("handovers")
                if (to is None or r["handed_to"] == to)
                and (finished is None or (r["finished_at"] is not None) == finished)
                and (taken is None or (r["taken_at"] is not None) == taken)]

    def _set_handover_fields(self, project: str, **values) -> None:
        t = handovers_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.project == project).values(**values))

    def finish_handover(self, project: str, words: str, decision: str | None, by: str | None,
                        at, person_id: str | None = None) -> None:
        self._set_handover_fields(project, finished_at=at, finished_words=words,
                                  finished_decision=decision, finished_by=by,
                                  finished_person_id=person_id or None)

    def take_over(self, project: str, words: str, by: str | None, at,
                  person_id: str | None = None) -> None:
        """The person takes the project back from the crew (TR-520); released once the
        orchestrator has stopped its builders."""
        self._set_handover_fields(project, taken_at=at, taken_words=words, taken_by=by,
                                  taken_person_id=person_id or None, released_at=None)

    def release_takeover(self, project: str, at) -> None:
        self._set_handover_fields(project, released_at=at)

    def get_handover(self, project: str) -> dict | None:
        return self.handovers_by_project([project]).get(project)

    def handovers_by_project(self, projects: list[str] | None = None) -> dict[str, dict]:
        """{project id: hand-over, as get_handover gives it} for the projects handed over, among
        `projects` (all of them for None), in one query plus one for the people and one for the
        overrides, however many there are. A project never handed over is not in the answer."""
        ids = None if projects is None else {p for p in projects if p}
        if ids is not None and not ids:
            return {}
        rows = [reads.Row(r) for r in self._rows("handovers") if ids is None or r["project"] in ids]
        if not rows:
            return {}
        refs = self._person_refs(x for r in rows for x in (
            r.person_id, r.finished_person_id, r.taken_person_id, r.override_person_id))
        overridden = [r.project for r in rows if r.override_reason]
        overrides = self._handover_overrides(overridden)
        out = {}
        for r in rows:
            project, repo, handed_by, handed_at = r.project, r.repo, r.handed_by, r.handed_at
            autonomy, crew, person_id = r.autonomy, r.crew, r.person_id
            fin_at, fin_words, fin_decision = r.finished_at, r.finished_words, r.finished_decision
            fin_by, fin_person = r.finished_by, r.finished_person_id
            taken_at, taken_words, taken_by = r.taken_at, r.taken_words, r.taken_by
            released_at, taken_person = r.released_at, r.taken_person_id
            o_reason, o_at, o_person = r.override_reason, r.override_at, r.override_person_id
            # an empty list is a list: only a hand-over with no `repos` falls back to `repo`
            repos = (reads.own(r.repos) if r.repos is not None
                     else ([{"path": repo, "name": None}] if repo else []))
            # who pushed the override through: the hand-over that gave it, not a later one; rows
            # from before override_person_id fall back to the handing person
            op, oby = (o_person, None) if o_person else (person_id, handed_by)
            out[project] = {
                "repo": repo, "repos": repos, "autonomy": autonomy, "by": handed_by, "at": handed_at,
                "person": refs.get(person_id), "by_label": by_label(refs.get(person_id), handed_by),
                "handed_by_person": refs.get(person_id), "crew": crew, "handed_to": r.handed_to,
                "override": ({"reason": o_reason, "at": o_at, "person": refs.get(op),
                              "by_label": by_label(refs.get(op), oby)} if o_reason else None),
                # true only when the latest hand-over itself carried the override: a later clean
                # one leaves `override` (the latest ever) in place but is not overridden
                "overridden": bool(o_reason and o_at is not None and o_at == handed_at),
                "overrides": overrides.get(project, []) if o_reason else [],
                "finished": ({"at": fin_at, "words": fin_words, "decision": fin_decision, "by": fin_by,
                              "person": refs.get(fin_person), "by_label": by_label(refs.get(fin_person), fin_by)}
                             if fin_at else None),
                "takeover": ({"at": taken_at, "words": taken_words, "by": taken_by, "released_at": released_at,
                              "person": refs.get(taken_person), "by_label": by_label(refs.get(taken_person), taken_by)}
                             if taken_at else None)}
        return out

    # ── questions to an area owner (TR-636) ───────────────────────────────────
    def _sq_rows(self, rows) -> list[dict]:
        out = [reads.own(dict(r._mapping)) for r in rows]
        refs = self._person_refs([x for r in out for x in (r["to_person_id"], r["asked_by"],
                                                           r["answered_by"])])
        for r in out:
            r["to_person"] = refs.get(r["to_person_id"])
            r["asked_by_person"] = refs.get(r["asked_by"])
            r["answered_by_person"] = refs.get(r["answered_by"])
        return out

    def add_spec_question(self, project: str, to_person_id: str, repo: str, text: str,
                          asked_by: str | None, at) -> dict:
        """Q<n>, n one past the project's highest, chosen and inserted in one transaction, so
        parallel asks never share a number."""
        t = questions_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, f"tares_spec_question_number:{project}")
            top = conn.execute(select(func.max(cast(func.substr(t.c.id, 2), Integer))).where(
                t.c.project == project)).scalar() or 0
            qid = f"Q{top + 1}"
            conn.execute(insert(t).values(
                project=project, id=qid, to_person_id=to_person_id, repo=repo, text=text,
                asked_by=asked_by or None, asked_at=at, state="open"))
        return self.get_spec_question(project, qid)

    def get_spec_question(self, project: str, ref: str) -> dict | None:
        """The project's question by id (Q3, any case, or 3)."""
        m = re.match(r"^[Qq]?(\d{1,6})$", (ref or "").strip())
        if not m:
            return None
        qid = f"Q{int(m.group(1))}"
        r = next((x for x in self._rows("questions").where("project", project) if x["id"] == qid), None)
        return self._sq_rows([reads.Row(r)])[0] if r else None

    def open_spec_questions(self, project: str | None = None) -> list[dict]:
        """The open spec questions for the waiting list (TR-1832, TR-1835): only the open ones, read
        so; `project`'s alone, read for it (a project's page), else every project's."""
        rows = (self._rows("open_questions_of", reads.PROJECT(project)) if project
                else self._rows("open_questions"))
        return self._sq_rows([reads.Row(r) for r in rows])

    def list_spec_questions(self, project: str | None = None, state: str | None = None,
                            to_person_id: str | None = None) -> list[dict]:
        rows = [reads.Row(r) for r in self._rows("questions")
                if (not project or r["project"] == project) and (not state or r["state"] == state)
                and (not to_person_id or r["to_person_id"] == to_person_id)]
        return self._sq_rows(rows)

    def open_spec_questions_of(self, person_id: str, project: str | None = None,
                               hidden=()) -> list[dict]:
        """The open spec questions addressed to `person_id`, as list_spec_questions gives them,
        leaving out the projects in `hidden` and, with `project`, every other project's: one
        statement of only those rows (TR-1847)."""
        t = questions_table
        cond = [t.c.state == "open", t.c.to_person_id == person_id]
        if project:
            cond.append(t.c.project == project)
        if hidden:
            cond.append(t.c.project.not_in(sorted(set(hidden))))
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(*cond).order_by(
                t.c.asked_at.asc().nulls_last(), t.c.project,
                cast(func.substr(t.c.id, 2), Integer))).fetchall()
        return self._sq_rows(rows)

    def answer_spec_question(self, project: str, qid: str, answer: str, by: str | None,
                             at, via: str | None = None) -> bool:
        """Record the answer of an open question, and where it came from (`via`, "console" for
        the page); False when it was not open."""
        t = questions_table
        with self._swrite, self.sessions_db.begin() as conn:
            hit = conn.execute(update(t).where(
                t.c.project == project, t.c.id == qid, t.c.state == "open").values(
                answer=answer, answered_by=by or None, answered_at=at, state="answered",
                via=via).returning(t.c.id)).first()
        return hit is not None

    # ── the repos connected to the brain (TR-1197) ────────────────────────────
    def _br_rows(self, rows) -> list[dict]:
        out = [dict(r._mapping) for r in rows]
        for r in out:
            for k in ("files_done", "files_total", "sync_failures"):
                r[k] = r[k] or 0
        refs = self._person_refs(r["added_by"] for r in out)
        for r in out:
            r["added_by_name"] = (refs.get(r["added_by"]) or {}).get("name")
        return out

    def list_brain_repos(self) -> list[dict]:
        t = brain_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).order_by(t.c.added_at.asc().nulls_last(),
                                                   t.c.repo)).fetchall()
        return self._br_rows(rows)

    def get_brain_repo(self, repo: str) -> dict | None:
        t = brain_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(t.c.repo == repo)).first()
        return self._br_rows([r])[0] if r else None

    def add_brain_repo(self, repo: str, repo_source_id: str | None, added_by: str | None,
                       at, state: str = "queued") -> bool:
        """Keep a connected repo; False when it was already there (the row is left as it was)."""
        t = brain_table
        with self._swrite, self.sessions_db.begin() as conn:
            hit = conn.execute(self.sessions_db.upsert(t).values(
                repo=repo, repo_source_id=_no_nul(repo_source_id) or None, state=state,
                files_done=0, files_total=0, added_by=added_by or None, added_at=at,
                sync_failures=0).on_conflict_do_nothing().returning(t.c.repo)).first()
        return hit is not None

    def _lock_brain_repo(self, conn, repo: str) -> None:
        """Taken by the writes that read a repo's rows and then change them (its folders, its
        history, its removal), so two processes do them one at a time."""
        self._lock_numbering(conn, f"tares_brain_repo:{repo}")

    def delete_brain_repo(self, repo: str) -> bool:
        """The repo, its chosen folders and its history go in one transaction."""
        t = brain_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_brain_repo(conn, repo)
            hit = conn.execute(delete(t).where(t.c.repo == repo).returning(t.c.repo)).first()
            for child in (brain_folders_table, brain_updates_table):
                conn.execute(delete(child).where(child.c.repo == repo))
        return hit is not None

    BRAIN_UPDATES_KEPT = 50

    def add_brain_repo_update(self, repo: str, kind: str, ok: bool, at, *, commit: str | None = None,
                              files_changed: int = 0, files_deleted: int = 0, files_total: int = 0,
                              error: str | None = None) -> None:
        """Keep one first index (`kind` "index") or later update ("update") of a repo, and drop all but
        the newest BRAIN_UPDATES_KEPT of that repo."""
        t = brain_updates_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_brain_repo(conn, repo)
            conn.execute(insert(t).values(
                id=uuid.uuid4().hex, repo=repo, at=at, kind=kind, ok=1 if ok else 0,
                indexed_commit=_no_nul(commit) or None, files_changed=int(files_changed or 0),
                files_deleted=int(files_deleted or 0), files_total=int(files_total or 0),
                error=_no_nul(error) or None))
            old = (select(t.c.id).where(t.c.repo == repo)
                   .order_by(t.c["at"].desc().nulls_last(), t.c.id.desc())
                   .offset(self.BRAIN_UPDATES_KEPT))
            conn.execute(delete(t).where(t.c.id.in_(old)))

    @staticmethod
    def _bu_row(r) -> dict:
        return {"at": r.at, "kind": r.kind, "ok": bool(r.ok), "indexed_commit": r.indexed_commit,
                "files_changed": r.files_changed or 0, "files_deleted": r.files_deleted or 0,
                "files_total": r.files_total or 0, "error": r.error}

    def list_brain_repo_updates(self, repo: str, limit: int = 20) -> list[dict]:
        """The repo's first index and later updates, newest first."""
        t = brain_updates_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(t.c.repo == repo)
                                .order_by(t.c["at"].desc().nulls_last(), t.c.id.desc())
                                .limit(int(limit))).fetchall()
        return [self._bu_row(r) for r in rows]

    def last_brain_repo_updates(self) -> dict[str, dict]:
        """The newest update of every repo that has one, by repo."""
        t = brain_updates_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).order_by(
                t.c.repo, t.c["at"].desc().nulls_last(), t.c.id.desc())).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out.setdefault(r.repo, self._bu_row(r))
        return out

    def list_brain_folders(self, repo: str) -> list[dict]:
        """The decision folders chosen for `repo`, by path: {path, chosen_by, chosen_by_name, chosen_at}."""
        rows = self._rows("brain_folders").where("repo", repo)     # in path order, as read
        refs = self._person_refs(r["chosen_by"] for r in rows)
        return [{"path": r["path"], "chosen_by": r["chosen_by"],
                 "chosen_by_name": (refs.get(r["chosen_by"]) or {}).get("name"),
                 "chosen_at": r["chosen_at"]} for r in rows]

    def set_brain_folders(self, repo: str, paths: list[str], by: str | None, at) -> tuple[list[str], list[str]]:
        """Make `paths` the repo's chosen folders. A folder already chosen keeps its chooser and date.
        Returns (added, removed), each sorted. The read, the deletes and the inserts are one
        transaction, and two processes take turns."""
        t = brain_folders_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_brain_repo(conn, repo)
            have = set(conn.execute(select(t.c.path).where(t.c.repo == repo)).scalars())
            want = set(paths)
            added, removed = sorted(want - have), sorted(have - want)
            if removed:
                conn.execute(delete(t).where(t.c.repo == repo, t.c.path.in_(removed)))
            if added:
                conn.execute(self.sessions_db.upsert(t).on_conflict_do_nothing(), [
                    {"repo": repo, "path": p, "chosen_by": by or None, "chosen_at": at}
                    for p in added])
        return added, removed

    def requeue_brain_repo(self, repo: str, from_state: str = "failed") -> bool:
        """Put a repo that is in `from_state` back to queued for a new index job: the error, the
        place, the counts and the job's start are cleared. False when it is not in that state (or
        not there), and then the row is left as it was."""
        t = brain_table
        with self._swrite, self.sessions_db.begin() as conn:
            hit = conn.execute(update(t).where(t.c.repo == repo, t.c.state == from_state).values(
                state="queued", error=None, place=None, files_done=0, files_total=0,
                job_started_at=None, sync_failures=0, sync_error=None).returning(t.c.repo)).first()
        return hit is not None

    _BR_SETTABLE = ("state", "files_done", "files_total", "indexed_commit", "last_synced", "error",
                    "place", "job_started_at", "sync_failures", "sync_error")

    def update_brain_repo(self, repo: str, fields: dict, only_in: tuple[str, ...] | None = None) -> bool:
        """Set some of a repo's columns (state, files_done, files_total, indexed_commit,
        last_synced, error, place, job_started_at, sync_failures, sync_error). With `only_in`, only while the repo is in one
        of those states. False when no row was changed."""
        bad = sorted(set(fields) - set(self._BR_SETTABLE))
        if bad or not fields:
            raise ValueError(f"cannot set {bad or 'nothing'} on a brain repo")
        t = brain_table
        stmt = update(t).where(t.c.repo == repo)
        if only_in:
            stmt = stmt.where(t.c.state.in_(list(only_in)))
        with self._swrite, self.sessions_db.begin() as conn:
            hit = conn.execute(stmt.values({k: _no_nul(v) for k, v in fields.items()})
                               .returning(t.c.repo)).first()
        return hit is not None

    # ── the calls made to the brain (TR-1200) ─────────────────────────────────
    def reserve_brain_call(self, call: dict, cap: int | None = None, since=None) -> bool:
        """Keep a call that is about to start. With `cap`, only while fewer than `cap` calls of the
        same tool and depth have started since `since`; False when the cap is reached (nothing is
        kept). The count and the insert are one transaction, and two calls of one tool and depth
        take turns, in this process or another, so they cannot both take the last place."""
        t = brain_calls_table
        deep = 1 if call.get("deep") else 0
        with self._swrite, self.sessions_db.begin() as conn:
            if cap is not None:
                self._lock_numbering(conn, f"tares_brain_calls:{call['tool']}:{deep}")
                # no `since` compares with NULL and counts nothing
                n = conn.execute(select(func.count()).select_from(t).where(
                    t.c.tool == call["tool"], t.c.deep == deep,
                    t.c["at"] >= bindparam("since", since, type_=UTCDateTime))).scalar_one()
                if n >= cap:
                    return False
            conn.execute(insert(t).values(
                id=call["id"], at=call["at"], tool=call["tool"], deep=deep,
                question=_no_nul(call.get("question")), repos=json.dumps(call.get("repos") or []),
                station=_no_nul(call.get("station")) or None,
                person_id=call.get("person_id") or None, via=call.get("via") or None))
        return True

    def finish_brain_call(self, call_id: str, duration_ms: int, ok: bool, input_tokens: int | None = None,
                          output_tokens: int | None = None, error: str | None = None) -> None:
        t = brain_calls_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == call_id).values(
                duration_ms=duration_ms, input_tokens=input_tokens, output_tokens=output_tokens,
                ok=1 if ok else 0, error=_no_nul(error)))

    def list_brain_calls(self, since=None, tool: str | None = None, station: str | None = None,
                         limit: int = 1000) -> list[dict]:
        """The calls made to the brain, newest first."""
        t = brain_calls_table
        q = select(t).order_by(t.c["at"].desc().nulls_last(), t.c.id).limit(limit)
        if since is not None:
            q = q.where(t.c["at"] >= since)
        if tool:
            q = q.where(t.c.tool == tool)
        if station:
            q = q.where(t.c.station == station)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).fetchall()
        out = []
        for r in rows:
            row = dict(r._mapping)
            try:
                row["repos"] = json.loads(row["repos"]) if row["repos"] else []
            except ValueError:
                row["repos"] = []
            row["deep"] = bool(row["deep"])
            row["ok"] = None if row["ok"] is None else bool(row["ok"])
            out.append(row)
        return out

    # ── every morning status that went out (TR-1858) ──────────────────────────
    def add_standup_send(self, row: dict) -> None:
        """Keep one send: {id, sent_at, trigger, person_id, since, until, slack_channel, email_to,
        failures, text, reason}. No row is changed or deleted afterwards. ValueError without `sent_at`."""
        if row.get("sent_at") is None:
            raise ValueError("a standup sent needs the time it went")
        t = standup_sends_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(t).values(
                id=row["id"], sent_at=row["sent_at"], trigger=row.get("trigger"),
                person_id=row.get("person_id") or None, since=row.get("since"), until=row.get("until"),
                slack_channel=_no_nul(row.get("slack_channel")) or None,
                email_to=row.get("email_to") or [], failures=row.get("failures") or [],
                text=_no_nul(row.get("text")), reason=_no_nul(row.get("reason"))))

    def standup_sends(self, before: tuple | None = None, limit: int = 20) -> list[dict]:
        """The newest sends first, by `sent_at` and then `id`, at most `limit`, each with `person_name`,
        the name of who pressed Send one now (None for the timer). `before` is the (sent_at, id) of the
        last row of the page before: the rows older than it. One statement."""
        t, p = standup_sends_table, people_table
        q = (select(t, p.c.name.label("person_name")).select_from(t.outerjoin(p, p.c.id == t.c.person_id))
             .order_by(t.c.sent_at.desc(), t.c.id.desc()).limit(limit))
        if before is not None:
            at, rid = before
            at = bindparam("before_at", at, type_=UTCDateTime)
            q = q.where(or_(t.c.sent_at < at, and_(t.c.sent_at == at, t.c.id < rid)))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).fetchall()
        out = []
        for r in rows:
            row = dict(r._mapping)
            row["email_to"] = row["email_to"] if isinstance(row["email_to"], list) else []
            row["failures"] = row["failures"] if isinstance(row["failures"], list) else []
            out.append(row)
        return out

    def _update_waiting_grant(self, gid: str, **values) -> bool:
        """One statement that changes a grant only while it still waits."""
        t = grants_table
        with self._swrite, self.sessions_db.begin() as conn:
            hit = conn.execute(update(t).where(t.c.id == gid, t.c.state == "waiting")
                               .values(**values).returning(t.c.id)).first()
        return hit is not None

    def decline_waiting_grant(self, gid: str, consents: list[dict]) -> bool:
        """End a grant that still waits and keep who said no; False when it was no longer waiting
        (another consent settled it first)."""
        return self._update_waiting_grant(gid, state="revoked", consents=consents)

    def consent_waiting_grant(self, gid: str, consents: list[dict]) -> bool:
        """Keep a consent on a grant that still waits; False when it was no longer waiting (a
        decline or a revoke came first), and then the row is left as it was."""
        return self._update_waiting_grant(gid, consents=consents)

    def activate_waiting_grant(self, gid: str, areas: list[str] | None = None,
                               needs_lead: bool | None = None) -> bool:
        """Put a grant in effect only while it still waits; False when it was declined, revoked
        or put in effect meanwhile. `areas` and `needs_lead`, when given, are written in the
        same statement, so a grant that is no longer waiting keeps what it had."""
        values: dict = {"state": "active"}
        if areas is not None:
            values["areas"] = areas
        if needs_lead is not None:
            values["needs_lead"] = needs_lead
        return self._update_waiting_grant(gid, **values)

    def delete_milestone(self, mid: str) -> None:
        """The milestone goes; its tickets stay, without a milestone."""
        t, m = tickets_table, milestones_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.milestone == mid).values(milestone=None))
            conn.execute(delete(m).where(m.c.id == mid))

    # ── grants by kind (TR-630) ───────────────────────────────────────────────
    @staticmethod
    def _grant_row(r) -> dict:
        return {"id": r.id, "kind": r.kind, "project": r.project,
                "holder_person_id": r.holder_person_id, "words": r.words,
                "given_by": r.given_by, "given_at": r.given_at, "areas": reads.own(r.areas or []),
                "consents": reads.own(r.consents or []), "state": r.state, "needs_lead": bool(r.needs_lead)}

    def add_grant_row(self, kind: str, words: str, project: str | None = None,
                      holder: str | None = None, given_by: str | None = None,
                      areas: list[str] | None = None, consents: list[dict] | None = None,
                      state: str = "active", given_at=None, needs_lead: bool = False) -> dict:
        """One grant, numbered G1, G2... for the cell; nothing is checked here."""
        t = grants_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_grant_number")
            top = conn.execute(select(func.max(cast(func.substr(t.c.id, 2), Integer)))
                               ).scalar() or 0
            gid = f"G{top + 1}"
            conn.execute(insert(t).values(
                id=gid, kind=kind, project=project, holder_person_id=holder, words=words,
                given_by=given_by, given_at=given_at or now_utc(), areas=areas or [],
                consents=consents or [], state=state, needs_lead=needs_lead))
        return self.get_grant_row(gid)

    def get_grant_row(self, gid: str) -> dict | None:
        """One grant by its id, read alone (TR-1860)."""
        t = grants_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(t.c.id == str(gid or "").strip().upper())).first()
        return self._grant_row(r) if r is not None else None

    LIVE_GRANT_STATES = ("active", "waiting")

    def _grants_where(self, conn, cond) -> list[dict]:
        t = grants_table
        rows = conn.execute(select(t).where(cond)).fetchall()
        return sorted((self._grant_row(r) for r in rows), key=lambda g: int(g["id"][1:]))

    def grants_applying(self, project: str | None, person: str | None,
                        states=LIVE_GRANT_STATES) -> tuple[list[dict], list[dict]]:
        """(the grants that apply to `person` working in `project`, every project grant waiting for
        consent), each oldest first (TR-1860). The first: the team's, the project's own, and the
        person's personal ones for no project or for this one, in `states`. One statement by the index
        on (kind, project, holder_person_id, state), never a read of every grant ever given."""
        t = grants_table
        states = list(states)
        parts = [and_(t.c.kind == "team", t.c.state.in_(states))]
        if project:
            parts.append(and_(t.c.kind == "project", t.c.project == project, t.c.state.in_(states)))
        if person:
            mine = [t.c.project.is_(None)] + ([t.c.project == project] if project else [])
            parts.append(and_(t.c.kind == "personal", or_(*mine), t.c.holder_person_id == person,
                              t.c.state.in_(states)))
        waiting = and_(t.c.kind == "project", t.c.state == "waiting")
        with self.sessions_db.read() as conn:
            rows = self._grants_where(conn, or_(waiting, *parts))

        def applies(g):
            if g["state"] not in states:
                return False
            if g["kind"] == "team":
                return True
            if g["kind"] == "project":
                return bool(project) and g["project"] == project
            return bool(person) and g["holder_person_id"] == person and g["project"] in (None, project)
        return ([g for g in rows if applies(g)],
                [g for g in rows if g["kind"] == "project" and g["state"] == "waiting"])

    def grants_in_effect(self, project: str | None = None, every_project: bool = False) -> list[dict]:
        """The team and project grants in effect (TR-1860), oldest first: the team's and `project`'s
        own, or with `every_project` the team's and every project's. Personal grants hold on their
        holder's machine and are not among them. By the index on (kind, project, ..., state)."""
        t = grants_table
        parts = [and_(t.c.kind == "team", t.c.state == "active")]
        if every_project:
            parts.append(and_(t.c.kind == "project", t.c.state == "active"))
        elif project:
            parts.append(and_(t.c.kind == "project", t.c.project == project, t.c.state == "active"))
        with self.sessions_db.read() as conn:
            return self._grants_where(conn, or_(*parts))

    def grant_twins(self, kind: str, project: str | None, words: str, holder: str | None) -> list[dict]:
        """The grants in effect or waiting with these words, of this kind, project and holder
        (TR-1860): what put_grant looks for before it adds one. By the index."""
        t = grants_table
        cond = and_(t.c.kind == kind,
                    t.c.project.is_(None) if project is None else t.c.project == project,
                    t.c.holder_person_id.is_(None) if holder is None else t.c.holder_person_id == holder,
                    t.c.state.in_(list(self.LIVE_GRANT_STATES)), t.c.words == words)
        with self.sessions_db.read() as conn:
            return self._grants_where(conn, cond)

    def grants_page(self, person: str | None, hidden=frozenset(), limit: int = 50,
                    before: tuple | None = None) -> tuple[list[dict], int]:
        """A page of the grants in effect and waiting (TR-1860), newest first (given_at, then id), and
        how many there are in all, in one statement: the team's, every project's but those in
        `hidden` and every deleted one, and `person`'s personal ones (none when `person` is None). `before` is the
        (given_at, number) of the last grant of the page before. A grant with no given_at sorts as
        given at GRANT_NO_DAY (the start of 1970), in the order and in the cursor alike, so the pages
        reach it too."""
        t = grants_table
        num = cast(func.substr(t.c.id, 2), Integer)
        given = func.coalesce(t.c.given_at, literal(GRANT_NO_DAY, UTCDateTime))
        visible = or_(t.c.project.is_(None), t.c.project.not_in(sorted(hidden))) if hidden else true()
        from .session_store.tables import projects as projects_t
        # a project grant holds only while its project does: one of a deleted project is neither listed nor counted
        alive = t.c.project.in_(select(projects_t.c.id))
        parts = [t.c.kind == "team", and_(t.c.kind == "project", visible, alive)]
        if person:
            parts.append(and_(t.c.kind == "personal", t.c.holder_person_id == person, visible))
        cond = and_(t.c.state.in_(list(self.LIVE_GRANT_STATES)), or_(*parts))
        total_q = select(func.count()).select_from(t).where(cond).correlate(None).scalar_subquery()   # every page's total
        q = select(t, total_q.label("total")).where(cond)
        if before is not None:
            at, n = before
            at = literal(at or GRANT_NO_DAY, UTCDateTime)
            q = q.where(or_(given < at, and_(given == at, num < n)))
        q = q.order_by(given.desc(), num.desc()).limit(limit)
        with self.sessions_db.read() as conn:
            rows = conn.execute(q).fetchall()
            if not rows and before is not None:   # past the last page: the total still counts them all
                return [], int(conn.execute(select(total_q)).scalar() or 0)
        total = int(rows[0].total) if rows else 0
        return [self._grant_row(r) for r in rows], total

    def waiting_grant_rows(self, project: str | None = None) -> list[dict]:
        """The project grants waiting for someone to agree, oldest first (TR-1832, TR-1835): only
        those, read so; `project`'s alone, read for it (a project's page), else every project's."""
        rows = (self._rows("waiting_grants_of", reads.PROJECT(project)) if project
                else self._rows("waiting_grants"))
        return sorted((self._grant_row(reads.Row(r)) for r in rows), key=lambda g: int(g["id"][1:]))

    def desk_questions(self, numbers, hidden=frozenset()) -> dict[str, str]:
        """{"D<n>": question} of the desk items numbered `numbers` (TR-1860), by the index on
        desk_items (number): what a grant that only answers a desk question ("D79 A") was answering.
        An item of a project in `hidden` is left out."""
        nums = sorted({int(n) for n in numbers})
        if not nums:
            return {}
        t = desk_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t.c.number, t.c.question, t.c.project).where(t.c.number.in_(nums))).fetchall()
        return {f"D{r.number}": r.question for r in rows if r.question and r.project not in hidden}

    def all_grant_rows(self) -> list[dict]:
        """Every grant of every kind and state, oldest first. For tests and scripts: a route reads
        only the grants it needs (grants_applying, grants_in_effect, grant_twins, grants_page)."""
        return sorted((self._grant_row(reads.Row(r)) for r in self._rows("grants")),
                      key=lambda g: int(g["id"][1:]))

    def update_grant_row(self, gid: str, state: str | None = None,
                         consents: list[dict] | None = None, areas: list[str] | None = None,
                         needs_lead: bool | None = None) -> None:
        values = {k: v for k, v in (("areas", areas), ("needs_lead", needs_lead),
                                    ("state", state), ("consents", consents)) if v is not None}
        if not values:
            return
        t = grants_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == gid).values(**values))

    # ── your own guardrail rules (TR-862) ─────────────────────────────────────
    @staticmethod
    def _rule_row(r) -> dict:
        return reads.own(dict(r._mapping))

    def add_guardrail_rule(self, scope: str, project: str | None, kind: str, text: str,
                           by: str | None = None) -> dict:
        """One rule, numbered R1, R2... for the cell; nothing is checked here."""
        t = rules_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_guardrail_rules")
            top = conn.execute(select(func.max(cast(func.substr(t.c.id, 2), Integer)))).scalar() or 0
            rid = f"R{top + 1}"
            conn.execute(insert(t).values(id=rid, scope=scope, project=project, kind=kind, text=text,
                                          created_by=by, created_at=now_utc()))
        return self.get_guardrail_rule(rid)

    def get_guardrail_rule(self, rid: str) -> dict | None:
        r = self._rows("guardrail_rules").one("id", str(rid or "").strip().upper())
        return self._rule_row(reads.Row(r)) if r is not None else None

    def list_guardrail_rules(self) -> list[dict]:
        """Every rule of every scope, oldest first."""
        return sorted((self._rule_row(reads.Row(r)) for r in self._rows("guardrail_rules")),
                      key=lambda g: int(g["id"][1:]))

    def set_guardrail_rule_text(self, rid: str, text: str) -> dict | None:
        t = rules_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == str(rid or "").strip().upper()).values(text=text))
        return self.get_guardrail_rule(rid)

    def delete_guardrail_rule(self, rid: str) -> bool:
        """True when a rule was removed."""
        t = rules_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.id == str(rid or "").strip().upper())
                                .returning(t.c.id)).fetchall()
        return bool(gone)

    # ── guardrail pairs (TR-863) ──────────────────────────────────────────────
    @staticmethod
    def _pair_raw(r) -> dict:
        """A pair row. It holds no integration settings (TR-1380): `settings` is always {}, and the
        runner takes the integration's connection at the factory (`stored_settings`)."""
        return {"id": r.id, "scope": r.scope, "project_uid": r.project_uid, "hook": r.hook,
                "integration": r.integration, "settings": {}, "on_fail": r.on_fail or "block",
                "created_at": r.created_at, "created_by": r.created_by}

    @classmethod
    def _pair_view(cls, raw: dict) -> dict:
        """A pair as a read shows it. `settings` and `secrets` stay in the shape for the console and
        are empty: a pair uses the integration's connection at the factory."""
        from .integrations import registry
        found = registry.get("guardrails", raw["integration"])
        return {"id": raw["id"], "scope": raw["scope"], "project_uid": raw["project_uid"],
                "hook": raw["hook"], "integration": raw["integration"],
                "title": (found.title or raw["integration"]) if found else raw["integration"],
                "settings": {}, "secrets": {}, "on_fail": raw["on_fail"],
                "created_at": raw["created_at"], "created_by": raw["created_by"]}

    def _pair_rows(self, conn) -> list[dict]:
        """Every pair, oldest first, read on `conn`."""
        rows = conn.execute(select(pairs_table)).fetchall()
        return sorted((self._pair_raw(r) for r in rows), key=lambda p: int(p["id"][2:]))

    def _pair_rows_read(self) -> list[dict]:
        """Every pair, oldest first, from the request's `guardrail_pairs` set."""
        return sorted((self._pair_raw(reads.Row(r)) for r in self._rows("guardrail_pairs")),
                      key=lambda p: int(p["id"][2:]))

    def list_guardrail_pairs(self, scope: str | None = None, project_uid: str | None = None) -> list[dict]:
        """The pairs of one scope as a read shows them, oldest first: every pair when `scope` is
        None, the factory's for "factory", one project's for "project"."""
        rows = self._pair_rows_read()
        return [self._pair_view(p) for p in rows
                if (scope is None or p["scope"] == scope)
                and (scope != "project" or p["project_uid"] == project_uid)]

    def get_guardrail_pair(self, pid: str) -> dict | None:
        """One pair as a read shows it, or None."""
        raw = self.guardrail_pair_stored(pid)
        return self._pair_view(raw) if raw else None

    def guardrail_pair_stored(self, pid: str) -> dict | None:
        """One pair as the store holds it, or None. For the routes to compare an edit with."""
        r = self._rows("guardrail_pairs").one("id", str(pid or "").strip().upper())
        return self._pair_raw(reads.Row(r)) if r is not None else None

    def guardrail_pairs_for_run(self, hook: str, project_uid: str | None) -> list[dict]:
        """The pairs to run at `hook`: the factory's first, then the project's own, each oldest
        first. The hook runner reads each one's connection with `stored_settings`."""
        rows = self._pair_rows_read()
        mine = [p for p in rows if p["hook"] == hook]
        return ([p for p in mine if p["scope"] == "factory"]
                + [p for p in mine if p["scope"] == "project" and project_uid
                   and p["project_uid"] == project_uid])

    def save_guardrail_pair(self, scope: str, project_uid: str | None, hook: str, integration: str,
                            on_fail: str, by: str | None = None,
                            pair_id: str | None = None, require_connected: bool = False) -> tuple[dict, str]:
        """Add a pair, or with `pair_id` change one of the same scope and project. Returns
        (the pair as a read shows it, "added" | "updated" | "twin"). A pair holds no integration
        settings (TR-1380): it uses the integration's connection at the factory. An exact twin
        (same scope, project, hook, integration and on_fail) adds nothing. A `pair_id` that names no
        pair of this scope and project raises LookupError. With `require_connected` a guardrail that
        is not connected raises ValueError, checked in the same step as the write (the route asks
        for it). Nothing else is checked here."""
        takes = self._takes_settings("guardrails", integration)   # before the write lock: it loads the registry
        t = pairs_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            if require_connected and not self._connected(conn, "guardrails", integration, takes):
                raise ValueError(f"{integration} is not connected: connect it in the factory's "
                                 "integrations first")
            rows = self._pair_rows(conn)
            if pair_id:
                cur = next((p for p in rows if p["id"] == str(pair_id).strip().upper()
                            and p["scope"] == scope and p["project_uid"] == project_uid), None)
                if cur is None:
                    raise LookupError(f"there is no pair {pair_id}")
                conn.execute(update(t).where(t.c.id == cur["id"]).values(
                    hook=hook, integration=integration, settings={}, on_fail=on_fail))
                raw, how = {**cur, "hook": hook, "integration": integration,
                            "on_fail": on_fail}, "updated"
            else:
                twin = next((p for p in rows if (p["scope"], p["project_uid"], p["hook"], p["integration"],
                                                 p["on_fail"]) == (scope, project_uid, hook, integration, on_fail)),
                            None)
                if twin:
                    raw, how = twin, "twin"
                else:
                    top = max((int(p["id"][2:]) for p in rows), default=0)
                    raw, how = {"id": f"GP{top + 1}", "scope": scope, "project_uid": project_uid,
                                "hook": hook, "integration": integration, "settings": {},
                                "on_fail": on_fail, "created_at": now_utc(), "created_by": by}, "added"
                    conn.execute(insert(t).values(**raw))
        return self._pair_view(raw), how

    def delete_guardrail_pair(self, pid: str) -> bool:
        """True when a pair was removed."""
        t = pairs_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.id == str(pid or "").strip().upper())
                                .returning(t.c.id)).fetchall()
        return bool(gone)

    # ── memory lines waiting for a non-Tares memory integration (TR-865) ──────
    def add_pending_memory(self, scope: str, line: str, error: str = "") -> str:
        """Keep a line the integration did not take; returns the row's id. attempts starts at 1:
        the write that just failed."""
        pid = "pm_" + uuid.uuid4().hex[:10]
        at = now_utc()
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(insert(pending_table).values(
                id=pid, scope=str(scope), line=str(line), attempts=1,
                last_error=str(error or "")[:500], created_at=at, tried_at=at))
        return pid

    def list_pending_memory(self, scope: str | None = None) -> list[dict]:
        """The waiting lines, oldest first; one scope's when `scope` is given."""
        t = pending_table
        q = select(t.c.id, t.c.scope, t.c.line, t.c.attempts, t.c.last_error, t.c.created_at,
                   t.c.tried_at)
        if scope is not None:
            q = q.where(t.c.scope == str(scope))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(t.c.created_at.asc().nulls_last(), t.c.id)).fetchall()
        return [dict(r._mapping) for r in rows]

    def retried_pending_memory(self, pid: str, error: str) -> None:
        """A retry failed again: count it and keep the reason."""
        t = pending_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == pid).values(
                attempts=t.c.attempts + 1, last_error=str(error or "")[:500], tried_at=now_utc()))

    def delete_pending_memory(self, pid: str) -> bool:
        """True when a row was removed (the integration took the line, or it is no longer needed)."""
        t = pending_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.id == pid).returning(t.c.id)).first()
        return gone is not None

    # ── integration connections, defaults and a project's own choice (TR-839, TR-1380) ──
    # Credentials live only at the factory: each integration the factory connects is one row of
    # integration_connections with its integration settings, secrets included. A slot has one
    # default (integration_choices points at it). A project picks one connected integration and
    # holds only its own non-secret, non-address fields. Secrets are stored as they come, in the
    # state database, exactly as connector secrets are (tares/connectors: redact_config,
    # restore_secrets); there is no new encryption. Every read hands back "" for a secret value
    # and says only whether one is set.

    @staticmethod
    def _integration_slot(slot: str, allowed=SLOTS) -> str:
        if slot not in allowed:
            raise ValueError(f"slot must be one of {', '.join(allowed)} (got {slot!r})")
        return slot

    @staticmethod
    def _secret_fields(slot: str, name: str) -> set | None:
        """The names of the integration's secret fields, from its `settings_schema`; None when
        the integration is not installed here, so the code cannot tell which values are secret."""
        from .integrations import registry
        cls = registry.get(slot, name)
        if cls is None:
            return None
        return {f.name for f in cls.settings_schema if f.kind == "secret"}

    @staticmethod
    def _kept_fields(slot: str, name: str) -> tuple:
        """The keys of an integration's settings Tares writes itself (its `kept_settings`, say the
        Linear sign-in the control plane hands over): a form never posts them, and a form save
        keeps them. Empty when the integration is not installed."""
        from .integrations import registry
        cls = registry.get(slot, name)
        return tuple(getattr(cls, "kept_settings", ()) or ()) if cls is not None else ()

    @classmethod
    def _redact_integration(cls, slot: str, name: str, values: dict) -> tuple[dict, dict]:
        """(values with each secret as "", {field: {"has_value": bool}}). An integration that is
        not installed has no schema, so every value is treated as secret. On an installed one, a
        stored key its `settings_schema` does not list (a field a later version dropped, or one
        written by hand) is treated as secret too: nothing reads it back that the schema did not
        declare as plain."""
        from .integrations import registry
        found = registry.get(slot, name)
        if found is None:
            names = set(values)
        else:
            names = ({f.name for f in found.settings_schema if f.kind == "secret"}
                     | (set(values) - {f.name for f in found.settings_schema}))
        out = {k: ("" if k in names else v) for k, v in values.items()}
        flags = {k: {"has_value": values.get(k) not in (None, "")} for k in sorted(names)}
        return out, flags

    @staticmethod
    def _merge_integration_settings(secret: set | None, new: dict | None,
                                    stored: dict | None) -> dict:
        """The settings to store: `new`, with each secret reconciled against `stored`, the row's
        own earlier values (and only when it is the same integration). `secret` is the
        integration's secret field names (`_secret_fields`, read before the write lock is taken),
        None when it is not installed. A secret left out or blank keeps the stored value, JSON null
        clears it, a non-empty value replaces it. An integration that is not installed treats
        every key as a secret, since a read hid all of them."""
        if new is None:
            new = {}
        if not isinstance(new, dict):
            raise ValueError("settings must be an object")
        new = dict(new)
        stored = stored or {}
        names = (set(stored) | set(new)) if secret is None else secret
        out = dict(new)
        for k in names:
            if k in new and new[k] is None:
                out.pop(k, None)                       # null: clear it
            elif new.get(k) in (None, ""):             # missing or blank: keep what was stored
                if stored.get(k) not in (None, ""):
                    out[k] = stored[k]
                else:
                    out.pop(k, None)
        return out

    @staticmethod
    def _load_settings(raw) -> dict:
        v = json.loads(raw) if isinstance(raw, str) else raw
        return v if isinstance(v, dict) else {}

    def _integration_view(self, slot: str, name: str, raw, at, by, **extra) -> dict:
        values, secrets = self._redact_integration(slot, name, self._load_settings(raw))
        return {**extra, "slot": slot, "name": name, "settings": values, "secrets": secrets,
                "updated_at": at, "updated_by": by}

    # the slots that keep exactly one connection: connecting another replaces the old one
    ONE_CONNECTION = ("memory", "monitoring", "runtime")

    def _default_name(self, conn, slot: str) -> str:
        """The name of the slot's default integration: the factory's pointer, else the built-in
        default. Read on `conn`."""
        from .integrations import resolve
        t = choices_table
        r = conn.execute(select(t.c.name).where(t.c.slot == slot)).first()
        return r[0] if r is not None else resolve.DEFAULTS[slot]

    def _integrations(self, slot: str) -> tuple[dict | None, list[dict]]:
        """(the slot's default row, its connection rows by name) from the request's `integrations`
        set: every slot's defaults and connections in one statement (TR-1828)."""
        rows = self._rows("integrations").where("slot", slot)
        return (next((r for r in rows if r["kind"] == "default"), None),
                [r for r in rows if r["kind"] == "connection"])

    def _default_read(self, slot: str) -> str:
        """_default_name for a read, from the request's `integrations` set. Not for use inside an
        open transaction."""
        from .integrations import resolve
        chosen, _ = self._integrations(slot)
        return chosen["name"] if chosen is not None else resolve.DEFAULTS[slot]

    def _connection_view(self, slot: str, name: str, raw, at, by, default: bool) -> dict:
        return {**self._integration_view(slot, name, raw, at, by), "default": default}

    def get_choice(self, slot: str) -> dict | None:
        """The factory's default for the slot, secrets redacted: {slot, name, settings, secrets,
        updated_at, updated_by, default}, the settings those of its connection; None when the slot
        has none chosen (it uses its built-in default)."""
        self._integration_slot(slot)
        # one statement for the default and its connection: they agree (TR-1828)
        r, conns = self._integrations(slot)
        if r is None:
            return None
        c = next((x for x in conns if x["name"] == r["name"]), None)
        if c is not None:
            return self._connection_view(slot, r["name"], reads.own(c["settings"]), c["updated_at"],
                                         c["updated_by"], True)
        return self._connection_view(slot, r["name"], {}, r["updated_at"], r["updated_by"], True)

    def get_connection(self, slot: str, name: str) -> dict | None:
        """One connection of the factory, secrets redacted: {slot, name, settings, secrets,
        updated_at, updated_by, default}; None when it is not connected (a row only: an
        integration with no integration settings has none)."""
        self._integration_slot(slot)
        from .integrations import resolve
        chosen, conns = self._integrations(slot)          # the row and the flag from one statement
        c = next((x for x in conns if x["name"] == name), None)
        if c is None:
            return None
        default = (chosen["name"] if chosen is not None else resolve.DEFAULTS[slot]) == name
        return self._connection_view(slot, name, reads.own(c["settings"]), c["updated_at"],
                                     c["updated_by"], default)

    def list_connections(self, slot: str) -> list[dict]:
        """The slot's connections, secrets redacted, by name, each with `default` true for the one
        the slot uses. Monitoring keeps its one in the tracing settings: it is listed when
        tracing is on."""
        self._integration_slot(slot)
        if slot == "monitoring":
            from . import station_telemetry as tracing
            from .integrations.builtin import monitoring_tares as mon
            cfg = tracing.resolve(self)
            if not cfg.active or cfg.provider not in tracing.PROVIDERS:
                return []
            return [self._connection_view(slot, cfg.provider, mon.stored(self, cfg.provider),
                                          None, None, True)]
        from .integrations import resolve
        # the rows and the default from one statement, so they are from one state
        chosen, conns = self._integrations(slot)
        default = chosen["name"] if chosen is not None else resolve.DEFAULTS[slot]
        return [self._connection_view(slot, r["name"], reads.own(r["settings"]), r["updated_at"],
                                      r["updated_by"], r["name"] == default)
                for r in sorted(conns, key=lambda r: r["name"])]

    @staticmethod
    def _has_row(conn, slot: str, name: str) -> bool:
        t = connections_table
        return conn.execute(select(t.c.name).where(t.c.slot == slot,
                                                   t.c.name == name)).first() is not None

    def _connected(self, conn, slot: str, name: str, takes_settings: bool) -> bool:
        """is_connected on `conn`, so a write can check it in the same step as the write.
        `takes_settings` is False for an installed integration whose settings_schema is empty. Read
        the registry before taking the lock."""
        return (not takes_settings or self._has_row(conn, slot, name)
                or self._default_name(conn, slot) == name)

    @staticmethod
    def _takes_settings(slot: str, name: str) -> bool:
        from .integrations import registry
        cls = registry.get(slot, name)       # before the lock: it loads the registry
        return cls is None or bool(cls.settings_schema)

    def is_connected(self, slot: str, name: str) -> bool:
        """The integration is connected: it has a connection row, or it takes no integration
        settings (nothing to connect), or it is the slot's default."""
        self._integration_slot(slot)
        if not self._takes_settings(slot, name):
            return True
        if any(r["name"] == name for r in self._integrations(slot)[1]):
            return True
        return self._default_read(slot) == name

    def set_choice(self, slot: str, name: str, settings: dict | None, by: str,
                   default: bool = True, kept: dict | None = None) -> dict:
        """Connect integration `name` for the slot with `settings` and, unless `default` is False,
        make it the slot's default. Returns its connection as get_connection does. Secrets are
        reconciled with this connection's own stored values (see _merge_integration_settings), so no
        secret travels between two integrations. memory, monitoring and runtime keep one connection:
        connecting another replaces the old one, and it is the default. The keys the integration
        writes itself (`_kept_fields`) are carried over from the stored row; `kept` changes them
        (None removes one)."""
        self._integration_slot(slot)
        name = str(name or "").strip()
        if not name:
            raise ValueError("an integration name is required")
        secret = self._secret_fields(slot, name)   # before the write lock: it loads the registry
        keep = self._kept_fields(slot, name)
        if slot == "monitoring" and name in MONITORING_NAMES:
            return self._set_monitoring(name, settings, secret, by)
        t = connections_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            cur = conn.execute(select(t.c.settings).where(t.c.slot == slot, t.c.name == name)).first()
            stored = self._load_settings(cur[0]) if cur is not None else {}
            merged = self._merge_integration_settings(secret, settings, stored)
            self._carry_kept(merged, keep, stored, kept)
            at = now_utc()
            ins = self.sessions_db.upsert(t).values(slot=slot, name=name, settings=merged,
                                                    updated_at=at, updated_by=by)
            conn.execute(ins.on_conflict_do_update(index_elements=["slot", "name"], set_={
                k: ins.excluded[k] for k in ("settings", "updated_at", "updated_by")}))
            one = slot in self.ONE_CONNECTION
            if one:
                conn.execute(delete(t).where(t.c.slot == slot, t.c.name != name))
            if default or one:
                self._point_default(conn, slot, name, at, by)
            is_default = self._default_name(conn, slot) == name
        return self._connection_view(slot, name, merged, at, by, is_default)

    @staticmethod
    def _carry_kept(merged: dict, keep: tuple, stored: dict, changes: dict | None) -> None:
        for k in keep:
            if changes and k in changes:
                if changes[k] is None:
                    merged.pop(k, None)
                else:
                    merged[k] = changes[k]
            elif k in stored:
                merged[k] = stored[k]
            else:
                merged.pop(k, None)

    def patch_connection(self, slot: str, name: str, changes, by: str = "tares",
                         create: bool = False, when=None) -> bool:
        """Change some keys of one connection's stored settings in one step, for what Tares writes
        itself (a token the control plane renews, a write Linear refused). `changes` is a dict, or a
        function of the stored settings that returns one (None: change nothing); a None value
        removes that key. `when(stored)` False changes nothing. A slot without the connection gets
        one only with `create`, and it does not become the default. True when it was written."""
        self._integration_slot(slot)
        t = connections_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            cur = conn.execute(select(t.c.settings).where(t.c.slot == slot, t.c.name == name)).first()
            if cur is None and not create:
                return False
            stored = self._load_settings(cur[0]) if cur is not None else {}
            if when is not None and not when(stored):
                return False
            got = changes(stored) if callable(changes) else changes
            if got is None:
                return False
            merged = dict(stored)
            for k, v in got.items():
                if v is None:
                    merged.pop(k, None)
                else:
                    merged[k] = v
            at = now_utc()
            ins = self.sessions_db.upsert(t).values(slot=slot, name=name, settings=merged,
                                                    updated_at=at, updated_by=by)
            conn.execute(ins.on_conflict_do_update(index_elements=["slot", "name"], set_={
                k: ins.excluded[k] for k in ("settings", "updated_at", "updated_by")}))
        return True

    def _point_default(self, conn, slot: str, name: str, at, by) -> None:
        """Make `name` the slot's default, in the transaction of `conn`."""
        ins = self.sessions_db.upsert(choices_table).values(slot=slot, name=name, settings={},
                                                            updated_at=at, updated_by=by)
        conn.execute(ins.on_conflict_do_update(index_elements=["slot"], set_={
            k: ins.excluded[k] for k in ("name", "settings", "updated_at", "updated_by")}))

    def set_default(self, slot: str, name: str, by: str) -> dict:
        """Make a connected integration the slot's default. Raises ValueError when it is not
        connected, and for monitoring, which keeps one connection in the tracing settings."""
        self._integration_slot(slot)
        name = str(name or "").strip()
        if not name:
            raise ValueError("an integration name is required")
        if slot == "monitoring":
            raise ValueError("monitoring keeps one connection: connect another integration to replace it")
        takes = self._takes_settings(slot, name)
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            # checked in the same step as the write: a connection deleted meanwhile cannot slip by
            if not self._connected(conn, slot, name, takes):
                raise ValueError(f"{name} is not connected: connect it in the factory's integrations first")
            self._point_default(conn, slot, name, now_utc(), by)
        return self.get_connection(slot, name) or self._connection_view(slot, name, {}, now_utc(), by, True)

    def delete_connection(self, slot: str, name: str) -> bool:
        """Remove a connection. False when there is none. Raises ValueError, naming what uses it,
        while it is the slot's default, a project uses it, or a guardrail pair uses it."""
        self._integration_slot(slot)
        t, picks, pt = connections_table, picks_table, pairs_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            if conn.execute(select(t.c.name).where(t.c.slot == slot, t.c.name == name)).first() is None:
                return False
            if self._default_name(conn, slot) == name:
                raise ValueError(f"{name} is the default for {slot}: make another connection the "
                                 "default first")
            if slot in PROJECT_SLOTS:
                used = conn.execute(select(picks.c.project_uid).where(
                    picks.c.slot == slot, picks.c.name == name)
                    .order_by(picks.c.project_uid)).scalars().all()
                if used:
                    raise ValueError(f"{name} is used by project {', '.join(used)} for {slot}: "
                                     "change what the project uses first")
            if slot == "guardrails":
                pairs = conn.execute(select(pt.c.id).where(pt.c.integration == name)).scalars().all()
                if pairs:
                    raise ValueError(f"{name} is used by guardrail pair {', '.join(sorted(pairs))}: "
                                     "remove the pair first")
            conn.execute(delete(t).where(t.c.slot == slot, t.c.name == name))
        return True

    def _set_monitoring(self, name: str, settings: dict | None, secret: set | None, by: str) -> dict:
        """Monitoring off, Rius and OTLP live in the tracing settings, the one storage the old
        /api/settings/tracing route also wrote (TR-866; the route went in TR-1810). A secret left blank keeps the stored one
        while the provider stays the same; another provider starts from nothing. Any choice row an
        earlier version kept for the slot is dropped, so the two never disagree."""
        from .integrations.builtin import monitoring_tares as mon
        merged = self._merge_integration_settings(secret, settings, mon.stored(self, name))
        mon.save(self, name, merged)
        t = choices_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.slot == "monitoring"))
        return self._connection_view("monitoring", name, merged, now_utc(), by, True)

    # ── a project's secrets (TR-775): sealed values; tares/project_secrets.py seals and opens them ──
    _secrets_gen = 0

    def _secrets_changed(self) -> None:
        FactoryStore._secrets_gen += 1

    def secrets_version(self) -> int:
        """A number that changes whenever a secret is set or removed (for a cache of the values)."""
        return FactoryStore._secrets_gen

    def secret_rows(self, uid: str) -> list[dict]:
        """The project's secrets by name, the sealed value included: never return it from a route."""
        t = secrets_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(t.c.project == uid).order_by(t.c.name)).fetchall()
        return [dict(r._mapping) for r in rows]

    def all_secret_rows(self) -> list[dict]:
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(secrets_table)).fetchall()
        return [dict(r._mapping) for r in rows]

    def set_secret(self, uid: str, name: str, sealed: str, by: str) -> None:
        ins = self.sessions_db.upsert(secrets_table).values(
            project=uid, name=name, value=sealed, set_by=by, set_at=now_utc(), used_by=None,
            used_at=None)
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(ins.on_conflict_do_update(index_elements=["project", "name"], set_={
                k: ins.excluded[k] for k in ("value", "set_by", "set_at")}))
        self._secrets_changed()

    def delete_secret(self, uid: str, name: str) -> bool:
        t = secrets_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.project == uid, t.c.name == name)
                                .returning(t.c.name)).fetchall()
        self._secrets_changed()
        return bool(gone)

    def secrets_used(self, uid: str, names: list[str], by: str) -> None:
        if not names:
            return
        at = now_utc()
        t = secrets_table
        with self._swrite, self.sessions_db.begin() as conn:
            for n in names:
                conn.execute(update(t).where(t.c.project == uid, t.c.name == n)
                             .values(used_by=by, used_at=at))

    # ── the project's required checks (TR-854) ────────────────────────────────
    @staticmethod
    def clean_commands(commands) -> list[str]:
        """The command strings of a list a person or a station gave: each trimmed, blanks and
        repeats dropped, in the order given. ValueError for anything but a list of strings."""
        if commands is None:
            return []
        if not isinstance(commands, (list, tuple)) or not all(isinstance(c, str) for c in commands):
            raise ValueError("commands is a list of command strings")
        out: list[str] = []
        for c in commands:
            c = " ".join(c.split())
            if c and c not in out:
                out.append(c)
        return out

    def get_required_checks(self, uid: str) -> list[str]:
        """The commands the project requires recorded as passing; [] when it has none."""
        r = self._rows("required_checks").one("project", uid)
        v = r["commands"] if r is not None else None
        return [c for c in v if isinstance(c, str)] if isinstance(v, list) else []

    def set_required_checks(self, uid: str, commands, by: str) -> list[str]:
        """Replace the project's required checks with `commands` (cleaned as clean_commands);
        an empty list is "no required checks". Returns what was saved."""
        saved = self.clean_commands(commands)
        ins = self.sessions_db.upsert(required_table).values(
            project=uid, commands=saved, updated_at=now_utc(), updated_by=by)
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(ins.on_conflict_do_update(index_elements=["project"], set_={
                k: ins.excluded[k] for k in ("commands", "updated_at", "updated_by")}))
        return saved

    # ── pull requests (TR-1833) ───────────────────────────────────────────────
    # One row per pull request (tables.pull_requests). The facts GitHub gives (branch, base, head,
    # state, draft) come from three places: a ticket's `pr` snapshot when it is written, GitHub's
    # pull_request deliveries and the merge queue's own reads. Each carries when it was true, and a
    # row takes facts only as new as its `synced_at`, so a late delivery or an older read never
    # undoes a newer one. Facts with no time (a link written by hand) are taken, and leave
    # `synced_at` as it was.
    PR_FACTS = ("branch", "base", "head", "state", "draft", "url") + PR_CARD
    REVIEW_OF = {"pass": "approved", "changes": "changes", "block": "changes"}

    @staticmethod
    def pr_facts(pr: dict | None) -> dict:
        """The row's GitHub columns a ticket's `pr` snapshot holds, only those it has a value for.
        state: merged when it merged, closed or open when GitHub said so."""
        pr = pr if isinstance(pr, dict) else {}
        out = {c: str(pr[c]) for c in ("branch", "base", "head", "url") if pr.get(c)}
        if pr.get("merged"):
            out["state"] = "merged"
        elif pr.get("state") in ("open", "closed"):
            out["state"] = pr["state"]
        if pr.get("draft") is not None:
            out["draft"] = bool(pr["draft"])
        out.update(card_facts(pr))       # what a card shows (TR-1838)
        return out

    @staticmethod
    def _pr_time(v):
        """A snapshot's `checked_at` (ISO text or a datetime) as an aware datetime, else None."""
        from datetime import datetime, timezone
        if isinstance(v, datetime):
            return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        try:
            got = datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
        except ValueError:
            return None
        return got if got is None or got.tzinfo else got.replace(tzinfo=timezone.utc)

    @classmethod
    def _pr_fact_time(cls, pr: dict):
        """When a snapshot's facts were true, on GitHub's clock: its `updated_at` (whole seconds, the
        time a delivery carries too), else when Tares read it (`checked_at`, the cell's clock), for a
        snapshot from before `updated_at` was kept."""
        return cls._pr_time(pr.get("updated_at")) or cls._pr_time(pr.get("checked_at"))

    def _pr_write(self, conn, repo: str, number: int, link: dict, facts: dict, at,
                  create: bool = True, relink: dict | None = None) -> bool:
        """Write one pull request's row in the caller's transaction, in one statement: `link`
        (repo_name, project, ticket: a value or a subquery) always, `facts` when `at` is not older
        than the row's `synced_at` (or `at` is None, which leaves `synced_at` as it was). A row is
        made when there is none and `create` (a new one is open until a fact says otherwise).
        `relink`, when given, is what an existing row's link columns take instead of `link`.
        Returns whether a row was written."""
        p = prs_table
        now = now_utc()
        if "state" in facts:              # GitHub said the state: the ticket's stage no longer does
            facts = {**facts, "state_seen": True}
        values = {**(link if relink is None else relink), "updated_at": now}
        if link.get("ticket"):
            values["linked_at"] = now if relink is None else case(
                (relink["ticket"] == p.c.ticket, p.c.linked_at), else_=now)
        newer = None if at is None else or_(p.c.synced_at.is_(None), p.c.synced_at <= literal(at, UTCDateTime()))
        for k, v in facts.items():
            values[k] = v if newer is None else case((newer, literal(v, p.c[k].type)), else_=p.c[k])
        if facts and newer is not None:
            values["synced_at"] = case((newer, literal(at, UTCDateTime())), else_=p.c.synced_at)
        if not create:
            res = conn.execute(update(p).where(p.c.repo == repo, p.c.number == number).values(values))
            return bool(res.rowcount)
        first = {**link, **facts, "repo": repo, "number": number, "state": facts.get("state", "open"),
                 "updated_at": now, "synced_at": at if facts else None,
                 **({"linked_at": now} if link.get("ticket") else {})}
        ins = self.sessions_db.upsert(p).values(first)
        conn.execute(ins.on_conflict_do_update(index_elements=["repo", "number"], set_=values))
        return True

    def _pr_from_ticket(self, conn, tid: str, pr) -> None:
        """A ticket's `pr` was written (store.update_ticket, in its transaction): the pull request's
        row names the ticket and its project, and takes the snapshot's facts, in one statement. A
        snapshot whose read failed (`error`) holds the last facts, not fresh ones: only the link is
        written."""
        repo, number, name = pr_key(pr)
        if repo is None or number is None:
            return
        t, p = tickets_table, prs_table
        project = select(t.c.project).where(t.c.id == tid).scalar_subquery()
        # the read the snapshot is of (TR-1838): when, and why it failed; NULL for a link not read
        read = {"read_at": self._pr_time(pr.get("checked_at")),
                "read_error": str(pr["error"]) if pr.get("error") else None}
        link = {"repo_name": name, "project": project, "ticket": tid, **read}
        # the link stays on the ticket that holds it while that one is still in the work and still
        # links this pull request (ticket_for_pr's rule): a finished ticket's re-read never takes it
        cur = t.alias("held")
        # the existing row by its table's name: an upsert's SET does not correlate a subquery with
        # the row it updates, so `p.c.ticket` there would read every row of the table (TR-1838)
        row = {c: literal_column(f"pull_requests.{c}") for c in ("ticket", "repo", "number")}
        holds = (select(cur.c.id).where(
            cur.c.id == row["ticket"], cur.c.id != tid, cur.c.pr_repo == row["repo"],
            cur.c.pr_number == row["number"],
            or_(cur.c.stage.is_(None), cur.c.stage.not_in(("merged", "shipped"))),
            or_(cur.c.status.is_(None), cur.c.status.not_in(("done", "canceled"))))
            .exists())
        # the ticket's standing review round, in the same statement (TR-1838); a row another ticket
        # holds keeps that one's
        rnd = self._standing_round(tid)
        # and when the ticket last moved to review (TR-1849): a pull request linked to a ticket
        # already in review waits from that move, as the Reviews page shows it
        rnd["in_review_since"] = self._entered_review(tid)
        link.update(rnd)
        relink = {"repo_name": link["repo_name"], "ticket": case((holds, p.c.ticket), else_=tid),
                  "project": case((holds, p.c.project), else_=project), **read,
                  **{k: case((holds, p.c[k]), else_=v) for k, v in rnd.items()}}
        facts = {} if pr.get("error") else self.pr_facts(pr)
        if facts and pr.get("ci"):        # CI on the head the snapshot read it on
            facts.update(ci=str(pr["ci"]), ci_head=str(pr.get("head") or "") or None, ci_at=now_utc())
        self._pr_write(conn, repo, number, link, facts, self._pr_fact_time(pr), relink=relink)

    @staticmethod
    def _standing_round(ticket) -> dict:
        """The columns of a ticket's standing review round (factory.standing_round) as scalar
        subqueries on `ticket` (a value or a column), for a write to take in its own statement: the
        newest round, except a merge queue pass over a reviewer whose last verdict is not a pass."""
        from .factory import MERGE_QUEUE, OUTSIDE_PASS
        r = reviews_table

        def newest(col, *where):
            return (select(col).where(r.c.ticket == ticket, *where)
                    .order_by(r.c.round.desc().nulls_first(), r.c.id.desc()).limit(1).scalar_subquery())
        mine = or_(r.c.by_station.is_(None), r.c.by_station != MERGE_QUEUE)
        own = and_(newest(r.c.by_station) == MERGE_QUEUE,
                   newest(r.c.verdict, mine).not_in(("pass", OUTSIDE_PASS)))
        return {k: case((own, newest(c, mine)), else_=newest(c))
                for k, c in (("review_round", r.c.round), ("review_round_verdict", r.c.verdict),
                             ("review_round_head", r.c.head), ("review_round_gate", r.c.gate),
                             ("review_round_withdrawn", r.c.withdrawn_at))}

    @staticmethod
    def _entered_review(ticket):
        """When `ticket` (a value) last moved to review by its history, as a scalar subquery for a
        write to take in its own statement (TR-1849): what entered_stage(.., "review") says."""
        h = history_table
        return (select(func.max(h.c.changed_at)).where(
            h.c.ticket == ticket, h.c.field == "stage", h.c.value == "review").scalar_subquery())

    def _pr_round(self, conn, tid: str) -> None:
        """A review round was recorded (add_review, in its transaction): the rows that name the
        ticket hold its standing round, the card's "round 2: passed" (TR-1838)."""
        p = prs_table
        conn.execute(update(p).where(p.c.ticket == tid).values(self._standing_round(tid)))

    def pull_request(self, repo: str, number: int) -> dict | None:
        """The row of `repo`#`number` (any case of the repo), or None."""
        key, n = pr_columns({"repo": repo, "number": number})
        if key is None or n is None:
            return None
        with self.sessions_db.read() as conn:
            r = conn.execute(select(prs_table).where(
                prs_table.c.repo == key, prs_table.c.number == n)).first()
        return reads.own(dict(r._mapping)) if r is not None else None

    def project_pull_requests(self, uid: str) -> list[dict]:
        """The pull requests of the project's tickets (rows that name a ticket), by repo and
        number: what the project page counts and shows the newest of (TR-1838)."""
        known: dict = {}
        return [self._pr_out(r, known) for r in self._rows("pull_requests", reads.PROJECT(uid)).where("project", uid)]

    def project_pull_request_cards(self, uid: str) -> list[dict]:
        """The same rows, each with its ticket's `ticket_identifier`, `ticket_number`,
        `ticket_title`, `ticket_stage` and `ticket_pr`, in one statement that reads only those
        tickets: the project's Pull requests tab (TR-1838)."""
        known: dict = {}
        return [self._pr_out(r, known)
                for r in self._rows("pull_request_cards", reads.PROJECT(uid)).where("project", uid)]

    def pull_request_seen(self, repo: str, number: int, at=None, create: bool = False,
                          **cols) -> bool:
        """Write what was learned of a pull request: GitHub facts (PR_FACTS) as of `at`, and the
        review verdict (`review` on `review_head`) or the CI state (`ci` on `ci_head`), each stamped
        now. Only an existing row is written unless `create`. Returns whether a row was written."""
        key, n = pr_columns({"repo": repo, "number": number})
        if key is None or n is None:
            return False
        facts = {k: v for k, v in cols.items() if k in self.PR_FACTS and v is not None}
        link = {}
        now = now_utc()
        if "review" in cols:
            link.update(review=cols["review"], review_head=cols.get("review_head"), review_at=now)
        if "ci" in cols:
            link.update(ci=cols["ci"], ci_head=cols.get("ci_head"), ci_at=now)
        unknown = set(cols) - set(self.PR_FACTS) - {"review", "review_head", "ci", "ci_head"}
        if unknown:
            raise ValueError(f"no pull request column {sorted(unknown)}")
        with self._swrite, self.sessions_db.begin() as conn:
            return self._pr_write(conn, key, n, link, facts, at, create=create)

    def pull_requests_seen(self, seen: list[dict]) -> int:
        """GitHub's pull_request deliveries ({repo, number, at, and the PR_FACTS it gave}): each
        existing row takes the facts unless it holds newer ones. A pull request with no row (no
        ticket links it yet) is left: the link makes its row. Returns the rows written."""
        k = 0
        with self._swrite, self.sessions_db.begin() as conn:
            for e in seen:
                key, n = pr_columns({"repo": e.get("repo"), "number": e.get("number")})
                if key is None or n is None:
                    continue
                facts = {c: e[c] for c in self.PR_FACTS if e.get(c) is not None}
                k += self._pr_write(conn, key, n, {}, facts, e.get("at"), create=False)
        return k

    def _pr_review(self, conn, ticket: str, verdict: str, head: str, at) -> None:
        """A review round was recorded (add_review, in its transaction): the ticket's pull request
        row holds the verdict on that head."""
        t = tickets_table
        got = conn.execute(select(t.c.pr_repo, t.c.pr_number).where(t.c.id == ticket)).first()
        if got is None or got[0] is None or got[1] is None:
            return
        p = prs_table
        conn.execute(update(p).where(p.c.repo == got[0], p.c.number == got[1]).values(
            review=self.REVIEW_OF.get(str(verdict or ""), "none"), review_head=head or None,
            review_at=at, updated_at=now_utc()))

    def review_pull_requests(self, project: str | None = None) -> list[dict]:
        """The pull requests in review, for the Reviews page (TR-1849), in one statement: each
        `pull_requests` row whose ticket is in review (factory.state_of's rule: stage review, status
        not done or canceled), with only that ticket's columns the page shows (`t_` before each:
        id, identifier, number, title, holder, repo, milestone, pr, assignee_person_id, updated_at)
        and how many tickets of its milestone are still open (`milestone_open`: status not done or
        canceled, the ticket itself among them). No other ticket row and no ticket history is read:
        the wait is the row's own `in_review_since`. `project` keeps one project's. A row whose
        ticket links another pull request now is the reader's to leave out (its `t_pr`). In the
        order of the projects' ids and then their ticket lists."""
        p, t = prs_table, tickets_table
        mt = tickets_table.alias("milestone_tickets")
        shut = ("done", "canceled")
        open_in = (select(func.count()).select_from(mt).where(
            mt.c.milestone == t.c.milestone, mt.c.project == t.c.project,
            or_(mt.c.status.is_(None), mt.c.status.not_in(shut))).scalar_subquery())
        cols = ("id", "identifier", "number", "title", "holder", "repo", "milestone", "pr",
                "assignee_person_id", "updated_at")
        q = (select(p, *[t.c[c].label(f"t_{c}") for c in cols], open_in.label("milestone_open"))
             .join(t, t.c.id == p.c.ticket)
             .where(t.c.stage == "review", or_(t.c.status.is_(None), t.c.status.not_in(shut))))
        if project:
            q = q.where(p.c.project == project)
        q = q.order_by(p.c.project, t.c.position.nulls_last(), t.c.created_at.nulls_last(),
                       t.c.number.nulls_last(), t.c.id, p.c.repo, p.c.number)
        with self.sessions_db.read() as conn:
            rows = [dict(r._mapping) for r in conn.execute(q)]
        known: dict = {}
        return [self._pr_out(r, known) for r in rows]

    def pull_requests_to_enter(self, projects: list[str]) -> list[dict]:
        """The merge queue's entry step (TR-1833), in one statement: for each ticket of these
        projects in review, its pull request when that is open and the ticket has no open queue
        row. The ticket comes from the tickets' own link (pr_repo, pr_number), not from the row's
        `ticket`, so a pull request two tickets link enters for the one in review whichever wrote
        it last. In the projects' order of `projects`, then the ticket list's order. Each row carries
        `project_uid` and `ticket` as the queue names them. Finished tickets are never read: the
        filter is on the stage, and their pull requests are merged or closed."""
        if not projects:
            return []
        p, t, q = prs_table, tickets_table, queue_table
        mine = (select(p, t.c.id.label("t_id"), t.c.project.label("t_project"),
                       t.c.position.label("t_position"), t.c.created_at.label("t_created"),
                       t.c.number.label("t_number"))
                .join(t, and_(t.c.pr_repo == p.c.repo, t.c.pr_number == p.c.number))
                .where(t.c.project.in_(list(projects)), t.c.stage == "review", p.c.state == "open",
                       ~select(q.c.id).where(q.c.ticket == t.c.id,
                                             q.c.state.in_(self.MERGE_OPEN)).exists())
                .order_by(t.c.project, t.c.position.nulls_last(), t.c.created_at.nulls_last(),
                          t.c.number.nulls_last(), t.c.id))
        with self.sessions_db.read() as conn:
            rows = [reads.own(dict(r._mapping)) for r in conn.execute(mine)]
        for r in rows:
            r["ticket"], r["project"] = r.pop("t_id"), r.pop("t_project")
            for k in ("t_position", "t_created", "t_number"):
                r.pop(k, None)
            r["project_uid"] = r["project"]
        where = {uid: i for i, uid in enumerate(projects)}
        rows.sort(key=lambda r: where.get(r["project"], len(where)))     # stable: list order kept
        return rows

    # ── the background pull request sync (TR-1848) ────────────────────────────
    # What the sync reads to choose its projects and, for each, the pull requests it refreshes and
    # the tickets it links by branch: small statements on the pull request table and the tickets'
    # stage and link columns, never every ticket of a project. A finished ticket is one whose stage
    # is merged or shipped or whose status is done or canceled (factory.state_of).
    IN_THE_WORK = ("doing", "review", "changes", "blocked")

    @staticmethod
    def _unfinished(t):
        return and_(or_(t.c.stage.is_(None), t.c.stage.not_in(("merged", "shipped"))),
                    or_(t.c.status.is_(None), t.c.status.not_in(("done", "canceled"))))

    @staticmethod
    def _pr_newer_than_read(p):
        """GitHub said something of the pull request (a delivery, the merge queue's read) after the
        ticket's last read of it: the ticket's own `pr` does not show it yet."""
        return and_(p.c.synced_at.is_not(None), or_(p.c.read_at.is_(None), p.c.synced_at > p.c.read_at))

    def _no_pr(self, t):
        """A ticket with no pull request linked at all (no `pr`, not even a link by URL)."""
        return and_(t.c.pr_repo.is_(None), or_(t.c.pr.is_(None), type_coerce(t.c.pr, Text) == "{}"))

    def pr_sync_projects(self) -> list[str]:
        """The factory projects the sync refreshes, oldest first, in one statement that answers
        project ids only:
         - a ticket not finished links a pull request that is open, or that GitHub said more of
           since the ticket's last read (merged or closed outside Tares, seen by a delivery), or
           that has no row yet;
         - a ticket in the work has no pull request linked and the project has a pull request repo
           (the sync looks for its `factory/<ref>` branch).
        A finished project drops out by itself: its pull requests are merged or closed and read,
        and nothing of it is in the work."""
        from .session_store.tables import projects as projects_t
        pj, t, p = projects_t, tickets_table, prs_table
        t2 = tickets_table.alias("with_pr")
        linked = (select(literal(1)).select_from(t.outerjoin(p, and_(
            p.c.repo == t.c.pr_repo, p.c.number == t.c.pr_number)))
            .where(t.c.project == pj.c.id, t.c.pr_repo.is_not(None), self._unfinished(t),
                   or_(p.c.repo.is_(None), p.c.state == "open", self._pr_newer_than_read(p)))
            .exists())
        to_link = and_(
            select(literal(1)).where(t.c.project == pj.c.id, t.c.stage.in_(self.IN_THE_WORK),
                                     self._no_pr(t)).exists(),
            select(literal(1)).where(t2.c.project == pj.c.id, t2.c.pr_repo.is_not(None)).exists())
        q = (select(pj.c.id).where(pj.c.kind == "software_factory", or_(linked, to_link))
             .order_by(pj.c.created_at, pj.c.id))
        with self.sessions_db.read() as conn:
            return list(conn.execute(q).scalars())

    def tickets_to_link(self, uid: str) -> list[dict]:
        """The project's tickets in the work with no pull request linked: the ones the sync looks
        for a `factory/<ref>` branch for. In the list's order."""
        t = tickets_table
        with self.sessions_db.read() as conn:
            return [self._ticket_row(r) for r in conn.execute(
                select(t).where(t.c.project == uid, t.c.stage.in_(self.IN_THE_WORK), self._no_pr(t))
                .order_by(*self._ticket_order()))]

    def project_pr_repos(self, uid: str) -> set[str]:
        """The repos, as the tickets name them, of the project's pull requests: where the sync
        looks for a ticket's branch."""
        p = prs_table
        with self.sessions_db.read() as conn:
            return {r for r in conn.execute(select(p.c.repo_name).distinct().where(
                p.c.project == uid, p.c.repo_name.is_not(None))).scalars() if r}

    def tickets_to_refresh(self, uid: str) -> list[dict]:
        """The project's tickets whose pull request the sync reads again, as list_tickets gives
        them, in one statement: each ticket not finished that links one; and a finished ticket's
        whose pull request is still open, merged with its size never read, or said more of on
        GitHub since the ticket's last read. A finished ticket whose pull request is merged or
        closed, and read, is not looked at. In the list's order."""
        t, p = tickets_table, prs_table
        q = (select(t).select_from(t.outerjoin(p, and_(p.c.repo == t.c.pr_repo,
                                                        p.c.number == t.c.pr_number)))
             .where(t.c.project == uid, t.c.pr_repo.is_not(None),
                    or_(self._unfinished(t), p.c.state == "open",
                        and_(p.c.state == "merged", p.c.changed_files.is_(None)),
                        self._pr_newer_than_read(p)))
             .order_by(*self._ticket_order()))
        with self.sessions_db.read() as conn:
            return [self._ticket_row(r) for r in conn.execute(q)]

    def tickets_by_ids(self, ids, always: bool = False) -> list[dict]:
        """The tickets with these ids, as list_tickets gives them, in one statement (none: none).
        `always` runs the statement for no id too, so a caller makes the same statements whatever
        it was given (the crew's work list, TR-1847)."""
        want = sorted({x for x in ids if x})
        if not want and not always:
            return []
        want = want or [""]
        t = tickets_table
        with self.sessions_db.read() as conn:
            return [self._ticket_row(r) for r in conn.execute(
                select(t).where(t.c.id.in_(want)).order_by(*self._ticket_order()))]

    # ── merge queue (TR-856) ──────────────────────────────────────────────────
    MERGE_METHODS = ("squash", "merge", "rebase")
    MERGE_OPEN = ("queued", "waiting_ci", "waiting_approval", "merging", "blocked")
    _MQ_FIELDS = ("repo", "base", "pr", "head", "ticket", "project_uid", "state", "reason",
                  "desk_item", "approved_head", "before_files", "unknown_ticks")

    @staticmethod
    def _mq_row(r) -> dict:
        return {**reads.own(dict(r._mapping)), "unknown_ticks": r.unknown_ticks or 0}

    @staticmethod
    def _mq_order():
        t = queue_table
        return (t.c.entered_at.asc().nulls_last(), t.c.id)

    def _mq_rows(self, *where) -> list[dict]:
        """The rows that match, oldest entry first."""
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(queue_table).where(*where).order_by(*self._mq_order())).fetchall()
        return [self._mq_row(r) for r in rows]

    def merge_queue_add(self, repo: str, base: str, pr: int, head: str, ticket: str | None,
                        project_uid: str | None, state: str = "queued",
                        reason: str | None = None) -> dict:
        mid = "mq_" + uuid.uuid4().hex[:10]
        now = now_utc()
        t = queue_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_merge_queue")
            # one open row per pull request: two ticks that both saw it ready add it once
            have = conn.execute(select(t).where(
                t.c.repo == repo, t.c.pr == pr, t.c.state.in_(self.MERGE_OPEN))).first()
            if have is not None:
                return self._mq_row(have)
            conn.execute(insert(t).values(
                id=mid, repo=repo, base=base, pr=pr, head=head, ticket=ticket,
                project_uid=project_uid, state=state, reason=reason, desk_item=None,
                approved_head=None, entered_at=now, updated_at=now, before_files=None,
                unknown_ticks=0))
        return self.merge_queue_get(mid)

    def merge_queue_get(self, mid: str) -> dict | None:
        hit = self._rows("open_merges").one("id", mid)
        if hit is not None:                     # an open row, from the request's set
            return self._mq_row(reads.Row(hit))
        t = queue_table
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(t.c.id == mid)).first()
        return self._mq_row(r) if r is not None else None

    def merge_queue_list(self, repo: str, base: str) -> list[dict]:
        """The rows of one (repo, base), oldest entry first (the queue's own order is the
        caller's)."""
        t = queue_table
        return self._mq_rows(t.c.repo == repo, t.c.base == base)

    # ── the waits for an outside review tool (TR-1973, tares/review_wait.py) ──
    def review_wait(self, tid: str) -> dict | None:
        return next(iter(self._waits(waits_table.c.ticket == tid)), None)

    def review_waits(self, project: str | None = None) -> list[dict]:
        """The waits that are on, `project`'s or every project's, the longest first."""
        t = waits_table
        return self._waits(t.c.ended_at.is_(None), *([t.c.project_uid == project] if project else []))

    def _waits(self, *cond) -> list[dict]:
        t = waits_table
        with self.sessions_db.read() as conn:
            return [dict(r) for r in conn.execute(
                select(t).where(*cond).order_by(t.c.started_at, t.c.ticket)).mappings()]

    def review_wait_put(self, row: dict) -> None:
        """The ticket's wait is `row`, every column of it."""
        t = waits_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.ticket == row["ticket"]))
            conn.execute(insert(t).values(**row))

    def review_wait_ask(self, tid: str, did: str, at, question: str, context: str,
                        recommendation: str) -> None:
        """The ticket's wait asks with its commit's item `did`: open with these words, also when an
        earlier wait's end withdrew it. An answered one stays as it is."""
        t, d = waits_table, desk_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.ticket == tid, t.c.asked_at.is_(None)).values(asked_at=at))
            conn.execute(update(d).where(d.c.id == did, d.c.state.in_(("open", "withdrawn"))).values(
                question=question, context=context, recommendation=recommendation, state="open", reason=None,
                closed_at=None))

    def review_wait_end(self, tid: str, reason: str, at) -> None:
        """The ticket's wait is over: its row says when and its open item is withdrawn, in one write.
        `asked_at` goes with an item withdrawn here, so a later wait on the commit may ask again; it
        stays when a person had closed the item."""
        t, d = waits_table, desk_table
        with self._swrite, self.sessions_db.begin() as conn:
            did = conn.execute(select(t.c.desk_item).where(t.c.ticket == tid, t.c.ended_at.is_(None))).scalar()
            conn.execute(update(t).where(t.c.ticket == tid, t.c.ended_at.is_(None)).values(ended_at=at))
            if did:
                gone = conn.execute(update(d).where(d.c.id == did, d.c.state == "open").values(
                    state="withdrawn", reason=reason, closed_at=at)).rowcount
                if gone:
                    conn.execute(update(t).where(t.c.ticket == tid).values(asked_at=None))

    # ── the fresh review an outside tool is asked for, once per commit (TR-1977, tares/review_request.py) ──
    @staticmethod
    def _request_of(gate: str, repo: str, pr: int, head: str):
        t = requests_table
        return and_(t.c.gate == gate, t.c.repo == repo, t.c.pr == pr, t.c.head == head)

    def review_request(self, gate: str, repo: str, pr: int, head: str) -> dict | None:
        with self.sessions_db.read() as conn:
            r = conn.execute(select(requests_table).where(self._request_of(gate, repo, pr, head))).mappings().first()
            return dict(r) if r else None

    def review_requests_of(self, gate: str, repo: str, pr: int) -> list[dict]:
        """The rows of the pull request, one per commit."""
        t = requests_table
        with self.sessions_db.read() as conn:
            return [dict(r) for r in conn.execute(select(t).where(
                t.c.gate == gate, t.c.repo == repo, t.c.pr == pr)).mappings()]

    def review_request_claim(self, gate: str, repo: str, pr: int, head: str, at, before, most: int, code: str) -> str:
        """Take the next try to ask for this commit's review and give the code its request carries: `code`
        for the first try, the same one for every later. "" when it was asked for already, `most` tries were
        made, or a try since `before` for any commit of the pull request may still be on its way. One caller
        gets each try: the row is written before anything is sent, also between two daemons on one database."""
        t = requests_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, f"review_request:{gate}:{repo}:{pr}")
            rows = {r["head"]: r for r in conn.execute(select(t).where(
                t.c.gate == gate, t.c.repo == repo, t.c.pr == pr)).mappings()}
            own = rows.pop(head, None)
            if any(r["asked_at"] is None and r["said"] != "" and r["tried_at"] > before for r in rows.values()):
                return ""
            if own is None:
                conn.execute(insert(t).values(gate=gate, repo=repo, pr=pr, head=head, tries=1, tried_at=at, code=code))
                return code
            if own["asked_at"] or own["tried_at"] > before or own["tries"] >= most:
                return ""
            conn.execute(update(t).where(self._request_of(gate, repo, pr, head)).values(
                tries=t.c.tries + 1, tried_at=at, said=None))
            return own["code"]

    def review_request_end(self, gate: str, repo: str, pr: int, head: str, asked_at=None, url: str = "",
                           said: str = "") -> None:
        """How the try went: on the pull request since `asked_at`, or `said` why not. With neither there was
        nothing to send, and it does not count as a try."""
        t = requests_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(self._request_of(gate, repo, pr, head)).values(
                asked_at=asked_at, url=url, said=said, tries=t.c.tries - (0 if asked_at or said else 1)))

    def merge_queue_open(self) -> list[dict]:
        """Every row that is not finished: queued, waiting_ci, waiting_approval, merging, blocked."""
        return [self._mq_row(reads.Row(r)) for r in self._rows("open_merges")]

    def merge_queue_waiting(self, project: str | None = None) -> list[dict]:
        """The rows waiting for a person's yes (L3-review, `waiting_approval`), in the queue's order
        (TR-1832): `project`'s alone, read for it (a project's page), else every project's, from
        the open rows the request reads anyway (merge_queue_open)."""
        if not project:
            return [r for r in self.merge_queue_open() if r["state"] == "waiting_approval"]
        return [self._mq_row(reads.Row(r)) for r in self._rows("waiting_merges_of", reads.PROJECT(project))]

    def merge_queue_sent_back(self) -> list[dict]:
        """Every row that was sent back to its builder (or ended with the ticket's review)."""
        return self._mq_rows(queue_table.c.state == "sent_back")

    def merge_queue_last_merged(self, repo: str, base: str, not_pr: int | None = None) -> dict | None:
        """The row of the pull request merged most recently into (repo, base), or None. `not_pr`
        leaves one pull request out."""
        t = queue_table
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(
                t.c.repo == repo, t.c.base == base, t.c.state == "merged")
                .order_by(t.c.updated_at.desc().nulls_last(), t.c.id.desc())).fetchall()
        for r in rows:
            if not_pr is None or r.pr != not_pr:
                return self._mq_row(r)
        return None

    def merge_queue_merged(self, project_uids: list[str], since: datetime | None = None,
                           until: datetime | None = None) -> list[dict]:
        """The merged rows of these projects, newest last write first (TR-1672). With `since` and
        `until`, those last written from `since` up to, and not including, `until` (TR-1867). No
        project, no rows."""
        if not project_uids:
            return []
        t = queue_table
        when = [] if since is None else [t.c.updated_at >= since]
        when += [] if until is None else [t.c.updated_at < until]
        with self.sessions_db.read() as conn:
            rows = conn.execute(select(t).where(
                t.c.state == "merged", t.c.project_uid.in_(list(project_uids)), *when)
                .order_by(t.c.updated_at.desc().nulls_last(), t.c.id)).fetchall()
        return [self._mq_row(r) for r in rows]

    def merge_approvers(self, person_ids: list[str]) -> dict:
        """{id: {id, name}} of the people who approved merges (TR-1672), one read for all of them."""
        return self._person_refs(person_ids)

    def merge_queue_update(self, mid: str, **fields) -> None:
        bad = [k for k in fields if k not in self._MQ_FIELDS]
        if bad:
            raise ValueError(f"not a merge queue field: {', '.join(bad)}")
        if not fields:
            return
        t = queue_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(update(t).where(t.c.id == mid).values(**fields, updated_at=now_utc()))

    def merge_queue_delete(self, mid: str) -> None:
        t = queue_table
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.id == mid))

    def merge_queue_claim(self, mid: str, approved_only: bool = False) -> bool:
        """Take the row for merging: it becomes `merging` only when it is `queued` and no other
        row of its (repo, base) is `merging` (one merge at a time across the cell). With
        `approved_only` (autonomy L3-review) the row also needs approved_head == head. One
        write-locked step, so two ticks cannot both take it."""
        t = queue_table
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_merge_queue")
            r = conn.execute(select(t.c.repo, t.c.base, t.c.state, t.c.head, t.c.approved_head)
                             .where(t.c.id == mid)).first()
            if r is None or r.state != "queued":
                return False
            if approved_only and (not r.approved_head or r.approved_head != r.head):
                return False
            busy = conn.execute(select(t.c.id).where(
                t.c.repo == r.repo, t.c.base == r.base, t.c.state == "merging", t.c.id != mid)).first()
            if busy is not None:
                return False
            conn.execute(update(t).where(t.c.id == mid).values(state="merging", updated_at=now_utc()))
        return True

    def get_merge_method(self, uid: str) -> str:
        """squash, merge or rebase; squash when the project never chose."""
        r = self._rows("merge_methods").one("project", uid)
        return r["method"] if r is not None and r["method"] in self.MERGE_METHODS else "squash"

    def set_merge_method(self, uid: str, method: str, by: str) -> str:
        method = (method or "").strip().lower()
        if method not in self.MERGE_METHODS:
            raise ValueError("merge_method is squash, merge or rebase")
        ins = self.sessions_db.upsert(method_table).values(
            project=uid, method=method, updated_at=now_utc(), updated_by=by)
        with self._swrite, self.sessions_db.begin() as conn:
            conn.execute(ins.on_conflict_do_update(index_elements=["project"], set_={
                k: ins.excluded[k] for k in ("method", "updated_at", "updated_by")}))
        return method

    def get_project_choice(self, uid: str, slot: str) -> dict | None:
        """The project's own choice for the slot, as get_choice; None when it has none. Its settings
        are the project's own fields only. It never falls back to the factory's default: that is
        the caller's rule."""
        self._integration_slot(slot, PROJECT_SLOTS)
        r = self._project_pick(uid, slot)
        if r is None:
            return None
        return self._integration_view(slot, r["name"], reads.own(r["settings"]), r["updated_at"],
                                      r["updated_by"], project_uid=uid)

    def _project_pick(self, uid: str, slot: str) -> dict | None:
        return next((r for r in self._rows("project_integrations").where("project_uid", uid)
                     if r["slot"] == slot), None)

    def projects_with_choice(self, slot: str, uids: list[str]) -> set[str]:
        """The projects among `uids` that hold their own choice for the slot, in one query per 500
        projects."""
        return set(self.project_choice_names(slot, uids))

    def project_choice_names(self, slot: str, uids: list[str]) -> dict[str, str]:
        """{project uid: name of its own choice} for the projects among `uids` that hold one for the
        slot, in one query per 500 projects. It is get_project_choice's name for each project, with
        no settings read, and never falls back to the factory's default."""
        self._integration_slot(slot, PROJECT_SLOTS)
        ids = {u for u in uids if u}
        return {r["project_uid"]: r["name"] for r in self._rows("project_integrations")
                if r["slot"] == slot and r["project_uid"] in ids}

    @classmethod
    def project_field_refusal(cls, slot: str, name: str, key: str) -> str | None:
        """Why a project may not hold field `key` of integration `name`, or None when it may: a
        secret or an address is set where the integration is connected, at the factory. An
        integration that is not installed has no schema, so every key counts as a secret."""
        from .integrations import registry
        found = registry.get(slot, name)
        kind = None
        if found is not None:
            kind = next((f.kind for f in found.settings_schema if f.name == key), "secret")
        if found is None or kind == "secret":
            return (f"{key} is a secret: set it where the integration is connected, in the "
                    "factory's integrations")
        if kind == "url":
            return (f"{key} is an address: set it where the integration is connected, in the "
                    "factory's integrations")
        return None

    def set_project_choice(self, uid: str, slot: str, name: str, settings: dict | None,
                           by: str, require_connected: bool = False) -> dict:
        """Save the project's own choice for the slot: a connected integration's name and the
        project's own fields. A secret or an address in `settings` raises ValueError: those live at
        the factory (TR-1380), so a project never holds one. With `require_connected` an integration
        that is not connected raises ValueError too, checked in the same step as the write (the
        route asks for it). Only tickets, review and ci take one."""
        self._integration_slot(slot, PROJECT_SLOTS)
        name = str(name or "").strip()
        if not name:
            raise ValueError("an integration name is required")
        if settings is None:
            settings = {}
        if not isinstance(settings, dict):
            raise ValueError("settings must be an object")
        for k in settings:
            why = self.project_field_refusal(slot, name, k)   # before the write lock: it loads the registry
            if why:
                raise ValueError(why)
        takes = self._takes_settings(slot, name)
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_integrations")
            if require_connected and not self._connected(conn, slot, name, takes):
                raise ValueError(f"{name} is not connected: connect it in the factory's integrations first")
            at = now_utc()
            ins = self.sessions_db.upsert(picks_table).values(
                project_uid=uid, slot=slot, name=name, settings=settings, updated_at=at, updated_by=by)
            conn.execute(ins.on_conflict_do_update(index_elements=["project_uid", "slot"], set_={
                k: ins.excluded[k] for k in ("name", "settings", "updated_at", "updated_by")}))
        return self._integration_view(slot, name, settings, at, by, project_uid=uid)

    def stored_settings(self, slot: str, name: str, uid: str | None = None) -> dict:
        """The settings integration `name` runs with in the slot, secrets included, as they are
        saved: its connection at the factory, overlaid when `uid` is given with the project's own
        fields if the project chose this integration. {} when it is not connected. For running an
        integration and for merging a form or a connection test over what is saved; never return
        it from a route."""
        self._integration_slot(slot, SLOTS if uid is None else PROJECT_SLOTS)
        if slot == "monitoring" and name in MONITORING_NAMES:
            from .integrations.builtin import monitoring_tares as mon
            return mon.stored(self, name)
        from .integrations import registry
        found = registry.get(slot, name)           # before the lock: it loads the registry
        plain = {f.name for f in found.settings_schema if f.kind not in ("secret", "url")} if found else set()
        c = next((x for x in self._integrations(slot)[1] if x["name"] == name), None)
        own = self._project_pick(uid, slot) if uid is not None else None
        out = reads.own(self._load_settings(c["settings"])) if c is not None else {}
        if own is not None and own["name"] == name:
            # a project's own fields; a secret or an address left in a row from before is not read
            out.update({k: v for k, v in reads.own(self._load_settings(own["settings"])).items()
                        if k in plain})
        return out

    # ── status changes waiting to reach the ticket system (TR-845) ────────────
    def pending_writeback_fail(self, ticket: str, integration: str, status: str, error: str,
                               at, tried: bool = True) -> int:
        """A write of `status` to the ticket system failed: add the ticket's row, or update it
        with the status wanted now and the error, one attempt more (the count starts again when the
        status wanted is not the one the row held). Returns the attempts so far.
        Select, then insert or update, in one locked transaction.

        Nothing is kept when the ticket's stage asks for another status: the write that failed is of a
        stage the ticket has left since, and a retry would take the newer one back (TR-1971). The
        answer is 0 then. `tried=False` is for a write nobody waited for to the end: a row that says
        the status was never tried stays as it is, since a person's move is told by that, and one that
        was written after all needs none."""
        from .factory import STATUS_OF_STAGE
        t = writeback_table
        mine = (t.c.ticket == ticket, t.c.integration == integration)
        with self._swrite, self.sessions_db.begin() as conn:
            self._lock_numbering(conn, "tares_writeback")
            stage = conn.execute(select(tickets_table.c.stage).where(tickets_table.c.id == ticket)).scalar()
            if STATUS_OF_STAGE.get(stage, status) != status:
                return 0
            cur = conn.execute(select(t.c.attempts, t.c.status).where(*mine)).first()
            move = self._status_moves.get(ticket)
            if move is not None and move["status"] != status:
                move = None
            if not tried and (cur is not None and (cur.status, cur.attempts) == (status, 0)
                              or move is not None and move["written"]):
                return 0
            # a different status wanted now is a new write: its attempts start again
            attempts = int(cur.attempts or 0) + 1 if cur is not None and cur.status == status else 1
            values = {"status": status, "attempts": attempts, "last_error": error, "updated_at": at}
            if cur is not None:
                conn.execute(update(t).where(*mine).values(**values))
            else:
                conn.execute(insert(t).values(ticket=ticket, integration=integration, **values))
            if move is not None:
                move["waits"].add(integration)
        return attempts

    def pending_writeback_clear(self, ticket: str, integration: str | None = None,
                                status: str | None = None) -> bool:
        """The ticket's row goes (the write landed, or the ticket left the system). False when
        there was none. `status` is the one that landed: a row that wants another by now stays, unless
        the ticket's stage does not ask for that one (any more)."""
        from .factory import STATUS_OF_STAGE
        t = writeback_table
        where = [t.c.ticket == ticket] + ([t.c.integration == integration] if integration else [])
        with self._swrite, self.sessions_db.begin() as conn:
            if status:
                stage = conn.execute(select(tickets_table.c.stage).where(tickets_table.c.id == ticket)).scalar()
                wanted = STATUS_OF_STAGE.get(stage)
                where.append(or_(t.c.status == status, t.c.status != wanted) if wanted else t.c.status == status)
            gone = conn.execute(delete(t).where(*where).returning(t.c.ticket)).fetchall()
            move = self._status_moves.get(ticket)
            if move is not None and move["status"] == status:
                move["written"] = True
        return bool(gone)

    def status_written(self, ticket: str, integration: str, status: str, row: dict | None) -> bool:
        """Whether `status` is what the ticket's last move asks for and `integration` has it already, so
        that a request that comes late has nothing left to write (TR-1971): what the issue shows by now is
        somebody's decision since. A write of it landed, or it was left waiting with the move and `row`,
        the ticket's waiting row as it is now, is gone. False for a move made before this process started."""
        move = self._status_moves.get(ticket)
        return move is not None and move["status"] == status and (
            move["written"] or row is None and integration in move["waits"])

    def get_pending_writeback(self, ticket: str, integration: str | None = None) -> dict | None:
        t = writeback_table
        where = [t.c.ticket == ticket] + ([t.c.integration == integration] if integration else [])
        with self.sessions_db.read() as conn:
            r = conn.execute(select(t).where(*where)).first()
        return dict(r._mapping) if r is not None else None

    def list_pending_writebacks(self, integration: str | None = None,
                                project: str | None = None) -> list[dict]:
        """The rows waiting, oldest first; `project` keeps those of that project's tickets."""
        t = writeback_table
        q = select(t)
        if integration:
            q = q.where(t.c.integration == integration)
        if project:
            q = q.where(t.c.ticket.in_(
                select(tickets_table.c.id).where(tickets_table.c.project == project)))
        with self.sessions_db.read() as conn:
            rows = conn.execute(q.order_by(t.c.updated_at.asc().nulls_last(), t.c.ticket)).fetchall()
        return [dict(r._mapping) for r in rows]

    def clear_project_picks_of(self, slot: str, name: str) -> list[str]:
        """Drop every project's own pick of integration `name` for the slot, so those projects
        follow the factory's default again. Returns their ids."""
        self._integration_slot(slot, PROJECT_SLOTS)
        t = picks_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.slot == slot, t.c.name == name)
                                .returning(t.c.project_uid)).scalars().all()
        return sorted(gone)

    def clear_project_choice(self, uid: str, slot: str) -> bool:
        """Drop the project's own choice, so the slot follows the factory's again. False when
        there was none."""
        self._integration_slot(slot, PROJECT_SLOTS)
        t = picks_table
        with self._swrite, self.sessions_db.begin() as conn:
            gone = conn.execute(delete(t).where(t.c.project_uid == uid, t.c.slot == slot)
                                .returning(t.c.slot)).fetchall()
        return bool(gone)
