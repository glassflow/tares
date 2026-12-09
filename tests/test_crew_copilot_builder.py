"""One Builder on GitHub Copilot CLI, from its ticket to a pull request (TR-1887).

A builder is started the way every builder is (`tares factory spawn builder`), on a machine that has only
Copilot, against tests/factory/fake_copilot.py and tests/factory/fake_copilot_sdk.py and a fake Tares. The
stand-in model does what a prompt's STEP lines say, so what is tested here is the factory's part: what the
builder is told, what of its work counts as evidence, and what holds when a turn is cut off under a pull
request. What a real model makes of it is the smoke run (scripts/copilot_builder_smoke.py, run by hand).

 a. the spawn: with no `claude` and no `codex` on the machine the builder starts on Copilot, in the project's
    repository, recorded as any builder is; its session's instructions are who it is and then the builder's
    manual as a Copilot station reads it; its first turn points at them and carries the task;
 b. evidence: the test command it ran in its repository, with exit code 0, is recorded and reaches Tares, and
    Tares takes the claim that it passed; a claim for a command it never ran is not found, one for a run from
    before the ticket went into the work is not found, and one for a run that failed differs;
 c. a pull request whose outcome is not known: the station dies under `gh pr create`, after GitHub made the
    pull request and before the command answered. The watch brings it back in the same conversation; its next
    turn begins with the call and with where to look; the same `gh pr create` is refused until it has said
    what it found, while looking (`gh pr list`) runs; it says the pull request is there, and there is one
    pull request, not two; the call that was cut off proves no check.

Run: python tests/test_crew_copilot_builder.py
"""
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

SCRATCH = Path(tempfile.mkdtemp(prefix="tcob-")).resolve()
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "FAKE_COPILOT",
                                                  "CLAUDE", "CODEX", "COPILOT", "GIT_", "GH_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
GITHUB = SCRATCH / "github"   # what the stand-in `gh` keeps: the pull requests it was asked to make
GITHUB.mkdir()
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", TARES_FAKE_COPILOT_SDK=str(HERE / "factory" / "fake_copilot_sdk.py"),
                  TARES_FAKE_COPILOT_SESSION=json.dumps({"permissions": {"mode": "allow-all"}}),
                  FAKE_GH_STATE=str(GITHUB), GIT_CONFIG_GLOBAL=str(SCRATCH / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                  PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))   # no claude, no codex
(SCRATCH / "gitconfig").write_text("[user]\n\tname = Builder\n\temail = builder@example.invalid\n[init]\n\tdefaultBranch = main\n")
COPILOT = BIN / "copilot"
COPILOT.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n')
COPILOT.chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
# A stand-in for `gh`, for pull requests only. `pr create` makes the pull request at once (a file in
# FAKE_GH_STATE) and answers with its URL; while the file `slow` is there it makes it and then does not answer
# (the request reached GitHub, its answer never reached the station). `pr list --head <branch>` names the
# pull requests of that branch, whatever their state.
(BIN / "gh").write_text(f'''#!{sys.executable}
import json, os, sys, time
from pathlib import Path
state = Path(os.environ["FAKE_GH_STATE"])
args = sys.argv[1:]


def flag(name):
    return args[args.index(name) + 1] if name in args else ""


made = sorted(state.glob("pr-*.json"))
if args[:2] == ["pr", "create"]:
    n = len(made) + 1
    (state / f"pr-{{n}}.json").write_text(json.dumps({{"number": n, "head": flag("--head"), "title": flag("--title"), "state": "OPEN"}}))
    if (state / "slow").exists():
        (state / "began").write_text("1")
        time.sleep(60)
    print(f"https://github.example/acme/shop/pull/{{n}}")
elif args[:2] == ["pr", "list"]:
    for p in made:
        doc = json.loads(p.read_text())
        if doc["head"] == flag("--head"):
            print(f"{{doc['number']}}\\t{{doc['title']}}\\t{{doc['head']}}\\t{{doc['state']}}")
else:
    sys.exit(f"the stand-in gh knows pr create and pr list, not: {{args}}")
''')
(BIN / "gh").chmod(0o755)
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares import factory  # noqa: E402
from tares import session_copilot as cell  # noqa: E402
from tares.crew import codex_station, copilot_guard, lifecycle, role_text, state, stations, watch  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
from tares.session_map import ClaudeCodeLines  # noqa: E402
from tares.store import Store  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-bldr-0123456789"
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)

def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def run(fn, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ), **kw)
    return code, out.getvalue(), err.getvalue()


def pids(paths, station):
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


def history(paths, station):
    """The session's history as the server keeps it on disk."""
    file = Path(cs.info(paths, station)["home"]) / "session-state" / cs.session_id(paths, station) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def said_to(paths, station):
    """What the station was told, turn by turn."""
    return [e["data"]["content"] for e in history(paths, station) if e["type"] == "user.message"]


def ends(paths, station):
    """How each tool call of the session ended, in order."""
    return [e["data"] for e in history(paths, station) if e["type"] == "tool.execution_complete"]


def done(paths, station, delivery):
    return until(lambda: cs.last_states(cs.journal(paths, station)).get(delivery) == "done")


def bash(command):
    return "STEP " + json.dumps({"tool": "bash", "args": {"command": command}})


def watch_round(paths, station):
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths, station)
    return err.getvalue()


def commands(tares, session):
    """The commands the cell keeps for the session, from everything the crew posted: Tares's own reading."""
    _n[0] += 1
    store = Store(str(SCRATCH / f"cell-store-{_n[0]}"))
    try:
        conn = ClaudeCodeLines(store, source="claude_code", source_type="agent_session")
        store.append(conn.map_payload(cell.session_lines(tares.world["ingested"])))
        return store.recorded_commands("claude_code", [session])
    finally:
        store.close()


_n = [0]

# ---------------------------------------------------------------------------------------------
print("a. a builder is spawned on a machine that has only Copilot")
REPO = SCRATCH / "shop"
REMOTE = SCRATCH / "shop.git"
git("init", "-q", "--bare", str(REMOTE))
git("init", "-q", str(REPO))
(REPO / "parse.py").write_text("def words(text):\n    return text.split()\n")
(REPO / "test_parse.py").write_text("from parse import words\nassert words('a b') == ['a', 'b']\nprint('1 passed')\n")
git("add", ".", cwd=REPO)
git("commit", "-q", "-m", "words", cwd=REPO)
git("remote", "add", "origin", str(REMOTE), cwd=REPO)
git("push", "-q", "origin", "main", cwd=REPO)

tmp = SCRATCH / "t1"
tmp.mkdir()
LS.make_crew(tmp, {"token": FAKE_TOKEN})
tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot",
                      "settings": {"autonomy": "L3-review", "builders_max": 2, "releaser": False, "challenger": False},
                      "projects": [{"id": "p-shop", "name": "shop", "autonomy": "L3-review",
                                    "repos": [{"name": "acme/shop", "path": str(REPO)}]}]})
tares.__enter__()
paths = CrewPaths.at(tmp / "crew")
os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                  TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp")
TASK = "T7: words('') raises on empty input; make it return [] and add a regression test."
code, out, err = run(stations.cmd_spawn, ["spawn", "builder", "shop", "empty-input", str(REPO), TASK])
rows = state.stations_load(paths)
BUILDER = next((name for name, r in rows.items() if isinstance(r, dict) and r.get("role") == "builder"), "")
row = rows.get(BUILDER) or {}
ck("the spawn that starts every builder starts this one, on Copilot: no claude and no codex is on the machine",
   code == 0 and BUILDER == "shop-build-empty-input" and row.get("runtime") == "github_copilot" and row.get("status") == "active"
   and not any((Path(d) / name).exists() for d in os.environ["PATH"].split(os.pathsep) for name in ("claude", "codex")),
   (code, err[-400:], rows))
server, ctl = pids(paths, BUILDER)
ck("it is recorded as any builder is: its project, its repository, the folder it works in",
   row.get("project") == "shop" and Path(row.get("repo") or "").resolve() == REPO and Path(row.get("cwd") or "").resolve() == REPO
   and (REPO / ".factory" / "worktrees").is_dir(), row)
ck("its server and its controller are up, and it has a conversation", until(lambda: cs.at_rest(paths, BUILDER))
   and alive(server) and alive(ctl) and bool(cs.session_id(paths, BUILDER)), cs.health(paths, BUILDER))
manual = role_text.manual(KIT, role_text.COPILOT, "builder")
kept = state.read_json(paths.home / "stations" / f"{BUILDER}.settings.json", {})   # what its controller makes the session with
content = ((kept.get("session") or {}).get("system_message") or {}).get("content", "")
ck("its session's instructions are who it is, then the builder's manual as a Copilot station reads it",
   content.startswith(f"You are a tares-factory station: role builder, session name {BUILDER}, project shop, repo ")
   and content.endswith(manual.rstrip()) and "You run on GitHub Copilot CLI." in content and "{ROLE_MANUAL}" not in content
   and role_text.named(content) == [], (sorted(kept), content[:200]))
first = until(lambda: len(said_to(paths, BUILDER)) >= 1) and said_to(paths, BUILDER)[0]
ck("its first turn points at those instructions and carries the task: nothing to load, nothing of Claude Code's",
   bool(first) and first.startswith("Boot as the builder station: your operating rules are in your instructions")
   and first.endswith("Your task:\n" + TASK) and role_text.named(first) == []
   and "The factory wakes you when there is work" in first, first)
session = cs.session_id(paths, BUILDER)

# ---------------------------------------------------------------------------------------------
print("b. what it ran is the evidence for what it claims")
TEST = f"{sys.executable} test_parse.py"   # the interpreter by its path: the station's PATH need not hold one
OLD = "echo 5 passed"
FAILS = "echo 1 failed; exit 1"
NEVER = "python3 -m pytest -q"
d = cs.hand(paths, BUILDER, bash(OLD))
ck("a command from before the ticket went into the work runs", done(paths, BUILDER, d))
time.sleep(1.1)   # the ticket goes into the work a moment later
(REPO / "parse.py").write_text("def words(text):\n    return text.split() if text else []\n")
(REPO / "test_parse.py").write_text("from parse import words\nassert words('a b') == ['a', 'b']\nassert words('') == []\nprint('2 passed')\n")
d = cs.hand(paths, BUILDER, bash(TEST) + "\n" + bash(FAILS))
ck("the builder runs the tests in its repository", done(paths, BUILDER, d)
   and "2 passed" in json.dumps(ends(paths, BUILDER)[-2]), ends(paths, BUILDER)[-2:])
watch_round(paths, BUILDER)
rows = commands(tares, session)
by_command = {r["command"]: r for r in rows}
ck("each command is recorded with how it ended, and the record is on Tares",
   by_command.get(TEST, {}).get("exit_code") == 0 and by_command[TEST]["outcome"] == "ended"
   and by_command.get(FAILS, {}).get("exit_code") == 1 and OLD in by_command and NEVER not in by_command, sorted(by_command))
since = by_command[TEST]["at"]   # when the ticket went into the work: after OLD, not after the test run
ck("Tares takes the claim that the tests passed: the exact command is recorded, with exit code 0 and what it printed",
   factory.match_check({"command": TEST, "result": "2 passed"}, rows, since)[0] == "matched",
   factory.match_check({"command": TEST, "result": "2 passed"}, rows, since))
ck("a claim with no command behind it is not taken: nothing of the kind was run",
   factory.match_check({"command": NEVER, "result": "12 passed"}, rows, since) == ("not_found", None),
   factory.match_check({"command": NEVER, "result": "12 passed"}, rows, since))
ck("nor is one for a run from before the ticket went into the work",
   factory.match_check({"command": OLD, "result": "5 passed"}, rows, since) == ("not_found", None)
   and factory.match_check({"command": OLD, "result": "5 passed"}, rows)[0] == "matched")
ck("nor one that says a failed run passed, or that the tests printed something else",
   factory.match_check({"command": FAILS, "result": "passed"}, rows, since)[0] == "differs"
   and factory.match_check({"command": TEST, "result": "9 passed"}, rows, since)[0] == "differs",
   factory.match_check({"command": TEST, "result": "9 passed"}, rows, since))

# ---------------------------------------------------------------------------------------------
print("c. the station dies under `gh pr create`: one pull request, not two")
BRANCH = "t7-empty-input"
PUSH = f"git checkout -q -b {BRANCH} && git commit -q -am 'T7: words of an empty text' && git push -q origin {BRANCH}"
CREATE = f"gh pr create --head {BRANCH} --title 'T7: words of an empty text' --body-file .factory/pr-body.md"
LOOK = f"gh pr list --head {BRANCH} --state all"
(REPO / ".factory" / "pr-body.md").write_text("T7. Checks: python3 test_parse.py, 2 passed.\n")
d = cs.hand(paths, BUILDER, bash(PUSH))
ck("the builder commits on its branch and pushes it", done(paths, BUILDER, d)
   and git("rev-parse", BRANCH, cwd=REMOTE) == git("rev-parse", BRANCH, cwd=REPO), ends(paths, BUILDER)[-1])
(GITHUB / "slow").write_text("1")
cut = cs.hand(paths, BUILDER, bash(CREATE))
ck("GitHub makes the pull request, and the command has not answered yet",
   until(lambda: (GITHUB / "began").exists()) and len(list(GITHUB.glob("pr-*.json"))) == 1, os.listdir(GITHUB))
server, ctl = pids(paths, BUILDER)
os.kill(server, signal.SIGKILL)
os.kill(ctl, signal.SIGKILL)
ck("the station is gone under it", until(lambda: not alive(server) and not alive(ctl)))
(GITHUB / "slow").unlink()
said = watch_round(paths, BUILDER)
ck("the watch brings the builder back, in the same conversation",
   until(lambda: cs.server_alive(paths, BUILDER) and cs.at_rest(paths, BUILDER), 40) and cs.session_id(paths, BUILDER) == session
   and state.stations_load(paths)[BUILDER].get("sessionId", session) == session, (said[-300:], cs.session_id(paths, BUILDER), session))
pids(paths, BUILDER)
unknown = cs.unknown(paths, BUILDER)
ck("the call it died under is one whose outcome is not known", len(unknown) == 1 and unknown[0]["command"] == CREATE, unknown)
ck("the delivery that was cut off is not sent again", said_to(paths, BUILDER).count(bash(CREATE)) == 1
   and cs.last_states(cs.journal(paths, BUILDER)).get(cut) == "interrupted", cs.last_states(cs.journal(paths, BUILDER)).get(cut))
woke = until(lambda: len(said_to(paths, BUILDER)) >= 6 and cs.at_rest(paths, BUILDER)) and said_to(paths, BUILDER)[-1]
ck("its next turn begins with that call, says its outcome is not known, and where to look before a repeat: the remote, the pull requests",
   bool(woke) and woke.startswith("Before anything else: your last turn was cut off") and CREATE in woke and unknown[0]["call"] in woke
   and "Do not run any of them again yet" in woke and "the pull requests" in woke and "tares factory outcome" in woke
   and "your report" in woke, woke)
d = cs.hand(paths, BUILDER, bash(CREATE))
done(paths, BUILDER, d)
refused = (ends(paths, BUILDER)[-1].get("error") or {})
ck("the same `gh pr create` is refused until it has said what it found: no second pull request",
   refused.get("code") == "denied" and "what it did is not known" in refused.get("message", "")
   and len(list(GITHUB.glob("pr-*.json"))) == 1, (refused, os.listdir(GITHUB)))
d = cs.hand(paths, BUILDER, bash(LOOK) + "\n" + bash(f"git fetch -q origin && git rev-parse HEAD origin/{BRANCH}"))
looked = done(paths, BUILDER, d) and ends(paths, BUILDER)[-2:]
ck("looking is not refused: the pull request is there, and the remote has the branch's head",
   bool(looked) and not looked[0].get("error") and f"\t{BRANCH}\tOPEN" in looked[0]["result"]["content"]
   and looked[1]["result"]["content"].count(git("rev-parse", BRANCH, cwd=REPO)) == 2, looked)
code, out, err = run(codex_station.cmd_outcome, ["outcome", "--station", BUILDER, unknown[0]["call"], "done",
                                                 "PR 1 is open for the branch, and the remote has its head"])
ck("it says what it found, and the call is settled", code == 0 and not cs.unknown(paths, BUILDER), (out, err))
ck("there is one pull request for the branch", [json.loads(p.read_text())["head"] for p in GITHUB.glob("pr-*.json")] == [BRANCH])
watch_round(paths, BUILDER)
rows = commands(tares, session)
cut_rows = [r for r in rows if r["command"] == CREATE]
ck("on Tares the call that was cut off is one of unknown outcome and its repeat one that was declined: neither proves anything",
   [r["outcome"] for r in cut_rows] == ["unknown", "declined"] and all(r["exit_code"] is None for r in cut_rows)
   and factory.match_check({"command": CREATE, "result": "passed"}, rows)[0] == "differs"
   and factory.match_check({"command": CREATE, "result": "passed"}, rows[:rows.index(cut_rows[0]) + 1])[0] == "differs", cut_rows)
ck("what it ran before still stands as evidence", factory.match_check({"command": TEST, "result": "2 passed"}, rows, since)[0] == "matched")
record = copilot_guard.read_record(copilot_guard.record_file(str(paths.raw), BUILDER))
ck("the guard's record has the refusal of the repeat", any(r.get("said") == "deny" for r in record[-6:]), record[-3:])

run(lifecycle.cmd_down, ["crew", "down"])
tares.__exit__(None, None, None)
for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

import shutil  # noqa: E402

shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
