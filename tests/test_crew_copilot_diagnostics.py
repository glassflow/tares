"""What a crew on GitHub Copilot CLI is asked before it starts, and what its status and its doctor say (TR-1883).

Against the stand-in Copilot CLI and SDK (tests/factory/fake_copilot.py, fake_copilot_sdk.py) and the fake
Tares; no Claude Code and no Codex on the machine. The real CLI's answers for nobody signed in were measured
on Copilot CLI 1.0.119 (tares/crew/copilot_account.py says them); the stand-in gives the same.

 a. `crew up` asks before it writes: without the SDK, with a `copilot` that is too old, and with a Copilot
    that finds no sign-in when it is started as a station's server is, it is refused with what to do, and
    nothing of the crew is written: crew.json as it was, no station, no launch kept, no event, no request to
    the cell that changes anything. The server that was started to be asked is gone, with its folder. A
    Copilot that runs offline on a provider of its own needs no sign-in. One that could not be asked stops
    nothing: it is said, and the station's own start says what is wrong;
 b. a station's start on a crew recorded on Copilot asks the machine before the launch the cell gives is
    kept; a station that runs has its own server's word on the sign-in and the model its session asks;
 c. `status`, `roster`, `attach` and `runtime` of a Copilot crew: no `claude` is looked for; the runtime line
    with the version (and the one the contract was measured on when it differs); each station's state from
    its controller, the model its session asks, and why it does no work when it is not a person's answer
    (not signed in, Tares does not take it, the account's limit); as JSON the crew's and each station's
    runtime are `github_copilot`;
 d. `doctor` of a Copilot crew: nothing of Claude Code's; the machine (preview, platform, SDK, program and
    version, sign-in as a station runs it), the models a role is set to (one the account does not have, one
    its organisation switched off), the kit's guard, and each station's rows (its two halves, its own
    sign-in, its guard, its way to Tares); a sign-in that goes and comes back is an event of the crew's.

Run: python tests/test_crew_copilot_diagnostics.py
"""
import glob
import io
import json
import os
import signal
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":   # what Windows does is in test_crew_copilot_windows.py and test_crew_copilot_windows_live.py
    print("skipped on Windows: the fake copilot is a script\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tccd-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "FAKE_COPILOT",
                                                  "CLAUDE", "CODEX", "COPILOT", "GH_", "GITHUB_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
TMP = SCRATCH / "tmp"     # the machine's temporary folder, this run's own: what a probe leaves behind is seen
TMP.mkdir()
tempfile.tempdir = str(TMP)
ACCOUNT = SCRATCH / "account.json"   # the sign-in the stand-in reports; no such file: its own account, signed in
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"), TMPDIR=str(TMP),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", TARES_FAKE_COPILOT_SDK=str(HERE / "factory" / "fake_copilot_sdk.py"),
                  TARES_FAKE_COPILOT_SESSION=json.dumps({"permissions": {"mode": "allow-all"}}),
                  FAKE_COPILOT_ACCOUNT=str(ACCOUNT), TARES_COPILOT_ACCOUNT_EVERY="0.3", TARES_COPILOT_MCP_RETRY="0.3",
                  PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))   # no claude, no codex
COPILOT = BIN / "copilot"
COPILOT_TEXT = f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n'


def copilot_is(text=COPILOT_TEXT):
    """Put a `copilot` on the machine: the stand-in, or the script given."""
    COPILOT.write_text(text)
    COPILOT.chmod(0o755)


copilot_is()
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_account as account  # noqa: E402
from tares.crew import copilot_sdk, doctor, doctor_copilot, lifecycle, runtime_cmd, state, up, views  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-diagnostics-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
RUNTIME = "github_copilot"
_n = [0]
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)
SIGNED_OUT = {"auth": {"isAuthenticated": False, "statusMessage": "Not authenticated"}}


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def crew(world=None, cfg=None):
    """A fresh crew home with no station, and a fake Tares whose runtime slot holds Copilot: (tares, paths)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN, "crew": cfg or {}})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": RUNTIME, **(world or {})})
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


def refusal(fn, *a, **kw):
    try:
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            fn(*a, **kw)
    except CrewError as e:
        return str(e)
    return None


def until(cond, wait=20.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def pids(paths, station=REV):
    server, ctl = cs.info(paths, station).get("pid"), cs.controller(paths, station).get("pid")
    STARTED.update(p for p in (server, ctl) if p)
    return server, ctl


def start(paths, station="reviewer"):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", station])
    pids(paths)
    return code, err


def written(paths, tares, before):
    """What a refused `crew up` left behind, [] when nothing: each thing by name."""
    left = []
    if paths.crew_cfg.read_bytes() != before:
        left.append("crew.json changed")
    if state.stations_load(paths):
        left.append("a station is recorded")
    for base in (paths.home / "stations", paths.launch_dir):
        if base.is_dir():
            left += [str(p.relative_to(paths.home)) for p in base.rglob("*")
                     if p.is_file() and ".lock" not in p.parent.name]
    if paths.events.exists():
        left.append("an event")
    left += [f"{x['method']} {x['path']}" for x in tares.log
             if x.get("method") in ("PUT", "POST", "DELETE") or "/launch" in x.get("path", "")]
    return left


def servers():
    """The stand-in servers this run started and that still run."""
    out = []
    for p in psutil.Process().children(recursive=True):
        try:
            if p.status() != psutil.STATUS_ZOMBIE and "--headless" in p.cmdline():
                out.append(p.pid)
        except psutil.Error:
            pass
    return out


def events(paths, kind=None):
    try:
        rows = [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []
    return [e for e in rows if kind is None or e.get("event") == kind]


def doctor_rows(paths):
    """The doctor's rows for the crew, by id: {id: (ok, message, fix)}."""
    with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
        checks = doctor.Doctor(dict(os.environ), paths, root=str(KIT)).collect()
    return {c.as_json()["id"]: c.as_json() for c in checks}


def status(paths):
    code, out, err = run(views.cmd_status, ["status", "--json"])
    try:
        return json.loads(out)
    except ValueError:
        return {"error": (code, out[-300:], err[-300:])}


def station_of(doc, name=REV):
    return next((s for s in doc.get("stations") or [] if s.get("station") == name), {})


# ---------------------------------------------------------------------------------------------
print("a. crew up asks before it writes")
tares, paths = crew()
before = paths.crew_cfg.read_bytes()
real_installed = copilot_sdk.installed
copilot_sdk.installed = lambda env=None: False
code, err = start(paths)
ck("without the SDK a controller talks through it is refused, with what to install",
   code == 1 and "microsoft-copilot-sdk" in err and "pip install" in err and "claude not found" not in err, err[-300:])
ck("and nothing of the crew is written", not written(paths, tares, before), written(paths, tares, before))
copilot_sdk.installed = real_installed

os.environ["FAKE_COPILOT_VERSION"] = "1.0.100"
code, err = start(paths)
ck("with a copilot older than the one the contract was measured on it is refused, with how to update it",
   code == 1 and "Copilot CLI 1.0.100 is older than 1.0.119" in err and "npm install -g @github/copilot" in err, err[-300:])
ck("and nothing of the crew is written", not written(paths, tares, before), written(paths, tares, before))
ck("the version was asked with a home that is gone again, never the person's",
   not glob.glob(str(TMP / "tares-copilot-version-*")) and not (HOME / ".copilot").exists(), os.listdir(TMP))
del os.environ["FAKE_COPILOT_VERSION"]

ACCOUNT.write_text(json.dumps(SIGNED_OUT))


def interactive_up(tares_, world_settings, on_form=None):
    """`tares factory crew up --no-watch reviewer` as a person types it in a terminal, through the command line's
    own entry (tares.cli._factory: the setup box, then the crew's command). The box, were it opened, is filled in
    and saved; `on_form` runs while the person is at it. Answers {opened, saved, code, err, asked}: was the box
    opened, what was saved on Tares, how the command ended, what it said, and how often Copilot was started to be
    asked for a sign-in."""
    from tares import cli, factory_setup as box
    opened, asked = [], []

    def fill(form):
        opened.append(form)
        if on_form:
            on_form()
        for key in [box.ENTER] * 12:
            if form.result:
                break
            form.key(key)
        return form

    def probe(*a, **kw):
        asked.append(1)
        return real_probe(*a, **kw)

    kept = tares_.world["settings"]
    tares_.world["settings"] = dict(world_settings)
    real_form, real_probe, real_in, real_out, real_err = box.run_form, account.probe, sys.stdin, sys.stdout, sys.stderr

    class Tty(io.StringIO):
        def isatty(self):
            return True

    box.run_form, account.probe = fill, probe
    sys.stdin, sys.stdout, sys.stderr = Tty(), Tty(), io.StringIO()
    os.environ["TARES_AUTH_TOKEN"] = FAKE_TOKEN   # the key a person's terminal has; the crew's own is in its home
    code = None
    try:
        try:
            cli._factory(["crew", "up", "--no-watch", "reviewer"])
        except SystemExit as e:
            code = e.code
    finally:
        err = sys.stderr.getvalue()
        del os.environ["TARES_AUTH_TOKEN"]
        box.run_form, account.probe, sys.stdin, sys.stdout, sys.stderr = real_form, real_probe, real_in, real_out, real_err
        saved, tares_.world["settings"] = tares_.world["settings"], kept
    return {"opened": bool(opened), "saved": {k: v for k, v in saved.items() if k not in world_settings},
            "code": code, "err": err, "asked": len(asked)}


got = interactive_up(tares, {})
ck("typed in a terminal, signed out: the setup box is not opened, no answer is saved on Tares, and nothing is written",
   not got["opened"] and not got["saved"] and not written(paths, tares, before), (got["opened"], got["saved"], written(paths, tares, before)))
ck("the start is refused with why, and Copilot was started once to be asked: the start goes by what the box was decided on",
   got["code"] == 1 and "finds no sign-in as a station runs it" in got["err"] and "Nothing of the crew was written" in got["err"]
   and got["asked"] == 1, (got["code"], got["asked"], got["err"][-300:]))
ACCOUNT.unlink()   # signed in, so that what stops the start below is the machine
copilot_sdk.installed = lambda env=None: False
got = interactive_up(tares, {})
ck("typed in a terminal without the SDK: no box, nothing saved, nothing written, and what to install",
   not got["opened"] and not got["saved"] and not written(paths, tares, before) and got["code"] == 1
   and "pip install" in got["err"] and got["asked"] == 0, (got["opened"], got["saved"], got["code"], got["err"][-300:]))
copilot_sdk.installed = real_installed
COPILOT.rename(BIN / "copilot.away")
got = interactive_up(tares, {})
(BIN / "copilot.away").rename(COPILOT)
ck("typed in a terminal without a copilot: no box, nothing saved, nothing written, and what is missing",
   not got["opened"] and not got["saved"] and not written(paths, tares, before) and got["code"] == 1
   and "copilot" in got["err"].lower() and got["asked"] == 0, (got["opened"], got["saved"], got["code"], got["err"][-300:]))

# A crew of its own for the starts that go through: the one above stays untouched for what follows.
mine = {k: os.environ.get(k) for k in ("FACTORY_CREW_HOME", "FACTORY_HOME", "TARESD_URL", "TARES_FACTORY_URL",
                                         "TARES_FACTORY_MCP_URL")}
tares2, paths2 = crew()
got = interactive_up(tares2, {})
pids(paths2)
ck("signed in: the box opens, its answers are saved, and the crew starts; Copilot is asked before the box and "
   "again before the answers are saved, and the start goes by that", got["opened"] and "autonomy" in got["saved"]
   and got["code"] == 0 and (state.stations_load(paths2).get(REV) or {}).get("status") == "active" and got["asked"] == 2,
   (got["opened"], got["saved"], got["code"], got["asked"], got["err"][-400:]))
run(lifecycle.cmd_down, ["crew", "down"])
tares2.__exit__(None, None, None)
tares3, paths3 = crew()
before3 = paths3.crew_cfg.read_bytes()
got = interactive_up(tares3, {}, on_form=lambda: ACCOUNT.write_text(json.dumps(SIGNED_OUT)))
pids(paths3)
ck("signed in when the box was decided on, signed out while the person answered it: Copilot is asked again when "
   "the box is answered, before anything is saved", got["opened"] and got["asked"] == 2, (got["opened"], got["asked"]))
ck("so no answer is saved on Tares and nothing of the crew is written", not got["saved"] and not written(paths3, tares3, before3),
   (got["saved"], written(paths3, tares3, before3)))
ck("and the start is refused with why: no station is reported started on an account nobody is signed in to",
   got["code"] == 1 and "finds no sign-in as a station runs it" in got["err"] and "Nothing of the crew was written" in got["err"]
   and not state.stations_load(paths3), (got["code"], got["err"][-400:]))
run(lifecycle.cmd_down, ["crew", "down"])
tares3.__exit__(None, None, None)
os.environ.update({k: v for k, v in mine.items() if v is not None})

code, err = start(paths)
ck("with a Copilot that finds no sign-in when it is started as a station's server is, it is refused in Copilot's "
   "own words", code == 1 and "finds no sign-in as a station runs it" in err and "Not authenticated" in err, err[-500:])
ck("with why a sign-in of the person's own may not reach a station, and the two ways to mend it",
   "a home and a Copilot folder of its own" in err and "COPILOT_GITHUB_TOKEN" in err and "copilot login" in err
   and "doctor" in err and "Nothing of the crew was written" in err, err[-500:])
ck("and nothing of the crew is written", not written(paths, tares, before), written(paths, tares, before))
ck("the server that was started to be asked is stopped, and its folder is gone",
   until(lambda: not servers(), 10) and not glob.glob(str(TMP / "tares-copilot-ask-*")), (servers(), os.listdir(TMP)))
ck("no traceback of the SDK's reaches the person", "Traceback" not in err and "JSON-RPC" not in err, err[-300:])

found = account.probe(str(COPILOT), dict(os.environ))
ck("asked by itself, the answer is the server's: its version, nobody signed in, and why no model is listed",
   found.get("version") == "1.0.119" and found.get("authenticated") is False and found.get("message") == "Not authenticated"
   and found.get("models_error") == "Not authenticated. Please authenticate first."
   and account.verdict(found) == account.SIGNED_OUT, found)
found = account.probe(str(COPILOT), {**os.environ, "COPILOT_OFFLINE": "true"})
ck("a Copilot that runs offline on a provider of its own needs no sign-in",
   account.verdict(found) == account.OK and "offline on a provider of its own" in account.who(found), found)
for off in ("", "0", "false", "no", "off"):
    ck(f"COPILOT_OFFLINE={off!r} is not offline", not account.offline({"COPILOT_OFFLINE": off}))
found = account.probe(str(BIN / "no-such-copilot"), dict(os.environ))
ck("a Copilot that could not be asked is neither: the reason is kept and nothing is concluded",
   account.verdict(found) == account.UNKNOWN and "could not start the Copilot server" in found.get("error", ""), found)
ck("no reading at all is unknown too", account.verdict({}) == account.UNKNOWN and account.verdict(None) == account.UNKNOWN)

# a `copilot` that says its version and whose server ends at once: it cannot be asked
copilot_is('#!/bin/sh\ncase "$*" in *--version*) echo "GitHub Copilot CLI 1.0.119";; *) exit 3;; esac\n')
said: list = []
got = cp.preflight(dict(os.environ), say=said.append)
ck("a Copilot that could not be asked stops nothing at the preflight: it is said, with the reason",
   got["version"] == "1.0.119" and len(said) == 1 and "could not be asked whether it is signed in" in said[0]
   and "ended at once" in said[0] and "each station's own server is asked when it starts" in said[0], said)
code, err = start(paths)
ck("crew up goes on, and the station's own start says what is wrong",
   code == 1 and "could not be asked whether it is signed in" in err and f"could not start {REV}" in err, err[-500:])
ck("the crew is recorded on Copilot, and no station is", L.recorded_crew_runtime(paths) == RUNTIME
   and not (state.stations_load(paths).get(REV) or {}).get("copilot"), state.stations_load(paths))
copilot_is()
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. a station's start, and its own server's word")
tares, paths = crew()
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
os.environ["COPILOT_OFFLINE"] = "true"
code, err = start(paths)
ck("offline on a provider of its own, a crew starts with nobody signed in", code == 0 and cs.is_alive(paths, REV), err[-400:])
ck("and its station's reading says so", until(lambda: account.load(paths, REV).get("offline") is True)
   and account.verdict(account.load(paths, REV)) == account.OK, account.load(paths, REV))
run(lifecycle.cmd_down, ["crew", "down"])
del os.environ["COPILOT_OFFLINE"]
tares.__exit__(None, None, None)

tares, paths = crew()
ACCOUNT.unlink()
code, err = start(paths)
ck("signed in, the crew starts", code == 0 and cs.is_alive(paths, REV), err[-400:])
set_to = state.ccfg("stations", "reviewer", "model", paths=paths)
settings = json.loads(paths.station_file(REV, "settings.json").read_text())
ck("the crew's template sets the reviewer to one of Claude Code's names, which is not handed to Copilot or put on its row",
   set_to == "opus" and cp.claude_code_name(set_to) and "model" not in settings["session"] and "effort" not in settings
   and state.stations_get(REV, "model", paths=paths) == "", (set_to, settings["session"].get("model")))
for name, is_one in (("opus", True), ("sonnet[1m]", True), ("Haiku", True), ("opusplan", True), ("claude-sonnet-4.5", False),
                     ("gpt-5.5", False), ("", False), (None, False), ("opus-next", False)):
    ck(f"{name!r} is {'one of' if is_one else 'none of'} Claude Code's names", cp.claude_code_name(name) is is_one)
plan = cp.plan({"command": [], "env": {}, "settings": {"session": {"model": "claude-sonnet-4.5", "x": 1}}}, {})
ck("a Copilot model's id is handed over as it is written", plan["settings"]["session"] == {"model": "claude-sonnet-4.5", "x": 1})
ck("its controller asks its own server: signed in, the account's models, and the model its session asks",
   until(lambda: account.load(paths, REV).get("authenticated") is True)
   and account.load(paths, REV).get("login") == "fake-octo" and account.load(paths, REV).get("model") == "fake"
   and [m["id"] for m in account.load(paths, REV).get("models") or []] == ["fake", "fake-large"], account.load(paths, REV))
ck("the reading is the owner's alone: it names the account",
   (paths.station_file(REV, account.FILE).stat().st_mode & 0o077) == 0)
COPILOT.unlink()
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    c.prime()
    why = refusal(L.launch, c, "crew-releaser", "releaser", "", "", "", str(paths.raw), "", "", "boot")
ck("on a crew recorded on Copilot, a start on a machine without a copilot is refused before the launch the cell "
   "gives is kept", why and "copilot not found on PATH" in why and "crew-releaser was not started" in why
   and not paths.launch_file("crew-releaser").exists()
   and not paths.station_file("crew-releaser", "settings.json").exists(), why)
copilot_is()

# ---------------------------------------------------------------------------------------------
print("c. status, roster, attach and runtime")
until(lambda: cs.at_rest(paths, REV))
code, out, err = run(views.cmd_status, ["status"])
ck("status needs no claude, and names what the crew runs on with its version",
   code == 0 and "claude not found" not in err and "runtime: GitHub Copilot CLI 1.0.119\n" in out, (code, out[-600:], err[-300:]))
line = next((ln for ln in out.splitlines() if ln.startswith(REV)), "")
ck("the station's row has the model its session asks, not the name it is set to, and its state from its controller",
   "reviewer" in line and " fake " in line and "opus" not in line and "Idle" in line, line)
doc = status(paths)
ck("as JSON the crew's runtime is github_copilot, and so is the station's",
   doc.get("runtime") == RUNTIME and station_of(doc).get("runtime") == RUNTIME, doc.get("runtime"))
ck("with its state, no model of its own (the name it was set to is none of Copilot's) and the one its session asks",
   station_of(doc).get("state") == "done" and station_of(doc).get("shown") == "Idle"
   and station_of(doc).get("model") == "" and station_of(doc).get("runs_model") == "fake"
   and station_of(doc).get("detail") == "", station_of(doc))
os.environ["FAKE_COPILOT_VERSION"] = "1.0.130"
code, out, err = run(views.cmd_status, ["status"])
ck("a newer Copilot CLI is named with the one the contract was measured on",
   "runtime: GitHub Copilot CLI 1.0.130 (tested on 1.0.119)" in out, out[-400:])
del os.environ["FAKE_COPILOT_VERSION"]
os.environ.pop("TARES_COPILOT_PREVIEW")
code, out, err = run(views.cmd_status, ["status"])
ck("with the preview switched off the line says why no station would start here",
   "runtime: GitHub Copilot CLI (a crew on GitHub Copilot CLI is a preview that is off" in out, out[-400:])
os.environ["TARES_COPILOT_PREVIEW"] = "1"

code, out, err = run(views.cmd_roster, ["roster"])
ck("the roster has the station's turn and the Copilot CLI it was started on",
   code == 0 and f"{REV}\treviewer\t\tdone\tcopilot 1.0.119\n" in out, (out, err[-300:]))
code, out, err = run(views.cmd_roster, ["roster", "--json"])
row = next((s for s in json.loads(out).get("stations", []) if s["station"] == REV), {})
ck("as JSON its runtime and version", row.get("runtime") == RUNTIME and row.get("copilot") == "1.0.119"
   and row.get("turn") == "done" and row.get("claude_code") == "", row)
code, out, err = run(views.COMMANDS["attach"], ["attach", "reviewer"])
ck("attach says a Copilot station has no session to open, and where what it asks and what it wrote are",
   code != 0 and "runs on GitHub Copilot CLI, as a server with no session to open" in err and "desk" in err
   and "server.log" in err and "claude" not in err.lower(), err)
code, out, err = run(runtime_cmd.cmd_runtime, ["runtime"])
ck("`runtime` says what new crews start on, what this crew is on, and the Copilot found",
   code == 0 and "factory: new crews start on GitHub Copilot CLI" in out and "GitHub Copilot CLI, as its stations were started" in out
   and "copilot: 1.0.119" in out, out)
ck("its usage names the three runtimes, Copilot as a preview with its switch",
   "claude_code|codex|github_copilot" in runtime_cmd.USAGE and "TARES_COPILOT_PREVIEW=1" in runtime_cmd.USAGE, runtime_cmd.USAGE)

# why a station does no work, when it is not a person's answer
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
ck("a sign-in that goes is read by the station's controller",
   until(lambda: account.verdict(account.load(paths, REV)) == account.SIGNED_OUT), account.load(paths, REV))
ck("and is an event of the crew's, once", until(lambda: len(events(paths, "signed-out")) == 1)
   and events(paths, "signed-out")[0].get("station") == REV, events(paths, "signed-out"))
doc = status(paths)
ck("status says the station is not signed in, in Copilot's words, and where to look",
   station_of(doc).get("detail", "").startswith("NOT SIGNED IN: Copilot says Not authenticated")
   and "doctor" in station_of(doc)["detail"], station_of(doc))
rows = doctor_rows(paths)
ck("the doctor says it of the station, as a FIX that names the two ways and the restart",
   rows.get(f"copilot_login_{REV}", {}).get("ok") is False and "finds no sign-in as crew-reviewer runs it" in rows[f"copilot_login_{REV}"]["message"]
   and "COPILOT_GITHUB_TOKEN" in rows[f"copilot_login_{REV}"]["fix"] and f"restart {REV}" in rows[f"copilot_login_{REV}"]["fix"],
   rows.get(f"copilot_login_{REV}"))
ck("and of the machine, asked as a station runs it", rows.get("copilot_login", {}).get("ok") is False
   and "finds no sign-in as a station runs it" in rows["copilot_login"]["message"], rows.get("copilot_login"))
ACCOUNT.write_text(json.dumps({**SIGNED_OUT, "about_error": "timed out"}))
ck("a read that fails after that (a timeout) is kept next to what Copilot last said, not in its place",
   until(lambda: "timed out" in str((account.load(paths, REV).get("unread") or {}).get("error")))
   and account.verdict(account.load(paths, REV)) == account.SIGNED_OUT, account.load(paths, REV))
time.sleep(1.0)   # three more reads fail
ck("it is not taken for a sign-in: no event says the station is signed in again, and status still says it is not",
   not events(paths, "signed-in") and len(events(paths, "signed-out")) == 1
   and station_of(status(paths)).get("detail", "").startswith("NOT SIGNED IN"), (events(paths, "signed-in"), station_of(status(paths))))
ACCOUNT.unlink()
ck("signed in again, the station says so, once", until(lambda: len(events(paths, "signed-in")) == 1)
   and account.verdict(account.load(paths, REV)) == account.OK and len(events(paths, "signed-out")) == 1,
   (events(paths, "signed-in"), account.load(paths, REV)))
ck("and status says nothing of it any more", station_of(status(paths)).get("detail") == "", station_of(status(paths)))
ck("and the failed read is not kept next to a newer answer", "unread" not in account.load(paths, REV), account.load(paths, REV))
ACCOUNT.write_text(json.dumps({"about_error": "timed out"}))
ck("a read that fails while it is signed in changes nothing either",
   until(lambda: "unread" in account.load(paths, REV)) and account.verdict(account.load(paths, REV)) == account.OK
   and len(events(paths, "signed-out")) == 1 and len(events(paths, "signed-in")) == 1, account.load(paths, REV))
ACCOUNT.unlink()

tares.world["mcp"] = False
waiting = cs.hand(paths, REV, "look at the queue")
ck("a station Tares does not take gets no turn", until(lambda: cs.turn_state(paths, REV) == "blind"), cs.turn_state(paths, REV))
doc = status(paths)
ck("status says it cannot reach Tares, with the reason, as a wait on no person",
   station_of(doc).get("state") == "blind" and station_of(doc).get("detail", "").startswith("CANNOT REACH TARES: ")
   and "HTTP 404" in station_of(doc)["detail"] and station_of(doc).get("shown") == "Waiting, nothing asked yet", station_of(doc))
code, out, err = run(views.cmd_roster, ["roster"])
ck("the roster has it blind", f"{REV}\treviewer\t\tblind\t" in out, out)
rows = doctor_rows(paths)
ck("the doctor says its work waits in line, with the reason and what to do",
   rows.get(f"copilot_mcp_{REV}", {}).get("ok") is False and "gets no turn while Tares does not take it" in rows[f"copilot_mcp_{REV}"]["message"]
   and "its work waits in line" in rows[f"copilot_mcp_{REV}"]["message"] and f"restart {REV}" in rows[f"copilot_mcp_{REV}"]["fix"],
   rows.get(f"copilot_mcp_{REV}"))
tares.world["mcp"] = True
ck("Tares back, the work is taken up and the station is at rest again",
   until(lambda: cs.last_states(cs.journal(paths, REV)).get(waiting) == "done") and until(lambda: cs.at_rest(paths, REV)),
   cs.last_states(cs.journal(paths, REV)))

from tares.crew import copilot_pace  # noqa: E402
copilot_pace.limit_note(paths, REV, {"error": "e-1", "kind": "quota", "message": "You have exceeded your premium request allowance"})
doc = status(paths)
ck("a station the account's limit holds is said to be held, as a wait on no person",
   station_of(doc).get("state") == "held" and station_of(doc).get("detail", "").startswith("HELD: the account's limit ended its last turn")
   and station_of(doc).get("shown") == "Waiting, nothing asked yet", station_of(doc))
copilot_pace.mark_file(paths, REV).unlink()

# ---------------------------------------------------------------------------------------------
print("d. doctor")
rows = doctor_rows(paths)
ck("a Copilot crew is asked nothing of Claude Code's: no claude, session list, trust or language servers",
   not [k for k in rows if k in ("claude", "sessions", "trust", "claude_update", "cmux") or k.startswith(("lsp", "cc_"))],
   sorted(rows))
ck("the machine: the preview on, the SDK, the program with its version",
   rows["copilot_preview"]["ok"] and "TARES_COPILOT_PREVIEW" in rows["copilot_preview"]["message"]
   and rows["copilot_sdk"]["ok"] and rows["copilot"]["ok"] and "(1.0.119)" in rows["copilot"]["message"]
   and str(COPILOT) in rows["copilot"]["message"], [rows.get(k) for k in ("copilot_preview", "copilot_sdk", "copilot")])
ck("the sign-in, asked as a station runs it, with who is signed in",
   rows["copilot_login"]["ok"] and "signed in as fake-octo" in rows["copilot_login"]["message"]
   and "as a station runs it" in rows["copilot_login"]["message"], rows.get("copilot_login"))
ck("the kit's guard", rows["plugin"]["ok"] and "guard" in rows["plugin"]["message"], rows.get("plugin"))
ck("the station: what it runs, with the model its session asks",
   rows[f"copilot_{REV}"]["ok"] and "runs Copilot CLI 1.0.119, model fake" in rows[f"copilot_{REV}"]["message"], rows.get(f"copilot_{REV}"))
ck("its own sign-in, its guard, and its way to Tares as itself",
   rows[f"copilot_login_{REV}"]["ok"] and f"as {REV} runs it" in rows[f"copilot_login_{REV}"]["message"]
   and rows[f"copilot_guard_{REV}"]["ok"] and rows[f"copilot_mcp_{REV}"]["ok"]
   and "list_crew went through with its identity and the crew's key" in rows[f"copilot_mcp_{REV}"]["message"],
   [rows.get(f"copilot_{k}_{REV}") for k in ("login", "guard", "mcp")])
ck("nothing the doctor started is left: one server, the station's", until(lambda: len(servers()) == 1, 10)
   and not glob.glob(str(TMP / "tares-copilot-ask-*")), (servers(), os.listdir(TMP)))
code, out, err = run(doctor.cmd_doctor, ["doctor", "--json"])
shape = json.loads(out)
ck("`doctor --json` carries the same rows", {c["id"] for c in shape.get("checks", [])} >= {
    "copilot_preview", "copilot_sdk", "copilot", "copilot_login", f"copilot_{REV}", f"copilot_mcp_{REV}"}, out[:300])

tares.world["mcp"] = False
rows = doctor_rows(paths)
ck("a station at rest whose way to Tares is down is said to get no turn now, asked by the doctor itself",
   rows[f"copilot_mcp_{REV}"]["ok"] is False and "would get no turn now" in rows[f"copilot_mcp_{REV}"]["message"]
   and "HTTP 404" in rows[f"copilot_mcp_{REV}"]["message"] and cs.turn_state(paths, REV) == "done", rows.get(f"copilot_mcp_{REV}"))
tares.world["mcp"] = True

cfg = json.loads(paths.crew_cfg.read_text())
cfg.setdefault("stations", {}).update({"reviewer": {"model": "fake-large"}, "builder": {"model": "gpt-9"},
                                       "releaser": {"model": "fake"}, "orchestrator": {"model": "sonnet"}})
paths.crew_cfg.write_text(json.dumps(cfg))
rows = doctor_rows(paths)
ck("a role set to a model the account's organisation switched off is a FIX that says so",
   rows.get("model_reviewer", {}).get("ok") is False and "fake-large is switched off for this account by its "
   "organisation's Copilot policy" in rows["model_reviewer"]["message"] and "crew.json" in rows["model_reviewer"]["fix"],
   rows.get("model_reviewer"))
ck("one set to a model Copilot does not give the account names what it does give",
   rows.get("model_builder", {}).get("ok") is False and "gpt-9 is not a model Copilot gives this account (fake, fake-large)"
   in rows["model_builder"]["message"], rows.get("model_builder"))
ck("one set to a name of Claude Code's is a warning: it runs on the model Copilot gives by default",
   rows.get("model_orchestrator", {}).get("level") == "warn"
   and "sonnet, one of Claude Code's names" in rows["model_orchestrator"]["message"]
   and "by default" in rows["model_orchestrator"]["message"], rows.get("model_orchestrator"))
ck("one set to a model the account may ask gets no row", "model_releaser" not in rows, [k for k in rows if k.startswith("model_")])
ck("a list that could not be read says nothing of a model", account.model_problem({"models_error": "x"}, "gpt-9") == ""
   and account.model_problem({}, "gpt-9") == "" and account.model_problem({"offline": True, "models": []}, "gpt-9") == ""
   and account.model_problem({"models": []}, "opus") == "")

ACCOUNT.write_text(json.dumps({"auth": {"isAuthenticated": True, "login": "fake-octo", "host": "https://ghe.example.test"},
                               "models_error": "Copilot is not enabled for this account by its organization"}))
found = account.probe(str(COPILOT), dict(os.environ))
level, rid, said, fix = doctor_copilot.sign_in(found, "copilot_login", "a station")
ck("signed in on another host, with models Copilot does not list: a FIX with Copilot's own words",
   level == "fix" and "signed in as fake-octo on ghe.example.test" in said
   and "Copilot is not enabled for this account by its organization" in said and "policy" in fix, (level, said, fix))
ACCOUNT.unlink()

rows_win, version, found = doctor_copilot.machine(dict(os.environ), platform="win32")
ck("on Windows the machine is a FIX, and no server is started to be asked",
   ("fix", "copilot_platform") in [(r[0], r[1]) for r in rows_win] and found == {}
   and "copilot_login" not in [r[1] for r in rows_win], rows_win)
rows_off, _v, found = doctor_copilot.machine({k: v for k, v in os.environ.items() if k != "TARES_COPILOT_PREVIEW"})
ck("with the preview off that is a FIX that names the switch; the rest is still asked",
   ("fix", "copilot_preview") in [(r[0], r[1]) for r in rows_off]
   and "TARES_COPILOT_PREVIEW=1" in next(r[3] for r in rows_off if r[1] == "copilot_preview")
   and ("ok", "copilot_login") in [(r[0], r[1]) for r in rows_off], rows_off)

# A controller that joins its server again (review of #1137): it starts from what the one before it kept, so a
# sign-out that was said is not said again, a read that fails says nothing, and the sign-in after it is said.
n_out, n_in = len(events(paths, "signed-out")), len(events(paths, "signed-in"))
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
ck("the sign-in goes: said once", until(lambda: len(events(paths, "signed-out")) == n_out + 1), events(paths, "signed-out"))
server, ctl = pids(paths)
os.kill(ctl, signal.SIGKILL)
ck("the station's controller dies", until(lambda: not cs.lease_held(paths, REV))
   and account.verdict(account.load(paths, REV)) == account.SIGNED_OUT and "unread" not in account.load(paths, REV))
ACCOUNT.write_text(json.dumps({**SIGNED_OUT, "about_error": "timed out"}))
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("its replacement joins the same server and its first reads time out: what Copilot last said is kept",
   pids(paths)[0] == server and until(lambda: "timed out" in str((account.load(paths, REV).get("unread") or {}).get("error")))
   and account.verdict(account.load(paths, REV)) == account.SIGNED_OUT, account.load(paths, REV))
time.sleep(1.0)
ck("a read that failed says nothing: no event", len(events(paths, "signed-out")) == n_out + 1 and len(events(paths, "signed-in")) == n_in,
   (events(paths, "signed-out"), events(paths, "signed-in")))
ACCOUNT.unlink()
ck("signed in again: the new controller says so, though it never read the sign-out itself",
   until(lambda: len(events(paths, "signed-in")) == n_in + 1) and account.verdict(account.load(paths, REV)) == account.OK,
   (events(paths, "signed-in"), account.load(paths, REV)))
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
ck("it goes again: said once more", until(lambda: len(events(paths, "signed-out")) == n_out + 2), events(paths, "signed-out"))
server, ctl = pids(paths)
os.kill(ctl, signal.SIGKILL)
until(lambda: not cs.lease_held(paths, REV))
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
time.sleep(1.5)   # the next controller reads the same answer a few times
ck("a controller that joins again does not say a second time what the one before it said",
   len(events(paths, "signed-out")) == n_out + 2 and len(events(paths, "signed-in")) == n_in + 1,
   (events(paths, "signed-out"), events(paths, "signed-in")))
ACCOUNT.unlink()
ck("and says the sign-in that follows, once", until(lambda: len(events(paths, "signed-in")) == n_in + 2)
   and (time.sleep(1.0), len(events(paths, "signed-in")))[1] == n_in + 2 and len(events(paths, "signed-out")) == n_out + 2,
   (events(paths, "signed-in"), events(paths, "signed-out")))

# A controller that stops in the middle of saying a change (review of #1137, third round). What was said is
# kept in the station's file with what Copilot answered, so the controller that takes its place says a change
# that was kept and not said, and does not say again one that was said and not yet kept as said. The stop is
# made at the very step, in this process, with the controller killed first; a real controller takes over.
class Stop(BaseException):
    """The controller ends here."""


def stopped_at(reading, after_event):
    """Take `reading` as the station's controller does, and stop where a kill would: before the event is
    written, or right after it. Returns whether it stopped there."""
    real = state.event

    def event(*a, **k):
        if after_event:
            real(*a, **k)
        raise Stop()
    state.event = event
    try:
        account.note(paths, REV, reading)
    except Stop:
        return True
    finally:
        state.event = real
    return False


def reading_of(signed_in):
    doc = {k: v for k, v in account.load(paths, REV).items() if k not in ("said", "saying", "unread", "message")}
    return {**doc, "at": round(time.time(), 3), "authenticated": signed_in,
            **({} if signed_in else {"message": "Not authenticated"})}


def kill_controller():
    server, ctl = pids(paths)
    os.kill(ctl, signal.SIGKILL)
    return until(lambda: not cs.lease_held(paths, REV))


n_out, n_in = len(events(paths, "signed-out")), len(events(paths, "signed-in"))
ck("the station is signed in, and its file says what was said of it",
   account.verdict(account.load(paths, REV)) == account.OK and account.load(paths, REV).get("said") == account.OK
   and "saying" not in account.load(paths, REV), account.load(paths, REV))
# (1) the event is written, and the controller stops before it keeps that it was said
ck("the controller dies", kill_controller())
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
ck("a controller that reads the sign-out stops right after the event", stopped_at(reading_of(False), after_event=True)
   and len(events(paths, "signed-out")) == n_out + 1 and account.load(paths, REV).get("said") == account.OK
   and (account.load(paths, REV).get("saying") or {}).get("to") == account.SIGNED_OUT, account.load(paths, REV))
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("its replacement finds the event and keeps that it was said",
   until(lambda: account.load(paths, REV).get("said") == account.SIGNED_OUT and "saying" not in account.load(paths, REV)),
   account.load(paths, REV))
time.sleep(1.5)   # and reads the same answer a few times
ck("the sign-out is in the events once, not twice",
   len(events(paths, "signed-out")) == n_out + 1 and len(events(paths, "signed-in")) == n_in,
   (events(paths, "signed-out")[n_out:], events(paths, "signed-in")[n_in:]))
# (2) the new answer is kept, and the controller stops before the event is written
ck("that controller dies too", kill_controller())
ACCOUNT.unlink()
ck("a controller that reads the sign-in stops after it kept the answer, before the event",
   stopped_at(reading_of(True), after_event=False) and len(events(paths, "signed-in")) == n_in
   and account.verdict(account.load(paths, REV)) == account.OK and account.load(paths, REV).get("said") == account.SIGNED_OUT
   and (account.load(paths, REV).get("saying") or {}).get("to") == account.OK, account.load(paths, REV))
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("its replacement says the sign-in the first one kept and never said",
   until(lambda: len(events(paths, "signed-in")) == n_in + 1) and events(paths, "signed-in")[-1].get("station") == REV
   and until(lambda: account.load(paths, REV).get("said") == account.OK and "saying" not in account.load(paths, REV)),
   (events(paths, "signed-in")[n_in:], account.load(paths, REV)))
time.sleep(1.5)
ck("once: the reads that follow say nothing more",
   len(events(paths, "signed-in")) == n_in + 1 and len(events(paths, "signed-out")) == n_out + 1,
   (events(paths, "signed-in")[n_in:], events(paths, "signed-out")[n_out:]))
# the same two stops with no controller after them: finishing is one step that can be taken twice
ck("that controller dies as well", kill_controller())
stopped_at(reading_of(False), after_event=False)
first, again = account.settle(paths, REV), account.settle(paths, REV)
ck("finishing a change that was kept says it, and finishing again says nothing",
   (first, again) == ("signed-out", "") and len(events(paths, "signed-out")) == n_out + 2
   and account.load(paths, REV).get("said") == account.SIGNED_OUT, (first, again, account.load(paths, REV)))
stopped_at(reading_of(True), after_event=True)
ck("and one that was said already is not said by finishing it",
   account.settle(paths, REV) == "" and len(events(paths, "signed-in")) == n_in + 2
   and account.load(paths, REV).get("said") == account.OK and "saying" not in account.load(paths, REV), account.load(paths, REV))
failed = {**reading_of(True), "error": "TimeoutError: timed out"}
ck("a read that failed says nothing and leaves what was said", account.note(paths, REV, failed) == ""
   and account.load(paths, REV).get("said") == account.OK and "timed out" in str(account.load(paths, REV).get("unread"))
   and len(events(paths, "signed-in")) == n_in + 2 and len(events(paths, "signed-out")) == n_out + 2, account.load(paths, REV))
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("a controller holds the station again", until(lambda: cs.lease_held(paths, REV)))

server, ctl = pids(paths)
os.kill(ctl, signal.SIGKILL)
ck("a station whose controller is gone", until(lambda: not cs.lease_held(paths, REV)) and not cs.is_alive(paths, REV))
rows = doctor_rows(paths)
ck("the doctor says its server runs and no controller holds its session, and asks no more of it",
   rows[f"copilot_{REV}"]["level"] == "warn" and "no controller holds its session" in rows[f"copilot_{REV}"]["message"]
   and f"copilot_mcp_{REV}" not in rows and f"copilot_login_{REV}" not in rows, rows.get(f"copilot_{REV}"))
doc = status(paths)
ck("status has it gone", station_of(doc).get("state") == "gone" and station_of(doc).get("shown") == "Ended", station_of(doc))
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well, and no server is left", code == 0 and until(lambda: not servers(), 15), (err[-300:], servers()))
tares.__exit__(None, None, None)

for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
