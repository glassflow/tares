"""A project's monthly budget (TR-1684): set, change and clear it, and where the month stands
against it (budget.month_status).

Plain:                python tests/test_project_budget.py
With the Postgres harness (every Store keeps its state in Postgres):
    TARES_TEST_PG=postgresql://postgres:pg@localhost:5432/postgres PYTHONPATH=tests/pg_harness:. \\
        python tests/test_project_budget.py
"""
import math
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from alembic import command  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import inspect, select, update  # noqa: E402

from session_helpers import seed_link, seed_station, seed_usage, set_cols  # noqa: E402
from tares import budget  # noqa: E402
from tares import claude_usage_hourly as hourly  # noqa: E402
from tares.factory_projects import Projects  # noqa: E402
from tares.session_store.tables import projects, session_usage  # noqa: E402
from tares.store import Store  # noqa: E402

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
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
