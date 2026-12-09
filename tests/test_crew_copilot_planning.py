"""Planning and a person's project session on a crew that runs on GitHub Copilot CLI (TR-1888).

`tares factory spec` and `session` open the person's own Claude Code, or their own Codex on a Codex crew. On a
crew that runs on Copilot they open the person's own `copilot` (tares/crew/person.py `person_copilot`): in the
repo, with the person's own home and so their own sign-in, the spec or session manual as custom instructions,
the crew's Tares MCP endpoint for that one session, and the first prompt. It is no station: nothing of the
crew's is written. The prompt is never handed to another runtime in Copilot's place.

The `copilot` here is two stand-ins behind one name: the server of tests/factory/fake_copilot.py for what is
asked before anything opens (`--version`, and `--headless` for the sign-in), and a recorder for the session
itself, which writes down what it was given and may make one call to the Tares MCP server it was told of. A
fake `claude` and a fake `codex` record every call too: neither is ever started for a Copilot crew.

 a. dispatch: a crew recorded on Copilot (crew.json, or its stations' rows) opens Copilot for `spec` and for
    `session`; what it is given; the repo it opens in; in a terminal it is Copilot's interactive session;
 b. a crew that has recorded nothing starts on the factory's runtime, so that one decides;
 c. what is missing is said before anything is asked or opened: the preview, the program, an old version, a
    sign-in. The sign-in asked is the person's own, not a station's;
 d. the session reaches the same Tares, with the crew's key, the crew and the project;
 e. a project that is there is opened again in its own repo, bound to it; one the crew holds is left alone,
    and one taken over from the crew opens as taken over;
 f. nothing of a running crew changes: its roster, its runtime, its stations' files, its events;
 g. the same commands on a Claude Code crew and on a Codex crew open claude and codex, as before;
 h. the entry points: the command the console gives, and the command as it is typed in a terminal.

Unix only: on Windows the test says so and passes.
Run: python tests/test_crew_copilot_planning.py
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: the fake copilot is a script\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402

SCRATCH = Path(tempfile.mkdtemp(prefix="tcop-", dir="/tmp"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "FAKE_COPILOT",
                                                  "FAKE_PERSON", "CLAUDE", "CODEX", "COPILOT", "GH_", "GITHUB_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
TMP = SCRATCH / "tmp"
TMP.mkdir()
tempfile.tempdir = str(TMP)
CALLS = SCRATCH / "calls.txt"          # claude and codex: one line a call
RECORD = SCRATCH / "copilot.jsonl"     # the person's Copilot session: one line a session
ASKED = SCRATCH / "copilot-asked.txt"  # every start of `copilot`: its home, its Copilot folder, and what for
ACCOUNT = SCRATCH / "account.json"     # the sign-in the stand-in server reports; no file: signed in
for name in ("claude", "codex"):
    (BIN / name).write_text(f"#!{sys.executable}\nimport sys\n"
                            f"open({str(CALLS)!r}, 'a').write({name!r} + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n")
    (BIN / name).chmod(0o755)
SESSION = SCRATCH / "person_copilot.py"
SESSION.write_text(f'''import json, os, stat, sys, urllib.request
argv = sys.argv[1:]
def after(flag):
    return argv[argv.index(flag) + 1] if flag in argv else ""
def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode) if path else None
arg = after("--additional-mcp-config")
mcp_file = arg[1:] if arg.startswith("@") else ""
mcp = json.load(open(mcp_file)) if mcp_file else None
dirs = [d for d in os.environ.get("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", "").split(",") if d]
rules = os.path.join(dirs[0], "AGENTS.md") if dirs else ""
answer = None
if os.environ.get("FAKE_PERSON_CALL") and mcp:   # one call to the Tares MCP server, as the session makes them
    srv = mcp["mcpServers"]["tares"]
    body = {{"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {{"name": os.environ["FAKE_PERSON_CALL"], "arguments": {{}}}}}}
    req = urllib.request.Request(srv["url"], data=json.dumps(body).encode(), method="POST",
                                 headers={{"Content-Type": "application/json", **srv["headers"]}})
    answer = json.load(urllib.request.urlopen(req, timeout=10))
with open({str(RECORD)!r}, "a") as f:
    f.write(json.dumps({{"argv": argv, "cwd": os.getcwd(), "mcp": mcp, "mcp_file": mcp_file, "mcp_mode": mode(mcp_file),
                         "rules_file": rules, "rules": open(rules).read() if rules else "", "rules_mode": mode(rules),
                         "dir_mode": mode(dirs[0]) if dirs else None, "answer": answer,
                         "home": os.environ.get("HOME"), "copilot_home": os.environ.get("COPILOT_HOME"),
                         "env": {{k: v for k, v in os.environ.items() if k.startswith(("TARES", "FACTORY", "COPILOT"))}}}}) + "\\n")
sys.exit(int(os.environ.get("FAKE_PERSON_EXIT") or 0))
''')
(BIN / "copilot").write_text(f'''#!/bin/sh
kind=session
case " $* " in
  *" --headless "*) kind=server ;;
  *" --version "*) kind=version ;;
esac
printf '%s|%s|%s\\n' "$HOME" "$COPILOT_HOME" "$kind" >> "{ASKED}"
[ "$kind" = session ] || exec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"
exec "{sys.executable}" "{SESSION}" "$@"
''')
(BIN / "copilot").chmod(0o755)
(BIN / "git").symlink_to(subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip())
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"), TMPDIR=str(TMP),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  TARES_FAKE_COPILOT_SDK=str(HERE / "factory" / "fake_copilot_sdk.py"),
                  FAKE_COPILOT_ACCOUNT=str(ACCOUNT), PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))
_crew_guard.install()

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
from tares.crew import copilot as cp  # noqa: E402
from tares.crew import launch, person, role_text  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
TOKEN = "tok-fake-copilot-planning-0123456789"
COPILOT = "github_copilot"
PREVIEW = "TARES_COPILOT_PREVIEW"
SIGNED_OUT = {"auth": {"isAuthenticated": False, "statusMessage": "Not authenticated"}}
KIT = str(ROOT / "claude-plugin")
_n = [0]


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def calls():
    return CALLS.read_text().splitlines() if CALLS.exists() else []


def sessions():
    return [json.loads(x) for x in RECORD.read_text().splitlines()] if RECORD.exists() else []


def asked(kind=None):
    """Every start of `copilot` so far: (HOME, COPILOT_HOME, what for: version, server or session)."""
    rows = [tuple(x.split("|")) for x in ASKED.read_text().splitlines()] if ASKED.exists() else []
    return [r for r in rows if kind in (None, r[2])]


def flag(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


def allowed(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--allow-tool"]


def denied(argv):
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--deny-tool"]


def crew(factory, stations=None, cfg=None, preview=True, world=None):
    """A crew home and a fake Tares whose runtime slot holds `factory`. Returns (tares, paths, env)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": TOKEN, "stations": stations or {}, "crew": cfg or {}})
    tares = LS.FakeTares({"runtime": factory, "token": TOKEN, "routes": {"/api/projects": (200, {"projects": []})},
                          **(world or {})})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    env = {**os.environ, "FACTORY_CREW_HOME": str(paths.home), "TARESD_URL": tares.url,
           "TARES_FACTORY_MCP_URL": tares.url + "/mcp", "TARES_PLANNING_EXEC": "1"}
    if preview:
        env[PREVIEW] = "1"
    return tares, paths, env


def run(fn, argv, env, cwd, typed="", environ=None):
    """One command, in `cwd`, with `typed` as what the person types. `environ` is set in this process too, for
    what the command reads from there (the version `copilot --version` is asked for)."""
    out, err = io.StringIO(), io.StringIO()
    here, stdin, kept = os.getcwd(), sys.stdin, {k: os.environ.get(k) for k in environ or {}}
    os.chdir(cwd)
    os.environ.update(environ or {})
    sys.stdin = io.StringIO(typed)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = fn(argv, {**env, **(environ or {})})
    finally:
        os.chdir(here)
        sys.stdin = stdin
        for k, v in kept.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    return code, out.getvalue(), err.getvalue()


def asked_runtime(tares, since=0):
    return [x for x in tares.log[since:] if "integrations/effective" in x.get("path", "")]


def snapshot(home: Path) -> dict:
    """Every file under a crew home: its bytes' hash and when it was last written."""
    return {str(p.relative_to(home)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(home.rglob("*")) if p.is_file()}


def git(cwd, *argv):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *argv], cwd=cwd, check=True)


def repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "commit", "-q", "--allow-empty", "-m", "first")
    return path


REPO = repo(SCRATCH / "repo")
(REPO / "src" / "calc").mkdir(parents=True)
WORK = SCRATCH / "work"                     # a folder that is no repo and holds two
repo(WORK / "api")
repo(WORK / "web")
ELSEWHERE = SCRATCH / "elsewhere"
ELSEWHERE.mkdir()
ORCH = {"crew-orchestrator": {"role": "orchestrator", "status": "active", "runtime": COPILOT, "sessionId": "sess-orch-1"}}
SPEC = ["spec", "--project", "calc", "Add multiply(a, b) and test it"]
NEW_SESSION = ["session", "--new", "a todo app"]

# ---------------------------------------------------------------------------------------------
print("a. a crew recorded on Copilot opens the person's own Copilot")
spec_manual = role_text.manual(KIT, role_text.COPILOT, "spec")
session_manual = role_text.manual(KIT, role_text.COPILOT, "session")
for how, kw in (("crew.json", {"cfg": {"runtime": COPILOT}}), ("its stations", {"stations": ORCH})):
    # the factory is on Claude Code, and claude and codex are installed: the crew's own record decides
    tares, paths, env = crew("claude_code", **kw)
    n = len(sessions())
    code, out, err = run(person.cmd_spec, SPEC, env, REPO / "src" / "calc")
    got = sessions()[n:]
    s = got[0] if got else {}
    argv = s.get("argv") or []
    ck(f"spec, the crew recorded by {how}: one Copilot session, and neither claude nor codex",
       code == 0 and len(got) == 1 and not calls(), (code, err[-400:], calls()))
    ck("  Tares is not asked for the runtime: the crew's own record says", not asked_runtime(tares), asked_runtime(tares))
    ck("  it opens in the repo's root, though the command was run in a folder inside it, and says so",
       os.path.realpath(s.get("cwd", "")) == os.path.realpath(REPO) and f"planning in the repo {os.path.realpath(REPO)}" in err
       and "opening Copilot as calc-spec in" in err and "with its spec manual" in err and "/tares:spec" not in err,
       (s.get("cwd"), err[-400:]))
    ck("  with no terminal it is one run that takes the prompt as the whole brief: `-p`, no question form, Tares' "
       "tools allowed and nothing else, and no file edit, however small the project: planning builds nothing",
       "-p" in argv and "-i" not in argv and "--no-ask-user" in argv and allowed(argv) == ["tares"]
       and denied(argv) == list(person.COPILOT_SPEC_DENY) and "write" in denied(argv)
       and not any(a in argv for a in ("--allow-all", "--allow-all-tools", "--yolo", "--autopilot")), argv[:14])
    first = flag(argv, "-p") or ""
    ck("  the first prompt is in words, with the project's name and the idea, and says nobody answers",
       first.startswith("Plan a project with me, as your spec manual says. (project name: calc) Add multiply(a, b) and test it")
       and "Nobody answers questions in this run" in first and "/tares:" not in first and "Codex" not in first, first[:200])
    ck("  its instructions are the spec manual for Copilot, whole, in a folder of the session's own that Copilot is "
       "told of; the prompt names the file too",
       s.get("rules") == spec_manual and spec_manual.startswith("You run on GitHub Copilot CLI as the person's own planning session")
       and s["rules_file"] in first and flag(argv, "--add-dir") == os.path.dirname(s["rules_file"])
       and s["env"].get("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", "").split(",")[0] == os.path.dirname(s["rules_file"]),
       (s.get("rules", "")[:80], s.get("rules_file")))
    srv = ((s.get("mcp") or {}).get("mcpServers") or {}).get("tares") or {}
    ck("  Tares is an MCP server of this one session: the crew's endpoint, its key and the crew's name",
       srv.get("type") == "http" and srv.get("url") == tares.url + "/mcp" and srv.get("tools") == ["*"]
       and srv.get("headers", {}).get("Authorization") == f"Bearer {TOKEN}" and srv["headers"].get("X-Tares-Crew")
       and "X-Tares-Station" not in srv["headers"] and "X-Tares-Role" not in srv["headers"], srv)
    ck("  the key is in a file only the person reads, never on the command line or in the environment",
       TOKEN not in json.dumps(argv) and TOKEN not in json.dumps(s.get("env")) and s.get("mcp_mode") == 0o600
       and s.get("rules_mode") == 0o600 and s.get("dir_mode") == 0o700 and "TARES_AUTH_TOKEN" not in s.get("env", {}),
       (s.get("mcp_mode"), s.get("rules_mode"), s.get("dir_mode")))
    ck("  it runs with the person's own home and Copilot folder: their sign-in, not a station's",
       s.get("home") == str(HOME) and not s.get("copilot_home") and flag(argv, "--name") == "calc-spec"
       and s["env"].get("FACTORY_CREW") and "FACTORY_STATION" not in s["env"]
       and s["env"].get("TARES_FACTORY_MCP_URL") == tares.url + "/mcp", (s.get("home"), s.get("copilot_home")))
    own = os.path.dirname(s.get("mcp_file") or "/x/y")
    ck("  that folder is outside the crew home and the repo, and gone when Copilot ends",
       not os.path.exists(own) and os.path.realpath(TMP) == os.path.dirname(os.path.realpath(own))
       and not list(paths.stations_dir.iterdir()) and not list(TMP.glob("tares-copilot-*")),
       (own, list(paths.stations_dir.iterdir())))
    n = len(sessions())
    code, out, err = run(person.cmd_session, NEW_SESSION, env, REPO)
    got = sessions()[n:]
    s = got[0] if got else {}
    first = flag(s.get("argv") or [], "-p") or ""
    ck(f"session, recorded by {how}: a Copilot session with the session manual, named for the idea, and nothing else",
       code == 0 and len(got) == 1 and not calls() and s.get("rules") == session_manual
       and session_manual.startswith("You run on GitHub Copilot CLI as the person's own project session")
       and first.startswith("new: a todo app") and flag(s["argv"], "--name") == "a-todo-app-session"
       and s["env"].get("TARES_SESSION_NAME") == "a-todo-app-session" and "opening Copilot as a-todo-app-session" in err,
       (code, err[-300:], first[:80]))
    tares.__exit__(None, None, None)

tares, paths, env = crew("claude_code", stations=ORCH)
n = len(sessions())
code, out, err = run(person.cmd_spec, ["spec", "a shop"], env, WORK)
s = (sessions()[n:] or [{}])[0]
ck("a folder that holds the project's repos: Copilot opens in that folder, and the repos are named",
   code == 0 and os.path.realpath(s.get("cwd", "")) == os.path.realpath(WORK)
   and "which holds 2 repo(s): api, web" in err and flag(s.get("argv") or [], "--name") == "a-shop-spec", (code, err[-300:]))
with TaresClient(paths, {k: v for k, v in env.items() if k != "TARES_PLANNING_EXEC"}, say=lambda _m: None) as c:
    real = (sys.stdin.isatty, sys.stdout.isatty)
    n = len(sessions())
    try:
        sys.stdin.isatty = sys.stdout.isatty = lambda: True
        with redirect_stderr(io.StringIO()):
            code = person.person_claude(c, c.env, str(REPO), "calc-spec", "spec", "/tares:spec an idea")
    finally:
        sys.stdin.isatty, sys.stdout.isatty = real
    argv = (sessions()[n:] or [{}])[0].get("argv") or []
    ck("in a terminal it is Copilot's own interactive session, started on the prompt: the person answers its "
       "questions and its prompts, and only Tares' tools are allowed ahead",
       code == 0 and "-i" in argv and "-p" not in argv and "--no-ask-user" not in argv and allowed(argv) == ["tares"]
       and denied(argv) == list(person.COPILOT_SPEC_DENY)
       and "Nobody answers" not in (flag(argv, "-i") or "") and (flag(argv, "-i") or "").startswith("Plan a project with me"),
       argv[:12])
n = len(sessions())
code, out, err = run(person.cmd_spec, ["spec", "Port the Codex importer"], env, REPO)
first = flag((sessions()[n:] or [{}])[0].get("argv") or [], "-p") or ""
ck("the person's own words reach Copilot as they were typed, a runtime's name in them too",
   code == 0 and first.startswith("Plan a project with me, as your spec manual says. Port the Codex importer\n"), first[:120])
n = len(sessions())
code, out, err = run(person.cmd_spec, SPEC, {**env, "FAKE_PERSON_EXIT": "3"}, REPO)
ck("Copilot's own exit code is the command's, and the folder is gone then too",
   code == 3 and len(sessions()) == n + 1 and not list(TMP.glob("tares-copilot-*")), (code, list(TMP.iterdir())))
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. a crew that has recorded nothing")
tares, paths, env = crew(COPILOT)
n, m = len(sessions()), len(calls())
code, out, err = run(person.cmd_spec, SPEC, env, REPO)
ck("the factory on Copilot: planning opens Copilot, though claude and codex are installed, and Tares is asked once",
   code == 0 and len(sessions()) == n + 1 and len(calls()) == m and len(asked_runtime(tares)) == 1
   and "opening Copilot as calc-spec" in err, (code, err[-300:], asked_runtime(tares)))
tares.__exit__(None, None, None)
tares, paths, env = crew("claude_code")
n, m = len(sessions()), len(calls())
code, out, err = run(person.cmd_spec, SPEC, env, REPO)
ck("the factory on Claude Code: claude, and no Copilot",
   len(sessions()) == n and len(calls()) == m + 1 and calls()[-1].startswith("claude "), (calls()[m:], err[-200:]))
tares.__exit__(None, None, None)
tares, paths, env = crew(COPILOT)
tares.__exit__(None, None, None)   # Tares is gone: nobody can say what the factory's runtime is
with TaresClient(paths, env, say=lambda _m: None) as c:
    ck("a Tares that cannot say: not Copilot, and planning is as before", not person.on_copilot(c, env))

# ---------------------------------------------------------------------------------------------
print("c. what is missing is said first, and nothing is opened")
NEW = SCRATCH / "not-a-repo"
NEW.mkdir()


def refused(label, env, want, cwd=REPO, argv=SPEC, fn=person.cmd_spec, environ=None):
    n, m = len(sessions()), len(calls())
    code, out, err = run(fn, argv, env, cwd, environ=environ)
    ck(label, code == 1 and all(w in err for w in want) and "Nothing was started" in err and len(sessions()) == n
       and len(calls()) == m and "opening" not in err, (code, err[-400:]))
    return err


for name, fn, argv in (("spec", person.cmd_spec, SPEC), ("session", person.cmd_session, NEW_SESSION)):
    tares, paths, env = crew("claude_code", stations=ORCH, preview=False)
    refused(f"{name}, the preview off: refused in the words `crew up` has for it, with the switch to set",
            env, [cp.PREVIEW_WHY, f"{PREVIEW}=1"], argv=argv, fn=fn)
    tares.__exit__(None, None, None)
tares, paths, env = crew("claude_code", stations=ORCH)
empty = SCRATCH / "emptybin"
empty.mkdir()
(empty / "git").symlink_to(BIN / "git")
err = refused("no copilot on this machine: said by name", {**env, "PATH": str(empty)}, ["copilot not found on PATH"])
ck("  and nobody is told to install Claude Code for it", "claude" not in err.lower(), err[-300:])
refused("a Copilot older than the one the crew was measured on: said, with how to update it",
        env, ["Copilot CLI 1.0.100 is older than", "npm install -g @github/copilot"], environ={"FAKE_COPILOT_VERSION": "1.0.100"})
ACCOUNT.write_text(json.dumps(SIGNED_OUT))
before = len(asked("server"))
err = refused("nobody signed in: said as Copilot says it, with what to do, before anything is asked of the person",
              env, ["GitHub Copilot CLI finds no sign-in of yours (it says: Not authenticated)", "copilot login",
                    "COPILOT_GITHUB_TOKEN", "run the command again"], cwd=NEW)
ck("  the folder that is no repository was not made one, and nothing was asked about it",
   not (NEW / ".git").exists() and "is not a git repo" not in err and "Choice" not in err, err[-300:])
probes = asked("server")[before:]
ck("  the sign-in asked is the person's own: Copilot started with their home, and no Copilot folder of a station's",
   len(probes) == 1 and probes[0][0] == str(HOME) and probes[0][1] == "", probes)
refused("session, nobody signed in: refused the same way", env, ["finds no sign-in of yours"],
        argv=NEW_SESSION, fn=person.cmd_session)
ACCOUNT.write_text(json.dumps({"about_error": "timed out"}))
n = len(sessions())
code, out, err = run(person.cmd_spec, SPEC, env, REPO)
ck("a Copilot that cannot be asked stops nothing: the reason is said, and the session opens",
   code == 0 and len(sessions()) == n + 1 and "Copilot could not be asked whether you are signed in" in err
   and "timed out" in err, (code, err[-400:]))
ACCOUNT.unlink()
n = len(sessions())
code, out, err = run(person.cmd_spec, SPEC, env, REPO, environ={"FAKE_COPILOT_VERSION": "1.0.999"})
ck("a newer Copilot is said and let through", code == 0 and len(sessions()) == n + 1 and "is newer than" in err, err[-300:])
with TaresClient(paths, env, say=lambda _m: None) as c:
    before = len(asked("server"))
    with redirect_stderr(io.StringIO()):
        person.copilot_ready(c, env)
        person.copilot_ready(c, env)
    ck("one command asks Copilot once, however often it needs the answer", len(asked("server")) == before + 1,
       asked("server")[before:])
before = len(asked())
code, out, err = run(person.cmd_session, ["session", "--new", "x"], {**env, "FACTORY_STATION": "crew-orchestrator"}, REPO)
ck("a station does not open a person's session, and Copilot is not started to find that out",
   code == 1 and "only the person runs this" in err and len(asked()) == before, (err[-200:], asked()[before:]))
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("d. the session reaches the same Tares")
tares, paths, env = crew("claude_code", stations=ORCH, world={"mcp_tool": json.dumps({"crew": "ok"})})
n = len(tares.log)
code, out, err = run(person.cmd_spec, SPEC, {**env, "FAKE_PERSON_CALL": "list_crew"}, REPO)
s = sessions()[-1]
hits = [x for x in tares.log[n:] if x.get("path") == "/mcp" and x.get("method") == "tools/call"]
hit = hits[0] if hits else {}
text = (((s.get("answer") or {}).get("result") or {}).get("content") or [{}])[0].get("text", "")
ck("a tool call of the session's is answered by the crew's Tares: its key is taken, and the call names the crew",
   code == 0 and len(hits) == 1 and hit.get("tool") == "list_crew" and hit.get("auth") == f"Bearer {TOKEN}"
   and hit.get("x-tares-crew") and text == json.dumps({"crew": "ok"}), (hits, text))
ck("  it does not call as a station: no station's name, role or runtime goes with it, and no project before one is made",
   not any(hit.get(h) for h in ("x-tares-station", "x-tares-role", "x-tares-runtime", "x-tares-project")), hit)
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("e. a project that is there")
PROJECTS = {"projects": [{"id": "p-calc", "name": "calc", "kind": "software_factory", "status": "active"},
                         {"id": "p-old", "name": "old", "kind": "software_factory", "status": "done"}]}
routes = {"/api/projects": (200, PROJECTS),
          "/api/projects/p-calc/crew": (200, {"handover": {"repos": [{"path": os.path.realpath(REPO)}]}})}
tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "mcp_tool": "[]"})
for again in (False, True):
    n, k = len(sessions()), len(tares.log)
    code, out, err = run(person.cmd_session, ["session", "calc"], {**env, "FAKE_PERSON_CALL": "get_project"}, ELSEWHERE)
    got = sessions()[n:]
    s = got[0] if got else {}
    argv = s.get("argv") or []
    first = flag(argv, "-p") or ""
    ck(("opened again: the same project, the same repo, a session of the same name"
        if again else "session <project>: Copilot opens in the project's repo, wherever the command was run"),
       code == 0 and len(got) == 1 and os.path.realpath(s.get("cwd", "")) == os.path.realpath(REPO)
       and flag(argv, "--name") == "calc-session" and s.get("rules") == session_manual, (code, err[-300:], s.get("cwd")))
    hits = [x for x in tares.log[k:] if x.get("path") == "/mcp" and x.get("method") == "tools/call"]
    ck("  it is bound to that project: its id goes with every call to Tares, and the prompt names it",
       len(hits) == 1 and hits[0].get("x-tares-project") == "p-calc" and s["env"].get("TARES_PROJECT") == "p-calc"
       and s["env"].get("TARES_PROJECT_NAME") == "calc" and first.startswith("calc\n") and "taken over" not in first
       and not s["env"].get("TARES_SESSION_TAKEOVER"), (hits, first[:60]))
    ck("  it builds: with no terminal it may edit files without asking, and nothing of the spec session's is denied",
       allowed(argv) == ["tares", "write"] and denied(argv) == [] and "--no-ask-user" in argv, argv[:16])
with TaresClient(paths, {k: v for k, v in env.items() if k != "TARES_PLANNING_EXEC"}, say=lambda _m: None) as c:
    real = (sys.stdin.isatty, sys.stdout.isatty)
    n = len(sessions())
    try:
        sys.stdin.isatty = sys.stdout.isatty = lambda: True
        with redirect_stderr(io.StringIO()):
            code = person.person_claude(c, c.env, str(REPO), "calc-session", "session", "/tares:session calc")
    finally:
        sys.stdin.isatty, sys.stdout.isatty = real
    argv = (sessions()[n:] or [{}])[0].get("argv") or []
    ck("  in a terminal it may edit files too: no tool is denied it, and Copilot asks the person before an edit",
       code == 0 and "-i" in argv and allowed(argv) == ["tares"] and denied(argv) == [], argv[:14])
posts = [x.get("path") for x in tares.log if x.get("post") and x.get("path") != "/mcp"]
ck("no project was made for it: Tares was read, and told each time that the session builds the project",
   posts == ["/api/projects/p-calc/session"] * 2, posts)
tares.__exit__(None, None, None)
held = [{"id": "p-calc", "name": "calc", "tickets_done": 1, "tickets_total": 3, "repos": []}]
tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
n = len(sessions())
before = snapshot(paths.home)
code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE)
ck("a project the crew holds is offered for takeover and, unanswered, left with the crew: no session opens",
   code == 0 and len(sessions()) == n and "calc is with the crew: 1 of 3 tickets done" in err
   and "Left with the crew" in err and not [x for x in tares.log if x.get("post") and "takeover" in x.get("path", "")],
   (code, err[-300:]))
ck("  and nothing of the crew changed", snapshot(paths.home) == before)
tares.__exit__(None, None, None)
tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "releasing": [{"id": "p-calc", "name": "calc"}]})
n = len(sessions())
code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE)
s = (sessions()[n:] or [{}])[0]
first = flag(s.get("argv") or [], "-p") or ""
ck("a project taken over from the crew opens as taken over: the session is told, and waits for the builders",
   code == 0 and first.startswith("calc (taken over from the crew)") and s["env"].get("TARES_SESSION_TAKEOVER") == "1"
   and s["env"].get("TARES_PROJECT") == "p-calc" and "was taken over from the crew" in err, (code, first[:80], err[-300:]))
tares.__exit__(None, None, None)

# a takeover on Copilot: nothing wakes the orchestrator for it (the watch runs COPILOT_STEPS), so the person's
# command leaves it the release as its next turn, in its inbox: its controller sends that only between turns
from tares.crew import copilot_station as cs, lifecycle   # noqa: E402

stopped = []
kept_fns = {(m, n): getattr(m, n) for m, n in ((cs, "stop"), (cs, "stop_server"), (cs, "stop_controller"),
                                                 (lifecycle, "restart"))}
for (m, n) in kept_fns:
    setattr(m, n, lambda *a, _n=n, **k: stopped.append(_n))
try:
    for turn in ("idle", "running"):
        tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
        orch = "crew-orchestrator"
        cs.folder(paths, orch).mkdir(parents=True)
        cs._file(paths, orch, "controller.json").write_text(json.dumps(
            {"turn": turn, "delivery": "d-now" if turn == "running" else "", "session": "sess-orch-1"}) + "\n")
        ctl_before = cs._file(paths, orch, "controller.json").read_text()
        n = len(sessions())
        code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE, typed="yes\nbuilding it myself\n")
        s = (sessions()[n:] or [{}])[0]
        waiting = cs.pending(paths, orch)
        doc = json.loads(waiting[0].read_text()) if waiting else {}
        states = cs.last_states(cs.journal(paths, orch))
        ck(f"a takeover with the orchestrator {'between turns' if turn == 'idle' else 'in a turn'}: Tares records it, "
           "and the orchestrator is left the release as its next turn, in its inbox",
           code == 0 and tares.world.get("takeovers") == [{"project": "p-calc", "words": "building it myself"}]
           and len(waiting) == 1 and doc.get("kind") == "takeover"
           and doc.get("text", "").startswith("Something is waiting for you: project calc was taken over, release it.")
           and "release_project" in doc.get("text", "") and "handed the takeover of calc as its next turn" in err
           and s["env"].get("TARES_SESSION_TAKEOVER") == "1", (code, err[-400:], [p.name for p in waiting]))
        ck("  nothing is stopped, restarted or sent into the session: the turn it is in goes on, and the release "
           "is only queued",
           stopped == [] and list(states.values()) == ["queued"]
           and cs._file(paths, orch, "controller.json").read_text() == ctl_before, (stopped, states))
        ck("  and Tares is not told the session builds it, as for a project nobody held: the crew releases it first",
           not [x for x in tares.log if x.get("post") and str(x.get("path", "")).endswith("/session")],
           [x.get("path") for x in tares.log if x.get("post")])
        if turn == "running":
            ck("  and while the turn runs, the station says it works: the controller takes what waits only once "
               "that turn is done (copilot_controller.deliver)",
               cs.controller(paths, orch).get("turn") == "running" and cs.pending(paths, orch) == waiting)
        else:
            n = len(sessions())
            code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE)   # opened again, releasing
            ck("  opened again while it is released: the session goes on waiting, and the release is not handed twice",
               code == 0 and len(cs.pending(paths, orch)) == 1 and "on its way as its next turn already" in err
               and (sessions()[n:] or [{}])[0].get("env", {}).get("TARES_SESSION_TAKEOVER") == "1", err[-300:])
        tares.__exit__(None, None, None)
    # the inbox file is not published once: `hand` has noted it queued, and nothing reached the inbox
    tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
    orch = "crew-orchestrator"
    cs.folder(paths, orch).mkdir(parents=True)
    real_replace, failed = os.replace, []

    def replace_once(src, dst, *a, **k):
        if not failed and os.sep + "inbox" + os.sep in str(dst):
            failed.append(str(dst))
            raise OSError(28, "No space left on device")
        return real_replace(src, dst, *a, **k)

    os.replace = replace_once
    try:
        code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE, typed="yes\n\n")
    finally:
        os.replace = real_replace
    left = cs.last_states(cs.journal(paths, orch))
    ck("an inbox file that is not published: the person is told it was not handed and how to hand it, and the "
       "journal is left with a `queued` line and nothing to take",
       code == 0 and len(failed) == 1 and "could not be handed the takeover" in err and cs.pending(paths, orch) == []
       and list(left.values()) == ["queued"], (failed, left, err[-300:]))
    code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE)   # opened again, releasing
    waiting = cs.pending(paths, orch)
    ck("  opened again, it is handed after all: the `queued` line with no file is no turn on its way",
       code == 0 and len(waiting) == 1 and "handed the takeover of calc as its next turn" in err
       and "on its way as its next turn already" not in err, (err[-300:], [p.name for p in waiting]))
    doc = cs.take(paths, orch, waiting[0]) if waiting else None
    if doc:
        cs.journal_note(paths, orch, doc["id"], "taken")
    code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE)
    ck("  and exactly one release reaches the orchestrator: once its controller has taken it, a third opening "
       "hands nothing more",
       code == 0 and doc is not None and doc.get("kind") == "takeover"
       and doc.get("text", "").startswith("Something is waiting for you: project calc was taken over, release it.")
       and cs.pending(paths, orch) == [] and "on its way as its next turn already" in err
       and len([d for d, st in cs.last_states(cs.journal(paths, orch)).items() if st != "queued"]) == 1, err[-300:])
    tares.__exit__(None, None, None)
    # two commands that open the same project at once: each looks for the takeover on its way and hands it, and
    # `hand` notes it queued before its file is in the inbox. The look and the hand-over are one step, so the
    # second waits for the first and finds its file: one release, however close together they come
    import threading
    from types import SimpleNamespace
    tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
    orch = "crew-orchestrator"
    cs.folder(paths, orch).mkdir(parents=True)
    real_note, start = cs.journal_note, threading.Barrier(6)

    def slow_note(*a, **k):
        if len(a) > 3 and a[3] == "queued":
            time.sleep(0.3)   # between the `queued` line and the file in the inbox: where a second look found nothing
        return real_note(*a, **k)

    cs.journal_note = slow_note
    said = []
    # a client for the look: Tares lists calc as being released (copilot_takeover_turn asks it again where it hands)
    releasing = json.dumps({"projects": [], "releasing": [{"id": "p-calc", "name": "calc"}]})

    def calc_client(paths):
        return SimpleNamespace(paths=paths, tares_http=lambda *_a, **_k: releasing)

    def opens():
        start.wait()
        said.append(person.copilot_takeover_turn(calc_client(paths), "p-calc", "calc"))

    try:
        threads = [threading.Thread(target=opens) for _ in range(6)]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
    finally:
        cs.journal_note = real_note
    waiting = cs.pending(paths, orch)
    ck("six commands that open the same project at once hand its takeover once: one release waits in the "
       "orchestrator's inbox, and the other five are told it is on its way",
       len(said) == 6 and len(waiting) == 1 and len(cs.last_states(cs.journal(paths, orch))) == 1
       and sum("on its way as its next turn already" in x for x in said) == 5
       and sum("handed the takeover of calc as its next turn" in x for x in said) == 1,
       ([p.name for p in waiting], said))
    tares.__exit__(None, None, None)
    # a controller that recovers puts a release an earlier one claimed (in taken/, the journal at `queued`) back
    # in the inbox. Were that to happen after the look read the inbox and before it looked in taken/, the look
    # would find it in neither: the requeue waits for the look and the hand-over (copilot_station.deliveries)
    tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
    orch = "crew-orchestrator"
    cs.folder(paths, orch).mkdir(parents=True)
    first = cs.hand(paths, orch, person.copilot_release_prompt("calc"), kind="takeover", delivery="takeover-pcalc-aaaa1111")
    cs.take(paths, orch, cs.pending(paths, orch)[0])   # claimed; the controller ended before it noted `taken`
    real_pending, mover = cs.pending, []

    def pending_then_requeue(*a, **k):
        seen = real_pending(*a, **k)
        if not mover:   # the inbox is read: now the recovering controller puts the release back
            mover.append(threading.Thread(target=lambda: mover.append(cs.requeue(paths, orch, first))))
            mover[0].start()
            mover[0].join(0.5)
        return seen

    cs.pending = pending_then_requeue
    try:
        said = person.copilot_takeover_turn(calc_client(paths), "p-calc", "calc")
    finally:
        cs.pending = real_pending
    if mover:
        mover[0].join(10)
    waiting = cs.pending(paths, orch)
    ck("a release a recovering controller puts back in line while the takeover is looked for: it is found where "
       "it is, and handed once",
       "on its way as its next turn already" in said and mover[1:] == [True]
       and [p.name.split("-", 1)[1] for p in waiting] == [f"{first}.json"], (said, mover[1:], [p.name for p in waiting]))
    tares.__exit__(None, None, None)
    tares, paths, env = crew("claude_code", stations=ORCH, world={"routes": routes, "projects": held})
    code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE, typed="yes\n\n")
    ck("an orchestrator that was never started on Copilot cannot be left it: the person is given the command that "
       "hands it over, and told when it is safe to run, and the session still opens",
       code == 0 and "could not be handed the takeover" in err and "once it is between turns" in err
       and "tares factory restart crew-orchestrator 'Something is waiting for you: project calc was taken over" in err
       and stopped == [], err[-500:])
    tares.__exit__(None, None, None)
finally:
    for (m, n), fn in kept_fns.items():
        setattr(m, n, fn)

# ---------------------------------------------------------------------------------------------
print("f. nothing of a running crew changes")
tares, paths, env = crew("claude_code", stations={**ORCH, "crew-builder": {
    "role": "builder", "status": "active", "runtime": COPILOT, "sessionId": "sess-build-1", "model": "gpt-5.6-sol"}},
    cfg={"runtime": COPILOT}, world={"routes": routes})
for station in ("crew-orchestrator", "crew-builder"):
    own = cp.station_dir(paths, station)
    (own / "copilot-home").mkdir(parents=True)
    (own / "journal.jsonl").write_text('{"delivery":"d1","step":"done"}\n')
    (own / "copilot-home" / "config.json").write_text("{}\n")
    paths.station_file(station, "copilot.account").write_text(json.dumps({"authenticated": True, "said": "ok"}) + "\n")
paths.events.write_text('{"at":"2026-12-08T10:00:00Z","station":"crew-builder","event":"started","detail":""}\n')
before = snapshot(paths.home)
runtime_before = launch.crew_runtime(paths)
n, k = len(sessions()), len(asked())
for fn, argv, cwd in ((person.cmd_spec, SPEC, REPO), (person.cmd_session, NEW_SESSION, REPO),
                      (person.cmd_session, ["session", "calc"], ELSEWHERE)):
    run(fn, argv, {**env, "FAKE_PERSON_CALL": "list_crew"}, cwd)
after = snapshot(paths.home)
ck("three sessions of the person's ran", len(sessions()) == n + 3, len(sessions()) - n)
ck("the crew home is byte for byte what it was: the roster, crew.json, the key, each station's files, the events",
   after == before, sorted(set(after.items()) ^ set(before.items()))[:6])
ck("the crew runs on what it ran on, and its stations keep their conversations",
   launch.crew_runtime(paths) == runtime_before == COPILOT
   and json.loads(paths.stations.read_text())["crew-builder"]["sessionId"] == "sess-build-1"
   and json.loads(paths.stations.read_text())["crew-orchestrator"]["sessionId"] == "sess-orch-1")
used = {(s["home"], s["copilot_home"]) for s in sessions()[n:]}
ck("no session ran in a station's Copilot folder, or was handed one",
   used == {(str(HOME), None)} and str(paths.home) not in json.dumps([x[:2] for x in asked()[k:]]), (used, asked()[k:]))
mine = "tok-the-persons-own-key-0123456789"
tares.world["token"] = mine     # Tares takes the person's key now; the crew's file holds the older one
n = len(sessions())
code, out, err = run(person.cmd_spec, SPEC, {**env, "TARES_AUTH_TOKEN": mine, "FAKE_PERSON_CALL": "list_crew"}, REPO)
s = (sessions()[n:] or [{}])[0]
srv = ((s.get("mcp") or {}).get("mcpServers") or {}).get("tares") or {}
text = (((s.get("answer") or {}).get("result") or {}).get("content") or [{}])[0].get("text", "")
ck("a person's own key in the environment: the session calls Tares with it, and it is not in Copilot's environment",
   code == 0 and srv.get("headers", {}).get("Authorization") == f"Bearer {mine}" and "error 401" not in text
   and mine not in json.dumps(s.get("env")) and mine not in json.dumps(s.get("argv")), (code, err[-300:], text))
changed = {name for name, _ in set(snapshot(paths.home).items()) ^ set(before.items())}
ck("  as every `tares factory` command it first keeps that key for the crew, in its key file; nothing else of "
   "the crew home changes", changed == {paths.token_file.name} and paths.token_file.read_text().strip() == mine, changed)
tares.world["token"] = TOKEN
ck("and no station was started or asked for: Tares was asked for no launch, and no call went out as a station",
   not [x for x in tares.log if "/launch" in x.get("path", "") or x.get("x-tares-station")],
   [x for x in tares.log if "/launch" in x.get("path", "") or x.get("x-tares-station")][:3])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("g. the same commands on the other runtimes")
tares, paths, env = crew("claude_code", preview=False)
n, m, k = len(sessions()), len(calls()), len(asked())
code, out, err = run(person.cmd_spec, SPEC, env, REPO)
got = calls()[m:]
ck("a Claude Code crew: spec opens claude with the slash command and the person's prompt, and Copilot is not asked",
   len(got) == 1 and got[0].startswith("claude ") and "/tares:spec (project name: calc) Add multiply(a, b) and test it" in got[0]
   and len(sessions()) == n and len(asked()) == k and "opening Claude as calc-spec" in err and "with /tares:spec" in err,
   (got, err[-300:]))
tares.__exit__(None, None, None)
tares, paths, env = crew("codex", stations={"crew-orchestrator": {"role": "orchestrator", "status": "active",
                                                                 "runtime": "codex"}}, preview=False)
n, m, k = len(sessions()), len(calls()), len(asked())
code, out, err = run(person.cmd_spec, SPEC, env, REPO)
got = calls()[m:]
ck("a Codex crew: spec opens codex with its manual, and Copilot is not asked",
   got and got[0].startswith("codex exec ") and "developer_instructions=" in got[0]
   and not [x for x in got if x.startswith("claude ")] and len(sessions()) == n
   and len(asked()) == k and "opening Codex as calc-spec" in err and "with its spec manual" in err, (got[:1], err[-300:]))
tares.__exit__(None, None, None)
tares, paths, env = crew("claude_code", preview=False, world={"routes": routes, "projects": held})
m = len(calls())
code, out, err = run(person.cmd_session, ["session", "calc"], env, ELSEWHERE, typed="yes\n\n")
got = calls()[m:]
ck("a Claude Code crew: a takeover opens claude taken over, hands no station a turn (the watch wakes the "
   "orchestrator there), and Tares is not told the session builds it",
   code == 0 and got and got[0].startswith("claude ") and "taken over from the crew" in got[0]
   and "handed the takeover" not in err and "could not be handed" not in err
   and not [x for x in tares.log if x.get("post") and str(x.get("path", "")).endswith("/session")],
   (got[:1], err[-300:], [x.get("path") for x in tares.log if x.get("post")]))
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("h. the entry points")
from tares import start_steps  # noqa: E402
from tares.crew import dispatch  # noqa: E402

word = start_steps.SPEC_COMMAND.split()[-1]
ck("the command the console gives for a new project is the one that was run here: `tares factory spec`",
   start_steps.SPEC_COMMAND == "tares factory spec" and (word,) in dispatch.PORTED and ("session",) in dispatch.PORTED,
   start_steps.SPEC_COMMAND)
tares, paths, env = crew("claude_code", stations=ORCH)
for name, argv, want in (("spec", SPEC[1:], "calc-spec"), ("session", NEW_SESSION[1:], "a-todo-app-session")):
    n, m = len(sessions()), len(calls())
    done = subprocess.run([sys.executable, "-m", "tares.crew", name, *argv], cwd=REPO / "src", env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    got = sessions()[n:]
    ck(f"typed in a terminal, `{name}` of a crew on Copilot opens Copilot in the repo, and no other runtime",
       done.returncode == 0 and len(got) == 1 and os.path.realpath(got[0]["cwd"]) == os.path.realpath(REPO)
       and flag(got[0]["argv"], "--name") == want and len(calls()) == m and f"opening Copilot as {want}" in done.stderr,
       (done.returncode, done.stderr[-400:]))
tares.__exit__(None, None, None)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
