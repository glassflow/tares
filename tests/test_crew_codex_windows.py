"""A crew on Codex on Windows is refused before anything is set up (TR-1852), unless its preview is on (TR-1906).

Codex on Windows is a preview, off until a real Windows run has passed (TR-1897); TARES_CODEX_WINDOWS=1 turns it
on, and tests/test_crew_codex_port.py runs a station that way. Here it is off. Each case runs against a
fake Tares whose runtime slot holds Codex, in a throwaway crew home, with no `claude` and no `codex` on PATH. The
platform is passed in as "win32", the way tares/crew/claude.py takes it, so every case runs on any OS. On Windows
(the windows-crew job) each section runs a second time with no platform passed in, as the commands run there.

 a. the refusal itself: it says why and what to do (the preview among it), and only Windows is refused;
 b. `crew up`: exits 1 with the refusal before any setup question, and leaves no crew home, key, crew.json
    change, settings on Tares or station file; with --json it is the error document; a machine with Claude Code
    on it is refused the same; with another platform it goes on to the codex checks, still before anything is
    written; a crew on Claude Code is not refused; in a terminal the setup box is not shown for such a crew;
 c. the direct starts: revive, revive --fresh, restart and a wake's restart of a station recorded on Codex,
    spawn of a builder and of a helper, launch, start_stations and codex.start: each is refused, and the crew home
    is byte for byte as it was (no lock, launch copy, settings, grants, Codex folder or worktrees folder), and
    Tares is not asked for a launch; a crew that has recorded nothing on a Codex cell is refused the same;
 d. `doctor`: a FIX line for a crew on Codex on Windows, with what to do; none on another platform, and none
    for a crew on Claude Code;
 e. on Windows only: `tares factory revive`, `restart` and `spawn` as a person runs them exit 1 with the refusal
    and write nothing; `doctor` prints the FIX line, and with --json the check is not ok.

The windows-crew job counts more checks than macOS and Linux (the second run and e.); its floor in
tests/ci_windows.py keeps the test from quietly running none there.

Run: python tests/test_crew_codex_windows.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcw-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), FACTORY_HOME=str(SCRATCH / "factory-home"),
                  FACTORY_CREW_HOME=str(SCRATCH / "unused"), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  PATH=str(BIN))   # an empty folder: no claude, no codex
_crew_guard.install()   # a start must not reach the real ~/factory (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

from tares import cli  # noqa: E402
from tares.crew import codex as cx  # noqa: E402
from tares.crew import doctor, doctor_codex, launch, lifecycle, state, stations, up  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
KEY = "tok-fake-codex-windows-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
PLUGIN = ROOT / "claude-plugin"
_n = [0]


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {str(detail)[:600]}"))


def tree(root: Path):
    """Every folder and file under root, each file with its bytes; None when root does not exist."""
    if not root.exists():
        return None
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes()) for p in sorted(root.rglob("*"))}


def place(made=True, setup=None):
    """A crew home: <tmp>/crew, made by launch_support (crew.json, stations.json, the folders) or not made at all."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    if made:
        LS.make_crew(tmp, setup or {})
    return CrewPaths.at(tmp / "crew")


def tares(runtime="codex", **world):
    t = LS.FakeTares({"runtime": runtime, "token": KEY, **world})
    t.__enter__()
    return t


def environ(paths, t, key=False):
    """The environment a command runs in: this crew home and this Tares; the person's key only when asked."""
    os.environ.update(FACTORY_CREW_HOME=paths.raw, TARESD_URL=t.url, TARES_FACTORY_MCP_URL=t.url + "/mcp")
    os.environ.pop("TARES_AUTH_TOKEN", None)
    if key:
        os.environ["TARES_AUTH_TOKEN"] = KEY
    return dict(os.environ)


class Stdin(io.StringIO):
    """Answers for any question, and a record of whether one was read."""
    read_from = False

    def readline(self, *a):
        Stdin.read_from = True
        return super().readline(*a)

    def read(self, *a):
        Stdin.read_from = True
        return super().read(*a)

    def isatty(self):
        return False


def run(fn, argv, env, **kw):
    """(exit code, stdout, stderr) of a command called as the dispatcher calls it, with answers on stdin."""
    out, err = io.StringIO(), io.StringIO()
    Stdin.read_from = False
    stdin, sys.stdin = sys.stdin, Stdin("1\n" * 40)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = fn(argv, env, **kw)
    finally:
        sys.stdin = stdin
    return code, out.getvalue(), err.getvalue()


def refused(fn, *a, **kw):
    """The refusal's message when fn dies with one, else what it did."""
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            fn(*a, **kw)
    except CrewError as e:
        return e.message
    except Exception as e:   # noqa: BLE001  (a check fails on it, with what it was)
        return f"raised {type(e).__name__}: {e}"
    return f"went on: {out.getvalue()}{err.getvalue()}"[-400:]


def writes(t):
    """What the fake Tares was asked that is not a read."""
    return [r["path"] for r in t.log if r.get("method") == "PUT" or r.get("post")]


def recorded():
    """A crew recorded on Codex: its orchestrator and reviewer, active, each with a conversation."""
    paths = place(made=False)
    rows = {s: {"role": r, "parent": "", "project": "", "repo": "", "cwd": str(paths.worktrees_dir), "id": "",
                "sessionId": f"thr-{r}", "model": "", "effort": "", "status": "active", "runtime": "codex",
                "startedAt": "2026-12-01T00:00:00Z", "codex": {"version": "0.171.0"}}   # no process: none runs
            for s, r in ((ORCH, "orchestrator"), (REV, "reviewer"))}
    LS.make_crew(paths.home.parent, {"token": KEY, "stations": rows})
    return paths


# ---------------------------------------------------------------------------------------------
print("a. the refusal")
try:
    cx.refuse_windows("win32")
    said = ""
except CrewError as e:
    said = e.message
ck("on win32 a Codex start is refused, with why and what to do", said == cx.WINDOWS_TEXT
   and "preview" in said and "TARES_CODEX_WINDOWS to 1" in said and "macOS or Linux" in said
   and "runtime claude_code" in said, said)
ck("its words have no em dash", "\u2014" not in cx.WINDOWS_TEXT + cx.WINDOWS_FIX)
ck("macOS and Linux are not refused", refused(cx.refuse_windows, "darwin").startswith("went on")
   and refused(cx.refuse_windows, "linux").startswith("went on"))
ck("with no platform passed in, this machine's is used", cx.on_windows() == (sys.platform == "win32"))


def section_up(platform, tag):
    print(f"b. crew up ({tag})")
    kw = {"platform": platform}
    t = tares()
    paths = place(made=False)
    env = environ(paths, t, key=True)
    code, out, err = run(up.cmd_crew_up, ["crew", "up"], env, **kw)
    ck(f"{tag}: crew up of a crew on Codex exits 1 with the refusal", code == 1 and cx.WINDOWS_TEXT in err, (code, err))
    ck(f"{tag}: it asks no setup question and reads no answer", not Stdin.read_from
       and "recommended" not in err and "?" not in err.replace(cx.WINDOWS_TEXT, ""), err)
    ck(f"{tag}: no crew home is made", not paths.home.exists(), tree(paths.home))
    ck(f"{tag}: nothing is saved on Tares, and the MCP endpoint is not even asked", not writes(t), writes(t))
    ck(f"{tag}: no station is started", "Starting the crew" not in err and "started" not in err, err)
    t.__exit__()

    t = tares()
    paths = place()
    paths.crew_cfg.write_text('{"crew_name": "crew"}\n', encoding="utf-8")   # the defaults would be merged under it
    before = tree(paths.home)
    env = environ(paths, t, key=True)
    code, out, err = run(up.cmd_crew_up, ["crew", "up"], env, **kw)
    ck(f"{tag}: in a crew home that exists, the same refusal", code == 1 and cx.WINDOWS_TEXT in err, (code, err))
    ck(f"{tag}: the crew home is byte for byte as it was: no key kept, crew.json not merged, no station file",
       tree(paths.home) == before and not paths.token_file.exists(), sorted(tree(paths.home) or {}))
    ck(f"{tag}: and nothing is saved on Tares", not writes(t), writes(t))

    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--json", "--yes"], env, **kw)
    doc = json.loads(out) if out.strip() else {}
    ck(f"{tag}: with --json it is the error document, with the refusal", code == 1
       and (doc.get("error") or {}).get("message") == cx.WINDOWS_TEXT and tree(paths.home) == before, (code, out, err))

    claude = BIN / ("claude.exe" if os.name == "nt" else "claude")
    env_claude = dict(env, CLAUDE_BIN=str(claude))
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes"], env_claude, **kw)
    ck(f"{tag}: a machine with Claude Code on it is refused the same: the crew is on Codex",
       code == 1 and cx.WINDOWS_TEXT in err and tree(paths.home) == before, (code, err))
    ck(f"{tag}: in a terminal, the setup box is not shown for this crew", cli.codex_on_windows(env, paths.home, platform))
    t.__exit__()

    t = tares("claude_code")
    paths = place(made=False)
    env = environ(paths, t, key=True)
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes"], env, **kw)
    ck(f"{tag}: a crew on Claude Code is not refused for Windows (here it has no claude)", code == 1
       and cx.WINDOWS_WHY not in err and "claude not found" in err, err)
    ck(f"{tag}: and its setup box is shown", not cli.codex_on_windows(env, paths.home, platform))
    t.__exit__()


section_up("win32", "win32 passed in")

t = tares()
paths = place(made=False)
env = environ(paths, t, key=True)
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes"], env, platform="linux")
ck("on Linux crew up goes past the platform to the codex checks, still before anything is written", code == 1
   and "codex not found on PATH" in err and cx.WINDOWS_WHY not in err and not paths.home.exists()
   and not writes(t), (code, err))
asked = len(t.log)
ck("and off Windows the setup box asks Tares nothing about the runtime",
   not cli.codex_on_windows(env, paths.home, "linux") and len(t.log) == asked)
t.__exit__()


def section_starts(platform, tag):
    print(f"c. the direct starts ({tag})")
    kw = {"platform": platform}
    t = tares()
    paths = recorded()
    shutil.rmtree(paths.worktrees_dir)   # start_stations makes it for a crew on Codex: it must not be made here
    repo = paths.home.parent / "repo"
    repo.mkdir()
    env = environ(paths, t)
    before = tree(paths.home)
    with TaresClient(paths, env, say=lambda _m: None) as c:
        cases = [
            ("revive", lambda: lifecycle.revive(c, paths, [REV], claude_bin="", **kw)),
            ("revive --fresh", lambda: lifecycle.revive(c, paths, [REV, "--fresh"], claude_bin="", **kw)),
            ("restart", lambda: lifecycle.restart(c, paths, [REV], claude_bin="", **kw)),
            ("restart --fresh", lambda: lifecycle.restart(c, paths, [REV, "--fresh", "go on"], claude_bin="", **kw)),
            ("a wake's restart", lambda: lifecycle.restart(c, paths, [REV, "wake up"], claude_bin="",
                                                           only_between_turns=True, **kw)),
            ("spawn builder", lambda: stations.spawn(c, paths, ["builder", "Links", "m1", str(repo), "a task"], **kw)),
            ("spawn helper", lambda: stations.spawn(c, paths, ["helper", REV, "look", "a task"], **kw)),
            ("launch", lambda: launch.launch(c, ORCH, "orchestrator", "", "", "", str(paths.home), "", "", "boot",
                                             **kw)),
            ("start_stations", lambda: up.start_stations(c, env, ["orchestrator", "reviewer"], **kw)),
            ("codex.start, the last guard", lambda: cx.start(c, REV, {"env": {}, "args": [], "settings": {}},
                                                              str(paths.home), "boot", {}, **kw)),
        ]
        for name, fn in cases:
            said = refused(fn)
            ck(f"{tag}: {name} of a crew on Codex is refused, and nothing of the crew or the station is written",
               said == cx.WINDOWS_TEXT and tree(paths.home) == before, (said, sorted(set(tree(paths.home) or {})
                                                                               ^ set(before or {}))))
    ck(f"{tag}: the builder's repo is left alone (no .factory folder)", not (repo / ".factory").exists())
    ck(f"{tag}: Tares is never asked for a launch, and nothing is written there",
       not [r for r in t.log if "/launch" in r["path"]] and not writes(t), [r["path"] for r in t.log])
    t.__exit__()

    t = tares()
    paths = place(setup={"token": KEY})
    env = environ(paths, t)
    before = tree(paths.home)
    with TaresClient(paths, env, say=lambda _m: None) as c:
        for name, fn in (
                ("launch", lambda: launch.launch(c, ORCH, "orchestrator", "", "", "", str(paths.home), "", "", "boot",
                                                 **kw)),
                ("spawn helper", lambda: stations.spawn(c, paths, ["helper", ORCH, "look", "a task"], **kw)),
                ("start_stations", lambda: up.start_stations(c, env, ["orchestrator"], **kw))):
            said = refused(fn)
            ck(f"{tag}: a crew that has recorded nothing on a Codex cell: {name} is refused the same",
               said == cx.WINDOWS_TEXT and tree(paths.home) == before, said)
    t.__exit__()


section_starts("win32", "win32 passed in")

t = tares()
paths = recorded()
env = environ(paths, t)
with TaresClient(paths, env, say=lambda _m: None) as c:
    asked = len(t.log)
    launch.refuse_codex_on_windows(c, "linux")
    ck("off Windows the check before a launch asks Tares nothing", len(t.log) == asked)
t.__exit__()
t = tares("claude_code")
paths = place(setup={"token": KEY})
env = environ(paths, t)
with TaresClient(paths, env, say=lambda _m: None) as c:
    ck("a crew on Claude Code is not refused before a launch on win32",
       refused(launch.refuse_codex_on_windows, c, "win32").startswith("went on"))
t.__exit__()


def section_doctor(platform, tag):
    print(f"d. doctor ({tag})")
    t = tares()
    paths = place(setup={"token": KEY})
    env = environ(paths, t)
    d = doctor.Doctor(env, paths, root=str(PLUGIN), platform=platform)
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        rows = d.collect()
    by = {r.id: r for r in rows}
    row = by.get("codex_platform")
    ck(f"{tag}: a crew on Codex gets a FIX line that says why and what to do", row is not None and row.level == "fix"
       and row.message == cx.WINDOWS_TEXT and row.fix == cx.WINDOWS_FIX
       and row.line().startswith("  FIX") and "runtime claude_code" in row.line(), row and row.line())
    ck(f"{tag}: it is the first of the Codex machine's rows", [r.id for r in rows][:2] == ["codex_platform", "codex"],
       [r.id for r in rows][:4])
    ck(f"{tag}: nothing of Claude Code's is asked", "claude" not in by, sorted(by))
    t.__exit__()


section_doctor("win32", "win32 passed in")
rows, _ = doctor_codex.machine(dict(os.environ), "linux")
ck("on Linux the Codex machine has no platform row", "codex_platform" not in [r[1] for r in rows], rows)
rows, _ = doctor_codex.machine(dict(os.environ), "darwin")
ck("nor on macOS", "codex_platform" not in [r[1] for r in rows], rows)
t = tares("claude_code")
paths = place(setup={"token": KEY})
env = environ(paths, t)
d = doctor.Doctor(env, paths, root=str(PLUGIN), platform="win32")
with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
    by = {r.id: r for r in d.collect()}
ck("a crew on Claude Code on win32 gets no such line", "codex_platform" not in by and "claude" in by, sorted(by))
t.__exit__()

# ---------------------------------------------------------------------------------------------
if sys.platform == "win32":
    # The windows-crew job: the same sections with nothing passed in, then the commands as a person runs them.
    section_up(None, "this Windows")
    section_starts(None, "this Windows")
    section_doctor(None, "this Windows")
    print("e. the commands on this Windows")
    t = tares()
    paths = recorded()
    env = environ(paths, t)
    state.merge_crew_defaults(paths)   # what every command does first: crew.json as it writes it
    before = tree(paths.home)
    for name, fn, argv in (("revive", lifecycle.cmd_revive, ["revive", REV]),
                           ("restart", lifecycle.cmd_restart, ["restart", REV]),
                           ("spawn", stations.cmd_spawn, ["spawn", "helper", REV, "look", "a task"])):
        code, out, err = run(fn, argv, env)
        ck(f"`tares factory {name}` exits 1 with the refusal and writes nothing", code == 1 and cx.WINDOWS_TEXT in err
           and tree(paths.home) == before, (code, err))
    code, out, err = run(doctor.cmd_doctor, ["doctor"], env)
    ck("`tares factory doctor` prints the FIX line and exits 1", code == 1
       and f"  FIX   {cx.WINDOWS_TEXT}" in out.splitlines(), out)
    code, out, err = run(doctor.cmd_doctor, ["doctor", "--json"], env)
    doc = json.loads(out) if out.strip() else {}
    hit = [c for c in doc.get("checks") or [] if c.get("id") == "codex_platform"]
    ck("and with --json the check is there, not ok", code == 1 and hit and hit[0]["ok"] is False
       and hit[0]["level"] == "fix", out[:400])
    t.__exit__()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
