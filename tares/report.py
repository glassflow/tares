"""The factory's weekly figures per project (TR-1666).

`report_weeks` (the session store) holds one row per project and ISO week in UTC, so a report page
reads those rows and no raw ones. They are worked out from the factory's records (read through the
Store's factory methods) and from `session_usage`, so a rebuild can always write them again. A
background pass keeps them current (`run`).

A pass reads every source once, works out all the (project, week) rows in memory and writes only the
ones that differ. A late event changes an older week (an answer, a fix, a later review round, a long
stage that just ended), and working everything out again cannot miss one. A full pass also writes
four things that are no week's figure: what is stuck at that moment into the setting `report.stuck`
(`_stuck`), the findings that recur into `report.recurring` (`_recurring`), what each merged
ticket and accepted milestone cost into `report.costs` (`_costs`, which ties replies to tickets by
the rule in report_cost.py), and the repository of each ticket's pull request into
`report.ticket_repos` (`_ticket_repos`), so that a page can place a decision and read no ticket.

The columns of a row. Project "" holds what belongs to no project; every duration is in hours:

    merged               tickets whose first change to merged fell in the week
    start_to_merge       [h, ...] first doing to first merged, for those of them that have both
    stage_hours          {stage: {"total": h, "waiting": h}} for doing, review, changes and
                         blocked: finished intervals only, split at Monday 00:00; `waiting` is the
                         part during which an answered blocking question about the ticket was open
    waited_hours         how long tickets waited on a person: for each ticket, the time at least one
                         answered blocking question about it was open (two open at once count once;
                         a question naming no ticket adds nothing), added up over the tickets
    milestones_accepted  milestones whose latest acceptance fell in the week
    reviewed             tickets whose first review round fell in the week
    passed_first         those of them whose first round passed
    rounds               [n, ...] review rounds to date, one number for each of those tickets
    findings             [{kind, severity, blocking, opened, opened_open, opened_fixed, fixed}]:
                         `opened` were found in the week and `opened_open` and `opened_fixed` say
                         where they stand now; `fixed` were fixed by a review made in the week. An
                         architecture finding is counted apart for each repository and carries
                         `repo`, that of its ticket's pull request, left out when there is none
    questions            {asked, blocking, answered, answer_hours: [h, ...]}: every desk item, in
                         the week it was asked
    cost_usd             API-equivalent cost of the week's priced replies
    unpriced             the week's replies that have no price
    cost_by_role         {role: {cost_usd, replies, unpriced}}; "person" is a person's own session
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import threading
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from typing import Callable

from sqlalchemy import and_, case, delete, func, select, union

from . import budget as budget_mod
from . import factory as factory_mod
from . import main_commits, merge_ledger
from . import report_cost
from . import report_health
from .claude_usage_store import TICKET_ROLES
from .envelope import now_utc
from .session_store.tables import pull_request_reads, pull_requests, report_weeks

EVERY = 5 * 60.0          # seconds between passes
FIRST_AFTER = 30.0        # after a start, so startup work goes first
BUILT_SETTING = "report.weeks_built"   # set once the cell's first full build has run
STAGES = ("doing", "review", "changes", "blocked")   # the stages whose time is counted
STUCK_SETTING = "report.stuck"   # what was stuck at the last full pass
STUCK_SHOWN = 5                  # how many of each kind "stuck now" lists
RECURRING_SETTING = "report.recurring"   # the findings that recurred at the last full pass
RECURRING_SHOWN = 5                      # how many recurring findings the page lists
COST_SETTING = "report.costs"    # what tickets and milestones had cost at the last full pass
COST_SHOWN = 5                   # how many of the most expensive of each the page lists
NAMED_KINDS = frozenset(kind for kind, _ in factory_mod.FINDING_KINDS)
ARCHITECTURE = "architecture"   # the finding kind counted by repository
RISE_WEEKS = 4            # "rising": this many finished weeks, each with more than the one before
DECISIONS_SHOWN = 5       # how many decisions the architecture section lists for one repository
TICKET_REPOS_SETTING = "report.ticket_repos"   # each ticket's repository at the last full pass
_MERGE_ASK = re.compile(r"Merge PR #\d+\b")   # the merge queue's own question (merge_queue._ask)
BUCKET_EDGES = (1, 4, 24, 72)    # start to merge, hours; a time on an edge is in the bucket above it
NO_PROJECT = ""
PERSON = "person"         # the role of a session that is no station's
JSON_COLUMNS = ("start_to_merge", "stage_hours", "rounds", "findings", "questions", "cost_by_role")
_ZERO = timedelta()
_PASS = threading.Lock()  # one pass at a time: an older read must not overwrite a newer one


# ── the four decided rules (D50), each in one place ──────────────────────────
# Cost, the week, what counts as waiting and what counts as a round. With them: a stage that has
# not ended and a question not answered yet add no time to a week's totals.
def week_of(at: date | datetime) -> date:
    """The week rule: a figure belongs to the ISO week, in UTC, of the moment it happened, and a
    week is named by its Monday. (`usage_by_week` groups replies the same way in SQL.)"""
    day = _utc(at).date() if isinstance(at, datetime) else at
    return day - timedelta(days=day.weekday())


def split_weeks(start: datetime, end: datetime):
    """The week rule for a span of time: (week, from, to) for each week it touches, cut at
    Monday 00:00 UTC. Nothing for a span that does not move forward."""
    start, end = _utc(start), _utc(end)
    while start < end:
        week = week_of(start)
        cut = min(end, datetime.combine(week + timedelta(days=7), time(), timezone.utc))
        yield week, start, cut
        start = cut


def cost_project(project: str | None, live: set[str]) -> str:
    """Where a reply's cost goes. `project` is the one `usage_by_week` names, which is none for a
    crew station's unstamped reply and for a reply nothing claims. None, or a project that is no
    more, goes to the "" rows, so the weeks still add up to everything spent."""
    return project if project in live else NO_PROJECT


def waiting_span(item: dict) -> tuple[datetime, datetime] | None:
    """When a desk item held work up for a person: from asked to answered, for a blocking item
    that was answered. Open and withdrawn items, and ones that block nothing, never count. A merge
    that waits for approval is such an item already, so no merge queue time is added."""
    if not (item["blocking"] and item["state"] == "answered"
            and item["created_at"] and item["closed_at"]):
        return None
    return _utc(item["created_at"]), _utc(item["closed_at"])


def counted_rounds(reviews: list[dict]) -> list[dict]:
    """The reviews of a ticket that are rounds: all but the merge queue's automatic passes."""
    return [r for r in reviews if not factory_mod.automatic_pass(r)]


# ── percentiles over the stored lists ─────────────────────────────────────────
def percentile(values: list[float], q: float) -> float | None:
    """The `q` (0 to 1) percentile as SQL's percentile_cont gives it: linear interpolation between
    the two nearest of the sorted values. None for no values."""
    xs = sorted(values)
    if not xs:
        return None
    at = q * (len(xs) - 1)
    low = int(at)
    high = min(low + 1, len(xs) - 1)
    return xs[low] + (xs[high] - xs[low]) * (at - low)


def percentiles(values: list[float]) -> dict[str, float | None]:
    """{p50, p75, p90} of the values, for a list joined from any number of rows."""
    return {f"p{n}": percentile(values, n / 100) for n in (50, 75, 90)}


# ── working the figures out ───────────────────────────────────────────────────
def _utc(at: datetime) -> datetime:
    """The same moment in UTC; a time with no zone is UTC."""
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def _hours(span: timedelta) -> float:
    return round(span.total_seconds() / 3600, 4)


def _cell() -> dict:
    return {"merged": 0, "start_to_merge": [], "stages": {s: [_ZERO, _ZERO] for s in STAGES},
            "waited": _ZERO, "milestones": 0, "reviewed": 0, "passed_first": 0, "rounds": [],
            "findings": {}, "asked": 0, "blocking": 0, "answered": 0, "answer_hours": [],
            "cost": {}}


def _union(spans: list[tuple]) -> list[tuple]:
    """The spans with the overlapping ones joined, so no moment is counted twice."""
    out: list[tuple] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _ticket_refs(tickets: dict[str, list[dict]]) -> dict[tuple[str, str], str]:
    """{(project, REF): ticket id}: what a stored ticket label (T3, ENG-12) names within its
    project. A deleted ticket's label names nothing any more."""
    ids: dict[tuple[str, str], str] = {}
    for project, rows in tickets.items():
        for t in rows:
            for ref in (t["id"], t.get("identifier")):
                if ref:
                    ids[project, ref.upper()] = t["id"]
        for t in rows:      # after, so a number never takes an identifier's place
            if t.get("number"):
                ids.setdefault((project, f"T{t['number']}"), t["id"])
    return ids


def _pr_repos(tickets: dict[str, list[dict]]) -> dict[tuple[str, str], str]:
    """{(project, ticket id): the repository of the ticket's pull request}, for those with one."""
    return {(project, t["id"]): t["pr"]["repo"] for project, rows in tickets.items() for t in rows
            if (t.get("pr") or {}).get("repo")}


def _ticket_repos(tickets: dict[str, list[dict]]) -> dict[str, dict[str, str]]:
    """{project: {REF: the repository of that ticket's pull request}}, under every label that
    names a ticket (_ticket_refs). A ticket with no pull request is left out."""
    repos = _pr_repos(tickets)
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for (project, ref), tid in _ticket_refs(tickets).items():
        if (project, tid) in repos:
            out[project][ref] = repos[project, tid]
    return out


def _ticket_waits(items: list[dict], tickets: dict[str, list[dict]]) -> dict[tuple, list[tuple]]:
    """{(project, ticket id): the joined spans it waited on a person}. A desk item names tickets by
    their label within its project (_ticket_refs)."""
    ids = _ticket_refs(tickets)
    waits: dict[tuple, list[tuple]] = defaultdict(list)
    for item in items:
        span = waiting_span(item)
        if span:
            for ref in item["tickets"]:
                tid = ids.get((item["project"], str(ref).upper()))
                if tid:
                    waits[item["project"], tid].append(span)
    return {key: _union(spans) for key, spans in waits.items()}


def _add_waited(cells, waits: dict[tuple, list[tuple]]) -> None:
    """The time tickets waited on a person, from the same spans the stage split uses."""
    for (project, _), spans in waits.items():
        for span in spans:
            for week, start, end in split_weeks(*span):
                cells[project, week]["waited"] += end - start


def _add_stages(cells, changes: list[dict], waits: dict[tuple, list[tuple]], live: set[str]) -> None:
    """Tickets merged, start to merge, and the time spent in each stage."""
    for ticket, rows in groupby(changes, key=lambda c: c["ticket"]):
        moves: list[dict] = []
        for row in rows:        # every set_stage writes a row: a repeated stage is no move
            if not moves or moves[-1]["value"] != row["value"]:
                moves.append(row)
        first = {}
        for move in moves:
            first.setdefault(move["value"], move)
        merged, doing = first.get("merged"), first.get("doing")
        if merged and merged["project"] in live:
            cell = cells[merged["project"], week_of(merged["at"])]
            cell["merged"] += 1
            if doing and _utc(doing["at"]) < _utc(merged["at"]):
                cell["start_to_merge"].append(_hours(_utc(merged["at"]) - _utc(doing["at"])))
        for move, following in zip(moves, moves[1:]):
            if move["value"] not in STAGES or move["project"] not in live:
                continue
            spans = waits.get((move["project"], ticket), [])
            for week, start, end in split_weeks(move["at"], following["at"]):
                spent = cells[move["project"], week]["stages"][move["value"]]
                spent[0] += end - start
                spent[1] += sum((max(min(end, b) - max(start, a), _ZERO) for a, b in spans), _ZERO)


def _add_desk(cells, items: list[dict], live: set[str]) -> None:
    """Questions asked and answered, in the week they were asked."""
    for item in items:
        project = item["project"] or NO_PROJECT
        if project != NO_PROJECT and project not in live:
            continue
        if item["created_at"]:
            cell = cells[project, week_of(item["created_at"])]
            cell["asked"] += 1
            cell["blocking"] += int(item["blocking"])
            if item["state"] == "answered":
                cell["answered"] += 1
                if item["closed_at"]:
                    cell["answer_hours"].append(
                        _hours(_utc(item["closed_at"]) - _utc(item["created_at"])))


def _finding(cell: dict, key: tuple) -> dict:
    return cell["findings"].setdefault(key, {"opened": 0, "opened_open": 0, "opened_fixed": 0,
                                             "fixed": 0})


def _add_reviews(cells, reviews: list[dict], findings: list[dict], live: set[str],
                 repos: dict[tuple[str, str], str]) -> None:
    """Review rounds, in the week of a ticket's first, and findings opened and fixed. `repos`
    (_pr_repos) places the architecture findings. A finding row names no ticket, so it takes the
    one of its project's review at the same moment; without exactly one, its repo stays ""."""
    for _, rows in groupby(reviews, key=lambda r: r["ticket"]):
        rounds = counted_rounds(list(rows))
        if not rounds or rounds[0]["project"] not in live:
            continue
        first = rounds[0]
        cell = cells[first["project"], week_of(first["at"])]
        cell["reviewed"] += 1
        cell["passed_first"] += int(first["verdict"] == "pass")
        cell["rounds"].append(len(rounds))
    reviewed_at = {r["id"]: r["at"] for r in reviews}
    tickets_at: dict[tuple[str, str], set[str]] = {}
    for r in reviews:
        if r["at"]:
            tickets_at.setdefault((r["project"], r["at"]), set()).add(r["ticket"] or "")
    for f in findings:
        if f["project"] not in live:
            continue
        repo = ""
        if f["kind"] == ARCHITECTURE:
            named = tickets_at.get((f["project"], f["found_at"]), set())
            ticket = next(iter(named)) if len(named) == 1 else ""
            repo = repos.get((f["project"], ticket), "") if ticket else ""
        key = (f["kind"] or "", f["severity"] or "", f["blocking"], repo)
        if f["found_at"]:
            group = _finding(cells[f["project"], week_of(f["found_at"])], key)
            group["opened"] += 1
            group["opened_fixed" if f["state"] == "fixed" else "opened_open"] += 1
        if f["state"] == "fixed" and f["fixed_in"] in reviewed_at:
            week = week_of(reviewed_at[f["fixed_in"]])
            _finding(cells[f["project"], week], key)["fixed"] += 1


def _add_milestones(cells, store, live: set[str]) -> None:
    project_of = {m["id"]: project
                  for project, rows in store.milestones_by_project(sorted(live)).items()
                  for m in rows}
    for mid, accepted in store.milestone_acceptances(list(project_of)).items():
        if accepted["at"]:
            cells[project_of[mid], week_of(accepted["at"])]["milestones"] += 1


def _add_cost(cells, usage: list[dict], live: set[str]) -> None:
    for u in usage:
        cell = cells[cost_project(u["project"], live), u["week"]]
        role = cell["cost"].setdefault(u["role"] or PERSON, [0.0, 0, 0])
        role[0] += u["cost_usd"]
        role[1] += u["replies"]
        role[2] += u["unpriced"]


def _row(cell: dict) -> dict:
    """A cell as the table's columns (all but the key and updated_at), the lists sorted so the
    same records always give the same text."""
    values = {
        "merged": cell["merged"],
        "start_to_merge": sorted(cell["start_to_merge"]),
        "stage_hours": {s: {"total": _hours(total), "waiting": _hours(waiting)}
                        for s, (total, waiting) in cell["stages"].items()},
        "waited_hours": _hours(cell["waited"]),
        "milestones_accepted": cell["milestones"],
        "reviewed": cell["reviewed"],
        "passed_first": cell["passed_first"],
        "rounds": sorted(cell["rounds"]),
        "findings": [{"kind": kind, "severity": severity, "blocking": blocking,
                      **({"repo": repo} if repo else {}), **counts}
                     for (kind, severity, blocking, repo), counts
                     in sorted(cell["findings"].items())],
        "questions": {"asked": cell["asked"], "blocking": cell["blocking"],
                      "answered": cell["answered"],
                      "answer_hours": sorted(cell["answer_hours"])},
        "cost_usd": round(sum(v[0] for v in cell["cost"].values()), 6),
        "unpriced": sum(v[2] for v in cell["cost"].values()),
        "cost_by_role": {role: {"cost_usd": round(v[0], 6), "replies": v[1], "unpriced": v[2]}
                         for role, v in cell["cost"].items()},
    }
    for column in JSON_COLUMNS:
        values[column] = json.dumps(values[column], sort_keys=True, separators=(",", ":"))
    return values


def _live(store) -> set[str]:
    return {p["id"] for p in store.list_projects()}


def _read(store) -> dict:
    """The records a pass works from that more than one of its figures needs: those of the
    projects that exist, and of a ticket and a desk item only the columns a figure uses."""
    projects = store.list_projects()
    ids = sorted(p["id"] for p in projects)
    return {"projects": projects, "desk": store.report_desk(ids),
            "tickets": store.report_tickets(ids), "changes": store.all_stage_changes(ids),
            "reviews": store.all_reviews(ids), "handovers": store.handovers_by_project(ids)}


def _compute(store, week: date | None = None,
             read: dict | None = None) -> dict[tuple[str, date], dict]:
    """{(project, week): row} from one read of each source, no query per cell. With `week`, the
    replies are read for that week only, so only that week's rows are whole."""
    read = read or _read(store)
    live = {p["id"] for p in read["projects"]}
    cells: dict = defaultdict(_cell)
    items = read["desk"]
    waits = _ticket_waits(items, read["tickets"])
    _add_stages(cells, read["changes"], waits, live)
    _add_waited(cells, waits)
    _add_desk(cells, items, live)
    _add_reviews(cells, read["reviews"], store.all_review_findings(sorted(live)), live,
                 _pr_repos(read["tickets"]))
    _add_milestones(cells, store, live)
    since = until = None
    if week is not None:
        since = datetime.combine(week, time(), timezone.utc)
        until = since + timedelta(days=7)
    _add_cost(cells, store.usage_by_week(since, until), live)
    return {key: _row(cell) for key, cell in cells.items()}


# ── stuck now ─────────────────────────────────────────────────────────────────
def _stamp(at: datetime) -> str:
    """A moment as the snapshot writes it: all one width, so the text sorts as the moments do."""
    return _utc(at).isoformat(timespec="seconds")


def _oldest(row: dict) -> tuple:
    return row["at"], row["number"] or 0, row["label"]


def _stage_since(changes: list[dict], stage: str) -> datetime | None:
    """When a ticket came into `stage`: the first change of the last run of that value in its
    history (every set_stage writes a change, and a repeated stage is no move). None when the
    history does not end in that stage."""
    since = None
    for change in reversed(changes):
        if change["value"] != stage:
            break
        since = change["at"]
    return since


def _stuck(read: dict, at: datetime) -> dict:
    """What is stuck at `at`, kept per project so page() can merge the ones a viewer reads:
    {at, projects: {id: {questions, tickets}}, unfiled}. Each of the two is {count, top}, `top`
    the STUCK_SHOWN oldest. `unfiled` holds every question of no project with whom it is for,
    because who reads one is decided per viewer. A question is stuck when it is open and marked
    blocking; a ticket, when it sits in one of STAGES. Neither is, in a project that is finished
    or kept for later. Text is worded as the project page words it (no folder of the crew's
    machine)."""
    from .screens.factory_project import cleaner   # the screens import much of the daemon
    live = {p["id"]: p for p in read["projects"]}
    clean = {pid: cleaner(read["handovers"].get(pid)) for pid in live}
    resting = {pid for pid, p in live.items()
               if report_health.rests(p, read["handovers"].get(pid))}
    questions: dict[str, list[dict]] = defaultdict(list)
    unfiled = []
    for d in read["desk"]:
        if d["state"] != "open" or not d["blocking"] or not d["created_at"]:
            continue
        pid = d["project"]
        row = {"number": d["number"], "label": d["label"], "at": _stamp(d["created_at"])}
        if not pid:
            unfiled.append({**row, "text": d["question"], "project": None,
                            "to_person_id": d.get("to_person_id")})
        elif pid in live and pid not in resting:
            questions[pid].append({**row, "text": clean[pid](d["question"])})
    history = {ticket: list(rows)
               for ticket, rows in groupby(read["changes"], key=lambda c: c["ticket"])}
    tickets: dict[str, list[dict]] = defaultdict(list)
    for pid, rows in read["tickets"].items():
        if pid in resting:
            continue
        for t in rows:
            if t["stage"] not in STAGES or factory_mod.state_of(t) in ("merged", "canceled"):
                continue
            since = _stage_since(history.get(t["id"], []), t["stage"])
            if since:
                tickets[pid].append({"number": t.get("number"), "label": factory_mod.label(t),
                                     "title": clean[pid](t["title"]), "stage": t["stage"],
                                     "at": _stamp(since)})

    def top(rows: list[dict]) -> dict:
        return {"count": len(rows), "top": sorted(rows, key=_oldest)[:STUCK_SHOWN]}

    return {"at": _stamp(at), "unfiled": unfiled,
            "projects": {pid: {"questions": top(questions.get(pid, [])),
                               "tickets": top(tickets.get(pid, []))}
                         for pid in sorted(set(questions) | set(tickets))}}


def _stuck_now(store, visible: dict[str, dict], ids: list[str],
               asks_me: Callable[[dict], bool] | None) -> dict | None:
    """The last pass's "stuck now" as this viewer reads it: only the projects in `ids` (all of
    them in `visible`), and the questions of no project that `asks_me` lets through (None: the
    scope holds none). Counted and cut after that, so nothing else is named or counted. None
    before the first pass."""
    saved = store.get_setting(STUCK_SETTING)
    if not saved:
        return None
    snapshot = json.loads(saved)
    out: dict = {"at": snapshot["at"]}
    for kind in ("questions", "tickets"):
        count, rows = 0, []
        for pid in ids:
            part = snapshot["projects"].get(pid)
            if part:
                count += part[kind]["count"]
                rows += [{**row, "project": {"id": pid, "name": visible[pid]["name"]}}
                         for row in part[kind]["top"]]
        if kind == "questions" and asks_me:
            for row in snapshot["unfiled"]:
                if asks_me(row):
                    count += 1
                    rows.append({k: v for k, v in row.items() if k != "to_person_id"})
        out[kind] = {"count": count, "rows": sorted(rows, key=_oldest)[:STUCK_SHOWN]}
    return out


# ── recurring findings ────────────────────────────────────────────────────────
def _recurring(store, read: dict, at: datetime) -> dict:
    """What a full pass saves of the recurring findings: for each repo a ticket's PR names, each
    kind found on RECUR_MIN or more of its tickets in the RECUR_DAYS before `at`, with the
    (project id, ticket label) pairs it was found on, so a read can count its own projects."""
    tickets = {(pid, t["id"]): t for pid, rows in read["tickets"].items() for t in rows}
    since = at - timedelta(days=factory_mod.RECUR_DAYS)
    repo_of = {t["id"]: (t["pr"] or {}).get("repo") for t in tickets.values()}
    by_repo: dict = defaultdict(list)       # repo -> the findings on its tickets, oldest first
    for finding in store.findings_since([p["id"] for p in read["projects"]], since):
        if repo_of.get(finding["ticket"]):
            by_repo[repo_of[finding["ticket"]]].append(finding)
    out = []
    for repo in sorted(by_repo):
        found = factory_mod.recurring_refs(by_repo[repo], lambda *key: tickets.get(key))
        out += [{"repo": repo, "kind": kind, "refs": sorted(k["refs"])}
                for kind, k in found.items() if len(k["refs"]) >= factory_mod.RECUR_MIN]
    return {"at": _stamp(at), "rows": out}


def _recurring_now(store, visible: dict[str, dict], ids: list[str],
                   accepted_rules: Callable[[], set[tuple]]) -> dict | None:
    """The last pass's recurring findings over the projects in `ids` (all of them in `visible`): a
    row per repo and kind, counted over those projects and only then held to RECUR_MIN; the
    RECURRING_SHOWN highest counts. A row is `rule_accepted` when `accepted_rules` has its repo
    and kind, whatever the scope. None before the first pass."""
    saved = store.get_setting(RECURRING_SETTING)
    if not saved:
        return None
    snapshot = json.loads(saved)
    names = {i: visible[i]["name"] for i in ids}
    rows = []
    for part in snapshot["rows"]:
        refs = [(pid, ticket) for pid, ticket in part["refs"] if pid in names]
        row = factory_mod.recurring_row(part["kind"], refs, names)
        if row:
            rows.append({"repo": part["repo"], **row})
    rows.sort(key=lambda r: (-r["count"], r["repo"], r["kind"] or ""))
    rows = rows[:RECURRING_SHOWN]
    ruled = accepted_rules() if rows else set()
    return {"at": snapshot["at"], "days": factory_mod.RECUR_DAYS,
            "rows": [{**r, "rule_accepted": (r["repo"], r["kind"]) in ruled} for r in rows]}


# ── ticket costs ──────────────────────────────────────────────────────────────
def _costs(store, read: dict, weekly: dict[tuple[str, date], dict], at: datetime) -> dict:
    """What a full pass saves of the ticket costs: {at, tickets, milestones, untied}. A reply is
    tied to tickets by the rule in report_cost.py, which is approximate. `tickets` holds each merged
    ticket with the cost of its whole life, in the week of its first merge; `milestones` each
    accepted one with the cost of all its tickets, in the week of its latest acceptance; `untied`
    the [project, week, cost, replies with no price] tied to no ticket. `weekly` is the same pass's
    rows (`_compute`), which say what the roles that never take a ticket spent. A ticket or
    milestone that no longer exists is in neither list."""
    from .screens.factory_project import cleaner   # the screens import much of the daemon
    live = {p["id"] for p in read["projects"]}
    clean = {pid: cleaner(read["handovers"].get(pid)) for pid in live}
    tickets = {t["id"]: (pid, t) for pid, rows in read["tickets"].items() for t in rows}
    changes = [{**c, "at": _utc(c["at"])} for c in read["changes"]]
    holders = [{**h, "at": _utc(h["at"])} for h in store.all_holder_changes(sorted(live))]
    replies, builders = store.ticket_replies()
    ties = report_cost.Ties(
        {ticket: pid for ticket, (pid, _) in tickets.items()},
        {p["id"] for p in read["projects"] if p["scope"] == "private"},
        builders, changes, holders)
    spent: dict = defaultdict(float)
    no_price: dict = defaultdict(set)             # the replies with no price, each once per ticket
    untied: dict = defaultdict(lambda: [0.0, 0])

    def add_untied(key: tuple, cost: float, unpriced: int) -> None:
        untied[key][0] += cost
        untied[key][1] += unpriced

    for number, r in enumerate(replies):
        counted, when = cost_project(r.proj, live), _utc(r.at)
        takers = ties.shares(counted, r.role, r.station, r.parent, r.home or r.proj, when)
        for ticket, share in takers.items():
            if r.cost is None:
                no_price[ticket].add(number)
            else:
                spent[ticket] += r.cost * share
        if not ties.tied(counted, takers):
            add_untied((counted, week_of(when)), r.cost or 0.0, int(r.cost is None))
    for (project, week), row in weekly.items():
        for role, v in json.loads(row["cost_by_role"]).items():
            if role not in TICKET_ROLES:
                add_untied((project, week), v["cost_usd"], v["unpriced"])

    first: dict = {}                              # (ticket, stage) -> when it first came into it
    for c in changes:
        first.setdefault((c["ticket"], c["value"]), c["at"])
    rounds = {ticket: len(counted_rounds(list(rows)))
              for ticket, rows in groupby(read["reviews"], key=lambda r: r["ticket"])}

    def hours(start: datetime | None, end: datetime) -> float | None:
        return _hours(end - start) if start and start < end else None

    merged = []
    members: dict = defaultdict(list)             # (project, milestone) -> its tickets
    for ticket, (pid, t) in tickets.items():
        if t["milestone"]:
            members[pid, t["milestone"]].append(ticket)
        done = first.get((ticket, "merged"))
        if done:
            merged.append({"project": pid, "number": t.get("number"), "label": factory_mod.label(t),
                           "title": clean[pid](t["title"]), "week": week_of(done).isoformat(),
                           "cost_usd": round(spent.get(ticket, 0.0), 6),
                           "unpriced": len(no_price.get(ticket, ())),
                           "rounds": rounds.get(ticket, 0),
                           "hours": hours(first.get((ticket, "doing")), done)})
    milestones = {m["id"]: m for rows in read["milestones"].values() for m in rows}
    accepted = []
    for mid, acceptance in store.milestone_acceptances(list(milestones)).items():
        if not acceptance["at"]:
            continue
        m, when = milestones[mid], _utc(acceptance["at"])
        pid = m["project"]
        its = members.get((pid, mid), [])
        starts = [first[t, "doing"] for t in its if (t, "doing") in first]
        accepted.append({"project": pid, "id": mid, "name": clean[pid](m["name"]),
                         "week": week_of(when).isoformat(),
                         "cost_usd": round(sum(spent.get(t, 0.0) for t in its), 6),
                         "unpriced": len(set().union(*(no_price.get(t, ()) for t in its))),
                         "rounds": sum(rounds.get(t, 0) for t in its),
                         "hours": hours(min(starts, default=None), when), "tickets": len(its)})
    return {"at": _stamp(at),
            "tickets": sorted(merged, key=lambda r: (r["project"], r["number"] or 0, r["label"])),
            "milestones": sorted(accepted, key=lambda r: (r["project"], r["id"])),
            "untied": [[project, week.isoformat(), round(cost, 6), unpriced]
                       for (project, week), (cost, unpriced) in sorted(untied.items())]}


def _money(amount: list) -> dict:
    """[cost, replies with no price] as the Cost section says an amount."""
    return {"cost_usd": round(amount[0], 6), "unpriced": amount[1]}


def _costs_now(store, visible: dict[str, dict], ids: list[str], weeks: list[date],
               rest: bool) -> dict | None:
    """The last pass's ticket costs over the projects in `ids` (all of them in `visible`) and the
    Mondays `weeks`: {at, weeks, milestones, top_tickets, top_milestones, untied}. `weeks` gives
    the mean cost of the tickets first merged in each (None with none), `milestones` the mean cost
    of the accepted ones, and the top lists hold the COST_SHOWN highest that have a cost or a reply
    with no price. `rest` (the whole factory) adds what belongs to no project to what is tied to no
    ticket. None before the first pass."""
    saved = store.get_setting(COST_SETTING)
    if not saved:
        return None
    snapshot = json.loads(saved)
    keep, span = set(ids), [w.isoformat() for w in weeks]
    in_span = set(span)

    def shown(rows: list[dict]) -> list[dict]:
        return [{**r, "project_name": visible[r["project"]]["name"]} for r in rows
                if r["project"] in keep and r["week"] in in_span]

    def mean(rows: list[dict]) -> float | None:
        return round(sum(r["cost_usd"] for r in rows) / len(rows), 6) if rows else None

    def top(rows: list[dict]) -> list[dict]:
        return sorted((r for r in rows if r["cost_usd"] or r["unpriced"]),
                      key=lambda r: (-r["cost_usd"], -r["unpriced"], r["project_name"].lower(),
                                     r["project"], r.get("number") or 0,
                                     r.get("label") or r.get("id")))[:COST_SHOWN]

    merged, accepted = shown(snapshot["tickets"]), shown(snapshot["milestones"])
    by_week: dict = defaultdict(list)
    for r in merged:
        by_week[r["week"]].append(r)
    untied, nowhere = [0.0, 0], [0.0, 0]
    for project, week, cost, unpriced in snapshot["untied"]:
        if week in in_span and (project in keep or rest and project == NO_PROJECT):
            for into in (untied, nowhere) if project == NO_PROJECT else (untied,):
                into[0] += cost
                into[1] += unpriced
    return {"at": snapshot["at"],
            "weeks": [{"week": w, "merged": len(by_week[w]), "mean_cost_usd": mean(by_week[w]),
                       "unpriced_tickets": sum(bool(r["unpriced"]) for r in by_week[w])}
                      for w in span],
            "milestones": {"accepted": len(accepted), "mean_cost_usd": mean(accepted),
                           "unpriced_milestones": sum(bool(r["unpriced"]) for r in accepted)},
            "top_tickets": top(merged), "top_milestones": top(accepted),
            "untied": {**_money(untied), "no_project": _money(nowhere) if rest else None}}


# ── the table ─────────────────────────────────────────────────────────────────
def _write(store, rows: dict[tuple[str, date], dict], only: tuple[str, date] | None = None) -> dict:
    """Make the table (or the one row `only` names) hold exactly `rows`: a row that differs is
    written, a row with nothing to say any more goes. Returns {rows, changed, removed}."""
    t = report_weeks
    scope = [] if only is None else [t.c.project == only[0], t.c.week == only[1]]
    at = now_utc()
    with store.sessions_db.begin() as conn:
        have = {(r.project, r.week): r._mapping for r in conn.execute(select(t).where(*scope))}
        changed = [{"project": key[0], "week": key[1], "updated_at": at, **row}
                   for key, row in rows.items()
                   if key not in have or any(have[key][c] != v for c, v in row.items())]
        gone = [key for key in have if key not in rows]
        for project, week in gone:
            conn.execute(delete(t).where(t.c.project == project, t.c.week == week))
        if changed:
            insert = store.sessions_db.upsert(t)
            conn.execute(insert.on_conflict_do_update(
                index_elements=[t.c.project, t.c.week],
                set_={c.name: insert.excluded[c.name] for c in t.columns if not c.primary_key}),
                changed)
    if changed:
        # a project deleted since its records were read must not come back: delete_project takes
        # the project away first and its rows after, so one of the two sees the other
        keep = sorted(_live(store) | {NO_PROJECT})
        with store.sessions_db.begin() as conn:
            conn.execute(delete(t).where(t.c.project.not_in(keep)))
    return {"rows": len(rows), "changed": len(changed), "removed": len(gone)}


def rebuild_all(store) -> dict:
    """Work out every week of every project again, what is stuck now, the findings that recur,
    the ticket costs, each ticket's repository and each project's health line. Returns {rows,
    changed, removed} of the weekly rows."""
    with _PASS:
        at = now_utc()
        read = _read(store)
        # the ticket costs and the health lines both go by the milestones: read once for the two
        read["milestones"] = store.milestones_by_project(sorted(p["id"] for p in read["projects"]))
        rows = _compute(store, read=read)
        out = _write(store, rows)
        for key, value in ((STUCK_SETTING, _stuck(read, at)),
                           (RECURRING_SETTING, _recurring(store, read, at)),
                           (COST_SETTING, _costs(store, read, rows, at)),
                           (TICKET_REPOS_SETTING, _ticket_repos(read["tickets"])),
                           (report_health.SETTING, report_health.snapshot(read, rows, at))):
            store.set_setting(key, json.dumps(value, sort_keys=True, separators=(",", ":")))
        return out


def rebuild_week(store, project: str, week: date | datetime) -> dict:
    """Work out one project's one week again (`week` is any day or moment in it; project "" is
    what belongs to none). Returns {rows, changed, removed}."""
    key = (project or NO_PROJECT, week_of(week))
    with _PASS:
        rows = _compute(store, key[1])
        return _write(store, {key: rows[key]} if key in rows else {}, only=key)


def refresh_recent(store) -> dict:
    """Bring the table up to date with what happened lately, in whichever week it counts. A late
    event can change any older week and working them all out is cheap, so this is a full pass
    that writes only what differs."""
    return rebuild_all(store)


def read_weeks(store, projects: list[str] | None = None, from_: date | datetime | None = None,
               to: date | datetime | None = None) -> list[dict]:
    """The rows of `projects` (None: all of them; "" asks for what belongs to no project) from
    the week `from_` is in to the week `to` is in, both included (None: no limit), ordered by week
    and project, with the JSON columns parsed and `week` its Monday as a date."""
    if projects is not None and not projects:
        return []
    t = report_weeks
    q = select(t).order_by(t.c.week, t.c.project)
    if projects is not None:
        q = q.where(t.c.project.in_(list(projects)))
    if from_ is not None:
        q = q.where(t.c.week >= week_of(from_))
    if to is not None:
        q = q.where(t.c.week <= week_of(to))
    with store.sessions_db.read() as conn:
        rows = [dict(r._mapping) for r in conn.execute(q)]
    for row in rows:
        for column in JSON_COLUMNS:
            row[column] = json.loads(row[column])
    return rows


# ── the Report page's one read ────────────────────────────────────────────────
DEFAULT_WEEKS = 8
MAX_YEARS = 2         # between the dates as written; widened to whole weeks it can be 106 columns
FIRST_YEAR = 2000     # an earlier date is a typo, and the week arithmetic stays in range
CANNOT_SEE = (
    "Work done outside Tares.",
    "Your bill: cost is API-equivalent (list prices), not what a subscription charges.",
)


def _review_figures(rows: list[dict]) -> dict:
    """The pass rate and rounds of the tickets first reviewed in the weekly rows `rows`, as the
    Delivered and Review sections both say them."""
    rounds = [n for r in rows for n in r["rounds"]]
    return {
        "first_pass": {"passed": sum(r["passed_first"] for r in rows),
                       "reviewed": sum(r["reviewed"] for r in rows)},
        "rounds_per_ticket": sum(rounds) / len(rounds) if rounds else None,
    }


def _delivered_figures(rows: list[dict]) -> dict:
    """What was delivered in the weekly rows `rows`. Durations are in hours."""
    hours = [h for r in rows for h in r["start_to_merge"]]
    return {
        "merged": sum(r["merged"] for r in rows),
        "milestones_accepted": sum(r["milestones_accepted"] for r in rows),
        "projects_merged": len({r["project"] for r in rows if r["merged"]}),
        "start_to_merge": {"p50": percentile(hours, 0.5), "p90": percentile(hours, 0.9),
                           "tickets": len(hours)},      # of `merged`: those with a start
        **_review_figures(rows),
    }


def delivered(rows: list[dict], weeks: list[date], before: list[dict] | tuple = ()) -> dict:
    """The Delivered section (TR-1668): the figures of the range, the same figures for the rows
    `before` it (None when no project has a row there: cost nothing claims is no figure of what
    was delivered), and what merged week by week."""
    by_week = defaultdict(list)
    for r in rows:
        by_week[r["week"]].append(r)
    return {
        **_delivered_figures(rows),
        "previous": _delivered_figures(before)
                    if any(r["project"] != NO_PROJECT for r in before) else None,
        "weeks": [{"week": w.isoformat(),
                   "merged": sum(r["merged"] for r in by_week[w]),
                   "p50": percentile([h for r in by_week[w] for h in r["start_to_merge"]], 0.5)}
                  for w in weeks],
    }


def pr_figures(store, ids: list[str], weeks: list[date], section: dict) -> dict | None:
    """Add the pull requests of the projects `ids` to the Delivered `section` (TR-1679), from the
    pull request table, which the facts pass keeps (pr_facts.py): those merged in the range and in
    as many weeks before it, those open now, and those merged and opened week by week. The one
    grouped statement reads only those rows (open and seen now, merged in the weeks from the first
    compared one to the range's end, or opened in the range), never every pull request the projects
    have had. What the page says about the reads, when facts were last read (`read_at`, null before
    the first read) and the repositories the cell cannot read (`unreadable`: GitHub refused one
    after the last read that worked), comes from `pull_request_reads`, a few rows per project that
    the pass keeps. None with nothing to say of these projects."""
    p, r = pull_requests, pull_request_reads

    def in_weeks(column, first: date, after: date):
        return and_(column >= datetime.combine(first, time(), timezone.utc),
                    column < datetime.combine(after, time(), timezone.utc))

    def count(*when):
        return func.sum(case((and_(*when), 1), else_=0))

    week = timedelta(weeks=1)
    end = weeks[-1] + week
    first_merged = weeks[0] - len(weeks) * week
    # bounded in SQL: three ranges of the projects' rows, each served by an index, which UNION
    # makes one set (a pull request in two of them counts once); the figures are taken from it
    arms = [select(p.c.repo, p.c.number, p.c.state, p.c.state_seen, p.c.merged_at, p.c.created_at)
            .where(p.c.project.in_(ids), where)
            for where in (and_(p.c.state == "open", p.c.state_seen.is_(True)),
                          in_weeks(p.c.merged_at, first_merged, end),
                          in_weeks(p.c.created_at, weeks[0], end))]
    u = union(*arms).subquery()
    columns = [count(u.c.state == "open", u.c.state_seen.is_(True)).label("open"),
               count(in_weeks(u.c.merged_at, first_merged, weeks[0])).label("before")]
    for i, w in enumerate(weeks):
        columns += [count(in_weeks(u.c.merged_at, w, w + week)).label(f"merged{i}"),
                    count(in_weeks(u.c.created_at, w, w + week)).label(f"opened{i}")]
    row, reads = {}, []
    if ids:
        with store.sessions_db.read() as conn:
            row = dict(conn.execute(select(*columns)).mappings().one())
            reads = conn.execute(select(r.c.repo, r.c.repo_name, r.c.read_at, r.c.refused_at)
                                 .where(r.c.project.in_(ids)).order_by(r.c.repo)).all()

    def total(column: str) -> int:
        return int(row.get(column) or 0)

    for i, its in enumerate(section["weeks"]):
        its.update(prs_merged=total(f"merged{i}"), prs_opened=total(f"opened{i}"))
    section.update(prs_merged=sum(w["prs_merged"] for w in section["weeks"]), prs_open=total("open"))
    before = total("before")
    if before and not section["previous"]:      # merges alone are figures of the weeks before
        section["previous"] = _delivered_figures([])
    if section["previous"]:
        section["previous"]["prs_merged"] = before
    figures = (total("open"), before, *(total(f"{c}{i}") for i in range(len(weeks)) for c in ("merged", "opened")))
    if not reads and not any(figures):
        return None
    good = {x.read_at for x in reads if x.read_at}
    # a repository two projects share is told once, as the later of its two readings says
    seen: dict[str, tuple] = {}
    for x in reads:
        old = seen.get(x.repo)
        seen[x.repo] = (x.repo_name or x.repo,
                        max((t for t in (x.read_at, old and old[1]) if t), default=None),
                        max((t for t in (x.refused_at, old and old[2]) if t), default=None))
    return {"read_at": max(good).isoformat() if good else None,
            "unreadable": [name for name, read, refused in seen.values()
                           if refused and (not read or refused > read)]}


def _finding_split(rows: list[dict]) -> list[dict]:
    """The findings first raised in the weekly rows `rows`, by kind and severity as they stand
    today, fixed and still open, most open first. The kinds FINDING_KINDS does not name are one
    "other" row per severity."""
    counts = defaultdict(lambda: [0, 0])
    for r in rows:
        for f in r["findings"]:
            kind = f["kind"] if f["kind"] in NAMED_KINDS else "other"
            count = counts[kind, f["severity"]]
            count[0] += f["opened_fixed"]
            count[1] += f["opened_open"]
    out = [{"kind": kind, "severity": severity, "fixed": fixed, "open": still}
           for (kind, severity), (fixed, still) in counts.items() if fixed or still]
    return sorted(out, key=lambda f: (-f["open"], f["severity"], f["kind"]))


def review(rows: list[dict], weeks: list[date], before: list[dict] | tuple = ()) -> dict:
    """The Review section (TR-1670): the pass rate and rounds of the range and week by week, its
    findings, and the same two figures for each project with a ticket first reviewed in it, with
    those of the rows `before` it (None when none was reviewed there). page() adds the projects'
    names, puts them in order and adds the recurring findings."""
    by_week, of_range, earlier = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        by_week[r["week"]].append(r)
        of_range[r["project"]].append(r)
    for r in before:
        earlier[r["project"]].append(r)
    projects = []
    for pid, its in of_range.items():
        figures = _review_figures(its)
        if pid == NO_PROJECT or not figures["first_pass"]["reviewed"]:
            continue
        previous = _review_figures(earlier.get(pid, []))
        projects.append({"project": pid, **figures,
                         "previous": previous if previous["first_pass"]["reviewed"] else None})
    return {
        **_review_figures(rows),
        "weeks": [{"week": w.isoformat(), **_review_figures(by_week[w])} for w in weeks],
        "findings": _finding_split(rows),
        "projects": projects,
    }


def _percents(parts: list[float]) -> list[int | None]:
    """The parts (hours, as the rows hold them) as whole percents that add to 100: each rounded
    down, the points left over going to the largest remainders, a tie to the earlier part. All
    None when the parts add to nothing."""
    units = [round(p * 10_000) for p in parts]
    total = sum(units)
    if not total:
        return [None] * len(units)
    out = [u * 100 // total for u in units]
    for i in sorted(range(len(units)), key=lambda i: (-(units[i] * 100 % total), i))[:100 - sum(out)]:
        out[i] += 1
    return out


def _stage_sums(rows: list[dict]) -> dict[str, tuple[float, float]]:
    """{stage: (total, waiting)} hours over the rows."""
    return {s: tuple(round(sum(r["stage_hours"][s][part] for r in rows), 4)
                     for part in ("total", "waiting")) for s in STAGES}


def time_spent(rows: list[dict], weeks: list[date]) -> dict:
    """The Time section (TR-1669): where the time of the four stages went, over the range and week
    by week, each stage split into waiting on a person and agent time (all the rest), and how long
    the merged tickets took from start to merge. Durations are in hours, percents whole; one with
    nothing to divide is None. page() adds what is stuck now."""
    sums = _stage_sums(rows)
    stages = []
    for stage, share in zip(STAGES, _percents([sums[s][0] for s in STAGES])):
        total, waiting = sums[stage]
        agent = round(total - waiting, 4)
        waiting_percent, agent_percent = _percents([waiting, agent])
        stages.append({"stage": stage, "total": total, "waiting": waiting, "agent": agent,
                       "share": share, "waiting_percent": waiting_percent,
                       "agent_percent": agent_percent})
    by_week = defaultdict(list)
    for r in rows:
        by_week[r["week"]].append(r)
    each = []
    for w in weeks:
        of = _stage_sums(by_week[w])
        each.append({"week": w.isoformat(),
                     "share": dict(zip(STAGES, _percents([of[s][0] for s in STAGES]))),
                     "waiting": {s: _percents([of[s][1], of[s][0] - of[s][1]])[0]
                                 for s in STAGES}})
    total = round(sum(t for t, _ in sums.values()), 4)
    waiting = sum(w for _, w in sums.values())
    hours = [h for r in rows for h in r["start_to_merge"]]
    buckets = [0] * (len(BUCKET_EDGES) + 1)
    for h in hours:
        buckets[bisect_right(BUCKET_EDGES, h)] += 1
    return {"total": total, "waiting_percent": _percents([waiting, total - waiting])[0],
            "stages": stages, "weeks": each,
            "start_to_merge": {"merged": sum(r["merged"] for r in rows),
                               "tickets": len(hours),     # of `merged`: those with a start
                               "buckets": buckets}}


COST_ROLES = ("builder", "reviewer", "orchestrator", "releaser", PERSON)   # all others: "other"


def spend(rows: list[dict], weeks: list[date]) -> dict:
    """The Cost section's weekly figures (TR-1671): API-equivalent cost per project and week with
    the total, and the same split by role. Every amount is added up from the rows' split by role,
    so the parts add up to the total. `unpriced` counts the replies with no price, which no amount
    holds. page() names the projects and adds the last pass's ticket costs."""
    total: list = [0.0, 0]
    roles: dict = defaultdict(lambda: [0.0, 0])
    projects: dict = defaultdict(lambda: [0.0, 0])
    by_week: dict = defaultdict(lambda: [0.0, 0])
    cells: dict = defaultdict(lambda: [0.0, 0])
    for r in rows:
        for role, v in r["cost_by_role"].items():
            for into in (total, roles[role if role in COST_ROLES else "other"],
                         projects[r["project"]], by_week[r["week"]],
                         cells[r["week"], r["project"]]):
                into[0] += v["cost_usd"]
                into[1] += v["unpriced"]
    order = sorted(projects, key=lambda p: (-projects[p][0], p))   # the highest spend first
    return {"total": _money(total),
            "roles": [{"role": role, **_money(roles[role])} for role in (*COST_ROLES, "other")],
            "projects": [{"project": p, **_money(projects[p])} for p in order],
            "weeks": [{"week": w.isoformat(), **_money(by_week[w]),
                       "projects": {p: _money(cells[w, p]) for p in order if (w, p) in cells}}
                      for w in weeks]}


MERGES_SHOWN = 100     # the page lists this many merges, newest first; the CSV holds every one
_UNKNOWN = "not recorded"
_MERGE_LEVELS = {"L3-review": "L3: a person approves", "L4-ship": "L4: merges alone"}
_MERGE_CI = {"success": "CI passed", "none": "No CI", "failure": "CI failing",
             "pending": "CI not finished"}
_MERGE_COLUMNS = ("Merged at (UTC)", "Project", "Ticket", "Title", "Repository", "Pull request",
                  "Level", "Gate", "Reviewed commit", "Merged commit", "Review rounds", "Approver")


def _merge_words(level: str | None, outside: bool | None, ci_state: str | None,
                 approver: dict | None) -> dict:
    """What one merge's row says for its level, gate and approver, on the page and in the CSV."""
    ci = _MERGE_CI.get(ci_state)
    if outside is None:        # nothing says who merged it
        gate = ci or _UNKNOWN
    else:
        how = "Merged outside Tares" if outside else "Reviewer's pass"
        gate = f"{how}, {ci or 'CI not recorded'}"
    if level == "L4-ship":
        who = "None needed"
    else:
        who = (approver or {}).get("name") or "Approver not recorded"
    return {"level_words": _MERGE_LEVELS.get(level, "Level not recorded"), "gate_words": gate,
            "approver_words": who}


def _csv_cell(v):
    """A text a spreadsheet would read as a formula (it starts with = + - @, a tab or a return)
    gets a leading apostrophe."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _merges_csv(rows: list[dict]) -> str:
    """The rows of the Merges section as a CSV file: a header, then one line per merge, with whole
    commit ids and UTC times."""
    out = io.StringIO()
    write = csv.writer(out).writerow
    write(_MERGE_COLUMNS)
    for r in rows:
        write([_csv_cell(v) for v in (
            r["merged_at"], r["name"], r["ticket"] or _UNKNOWN, r["title"] or _UNKNOWN, r["repo"],
            r["pr"], r["level_words"], r["gate_words"], r["reviewed_sha"] or _UNKNOWN,
            r["merged_sha"] or _UNKNOWN, r["rounds"] or _UNKNOWN, r["approver_words"])])
    return out.getvalue()


def merges(store, visible: dict[str, dict], ids: list[str], weeks: list[date]) -> dict:
    """The Merges section (TR-1672), from the merge ledger (merge_ledger.py) and not from the
    weekly rows. The merges are those through the queue in the projects `ids` (all of them in
    `visible`) from the first of the Mondays `weeks` to the end of the last one's week, newest
    first, each as its record has it. A merged queue row with no completed record is one too, at
    the time of the row's last write, with null for all it does not know. `total` counts them,
    `rows` holds the newest MERGES_SHOWN and `csv` every one. `weeks` counts them by level, week by
    week; `levels` is the autonomy, as it is now, of each handed-over factory project in scope."""
    from .merge_queue import autonomy_of
    from .screens.factory_project import cleaner
    since = datetime.combine(weeks[0], time(), timezone.utc)
    until = datetime.combine(weeks[-1] + timedelta(days=7), time(), timezone.utc)
    handovers = store.handovers_by_project(ids)
    records = merge_ledger.merged_between(store, ids, since, until)
    queued = store.merge_queue_merged(ids, since, until)
    known = merge_ledger.recorded(store, [q["id"] for q in queued])
    merged_in = sorted({r["project"] for r in records} | {q["project_uid"] for q in queued})
    # only the tickets of the merges shown or exported, never a whole project's
    shown = {r["ticket"] for r in records} | {q["ticket"] for q in queued if q["id"] not in known}
    tickets = store.merge_tickets(merged_in, sorted(shown - {None}))
    approvers = store.merge_approvers(sorted({r["approver_id"] for r in records
                                              if r["approver_id"]}))

    def row(project: str, ticket: str | None, repo: str, pr: int, at: datetime,
            record: dict) -> dict:
        t = tickets.get(ticket)
        now = (t or {}).get("pr") or {}
        approved = record.get("approved_at")
        facts = {k: record.get(k) for k in ("level", "reviewed_sha", "merged_sha", "rounds",
                                            "ci_state", "outside")}
        approver = approvers.get(record.get("approver_id"))
        return {
            "project": project, "name": visible[project]["name"],
            "ticket": factory_mod.label(t) if t else None,
            "title": cleaner(handovers.get(project))(t.get("title") or "") if t else None,
            "repo": repo, "pr": pr,
            "url": now.get("url") if (now.get("repo"), now.get("number")) == (repo, pr) else None,
            **facts,
            "approver": approver,
            "approved_at": _utc(approved).isoformat() if approved else None,
            "merged_at": _utc(at).isoformat(),
            **_merge_words(facts["level"], facts["outside"], facts["ci_state"], approver),
        }

    rows = [row(r["project"], r["ticket"], r["repo"], r["pr"], r["merged_at"], r) for r in records]
    for q in queued:
        now = (tickets.get(q["ticket"]) or {}).get("pr") or {}
        # the queue also closes a row when only the ticket's stage says merged
        still_open = (now.get("repo"), now.get("number")) == (q["repo"], q["pr"]) \
            and not now.get("merged")
        if q["id"] not in known and not still_open:
            rows.append(row(q["project_uid"], q["ticket"], q["repo"], q["pr"], q["updated_at"], {}))
    rows.sort(key=lambda r: (r["merged_at"], r["repo"], r["pr"]), reverse=True)
    counts: dict = defaultdict(int)
    for r in rows:
        counts[week_of(datetime.fromisoformat(r["merged_at"])), r["level"] or "unrecorded"] += 1
    memo: dict = {}
    levels = []
    for p in sorted((visible[i] for i in ids), key=lambda p: (p["name"].lower(), p["id"])):
        if p["kind"] == "software_factory" and handovers.get(p["id"]):
            level = autonomy_of(store, p["id"], handovers, memo)
            levels.append({"project": p["id"], "name": p["name"], "level": level,
                           "level_words": _MERGE_LEVELS[level]})
    return {"total": len(rows), "rows": rows[:MERGES_SHOWN], "csv": _merges_csv(rows),
            "levels": levels,
            "weeks": [{"week": w.isoformat(),
                       **{k: counts[w, k] for k in ("L3-review", "L4-ship", "unrecorded")}}
                      for w in weeks]}


def architecture(store, visible: dict[str, dict], ids: list[str], weeks: list[date],
                 rows: list[dict], finished: date) -> dict:
    """The Architecture section (TR-1673). `repos` are the repositories with an architecture
    finding first raised, or a decision made, in the weeks of the Mondays `weeks`, in the projects
    `ids` (all of them in `visible`). The findings are those of the weekly rows `rows` of those
    projects, which reach back over the RISE_WEEKS weeks ending at `finished`, the newest week of
    the report that is over: `rising` says each of those had more than the one before. The repo
    null holds the findings of tickets with no pull request and is never rising. The decisions are
    read now, without the merge queue's own question. One is listed under each repository of the
    pull requests of its tickets, as the last full pass recorded them (TICKET_REPOS_SETTING; no
    ticket is read here), and under `unplaced` when it recorded none, as for a ticket newer than
    the pass."""
    from .screens.factory_project import cleaner
    found: dict = defaultdict(int)       # (repo or None, week): findings first raised
    for r in rows:
        for f in r["findings"]:
            if f["kind"] == ARCHITECTURE:
                found[f.get("repo"), r["week"]] += f["opened"]
    since = datetime.combine(weeks[0], time(), timezone.utc)
    until = datetime.combine(weeks[-1] + timedelta(days=7), time(), timezone.utc)
    decisions = [d for d in store.decisions_between(ids, since, until)
                 if not _MERGE_ASK.match(d["question"] or "")]
    saved = store.get_setting(TICKET_REPOS_SETTING)
    repo_of = json.loads(saved) if saved else {}
    decided, unplaced = defaultdict(list), []      # each list newest first
    for d in decisions:
        recorded = repo_of.get(d["project"], {})
        its = {recorded.get(str(ref).upper()) for ref in d["tickets"]} - {None}
        for repo in its:
            decided[repo].append(d)
        if not its:
            unplaced.append(d)
    handovers = store.handovers_by_project(sorted({d["project"] for d in decisions})) \
        if decisions else {}

    def listed(of: list[dict]) -> dict:
        shown = []
        for d in of[:DECISIONS_SHOWN]:
            clean = cleaner(handovers.get(d["project"]))
            shown.append({"project": d["project"], "name": visible[d["project"]]["name"],
                          "question": clean(d["question"] or ""),
                          "answer": clean(factory_mod.decision_words(d)["answer"]),
                          "at": _utc(d["at"]).isoformat(), "person": d["person"],
                          "tickets": d["tickets"]})
        return {"decisions_total": len(of), "decisions": shown}

    def repo_row(repo: str | None) -> dict:
        counts = [{"week": w.isoformat(), "count": found.get((repo, w), 0)} for w in weeks]
        last = [found.get((repo, finished - timedelta(weeks=back)), 0)
                for back in reversed(range(RISE_WEEKS))]
        return {"repo": repo, "total": sum(c["count"] for c in counts), "weeks": counts,
                "rising": repo is not None and all(a < b for a, b in zip(last, last[1:])),
                **listed(decided.get(repo, []))}

    raised = {repo for (repo, week), n in found.items() if n and week >= weeks[0]}
    repos = sorted((repo_row(repo) for repo in raised | set(decided)),
                   key=lambda r: (r["repo"] is None, not r["rising"], -r["total"],
                                  (r["repo"] or "").lower()))
    return {"repos": repos, "unplaced": listed(unplaced)}


# The sections of the page, in its order. A section's ticket puts its builder in its line:
# f(rows, weeks) -> what `sections[key]` answers, from the weekly rows of the scope and range
# (read_weeks) and the Mondays of the range. A builder named in COMPARED is also handed the rows
# of as many weeks just before the range, in the same scope: f(rows, weeks, before). A builder
# reads nothing else; page() itself adds what is not a week's figure: the last pass's "stuck now"
# to the time section, its recurring findings to the review section and its ticket costs to the
# cost section. Five sections have no builder here, because page() builds them whole: `health` is
# the last pass's line per project, whatever the range (report_health), `budget` goes by calendar
# month, `merges` and `outside_queue` have no weekly figure, and `architecture` also reads the
# decisions and weeks before the range.
COMPARED = {"delivered", "review"}
SECTIONS: dict[str, Callable[..., dict] | None] = {
    "health": None,

    "delivered": delivered,

    "time": time_spent,

    "review": review,

    "cost": spend,

    "budget": None,

    "merges": None,
    "outside_queue": None,     # main_commits.report (TR-1681)

    "architecture": None,
}


class UnknownScope(LookupError):
    """A scope that names nothing the caller can read: an unknown id and a hidden one are alike."""


def _day(value: str) -> date:
    try:
        day = date.fromisoformat(value) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None
    except ValueError:
        day = None
    if day is None or day.year < FIRST_YEAR:
        raise ValueError("A date is written as year-month-day, for example 2026-11-25.")
    return day


def _years_before(day: date, years: int) -> date:
    """The same day `years` earlier; 28 February when that year has no such day."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


def range_weeks(from_: str | None, to: str | None, today: date) -> list[date]:
    """The Mondays of a range, oldest first: every week that has a day in `from_` to `to`, up to
    the week of `today`. With no `to` it ends today; with no `from_` it is the last
    DEFAULT_WEEKS weeks up to `to`. Raises ValueError in words for a range there is no report of."""
    first = _day(from_) if from_ else None
    last = _day(to) if to else None
    if first and last and first > last:
        raise ValueError("The first date is after the last date.")
    if first and first > today:
        raise ValueError("The range starts in the future.")
    until = min(last or today, today)
    if first and first < _years_before(until, MAX_YEARS):
        raise ValueError("Pick a range of 2 years or less.")
    end = week_of(until)
    start = week_of(first) if first else end - timedelta(weeks=DEFAULT_WEEKS - 1)
    return [start + timedelta(weeks=i) for i in range((end - start).days // 7 + 1)]


def _resolve_scope(projects: list[dict], mine: Callable[[], set[str] | None], owners,
                   scope: str) -> tuple:
    """(visible, factory_projects, teams, ids, rest, name) for a scope: the projects the caller
    reads by id, the software-factory ones, the teams the page offers, the project ids the scope
    covers, whether it holds the "" rows too, and its name. UnknownScope or ValueError as `page`."""
    visible = {p["id"]: p for p in projects}
    factory_projects = sorted((p for p in projects if p["kind"] == "software_factory"),
                              key=lambda p: (p["name"].lower(), p["id"]))
    lead_of = {} if owners.single else {p["id"]: p["lead_person_id"] for p in projects
                                        if p.get("lead_person_id") in owners.alive}
    leads = {lead_of[p["id"]] for p in factory_projects if p["id"] in lead_of}
    teams = sorted(({"id": i, "name": owners.names.get(i) or i} for i in leads),
                   key=lambda t: (t["name"].lower(), t["id"]))
    name = None
    kind, _, key = scope.partition(":")
    if scope == "factory":
        ids, rest = list(visible), True
    elif scope == "mine":
        own = mine()
        ids, rest = [i for i in visible if own is None or i in own], False
    elif kind == "team" and key:
        if key not in leads:
            raise UnknownScope(f"unknown team {key!r}")
        ids, rest = [i for i in visible if lead_of.get(i) == key], False
        name = owners.names.get(key) or key
    elif kind == "project" and key:
        if key not in visible:
            raise UnknownScope(f"unknown project {key!r}")
        ids, rest, name = [key], False, visible[key]["name"]
    else:
        raise ValueError("A scope is mine, factory, team:<id> or project:<id>.")
    return visible, factory_projects, teams, ids, rest, name


def outside_queue_csv(store, projects: list[dict], mine: Callable[[], set[str] | None], owners,
                      scope: str = "factory", from_: str | None = None, to: str | None = None,
                      today: date | None = None) -> str:
    """What GET /api/factory/report/outside-queue.csv answers: the newest CSV_CAP commits outside
    the merge queue in the scope and range the page shows, as CSV, with a last line when there are
    more. It has its own request, so the page's read carries only the newest LISTED (TR-1681). Same scope rules and errors as `page`."""
    weeks = range_weeks(from_, to, today or now_utc().date())
    visible, _, _, ids, _, _ = _resolve_scope(projects, mine, owners, scope)
    return main_commits.csv_text(store, visible, ids, weeks, _csv_cell)


def page(store, projects: list[dict], mine: Callable[[], set[str] | None], owners,
         scope: str = "factory", from_: str | None = None, to: str | None = None,
         today: date | None = None, asks_me: Callable[[dict], bool] | None = None,
         accepted_rules: Callable[[], set[tuple]] = set,
         paragraph: Callable[..., dict] | None = None) -> dict:
    """What GET /api/factory/report answers. `projects` are the ones the caller can read, and no
    other is ever named or counted. `mine` gives the ids that are the caller's own (None: nothing
    narrows them) and is asked for the "mine" scope only. `owners` (factory_owners.Owners) says
    who is here to lead a team. `asks_me` says whether the caller reads a desk question that
    belongs to no project (None: none). `accepted_rules` gives the (repo, kind) of each accepted
    rule the caller sees (none by default), which marks the recurring findings. `paragraph`
    answers `sections["paragraph"]` for the newest week of the range that is over, from (scope,
    ids, rest, rows, week, stuck over projects only) (report_week.subject); null with no such
    week or nothing in the scope, and no such section without it.

    A team is the projects one person leads, named by that person's id; a cell of one person has
    none. The "" rows (cost no project claims) belong to the whole factory only."""
    today = today or now_utc().date()
    weeks = range_weeks(from_, to, today)
    visible, factory_projects, teams, ids, rest, name = _resolve_scope(projects, mine, owners, scope)
    running = week_of(today)
    compared = weeks[0] - timedelta(weeks=len(weeks))   # for the sections that compare
    finished = min(weeks[-1], running - timedelta(weeks=1))   # the newest week that is over
    # one read for the range, the same number of weeks before it, and the weeks "rising" needs
    read = read_weeks(store, ids + ([NO_PROJECT] if rest else []),
                      min(compared, finished - timedelta(weeks=RISE_WEEKS - 1)), weeks[-1])
    rows = [r for r in read if r["week"] >= weeks[0]]
    before = [r for r in read if compared <= r["week"] < weeks[0]]
    sections = {k: build(rows, weeks, before) if k in COMPARED else build(rows, weeks)
                for k, build in SECTIONS.items() if build}
    sections["time"]["stuck"] = _stuck_now(store, visible, ids, asks_me if rest else None)
    sections["review"]["projects"] = sorted(
        ({**p, "name": visible[p["project"]]["name"]} for p in sections["review"]["projects"]),
        key=lambda p: (p["first_pass"]["passed"] / p["first_pass"]["reviewed"],
                       p["name"].lower(), p["project"]))     # lowest pass rate first
    sections["review"]["recurring"] = _recurring_now(store, visible, ids, accepted_rules)
    sections["cost"]["projects"] = [
        {**p, "name": visible[p["project"]]["name"] if p["project"] else "No project"}
        for p in sections["cost"]["projects"]]
    sections["cost"]["by_ticket"] = _costs_now(store, visible, ids, weeks, rest)
    sections["health"] = report_health.shown(store, factory_projects, ids)
    # by calendar month: the months of the asked dates (of the weeks, when none is asked)
    sections["budget"] = budget_mod.report_section(
        store, visible, ids, _day(from_) if from_ else weeks[0],
        min(_day(to), today) if to else today)
    sections["merges"] = merges(store, visible, ids, weeks)
    sections["outside_queue"] = main_commits.report(store, visible, ids, weeks)
    sections["architecture"] = architecture(store, visible, ids, weeks, read, finished)
    facts = pr_figures(store, ids, weeks, sections["delivered"])
    if paragraph:
        sections["paragraph"] = paragraph(
            scope, ids, rest, read, finished, _stuck_now(store, visible, ids, None)
        ) if finished >= weeks[0] and (ids or rest) else None
    return {
        "range": {"from": weeks[0].isoformat(),
                  "to": (weeks[-1] + timedelta(days=6)).isoformat(),
                  "weeks": [w.isoformat() for w in weeks],
                  "running_week": running.isoformat() if running in weeks else None,
                  "merged": sum(r["merged"] for r in rows)},
        "scope": {"value": scope, "name": name, "count": len(ids), "teams": teams,
                  "projects": [{"id": p["id"], "name": p["name"]} for p in factory_projects]},
        "cannot_see": list(CANNOT_SEE),
        "pr_facts": facts,
        "sections": sections,
    }


# ── the background pass ───────────────────────────────────────────────────────
def refresh(store) -> dict:
    """One background pass. The first one on a cell says so, once, and marks it in a setting."""
    out = refresh_recent(store)
    if not store.get_setting(BUILT_SETTING):
        store.set_setting(BUILT_SETTING, "1")
        print(f"taresd: report weeks built ({out['rows']} rows)", flush=True)
    return out


async def run(store, stop: asyncio.Event, every: float = EVERY, first: float = FIRST_AFTER) -> None:
    delay = first
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
            return
        except asyncio.TimeoutError:
            pass
        delay = every
        # the budgets go with the report's pass, each failing on its own (budget.py, TR-1684)
        for name, step in (("report", refresh), ("budget", budget_mod.run_pass)):
            try:
                await asyncio.to_thread(step, store)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"taresd: {name} pass failed ({type(e).__name__}: {e})", flush=True)
