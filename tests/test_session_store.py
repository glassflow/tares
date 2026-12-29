"""The session store (TR-1493, TR-1497): SQLite in the data directory, or the state Postgres, with Alembic.

Plain:                python tests/test_session_store.py
With the Postgres harness (every Store keeps its state in Postgres):
    TARES_TEST_PG=postgresql://postgres:pg@localhost:5432/postgres PYTHONPATH=tests/pg_harness \\
        python tests/test_session_store.py
Without TARES_TEST_PG the Postgres cases are skipped; with it, they run on a schema of their own.
"""
import logging
import os
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from alembic import command  # noqa: E402
from sqlalchemy import Column, Integer, MetaData, Table, inspect, text  # noqa: E402

import tares.store as store_mod  # noqa: E402
from tares.session_store import SessionStore  # noqa: E402
from tares.session_store import tables as declared_tables  # noqa: E402
from tares.session_store.engine import make_engine  # noqa: E402
from tares.session_store.types import UTCDateTime  # noqa: E402
from tares.store import Store, StoreUnavailable  # noqa: E402

PG = os.environ.get("TARES_TEST_PG")
HEAD = "0014_review_requests"       # the newest revision: tests that count revisions move with it
REVISIONS = 14                    # 0001_baseline, 0002_rc1_stores, 0003_milestone_target, 0004_crew_holders,
                                  # 0005_grants_rows, 0006_standup_sends, 0007_project_budget, 0008_plan_by_person,
                                  # 0009_linear_on_slot, 0010_desk_filed_by, 0011_api_key_expiry,
                                  # 0012_outside_reviews, 0013_review_waits, 0014_review_requests
FAILS = []


def ck(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAILS.append(name)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class capture_logs:
    """The records the named loggers emit inside the block."""
    def __init__(self, *names):
        self.names, self.h = names, Capture()

    def __enter__(self):
        self.saved = []
        for n in self.names:
            lg = logging.getLogger(n)
            self.saved.append((lg, lg.level))
            lg.setLevel(logging.INFO)
            lg.addHandler(self.h)
        return self.h.records

    def __exit__(self, *a):
        for lg, level in self.saved:
            lg.removeHandler(self.h)
            lg.setLevel(level)


def versions(sessions_db):
    with sessions_db.begin() as c:
        return [r[0] for r in c.execute(text("SELECT version_num FROM session_store_version")).all()]


def upgrade_lines(records):
    return [r for r in records if r.name == "alembic.runtime.migration" and "Running upgrade" in r.getMessage()]


def fresh_start():
    print("== a fresh start ==")
    d = tempfile.mkdtemp()
    path = os.path.join(d, "t")
    with capture_logs("alembic.runtime.migration") as recs:
        s = Store(path)
    ck("a first start runs every revision", len(upgrade_lines(recs)) == REVISIONS, [r.getMessage() for r in recs])
    ck(f"the revision table holds {HEAD}", versions(s.sessions_db) == [HEAD], versions(s.sessions_db))
    if s.state_dsn:
        ck("with a state DSN the store is Postgres", s.sessions_db.dialect == "postgresql")
        ck("and no tares.sqlite is made", not os.path.exists(os.path.join(path, "tares.sqlite")))
    else:
        ck("tares.sqlite is made in the data directory", os.path.exists(os.path.join(path, "tares.sqlite")))
        ck("the dialect is sqlite", s.sessions_db.dialect == "sqlite")
        with s.sessions_db.begin() as c:
            mode = c.execute(text("PRAGMA journal_mode")).scalar()
            busy = c.execute(text("PRAGMA busy_timeout")).scalar()
        ck("the journal mode is wal", mode == "wal", mode)
        ck("the busy timeout is 5s", busy == 5000, busy)
    s.close()
    return d, path


def second_start(path):
    print("== a second start ==")
    with capture_logs("alembic.runtime.migration", "tares.session_store") as recs:
        s = Store(path)
    ck("no revision runs again", upgrade_lines(recs) == [], [r.getMessage() for r in recs])
    ck("the revision table still holds the one row", versions(s.sessions_db) == [HEAD])
    s.close()


def unknown_revision(path):
    print("== a revision this code does not know ==")
    s = Store(path)
    with s.sessions_db.begin() as c:
        c.execute(text("UPDATE session_store_version SET version_num = '9999_future'"))
    s.close()
    with capture_logs("alembic.runtime.migration", "tares.session_store") as recs:
        s = Store(path)          # raises StoreUnavailable if the guard is gone
    mine = [r for r in recs if r.name == "tares.session_store"]
    ck("the start logs one line about it", len(mine) == 1, [r.getMessage() for r in mine])
    ck("the line names the revision", bool(mine) and "9999_future" in mine[0].getMessage())
    ck("the store started", s.sessions_db is not None)
    ck("nothing ran", upgrade_lines(recs) == [])
    ck("the row is left as it was", versions(s.sessions_db) == ["9999_future"], versions(s.sessions_db))
    s.close()


def utc_datetime():
    print("== UTCDateTime ==")
    d = tempfile.mkdtemp()
    engine = make_engine(d, None)
    md = MetaData()
    t = Table("tmp_times", md, Column("id", Integer, primary_key=True), Column("at", UTCDateTime))
    md.create_all(engine)
    ist = timezone(timedelta(hours=5, minutes=30))
    aware = datetime(2026, 11, 19, 12, 30, 15, 123456, tzinfo=ist)
    naive = datetime(2026, 11, 19, 7, 0, 15)
    with engine.begin() as c:
        c.execute(t.insert(), [{"id": 1, "at": aware}, {"id": 2, "at": naive}, {"id": 3, "at": None}])
    with engine.begin() as c:
        rows = {r[0]: r[1] for r in c.execute(t.select()).all()}
        raw = c.exec_driver_sql("SELECT at FROM tmp_times WHERE id = 1").scalar()
    got = rows[1]
    ck("an aware +05:30 value comes back as the same instant", got == aware, got)
    ck("it comes back aware, in UTC", got.tzinfo is timezone.utc, repr(got.tzinfo))
    ck("SQLite holds the UTC wall time", str(raw).startswith("2026-11-19 07:00:15.123456"), raw)
    ck("a naive value is taken as UTC", rows[2] == naive.replace(tzinfo=timezone.utc)
       and rows[2].tzinfo is timezone.utc, rows[2])
    ck("None stays None", rows[3] is None)
    try:
        with engine.begin() as c:
            c.execute(t.insert(), {"id": 4, "at": "2026-11-19"})
        ck("a string is rejected", False, "stored")
    except Exception as e:
        ck("a string is rejected", "UTCDateTime takes a datetime" in str(e), str(e))
    engine.dispose()


def two_writers():
    print("== two writers on SQLite ==")
    d = tempfile.mkdtemp()
    sdb = SessionStore(d)
    sdb.upgrade()
    with sdb.begin() as c:
        c.execute(text("CREATE TABLE tmp_counter (v INTEGER PRIMARY KEY)"))
    errors, per = [], 15

    def writer():
        try:
            for _ in range(per):
                with sdb.begin() as c:
                    n = c.execute(text("SELECT COALESCE(MAX(v), 0) FROM tmp_counter")).scalar()
                    time.sleep(0.002)        # hold the transaction so the other writer arrives inside it
                    c.execute(text("INSERT INTO tmp_counter (v) VALUES (:v)"), {"v": n + 1})
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with sdb.begin() as c:
        count = c.execute(text("SELECT COUNT(*) FROM tmp_counter")).scalar()
    ck("both writers finish with no error", not errors, errors[:1])
    ck("every read-then-write step was atomic", count == 2 * per, count)
    sdb.close()


def dsn_rewrite():
    print("== the DSN ==")
    q = "?options=-csearch_path%3Dx"
    for scheme in ("postgres", "postgresql"):
        e = make_engine("/unused", f"{scheme}://u:p@h:5432/db{q}")
        url = e.url
        ck(f"{scheme}:// becomes psycopg", url.drivername == "postgresql+psycopg", url.drivername)
        ck(f"{scheme}:// keeps host, port, database and password",
           (url.host, url.port, url.database, url.password) == ("h", 5432, "db", "p"), str(url))
        ck(f"{scheme}:// keeps the query string", url.query.get("options") == "-csearch_path=x", dict(url.query))
        ck(f"{scheme}:// pool is 10 plus 10, not pinged, recycled after 5 minutes (TR-1829)",
           e.pool.size() == 10 and e.pool._max_overflow == 10 and not e.pool._pre_ping
           and e.pool._recycle == 300, "")
        e.dispose()
    e = make_engine("/unused", "postgresql+psycopg://u:p@h/db")
    ck("a psycopg DSN is left alone", e.url.drivername == "postgresql+psycopg")
    e.dispose()
    e = make_engine("/unused", "host=h port=5432 dbname=db user=u")
    ck("a libpq keyword DSN gets a psycopg engine", e.url.drivername == "postgresql+psycopg"
       and e.pool.size() == 10 and not e.pool._pre_ping, str(e.url))
    e.dispose()
    e = make_engine(":memory:", None)
    ck("a Store on :memory: gets an in-memory SQLite", str(e.url) == "sqlite://", str(e.url))
    e.dispose()
    sdb = SessionStore(":memory:")
    sdb.upgrade()
    ck("and it migrates", versions(sdb) == [HEAD])
    sdb.close()


def upgrade_failure():
    print("== a failed upgrade stops the start ==")
    d = tempfile.mkdtemp()
    orig = store_mod.SessionStore.upgrade

    def boom(self):
        raise RuntimeError("session store down")

    store_mod.SessionStore.upgrade = boom
    try:
        Store(os.path.join(d, "t"), state_dsn="" if PG else None)
        ck("Store raises", False, "no error")
    except StoreUnavailable as e:
        ck("Store raises StoreUnavailable", "session store down" in str(e), str(e))
    except Exception as e:
        ck("Store raises StoreUnavailable", False, f"{type(e).__name__}: {e}")
    finally:
        store_mod.SessionStore.upgrade = orig


SESSION_TABLES = ["project_sessions", "session_meters", "session_states", "session_stations", "session_usage"]
ACCOUNT_TABLES = ["people", "api_keys", "project_members"]      # TR-1608
PROJECT_TABLES = ["projects", "project_docs", "project_skills", "project_log", "docs", "shared_skills",
                  "github_credentials", "model_usage"]     # TR-1610, 2.0 names (TR-1816)
TICKET_TABLES = ["tickets", "ticket_history", "ticket_numbers"]                  # TR-1612
REVIEW_TABLES = ["milestones", "milestone_check_results", "milestone_acceptances", "ticket_checks",
                 "challenges", "reviews", "review_findings", "rule_proposals"]    # TR-1615
CREW_TABLES = ["assumptions", "desk_items", "decisions", "handovers", "grants", "pending_memory", "crews",
               "spec_questions", "signoffs", "handover_overrides", "answers", "waiting_told",  # TR-1616
               "standup_sends"]                                                                 # TR-1858
INTEGRATION_TABLES = ["guardrail_rules", "guardrail_pairs", "integration_choices", "integration_connections",
                      "project_integrations", "pending_writeback", "project_secrets",
                      "project_required_checks", "merge_queue", "project_merge_method",    # TR-1617
                      "review_waits", "review_requests"]                              # TR-1973, TR-1977
BRAIN_TABLES = ["repo_maps", "repo_map_history", "brain_repos", "brain_repo_folders", "brain_repo_updates",
                "brain_calls"]    # TR-1618
ACCOUNT_TABLES = (ACCOUNT_TABLES + PROJECT_TABLES + TICKET_TABLES + REVIEW_TABLES + CREW_TABLES
                  + INTEGRATION_TABLES + BRAIN_TABLES)
ALL_TABLES = SESSION_TABLES + ["settings"] + ACCOUNT_TABLES + ["sessions",
                               "session_messages", "session_commands", "session_turns", "session_said",
                               "session_files", "session_lines", "session_archive_parts",
                               "session_usage_hourly", "session_rollup_state",     # TR-1632
                               "report_weeks", "report_texts", "merge_records",
                               "integration_keys", "pr_events",                     # TR-1807
                               "pull_requests",                                     # TR-1833
                               "plan_readings"]                                     # TR-1857


def shape(engine, names=ALL_TABLES):
    """{table: (columns as (name, type, nullable), primary key)} as the database reports it."""
    insp = inspect(engine)
    out = {}
    for n in names:
        cols = sorted((c["name"], c["type"].compile(dialect=engine.dialect), bool(c["nullable"]))
                      for c in insp.get_columns(n))
        out[n] = (cols, sorted(insp.get_pk_constraint(n)["constrained_columns"]))
    return out


def declared(engine):
    """The same shape, from the declarations in tables.py."""
    out = {}
    for t in declared_tables.metadata.sorted_tables:
        cols = sorted((c.name, c.type.compile(dialect=engine.dialect), bool(c.nullable)) for c in t.columns)
        out[t.name] = (cols, sorted(c.name for c in t.primary_key.columns))
    return out


def index_columns(engine, table, name):
    for i in inspect(engine).get_indexes(table):
        if i["name"] == name:
            return i["column_names"]
    return None


def step_down(sessions_db, revision):
    with sessions_db.begin() as conn:
        cfg = sessions_db._config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, revision)


def session_tables():
    print("== the session tables on SQLite ==")
    d = tempfile.mkdtemp()
    sdb = SessionStore(d)
    sdb.upgrade()
    ck("every declared table exists", sorted(inspect(sdb.engine).get_table_names()
       ) == sorted(ALL_TABLES + ["session_store_version"]), inspect(sdb.engine).get_table_names())
    ck("each table has the columns, types and primary key tables.py declares",
       shape(sdb.engine) == declared(sdb.engine), (shape(sdb.engine), declared(sdb.engine)))
    ck("project_sessions has an index on session",
       index_columns(sdb.engine, "project_sessions", "project_sessions_session") == ["session"])
    step_down(sdb, "base")
    ck("a downgrade to the base leaves no revision", versions(sdb) == [], versions(sdb))
    ck("and removes every table but the revision table",
       inspect(sdb.engine).get_table_names() == ["session_store_version"],
       inspect(sdb.engine).get_table_names())
    sdb.upgrade()
    ck("an upgrade after a downgrade builds them again", shape(sdb.engine) == declared(sdb.engine)
       and versions(sdb) == [HEAD])
    sdb.close()


def _count(sdb, table):
    with sdb.begin() as c:
        return c.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def greatest_null():
    print("== SessionStore.greatest ignores a NULL ==")
    from sqlalchemy import literal, select
    sdb = SessionStore(":memory:")
    cases = [((3, 5), 5), ((5, 3), 5), ((None, 5), 5), ((5, None), 5), ((None, None), None)]
    for (a, b), want in cases:
        with sdb.begin() as c:
            got = c.execute(select(sdb.greatest(literal(a, Integer), literal(b, Integer)))).scalar()
        ck(f"greatest({a}, {b}) is {want} on SQLite", got == want, got)
    sdb.close()
    if PG:
        pg = SessionStore(":memory:", PG)
        for (a, b), want in cases:
            with pg.begin() as c:
                got = c.execute(select(pg.greatest(literal(a, Integer), literal(b, Integer)))).scalar()
            ck(f"greatest({a}, {b}) is {want} on Postgres", got == want, got)
        pg.close()


def postgres():
    print("== Postgres, a schema of its own ==")
    if not PG:
        print("  skip  TARES_TEST_PG is not set")
        return
    import psycopg
    schema = "ss_" + uuid.uuid4().hex[:12]
    dsn = f"{PG}?options=-csearch_path%3D{schema}"
    d = tempfile.mkdtemp()
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")

    def tables(sch):
        with psycopg.connect(PG, autocommit=True) as c:
            return [r[0] for r in c.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", [sch]).fetchall()]

    try:
        sdb = SessionStore(d, dsn)
        ck("the dialect is postgresql", sdb.dialect == "postgresql")
        with capture_logs("alembic.runtime.migration") as recs:
            sdb.upgrade()
        ck("a first upgrade runs every revision", len(upgrade_lines(recs)) == REVISIONS)
        ck("session_store_version is in the schema from the DSN", "session_store_version" in tables(schema),
           tables(schema))
        ck("and not in public", "session_store_version" not in tables("public"))
        ck(f"it holds {HEAD}", versions(sdb) == [HEAD], versions(sdb))
        with capture_logs("alembic.runtime.migration", "tares.session_store") as recs:
            sdb.upgrade()
        ck("a second upgrade runs nothing", upgrade_lines(recs) == [])
        ck("no tares.sqlite is made", not os.path.exists(os.path.join(d, "tares.sqlite")),
           os.listdir(d))
        with sdb.begin() as c:
            c.execute(text("UPDATE session_store_version SET version_num = '9999_future'"))
        with capture_logs("tares.session_store") as recs:
            sdb.upgrade()
        ck("an unknown revision logs one line and goes on", len(recs) == 1 and versions(sdb) == ["9999_future"],
           [r.getMessage() for r in recs])
        with sdb.begin() as c:
            c.execute(text("UPDATE session_store_version SET version_num = '" + HEAD + "'"))
        md = MetaData()
        t = Table("tmp_times", md, Column("id", Integer, primary_key=True), Column("at", UTCDateTime))
        ist = timezone(timedelta(hours=5, minutes=30))
        aware = datetime(2026, 11, 19, 12, 30, 15, tzinfo=ist)
        with sdb.begin() as c:
            md.create_all(c)
            c.execute(t.insert(), {"id": 1, "at": aware})
        with sdb.begin() as c:
            got = c.execute(t.select()).one()[1]
        ck("an aware +05:30 value round-trips as the same instant in UTC",
           got == aware and got.tzinfo is timezone.utc, repr(got))
        errors = []

        def writer():
            try:
                for i in range(10):
                    with sdb.begin() as c:
                        c.execute(text("SELECT 1"))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        ck("four threads on a pool of 2+2 finish", not errors, errors[:1])
        sdb.close()
        # the keyword form of the same DSN reaches the same schema
        parts = psycopg.conninfo.conninfo_to_dict(PG)
        kw = " ".join(f"{k}={v}" for k, v in parts.items()) + f" options=-csearch_path={schema}"
        kdb = SessionStore(d, kw)
        ck("a keyword DSN reads the same schema", versions(kdb) == [HEAD], "")
        ck("and its connections use no prepared statements",
           kdb.engine.raw_connection().driver_connection.prepare_threshold is None, "")
        kdb.close()
        # cells starting together: two upgrades on an empty schema, one runs the revision
        schema2 = "ss_" + uuid.uuid4().hex[:12]
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {schema2}")
        try:
            dsn2 = f"{PG}?options=-csearch_path%3D{schema2}"
            a, b = SessionStore(d, dsn2), SessionStore(d, dsn2)
            errs = []

            def up(s_):
                try:
                    s_.upgrade()
                except Exception as e:
                    errs.append(e)

            ths = [threading.Thread(target=up, args=(s_,)) for s_ in (a, b)]
            with capture_logs("alembic.runtime.migration") as recs:   # one capture: the logger is shared
                for th in ths:
                    th.start()
                for th in ths:
                    th.join()
            ck("two upgrades at once raise nothing", not errs, errs[:1])
            ck("and each revision ran once", len(upgrade_lines(recs)) == REVISIONS, len(upgrade_lines(recs)))
            ck("one version row", versions(a) == [HEAD], versions(a))
            a.close()
            b.close()
        finally:
            with psycopg.connect(PG, autocommit=True) as c:
                c.execute(f"DROP SCHEMA IF EXISTS {schema2} CASCADE")
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


if __name__ == "__main__":
    d, path = fresh_start()
    second_start(path)
    unknown_revision(path)
    utc_datetime()
    two_writers()
    dsn_rewrite()
    upgrade_failure()
    session_tables()
    greatest_null()
    postgres()
    print("FAIL " + ", ".join(FAILS) if FAILS else "OK")
    sys.exit(1 if FAILS else 0)
