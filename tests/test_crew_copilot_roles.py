"""The orchestrator, the reviewer and their helpers on GitHub Copilot CLI (TR-1889).

A crew's orchestrator and reviewer run against tests/factory/fake_copilot.py and tests/factory/fake_copilot_sdk.py
and a fake Tares. The stand-in model does what a prompt's STEP lines say, so what is tested here is the factory's
part: who wakes a station and when, what a helper's DONE does, what the record says of a review, what a second
look is, and what the crew does with the challenger. What a real model makes of it is the smoke run
(scripts/copilot_crew_smoke.py, run by hand).

 a. a project handed over wakes the orchestrator: the watch's idle wake runs on a Copilot crew, whatever the
    idle_wake setting; its first look only sets what it knows; a hand-over and a ready ticket are handed to the
    orchestrator as one turn of the same conversation, once, however many rounds follow; a wake that finds it in
    a turn is not handed into it, and comes after the turn, once; a takeover the person's command handed at once
    is not handed again by the watch;
 b. a builder is spawned once: a second spawn of the same builder is refused and starts nothing;
 c. a helper: spawned under the reviewer on Copilot, it reads the reviewer's manual, is told to send DONE with
    the Tares tool, and its DONE reaches the reviewer as one turn, once;
 d. a review loop: the reviewer asks for changes on one head and passes the next; each `record_review` call
    reaches Tares with its head and verdict, and the record names the model that made it, which with Copilot's
    own choice of model need not be the station's;
 e. a second look on Copilot: a fresh `copilot -p` session of its own (a new id each time, never the
    reviewer's), that writes, runs and reaches nothing, on the model named for it; the answer's first line
    names the session and the model that answered; it never starts a third;
 f. the challenger, deferred on Copilot: not asked in setup, not offered in the console, said when a person's
    own setting turns it on, and a crew whose team requires it is not started.

Run: python tests/test_crew_copilot_roles.py
"""
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: no station starts on GitHub Copilot CLI there\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcor-")).resolve()
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "FAKE_COPILOT",
                                                  "CLAUDE", "CODEX", "COPILOT", "GIT_", "GH_"))]:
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
                  FACTORY_MACHINE="test-box", GIT_CONFIG_GLOBAL=str(SCRATCH / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                  PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))   # no claude, no codex
(SCRATCH / "gitconfig").write_text("[user]\n\tname = Builder\n\temail = builder@example.invalid\n[init]\n\tdefaultBranch = main\n")
COPILOT = BIN / "copilot"
COPILOT.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n')
COPILOT.chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
# A stand-in for one `copilot -p` second look: it keeps how it was called and what it was asked, and answers as
# `--output-format json` does (one event a line), naming the session it was given and a model of its own choice.
LOOK = BIN / "copilot-look"
LOOK.write_text(f'''#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOOK_LOG"], "a") as f:
    f.write(json.dumps({{"args": args, "cwd": os.getcwd(), "nested": os.environ.get("TARES_SECOND_LOOK"),
                         "stdin_tty": sys.stdin.isatty(), "stdin": sys.stdin.read()}}) + "\\n")
if os.environ.get("FAKE_LOOK_FAIL"):
    sys.exit(3)
sid = args[args.index("--session-id") + 1]
model = os.environ.get("FAKE_LOOK_MODEL") or (args[args.index("--model") + 1] if "--model" in args else "fake-default")
for ev in ({{"type": "session.start", "data": {{"sessionId": sid, "selectedModel": model}}}},
           {{"type": "assistant.message_delta", "data": {{"deltaContent": "Fin"}}}},
           {{"type": "assistant.usage", "data": {{"model": model}}}},
           {{"type": "assistant.message", "data": {{"content": "Finding 2 stands; finding 1 does not: the test covers it.",
                                                   "model": model}}}}):
    print(json.dumps(ev))
''')
LOOK.chmod(0o755)
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares import factory_setup as fs  # noqa: E402
from tares import session_copilot as cell  # noqa: E402
from tares.crew import codex_mail as box  # noqa: E402
from tares.crew import copilot_record as rec  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew import doctor, idle_wake, person, role_text, second_look, state, stations, up, watch  # noqa: E402
from tares.crew.client import TaresClient, settings_missing  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
from tares.screens import factory_settings as fset  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-roles-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def run(fn, argv, env=None, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ) if env is None else env, **kw)
    return code, out.getvalue(), err.getvalue()


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def pids(paths, *names):
    for s in names or (ORCH, REV):
        STARTED.update(p for p in (cs.info(paths, s).get("pid"), cs.controller(paths, s).get("pid")) if p)


def until(cond, wait=20.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def history(paths, station):
    file = Path(cs.info(paths, station)["home"]) / "session-state" / cs.session_id(paths, station) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def prompts(paths, station):
    """The turns the station was handed, in order: their text."""
    return [e["data"].get("content") or "" for e in history(paths, station) if e["type"] == "user.message"]


def got(paths, station, words):
    return [t for t in prompts(paths, station) if words in t]


def rest(paths, *names):
    return all(until(lambda s=s: cs.at_rest(paths, s)) for s in names or (ORCH, REV))


def step_of(tool, **args):
    return "STEP " + json.dumps({"tool": tool, "args": args})


def bash(command):
    return step_of("bash", command=command)


def events(paths, kind):
    try:
        lines = [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []
    return [e for e in lines if e.get("event") == kind]


def watch_round(paths):
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


def wake_round(paths):
    """One round of the idle wake alone, as the watch runs it on this crew; what it said."""
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(err):
        idle_wake.step(paths, env=dict(os.environ))
    return err.getvalue()


def crew(world=None):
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


_n = [0]

# ---------------------------------------------------------------------------------------------
print("a. a project handed over wakes the orchestrator")
REPO = SCRATCH / "shop"
git("init", "-q", str(REPO))
(REPO / "README").write_text("shop\n")
git("add", ".", cwd=REPO)
git("commit", "-q", "-m", "start", cwd=REPO)
WORK = {"ready": []}
tares, paths = crew({"settings": {"autonomy": "L3-review", "builders_max": 2, "releaser": False, "challenger": False},
                     "routes": {"/api/crew/my-work": [200, WORK]}})
ck("the idle wake is one of a Copilot crew's steps", "idle_wake" in watch.COPILOT_STEPS)
for name in ("orchestrator", "reviewer"):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", name])
    ck(f"the {name} starts on Copilot", code == 0 and state.stations_get(f"crew-{name}", "runtime", paths=paths) == "github_copilot",
       err[-400:])
pids(paths)
rest(paths)
told = state.read_json(paths.station_file(ORCH, "settings.json"), {})
content = ((told.get("session") or {}).get("system_message") or {}).get("content", "")
ck("the orchestrator's session holds its manual on Copilot, and its first turn says it is woken",
   content.endswith(role_text.manual(KIT, role_text.COPILOT, "orchestrator").rstrip())
   and "The factory wakes you when there is work" in prompts(paths, ORCH)[0], prompts(paths, ORCH)[:1])
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    ck("the crew's idle_wake setting is off, and it is on for a Copilot station all the same",
       c.crew_settings().get("idle_wake") is False and idle_wake.state_for(c, paths, ORCH) == "on")
session = cs.session_id(paths, ORCH)
turns = len(prompts(paths, ORCH))
said = wake_round(paths)
ck("the first look only sets what it knows: no turn", len(prompts(paths, ORCH)) == turns and not events(paths, "idle_wake"), said)
tares.world["projects"].append({"id": "p-shop", "name": "shop", "autonomy": "L3-review",
                                "repos": [{"name": "acme/shop", "path": str(REPO)}]})
WORK["ready"] = [{"project": "shop", "ticket": "T-1"}]
said = wake_round(paths)
ck("a hand-over with a ready ticket: the orchestrator is handed one turn that names both",
   until(lambda: len(got(paths, ORCH, "project shop was handed over")) == 1)
   and "ticket T-1 of shop is ready to start" in got(paths, ORCH, "project shop was handed over")[0]
   and "Run the whole Tick section of your manual" in got(paths, ORCH, "project shop was handed over")[0], (said, prompts(paths, ORCH)))
ck("in the same conversation, and the crew's events say it once", cs.session_id(paths, ORCH) == session
   and len(events(paths, "idle_wake")) == 1, events(paths, "idle_wake"))
rest(paths)
for _ in range(3):
    wake_round(paths)
rest(paths)
ck("later rounds (a retry of the same hand-over) hand it no second time",
   len(got(paths, ORCH, "project shop was handed over")) == 1 and len(got(paths, ORCH, "T-1")) == 1
   and len(events(paths, "idle_wake")) == 1, (len(got(paths, ORCH, "T-1")), events(paths, "idle_wake")))
began, gate = SCRATCH / "began-a", SCRATCH / "gate-a"
d = cs.hand(paths, ORCH, bash(f"touch {began}; while [ ! -f {gate} ]; do sleep 0.05; done"))
until(began.exists)
WORK["ready"] = [{"project": "shop", "ticket": "T-1"}, {"project": "shop", "ticket": "T-2"}]
said = wake_round(paths)
ck("new work while the orchestrator is in a turn: nothing is handed into the turn",
   cs.turn_state(paths, ORCH) == "working" and not got(paths, ORCH, "T-2") and not any("T-2" in p.read_text() for p in cs.pending(paths, ORCH))
   and len(events(paths, "idle_wake")) == 1, (said, cs.turn_state(paths, ORCH)))
gate.write_text("1")
until(lambda: cs.last_states(cs.journal(paths, ORCH)).get(d) == "done")
rest(paths)
said = wake_round(paths)
ck("the next round, with the turn over, hands it the new ticket alone", until(lambda: len(got(paths, ORCH, "T-2")) == 1)
   and "T-1" not in got(paths, ORCH, "T-2")[0] and cs.session_id(paths, ORCH) == session, (said, got(paths, ORCH, "T-2")))
rest(paths)
wake_round(paths)
rest(paths)
ck("and only once", len(got(paths, ORCH, "T-2")) == 1, got(paths, ORCH, "T-2"))
# a takeover: `tares factory session` hands the release at once; the watch's wake for it is told already
tares.world["releasing"] = [{"id": "p-shop", "name": "shop"}]
tares.world["projects"] = []
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    line = person.copilot_takeover_turn(c, "p-shop", "shop")
ck("a takeover the person's command hands at once", "handed the takeover of shop as its next turn" in line
   and until(lambda: len(got(paths, ORCH, "project shop was taken over, release it")) == 1), (line, prompts(paths, ORCH)[-1:]))
rest(paths)
said = wake_round(paths)
rest(paths)
wake_round(paths)
rest(paths)
ck("is not handed a second time by the watch's wake for it",
   len(got(paths, ORCH, "was taken over, release it")) == 1, (said, got(paths, ORCH, "taken over")))
# the watch plans a wake for a takeover, the person's command hands the release before the watch sends its
# plan: the watch looks again where it hands (copilot_station.deliveries) and hands nothing of it
from tares.crew import proc  # noqa: E402
BIN = proc.binary(dict(os.environ), paths)
tares.world["releasing"] = [{"id": "p-shop", "name": "shop"}, {"id": "p-bar", "name": "bar"}]
heard = []
with TaresClient(paths, dict(os.environ), say=heard.append) as c:
    planned = idle_wake.plan(c, paths, ORCH, claude_bin=BIN)
    line = person.copilot_takeover_turn(c, "p-bar", "bar")
    until(lambda: len(got(paths, ORCH, "project bar was taken over, release it")) == 1)
    rest(paths)   # the release is done, and the orchestrator between turns: the plan would be handed
    out = io.StringIO()
    with redirect_stderr(out), redirect_stdout(out):
        idle_wake.send(c, paths, planned, claude_bin=BIN)
rest(paths)
ck("the watch planned the takeover's wake, the person's command handed it first: the watch's plan hands "
   "nothing more, and the orchestrator is told of it once",
   planned and "rl:p-bar" in [x["key"] for x in planned.get("new") or []]
   and "handed the takeover of bar as its next turn" in line
   and until(lambda: len(got(paths, ORCH, "project bar was taken over, release it")) == 1)
   and len(got(paths, ORCH, "project bar was taken over, release it")) == 1
   and any("on its way to it already" in h for h in heard), (planned, line, heard, got(paths, ORCH, "bar")))
wake_round(paths)
rest(paths)
ck("  nor does a later round", len(got(paths, ORCH, "project bar was taken over, release it")) == 1,
   got(paths, ORCH, "bar"))
# the other way round: a wake of the watch's that carries the takeover waits in the inbox (the orchestrator is
# in a turn) when the person's command looks: the command finds it and hands nothing
began, gate = SCRATCH / "began-r", SCRATCH / "gate-r"
d = cs.hand(paths, ORCH, bash(f"touch {began}; while [ ! -f {gate} ]; do sleep 0.05; done"))
until(began.exists)
cs.hand(paths, ORCH, "There is work: project baz was taken over, release it. Woke on: rl:p-baz.", kind="prompt",
        keys=["rl:p-baz"])
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    line = person.copilot_takeover_turn(c, "p-baz", "baz")
gate.write_text("1")
until(lambda: cs.last_states(cs.journal(paths, ORCH)).get(d) == "done")
rest(paths)
ck("a wake of the watch's that carries the takeover is on its way: the person's command hands no second "
   "release", "on its way as its next turn already" in line
   and until(lambda: len(got(paths, ORCH, "project baz was taken over, release it")) == 1)
   and len(got(paths, ORCH, "baz was taken over")) == 1, (line, got(paths, ORCH, "baz")))
# the person's command read the project as being released, then the watch's release turn for it ended (its wake
# told, the crew released it) before the command hands: nothing is on its way any more, and the command asks
# Tares again where it hands, and hands no second release
tares.world["releasing"] = [{"id": "p-qux", "name": "qux"}]
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    still = person.match_project("qux", person.releasing_projects(c))
w = cs.hand(paths, ORCH, "There is work: project qux was taken over, release it. Woke on: rl:p-qux.", kind="prompt",
            keys=["rl:p-qux"])
until(lambda: cs.last_states(cs.journal(paths, ORCH)).get(w) == "done")
rest(paths)
state.wake_update(ORCH, {"seen": (state.wake_read(ORCH, paths)["seen"] or []) + ["rl:p-qux"]}, paths)
# another project still being released, whose name reads the same as qux's (Tares always sends the list)
tares.world["releasing"] = [{"id": "p-other", "name": "Qux"}]
handed = len(events(paths, "takeover-handed"))
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    line = person.copilot_takeover_turn(c, "p-qux", "qux")
rest(paths)
ck("the watch's release turn ended after the person's command read the project as being released: the "
   "command asks Tares again, by the project's id (another being released, named alike, is not it), and hands "
   "no second release", still is not None
   and "has released qux already" in line and not any("qux" in p.read_text() for p in cs.pending(paths, ORCH))
   and len(got(paths, ORCH, "qux was taken over")) == 1 and len(events(paths, "takeover-handed")) == handed,
   (line, got(paths, ORCH, "qux")))
# and while Tares still lists it, with the watch's turn over, the command hands it (that turn may not have
# released it yet)
tares.world["releasing"] = [{"id": "p-qux", "name": "qux"}]
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    line = person.copilot_takeover_turn(c, "p-qux", "qux")
ck("  while Tares still lists it as being released, the command hands it",
   "handed the takeover of qux as its next turn" in line
   and until(lambda: len(got(paths, ORCH, "project qux was taken over, release it")) == 2), (line, got(paths, ORCH, "qux")))
rest(paths)

# ---------------------------------------------------------------------------------------------
print("b. a builder is spawned once")
tares.world["projects"] = [{"id": "p-shop", "name": "shop", "autonomy": "L3-review",
                            "repos": [{"name": "acme/shop", "path": str(REPO)}]}]
TASK = "T-1: add a greeting to the README."
code, out, err = run(stations.cmd_spawn, ["spawn", "builder", "shop", "t-1", str(REPO), TASK])
BUILDER = "shop-build-t-1"
pids(paths, BUILDER)
ck("the orchestrator's spawn starts the builder on Copilot", code == 0
   and state.stations_get(BUILDER, "runtime", paths=paths) == "github_copilot" and until(lambda: cs.at_rest(paths, BUILDER)),
   err[-400:])
first_session = cs.session_id(paths, BUILDER)
code2, out2, err2 = run(stations.cmd_spawn, ["spawn", "builder", "shop", "t-1", str(REPO), TASK])
ck("the same spawn again is refused and says to message it: the same builder, the same conversation, one turn",
   code2 == 1 and f"{BUILDER} is already running; message it instead" in err2 and cs.session_id(paths, BUILDER) == first_session
   and len(got(paths, BUILDER, TASK)) == 1, (code2, err2[-300:], len(got(paths, BUILDER, TASK))))

# ---------------------------------------------------------------------------------------------
print("c. a helper returns its result to the station it works for")
HELP_TASK = "Read the diff of PR 7 and list what touches the parser."
code, out, err = run(stations.cmd_spawn, ["spawn", "helper", REV, "parser", HELP_TASK])
rows = state.stations_load(paths)
HELPER = next((n for n, r in rows.items() if isinstance(r, dict) and r.get("role") == "helper"), "")
pids(paths, HELPER)
ck("the reviewer's helper starts on Copilot", code == 0 and HELPER and rows[HELPER].get("runtime") == "github_copilot"
   and until(lambda: cs.at_rest(paths, HELPER)), (code, err[-400:], rows.get(HELPER)))
told = state.read_json(paths.station_file(HELPER, "settings.json"), {})
content = ((told.get("session") or {}).get("system_message") or {}).get("content", "")
ck("it reads the reviewer's manual on Copilot: it follows its parent's rules",
   content.startswith("You are a tares-factory station: role helper")
   and content.endswith(role_text.manual(KIT, role_text.COPILOT, "reviewer").rstrip()), content[:200])
first = (prompts(paths, HELPER) or [""])[0]
ck("its first turn carries the task and says to send DONE to the reviewer with the Tares tool",
   HELP_TASK in first and f"send {REV} DONE with the Tares tool `send_to_station`" in first, first[:500])
DONE = "DONE parser: parse.py and lexer.py change; the tests cover both."
d = cs.hand(paths, HELPER, step_of("tares-send_to_station", to=REV, message=DONE))
until(lambda: cs.last_states(cs.journal(paths, HELPER)).get(d) == "done")
call = [e for e in tares.log if e.get("tool") == "send_to_station" and e.get("x-tares-station") == HELPER]
ck("the helper's call reaches Tares as the helper's, on Copilot", len(call) == 1
   and call[0].get("x-tares-runtime") == "github_copilot" and (call[0].get("arguments") or {}).get("to") == REV, call)
rest(paths, REV)
said = watch_round(paths)
ck("the watch hands the reviewer the DONE as one turn that names the helper",
   until(lambda: len(got(paths, REV, DONE)) == 1) and f"--- from {HELPER} at " in got(paths, REV, DONE)[0], (said, prompts(paths, REV)[-1:]))
rest(paths, REV)
for _ in range(2):
    watch_round(paths)
rest(paths, REV)
ck("once", len(got(paths, REV, DONE)) == 1 and not box.waiting(paths, REV), got(paths, REV, DONE))

# ---------------------------------------------------------------------------------------------
print("d. a review loop: changes asked for on one head, the corrected head passed")
LS.MCP_TOOLS.append({"name": "record_review", "description": "Record a review of a PR head.",
                     "inputSchema": {"type": "object", "properties": {
                         "ticket": {"type": "string"}, "head": {"type": "string"}, "verdict": {"type": "string"},
                         "findings": {"type": "array"}}}})
tares.world["mcp_tool"] = json.dumps({"recorded": True})
H1 = git("rev-parse", "HEAD", cwd=REPO)
(REPO / "README").write_text("shop\nhello\n")
git("commit", "-q", "-am", "greeting, corrected", cwd=REPO)
H2 = git("rev-parse", "HEAD", cwd=REPO)
d1 = cs.hand(paths, REV, step_of("tares-record_review", ticket="T-1", head=H1, verdict="changes",
                                 findings=[{"title": "no test for the greeting"}]))
until(lambda: cs.last_states(cs.journal(paths, REV)).get(d1) == "done")
d2 = cs.hand(paths, REV, step_of("tares-record_review", ticket="T-1", head=H2, verdict="pass", findings=[]))
until(lambda: cs.last_states(cs.journal(paths, REV)).get(d2) == "done")
reviews = [e.get("arguments") or {} for e in tares.log if e.get("tool") == "record_review" and e.get("x-tares-station") == REV]
ck("both reviews reach Tares, each with the head it is of: changes asked on the first, the corrected one passed",
   [(r.get("head"), r.get("verdict")) for r in reviews] == [(H1, "changes"), (H2, "pass")], reviews)
rest(paths, REV)
watch_round(paths)
starts = [f for f in tares.world["ingested"] if f.get("kind") == "start" and f.get("tool") == "mcp__tares__record_review"
          and f.get("station") == REV]
ck("the record has both calls, each naming the model the session answered with",
   len(starts) == 2 and all(f.get("model") == "fake" for f in starts), [(f.get("tool"), f.get("model")) for f in starts])
lines = [ln for ln in cell.session_lines(tares.world["ingested"]) if ln.get("type") == "assistant"
         and any(c.get("name") == "mcp__tares__record_review" for c in (ln.get("message") or {}).get("content") or [])]
ck("and Tares reads each review's call with that model", len(lines) == 2
   and all(ln["message"]["model"] == "fake" for ln in lines), [ln.get("message", {}).get("model") for ln in lines])
# Copilot may answer with a model other than the station's (its own choice, or the account's): the record keeps
# the one each reply names, call by call
SID = "s-auto"
fake_lines = [
    {"type": "session.start", "s": SID, "at": "2026-12-09T10:00:00Z", "data": {"sessionId": SID, "selectedModel": "auto"}},
    {"type": "assistant.usage", "s": SID, "at": "2026-12-09T10:00:01Z", "data": {"model": "claude-sonnet-4.6"}},
    {"type": "tool.execution_start", "s": SID, "at": "2026-12-09T10:00:02Z",
     "data": {"toolCallId": "c1", "toolName": "record_review", "mcpServerName": "tares",
              "arguments": {"head": H1, "verdict": "changes"}}},
    {"type": "assistant.usage", "s": SID, "at": "2026-12-09T10:05:01Z", "data": {"model": "gpt-5.2"}},
    {"type": "tool.execution_start", "s": SID, "at": "2026-12-09T10:05:02Z",
     "data": {"toolCallId": "c2", "toolName": "record_review", "mcpServerName": "tares",
              "arguments": {"head": H2, "verdict": "pass"}}},
]
out, _ = rec.facts(fake_lines, rec.new_sent(), {"station": REV, "role": "reviewer", "model": "claude-opus-4.6"})
made = [(f.get("arguments", {}).get("head"), f.get("model")) for f in out if f.get("kind") == "start"]
ck("a review is stamped with the model that made it, not the station's configured one",
   made == [(H1, "claude-sonnet-4.6"), (H2, "gpt-5.2")], made)
quiet, _ = rec.facts(fake_lines[2:3], rec.new_sent(), {"station": REV})
ck("a call before any reply names a model carries none (never a guess)",
   [f.get("model") for f in quiet if f.get("kind") == "start"] == [None], quiet)

# ---------------------------------------------------------------------------------------------
print("e. a second look on Copilot is a fresh session")
DRAFT = SCRATCH / "draft.md"
DRAFT.write_text(f"Diff of {H2}. Findings: 1. no test for the greeting. 2. README ends without a newline.\n")
LOG = SCRATCH / "looks.jsonl"
env = {**os.environ, "COPILOT_BIN": str(LOOK), "FAKE_LOOK_LOG": str(LOG), "FACTORY_CREW_HOME": str(paths.home),
       "FACTORY_STATION": REV, "FACTORY_ROLE": "reviewer"}
state.stations_put(REV, {"model": "claude-opus-4.6"}, paths)
code, out, err = run(second_look.cmd_second_look, ["second-look", "--file", str(DRAFT), "--dir", str(REPO)], env)
call1 = json.loads(LOG.read_text().splitlines()[-1])
a = call1["args"]
sid1 = a[a.index("--session-id") + 1]
ck("it runs `copilot -p` once, in the folder named, with the file named and nothing of the caller's conversation",
   code == 0 and a[0] == "-p" and str(DRAFT) in a[1] and Path(call1["cwd"]).resolve() == REPO
   and "--resume" not in a and "--continue" not in a and not call1["stdin_tty"] and call1["stdin"] == "", (code, err, call1))
ck("as a new session of its own: a new id, never the reviewer's", str(uuid.UUID(sid1)) == sid1
   and sid1 != cs.session_id(paths, REV), sid1)
denied = [a[i + 1] for i, x in enumerate(a) if x == "--deny-tool"]
ck("it writes, runs and reaches nothing, asks nobody, and loads no MCP server or instructions of anyone's",
   denied == ["write", "shell", "memory", "url"] and "--no-ask-user" in a and "--disable-builtin-mcps" in a
   and a[a.index("--disable-mcp-server") + 1] == "tares" and "--no-custom-instructions" in a
   and a[a.index("--output-format") + 1] == "json" and "--allow-all-tools" not in a and "--allow-tool" not in a, a)
ck("it never starts a third: the look runs with TARES_SECOND_LOOK set", call1["nested"] == "1")
ck("on the model the reviewer was started on, when the crew names none", a[a.index("--model") + 1] == "claude-opus-4.6", a)
first_line = out.splitlines()[0] if out else ""
ck("the answer's first line names the session and the model that answered, and what was asked for",
   first_line == (f"Second look: a separate GitHub Copilot CLI session {sid1}, started fresh for this look, read-only; "
                  "answered by claude-opus-4.6 (asked for claude-opus-4.6, the model you were started on). "
                  "Not a second model unless that names one.")
   and "Finding 2 stands; finding 1 does not" in out and "Fin\n" not in out, out[:500])
cfg = state.read_json(paths.crew_cfg, {})
cfg.setdefault("stations", {}).setdefault("reviewer", {})["second_look_model"] = "gpt-5.2"
paths.crew_cfg.write_text(json.dumps(cfg))
code, out, err = run(second_look.cmd_second_look, ["second-look", "--file", str(DRAFT), "--dir", str(REPO)],
                     {**env, "FAKE_LOOK_MODEL": "gpt-5.2-mini"})
a2 = json.loads(LOG.read_text().splitlines()[-1])["args"]
sid2 = a2[a2.index("--session-id") + 1]
ck("the second look of the corrected commit is a fresh session again, on the model the crew names for it",
   code == 0 and sid2 != sid1 and a2[a2.index("--model") + 1] == "gpt-5.2", (sid1, sid2, a2))
ck("and when Copilot answers with another model, it says that one, never the one asked for as if it answered",
   f"session {sid2}" in out and "answered by gpt-5.2-mini (asked for gpt-5.2, the model named for this look)" in out, out[:400])
code, out, err = run(second_look.cmd_second_look, ["second-look", "--file", str(DRAFT)], {**env, "TARES_SECOND_LOOK": "1"})
ck("a look inside a look is refused", code == 1 and "a second look does not start another one" in err, err)
code, out, err = run(second_look.cmd_second_look, ["second-look", "--file", str(DRAFT)], {**env, "FAKE_LOOK_FAIL": "1"})
ck("a look that fails says so, with Copilot's exit code", code == 1 and "copilot exited 3" in err, err)
ck("a caller that is no station of a crew is not sent to Copilot", second_look.on_copilot(env) is True
   and second_look.on_copilot({k: v for k, v in env.items() if k != "FACTORY_STATION"}) is False)
ck("a look whose replies name no model says so, never the one it was asked to use",
   second_look.copilot_answer(json.dumps({"type": "session.start", "data": {"sessionId": "s1", "selectedModel": "auto"}}) + "\n"
                              + json.dumps({"type": "assistant.message", "data": {"content": "ok"}}), "s0") == ("ok", "", "s1")
   and "the model that answered is not known" in second_look.said_copilot("", "default", "", "s1"))
ck("text that is not JSON lines is the answer itself", second_look.copilot_answer("plain words\n", "sid-x") == ("plain words", "", "sid-x"))

# ---------------------------------------------------------------------------------------------
print("f. the challenger is deferred on Copilot")
ANSWERED = {"autonomy": "L3-review", "releaser": False, "builders_max": 2}
ck("setup does not ask a Copilot crew for it", settings_missing({**ANSWERED, "challenger": None}, codex=True) == []
   and fs.missing_settings({**ANSWERED, "challenger": None}, codex=True) == [])
ck("the console does not offer it on Copilot, and says what a setting that turns it on means",
   fset.challenger_note("github_copilot", False, False) is None
   and "a GitHub Copilot CLI crew has no second check: the crew's reviewer is the only check" in
   (fset.challenger_note("github_copilot", True, False) or "")
   and "so yours does not start on GitHub Copilot CLI" in (fset.challenger_note("github_copilot", True, True) or ""))
tsx = (ROOT / "ui" / "src" / "editions" / "factory" / "CrewAutonomy.tsx").read_text()
ck("(the Settings page hides the switch for both runtimes without one)",
   'data.runtime !== "codex" && data.runtime !== "github_copilot" ?' in tsx)
for pid in sorted(STARTED):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
STARTED.clear()
tares.__exit__()
WARNED = "no challenger runs on a GitHub Copilot CLI crew: the crew reviewer is the only check before the merge gate"
REFUSED = "your team requires the challenger"
tares, paths = crew({"settings": {**ANSWERED, "challenger": True, "team_requires": []}})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "reviewer"])
pids(paths, REV)
ck("a person's own setting turns it on: crew up says once that none runs, and starts",
   code == 0 and err.count(WARNED) == 1 and "Settings, Second check" in err and "second look" not in err.lower(), err[-700:])
d = doctor.Doctor(dict(os.environ), paths, root=str(KIT))
with redirect_stderr(io.StringIO()):
    by = {c.id: c for c in d.collect()}
ck("doctor warns the same", by.get("challenger") is not None and by["challenger"].level == "warn"
   and WARNED in by["challenger"].message, by.get("challenger"))
for pid in sorted(STARTED):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
STARTED.clear()
tares.__exit__()
tares, paths = crew({"settings": {**ANSWERED, "challenger": True, "team_requires": ["challenger"]}})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("a team that requires it: crew up refuses before any station starts, and says the team can use Claude Code",
   code == 1 and REFUSED in err and "no challenger runs on a GitHub Copilot CLI crew" in err
   and "use Claude Code to meet the requirement" in err and not state.stations_load(paths), err[-600:])
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "--json"])
doc = json.loads(out) if out.strip() else {}
ck("with --json it is the error team_requires_challenger", code == 1
   and doc.get("error", {}).get("code") == "team_requires_challenger", out[:400])
d = doctor.Doctor(dict(os.environ), paths, root=str(KIT))
with redirect_stderr(io.StringIO()):
    by = {c.id: c for c in d.collect()}
ck("doctor says the same, as a FIX", by.get("challenger") is not None and by["challenger"].level == "fix"
   and REFUSED in by["challenger"].message, by.get("challenger"))
tares.__exit__()

for pid in sorted(STARTED):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
