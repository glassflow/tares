"""The model a station on GitHub Copilot CLI starts on (TR-1886).

A new crew's settings name Claude Code's short names (crew.json's template: opus with xhigh for the
orchestrator), and a signed-in account's Copilot makes no session on one ("Model "opus" is not available"). So
every start leaves such a name out, with the effort chosen for it, and the station runs on what Copilot gives
the account by default. Everything runs against tests/factory/fake_copilot.py, which refuses those names as a
signed-in Copilot does, and any model that FAKE_COPILOT_MODELS does not list.

 a. which names are left out, and which stay: a model id stays, a Claude model's id too;
 b. a new crew with the template's settings: the orchestrator starts, on no model and no effort of its own,
    and its record says so;
 c. a station recorded with opus and xhigh by a start before this: a revive, the watch's recovery and a
    restart each start it, and each puts the record right;
 d. a model that was chosen for Copilot is handed to it as it is, with its effort;
 e. a chosen model the account does not have: the start fails with the model, where it is set and how the
    station starts on the change, and nothing is left running or recorded;
 f. a Haiku model's id that Copilot offers (claude-haiku-4.5): "auto mode does not run on Haiku" is Claude
    Code's rule, so a Copilot station starts on it, a revive keeps it, and the doctor does not fail it. A
    crew on Claude Code is still refused the same id.

Run: python tests/test_crew_copilot_model.py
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

SCRATCH = Path(tempfile.mkdtemp(prefix="tcmo-"))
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


def crew(cfg=None):
    """A fresh crew home with no station, on the template's settings and `cfg` over them, and a fake Tares
    whose runtime slot holds Copilot: (tares, paths)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN, "crew": cfg or {}})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot"})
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



def settings(paths, station=REV):
    return json.loads(paths.station_file(station, "settings.json").read_text())


def asked(paths, station=REV):
    """(model, effort) the station's session is opened with: what its settings file holds."""
    s = settings(paths, station)
    return s["session"].get("model"), s.get("effort")


def recorded(paths, station=REV):
    return row(paths, station).get("model"), row(paths, station).get("effort")


def up_and_resting(paths, station=REV):
    return cs.health(paths, station) == {"server": True, "controller": True} and until(lambda: cs.at_rest(paths, station))


def kill(paths, station=REV):
    """The station's server and controller end at once, as on a machine that went down."""
    server, ctl = pids(paths, station)
    for pid in (ctl, server):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    until(lambda: not alive(server) and not alive(ctl))


def as_before(paths, station=REV, model="opus", effort="xhigh"):
    """The station's record and settings file as a start before this change left them: the short name in both."""
    state.stations_put(station, {"model": model, "effort": effort}, paths)
    s = settings(paths, station)
    s["session"]["model"], s["effort"] = model, effort
    paths.station_file(station, "settings.json").write_text(json.dumps(s))


# ---------------------------------------------------------------------------------------------
print("a. which names are left out")
ck("Claude Code's short names are, in any case and with a context window",
   all(cp.claude_code_name(m) for m in ("opus", "sonnet", "haiku", "Opus", " sonnet ", "opus[1m]", "sonnet[1m]", "opusplan")))
ck("a model id is not, a Claude model's too, and neither is no model",
   not any(cp.claude_code_name(m) for m in ("claude-sonnet-4.5", "claude-opus-4.5", "claude-opus-4-1", "gpt-5.5",
                                            "gemini-2.5-pro", "opus-4.5", "", None)))
given = {"session": {"model": "opus", "name": "x"}, "effort": "xhigh", "autonomy": "auto"}
ck("a short name goes with the effort chosen for it; the rest stays, and what was given is not changed",
   cp.without_claude_code_name(given) == {"session": {"name": "x"}, "autonomy": "auto"}
   and given["session"]["model"] == "opus" and given["effort"] == "xhigh", cp.without_claude_code_name(given))
kept = {"session": {"model": "claude-sonnet-4.5"}, "effort": "high"}
ck("settings with a model id come back as they are, and so do settings with no model",
   cp.without_claude_code_name(kept) is kept and cp.without_claude_code_name({"session": {}, "effort": "low"})
   == {"session": {}, "effort": "low"})

# ---------------------------------------------------------------------------------------------
print("b. a new crew on the template's settings")
tares, paths = crew()
cfg = json.loads(paths.crew_cfg.read_text())
ck("the template sets the orchestrator to opus and xhigh", cfg["stations"]["orchestrator"] == {"model": "opus", "effort": "xhigh"},
   cfg["stations"])
code, err = start(paths, "orchestrator")
pids(paths, ORCH)
ck("crew up starts the orchestrator", code == 0 and f"started {ORCH} on GitHub Copilot CLI" in err
   and cs.health(paths, ORCH) == {"server": True, "controller": True}, err[-600:])
ck("its session is opened with no model and no effort of its own", asked(paths, ORCH) == (None, None), asked(paths, ORCH))
ck("its record names neither, so the next start asks for neither", recorded(paths, ORCH) == ("", ""), recorded(paths, ORCH))
ck("the start says the name is not Copilot's, and where a model is chosen",
   f"note: {ORCH} is set to opus" in err and "stations.orchestrator.model in crew.json" in err
   and "(its default model, its default effort)" in err, err[-600:])
ck("its first turn runs to its end", until(lambda: list(states(paths, ORCH).values()) == ["done"]), states(paths, ORCH))
ck("crew.json is the person's and still says opus", json.loads(paths.crew_cfg.read_text())["stations"]["orchestrator"]["model"] == "opus")
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as client:
    plan = L.launch_plan(client, ORCH, "orchestrator", "", "", "", "opus", "xhigh")
ck("the plan every start is made from names neither, whoever asks with opus and xhigh",
   "model" not in plan["settings"]["session"] and "effort" not in plan["settings"], plan["settings"].get("effort"))

# ---------------------------------------------------------------------------------------------
print("c. a station recorded with opus and xhigh")
kill(paths, ORCH)
as_before(paths, ORCH)
ck("its record and its settings file name opus and xhigh, as an earlier start left them",
   recorded(paths, ORCH) == ("opus", "xhigh") and asked(paths, ORCH) == ("opus", "xhigh"))
code, out, err = run(lifecycle.cmd_revive, ["revive", ORCH])
pids(paths, ORCH)
ck("a revive starts it", code == 0 and up_and_resting(paths, ORCH), err[-600:])
ck("on no model and no effort of its own, and its record is put right", asked(paths, ORCH) == (None, None)
   and recorded(paths, ORCH) == ("", ""), (asked(paths, ORCH), recorded(paths, ORCH)))
session = cs.session_id(paths, ORCH)

kill(paths, ORCH)
as_before(paths, ORCH)
said = watch_round(paths)
pids(paths, ORCH)
ck("the watch finds it down and starts it", "reviving it" in said and up_and_resting(paths, ORCH), said[-600:])
ck("the same way, in the conversation it had", asked(paths, ORCH) == (None, None) and recorded(paths, ORCH) == ("", "")
   and cs.session_id(paths, ORCH) == session, (asked(paths, ORCH), recorded(paths, ORCH)))

as_before(paths, ORCH)   # it runs, and its record still names opus
code, out, err = run(lifecycle.cmd_restart, ["restart", ORCH, "--fresh"])
pids(paths, ORCH)
ck("a restart of the running station starts it anew", code == 0 and up_and_resting(paths, ORCH)
   and cs.session_id(paths, ORCH) not in ("", session), err[-600:])
ck("on no model and no effort of its own", asked(paths, ORCH) == (None, None) and recorded(paths, ORCH) == ("", ""),
   (asked(paths, ORCH), recorded(paths, ORCH)))
run(lifecycle.cmd_down, ["crew", "down"])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("d. a model chosen for Copilot")
MODEL = "claude-sonnet-4.5"
tares, paths = crew({"stations": {"reviewer": {"model": MODEL, "effort": "medium"}}})
code, err = start(paths)
ck("the station starts", code == 0 and cs.health(paths, REV) == {"server": True, "controller": True}, err[-600:])
ck("its session is opened with that model, and the effort is next to it", asked(paths) == (MODEL, "medium"), asked(paths))
ck("its record names both, and the start says so", recorded(paths) == (MODEL, "medium") and f"({MODEL}, medium)" in err
   and "note:" not in err, (recorded(paths), err[-300:]))
kill(paths)
code, out, err = run(lifecycle.cmd_revive, ["revive", REV])
pids(paths)
ck("a revive keeps both", code == 0 and up_and_resting(paths) and asked(paths) == (MODEL, "medium")
   and recorded(paths) == (MODEL, "medium"), (err[-300:], asked(paths), recorded(paths)))
run(lifecycle.cmd_down, ["crew", "down"])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("e. a chosen model the account does not have")
os.environ["FAKE_COPILOT_MODELS"] = "gpt-5.5,claude-sonnet-4.5"
tares, paths = crew({"stations": {"reviewer": {"model": "gpt-9-nope", "effort": "high"}}})
code, err = start(paths)
ck("the start fails", code == 1, err[-600:])
ck("it names the model and what Copilot said, without the SDK's words around it", 'the model "gpt-9-nope"' in err
   and '(it says: session construction failed: Model "gpt-9-nope" is not available)' in err and "JSON-RPC" not in err,
   err[-600:])
ck("where the model is set, and how the station starts on the change",
   f"stations.reviewer.model in {paths.crew_cfg}" in err and "tares factory crew up" in err and "account's default" in err,
   err[-600:])
ck("nothing of the station runs or is recorded", not row(paths) and cs.health(paths, REV) == {"server": False, "controller": False},
   row(paths))
ck("and the crew's events hold it", any(e.get("event") == "model-refused" and "gpt-9-nope" in str(e.get("detail"))
                                        for e in events(paths)), [e.get("event") for e in events(paths)])
cfg = json.loads(paths.crew_cfg.read_text())
cfg["stations"]["reviewer"]["model"] = "gpt-5.5"
paths.crew_cfg.write_text(json.dumps(cfg, indent=2) + "\n")
code, err = start(paths)
ck("with a model the account has in crew.json, crew up starts it on that model", code == 0 and asked(paths) == ("gpt-5.5", "high")
   and recorded(paths) == ("gpt-5.5", "high") and cs.health(paths, REV) == {"server": True, "controller": True},
   (err[-400:], asked(paths)))
kill(paths)
as_before(paths, REV, "gpt-9-nope", "high")   # a station whose model the account lost since
code, out, err = run(lifecycle.cmd_revive, ["revive", REV])
ck("a revive of a station whose model the account has no more fails with the same words",
   code == 1 and 'the model "gpt-9-nope"' in err and f"stations.reviewer.model in {paths.crew_cfg}" in err, err[-600:])
ck("and leaves nothing running", cs.health(paths, REV) == {"server": False, "controller": False})
ck("a helper is told whose model it starts on",
   "the model of the station that started it (crew-builder-1)" in cp.model_refused(
       "crew-helper-1", {"role": "helper", "parent": "crew-builder-1"}, "gpt-9", 'Model "gpt-9" is not available'))
ck("a failure that is not about a model, or with no model asked for, is not taken for one",
   cp.model_refused(REV, {"role": "reviewer"}, "gpt-9", "ECONNREFUSED") == ""
   and cp.model_refused(REV, {"role": "reviewer"}, "", 'Model "x" is not available') == "")
run(lifecycle.cmd_down, ["crew", "down"])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("f. a Haiku model's id that Copilot offers")
HAIKU = "claude-haiku-4.5"
os.environ["FAKE_COPILOT_MODELS"] = f"gpt-5.5,claude-sonnet-4.5,{HAIKU}"
tares, paths = crew({"stations": {"reviewer": {"model": HAIKU, "effort": "low"}}})
ck("the crew has started no station: what it runs on is the cell's to say", L.crew_runtime(paths) == "")
code, err = start(paths)
ck("crew up starts the station: the Haiku rule is not asked of a Copilot crew", code == 0 and "Auto mode" not in err
   and cs.health(paths, REV) == {"server": True, "controller": True}, err[-600:])
ck("its session is opened with that id, and the effort is next to it", asked(paths) == (HAIKU, "low"), asked(paths))
ck("its record names both", recorded(paths) == (HAIKU, "low") and f"({HAIKU}, low)" in err, (recorded(paths), err[-300:]))
ck("its first turn runs to its end", until(lambda: list(states(paths).values()) == ["done"]), states(paths))
kill(paths)
code, out, err = run(lifecycle.cmd_revive, ["revive", REV])
pids(paths)
ck("a revive keeps the id", code == 0 and up_and_resting(paths) and asked(paths) == (HAIKU, "low")
   and recorded(paths) == (HAIKU, "low"), (err[-300:], asked(paths), recorded(paths)))
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as client:
    plan = L.launch_plan(client, REV, "reviewer", "", "", "")
ck("and so does the plan made from crew.json", plan["settings"]["session"].get("model") == HAIKU
   and plan["settings"].get("effort") == "low", plan["settings"]["session"].get("model"))
from tares.crew import doctor  # noqa: E402
doc = doctor.Doctor(dict(os.environ), paths, str(KIT))
doc.copilot = True
doc.check_crew_offline()
ck("the doctor does not fail a Copilot crew for it", not [c for c in doc.checks if str(c.id).startswith("model_") and not c.ok]
   and "model_reviewer" not in [c.id for c in doc.checks], doc.checks)
doc = doctor.Doctor(dict(os.environ), paths, str(KIT))
doc.check_crew_offline()
ck("as it does a crew on Claude Code", [c.id for c in doc.checks if not c.ok] == ["model_reviewer"], doc.checks)


def refused(*args):
    try:
        L.check_model(*args)
    except CrewError as e:
        return str(e)
    return ""


ck("a station on Claude Code is still refused the same id, and its short name",
   "Auto mode does not run on Haiku" in refused(HAIKU, REV, "claude_code") and "Auto mode" in refused(HAIKU, REV)
   and "Auto mode" in refused("haiku", REV, "claude_code"))
ck("a station on Copilot or on Codex is not", refused(HAIKU, REV, "github_copilot") == "" and refused("haiku", REV, "codex") == "")
run(lifecycle.cmd_down, ["crew", "down"])
tares.__exit__(None, None, None)
os.environ["TARES_COPILOT_PREVIEW"] = "1"
claude_world = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "claude_code"})
claude_world.__enter__()
_n[0] += 1
tmp = SCRATCH / f"t{_n[0]}"
tmp.mkdir()
LS.make_crew(tmp, {"token": FAKE_TOKEN})
cpaths = CrewPaths.at(tmp / "crew")
os.environ.update(FACTORY_CREW_HOME=str(cpaths.home), FACTORY_HOME=str(cpaths.home), TARESD_URL=claude_world.url,
                  TARES_FACTORY_URL=claude_world.url)
why = ""
try:
    with TaresClient(cpaths, dict(os.environ), say=lambda _m: None) as client:
        L.launch_plan(client, REV, "reviewer", "", "", "", HAIKU, "low")
except CrewError as e:
    why = str(e)
ck("a new crew whose cell is on Claude Code is refused it before its launch is kept",
   "Auto mode does not run on Haiku" in why and not cpaths.launch_file(REV).exists(), why)
claude_world.__exit__(None, None, None)
del os.environ["FAKE_COPILOT_MODELS"]

for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
