"""One station on GitHub Copilot CLI: its server, its controller, and the watch that keeps both (TR-1882).

Everything runs against tests/factory/fake_copilot.py (the server) and tests/factory/fake_copilot_sdk.py (what
the controller talks through): real processes of this test's own, in a throwaway crew home. The same checks
against the real Copilot CLI and SDK are tests/test_crew_copilot_live.py, run by hand. The session's permission
mode is set to allow-all here, so the guard is the only gate: what a station must ask the person for, and how
the answer reaches it, is tests/test_crew_copilot_asks.py (TR-1884).

 a. a start: `crew up` starts one server and one controller for the station, records both, hands the boot
    prompt as the first turn; the token is in no argument list; what stops a start stops it before a file;
 b. turns are one at a time and in order; status says working, then done;
 c. the guard, two locks: the file hook refuses a reviewer's merge, an allowed command runs, and with the hook
    file gone the controller's callback still refuses;
 d. a watch round leaves a healthy station alone, and the controller is no child of whoever started it;
 e. the controller is lost mid-command: the station counts as down while its server runs, the watch starts a
    controller that joins the same session, the cut-off call is written down and never sent or run again, the
    guard's callback is active again (asked specifically, with the file hook gone), and the station is told;
 f. two controllers: a second one for the same station ends at once, a delivery is taken by one only, and a
    controller that lost the station delivers nothing;
 g. the server is lost: the watch starts a new one, and the conversation is the same one;
 h. only the connection is lost, mid-command, while the server and the controller's process both run: the
    controller finds it (nothing tells it: the SDK drops a closed connection's session without an event), stops
    saying it is attached and ends; the watch starts one that joins the same session, and the cut-off call is
    written down and not run again. A server that leaves a probe or two unanswered is not taken for lost;
 i. restart hands a prompt to a resting station without stopping it; --fresh starts a new conversation;
 j. crew down ends the running turn, the controller, the server and what the station had started.

Run: python tests/test_crew_copilot_station.py
"""
import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: no station starts on GitHub Copilot CLI there\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcop-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "FAKE_COPILOT",
                                                  "CLAUDE", "CODEX", "COPILOT"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", TARES_FAKE_COPILOT_SDK=str(HERE / "factory" / "fake_copilot_sdk.py"),
                  TARES_FAKE_COPILOT_SESSION=json.dumps({"permissions": {"mode": "allow-all"}}),
                  PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))   # no claude, no codex
COPILOT = BIN / "copilot"
COPILOT_TEXT = f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n'
COPILOT.write_text(COPILOT_TEXT)
COPILOT.chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_controller as cc  # noqa: E402
from tares.crew import copilot_guard, copilot_sdk, lifecycle, proc, state, up, watch, watch_revive  # noqa: E402
from tares.crew import codex_station  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-station-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
_n = [0]
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)
MERGE = 'STEP {"tool": "bash", "args": {"command": "gh pr merge 3 --squash"}}'


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def crew(world=None):
    """A fresh crew home with no station, and a fake Tares whose runtime slot holds Copilot: (tares, paths)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot", **(world or {})})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                      TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp")
    return tares, paths


def run(fn, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ), **kw)
    return code, out.getvalue(), err.getvalue()


def row(paths, station=REV):
    return state.stations_load(paths).get(station) or {}


def pids(paths, station=REV):
    """(server pid, controller pid), remembered so the close can end them."""
    server, ctl = cs.info(paths, station).get("pid"), cs.controller(paths, station).get("pid")
    STARTED.update(p for p in (server, ctl) if p)
    return server, ctl


def alive(pid):
    try:
        return bool(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def until(cond, wait=20.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def history(paths, station=REV):
    """The session's history as the server keeps it on disk."""
    file = Path(cs.info(paths, station)["home"]) / "session-state" / cs.session_id(paths, station) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def kinds(paths, station=REV):
    return [e["type"] for e in history(paths, station)]


def turns(paths, station=REV):
    """The delivery ids of the user messages in the history, in order."""
    return [e["data"].get("clientTurnId") for e in history(paths, station) if e["type"] == "user.message"]


def states(paths, station=REV):
    return cs.last_states(cs.journal(paths, station))


def done(paths, delivery, station=REV):
    return until(lambda: states(paths, station).get(delivery) == "done")


def bash(command):
    return "STEP " + json.dumps({"tool": "bash", "args": {"command": command}})


def record(paths, station=REV):
    return copilot_guard.read_record(copilot_guard.record_file(str(paths.raw), station))


def events(paths):
    try:
        return [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def start(paths, station="reviewer"):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", station])
    pids(paths)
    return code, err


def watch_round(paths):
    """One round of the watch's steps for this crew, as the watch runs them; what it said."""
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


# ---------------------------------------------------------------------------------------------
print("a. a start")
tares, paths = crew()
real_installed = copilot_sdk.installed
copilot_sdk.installed = lambda env=None: False
code, err = start(paths)
ck("without the SDK a controller talks through, the start is refused and says what to install",
   code == 1 and "microsoft-copilot-sdk" in err and "pip install" in err and not row(paths)
   and not cs.folder(paths, REV).exists(), err[-300:])
copilot_sdk.installed = real_installed
COPILOT.unlink()
code, err = start(paths)
ck("with no copilot on PATH it says so, and no station file is written", code == 1 and "copilot not found on PATH" in err
   and not row(paths) and not cs.folder(paths, REV).exists(), err[-300:])
COPILOT.write_text(COPILOT_TEXT)
COPILOT.chmod(0o755)
os.environ["FAKE_COPILOT_VERSION"] = "1.0.100"
code, err = start(paths)
ck("a Copilot CLI older than the one the contract was measured on is refused, and nothing runs", code == 1
   and "1.0.100 is older than 1.0.119" in err and not row(paths), err[-300:])
del os.environ["FAKE_COPILOT_VERSION"]

made = []
real_server, real_put = cp._start_server, state.stations_put


def spawning(*args, **kw):
    got = real_server(*args, **kw)
    made.append(got)
    STARTED.add(got[0])
    return got


def no_record(station, values, paths_=None):
    """The write of a station's server (its pid and port) fails; every other write goes through."""
    if isinstance(values.get("copilot"), dict) and "pid" in values["copilot"]:
        raise OSError(28, "No space left on device")
    return real_put(station, values, paths_)


cp._start_server, state.stations_put = spawning, no_record
try:
    code, err = start(paths)
finally:
    state.stations_put = real_put
ck("a start whose record cannot be written right after its server was made is refused, and says why",
   code == 1 and made and f"could not start {REV}: its record could not be written" in err, (code, err[-300:]))
# `made` ends with the station's server; a check of the account before it may have made one of its own, and ended it
ck("the server it made is ended, by what making it returned: no record ever named it",
   bool(made) and until(lambda: not any(alive(m[0]) for m in made)) and not cs.listening(made[-1][2]), made)
ck("nothing of the start is left: no row, no token, no controller, no program of the station",
   not row(paths) and not cs.token_file(paths, REV).exists() and not cs.lease_held(paths, REV)
   and not cs.controller(paths, REV) and cs.leftovers(paths, REV) == []
   and any(e.get("event") == "start-undone" and e.get("station") == REV for e in events(paths)),
   (row(paths), [e.get("event") for e in events(paths)][-3:]))
other = subprocess.Popen(["sleep", "47.5"], start_new_session=True)
STARTED.add(other.pid)
ck("only that process is ended, and only while it is still that process: one with the same id and another "
   "start time is left alone",
   cs.end_started(paths, REV, other.pid, psutil.Process(other.pid).create_time() - 3600) is False and alive(other.pid)
   and cs.end_started(paths, REV, other.pid, psutil.Process(other.pid).create_time()) is True
   and until(lambda: other.poll() is not None), other.poll())
cp._start_server = real_server

code, err = start(paths)
server, ctl = pids(paths)
rec = cs.info(paths, REV)
ck("crew up starts the station: one server and one controller, both running", code == 0 and alive(server)
   and alive(ctl) and server != ctl and f"started {REV} on GitHub Copilot CLI 1.0.119" in err, err[-500:])
ck("what it says to do next gives the crew a project with `spec`, which opens the person's own Copilot (TR-1888)",
   'Give it a project     tares factory spec "what to build"   (in the project\'s repo)' in err
   and "not with" not in err and "Answer its questions  tares factory desk" in err, err[-500:])
ck("the station is recorded on Copilot, with its server's pid, port and version and its session",
   row(paths).get("runtime") == "github_copilot" and row(paths).get("status") == "active" and rec.get("version") == "1.0.119"
   and isinstance(rec.get("port"), int) and rec.get("session") and row(paths).get("sessionId") == rec["session"], rec)
ck("and so is the crew", json.loads(paths.crew_cfg.read_text()).get("runtime") == "github_copilot")
ck("it is up: its server listens and its controller is attached", cs.health(paths, REV) == {"server": True, "controller": True}
   and proc.is_alive(REV, paths=paths) and cs.lease_held(paths, REV), cs.health(paths, REV))
token = cs.token_file(paths, REV).read_text().strip()
line = " ".join(psutil.Process(server).cmdline())
ck("the connection token is in a file of the station's only it can read, and in no argument list or settings file",
   len(token) >= 32 and (cs.token_file(paths, REV).stat().st_mode & 0o777) == 0o600 and token not in line
   and token not in paths.station_file(REV, "settings.json").read_text() and str(rec["port"]) in line, line)
ck("the server runs in a session of its own, as the controller does: neither ends with the command that started them",
   os.getsid(server) != os.getsid(0) and os.getsid(ctl) != os.getsid(0) and os.getsid(ctl) != os.getsid(server))
hook = json.loads((cs.folder(paths, REV) / "hooks" / cp.HOOK_FILE).read_text())
ck("the guard's file hook is in the station's own hooks folder, under Claude Code's event name",
   hook["hooks"]["PreToolUse"][0]["bash"].startswith("tares hook copilot-guard --plugin-root ")
   and hook["hooks"]["PreToolUse"][0]["timeoutSec"] == 30, hook)
ck("the boot prompt was the station's first turn, and the session went idle after it",
   until(lambda: list(states(paths).values()) == ["done"]) and kinds(paths)[:2] == ["session.start", "user.message"]
   and kinds(paths)[-1] == "session.idle", (states(paths), kinds(paths)))
ck("the controller says what it holds: the session, the server, its epoch", cs.controller(paths, REV).get("session") == rec["session"]
   and cs.controller(paths, REV).get("server") == server and cs.controller(paths, REV).get("epoch") == 1,
   cs.controller(paths, REV))
code, err = start(paths)
ck("a second crew up leaves the running station alone", code == 0 and f"{REV} is already running" in err
   and pids(paths) == (server, ctl), err[-300:])

# ---------------------------------------------------------------------------------------------
print("b. turns, one at a time")
mark = SCRATCH / "order.txt"
first = cs.hand(paths, REV, bash(f"sleep 1; echo one >> {mark}"))
second = cs.hand(paths, REV, bash(f"echo two >> {mark}"))
ck("while work waits or runs, the station is working", until(lambda: cs.turn_state(paths, REV) == "working", 5)
   and not proc.at_rest(REV, paths=paths), cs.turn_state(paths, REV))
ck("both deliveries are done, in the order they were handed over", done(paths, first) and done(paths, second)
   and mark.read_text().split() == ["one", "two"] and turns(paths)[-2:] == [first, second], (states(paths), turns(paths)))
tail = [k for k in kinds(paths) if k in ("user.message", "session.idle")]
ck("the second turn was sent only after the first had ended", tail[-4:] == ["user.message", "session.idle", "user.message", "session.idle"], tail)
ck("then it is at rest", until(lambda: cs.turn_state(paths, REV) == "done", 5) and proc.at_rest(REV, paths=paths)
   and proc.between_turns(REV, paths=paths) and proc.station_updated(REV, paths) is not None)
# between the claim of a delivery (its file leaves the inbox) and the send, the controller has said it runs:
# whoever asks in that moment whether the station is between turns is not told yes
looked_at_rest = []


def no_turn_no_work():
    """What `turn_state` reads to say a station that is up is between turns, in its order: the inbox, then the
    controller's word (asked here without its look at the server's port, which this loop would ask thousands
    of times)."""
    return not cs.pending(paths, REV) and cs.controller(paths, REV).get("turn") != "running"


for i in range(10):
    d = cs.hand(paths, REV, bash("true"))
    end_at = time.monotonic() + 20
    while states(paths).get(d) != "done" and time.monotonic() < end_at:
        # at rest is read first: a delivery that is done is so in the journal before the controller says idle
        if no_turn_no_work() and states(paths).get(d) != "done":
            looked_at_rest.append((i, states(paths).get(d)))
            break
    done(paths, d)
    until(lambda: cs.turn_state(paths, REV) == "done", 5)
ck("from its hand-over to its end, a delivery never leaves the station looking at rest", not looked_at_rest, looked_at_rest)

# ---------------------------------------------------------------------------------------------
print("c. the guard, two locks")
ran = SCRATCH / "ran.txt"
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo allowed > {ran}"))
done(paths, d)
ends = [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"][-2:]
ck("a reviewer's merge is refused before it runs, and the turn goes on to an allowed command, which runs",
   (ends[0].get("error") or {}).get("code") == "denied" and ends[1].get("success") is True and ran.read_text().strip() == "allowed", ends)
by = [(r.get("said"), r.get("by")) for r in record(paths)][-3:]
ck("the record says the file hook refused it, and that both locks let the allowed one through",
   by == [("deny", "hook"), ("allow", "hook"), ("allow", "callback")], by)
(cs.folder(paths, REV) / "hooks" / cp.HOOK_FILE).unlink()
d = cs.hand(paths, REV, MERGE)
done(paths, d)
last = [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"][-1]
ck("with the hook file gone, the controller's callback refuses the same call",
   (last.get("error") or {}).get("code") == "denied" and [(r.get("said"), r.get("by")) for r in record(paths)][-1] == ("deny", "callback"),
   (last, record(paths)[-1]))
ck("the refusal is in the crew's events, as a Claude Code station's is",
   any(e.get("event") == "guard-deny" and e.get("station") == REV for e in events(paths)), [e.get("event") for e in events(paths)][-5:])

# ---------------------------------------------------------------------------------------------
print("d. a watch round on a healthy station")
before = pids(paths)
said = watch_round(paths)
ck("the watch leaves it alone: the same server, the same controller, the same session",
   pids(paths) == before and "reviving" not in said and cs.session_id(paths, REV) == rec["session"], said)
ck("for a Copilot crew the round runs the steps that know it, and no other", watch.COPILOT_STEPS == ("revive", "copilot", "idle_wake", "pace", "docker", "strays")
   and watch._on_copilot(paths))

# ---------------------------------------------------------------------------------------------
print("e. the controller is lost mid-command")
sleeper = "sleep 41.5"
marker = SCRATCH / "late-marker"
cut = cs.hand(paths, REV, bash(f"{sleeper} && echo late > {marker}") + "\n" + bash(f"echo after >> {marker}"))


def sleepers():
    """The `sleep` processes of the case at hand (the shell that runs one names it too, and is not counted)."""
    return [p.pid for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] == sleeper.split()]


ck("the command runs", until(lambda: bool(sleepers())), states(paths))
os.kill(ctl, signal.SIGKILL)
ck("the controller is gone and its lock with it", until(lambda: not alive(ctl)) and until(lambda: not cs.lease_held(paths, REV)))
ck("the server still runs, and the station counts as down: no controller is attached",
   alive(server) and cs.health(paths, REV) == {"server": True, "controller": False}
   and not proc.is_alive(REV, paths=paths) and cs.turn_state(paths, REV) == "down", cs.health(paths, REV))
ck("the session ended with its last controller: the command was killed and the rest of the turn did not run",
   until(lambda: not sleepers()) and until(lambda: kinds(paths)[-1] == "session.shutdown") and not marker.exists(),
   (sleepers(), kinds(paths)[-3:]))
kept_rec, kept_token = cs.info(paths, REV), cs.token_file(paths, REV).read_text()
made.clear()
cp._start_server, state.stations_put = spawning, no_record
try:
    said = watch_round(paths)
finally:
    cp._start_server, state.stations_put = real_server, real_put
ck("a start that would keep the server and cannot write the record leaves that server as it is: it is not this "
   "start's to end, no other is made, and its record and its token stand",
   "its record could not be written" in said and not made and alive(server) and cs.server_alive(paths, REV)
   and cs.info(paths, REV) == kept_rec and cs.token_file(paths, REV).read_text() == kept_token
   and not cs.lease_held(paths, REV), said[-400:])
n_events = len(events(paths))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch sees which half is missing and starts a controller, leaving the server as it is",
   "has no controller attached" in said and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said)
ck("the new controller joined the same session, under a new epoch", cs.session_id(paths, REV) == rec["session"]
   and cs.controller(paths, REV).get("session") == rec["session"] and cs.controller(paths, REV).get("epoch") == 2
   and "session.resume" in kinds(paths), cs.controller(paths, REV))
unknown = cs.unknown(paths, REV)
ck("the call that was cut off is written down as one whose outcome is not known, once",
   len(unknown) == 1 and unknown[0]["command"].startswith(sleeper) and unknown[0]["tool"] == "bash"
   and [e.get("event") for e in events(paths)[n_events:]].count("outcome-unknown") == 1, unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)))
ck("the revive's prompt was the next turn, and it tells the station of the call before anything else",
   until(lambda: kinds(paths)[-1] == "session.idle") and "these calls of it were started and never reported an end"
   in history(paths)[[i for i, e in enumerate(history(paths)) if e["type"] == "user.message"][-1]]["data"]["content"]
   and unknown[0]["call"] in [e for e in history(paths) if e["type"] == "user.message"][-1]["data"]["content"])
ck("nothing of the cut-off turn ran again: no command of it, no marker", not sleepers() and not marker.exists())
hook_file = cs.folder(paths, REV) / "hooks" / cp.HOOK_FILE
ck("the start that brought the controller back wrote the guard's hook file again", hook_file.is_file())
hook_file.unlink()   # so that only the callback of the controller that reconnected stands between the call and its run
d = cs.hand(paths, REV, MERGE)
done(paths, d)
last_record = record(paths)[-1]
ck("the guard's callback is active after the reconnect: with no file hook, the new controller refuses the merge",
   (last_record.get("said"), last_record.get("by")) == ("deny", "callback")
   and ([e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"][-1].get("error") or {}).get("code") == "denied",
   last_record)
d = cs.hand(paths, REV, bash(f"{sleeper} && echo late > {marker}"))
done(paths, d)
ck("the same command is refused until the station has said what it found", not marker.exists() and not sleepers()
   and "what it did is not known" in ([e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"][-1].get("error") or {}).get("message", ""))
code, out, err = run(codex_station.cmd_outcome, ["outcome", "--station", REV])
ck("`tares factory outcome` lists it", code == 0 and unknown[0]["call"] in out, (out, err))
code, out, err = run(codex_station.cmd_outcome, ["outcome", "--station", REV, unknown[0]["call"], "not-done", "no marker file, nothing pushed"])
ck("and takes the station's account of it", code == 0 and not cs.unknown(paths, REV)
   and any(e.get("event") == "outcome-reconciled" for e in events(paths)), (out, err))
ck("a later look at the history does not bring a settled call back", cs.note_unknown(paths, REV, cs.unknown_from(history(paths))) == [])
d = cs.hand(paths, REV, bash(f"echo plain >> {mark}"))
ck("the station works on", done(paths, d) and mark.read_text().split()[-1] == "plain")
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("f. two controllers")
second_ctl = subprocess.run(cs.controller_command(REV), env=dict(os.environ), capture_output=True, text=True, timeout=60)
ck("a second controller for the same station ends at once, without attaching", second_ctl.returncode == cc.HELD
   and "another controller holds" in second_ctl.stdout and cs.controller(paths, REV).get("pid") == ctl
   and cs.controller(paths, REV).get("epoch") == 2, (second_ctl.returncode, second_ctl.stdout[-200:]))
n_turns = len(turns(paths))
rivals = [subprocess.Popen(cs.controller_command(REV), env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(3)]
ids = [cs.hand(paths, REV, bash(f"echo w{i} >> {SCRATCH / 'twice.txt'}")) for i in range(4)]
ck("with rivals starting while work is handed over, every delivery is done", all(done(paths, i) for i in ids), states(paths))
for r in rivals:
    r.wait(30)
ck("each exactly once: one user message a delivery, each command run once",
   turns(paths)[n_turns:] == ids and sorted((SCRATCH / "twice.txt").read_text().split()) == ["w0", "w1", "w2", "w3"]
   and [r.returncode for r in rivals] == [cc.HELD] * 3, (turns(paths)[n_turns:], [r.returncode for r in rivals]))
probe = SCRATCH / "t-take"
probe_paths = CrewPaths.at(probe)
(probe / "stations").mkdir(parents=True)
cs.folder(probe_paths, "x-builder").mkdir()
one = cs.hand(probe_paths, "x-builder", "work")
file = cs.pending(probe_paths, "x-builder")[0]
ck("a delivery is one file, and only the first to take it gets it",
   (cs.take(probe_paths, "x-builder", file) or {}).get("id") == one and cs.take(probe_paths, "x-builder", file) is None
   and not cs.pending(probe_paths, "x-builder"))
lock, epoch = cc.take_lease(probe_paths, "x-builder")
ck("a controller holds the station while the lease names it", lock is not None and cc.holds(probe_paths, "x-builder", epoch)
   and cc.take_lease(probe_paths, "x-builder") == (None, 0))
state.write_json(cs.folder(probe_paths, "x-builder") / "lease.json", {"epoch": epoch + 1, "pid": 1})
ck("and no longer once another has it: it delivers nothing more", not cc.holds(probe_paths, "x-builder", epoch))
os.close(lock)
# what an earlier controller left, settled by the next one (probe_paths has no session: the histories are given)
sent, claimed, waiting = (cs.hand(probe_paths, "x-builder", t) for t in ("sent work", "claimed work", "waiting work"))
for _ in range(2):
    cs.take(probe_paths, "x-builder", cs.pending(probe_paths, "x-builder")[0])
cs.journal_note(probe_paths, "x-builder", sent, "taken")
cs.journal_note(probe_paths, "x-builder", sent, "sent")   # `claimed` was taken by a controller that ended before it wrote so
found = cc.settle(probe_paths, "x-builder", [], joined=False)
ck("in a new conversation a delivery that was sent is never put back in line: the empty history proves nothing",
   found["interrupted"] == [sent] and cs.last_states(cs.journal(probe_paths, "x-builder"))[sent] == "interrupted"
   and sent not in "".join(p.name for p in cs.pending(probe_paths, "x-builder")), found)
line = [p.name.split("-")[1].split(".")[0] for p in cs.pending(probe_paths, "x-builder")]
ck("a delivery that was claimed and never written down is not lost: it is back in line, in the place it had "
   "(`one`, taken above without a word, and `claimed`, both ahead of what was handed over later)",
   found["requeued"] == [one, claimed] and line == [one, claimed, waiting], (found, line))
ck("settled once: a second look changes nothing", cc.settle(probe_paths, "x-builder", [], joined=False)["requeued"] == []
   and len(cs.pending(probe_paths, "x-builder")) == 3)
again = cs.hand(probe_paths, "x-builder", "sent, joined")
cs.take(probe_paths, "x-builder", [p for p in cs.pending(probe_paths, "x-builder") if again in p.name][0])
cs.journal_note(probe_paths, "x-builder", again, "sent")
ck("in the same conversation, a sent delivery its history does not hold never arrived: it is put back",
   cc.settle(probe_paths, "x-builder", [{"type": "user.message", "data": {"clientTurnId": "another"}}])["requeued"] == [again])
ck("a tool that types into a running shell is refused whatever the settings name",
   "not open to crew stations" in (copilot_guard.check(None, {}, "write_bash", {"input": "gh pr merge 3"}, "")[1] or ""))
# TR-1890: no Copilot station merges a pull request; the merge queue does, once its gate holds
_rules = copilot_guard.load_rules(ROOT / "claude-plugin" / "hooks" / "guard.py")
for role in ("builder", "orchestrator", "reviewer", "releaser"):
    env = {"FACTORY_ROLE": role, "FACTORY_STATION": f"x-{role}"}
    ck(f"{'an' if role[0] in 'aeiou' else 'a'} {role} on Copilot is refused `gh pr merge`, with the merge queue named",
       "merge queue merges it" in (copilot_guard.check(_rules, env, "bash", {"command": "gh pr merge 3 --squash"}, "")[1] or ""))
_gh = Path(tempfile.mkdtemp(prefix="tcop-grant-"))
(_gh / "stations").mkdir()
(_gh / "stations" / "x-builder.grants").write_text("x-builder may run `gh pr merge 3 --squash`\n")
env = {"FACTORY_ROLE": "builder", "FACTORY_STATION": "x-builder", "FACTORY_HOME": str(_gh)}
ck("the grant is one the plugin's rules would honour (without this guard's own refusal it lets the merge run)",
   _rules.granted(env, "builder", "gh pr merge 3 --squash"))
ck("and GitHub's merge API too, also after a person's grant",
   copilot_guard.check(_rules, env, "bash", {"command": "gh api -X PUT repos/a/b/pulls/3/merge"}, "")[1]
   == copilot_guard.MERGE_REASON
   and copilot_guard.check(_rules, env, "bash", {"command": "gh pr merge 3 --squash"}, "")[1] == copilot_guard.MERGE_REASON)
ck("prose that names it is no merge; `gh pr create` and `gh pr view` stay open",
   all(copilot_guard.check(_rules, {"FACTORY_ROLE": "builder", "FACTORY_STATION": "x-builder"}, "bash", {"command": c}, "")[1] is None
       for c in ('git commit -m "fix the gh pr merge race"', "gh pr view 3 --json headRefOid")))
ck("the controller's heartbeat is read on the machine's clock of running time: a clock set forward does not make it stale",
   cs.controller_attached(paths, REV) and isinstance(cs.controller(paths, REV).get("mono"), float)
   and not cs.controller_attached(paths, REV, now=time.time() + 3600))
_doc_file = cs.folder(paths, REV) / "controller.json"
_doc = _doc_file.read_text()
_gone = subprocess.Popen([sys.executable, "-c", "pass"])
_gone.wait()
state.write_json(_doc_file, {**json.loads(_doc), "pid": _gone.pid})
_dead_attached = cs.controller_attached(paths, REV)
_doc_file.write_text(_doc)
ck("a controller whose process is gone is not attached, though its lock still reads as held (Linux, TR-1962)",
   not _dead_attached and cs.lease_held(paths, REV) and cs.controller_attached(paths, REV))
ck("what a controller reads from a history: a delivery that was received, one whose turn was cut off",
   cc.received([{"type": "user.message", "data": {"clientTurnId": "a"}}, {"type": "session.idle", "data": {}},
                {"type": "user.message", "data": {"clientTurnId": "b"}}, {"type": "session.shutdown", "data": {}}])
   == {"a": True, "b": False})
ck("the real server keeps no idle in its history: a turn ended when the model's last step asked for no tool; one "
   "cut off inside a call, or aborted, did not (the shapes tests/test_crew_copilot_live.py saw)",
   cc.received([{"type": "user.message", "data": {"clientTurnId": "a"}}, {"type": "assistant.turn_start", "data": {}},
                {"type": "tool.execution_start", "data": {"toolCallId": "1"}}, {"type": "tool.execution_complete", "data": {"toolCallId": "1"}},
                {"type": "assistant.turn_end", "data": {}}, {"type": "assistant.turn_start", "data": {}}, {"type": "assistant.turn_end", "data": {}},
                {"type": "user.message", "data": {"clientTurnId": "b"}}, {"type": "assistant.turn_start", "data": {}},
                {"type": "tool.execution_start", "data": {"toolCallId": "2"}}, {"type": "assistant.turn_end", "data": {}},
                {"type": "session.shutdown", "data": {}}, {"type": "tool.execution_complete", "data": {"toolCallId": "2"}},
                {"type": "session.resume", "data": {}},
                {"type": "user.message", "data": {"clientTurnId": "c"}}, {"type": "assistant.turn_start", "data": {}},
                {"type": "tool.execution_start", "data": {"toolCallId": "3"}}, {"type": "abort", "data": {}},
                {"type": "assistant.turn_end", "data": {}}, {"type": "session.shutdown", "data": {}},
                {"type": "user.message", "data": {"clientTurnId": "d"}}, {"type": "assistant.turn_start", "data": {}},
                {"type": "assistant.turn_end", "data": {}}, {"type": "abort", "data": {}}])
   == {"a": True, "b": False, "c": False, "d": False})
ck("and the calls that never reported an end, without the ones that only read or were refused",
   [r["call"] for r in cs.unknown_from([
       {"type": "tool.execution_start", "data": {"toolCallId": "1", "toolName": "bash", "arguments": {"command": "gh pr create"}}},
       {"type": "tool.execution_start", "data": {"toolCallId": "2", "toolName": "view", "arguments": {}}},
       {"type": "tool.execution_start", "data": {"toolCallId": "3", "toolName": "bash", "arguments": {"command": "x"}}},
       {"type": "tool.execution_complete", "data": {"toolCallId": "3", "success": False, "error": {"code": "denied"}}},
       {"type": "tool.execution_start", "data": {"toolCallId": "4", "toolName": "bash", "arguments": {"command": "git push"}}},
       {"type": "tool.execution_complete", "data": {"toolCallId": "4", "success": False, "error": {"code": "interrupted"}}},
       {"type": "tool.execution_start", "data": {"toolCallId": "5", "toolName": "bash", "arguments": {"command": "ls"}}},
       {"type": "tool.execution_complete", "data": {"toolCallId": "5", "success": True}}])] == ["1", "4"])

# ---------------------------------------------------------------------------------------------
print("g. the server is lost")
before_history = len(history(paths))
os.kill(server, signal.SIGKILL)
ck("its controller notices and ends, saying why", until(lambda: not alive(ctl), 30)
   and "gone" in str(cs.controller(paths, REV).get("why")), cs.controller(paths, REV))
ck("the station is down", cs.health(paths, REV) == {"server": False, "controller": False} and not proc.is_alive(REV, paths=paths))
os.environ["FACTORY_STATION"] = ORCH   # as when the orchestrator's own command revives it
try:
    said = watch_round(paths)
finally:
    del os.environ["FACTORY_STATION"]
new_server, new_ctl = pids(paths)
ck("the controller is the crew's own process: it does not carry the name of the station whose command started it, "
   "so a stop of that station does not end it as a leftover",
   "FACTORY_STATION" not in psutil.Process(new_ctl).environ() and new_ctl not in [p.pid for p in cs.leftovers(paths, ORCH)]
   and psutil.Process(new_server).environ().get("FACTORY_STATION") == REV, [p.pid for p in cs.leftovers(paths, ORCH)])
ck("the watch starts a new server and a controller", "is not running; reviving it" in said and new_server != server
   and new_ctl != ctl and cs.health(paths, REV) == {"server": True, "controller": True}, said)
ck("the conversation is the same one: the same session id, its history kept and carried on",
   cs.session_id(paths, REV) == rec["session"] and until(lambda: kinds(paths)[-1] == "session.idle")
   and len(history(paths)) > before_history and turns(paths)[:n_turns + 4][-4:] == ids, cs.session_id(paths, REV))
ck("the new server has a token of its own", cs.token_file(paths, REV).read_text().strip() != token)
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("h. only the connection is lost")
until(lambda: cs.at_rest(paths, REV))
sleeper = "sleep 42.75"
marker = SCRATCH / "late-connection"
cut = cs.hand(paths, REV, bash(f"{sleeper} && echo late > {marker}") + "\n" + bash(f"echo after >> {marker}"))
ck("a command runs, under a controller that says it is attached", until(lambda: bool(sleepers()))
   and cs.health(paths, REV) == {"server": True, "controller": True}, states(paths))
n_events, epoch = len(events(paths)), cs.controller(paths, REV).get("epoch")
os.kill(server, signal.SIGUSR1)   # the server closes its connections and runs on; nobody's process ends
ck("the session ended on the server with its last connection: the command was killed, the rest did not run",
   until(lambda: not sleepers()) and until(lambda: kinds(paths)[-1] == "session.shutdown") and not marker.exists(),
   (sleepers(), kinds(paths)[-3:]))
ck("the controller finds its connection closed, and ends saying why", until(lambda: not alive(ctl), 15)
   and "its connection to the server closed" in str(cs.controller(paths, REV).get("why"))
   and any(e.get("event") == "controller-lost" for e in events(paths)[n_events:]), cs.controller(paths, REV))
ck("the station counts as down while its server runs: no controller says it is attached",
   alive(server) and cs.server_alive(paths, REV) and cs.controller(paths, REV).get("attached") is False
   and cs.health(paths, REV) == {"server": True, "controller": False} and cs.turn_state(paths, REV) == "down",
   cs.health(paths, REV))
n_events = len(events(paths))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a controller, leaving the server as it is", "has no controller attached" in said
   and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said)
ck("it joined the same session, under the next epoch", cs.session_id(paths, REV) == rec["session"]
   and cs.controller(paths, REV).get("session") == rec["session"] and cs.controller(paths, REV).get("epoch") == epoch + 1,
   cs.controller(paths, REV))
unknown = cs.unknown(paths, REV)
ck("the call that was cut off is written down as one whose outcome is not known, once",
   len(unknown) == 1 and unknown[0]["command"].startswith(sleeper)
   and [e.get("event") for e in events(paths)[n_events:]].count("outcome-unknown") == 1, unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)))
ck("the station is told of the call at the head of its next turn, and nothing of the cut-off turn ran again",
   until(lambda: kinds(paths)[-1] == "session.idle")
   and unknown[0]["call"] in [e for e in history(paths) if e["type"] == "user.message"][-1]["data"]["content"]
   and not sleepers() and not marker.exists())
(cs.folder(paths, REV) / "hooks" / cp.HOOK_FILE).unlink()
d = cs.hand(paths, REV, MERGE)
done(paths, d)
ck("the guard's callback is active on the new connection: with no file hook, the merge is refused",
   (record(paths)[-1].get("said"), record(paths)[-1].get("by")) == ("deny", "callback"), record(paths)[-1])
code, out, err = run(codex_station.cmd_outcome, ["outcome", "--station", REV, unknown[0]["call"], "not-done", "no marker file"])
ck("the station's account of the call is taken", code == 0 and not cs.unknown(paths, REV), (out, err))
server, ctl = new_server, new_ctl


class Probed:
    """A connection that answers its probes as told, then "open"."""
    def __init__(self, says):
        self.says, self.asked = list(says), 0

    async def probe(self):
        self.asked += 1
        said = self.says.pop(0) if self.says else "open"
        if said == "raise":
            raise RuntimeError("no probe can be made")
        return said


def heartbeat(says, rounds=8):
    """A controller's heartbeat over a connection that answers `says`, next to the station's live server:
    (lost?, why, heartbeats written, probes asked). It writes nothing of the live controller's."""
    async def go():
        c = cc.Controller(paths, REV, dict(os.environ))
        wrote = []
        c.link, c.server_pid, c.write = Probed(says), cs.info(paths, REV).get("pid"), lambda: wrote.append(1)
        task = asyncio.ensure_future(c.beat())
        for _ in range(400):
            if c.lost.is_set() or c.link.asked >= rounds:
                break
            await asyncio.sleep(0.01)
        c.stopping.set()
        task.cancel()
        return c.lost.is_set(), c.why, len(wrote), c.link.asked
    was = cs.BEAT
    cs.BEAT = 0.01
    try:
        with redirect_stdout(io.StringIO()):
            return asyncio.run(go())
    finally:
        cs.BEAT = was


lost, why, wrote, asked = heartbeat(["open", "silent", "silent", "open", "silent", "silent"])
ck("a server that leaves two probes in a row unanswered, twice, is not taken for lost: the heartbeat goes on",
   not lost and wrote >= 6, (lost, why, wrote, asked))
lost, why, wrote, asked = heartbeat(["open", "silent", "silent", "silent"])
ck("three in a row is: the controller stops saying it is attached, and says why",
   lost and "answered none of 3 probes" in why and (wrote, asked) == (3, 4), (lost, why, wrote, asked))
lost, why, wrote, asked = heartbeat(["closed"])
ck("a closed connection is at the first probe that finds it, with no heartbeat after it",
   lost and "its connection to the server closed" in why and (wrote, asked) == (0, 1), (lost, why, wrote, asked))
lost, why, wrote, asked = heartbeat(["raise"])
ck("a probe that cannot be made is a connection that is not there", lost and (wrote, asked) == (0, 1), (lost, why))
ck("none of that touched the live controller", cs.health(paths, REV) == {"server": True, "controller": True}
   and cs.controller(paths, REV).get("pid") == ctl, cs.controller(paths, REV))
d = cs.hand(paths, REV, bash(f"echo plain >> {mark}"))
ck("the station works on", done(paths, d) and mark.read_text().split()[-1] == "plain")

# ---------------------------------------------------------------------------------------------
print("i. restart")
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))
code, out, err = run(lifecycle.cmd_restart, ["restart", REV, bash("echo prompted")])
ck("a resting station is handed the prompt as its next turn, and nothing is stopped",
   code == 0 and pids(paths) == (server, ctl) and until(lambda: len(turns(paths)) == n_turns + 1)
   and any(e.get("event") == "prompted" for e in events(paths)), err[-300:])
until(lambda: cs.at_rest(paths, REV))
code, out, err = run(lifecycle.cmd_restart, ["restart", REV, "--fresh"])
fresh_server, fresh_ctl = pids(paths)
ck("--fresh stops it and starts it in a new conversation", code == 0 and fresh_server != server and fresh_ctl != ctl
   and not alive(server) and not alive(ctl) and cs.session_id(paths, REV) not in ("", rec["session"])
   and proc.is_alive(REV, paths=paths), (err[-300:], cs.session_id(paths, REV)))
server, ctl = fresh_server, fresh_ctl

# ---------------------------------------------------------------------------------------------
print("i2. a restart in the middle of a turn")
until(lambda: cs.at_rest(paths, REV))
sid = cs.session_id(paths, REV)
replayed = SCRATCH / "replayed.txt"
asking = cs.hand(paths, REV, "STEP " + json.dumps({"tool": "ask_user", "args": {"question": "Which branch?"}})
                 + "\n" + bash(f"echo again >> {replayed}"))
ck("a turn waits in a question it asked: no call of it that changes anything is in flight",
   until(lambda: kinds(paths)[-1] == "user_input.requested") and states(paths).get(asking) == "sent"
   and not cs.at_rest(paths, REV), (kinds(paths)[-3:], states(paths).get(asking)))
n_messages = len(turns(paths))
code, out, err = run(lifecycle.cmd_restart, ["restart", REV, bash("echo carried-on")])
again_server, again_ctl = pids(paths)
ck("the restart ends the turn cleanly and starts the station again", code == 0 and again_server != server
   and again_ctl != ctl and not alive(server) and not alive(ctl) and proc.is_alive(REV, paths=paths), err[-300:])
ck("the controller that was stopped wrote its turn down as interrupted, and no call of it is one of unknown outcome",
   states(paths).get(asking) == "interrupted" and [r for r in cs.journal(paths, REV) if r.get("id") == asking][-1].get("by") == "stop"
   and not cs.unknown(paths, REV), (states(paths).get(asking), cs.unknown(paths, REV)))
ck("the station is in the same conversation", cs.session_id(paths, REV) == sid
   and until(lambda: len(turns(paths)) == n_messages + 1) and "session.resume" in kinds(paths), cs.session_id(paths, REV))
until(lambda: kinds(paths)[-1] == "session.idle")
said_next = [e for e in history(paths) if e["type"] == "user.message"][-1]["data"]["content"]
ck("the next prompt says first that the last turn was cut off, and to look at what it left before repeating any of it",
   said_next.startswith(cc.CUT_OFF) and "before you repeat any of it" in cc.CUT_OFF and "echo carried-on" in said_next,
   said_next[:200])
ck("the prompt that was cut off is never sent again, and nothing of it runs: one user message for it, no file",
   turns(paths).count(asking) == 1 and not replayed.exists() and states(paths).get(asking) == "interrupted"
   and asking not in "".join(p.name for p in cs.pending(paths, REV)), turns(paths)[-3:])
d = cs.hand(paths, REV, bash("echo plain"))
ck("it is said once: the prompt after that one carries no such word", done(paths, d)
   and cc.CUT_OFF not in [e for e in history(paths) if e["type"] == "user.message"][-1]["data"]["content"])


def owed(*rows):
    return cs.cut_off([{"id": ref, "state": what} for ref, what in rows])


ck("what a journal says of a turn that was cut off: owed until a prompt is sent after it, owed again when that "
   "prompt never arrived, and not owed for a turn that went on and ended",
   owed(("a", "sent"), ("a", "interrupted")) and not owed(("a", "sent"), ("a", "interrupted"), ("b", "taken"), ("b", "sent"))
   and owed(("a", "interrupted"), ("b", "sent"), ("b", "requeued")) and owed(("a", "interrupted"), ("b", "sent"), ("b", "interrupted"))
   and not owed(("a", "sent"), ("a", "interrupted"), ("a", "done")) and not owed(("a", "sent"), ("a", "done")) and not owed())
server, ctl = again_server, again_ctl

# ---------------------------------------------------------------------------------------------
print("j. crew down")
until(lambda: cs.at_rest(paths, REV))
sleeper = "sleep 43.25"
running = cs.hand(paths, REV, bash(f"({sleeper} &) ; {sleeper}"))
ck("a turn runs, with a command and a second one it put in the background", until(lambda: len(sleepers()) == 2), sleepers())
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0 and "all stations stopped" in err, err[-400:])
ck("the turn was interrupted and is recorded so", states(paths).get(running) == "interrupted"
   and any(e.get("event") == "turn-interrupted" and e.get("detail") == running for e in events(paths)), states(paths).get(running))
ck("the controller and the server are gone", until(lambda: not alive(ctl)) and until(lambda: not alive(server))
   and cs.health(paths, REV) == {"server": False, "controller": False})
ck("and so is everything the station had started: no child process is left", until(lambda: not sleepers(), 15), sleepers())
ck("the station is retired, its token removed, its conversation kept", row(paths).get("status") == "retired"
   and not cs.token_file(paths, REV).exists() and bool(history(paths)), row(paths).get("status"))
said = watch_round(paths)
ck("a watch round after that revives nothing", "reviving" not in said and not cs.server_alive(paths, REV), said)
tares.__exit__(None, None, None)

for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
