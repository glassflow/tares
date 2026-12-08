"""Planning on a crew that runs on GitHub Copilot CLI is refused, never opened in another runtime (TR-1881).

`tares factory spec` and `session` open the person's own Claude Code, or their own Codex on a Codex crew. A crew
on Copilot has no planning session yet. Until it has one the two commands say so and start nothing: the person's
prompt is not handed to Claude Code in Copilot's place. A fake `claude` and a fake `codex` record every call.

 a. a crew recorded on Copilot (crew.json, or its stations' rows): spec and session are refused by name, with the
    preview on or off, and neither claude nor codex is started; Tares is not asked for the runtime;
 b. a crew that has recorded nothing starts on the factory's runtime, so that one decides, with the preview on
    or off (`crew up` refuses a Copilot factory with the preview off: planning does not open Claude Code for
    it either); a Tares that cannot say leaves planning as before;
 c. the same commands on a Claude Code crew open claude, so a fall-through would have been seen here.

Unix only: on Windows the test says so and passes.
Run: python tests/test_crew_copilot_planning.py
"""
import io
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: the fake claude is a script\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402

SCRATCH = Path(tempfile.mkdtemp(prefix="tcop-", dir="/tmp"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX",
                                                  "COPILOT"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
CALLS = SCRATCH / "calls.txt"
for name in ("claude", "codex"):
    (BIN / name).write_text(f"#!{sys.executable}\nimport sys\n"
                            f"open({str(CALLS)!r}, 'a').write({name!r} + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n")
    (BIN / name).chmod(0o755)
(BIN / "git").symlink_to(subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip())
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  PATH=str(BIN))
_crew_guard.install()

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
from tares.crew import person  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
TOKEN = "tok-fake-copilot-planning-0123456789"
COPILOT = "github_copilot"
PREVIEW = "TARES_COPILOT_PREVIEW"
REFUSAL = "planning is not available for a crew on GitHub Copilot CLI yet"
_n = [0]


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def calls():
    return CALLS.read_text().splitlines() if CALLS.exists() else []


def crew(factory, stations=None, cfg=None, preview=True):
    """A crew home and a fake Tares whose runtime slot holds `factory`. Returns (tares, paths, env)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": TOKEN, "stations": stations or {}, "crew": cfg or {}})
    tares = LS.FakeTares({"runtime": factory})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    env = {**os.environ, "FACTORY_CREW_HOME": str(paths.home), "TARESD_URL": tares.url,
           "TARES_FACTORY_MCP_URL": tares.url + "/mcp", "TARES_PLANNING_EXEC": "1"}
    if preview:
        env[PREVIEW] = "1"
    return tares, paths, env


def run(fn, argv, env, cwd):
    out, err = io.StringIO(), io.StringIO()
    here = os.getcwd()
    os.chdir(cwd)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = fn(argv, env)
    finally:
        os.chdir(here)
    return code, out.getvalue(), err.getvalue()


def dies(fn, *a, **kw):
    """The text a call dies with, "" when it does not."""
    try:
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            fn(*a, **kw)
    except CrewError as e:
        return str(e)
    return ""


def asked_runtime(tares, since=0):
    return [x for x in tares.log[since:] if "integrations/effective" in x.get("path", "")]


REPO = SCRATCH / "repo"
REPO.mkdir()
for argv in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "first"]):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=REPO, check=True)
COMMANDS = (("spec", person.cmd_spec, ["spec", "--project", "calc", "add subtract to calc.py"]),
            ("session", person.cmd_session, ["session", "--new", "a todo app"]))

# ---------------------------------------------------------------------------------------------
print("a. a crew recorded on Copilot")
for how, kw in (("crew.json", {"cfg": {"runtime": COPILOT}}),
                ("its stations", {"stations": {"crew-orchestrator": {"role": "orchestrator", "status": "active",
                                                                     "runtime": COPILOT}}})):
    for preview in (True, False):
        # the factory is on Claude Code, and claude is installed: the crew's own record decides
        tares, paths, env = crew("claude_code", preview=preview, **kw)
        for name, fn, argv in COMMANDS:
            code, out, err = run(fn, argv, env, REPO)
            ck(f"{name}, recorded by {how}, the preview {'on' if preview else 'off'}: refused by name, and nothing "
               "is started", code == 1 and REFUSAL in err and "Nothing was started" in err and not calls()
               and "opening" not in err, (code, err[-300:], calls()))
        ck("  and Tares is not asked for the runtime", not asked_runtime(tares), asked_runtime(tares))
        with TaresClient(paths, env, say=lambda _m: None) as c:
            said = dies(person.person_claude, c, env, str(REPO), "x-spec", "spec", "/tares:spec")
            ck("  the call that opens the person's session refuses too, whoever makes it",
               REFUSAL in said and not calls(), (said, calls()))
        tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. a crew that has recorded nothing")
for preview in (True, False):
    tares, paths, env = crew(COPILOT, preview=preview)
    for name, fn, argv in COMMANDS:
        code, out, err = run(fn, argv, env, REPO)
        ck(f"{name}, the factory on Copilot and the preview {'on' if preview else 'off'}: refused as the "
           "factory's runtime, and nothing is started",
           code == 1 and REFUSAL in err and "it is the factory's runtime" in err and "Nothing was started" in err
           and not calls() and "opening" not in err, (code, err[-300:], calls()))
    with TaresClient(paths, env, say=lambda _m: None) as c:
        n = len(tares.log)
        said = dies(person.person_claude, c, env, str(REPO), "x-spec", "spec", "/tares:spec")
        ck("  the call that opens the person's session refuses too, and asks Tares once",
           REFUSAL in said and not calls() and len(asked_runtime(tares, n)) == 1
           and person.on_copilot(c, env) and len(asked_runtime(tares, n)) == 1, (said, calls(), asked_runtime(tares, n)))
    tares.__exit__(None, None, None)
tares, paths, env = crew(COPILOT, preview=False)
(SCRATCH / "emptybin").mkdir()
code, out, err = run(person.cmd_spec, COMMANDS[0][2], {**env, "PATH": str(SCRATCH / "emptybin")}, REPO)
ck("on a machine with no claude it is still refused as Copilot's: nobody is told to install Claude Code for it",
   code == 1 and REFUSAL in err and "claude not found" not in err, (code, err[-300:]))
tares.__exit__(None, None, None)
for preview in (True, False):
    tares, paths, env = crew("claude_code", preview=preview)
    with TaresClient(paths, env, say=lambda _m: None) as c:
        ck(f"the factory on Claude Code, the preview {'on' if preview else 'off'}: not Copilot",
           not person.on_copilot(c, env))
    tares.__exit__(None, None, None)
tares, paths, env = crew(COPILOT, preview=False)
tares.__exit__(None, None, None)   # Tares is gone: nobody can say what the factory's runtime is
with TaresClient(paths, env, say=lambda _m: None) as c:
    ck("a Tares that cannot say: not Copilot, and planning is as before", not person.on_copilot(c, env))

# ---------------------------------------------------------------------------------------------
print("c. the same commands on a Claude Code crew")
tares, paths, env = crew("claude_code", preview=False)
code, out, err = run(person.cmd_spec, COMMANDS[0][2], env, REPO)
got = calls()
ck("spec opens claude with the person's prompt: a fall-through on a Copilot crew would have been seen above",
   len(got) == 1 and got[0].startswith("claude ") and "add subtract to calc.py" in got[0] and REFUSAL not in err,
   (code, got, err[-300:]))
tares.__exit__(None, None, None)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
