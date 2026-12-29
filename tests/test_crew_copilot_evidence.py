"""What a station on GitHub Copilot CLI did reaches Tares, and its account's quota paces the crew (TR-1885).

A station runs against tests/factory/fake_copilot.py and tests/factory/fake_copilot_sdk.py, with a fake Tares
that keeps what the crew posts and answers the pace with the cell's own code (tares/copilot_usage.py). The pure
parts are tests/test_copilot_record.py; the same on the real CLI and SDK is tests/test_crew_copilot_live.py,
run by hand.

 a. a turn's record: the prompt, the command with its real exit code, its output, the reply's tokens, the state;
 b. replay: a look with nothing new sends nothing; a post Tares answers 500 to is sent again; a record read
    again from its start sends everything again; the cell's lines are the same ones each time;
 c. the controller dies under a command: its outcome is unknown, and it verifies nothing;
 d. the server dies under a command: the same;
 e. the quota: nobody signed in is an unknown pace, not room; a reading is sent and the pace is known;
 f. at 90% the station is told to slow down, once;
 g. a limit ends a turn: the station is held and takes no work; a full quota keeps it held; when the reset
    date has passed it is carried on once, ahead of what waited; no second time on a later round, on a
    controller started again, or after a round that died half way;
 h. an old reading carries nothing on; a reading with room does, once;
 i. a rate limit is carried on after its wait, with no reading;
 j. a person's restart lifts the hold;
 k. a retired station's open calls are closed.

Run: python tests/test_crew_copilot_evidence.py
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

SCRATCH = Path(tempfile.mkdtemp(prefix="tcoe-"))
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
                  TARES_COPILOT_QUOTA_EVERY="1", FAKE_COPILOT_QUOTA=str(SCRATCH / "account-quota.json"),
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
from tares.crew import copilot_guard, copilot_sdk, lifecycle, locks, proc, state, up, watch, watch_revive  # noqa: E402
from tares.crew import codex_station  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-evid-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
_n = [0]
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)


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
    # The journal's done entry precedes the controller's idle state. Evidence reads both.
    return until(lambda: states(paths, station).get(delivery) == "done"
                 and cs.at_rest(paths, station))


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


from datetime import datetime, timedelta, timezone  # noqa: E402

from tares import copilot_usage, factory  # noqa: E402
from tares import session_copilot as cell  # noqa: E402
from tares.crew import copilot_pace as pace  # noqa: E402
from tares.crew import copilot_record as rec  # noqa: E402
from tares.crew import views  # noqa: E402
from tares.crew.errors import LimitHeldError  # noqa: E402
from tares.session_map import ClaudeCodeLines  # noqa: E402

QUOTA = Path(os.environ["FAKE_COPILOT_QUOTA"])
QUOTA_402 = ('FAIL {"status": 402, "body": {"error": {"message": "You have exceeded your premium request allowance.", '
             '"code": "quota_exceeded", "type": "insufficient_quota"}}}')
RATE_429 = ('FAIL {"status": 429, "body": {"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded", '
            '"type": "rate_limit_error"}}}')


def facts(tares, kind=None):
    return [f for f in tares.world["ingested"] if kind is None or f.get("kind") == kind]


def lines(tares, since=0):
    """The cell's lines of what was posted, the state lines aside (a state is said with the time it was read)."""
    return [x for x in cell.session_lines(tares.world["ingested"][since:]) if x["type"] != "session_state"]


def command_ends(tares, command):
    """What the cell keeps of how `command` ended, from every post, in order: the `copilot` part of the lines
    that are results of its call."""
    made = cell.session_lines(tares.world["ingested"])
    calls = {x["message"]["content"][0]["id"] for x in made
             if x["type"] == "assistant" and x["message"]["content"][0].get("type") == "tool_use"
             and x["message"]["content"][0]["input"].get("command") == command}
    return [x["copilot"] for x in made if x["type"] == "user" and isinstance(x["message"]["content"], list)
            and x["message"]["content"][0]["tool_use_id"] in calls]


def account(left=None, resets=None, **more):
    """What the account's quota is now, as `account.getQuota` answers: None is nobody signed in."""
    if left is None:
        QUOTA.unlink(missing_ok=True)
        return
    resets = resets or datetime.now(timezone.utc) + timedelta(days=20)
    snap = {"entitlementRequests": 300, "usedRequests": round(3 * (100 - left)), "remainingPercentage": left, "overage": 0,
            "isUnlimitedEntitlement": False, "usageAllowedWithExhaustedQuota": False,
            "overageAllowedWithExhaustedQuota": False, "resetDate": resets.isoformat().replace("+00:00", "Z"), **more}
    tmp = QUOTA.with_suffix(".tmp")
    tmp.write_text(json.dumps({"quotaSnapshots": {"premium_interactions": snap, "chat": {
        **snap, "entitlementRequests": -1, "isUnlimitedEntitlement": True, "remainingPercentage": 100.0}}}))
    os.replace(tmp, QUOTA)


def station_read(paths, left, station=REV):
    """The station's controller has read the quota as it is now."""
    def seen():
        got = (pace.quota_read(paths, station).get("snapshots") or {}).get("premium_interactions") or {}
        want = json.loads(QUOTA.read_text())["quotaSnapshots"]["premium_interactions"]
        return got.get("remainingPercentage") == left and got.get("resetDate") == want["resetDate"]
    return until(seen)


def cell_pace(tares):
    """What the cell answers for this crew's pace now."""
    return copilot_usage.pace(LS._Settings(tares.world), {"pace": True, **tares.world["settings"]},
                              datetime.now(timezone.utc), factory.pace_now)


def age_mark(paths, seconds=2000.0, station=REV):
    """The limit ended the turn `seconds` ago."""
    mark = pace.mark_read(paths, station)
    mark["at"] -= seconds
    state.write_json(pace.mark_file(paths, station), mark, compact=True)


def held_at(paths, text, station=REV):
    """Hand the station a prompt its model refuses with `text`, and wait for the hold. Returns the delivery."""
    d = cs.hand(paths, station, "Do the work.\n" + text)
    # its controller has said the turn is over too: the journal's `done` is written a moment before that word,
    # and until it is the station still reads as working, not as held
    until(lambda: pace.mark_read(paths, station) is not None and states(paths, station).get(d) == "done"
          and cs.controller(paths, station).get("turn") != "running")
    return d


def said_to(paths, delivery, station=REV):
    return next((e["data"]["content"] for e in history(paths, station)
                 if e["type"] == "user.message" and e["data"].get("clientTurnId") == delivery), "")


# ---------------------------------------------------------------------------------------------
print("a. a turn's record")
account(None)
tares, paths = crew()
code, err = start(paths)
ck("the station is up", code == 0 and until(lambda: cs.at_rest(paths, REV)), err[-400:])
session = cs.session_id(paths, REV)
FAILS = "echo out-line; echo err-line >&2; exit 3"
d = cs.hand(paths, REV, "Run it.\n" + bash(FAILS))
ck("its turn is done", done(paths, d))
said = watch_round(paths)
ck("the watch's round posted the record, and said nothing of it", facts(tares) and "not recorded" not in said, said)
ck("every fact is of this station and its session",
   all(f["type"] == "copilot" and f["factory_station"] == REV and f["sessionId"] == session and f["factory_crew"]
       for f in facts(tares)), facts(tares)[:2])
ck("the first says whose session it is", facts(tares)[0]["kind"] == "session" and facts(tares)[0]["role"] == "reviewer")
ck("the prompt is a message of the crew's", any(f["role"] == "user" and f["text"].startswith("Run it.") for f in facts(tares, "message")))
starts = [f for f in facts(tares, "start") if f.get("command") == FAILS]
ends = [f for f in facts(tares, "end") if f.get("call") in {x["call"] for x in starts}]
ck("the command is one start and one end", len(starts) == 1 and len(ends) == 1 and starts[0]["call"] == ends[0]["call"], (starts, ends))
ck("the end has the real exit code, what it printed and the folder it ran in",
   ends and (ends[0]["outcome"], ends[0]["exit_code"], ends[0]["failed"]) == ("ended", 3, True)
   and "out-line" in ends[0]["output"] and ends[0]["command_cwd"] == row(paths)["cwd"], ends)
used = facts(tares, "usage")
ck("each reply's tokens are a fact, with the counts Copilot told",
   used and all(f["usage"] == {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 4, "cache_write_tokens": 0}
                for f in used) and len({f["id"] for f in used}) == len(used), used[:2])
ck("the last fact is the station's state: idle", facts(tares)[-1]["kind"] == "state" and facts(tares)[-1]["state"] == "idle", facts(tares)[-1])
kept = command_ends(tares, FAILS)
ck("the cell keeps the command as ended with exit code 3",
   len(kept) == 1 and (kept[0]["exit_code"], kept[0]["cwd"], kept[0]["outcome"])
   == (3, row(paths)["cwd"], "ended") and "command" not in kept[0], kept)

# ---------------------------------------------------------------------------------------------
print("b. replay")
n = len(facts(tares))
said = watch_round(paths)
ck("a round with nothing new posts nothing", len(facts(tares)) == n, facts(tares)[n:])
tares.world["ingest_fail"] = 1
PASSES = "echo 3 passed"
d = cs.hand(paths, REV, bash(PASSES))
ck("the second turn is done and the station is at rest", done(paths, d))
said = watch_round(paths)
first = lines(tares, n)
m = len(facts(tares))
ck("a post Tares answers 500 to is said, and nothing is kept as sent", first and "was not recorded this round" in said, said)
said = watch_round(paths)
second = lines(tares, m)
ck("the next round sends the same facts again, and the cell's lines are the same ones",
   [x["uuid"] for x in second] == [x["uuid"] for x in first] and "not recorded" not in said
   and [x.get("message") for x in second] == [x.get("message") for x in first], (len(first), len(second)))
before = {x["uuid"] for x in lines(tares)}
m = len(facts(tares))
paths.station_file(REV, rec.SENT).unlink()
watch_round(paths)
again = lines(tares, m)
ck("a record read again from its start sends everything again, and makes no line that was not there",
   {x["uuid"] for x in again} == before and len(again) == len(before), (len(again), len(before)))
ck("a command is still one start and one end for the cell: every repeat has the same key",
   len({x["uuid"] for x in lines(tares) if x["uuid"].endswith(":end")}) == 2, [x["uuid"] for x in lines(tares)])

# ---------------------------------------------------------------------------------------------
print("c. the controller dies under a command")
began, ended = SCRATCH / "began-c", SCRATCH / "ended-c"
SLOW_C = f"touch {began}; sleep 6; touch {ended}"
d = cs.hand(paths, REV, bash(SLOW_C))
until(lambda: began.exists())
server, ctl = pids(paths)
os.kill(ctl, signal.SIGKILL)
# gone with its lock: on Linux a killed process with a second thread is a zombie a moment before its files are
# closed, and the watch asks the lock whether a controller is there
until(lambda: not alive(ctl) and not cs.lease_held(paths, REV))
watch_round(paths)
ck("the watch starts a controller again", until(lambda: alive(cs.controller(paths, REV).get("pid")))
   and cs.controller(paths, REV).get("pid") != ctl and until(lambda: cs.at_rest(paths, REV)))
watch_round(paths)
kept = command_ends(tares, SLOW_C)
ck("the command it was cut off under is unknown, with no exit code",
   kept and kept[-1]["outcome"] == "unknown" and kept[-1]["exit_code"] is None and {k["outcome"] for k in kept} == {"unknown"}, kept)

# ---------------------------------------------------------------------------------------------
print("d. the server dies under a command")
began, ended = SCRATCH / "began-d", SCRATCH / "ended-d"
SLOW_D = f"touch {began}; sleep 6; touch {ended}"
d = cs.hand(paths, REV, bash(SLOW_D))
until(lambda: began.exists())
watch_round(paths)
ck("while it runs the cell has its start and no end", command_ends(tares, SLOW_D) == []
   and [f["command"] for f in facts(tares, "start")].count(SLOW_D) == 1)
server, ctl = pids(paths)
os.kill(server, signal.SIGKILL)
until(lambda: not alive(server))
watch_round(paths)
ck("the watch brings the station back in the same conversation",
   until(lambda: cs.server_alive(paths, REV) and cs.at_rest(paths, REV)) and cs.session_id(paths, REV) == session,
   (cs.session_id(paths, REV), session))
watch_round(paths)
kept = command_ends(tares, SLOW_D)
ck("the command is unknown: nobody will record how it ended", [k["outcome"] for k in kept] == ["unknown"] and kept[0]["exit_code"] is None, kept)
why = [f["why"] for f in facts(tares, "unknown")]
ck("and the fact says why", rec.CUT_OFF in why, why)

from tares.store import Store  # noqa: E402

store = Store(str(SCRATCH / "cell-store"))
conn = ClaudeCodeLines(store, source="claude_code", source_type="agent_session")
store.append(conn.map_payload(cell.session_lines(tares.world["ingested"])))
rows = store.recorded_commands("claude_code", [session])
by_command = {r["command"]: r for r in rows}
ck("in the cell's store every command is one row, whatever was posted twice",
   len(rows) == len(by_command) and by_command[FAILS]["exit_code"] == 3 and by_command[FAILS]["outcome"] == "ended", sorted(by_command))
ck("the commands that were cut off are rows of unknown outcome",
   by_command[SLOW_C]["outcome"] == "unknown" and by_command[SLOW_D]["outcome"] == "unknown"
   and by_command[SLOW_D]["exit_code"] is None)
ck("and prove no check: a claim that they passed differs",
   factory.match_check({"command": SLOW_C, "result": "passed"}, rows)[0] == "differs"
   and factory.match_check({"command": SLOW_D, "result": "passed"}, rows)[0] == "differs")
ck("a command that ended with 0 matches a claim that it passed",
   factory.match_check({"command": PASSES, "result": "3 passed"}, rows)[0] == "matched",
   (factory.match_check({"command": PASSES, "result": "3 passed"}, rows), by_command.get(PASSES)))
ck("one that returned 3 does not", factory.match_check({"command": FAILS, "result": "passed"}, rows)[0] == "differs")
store.close()

# ---------------------------------------------------------------------------------------------
print("e. the quota")
ck("nobody signed in: the station's read failed, and it keeps no snapshot",
   until(lambda: "Not authenticated" in str(pace.quota_read(paths, REV).get("error")))
   and not pace.quota_read(paths, REV).get("snapshots"), pace.quota_read(paths, REV))
ck("nothing was sent, and the cell's pace is unknown: not known, no level, no limit",
   tares.world["copilot_limits"] == [] and (cell_pace(tares)["reading"], cell_pace(tares)["known"], cell_pace(tares)["level"])
   == ("none", False, 0), cell_pace(tares))


def status_line():
    client = TaresClient(paths, dict(os.environ))
    try:
        return views.pace_status_line(client)
    finally:
        client.close()


ck("crew status says which kind of nothing it is", status_line() == "pace: on, no reading of the Copilot account's quota yet", status_line())
n_turns = len(turns(paths))
said = watch_round(paths)
ck("an unknown pace tells the station nothing", len(turns(paths)) == n_turns and "pacing:" not in said, said)
account(60.0)
ck("signed in: the controller reads the quota", station_read(paths, 60.0), pace.quota_read(paths, REV))
watch_round(paths)
sent = tares.world["copilot_limits"]
ck("the watch's round sends it to Tares",
   sent and sent[-1]["quota"]["premium_interactions"]["remainingPercentage"] == 60.0 and sent[-1]["taken_at"]
   and set(sent[-1]) == {"quota", "taken_at", "age_s", "ages"} and 0 <= sent[-1]["age_s"] < 60
   and set(sent[-1]["ages"]) == set(sent[-1]["quota"]), sent[-1:])
now = cell_pace(tares)
ck("and the pace is known: premium requests at 40%, nothing to slow",
   (now["reading"], now["known"], now["level"], now["at_limit"]) == ("ok", True, 0, False)
   and [(x["kind"], x["percent"]) for x in now["limits"]] == [("copilot_premium", 40.0)], now)
ck("no station was told anything", len(turns(paths)) == n_turns)
ck("crew status shows the premium requests", status_line().startswith("pace: ok (premium requests 40"), status_line())


# ---------------------------------------------------------------------------------------------
print("f. at 90% the station is told to slow down")
account(8.0)
station_read(paths, 8.0)
said = watch_round(paths)
ck("the round tells the station, in its conversation",
   "pacing: telling" in said and until(lambda: len(turns(paths)) == n_turns + 1) and until(lambda: cs.at_rest(paths, REV)), said)
ck("the pace is slow, not at the limit", (cell_pace(tares)["state"], cell_pace(tares)["level"], cell_pace(tares)["at_limit"]) == ("slow", 1, False))
ck("crew status says slow, with the premium requests", status_line().startswith("pace: slow,") and "(premium requests 92" in status_line(),
   status_line())
ck("what it was told names the Copilot account's quota, and no Cron tool",
   "Copilot account's premium requests quota" in said_to(paths, turns(paths)[-1]) and "CronCreate" not in said_to(paths, turns(paths)[-1]),
   said_to(paths, turns(paths)[-1]))
said = watch_round(paths)
ck("a second round does not tell it again", len(turns(paths)) == n_turns + 1 and "pacing: telling" not in said, said)
account(60.0)
station_read(paths, 60.0)
said = watch_round(paths)
ck("with room again it is told the pace is over, once", "pacing: telling" in said and until(lambda: len(turns(paths)) == n_turns + 2)
   and until(lambda: cs.at_rest(paths, REV)) and "pacing:" not in watch_round(paths), said)

# ---------------------------------------------------------------------------------------------
print("g. a limit ends a turn")
account(0.0, datetime.now(timezone.utc) + timedelta(hours=1))
station_read(paths, 0.0)
n_turns = len(turns(paths))
d1 = held_at(paths, QUOTA_402)
mark = pace.mark_read(paths, REV)
ck("the controller marks the limit the moment Copilot says it", mark and (mark["kind"], mark["delivery"], mark["seen"]) == ("quota", d1, False)
   and "402" in mark["message"], mark)
ck("the station is held: up, not working, not at rest", cs.turn_state(paths, REV) == "held" and not cs.at_rest(paths, REV)
   and cs.is_alive(paths, REV))
waits = SCRATCH / "waited-g"
d2 = cs.hand(paths, REV, bash(f"echo ran >> {waits}"))
time.sleep(1.5)
ck("work handed to it waits: the controller takes none", d2 not in turns(paths) and states(paths).get(d2) == "queued" and not waits.exists(),
   states(paths).get(d2))
client = TaresClient(paths, dict(os.environ))
try:
    lifecycle.restart(client, paths, [REV, "wake up"], claude_bin="", only_between_turns=True)
    refused = ""
except LimitHeldError as e:
    refused = str(e)
finally:
    client.close()
ck("a wake is refused while it is held", "held until the account has room" in refused, refused)
said = watch_round(paths)
ck("the round says so once, with the reset time, and holds it",
   "the account's limit ended a turn of" in said and "which resets" in said and pace.mark_read(paths, REV)["seen"] is True
   and any(e.get("event") == "limit" and e.get("station") == REV for e in events(paths)), said)
ck("the cell has the full quota", cell_pace(tares)["at_limit"] is True and cell_pace(tares)["state"] == "limit", cell_pace(tares))
ck("the session's state on Tares is waiting, with why",
   [(f["state"], f["reason"]) for f in facts(tares, "state")][-1] == ("waiting", "the account's limit ended its last turn (quota)"),
   facts(tares, "state")[-2:])
age_mark(paths)
said = watch_round(paths)
ck("while the quota is full it stays held, however long ago the turn ended",
   pace.mark_read(paths, REV) is not None and len(turns(paths)) == n_turns + 1 and "limit ended a turn" not in said, said)
account(0.0, datetime.now(timezone.utc) - timedelta(seconds=1))
station_read(paths, 0.0)
said = watch_round(paths)
ck("the reset date has passed: the round carries it on", "carrying" in said and pace.mark_read(paths, REV) is None, said)
ck("with one prompt, ahead of what waited", until(lambda: states(paths).get(d2) == "done") and len(turns(paths)) == n_turns + 3
   and turns(paths)[-1] == d2 and "ended by the account's limit" in said_to(paths, turns(paths)[-2]), turns(paths)[-3:])
resume = turns(paths)[-2]
ck("what waited ran once", waits.read_text() == "ran\n")
ck("the turn the limit ended is not sent again", turns(paths).count(d1) == 1)
ck("it is in the events, once", [e.get("detail") for e in events(paths) if e.get("event") == "pace" and e.get("station") == REV].count(
    "resumed after the account's limit") == 1)
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))
said = watch_round(paths) + watch_round(paths)
ck("later rounds hand it nothing more", len(turns(paths)) == n_turns and "carrying" not in said, said)
server, ctl = pids(paths)
os.kill(ctl, signal.SIGKILL)
# gone with its lock: on Linux a killed process with a second thread is a zombie a moment before its files are
# closed, and the watch asks the lock whether a controller is there
until(lambda: not alive(ctl) and not cs.lease_held(paths, REV))
revived = watch_round(paths)
until(lambda: alive(cs.controller(paths, REV).get("pid")) and cs.at_rest(paths, REV))
said = watch_round(paths)
ck("a controller started again reads the same error in the history and marks nothing: the revive's own prompt is all it gets",
   pace.mark_read(paths, REV) is None and len(turns(paths)) == n_turns + 1 and "carrying" not in said + revived
   and "You were revived" in said_to(paths, turns(paths)[-1])
   and "ended by the account's limit" not in said_to(paths, turns(paths)[-1]),
   (said, revived, pace.mark_read(paths, REV), [said_to(paths, t)[-300:] for t in turns(paths)[n_turns:]]))
account(70.0)
station_read(paths, 70.0)
watch_round(paths)
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))
d1 = held_at(paths, QUOTA_402)
age_mark(paths)
mark = pace.mark_read(paths, REV)
mark.update(seen=True, resume="resume-died-half-way")   # a round chose the delivery, handed it over and died
state.write_json(pace.mark_file(paths, REV), mark, compact=True)
cs.hand(paths, REV, "carry on", kind=pace.RESUME, delivery="resume-died-half-way", first=True)
said = watch_round(paths)
ck("a round that died after handing the prompt over: the next one lifts the hold and hands no second prompt",
   pace.mark_read(paths, REV) is None and until(lambda: states(paths).get("resume-died-half-way") == "done")
   and until(lambda: cs.at_rest(paths, REV)) and len(turns(paths)) == n_turns + 2 and "carrying" not in said, (said, turns(paths)[-3:]))

n_turns = len(turns(paths))
d1 = held_at(paths, QUOTA_402)
age_mark(paths)
mark = pace.mark_read(paths, REV)
mark.update(seen=True, resume="resume-never-arrived")   # a round chose the delivery, wrote it in the journal and died
state.write_json(pace.mark_file(paths, REV), mark, compact=True)
cs.journal_note(paths, REV, "resume-never-arrived", "queued", kind=pace.RESUME)
said = watch_round(paths)
ck("a round that died before the prompt was in the inbox: the next one hands that same delivery over, once",
   "carrying" in said and pace.mark_read(paths, REV) is None and until(lambda: states(paths).get("resume-never-arrived") == "done")
   and until(lambda: cs.at_rest(paths, REV)) and turns(paths)[n_turns:] == [d1, "resume-never-arrived"], (said, turns(paths)[n_turns:]))

# two rounds at once (review of #1135): another watch of this crew reads the mark, and before it does anything
# with it this round carries the station on. The other one must find the hold lifted, not choose a second prompt.
OTHER_ROUND = """
import os, sys, time
from pathlib import Path
from tares.crew import copilot_pace, pace
from tares.crew.client import TaresClient
from tares.crew.paths import CrewPaths
station, read, go = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
paths = CrewPaths.at(os.environ["FACTORY_CREW_HOME"])
client = TaresClient(paths, dict(os.environ))
reading = pace.read(client)
real, first = copilot_pace.mark_read, [True]
def slow(paths_, s):
    doc = real(paths_, s)
    if first[0]:
        first[0] = False
        read.write_text("read")
        end = time.time() + 60
        while not go.exists() and time.time() < end:
            time.sleep(0.05)
    return doc
copilot_pace.mark_read = slow
print(copilot_pace.limit_step(client, paths, station, reading))
client.close()
"""
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))


def resume_ids():
    return {e.get("id") for e in cs.journal(paths, REV) if e.get("kind") == pace.RESUME and e.get("state") == "queued"}


before = resume_ids()
d1 = held_at(paths, QUOTA_402)
locks.release_lock(REV, paths)   # this test handed the prompt, and is no command at work on the station
age_mark(paths)
mark = pace.mark_read(paths, REV)
mark.update(seen=True)
state.write_json(pace.mark_file(paths, REV), mark, compact=True)
read_flag, go_flag = SCRATCH / "other-round-read", SCRATCH / "other-round-go"
other = subprocess.Popen([sys.executable, "-c", OTHER_ROUND, REV, str(read_flag), str(go_flag)], env=dict(os.environ),
                         cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
ck("another round has read the mark, with no delivery chosen in it", until(read_flag.exists) and not pace.mark_read(paths, REV).get("resume"))
said = watch_round(paths)
ck("this round carries the station on", "carrying" in said and pace.mark_read(paths, REV) is None, said)
go_flag.write_text("go")
out, err = other.communicate(timeout=90)
ck("the other round then finds the hold lifted: it marks nothing and says the station is not its to tell",
   out.strip() == "True" and pace.mark_read(paths, REV) is None, (out, err[-600:]))
until(lambda: cs.at_rest(paths, REV))
resumes = resume_ids() - before
ck("one error, one prompt: two rounds at once hand the station a single delivery",
   until(lambda: len(turns(paths)) == n_turns + 2 and not cs.pending(paths, REV)) and len(resume_ids() - before) == 1
   and len(turns(paths)) == n_turns + 2, (turns(paths)[n_turns:], resumes))
other_lock = paths.lock_dir(REV)
d1 = held_at(paths, QUOTA_402)
locks.release_lock(REV, paths)
age_mark(paths)
sleeper = subprocess.Popen(["sleep", "120"])
other_lock.mkdir()
(other_lock / "pid").write_text(f"{sleeper.pid}\n")
client = TaresClient(paths, dict(os.environ))
try:
    from tares.crew import pace as crew_pace  # noqa: E402
    got = pace.limit_step(client, paths, REV, crew_pace.read(client))
finally:
    client.close()
after = pace.mark_read(paths, REV)
ck("while another command holds the station's lock the round leaves the mark as it is: no delivery is chosen",
   got is True and after is not None and not after.get("resume") and not after.get("seen"), after)
sleeper.kill()
sleeper.wait()
(other_lock / "pid").unlink()
other_lock.rmdir()
said = watch_round(paths) + watch_round(paths)
ck("the lock free again, the next round carries it on", "carrying" in said and pace.mark_read(paths, REV) is None
   and until(lambda: cs.at_rest(paths, REV)), said)

# ---------------------------------------------------------------------------------------------
print("h. an old reading carries nothing on")
n_turns = len(turns(paths))
d1 = held_at(paths, QUOTA_402)
account(None)


def aged():
    """The station's reading and the cell's are both too old to use, and stay so."""
    doc = pace.quota_read(paths, REV)
    if doc.get("at", 0) > time.time() - 1000:
        doc["at"] = time.time() - 2000
        doc["read"] = {k: doc["at"] for k in doc.get("snapshots") or {}}   # each quota is as old as the reading
        state.write_json(pace.quota_file(paths, REV), doc, compact=True, mode=0o600)
        return False
    return True


until(aged)
time.sleep(1.5)   # a read of the controller's that was under way has been written by now
until(aged)
plan = json.loads(tares.world["copilot_plan"])
plan["at"] = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat().replace("+00:00", "Z")
tares.world["copilot_plan"] = json.dumps(plan)
n_sent = len(tares.world["copilot_limits"])
age_mark(paths)
said = watch_round(paths)
ck("the station's reading is too old to send, and the cell's is stale: the pace is unknown",
   len(tares.world["copilot_limits"]) == n_sent and (cell_pace(tares)["reading"], cell_pace(tares)["known"]) == ("stale", False)
   and "no station has a fresh reading" in said, (said, cell_pace(tares)))
ck("nothing is carried on: nobody knows whether there is room, and the round says how a person can",
   pace.mark_read(paths, REV) is not None and len(turns(paths)) == n_turns + 1 and "is not carried on yet" in said
   and "restart" in said, said)
said = watch_round(paths)
ck("it is said once", "is not carried on yet" not in said and pace.mark_read(paths, REV) is not None, said)
account(80.0)
station_read(paths, 80.0)
said = watch_round(paths)
ck("a reading with room carries it on, once", "carrying" in said and until(lambda: len(turns(paths)) == n_turns + 2)
   and until(lambda: cs.at_rest(paths, REV)) and "carrying" not in watch_round(paths) and len(turns(paths)) == n_turns + 2, said)

# ---------------------------------------------------------------------------------------------
print("i. a rate limit")
n_turns = len(turns(paths))
d1 = held_at(paths, RATE_429)
ck("it is marked as a rate limit", pace.mark_read(paths, REV)["kind"] == "rate_limit")
said = watch_round(paths)
ck("it is held for its wait though the quota has room", pace.mark_read(paths, REV) is not None and "limit ended a turn" in said
   and len(turns(paths)) == n_turns + 1, said)
account(None)
until(aged)
time.sleep(1.5)
until(aged)
tares.world["copilot_plan"] = None
age_mark(paths)
said = watch_round(paths)
ck("after the wait it is carried on, though no quota can be read: no quota shows a rate limit",
   cell_pace(tares)["reading"] == "none" and "carrying" in said and until(lambda: len(turns(paths)) == n_turns + 2)
   and until(lambda: cs.at_rest(paths, REV)), (said, cell_pace(tares)["reading"]))

# ---------------------------------------------------------------------------------------------
print("j. a person's restart lifts the hold")
account(50.0)
station_read(paths, 50.0)
watch_round(paths)
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))
d1 = held_at(paths, QUOTA_402)
by_hand = SCRATCH / "by-hand-j"
code, out, err = run(lifecycle.cmd_restart, ["restart", REV, bash(f"echo ran >> {by_hand}")])
ck("the restart hands its prompt and the mark is gone", code == 0 and pace.mark_read(paths, REV) is None
   and until(lambda: by_hand.exists()) and until(lambda: cs.at_rest(paths, REV)), err[-300:])
ck("it is in the events", any(e.get("event") == "limit-lifted" and e.get("detail") == "restarted by hand" for e in events(paths)))
age_mark_gone = pace.mark_read(paths, REV) is None
said = watch_round(paths) + watch_round(paths)
ck("the pace step carries nothing on after that", age_mark_gone and len(turns(paths)) == n_turns + 2 and "carrying" not in said,
   (said, turns(paths)[-3:]))

n_turns = len(turns(paths))
state.stations_put(REV, {"role": "helper"}, paths)   # a helper is told nothing of the pace, and is still carried on
d1 = held_at(paths, QUOTA_402)
age_mark(paths)
said = watch_round(paths)
ck("a helper the limit held is carried on as any station", "carrying" in said and pace.mark_read(paths, REV) is None
   and until(lambda: len(turns(paths)) == n_turns + 2) and until(lambda: cs.at_rest(paths, REV)), (said, turns(paths)[n_turns:]))
state.stations_put(REV, {"role": "reviewer"}, paths)
d1 = held_at(paths, QUOTA_402)
old_session = cs.session_id(paths, REV)
code, out, err = run(lifecycle.cmd_restart, ["restart", REV, "--fresh"])
pids(paths)
ck("a fresh start lifts it too: the new conversation is held by nothing, and takes its first prompt",
   code == 0 and cs.session_id(paths, REV) not in ("", old_session) and pace.mark_read(paths, REV) is None
   and until(lambda: cs.at_rest(paths, REV), 60) and len(turns(paths)) >= 1, (err[-300:], cs.turn_state(paths, REV)))
session = cs.session_id(paths, REV)

# ---------------------------------------------------------------------------------------------
print("k. a retired station")
began = SCRATCH / "began-k"
SLOW_K = f"touch {began}; sleep 30"
d = cs.hand(paths, REV, bash(SLOW_K))
until(lambda: began.exists())
watch_round(paths)
m = len(facts(tares))
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0, err[-300:])
watch_round(paths)
tail = tares.world["ingested"][m:]
ck("what the station left open is closed as unknown, and its session has ended",
   [k["outcome"] for k in command_ends(tares, SLOW_K)] and {k["outcome"] for k in command_ends(tares, SLOW_K)} == {"unknown"}
   and [f["state"] for f in tail if f["kind"] == "state"][-1:] == ["ended"], [(f["kind"], f.get("state"), f.get("why")) for f in tail])
m = len(facts(tares))
watch_round(paths)
ck("and a later round posts nothing more", len(facts(tares)) == m, facts(tares)[m:])
tares.__exit__(None, None, None)

for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
