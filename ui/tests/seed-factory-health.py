"""Six projects of one lead for the Report's project health table (report.e2e.cjs, TR-1676): one of
each reason the suite shows, added to the suite's running cell, then one full pass.

Run:  python seed-factory-health.py <data dir>; prints {name: id} as one line of JSON.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "tests"))

from sqlalchemy import update  # noqa: E402

from session_helpers import seed_usage  # noqa: E402
from tares import factory as factory_mod, report  # noqa: E402
from tares.session_store.tables import projects as projects_table  # noqa: E402
from tares.store import Store  # noqa: E402

store = Store(sys.argv[1])
now = datetime.now(timezone.utc)
today = now.date()
monday = datetime(today.year, today.month, today.day, tzinfo=timezone.utc) - timedelta(days=today.weekday())
soon = max(now - timedelta(hours=1), monday)      # just past, and in this week
long_ago = now - timedelta(days=30)
last_week = monday - timedelta(weeks=1) + timedelta(hours=12)
lead = store.create_person("Hana", "hana@example.com")["id"]
ids = {"Hana": lead}


def project(name, status="active", made=None):
    uid = ids[name] = f"uc_health_{name.lower()}"
    store.create_project(uid, name, status=status, goal="g", lead_person_id=lead)
    store.set_project_kind(uid, "software_factory")
    if made:
        with store.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(created_at=made))
    return uid


def ticket(uid, stage, at, milestone=None):
    tid = store.create_ticket(uid, "tares", "a ticket", milestone=milestone)
    store.add_ticket_history(tid, uid, "stage", stage, None, None, None, at)
    store.update_ticket(tid, stage=stage)
    return tid


# made in an order that is neither the page's order nor the names'
uid = project("Quartz")                                   # not started: a ticket still to do
store.create_ticket(uid, "tares", "a ticket")

uid = project("Atlas")                                    # on track, with a merge and spend
mid = store.create_milestone(
    uid, "Ship the billing export to every workspace before the audit window closes in December")
ticket(uid, "merged", soon)
ticket(uid, "doing", soon, milestone=mid)
seed_usage(store, "health-atlas", "a1", replied_at=soon, project=uid, cost_usd=12.5)
seed_usage(store, "health-atlas", "a2", replied_at=soon, project=uid, cost_usd=None)

uid = project("Meadow", status="done", made=long_ago)     # finished
ticket(uid, "doing", long_ago)

uid = project("Ledger", made=long_ago)                    # stuck: no move for a month
ticket(uid, "doing", long_ago)

uid = project("Beacon")                                   # slipping: the pass rate fell
for verdict, at in (("pass", last_week), ("changes", soon)):
    for n in range(3):
        tid = store.create_ticket(uid, "tares", "a reviewed ticket")
        store.update_ticket(tid, status="canceled")
        store.add_review(uid, tid, str(n + 1), "abc1234", verdict, "read the diff", "", "crew-reviewer",
                         [], {}, factory_mod.finding_kind, at)
ticket(uid, "doing", soon)

uid = project("Harbor")                                   # stuck: a blocking question
ticket(uid, "doing", soon)
store.add_desk_item(uid, "Which one?", "", [], "", "", "", [], True, "builder", [],
                    now - timedelta(days=3, hours=1))

report.rebuild_all(store)
print(json.dumps(ids))
