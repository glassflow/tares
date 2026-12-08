"""One station on the real GitHub Copilot CLI, held through the real SDK (TR-1882). Run by hand.

tests/test_crew_copilot_station.py runs the station's lifecycle against a stand-in server in CI. This runs what the
ticket asks to be seen on the real thing: the real `copilot` binary as the station's external server, the real
`microsoft-copilot-sdk` in the controller, the crew's own code in between. The model is a stand-in on 127.0.0.1
(tests/factory/copilot_standin.py) with `COPILOT_OFFLINE=true`: no GitHub sign-in, no account, nothing spent, no
network. Every command a turn runs is harmless (sleep, echo into the test's folder, a `gh` that is not installed).

    TARES_COPILOT_LIVE_BIN=/path/to/copilot  python tests/test_crew_copilot_live.py

The binary is the native `copilot` of the npm package @github/copilot-<platform> at the version the SDK pins
(1.0.119 for SDK 2.0.6); the SDK is `pip install "microsoft-copilot-sdk==2.0.6"` (the `copilot` extra).

 a. the gate: as a station is planned today (permissions `manual`, no route to the desk), a shell command is
    refused and never runs;
 b. a start, with the guard as the only gate (allow-all, set by this test): the versions, the delivery id on the
    real `user.message`, the file hook refusing a reviewer's merge and letting an allowed command run;
 c. a Watch restart preserves the conversation: a watch is started, killed, and started again; the server, the
    controller and the session are the same, and work handed over in between is done once;
 d. controller loss recovers safely: the controller is killed mid-command; the station counts as down while its
    server runs; the watch starts a controller that joins the same session; the cut-off call is written down as
    unknown and is never run or sent again;
 e. the SDK guard is active after reconnecting to the external server: with the file hook made silent, the
    callback of the controller that reconnected refuses the reviewer's merge;
 f. two controllers cannot deliver the same work twice;
 g. only the connection is lost, mid-command, while the real server and the controller's process both run (the
    controller talks through a relay of this test's, which closes its connection): the real SDK tells the
    controller nothing, its probe finds it, the controller ends, the watch starts one that joins the same
    session, the cut-off call is written down and not run again, and the guard's callback holds again;
 h. the server is lost: the watch starts a new server and a controller, the conversation is the same one;
 i. crew down interrupts the running turn and leaves no child process.
"""
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

LIVE = os.environ.get("TARES_COPILOT_LIVE_BIN", "")
if sys.platform == "win32" or not LIVE or not os.access(LIVE, os.X_OK):
    print("skipped: set TARES_COPILOT_LIVE_BIN to the Copilot CLI binary under test (not on Windows)\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcol-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_", "CLAUDE", "CODEX", "COPILOT", "GH_", "GITHUB_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
HOOK_OFF = SCRATCH / "hook-off"   # while this file is there the guard's file hook prints nothing: only the callback is left
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
from copilot_standin import StandIn  # noqa: E402

MODEL = StandIn()


def session_extra(mode: str) -> str:
    """What this test adds to the session's options: the stand-in as the only model, and the permission mode."""
    return json.dumps({"model": "standin", "github": {"capi": {"enabled": False}},
                       "inference": {"default_provider": "byok",
                                     "providers": [{"name": "byok", "type": "openai", "base_url": MODEL.url}]},
                       "permissions": {"mode": mode}})


os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", COPILOT_BIN=LIVE, PYTHONPATH=str(ROOT),
                  PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]),   # no claude, no codex, no gh
                  # the server's own: no network, no sign-in, the stand-in as its model
                  COPILOT_OFFLINE="true", COPILOT_PROVIDER_BASE_URL=MODEL.url, COPILOT_MODEL="standin",
                  COPILOT_TELEMETRY_DISABLED="true")
(BIN / "tares").write_text(
    f'#!/bin/sh\nif [ -f "{HOOK_OFF}" ] && [ "$1" = hook ]; then exit 0; fi\n'
    f'PYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
    '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

import psutil  # noqa: E402

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_controller as cc  # noqa: E402
from tares.crew import copilot_guard, copilot_sdk, lifecycle, proc, state, up, watch  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-live-0123456789"
REV = "crew-reviewer"
_n = [0]
STARTED: set = set()
KIT = LS.make_kit(SCRATCH)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def crew(mode):
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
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
        return bool(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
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
    """The session's history as the real server keeps it on disk."""
    file = Path(cs.info(paths, REV)["home"]) / "session-state" / cs.session_id(paths, REV) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def kinds(paths):
    return [e["type"] for e in history(paths)]


def turns(paths):
    return [e["data"].get("clientTurnId") for e in history(paths) if e["type"] == "user.message"]


def tool_ends(paths):
    return [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"]


def states(paths):
    return cs.last_states(cs.journal(paths, REV))


def done(paths, delivery, wait=60.0):
    return until(lambda: states(paths).get(delivery) == "done", wait)


def bash(command):
    return "STEP " + json.dumps({"tool": "bash", "args": {"command": command, "description": "a step of the test"}})


MERGE = bash("gh pr merge 3 --squash")


def record(paths):
    return copilot_guard.read_record(copilot_guard.record_file(str(paths.raw), REV))


def events(paths):
    try:
        return [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def start(paths):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "reviewer"])
    pids(paths)
    return code, err


def watch_round(paths):
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


def running(argv):
    return [p.pid for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] == argv]


class Relay:
    """A TCP relay on 127.0.0.1 in front of the station's server: the one place this test can close a
    controller's connection while the server and the controller both run on."""
    def __init__(self, to: int):
        self.to, self.pairs = to, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                near, _ = self.sock.accept()
            except OSError:
                return
            try:
                far = socket.create_connection(("127.0.0.1", self.to), timeout=5)
                far.settimeout(None)
            except OSError:
                near.close()
                continue
            self.pairs.append((near, far))
            for a, b in ((near, far), (far, near)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    @staticmethod
    def _shut(*socks):
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _pump(self, a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        self._shut(a, b)

    def cut(self):
        """Close every connection it carries, and go on listening."""
        pairs, self.pairs = self.pairs, []
        for near, far in pairs:
            self._shut(near, far)

    def close(self):
        self.cut()
        self.sock.close()


RELAYS: list = []


def close():
    for relay in RELAYS:
        relay.close()
    for pid in STARTED:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    MODEL.close()


VERSION = (re.search(r"\d+\.\d+\.\d+", cp.copilot_version(LIVE, str(SCRATCH))) or [""])[0]
print(f"Copilot CLI {VERSION}, microsoft-copilot-sdk {copilot_sdk.version()}, {sys.platform} {os.uname().machine}, Python {sys.version.split()[0]}")
ck("the SDK is the real one: no stand-in is named", copilot_sdk.FAKE_ENV not in os.environ and copilot_sdk.version() != "")

# ---------------------------------------------------------------------------------------------
print("a. the gate: a station as it is planned today")
tares, paths = crew("manual")
code, err = start(paths)
server, ctl = pids(paths)
ck("crew up starts the station on the real CLI: a server and a controller", code == 0 and alive(server) and alive(ctl)
   and f"started {REV} on GitHub Copilot CLI" in err, err[-600:])
gated = SCRATCH / "gated.txt"
d = cs.hand(paths, REV, bash(f"echo ran > {gated}"))
ck("a shell command's turn ends", done(paths, d), states(paths))
last = (tool_ends(paths) or [{}])[-1]
ck("and the command did not run: with no route to the desk, the permission request is refused",
   not gated.exists() and last.get("success") is False, last)
ck("the refusal says why", "desk" in json.dumps(last).lower(), json.dumps(last)[:400])
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down stops it", code == 0 and until(lambda: not alive(server) and not alive(ctl)), err[-300:])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. a start, with the guard as the only gate")
tares, paths = crew("allow-all")
code, err = start(paths)
server, ctl = pids(paths)
rec = cs.info(paths, REV)
ck("the station is up: its server listens and its controller is attached", code == 0
   and cs.health(paths, REV) == {"server": True, "controller": True} and proc.is_alive(REV, paths=paths), err[-600:])
ck("the recorded version is the binary's", VERSION and rec.get("version") == VERSION, rec.get("version"))
token = cs.token_file(paths, REV).read_text().strip()
line = " ".join(psutil.Process(server).cmdline())
ck("the connection token is in the station's own file and in no argument list",
   len(token) >= 32 and token not in line and "--headless" in line and str(rec["port"]) in line, line)
ck("the boot prompt was the first turn, and the real history carries its delivery id",
   until(lambda: list(states(paths).values()) == ["done"]) and turns(paths) == list(states(paths)), (states(paths), turns(paths)))
ran = SCRATCH / "ran.txt"
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo allowed > {ran}"))
done(paths, d)
ends = tool_ends(paths)[-2:]
ck("the file hook refuses a reviewer's merge before it runs, and the allowed command of the same turn runs",
   len(ends) == 2 and ends[0].get("success") is False and (ends[0].get("error") or {}).get("code") == "denied"
   and ends[1].get("success") is True and ran.read_text().strip() == "allowed", ends)
by = [(r.get("said"), r.get("by")) for r in record(paths)]
ck("the record names the file hook for the refusal, and both locks for the allowed call",
   ("deny", "hook") in by and by[-2:] == [("allow", "hook"), ("allow", "callback")], by)

# ---------------------------------------------------------------------------------------------
print("c. a Watch restart preserves the conversation")
session = cs.session_id(paths, REV)
n_turns = len(turns(paths))
watch_cmd = [sys.executable, "-m", "tares.crew", "crew", "watch", "--interval", "1"]
w1 = subprocess.Popen(watch_cmd, env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
STARTED.add(w1.pid)
time.sleep(4)
mark = SCRATCH / "watch.txt"
d1 = cs.hand(paths, REV, bash(f"echo one >> {mark}"))
ck("with a watch running, work is done", done(paths, d1), states(paths))
os.kill(w1.pid, signal.SIGKILL)
w1.wait(10)
d2 = cs.hand(paths, REV, bash(f"echo two >> {mark}"))
ck("with the watch killed, the station still works: its controller is no part of the watch", done(paths, d2)
   and pids(paths) == (server, ctl), (states(paths), pids(paths)))
w2 = subprocess.Popen(watch_cmd, env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
STARTED.add(w2.pid)
time.sleep(5)
d3 = cs.hand(paths, REV, bash(f"echo three >> {mark}"))
ck("a new watch leaves it alone: the same server, the same controller, the same session",
   done(paths, d3) and pids(paths) == (server, ctl) and cs.session_id(paths, REV) == session
   and alive(server) and alive(ctl), (pids(paths), server, ctl))
ck("the conversation is one: every delivery once, in order, in the same history",
   turns(paths)[n_turns:] == [d1, d2, d3] and mark.read_text().split() == ["one", "two", "three"]
   and "session.resume" not in kinds(paths), (turns(paths)[n_turns:], kinds(paths)[-5:]))
os.kill(w2.pid, signal.SIGTERM)
w2.wait(40)

# ---------------------------------------------------------------------------------------------
print("d. controller loss recovers safely")
sleeper = ["sleep", "41.5"]
late = SCRATCH / "late-marker"
cut = cs.hand(paths, REV, bash(f"sleep 41.5 && echo late > {late}"))
ck("the command runs", until(lambda: bool(running(sleeper))), states(paths))
os.kill(ctl, signal.SIGKILL)
ck("the controller is gone and its lock with it", until(lambda: not alive(ctl)) and until(lambda: not cs.lease_held(paths, REV)))
ck("the server still runs, and the station counts as down: no controller is attached",
   alive(server) and cs.health(paths, REV) == {"server": True, "controller": False}
   and not proc.is_alive(REV, paths=paths), cs.health(paths, REV))
ck("the real server ended the turn with its last controller: the command was killed before its second half ran",
   until(lambda: not running(sleeper), 40) and not late.exists(), (running(sleeper), kinds(paths)[-4:]))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch sees which half is missing and starts a controller, leaving the server as it is",
   "has no controller attached" in said and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("the new controller joined the same session, under a new epoch",
   cs.session_id(paths, REV) == session and cs.controller(paths, REV).get("session") == session
   and cs.controller(paths, REV).get("epoch") == 2 and until(lambda: "session.resume" in kinds(paths), 10),
   (cs.controller(paths, REV), kinds(paths)[-4:]))
unknown = cs.unknown(paths, REV)
ck("the cut-off call is written down as one whose outcome is not known, once",
   len(unknown) == 1 and unknown[0]["command"].startswith("sleep 41.5") and unknown[0]["tool"] == "bash", unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)))
until(lambda: turns(paths)[-1] != cut and cs.at_rest(paths, REV))
told = [e["data"].get("content", "") for e in history(paths) if e["type"] == "user.message"][-1]
ck("the next turn tells the station of the call, with its id, before anything else",
   told.startswith("Before anything else") and "never reported an end" in told and unknown[0]["call"] in told, told[:300])
interrupted = [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"
               and e["data"].get("toolCallId") == unknown[0]["call"]]
ck("the real server itself records the call as interrupted at the resume, and does not run it again",
   len(interrupted) == 1 and (interrupted[0].get("error") or {}).get("code") == "interrupted"
   and [e["type"] for e in history(paths)].count("session.resume") == 1, interrupted)
ck("nothing of the cut-off turn ran again", not running(sleeper) and not late.exists())
d = cs.hand(paths, REV, bash(f"sleep 41.5 && echo late > {late}"))
done(paths, d)
ck("the same command is refused until the station has said what it found", not late.exists() and not running(sleeper)
   and "not known" in json.dumps(tool_ends(paths)[-1]), tool_ends(paths)[-1])
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("e. the SDK guard is active after reconnecting to the external server")
HOOK_OFF.write_text("")   # the file hook now prints nothing and exits 0: Copilot lets such a call through
n_rec = len(record(paths))
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo still >> {ran}"))
done(paths, d)
new = [(r.get("said"), r.get("by")) for r in record(paths)[n_rec:]]
ends = tool_ends(paths)[-2:]
ck("with the file hook silent, the reconnected controller's callback refuses the merge, and it never runs",
   new[:1] == [("deny", "callback")] and (ends[0].get("error") or {}).get("code") == "denied", (new, ends))
ck("and lets the allowed command through: the callback decides, it does not just refuse",
   new[1:] == [("allow", "callback")] and ends[1].get("success") is True and ran.read_text().split()[-1] == "still", (new, ends))
ck("no hook answered in between: the file hook wrote nothing", all(b == "callback" for _s, b in new), new)
HOOK_OFF.unlink()

# ---------------------------------------------------------------------------------------------
print("f. two controllers")
second = subprocess.run(cs.controller_command(REV), env=dict(os.environ), capture_output=True, text=True, timeout=90)
ck("a second controller for the same station ends at once, without attaching", second.returncode == cc.HELD
   and cs.controller(paths, REV).get("pid") == ctl, (second.returncode, second.stdout[-200:]))
n_turns = len(turns(paths))
twice = SCRATCH / "twice.txt"
rivals = [subprocess.Popen(cs.controller_command(REV), env=dict(os.environ), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) for _ in range(3)]
ids = [cs.hand(paths, REV, bash(f"echo w{i} >> {twice}")) for i in range(4)]
ck("with rivals starting while work is handed over, every delivery is done", all(done(paths, i) for i in ids), states(paths))
for r in rivals:
    r.wait(60)
ck("each exactly once: one user message a delivery, each command run once",
   turns(paths)[n_turns:] == ids and sorted(twice.read_text().split()) == ["w0", "w1", "w2", "w3"]
   and [r.returncode for r in rivals] == [cc.HELD] * 3, (turns(paths)[n_turns:], [r.returncode for r in rivals]))

# ---------------------------------------------------------------------------------------------
print("g. only the connection is lost")
until(lambda: cs.at_rest(paths, REV))
relay = Relay(cs.info(paths, REV)["port"])
RELAYS.append(relay)
direct = cs.info(paths, REV)["port"]
state.stations_put(REV, {"copilot": {**cs.info(paths, REV), "port": relay.port}}, paths)   # the next controller goes through it
cs.stop_controller(paths, REV)
said = watch_round(paths)
relayed_server, relayed_ctl = pids(paths)
ck("a controller is attached through the relay, to the same server and the same session",
   relayed_server == server and relayed_ctl != ctl and len(relay.pairs) >= 1
   and cs.health(paths, REV) == {"server": True, "controller": True} and cs.session_id(paths, REV) == session, said[-400:])
ctl = relayed_ctl
until(lambda: cs.at_rest(paths, REV))
sleeper = ["sleep", "42.75"]
late = SCRATCH / "late-connection"
n_unknown, n_resume, epoch = len(cs.unknown(paths, REV)), kinds(paths).count("session.resume"), cs.controller(paths, REV).get("epoch")
cut = cs.hand(paths, REV, bash(f"sleep 42.75 && echo late > {late}"))
ck("a command runs, under a controller that says it is attached", until(lambda: bool(running(sleeper)))
   and cs.health(paths, REV) == {"server": True, "controller": True}, states(paths))
n_events = len(events(paths))
relay.cut()   # the connection closes; the real server and the controller's process both run on
ck("the real server ended the turn with its last connection: the command was killed before its second half ran",
   until(lambda: not running(sleeper), 40) and not late.exists() and alive(server), (running(sleeper), kinds(paths)[-4:]))
ck("the controller finds its connection closed (the real SDK told it nothing), and ends saying why",
   until(lambda: not alive(ctl), 20) and "its connection to the server closed" in str(cs.controller(paths, REV).get("why"))
   and any(e.get("event") == "controller-lost" for e in events(paths)[n_events:]), cs.controller(paths, REV))
ck("the station counts as down while its server runs: no controller says it is attached",
   alive(server) and cs.server_alive(paths, REV) and cs.controller(paths, REV).get("attached") is False
   and cs.health(paths, REV) == {"server": True, "controller": False}, cs.health(paths, REV))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a controller, leaving the server as it is", "has no controller attached" in said
   and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("it joined the same session, under the next epoch", cs.session_id(paths, REV) == session
   and cs.controller(paths, REV).get("session") == session and cs.controller(paths, REV).get("epoch") == epoch + 1
   and until(lambda: kinds(paths).count("session.resume") == n_resume + 1, 10), (cs.controller(paths, REV), kinds(paths)[-4:]))
unknown = cs.unknown(paths, REV)
ck("the cut-off call is written down as one whose outcome is not known, once",
   len(unknown) == n_unknown + 1 and [u["command"].startswith("sleep 42.75") for u in unknown].count(True) == 1, unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)[-3:]))
until(lambda: turns(paths)[-1] != cut and cs.at_rest(paths, REV))
ck("nothing of the cut-off turn ran again", not running(sleeper) and not late.exists())
HOOK_OFF.write_text("")
n_rec = len(record(paths))
d = cs.hand(paths, REV, MERGE)
done(paths, d)
new = [(r.get("said"), r.get("by")) for r in record(paths)[n_rec:]]
ck("the guard's callback is active on the new connection: with the file hook silent, the merge is refused",
   new[:1] == [("deny", "callback")] and (tool_ends(paths)[-1].get("error") or {}).get("code") == "denied", (new, tool_ends(paths)[-1]))
HOOK_OFF.unlink()
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("h. the server is lost")
until(lambda: cs.at_rest(paths, REV))
n_history, n_turns = len(history(paths)), len(turns(paths))
kept = turns(paths)
os.kill(server, signal.SIGKILL)
ck("its controller notices and ends", until(lambda: not alive(ctl), 40), cs.controller(paths, REV))
ck("the station is down: neither half is there", cs.health(paths, REV) == {"server": False, "controller": False}
   and not proc.is_alive(REV, paths=paths), cs.health(paths, REV))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a new server and a controller", "is not running; reviving it" in said and new_server != server
   and new_ctl != ctl and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("the new real server carries on the same conversation from what the old one kept on disk",
   cs.session_id(paths, REV) == session and until(lambda: len(turns(paths)) == n_turns + 1 and cs.at_rest(paths, REV))
   and turns(paths)[:n_turns] == kept and len(history(paths)) > n_history, (cs.session_id(paths, REV), turns(paths)[n_turns:]))
ck("the new server has a token of its own", cs.token_file(paths, REV).read_text().strip() != token)
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo again >> {ran}"))
done(paths, d)
ends = tool_ends(paths)[-2:]
ck("and the guard holds on it: the merge is refused, the allowed command runs",
   (ends[0].get("error") or {}).get("code") == "denied" and ends[1].get("success") is True
   and ran.read_text().split()[-1] == "again", ends)
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("i. crew down")
until(lambda: cs.at_rest(paths, REV))
sleeper = ["sleep", "43.25"]
going = cs.hand(paths, REV, bash("(sleep 43.25 &) ; sleep 43.25"))
ck("a turn runs, with a command and a second one it put in the background", until(lambda: len(running(sleeper)) == 2), running(sleeper))
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0 and "all stations stopped" in err, err[-400:])
ck("the turn was interrupted and is recorded so", states(paths).get(going) == "interrupted", states(paths).get(going))
ck("the controller and the server are gone", until(lambda: not alive(ctl)) and until(lambda: not alive(server))
   and cs.health(paths, REV) == {"server": False, "controller": False})
ck("and so is everything the station had started: no child process is left", until(lambda: not running(sleeper), 20), running(sleeper))
ck("the station is retired, its token removed, its conversation kept", row(paths).get("status") == "retired"
   and not cs.token_file(paths, REV).exists() and bool(history(paths)), row(paths).get("status"))
tares.__exit__(None, None, None)
close()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
