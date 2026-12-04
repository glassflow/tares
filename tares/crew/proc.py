"""Whose process layer answers for a station: Claude Code's (`claude.py`), Codex's (`codex_station.py`) or
GitHub Copilot CLI's (`copilot.py`).

The watch and the station commands ask a handful of questions about a station: does it run, is it between
turns, is someone attached, when did it last do anything. Each function here takes the arguments of the
function of the same name in `claude.py` and gives the question to the layer of the station's runtime. For a
station on Claude Code the answer is that function's, called as it was (a test that stands in for
`claude.is_alive` still stands in for this), so nothing changes for a Claude Code crew.

A station's runtime is the one recorded on it (`runtime` in stations.json; none is Claude Code). A station that
is not recorded yet, such as a helper about to be started, has its crew's.

The dispatch is by name (TR-1881): each question goes to the layer of the runtime the station recorded, and
a runtime this version has no layer for is refused (`layer`), never answered by Claude Code's. A station
recorded on a runtime a newer Tares knows is then left alone instead of being taken for a Claude Code session
that is down. A station on GitHub Copilot CLI is answered by `copilot_station` (TR-1882): it is up while its
server runs and a controller is attached to its session.

Standard library and the crew modules.
"""
from __future__ import annotations

from . import claude, codex_station, copilot_station, launch, state
from .codex import RUNTIME as CODEX
from .copilot import RUNTIME as COPILOT
from .errors import ClaudeNotFoundError, CrewError
from .paths import CrewPaths


def runtime(station: str, paths: CrewPaths | None = None) -> str:
    """The runtime the station runs on: its own record's, else its crew's, else Claude Code."""
    paths = paths or CrewPaths.from_env()
    return (state.stations_get(station, "runtime", paths=paths) or launch.crew_runtime(paths)
            or launch.RUNTIME_DEFAULT)


CLAUDE_CODE = "claude_code"     # launch.RUNTIME_DEFAULT, written out: launch is still loading when this module is
LAYERS = (CLAUDE_CODE, CODEX, COPILOT)   # the runtimes whose stations this version can ask and stop


def layer(station: str, paths: CrewPaths | None = None) -> str:
    """The runtime whose process layer answers for the station: one of LAYERS. Dies (CrewError) for a station
    recorded on any other runtime: nothing here can tell whether it runs, and Claude Code's answer ("no such
    session") would have it revived or retired as something it is not."""
    name = runtime(station, paths)
    if name in LAYERS:
        return name
    raise CrewError(f"{station} is recorded on the runtime {name!r}, which this version of Tares does not know. "
                    "It is left as it is: update Tares on this machine.")


def on_codex(station: str, paths: CrewPaths | None = None) -> bool:
    return runtime(station, paths) == CODEX


def on_copilot(station: str, paths: CrewPaths | None = None) -> bool:
    return runtime(station, paths) == COPILOT


def crew_on_copilot(paths: CrewPaths | None = None) -> bool:
    """Is this crew's runtime GitHub Copilot CLI? False for a crew that has recorded none yet."""
    return launch.crew_runtime(paths or CrewPaths.from_env()) == COPILOT


def crew_on_codex(paths: CrewPaths | None = None) -> bool:
    """Is this crew's runtime Codex? False for a crew that has recorded no station yet."""
    return launch.crew_runtime(paths or CrewPaths.from_env()) == CODEX


RUNTIME_SLOT = "/api/factory/integrations/effective"


def planned_runtime(client, paths: CrewPaths | None = None) -> str:
    """The runtime this crew's stations run on, or will: the one its recorded stations were started on, else,
    for a crew that has started none yet, the one the cell's runtime slot holds now (the launch of its first
    station is built by it). "" when neither says: Tares does not answer, is too old to have the route, or
    names no runtime. `client` is the crew's TaresClient; `paths` its crew home when the caller has it (the
    client's own otherwise). Never raises for what Tares does."""
    have = launch.crew_runtime(paths or client.paths)
    if have:
        return have
    try:
        if not client.tares_on():
            return ""
        doc = state.loads_json(client.tares_http("GET", RUNTIME_SLOT))
    except (CrewError, ValueError):
        return ""
    slots = doc.get("slots") if isinstance(doc, dict) else None
    for row in slots if isinstance(slots, list) else []:
        if isinstance(row, dict) and row.get("slot") == "runtime":
            return str(row.get("integration") or "")
    return ""


def binary(env=None, paths: CrewPaths | None = None) -> str:
    """The `claude` program the questions about a Claude Code crew need; "" for a crew on another runtime,
    which needs none. Raises ClaudeNotFoundError for a Claude Code crew without one, as `claude.claude_bin` does."""
    paths = paths or CrewPaths.from_env()
    if launch.crew_runtime(paths) not in ("", CLAUDE_CODE):
        return ""
    return claude.claude_bin(env)


def sessions_readable(claude_bin, paths: CrewPaths | None = None) -> None:
    """Dies when Claude Code's session list cannot be read, for a Claude Code crew. A Codex crew has no such
    list: each station is asked itself."""
    paths = paths or CrewPaths.from_env()
    if launch.crew_runtime(paths) in ("", CLAUDE_CODE):
        claude.active_json(claude_bin)


def is_alive(station: str, cwd: str = "", claude_bin=None, paths=None) -> bool:
    paths = paths or CrewPaths.from_env()
    if runtime(station, paths) not in LAYERS and not state.stations_get(station, "runtime", paths=paths):
        # not recorded, in a crew on a runtime with no layer here: it was never started, so nothing of it runs
        # (`crew up` asks this of each station before its first start, TR-1881)
        return False
    which = layer(station, paths)
    if which == COPILOT:
        return copilot_station.is_alive(paths, station)
    if which == CODEX:
        return codex_station.is_alive(paths, station)
    try:
        return claude.is_alive(station, cwd, claude_bin, paths)
    except ClaudeNotFoundError:
        # A crew with no station recorded yet may be about to start on Codex, on a machine with no Claude
        # Code. Without `claude` no Claude Code session runs, and a launch for Claude Code says so itself.
        if launch.crew_runtime(paths) == "":
            return False
        raise


def attached(station: str, paths=None) -> bool:
    """Is a person in the station's session? Nobody attaches to a Codex station's app-server, or to a Copilot
    station's server (its controller is the crew's own)."""
    paths = paths or CrewPaths.from_env()
    if layer(station, paths) in (CODEX, COPILOT):
        return False
    return claude.attached(station, paths)


def _other(station: str, paths):
    """The layer module of a station that is not on Claude Code, None for one that is."""
    which = layer(station, paths)
    return copilot_station if which == COPILOT else codex_station if which == CODEX else None


def at_rest(station: str, claude_bin=None, paths=None, now=None) -> bool:
    paths = paths or CrewPaths.from_env()
    other = _other(station, paths)
    if other is not None:
        return other.at_rest(paths, station)
    return claude.at_rest(station, claude_bin, paths, now)


def between_turns(station: str, claude_bin=None, paths=None, now=None, wait=0) -> bool:
    """On Codex a station that waits on an approval is not between turns, whatever `wait` says (see
    codex_station)."""
    paths = paths or CrewPaths.from_env()
    other = _other(station, paths)
    if other is not None:
        return other.at_rest(paths, station)
    return claude.between_turns(station, claude_bin, paths, now, wait)


def quiet(station: str, wait=None, claude_bin=None, paths=None, now=None) -> bool:
    paths = paths or CrewPaths.from_env()
    other = _other(station, paths)
    if other is not None:
        return other.at_rest(paths, station)
    return claude.quiet(station, wait, claude_bin, paths, now)


def station_updated(station: str, paths=None):
    paths = paths or CrewPaths.from_env()
    other = _other(station, paths)
    if other is not None:
        return other.updated(paths, station)
    return claude.station_updated(station, paths)
