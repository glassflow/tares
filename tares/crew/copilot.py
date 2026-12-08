"""GitHub Copilot CLI as a crew's runtime (TR-1881): its name, the preview switch, and what a station is
planned with.

`launch.launch` comes here when the cell's launch spec is the Copilot runtime's
(`tares.integrations.builtin.runtime_github_copilot`). This module holds what a crew needs before a station
exists:

  * the runtime's name and title, as the crew records them (crew.json's `runtime`, and `runtime` on each
    station's row in stations.json);
  * the preview switch. A crew on Copilot is a preview that is off until its guard and lifecycle checks pass:
    choosing it for the factory, `crew up` and every start of a station are refused unless TARES_COPILOT_PREVIEW
    is set on the machine (`require_preview`). The refusal comes before anything is written;
  * the folders of a station's own (`machine_values`): a home, a Copilot folder and a hooks folder under
    <crew home>/stations/<station>.copilot, so nothing of the person's own setup is read (TR-1880);
  * the plan (`plan`): the cell's spec with every placeholder of this machine filled. The port stays a
    placeholder: it is chosen when the server is started.

Starting the server and holding its session (TR-1882) is not here yet: `check` says so before any file of
the station is written.

Not on Windows: TR-1880 ran on macOS only, and a hook there runs through PowerShell. A Copilot station is
refused on Windows before anything of it is written (`refuse_windows`), as a Codex station is.

Standard library and the crew modules.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .errors import CrewError
from .paths import ME, CrewPaths

RUNTIME = "github_copilot"
TITLE = "GitHub Copilot CLI"
# What TR-1880 measured the station contract on. The SDK pins the CLI version it talks to.
TESTED_CLI = (1, 0, 119)
TESTED_SDK = "2.0.6"

PREVIEW_ENV = "TARES_COPILOT_PREVIEW"
PREVIEW_WHY = (f"a crew on {TITLE} is a preview that is off: its guard and lifecycle checks are not finished")
PREVIEW_FIX = (f"set {PREVIEW_ENV}=1 to try it, or set the factory's runtime to another one ({ME} runtime claude_code)")
PREVIEW_TEXT = f"{PREVIEW_WHY}. {PREVIEW_FIX[:1].upper()}{PREVIEW_FIX[1:]}."

WINDOWS_WHY = f"a crew on {TITLE} does not run on Windows: its stations were tested on macOS only"
WINDOWS_FIX = (f"run the crew on macOS; on Windows a crew runs on Claude Code ({ME} runtime claude_code, "
               "before its first crew up)")
WINDOWS_TEXT = f"{WINDOWS_WHY}. {WINDOWS_FIX[:1].upper()}{WINDOWS_FIX[1:]}."

NOT_YET = (f"a station does not start on {TITLE} yet: this version of Tares records the runtime and plans the "
           "launch, and has no controller for a Copilot session")


def _dotted(version: tuple) -> str:
    return ".".join(str(n) for n in version)


# ---------- the preview switch and the platform ----------


def preview_on(env=None) -> bool:
    """Is the preview switched on for this machine? TARES_COPILOT_PREVIEW, any value but empty, 0, false, no, off."""
    env = os.environ if env is None else env
    return str(env.get(PREVIEW_ENV) or "").strip().lower() not in ("", "0", "false", "no", "off")


def require_preview(env=None) -> None:
    """Dies unless the preview is on (PREVIEW_TEXT). Every way a crew comes to run on Copilot calls it before it
    writes anything of the crew's or a station's."""
    if not preview_on(env):
        raise CrewError(PREVIEW_TEXT)


def on_windows(platform: str | None = None) -> bool:
    """Is this Windows? `platform` is for tests ("win32"), as in tares.crew.claude."""
    return (sys.platform if platform is None else platform) == "win32"


def refuse_windows(platform: str | None = None) -> None:
    """Dies on Windows, where no Copilot station starts (WINDOWS_TEXT)."""
    if on_windows(platform):
        raise CrewError(WINDOWS_TEXT)


def ready(env=None, platform: str | None = None) -> None:
    """What every start on Copilot checks first, before anything is written: the preview is on, and this is a
    platform a station runs on."""
    require_preview(env)
    refuse_windows(platform)


# ---------- the station's own files ----------


def station_dir(paths: CrewPaths, station: str) -> Path:
    """<crew home>/stations/<station>.copilot: everything of the station's own Copilot setup."""
    return Path(os.path.abspath(paths.station_file(station, "copilot")))


def machine_values(paths: CrewPaths, station: str) -> dict:
    """What fills the Copilot runtime's own `{PLACEHOLDER}`s on this machine (see runtime.PLACEHOLDERS), but
    the port, which is chosen when the server is started."""
    base = station_dir(paths, station)
    return {"STATION_HOME": str(base / "home"), "COPILOT_HOME": str(base / "copilot-home"),
            "COPILOT_HOOKS": str(base / "hooks")}


# ---------- the plan ----------


def plan(spec: dict, values: dict, tares_bin: str = "") -> dict:
    """What a Copilot station starts with, from the cell's spec and not started: {runtime, args, env, settings}
    with every placeholder of `values` filled, and FACTORY_TARES when `tares_bin` is given. `{STATION_PORT}`
    stays in `args` until a start chooses the port, so the plan of a station is the same from one start to the
    next. `otel`, `otel_file` and `mcp` are there and empty, the shape `launch.launch_plan` gives for Claude
    Code."""
    from ..integrations.runtime import fill_placeholders
    env = fill_placeholders(spec["env"], values)
    if tares_bin:
        env["FACTORY_TARES"] = tares_bin
    return {"runtime": RUNTIME, "args": fill_placeholders(spec["command"], values), "env": env,
            "settings": fill_placeholders(spec["settings"], values), "otel": {}, "otel_file": {}, "mcp": {}}


def check(client, station: str, platform: str | None = None) -> None:
    """What stops a start on Copilot, asked before any file of the station is written: the preview and the
    platform (`ready`), and, in this version, that there is no controller to hold the station's session."""
    ready(client.env, platform)
    raise CrewError(f"{NOT_YET}. {station} was not started.")


def start(client, station: str, plan: dict, cwd: str, prompt: str, row: dict, *, drop_env=(),
          platform: str | None = None) -> None:
    """Start the station. Not in this version (`check` stops a start before it gets here)."""
    check(client, station, platform)
