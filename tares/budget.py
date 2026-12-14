"""A project's monthly budget, where this month stands against it, and what follows from it
(TR-1684).

The budget is `projects.budget_usd`: dollars at API list prices (what the replies would cost on the
API, `session_usage.cost_usd`) for one calendar month in UTC. Nothing stops when it is spent.

`run_pass` (every five minutes, with the report's pass) and `set_budget` (at once, for the one
project set) read the replies of the budgeted projects and keep two things up to date:

- one non-blocking desk question to the project's lead when the month's spend reaches the budget,
  one for each crossing. `projects.budget_asked_month` and `budget_desk_item` mark it: answered or
  not, nothing is asked again that month while the spend stays at or over the budget. A project
  that is no longer over (a higher budget, none, a new month) has the item closed if it still
  waits, and the mark cleared.
- each budgeted project's spend by calendar month, in the setting `report.budgets`. It is what
  Home, the project page (`kept_status`) and the Report show: no page reads a reply. The state is
  worked out from it and the budget each time, so a changed or cleared budget shows at once.
"""
from __future__ import annotations

import json
import math
import threading
from datetime import date, datetime, timedelta, timezone

from .envelope import now_utc

WARN_AT = 0.8   # the share of the budget a warning starts at
OK, WARNING, OVER = "ok", "warning", "over"
SETTING = "report.budgets"   # each budgeted project's spend by month, as the last pass read it
MONTHS_KEPT = 26             # the months a report can ask for: 2 years, widened to whole weeks
BACKFILL = 3                 # the most months before this one that one pass reads
SETTLE = timedelta(days=7)   # replies of a month that ended may still arrive this long after it
ASKER = "Tares budget"       # who the desk question says asked it
RAISE = "Raise the budget in the project's settings"
KEEP = "Keep the budget as it is"
_LOCK = threading.RLock()    # the pass and a change of one budget: never two questions


def month_start(at: datetime) -> datetime:
    """The 1st, 00:00 UTC, of the month the aware time `at` falls in."""
    at = at.astimezone(timezone.utc)
    return datetime(at.year, at.month, 1, tzinfo=timezone.utc)


def next_month(at: datetime) -> datetime:
    """The 1st, 00:00 UTC, of the month after the one `at` falls in."""
    return month_start(month_start(at) + timedelta(days=32))


def _reached(spent: float, limit: float) -> bool:
    # costs are floats: eight replies of $0.10 add up to a hair under $0.80, which is still $0.80
    return spent >= limit or math.isclose(spent, limit, rel_tol=1e-9)


def state_of(spent: float, budget: float) -> str:
    """"over" from 100% of `budget`, "warning" from 80%, else "ok"."""
    return (OVER if _reached(spent, budget)
            else WARNING if _reached(spent, budget * WARN_AT) else OK)


def _spend(store, since: datetime, until: datetime, ids) -> dict[str, tuple[float, int]]:
    """{project: (cost of its priced replies, how many have no price)} from `since` up to `until`,
    for those of the projects `ids` with a reply then. One query, of what can count for them."""
    return {r["project"]: (r["cost_usd"], r["unpriced_replies"])
            for r in store.usage_by_project(since=since, until=until, projects=ids)}


def _budgets(projects) -> dict[str, float]:
    return {p["id"]: p["budget_usd"] for p in projects if p.get("budget_usd") is not None}


def _status(month: str, budget: float, spent: float, unpriced: int) -> dict:
    state = state_of(spent, budget)
    return {"month": month, "budget_usd": budget, "spent_usd": spent,
            "left_usd": 0.0 if state == OVER else budget - spent, "state": state,
            "unpriced": unpriced}


def month_status(store, projects, now: datetime | None = None) -> dict[str, dict]:
    """{project id: {"month": "YYYY-MM", "budget_usd", "spent_usd", "left_usd" (never below 0),
    "state": "ok" | "warning" (from 80% of the budget) | "over" (from 100%), "unpriced"}} for those
    of `projects` (project rows: `id`, `budget_usd`) that have a budget; {} when none has, and then
    no usage is read.

    `spent_usd` adds the priced replies of the month that count for the project
    (store.usage_by_project, one query for all of them); `unpriced` counts its replies with no
    price, which add nothing. `now` (aware; the current time when None) picks the month. It reads
    replies, so no page load calls it: they show `kept_status`."""
    budgets = _budgets(projects)
    if not budgets:
        return {}
    start = month_start(now or now_utc())
    used = _spend(store, start, next_month(start), list(budgets))
    return {uid: _status(f"{start:%Y-%m}", budget, *used.get(uid, (0.0, 0)))
            for uid, budget in budgets.items()}


def kept_status(store, projects, now: datetime | None = None) -> dict[str, dict]:
    """What the screens show: month_status's entries from the spend kept in `report.budgets` (by
    the last pass, or the last change of the budget) against the current budget, each with `at`,
    when its spend was read (ISO). A month nothing has been read for yet shows nothing spent, with
    `at` None. {} when none of `projects` has a budget. Reads no replies."""
    budgets = _budgets(projects)
    if not budgets:
        return {}
    month = f"{month_start(now or now_utc()):%Y-%m}"
    kept = saved(store)["projects"]
    out = {}
    for uid, budget in budgets.items():
        have = (kept.get(uid) or {}).get(month) or {}
        out[uid] = {**_status(month, budget, have.get("spent_usd", 0.0), have.get("unpriced", 0)),
                    "at": have.get("at")}
    return out


# ── the desk question ─────────────────────────────────────────────────────────
def is_ours(d: dict) -> bool:
    """True for a desk item this module put there: it names no person, station or crew, which an
    item of someone who calls themselves the same would."""
    return d.get("asked_by") == ASKER and not (d.get("person") or d.get("station") or d.get("crew_id"))


def _question(project: dict, status: dict, now: datetime) -> dict:
    """The words of the desk item, as add_desk_item takes them."""
    spent, limit = f"${status['spent_usd']:,.2f}", f"${status['budget_usd']:,.2f}"
    month = f"{month_start(now):%B %Y}"
    context = (f"{project['name']} has spent {spent} of its {limit} budget for {month}, a calendar "
               "month in UTC. Both figures are API-equivalent: what the replies would cost at API "
               "list prices, not what a subscription charges. Nothing stops at 100%: sessions and "
               "the crew keep working.")
    n = status["unpriced"]
    if n:
        context += (" 1 reply has no price and is not counted." if n == 1
                    else f" {n} replies have no price and are not counted.")
    return {"question": f"Budget reached: {spent} spent of {limit} (API-equivalent) on "
                        f"{project['name']} in {month}. Raise the budget or keep it?",
            "context": context, "options": [RAISE, KEEP],
            "recommendation": "Raise the budget in the project's settings if this spend is "
                              "expected, else keep it.",
            "why": "Your answer records the choice. The budget changes only in the project's "
                   "settings, and nothing stops at 100%."}


def _close(store, items: list[dict], reason: str, now: datetime) -> None:
    for d in items:
        # only_open: an answer given since the desk was read stays as it is
        store.close_desk_item(d["id"], "withdrawn", reason, now, only_open=True)


def _sync_desk(store, project: dict, status: dict | None, open_items: list[dict],
               now: datetime) -> None:
    """Bring one project's question in step with `status` (month_status's entry, None with no
    budget). `project` is a row of budget_projects; `open_items` holds its open desk items."""
    uid, asked, item = project["id"], project["budget_asked_month"], project["budget_desk_item"]
    mine = [d for d in open_items
            if d["project"] == uid and (d["id"] == item or is_ours(d))]
    if status is None or status["state"] != OVER:
        if status is None:
            reason = "the project has no budget now"
        elif asked and asked != status["month"]:
            reason = "a new month started"
        else:
            reason = "the project is under its budget again"
        _close(store, mine, reason, now)
        if asked or item:
            store.set_project_budget_mark(uid, None, None)
        return
    if asked == status["month"]:
        return   # asked this month: waiting or answered, once is enough
    # an item of this month with no mark: it was added and the mark was not written
    keep = next((d for d in mine if d["created_at"] >= month_start(now)), None)
    _close(store, [d for d in mine if d is not keep], "a new month started", now)
    if keep is None:
        # not blocking, no ticket: to the lead, and with none to whoever owns an orphan
        keep = store.add_desk_item(
            uid, **_question(project, status, now), blocks="", tickets=[], blocking=False,
            asked_by=ASKER, assumptions=[], at=now, to_person_id=project["lead_person_id"])
    store.set_project_budget_mark(uid, status["month"], keep["id"])


def _needs_desk(project: dict, status: dict | None) -> bool:
    """True when the pass has a question to add (over, and not asked this month) or to close with
    its mark (no longer over)."""
    if status is not None and status["state"] == OVER:
        return project["budget_asked_month"] != status["month"]
    return bool(project["budget_asked_month"] or project["budget_desk_item"])


# ── the spend the screens show ────────────────────────────────────────────────
def saved(store) -> dict:
    """{"at": the time of the pass that last read it (ISO, None before any), "projects":
    {id: {"YYYY-MM": {"spent_usd", "unpriced", "final", and for what was this month when it was
    read "at"}}}}"""
    raw = store.get_setting(SETTING)
    return json.loads(raw) if raw else {"at": None, "projects": {}}


def _save(store, value: dict) -> None:
    store.set_setting(SETTING, json.dumps(value, sort_keys=True, separators=(",", ":")))


def _entry(spent: float, unpriced: int, final: bool, at: datetime | None = None) -> dict:
    out = {"spent_usd": spent, "unpriced": unpriced, "final": final}
    return out if at is None else {**out, "at": at.isoformat()}


def _keep_spend(store, rows: list[dict], status: dict[str, dict], now: datetime) -> None:
    """Keep each budgeted project's months. This month comes from `status` (no query of its own).
    Of the months before it at most BACKFILL are read a pass, the newest first, each in one query
    for all the projects that need it: a month a project misses, one that can still change (until
    SETTLE after it ended), and, once after a start, one that holds replies with no price, which
    is when a newer price list prices them."""
    kept = saved(store)["projects"]
    budgeted = sorted(p["id"] for p in rows if p["budget_usd"] is not None)
    if not budgeted and not kept:
        return
    past, start = [], month_start(now)
    for _ in range(MONTHS_KEPT - 1):
        start = month_start(start - timedelta(days=1))
        past.append(start)   # newest first
    oldest = f"{past[-1]:%Y-%m}"   # a month before it is in no report any more, and is dropped
    projects = {uid: {k: v for k, v in (kept.get(uid) or {}).items() if k >= oldest}
                for uid in budgeted}
    since_start = getattr(store, "_budget_months_read", set())
    read = []
    for start in past:
        if len(read) == BACKFILL:
            break
        key, end = f"{start:%Y-%m}", next_month(start)
        want = [uid for uid in budgeted
                if (have := projects[uid].get(key)) is None or not have["final"]
                or (have["unpriced"] and key not in since_start)]
        if not want:
            continue
        used = _spend(store, start, end, want)
        for uid in want:
            projects[uid][key] = _entry(*used.get(uid, (0.0, 0)), now >= end + SETTLE)
        read.append(key)
    for uid, s in status.items():
        projects[uid][s["month"]] = _entry(s["spent_usd"], s["unpriced"], False, now)
    _save(store, {"at": now.isoformat(), "projects": projects})
    store._budget_months_read = since_start | set(read)   # only what was kept counts as read


def _keep_one(store, uid: str, status: dict | None, now: datetime) -> None:
    """This month of one project, kept at once (its earlier months come with the passes); a
    project with no budget leaves the kept spend."""
    kept = saved(store)
    if status is None:
        if kept["projects"].pop(uid, None) is None:
            return
    else:
        kept["projects"].setdefault(uid, {})[status["month"]] = _entry(
            status["spent_usd"], status["unpriced"], False, now)
        kept["at"] = kept["at"] or now.isoformat()
    _save(store, kept)


# ── the pass, and a change of one budget ──────────────────────────────────────
def _failed(what: str, e: Exception) -> None:
    print(f"taresd: budget pass: {what} failed ({type(e).__name__}: {e})", flush=True)


def run_pass(store, now: datetime | None = None) -> None:
    """Bring the desk questions and the kept spend up to date with every budget. Raises only when
    the budgets or this month's replies cannot be read, and then changes nothing, so no question
    is closed for want of a figure. Anything else that fails is logged and the rest goes on."""
    now = now or now_utc()
    with _LOCK:
        rows = store.budget_projects()
        status = month_status(store, rows, now)
        asking = [p for p in rows if _needs_desk(p, status.get(p["id"]))]
        if asking:
            open_items = store.open_desk_asked_by(
                [p["id"] for p in asking], ASKER, [p["budget_desk_item"] for p in asking if p["budget_desk_item"]])
            for p in asking:
                try:
                    _sync_desk(store, p, status.get(p["id"]), open_items, now)
                except Exception as e:  # noqa: BLE001 - one project's failure leaves the others
                    _failed(f"the question of project {p['id']}", e)
        try:
            _keep_spend(store, rows, status, now)
        except Exception as e:  # noqa: BLE001 - the questions are done; the next pass reads again
            _failed("the monthly spend", e)


def set_budget(store, uid: str, budget_usd: float | None, now: datetime | None = None) -> dict | None:
    """Set or clear (None) one project's budget, and bring its question and its kept spend up to
    date at once. Returns this month's status as kept_status gives it, read now; None with no
    budget. Raises ValueError for a value that is no budget, and then nothing changes."""
    now = now or now_utc()
    with _LOCK:
        store.set_project_budget(uid, budget_usd)
        rows = store.budget_projects(uid)
        status = month_status(store, rows, now).get(uid)
        for p in rows:
            if not _needs_desk(p, status):
                continue   # no question to add or close: the desk is not read
            try:
                _sync_desk(store, p, status, store.open_desk_asked_by(
                    [uid], ASKER, [p["budget_desk_item"]] if p["budget_desk_item"] else []), now)
            except Exception as e:  # noqa: BLE001 - the budget is set; the next pass tries again
                _failed(f"the question of project {uid}", e)
        try:
            _keep_one(store, uid, status, now)
        except Exception as e:  # noqa: BLE001 - the same
            _failed(f"the spend of project {uid}", e)
    return status and {**status, "at": now.isoformat()}


# ── what the screens show ─────────────────────────────────────────────────────
def home_rows(store, now: datetime, hidden, *, projects: list[dict] | None = None) -> list[dict]:
    """The open factory projects not in `hidden` whose spend this month is at 80% of the budget or
    more: {"project": {id, name, icon}, ...kept_status}, those over first, then by name. Reuse the
    project rows Home has already read when supplied. Reads no replies."""
    if projects is None:
        projects = store.budget_projects()
    open_ = [p for p in projects
             if p["budget_usd"] is not None and p["kind"] == "software_factory"
             and p["status"] not in ("done", "later") and p["id"] not in hidden]
    status = kept_status(store, open_, now)
    out = [{"project": {k: p[k] for k in ("id", "name", "icon")}, **status[p["id"]]}
           for p in open_ if status[p["id"]]["state"] != OK]
    return sorted(out, key=lambda r: (r["state"] != OVER, r["project"]["name"].lower(),
                                      r["project"]["id"]))


def report_section(store, visible: dict[str, dict], ids: list[str], first: date,
                   last: date) -> dict:
    """{"at", "months": every "YYYY-MM" from `first`'s to `last`'s, "rows": [{"project", "name",
    "month", "budget_usd", "spent_usd", "state", "unpriced"}]} for the factory projects among
    `ids` (all in `visible`) that have a budget, by name, then month. The spend is what the last
    pass kept; the budget, and so the state, are the current ones. Reads no replies."""
    months, m = [], date(first.year, first.month, 1)
    while m <= last:
        months.append(f"{m:%Y-%m}")
        m = date(m.year + m.month // 12, m.month % 12 + 1, 1)
    budgeted = sorted((visible[i] for i in ids if visible[i]["kind"] == "software_factory"
                       and visible[i]["budget_usd"] is not None),
                      key=lambda p: (p["name"].lower(), p["id"]))
    kept = saved(store) if budgeted else {"at": None, "projects": {}}
    rows = []
    for p in budgeted:
        have = kept["projects"].get(p["id"]) or {}
        rows += [{"project": p["id"], "name": p["name"], "month": month,
                  "budget_usd": p["budget_usd"], "spent_usd": have[month]["spent_usd"],
                  "state": state_of(have[month]["spent_usd"], p["budget_usd"]),
                  "unpriced": have[month]["unpriced"]}
                 for month in months if month in have]
    return {"at": kept["at"], "months": months, "rows": rows}
