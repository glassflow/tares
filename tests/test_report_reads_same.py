"""The Report reads only what it shows and answers as it did before (TR-1867).

The pass read every ticket, review, finding, desk item and history row of the cell, and the page every
ticket of each project with a merge in its weeks. Their reads are narrower now.
tests/_report_before_1867.py keeps the five functions of tares/report.py that changed as they were at
92c00379, and this test runs both sides on one cell with one pinned clock and compares everything
either side writes or answers: the weekly rows and the four snapshots as stored text, one week rebuilt
alone, and GET /api/factory/report for every scope, range and kind of caller, the CSV included. The
store reads the old functions call are still there, so the old side runs the old reads.

The cell is the demo seed (scripts/seed_report_demo.py) and, beside it, what the seed has none of:
merge records and approvers; merges at both ends of a range, still open, with no ticket, a gone one
or another project's; a pull request row that disagrees with its ticket; people, a private project
and teams; projects with no tickets, finished, done or kept for later; deleted tickets and projects
and rows of a project that never was; labels two tickets share; pull requests with no repository or
number and one repository in two spellings; desk questions of no project; and recurring findings on
both sides of their 30 days.

Runs on SQLite, and on Postgres with TARES_TEST_PG and PYTHONPATH=tests/pg_harness.
Run: .venv/bin/python tests/test_report_reads_same.py
"""
import asyncio
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

_TMP = tempfile.mkdtemp(prefix="tares-report-reads-same-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "home")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-report-reads-same"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_READS_STRICT"] = "1"
os.environ["TZ"] = "Asia/Kolkata"       # not UTC: a time read in the wrong zone moves a figure
if hasattr(time, "tzset"):
    time.tzset()

import httpx
from sqlalchemy import delete, select, update

import _report_before_1867 as before
from session_helpers import seed_station, seed_usage, wait_usage_ready
from tares import daemon, merge_ledger, report
from tares import factory as factory_mod
from tares.session_store.tables import merge_queue, pull_requests, report_weeks

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)      # a Wednesday
MICRO = timedelta(microseconds=1)
# one week of the report, from its first moment up to, not including, the next Monday
SINCE = datetime(2026, 11, 9, tzinfo=timezone.utc)
UNTIL = datetime(2026, 11, 16, tzinfo=timezone.utc)
WIDE = {"from": "2026-09-28"}
EDGE = {"from": "2026-11-09", "to": "2026-11-15"}
RANGES = ({}, WIDE, EDGE, {"to": "2026-10-11"}, {"from": "2025-01-06", "to": "2025-02-02"},
          {"from": "2024-11-25"}, {"from": "2026-11-25", "to": "2026-11-01"})
SETTINGS = (report.STUCK_SETTING, report.RECURRING_SETTING, report.COST_SETTING,
            report.TICKET_REPOS_SETTING, report.report_health.SETTING)

ALPHA, SECRET, PLAIN, EMPTY, DONE, LATER, OVER, GONE, HUSH, NOWHERE = (
    "uc_same_alpha", "uc_same_secret", "uc_same_plain", "uc_same_empty", "uc_same_done",
    "uc_same_later", "uc_same_over", "uc_same_gone", "uc_same_hush", "uc_same_nowhere")
REPO, UPPER, SHARED = "example-org/alpha", "Example-Org/Alpha", "example-org/shared"

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {str(detail)[:600]}"))


# the pass this test runs by hand is the only one, and both sides read one clock
report.refresh = lambda store: {"rows": 0, "changed": 0, "removed": 0}
report.now_utc = lambda: NOW


def ago(**kw):
    return NOW - timedelta(**kw)


def kind_of(text):
    """A finding's kind; None for the texts that stand for a finding stored with none."""
    return None if text.startswith("unsorted") else factory_mod.finding_kind(text)


def finding(text, severity="P2", blocking=False):
    return {"severity": severity, "file": "src/a.py", "line": 3, "blocking": blocking, "text": text}


# ── the cell ──────────────────────────────────────────────────────────────────
def demo(store):
    spec = importlib.util.spec_from_file_location(
        "seed_report_demo", os.path.join(ROOT_DIR, "scripts", "seed_report_demo.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.Seeder(store, NOW).run()
    mod.dress(store)


def seed(store) -> dict:
    demo(store)
    out: dict = {"pr": 2000}
    lea, sam, ola = (store.create_person(n, f"{n.lower()}@example.com")["id"]
                     for n in ("Lea", "Sam", "Ola"))
    out["people"] = {"lea": lea, "sam": sam, "ola": ola}

    def project(uid, name, lead=None, kind="software_factory", private=False, status="active",
                repo=None, autonomy="L4-ship"):
        store.create_project(uid, name, status=status, goal="g", lead_person_id=lead)
        if kind:
            store.set_project_kind(uid, kind)
        if private:
            store.set_project_scope(uid, "private")
        if repo:
            store.set_handover(uid, [{"path": f"/w/{uid}", "name": repo}], autonomy, None,
                               ago(days=60))

    project(ALPHA, "alpha extra", lead=lea, repo=REPO)
    project(SECRET, "Secret", lead=sam, private=True, repo=SHARED, autonomy="L3-review")
    project(PLAIN, "Plain", lead=lea, kind=None)
    project(EMPTY, "Empty", lead=sam, repo=SHARED, autonomy="L3-review")
    project(DONE, "Done", lead=sam, status="done", repo=SHARED)
    project(LATER, "Later", status="later", repo=SHARED)
    project(OVER, "Over", lead=lea, repo=SHARED)
    store.finish_handover(OVER, "done", None, "crew", ago(days=2))
    project(GONE, "Gone", lead=lea, repo=SHARED)
    project(HUSH, "Hush", lead=sam, private=True, repo=SHARED)
    store.add_project_member(SECRET, lea)
    store.add_project_member(ALPHA, ola)

    for kid, person, key_project in (("lea", lea, None), ("sam", sam, None), ("ola", ola, None),
                                     ("proj", None, ALPHA)):
        secret = f"nvf_{kid}_{kid}-secret-for-the-test"
        store.insert_api_key(kid, kid, f"nvf_{kid}", hashlib.sha256(secret.encode()).hexdigest(),
                             ["read"], project=key_project, person_id=person)
        out.setdefault("keys", {})[kid] = secret

    m1 = store.create_milestone(ALPHA, f"Ship /w/{ALPHA}/src", "g")
    m2 = store.create_milestone(ALPHA, "Not accepted", "g")
    ms = store.create_milestone(SECRET, "Hidden", "g")

    def ticket(uid, title, pr=None, stage=None, status=None, ident=None, milestone=None,
               position=None, moves=()):
        tid = store.create_ticket(uid, "tares", title, identifier=ident, milestone=milestone,
                                  position=position)
        fields = {k: v for k, v in (("pr", pr), ("stage", stage), ("status", status))
                  if v is not None}
        if fields:
            store.update_ticket(tid, **fields)
        for field, value, when in moves:
            store.add_ticket_history(tid, uid, field, value, None, None, None, when)
        return tid

    def pr(repo, number, merged=True):
        return {"url": f"https://github.com/{repo}/pull/{number}", "repo": repo, "number": number,
                "merged": merged, "head": "abc", "state": "closed" if merged else "open"}

    def stages(*steps):
        return [("stage", value, ago(days=days)) for value, days in steps]

    # numbers 1.. in this order; `position` puts the list in another one, which decides who a
    # shared label names
    a1 = ticket(ALPHA, f"Read /w/{ALPHA}/src/a.py", pr(REPO, 11), "merged", "done", ident="T3",
                milestone=m1, position=50.0,
                moves=[("holder", "alpha-build", ago(days=21))] + stages(
                    ("doing", 20), ("review", 19), ("changes", 18), ("changes", 17.8),
                    ("review", 17), ("merged", 15)))
    a2 = ticket(ALPHA, "Stuck in review", pr(REPO, 12, False), "review", milestone=m1,
                position=60.0, moves=stages(("doing", 10), ("review", 9)))
    a3 = ticket(ALPHA, "Stuck blocked", {}, "blocked", position=10.0,
                moves=stages(("doing", 6), ("blocked", 5)))
    a4 = ticket(ALPHA, "Shares a label", {"number": 14}, "merged", "done", ident="ABC-1",
                position=30.0, moves=stages(("doing", 30), ("merged", 28)))
    a5 = ticket(ALPHA, "Shares it too", {"repo": UPPER}, "merged", "done", ident="abc-1",
                position=20.0, milestone=m2, moves=stages(("doing", 14), ("merged", 13)))
    a6 = ticket(ALPHA, "Being built", None, "doing",
                moves=[("holder", "alpha-build", ago(days=4, hours=1))] + stages(("doing", 4)))
    upper = [ticket(ALPHA, f"Other spelling {n}", pr(UPPER, n), "merged", "done", milestone=m1,
                    moves=stages(("doing", n - 5), ("review", n - 6), ("merged", n - 7)))
             for n in (17, 18, 19)]
    gone = ticket(ALPHA, "Deleted later", pr(REPO, 20), "merged", "done", milestone=m1,
                  moves=[("holder", "alpha-build", ago(days=12.5))] + stages(
                      ("doing", 12), ("review", 11), ("merged", 10)))
    ticket(ALPHA, "Canceled mid-work", None, "doing", "canceled", moves=stages(("doing", 8)))
    ticket(ALPHA, "Done in the tracker", pr(REPO, 22, False), "review", "done",
           moves=stages(("doing", 8), ("review", 7)))
    for i in range(6):          # more stuck tickets than the page lists
        ticket(ALPHA, f"Waiting {i}", None, "changes", moves=stages(("changes", 3 + i)))
    s1 = ticket(SECRET, "Hidden work", pr(REPO, 31), "merged", "done", milestone=ms,
                moves=stages(("doing", 9), ("review", 8), ("merged", 6)))
    s2 = ticket(SECRET, "Hidden and stuck", pr(SHARED, 32, False), "review",
                moves=stages(("review", 5)))
    for uid in (DONE, LATER, OVER):
        ticket(uid, "Rests", None, "review", moves=stages(("doing", 9), ("review", 8)))
    done_ticket = ticket(DONE, "Merged once", pr(SHARED, 41), "merged", "done",
                         moves=stages(("doing", 40), ("merged", 39)))
    g1 = ticket(GONE, "Goes with its project", pr(SHARED, 51), "merged", "done",
                moves=stages(("doing", 9), ("merged", 8)))
    ticket(HUSH, "Private and deleted", pr(SHARED, 61), "merged", "done",
           moves=stages(("doing", 9), ("merged", 8)))
    for field, value, days in (("holder", "alpha-build", 20), ("stage", "doing", 19),
                               ("stage", "review", 18), ("stage", "merged", 16)):
        store.add_ticket_history("tk_nowhere", NOWHERE, field, value, None, None, None,
                                 ago(days=days))

    # ── milestones accepted ───────────────────────────────────────────────────
    store.accept_milestone(ALPHA, m1, "Lea", lea, ago(days=3))
    store.accept_milestone(SECRET, ms, "Sam", sam, ago(days=2))

    # ── reviews and findings ──────────────────────────────────────────────────
    def review(uid, tid, verdict, days, findings=(), resolved=None, by="crew-reviewer", at=None):
        store.add_review(uid, tid, None, "abc", verdict, "checked", "", by, list(findings),
                         resolved or {}, kind_of, at or ago(days=days))

    layer = "This breaks the layering of the store module"
    untested = "No tests for the new path"
    review(ALPHA, a1, "changes", 19, [finding(layer, "P1", True), finding("unsorted one")])
    review(ALPHA, a1, "pass", 17, resolved={"F1": "fixed"})
    review(ALPHA, a2, "pass", 9, by=factory_mod.MERGE_QUEUE)         # no round of its own
    review(ALPHA, a2, "changes", 8.5, [finding(layer)])
    review(ALPHA, a4, "changes", 200, [finding(layer)])              # long before any range
    review(ALPHA, a4, "pass", 28.5, resolved={"F1": "fixed"})
    # two tickets reviewed at one moment: neither places the architecture finding
    review(ALPHA, a5, "changes", 0, [finding(layer)], at=ago(days=13.5))
    review(ALPHA, a3, "changes", 0, [finding("unsorted two")], at=ago(days=13.5))
    for i, tid in enumerate(upper):
        review(ALPHA, tid, "changes", 6 - i,
               [finding(untested), finding("unsorted three"), finding(layer)])
    review(ALPHA, gone, "changes", 11, [finding(untested), finding(layer)])
    # RECUR_DAYS to the microsecond: "security" is on three tickets with the one on the edge,
    # "concurrency" is not, its third being just outside
    edge = ago(days=factory_mod.RECUR_DAYS)
    review(ALPHA, a1, "changes", 0, [finding("A secret is logged")], at=edge)
    review(ALPHA, a2, "changes", 3, [finding("A secret in the url")])
    review(SECRET, s1, "changes", 2, [finding("An xss hole"), finding("A race condition")])
    review(ALPHA, a1, "changes", 1, [finding("A deadlock here")])
    review(ALPHA, a2, "changes", 0, [finding("A data race")], at=edge - MICRO)
    review(SECRET, s2, "block", 4, [finding(untested)])
    review(DONE, done_ticket, "pass", 39.5)
    review(GONE, g1, "changes", 8.5, [finding(layer)])
    review(NOWHERE, "tk_nowhere", "changes", 17, [finding(layer), finding(untested)])
    # one finding on a ticket with no pull request
    review(ALPHA, a6, "changes", 2, [finding(layer)])

    # ── questions and decisions ───────────────────────────────────────────────
    def ask(uid, question, days, tickets=(), blocking=True, closed=None, state=None, to=None):
        item = store.add_desk_item(uid, question, "c", ["yes", "no"], "yes", "why", "", list(tickets),
                                   blocking, "alpha-build", [], ago(days=days), to_person_id=to)
        if closed is not None:
            store.close_desk_item(item["id"], state or "answered", None, ago(days=closed))
        return item

    first = ask(ALPHA, "Which of the two?", 29.5, ["abc-1"], closed=29)
    ask(ALPHA, "And this one?", 19.5, ["t3"], closed=19.2)
    ask(ALPHA, "Overlaps it", 19.4, ["T3", "T2"], closed=18.9)
    ask(ALPHA, "Not blocking", 5, ["T6"], blocking=False, closed=4)
    ask(ALPHA, "Withdrawn", 5, ["T6"], closed=4, state="withdrawn")
    ask(ALPHA, f"Is /w/{ALPHA}/src/a.py right?", 8, ["T2"])
    for i in range(6):
        ask(ALPHA, f"Still open {i}", 2 + i / 10)
    ask(None, "Whose is this, Lea?", 6, to=lea)
    ask(None, "Whose is this?", 7)
    ask("", "An empty project, Sam?", 8, to=sam)
    ask(None, "Small one", 20, blocking=False, closed=19)
    ask(SECRET, "Hidden question", 6)
    for uid in (DONE, LATER, OVER):
        ask(uid, "Resting question", 6)
    ask(GONE, "Gone question", 6)
    ask(NOWHERE, "Nowhere question", 6, ["tk_nowhere"])

    def decide(uid, question, tickets, days):
        store.add_decision(uid, first["id"], question, "yes", "yes", False, "project", False, None,
                           False, tickets, ago(days=days), via="console", person_id=lea)

    decide(ALPHA, "Which layer owns it?", ["T3", "t2"], 4)
    decide(ALPHA, "Anything about no ticket?", ["ZZZ-9"], 3)
    decide(ALPHA, "Merge PR #12 now?", ["T2"], 3)
    decide(SECRET, "Hidden decision", ["T1"], 3)
    decide(ALPHA, "The other spelling?", [upper[0]], 5)

    # ── what replies cost ─────────────────────────────────────────────────────
    wait_usage_ready(store)
    for session, station, role, parent, uid in (
            ("same-build", "alpha-build", "builder", None, ALPHA),
            ("same-help", "alpha-help", "helper", "alpha-build", ALPHA),
            ("same-review", "same-reviewer", "reviewer", None, None),
            ("same-release", "same-releaser", "releaser", None, None),
            ("same-hush", "hush-build", "builder", None, HUSH)):
        seed_station(store, session, station, role, parent, uid, ago(days=1))
    n = 0
    for session, uid, days, cost in (
            ("same-build", ALPHA, 19.5, 1.25), ("same-build", ALPHA, 19.9, None),
            ("same-build", ALPHA, 11.5, 2.5), ("same-build", ALPHA, 3.5, 0.75),
            ("same-build", ALPHA, 50, 4.0), ("same-help", ALPHA, 3.4, 0.1234567),
            ("same-review", None, 8.7, 3.0), ("same-review", None, 17.5, None),
            ("same-release", ALPHA, 3, 0.5), ("same-person", ALPHA, 3, 0.2),
            ("same-person", None, 3, 0.3), ("same-person", NOWHERE, 3, 0.4),
            ("same-hush", HUSH, 3, 9.0), ("same-build", ALPHA, 12.2, 0.333333)):
        n += 1
        seed_usage(store, session, f"same-{n}", replied_at=ago(days=days), project=uid,
                   cost_usd=cost)

    # ── merges ────────────────────────────────────────────────────────────────
    def queued(uid, tid, repo, number, when, record=None, state="merged"):
        row = store.merge_queue_add(repo, "main", number, "abc", tid, uid, state=state)
        with store.sessions_db.begin() as conn:
            conn.execute(update(merge_queue).where(merge_queue.c.id == row["id"])
                         .values(updated_at=when))
        if record is not None:
            values = {"level": "L4-ship", "reviewed_sha": "a" * 40, "ci_state": "success",
                      "rounds": 1, "outside": False, "approver_id": None, "merged_at": when,
                      **record}
            merge_ledger.save(store, row, **values)

    for uid in [p["id"] for p in store.list_projects() if p["id"].startswith("uc_demo_")]:
        for i, q in enumerate(store.merge_queue_merged([uid])):
            if i % 3:       # the seed writes no records: two merges in three get one
                merge_ledger.save(store, q, level=("L3-review", "L4-ship")[i % 2],
                                  reviewed_sha=q["head"], ci_state="success", rounds=1 + i % 2,
                                  outside=i % 7 == 0, approver_id=lea if i % 2 == 0 else None,
                                  merged_at=q["updated_at"])
    for i in range(60):             # more merges than the page lists
        number = 100 + i
        uid = (ALPHA, PLAIN)[i % 2]
        tid = ticket(uid, f"=Merge {i}, \"quoted\"" if i % 9 == 0 else f"Merge {i}",
                     pr(REPO, number), "merged", "done")
        queued(uid, tid, REPO, number, ago(days=0.3 + i * 0.7),
               None if i % 3 == 0 else {
                   "level": (None, "L3-review", "L4-ship")[i % 3], "outside": i % 11 == 0,
                   "ci_state": (None, "success", "none")[i % 3],
                   "approver_id": (lea, sam, None, "p_unknown")[i % 4],
                   "approved_at": ago(days=0.4 + i * 0.7) if i % 4 == 0 else None})
    queued(ALPHA, a1, REPO, 11, ago(days=15), {"level": "L3-review", "approver_id": sam})
    # both ends of one week, as a queue row's last write and as a record's merge
    for number, when in ((901, SINCE - MICRO), (902, SINCE), (903, UNTIL - MICRO), (904, UNTIL)):
        queued(ALPHA, a4, REPO, number, when)
    for number, when in ((905, SINCE - MICRO), (906, SINCE), (907, UNTIL - MICRO), (908, UNTIL)):
        queued(ALPHA, a5, REPO, number, SINCE + timedelta(days=2), {"merged_at": when})
    middle = SINCE + timedelta(days=3)
    queued(ALPHA, a3, REPO, 909, middle, {"merged_at": None})           # a record not finished
    still = ticket(ALPHA, "Stage says merged", pr(REPO, 910, False), "merged")
    queued(ALPHA, still, REPO, 910, middle)                             # still open: no merge
    out["differs"] = ticket(ALPHA, "Its row says otherwise", pr(REPO, 911), "merged")
    queued(ALPHA, out["differs"], REPO, 911, middle)
    cleared = ticket(ALPHA, "Pull request moved on", pr(REPO, 999), "merged")
    queued(ALPHA, cleared, REPO, 912, middle)
    queued(ALPHA, None, REPO, 913, middle)
    queued(ALPHA, "tk_never", REPO, 914, middle)
    queued(ALPHA, s1, REPO, 915, middle)            # another project's ticket, one with merges here
    queued(SECRET, s1, REPO, 31, middle, {})
    queued(ALPHA, done_ticket, REPO, 916, middle)   # and one of a project with none here
    queued(ALPHA, a1, REPO, 917, middle, state="held")
    queued(SECRET, s2, SHARED, 918, middle)
    queued(GONE, g1, SHARED, 51, middle, {})
    queued(NOWHERE, "tk_nowhere", SHARED, 919, middle, {})
    queued(NOWHERE, "tk_nowhere", SHARED, 920, middle)
    out["late"] = ticket(ALPHA, "Deleted after the pass", pr(REPO, 921), "merged", "done")
    queued(ALPHA, out["late"], REPO, 921, middle)
    late_record = ticket(ALPHA, "Deleted too", pr(REPO, 922), "merged", "done")
    queued(ALPHA, late_record, REPO, 922, middle, {})
    out["late_record"] = late_record
    for number, url in ((911, "https://example.test/elsewhere/pull/911"),
                        (912, "https://example.test/elsewhere/pull/912")):
        values = {"url": url, "state": "open", "merged_at": None, "ticket": a2, "project": ALPHA}
        stmt = store.sessions_db.upsert(pull_requests).values(repo=REPO, number=number, **values)
        with store.sessions_db.begin() as conn:
            conn.execute(stmt.on_conflict_do_update(index_elements=["repo", "number"], set_=values))

    store.delete_ticket(gone)
    store.delete_project(GONE)
    store.delete_project(HUSH)
    out["projects"] = sorted(p["id"] for p in store.list_projects())
    return out


# ── the comparisons ───────────────────────────────────────────────────────────
def written(store) -> dict:
    """Everything a pass writes, as it is stored; not the weekly rows' own write time."""
    t = report_weeks
    cols = [c for c in t.columns if c.name != "updated_at"]
    with store.sessions_db.read() as conn:
        rows = [dict(r._mapping) for r in conn.execute(select(*cols).order_by(t.c.project, t.c.week))]
    return {"weeks": rows, **{k: store.get_setting(k) for k in SETTINGS}}


def wipe(store) -> None:
    with store.sessions_db.begin() as conn:
        conn.execute(delete(report_weeks))
    for key in SETTINGS:
        store.set_setting(key, "")


def first_difference(a, b, path="") -> str:
    if type(a) is not type(b):
        return f"{path}: {a!r} != {b!r}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b), key=str):
            if k not in a or k not in b or a[k] != b[k]:
                return first_difference(a.get(k), b.get(k), f"{path}.{k}")
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} entries != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return first_difference(x, y, f"{path}[{i}]")
    return "" if a == b else f"{path}: {a!r} != {b!r}"


def passes(store, label) -> dict:
    """A pass the old way, then the new way over its rows and from nothing: the same writes."""
    calls = []
    wide = {name: getattr(store, name) for name in ("tickets_by_project", "list_desk", "repo_findings")}
    for name, real in wide.items():
        def counting(*a, _name=name, _real=real, **kw):
            calls.append(_name)
            return _real(*a, **kw)
        setattr(store, name, counting)
    try:
        wipe(store)
        with before.installed():
            old_out = report.rebuild_all(store)
        old = written(store)
        walked, calls[:] = set(calls), []
        again = report.rebuild_all(store)
        ck(f"{label}: the new pass over the old one's rows writes and removes none",
           again == {**old_out, "changed": 0, "removed": 0}, (again, old_out))
        over = written(store)
        ck(f"{label}: and leaves everything as it was", over == old, first_difference(old, over))
        wipe(store)
        new_out = report.rebuild_all(store)
        new = written(store)
        ck(f"{label}: from nothing it says what the old one said", new_out == old_out,
           (new_out, old_out))
        for key in old:
            a, b = old[key], new[key]
            if key != "weeks":
                ck(f"{label}: {key} is the same text", a == b,
                   first_difference(json.loads(a or "null"), json.loads(b or "null")))
            else:
                ck(f"{label}: the weekly rows are the same", a == b, first_difference(a, b))
        ck(f"{label}: the new pass walks no cell-wide read", not calls, sorted(set(calls)))
        return {"written": new, "walked": walked}
    finally:
        for name in wide:
            delattr(store, name)


def check_pass_seed(got) -> None:
    """The pass had something to be wrong about."""
    w = got["written"]
    rows = w["weeks"]
    stuck, recurring, costs, repos, health = (json.loads(w[k]) for k in SETTINGS)
    ck("the old pass walked the tickets, the desk and a repo at a time",
       got["walked"] == {"tickets_by_project", "list_desk", "repo_findings"}, got["walked"])
    by = {r["project"] for r in rows}
    ck("weekly rows of many projects and of none, and of no project that is gone",
       len(rows) > 50 and {ALPHA, SECRET, ""} <= by and not by & {GONE, HUSH, NOWHERE, EMPTY},
       (len(rows), sorted(by)))
    empty = [c for c in ("merged", "waited_hours", "milestones_accepted", "reviewed", "passed_first",
                         "cost_usd", "unpriced") if not sum(r[c] or 0 for r in rows)]
    empty += [c for c in ("start_to_merge", "stage_hours", "rounds", "findings", "questions",
                          "cost_by_role")
              if all(r[c] in (None, "", "[]", "{}", "null") for r in rows)]
    ck("every column of the weekly rows holds something in some week", not empty, empty)
    alpha = stuck["projects"].get(ALPHA) or {}
    ck("stuck: more tickets and questions than are listed, three of no project, none resting",
       alpha.get("tickets", {}).get("count", 0) > 5 and alpha["questions"]["count"] > 5
       and len(stuck["unfiled"]) == 3 and not set(stuck["projects"]) & {DONE, LATER, OVER},
       (sorted(stuck["projects"]), len(stuck["unfiled"])))
    lines = health["projects"]
    ck("health: a line of the project with figures and of the resting ones, none of one that is gone",
       lines.get(ALPHA, {}).get("state") == "stuck" and not set(lines) & {GONE, HUSH, NOWHERE}
       and {lines[p]["state"] for p in (DONE, LATER, OVER) if p in lines} == {"on_track"},
       {p: (line["state"], line["reason"]) for p, line in lines.items()})
    found = {(r["repo"], r["kind"]): r["refs"] for r in recurring["rows"]}
    ck("recurring: the one on the edge of the days counts, the one outside does not",
       len(found.get((REPO, "security"), [])) == 3 and (REPO, "concurrency") not in found, found)
    ck("recurring: the other spelling, and findings of no kind",
       (UPPER, "missing test") in found and (UPPER, None) in found, sorted(found, key=str))
    mine = [t for t in costs["tickets"] if t["project"] == ALPHA]
    ck("costs: tickets with a cost, with a reply of no price and with rounds",
       any(t["cost_usd"] for t in mine) and any(t["unpriced"] for t in mine)
       and any(t["rounds"] for t in mine), mine[:3])
    ck("costs: an accepted milestone and cost tied to no ticket",
       any(m["project"] == ALPHA and m["cost_usd"] for m in costs["milestones"]) and costs["untied"])
    ck("each ticket's repository is kept", len(repos.get(ALPHA, {})) > 10, repos.get(ALPHA))
    keys = {(r["project"], f.get("repo")) for r in rows
            for f in json.loads(r["findings"]) if f.get("kind") == "architecture"}
    ck("architecture findings are placed by repository, and one cannot be",
       {(ALPHA, REPO), (ALPHA, None)} <= keys, sorted(keys, key=str))


def one_week(store) -> None:
    """rebuild_week works out one row alone: the same one either way."""
    t = report_weeks
    cases = ((ALPHA, ago(days=15)), (ALPHA, ago(days=3)), (SECRET, ago(days=3)),
             ("uc_demo_notes", ago(days=10)), ("", ago(days=6)), (EMPTY, NOW), (NOWHERE, ago(days=16)))
    filled = 0
    for project, when in cases:
        def run():
            with store.sessions_db.begin() as conn:
                conn.execute(delete(t).where(t.c.project == project,
                                             t.c.week == report.week_of(when)))
            out = report.rebuild_week(store, project, when)
            return out, [r for r in written(store)["weeks"]
                         if (r["project"], r["week"]) == (project, report.week_of(when))]

        with before.installed():
            old = run()
        new = run()
        filled += len(new[1])
        ck(f"one week alone, {project or 'no project'} {report.week_of(when)}: the same",
           new == old, first_difference(list(old), list(new)))
    ck("one week alone: most of those weeks have a row", filled >= 5, filled)


async def ask(client, scope, span):
    r = await client.get("/api/factory/report", params={"scope": scope, **span})
    return r.status_code, r.content


async def both(client, scope, span):
    with before.installed():
        old = await ask(client, scope, span)
    return old, await ask(client, scope, span)


async def compare(clients, scopes, ranges) -> dict:
    """{(caller, scope, range index): the new answer}, each checked against the old one."""
    answers = {}
    for who, client in clients.items():
        differ, codes = [], set()
        for scope in scopes:
            for i, span in enumerate(ranges):
                old, new = await both(client, scope, span)
                answers[who, scope, i] = new
                codes.add(new[0])
                if old != new:
                    differ.append((scope, span, old[0], new[0], first_difference(
                        json.loads(old[1]), json.loads(new[1]))))
        ck(f"{who}: {len(scopes)} scopes by {len(ranges)} ranges answer the same ({sorted(codes)})",
           not differ, differ[:3])
    return answers


def body(answers, who, scope, span) -> dict:
    status, content = answers[who, scope, RANGES.index(span)]
    assert status == 200, (who, scope, span, status, content)
    return json.loads(content)


def check_pages(answers, data) -> None:
    """The pages had something to be wrong about."""
    page = body(answers, "root", "factory", WIDE)
    s = page["sections"]
    m = s["merges"]
    ck("more merges than the page lists, and the CSV holds every one",
       m["total"] > report.MERGES_SHOWN == len(m["rows"])
       and m["csv"].count("\r\n") == m["total"] + 1, (m["total"], len(m["rows"])))
    ck("merges: both levels, and weeks that count recorded and unrecorded ones",
       {l["level"] for l in m["levels"]} == {"L3-review", "L4-ship"}
       and all(sum(w[k] for w in m["weeks"]) for k in ("L3-review", "L4-ship", "unrecorded")),
       m["weeks"])
    ck("every section holds figures",
       page["range"]["merged"] > 0 and s["delivered"] and s["time"]["stuck"]["tickets"]["rows"]
       and s["time"]["stuck"]["questions"]["rows"] and s["review"]["recurring"]["rows"]
       and s["review"]["projects"] and s["cost"]["projects"] and s["cost"]["by_ticket"]["top_tickets"]
       and s["cost"]["by_ticket"]["top_milestones"] and s["architecture"]["repos"]
       and s["architecture"]["unplaced"]["decisions"]
       and any(r["decisions"] for r in s["architecture"]["repos"]))
    edge = body(answers, "root", "factory", EDGE)["sections"]["merges"]
    rows = {r["pr"]: r for r in edge["rows"] if r["repo"] == REPO}
    ck("a week holds its first moment and not the next week's, for queue rows and records",
       {902, 903, 906, 907} <= set(rows) and not set(rows) & {901, 904, 905, 908}, sorted(rows))
    ck("an unfinished record shows its queue row; a still open and a held row show nothing",
       909 in rows and rows[909]["level"] is None and not set(rows) & {910, 917}, sorted(rows))
    ck("a merge with no ticket, a gone one or another merging nowhere here names none",
       all(rows[n]["ticket"] is None and rows[n]["url"] is None for n in (913, 914, 916)),
       [rows.get(n) for n in (913, 914, 916)])
    ck("one of another project that has merges here names it", rows[915]["ticket"] is not None)
    ck("the link and 'merged' stay the ticket's, whatever the pull request row says",
       rows[911]["url"] == f"https://github.com/{REPO}/pull/911" and rows[912]["url"] is None,
       (rows.get(911), rows.get(912)))
    hidden = body(answers, "ola", "factory", EDGE)["sections"]["merges"]
    theirs = {r["pr"]: r for r in hidden["rows"] if r["repo"] == REPO}
    ck("who cannot see the private project gets neither its merges nor its ticket's name",
       31 not in theirs and theirs[915]["ticket"] is None and 31 in rows, theirs.get(915))
    mine = body(answers, "ola", "mine", WIDE)
    ck("mine is narrower than the factory",
       0 < mine["scope"]["count"] < body(answers, "ola", "factory", WIDE)["scope"]["count"],
       mine["scope"]["count"])
    lea = data["people"]["lea"]
    team = body(answers, "root", f"team:{lea}", WIDE)
    ck("a team holds merges", team["sections"]["merges"]["total"] > 0, team["scope"])
    quiet = body(answers, "root", f"project:{EMPTY}", WIDE)["sections"]["merges"]
    ck("a project with no tickets has no merges and still its level",
       quiet["total"] == 0 and [l["project"] for l in quiet["levels"]] == [EMPTY], quiet["levels"])


async def filled_cell():
    daemon.DATA_DIR = os.path.join(_TMP, "full")
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        store = app.state.store
        data = seed(store)
        print("== the background pass ==")
        check_pass_seed(passes(store, "pass"))
        print("== one week alone ==")
        one_week(store)
        report.rebuild_all(store)

        def client(token):
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {token}"})

        keys = data["keys"]
        clients = {"root": client(TOKEN), **{n: client(keys[n]) for n in ("lea", "sam", "ola")}}
        people = data["people"]
        scopes = ["factory", "mine", f"team:{people['lea']}", f"team:{people['sam']}", "team:nobody",
                  "bogus"] + [f"project:{p}" for p in data["projects"] + [GONE, HUSH, NOWHERE]]
        print("== the page ==")
        answers = await compare(clients, scopes, RANGES)
        check_pages(answers, data)
        walks, real = [], store.tickets_by_project
        store.tickets_by_project = lambda *a, **kw: walks.append(1) or real(*a, **kw)
        with before.installed():
            await ask(clients["root"], "factory", WIDE)
        old_walks, walks[:] = len(walks), []
        await ask(clients["root"], "factory", WIDE)
        del store.tickets_by_project
        ck("the old side of the page walks the tickets and the new side does not",
           old_walks == 1 and not walks, (old_walks, len(walks)))
        refused = client(keys["proj"])
        old, new = await both(refused, "factory", {})
        ck("a project key is refused either way", old == new and new[0] == 403, (old[0], new[0]))

        print("== tickets deleted after the pass ==")
        for tid in (data["late"], data["late_record"]):
            store.delete_ticket(tid)
        later = await compare(clients, ["factory", f"project:{ALPHA}"], [EDGE, WIDE])
        rows = {r["pr"]: r for r in json.loads(later["root", "factory", 0][1])
                ["sections"]["merges"]["rows"] if r["repo"] == REPO}
        ck("their merges stay and name no ticket",
           rows[921]["ticket"] is None and rows[922]["ticket"] is None, (rows[921], rows[922]))
        for cx in (*clients.values(), refused):
            await cx.aclose()


async def empty_cell():
    print("== a cell with nothing on it ==")
    daemon.DATA_DIR = os.path.join(_TMP, "empty")
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        got = passes(app.state.store, "empty cell")
        ck("empty cell: no weekly row", got["written"]["weeks"] == [], got["written"]["weeks"])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as root:
            answers = await compare({"root": root}, ["factory", "mine"], RANGES)
            m = body(answers, "root", "factory", WIDE)["sections"]["merges"]
            ck("empty cell: no merge", m["total"] == 0 and m["rows"] == [], m)


async def main():
    await filled_cell()
    await empty_cell()
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
