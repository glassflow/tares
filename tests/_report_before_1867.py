"""What the Report read before TR-1867, for tests/test_report_reads_same.py.

The five functions of tares/report.py that read the cell's records, as they were at 92c00379: `_read`,
`_compute`, `_recurring`, `_costs` and `merges`. The only change is that their imports name `tares`
in full. They call the same store methods without the new arguments (`all_stage_changes()`,
`merge_queue_merged(ids)`, ...), which still read as they did, and everything else in tares.report.
`installed()` puts them in tares.report for as long as a `with` block runs.
"""
from __future__ import annotations

import json
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby

from tares import factory as factory_mod
from tares import merge_ledger, report, report_cost
from tares.claude_usage_store import TICKET_ROLES
from tares.report import (MERGES_SHOWN, _MERGE_LEVELS, _add_cost, _add_desk, _add_milestones,
                          _add_reviews, _add_stages, _add_waited, _cell, _hours, _merge_words,
                          _merges_csv, _pr_repos, _row, _stamp, _ticket_waits, _utc, cost_project,
                          counted_rounds, week_of)

NAMES = ("_read", "_compute", "_recurring", "_costs", "merges")


def _read(store) -> dict:
    """The records a pass works from that both the weekly rows and "stuck now" need."""
    projects = store.list_projects()
    ids = sorted(p["id"] for p in projects)
    return {"projects": projects, "desk": store.list_desk(None),
            "tickets": store.tickets_by_project(ids), "changes": store.all_stage_changes(),
            "handovers": store.handovers_by_project(ids)}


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
    _add_reviews(cells, store.all_reviews(), store.all_review_findings(), live,
                 _pr_repos(read["tickets"]))
    _add_milestones(cells, store, live)
    since = until = None
    if week is not None:
        since = datetime.combine(week, time(), timezone.utc)
        until = since + timedelta(days=7)
    _add_cost(cells, store.usage_by_week(since, until), live)
    return {key: _row(cell) for key, cell in cells.items()}


def _recurring(store, read: dict, at: datetime) -> dict:
    """What a full pass saves of the recurring findings: for each repo a ticket's PR names, each
    kind found on RECUR_MIN or more of its tickets in the RECUR_DAYS before `at`, with the
    (project id, ticket label) pairs it was found on, so a read can count its own projects."""
    tickets = {(pid, t["id"]): t for pid, rows in read["tickets"].items() for t in rows}
    since = at - timedelta(days=factory_mod.RECUR_DAYS)
    out = []
    for repo in sorted({(t["pr"] or {}).get("repo") or "" for t in tickets.values()} - {""}):
        found = factory_mod.recurring_refs(store.repo_findings(repo, since),
                                           lambda *key: tickets.get(key))
        out += [{"repo": repo, "kind": kind, "refs": sorted(k["refs"])}
                for kind, k in found.items() if len(k["refs"]) >= factory_mod.RECUR_MIN]
    return {"at": _stamp(at), "rows": out}


def _costs(store, read: dict, weekly: dict[tuple[str, date], dict], at: datetime) -> dict:
    """What a full pass saves of the ticket costs: {at, tickets, milestones, untied}. A reply is
    tied to tickets by the rule in report_cost.py, which is approximate. `tickets` holds each merged
    ticket with the cost of its whole life, in the week of its first merge; `milestones` each
    accepted one with the cost of all its tickets, in the week of its latest acceptance; `untied`
    the [project, week, cost, replies with no price] tied to no ticket. `weekly` is the same pass's
    rows (`_compute`), which say what the roles that never take a ticket spent. A ticket or
    milestone that no longer exists is in neither list."""
    from tares.screens.factory_project import cleaner   # the screens import much of the daemon
    live = {p["id"] for p in read["projects"]}
    clean = {pid: cleaner(read["handovers"].get(pid)) for pid in live}
    tickets = {t["id"]: (pid, t) for pid, rows in read["tickets"].items() for t in rows}
    changes = [{**c, "at": _utc(c["at"])} for c in read["changes"]]
    holders = [{**h, "at": _utc(h["at"])} for h in store.all_holder_changes()]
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
              for ticket, rows in groupby(store.all_reviews(), key=lambda r: r["ticket"])}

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
    milestones = {m["id"]: m for rows in store.milestones_by_project(sorted(live)).values()
                  for m in rows}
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


def merges(store, visible: dict[str, dict], ids: list[str], weeks: list[date]) -> dict:
    """The Merges section (TR-1672), from the merge ledger (merge_ledger.py) and not from the
    weekly rows. The merges are those through the queue in the projects `ids` (all of them in
    `visible`) from the first of the Mondays `weeks` to the end of the last one's week, newest
    first, each as its record has it. A merged queue row with no completed record is one too, at
    the time of the row's last write, with null for all it does not know. `total` counts them,
    `rows` holds the newest MERGES_SHOWN and `csv` every one. `weeks` counts them by level, week by
    week; `levels` is the autonomy, as it is now, of each handed-over factory project in scope."""
    from tares.merge_queue import autonomy_of
    from tares.screens.factory_project import cleaner
    since = datetime.combine(weeks[0], time(), timezone.utc)
    until = datetime.combine(weeks[-1] + timedelta(days=7), time(), timezone.utc)
    handovers = store.handovers_by_project(ids)
    records = merge_ledger.merged_between(store, ids, since, until)
    queued = [q for q in store.merge_queue_merged(ids) if since <= _utc(q["updated_at"]) < until]
    known = merge_ledger.recorded(store, [q["id"] for q in queued])
    merged_in = sorted({r["project"] for r in records} | {q["project_uid"] for q in queued})
    tickets = {t["id"]: t for its in store.tickets_by_project(merged_in).values() for t in its} \
        if merged_in else {}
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


@contextmanager
def installed():
    """tares.report with the old reads, put back as it was afterwards."""
    kept = {name: getattr(report, name) for name in NAMES}
    try:
        for name in NAMES:
            setattr(report, name, globals()[name])
        yield
    finally:
        for name, fn in kept.items():
            setattr(report, name, fn)
