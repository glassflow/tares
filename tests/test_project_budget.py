"""A project's monthly budget (TR-1684): set, change and clear it, where the month stands against
it (budget.month_status), and what follows from that (budget.run_pass and budget.set_budget).

Covered: the three columns and their revision; what a budget may be; ok, warning and over at their
boundaries; what counts for a month; usage between two times, from the rows and from the hourly
totals, and of some projects alone; one desk question for each crossing, closed when the project is
no longer over, and when the desk is read for it; a new month; failures that leave the rest going;
the monthly spend the pass keeps, three past months a pass; what the screens show from it, with no
reply read; the Report's budget section and Home's rows; over HTTP who may set a budget, what is
refused, and what the project page, Home and the Report answer to whom; and that the pass and a
change of a budget run the same statements at 5025 replies as at 25, none on session_lines.

Plain:                python tests/test_project_budget.py
With the Postgres harness (every Store keeps its state in Postgres):
    TARES_TEST_PG=postgresql://postgres:pg@localhost:5432/postgres PYTHONPATH=tests/pg_harness:. \\
        python tests/test_project_budget.py
"""
import asyncio
import contextlib
import io
import math
import os
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()

from alembic import command  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import event, insert, inspect, select, update  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from session_helpers import seed_link, seed_station, seed_usage, set_cols, wait_usage_ready  # noqa: E402
from tares import budget, report  # noqa: E402
from tares import claude_usage_hourly as hourly  # noqa: E402
from tares.factory_projects import Projects  # noqa: E402
from tares.session_store.tables import projects, session_usage  # noqa: E402
from tares.store import Store, now_utc  # noqa: E402

P = F = 0
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
FIRST = datetime(2026, 12, 1, tzinfo=timezone.utc)
SECOND = timedelta(seconds=1)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def near(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def new_store():
    return Store(os.path.join(tempfile.mkdtemp(prefix="tares-budget-"), "t"))


def project(s, uid, usd=None):
    s.create_project(uid, uid, status="active")
    if usd is not None:
        s.set_project_budget(uid, usd)
    return uid


_n = 0


def spend(s, uid, cost, at=FIRST + timedelta(days=2), session=None):
    """One reply stamped with the project `uid`; `cost` None is a reply with no price."""
    global _n
    _n += 1
    seed_usage(s, session or f"s-{uid}", f"m{_n}", project=uid, replied_at=at, cost_usd=cost)


def status(s, uid, now=NOW):
    return budget.month_status(s, s.list_projects(), now=now).get(uid)


def stored(s, uid):
    return s.get_project(uid)["budget_usd"]


def refused(s, uid, value):
    try:
        s.set_project_budget(uid, value)
    except ValueError as e:
        return "above 0" in str(e)
    except Exception as e:  # noqa: BLE001 - the wrong error type is a failure, reported below
        print(f"       {type(e).__name__}: {e}")
    return False


def set_change_clear():
    print("== set, change and clear ==")
    s = new_store()
    uid = project(s, "uc_a")
    before = s.get_project(uid)
    ck("a new project has no budget", before["budget_usd"] is None, before)
    s.set_project_budget(uid, 250)
    ck("a budget is set, and read back as a float",
       stored(s, uid) == 250.0 and isinstance(stored(s, uid), float), repr(stored(s, uid)))
    ck("every way of reading the row has it",
       s.list_projects()[0]["budget_usd"] == 250.0 and Projects(s).get(uid)["budget_usd"] == 250.0
       and s.get_project_by_name(uid)["budget_usd"] == 250.0)
    s.set_project_budget(uid, 99.5)
    ck("it is changed", stored(s, uid) == 99.5, stored(s, uid))
    ck("setting it does not move updated_at", s.get_project(uid)["updated_at"] == before["updated_at"],
       (before["updated_at"], s.get_project(uid)["updated_at"]))
    other = project(s, "uc_b", 10)
    s.set_project_budget(uid, None)
    ck("None clears it", stored(s, uid) is None, stored(s, uid))
    ck("and leaves another project's alone", stored(s, other) == 10.0, stored(s, other))
    s.set_project_budget("uc_nobody", 5)
    ck("an unknown project is left as unknown, as for the icon", s.get_project("uc_nobody") is None
       and len(s.list_projects()) == 2, s.list_projects())

    print("== what is no budget ==")
    s.set_project_budget(uid, 40)
    for label, value in (("0", 0), ("0.0", 0.0), ("a negative number", -1), ("NaN", float("nan")),
                         ("infinity", float("inf")), ("minus infinity", float("-inf")),
                         ("True", True), ("False", False), ("a string", "10"), ("an empty string", ""),
                         ("a Decimal", Decimal("10")), ("a list", [10]),
                         ("a number too long for a float", 10 ** 400)):
        ck(f"{label} is refused with a ValueError", refused(s, uid, value))
        ck(f"{label} changes nothing", stored(s, uid) == 40.0, stored(s, uid))
        s.set_project_budget(uid, 40)

    print("== the desk columns stay out of the project row ==")
    with s.sessions_db.begin() as c:
        c.execute(update(projects).where(projects.c.id == uid).values(
            budget_asked_month="2026-12", budget_desk_item="desk_1"))
        kept = c.execute(select(projects.c.budget_asked_month, projects.c.budget_desk_item)
                         .where(projects.c.id == uid)).one()
    ck("the table holds them", tuple(kept) == ("2026-12", "desk_1"), kept)
    for where, row in (("get_project", s.get_project(uid)), ("list_projects", s.list_projects()[0]),
                       ("the API's card", Projects(s).get(uid))):
        ck(f"{where} does not return them",
           not {"budget_asked_month", "budget_desk_item"} & set(row), sorted(row))


def states():
    print("== ok, warning, over ==")
    s = new_store()
    uid = project(s, "uc_a", 100)
    st = status(s, uid)
    ck("a budget with no replies is ok, all of it left", st == {
        "month": "2026-12", "budget_usd": 100.0, "spent_usd": 0.0, "left_usd": 100.0,
        "state": "ok", "unpriced": 0}, st)
    spend(s, uid, 30.0)
    st = status(s, uid)
    ck("30 of 100 is ok, 70 left", st["state"] == "ok" and near(st["spent_usd"], 30)
       and near(st["left_usd"], 70), st)
    spend(s, uid, 55.0, session="another")
    st = status(s, uid)
    ck("85 of 100 over two sessions is a warning, 15 left", st["state"] == "warning"
       and near(st["spent_usd"], 85) and near(st["left_usd"], 15), st)
    spend(s, uid, 40.0)
    st = status(s, uid)
    ck("125 of 100 is over", st["state"] == "over" and near(st["spent_usd"], 125), st)
    ck("and left is 0, never below", st["left_usd"] == 0.0, st)
    s.set_project_budget(uid, 1000)
    ck("a raised budget is ok at once", status(s, uid)["state"] == "ok", status(s, uid))
    s.set_project_budget(uid, 140)
    ck("a lowered one is a warning at once", status(s, uid)["state"] == "warning", status(s, uid))
    s.set_project_budget(uid, None)
    ck("a cleared one has no status", status(s, uid) is None, status(s, uid))

    print("== the boundaries ==")
    for name, usd, costs, want in (
            ("just under 80%", 100, [79.999999], "ok"),
            ("exactly 80%", 100, [80.0], "warning"),
            ("just under 100%", 100, [99.999999], "warning"),
            ("exactly 100%", 100, [100.0], "over"),
            ("80% as a sum that floats put a hair under", 1.0, [0.1] * 8, "warning"),
            ("100% as a sum that floats put a hair under", 1.0, [0.1] * 10, "over"),
            ("80% of a budget whose 80% floats put a hair over", 3.0, [2.4], "warning"),
            ("nothing spent of the smallest of budgets", 1e-12, [], "ok")):
        u = project(s, "uc_" + name, usd)
        for c in costs:
            spend(s, u, c)
        st = status(s, u)
        ck(f"{name} is {want}", st["state"] == want, st)
        if want == "over":
            ck(f"{name}: nothing left", st["left_usd"] == 0.0, st)


def what_counts():
    print("== what counts ==")
    s = new_store()
    uid = project(s, "uc_a", 100)
    spend(s, uid, 500.0, at=FIRST - SECOND)                       # last month's last second
    spend(s, uid, 70.0, at=FIRST - timedelta(days=20))
    spend(s, uid, None, at=FIRST - timedelta(days=1))
    st = status(s, uid)
    ck("last month's replies are not counted", st["spent_usd"] == 0.0 and st["unpriced"] == 0, st)
    spend(s, uid, 2.0, at=FIRST)
    ck("a reply at the 1st, 00:00 UTC, is", near(status(s, uid)["spent_usd"], 2), status(s, uid))
    spend(s, uid, 9.0, session="no-time")
    set_cols(s, "session_usage", [session_usage.c.session == "no-time"], replied_at=None)
    ck("a reply with no time is in no month", near(status(s, uid)["spent_usd"], 2), status(s, uid))
    spend(s, uid, None)
    spend(s, uid, None)
    st = status(s, uid)
    ck("replies with no price are counted apart and add nothing",
       st["unpriced"] == 2 and near(st["spent_usd"], 2), st)

    seed_station(s, "built", "alpha-build", role="builder", project=uid)
    seed_usage(s, "built", "b1", replied_at=FIRST + SECOND, cost_usd=3.0)
    seed_link(s, uid, "mine")
    seed_usage(s, "mine", "w1", replied_at=FIRST + SECOND, cost_usd=4.0)
    seed_station(s, "crew", "alpha-review", role="reviewer")
    seed_link(s, uid, "crew")
    seed_usage(s, "crew", "c1", replied_at=FIRST + SECOND, cost_usd=50.0)
    st = status(s, uid)
    ck("a builder's replies and a linked session's count, a crew station's unstamped do not",
       near(st["spent_usd"], 9), st)

    other = project(s, "uc_b", 10)
    free = project(s, "uc_free")
    spend(s, other, 9.0)
    spend(s, free, 5.0)
    calls = []
    real = s.usage_by_project
    with mock.patch.object(s, "usage_by_project", lambda *a, **k: calls.append(1) or real(*a, **k)):
        got = budget.month_status(s, s.list_projects(), now=NOW)
    ck("each project has its own spend", near(got[uid]["spent_usd"], 9)
       and near(got[other]["spent_usd"], 9) and got[other]["state"] == "warning", got)
    ck("a project with no budget is absent", set(got) == {uid, other}, sorted(got))
    ck("one usage query for all of them", len(calls) == 1, len(calls))
    one = budget.month_status(s, [s.get_project(other)], now=NOW)
    ck("only the projects asked about are answered", set(one) == {other}, sorted(one))

    print("== the same from the hourly totals ==")
    raw = budget.month_status(s, s.list_projects(), now=NOW)
    ck("the totals were not built so far", not hourly.ready(s))
    hourly.fill(s)
    ck("and now they are", hourly.ready(s))
    kept = budget.month_status(s, s.list_projects(), now=NOW)
    ck("the status is the same", set(kept) == set(raw) and all(
        kept[u]["state"] == raw[u]["state"] and kept[u]["unpriced"] == raw[u]["unpriced"]
        and near(kept[u]["spent_usd"], raw[u]["spent_usd"]) for u in raw), (raw, kept))

    print("== the month ==")
    with mock.patch.object(budget, "now_utc", lambda: NOW):
        got = budget.month_status(s, s.list_projects())
    ck("with no time given it is the current month", got == kept, got)
    behind = datetime(2026, 12, 31, 22, 0, tzinfo=timezone(timedelta(hours=-5)))   # 03:00 on Jan 1 UTC
    st = status(s, uid, now=behind)
    ck("the month is the UTC one, and a new one starts at nothing",
       st["month"] == "2027-01" and st["spent_usd"] == 0.0 and st["state"] == "ok", st)

    print("== no budget anywhere ==")
    for u in (uid, other):
        s.set_project_budget(u, None)
    with mock.patch.object(s, "usage_by_project", side_effect=AssertionError("usage was read")) as q:
        try:
            got, none = budget.month_status(s, s.list_projects(), now=NOW), budget.month_status(s, [])
        except AssertionError as e:
            got = none = str(e)
    ck("no budgeted project gives {}", got == {} and none == {}, (got, none))
    ck("and reads no usage", q.call_count == 0, q.call_count)


def factory(s, uid, usd=None, name=None, lead=None, status="active"):
    """A software factory project, the kind a budget is set on."""
    s.create_project(uid, name or uid, status=status, lead_person_id=lead)
    s.set_project_kind(uid, "software_factory")
    if usd is not None:
        s.set_project_budget(uid, usd)
    return uid


def person(s, name, **kw):
    return s.create_person(name, email=f"{name.lower()}@example.com", **kw)["id"]


def items(s, uid):
    """The project's desk items, open or not, in the order they were added."""
    return sorted(s.list_desk(None, uid), key=lambda d: d["number"])


def states_of(s, uid):
    return [d["state"] for d in items(s, uid)]


def mark(s, uid):
    row = s.budget_projects(uid)
    return (row[0]["budget_asked_month"], row[0]["budget_desk_item"]) if row else (None, None)


def printed(fn):
    """(what `fn` printed, the exception it raised or None)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - handed to the check
            return out.getvalue(), e
    return out.getvalue(), None


def queries(s, fn):
    """The (since, until, projects) of every usage query `fn` makes."""
    seen, real = [], s.usage_by_project

    def spy(since=None, until=None, projects=None):
        seen.append((since, until, None if projects is None else sorted(projects)))
        return real(since=since, until=until, projects=projects)

    with mock.patch.object(s, "usage_by_project", spy):
        fn()
    return seen


def of(year, month, *ids):
    """The usage query of one month for the projects `ids`, as `queries` gives it."""
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    return start, budget.next_month(start), sorted(ids)


def entry(usd, unpriced, final, at=None):
    """A month as `report.budgets` keeps it; `at` for what was this month when it was read."""
    out = {"spent_usd": usd, "unpriced": unpriced, "final": final}
    return out if at is None else {**out, "at": at.isoformat()}


def usage_windows():
    print("== usage from one time up to another ==")
    s = new_store()
    a, b = project(s, "uc_a"), project(s, "uc_b")
    h = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
    m, hr = timedelta(minutes=1), timedelta(hours=1)
    times = [h - 2 * hr, h - SECOND, h, h + 15 * m, h + 30 * m, h + hr - SECOND, h + hr,
             h + hr + 20 * m, h + 3 * hr]
    replies = []
    for i, at in enumerate(times):   # a power of two each: a sum names exactly the replies in it
        replies.append((a, float(2 ** i), at))
    replies += [(a, None, h + 45 * m), (b, 7.0, h + 10 * m)]
    for u, cost, at in replies:
        spend(s, u, cost, at=at)
    spend(s, a, 4096.0, session="never")
    set_cols(s, "session_usage", [session_usage.c.session == "never"], replied_at=None)
    replies.append((a, 4096.0, None))
    ist = timezone(timedelta(hours=5, minutes=30))
    points = [None, h - 3 * hr, h - 2 * hr, h - SECOND, h, h + 10 * m, h + 15 * m,
              h + 15 * m + SECOND, h + 30 * m, h + hr - SECOND, h + hr, h + hr + 20 * m,
              h + 2 * hr, h + 4 * hr, (h + 30 * m).astimezone(ist)]

    def want(since, until):
        got = {}
        for u, cost, at in replies:
            if at is None:
                if since is not None or until is not None:
                    continue
            elif (since is not None and at < since) or (until is not None and at >= until):
                continue
            n, total, un = got.get(u, (0, 0.0, 0))
            got[u] = (n + 1, total + (cost or 0.0), un + (cost is None))
        return got

    def wrong():
        bad = []
        for since in points:
            for until in points:
                got = {r["project"]: (r["replies"], r["cost_usd"], r["unpriced_replies"])
                       for r in s.usage_by_project(since=since, until=until) if r["kind"] == "project"}
                if got != want(since, until):
                    bad.append((str(since), str(until), got, want(since, until)))
        return bad

    ck("the totals are not built yet", not hourly.ready(s))
    bad = wrong()
    ck(f"from the rows, all {len(points) ** 2} windows add exactly their replies", not bad, bad[:2])
    hourly.fill(s)
    ck("the totals are built", hourly.ready(s))
    bad = wrong()
    ck(f"from the hourly totals, all {len(points) ** 2} windows add exactly their replies",
       not bad, bad[:2])


def usage_of_some():
    print("== usage of some projects alone ==")
    s = new_store()
    # the deleted private project's id sorts first, so it would be a linked session's lowest
    gone, a, b, c = (project(s, u) for u in ("uc_0gone", "uc_a", "uc_b", "uc_c"))
    h = datetime(2026, 12, 3, 10, tzinfo=timezone.utc)
    m, hr = timedelta(minutes=1), timedelta(hours=1)
    n = []

    def reply(session, cost, stamp=None, at=h):
        n.append(1)
        seed_usage(s, session, f"f{len(n)}", project=stamp, replied_at=at, cost_usd=cost,
                   input_tokens=len(n), output_tokens=2 * len(n))

    reply("lone", 1.0, stamp=a)                       # stamped, linked to nothing
    seed_station(s, "build", "x-build", role="builder", project=a)
    seed_link(s, c, "build")
    reply("build", 2.0)                               # a builder's: its station's project
    reply("build", 4.0, stamp=b)                      # the stamp wins over the station
    seed_station(s, "placed", "x-review", role="reviewer", project=b)
    reply("placed", 8.0)                              # a crew station with a project: that one
    seed_station(s, "crew", "y-review", role="reviewer")
    seed_link(s, a, "crew")
    reply("crew", 16.0)                               # a crew station with none: no project
    reply("crew", 32.0, stamp=c)
    seed_link(s, b, "both")
    seed_link(s, a, "both")
    reply("both", 64.0)                               # worked in a and b: the lowest, a
    reply("both", 128.0, stamp=b)
    seed_link(s, c, "bc")
    seed_link(s, b, "bc")
    reply("bc", 256.0)                                # b
    seed_link(s, gone, "was")
    seed_link(s, c, "was")
    reply("was", 512.0)                               # the private one's, and stays so when it goes
    seed_link(s, gone, "only")
    reply("only", 1024.0)                             # nobody's
    reply("old", 2048.0, stamp=gone)
    seed_station(s, "plain", "mine", role=None)
    seed_link(s, b, "plain")
    reply("plain", 4096.0)                            # a station with no role or project: b
    reply("free", 8192.0)
    reply("both", None, at=h + 20 * m)                # a, with no price
    reply("both", 3.0, at=h + 20 * m)
    reply("bc", 5.0, at=h + 2 * hr + 5 * m)
    reply("build", 7.0, at=h - SECOND)
    seed_usage(s, "no-time", "nt", project=c, replied_at=h, cost_usd=9.0)
    set_cols(s, "session_usage", [session_usage.c.session == "no-time"], replied_at=None)
    s.set_project_scope(gone, "private")
    s.delete_project(gone)
    reply("was", 16384.0)                             # recorded after: no longer through it, c

    sets = [[a], [b], [c], [gone], [a, b], [a, c], [b, c], [gone, a, b, c], ["uc_nobody"],
            [c, c, "uc_nobody"]]
    windows = [(None, None), (h, None), (None, h + hr), (h + 10 * m, h + 2 * hr + 10 * m),
               (h - hr, h + 3 * hr), (h + 10 * m, h + 30 * m)]

    def rows(got):
        return sorted((tuple(sorted(r.items())) for r in got), key=str)

    def wrong():
        bad = []
        for since, until in windows:
            every = s.usage_by_project(since=since, until=until)
            for ids in sets:
                got = rows(s.usage_by_project(since=since, until=until, projects=ids))
                want = rows([r for r in every if r["project"] in ids])
                if got != want:
                    bad.append((str(since), str(until), ids, got, want))
        return bad

    def cost(uid):
        return sum(r["cost_usd"] for r in s.usage_by_project(projects=[uid]))

    for built in (False, True):
        if built:
            hourly.fill(s)
        source = "the hourly totals" if built else "the rows"
        ck(f"from {source}: the totals are {'' if built else 'not '}built", hourly.ready(s) is built)
        bad = wrong()
        ck(f"from {source}, {len(sets) * len(windows)} answers for some projects are the whole answer's "
           "rows for them", not bad, bad[:1])
        with statements() as seen:
            s.usage_by_project(since=h + 10 * m, until=h + 2 * hr + 10 * m, projects=[a])
        reads = [x for x in seen if "session_usage" in x]
        # only the union itself: the outer query's own cut (after `) AS src`) must not stand in for a part's
        union = reads[0].split(") AS src")[0] if len(reads) == 1 else ""
        parts = union.split(" UNION ALL ") if union else []
        # every part of the one statement holds the cut: the project asked for, or a session linked
        # to it. The hourly path has its whole hours and the two partial hours from the rows, each
        # as the two parts of _may_count_for; the rows path has the window as those two.
        cut = [x for x in parts if x.count(".project IN") + x.count(".session IN") > 0]
        ck(f"from {source}: one statement, and each of its {len(parts)} parts is cut to the project asked "
           "(its stamp or a linked session) in SQL",
           len(reads) == 1 and len(parts) >= (6 if built else 2) and len(cut) == len(parts), reads)
        got = {u: cost(u) for u in (a, b, c)}
        ck(f"from {source}: each reply counts for the one project it counted for before",
           got == {a: 1.0 + 2 + 64 + 3 + 7, b: 4.0 + 8 + 128 + 256 + 4096 + 5, c: 32.0 + 9 + 16384}, got)
    with mock.patch.object(s.sessions_db, "read", side_effect=AssertionError("queried")):
        out, err = printed(lambda: n.append(s.usage_by_project(projects=[])))
    ck("no project asked about: [] and no query", err is None and n[-1] == [], (err, n[-1]))


def the_question():
    print("== 80%, then 100%: one question ==")
    s = new_store()
    lee = person(s, "Lee")
    uid = factory(s, "uc_a", 100, name="Shop", lead=lee)
    t = [NOW + timedelta(minutes=5 * i) for i in range(40)]
    spend(s, uid, 85.0)
    budget.run_pass(s, t[0])
    ck("at 85% the project warns", status(s, uid)["state"] == "warning", status(s, uid))
    ck("and nothing is asked or marked", items(s, uid) == [] and mark(s, uid) == (None, None),
       (items(s, uid), mark(s, uid)))
    spend(s, uid, 20.0)
    spend(s, uid, None)
    budget.run_pass(s, t[1])
    got = items(s, uid)
    ck("at 105% it is over", status(s, uid)["state"] == "over", status(s, uid))
    ck("and one question is on the desk", len(got) == 1, got)
    d = got[0]
    ck("open, not blocking, about no ticket, to the lead",
       d["state"] == "open" and d["blocking"] is False and d["tickets"] == [] and d["assumptions"] == []
       and d["blocks"] == "" and d["to_person_id"] == lee and d["station"] is None, d)
    ck("asked by the budget pass", d["asked_by"] == budget.ASKER and budget.is_ours(d), d)
    ck("the question says the figures, API-equivalent, the project and the month", d["question"] == (
        "Budget reached: $105.00 spent of $100.00 (API-equivalent) on Shop in December 2026. "
        "Raise the budget or keep it?"), d["question"])
    ck("the two choices", d["options"] == ["Raise the budget in the project's settings",
                                           "Keep the budget as it is"], d["options"])
    ck("the context says what the figures are, that nothing stops, and what is not counted",
       "Both figures are API-equivalent" in d["context"] and "Nothing stops at 100%" in d["context"]
       and "$105.00 of its $100.00 budget for December 2026" in d["context"]
       and d["context"].endswith("1 reply has no price and is not counted."), d["context"])
    words = " ".join([d["question"], d["context"], d["recommendation"], d["why"], *d["options"]])
    ck("with no em dash", "—" not in words, words)
    ck("the project is marked with the month and the item", mark(s, uid) == ("2026-12", d["id"]),
       mark(s, uid))
    for i in (2, 3, 4):
        budget.run_pass(s, t[i])
    ck("more passes ask nothing more", states_of(s, uid) == ["open"], states_of(s, uid))
    got = budget.set_budget(s, uid, 101, t[5])
    ck("a changed budget that is still under the spend asks nothing more",
       got["state"] == "over" and [x["id"] for x in items(s, uid)] == [d["id"]]
       and states_of(s, uid) == ["open"] and mark(s, uid) == ("2026-12", d["id"]), items(s, uid))

    print("== answered ==")
    s.close_desk_item(d["id"], "answered", None, t[6])
    budget.run_pass(s, t[7])
    budget.set_budget(s, uid, 90, t[8])
    budget.run_pass(s, t[9])
    ck("answered and still over: not asked again", states_of(s, uid) == ["answered"]
       and mark(s, uid) == ("2026-12", d["id"]), (states_of(s, uid), mark(s, uid)))
    before = items(s, uid)[0]
    got = budget.set_budget(s, uid, 500, t[10])
    ck("a raised budget clears the mark", got["state"] == "ok" and mark(s, uid) == (None, None),
       (got, mark(s, uid)))
    ck("and leaves the answered item as it was", items(s, uid) == [before], items(s, uid))

    print("== under, over again, cleared ==")
    budget.set_budget(s, uid, 100, t[11])
    got = items(s, uid)
    ck("a budget lowered under the spend asks at once, with no pass",
       [x["state"] for x in got] == ["answered", "open"] and mark(s, uid) == ("2026-12", got[1]["id"]),
       got)
    budget.set_budget(s, uid, 500, t[12])
    second = items(s, uid)[1]
    ck("raised while it waits: the item is withdrawn, saying why",
       second["state"] == "withdrawn" and second["reason"] == "the project is under its budget again"
       and mark(s, uid) == (None, None), (second, mark(s, uid)))
    spend(s, uid, 400.0)
    budget.run_pass(s, t[13])
    got = items(s, uid)
    ck("crossing the raised budget asks again", [x["state"] for x in got]
       == ["answered", "withdrawn", "open"] and "$505.00 spent of $500.00" in got[2]["question"], got)
    got = budget.set_budget(s, uid, None, t[14])
    third = items(s, uid)[2]
    ck("clearing gives no status", got is None and status(s, uid) is None, got)
    ck("closes the item, saying why", third["state"] == "withdrawn"
       and third["reason"] == "the project has no budget now", third)
    ck("and clears the mark", s.budget_projects(uid) == [], s.budget_projects(uid))
    budget.run_pass(s, t[15])
    ck("and a pass leaves it so", states_of(s, uid) == ["answered", "withdrawn", "withdrawn"],
       states_of(s, uid))
    s.set_project_budget(uid, 50)
    budget.run_pass(s, t[16])
    ck("a pass asks about a budget it finds under the spend", states_of(s, uid)[3:] == ["open"],
       states_of(s, uid))
    s.set_project_budget(uid, None)   # cleared with no sync of its own
    budget.run_pass(s, t[17])
    last = items(s, uid)[3]
    ck("a pass closes the item of a cleared budget and clears the mark",
       last["state"] == "withdrawn" and last["reason"] == "the project has no budget now"
       and s.budget_projects(uid) == [], (last, s.budget_projects(uid)))

    print("== no lead ==")
    lone = factory(s, "uc_lone", 1, name="Lone")
    spend(s, lone, 2.0)
    spend(s, lone, None)
    spend(s, lone, None)
    budget.run_pass(s, t[18])
    d = items(s, lone)[0]
    ck("with no lead the item is addressed to nobody", d["to_person_id"] is None and d["state"] == "open", d)
    ck("two replies with no price are said so",
       d["context"].endswith("2 replies have no price and are not counted."), d["context"])


def new_month():
    print("== a new month ==")
    s = new_store()
    gone, again, told = (factory(s, f"uc_{n}", 100) for n in ("gone", "again", "told"))
    for u in (gone, again, told):
        spend(s, u, 120.0)
    budget.run_pass(s, NOW)
    s.close_desk_item(items(s, told)[0]["id"], "answered", None, NOW)
    answered = items(s, told)[0]
    jan = datetime(2027, 1, 10, 9, tzinfo=timezone.utc)
    for u in (again, told):
        spend(s, u, 130.0, at=jan - timedelta(days=5))
    budget.run_pass(s, jan)
    d = items(s, gone)
    ck("not over in the new month: the item is withdrawn as last month's, the mark cleared",
       [x["state"] for x in d] == ["withdrawn"] and d[0]["reason"] == "a new month started"
       and mark(s, gone) == (None, None), (d, mark(s, gone)))
    d = items(s, again)
    ck("over in it: the old item is withdrawn and a new one asks",
       [x["state"] for x in d] == ["withdrawn", "open"] and d[0]["reason"] == "a new month started"
       and "$130.00 spent of $100.00" in d[1]["question"] and "in January 2027." in d[1]["question"], d)
    ck("marked with the new month", mark(s, again) == ("2027-01", d[1]["id"]), mark(s, again))
    d = items(s, told)
    ck("answered last month and over again: that answer stays, and it is asked once more",
       [x["state"] for x in d] == ["answered", "open"] and d[0] == answered, d)
    budget.run_pass(s, jan + timedelta(minutes=5))
    ck("once", [len(items(s, u)) for u in (gone, again, told)] == [1, 2, 2],
       [states_of(s, u) for u in (gone, again, told)])


def failures():
    print("== a mark that was not written ==")
    s = new_store()
    uid = factory(s, "uc_a", 10)
    spend(s, uid, 12.0)
    with mock.patch.object(s, "set_project_budget_mark", side_effect=RuntimeError("disk full")):
        out, err = printed(lambda: budget.run_pass(s, NOW))
    ck("the pass goes on and logs the project", err is None and "uc_a" in out and "disk full" in out, (out, err))
    ck("the item is there, unmarked", states_of(s, uid) == ["open"] and mark(s, uid) == (None, None),
       (states_of(s, uid), mark(s, uid)))
    budget.run_pass(s, NOW + timedelta(minutes=5))
    ck("the next pass asks nothing twice and marks that item",
       states_of(s, uid) == ["open"] and mark(s, uid) == ("2026-12", items(s, uid)[0]["id"]),
       (states_of(s, uid), mark(s, uid)))
    s.set_project_budget_mark(uid, None, None)
    jan = datetime(2027, 1, 10, tzinfo=timezone.utc)
    spend(s, uid, 11.0, at=jan - timedelta(days=2))
    budget.run_pass(s, jan)
    d = items(s, uid)
    ck("an unmarked item of last month is not taken for this month's",
       [x["state"] for x in d] == ["withdrawn", "open"] and d[0]["reason"] == "a new month started"
       and mark(s, uid) == ("2027-01", d[1]["id"]), (d, mark(s, uid)))

    print("== one project fails ==")
    s = new_store()
    a, b = factory(s, "uc_a", 10), factory(s, "uc_b", 10)
    spend(s, a, 12.0)
    spend(s, b, 12.0)
    real = s.add_desk_item

    def flaky(uid, **kw):
        if uid == a:
            raise RuntimeError("no room")
        return real(uid, **kw)

    with mock.patch.object(s, "add_desk_item", flaky):
        out, err = printed(lambda: budget.run_pass(s, NOW))
    ck("the pass does not raise, and logs which project", err is None and "project uc_a" in out
       and "no room" in out, (out, err))
    ck("the other project is asked", states_of(s, b) == ["open"] and states_of(s, a) == [],
       (states_of(s, a), states_of(s, b)))
    ck("and the spend of both is kept", set(budget.saved(s)["projects"]) == {a, b}, budget.saved(s))
    budget.run_pass(s, NOW + timedelta(minutes=5))
    ck("the next pass asks the one that failed", states_of(s, a) == ["open"] and states_of(s, b) == ["open"],
       (states_of(s, a), states_of(s, b)))

    print("== the replies cannot be read ==")
    before = (items(s, a), mark(s, a), budget.saved(s))
    with mock.patch.object(s, "usage_by_project", side_effect=RuntimeError("database is away")):
        out, err = printed(lambda: budget.run_pass(s, NOW + timedelta(minutes=10)))
    ck("the pass raises", isinstance(err, RuntimeError), err)
    ck("and changes nothing: no question closed for want of a figure",
       (items(s, a), mark(s, a), budget.saved(s)) == before, (items(s, a), mark(s, a)))

    print("== the kept spend cannot be written ==")
    c = factory(s, "uc_c", 10)
    spend(s, c, 12.0)
    with mock.patch.object(s, "set_setting", side_effect=RuntimeError("read only")):
        out, err = printed(lambda: budget.run_pass(s, NOW + timedelta(minutes=15)))
    ck("the pass does not raise and logs it", err is None and "the monthly spend failed" in out, (out, err))
    ck("the question is asked all the same", states_of(s, c) == ["open"], states_of(s, c))

    print("== a change whose question or spend fails ==")
    e = factory(s, "uc_e")
    spend(s, e, 12.0)
    got = []
    with mock.patch.object(s, "add_desk_item", side_effect=RuntimeError("no room")), \
            mock.patch.object(s, "set_setting", side_effect=RuntimeError("read only")):
        out, err = printed(lambda: got.append(budget.set_budget(s, e, 10, NOW)))
    ck("the budget is set and answered", err is None and stored(s, e) == 10.0
       and got and got[0]["state"] == "over", (err, got))
    ck("both failures are logged", "the question of project uc_e failed" in out
       and "the spend of project uc_e failed" in out, out)
    budget.run_pass(s, NOW + timedelta(minutes=20))
    ck("the next pass asks", states_of(s, e) == ["open"], states_of(s, e))

    print("== an answer given while the pass runs ==")
    d = items(s, e)[0]
    stale = s.list_desk("open", None)
    s.close_desk_item(d["id"], "answered", None, NOW + timedelta(minutes=21))
    answered = items(s, e)[0]
    s.set_project_budget(e, 500)
    with mock.patch.object(s, "open_desk_asked_by", lambda *a, **k: stale):
        budget.run_pass(s, NOW + timedelta(minutes=25))
    ck("an item answered since the desk was read stays answered", items(s, e) == [answered], items(s, e))

    print("== other people's items ==")
    f = factory(s, "uc_f", 100)
    for who, station in ((budget.ASKER, "alpha-build"), ("crew-orchestrator", None)):
        s.add_desk_item(f, "Which colour?", "", [], "blue", "it reads well", "", [], False, who, [], NOW,
                        station=station)
    budget.run_pass(s, NOW + timedelta(minutes=30))
    ck("under budget, a station that calls itself the budget keeps its item, as does anyone else",
       states_of(s, f) == ["open", "open"], states_of(s, f))
    spend(s, f, 150.0)
    budget.run_pass(s, NOW + timedelta(minutes=35))
    d = items(s, f)
    ck("over budget, the question is a third item and the two stay open",
       states_of(s, f) == ["open"] * 3 and mark(s, f) == ("2026-12", d[2]["id"]), (d, mark(s, f)))

    print("== two at once ==")
    s = new_store()
    uid = factory(s, "uc_a")
    spend(s, uid, 12.0)
    s.set_project_budget(uid, 10)
    real = s.add_desk_item

    def slow(*a, **k):
        time.sleep(0.5)
        return real(*a, **k)

    with mock.patch.object(s, "add_desk_item", slow):
        threads = [threading.Thread(target=budget.run_pass, args=(s, NOW)),
                   threading.Thread(target=budget.set_budget, args=(s, uid, 10, NOW)),
                   threading.Thread(target=budget.run_pass, args=(s, NOW))]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
    ck("two passes and a change at once ask one question", states_of(s, uid) == ["open"], states_of(s, uid))

    print("== no budget anywhere ==")
    s = new_store()
    factory(s, "uc_free")
    no = AssertionError("not wanted")
    with mock.patch.object(s, "usage_by_project", side_effect=no) as u, \
            mock.patch.object(s, "set_setting", side_effect=no) as w, \
            mock.patch.object(s, "open_desk_asked_by", side_effect=no) as desk:
        out, err = printed(lambda: budget.run_pass(s, NOW))
    ck("a pass reads no replies and no desk, and writes nothing",
       err is None and not out and (u.call_count, w.call_count, desk.call_count) == (0, 0, 0),
       (out, err, u.call_count, w.call_count, desk.call_count))


def desk_reads():
    print("== the desk is read only for a question to add or close ==")
    s = new_store()
    uid = factory(s, "uc_a", 100)
    other = factory(s, "uc_b", 100)
    t = [NOW + timedelta(minutes=5 * i) for i in range(20)]

    def reads(at):
        with mock.patch.object(s, "open_desk_asked_by", mock.Mock(wraps=s.open_desk_asked_by)) as desk:
            budget.run_pass(s, at)
        return desk.call_count

    spend(s, uid, 10.0)
    ck("under budget with nothing marked: not read", reads(t[0]) == 0)
    spend(s, uid, 100.0)
    spend(s, other, 100.0)
    n = reads(t[1])
    ck("two projects over and not asked: read once for both",
       n == 1 and states_of(s, uid) == states_of(s, other) == ["open"], (n, states_of(s, uid)))
    ck("over and asked this month, the question waiting: not read", reads(t[2]) == 0)
    s.close_desk_item(items(s, uid)[0]["id"], "answered", None, t[3])
    ck("over and answered: not read", reads(t[4]) == 0)
    s.set_project_budget(uid, 1000)
    n = reads(t[5])
    ck("no longer over, the mark still there: read once, the mark cleared",
       n == 1 and mark(s, uid) == (None, None), (n, mark(s, uid)))
    ck("and then not", reads(t[6]) == 0)
    s.set_project_budget(other, None)
    n = reads(t[7])
    ck("a cleared budget with its mark: read once, the item closed",
       n == 1 and states_of(s, other) == ["withdrawn"], (n, states_of(s, other)))
    ck("and then not", reads(t[8]) == 0)
    jan = datetime(2027, 1, 10, tzinfo=timezone.utc)
    spend(s, uid, 2000.0, at=jan - timedelta(days=2))
    n = reads(jan)
    ck("over in a new month: read once", n == 1 and states_of(s, uid)[-1] == "open", (n, states_of(s, uid)))


def rows_cut_in_sql():
    print("== the desk and the project rows are cut in SQL, not in Python ==")
    s = new_store()
    uid = factory(s, "uc_a", 100)
    other = factory(s, "uc_b", 100)
    noise = [factory(s, f"uc_n{i}", 100) for i in range(6)]
    for i, n in enumerate(noise):   # open items of other projects, some by the budget's name
        s.add_desk_item(n, f"Q{i}", "", [], "a", "b", "", [], False, budget.ASKER if i % 2 else "someone", [], NOW)
    s.add_desk_item(uid, "Which colour?", "", [], "a", "b", "", [], False, "crew-orchestrator", [], NOW)
    ours = s.add_desk_item(uid, "Budget", "", [], "a", "b", "", [], False, budget.ASKER, [], NOW)
    marked = s.add_desk_item(uid, "Marked", "", [], "a", "b", "", [], False, "crew-orchestrator", [], NOW)
    s.add_desk_item(other, "Budget too", "", [], "a", "b", "", [], False, budget.ASKER, [], NOW)
    with statements() as seen:
        got = s.open_desk_asked_by([uid], budget.ASKER, [marked["id"]])
    desk = [x for x in seen if "desk_items" in x]
    ck("it returns this project's budget items and its marked one, no others",
       sorted(d["id"] for d in got) == sorted([ours["id"], marked["id"]]), [d["question"] for d in got])
    ck("in one statement that cuts by state, project and asker in SQL",
       len(desk) == 1 and "desk_items.project IN" in desk[0] and "desk_items.asked_by =" in desk[0]
       and "desk_items.state =" in desk[0], desk)
    ck("with no project it reads nothing", s.open_desk_asked_by([], budget.ASKER, []) == [])
    with statements() as seen:
        row = s.budget_projects(uid)
    proj = [x for x in seen if "FROM projects" in x]
    ck("one project's budget row is cut by its id in SQL",
       [r["id"] for r in row] == [uid] and len(proj) == 1 and "projects.id =" in proj[0], proj)
    ck("and a project that is not there has no row, one that is has its own", s.budget_projects(noise[0]) != [] and
       s.budget_projects("uc_missing") == [])
    plain = factory(s, "uc_plain")   # no budget, no mark: in no pass
    with statements() as seen:
        every = s.budget_projects()
    proj = [x for x in seen if "FROM projects" in x]
    ck("the projects of the pass are those with a budget or a mark, cut in SQL: not the plain one",
       plain not in [r["id"] for r in every] and uid in [r["id"] for r in every] and len(proj) == 1
       and "projects.budget_usd IS NOT NULL" in proj[0] and "projects.budget_asked_month IS NOT NULL" in proj[0]
       and "projects.budget_desk_item IS NOT NULL" in proj[0], proj)


def with_the_report():
    print("== the pass runs with the report's ==")

    def run(fail):
        calls = []

        async def go():
            stop, loop = asyncio.Event(), asyncio.get_running_loop()

            def refresh(store):
                calls.append("report")
                if fail == "report":
                    raise RuntimeError("report broke")

            def passes(store):
                calls.append("budget")
                loop.call_soon_threadsafe(stop.set)
                if fail == "budget":
                    raise RuntimeError("budget broke")

            with mock.patch.object(report, "refresh", refresh), mock.patch.object(budget, "run_pass", passes):
                await asyncio.wait_for(report.run(None, stop, every=0.01, first=0.0), 10)

        out, err = printed(lambda: asyncio.run(go()))
        return calls, out, err

    calls, out, err = run(None)
    ck("one round runs the report's pass and the budgets'", calls == ["report", "budget"] and err is None,
       (calls, out, err))
    calls, out, err = run("report")
    ck("a broken report pass is logged and the budgets still run", calls == ["report", "budget"]
       and err is None and "report pass failed (RuntimeError: report broke)" in out, (calls, out, err))
    calls, out, err = run("budget")
    ck("a broken budget pass is logged and does not end the loop", err is None
       and "budget pass failed (RuntimeError: budget broke)" in out, (calls, out, err))


def kept_spend():
    print("== the spend the pass keeps ==")
    s = new_store()
    a = factory(s, "uc_a", 100)
    spend(s, a, 10.0, at=datetime(2026, 10, 5, tzinfo=timezone.utc))
    spend(s, a, 20.0, at=datetime(2026, 11, 20, tzinfo=timezone.utc))
    spend(s, a, None, at=datetime(2026, 11, 21, tzinfo=timezone.utc))
    spend(s, a, 30.0)
    ck("nothing is kept before a pass", budget.saved(s) == {"at": None, "projects": {}}, budget.saved(s))
    t = [NOW + timedelta(minutes=5 * i) for i in range(40)]
    q = queries(s, lambda: budget.run_pass(s, t[0]))
    kept = budget.saved(s)
    months = kept["projects"][a]
    ck("the first pass keeps this month and the three before it",
       sorted(months) == ["2026-09", "2026-10", "2026-11", "2026-12"], sorted(months))
    ck("each with its spend; an ended one that has settled is final, this one says when it was read",
       months == {"2026-09": entry(0.0, 0, True), "2026-10": entry(10.0, 0, True),
                  "2026-11": entry(20.0, 1, True), "2026-12": entry(30.0, 0, False, t[0])}, months)
    ck("with the time of the pass", kept["at"] == t[0].isoformat(), kept["at"])
    ck("one query for this month and one for each of the three, the newest first, of the budgeted "
       "project alone", q == [of(2026, 12, a), of(2026, 11, a), of(2026, 10, a), of(2026, 9, a)], q)
    q = queries(s, lambda: budget.run_pass(s, t[1]))
    ck("the next pass reads this month and the three before those",
       q == [of(2026, 12, a), of(2026, 8, a), of(2026, 7, a), of(2026, 6, a)], q)
    ck("keeping what it had", len(budget.saved(s)["projects"][a]) == 7
       and budget.saved(s)["projects"][a]["2026-10"] == entry(10.0, 0, True), budget.saved(s)["projects"][a])
    qs = [queries(s, lambda: budget.run_pass(s, t[i])) for i in range(2, 10)]
    months = budget.saved(s)["projects"][a]
    ck("no pass reads more than three past months, until the 25 are there",
       [len(x) for x in qs] == [4] * 6 + [2, 1], [len(x) for x in qs])
    ck("26 months are kept, this one and the 25 before", len(months) == 26
       and min(months) == "2024-11" and max(months) == "2026-12", sorted(months))
    ck("the last query of the filling is the oldest month's", qs[-2][-1] == of(2024, 11, a), qs[-2])
    ck("and then this month only", qs[-1] == [of(2026, 12, a)], qs[-1])

    set_cols(s, "session_usage", [session_usage.c.cost_usd.is_(None)], cost_usd=5.0)
    budget.run_pass(s, t[10])
    ck("a settled month is not read again by this process",
       budget.saved(s)["projects"][a]["2026-11"] == entry(20.0, 1, True), budget.saved(s)["projects"][a]["2026-11"])
    del s._budget_months_read   # what a restart forgets
    q = queries(s, lambda: budget.run_pass(s, t[11]))
    ck("after a restart a month with replies that had no price is read once more",
       budget.saved(s)["projects"][a]["2026-11"] == entry(25.0, 0, True)
       and q == [of(2026, 12, a), of(2026, 11, a)], (q, budget.saved(s)["projects"][a]["2026-11"]))
    del s._budget_months_read
    q = queries(s, lambda: budget.run_pass(s, t[12]))
    ck("and with all priced, no past month is", q == [of(2026, 12, a)], q)

    b = factory(s, "uc_b", 7)
    spend(s, b, 3.0, at=datetime(2026, 10, 9, tzinfo=timezone.utc))
    q = queries(s, lambda: budget.run_pass(s, t[13]))
    kept = budget.saved(s)["projects"]
    ck("a project budgeted later has its past months filled three a pass, in queries of its own",
       q == [of(2026, 12, a, b), of(2026, 11, b), of(2026, 10, b), of(2026, 9, b)]
       and len(kept[b]) == 4 and kept[b]["2026-10"] == entry(3.0, 0, True)
       and kept[a]["2026-10"] == entry(10.0, 0, True), (q, kept[b]))
    for i in range(14, 22):
        budget.run_pass(s, t[i])
    q = queries(s, lambda: budget.run_pass(s, t[22]))
    ck("until it has them all, and then this month only",
       len(budget.saved(s)["projects"][b]) == 26 and q == [of(2026, 12, a, b)],
       (len(budget.saved(s)["projects"][b]), q))

    later = datetime(2027, 1, 10, tzinfo=timezone.utc)
    budget.run_pass(s, later)
    months = budget.saved(s)["projects"][a]
    ck("a month later the oldest is dropped, December is final and January is open",
       len(months) == 26 and min(months) == "2024-12" and months["2026-12"] == entry(30.0, 0, True)
       and months["2027-01"] == entry(0.0, 0, False, later), (len(months), min(months), months.get("2026-12")))

    s.set_project_budget(b, None)
    budget.run_pass(s, later + timedelta(minutes=5))
    ck("a cleared budget leaves the kept spend at the next pass", set(budget.saved(s)["projects"]) == {a},
       sorted(budget.saved(s)["projects"]))
    s.set_project_budget(a, None)
    budget.run_pass(s, later + timedelta(minutes=10))
    ck("the last one too", budget.saved(s)["projects"] == {}, budget.saved(s))
    with mock.patch.object(s, "set_setting", side_effect=AssertionError("written")) as w:
        budget.run_pass(s, later + timedelta(minutes=15))
    ck("and then nothing more is written", w.call_count == 0, w.call_count)

    s = new_store()
    for u in ("uc_a", "uc_b"):
        factory(s, u, 100)
        spend(s, u, 1.0, at=datetime(2026, 10, 5, tzinfo=timezone.utc))
    q = queries(s, lambda: budget.run_pass(s, NOW))
    both = ("uc_a", "uc_b")
    ck("one query serves every project that misses a month",
       q == [of(2026, 12, *both), of(2026, 11, *both), of(2026, 10, *both), of(2026, 9, *both)]
       and all(budget.saved(s)["projects"][u]["2026-10"] == entry(1.0, 0, True) for u in both), q)

    print("== months with replies that had no price, after a start ==")
    s = new_store()
    a = factory(s, "uc_a", 100)
    for month in (7, 8, 9, 10, 11):
        spend(s, a, None, at=datetime(2026, month, 5, tzinfo=timezone.utc))
    for i in range(10):
        budget.run_pass(s, t[i])
    q = queries(s, lambda: budget.run_pass(s, t[10]))
    ck("filled, they are not read again", q == [of(2026, 12, a)], q)
    del s._budget_months_read
    with mock.patch.object(s, "set_setting", side_effect=RuntimeError("read only")):
        printed(lambda: budget.run_pass(s, t[11]))
    first = queries(s, lambda: budget.run_pass(s, t[12]))
    ck("after a start the newest three are read, also after a pass that could not keep them",
       first == [of(2026, 12, a), of(2026, 11, a), of(2026, 10, a), of(2026, 9, a)], first)
    second = queries(s, lambda: budget.run_pass(s, t[13]))
    ck("the next pass reads the other two", second == [of(2026, 12, a), of(2026, 8, a), of(2026, 7, a)], second)
    q = queries(s, lambda: budget.run_pass(s, t[14]))
    ck("and then each was read once", q == [of(2026, 12, a)], q)

    print("== a month that has not settled ==")
    s = new_store()
    a = factory(s, "uc_a", 100)
    nov = datetime(2026, 11, 20, tzinfo=timezone.utc)
    spend(s, a, 20.0, at=nov)
    budget.run_pass(s, datetime(2026, 12, 3, tzinfo=timezone.utc))
    ck("just ended, it is not final", budget.saved(s)["projects"][a]["2026-11"] == entry(20.0, 0, False),
       budget.saved(s)["projects"][a]["2026-11"])
    spend(s, a, 5.0, at=nov)
    q = queries(s, lambda: budget.run_pass(s, datetime(2026, 12, 7, 23, 59, 59, tzinfo=timezone.utc)))
    ck("so replies that arrive late are added, in one of the pass's three past months",
       q == [of(2026, 12, a), of(2026, 11, a), of(2026, 8, a), of(2026, 7, a)]
       and budget.saved(s)["projects"][a]["2026-11"] == entry(25.0, 0, False),
       (q, budget.saved(s)["projects"][a]["2026-11"]))
    budget.run_pass(s, datetime(2026, 12, 8, tzinfo=timezone.utc))
    ck("seven days after its end it is final", budget.saved(s)["projects"][a]["2026-11"] == entry(25.0, 0, True),
       budget.saved(s)["projects"][a]["2026-11"])
    spend(s, a, 100.0, at=nov)
    q = queries(s, lambda: budget.run_pass(s, datetime(2026, 12, 9, tzinfo=timezone.utc)))
    ck("and is read no more", of(2026, 11, a) not in q
       and budget.saved(s)["projects"][a]["2026-11"] == entry(25.0, 0, True), q)

    print("== a changed budget is kept at once ==")
    s = new_store()
    a = factory(s, "uc_a")
    spend(s, a, 4.0)
    with mock.patch.object(s, "set_setting", side_effect=AssertionError("written")) as w:
        budget.set_budget(s, a, None, NOW)
    ck("clearing what was never kept writes nothing", w.call_count == 0, w.call_count)
    got = []
    q = queries(s, lambda: got.append(budget.set_budget(s, a, 10, NOW)))
    ck("setting one keeps this month before any pass, with one query for that project",
       budget.saved(s) == {"at": NOW.isoformat(), "projects": {a: {"2026-12": entry(4.0, 0, False, NOW)}}}
       and q == [of(2026, 12, a)], (budget.saved(s), q))
    ck("and answers it with when it was read", got == [{
        "month": "2026-12", "budget_usd": 10.0, "spent_usd": 4.0, "left_usd": 6.0, "state": "ok",
        "unpriced": 0, "at": NOW.isoformat()}], got)
    budget.run_pass(s, t[1])
    ck("the pass adds the months before, three at a time", len(budget.saved(s)["projects"][a]) == 4,
       sorted(budget.saved(s)["projects"][a]))
    budget.set_budget(s, a, 20, t[2])
    kept = budget.saved(s)
    ck("a change keeps them, and reads this month anew", len(kept["projects"][a]) == 4
       and kept["at"] == t[1].isoformat() and kept["projects"][a]["2026-12"]["at"] == t[2].isoformat(), kept)
    budget.set_budget(s, a, None, t[3])
    ck("clearing drops them at once", budget.saved(s)["projects"] == {}, budget.saved(s))


def screens():
    print("== what the screens show (kept_status) ==")
    s = new_store()
    free = factory(s, "uc_free")
    with mock.patch.object(s, "get_setting", side_effect=AssertionError("read")) as g:
        got = budget.kept_status(s, s.list_projects(), now=NOW)
    ck("with no budget: {} and no setting is read", got == {} and g.call_count == 0, got)
    a = factory(s, "uc_a", 100)
    spend(s, a, 90.0)
    spend(s, a, None)

    def shown(now=NOW):
        no = AssertionError("usage was read")
        with mock.patch.object(s, "usage_by_project", side_effect=no) as u:
            got = budget.kept_status(s, s.list_projects(), now=now)
        assert u.call_count == 0
        return got

    got = shown()
    ck("before a pass nothing is spent and no time is said, and no reply is read", got == {a: {
        "month": "2026-12", "budget_usd": 100.0, "spent_usd": 0.0, "left_usd": 100.0, "state": "ok",
        "unpriced": 0, "at": None}}, got)
    ck("a project with no budget is absent", free not in got, sorted(got))
    budget.run_pass(s, NOW)
    got, live = shown(), budget.month_status(s, s.list_projects(), now=NOW)
    ck("after a pass: month_status's entry and when it was read",
       got == {a: {**live[a], "at": NOW.isoformat()}} and got[a]["state"] == "warning"
       and got[a]["unpriced"] == 1, (got, live))
    spend(s, a, 20.0)
    ck("replies since the pass wait for the next one", shown() == got, shown())
    s.set_project_budget(a, 80)
    now_is = shown()[a]
    ck("the budget and the state are the current ones, with no pass",
       (now_is["budget_usd"], now_is["state"], now_is["left_usd"], now_is["spent_usd"], now_is["at"])
       == (80.0, "over", 0.0, 90.0, NOW.isoformat()), now_is)
    jan = datetime(2027, 1, 1, tzinfo=timezone.utc)
    got = shown(jan)[a]
    ck("a new month nothing is read for yet starts at nothing", got == {
        "month": "2027-01", "budget_usd": 80.0, "spent_usd": 0.0, "left_usd": 80.0, "state": "ok",
        "unpriced": 0, "at": None}, got)
    with mock.patch.object(budget, "now_utc", lambda: NOW):
        got = budget.kept_status(s, s.list_projects())
    ck("with no time given it is the current month", got == shown(), got)


def report_rows():
    print("== the Report's budget section ==")
    s = new_store()
    first, last = date(2026, 11, 16), date(2027, 1, 3)
    months = ["2026-11", "2026-12", "2027-01"]

    def section(ids, frm=first, to=last):
        visible = {p["id"]: p for p in s.list_projects()}
        return budget.report_section(s, visible, ids, frm, to)

    free = factory(s, "uc_free", name="free")
    with mock.patch.object(s, "get_setting", side_effect=AssertionError("read")) as g:
        got = section([free])
    ck("with no budget: the months, no rows, no time, and no setting read",
       got == {"at": None, "months": months, "rows": []} and g.call_count == 0, got)
    ck("one day is one month", section([free], date(2026, 12, 1), date(2026, 12, 1))["months"] == ["2026-12"])

    beta = factory(s, "uc_beta", 100, name="Beta")
    alpha = factory(s, "uc_x_alpha", 10, name="alpha")
    secret = factory(s, "uc_secret", 10, name="secret")
    plain = project(s, "uc_plain", 10)
    spend(s, beta, 90.0, at=datetime(2026, 11, 3, tzinfo=timezone.utc))
    spend(s, beta, 12.0)
    spend(s, beta, None)
    spend(s, alpha, 11.0)
    spend(s, secret, 50.0)
    spend(s, plain, 50.0)
    got = section([beta, alpha, free, secret, plain])
    ck("before a pass there are no rows", got["rows"] == [] and got["at"] is None, got)
    budget.run_pass(s, NOW)
    ids = [beta, alpha, free, plain]

    def row(uid, name, month, usd, spent, state, unpriced=0):
        return {"project": uid, "name": name, "month": month, "budget_usd": usd, "spent_usd": spent,
                "state": state, "unpriced": unpriced}

    want = [row(alpha, "alpha", "2026-11", 10.0, 0.0, "ok"), row(alpha, "alpha", "2026-12", 10.0, 11.0, "over"),
            row(beta, "Beta", "2026-11", 100.0, 90.0, "warning"),
            row(beta, "Beta", "2026-12", 100.0, 12.0, "ok", 1)]
    with mock.patch.object(s, "usage_by_project", side_effect=AssertionError("usage was read")) as u:
        _, err = printed(lambda: got.update(section(ids)))
    ck("it reads no replies", err is None and u.call_count == 0, err)
    ck("a row for each budgeted factory project asked about and each kept month, by name then month",
       got == {"at": NOW.isoformat(), "months": months, "rows": want}, got)
    ck("a project that is not asked about is in none", secret not in {r["project"] for r in got["rows"]})
    ck("the range narrows the months", [r["month"] for r in section(ids, date(2026, 12, 1), date(2026, 12, 20))["rows"]]
       == ["2026-12", "2026-12"])
    s.set_project_budget(beta, 11)
    got = [r for r in section(ids)["rows"] if r["project"] == beta]
    ck("the budget and so the state are the current ones, with no pass",
       [(r["budget_usd"], r["state"]) for r in got] == [(11.0, "over"), (11.0, "over")], got)
    spend(s, free, 2.0)
    budget.set_budget(s, free, 100, NOW)
    got = [r for r in section(ids)["rows"] if r["project"] == free]
    ck("a budget just set has this month's row at once, and no earlier one yet",
       got == [row(free, "free", "2026-12", 100.0, 2.0, "ok")], got)
    budget.set_budget(s, alpha, None, NOW)
    ck("a cleared budget has no row", alpha not in {r["project"] for r in section(ids)["rows"]})


def home():
    print("== Home's rows ==")
    s = new_store()
    free = factory(s, "uc_free", name="free")
    spend(s, free, 9.0)
    done = factory(s, "uc_done", 10, name="done", status="done")
    with mock.patch.object(s, "usage_by_project", side_effect=AssertionError("usage was read")) as u:
        got = budget.home_rows(s, NOW, set())
    ck("with no budget on an open project there are none, and no replies are read",
       got == [] and u.call_count == 0, got)
    zeta = factory(s, "uc_a_zeta", 10, name="Zeta")
    alpha = factory(s, "uc_x_alpha", 10, name="alpha")
    beta = factory(s, "uc_beta", 10, name="Beta")
    calm = factory(s, "uc_calm", 100, name="calm")
    later = factory(s, "uc_later", 10, name="later", status="later")
    secret = factory(s, "uc_secret", 10, name="secret")
    draft = factory(s, "uc_draft", 10, name="Draft", status="draft")
    plain = project(s, "uc_plain", 10)
    s.set_project_icon(zeta, "\U0001F6D2")
    for u, cost in ((done, 20.0), (zeta, 12.0), (alpha, 10.0), (beta, 8.0), (calm, 79.0), (later, 20.0),
                    (secret, 20.0), (draft, 9.0), (plain, 20.0)):
        spend(s, u, cost)
    q = queries(s, lambda: got.extend(budget.home_rows(s, NOW, {secret})))
    ck("before a pass nothing is known to be spent, so there are none, and no reply is read",
       got == [] and q == [], (got, q))
    budget.run_pass(s, NOW)
    q = queries(s, lambda: got.extend(budget.home_rows(s, NOW, {secret})))
    ck("open factory projects at 80% or more that the caller sees, over first, then by name",
       [r["project"]["id"] for r in got] == [alpha, zeta, beta, draft], got)
    ck("from the kept spend, with no usage query", q == [], q)
    ck("a row holds the project, the month's status and when it was read", got[1] == {
        "project": {"id": zeta, "name": "Zeta", "icon": "\U0001F6D2"}, "month": "2026-12",
        "budget_usd": 10.0, "spent_usd": 12.0, "left_usd": 0.0, "state": "over", "unpriced": 0,
        "at": NOW.isoformat()}, got[1])
    ck("a warning says what is left", (got[2]["state"], got[2]["left_usd"]) == ("warning", 2.0), got[2])
    ck("with nothing hidden the private one shows",
       secret in {r["project"]["id"] for r in budget.home_rows(s, NOW, set())})
    ck("a new month nothing is read for yet lists none",
       budget.home_rows(s, datetime(2027, 1, 1, tzinfo=timezone.utc), set()) == [])


async def over_http():
    tmp = tempfile.mkdtemp(prefix="tares-budget-api-")
    os.environ["TARES_HOME"] = os.path.join(tmp, "api")
    os.environ["TARES_CATALOG"] = os.path.join(tmp, "none.yaml")
    os.environ["TARES_AUTH_TOKEN"] = token = "root-token-budget"
    os.environ["TARES_OTLP_GRPC_PORT"] = "off"
    import httpx

    from tares import factory_home
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store

    async def call(key, method, path, body=None, headers=None, raw=None):
        hdr = {**({"Authorization": f"Bearer {key}"} if key else {}), **(headers or {})}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr) as cx:
            if raw is not None:
                hdr = {"Content-Type": "application/json"}
                return await cx.request(method, path, content=raw, headers=hdr)
            return await cx.request(method, path, json=body)

    async with app.router.lifespan_context(app):
        ann, ben, cat = (person(store, n) for n in ("Ann", "Ben", "Cat"))
        boss = person(store, "Boss", is_admin=True)
        shop = factory(store, "uc_shop", name="Shop", lead=ann)
        store.set_project_scope(shop, "private")
        store.add_project_member(shop, ben)
        team = factory(store, "uc_team", name="Team", lead=ann)
        plain = project(store, "uc_plain")
        month = f"{now_utc():%Y-%m}"
        for u in (shop, team):
            seed_usage(store, f"http-{u}", f"h-{u}", project=u, replied_at=now_utc(), cost_usd=90.0)

        async def key(name, scopes, who=None, **extra):
            body = {"name": name, "scopes": scopes, **({"person_id": who} if who else {}), **extra}
            r = await call(token, "POST", "/api/keys", body)
            assert r.status_code == 201, r.text
            return r.json()["secret"]

        keys = {"root": token, "ann": await key("ann", ["read", "ingest"], ann),
                "ann reading": await key("ann-read", ["read"], ann),
                "ben": await key("ben", ["read", "ingest"], ben),
                "cat": await key("cat", ["read", "ingest"], cat),
                "boss": await key("boss", ["admin"], boss),
                "nobody's": await key("lone", ["read", "ingest"]),
                "reader": await key("reader", ["read"]),
                "project": await key("shop-key", ["read"], project=shop), "none": None}

        def url(uid):
            return f"/api/projects/{uid}/budget"

        async def put(who, uid, value, **kw):
            return await call(keys[who], "PUT", url(uid), {"budget_usd": value}, **kw)

        print("== who may set a budget ==")
        for uid, label, table in (
                (shop, "a private project", {"root": 200, "ann": 200, "ben": 403, "cat": 404, "boss": 404,
                                             "ann reading": 403, "nobody's": 404, "reader": 403,
                                             "project": 403, "none": 401}),
                (team, "a team project", {"root": 200, "ann": 200, "boss": 200, "ben": 403, "cat": 403,
                                          "ann reading": 403, "nobody's": 403, "reader": 403,
                                          "project": 403, "none": 401})):
            for n, (who, code) in enumerate(table.items()):
                store.set_project_budget(uid, 5000)
                r = await put(who, uid, 1000 + n)
                now_is = stored(store, uid)
                ck(f"{label}, {who}: {code}", r.status_code == code
                   and now_is == (1000.0 + n if code == 200 else 5000.0), (r.status_code, r.text, now_is))
        store.set_project_budget(team, 5000)
        for who in ("root", "ann"):
            r = await put(who, team, 1, headers={"X-Tares-Station": "alpha-build", "X-Tares-Role": "builder"})
            ck(f"a crew station with the {who} key: 403, nothing changed", r.status_code == 403
               and "crew station" in r.text and stored(store, team) == 5000.0, (r.status_code, r.text))
        r = await put("root", "uc_nobody", 5)
        ck("an unknown project is 404", r.status_code == 404, r.text)
        r = await put("root", plain, 5)
        ck("a project that is no software factory project is 404", r.status_code == 404
           and stored(store, plain) is None, r.text)
        store.add_project_member(shop, boss)
        r = await put("boss", shop, 1234)
        ck("an admin on a private project may", r.status_code == 200 and stored(store, shop) == 1234.0, r.text)
        store.remove_project_member(shop, boss)

        print("== what is refused ==")
        store.set_project_budget(team, 5000)
        for label, kw in (("no budget_usd", {"body": {}}), ("another key", {"body": {"budget": 5}}),
                          ("a string", {"body": {"budget_usd": "10"}}), ("true", {"body": {"budget_usd": True}}),
                          ("0", {"body": {"budget_usd": 0}}), ("a negative number", {"body": {"budget_usd": -5}}),
                          ("a list", {"body": {"budget_usd": [5]}}), ("an object", {"body": {"budget_usd": {}}}),
                          ("NaN", {"raw": b'{"budget_usd": NaN}'}),
                          ("Infinity", {"raw": b'{"budget_usd": Infinity}'}),
                          ("a number too big", {"raw": b'{"budget_usd": 1e400}'}),
                          ("a whole number too big", {"raw": b'{"budget_usd": 1' + b"0" * 400 + b"}"})):
            r = await call(token, "PUT", url(team), **kw)
            ck(f"{label} is 400 and changes nothing", r.status_code == 400 and stored(store, team) == 5000.0,
               (r.status_code, r.text[:200], stored(store, team)))
        for label, raw in (("a body that is no object", b"[5]"), ("no JSON", b"five")):
            r = await call(token, "PUT", url(team), raw=raw)
            ck(f"{label} is 422 and changes nothing", r.status_code == 422 and stored(store, team) == 5000.0,
               (r.status_code, r.text[:200]))

        print("== what it answers ==")
        r = await put("ann", team, 100)
        got = r.json()
        at = (got.get("budget") or {}).get("at")
        ck("the project and this month's status, read now", r.status_code == 200 and got == {
            "project": team, "budget": {
                "month": month, "budget_usd": 100.0, "spent_usd": 90.0, "left_usd": 10.0,
                "state": "warning", "unpriced": 0, "at": at}}
           and isinstance(at, str) and at.startswith(month), got)
        r = await call(keys["cat"], "GET", f"/api/projects/{team}")
        ck("the project's row holds the budget", r.status_code == 200 and r.json()["budget_usd"] == 100.0
           and not {"budget_asked_month", "budget_desk_item"} & set(r.json()), r.text[:400])

        async def page(who, uid):
            r = await call(keys[who], "GET", f"/api/factory/projects/{uid}")
            assert r.status_code == 200, (r.status_code, r.text)
            return r.json()

        d = await page("ann", team)
        ck("the project page holds the same status", d["budget"] == got["budget"], d["budget"])
        for who, may in (("root", True), ("ann", True), ("boss", True), ("ben", False), ("cat", False),
                         ("ann reading", False), ("nobody's", False)):
            d = await page(who, team)
            ck(f"the page says {who} {'may' if may else 'may not'} edit it", d["can_edit_budget"] is may,
               d["can_edit_budget"])

        async def budgets(who):
            r = await call(keys[who], "GET", "/api/home")
            assert r.status_code == 200, (r.status_code, r.text)
            return {b["project"]["id"]: b for b in r.json()["budgets"]}, r.json()

        factory_home.clear_cache()
        store.set_project_budget(shop, 50)
        mine, body = await budgets("ann")
        ck("Home lists both projects for their lead, over first", [b for b in mine] == [shop, team]
           and mine[shop]["state"] == "over" and mine[team] == {
               "project": {"id": team, "name": "Team", "icon": None}, **got["budget"]}, mine)
        for who in ("cat", "boss"):
            theirs, other = await budgets(who)
            ck(f"Home shows {who}, who is not on it, nothing of the private project",
               list(theirs) == [team] and "Shop" not in str(other["budgets"]), theirs)

        print("== no page reads a reply ==")
        seed_usage(store, "http-team-late", "h-late", project=team, replied_at=now_utc(), cost_usd=5.0)
        factory_home.clear_cache()
        no = AssertionError("a page read replies for the budget")
        with mock.patch.object(budget, "month_status", side_effect=no) as live, \
                mock.patch.object(budget, "_spend", side_effect=no) as spent:
            d = await page("ann", team)
            mine, _ = await budgets("ann")
            r = await call(keys["ann"], "GET", "/api/factory/report")
        ck("the project page, Home and the Report show the spend the last read kept",
           d["budget"] == got["budget"] and mine[team]["spent_usd"] == 90.0 and r.status_code == 200
           and (live.call_count, spent.call_count) == (0, 0),
           (d["budget"], r.status_code, live.call_count, spent.call_count))
        budget.run_pass(store)
        factory_home.clear_cache()
        d = await page("ann", team)
        ck("after a pass the page shows the later reply", d["budget"]["spent_usd"] == 95.0, d["budget"])

        r = await put("root", team, 100000)
        mine, _ = await budgets("ann")
        ck("Home shows a changed budget at once, within its few seconds of cache",
           r.status_code == 200 and team not in mine and shop in mine, mine)

        print("== the question, on the screens ==")
        r = await put("ann", team, 10)
        asked = items(store, team)
        ck("a budget set under the spend asks at once, the lead", r.json()["budget"]["state"] == "over"
           and [(d["state"], d["to_person_id"]) for d in asked] == [("open", ann)], asked)
        question = f"question:{asked[0]['label']}"
        _, body = await budgets("ann")
        mine = [w for w in body["waiting_for_you"] if w["id"] == question]
        ck("it waits on the lead's Home, asked by Tares", len(mine) == 1
           and mine[0]["meta"].startswith("Asked by Tares, ") and mine[0]["project"]["id"] == team,
           body["waiting_for_you"])
        d = await page("ann", team)
        ck("and on the project's page", len(mine) == 1 and [w for w in d["waiting"] if w["id"] == question] == mine,
           d["waiting"])
        _, body = await budgets("cat")
        ck("and on nobody else's", not [w for w in body["waiting_for_you"] if w["id"] == question],
           body["waiting_for_you"])

        adrift = factory(store, "uc_adrift", name="Adrift")
        seed_usage(store, "http-adrift", "h-adrift", project=adrift, replied_at=now_utc(), cost_usd=20.0)
        r = await put("root", adrift, 10)
        asked = items(store, adrift)
        lost = f"question:{asked[0]['label']}"
        _, body = await budgets("boss")
        theirs = [w for w in body["waiting_for_you"] if w["id"] == lost]
        _, other = await budgets("ann")
        ck("a project with no lead: asked of nobody by name, it waits for the admin, saying so",
           r.status_code == 200 and [d["to_person_id"] for d in asked] == [None] and len(theirs) == 1
           and theirs[0]["meta"].startswith("No lead, set one · Asked by Tares, ")
           and not [w for w in other["waiting_for_you"] if w["id"] == lost], (asked, theirs))
        await put("root", adrift, None)

        print("== the Report ==")
        budget.run_pass(store)

        async def section(who, query=""):
            r = await call(keys[who], "GET", f"/api/factory/report{query}")
            assert r.status_code == 200, (r.status_code, r.text)
            return r.json()["sections"]["budget"]

        sec = await section("ann")
        rows = [x for x in sec["rows"] if x["month"] == month]
        ck("the section has the months asked for, the time read and a row a project and month",
           sec["at"] and month in sec["months"] and rows == [
               {"project": shop, "name": "Shop", "month": month, "budget_usd": 50.0, "spent_usd": 90.0,
                "state": "over", "unpriced": 0},
               {"project": team, "name": "Team", "month": month, "budget_usd": 10.0, "spent_usd": 95.0,
                "state": "over", "unpriced": 0}]
           and {x["month"] for x in sec["rows"]} == set(sec["months"]), sec)
        for who in ("cat", "boss"):
            sec = await section(who)
            ck(f"the Report shows {who} nothing of the private project",
               {x["project"] for x in sec["rows"]} == {team} and "Shop" not in str(sec), sec)
        sec = await section("cat", "?scope=mine")
        ck("narrowed to the caller's own projects, one with none has no row", sec["rows"] == [], sec)
        day = (budget.month_start(now_utc()) - timedelta(days=1)).replace(day=1)
        while day.weekday() == 0:   # a Monday: its week would start in the same month
            day = (day - timedelta(days=1)).replace(day=1)
        sec = await section("ann", f"?from={day:%Y-%m-%d}&to={day:%Y-%m-%d}")
        ck("a past range of one day is its month alone, not widened to whole weeks",
           sec["months"] == [f"{day:%Y-%m}"] and {x["month"] for x in sec["rows"]} == {f"{day:%Y-%m}"}
           and {x["project"] for x in sec["rows"]} == {shop, team}, sec)

        print("== cleared ==")
        r = await put("ann", team, None)
        ck("null clears it and answers null", r.status_code == 200
           and r.json() == {"project": team, "budget": None} and stored(store, team) is None, r.text)
        d = await page("ann", team)
        ck("the page has no budget", d["budget"] is None and d["can_edit_budget"] is True, d["budget"])
        _, body = await budgets("ann")
        ck("Home has no row and the question is gone", [b["project"]["id"] for b in body["budgets"]] == [shop]
           and not [w for w in body["waiting_for_you"] if w["id"] == question], body["budgets"])
        sec = await section("ann")
        ck("the Report has no row for it", {x["project"] for x in sec["rows"]} == {shop}, sec["rows"][:3])
        await put("ann", shop, None)
        _, body = await budgets("ann")
        ck("with no budget anywhere Home answers an empty list", body["budgets"] == [], body["budgets"])
        sec = await section("ann")
        ck("and the Report an empty section", sec["rows"] == [] and sec["at"] is None, sec)


@contextlib.contextmanager
def statements(threads=("MainThread",)):
    """Every statement the engine runs, in the block, on a thread whose name starts with one of
    `threads` (the daemon's own background threads are not the request or the pass measured)."""
    seen = []

    def note(conn, cursor, statement, *a):
        if threading.current_thread().name.startswith(threads):
            seen.append(" ".join(statement.split()))

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


def many_replies(s, uid, since: int, upto: int):
    """Replies `since` to `upto` that count for `uid` or for nobody, in every way one can: stamped,
    a builder's, a linked session's; over this month and the ones before it."""
    rows = []
    for i in range(since, upto):
        session = ("st-", "bu-", "li-", "no-")[i % 4] + str(i % 97)
        rows.append({"session": session, "message": f"many-{i}", "model": "claude-opus-5-5",
                     "project": uid if i % 4 == 0 else None, "cost_usd": 0.001,
                     "replied_at": now_utc() - timedelta(days=i % 120, minutes=i % 50)})
    with s.sessions_db.begin() as conn:
        conn.execute(insert(session_usage), rows)
    new = {r["session"] for r in rows}
    for session in sorted(new):
        if session.startswith("bu-") and not s.session_station(session):
            seed_station(s, session, session, role="builder", project=uid)
        if session.startswith("li-") and not s.session_projects(session):
            seed_link(s, uid, session)
    with s.sessions_db.begin() as conn:
        hourly.rebuild(s.sessions_db, conn, sorted(new))


async def same_statements():
    print("== the same statements at 5025 replies as at 25 ==")
    tmp = tempfile.mkdtemp(prefix="tares-budget-statements-")
    os.environ["TARES_HOME"] = os.path.join(tmp, "api")
    os.environ["TARES_AUTH_TOKEN"] = token = "root-token-budget"
    import httpx
    from tares.daemon import make_app
    app = make_app()   # no lifespan: no periodic pass of its own runs beside the one measured
    s = app.state.store
    wait_usage_ready(s)
    uid = factory(s, "uc_counted", 1_000_000)
    for i in range(1, 10):
        factory(s, f"uc_quiet{i}")

    def fresh_pass():
        """A pass with its months to fill: this month and three before it, and the write."""
        s.set_setting(budget.SETTING, None)
        s._budget_months_read = set()
        with statements() as seen:
            budget.run_pass(s)
        return seen

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                 headers={"Authorization": f"Bearer {token}"}) as cx:
        async def put():
            with statements(("MainThread", "AnyIO", "asyncio")) as seen:
                r = await cx.put(f"/api/projects/{uid}/budget", json={"budget_usd": 1_000_000})
            assert r.status_code == 200, (r.status_code, r.text)
            return seen, r.json()["budget"]

        async def measure():
            fresh_pass()
            await put()   # warm up: what a first call alone does is done
            passed = fresh_pass()
            changed, status = await put()
            return passed, changed, status

        many_replies(s, uid, 0, 25)
        pass_small, put_small, st_small = await measure()
        many_replies(s, uid, 25, 5025)
        pass_big, put_big, st_big = await measure()
        ck("the replies are counted: more of them, more spent",
           0 < st_small["spent_usd"] < st_big["spent_usd"], (st_small, st_big))
        for label, small, big in (("the pass", pass_small, pass_big), ("the PUT", put_small, put_big)):
            ck(f"{label} runs the same {len(small)} statements at 5025 replies as at 25",
               len(small) > 0 and small == big,
               (len(small), len(big), [x[:200] for x in set(big) ^ set(small)][:4]))
            ck(f"{label}: none of them reads session_lines", not any("session_lines" in x for x in big),
               [x[:200] for x in big if "session_lines" in x])
            ck(f"{label}: replies are read, from the totals or the rows",
               any("session_usage" in x for x in big))
        reading = [x for x in pass_big if "session_usage" in x]
        ck("the filling pass reads replies in four statements, a month each", len(reading) == 4,
           [x[:120] for x in reading])
        for i in range(1, 10):
            s.set_project_budget(f"uc_quiet{i}", 1_000_000)
        pass_ten = fresh_pass()
        put_ten, _ = await put()
        ck(f"with ten budgeted projects the pass runs as many statements as with one ({len(pass_big)})",
           len(pass_ten) == len(pass_big), (len(pass_ten), len(pass_big)))
        ck(f"and so does the PUT of one ({len(put_big)})", len(put_ten) == len(put_big),
           (len(put_ten), len(put_big)))
        ck("a PUT that leaves the project under its budget does not read the desk",
           not any("desk_items" in x for x in put_big), [x[:120] for x in put_big if "desk_items" in x])
        with statements(("MainThread", "AnyIO", "asyncio")) as seen:   # over at once: a question to add
            r = await cx.put(f"/api/projects/{uid}/budget", json={"budget_usd": 0.000001})
        ck("and one that makes it over reads the desk", r.status_code == 200
           and any("desk_items" in x for x in seen), (r.status_code, len(seen)))


def down_and_up():
    print("== the revision, down and up ==")
    s = new_store()
    project(s, "uc_a", 50)
    sdb = s.sessions_db
    mine = {"budget_usd", "budget_asked_month", "budget_desk_item"}

    def columns():
        return {c["name"] for c in inspect(sdb.engine).get_columns("projects")}

    with sdb.begin() as conn:
        cfg = sdb._config()
        cfg.attributes["connection"] = conn
        before = ScriptDirectory.from_config(cfg).get_revision("0007_project_budget").down_revision
        command.downgrade(cfg, before)
    left = columns()
    with sdb.begin() as conn:
        ids = conn.execute(select(projects.c.id).where(projects.c.id == "uc_a")).scalars().all()
    ck("a downgrade drops the three columns", not mine & left, sorted(mine & left))
    ck("and keeps the project", ids == ["uc_a"], ids)
    sdb.upgrade()
    ck("an upgrade adds them again", mine <= columns(), sorted(mine - columns()))
    ck("with no budget in them", stored(s, "uc_a") is None, stored(s, "uc_a"))


if __name__ == "__main__":
    down_and_up()
    set_change_clear()
    states()
    what_counts()
    usage_windows()
    usage_of_some()
    the_question()
    new_month()
    failures()
    desk_reads()
    rows_cut_in_sql()
    with_the_report()
    kept_spend()
    screens()
    report_rows()
    home()
    asyncio.run(over_http())
    asyncio.run(same_statements())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
