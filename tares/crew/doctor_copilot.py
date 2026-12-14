"""What `tares factory doctor` checks for a crew on GitHub Copilot CLI (TR-1883): nothing of Claude Code's.

A crew on Copilot is asked for what its stations start on and run with, and never for `claude`:

  the machine   the preview switched on (TARES_COPILOT_PREVIEW), a platform a station runs on (Windows is a
                FIX, and a WARN with its own preview on: TARES_COPILOT_WINDOWS), the SDK a station's controller talks through and its version against the one the
                station contract was measured on, the `copilot` program and its version against the oldest
                one a station starts on, and the sign-in: Copilot is started as a station's server is, in a
                folder that is removed again, and asked whether it is signed in (`copilot_account.probe`).
                A station has a home and a Copilot folder of its own, so only that answer says what a
                station finds. The same answer lists the models the account may ask: a role set to a model
                the account does not have, or one its organisation switched off, is a FIX with the model's
                name (`models`);
  the kit       the guard both of a station's locks ask (`hooks/guard.py` under the plugin root, which
                `tares hook copilot-guard` loads), with a `tares` on PATH to run it;
  a station     its two halves, the server and the controller that holds its session, and the Copilot it
                was started on; the sign-in and the model its own server reports (the controller asks when
                it attaches and every few minutes: `copilot.account`); its guard (the hook file in its own
                hooks folder, and the calls whose outcome is not known); and, while it runs, its way to the
                crew's Tares MCP server: what its controller last found, else one read as the station, with
                the address, the key and the identity its session was created with (`copilot_mcp.ask`).

Every function returns rows `(level, id, message, fix)` with level "ok", "warn" or "fix", for
`doctor.Doctor.add_rows`. Nothing here starts, stops or changes a station: a doctor reports. The server that
is started to be asked is the doctor's own and is stopped again.

Standard library, psutil through the crew modules.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import copilot as cp
from . import copilot_account as account
from . import copilot_sdk, state
from . import copilot_station as cs
from .errors import CrewError
from .paths import ME, CrewPaths

ROLES = ("orchestrator", "reviewer", "releaser", "builder")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def machine(env: dict, platform: str | None = None, ask: bool = True) -> tuple:
    """(rows, the installed Copilot CLI's version or "", what Copilot said of the sign-in or {}). `ask` False
    leaves the sign-in out (no server is started). `platform` is for tests ("win32")."""
    rows = []
    version = ""
    if cp.preview_on(env):
        rows.append(("ok", "copilot_preview", f"{cp.TITLE} is a preview, switched on here ({cp.PREVIEW_ENV})", ""))
    else:
        rows.append(("fix", "copilot_preview", cp.PREVIEW_TEXT, cp.PREVIEW_FIX))
    windows = cp.on_windows(platform) and not cp.windows_preview(env)   # a machine no station starts on
    if windows:
        rows.append(("fix", "copilot_platform", cp.WINDOWS_TEXT, cp.WINDOWS_FIX))
    elif cp.on_windows(platform):
        rows.append(("warn", "copilot_platform", cp.WINDOWS_PREVIEW,
                     "for a tested setup run the crew on macOS or Linux, or on Claude Code on Windows"))
    sdk = copilot_sdk.installed(env)
    if not sdk:
        rows.append(("fix", "copilot_sdk", copilot_sdk.MISSING,
                     f'pip install "{copilot_sdk.PACKAGE}=={copilot_sdk.TESTED}"'))
    else:
        have = "" if env.get(copilot_sdk.FAKE_ENV) else copilot_sdk.version()
        if have and have != copilot_sdk.TESTED:
            rows.append(("warn", "copilot_sdk", f"Copilot SDK: {copilot_sdk.PACKAGE} {have}; a station's guard and "
                         f"lifecycle were measured on {copilot_sdk.TESTED}",
                         f'pip install "{copilot_sdk.PACKAGE}=={copilot_sdk.TESTED}"'))
        else:
            rows.append(("ok", "copilot_sdk", f"Copilot SDK: {copilot_sdk.PACKAGE} {have or copilot_sdk.TESTED}", ""))
    try:
        path = cp.copilot_bin(env, platform)
    except CrewError as e:
        rows.append(("fix", "copilot", e.message, "install the Copilot CLI (npm install -g @github/copilot), or set "
                     "COPILOT_BIN to its path"))
        path = ""
    if path:
        import tempfile
        notes: list = []
        try:
            with tempfile.TemporaryDirectory(prefix="tares-copilot-version-") as scratch:
                version = cp.check_version(cp.copilot_version(path, scratch), notes.append)
        except CrewError as e:
            rows.append(("fix", "copilot", f"copilot: {path}: {e.message}",
                         "update the Copilot CLI (npm install -g @github/copilot)"))
        else:
            if notes:
                rows.append(("warn", "copilot", f"copilot: {path} ({version}); {notes[0]}",
                             f"use Copilot CLI {cp._dotted(cp.TESTED_CLI)}, or check the stations on this one"))
            else:
                rows.append(("ok", "copilot", f"copilot: {path} ({version})", ""))
    found: dict = {}
    if ask and path and version and sdk and not windows:
        found = account.probe(path, env)
        rows.append(sign_in(found, "copilot_login", "a station"))
    return rows, version, found


def sign_in(found: dict, cid: str, whom: str, restart: str = "") -> tuple:
    """One row for what a server said of the sign-in (`copilot_account.read`'s answer). `whom` is who runs
    the server ("a station", or a station's name); `restart` is the station to start again once it is mended."""
    how = account.verdict(found)
    again = f", then {ME} restart {restart}" if restart else ""
    if how == account.SIGNED_OUT:
        return ("fix", cid, account.signed_out_text(found, whom), _cap(account.SIGN_IN_FIX) + again)
    if how == account.UNKNOWN:
        why = found.get("error") or "it gave no answer"
        return ("warn", cid, f"Copilot could not be asked whether it is signed in as {whom} runs it ({why})",
                f"{ME} doctor again; a station's own server is asked when it starts")
    said = f"Copilot sign-in: {account.who(found)}, as {whom} runs it"
    old = account.age(found)
    if restart and old is not None and old > account.MAX_AGE:
        said += f" (read {int(old // 60)} min ago)"
    if not found.get("offline") and found.get("models_error"):
        # signed in, and the account's models cannot be listed: Copilot's own words say why (a subscription
        # that ended, Copilot switched off for the account by its organisation, no network)
        return ("fix", cid, f"{said}, and Copilot does not list the account's models ({found['models_error']}): "
                "no model would answer a station", "check the account's Copilot subscription and its "
                "organisation's Copilot policy" + again)
    return ("ok", cid, said, "")


def kit(root: str, env: dict) -> list:
    """The guard a Copilot station runs: the kit's guard.py, and the `tares` that loads it."""
    guard = Path(root, "hooks", "guard.py")
    if not guard.is_file():
        return [("fix", "plugin", f"the kit at {root} has no hooks/guard.py: a Copilot station's guard cannot run, and "
                 "a guard that cannot run refuses every call", "reinstall tares")]
    if not shutil.which("tares", path=env.get("PATH")):
        return [("fix", "plugin", "tares is not on PATH: a Copilot station's guard is `tares hook copilot-guard`, and "
                 "a guard that cannot run refuses every call", "put the folder that holds tares on PATH")]
    return [("ok", "plugin", f"stations run the guard of the kit at {root}", "")]


def models(paths: CrewPaths, found: dict | None = None) -> list:
    """A row for each role whose model in crew.json is not what its stations run on: one of Claude Code's own
    names (opus, sonnet: the template's), which is not handed to Copilot, as a warning; and one the account
    does not have or may not ask (`found`: what Copilot said, `machine`'s third answer), as a FIX. Any other
    model's name is handed to Copilot as it is written."""
    rows = []
    for role in ROLES:
        model = state.ccfg("stations", role, "model", paths=paths)
        if cp.claude_code_name(model):
            rows.append(("warn", f"model_{role}", f"station {role} is set to {model}, one of Claude Code's names for a "
                         "model: it is not handed to Copilot, and the station runs on the model Copilot gives the "
                         "account by default",
                         f"set stations.{role}.model in crew.json to a Copilot model's id to choose one"))
            continue
        why = account.model_problem(found, model)
        if why:
            rows.append(("fix", f"model_{role}", f"station {role} is set to {model}: {why}",
                         f"set stations.{role}.model in crew.json to a model Copilot gives the account, or to \"\" "
                         "for the one it gives by default"))
    return rows


def guard(paths: CrewPaths, station: str) -> tuple:
    """One row for the station's guard: the hook file its server reads, and the calls whose outcome is not known."""
    cid = f"copilot_guard_{station}"
    hook = cp.station_dir(paths, station) / "hooks" / cp.HOOK_FILE
    doc = state.read_json(hook, None)
    hooks = ((doc or {}).get("hooks") or {}).get("PreToolUse") if isinstance(doc, dict) else None
    command = str(hooks[0].get("bash") or "") if isinstance(hooks, list) and hooks and isinstance(hooks[0], dict) else ""
    if "copilot-guard" not in command:
        return ("fix", cid, f"the guard of {station}: {hook} registers no guard for its tool calls",
                f"{ME} restart {station} (a start writes the hook file again)")
    unknown = cs.unknown(paths, station)
    if unknown:
        n = len(unknown)
        return ("warn", cid, f"{n} call{'' if n == 1 else 's'} of {station} {'has' if n == 1 else 'have'} no known "
                f"outcome (a turn was cut off): the same command is refused until the station has looked at what it "
                f"left ({ME} outcome)", f"{ME} status (the station is told at its next turn)")
    return ("ok", cid, f"the guard of {station} is registered for every tool call (the file hook, and the "
            "controller's callback)", "")


def station_mcp(paths: CrewPaths, station: str, row: dict, env: dict) -> tuple:
    """The running station's way to the crew's Tares MCP server: what its controller last found before a
    delivery (it also asks Copilot for its own connection), else one read as the station, now."""
    from . import copilot_controller, copilot_mcp
    cid = f"copilot_mcp_{station}"
    fix = f"{ME} doctor (the tares and mcp rows say why the endpoint refuses), then {ME} restart {station}"
    blind = cs.blind(paths, station)
    if blind:
        return ("fix", cid, f"{station} gets no turn while Tares does not take it: {blind}; its work waits in line",
                fix)
    settings = state.read_json(paths.station_file(station, "settings.json"), None)
    if not isinstance(settings, dict):
        return ("fix", cid, f"{station} has no settings to reach Tares with", f"{ME} restart {station}")
    try:
        where = copilot_mcp.target(copilot_controller.session_options(settings, row, station, env), settings)
    except (CrewError, ValueError) as e:
        return ("fix", cid, str(e), fix)
    if not where:
        return ("fix", cid, f"{station} is started with no MCP server: it would work without Tares",
                f"{ME} restart {station}")
    why = copilot_mcp.ask(where)
    if why:
        return ("fix", cid, f"{station} would get no turn now: {why}", fix)
    return ("ok", cid, f"{station} reaches the MCP server {where['server']} as itself ({where['check']['tool']} "
            "went through with its identity and the crew's key)", "")


def station(paths: CrewPaths, name: str, row: dict, env: dict, installed: str) -> list:
    """The rows of one active station on Copilot."""
    rows = []
    rec = row.get("copilot") if isinstance(row.get("copilot"), dict) else {}
    runs = str(rec.get("version") or "")
    health = cs.health(paths, name)
    alive = health["server"] and health["controller"]
    found = account.load(paths, name) if alive else {}
    asked = "" if cp.claude_code_name(row.get("model")) else str(row.get("model") or "")
    model = str(found.get("model") or asked)
    if not health["server"]:
        rows.append(("warn", f"copilot_{name}", f"{name} is not running; the watch revives it in its conversation",
                     f"{ME} crew watch, or {ME} revive {name}"))
    elif not health["controller"]:
        why = str(cs.controller(paths, name).get("why") or "")
        rows.append(("warn", f"copilot_{name}", f"the server of {name} runs and no controller holds its session"
                     + (f" ({why})" if why else "") + ", so no work reaches it; the watch starts one",
                     f"{ME} crew watch, or {ME} revive {name}"))
    elif installed and runs and runs != installed:
        rows.append(("warn", f"copilot_{name}", f"{name} runs Copilot CLI {runs}, and {installed} is installed; it "
                     "moves to that one when it is started again", f"{ME} restart {name}"))
    else:
        rows.append(("ok", f"copilot_{name}", f"{name} runs Copilot CLI {runs or '(version not recorded)'}, "
                     f"model {model or 'the one Copilot gives the account by default'}", ""))
    if alive:
        if found:
            rows.append(sign_in(found, f"copilot_login_{name}", name, restart=name))
            why = account.model_problem(found, str(row.get("model") or ""))
            if why:
                rows.append(("fix", f"copilot_model_{name}", f"{name} is set to {row.get('model')}: {why}",
                             f"set its role's model in crew.json, then {ME} restart {name}"))
        else:
            rows.append(("warn", f"copilot_login_{name}", f"the controller of {name} has not yet said whether its "
                         "server is signed in", f"{ME} doctor again in a moment"))
    rows.append(guard(paths, name))
    if alive:   # a station that is not running has no way to Tares to look at: its first row says so
        rows.append(station_mcp(paths, name, row, env))
    return rows
