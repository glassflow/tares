"""The challenger on a crew on Codex (TR-1853): never offered, never silently off.

No challenger (the optional second model that checks every commit before review) runs on a Codex station. Each case
uses a throwaway crew home, a fake Tares whose runtime slot holds Codex (or Claude Code, where the case says so) and
the fake `codex` (tests/factory/fake_codex.py); there is no `claude` anywhere.

 a. what is asked: `settings_missing` and the terminal box's `missing_settings` leave the challenger out for a crew
    on Codex and keep it for one on Claude Code; the box reads the runtime as `crew up` does (recorded, else the
    cell's slot);
 b. `crew setup`: the questions of a Codex crew have no challenger, a Claude Code crew's still do; an answer for it
    on Codex is refused and nothing is saved; `crew up --yes` from unanswered settings saves no challenger;
 c. a person's own setting turns it on: `crew up` says once that no challenger runs on Codex and that the crew
    reviewer is the only check before the merge gate, and the crew starts; with it off nothing is said;
 d. the team requires it (`team_requires`, the team's value as a ceiling): `crew up` refuses before any station
    starts or any question is asked, says why and that the team can use Claude Code; with --json the error is
    `team_requires_challenger`; a cell too old to say `team_requires` is read from its home's joiner block;
 e. doctor: the team's requirement is a FIX with the same words, a person's own setting a warning, nothing when it
    is off, and the settings check is not left waiting on the challenger;
 f. the terminal box on Codex asks neither Claude Code's trust nor the challenger, and asks nothing when the team
    requires it (crew up refuses next);
 g. nothing names the reviewer's second look as the challenger.

Unix only: on Windows the test says so and passes.

Run: python tests/test_crew_codex_challenger.py
"""
import io
import json
import os
import signal
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: the fake codex here is a POSIX shell script (tests/test_crew_codex_port.py runs a "
          "Codex station there)\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcc-", dir="/tmp"))   # short: a socket's path holds about a hundred bytes
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  PATH=str(BIN))   # nothing on it but the fake codex and tares: no claude
LOGIN = HOME / ".codex" / "auth.json"
LOGIN.parent.mkdir(parents=True)
LOGIN.write_text('{"auth_mode": "chatgpt", "tokens": "fake"}\n')
CODEX = BIN / "codex"
CODEX.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_codex.py"}" "$@"\n')
CODEX.chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook codex-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

from tares import factory_setup as fs  # noqa: E402
from tares.crew import codex_challenger, doctor, lifecycle, state, up  # noqa: E402
from tares.crew.client import TaresClient, settings_missing  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-codex-challenger-0123"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
_n = [0]
KIT = LS.make_kit(SCRATCH)
ANSWERED = {"autonomy": "L3-review", "releaser": False, "release_profile": "kind",
            "prod_pattern": "(^|[-_.])(prod|production)([-_.]|$)", "challenger": False, "builders_max": 1}
WARNED = "no challenger runs on a Codex crew: the crew reviewer is the only check before the merge gate"
REFUSED = "your team requires the challenger"


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def crew(runtime="codex", settings=None, world=None):
    """A fresh crew home with no station recorded, and a fake Tares whose runtime slot holds `runtime` and whose
    crew settings are `settings` (all answered, challenger off, when None); returns (tares, paths)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN})
    tares = LS.FakeTares({"runtime": runtime, "settings": dict(ANSWERED if settings is None else settings),
                          **(world or {})})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), TARESD_URL=tares.url, TARES_PLUGIN_DIR=str(KIT),
                      TARES_FACTORY_MCP_URL=tares.url + "/mcp", FAKE_CODEX_DAEMON=str(SCRATCH / "d"))
    return tares, paths


def run(fn, argv):
    """(exit code, stdout, stderr) of a command called as the dispatcher calls it."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ))
    return code, out.getvalue(), err.getvalue()


def pids(paths):
    return [(r.get("codex") or {}).get("pid") for r in state.stations_load(paths).values()
            if isinstance(r, dict) and (r.get("codex") or {}).get("pid")]


def down(tares, paths):
    with redirect_stderr(io.StringIO()):
        lifecycle.cmd_down(["crew", "down"], dict(os.environ))
    for pid in pids(paths):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    tares.__exit__()


def puts(tares, path="/api/crew/settings"):
    return [json.loads(r["body"] or "{}") for r in tares.log if r.get("method") == "PUT" and r["path"] == path]


def checks(paths):
    d = doctor.Doctor(dict(os.environ), paths, root=str(KIT))
    with redirect_stderr(io.StringIO()):
        rows = d.collect()
    return {c.id: c for c in rows}


# ---------------------------------------------------------------------------------------------
print("a. what is asked")
unset = {**ANSWERED, "challenger": None}
ck("a crew on Codex is not asked for the challenger", settings_missing(unset, codex=True) == [])
ck("a crew on Claude Code still is", settings_missing(unset) == ["challenger"]
   and settings_missing(unset, codex=False) == ["challenger"])
ck("the other questions of a Codex crew are asked as before",
   settings_missing({"challenger": None}, codex=True) == ["autonomy", "releaser", "builders_max"])
ck("the terminal box: the same on Codex and on Claude Code",
   fs.missing_settings(unset, codex=True) == [] and fs.missing_settings(unset) == ["challenger"]
   and [q.key for q in fs.crew_questions(fs.missing_settings({}, codex=True))] == ["autonomy", "releaser",
                                                                                    "builders_max", "grant"])
tares, paths = crew("codex")
ck("the box reads the runtime as crew up does: the cell's slot for a crew that started nothing",
   fs.crew_runtime(tares.url, FAKE_TOKEN, paths.home) == "codex")
state.stations_put(REV, {"role": "reviewer", "status": "active"}, paths)
ck("and the one its stations recorded once they did (here Claude Code)",
   fs.crew_runtime(tares.url, FAKE_TOKEN, paths.home) == "claude_code")
tares.__exit__()
ck("no Tares and no station: no runtime", fs.crew_runtime("http://127.0.0.1:9", "", SCRATCH / "nowhere") == "")

# ---------------------------------------------------------------------------------------------
print("b. crew setup, and crew up from unanswered settings")
tares, paths = crew("codex", {**ANSWERED, "challenger": None, "autonomy": None})
code, out, err = run(up.cmd_crew_setup, ["crew", "setup", "--questions", "--json"])
ids = [q["id"] for q in json.loads(out).get("questions", [])] if code == 0 else []
ck("the setup questions of a Codex crew have no challenger", code == 0 and "challenger" not in ids
   and "autonomy" in ids, out[:300] + err[-300:])
ans = SCRATCH / "answers.json"
ans.write_text(json.dumps({"autonomy": "L3-review", "challenger": True}))
code, out, err = run(up.cmd_crew_setup, ["crew", "setup", "--answers", str(ans), "--json"])
ck("an answer for the challenger on a Codex crew is refused, and nothing is saved", code == 1
   and '\\"challenger\\" is not an outstanding question' in out and not puts(tares), out[:400])
ans.write_text(json.dumps({"autonomy": "L3-review"}))
code, out, err = run(up.cmd_crew_setup, ["crew", "setup", "--answers", str(ans), "--json"])
ck("the other answers are taken without it", code == 0 and puts(tares) == [{"autonomy": "L3-review"}],
   (out, puts(tares)))
tares.__exit__()
tares, paths = crew("claude_code", {**ANSWERED, "challenger": None})
code, out, err = run(up.cmd_crew_setup, ["crew", "setup", "--questions", "--json"])
ck("a Claude Code crew is still asked", code == 0 and [q["id"] for q in json.loads(out)["questions"]]
   == ["challenger", "grant"], out[:300])
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": None, "builders_max": None})
real_stdin, sys.stdin = sys.stdin, io.StringIO("\n\n\n")   # Enter for each prompt: the recommended answer
try:
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--no-watch"])
finally:
    sys.stdin = real_stdin
ck("crew up of a Codex crew asks its questions without the challenger", code == 0
   and "How many builders may work at the same time?" in err and "check every commit" not in err, err[-900:])
ck("saves the answers without a challenger, says nothing of it, and starts", puts(tares)[:1] == [{"builders_max": 2}]
   and "challenger" not in err and len(pids(paths)) == 2, (puts(tares), err[-600:]))
down(tares, paths)
tares, paths = crew("claude_code", {**ANSWERED, "challenger": None})
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    u = up.Up(dict(os.environ), paths, c)
    ck("(a Claude Code crew's prompts still ask it)", u.on_codex() is False
       and settings_missing(c.settings_raw(), codex=u.on_codex()) == ["challenger"])
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("c. a person's own setting turns it on")
tares, paths = crew("codex", {**ANSWERED, "challenger": True, "team_requires": []})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("crew up starts the crew", code == 0 and len(pids(paths)) == 2, err[-600:])
ck("and says once, before the stations start, that no challenger runs and the reviewer is the only check",
   err.count(WARNED) == 1 and err.index(WARNED) < err.index("Starting the crew"), err[-900:])
ck("it says how to stop the warning, and never names the second look", "Settings, Second check" in err
   and "second look" not in err.lower(), err[-900:])
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "--json"])
doc = json.loads(out) if out.strip() else {}
ck("with --json the warning is one of the result's notes", code == 0 and "error" not in doc
   and sum(WARNED in n for n in doc.get("notes", [])) == 1, out[:600])
down(tares, paths)
tares, paths = crew("codex", {**ANSWERED, "challenger": False, "team_requires": []})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("with it off nothing is said of it", code == 0 and "challenger" not in err, err[-600:])
down(tares, paths)

# ---------------------------------------------------------------------------------------------
print("d. the team requires it")
tares, paths = crew("codex", {**ANSWERED, "challenger": True, "team_requires": ["challenger"], "builders_max": None})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("crew up refuses the Codex crew", code == 1 and REFUSED in err, err[-600:])
ck("before any station starts", not state.stations_load(paths) and not pids(paths), state.stations_load(paths))
ck("and before any question is asked or answer saved", not puts(tares) and "Setting up" not in err, err[-600:])
ck("it says why and that the team can use Claude Code", "no challenger runs on a Codex crew" in err
   and "no station of this crew was started" in err and "use Claude Code to meet the requirement" in err
   and "tares factory runtime" in err, err[-600:])
ck("it never names the second look", "second look" not in err.lower(), err)
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "--json"])
doc = json.loads(out) if out.strip() else {}
ck("with --json it is the error team_requires_challenger, with the same words", code == 1
   and doc.get("error", {}).get("code") == "team_requires_challenger"
   and REFUSED in doc.get("error", {}).get("message", "") and not state.stations_load(paths), out[:600])
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": True},
                    {"routes": {"/api/home": [200, {"joiner": {"team_settings": {"autonomy": "L3-review",
                                                                                 "challenger": True}}}]}})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("a cell too old to say team_requires: its home's joiner block names the team's challenger, and crew up refuses",
   code == 1 and REFUSED in err and not state.stations_load(paths), err[-600:])
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": True},
                    {"routes": {"/api/home": [200, {"joiner": {"team_settings": None}}]}})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("and when it names none (the owner), the setting is the person's own: warned, and the crew starts",
   code == 0 and err.count(WARNED) == 1 and len(pids(paths)) == 2, err[-600:])
down(tares, paths)
tares, paths = crew("codex", {**ANSWERED, "challenger": True})
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("and when the home cannot be read either: the person's own, warned", code == 0 and err.count(WARNED) == 1,
   err[-600:])
down(tares, paths)
tares, paths = crew("claude_code", {**ANSWERED, "challenger": True, "team_requires": ["challenger"]})
with TaresClient(paths, dict(os.environ), say=lambda _m: None) as c:
    ck("the guard is for Codex crews: a Claude Code crew runs the challenger, so crew up never asks it",
       codex_challenger.held(c, c.settings_raw()) == codex_challenger.TEAM)
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
ck("(here it stops on the missing claude, as before, and not on the team)", code == 1 and "claude not found" in err
   and REFUSED not in err, err[-300:])
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("e. doctor")
tares, paths = crew("codex", {**ANSWERED, "challenger": True, "team_requires": ["challenger"]})
by = checks(paths)
ck("the team requires it: a FIX that says the same as crew up", by["challenger"].level == "fix"
   and REFUSED in by["challenger"].message and "crew up does not start this crew" in by["challenger"].message
   and "use Claude Code to meet the requirement" in by["challenger"].message
   and "Claude Code" in by["challenger"].fix, by.get("challenger"))
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": True, "team_requires": []})
by = checks(paths)
ck("a person's own setting: a warning that the crew reviewer is the only check", by["challenger"].level == "warn"
   and WARNED in by["challenger"].message and "Second check" in by["challenger"].fix, by.get("challenger"))
ck("neither names the second look", all("second look" not in (c.message + c.fix).lower() for c in by.values()))
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": None})
by = checks(paths)
ck("a Codex crew that never answered the challenger: its settings are answered, and nothing is said of it",
   by["settings"].level == "ok" and "challenger" not in by, (by.get("settings"), by.get("challenger")))
tares.__exit__()
tares, paths = crew("codex", {**ANSWERED, "challenger": None, "builders_max": None})
by = checks(paths)
ck("one that misses another setting names only that one", by["settings"].level == "warn"
   and "(builders_max)" in by["settings"].message, by.get("settings"))
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("f. the terminal box")
real_form, real_trust, real_req = fs.run_form, fs.ask_trust, fs._req
asked: list = []
fs.ask_trust = lambda home, claude: asked.append("trust") or False


def flat_req(url, token, method="GET", body=None):
    """The cell answers GET /api/crew/settings flat, as the box reads it; the fake Tares wraps it in `settings`."""
    got = real_req(url, token, method, body)
    wrapped = method == "GET" and url.endswith("/api/crew/settings") and isinstance(got, dict) and "settings" in got
    return got["settings"] if wrapped else got


fs._req = flat_req


def scripted(*ks):
    def run_it(form):
        asked.append([q.key for q in form.questions])
        for k in ks:
            if form.result:
                break
            form.key(k)
        return form
    return run_it


try:
    fs.run_form = scripted(fs.ENTER, fs.ENTER, fs.ENTER, fs.ENTER, fs.ENTER)
    tares, paths = crew("codex", {"autonomy": None, "releaser": None, "challenger": None, "builders_max": None})
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        ok = fs.setup(tares.url, FAKE_TOKEN, paths.home, "claude")
    ck("on Codex the box asks no trust of Claude Code and no challenger", ok is True and "trust" not in asked
       and asked == [["autonomy", "releaser", "builders_max", "grant"]], asked)
    ck("and saves no challenger", puts(tares) and "challenger" not in puts(tares)[0], puts(tares))
    tares.__exit__()
    asked.clear()
    tares, paths = crew("codex", {"autonomy": None, "releaser": None, "challenger": True, "builders_max": None,
                                  "team_requires": ["challenger"]})
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        ok = fs.setup(tares.url, FAKE_TOKEN, paths.home, "claude")
    ck("the team requires it: the box asks nothing and saves nothing, crew up refuses next", ok is True
       and asked == [] and not puts(tares), (asked, puts(tares)))
    tares.__exit__()
    asked.clear()
    tares, paths = crew("claude_code", {"autonomy": None, "releaser": None, "challenger": None, "builders_max": None})
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        ok = fs.setup(tares.url, FAKE_TOKEN, paths.home, "claude")
    ck("on Claude Code the box asks the trust first, as before", ok is False and asked == ["trust"], asked)
    tares.__exit__()
finally:
    fs.run_form, fs.ask_trust, fs._req = real_form, real_trust, real_req

# ---------------------------------------------------------------------------------------------
print("g. the words")
texts = [codex_challenger.refusal("x"), codex_challenger.warning(), codex_challenger.WHAT, codex_challenger.OFF_HERE]
ck("no text names the second look, or says the reviewer stands in for the challenger",
   all("second look" not in t.lower() and "instead of the challenger" not in t for t in texts), texts)
ck("no em dash", all("—" not in t for t in texts))

import shutil  # noqa: E402
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
