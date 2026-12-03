"""The Report's health line per project (TR-1676, tares/report_health.py).

The rule as a function, `judge`: each state and each reason, which reason wins, and the edges of 24
hours, of 48 hours of Monday to Friday time over a weekend, of a pace that lands on the target day,
of a pass rate that fell by exactly a third, and of 3 first reviews a side. Then from stored records
through the full pass to the page's read: the next milestone, the week's merged tickets and spend
whatever the range, which questions count, a repeated stage and a second merge, a finished, a kept
for later and a not started project, no pass yet, a project made after the pass, the order of the
rows and who reads which line. Last, what counts as a move when a ticket is moved by hand in Linear
or GitHub Issues, and a pull request merged on GitHub.

Run: python tests/test_report_health.py
"""
import asyncio
import contextlib
import hashlib
import os
import sys
import tempfile
import threading
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = "root-token-report-health"
# The daemon reads its database, catalog and token when it is imported.
HOME = tempfile.mkdtemp(prefix="tares-test-report-health-")
os.environ.update({"TARES_HOME": os.path.join(HOME, "import"),
                   "TARES_CATALOG": os.path.join(HOME, "catalog.yaml"),
                   "TARES_OTLP_GRPC_PORT": "off", "TARES_AUTH_TOKEN": ROOT,
                   "TARES_EDITION": "factory", "TARES_PR_SYNC_SECONDS": "off",
                   "ANTHROPIC_API_KEY": "sk-ant-test-not-a-real-key"})

import httpx
from sqlalchemy import event, update

from tares import daemon, factory_api, factory_github, github_tickets, linear, report, report_health
from tares import factory as factory_mod
from tares.report_health import Facts, judge, working_time
from tares.screens.factory_project import cleaner
from tares.session_store.tables import milestones as milestones_table, projects as projects_table
from tares.status_words import PROJECT_HEALTH
from session_helpers import seed_usage

P = F = 0
def ck(l, c, d=""):
    global P, F; P += 1 if c else 0; F += 0 if c else 1
    print(("  ok   " if c else "  FAIL ") + l + ("" if c else f"  {d}"))


async def no_pass(store, stop, **_):
    """The background pass, held back: each check here says when a pass happens."""
    await stop.wait()


report.run = no_pass


def utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

FINE = ("on_track", "Nothing stuck or slipping")
NOT_STARTED = ("on_track", "Not started")
COMPLETE = ("on_track", "Every ticket done. Close the project to mark it finished")
PAST = ("slipping", "Next milestone is past its target")
NO_MERGE = ("slipping", "No merge in the last 7 days")


# ── the rule ──────────────────────────────────────────────────────────────────
def says(label, want, at, **facts):
    got = judge(Facts(**facts), at)
    ck(label, got == want, f"got {got}, wanted {want}")


def stuck_by_a_question():
    print("== stuck: a blocking question ==")
    at = utc(2026, 12, 1, 12)
    says("open exactly 24 hours is not too long", FINE, at, asked=at - 24 * HOUR)
    says("a second more is", ("stuck", "Blocking question open 1 day"), at,
         asked=at - 24 * HOUR - SECOND)
    says("the reason says how long it has waited", ("stuck", "Blocking question open 3 days"), at,
         asked=at - 3 * DAY - HOUR)
    saturday = utc(2026, 11, 29, 12)
    says("clock hours: a weekend counts", ("stuck", "Blocking question open 1 day"), saturday,
         asked=saturday - 25 * HOUR)
    says("whether or not a ticket is open or ever started", ("stuck", "Blocking question open 2 days"),
         at, asked=at - 2 * DAY, started=False, open=0)


def stuck_by_no_move():
    print("== stuck: no ticket moved in two working days ==")
    still = ("stuck", "No ticket moved in 2 working days")
    monday = utc(2026, 11, 30, 12)
    thursday = utc(2026, 11, 26, 12)
    says("Thursday noon to Monday noon is 48 working hours, not more", FINE, monday,
         open=1, moved=thursday)
    says("a second more is", still, monday + SECOND, open=1, moved=thursday)
    saturday = utc(2026, 11, 28, 10)
    says("moved on a Saturday: the count starts on Monday", FINE, utc(2026, 12, 2),
         open=1, moved=saturday)
    says("and is too long a second after Wednesday starts", still, utc(2026, 12, 2) + SECOND,
         open=1, moved=saturday)
    says("the reason counts whole working days", ("stuck", "No ticket moved in 7 working days"),
         utc(2026, 12, 1, 12), open=1, moved=utc(2026, 11, 20))
    old = utc(2026, 11, 2)
    says("no ticket open: not stuck", FINE, monday, open=0, moved=old)
    says("nothing started: not stuck, not started", NOT_STARTED, monday, open=3, moved=old, started=False)
    says("no moment to count from: not stuck", FINE, monday, open=1, moved=None)

    ck("a weekend alone is no working time",
       working_time(utc(2026, 11, 28), utc(2026, 11, 30)) == timedelta())
    ck("a moment ahead of now is no working time",
       working_time(utc(2026, 12, 1, 12), utc(2026, 12, 1)) == timedelta())
    ck("a whole week is five days",
       working_time(utc(2026, 11, 23), utc(2026, 11, 30)) == 5 * DAY)
    west = timezone(timedelta(hours=-5))
    ck("days are UTC's: Friday evening five hours west is already Saturday",
       working_time(datetime(2026, 11, 27, 20, tzinfo=west), utc(2026, 11, 30)) == timedelta())
    east = timezone(timedelta(hours=2))
    got = working_time(datetime(2026, 12, 1, 1, tzinfo=east), utc(2026, 12, 1, 1))
    ck("and Tuesday 01:00 two hours east is still Monday", got == 2 * HOUR, got)


def slipping_by_target_and_pace():
    print("== slipping: the target and the pace ==")
    at = utc(2026, 12, 1)
    target = date(2026, 12, 7)           # a week of merges from `at` ends as the target day ends
    says("3 open at 3 a week lands as the target day ends: on track", FINE, at,
         target=target, left=3, merged=3)
    says("one more open lands after it",
         ("slipping", "At this pace it lands Dec 10, 2026, after the target"), at,
         target=target, left=4, merged=3)
    says("a second later, the same 3 open land after it",
         ("slipping", "At this pace it lands Dec 8, 2026, after the target"), at + SECOND,
         target=target, left=3, merged=3)
    says("no merge in the last 7 days", NO_MERGE, at, target=target, left=1, merged=0)
    last = utc(2026, 12, 7, 10)
    says("on the target day it is not past", FINE, last, target=target, left=1, merged=100)
    says("the day after, it is", PAST, utc(2026, 12, 8), target=target, left=1, merged=100)
    says("past even with no ticket started", PAST, utc(2026, 12, 8), target=target, left=1,
         started=False)
    says("no target: the pace is not judged", FINE, at, left=50, merged=0)


def slipping_by_pass_rate():
    print("== slipping: the first-round pass rate ==")
    at = utc(2026, 12, 1)

    def fell(a, b):
        return "slipping", f"First-round pass rate fell from {a}% to {b}%"

    says("from 100% to 67%, exactly a third", fell(100, 67), at, before=(3, 3), week=(3, 2))
    says("from 75% to 50%, exactly a third", fell(75, 50), at, before=(8, 6), week=(4, 2))
    says("from 60% to 40%, exactly a third", fell(60, 40), at, before=(5, 3), week=(5, 2))
    says("from 63% to 42%, exactly a third", fell(63, 42), at, before=(8, 5), week=(12, 5))
    says("from 100% to 67 in 100, short of a third", FINE, at, before=(100, 100), week=(100, 67))
    says("from 100% to 0%", fell(100, 0), at, before=(3, 3), week=(3, 0))
    says("2 first reviews this week are not judged", FINE, at, before=(3, 3), week=(2, 0))
    says("2 in the weeks before are not judged", FINE, at, before=(2, 2), week=(3, 0))
    says("nothing passed before: nothing to fall from", FINE, at, before=(3, 0), week=(3, 0))
    says("a rate that rose", FINE, at, before=(4, 2), week=(4, 4))
    says("no target and no merge: the pass rate still applies", fell(100, 0), at,
         before=(3, 3), week=(3, 0), left=9, merged=0)
    ck("a half of a percent rounds up", report_health._percent(1, 8) == "13%", report_health._percent(1, 8))


def one_reason():
    print("== one reason, and resting ==")
    at = utc(2026, 12, 1, 12)
    bad = {"asked": at - 2 * DAY, "open": 5, "moved": at - 30 * DAY, "target": date(2026, 11, 20),
           "left": 5, "merged": 0, "before": (3, 3), "week": (3, 0)}
    says("all of it at once: the old question", ("stuck", "Blocking question open 2 days"), at, **bad)
    bad["asked"] = None
    says("then no moves", ("stuck", "No ticket moved in 21 working days"), at, **bad)
    bad["moved"] = at
    says("then the passed target", PAST, at, **bad)
    bad["target"] = date(2026, 12, 2)
    says("then the pace, no merge", NO_MERGE, at, **bad)
    bad["merged"] = 1
    says("then the pace, landing late",
         ("slipping", "At this pace it lands Jan 5, 2027, after the target"), at, **bad)
    bad["merged"] = 100
    says("then the pass rate", ("slipping", "First-round pass rate fell from 100% to 0%"), at, **bad)
    bad["week"] = (3, 3)
    says("then nothing", FINE, at, **bad)
    says("not started comes before a pace and a pass rate", NOT_STARTED, at, started=False,
         open=2, target=date(2026, 12, 2), left=2, merged=0, before=(3, 3), week=(3, 0))
    everything = {"asked": at - 9 * DAY, "open": 5, "moved": at - 30 * DAY,
                  "target": date(2026, 11, 20), "left": 5, "before": (3, 3), "week": (3, 0)}
    says("a finished project is on track whatever else", ("on_track", "Finished"), at,
         resting="finished", **everything)
    says("so is one kept for later", ("on_track", "Kept for later"), at, resting="later", **everything)
    says("every ticket done and not closed: on track, asking for the close", COMPLETE, at,
         complete=True, merged=0, target=date(2026, 12, 2), before=(3, 3), week=(3, 0))
    says("an old blocking question still holds a project whose tickets are done",
         ("stuck", "Blocking question open 1 week"), at, complete=True, asked=at - 9 * DAY)
    says("finished comes before done and not closed", ("on_track", "Finished"), at,
         resting="finished", complete=True)

    rests = report_health.rests
    ck("a project marked done rests as finished", rests({"status": "done"}, None) == "finished")
    ck("so does one the crew finished", rests({"status": "active"}, {"finished": {"at": at}}) == "finished")
    ck("one kept for later rests", rests({"status": "later"}, None) == "later")
    ck("an active one does not", rests({"status": "active"}, {"finished": None}) is None
       and rests({"status": "active"}, None) is None)
    ck("every state the rule gives has its words, and the page's order has them all",
       set(report_health.ORDER) == set(PROJECT_HEALTH)
       and report_health.ORDER == ("stuck", "slipping", "on_track")
       and PROJECT_HEALTH == {"on_track": "on track", "slipping": "slipping", "stuck": "stuck"},
       (report_health.ORDER, PROJECT_HEALTH))


# ── from records to the page ──────────────────────────────────────────────────
NOW = datetime.now(timezone.utc)
TODAY = NOW.date()
MONDAY = TODAY - timedelta(days=TODAY.weekday())
LONG_AGO = NOW - 30 * DAY
# a moment just past that is still in this week, also in its first minutes
SOON = max(NOW - HOUR, datetime(MONDAY.year, MONDAY.month, MONDAY.day, tzinfo=timezone.utc))
TARGETS: dict[str, date] = {}
HAS_TARGET = "target" in milestones_table.c        # the column comes with TR-1868


def week_noon(back: int) -> datetime:
    day = MONDAY - timedelta(weeks=back)
    return datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)


@contextlib.asynccontextmanager
async def cell():
    """A factory cell with auth on and a database of its own: (store, root client, bare client)."""
    daemon.DATA_DIR = os.path.join(tempfile.mkdtemp(dir=HOME), "api")
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        store = app.state.store
        if not HAS_TARGET:       # a store with no target column: the date is added to the rows read
            real = store.milestones_by_project
            store.milestones_by_project = lambda ids: {
                p: [{**m, "target": TARGETS.get(m["id"])} for m in rows]
                for p, rows in real(ids).items()}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t",
                                     headers={"Authorization": f"Bearer {ROOT}"}) as root:
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as bare:
                yield store, root, bare


def project(s, uid, name, lead=None, kind="software_factory", private=False, status="active",
            made=None):
    s.create_project(uid, name, status=status, goal="g", lead_person_id=lead)
    if kind:
        s.set_project_kind(uid, kind)
    if private:
        s.set_project_scope(uid, "private")
    if made:
        with s.sessions_db.begin() as conn:
            conn.execute(update(projects_table).where(projects_table.c.id == uid).values(created_at=made))


def staged(s, uid, *moves, milestone=None) -> str:
    """A ticket moved through `moves`, (stage, moment) in order, and left in the last one."""
    tid = s.create_ticket(uid, "tares", "t", milestone=milestone)
    for stage, at in moves:
        s.add_ticket_history(tid, uid, "stage", stage, None, None, None, at)
    if moves:
        s.update_ticket(tid, stage=moves[-1][0])
    return tid


def milestone(s, uid, name, target=None) -> str:
    mid = s.create_milestone(uid, name)
    if target:
        if HAS_TARGET:
            with s.sessions_db.begin() as conn:
                conn.execute(update(milestones_table).where(milestones_table.c.id == mid)
                             .values(target=target))
        else:
            TARGETS[mid] = target
    return mid


def ask(s, uid, at, closed=None, blocking=True):
    d = s.add_desk_item(uid, "Which one?", "", [], "", "", "", [], blocking, "builder", [], at)
    if closed:
        s.close_desk_item(d["id"], "answered", None, closed)


def reviewed(s, uid, verdict, at, n):
    for _ in range(n):
        tid = s.create_ticket(uid, "tares", "r")
        s.update_ticket(tid, status="canceled")     # only its review counts here
        s.add_review(uid, tid, "7", "abc1234", verdict, "read the diff", "", "crew-reviewer", [], {},
                     factory_mod.finding_kind, at)


def key(s, kid, scopes, person=None) -> str:
    secret = f"nvf_{kid}_{kid}-secret-for-the-test"
    s.insert_api_key(kid, kid, f"nvf_{kid}", hashlib.sha256(secret.encode()).hexdigest(), scopes,
                     person_id=person)
    return secret


async def health(cx, who=None, **params):
    if "from_" in params:
        params["from"] = params.pop("from_")
    headers = {"Authorization": f"Bearer {who}"} if who else {}
    r = await cx.get("/api/factory/report", params=params, headers=headers)
    if r.status_code != 200:
        return {"error": f"{r.status_code} {r.text[:300]}"}, r
    return r.json()["sections"]["health"], r


def by_id(section) -> dict:
    return {row["project"]["id"]: row for row in section.get("rows", [])}


def line(rows, uid):
    row = rows.get(uid) or {}
    return row.get("state"), row.get("reason")


def pass_statements(s) -> tuple[list[str], list[str]]:
    """One full pass: (every statement it ran, those run while the health lines were worked out)."""
    ran: list[str] = []
    own: list[str] = []
    here = threading.get_ident()          # the pass's own thread, not a background job's

    def saw(conn, cursor, statement, *rest):
        if threading.get_ident() == here:
            ran.append(" ".join(statement.split()))

    real = report_health.snapshot

    def counted(*args):
        before = len(ran)
        out = real(*args)
        own.extend(ran[before:])
        return out

    report_health.snapshot = counted
    event.listen(s.sessions_db.engine, "before_cursor_execute", saw)
    try:
        report.rebuild_all(s)
    finally:
        event.remove(s.sessions_db.engine, "before_cursor_execute", saw)
        report_health.snapshot = real
    return ran, own


async def records():
    async with cell() as (s, root, bare):
        print("== before the first pass ==")
        got, _ = await health(root)
        ck("a cell with no pass yet: no moment, no row", got == {"at": None, "rows": []}, got)
        project(s, "uc_alpha", "Alpha")
        got, _ = await health(root)
        ck("nor with a project", got == {"at": None, "rows": []}, got)

        mia, bo = (s.create_person(n, f"{n.lower()}@example.com")["id"] for n in ("Mia", "Bo"))
        s.set_project_lead("uc_alpha", bo)

        # Alpha: on track, with a merge and spend this week and older spend
        staged(s, "uc_alpha", ("doing", SOON), ("merged", SOON))
        first = milestone(s, "uc_alpha", "Alpha one")
        staged(s, "uc_alpha", ("doing", SOON), milestone=first)
        seed_usage(s, "s-alpha", "a1", replied_at=SOON, project="uc_alpha", cost_usd=2.5)
        seed_usage(s, "s-alpha", "a2", replied_at=SOON, project="uc_alpha", cost_usd=None)
        seed_usage(s, "s-alpha", "a3", replied_at=week_noon(2), project="uc_alpha", cost_usd=100.0)

        # a passed target
        project(s, "uc_past", "bravo")
        due = milestone(s, "uc_past", "Overdue", target=TODAY - 2 * DAY)
        staged(s, "uc_past", ("doing", SOON), milestone=due)

        # an old blocking question; the oldest of two says how long
        project(s, "uc_asked", "Charlie", lead=bo)
        staged(s, "uc_asked", ("doing", SOON))
        ask(s, "uc_asked", NOW - HOUR)
        ask(s, "uc_asked", NOW - 3 * DAY - HOUR)

        # questions that do not count: not blocking, closed, of no project, of another project
        project(s, "uc_unasked", "Delta")
        staged(s, "uc_unasked", ("doing", SOON))
        ask(s, "uc_unasked", NOW - 3 * DAY, blocking=False)
        ask(s, "uc_unasked", NOW - 3 * DAY, closed=NOW - DAY)
        ask(s, None, NOW - 3 * DAY)

        # no move for long, and a repeated stage is no move
        project(s, "uc_still", "echo", made=LONG_AGO)
        staged(s, "uc_still", ("doing", LONG_AGO), ("doing", SOON))

        # no move ever recorded: counted from the project's creation
        for uid, name, made in (("uc_old", "Foxtrot", LONG_AGO), ("uc_new", "Golf", None)):
            project(s, uid, name, made=made)
            s.create_ticket(uid, "tares", "t", status="in_progress")

        # resting, with an old question and an old move
        for uid, name, status in (("uc_done", "Hotel", "done"), ("uc_later", "India", "later"),
                                  ("uc_handed", "Juliet", "active")):
            project(s, uid, name, status=status, made=LONG_AGO)
            staged(s, uid, ("doing", LONG_AGO))
            ask(s, uid, NOW - 3 * DAY)
        s.set_handover("uc_handed", [{"path": "/w/juliet", "name": "acme/juliet"}], None, None, LONG_AGO)
        s.finish_handover("uc_handed", "Done", None, None, SOON)

        # every ticket merged or canceled, nobody closed it; and one whose only ticket was canceled
        project(s, "uc_complete", "Uniform", made=LONG_AGO)
        staged(s, "uc_complete", ("doing", LONG_AGO), ("merged", LONG_AGO))
        s.update_ticket(s.create_ticket("uc_complete", "tares", "t"), status="canceled")
        project(s, "uc_dropped", "Victor", made=LONG_AGO)
        s.update_ticket(s.create_ticket("uc_dropped", "tares", "t"), status="canceled")

        # not started: only tickets still to do and canceled ones; and none at all
        project(s, "uc_todo", "Kilo", made=LONG_AGO)
        s.create_ticket("uc_todo", "tares", "t")
        staged(s, "uc_todo", ("todo", LONG_AGO))
        s.update_ticket(s.create_ticket("uc_todo", "tares", "t"), status="canceled")
        project(s, "uc_empty", "Lima", made=LONG_AGO)

        # pace: 1 merge in the last 7 days against open tickets of the next milestone only
        for uid, name, left in (("uc_pace", "Mike", 3), ("uc_slow", "November", 6)):
            project(s, uid, name)
            staged(s, uid, ("doing", NOW - 7 * DAY), ("merged", NOW - 6 * DAY))
            soon = milestone(s, uid, "Next", target=TODAY + 30 * DAY)
            after = milestone(s, uid, "After")
            for _ in range(left):
                staged(s, uid, ("doing", SOON), milestone=soon)
            for _ in range(10):
                staged(s, uid, ("doing", SOON), milestone=after)
        # a merge 8 days ago is outside the 7 days; and a ticket's merge is its first
        for uid, name, moves in (
                ("uc_stale", "Oscar", (("merged", NOW - 8 * DAY),)),
                ("uc_again", "Papa", (("merged", NOW - 10 * DAY), ("review", NOW - 9 * DAY),
                                      ("merged", SOON)))):
            project(s, uid, name)
            staged(s, uid, *moves)
            ahead = milestone(s, uid, "Ahead", target=TODAY + 30 * DAY)
            staged(s, uid, ("doing", SOON), milestone=ahead)

        # the pass rate: this week against the 4 weeks before it, the fourth in and the fifth out
        for uid, name, back in (("uc_rate4", "Quebec", 4), ("uc_rate5", "Romeo", 5)):
            project(s, uid, name)
            reviewed(s, uid, "pass", week_noon(back), 3)
            reviewed(s, uid, "changes", SOON, 3)
            staged(s, uid, ("doing", SOON))

        # which milestone is next
        project(s, "uc_next", "Sierra")
        s.set_handover("uc_next", [{"path": "/Users/someone/src/web", "name": "acme/web"}], None, None, NOW)
        milestone(s, "uc_next", "Empty")
        done = milestone(s, "uc_next", "Done")
        staged(s, "uc_next", ("doing", SOON), ("merged", SOON), milestone=done)
        dropped = milestone(s, "uc_next", "Dropped")
        s.update_ticket(s.create_ticket("uc_next", "tares", "t", milestone=dropped), status="canceled")
        marked = milestone(s, "uc_next", "Marked done", target=TODAY - 9 * DAY)
        staged(s, "uc_next", ("doing", SOON), milestone=marked)
        with s.sessions_db.begin() as conn:
            conn.execute(update(milestones_table).where(milestones_table.c.id == marked).values(done_at=NOW))
        words = "Ship /Users/someone/src/web today"
        chosen = milestone(s, "uc_next", words, target=TODAY + 400 * DAY)
        staged(s, "uc_next", ("doing", SOON), milestone=chosen)
        staged(s, "uc_next", ("doing", SOON), milestone=chosen)
        beyond = milestone(s, "uc_next", "Beyond", target=TODAY - 5 * DAY)
        staged(s, "uc_next", ("doing", SOON), milestone=beyond)

        # not a factory project; and a private one only Mia is on
        project(s, "uc_plain", "Tango", kind=None)
        ask(s, "uc_plain", NOW - 3 * DAY)
        project(s, "uc_priv", "Secret sierra", private=True, lead=mia)
        staged(s, "uc_priv", ("doing", SOON))
        ask(s, "uc_priv", NOW - 5 * DAY)
        s.add_project_member("uc_priv", mia)

        print("== the lines of a pass ==")
        report.rebuild_all(s)
        project(s, "uc_late", "Aardvark")                      # made after the pass
        got, response = await health(root)
        rows = by_id(got)
        at = got.get("at")
        ck("the page says as of when", bool(at) and abs(datetime.fromisoformat(at) - NOW) < timedelta(minutes=5), at)
        ck("on track, with nothing against it", line(rows, "uc_alpha") == FINE, rows.get("uc_alpha"))
        ck("its row: merged this week, the next milestone with no date, this week's spend",
           {k: (rows.get("uc_alpha") or {}).get(k) for k in ("merged", "milestone", "spend", "state_words")}
           == {"merged": 1, "milestone": {"name": "Alpha one", "target": None},
               "spend": {"cost_usd": 2.5, "unpriced": 1}, "state_words": "on track"}, rows.get("uc_alpha"))
        ck("a passed target is slipping, and the row has the date",
           line(rows, "uc_past") == PAST and rows["uc_past"]["milestone"]
           == {"name": "Overdue", "target": (TODAY - 2 * DAY).isoformat()}, rows.get("uc_past"))
        ck("an old blocking question is stuck, by the oldest one",
           line(rows, "uc_asked") == ("stuck", "Blocking question open 3 days"), rows.get("uc_asked"))
        ck("a question that is not blocking, closed or not the project's does not count",
           line(rows, "uc_unasked") == FINE, rows.get("uc_unasked"))
        for uid, label in (("uc_still", "a repeated stage is no move"),
                           ("uc_old", "no move recorded: counted from the project's creation")):
            state, reason = line(rows, uid)
            ck(label, state == "stuck" and reason.startswith("No ticket moved in ")
               and reason.endswith(" working days") and int(reason.split()[4]) >= 18, (state, reason))
        ck("a project made today with no move is not stuck", line(rows, "uc_new") == FINE, rows.get("uc_new"))
        ck("finished, by its status", line(rows, "uc_done") == ("on_track", "Finished"), rows.get("uc_done"))
        ck("kept for later", line(rows, "uc_later") == ("on_track", "Kept for later"), rows.get("uc_later"))
        ck("finished, by the crew", line(rows, "uc_handed") == ("on_track", "Finished"), rows.get("uc_handed"))
        ck("every ticket done, not closed: on track, asking for the close",
           line(rows, "uc_complete") == COMPLETE, rows.get("uc_complete"))
        ck("only a canceled ticket is not done work: not started",
           line(rows, "uc_dropped") == NOT_STARTED, rows.get("uc_dropped"))
        ck("tickets only to do or canceled: not started", line(rows, "uc_todo") == NOT_STARTED, rows.get("uc_todo"))
        ck("no ticket: not started, no milestone, nothing merged or spent",
           line(rows, "uc_empty") == NOT_STARTED
           and [rows["uc_empty"][k] for k in ("merged", "milestone", "spend")]
           == [0, None, {"cost_usd": 0, "unpriced": 0}], rows.get("uc_empty"))
        ck("a pace that lands before the target, counting the next milestone's tickets only",
           line(rows, "uc_pace") == FINE, rows.get("uc_pace"))
        state, reason = line(rows, "uc_slow")
        ck("a pace that lands after it",
           state == "slipping" and reason.startswith("At this pace it lands "), (state, reason))
        ck("a merge 8 days ago is outside the pace", line(rows, "uc_stale") == NO_MERGE, rows.get("uc_stale"))
        ck("a second merge of a ticket is not counted in the pace", line(rows, "uc_again") == NO_MERGE,
           rows.get("uc_again"))
        ck("the pass rate against a week 4 back",
           line(rows, "uc_rate4") == ("slipping", "First-round pass rate fell from 100% to 0%"),
           rows.get("uc_rate4"))
        ck("a week 5 back is not held against it", line(rows, "uc_rate5") == FINE, rows.get("uc_rate5"))
        upcoming = (rows.get("uc_next") or {}).get("milestone") or {}
        clean = cleaner(s.get_handover("uc_next"))(words)
        ck("the next milestone: the first by position that is not done and has an open ticket",
           upcoming.get("target") == (TODAY + 400 * DAY).isoformat()
           and upcoming.get("name", "").startswith("Ship "), upcoming)
        ck("its name as the project page words it, with no folder of the crew's machine",
           upcoming.get("name") == clean and "/Users/someone" not in upcoming.get("name", "")
           and "/Users/someone" not in response.text, upcoming)
        ck("a project made after the pass: no state, and why",
           rows.get("uc_late") == {"project": {"id": "uc_late", "name": "Aardvark"}, "state": None,
                                   "state_words": None, "reason": "Figures come with the next pass",
                                   "merged": None, "milestone": None, "spend": None}, rows.get("uc_late"))
        ck("a project that is no software factory one has no line", "uc_plain" not in rows, sorted(rows))

        states = [r["state"] for r in got.get("rows", [])]
        ranks = [("stuck", "slipping", "on_track", None).index(x) for x in states]
        ck("stuck first, then slipping, then on track, then the one with no state",
           ranks == sorted(ranks) and set(states) == {"stuck", "slipping", "on_track", None}, states)
        names = {state: [r["project"]["name"] for r in got.get("rows", []) if r["state"] == state]
                 for state in ("stuck", "slipping", "on_track")}
        ck("by name within a state, whatever its case",
           all(v == sorted(v, key=str.casefold) and v for v in names.values())
           and names["stuck"] == ["Charlie", "echo", "Foxtrot", "Secret sierra"], names)

        other, _ = await health(root, from_=(MONDAY - timedelta(weeks=20)).isoformat(),
                                to=(MONDAY - timedelta(weeks=15)).isoformat())
        ck("whatever range is picked: the same lines, this week's merges and spend", other == got,
           (other.get("rows") or [other])[:3])

        print("== who reads which line ==")
        k_bo = key(s, "khbo", ["read"], person=bo)
        k_mia = key(s, "khmia", ["read"], person=mia)
        mine, response = await health(root, k_bo)
        factory = sum(p["kind"] == "software_factory" for p in s.list_projects())
        ck("someone not on a private project reads no line of it, and it is not counted",
           "uc_priv" not in by_id(mine) and len(mine["rows"]) == len(got["rows"]) - 1 == factory - 1,
           (len(mine.get("rows", [])), len(got.get("rows", [])), factory))
        ck("and its name is nowhere in the answer", "Secret sierra" not in response.text
           and "uc_priv" not in response.text)
        theirs, _ = await health(root, k_mia)
        ck("its member reads it", line(by_id(theirs), "uc_priv") == ("stuck", "Blocking question open 5 days")
           and len(theirs["rows"]) == len(mine["rows"]) + 1, by_id(theirs).get("uc_priv"))
        one, _ = await health(root, k_bo, scope="project:uc_alpha")
        ck("one project in scope: its line alone", [r["project"]["id"] for r in one.get("rows", [])]
           == ["uc_alpha"], one)
        led, _ = await health(root, k_bo, scope="mine")
        ck("mine: the lines of my projects", sorted(by_id(led)) == ["uc_alpha", "uc_asked"], sorted(by_id(led)))
        r = (await health(root, k_bo, scope="project:uc_priv"))[1]
        ck("a private project asked for by name is unknown", r.status_code == 404
           and "Secret sierra" not in r.text, f"{r.status_code} {r.text[:200]}")

        print("== the next pass ==")
        statements, own = pass_statements(s)
        milestone_reads = [x for x in statements if "FROM milestones " in x]
        ck("the health lines read nothing of their own, and the pass reads the milestones twice, as before them",
           statements and not own and len(milestone_reads) == 2, (own, milestone_reads))
        again, _ = await health(root)
        ck("the project made since has its line", line(by_id(again), "uc_late") == NOT_STARTED,
           by_id(again).get("uc_late"))
        s.delete_project("uc_alpha")
        gone, _ = await health(root)
        ck("a project deleted since the pass has no line", "uc_alpha" not in by_id(gone), sorted(by_id(gone)))


# ── what counts as a move (the page says so under the table) ──────────────────
def moves_of(s, uid) -> list:
    return [(c["ticket"], c["value"]) for c in s.all_stage_changes([uid])]


def linear_issue(ident, kind):
    return {"id": ident, "identifier": ident.upper(), "title": ident, "url": f"https://linear.app/i/{ident}",
            "sortOrder": 1.0, "state": {"name": kind, "type": kind}}


def github_issue(number, closed=None, label=False):
    return {"id": f"gh{number}", "number": number, "title": f"gh{number}",
            "url": f"https://github.com/acme/web/issues/{number}",
            "state": "CLOSED" if closed else "OPEN", "stateReason": closed,
            "labels": {"nodes": [{"name": github_tickets.IN_PROGRESS}] if label else []}}


async def by_hand(s, root, uid, tracker, sync, set_issues, ids):
    """`ids` are three tickets the tracker holds: two Tares has in a stage and one it has not."""
    staged_one, staged_two, plain = ids
    set_issues({})
    await sync(s, uid)
    have = {t["external_id"]: t["id"] for t in s.list_tickets(uid)}
    ck(f"{tracker}: the sync brought the tickets", set(have) == set(ids), sorted(have))
    for ext in (staged_one, staged_two):
        s.add_ticket_history(have[ext], uid, "stage", "doing", None, None, None, LONG_AGO)
        s.update_ticket(have[ext], stage="doing")
    before = moves_of(s, uid)

    async def now():
        report.rebuild_all(s)
        got, _ = await health(root, scope=f"project:{uid}")
        return line(by_id(got), uid)

    set_issues({plain: "started", staged_one: "todo"})
    await sync(s, uid)
    set_issues({plain: "done", staged_one: "started"})
    await sync(s, uid)
    set_issues({plain: "todo"})
    await sync(s, uid)
    set_issues({plain: "canceled"})
    await sync(s, uid)
    ck(f"{tracker}: started, moved back, reopened by hand, and a ticket with no stage closed: no move",
       moves_of(s, uid) == before, moves_of(s, uid))
    state, reason = await now()
    ck(f"{tracker}: so the project reads stuck",
       state == "stuck" and reason.startswith("No ticket moved in "), (state, reason))
    set_issues({staged_one: "done"})
    await sync(s, uid)
    new = [m for m in moves_of(s, uid) if m not in before]
    ck(f"{tracker}: closing a ticket Tares has in a stage is a move", new == [(have[staged_one], None)], new)
    state, reason = await now()
    ck(f"{tracker}: and the project no longer reads stuck", state != "stuck", (state, reason))
    set_issues({staged_one: "done", staged_two: "canceled"})
    await sync(s, uid)
    new = [m for m in moves_of(s, uid) if m not in before]
    ck(f"{tracker}: so is canceling one", sorted(new) == sorted([(have[staged_one], None),
                                                                (have[staged_two], None)]), new)


async def moved_by_hand():
    real = (linear.fetch_issues, linear.fetch_milestones, github_tickets.fetch)
    async with cell() as (s, root, bare):
        print("== moved by hand in Linear ==")
        project(s, "uc_linear", "On Linear", made=LONG_AGO)
        s.set_project_linear("uc_linear", {"id": "lp1", "name": "On Linear", "url": "https://linear.app/p/lp1"})
        kinds = {"todo": "unstarted", "started": "started", "done": "completed", "canceled": "canceled"}
        held = {}

        def set_linear(states):
            held["issues"] = [linear_issue(i, kinds[states.get(i, "todo")]) for i in ("l1", "l2", "l3")]

        async def issues(store, _):
            return held["issues"]

        async def no_milestones(store, _):
            return []

        linear.fetch_issues, linear.fetch_milestones = issues, no_milestones
        try:
            await by_hand(s, root, "uc_linear", "Linear", linear.sync_project, set_linear, ("l1", "l2", "l3"))
        finally:
            linear.fetch_issues, linear.fetch_milestones = real[:2]

        print("== moved by hand in GitHub Issues ==")
        project(s, "uc_issues", "On GitHub", made=LONG_AGO)
        s.set_project_github("uc_issues", {"repo": "acme/web", "issue_label": "tares:web"})

        def set_github(states):
            made = {"todo": {}, "started": {"label": True}, "done": {"closed": "COMPLETED"},
                    "canceled": {"closed": "NOT_PLANNED"}}
            held["github"] = [github_issue(n, **made[states.get(f"gh{n}", "todo")]) for n in (1, 2, 3)]

        async def fetch(store, link):
            return {"nameWithOwner": "acme/web", "url": None, "credential": "app"}, [], held["github"]

        github_tickets.fetch = fetch
        try:
            await by_hand(s, root, "uc_issues", "GitHub Issues", github_tickets.sync_project, set_github,
                          ("gh1", "gh2", "gh3"))
        finally:
            github_tickets.fetch = real[2]

        print("== a pull request merged on GitHub ==")
        project(s, "uc_pull", "Pull", made=LONG_AGO)
        s.set_handover("uc_pull", [{"path": "/w/a", "name": "acme/web"}], None, None, NOW)
        tid = staged(s, "uc_pull", ("review", LONG_AGO))
        s.update_ticket(tid, pr={"url": "https://github.com/acme/web/pull/9", "number": 9, "repo": "acme/web",
                                 "head": "aaaaaaa", "ci": "success"})
        staged(s, "uc_pull", ("doing", LONG_AGO))
        report.rebuild_all(s)
        got, _ = await health(root, scope="project:uc_pull")
        ck("with its merge not seen yet the project reads stuck",
           line(by_id(got), "uc_pull")[0] == "stuck", got)
        read_pr = factory_github.read_pr

        async def merged(store_, repo, number, prev=None):
            return {**(prev or {}), "repo": repo, "number": number, "state": "closed", "merged": True,
                    "checked_at": datetime.now(timezone.utc).isoformat()}

        factory_github.read_pr = merged
        try:
            await factory_api._shared(s, "uc_pull")
        finally:
            factory_github.read_pr = read_pr
        report.rebuild_all(s)
        got, _ = await health(root, scope="project:uc_pull")
        row = by_id(got).get("uc_pull") or {}
        ck("the background sync records the merge, and that is a move",
           row.get("state") == "on_track" and row.get("merged") == 1, row)


def main():
    stuck_by_a_question()
    stuck_by_no_move()
    slipping_by_target_and_pace()
    slipping_by_pass_rate()
    one_reason()
    asyncio.run(records())
    asyncio.run(moved_by_hand())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


main()
