"""The session store starts from 0001_baseline, with the 2.0 tables (TR-1816), and the revisions
after it (REVISIONS) only bring an older store up to the same tables.

A fresh SQLite store and a fresh Postgres schema are built from them: the revision table holds
the head, the tables are exactly the list below, and each one is what tables.py declares
(columns, types, nullability, defaults, primary keys, unique constraints and indexes, as Alembic's
own comparison sees them). No 1.x name is left (`usecases`, `usecase_objects`, `usecase_log`).
A downgrade drops every table and an upgrade builds them again.

Plain:  .venv/bin/python tests/test_baseline.py
With Postgres:
    TARES_TEST_PG=postgresql://postgres:pg@127.0.0.1:55499/postgres .venv/bin/python tests/test_baseline.py
Without TARES_TEST_PG the Postgres half is skipped.
"""
import json
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.runtime.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

from tares.session_store import SessionStore  # noqa: E402
from tares.session_store.tables import metadata  # noqa: E402

PG = os.environ.get("TARES_TEST_PG")
FAILS = []

# Every table of a 2.0 cell. A table added or renamed changes this list, tables.py and the revision
# that makes it, in the same change.
TABLES = [
    "answers", "api_keys", "assumptions", "brain_calls", "brain_repo_folders",
    "brain_repo_updates", "brain_repos", "challenges", "crews", "decisions",
    "desk_items", "docs", "github_credentials", "grants", "guardrail_pairs",
    "guardrail_rules", "handover_overrides", "handovers", "integration_choices", "integration_connections",
    "integration_keys", "merge_queue", "merge_records", "milestone_acceptances", "milestone_check_results",
    "milestones", "model_usage", "pending_memory", "pending_writeback", "people",
    "plan_readings", "pr_events", "project_docs", "project_integrations", "project_log", "project_members",
    "project_merge_method", "project_required_checks", "project_secrets", "project_sessions", "project_skills",
    "projects", "pull_requests", "repo_map_history", "repo_maps", "report_texts", "report_weeks",
    "review_findings", "review_requests", "review_waits", "reviews", "rule_proposals", "session_archive_parts", "session_commands",
    "session_files", "session_lines", "session_messages", "session_meters", "session_rollup_state",
    "session_said", "session_states", "session_stations", "session_turns", "session_usage",
    "session_usage_hourly", "sessions", "settings", "shared_skills", "signoffs",
    "spec_questions", "standup_sends", "ticket_checks", "ticket_history", "ticket_numbers",
    "tickets", "waiting_told",
]
VERSION_TABLE = "session_store_version"
# Every revision, oldest first. 0001_baseline is frozen since 2.0.0-rc.1 shipped; a schema change is a
# new revision appended here (tests/test_revisions_frozen.py fails on an edit of a shipped one).
REVISIONS = ["0001_baseline", "0002_rc1_stores", "0003_milestone_target", "0004_crew_holders",
             "0005_grants_rows", "0006_standup_sends", "0007_project_budget", "0008_plan_by_person",
             "0009_linear_on_slot", "0010_desk_filed_by", "0011_api_key_expiry",
             "0012_outside_reviews", "0013_review_waits", "0014_review_requests"]
HEAD = REVISIONS[-1]

# The indexes a set's filter reads by (TR-1828, TARES-2-DB-PLAN.md 1.4): {name: (table, columns,
# unique)}. `tickets_project_status_stage` took the place of `tickets_project`.
SET_INDEXES = {
    "tickets_project_status_stage": ("tickets", ["project", "status", "stage"], False),
    "tickets_milestone": ("tickets", ["milestone"], False),
    "tickets_holder": ("tickets", ["holder"], False),
    "tickets_assignee": ("tickets", ["assignee_person_id"], False),
    "tickets_project_updated_at": ("tickets", ["project", "updated_at"], False),
    "milestones_project_position": ("milestones", ["project", "position"], False),
    "milestone_check_results_project_milestone": ("milestone_check_results", ["project", "milestone"], False),
    "milestone_acceptances_project": ("milestone_acceptances", ["project"], False),
    "reviews_project_ticket_round": ("reviews", ["project", "ticket", "round"], False),
    "review_findings_project_state": ("review_findings", ["project", "state"], False),
    "review_findings_ticket": ("review_findings", ["ticket"], False),
    "ticket_history_project_field_changed_at": ("ticket_history", ["project", "field", "changed_at"], False),
    "ticket_checks_ticket_checked_at": ("ticket_checks", ["ticket", "checked_at"], False),
    "desk_items_state_project": ("desk_items", ["state", "project"], False),
    "decisions_project_decided_at": ("decisions", ["project", "decided_at"], False),
    "assumptions_state_project": ("assumptions", ["state", "project"], False),
    "spec_questions_state": ("spec_questions", ["state"], False),
    "grants_project": ("grants", ["project"], False),
    "grants_kind_project_holder_state": ("grants", ["kind", "project", "holder_person_id", "state"], False),
    "desk_items_number": ("desk_items", ["number"], False),
    "standup_sends_sent_at": ("standup_sends", ["sent_at"], False),
    "merge_queue_project_uid_state": ("merge_queue", ["project_uid", "state"], False),
    "review_waits_project_uid": ("review_waits", ["project_uid"], False),
    "api_keys_hash": ("api_keys", ["hash"], True),
    "project_members_person_id": ("project_members", ["person_id"], False),
    "session_stations_station_seen_at": ("session_stations", ["station", "seen_at"], False),
    "session_stations_project": ("session_stations", ["project"], False),
}


def ck(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAILS.append(name)


def versions(sdb):
    with sdb.begin() as c:
        return [r[0] for r in c.execute(text(f"SELECT version_num FROM {VERSION_TABLE}")).all()]


def _same_default(context, inspected_column, metadata_column, inspected_default, metadata_default,
                  rendered_metadata_default):
    """SQLite reports an empty text default as `('')` where the declaration renders it empty: the
    same default. Anything else goes to Alembic's own comparison (None)."""
    if inspected_default in ("''", "('')") and rendered_metadata_default in ("", "''"):
        return False
    return None


def differences(sdb):
    """What Alembic finds between the database and tables.py; [] when they agree."""
    with sdb.begin() as c:
        mc = MigrationContext.configure(c, opts={"compare_type": True,
                                                 "compare_server_default": _same_default})
        diffs = compare_metadata(mc, metadata)
    return [d for d in diffs if not (d[0] == "remove_table" and d[1].name == VERSION_TABLE)]


def check(sdb, where):
    sdb.upgrade()
    ck(f"{where}: the revision table holds the head, {HEAD}", versions(sdb) == [HEAD], versions(sdb))
    names = sorted(inspect(sdb.engine).get_table_names())
    ck(f"{where}: the tables are the 2.0 list", names == sorted(TABLES + [VERSION_TABLE]),
       (sorted(set(names) - set(TABLES)), sorted(set(TABLES) - set(names))))
    ck(f"{where}: no 1.x name is left", not [n for n in names if "usecase" in n], names)
    diffs = differences(sdb)
    ck(f"{where}: every table is what tables.py declares", diffs == [], diffs[:5])
    got = {}
    for t in {t for t, _, _ in SET_INDEXES.values()}:
        for ix in inspect(sdb.engine).get_indexes(t):
            got[ix["name"]] = (t, list(ix["column_names"]), bool(ix["unique"]))
    ck(f"{where}: the {len(SET_INDEXES)} indexes of the sets are there",
       all(got.get(n) == v for n, v in SET_INDEXES.items()),
       {n: got.get(n) for n, v in SET_INDEXES.items() if got.get(n) != v})
    ck(f"{where}: tickets_project is gone", "tickets_project" not in got, sorted(got))
    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "base")
    ck(f"{where}: a downgrade drops every table",
       inspect(sdb.engine).get_table_names() == [VERSION_TABLE], inspect(sdb.engine).get_table_names())
    sdb.upgrade()
    ck(f"{where}: an upgrade builds them again", versions(sdb) == [HEAD]
       and sorted(inspect(sdb.engine).get_table_names()) == sorted(TABLES + [VERSION_TABLE])
       and differences(sdb) == [])


def one_revision():
    print("== one revision ==")
    sdb = SessionStore(":memory:")
    revs = list(ScriptDirectory.from_config(sdb._config()).walk_revisions())
    order = [r.revision for r in reversed(revs)]
    ck("the revisions start at 0001_baseline and end at the head", order == REVISIONS, order)
    ck("0001_baseline has no parent", revs and revs[-1].down_revision is None)
    ck("tables.py declares the same tables", sorted(metadata.tables) == sorted(TABLES),
       sorted(set(metadata.tables) ^ set(TABLES)))
    sdb.close()


def sqlite():
    print("== a fresh SQLite store ==")
    sdb = SessionStore(tempfile.mkdtemp())
    check(sdb, "SQLite")
    sdb.close()


def postgres():
    print("== a fresh Postgres schema ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "bl_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    try:
        sdb = SessionStore(tempfile.mkdtemp(), f"{PG}?options=-csearch_path%3D{schema}")
        ck("the store is Postgres", sdb.dialect == "postgresql")
        check(sdb, "Postgres")
        sdb.close()
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def old_store():
    print("== a Tares 1.x database is refused, not run against ==")
    from tares.session_store import VERSION_TABLE as VT
    from tares.store import Store, StoreUnavailable
    home = tempfile.mkdtemp()
    first = Store(home)                    # wherever this run keeps stores (SQLite, or the pg harness)
    sdb = first.sessions_db
    with sdb.engine.begin() as conn:       # now it reads as a 1.61.0 cell: its version at the 1.x head
        conn.execute(text(f"UPDATE {VT} SET version_num = '0024_merge_ledger'"))
    first.close()
    try:
        Store(home).close()
        ck("the store does not open on it", False, "it opened")
    except StoreUnavailable as e:
        ck("the store does not open on it, and says to convert it first",
           "Tares 1.x" in e.reason and "migration script" in e.reason, e.reason)
    sdb = SessionStore(home) if sdb.dialect == "sqlite" else None
    if sdb is not None:
        ck("and the database is left as it was", versions(sdb) == ["0024_merge_ledger"], versions(sdb))
        sdb.close()


def rc1_store(sdb, where):
    """A store that 2.0.0-rc.1 built: 0001_baseline as rc.1 shipped it had no
    `pull_requests.in_review_since` and no `tickets_project_updated_at` (rc.2 added both by editing it
    in place, TR-1876). Make one, with a ticket that moved to review twice, then open it with this
    code: 0002_rc1_stores adds both and fills the column from the ticket's history. The store is made
    at 0002_rc1_stores, so the revisions after it run on it as on a real rc.1 store."""
    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0002_rc1_stores")
    with sdb.engine.begin() as c:
        c.execute(text("DROP INDEX tickets_project_updated_at"))
        c.execute(text("ALTER TABLE pull_requests DROP COLUMN in_review_since"))
        c.execute(text(f"UPDATE {VERSION_TABLE} SET version_num = '0001_baseline'"))
    cols = [c["name"] for c in inspect(sdb.engine).get_columns("pull_requests")]
    ck(f"{where}: the rc.1 store has no in_review_since", "in_review_since" not in cols, cols)
    tickets = {c["name"] for c in inspect(sdb.engine).get_columns("tickets")}
    hist = {c["name"] for c in inspect(sdb.engine).get_columns("ticket_history")}
    prs = {c["name"]: c for c in inspect(sdb.engine).get_columns("pull_requests")}
    with sdb.engine.begin() as c:
        def row(table, cols, values):
            keep = {k: v for k, v in values.items() if k in cols}
            c.execute(text(f"INSERT INTO {table} ({', '.join(keep)}) VALUES ({', '.join(':' + k for k in keep)})"), keep)
        for tid in ("t_rev", "t_never"):
            row("tickets", tickets, {"id": tid, "project": "p1", "ref": tid, "title": tid, "stage": "review",
                                     "status": "open", "created_at": "2026-11-20 10:00:00+00:00",
                                     "updated_at": "2026-11-20 10:00:00+00:00"})
        for i, at in enumerate(("2026-11-21 09:00:00+00:00", "2026-11-22 15:30:00+00:00")):
            row("ticket_history", hist, {"id": f"h{i}", "ticket": "t_rev", "field": "stage", "value": "review",
                                         "changed_at": at, "changed_by": "crew"})
        for n, tid in ((1, "t_rev"), (2, "t_never"), (3, None)):
            row("pull_requests", prs, {"repo": "acme/web", "number": n, "repo_name": "web", "project": "p1",
                                       "ticket": tid, "url": f"https://github.com/acme/web/pull/{n}",
                                       "state": "open", "draft": False, "updated_at": "2026-11-22 16:00:00+00:00"})
    sdb.upgrade()
    ck(f"{where}: opened by this code it is at the head", versions(sdb) == [HEAD], versions(sdb))
    ck(f"{where}: and its tables are what tables.py declares", differences(sdb) == [], differences(sdb)[:5])
    with sdb.engine.begin() as c:
        got = {r[0]: r[1] for r in c.execute(text("SELECT number, in_review_since FROM pull_requests"))}
    def day(v):
        return str(v)[:16] if v is not None else None
    ck(f"{where}: a pull request's in_review_since is its ticket's last move to review",
       day(got.get(1)) == "2026-11-22 15:30", got)
    ck(f"{where}: NULL when the ticket never moved to review, or there is no ticket",
       got.get(2) is None and got.get(3) is None, got)
    idx = {i["name"] for i in inspect(sdb.engine).get_indexes("tickets")}
    ck(f"{where}: tickets_project_updated_at is there", "tickets_project_updated_at" in idx, sorted(idx))
    sdb.upgrade()
    ck(f"{where}: opening it again changes nothing", versions(sdb) == [HEAD] and differences(sdb) == [])


def rc1_sqlite():
    print("== a SQLite store built by 2.0.0-rc.1 ==")
    sdb = SessionStore(tempfile.mkdtemp())
    rc1_store(sdb, "SQLite")
    sdb.close()


def rc1_postgres():
    print("== a Postgres store built by 2.0.0-rc.1 ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "rc1_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    try:
        sdb = SessionStore(tempfile.mkdtemp(), f"{PG}?options=-csearch_path%3D{schema}")
        rc1_store(sdb, "Postgres")
        sdb.close()
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")

def ended_crews(sdb, where):
    """A store at 0002_rc1_stores with three crews: one whose stations' newest sessions all ended (an
    older session of a station still running does not count), one with a station whose newest session
    still runs, one with no station. 0004_crew_holders gives the first its `ended_at`, the time the
    last of them ended, and leaves the others NULL (TR-1856)."""
    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0002_rc1_stores")
    tickets = {col["name"] for col in inspect(sdb.engine).get_columns("tickets")}
    with sdb.engine.begin() as c:
        for cid in ("c_done", "c_live", "c_none", "c_x1", "c_x2", "c_notime"):
            c.execute(text("INSERT INTO crews (id, name, person_id, machine, last_seen) VALUES (:i, :i, 'local', '', :at)"),
                      {"i": cid, "at": "2026-11-23 09:00:00+00:00"})
        rows = (("s1", "c_done", "k-orchestrator", "2026-11-20 10:00:00+00:00", "ended", "2026-11-21 10:00:00+00:00"),
                ("s0", "c_done", "k-builder", "2026-11-19 10:00:00+00:00", "working", "2026-11-19 11:00:00+00:00"),
                ("s2", "c_done", "k-builder", "2026-11-20 12:00:00+00:00", "ended", "2026-11-22 08:00:00+00:00"),
                ("s3", "c_live", "l-orchestrator", "2026-11-20 10:00:00+00:00", "ended", "2026-11-21 10:00:00+00:00"),
                ("s4", "c_live", "l-reviewer", "2026-11-20 10:00:00+00:00", "idle", "2026-11-21 10:00:00+00:00"),
                # every station ended, but no time of it is known
                ("s5", "c_notime", "n-orchestrator", "2026-11-20 10:00:00+00:00", "ended", None))
        for sid, cid, station, seen, state, at in rows:
            c.execute(text("INSERT INTO session_stations (session, station, crew_id, seen_at) VALUES (:s, :st, :c, :at)"),
                      {"s": sid, "st": station, "c": cid, "at": seen})
            c.execute(text("INSERT INTO session_states (session, state, state_at) VALUES (:s, :st, :at)"),
                      {"s": sid, "st": state, "at": at})
        # tickets held before the revision: by a station of one crew, by a name two crews share, one done
        for tid, holder, status in (("t-one", "k-builder", "in_progress"), ("t-two", "x-builder", "in_progress"),
                                    ("t-done", "k-builder", "done")):
            keep = {k: v for k, v in {"id": tid, "project": "p1", "title": tid, "holder": holder, "status": status,
                                      "stage": "doing"}.items() if k in tickets}
            c.execute(text(f"INSERT INTO tickets ({', '.join(keep)}) VALUES ({', '.join(':' + k for k in keep)})"), keep)
        for sid, cid in (("x1", "c_x1"), ("x2", "c_x2")):
            c.execute(text("INSERT INTO session_stations (session, station, crew_id, seen_at) VALUES (:s, 'x-builder', :c, :at)"),
                      {"s": sid, "c": cid, "at": "2026-11-20 10:00:00+00:00"})
    sdb.upgrade()
    ck(f"{where}: 0004_crew_holders brings it to the head", versions(sdb) == [HEAD] and differences(sdb) == [])
    with sdb.engine.begin() as c:
        held = {r[0]: (r[1], r[2]) for r in c.execute(text("SELECT id, holder_crew_id, holder_session FROM tickets"))}
    ck(f"{where}: an open ticket held by a station of one crew names that crew and its station's newest session",
       held.get("t-one") == ("c_done", "s2"), held)
    ck(f"{where}: a name two crews share, and a finished ticket, name neither",
       held.get("t-two") == (None, None) and held.get("t-done") == (None, None), held)
    with sdb.engine.begin() as c:
        got = {r[0]: r[1] for r in c.execute(text("SELECT id, ended_at FROM crews"))}
    ck(f"{where}: a crew whose stations all ended has ended_at, the last one's end",
       str(got.get("c_done"))[:16] == "2026-11-22 08:00", got)
    ck(f"{where}: a crew whose stations all ended with no time known has its last_seen as ended_at (review of TR-1856)",
       str(got.get("c_notime"))[:16] == "2026-11-23 09:00", got)
    ck(f"{where}: a crew with a station still running, and one with none, have no ended_at",
       got.get("c_live") is None and got.get("c_none") is None, got)


def ended_sqlite():
    print("== crews that had ended, on SQLite ==")
    sdb = SessionStore(tempfile.mkdtemp())
    ended_crews(sdb, "SQLite")
    sdb.close()


def ended_postgres():
    print("== crews that had ended, on Postgres ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "ec_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    try:
        sdb = SessionStore(tempfile.mkdtemp(), f"{PG}?options=-csearch_path%3D{schema}")
        ended_crews(sdb, "Postgres")
        sdb.close()
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def grants_docs(sdb, where):
    """A store at 0004_crew_holders with the grants documents of before TR-1860: the shared one (named by the
    setting `global_grants`), a project's own included in two projects, and an empty one. Its lines become
    rows, except one that a row already has (a revoked one too); a line with no day is given now. Then the
    documents, their links and the two settings are gone, and every other doc stays (TR-1860)."""
    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0004_crew_holders")
    shared = ("# Grants\n\nWhat the person allows.\n\n- \"run the tests\" (2026-01-02)\n"
              "- \"deploy to staging\" (2026-01-05) (added by Ann)\n- \"already a row\" (2026-01-06)\n")
    own = "# Grants for Shop\n\n- \"merge PR 7\" (2026-02-03)\n- no day on this one\n- \"revoked before\" (2026-02-04)\n"
    with sdb.engine.begin() as c:
        for did, kind, body, made_by in (("doc_shared", "grants", shared, None), ("doc_shop", "grants", own, "p_shop"),
                                         ("doc_empty", "grants", "# Grants\n", "p_blog"),
                                         ("doc_spec", "spec", "- \"not a grant\" (2026-01-01)\n", "p_shop")):
            c.execute(text("INSERT INTO docs (id, kind, title, body, made_by) VALUES (:i, :k, :i, :b, :m)"),
                      {"i": did, "k": kind, "b": body, "m": made_by})
        # p_shop and p_blog exist; p_shop2 was deleted, and its link to doc_shop was left behind
        for pid in ("p_shop", "p_blog"):
            c.execute(text("INSERT INTO projects (id, name) VALUES (:i, :i)"), {"i": pid})
        for project, doc in (("p_shop", "doc_shared"), ("p_shop", "doc_shop"), ("p_shop2", "doc_shop"),
                             ("p_blog", "doc_empty"), ("p_shop", "doc_spec")):
            c.execute(text("INSERT INTO project_docs (project, doc) VALUES (:p, :d)"), {"p": project, "d": doc})
        c.execute(text("INSERT INTO settings (key, value) VALUES ('global_grants', 'doc_shared'), ('grants_migrated', '1'),"
                       " ('other', 'kept')"))
        for gid, kind, project, words, state in (("G1", "team", None, "already a row", "active"),
                                                 ("G2", "project", "p_shop", "revoked before", "revoked"),
                                                 ("G7", "personal", None, "use my laptop", "active")):
            c.execute(text("INSERT INTO grants (id, kind, project, words, state, areas, consents, given_at)"
                           " VALUES (:i, :k, :p, :w, :s, '[]', '[]', '2026-01-01 00:00:00+00:00')"),
                      {"i": gid, "k": kind, "p": project, "w": words, "s": state})
    sdb.upgrade()
    ck(f"{where}: 0005_grants_rows brings it to the head", versions(sdb) == [HEAD] and differences(sdb) == [],
       differences(sdb))
    with sdb.engine.begin() as c:
        rows = {(r[1], r[2], r[3]): (r[0], r[4], str(r[5])[:10]) for r in c.execute(text(
            "SELECT id, kind, project, words, state, given_at, areas, consents FROM grants"))}
        raw = c.execute(text("SELECT areas, consents, holder_person_id, given_by FROM grants WHERE id = 'G8'")).first()
        docs = sorted(r[0] for r in c.execute(text("SELECT id FROM docs")))
        links = sorted(tuple(r) for r in c.execute(text("SELECT project, doc FROM project_docs")))
        settings = sorted(r[0] for r in c.execute(text("SELECT key FROM settings")))
    today = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).date().isoformat()
    want = {("team", None, "already a row"): ("G1", "active", "2026-01-01"),
            ("project", "p_shop", "revoked before"): ("G2", "revoked", "2026-01-01"),
            ("personal", None, "use my laptop"): ("G7", "active", "2026-01-01"),
            ("team", None, "run the tests"): ("G8", "active", "2026-01-02"),
            ("team", None, "deploy to staging"): ("G9", "active", "2026-01-05"),
            ("project", "p_shop", "merge PR 7"): ("G10", "active", "2026-02-03"),
            ("project", "p_shop", "no day on this one"): ("G11", "active", today)}
    ck(f"{where}: each document line with no row is a row, numbered on from the highest; a deleted project's none",
       rows == want,
       sorted(rows.items(), key=lambda kv: int(kv[1][0][1:])))
    ck(f"{where}: a new row is in effect, given by no one, with no areas or consents",
       raw is not None and (raw[0], raw[1], raw[2], raw[3]) == ("[]", "[]", None, None), raw)
    ck(f"{where}: the grants documents are gone, every other doc stays", docs == ["doc_spec"], docs)
    ck(f"{where}: and their links to projects", links == [("p_shop", "doc_spec")], links)
    ck(f"{where}: global_grants and grants_migrated are gone, other settings stay", settings == ["other"], settings)


def grants_docs_sqlite():
    print("== grants documents become rows, on SQLite ==")
    sdb = SessionStore(tempfile.mkdtemp())
    grants_docs(sdb, "SQLite")
    sdb.close()


def grants_docs_postgres():
    print("== grants documents become rows, on Postgres ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "gd_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    try:
        sdb = SessionStore(tempfile.mkdtemp(), f"{PG}?options=-csearch_path%3D{schema}")
        grants_docs(sdb, "Postgres")
        sdb.close()
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def plan_by_person(sdb, where):
    """A store at 0006_standup_sends with hourly totals and status line reports. 0008_plan_by_person labels
    each bucket with its session's crew and the project its replies count for, by the rule of
    `_replies_by_project`, and saves each person's newest report that carried the plan's limits (TR-1857)."""
    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "0006_standup_sends")
    hour = "2026-11-30 10:00:00+00:00"
    with sdb.engine.begin() as c:
        c.execute(text("INSERT INTO settings (key, value) VALUES ('deleted_private_projects', :v)"),
                  {"v": json.dumps({"p_gone": {"name": "x"}})})
        # the one /usage report the cell kept until now, Lee's
        c.execute(text("INSERT INTO settings (key, value) VALUES ('claude_plan', :v)"), {"v": json.dumps(
            {"at": "2026-11-30T07:00:00+00:00", "person_id": "lee", "plan": {"limits": [{"kind": "session", "percent": 12}]}})})
        for sid, role, crew, project in (("s_b", "builder", "c1", None), ("s_o", "orchestrator", "c1", None),
                                         ("s_p", "builder", "c2", "p_x"), ("s_e", "builder", "c2", "")):
            c.execute(text("INSERT INTO session_stations (session, station, role, crew_id, project) "
                           "VALUES (:s, :s, :r, :c, :p)"), {"s": sid, "r": role, "c": crew, "p": project})
        for project, sid in (("p_gone", "s_b"), ("p_z", "s_b"), ("p_y", "s_o"), ("p_y", "s_none"), ("p_w", "s_e")):
            c.execute(text("INSERT INTO project_sessions (project, session) VALUES (:p, :s)"), {"p": project, "s": sid})
        for sid, stamped in (("s_b", ""), ("s_b", "p_s"), ("s_o", ""), ("s_p", ""), ("s_none", ""), ("s_alone", ""),
                             ("s_e", "")):
            c.execute(text("INSERT INTO session_usage_hourly (session, hour, project, replies, input_tokens, "
                           "output_tokens, cache_write_tokens, cache_read_tokens, cost_usd, unpriced) "
                           "VALUES (:s, :h, :p, 1, 0, 0, 0, 0, 1.0, 0)"), {"s": sid, "h": hour, "p": stamped})
        limits = {"five_hour": {"used_percentage": 40, "resets_at": 1}}
        for sid, person, at, st in (("m1", "kim", "2026-11-30 09:00:00+00:00", {"rate_limits": {**limits}}),
                                    ("m2", "kim", "2026-11-30 11:00:00+00:00", {"rate_limits": {"five_hour": {
                                        "used_percentage": 70, "resets_at": 2}}}),
                                    ("m3", "kim", "2026-11-30 12:00:00+00:00", {"rate_limits": None}),
                                    ("m4", None, "2026-11-30 08:00:00+00:00", {"rate_limits": {**limits}}),
                                    ("m5", "lee", "2026-11-30 08:00:00+00:00", {"model": {}})):
            c.execute(text("INSERT INTO session_meters (session, status, status_at, status_person) "
                           "VALUES (:s, :st, :at, :p)"), {"s": sid, "st": json.dumps(st), "at": at, "p": person})
    sdb.upgrade()
    ck(f"{where}: 0008_plan_by_person brings it to the head", versions(sdb) == [HEAD] and differences(sdb) == [],
       differences(sdb))
    with sdb.engine.begin() as c:
        got = {(r[0], r[1]): (r[2], r[3]) for r in c.execute(text(
            "SELECT session, project, crew_id, counts_for FROM session_usage_hourly"))}
        read = {r[0]: (json.loads(r[1]) if r[1] else None, str(r[2])[:16] if r[2] else None,
                       json.loads(r[3]) if r[3] else None, str(r[4])[:16] if r[4] else None)
                for r in c.execute(text("SELECT person_id, rate_limits, at, usage_report, usage_at FROM plan_readings"))}
    ck(f"{where}: a builder with no project counts for its lowest link that is no deleted private one",
       got[("s_b", "")] == ("c1", "p_z"), got)
    ck(f"{where}: a stamped bucket counts for its stamp", got[("s_b", "p_s")] == ("c1", "p_s"), got)
    ck(f"{where}: a crew member's unstamped bucket counts for no project", got[("s_o", "")] == ("c1", None), got)
    ck(f"{where}: a builder counts for its station's project", got[("s_p", "")] == ("c2", "p_x"), got)
    ck(f"{where}: a session no station plays has no crew, and counts for its link",
       got[("s_none", "")] == (None, "p_y") and got[("s_alone", "")] == (None, None), got)
    ck(f"{where}: a station's empty project is none: the builder counts for its link",
       got[("s_e", "")] == ("c2", "p_w"), got)
    ck(f"{where}: each person's newest report with the limits is saved, one with no person under local",
       {k: v[:2] for k, v in read.items()} == {
           "kim": ({"five_hour": {"used_percentage": 70, "resets_at": 2}}, "2026-11-30 11:00"),
           "local": (limits, "2026-11-30 08:00"), "lee": (None, None)}, read)
    ck(f"{where}: the cell's one /usage report is its sender's, Lee's, and nobody else's",
       read["lee"][2:] == ({"limits": [{"kind": "session", "percent": 12}]}, "2026-11-30 07:00")
       and read["kim"][2:] == (None, None) and read["local"][2:] == (None, None), read)


def plan_by_person_sqlite():
    print("== the plan by person and the hourly labels, on SQLite ==")
    sdb = SessionStore(tempfile.mkdtemp())
    plan_by_person(sdb, "SQLite")
    sdb.close()


def plan_by_person_postgres():
    print("== the plan by person and the hourly labels, on Postgres ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "pp_" + uuid.uuid4().hex[:12]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    try:
        sdb = SessionStore(tempfile.mkdtemp(), f"{PG}?options=-csearch_path%3D{schema}")
        plan_by_person(sdb, "Postgres")
        sdb.close()
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


if __name__ == "__main__":
    one_revision()
    sqlite()
    postgres()
    old_store()
    rc1_sqlite()
    rc1_postgres()
    ended_sqlite()
    ended_postgres()
    grants_docs_sqlite()
    grants_docs_postgres()
    plan_by_person_sqlite()
    plan_by_person_postgres()
    print("FAIL " + ", ".join(FAILS) if FAILS else "OK")
    sys.exit(1 if FAILS else 0)
