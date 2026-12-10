"""A crew's runtime, recorded and kept, with GitHub Copilot CLI as the third one (TR-1881).

 a. choosing it: `tares factory runtime github_copilot` is refused while the preview is off and sets nothing; with
    TARES_COPILOT_PREVIEW it sets the cell's slot; the refusal of a word that is no runtime lists Copilot only then;
 b. `crew up` of a new crew on Copilot: with the preview off, on Windows, or on a machine without a `copilot`,
    nothing is written (TR-1883: what a station needs of the machine is asked before the crew's first file); with
    all of it there, the crew records its runtime in crew.json before its first station, and keeps the record when
    that station does not start (a start that goes through is tests/test_crew_copilot_station.py);
 c. the record holds: with the factory set to another runtime afterwards the crew still plans Copilot, asks the
    cell for Copilot's launch by name, and says so; a cell from before TR-1881 gives another runtime's launch,
    which is refused, with how to undo a choice no station was started on;
 d. the plan of a Copilot station: every placeholder of the machine filled, the port left for the start, a home of
    the station's own, nothing of Claude Code's or Codex's, and the model and effort of this start;
 e. records from before: a station whose row names no runtime is Claude Code's and a crew.json without `runtime`
    names none; a Claude Code crew is never given the key; a Codex crew gets it once; the stations' rows win;
 f. the dispatch by runtime: a station on Claude Code, Codex or Copilot is answered by its own layer (TR-1882), one
    on a runtime this version does not know is refused and left as it is, by restart and retire too.

Run: python tests/test_crew_runtime_record.py
"""
import io
import json
import os
import re
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":   # its stand-in copilot is a /bin/sh script; the Windows refusals are checked here with
    print("skipped on Windows: the fake copilot is a script\n\n0 passed, 0 failed")   # platform="win32", and in
    sys.exit(0)                                                                  # test_crew_copilot_windows*.py

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcrr-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX",
                                                  "COPILOT"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  PATH=str(BIN),   # nothing on it: no claude, no codex, no copilot
                  # the SDK a controller talks through is the stand-in, so what stops a start is the same wherever
                  # this runs: the missing `copilot`
                  TARES_FAKE_COPILOT_SDK=str(HERE / "factory" / "fake_copilot_sdk.py"))
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew import lifecycle, proc, runtime_cmd, state, up  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-runtime-record-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
COPILOT = "github_copilot"
PREVIEW = "TARES_COPILOT_PREVIEW"
UNFILLED = re.compile(r"\{[A-Z_]+\}")
_n = [0]
KIT = LS.make_kit(SCRATCH)
COPILOT_BIN = BIN / "copilot"   # the stand-in Copilot CLI, while a case puts it there


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def crew(runtime=COPILOT, world=None, stations=None, cfg=None, preview=True):
    """A fresh crew home and a fake Tares whose runtime slot holds `runtime`; the preview is switched on unless
    `preview` is False. Returns (tares, paths, env)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN, "stations": stations or {}, "crew": cfg or {}})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": runtime, **(world or {})})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    os.environ.pop(PREVIEW, None)
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                      TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp")
    if preview:
        os.environ[PREVIEW] = "1"
    return tares, paths, dict(os.environ)


def client(paths, env, said=None):
    c = TaresClient(paths, env, say=(said.append if said is not None else (lambda _m: None)))
    c.prime()
    return c


def run(fn, argv, env=None, **kw):
    """(exit code, stdout, stderr) of a command called as the dispatcher calls it."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ) if env is None else env, **kw)
    return code, out.getvalue(), err.getvalue()


def refusal(fn, *a, **kw):
    """The text a call dies with, None when it does not."""
    try:
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            fn(*a, **kw)
    except CrewError as e:
        return str(e)
    return None


def crew_cfg(paths):
    return json.loads(paths.crew_cfg.read_text(encoding="utf-8"))


def station_files(paths):
    """Every file under the crew home that is a station's own (its settings, locks, launch copy, Copilot folder)."""
    found = []
    for base in (paths.home / "stations", paths.launch_dir):
        if base.is_dir():   # but a lock: the command that took it holds it until it exits, and that is this test
            found += [str(p.relative_to(paths.home)) for p in base.rglob("*")
                      if p.is_file() and ".lock" not in p.parent.name]
    return sorted(found)


def puts(tares):
    return [x for x in tares.log if x.get("method") == "PUT"]


def launches(tares):
    return [x["path"] for x in tares.log if "/launch" in x.get("path", "")]


# ---------------------------------------------------------------------------------------------
print("a. choosing GitHub Copilot CLI for the factory")
tares, paths, env = crew("claude_code", preview=False)
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", COPILOT], env)
ck("with the preview off it is refused, with the switch by name, and the cell is not asked to set anything",
   code == 1 and "a preview that is off" in err and PREVIEW + "=1" in err and not puts(tares)
   and tares.world["runtime"] == "claude_code", (code, err))
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", "copilot"], env)
ck("a word that is no runtime is refused, and Copilot is not among the ones offered",
   code == 1 and "copilot is not a runtime: one of claude_code, codex" in err and COPILOT not in err, err)
for off in ("0", "false", "no", "off", " "):
    ck(f"{PREVIEW}={off!r} is off", not cp.preview_on({PREVIEW: off}))
ck("and any other value is on", cp.preview_on({PREVIEW: "1"}) and cp.preview_on({PREVIEW: "yes"}))
env = {**env, PREVIEW: "1"}
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", COPILOT], env)
ck("with the preview on it sets the cell's slot, and says what new crews start on",
   code == 0 and tares.world["runtime"] == COPILOT
   and json.loads(puts(tares)[-1]["body"]) == {"name": COPILOT, "preview": True}   # the cell takes it only so (TR-1883)
   and "factory: new crews now start on GitHub Copilot CLI" in out, (code, out, err))
ck("and it says what a station would start on here: no copilot on this machine",
   "copilot: (copilot not found on PATH" in out, out)
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", "copilot"], env)
ck("and the refusal of a word that is no runtime lists it", "one of claude_code, codex, github_copilot" in err, err)
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", "codex"], env)
ck("with the preview on, a runtime that is no preview is still set by a request that says nothing of one",
   code == 0 and json.loads(puts(tares)[-1]["body"]) == {"name": "codex"} and tares.world["runtime"] == "codex", (code, puts(tares)[-1:]))
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", COPILOT], {k: v for k, v in env.items() if k != PREVIEW})
ck("and with the switch off again nothing is sent for Copilot: the factory's runtime stays what it was",
   code == 1 and json.loads(puts(tares)[-1]["body"]) == {"name": "codex"} and tares.world["runtime"] == "codex", (code, err))
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime", COPILOT], env)
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime"], env)
ck("a crew that has started nothing is said to start on it",
   code == 0 and "no station started yet; it starts on GitHub Copilot CLI" in out, out)
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. crew up of a new crew on Copilot")
tares, paths, env = crew(COPILOT, preview=False)
before = paths.crew_cfg.read_bytes()
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("with the preview off it is refused by name, without a word about claude",
   code == 1 and "a preview that is off" in err and PREVIEW in err and "claude not found" not in err, err[-400:])
ck("and nothing is written: crew.json as it was, no station, no station file, no key kept, no event",
   paths.crew_cfg.read_bytes() == before and not state.stations_load(paths) and not station_files(paths)
   and not paths.events.exists(), (station_files(paths), paths.events.exists()))
os.environ[PREVIEW] = "1"
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"], platform="win32")
ck("on Windows it is refused before anything is written, the preview on or not, unless its own preview is on",
   code == 1 and "TARES_COPILOT_WINDOWS" in err and paths.crew_cfg.read_bytes() == before
   and not station_files(paths), err[-400:])
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("with the preview on and no copilot on this machine it is refused by name, with nothing about claude or a trust",
   code == 1 and "copilot not found on PATH" in err and "COPILOT_BIN" in err
   and "claude not found" not in err and "trust" not in err.lower(), err[-500:])
ck("and nothing is written (TR-1883): crew.json as it was, no station, no station file, no launch kept, no event, "
   "and the cell was asked for no launch",
   paths.crew_cfg.read_bytes() == before and not state.stations_load(paths) and not station_files(paths)
   and not paths.events.exists() and not launches(tares), (station_files(paths), launches(tares)))
# the machine gets a copilot, signed in (the stand-in's own account), and the cell gives no launch: the crew's
# runtime is recorded before its first station, and stays when that station does not start
COPILOT_BIN.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n')
COPILOT_BIN.chmod(0o755)
tares.world["launch_status"], tares.world["launch_detail"] = 503, "the cell is starting"
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("with a copilot that is signed in, the crew records its runtime on itself: crew.json's `runtime`",
   crew_cfg(paths).get("runtime") == COPILOT and L.recorded_crew_runtime(paths) == COPILOT, (crew_cfg(paths).get("runtime"), err[-300:]))
ck("and it stops at its first station, here for a cell that gives no launch, with nothing about claude or a trust",
   code == 1 and "claude not found" not in err and "trust" not in err.lower(), err[-500:])
ck("no station is recorded and none has a settings file, a lock left, a launch or a folder of Copilot's",
   not state.stations_load(paths) and not station_files(paths), station_files(paths))
ck("the rest of crew.json is as it was",
   {k: v for k, v in crew_cfg(paths).items() if k != "runtime"} == json.loads(before), "")
events = paths.events.read_text(encoding="utf-8") if paths.events.exists() else ""
ck("the choice is in the crew's events, once", events.count(COPILOT) == 1 and '"runtime"' in events, events[-300:])
code2, out2, err2 = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
events2 = paths.events.read_text(encoding="utf-8")
ck("a second crew up records nothing again", code2 == 1 and events2.count(COPILOT) == 1
   and crew_cfg(paths).get("runtime") == COPILOT, events2[-300:])
tares.world["launch_status"] = 200
COPILOT_BIN.unlink()   # from here on the machine has no copilot again

# ---------------------------------------------------------------------------------------------
print("c. the record holds when the factory's runtime changes")
tares.world["runtime"] = "claude_code"
n = len(tares.log)
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    ck("the crew still plans Copilot, and the cell's slot is not asked",
       proc.planned_runtime(c) == COPILOT and proc.crew_on_copilot(paths)
       and not [x for x in tares.log[n:] if "integrations/effective" in x.get("path", "")], tares.log[n:])
plan = L.launch_plan(client(paths, dict(os.environ)), REV, "reviewer", "", "", "", "", "")
ck("a launch asks the cell for Copilot's by name, and gets it while the factory is on Claude Code",
   "runtime=github_copilot" in launches(tares)[-1] and plan.get("runtime") == COPILOT
   and plan["args"][0] == "--headless", (launches(tares)[-1], plan.get("args")))
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime"])
ck("`runtime` says the crew is on Copilot as it was set up, and stays there",
   code == 0 and "factory: new crews start on Claude Code" in out
   and "GitHub Copilot CLI, as it was set up (no station started yet)" in out
   and "it stays on GitHub Copilot CLI" in out, out)
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("crew up goes on as a Copilot crew: no look for claude, the same answer as before",
   code == 1 and "claude not found" not in err and "copilot not found on PATH" in err, err[-400:])
os.environ.pop(PREVIEW)
err = refusal(L.launch_plan, client(paths, dict(os.environ)), REV, "reviewer", "", "", "", "", "")
ck("with the preview switched off again, the crew's launch is refused by the switch",
   err and "a preview that is off" in err, err)
err = refusal(L.refuse_unready, client(paths, dict(os.environ)))
ck("and so is every start of a station, before anything of it is written (spawn and launch ask this first)",
   err and "a preview that is off" in err, err)
ck("on Windows too, the preview on or not", "TARES_COPILOT_WINDOWS" in (refusal(
    L.refuse_unready, client(paths, {**os.environ, PREVIEW: "1"}), "win32") or ""))
os.environ[PREVIEW] = "1"
tares.__exit__(None, None, None)

tares, paths, env = crew("claude_code", world={"runtime_param": False}, cfg={"runtime": COPILOT})
err = refusal(L.launch_plan, client(paths, env), REV, "reviewer", "", "", "", "", "")
ck("a cell from before TR-1881 gives the factory's launch: the crew refuses it by name, and keeps no copy",
   err and "this crew runs on GitHub Copilot CLI" in err and "a launch for Claude Code" in err
   and not paths.launch_file(REV).exists(), err)
ck("and, as no station of it has started, it says how to undo the choice",
   err and 'remove "runtime" from' in err and "crew.json" in err, err)
state.stations_put(ORCH, {"role": "orchestrator", "status": "active", "runtime": COPILOT}, paths)
err = refusal(L.launch_plan, client(paths, env), REV, "reviewer", "", "", "", "", "")
ck("with a station recorded on it there is no such way out", err and "this crew runs on GitHub Copilot CLI" in err
   and "remove" not in err, err)
tares.__exit__(None, None, None)

tares, paths, env = crew(COPILOT, preview=False)
err = refusal(L.launch_plan, client(paths, env), REV, "reviewer", "", "", "", "", "")
ck("a crew that has recorded nothing, given Copilot's launch with the preview off, refuses it and keeps no copy",
   err and "a preview that is off" in err and not paths.launch_file(REV).exists(), err)
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("d. the plan of a Copilot station")
tares, paths, env = crew(COPILOT)
plan = L.launch_plan(client(paths, env), REV, "reviewer", "", "", "", "gpt-5.5", "high")
base = str(cp.station_dir(paths, REV))
left = sorted(set(UNFILLED.findall(json.dumps(plan))))
ck("every placeholder is filled but the port, which the start chooses", left == ["{STATION_PORT}"], left)
ck("the command is the headless server on that port, never updating itself, without Copilot's own MCP servers, "
   "its connection token kept out of the station's shell",
   plan["args"] == ["--headless", "--no-auto-update", "--port", "{STATION_PORT}", "--disable-builtin-mcps",
                    "--secret-env-vars=COPILOT_CONNECTION_TOKEN"], plan["args"])
ck("the station gets a home and a Copilot folder of its own under the crew home, and no login-shell variables",
   plan["env"]["HOME"] == base + "/home" and plan["env"]["COPILOT_HOME"] == base + "/copilot-home"
   and plan["env"]["COPILOT_DISABLE_LOGIN_SHELL_ENV"] == "1" and base.startswith(str(paths.home))
   and base.endswith(f"stations/{REV}.copilot"), plan["env"])
ck("its environment names the station and its runtime",
   plan["env"]["FACTORY_STATION"] == REV and plan["env"]["FACTORY_RUNTIME"] == COPILOT, plan["env"])
ck("nothing of Claude Code's or of Codex's is in it: no flag, no otel, no MCP file, no CODEX_HOME",
   plan["otel"] == {} and plan["otel_file"] == {} and plan["mcp"] == {} and "CODEX_HOME" not in plan["env"]
   and "FACTORY_AUTOCOMPACT" not in plan["env"] and not [a for a in plan["args"] if a in ("--bg", "app-server")],
   plan)
sess = plan["settings"]["session"]
ck("the session is planned with the hook folder of the station's own and nothing of the repository's",
   sess["hooks"] == {"directories": [base + "/hooks"], "enable_repository_hooks": False, "enable_host_hooks": False}
   and sess["enable_config_discovery"] is False, sess["hooks"])
ck("with the model and effort of this start", sess.get("model") == "gpt-5.5" and plan["settings"].get("effort") == "high",
   (sess.get("model"), plan["settings"].get("effort")))
ck("the crew's key is named by its file, never held", plan["settings"]["mcp_auth"] == {"server": "tares", "file": str(paths.token_file)}
   and FAKE_TOKEN not in json.dumps(plan), plan["settings"].get("mcp_auth"))
ck("the guard is planned as two locks: the file hook on this machine's kit, and what the callback needs",
   plan["settings"]["guard"]["hook"].startswith("tares hook copilot-guard --plugin-root ")
   and plan["settings"]["guard"]["mcp_servers"] == ["tares"] and plan["settings"]["guard"]["deadline"] == 10
   and plan["settings"]["permissions"] == {"mode": "manual"}, plan["settings"]["guard"])
plan2 = L.launch_plan(client(paths, env), REV, "reviewer", "", "", "", "", "")
ck("a later plan with no model and effort asked for names none, and is otherwise the same",
   "model" not in plan2["settings"]["session"] and "effort" not in plan2["settings"]
   and plan2["args"] == plan["args"] and plan2["env"]["HOME"] == plan["env"]["HOME"], plan2["settings"]["session"].keys())
tares.__exit__(None, None, None)
tares, paths, env = crew("claude_code", world={"launch": {"runtime": "somebody_elses", "command": [], "env": {}, "settings": {}}})
err = refusal(L.launch_plan, client(paths, env), REV, "reviewer", "", "", "", "", "")
ck("a launch for a runtime this version does not know is refused, never started as Claude Code",
   err and "'somebody_elses'" in err and "does not start" in err, err)
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("e. records from before, and who gets the key")
old = {ORCH: {"role": "orchestrator", "id": "abcd1234", "sessionId": "s-1", "status": "active"}}
tares, paths, env = crew(COPILOT, stations=old)
before = paths.crew_cfg.read_bytes()
ck("a station whose row names no runtime is Claude Code's, and so is its crew", proc.runtime(ORCH, paths) == "claude_code"
   and L.stations_runtime(paths) == "claude_code" and L.crew_runtime(paths) == "claude_code"
   and proc.layer(ORCH, paths) == "claude_code")
ck("its crew.json names no runtime, and reads as none", "runtime" not in json.loads(before) and L.recorded_crew_runtime(paths) == "")
plan = L.launch_plan(client(paths, env), REV, "reviewer", "", "", "", "sonnet", "high")
ck("it asks for Claude Code's launch by name and gets it, while the factory is on Copilot",
   "runtime=claude_code" in launches(tares)[-1] and plan.get("runtime") is None and "--bg" in plan["args"],
   (launches(tares)[-1], plan.get("args")))
L.record_crew_runtime(paths, COPILOT)
L.record_crew_runtime(paths, "claude_code")
ck("nothing writes a runtime on a crew whose stations are Claude Code's: crew.json is byte for byte as it was",
   paths.crew_cfg.read_bytes() == before)
tares.__exit__(None, None, None)

tares, paths, env = crew("claude_code")
before = paths.crew_cfg.read_bytes()
L.record_crew_runtime(paths, "claude_code")
L.record_crew_runtime(paths, "")
L.record_crew_runtime(paths, "Not A Name")
ck("a new crew on Claude Code is given no key either, nor is a name that is none",
   paths.crew_cfg.read_bytes() == before and not paths.events.exists())
L.record_crew_runtime(paths, "codex")
ck("a crew on Codex gets it at its first start", crew_cfg(paths).get("runtime") == "codex" and L.crew_runtime(paths) == "codex")
L.record_crew_runtime(paths, COPILOT)
ck("and it is written once: a later call for another runtime changes nothing", crew_cfg(paths).get("runtime") == "codex")
state.stations_put(ORCH, {"role": "orchestrator", "status": "active"}, paths)
ck("the stations' rows win over crew.json: a crew whose stations are Claude Code's is on Claude Code",
   L.crew_runtime(paths) == "claude_code" and L.recorded_crew_runtime(paths) == "codex")
tares.__exit__(None, None, None)

tares, paths, env = crew("claude_code", cfg={"runtime": "Robert'); DROP"})
ck("what crew.json holds under `runtime` that is no runtime's name reads as none",
   L.recorded_crew_runtime(paths) == "" and L.crew_runtime(paths) == "")
tares.__exit__(None, None, None)
ck("a crew home that is not there has no runtime", L.crew_runtime(CrewPaths.at(SCRATCH / "nowhere")) == "")

# ---------------------------------------------------------------------------------------------
print("f. the dispatch by runtime")
rows = {ORCH: {"role": "orchestrator", "status": "active"},
        REV: {"role": "reviewer", "status": "active", "runtime": "codex"},
        "crew-builder-1": {"role": "builder", "status": "active", "runtime": COPILOT},
        "crew-builder-2": {"role": "builder", "status": "active", "runtime": "somebody_elses"}}
tares, paths, env = crew("claude_code", stations=rows)
ck("a station on Claude Code, one on Codex and one on Copilot are answered by their own layer",
   proc.layer(ORCH, paths) == "claude_code" and proc.layer(REV, paths) == "codex"
   and proc.layer("crew-builder-1", paths) == COPILOT and proc.LAYERS == ("claude_code", "codex", COPILOT))
ck("a Codex station that has no server is down, by Codex's layer", proc.is_alive(REV, paths=paths) is False
   and proc.attached(REV, paths) is False)
ck("a Copilot station that has no server and no controller is down, by Copilot's layer",
   proc.is_alive("crew-builder-1", paths=paths) is False and proc.attached("crew-builder-1", paths) is False)
err = refusal(proc.layer, "crew-builder-2", paths)
ck("one on a runtime this version does not know is refused by name and left as it is, with what to do",
   err and "'somebody_elses'" in err and "left as it is" in err and "update Tares" in err, err)
for name, fn in (("is_alive", lambda s: proc.is_alive(s, paths=paths)), ("attached", lambda s: proc.attached(s, paths)),
                 ("at_rest", lambda s: proc.at_rest(s, paths=paths)), ("between_turns", lambda s: proc.between_turns(s, paths=paths)),
                 ("quiet", lambda s: proc.quiet(s, paths=paths)), ("station_updated", lambda s: proc.station_updated(s, paths))):
    ck(f"{name} is never answered by Claude Code's layer for it, and Copilot's layer answers for its own",
       refusal(fn, "crew-builder-2") is not None and refusal(fn, "crew-builder-1") is None)
ck("on_copilot says which station is Copilot's", proc.on_copilot("crew-builder-1", paths) and not proc.on_copilot(REV, paths)
   and not proc.on_copilot(ORCH, paths))
tares.__exit__(None, None, None)
st = "crew-builder-2"
tares, paths, env = crew("claude_code", stations={st: {"role": "builder", "status": "active", "runtime": "somebody_elses"}})
before = paths.stations.read_bytes()
for cmd, fn in (("restart", lifecycle.cmd_restart), ("retire", lifecycle.cmd_retire)):
    code, out, err = run(fn, [cmd, st])
    ck(f"{cmd} of a station on somebody_elses is refused, with no claude asked for, and its row stays",
       code == 1 and "left as it is" in err and "claude not found" not in err
       and paths.stations.read_bytes() == before, (code, err[-300:]))
tares.__exit__(None, None, None)
st = "crew-builder-1"
tares, paths, env = crew("claude_code", stations={st: {"role": "builder", "status": "active", "runtime": COPILOT}})
before = paths.stations.read_bytes()
code, out, err = run(lifecycle.cmd_restart, ["restart", st])
ck("restart of a Copilot station goes to Copilot's start, which stops for the copilot this machine lacks: no "
   "claude asked for, and its row stays", code == 1 and "copilot not found on PATH" in err
   and "claude not found" not in err and paths.stations.read_bytes() == before, (code, err[-300:]))
code, out, err = run(lifecycle.cmd_retire, ["retire", st])
ck("retire of a Copilot station that is not running retires it, with no claude asked for",
   code == 0 and "claude not found" not in err and state.stations_get(st, "status", paths=paths) == "retired",
   (code, err[-300:]))
tares.__exit__(None, None, None)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
