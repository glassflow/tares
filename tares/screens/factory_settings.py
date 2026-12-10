"""The factory Settings page (TR-738): GET /api/factory/settings.

One read gives the whole page: the tools the crew works with, how far it may go, the default model
provider, the keys and the links to everything else. Nothing is stored here. Each part reads what
the cell already keeps (the crew's settings, the connections, the keys) and words it for people, so
every string is shown as it is. What the crew was allowed is the Crew page's Grants tab
(screens/factory_crew.py, TR-1860).

A change goes through the routes that exist: PUT /api/crew/settings with the one field changed.
`can_change` is false for a read key; that route refuses it anyway, and the page dims its controls.
"""
from __future__ import annotations


import asyncio
import json
import os

from fastapi import Body, Request

from .. import linear as linear_mod
from .. import providers as providers_mod
from .. import factory_tools
from ..envelope import now_utc
from ..integrations import resolve
from ..factory_home import _count, _dt, _how_far, for_caller, plain_ago
from ..deps import Deps

REPORTING_DAYS = 7


def _text(v) -> str:
    return " ".join(str(v or "").split())


def pace_text(p: dict) -> str:
    """The pacing line in words a person uses: off, on with room, or why the crew is slowed."""
    if not p.get("on"):
        return "Pacing is off. The crew keeps starting builders whatever the plan has left."
    if not p.get("known"):
        return "Pacing is on. No reading of the plan's limits has arrived yet."
    causes = []
    session, weekly = p.get("session_pct"), p.get("weekly_pct")
    if p.get("state") in ("slow", "hold", "limit"):
        if isinstance(session, (int, float)) and session >= 85:
            causes.append(f"the 5-hour window is at {session:g}%")
        if isinstance(weekly, (int, float)) and weekly >= 90:
            causes.append(f"the weekly limit is at {weekly:g}%")
    if not causes:
        return "Pacing is on. The plan has room."
    do = ("builders finish their step and wait" if p.get("level") == 2
          else "no new builder starts")
    return f"Pacing is on, and {' and '.join(causes)}, so {do}."


# the runtimes whose crews run no second check (the challenger): Codex leaves it out (TR-1853), and GitHub Copilot
# CLI's preview defers it (TR-1889). The console does not offer it for them, and says so when a setting turns it on
NO_SECOND_CHECK = {"codex": "Codex", "github_copilot": "GitHub Copilot CLI"}


def challenger_note(runtime: str, on: bool, required: bool) -> str | None:
    """The Second check row on a factory whose crews start on a runtime with no second check (NO_SECOND_CHECK:
    Codex, TR-1853; GitHub Copilot CLI, TR-1889): None when it is off (the row is not shown there), else what it
    means. `required`: the team's value holds the caller to it. None on Claude Code, where the console words the
    row itself."""
    title = NO_SECOND_CHECK.get(runtime)
    if not title or not on:
        return None
    if required:
        return (f"Your team requires a second check of every commit, and a {title} crew has none, so yours does not "
                f"start on {title}. Your team can use Claude Code to meet the requirement.")
    return (f"On, but a {title} crew has no second check: the crew's reviewer is the only check before the merge gate. "
            "Turn it off, or keep it for a crew on Claude Code.")


def register(app, h: Deps):
    store = h.store
    def safe(fn, default):
        try:
            return fn()
        except Exception:
            return default

    # ── the default model provider (what is spent is on Usage, /api/usage/model) ──
    def models() -> dict:
        listing = safe(lambda: providers_mod.list_providers(store), {}) or {}
        default = next((p for p in listing.get("providers") or []
                        if p.get("id") == listing.get("default") and p.get("configured")), None)
        return {"default_provider": _text(default["name"]) if default else "Not chosen yet",
                "chosen": default is not None}

    # ── the page ─────────────────────────────────────────────────────────────
    @app.get("/api/factory/settings")
    def get_settings(request: Request):
        now = now_utc()
        scopes = getattr(request.state, "scopes", None)
        can_change = scopes is None or "admin" in scopes
        fx = for_caller(h.fx, request)
        s = safe(fx.settings, {}) or {}
        how = _how_far(s)
        builders = s.get("builders_max")
        builders = builders if isinstance(builders, int) and 1 <= builders <= 20 else 3
        pace = safe(fx.pace, {}) or {}
        hidden = h.hidden_ids()   # a private project's keys are not counted for a non-member
        keys = [k for k in safe(store.list_api_keys, []) or []
                if not k.get("revoked_at") and k.get("project") not in hidden]
        team = _text(os.getenv("TARES_WORKSPACE_URL"))
        from ..factory_api import team_requires   # factory_api imports the screens' neighbours
        person = h.current_person(request)
        own = bool(person and person.get("id") and person.get("id") != "local")
        required = "challenger" in safe(lambda: team_requires(store, person, own and h.is_system(request)), [])
        runtime = safe(lambda: resolve.effective("runtime", None, store=store).integration, "claude_code")
        challenger = bool(s.get("challenger"))
        return {
            "can_change": can_change,
            "tools": factory_tools.tools(store, now, h.hidden_ids()),
            "crew": {
                "how_far": {"value": how["autonomy"], "releases": how["releases"],
                            "text": how["text"]},
                "release_profile": bool(_text(s.get("release_profile"))),
                "builders_max": builders,
                "builders_text": f"Up to {_count(builders, 'builder')} at once",
                "challenger": challenger,
                "runtime": runtime,
                "challenger_required": required,
                "challenger_note": challenger_note(runtime, challenger, required),
                "pace": bool(s.get("pace")),
                "pace_text": pace_text(pace),
            },
            "models": safe(models, {"default_provider": "Not chosen yet", "chosen": False}),
            "people": {"keys": {"count": len(keys),
                                "text": ("No access keys yet" if not keys
                                         else _count(len(keys), "access key"))},
                       "cloud_team_href": team or None},
        }

    # ── Morning status (TR-825): an admin's. The Crew page's Standup tab shows it (TR-1858) ────
    @app.put("/api/factory/settings/morning")
    def save_morning(request: Request, body: dict = Body(...)):
        """Saves the report's settings. The saved days are the timer's and are never taken from
        here. 400 with what is wrong when the time, the zone or the destinations do not hold."""
        h.require_admin(request)
        try:
            return h.morning.save(body)
        except ValueError as e:
            h.err(e)

    @app.post("/api/factory/settings/morning/send")
    async def send_morning_now(request: Request):
        """One report now, on the saved settings; today's scheduled one still goes."""
        h.require_admin(request)
        try:
            person = await asyncio.to_thread(h.current_person, request)
            return await h.morning.send_now(person["id"] if person else None)
        except ValueError as e:
            h.err(e)
