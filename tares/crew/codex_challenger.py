"""The challenger on a crew on Codex (TR-1853).

The challenger is the optional second model that checks every commit before review. No challenger runs on a Codex
station, and Codex v1 leaves it out (TR-1789, 30 Nov 2026). It is never silently off:

- setup on a Codex crew does not ask for it (`settings_missing(raw, codex=True)` leaves it out, in the prompts, the
  setup contract and the terminal box);
- a person's own setting that turns it on: `crew up` warns once, and the crew starts;
- a team that requires it (the team's value is a ceiling a person's own cannot go under, factory.stricter_than_team):
  `crew up` refuses before any station starts, and `doctor` says the same.

The reviewer's second look (`tares factory second-look`) is another feature: it is never named as the challenger.
"""
from __future__ import annotations

from . import state
from .client import TaresClient, team_settings
from .errors import CrewError, TeamRequiresChallengerError
from .paths import ME

TEAM, MINE = "team", "mine"

WHAT = "the challenger (a second model that checks every commit before review)"
OFF_HERE = "turn it off in the console (Settings, Second check)"


def held(client: TaresClient, raw: dict) -> str:
    """Why the challenger is on for this crew: TEAM when the team's value requires it, MINE when only the person's
    own setting turns it on, "" when it is off. `raw` is GET /api/crew/settings as `settings_raw` reads it, the
    challenger in it already held to the team's value. A cell older than `team_requires` (TR-1853) is asked for its
    home instead, whose joiner block names what the team set for a person joining it; when that cannot be read
    either, the setting counts as the person's own."""
    if not isinstance(raw, dict) or raw.get("challenger") is not True:
        return ""
    req = raw.get("team_requires")
    if isinstance(req, list):
        return TEAM if "challenger" in req else MINE
    try:
        home = state.loads_json(client.tares_http("GET", "/api/home"))
    except (CrewError, ValueError):
        return MINE
    return TEAM if team_settings(home).get("challenger") is True else MINE


def refusal(lead: str, title: str = "Codex") -> str:
    """Why a Codex crew does not start when its team requires the challenger, and what the team can do.
    `lead` ends the first sentence: what was not started. `title` names the crew's runtime when it is another
    one that runs no challenger (GitHub Copilot CLI, TR-1881)."""
    return (f"your team requires {WHAT}, and no challenger runs on a {title} crew, so {lead}. The team can use Claude "
            f"Code to meet the requirement: a crew on Claude Code runs the challenger ({ME} runtime says what a new "
            "crew starts on). Or whoever sets the team's crew settings turns the challenger off.")


def warning(title: str = "Codex") -> str:
    """What `crew up` and `doctor` say for a person's own setting that turns the challenger on."""
    return (f"your crew settings turn on {WHAT}, but no challenger runs on a {title} crew: the crew reviewer is the "
            "only check before the merge gate")


def check(client: TaresClient, raw: dict, title: str = "Codex") -> str:
    """For `crew up` of a crew on Codex, before any station starts: raises TeamRequiresChallengerError when the
    team requires the challenger. Returns the warning to say once (a person's own setting turns it on), else "".
    `title` names another runtime that runs no challenger."""
    why = held(client, raw)
    if why == TEAM:
        raise TeamRequiresChallengerError(refusal("no station of this crew was started", title))
    if why == MINE:
        return f"warning: {warning(title)}. To stop this warning, {OFF_HERE}, or keep it for a crew on Claude Code."
    return ""
