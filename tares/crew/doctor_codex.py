"""What `tares factory doctor` checks for a crew on Codex (TR-1593, TR-1598): nothing of Claude Code's.

A crew on Codex is asked for what its stations start on and run with, and never for `claude`:

  the machine   a platform a station runs on (Windows is a FIX, TR-1852, unless its preview is turned on,
                TR-1906: then a warning, and a FIX when this account cannot make the symbolic link a
                station's login needs), the `codex` program, its
                version against the oldest one a station starts on (codex.TESTED_VERSION), on Linux
                that its sandbox can run a command (TR-1962: a station runs every command in it), the
                person's login file and that it holds a ChatGPT sign-in (codex.check_login, the check
                a start makes), and the kit's guard (`hooks/guard.py` under the plugin root, which
                `tares hook codex-guard` loads) with a `tares` on PATH to run it;
  a station     the app-server it runs on and its Codex version; its own Codex folder (the owner's
                alone, the login a link to the person's, no setup of its own); its guard: registered in
                the settings its conversation starts from for every tool call and every turn start,
                with the hook trust the thread needs, the record the guard left of its last turn, and
                the two marks a station carries when its guard was found not to run or its last turn
                could not be compared; and, while it runs, its connection to the Tares MCP endpoint
                (`station_mcp`: asked of its app-server on its own conversation, each server connected
                and a read going through with its identity and the crew's key).

Every function returns rows `(level, id, message, fix)` with level "ok", "warn" or "fix", for
`doctor.Doctor.add`. Nothing here starts, stops or changes a station: a doctor reports.

Standard library, psutil through the crew modules.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import codex as cx
from . import codex_guard, codex_station, state
from .errors import CrewError
from .paths import ME, CrewPaths

GUARD_WORDS = ("tares", "hook", "codex-guard")
GUARD_EVENTS = ("PreToolUse", "UserPromptSubmit")
# what codex.home_config writes, and nothing else, belongs in a station's own config.toml: the trust marks line by
# line, the table that gives shell commands their PATH, which holds that one key, and on Windows the sandbox's
# table (codex.WINDOWS_SANDBOX)
_OWN_CONFIG = re.compile(r'^(\[projects\."(?:[^"\\]|\\.)*"\]|trust_level = "untrusted")$')
_OWN_PATH = re.compile(r'^\[shell_environment_policy\.set\]\nPATH = "(?:[^"\\\n]|\\.)*"$', re.MULTILINE)
SANDBOX_WAIT = 20   # seconds Codex's sandbox may take to run `true`; it takes well under one
# What it takes, said once for the row's fix. Measured on Codex 0.171.0 (Debian 13 arm64, TR-1962): in a container
# with Docker's default seccomp profile bubblewrap cannot create a namespace and every command fails; with the
# profile lifted the sandbox works as it does on macOS (the folder writable, the rest and the network not).
SANDBOX_FIX = ("let Codex's sandbox create user namespaces: it runs each command in bubblewrap. On Ubuntu 24.04 "
               "AppArmor restricts them (kernel.apparmor_restrict_unprivileged_userns); a container needs a seccomp "
               "profile that allows them (docker run --security-opt seccomp=unconfined)")


def on_linux(platform: str | None = None) -> bool:
    return (sys.platform if platform is None else platform).startswith("linux")


def sandbox(path: str, env: dict, run=subprocess.run) -> tuple:
    """Can Codex's Linux sandbox run a command here? A station runs every command in it (sandbox
    `workspace-write`), and where it cannot start, a station's every command fails. Runs `true` in it as a
    station would, in a folder of its own and with a Codex folder of its own: the person's setup is not read
    and nothing of theirs is written. The program is found before that folder is entered, as a path from the
    folder the doctor runs in: CODEX_BIN may be one, and so may the PATH folder a bare name is found in. (level, said, fix) for its row: "ok"; or "fix" with what was found
    and, only when it was the sandbox that could not run, what it takes (SANDBOX_FIX)."""
    found = path if os.path.dirname(path) else shutil.which(path, path=env.get("PATH"))
    exe = os.path.abspath(found) if found else path   # PATH may hold a relative folder too
    with tempfile.TemporaryDirectory(prefix="tares-sandbox-") as tmp:
        child = {k: v for k, v in env.items() if k not in cx.LOGIN_ENV}
        child["CODEX_HOME"] = tmp
        try:
            done = run([exe, "sandbox", "-c", 'sandbox_mode="workspace-write"', "--", "true"], cwd=tmp, env=child,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=SANDBOX_WAIT)
        except subprocess.TimeoutExpired:
            return ("fix", f"`{path} sandbox -- true` did not end in {SANDBOX_WAIT} s, so whether a station can run a "
                    "command is not known", f"run `{path} sandbox -- true` to see what it waits for")
        except OSError as e:   # the program, not its sandbox
            return ("fix", f"could not start {path} to try its sandbox: {e}", "set CODEX_BIN to the codex program's path")
    if done.returncode == 0:
        return "ok", "Codex's sandbox runs a command on this machine", ""
    said = [line.strip() for line in (done.stderr + "\n" + done.stdout).splitlines() if line.strip()]
    return ("fix", "Codex's sandbox cannot run a command on this machine, so a station can run none: "
            + (said[-1][:300] if said else f"`true` ended with exit {done.returncode}"), SANDBOX_FIX)


_OWN_SANDBOX = re.compile(r'^' + re.escape(cx.WINDOWS_SANDBOX.rstrip("\n")) + r'$', re.MULTILINE)   # Windows (TR-1906)


def can_link(folder: str | None = None) -> str:
    """"" when this account can make a symbolic link (in `folder`, else a temporary one), else why not: Windows
    makes one only in Developer Mode or for an administrator, and a station's login is one (codex.link_login)."""
    import tempfile
    try:
        with tempfile.TemporaryDirectory(prefix="tares-link-", dir=folder) as d:
            target = os.path.join(d, "target")
            open(target, "w").close()
            os.symlink(target, os.path.join(d, "link"))
    except OSError as e:
        return e.strerror or type(e).__name__
    return ""


def machine(env: dict, platform: str | None = None) -> tuple:
    """(rows, the installed Codex version or ""): on Windows a FIX first, as no station starts there; then the
    `codex` program, its version and the person's login. `platform` is for tests ("win32")."""
    rows = []
    version = ""
    if cx.on_windows(platform) and not cx.windows_preview(env):
        rows.append(("fix", "codex_platform", cx.WINDOWS_TEXT, cx.WINDOWS_FIX))
    elif cx.on_windows(platform):
        rows.append(("warn", "codex_platform", cx.WINDOWS_PREVIEW,
                     "for a tested setup run the crew on macOS or Linux, or on Claude Code on Windows"))
        why = can_link()
        if why:
            rows.append(("fix", "codex_links", f"this account cannot make a symbolic link ({why}): a station's "
                         "login is one, to the person's Codex login", cx.LINK_FIX))
    try:
        path = cx.codex_bin(env)
    except CrewError as e:
        rows.append(("fix", "codex", e.message, "install the Codex CLI, or set CODEX_BIN to its path"))
        path = ""
    if path:
        notes: list = []
        try:
            version = cx.check_version(cx.codex_version(path), notes.append)
        except CrewError as e:
            rows.append(("fix", "codex", f"codex: {path}: {e.message}", "update the Codex CLI"))
        else:
            if notes:
                rows.append(("warn", "codex", f"codex: {path} ({version}); {notes[0]}",
                             f"use Codex {cx._dotted(cx.TESTED_VERSION)}, or check the stations on this one"))
            else:
                rows.append(("ok", "codex", f"codex: {path} ({version})", ""))
            if on_linux(platform):
                level, said, fix = sandbox(path, env)
                rows.append((level, "codex_sandbox", said, fix))
    try:
        login = cx.check_login(env)   # the check `crew up` and a station's start make
    except CrewError as e:
        rows.append(("fix", "codex_login", e.message, "codex login"))
    else:
        rows.append(("ok", "codex_login", f"Codex login: {login} (a ChatGPT sign-in)", ""))
    held = [k for k in cx.LOGIN_ENV if (env.get(k) or "").strip()]   # the names only, never a value
    if held:
        it = "it" if len(held) == 1 else "them"
        rows.append(("warn", "codex_login_env", f"{' and '.join(held)} {'is' if len(held) == 1 else 'are'} set in the "
                     f"environment: Codex signs in with {it} ahead of the login file, so a station does not get {it} "
                     "and runs on the ChatGPT sign-in only", f"unset {' '.join(held)}"))
    return rows, version


def kit(root: str, env: dict) -> list:
    """The guard a Codex station runs: the kit's guard.py, and the `tares` that loads it."""
    guard = Path(root, "hooks", "guard.py")
    if not guard.is_file():
        return [("fix", "plugin", f"the kit at {root} has no hooks/guard.py: a Codex station's guard cannot run, and "
                 "a station whose guard cannot run does no work", "reinstall tares")]
    if not shutil.which("tares", path=env.get("PATH")):
        return [("fix", "plugin", "tares is not on PATH: a Codex station's guard is `tares hook codex-guard`, and a "
                 "station whose guard cannot run does no work", "put the folder that holds tares on PATH")]
    return [("ok", "plugin", f"stations run the guard of the kit at {root}", "")]


def models(paths: CrewPaths) -> list:
    """A warning for each role crew.json sets to a Claude model (its template does): Codex takes none, so
    that role's stations run on the model Codex gives the account by default."""
    rows = []
    for role in ("orchestrator", "reviewer", "releaser", "builder"):
        model = state.ccfg("stations", role, "model", paths=paths)
        if cx.claude_model(model):
            rows.append(("warn", f"model_{role}", f"station {role} is set to {model}, a Claude model: on Codex it runs "
                         "on the model and effort the account gives by default",
                         f"set stations.{role}.model in crew.json to a Codex model to choose one"))
    return rows


def _ago(at, now: float) -> str:
    try:
        s = max(0, int(now - float(at)))
    except (TypeError, ValueError):
        return "at an unknown time"
    if s < 120:
        return f"{s} s ago"
    if s < 7200:
        return f"{s // 60} min ago"
    return f"{s // 3600} h ago"


def home_problems(paths: CrewPaths, station: str, env: dict) -> list:
    """What is wrong with the station's own Codex folder, one sentence each; [] when it is in order."""
    home = cx.station_home(paths, station)
    try:
        found = os.lstat(home)
    except OSError:
        return [f"{home} does not exist"]
    if not stat.S_ISDIR(found.st_mode):
        return [f"{home} is not a folder"]
    out = []
    if hasattr(os, "getuid") and (found.st_uid != os.getuid() or stat.S_IMODE(found.st_mode) & 0o077):
        out.append(f"{home} is open to others (mode {stat.S_IMODE(found.st_mode):o})")
    link = home / "auth.json"
    login = cx.person_login(env)
    if not link.is_symlink():
        out.append(f"{link} is not a link to the person's login" if link.exists() else f"{link} is missing")
    elif os.path.realpath(link) != str(login):
        out.append(f"{link} points at {os.path.realpath(link)}, not at the person's login {login}")
    try:
        text = (home / "config.toml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    extra = [line.strip() for line in _OWN_SANDBOX.sub("", _OWN_PATH.sub("", text, count=1), count=1).splitlines()
             if line.strip() and not _OWN_CONFIG.match(line.strip())]
    if extra:
        out.append(f"its config.toml holds a setup of its own ({extra[0][:60]})")
    return out


def _guard_commands(doc: dict, event: str) -> list:
    config = (doc.get("thread") or {}).get("config")
    groups = (config.get("hooks") or {}).get(event) if isinstance(config, dict) else None
    out = []
    for group in groups if isinstance(groups, list) else []:
        for hook in (group.get("hooks") or []) if isinstance(group, dict) else []:
            if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                out.append(hook["command"])
    return out


def _is_guard(command: str) -> bool:
    try:
        return tuple(shlex.split(command)[:3]) == GUARD_WORDS
    except ValueError:
        return False


def guard_registered(paths: CrewPaths, station: str) -> str:
    """Why the settings the station's conversation starts from do not run the guard, "" when they do."""
    try:
        doc = codex_station.settings(paths, station)
    except CrewError as e:
        return e.message
    for event in GUARD_EVENTS:
        if not any(_is_guard(c) for c in _guard_commands(doc, event)):
            return f"its settings register no guard for {event}"
    config = doc["thread"].get("config")
    if not (isinstance(config, dict) and config.get("bypass_hook_trust") is True):
        return "its settings do not give the thread its trust for hooks, and Codex skips a hook it was not told to trust"
    return ""


def guard(paths: CrewPaths, station: str, now: float | None = None) -> tuple:
    """One row for the station's guard: how it is registered, what its record says, and its marks."""
    now = time.time() if now is None else now
    cid = f"codex_guard_{station}"
    off = codex_station.guard_off(paths, station)
    if off:
        return ("fix", cid, f"{station} was stopped because its guard was found not to run ({off}); the watch leaves "
                f"it down. Read what its last turn did, then {ME} revive {station}", f"{ME} revive {station}")
    why = guard_registered(paths, station)
    if why:
        return ("fix", cid, f"the guard of {station}: {why}", f"{ME} restart {station}")
    pending = codex_station.unverified(paths, station)
    if pending:
        return ("warn", cid, f"what the last turn of {station} ran was never compared with its guard's record "
                f"({pending.get('why')}); {ME} revive {station} compares it first, in the same conversation",
                f"{ME} revive {station}")
    record = codex_guard.read_record(paths.station_file(station, codex_guard.RECORD))
    armed = [r for r in record if r.get("armed")]
    if not armed:
        if state.stations_get(station, "sessionId", paths=paths):
            return ("warn", cid, f"the guard of {station} is registered, and left no record of a turn's start; the "
                    "watch stops a station whose turn shows no record", f"{ME} crew watch")
        return ("ok", cid, f"the guard of {station} is registered for every tool call and every turn start; no turn "
                "has started yet", "")
    last = armed[-1]
    calls = [r for r in record if r.get("call") and r.get("turn") == last.get("turn")]
    denied = sum(1 for r in calls if r.get("said") == "deny")
    told = f"{len(calls)} call{'' if len(calls) == 1 else 's'} checked" + (f", {denied} refused" if denied else "")
    return ("ok", cid, f"the guard of {station} ran at the start of its last turn, {_ago(last.get('at'), now)} "
            f"({told})", "")


def station_mcp(paths: CrewPaths, station: str) -> tuple:
    """The running station's connection to the Tares MCP endpoint, asked of its app-server on its own
    conversation (codex_station.mcp_health): each server connected, and a read going through with the station's
    identity and the crew's key."""
    level, said = codex_station.mcp_health(paths, station)
    fix = {"ok": "", "warn": f"{ME} doctor again later",
           "fix": f"{ME} doctor (the tares and mcp rows say why the endpoint refuses), then {ME} restart {station}"}
    return (level, f"codex_mcp_{station}", said, fix[level])


def station(paths: CrewPaths, name: str, row: dict, env: dict, installed: str, now: float | None = None) -> list:
    """The rows of one active station on Codex."""
    rows = []
    rec = row.get("codex") if isinstance(row.get("codex"), dict) else {}
    runs = str(rec.get("version") or "")
    alive = codex_station.is_alive(paths, name)
    if not alive and codex_station.guard_off(paths, name):
        rows.append(("warn", f"codex_{name}", f"{name} is not running", f"{ME} revive {name}"))
    elif not alive:
        rows.append(("warn", f"codex_{name}", f"{name} is not running; the watch revives it in its conversation",
                     f"{ME} crew watch, or {ME} revive {name}"))
    elif installed and runs and runs != installed:
        rows.append(("warn", f"codex_{name}", f"{name} runs Codex {runs}, and {installed} is installed; it moves to "
                     "that one when it is started again", f"{ME} restart {name}"))
    else:
        rows.append(("ok", f"codex_{name}", f"{name} runs Codex {runs or '(version not recorded)'}", ""))
    wrong = home_problems(paths, name, env)
    if wrong:
        rows.append(("fix", f"codex_home_{name}", f"the Codex folder of {name}: {'; '.join(wrong)}",
                     f"{ME} restart {name} (a start sets the folder up again)"))
    else:
        rows.append(("ok", f"codex_home_{name}", f"the Codex folder of {name} is its own "
                     f"({cx.station_home(paths, name)}), with the person's login linked and no setup of its own", ""))
    rows.append(guard(paths, name, now))
    if alive:   # a station that is not running has no connection to look at: its first row says so
        rows.append(station_mcp(paths, name))
    return rows
