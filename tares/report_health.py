"""One health line per software factory project on the Report (TR-1676): on track, slipping or
stuck, and why.

The full pass (report.rebuild_all) works the lines out from what it has read already (`snapshot`)
and saves them as the setting report.health. The page reads that setting and no ticket (`shown`),
so a line is as of the pass, and so is the clock its rule is read against. The rules are in
`judge` and nowhere else: it reads nothing, everything it judges is handed to it.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby

from . import factory as factory_mod
from .status_words import PROJECT_HEALTH, plain_wait

SETTING = "report.health"     # the lines of the last full pass
ORDER = ("stuck", "slipping", "on_track")   # the page's order; a line with no state yet goes last
ASKED_TOO_LONG = timedelta(hours=24)   # a blocking question open longer than this
STILL_TOO_LONG = timedelta(hours=48)   # two working days with no ticket moving stage
PACE = timedelta(days=7)               # the pace is what merged in this long
BEFORE_WEEKS = 4        # this week's first-round pass rate is held against these weeks before it
ENOUGH_REVIEWS = 3      # the first reviews each side needs before the rate is judged
NO_FIGURES = "Figures come with the next pass"
COMPLETE = "Every ticket done. Close the project to mark it finished"
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Facts:
    """What `judge` knows of one project."""

    resting: str | None = None       # "finished" or "later": nothing is expected of it
    complete: bool = False           # every ticket finished, one delivered, and still open
    started: bool = True             # a ticket was merged or closed, or is in progress
    open: int = 0                    # tickets neither merged, closed nor canceled
    asked: datetime | None = None    # when its oldest open blocking question was asked
    moved: datetime | None = None    # its last stage move; its creation when none is recorded
    target: date | None = None       # the next milestone's target date
    left: int = 0                    # the next milestone's open tickets
    merged: int = 0                  # tickets merged in the last 7 days
    week: tuple[int, int] = (0, 0)   # this week: (tickets first reviewed, those that passed)
    before: tuple[int, int] = (0, 0)  # the same of the 4 weeks before it


def working_time(since: datetime, at: datetime) -> timedelta:
    """The Monday to Friday time, in UTC, from `since` to `at`."""
    since, at = since.astimezone(timezone.utc), at.astimezone(timezone.utc)
    total, day = timedelta(), since.date()
    while day <= at.date():
        if day.weekday() < 5:
            midnight = datetime.combine(day, time(), timezone.utc)
            total += max(min(at, midnight + _DAY) - max(since, midnight), timedelta())
        day += _DAY
    return total


def _percent(passed: int, reviewed: int) -> str:
    return f"{(200 * passed + reviewed) // (2 * reviewed)}%"     # a half rounds up


def judge(facts: Facts, at: datetime) -> tuple[str, str]:
    """(state, reason) of a project at `at`, a UTC moment. One reason, the first that holds:
    stuck before slipping; an old question before no moves; a passed target before the pace,
    and the pace before the pass rate. A project whose every ticket is done but that nobody
    closed reads so, unless an old blocking question holds it. A project not started yet can only
    have an old question or a passed target against it."""
    if facts.resting:
        return "on_track", "Finished" if facts.resting == "finished" else "Kept for later"
    if facts.asked and at - facts.asked > ASKED_TOO_LONG:
        waited = plain_wait((at - facts.asked) // timedelta(minutes=1))
        return "stuck", f"Blocking question open {waited}"
    if facts.complete:      # its work is done; only a person's close is left
        return "on_track", COMPLETE
    if facts.started and facts.open and facts.moved:
        still = working_time(facts.moved, at)
        if still > STILL_TOO_LONG:
            return "stuck", f"No ticket moved in {still // _DAY} working days"
    if facts.target and at.date() > facts.target:
        return "slipping", "Next milestone is past its target"
    if not facts.started:
        return "on_track", "Not started"
    if facts.target:
        if not facts.merged:
            return "slipping", "No merge in the last 7 days"
        # left / merged weeks from now, against the end of the target day, in whole numbers
        end = datetime.combine(facts.target, time(), timezone.utc) + _DAY
        if PACE * facts.left > (end - at) * facts.merged:
            lands = at + PACE * facts.left / facts.merged
            return "slipping", (f"At this pace it lands {lands:%b} {lands.day}, {lands.year}, "
                                "after the target")
    (reviewed, passed), (reviewed_before, passed_before) = facts.week, facts.before
    # fell by a third or more: passed / reviewed <= 2/3 of the rate before, in whole numbers
    if (reviewed >= ENOUGH_REVIEWS and reviewed_before >= ENOUGH_REVIEWS and passed_before
            and 3 * passed * reviewed_before <= 2 * passed_before * reviewed):
        return "slipping", (f"First-round pass rate fell from {_percent(passed_before, reviewed_before)} "
                            f"to {_percent(passed, reviewed)}")
    return "on_track", "Nothing stuck or slipping"


# ── the facts, from what the full pass has read ───────────────────────────────
def rests(project: dict, handover: dict | None) -> str | None:
    """"finished" or "later" for a project nothing is expected of, else None."""
    if project["status"] == "done" or (handover or {}).get("finished"):
        return "finished"
    return "later" if project["status"] == "later" else None


def _started(ticket: dict) -> bool:
    """Whether a ticket was merged or closed, or is in progress. A canceled one is neither."""
    if factory_mod.finished(ticket):
        return ticket["stage"] in ("merged", "shipped") or ticket["status"] == "done"
    return (ticket["status"] == "in_progress"
            or ticket["stage"] in factory_mod.OPEN_STAGES and ticket["stage"] != "todo")


def _moves(changes: list[dict], at: datetime) -> tuple[dict[str, datetime], Counter]:
    """({project: when a ticket of it last moved stage}, {project: its merges in the 7 days up
    to `at`}) from stage changes that hold each ticket's together, oldest first. A repeated stage
    is no move, and a ticket's merge is its first move to merged, as in the weekly rows."""
    last: dict[str, datetime] = {}
    merged: Counter = Counter()
    for _, rows in groupby(changes, key=lambda c: c["ticket"]):
        value, landed = object(), False
        for row in rows:
            if row["value"] == value:
                continue
            value, project = row["value"], row["project"]
            last[project] = max(last.get(project, row["at"]), row["at"])
            if value == "merged" and not landed:
                landed = True
                merged[project] += at - PACE < row["at"] <= at
    return last, merged


def _first_reviews(rows: list[dict]) -> tuple[int, int]:
    return sum(r["reviewed"] for r in rows), sum(r["passed_first"] for r in rows)


def snapshot(read: dict, weekly: dict[tuple[str, date], dict], at: datetime) -> dict:
    """What the full pass saves: {at, projects: {id: {state, reason, merged, milestone, spend}}}
    for every software factory project, from the pass's own `read` (its milestones too) and
    `weekly` rows; it reads nothing itself. `merged` and `spend` are of the week `at` is in. The
    next milestone is the first, in the project's order, that is not done and has an open ticket;
    its name is worded as the project page words it."""
    from .screens.factory_project import cleaner   # the screens import much of the daemon
    projects = {p["id"]: p for p in read["projects"] if p["kind"] == "software_factory"}
    asked: dict[str, datetime] = {}
    for d in read["desk"]:
        if d["state"] == "open" and d["blocking"] and d["created_at"] and d["project"] in projects:
            asked[d["project"]] = min(asked.get(d["project"], d["created_at"]), d["created_at"])
    last, merged = _moves(read["changes"], at)
    monday = at.date() - timedelta(days=at.weekday())
    out = {}
    for pid, project in projects.items():
        handover = read["handovers"].get(pid)
        tickets = read["tickets"].get(pid, [])
        left = [t for t in tickets if not factory_mod.finished(t)]
        waiting = Counter(t["milestone"] for t in left)
        upcoming = next((m for m in read["milestones"].get(pid, [])
                         if not m["done_at"] and waiting[m["id"]]), None)
        target = upcoming.get("target") if upcoming else None
        week = weekly.get((pid, monday))
        before = [weekly[pid, w] for w in (monday - timedelta(weeks=n)
                                           for n in range(1, BEFORE_WEEKS + 1)) if (pid, w) in weekly]
        state, reason = judge(Facts(
            resting=rests(project, handover), complete=factory_mod.ready_to_close(project, tickets),
            started=any(_started(t) for t in tickets),
            open=len(left), asked=asked.get(pid), moved=last.get(pid, project["created_at"]),
            target=target, left=waiting[upcoming["id"]] if upcoming else 0, merged=merged[pid],
            week=_first_reviews([week] if week else []), before=_first_reviews(before)), at)
        out[pid] = {
            "state": state, "reason": reason, "merged": week["merged"] if week else 0,
            "milestone": {"name": cleaner(handover)(upcoming["name"]),
                          "target": target.isoformat() if target else None} if upcoming else None,
            "spend": {"cost_usd": week["cost_usd"] if week else 0,
                      "unpriced": week["unpriced"] if week else 0}}
    return {"at": at.astimezone(timezone.utc).isoformat(timespec="seconds"), "projects": out}


# ── what the page shows ───────────────────────────────────────────────────────
def shown(store, projects: list[dict], ids: list[str]) -> dict:
    """The last pass's lines as this viewer reads them: {at, rows}, one row for each of
    `projects` (the software factory projects the viewer reads, by name) that is in `ids`, so no
    other is named or counted. Stuck first, then slipping, then on track, then those the last
    pass did not see; by name within each. `at` is None before the first pass."""
    saved = store.get_setting(SETTING)
    if not saved:
        return {"at": None, "rows": []}
    last = json.loads(saved)
    scope = set(ids)
    unseen = {"state": None, "reason": NO_FIGURES, "merged": None, "milestone": None, "spend": None}
    rows = []
    for p in projects:
        if p["id"] in scope:
            line = last["projects"].get(p["id"], unseen)
            rows.append({"project": {"id": p["id"], "name": p["name"]}, **line,
                         "state_words": PROJECT_HEALTH.get(line["state"])})
    rows.sort(key=lambda r: ORDER.index(r["state"]) if r["state"] else len(ORDER))
    return {"at": last["at"], "rows": rows}
