"""A project's monthly budget, and where this month stands against it (TR-1684).

The budget is `projects.budget_usd`: dollars at API list prices (what the replies would cost on the
API, `session_usage.cost_usd`) for one calendar month in UTC. Nothing stops when it is spent. The
state is worked out from the budget and the month's replies each time it is asked for, so a changed
or cleared budget shows at once.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

from .envelope import now_utc

WARN_AT = 0.8   # the share of the budget a warning starts at
OK, WARNING, OVER = "ok", "warning", "over"


def month_start(at: datetime) -> datetime:
    """The 1st, 00:00 UTC, of the month the aware time `at` falls in."""
    at = at.astimezone(timezone.utc)
    return datetime(at.year, at.month, 1, tzinfo=timezone.utc)


def _reached(spent: float, limit: float) -> bool:
    # costs are floats: eight replies of $0.10 add up to a hair under $0.80, which is still $0.80
    return spent >= limit or math.isclose(spent, limit, rel_tol=1e-9)


def month_status(store, projects, now: datetime | None = None) -> dict[str, dict]:
    """{project id: {"month": "YYYY-MM", "budget_usd", "spent_usd", "left_usd" (never below 0),
    "state": "ok" | "warning" (from 80% of the budget) | "over" (from 100%), "unpriced"}} for those
    of `projects` (project rows: `id`, `budget_usd`) that have a budget; {} when none has, and then
    no usage is read.

    `spent_usd` adds the priced replies since the month began that count for the project
    (store.usage_by_project, one query for all of them); `unpriced` counts its replies with no
    price, which add nothing. `now` (aware; the current time when None) picks the month. The count
    has no end, so a month that is over would take the later ones in with it."""
    budgets = {p["id"]: p["budget_usd"] for p in projects if p.get("budget_usd") is not None}
    if not budgets:
        return {}
    start = month_start(now or now_utc())
    used = {r["project"]: r for r in store.usage_by_project(since=start) if r["kind"] == "project"}
    out = {}
    for uid, budget in budgets.items():
        row = used.get(uid) or {"cost_usd": 0.0, "unpriced_replies": 0}
        spent = row["cost_usd"]
        state = (OVER if _reached(spent, budget)
                 else WARNING if _reached(spent, budget * WARN_AT) else OK)
        out[uid] = {"month": f"{start:%Y-%m}", "budget_usd": budget, "spent_usd": spent,
                    "left_usd": 0.0 if state == OVER else budget - spent, "state": state,
                    "unpriced": row["unpriced_replies"]}
    return out
