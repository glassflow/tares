"""The crew and project labels of the hourly usage totals follow the writes that change them (TR-1857).

A session's buckets in `session_usage_hourly` carry its crew and the project its replies count for, so
the Crew page sums a person's week by index. The writes that change a session's station, crew or project
links label its buckets again in their own transaction (`claude_usage_hourly.relabel`): a station line,
a project link, a team project deleted, the start's crew merge. A write whose relabel fails leaves
nothing half done. And every start heals any bucket whose labels still disagree with the session's
station and links (`heal_labels`), so a relabel that was missed (here: a crew merge whose relabel did
nothing) is put right on the next start.

Run: .venv/bin/python tests/test_usage_labels.py   (TARES_TEST_PG for Postgres)
"""
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
from _env import scrub_os_environ
scrub_os_environ()

PG = os.environ.get("TARES_TEST_PG")
HOME = tempfile.mkdtemp(prefix="tares-usage-labels-")
os.environ["TARES_HOME"] = HOME
if PG:
    import psycopg
    SCHEMA = "ul_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {SCHEMA}")
    os.environ["TARES_STATE_DSN"] = f"{PG}?options=-csearch_path%3D{SCHEMA}"

from sqlalchemy import select

from tares import claude_usage_hourly as hourly, session_ingest
from tares.session_store.tables import crews as crews_table, session_stations, session_usage_hourly as h
from tares.store import Store

FAILS = []
NOW = datetime(2026, 12, 1, 10, 5, tzinfo=timezone.utc)


def ck(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAILS.append(name)


def labels(store, session):
    with store.sessions_db.read() as conn:
        return sorted(tuple(r) for r in conn.execute(
            select(h.c.project, h.c.crew_id, h.c.counts_for).where(h.c.session == session)))


def crew_of(store, session):
    with store.sessions_db.read() as conn:
        return conn.execute(select(session_stations.c.crew_id).where(session_stations.c.session == session)).scalar()


def reply(store, session, mid, at, project=None):
    store.record_reply_usage(session, mid, at, "claude-opus-5-5", project, None,
                             {"input_tokens": 1, "output_tokens": 2})


def main():
    store = Store(HOME)
    hourly.fill(store)
    ck("the hourly totals are ready", hourly.ready(store))
    store.create_project("uc_a", "project-a", goal="A")
    store.create_project("uc_b", "project-b", goal="B")

    print("== a station line and a project link label the buckets in their own transaction ==")
    reply(store, "s-late", "m1", NOW)
    ck("a reply with no station yet is no crew's and no project's", labels(store, "s-late") == [("", None, None)],
       labels(store, "s-late"))
    crew = store.resolve_crew("crew", "kim", "kim-mbp", NOW)
    store.set_session_station("s-late", "a-build-m1", "builder", "", None, NOW, crew)
    ck("its station line gives it the crew", labels(store, "s-late") == [("", crew, None)], labels(store, "s-late"))
    store.link_session("uc_b", "s-late")
    ck("its link gives it the project", labels(store, "s-late") == [("", crew, "uc_b")], labels(store, "s-late"))
    store.link_session("uc_a", "s-late")
    ck("a lower link it already had is the one it counts for, linked again or not",
       labels(store, "s-late") == [("", crew, "uc_a")], labels(store, "s-late"))

    print("== a write whose relabel fails leaves nothing half done ==")
    real = hourly.relabel

    def broken(conn, covered):
        raise RuntimeError("relabel failed")
    hourly.relabel = broken
    try:
        other = store.resolve_crew("other", "kim", "kim-mbp", NOW)
        try:
            store.set_session_station("s-late", "a-build-m1", "builder", "", None, NOW, other)
            raised = False
        except RuntimeError:
            raised = True
    finally:
        hourly.relabel = real
    ck("the station write fails with it", raised)
    ck("and the station keeps its crew, its buckets their labels",
       crew_of(store, "s-late") == crew and labels(store, "s-late") == [("", crew, "uc_a")],
       (crew_of(store, "s-late"), labels(store, "s-late")))

    print("== a crew merge whose relabel did nothing is healed on the next start ==")
    # Lee's crew recorded without its machine, before the cell had a licence, and the same crew with one
    bare, named = "c_lee_bare", "c_lee_named"
    with store.sessions_db.begin() as conn:
        for cid, machine in ((bare, ""), (named, "lee-mbp")):
            conn.execute(crews_table.insert().values(id=cid, name="crew", person_id="lee", machine=machine,
                                                     first_seen=NOW, last_seen=NOW))
    reply(store, "s-bare", "m2", NOW + timedelta(hours=1))
    store.set_session_station("s-bare", "b-build-m1", "builder", "", "uc_b", NOW, bare)
    ck("before the merge the session's buckets are the bare crew's", labels(store, "s-bare") == [("", bare, "uc_b")],
       labels(store, "s-bare"))
    hourly.relabel = lambda conn, covered: None   # the relabel is missed
    try:
        store._merge_split_crews()
    finally:
        hourly.relabel = real
    with store.sessions_db.read() as conn:
        left = conn.execute(select(crews_table.c.id).where(crews_table.c.id == bare)).first()
    ck("the merge ran: the bare crew is gone and the station is the named crew's",
       left is None and crew_of(store, "s-bare") == named, crew_of(store, "s-bare"))
    ck("its buckets still name the bare crew", labels(store, "s-bare") == [("", bare, "uc_b")], labels(store, "s-bare"))
    store.close()
    again = Store(HOME)                       # the next start
    session_ingest._start_pass(again)
    ck("the next start heals them: the named crew's", labels(again, "s-bare") == [("", named, "uc_b")],
       labels(again, "s-bare"))
    ck("and the labels that were right stay as they were", labels(again, "s-late") == [("", crew, "uc_a")],
       labels(again, "s-late"))
    ck("a start with nothing wrong heals nothing", hourly.heal_labels(again) == 0)

    print("== a team project deleted: its sessions count by their other links ==")
    again.delete_project("uc_a")
    ck("the session linked to it and to project-b counts for project-b now",
       labels(again, "s-late") == [("", crew, "uc_b")], labels(again, "s-late"))
    again.close()


if __name__ == "__main__":
    try:
        main()
    finally:
        if PG:
            with psycopg.connect(PG, autocommit=True) as c:
                c.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    print("FAIL " + ", ".join(FAILS) if FAILS else "OK")
    sys.exit(1 if FAILS else 0)
