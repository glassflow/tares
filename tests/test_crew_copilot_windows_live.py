"""One station on the real GitHub Copilot CLI on native Windows (TR-1961). Run by the copilot-windows-live job of
.github/workflows/windows-crew.yml, or by hand on Windows:

    set TARES_COPILOT_LIVE_BIN=%APPDATA%\\npm\\copilot.cmd   (npm install -g @github/copilot@1.0.119)
    python tests/test_crew_copilot_windows_live.py

What tests/test_crew_copilot_live.py runs on macOS and Linux, on Windows: the real `copilot` (npm's `copilot.cmd`,
which the crew passes over for the `copilot.exe` it starts), the real `microsoft-copilot-sdk` in the controller, and
the crew's own code between them. The model is the stand-in on 127.0.0.1 (tests/factory/copilot_standin.py) with
`COPILOT_OFFLINE=true`: no GitHub sign-in, no account, nothing spent. A step the stand-in takes is named in the turn's
text (`STEP {...}`); Copilot's shell tool on Windows is `powershell`.

  a. crew up starts the station: the server is copilot.exe itself, the controller attaches, the guard's hook has a
     PowerShell command, and the token file is the person's alone (no entry inherited from the folder)
  b. a read and a file in the station's own folder run without asking; any other command waits for the desk, and
     the person's Approve runs it once
  c. the guard refuses a merge however PowerShell is asked to start gh, and text typed into a running PowerShell
  d. the controller is ended while a request waits: the watch starts one that joins the same conversation on the
     same server, and the person's answer runs the call once
  e. crew down: the turn is interrupted, the controller, the server and what the station started are gone, nothing
     listens on its port, its token is removed and its conversation kept

Skipped (0 passed, 0 failed) anywhere but Windows, and without TARES_COPILOT_LIVE_BIN.
"""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

LIVE = os.environ.get("TARES_COPILOT_LIVE_BIN", "")
if sys.platform != "win32" or not LIVE or not os.path.isfile(LIVE):
    print("skipped: Windows only, with TARES_COPILOT_LIVE_BIN set to the Copilot CLI under test\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcow-"))
KEEP_PATH = os.environ.get("PATH", "")
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_", "CLAUDE", "CODEX", "COPILOT", "GH_", "GITHUB_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
from copilot_standin import StandIn  # noqa: E402

MODEL = StandIn()


def session_extra(mode: str) -> str:
    return json.dumps({"model": "standin", "github": {"capi": {"enabled": False}},
                       "inference": {"default_provider": "byok",
                                     "providers": [{"name": "byok", "type": "openai", "base_url": MODEL.url}]},
                       "permissions": {"mode": mode}})


os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", TARES_COPILOT_WINDOWS="1", COPILOT_BIN=LIVE, PYTHONPATH=str(ROOT),
                  PATH=os.pathsep.join([str(BIN), KEEP_PATH]),   # the crew's own `tares` first
                  COPILOT_OFFLINE="true", COPILOT_PROVIDER_BASE_URL=MODEL.url, COPILOT_MODEL="standin",
                  COPILOT_TELEMETRY_DISABLED="true", TARES_COPILOT_MCP_RETRY="0.5")
# the station's guard is `tares hook copilot-guard`, which PowerShell finds on the station's PATH
(BIN / "tares.cmd").write_text(
    f'@echo off\r\nset "PYTHONPATH={ROOT}"\r\n"{sys.executable}" -c '
    '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" %*\r\n', encoding="utf-8")
_crew_guard.install()

import psutil  # noqa: E402

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_guard, copilot_sdk, lifecycle, state, up, watch  # noqa: E402
from tares.crew import copilot_asks as ca  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-windows-0123456789"
REV = "crew-reviewer"
STARTED: set = set()
KIT = LS.make_kit(SCRATCH)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {str(detail)[:1500]}"), flush=True)


def crew(mode):
    tmp = SCRATCH / "t1"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot"})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                      TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp",
                      TARES_FAKE_COPILOT_SESSION=session_extra(mode))
    return tares, paths


def run(fn, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ), **kw)
    return code, out.getvalue(), err.getvalue()


def row(paths):
    return state.stations_load(paths).get(REV) or {}


def pids(paths):
    server, ctl = cs.info(paths, REV).get("pid"), cs.controller(paths, REV).get("pid")
    STARTED.update(p for p in (server, ctl) if p)
    return server, ctl


def alive(pid):
    try:
        return bool(pid) and psutil.Process(pid).is_running()
    except psutil.Error:
        return False


def until(cond, wait=30.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


def history(paths):
    file = Path(cs.info(paths, REV)["home"]) / "session-state" / cs.session_id(paths, REV) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def kinds(paths):
    return [e["type"] for e in history(paths)]


def tool_ends(paths):
    return [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"]


def states(paths):
    return cs.last_states(cs.journal(paths, REV))


def done(paths, delivery, wait=60.0):
    return until(lambda: states(paths).get(delivery) == "done", wait)


def step_of(tool, **args):
    return "STEP " + json.dumps({"tool": tool, "args": args})


def ps(command):
    return step_of("powershell", command=command, description="a step of the test")


def record(paths):
    return copilot_guard.read_record(copilot_guard.record_file(str(paths.raw), REV))


def said_by(paths):
    return [(r.get("said"), r.get("by")) for r in record(paths) if r.get("request")]


def watch_round(paths):
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


def blocked(paths):
    return until(lambda: cs.turn_state(paths, REV) == "blocked", 60)


def pings(tag):
    """The ping.exe processes whose command line carries `tag` (a count no other process uses)."""
    found = []
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() == "ping.exe" and tag in (p.info["cmdline"] or []):
                found.append(p.pid)
        except psutil.Error:
            continue
    return found


def close():
    for pid in STARTED:
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass
    MODEL.close()


VERSION = (re.search(r"\d+\.\d+\.\d+", cp.copilot_version(cp.copilot_bin(), str(SCRATCH))) or [""])[0]
print(f"Copilot CLI {VERSION}, microsoft-copilot-sdk {copilot_sdk.version()}, {sys.platform} "
      f"{os.environ.get('PROCESSOR_ARCHITECTURE', '')}, Python {sys.version.split()[0]}, Windows {sys.getwindowsversion().build}")
ck("the SDK is the real one: no stand-in is named", copilot_sdk.FAKE_ENV not in os.environ and copilot_sdk.version() != "")
native = cp.copilot_bin()
ck("npm's copilot.cmd is passed over for the copilot.exe it starts", native.lower().endswith("copilot.exe")
   and os.path.isfile(native), native)

# ---------------------------------------------------------------------------------------------
print("a. crew up")
tares, paths = crew("manual")
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "reviewer"])
server, ctl = pids(paths)
ck("crew up starts the station on the real CLI: a server and a controller", code == 0 and alive(server) and alive(ctl)
   and f"started {REV} on GitHub Copilot CLI" in err, err[-1500:])
if not (code == 0 and server and ctl):   # nothing below can run: say what the station's logs say
    for name in ("controller.log", "server.log"):
        log = cs.folder(paths, REV) / name
        print(f"---- {name} ----\n" + (log.read_text(encoding="utf-8", errors="replace")[-4000:] if log.is_file() else "(none)"))
    close()
    print(f"\n{P} passed, {F} failed")
    sys.exit(1)
try:
    image = psutil.Process(server).name().lower()
    parent = psutil.Process(server).parent()
except psutil.Error:
    image, parent = "", None
ck("the server is copilot.exe itself, with no cmd.exe or node above it", image == "copilot.exe"
   and (parent is None or parent.name().lower() not in ("cmd.exe", "node.exe")), (image, parent))
until(lambda: cs.at_rest(paths, REV), 60)
folder = Path(row(paths)["cwd"])
hook = json.loads((cs.folder(paths, REV) / "hooks" / cp.HOOK_FILE).read_text(encoding="utf-8"))
entry = hook["hooks"]["PreToolUse"][0]
ck("the guard's hook has a PowerShell command, the same as its bash one", entry.get("powershell") == entry.get("bash")
   and "copilot-guard" in entry.get("powershell", ""), entry)
acl = subprocess.run(["icacls", str(cs.token_file(paths, REV))], capture_output=True, text=True, errors="replace").stdout
ck("the token file is the person's alone: nothing is inherited, and no group but SYSTEM and Administrators is on it",
   cs.token_file(paths, REV).exists() and "(I)" not in acl and "Everyone" not in acl and "BUILTIN\\Users" not in acl
   and "Authenticated Users" not in acl, acl)

# ---------------------------------------------------------------------------------------------
print("b. what runs, and what waits for the desk")
made = folder / "made-by-the-station.txt"
d = cs.hand(paths, REV, ps("Get-ChildItem") + "\n" + step_of("create", path=str(made), file_text="x\n"))
ck("a read and a file in the station's own folder run without asking", done(paths, d) and made.exists()
   and [e.get("success") for e in tool_ends(paths)[-2:]] == [True, True], (tool_ends(paths)[-2:], said_by(paths)[-2:]))
watch_round(paths)
ck("and nothing went to the desk", tares.world["desk"] == [], tares.world["desk"])


def open_items():
    return [x for x in tares.world["desk"] if x["state"] == "open"]


count = SCRATCH / "count-b.txt"
cmd = f"Add-Content -Path '{count}' -Value ran"
d = cs.hand(paths, REV, ps(cmd))
ck("any other command waits: the station is blocked and nothing ran", blocked(paths) and not count.exists(),
   cs.controller(paths, REV))
waits = ca.waiting(paths, REV)
key = next(iter(waits), "")
ck("the controller says what waits: the exact command", len(waits) == 1 and waits[key]["command"] == cmd, waits)
said = watch_round(paths)
ck("the watch files one desk item, with the station and the exact command", len(open_items()) == 1
   and open_items()[0]["station"] == REV and open_items()[0]["command"] == cmd, (tares.world["desk"], said))
tares.reply(open_items()[0]["label"], "Approve")
watch_round(paths)
ck("the person's Approve runs the call, once, and the turn ends", done(paths, d) and count.exists()
   and count.read_text(encoding="utf-8").split() == ["ran"], states(paths))

# ---------------------------------------------------------------------------------------------
print("c. the guard")
n = len(record(paths))
for how in ("gh pr merge 3 --squash", "& 'C:\\Program Files\\GitHub CLI\\gh.exe' pr merge 3 --squash",
            "gh.exe pr `merge 3 --squash"):
    d = cs.hand(paths, REV, ps(how))
    done(paths, d)
    end = tool_ends(paths)[-1] if tool_ends(paths) else {}
    ck(f"a merge is refused: {how}", end.get("success") is False and "merge" in json.dumps(end).lower(), end)
denied = [r for r in record(paths)[n:] if r.get("said") == "deny"]
ck("each was refused by the guard, and said so in the record", len(denied) >= 3, record(paths)[n:])
d = cs.hand(paths, REV, step_of("write_powershell", shellId="1", input="gh pr merge 3\r\n"))
done(paths, d)
ck("text typed into a running PowerShell is refused", tool_ends(paths)[-1].get("success") is False, tool_ends(paths)[-1])

# ---------------------------------------------------------------------------------------------
print("d. the controller is ended while a request waits")
until(lambda: cs.at_rest(paths, REV), 60)
count = SCRATCH / "count-d.txt"
after = folder / "after.txt"
cmd = f"Add-Content -Path '{count}' -Value ran"
d = cs.hand(paths, REV, ps(cmd) + "\n" + step_of("create", path=str(after), file_text="after\n"))
blocked(paths)
watch_round(paths)
label = open_items()[0]["label"] if open_items() else ""
session = cs.session_id(paths, REV)
psutil.Process(ctl).kill()   # TerminateProcess: no request to leave, as when the machine ends it
ck("the controller is ended while the request waits: nothing runs", until(lambda: not alive(ctl)) and not count.exists(),
   kinds(paths)[-4:])
tares.reply(label, "Approve")
n_desk = len(tares.world["desk"])
said = ""
for _ in range(4):
    said += watch_round(paths)
    if cs.controller_attached(paths, REV):
        break
new_server, new_ctl = pids(paths)
ck("the watch starts a controller that joins the same conversation, on the same server", new_server == server
   and new_ctl != ctl and alive(new_ctl) and cs.session_id(paths, REV) == session, said)
ck("the request is the same one: nothing was filed again", len(tares.world["desk"]) == n_desk, tares.world["desk"][-1:])
ck("the person's answer runs it once, and the rest of its turn goes on",
   until(lambda: count.exists() and after.exists(), 60) and until(lambda: cs.at_rest(paths, REV), 60)
   and count.read_text(encoding="utf-8").split() == ["ran"], (said, kinds(paths)[-8:]))
ck("the turn is recorded as done, and the next delivery runs", states(paths).get(d) == "done"
   and done(paths, cs.hand(paths, REV, ps("Get-Location"))), states(paths))
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("e. crew down")
until(lambda: cs.at_rest(paths, REV))
port = cs.info(paths, REV).get("port")
tag = "4325"   # ping's count: one no other process on the runner uses
going = cs.hand(paths, REV, ps(f"ping -n {tag} 127.0.0.1"))
blocked(paths)   # ping is no read: it waits on the desk, and runs once the person says yes
watch_round(paths)
for item in open_items():
    tares.reply(item["label"], "Approve")
watch_round(paths)
ck("a turn runs a command that starts a program of its own", until(lambda: len(pings(tag)) == 1, 60),
   (pings(tag), tares.world["desk"][-1:], states(paths).get(going)))
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0 and "all stations stopped" in err, err[-600:])
ck("the turn was interrupted and is recorded so", states(paths).get(going) == "interrupted", states(paths).get(going))
ck("the controller and the server are gone", until(lambda: not alive(ctl)) and until(lambda: not alive(server))
   and cs.health(paths, REV) == {"server": False, "controller": False})
ck("and so is the program the station had started", until(lambda: not pings(tag), 20), pings(tag))
ck("nothing listens on the station's port", not cs.listening(port), port)
ck("the station is retired, its token removed, its conversation kept", row(paths).get("status") == "retired"
   and not cs.token_file(paths, REV).exists() and bool(history(paths)), row(paths).get("status"))
tares.__exit__(None, None, None)
close()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
