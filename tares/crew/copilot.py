"""GitHub Copilot CLI as a crew's runtime (TR-1881, TR-1882): its name, the preview switch, what a station is
planned with, and how one is started.

`launch.launch` comes here when the cell's launch spec is the Copilot runtime's
(`tares.integrations.builtin.runtime_github_copilot`). This module holds:

  * the runtime's name and title, as the crew records them (crew.json's `runtime`, and `runtime` on each
    station's row in stations.json);
  * the preview switch. A crew on Copilot is a preview that is off until its guard and lifecycle checks pass:
    choosing it for the factory, `crew up` and every start of a station are refused unless TARES_COPILOT_PREVIEW
    is set on the machine (`require_preview`). The refusal comes before anything is written;
  * the folders of a station's own (`machine_values`): a home, a Copilot folder and a hooks folder under
    <crew home>/stations/<station>.copilot, so nothing of the person's own setup is read (TR-1880);
  * the plan (`plan`): the cell's spec with every placeholder of this machine filled. The port stays a
    placeholder: it is chosen when the server is started;
  * the start (`start`, TR-1882). A station is one `copilot --headless` server of its own and one controller
    that holds its session (see `copilot_station` for the two and `copilot_controller` for the second):

      1. what stops a start is asked first (`check`): the preview, the platform, the SDK the controller
         talks through, a `copilot` on PATH that is not older than the one the contract was measured on.
         `crew up` asks the same before the crew's own first file, and with it whether Copilot, started as a
         station's is, finds a sign-in (`preflight`, TR-1883): a machine a station cannot start on, or an
         account no model answers, leaves no crew home, key, settings or launch file behind;
      2. the station's folders are made and the guard's hook file is written in its hooks folder;
      3. a server that already runs on what this start would give it is kept: the station lost its
         controller, not its server, and only a controller is started. Otherwise the old one is stopped and
         a new one started, detached, on a free loopback port, with a new connection token that is handed
         over in its environment and kept in a file of the station's (0600);
      4. the station is recorded (`runtime`, and `copilot`: pid, start time, port, version, session);
      5. the controller is started and must attach: it creates the session, or joins the recorded one again
         under the same id, registers the guard's callback and reads the history. A station whose controller
         does not attach is stopped and its record put back;
      6. the prompt is left for the controller as the station's next turn.

On Windows a crew on Copilot is a preview of its own (TR-1961), off unless TARES_COPILOT_WINDOWS=1, until a
signed-in Windows run has passed: without it a Copilot station is refused there before anything of it is written
(`refuse_windows`), as a Codex station is without TARES_CODEX_WINDOWS. With it, the station runs as it does
elsewhere, with what Windows needs of it: npm's `copilot.cmd` is passed over for the `copilot.exe` it starts
(`native`), the guard's hook has a PowerShell command (Copilot runs a hook through PowerShell there), the
guard reads a command as PowerShell, cmd and Git Bash would (tares.crew.shell_readings), the token file is
made readable by the person only as it is made (perms.create_owner_only), and the station's locks, starts and
stops are the ones of tares.crew.copilot_os.

Standard library and the crew modules.
"""
from __future__ import annotations

import os
import platform as pyplatform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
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

# On Windows a crew on Copilot is a preview of its own (TR-1961), off until a signed-in Windows run has passed.
WINDOWS_ENV = "TARES_COPILOT_WINDOWS"
WINDOWS_WHY = (f"a crew on {TITLE} on Windows is a preview, off unless it is turned on: it has not yet been run "
               "signed in on a real Windows machine")
WINDOWS_FIX = (f"set the variable {WINDOWS_ENV} to 1 to try it; for a tested setup run the crew on macOS or Linux, "
               f"or on Claude Code on Windows ({ME} runtime claude_code, before its first crew up)")
WINDOWS_TEXT = f"{WINDOWS_WHY}. {WINDOWS_FIX[:1].upper()}{WINDOWS_FIX[1:]}."
WINDOWS_PREVIEW = (f"a crew on {TITLE} on Windows is a preview ({WINDOWS_ENV}=1): it has not yet been run signed "
                   "in on a real Windows machine")

TOKEN_ENV = "COPILOT_CONNECTION_TOKEN"   # how the server is handed its connection token: never an argument
# The server a station is, as the cell's launch spec starts it (runtime_github_copilot.COMMAND): what a server
# started only to be asked (`copilot_account.probe`) is started with, before the cell has given any spec.
SERVER_ARGS = ("--headless", "--no-auto-update", "--port", "{STATION_PORT}", "--disable-builtin-mcps",
               f"--secret-env-vars={TOKEN_ENV}")
READY_TIMEOUT = 30    # seconds the server may take to listen on its port; it takes about two
VERSION_TIMEOUT = 30
HOOK_FILE = "tares-guard.json"

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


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


def windows_preview(env=None) -> bool:
    """Has the person turned on the Windows preview (WINDOWS_ENV=1)?"""
    return str((os.environ if env is None else env).get(WINDOWS_ENV) or "").strip() == "1"


def refuse_windows(platform: str | None = None, env=None) -> None:
    """Dies on Windows unless its preview is on (WINDOWS_TEXT)."""
    if on_windows(platform) and not windows_preview(env):
        raise CrewError(WINDOWS_TEXT)


def ready(env=None, platform: str | None = None) -> None:
    """What every start on Copilot checks first, before anything is written: the preview is on, and this is a
    platform a station runs on (on Windows, with its own preview on)."""
    require_preview(env)
    refuse_windows(platform, env)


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


# Claude Code's own short names for a model, with the context window one may carry (`opus[1m]`). They are
# names Claude Code resolves, not model ids, and a new crew's settings start from them (crew.json's template:
# opus and sonnet). A full id (`claude-sonnet-4.5`) is a model Copilot may offer and is none of these.
_CLAUDE_CODE_NAME = re.compile(r"^(opus|sonnet|haiku|fable|opusplan|best|default)(\[[^\]]*\])?$", re.IGNORECASE)


def claude_code_name(model) -> bool:
    """Is `model` one of Claude Code's short names (opus, sonnet, haiku, ..., also `opus[1m]`)? Copilot takes
    none: on 1.0.122 with an account signed in, a session asked for `opus` is not created ("session
    construction failed: Model "opus" is not available."), and so the station never starts. With nobody signed
    in the same server makes the session, so a start on a machine that is signed in later is where it shows.
    A model id, a Claude model's too, is not one of them."""
    return bool(_CLAUDE_CODE_NAME.match(str(model or "").strip()))


def without_claude_code_name(settings: dict) -> dict:
    """`settings` (a filled spec's) with one of Claude Code's short names taken out of the session's start,
    and the effort that was chosen for that model with it: the station then runs on the model and effort
    Copilot gives the account by default. Settings that name any other model, or none, come back as they are."""
    session = settings.get("session")
    if not isinstance(session, dict) or not claude_code_name(session.get("model")):
        return settings
    return {**{k: v for k, v in settings.items() if k != "effort"},
            "session": {k: v for k, v in session.items() if k != "model"}}


def model_refused(station: str, row: dict, model: str, said: str, cfg: str = "crew.json") -> str:
    """What to tell the person when Copilot would not open `station`'s session on `model`: the model, what
    Copilot said, where the model is set (`cfg` is the crew's settings file) and how the station starts on
    the change. "" when no model was asked for, or `said` is not about one. A revive starts a station on the
    model its row holds, so the way back is the start that reads crew.json: `crew up` for a crew role, a new
    spawn for a builder."""
    model = str(model or "").strip()
    # the SDK's words around Copilot's own: "JSON-RPC Error -32603: Request session.create failed with message: ..."
    said = str(said).split("failed with message:", 1)[-1].strip()
    if not model or not re.search(r"\bmodels?\b", said, re.IGNORECASE):
        return ""
    role = str(row.get("role") or "")
    if role == "helper":   # a helper starts on what its parent's row holds
        where = f"the model of the station that started it ({row.get('parent') or 'its parent'})"
        then = "start the helper again"
    elif role in ("orchestrator", "reviewer", "releaser"):
        where, then = f"stations.{role}.model in {cfg}", f"run {ME} crew up"
    else:
        where, then = f"stations.{role or '<role>'}.model in {cfg}", f"spawn {station} again"
    return (f"Copilot does not give this account the model \"{model}\" that {station} is set to (it says: "
            f"{said[:160].rstrip('.')}). Set {where} to a model `copilot` offers the account (its /model list "
            f"names them), or to \"\" to run on the account's default; then {then}.")


def plan(spec: dict, values: dict, tares_bin: str = "") -> dict:
    """What a Copilot station starts with, from the cell's spec and not started: {runtime, args, env, settings}
    with every placeholder of `values` filled, and FACTORY_TARES when `tares_bin` is given. `{STATION_PORT}`
    stays in `args` until a start chooses the port, so the plan of a station is the same from one start to the
    next. One of Claude Code's short names for a model is not handed to Copilot (see without_claude_code_name):
    every start comes through here, a new crew's, a restart's and the watch's, whatever the station's row or
    crew.json holds. `otel`, `otel_file` and `mcp` are there and empty, the shape `launch.launch_plan` gives
    for Claude Code."""
    from ..integrations.runtime import fill_placeholders
    env = fill_placeholders(spec["env"], values)
    if tares_bin:
        env["FACTORY_TARES"] = tares_bin
    return {"runtime": RUNTIME, "args": fill_placeholders(spec["command"], values), "env": env,
            "settings": without_claude_code_name(fill_placeholders(spec["settings"], values)),
            "otel": {}, "otel_file": {}, "mcp": {}}


# ---------- the program ----------


def copilot_bin(env=None, platform: str | None = None) -> str:
    """The `copilot` program: COPILOT_BIN as typed, else the one on PATH. On Windows, the `copilot.exe` that
    npm's `copilot.cmd` would start (`native`)."""
    env = os.environ if env is None else env
    if env.get("COPILOT_BIN"):
        return native(env["COPILOT_BIN"], platform)
    found = shutil.which("copilot", path=env.get("PATH"))
    if not found:
        raise CrewError("copilot not found on PATH (set COPILOT_BIN to its path)")
    return native(found, platform)


# npm's layout of Copilot on Windows: <prefix>/copilot.cmd (and .ps1) runs node on
# node_modules/@github/copilot/npm-loader.js, which starts the platform's own package's copilot.exe.
_WINDOWS_PACKAGES = {"amd64": "win32-x64", "x86_64": "win32-x64", "arm64": "win32-arm64", "aarch64": "win32-arm64"}


def native(program: str, platform: str | None = None, machine: str | None = None) -> str:
    """On Windows, the `copilot.exe` that npm's `copilot.cmd` (or `.ps1`, or the bare script) would start through
    node, when it is where npm puts it: started itself, the station's server is that process, with no cmd.exe or
    node above it to end in its place. Anything else is given back as it is. `platform` and `machine` are for
    tests ("win32", "AMD64")."""
    if not on_windows(platform) or os.path.splitext(program)[1].lower() not in (".cmd", ".bat", ".ps1", ""):
        return program
    package = _WINDOWS_PACKAGES.get(str(machine if machine is not None else pyplatform.machine()).lower())
    if not package:
        return program
    modules = Path(program).parent / "node_modules" / "@github"
    for root in (modules / "copilot" / "node_modules" / "@github" / f"copilot-{package}", modules / f"copilot-{package}"):
        exe = root / "copilot.exe"
        if exe.is_file():
            return str(exe)
    return program


def copilot_version(binary: str, scratch: str = "") -> str:
    """What `copilot --version` prints, its first line. The CLI writes a cache even for this, so it is run with
    a home of `scratch` when one is given, never the person's."""
    env = dict(os.environ)
    if scratch:
        env.update(HOME=scratch, COPILOT_HOME=os.path.join(scratch, ".copilot"))
    env["COPILOT_AUTO_UPDATE"] = "false"
    try:
        done = subprocess.run([binary, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=VERSION_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        raise CrewError(f"cannot run {binary} --version: {e}") from None
    text = (done.stdout or done.stderr or "").strip()
    return text.splitlines()[0] if text else ""


def check_version(text: str, say=None) -> str:
    """The version in `text` as a.b.c. Dies when there is none, or it is older than TESTED_CLI. A newer one is
    said (`say`) and let through: the station contract was measured on TESTED_CLI, and the SDK names the CLI
    it speaks to."""
    m = _VERSION.search(text or "")
    if not m:
        raise CrewError(f"cannot read a version from `copilot --version` ({(text or 'nothing printed')[:80]})")
    found = tuple(int(x) for x in m.groups())
    if found < TESTED_CLI:
        raise CrewError(f"Copilot CLI {_dotted(found)} is older than {_dotted(TESTED_CLI)}, the version a station's "
                        "guard and lifecycle were measured on. Update it (npm install -g @github/copilot), then start "
                        "the station again")
    if found > TESTED_CLI and say is not None:
        say(f"Copilot CLI {_dotted(found)} is newer than {_dotted(TESTED_CLI)}, the version a station's guard and "
            "lifecycle were measured on")
    return _dotted(found)


def machine(env=None, platform: str | None = None, say=None) -> tuple:
    """What a station on Copilot needs of this machine, asked before anything is written: the preview and the
    platform (`ready`), the SDK a controller talks through, a `copilot` that is there, and a version that is
    not older than the one the station contract was measured on. Returns (the `copilot` found, its version).
    Dies (CrewError) with what is missing and how to mend it. `copilot --version` writes a cache of its own,
    so it runs with a home that is removed again, never the person's and never the crew's."""
    import tempfile
    from . import copilot_sdk
    env = os.environ if env is None else env
    ready(env, platform)
    if not copilot_sdk.installed(env):
        raise CrewError(copilot_sdk.MISSING)
    binary = copilot_bin(env, platform)
    with tempfile.TemporaryDirectory(prefix="tares-copilot-version-") as scratch:
        return binary, check_version(copilot_version(binary, scratch), say)


_ASKED: list = []   # at most one: what `preflight` found for the environment one command runs in


def preflight(env=None, platform: str | None = None, say=None, sleep=time.sleep, again: bool = False) -> dict:
    """What `crew up` asks of a crew on Copilot before it writes or asks anything (TR-1883): the machine
    (`machine`), and that Copilot, started as a station's is, finds a sign-in a model would answer
    (`copilot_account.probe`). Returns {binary, version, account}. Dies (CrewError) for a machine no station
    starts on and for a Copilot nobody is signed in to. A Copilot that could not be asked stops nothing: the
    reason is said (`say`), and each station's own server is asked again when it starts.

    The answer that lets anything be saved is the one the start goes by. `tares factory crew up` in a terminal
    asks before its setup box is shown (so no box is shown for a start that would be refused), asks again
    when the person has answered the box and before any answer is saved (`again`: a person may be at the box
    for minutes, and a sign-in that went meanwhile must not have settings saved for a start that is refused,
    nor be passed over), and once more when the crew's own command starts (up._crew_up). All three are asked
    with the environment that command made for itself (the same dict), and the last is answered as the one
    before it was, whatever Copilot would say by then: so no setting is saved for a start that is then
    refused here, a refusal is said in the same words wherever it is found, and Copilot is not started a
    third time. An account that is signed out in the moment between the save and the start is found by each
    station's own server, as one that could not be asked is. Another environment (another command, a test's
    next case) is asked anew, and so is the process's own (`env` None)."""
    env = os.environ if env is None else env
    kept = _ASKED[0] if not again and _ASKED and env is not os.environ and _ASKED[0]["env"] is env \
        and _ASKED[0]["platform"] == platform else None
    if kept is None:
        kept = {"env": env, "platform": platform, "notes": [], "found": None, "refused": None}
        try:
            kept["found"] = _preflight(env, platform, kept["notes"].append, sleep)
        except CrewError as e:
            kept["refused"] = e
        _ASKED[:] = [kept]
    for text in kept["notes"] if say is not None else ():
        say(text)
    if kept["refused"] is not None:
        raise kept["refused"]
    return kept["found"]


def _preflight(env, platform: str | None, say, sleep) -> dict:
    """`preflight`, asked of this machine and of Copilot now."""
    from . import copilot_account as account
    binary, version = machine(env, platform, say)
    found = account.probe(binary, env, sleep)
    how = account.verdict(found)
    if how == account.SIGNED_OUT:
        fix = account.SIGN_IN_FIX
        raise CrewError(f"{account.signed_out_text(found)}. {fix[:1].upper()}{fix[1:]}. Nothing of the crew was "
                        "written.")
    if how == account.UNKNOWN:
        say(f"Copilot could not be asked whether it is signed in ({found.get('error') or 'no answer'}); each "
            "station's own server is asked when it starts")
    return {"binary": binary, "version": version, "account": found}


def note(text: str) -> None:
    print(f"  note: {text}", file=sys.stderr)


def check(client, station: str, platform: str | None = None, say=note) -> tuple:
    """What stops a start on Copilot, asked before any file of the station is written (`machine`). Returns
    (the `copilot` found, its version)."""
    try:
        return machine(client.env, platform, say)
    except CrewError as e:
        raise CrewError(f"{e.message.rstrip('.')}. {station} was not started.") from None


# ---------- the start ----------


def free_port() -> int:
    """A loopback port nothing listens on now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fingerprint(plan: dict, kit: str = "") -> str:
    """One number for what a station is started with (see `codex.fingerprint`, which this is)."""
    from . import codex
    return codex.fingerprint(plan, kit)


def write_hook_file(hooks: Path, guard: dict, platform: str | None = None) -> Path:
    """The guard's file hook, in the station's own hooks folder: Claude Code's event name, so the hook is handed
    Claude Code's payload (TR-1880). On Windows Copilot runs a hook's `powershell` command, and its `bash` one
    only when it has none (`copilot help hooks`): the hook has both, the same command, which PowerShell runs
    as written (the kit's path is a word of launch.quote_windows, which holds nothing PowerShell acts on)."""
    from . import state
    hooks.mkdir(parents=True, exist_ok=True)
    for old in hooks.glob("*.json"):   # the folder holds the guard's hook and nothing else
        if old.name != HOOK_FILE:
            old.unlink(missing_ok=True)
    command = {"type": "command", "bash": str(guard.get("hook") or ""), "timeoutSec": int(guard.get("timeout") or 30)}
    if on_windows(platform):
        command["powershell"] = command["bash"]
    doc = {"version": 1, "hooks": {"PreToolUse": [command]}}
    state.write_json(hooks / HOOK_FILE, doc, mode=0o600)
    return hooks / HOOK_FILE


def _tail(path: Path, lines: int = 8) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").strip().split("\n")[-lines:])
    except OSError:
        return ""


def write_token(path: Path, token: str) -> None:
    """The server's connection token in `path`, a file only the person can read from the moment it exists
    (perms.create_owner_only): mode 0600, or on Windows an access list made with the file that takes nothing from
    the folder, which FACTORY_CREW_HOME may put in a shared one. Written anew, never over a file left open to
    others. Dies when such a file cannot be made: the server is not started without its token."""
    from . import perms
    try:
        path.unlink(missing_ok=True)   # on Windows a file another process still has open cannot be unlinked
        fd = perms.create_owner_only(path)
    except OSError as e:
        raise CrewError(f"could not make {path} readable by you only, for the Copilot server's token: "
                        f"{e.strerror or e}") from None
    with os.fdopen(fd, "wb") as f:
        f.write((token + "\n").encode("ascii"))


def _start_server(binary: str, plan: dict, cwd: str, base: Path, drop_env, sleep, env=None,
                  quiet: bool = False) -> tuple:
    """Start the server detached and wait until it listens: (pid, start time, port). The connection token is
    written to the station's token file first, and handed over in the environment. `env` is what it starts
    from when that is not this process's own; `quiet` keeps the tail of a server that ended at once off
    stderr (the caller says why)."""
    import psutil
    from . import copilot_os
    from . import copilot_station as cs
    port = free_port()
    token = secrets.token_hex(32)
    write_token(base / "token", token)
    env = {k: v for k, v in (os.environ if env is None else env).items() if k not in drop_env}
    env.update({k: str(v) for k, v in plan["env"].items()})
    env[TOKEN_ENV] = token
    args = [str(a).replace("{STATION_PORT}", str(port)) for a in plan["args"]]
    log = base / "server.log"
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        proc = subprocess.Popen([binary, *args], stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, cwd=cwd or None,
                                env=env, **copilot_os.detached())
    except OSError as e:
        raise CrewError(f"could not start the Copilot server: {e}") from None
    finally:
        os.close(fd)
    deadline = time.monotonic() + READY_TIMEOUT
    while not cs.listening(port):
        code = proc.poll()
        if code is not None:
            if not quiet:
                print(_tail(log), file=sys.stderr)
            raise CrewError(f"the Copilot server ended at once (exit {code}); see {log}")
        if time.monotonic() > deadline:
            cs._end(proc.pid, cs.STOP_GRACE, sleep)
            raise CrewError(f"the Copilot server did not listen on its port in {READY_TIMEOUT} s; see {log}")
        sleep(0.1)
    try:
        born = psutil.Process(proc.pid).create_time()
    except (psutil.Error, OSError):
        born = None
    return proc.pid, born, port


def start(client, station: str, plan: dict, cwd: str, prompt: str, row: dict, *, drop_env=(),
          platform: str | None = None, sleep=time.sleep, checked: tuple | None = None) -> None:
    """Start the station (see the module's note for the steps). `plan` is `launch.launch_plan`'s answer for the
    Copilot runtime. `row` is what the caller records of a station whatever its runtime; its `sessionId` is the
    conversation to carry on, "" for a new one. `prompt` may be "" for a station that is to get no turn yet.
    `checked` is `check`'s answer when the caller has asked already. Dies (CrewError) for anything that stops
    a start; a station whose controller does not attach is stopped and its record put back."""
    from . import copilot_station as cs
    from . import state
    binary, version = checked or check(client, station, platform)
    paths = client.paths
    base = station_dir(paths, station)
    for d in (base, base / "home", base / "copilot-home"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)   # Windows: no effect; the token file is the person's alone (write_token)
    settings = plan["settings"]
    write_hook_file(base / "hooks", settings.get("guard") or {}, platform)
    launched = fingerprint(plan, str(row.get("kit") or ""))
    before = state.stations_load(paths).get(station)
    rec = cs.info(paths, station)
    carry_on = str(row.get("sessionId") or "")
    kept = cs.server_alive(paths, station) and rec.get("launched") == launched and bool(carry_on) \
        and carry_on == rec.get("session")
    if kept:
        # its server runs on exactly this: the station lost its controller. Its session is joined again.
        pid, born, port = rec["pid"], rec.get("born"), rec["port"]
    else:
        cs.stop(paths, station, sleep=sleep)   # an old server, its controller and what it left running
        from . import copilot_account
        copilot_account.forget(paths, station)   # what the old server said of the sign-in is not this one's word
        try:
            pid, born, port = _start_server(binary, plan, cwd, base, drop_env, sleep)
        except CrewError as e:
            raise CrewError(f"could not start {station}: {e}") from None
    try:
        state.stations_put(station, {
            **row, "runtime": RUNTIME, "id": "", "status": "active", "startedAt": state.utc_stamp(),
            "copilot": {"pid": pid, "born": born, "port": port, "version": version, "session": carry_on,
                        "home": str(base / "copilot-home"), "log": str(base / "server.log"), "launched": launched}}, paths)
    except BaseException as e:
        # No record names the server this start made: nothing but this call knows of it, so it is ended here,
        # by what making it returned. A server that ran before and was kept is not this start's to end, and
        # its record stands as it was.
        if not kept:
            cs.end_started(paths, station, pid, born, sleep=sleep)
            try:
                state.event("start-undone", station, f"pid {pid}: the station's record could not be written", paths=paths)
            except Exception:  # noqa: BLE001 - the crew folder may be what cannot be written
                pass
        if isinstance(e, (OSError, ValueError)):
            raise CrewError(f"could not start {station}: its record could not be written ({e})") from None
        raise
    try:
        cs.start_controller(paths, station, {k: v for k, v in client.env.items() if k not in drop_env}, sleep=sleep)
        if prompt:
            cs.hand(paths, station, prompt, kind="start")
    except CrewError:
        cs.stop(paths, station, sleep=sleep)
        from .codex import _put_back
        _put_back(paths, station, before)
        raise
    how = "joined its session again" if kept else f"pid {pid}"
    state.event("started", station, f"copilot {version}, {how}", paths=paths)
    named = "" if claude_code_name(row.get("model")) else row.get("model")
    print(f"  \u2713 started {station} on {TITLE} {version} ({named or 'its default model'}, "
          f"{row.get('effort') or 'its default effort'})" + (", its server kept" if kept else ""), file=sys.stderr)
