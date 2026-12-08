"""A Copilot station reaches Tares as itself, and the crew carries its stations' messages (TR-1886).

Two stations of one crew (its orchestrator and its reviewer) run against tests/factory/fake_copilot.py, which
makes a station's MCP calls as Copilot CLI 1.0.119 does (one request each, with the session's headers), and a
fake Tares whose /mcp answers as the real endpoint does. The same on the real CLI is
tests/test_crew_copilot_live.py, run by hand; the real endpoint and cell are tests/test_mcp_copilot_station.py.

 a. the parts, with no station: where a session reaches Tares, the ask (a key Tares takes, a wrong one, none,
    a server that is down, nothing listening), the session's headers, the recorder keeping a message whole,
    the calls read from a record, the tool;
 b. a station is asked about before every delivery, as itself: its key, station, role, crew, runtime, machine;
 c. a wrong key: the station gets no turn, says why (never the key), and takes its work, in order and once,
    when Tares takes it again;
 d. the MCP server is down: the same; a call made while it is down inside a turn fails as that call, the turn
    goes on, and the next call after it is back goes through;
 e. no key: a controller does not attach with an empty key file;
 f. a message: sent with the tool, handed to its station as one turn naming the sender, once;
 g. a station in a turn gets its mail at the end of it, everything that waits as one turn;
 h. a message to nobody, and to itself, comes back to its sender as a note;
 i. once, also after a restart: a round that died before the turn was handed over, one that died after, the
    recipient's controller killed, the sender's server and controller killed, the notes of what was read lost;
 j. a retired station: what it sent is still delivered, and what waited for it goes back to its sender;
 k. the recipient is retired between the watch's look at it and the queueing: the message is not left in the
    retired station's mailbox, and its sender is told once; the other order sends it back once; a late arrival
    in a retired station's mailbox is sent back by a round; two retires with mail from each other end, with
    no mailbox held while another is taken;
 l. a look that queued a message and died before it noted the call reads it again: a message that was
    delivered is not said to be undelivered, and one that went back does not go back twice; a station that is
    started again while a round runs keeps the mail it took.

Run: python tests/test_crew_copilot_mail.py
"""
import asyncio
import contextlib
import io
import json
import os
import signal
import socket
import sys
import subprocess
import tempfile
import threading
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

SCRATCH = Path(tempfile.mkdtemp(prefix="tcom-"))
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
                  TARES_COPILOT_MCP_RETRY="0.3", FACTORY_MACHINE="test-box",
                  FAKE_COPILOT_MCP_LIST=str(SCRATCH / "mcp-list-fails"),
                  PYTHONPATH=str(ROOT), PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]))   # no claude, no codex
COPILOT = BIN / "copilot"
COPILOT.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_copilot.py"}" "$@"\n')
COPILOT.chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares.crew import codex_mail as box  # noqa: E402
from tares.crew import copilot_controller as cc  # noqa: E402
from tares.crew import copilot_mail as mail  # noqa: E402
from tares.crew import copilot_mcp, lifecycle, locks, state, stations, up, watch  # noqa: E402
from tares.crew import copilot_record as rec  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-mail-0123456789"
ORCH, REV = "crew-orchestrator", "crew-reviewer"
STARTED: set = set()   # every pid a case started, ended at the close
KIT = LS.make_kit(SCRATCH)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def run(fn, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ), **kw)
    return code, out.getvalue(), err.getvalue()


def pids(paths):
    out = {}
    for s in (ORCH, REV):
        out[s] = (cs.info(paths, s).get("pid"), cs.controller(paths, s).get("pid"))
        STARTED.update(p for p in out[s] if p)
    return out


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


def prompts(paths, station):
    """[(delivery id, text)] of the turns the station was handed, in order."""
    return [(e["data"].get("clientTurnId"), e["data"].get("content") or "") for e in history(paths, station)
            if e["type"] == "user.message"]


def got(paths, station, words):
    """The deliveries whose prompt holds `words`."""
    return [d for d, text in prompts(paths, station) if words in text]


def tool_ends(paths, station):
    return [e["data"] for e in history(paths, station) if e["type"] == "tool.execution_complete"]


def states(paths, station):
    return cs.last_states(cs.journal(paths, station))


def done(paths, delivery, station):
    return until(lambda: states(paths, station).get(delivery) == "done")


def rest(paths, *names):
    return all(until(lambda s=s: cs.at_rest(paths, s)) for s in names or (ORCH, REV))


def step_of(tool, **args):
    return "STEP " + json.dumps({"tool": tool, "args": args})


def send(to, message):
    return step_of("tares-send_to_station", to=to, message=message)


def bash(command):
    return step_of("bash", command=command)


def events(paths, kind):
    try:
        lines = [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []
    return [e for e in lines if e.get("event") == kind]


def watch_round(paths):
    """One round of the watch's steps for this crew, as the watch runs them; what it said."""
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


def rounds(paths, cond, most=8):
    """Watch rounds until `cond` holds: did it?"""
    for _ in range(most):
        watch_round(paths)
        if until(cond, 3):
            return True
    return cond()


def checks(tares, station, since=0):
    """The reads the crew asked of Tares as `station` before a delivery, from the fake's log."""
    return [e for e in tares.log[since:] if e.get("path") == "/mcp" and e.get("method") == "tools/call"
            and e.get("tool") == "list_crew" and e.get("x-tares-station") == station]


# ---------------------------------------------------------------------------------------------
print("a. the parts")
tmp = SCRATCH / "t1"
tmp.mkdir()
LS.make_crew(tmp, {"token": FAKE_TOKEN})
tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot"})
tares.__enter__()
paths = CrewPaths.at(tmp / "crew")
os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                  TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp")

who = {"X-Tares-Station": REV, "X-Tares-Role": "reviewer", "X-Tares-Crew": "crew", "X-Tares-Runtime": "github_copilot"}
SETTINGS = {"session": {"mcp": {"servers": {"tares": {"type": "http", "url": tares.url + "/mcp", "tools": ["*"],
                                                       "headers": dict(who)}}}},
            "mcp_auth": {"server": "tares", "file": str(paths.home / ".tares-token")},
            "mcp_check": {"server": "tares", "tool": "list_crew", "arguments": {"mine": True}},
            "env": {"FACTORY_MACHINE": "box-7"}}
opts = cc.session_options(SETTINGS, {"cwd": "/work"}, REV, {})
server = opts["mcp"]["servers"]["tares"]
ck("a session's calls to Tares carry the crew's key, read from its file, who the station is, and its machine",
   server["headers"] == {**who, "Authorization": f"Bearer {FAKE_TOKEN}", "X-Tares-Machine": "box-7"}
   and FAKE_TOKEN not in json.dumps(SETTINGS), server["headers"])
where = copilot_mcp.target(opts, SETTINGS)
ck("where the session reaches Tares is read from what it is created with, with the read the spec names",
   where == {"server": "tares", "url": tares.url + "/mcp", "headers": server["headers"],
             "check": {"tool": "list_crew", "arguments": {"mine": True}}}, where)
ck("a session with no such server is asked nothing", copilot_mcp.target({"mcp": {"servers": {}}}, SETTINGS) == {}
   and copilot_mcp.ask({}) == "")
n = len(tares.log)
ck("a key Tares takes: the ask goes through", copilot_mcp.ask(where) == "", copilot_mcp.ask(where))
asked = [e for e in tares.log[n:] if e.get("path") == "/mcp"]
ck("it is the endpoint's first request, then one read, both as the station",
   [e.get("method") for e in asked[:2]] == ["initialize", "tools/call"] and asked[1].get("tool") == "list_crew"
   and asked[1].get("arguments") == {"mine": True}
   and all(e.get("x-tares-station") == REV and e.get("x-tares-runtime") == "github_copilot"
           and e.get("x-tares-machine") == "box-7" and e.get("auth") == f"Bearer {FAKE_TOKEN}" for e in asked[:2]), asked[:2])
wrong = {**where, "headers": {**where["headers"], "Authorization": "Bearer tok-somebody-elses-key"}}
why = copilot_mcp.ask(wrong)
ck("a wrong key: the endpoint takes it at its first request, and the read is refused in the cell's words",
   why == "tares.list_crew was refused (error 401: authentication required)", why)
ck("the reason holds no key", "tok-" not in why and "Bearer" not in why, why)
none = {**where, "headers": {k: v for k, v in where["headers"].items() if k != "Authorization"}}
why = copilot_mcp.ask(none)
ck("no key: refused at the first request", why.startswith("the MCP server tares refused the station's key at its first "
                                                         "request (HTTP 401"), why)
tares.world["mcp"] = False
why = copilot_mcp.ask(where)
ck("the MCP server is down while Tares runs: said so", why.startswith("the MCP server tares does not answer as one (HTTP 404"), why)
tares.world["mcp"] = True
tares.world["mcp_tool"] = "error 503: the cell is starting"
why = copilot_mcp.ask(where)
ck("any refusal of the cell's is one: the read's text says it", why == "tares.list_crew was refused (error 503: the cell is starting)", why)
tares.world["mcp_tool"] = "[]"
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
why = copilot_mcp.ask({**where, "url": f"http://127.0.0.1:{closed}/mcp"}, timeout=2)
ck("nothing listens at the address: it does not answer", why.startswith("the MCP server tares does not answer ("), why)
ck("an answer sent as an event stream is read as well",
   copilot_mcp._answer('event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"content":[]}}\n\n') ==
   {"jsonrpc": "2.0", "id": 2, "result": {"content": []}} and copilot_mcp._answer("<html>") is None)

empty = SCRATCH / "empty-key"
empty.write_text("\n")
for label, file, words in (("an empty key file", empty, "key file is empty"),
                           ("a key file that is not there", SCRATCH / "no-such-key", "cannot be read")):
    try:
        cc.session_options({**SETTINGS, "mcp_auth": {"server": "tares", "file": str(file)}}, {}, REV, {})
        said = "a session was made"
    except CrewError as e:
        said = e.message
    ck(f"{label}: no session is made that would reach Tares with no key", words in said and REV in said, said)
no_login = cc.session_options({k: v for k, v in SETTINGS.items() if k != "mcp_auth"}, {}, REV, {})
ck("a cell with no login has no key file: the session carries who the station is and no key",
   "Authorization" not in no_login["mcp"]["servers"]["tares"]["headers"]
   and no_login["mcp"]["servers"]["tares"]["headers"]["X-Tares-Station"] == REV)

long = "[TF:HANDOVER] " + "x" * 19000
kept = rec.slim("tool.execution_start", {"toolCallId": "c1", "toolName": "tares-send_to_station", "mcpServerName": "tares",
                                         "mcpToolName": "send_to_station", "arguments": {"to": "reviewer", "message": long}})
other = rec.slim("tool.execution_start", {"toolCallId": "c2", "toolName": "tares-add_note", "mcpServerName": "tares",
                                          "mcpToolName": "add_note", "arguments": {"body": long}})
ck("the record keeps a message to a station whole: it is carried from that line",
   kept["arguments"] == {"to": "reviewer", "message": long} and len(other["arguments"]["body"]) < len(long), len(other["arguments"]["body"]))


def line(kind, sid, **data):
    return {"id": os.urandom(4).hex(), "at": "2026-12-07T10:00:00Z", "s": sid, "type": kind, "data": data}


def sent(sid, call, to, text, output='{"queued":true,"from":"a","to":"b"}', success=True, tool="send_to_station", server="tares"):
    return [line("tool.execution_start", sid, toolCallId=call, toolName=f"{server}-{tool}", mcpServerName=server,
                 mcpToolName=tool, arguments={"to": to, "message": text}),
            line("tool.execution_complete", sid, toolCallId=call, success=success, output=output)]


open_calls: dict = {}
found = mail.calls(sent("s1", "c1", "reviewer", " hello ") + sent("s1", "c2", "reviewer", "refused", '{"error":"name the station"}')
                   + sent("s1", "c3", "reviewer", "failed", "", success=False) + sent("s1", "c4", "reviewer", "other", tool="add_note")
                   + sent("s1", "c5", "reviewer", "elsewhere", server="github") + sent("s1", "c6", "reviewer", "spaced", '{"queued": true}')
                   + sent("s1", "c7", "reviewer", "half")[:1], open_calls)
ck("a call counts when Copilot says it went through and Tares answered it as queued, however the JSON is spaced",
   [(c["to"], c["text"]) for c in found] == [("reviewer", "hello"), ("reviewer", "spaced")], found)
ck("a call whose end is not in the record yet waits for the next look, and is found then",
   list(open_calls) == ["s1:c7"] and [c["text"] for c in mail.calls(sent("s1", "c7", "reviewer", "half")[1:], open_calls)] == ["half"]
   and open_calls == {})
ck("a message's id is its conversation and its call: the same call is the same message, another conversation's is not",
   mail.message_id("s1", "c1") == found[0]["id"] and mail.message_id("s2", "c1") != found[0]["id"]
   and mail.delivery_id(["a", "b"]) == mail.delivery_id(["a", "b"]) != mail.delivery_id(["a"]))

import tares.mcp_factory as mf  # noqa: E402

os.environ.update(FACTORY_STATION=REV, FACTORY_RUNTIME="github_copilot")   # a Copilot station's identity, as its launch sets it
said_ok = json.loads(asyncio.run(mf.send_to_station("orchestrator", "[TF:FYI] hello")))
os.environ["FACTORY_RUNTIME"] = "claude_code"
said_cc = json.loads(asyncio.run(mf.send_to_station("orchestrator", "[TF:FYI] hello")))
del os.environ["FACTORY_STATION"], os.environ["FACTORY_RUNTIME"]
ck("the tool queues a Copilot station's message, and still refuses a Claude Code station's (it has SendMessage)",
   said_ok.get("queued") is True and said_ok.get("from") == REV and "SendMessage" in said_cc.get("error", ""), (said_ok, said_cc))

# ---------------------------------------------------------------------------------------------
print("b. a station is asked about before every delivery")
n0 = len(tares.log)
for name in ("orchestrator", "reviewer"):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", name])
    ck(f"the {name} starts", code == 0, err[-400:])
pids(paths)
ck("both stations are up and between turns", rest(paths), [cs.turn_state(paths, s) for s in (ORCH, REV)])
first = checks(tares, REV, n0)
ck("the reviewer's first prompt was taken after Tares took the station: its key, and who it is",
   bool(first) and first[0].get("auth") == f"Bearer {FAKE_TOKEN}" and first[0].get("x-tares-role") == "reviewer"
   and first[0].get("x-tares-crew") == "crew" and first[0].get("x-tares-runtime") == "github_copilot"
   and first[0].get("x-tares-machine") == "test-box", first[:1])
n = len(checks(tares, REV))
d = cs.hand(paths, REV, bash("true"))
ck("every delivery after it is asked about too, once", done(paths, d, REV) and len(checks(tares, REV)) == n + 1,
   len(checks(tares, REV)) - n)
doc = state.read_json(paths.station_file(REV, "settings.json"), {})
ck("the station's settings name the read, and hold no key",
   doc.get("mcp_check") == {"server": "tares", "tool": "list_crew", "arguments": {"mine": True}}
   and FAKE_TOKEN not in json.dumps(doc), doc.get("mcp_check"))
ck("a helper of a Copilot station is told to send its parent DONE with the tool",
   "send crew-orchestrator DONE with the Tares tool `send_to_station`" in stations.helper_prompt(paths, ORCH, "look"))

# ---------------------------------------------------------------------------------------------
print("c. a wrong key")
rest(paths)
tares.world["mcp_key"] = "tok-the-key-the-cell-takes-now"   # the cell no longer takes the crew's key from a tool call
turns_before = len(prompts(paths, REV))
d1 = cs.hand(paths, REV, bash(f"echo one >> {SCRATCH / 'order'}"))
ck("the station gets no turn: it does not reach Tares", until(lambda: cs.turn_state(paths, REV) == "blind"), cs.turn_state(paths, REV))
why = cs.blind(paths, REV)
ck("its controller says why, in the cell's words, and never the key",
   "tares.list_crew was refused (error 401: authentication required)" in why and "tok-" not in why, why)
d2 = cs.hand(paths, REV, bash(f"echo two >> {SCRATCH / 'order'}"))
time.sleep(1.0)   # three more asks, each refused
ck("what was handed to it waits in line, untaken and unsent",
   [p.name.split("-", 1)[1] for p in cs.pending(paths, REV)] == [f"{d1}.json", f"{d2}.json"]
   and states(paths, REV).get(d1) == "queued" and len(prompts(paths, REV)) == turns_before, states(paths, REV).get(d1))
ck("the crew's events have it once, however often Tares was asked",
   len(events(paths, "mcp-blind")) == 1 and events(paths, "mcp-blind")[0].get("station") == REV, events(paths, "mcp-blind"))
ck("Tares is told the station waits, and why", rec.status_of(paths, REV)[0] == "waiting"
   and rec.status_of(paths, REV)[1].startswith("cannot reach Tares: tares.list_crew was refused"), rec.status_of(paths, REV))
ck("the other station, whose turn is not asked for, is not touched", cs.turn_state(paths, ORCH) == "done")
ck("no mail is handed to a station that does not reach Tares", mail.deliver(paths, REV) == 0)
tares.world["mcp_key"] = None
ck("Tares takes the key again: both deliveries are done", done(paths, d1, REV) and done(paths, d2, REV), states(paths, REV))
ck("in the order they were handed over, each once",
   [d for d, _ in prompts(paths, REV)][turns_before:] == [d1, d2] and (SCRATCH / "order").read_text() == "one\ntwo\n",
   (prompts(paths, REV)[turns_before:], (SCRATCH / "order").read_text()))
# a delivery is `done` in the journal before its controller says the station is at rest: wait for that, not for `done`
ck("and the station comes to rest", rest(paths, REV), cs.turn_state(paths, REV))
ck("and says it reaches Tares again, once", cs.blind(paths, REV) == "" and len(events(paths, "mcp-back")) == 1,
   (cs.controller(paths, REV).get("mcp"), events(paths, "mcp-back")))

# ---------------------------------------------------------------------------------------------
print("d. the MCP server is down")
tares.world["mcp"] = False
turns_before = len(prompts(paths, REV))
d = cs.hand(paths, REV, bash("true"))
ck("a station whose MCP server does not answer gets no turn", until(lambda: cs.turn_state(paths, REV) == "blind")
   and "does not answer as one (HTTP 404" in cs.blind(paths, REV), cs.blind(paths, REV))
time.sleep(0.8)
ck("its work waits", states(paths, REV).get(d) == "queued" and len(prompts(paths, REV)) == turns_before)
tares.world["mcp"] = True
ck("the server is back: the work is done, once", done(paths, d, REV) and got(paths, REV, "true") and
   [x for x, _ in prompts(paths, REV)].count(d) == 1 and len(events(paths, "mcp-back")) == 2, states(paths, REV).get(d))

def in_turn_call(tag):
    """A turn that calls Tares in its middle, made while the server is down: (the delivery, its last three tool ends)."""
    began, after = SCRATCH / f"began-{tag}", SCRATCH / f"after-{tag}"
    d = cs.hand(paths, REV, "\n".join([bash(f"touch {began}; sleep 1.5"), step_of("tares-list_crew", mine=True),
                                       bash(f"touch {after}")]))
    until(began.exists)
    tares.world["mcp"] = False
    ended = done(paths, d, REV) and after.exists()
    return ended, [(e.get("success"), (e.get("error") or {}).get("code")) for e in tool_ends(paths, REV)[-3:]]


# Copilot connects to the server at its first use. This station has not used it yet: its first call is made while
# the server is down, so the connection itself fails, and Copilot holds the server as failed from then on
ended, ends = in_turn_call("d1")
ck("a call made while the server is down, inside a turn, fails as that call, and the turn goes on to its end",
   ended and ends == [(True, None), (False, "failure"), (True, None)], ends)
tares.world["mcp"] = True
d = cs.hand(paths, REV, step_of("tares-list_crew", mine=True))
ck("the server is back, and Copilot would keep it failed for the session: the controller has it loaded again "
   "before the next turn, whose call goes through",
   done(paths, d, REV) and tool_ends(paths, REV)[-1].get("success") is True and len(events(paths, "mcp-reloaded")) == 1
   and events(paths, "mcp-reloaded")[0].get("station") == REV
   and events(paths, "mcp-reloaded")[0].get("detail", "").startswith("failed: failed to initialize MCP client"),
   (tool_ends(paths, REV)[-1], events(paths, "mcp-reloaded")))
# a server Copilot is connected to: a call that finds it down fails alone, and nothing has to be loaded again
ended, ends = in_turn_call("d2")
ck("a call to a connected server that is down fails as that call too", ended and ends == [(True, None), (False, "failure"), (True, None)], ends)
tares.world["mcp"] = True
d = cs.hand(paths, REV, step_of("tares-list_crew", mine=True))
ck("and the next call after it is back goes through, with nothing loaded again",
   done(paths, d, REV) and tool_ends(paths, REV)[-1].get("success") is True and len(events(paths, "mcp-reloaded")) == 1,
   (tool_ends(paths, REV)[-1], events(paths, "mcp-reloaded")))

# an endpoint that takes the request and does not answer: the ask waits for it, and a stop does not
rest(paths)
tares.world["mcp_wait"] = 8.0
d = cs.hand(paths, REV, bash("true"))
n = len(checks(tares, REV))
until(lambda: len(tares.log) and any(e.get("path") == "/mcp" for e in tares.log[-3:]), 5)
time.sleep(0.5)   # the ask is on its way, unanswered
ctl_hang = cs.controller(paths, REV)["pid"]
t0 = time.monotonic()
cs.stop_controller(paths, REV)
took = time.monotonic() - t0
tares.world["mcp_wait"] = 0.0
ck("a controller asked to stop while Tares does not answer ends at once, not when the ask gives up",
   not alive(ctl_hang) and took < 5 and states(paths, REV).get(d) == "queued", took)
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("and the work it had not taken is done by the next one, once", done(paths, d, REV)
   and [x for x, _ in prompts(paths, REV)].count(d) == 1, states(paths, REV).get(d))

# Tares answers the controller, and Copilot does not say how its own connection to it is: that is no yes
rest(paths)
MCP_LIST = Path(os.environ["FAKE_COPILOT_MCP_LIST"])
MCP_LIST.write_text("Request session.mcp.list failed: timeout\n")
turns_before, n_back = len(prompts(paths, REV)), len(events(paths, "mcp-back"))
d = cs.hand(paths, REV, bash("true"))
ck("a station whose Copilot does not say whether it holds the server gets no turn, though Tares answers the controller",
   until(lambda: cs.turn_state(paths, REV) == "blind")
   and "Copilot did not say whether it holds the MCP server tares" in cs.blind(paths, REV), cs.blind(paths, REV))
time.sleep(0.8)   # asked again, and again not told
ck("its work waits, unsent, and nothing says it reaches Tares again", states(paths, REV).get(d) == "queued"
   and len(prompts(paths, REV)) == turns_before and len(events(paths, "mcp-back")) == n_back, states(paths, REV).get(d))
MCP_LIST.unlink()
ck("Copilot says it holds the server: the work is done, once", done(paths, d, REV)
   and [x for x, _ in prompts(paths, REV)].count(d) == 1 and len(events(paths, "mcp-back")) == n_back + 1, states(paths, REV).get(d))

# ---------------------------------------------------------------------------------------------
print("e. no key")
rest(paths)
key_file = Path(doc["mcp_auth"]["file"])
cs.stop_controller(paths, REV)
key_file.write_text("\n")
try:
    cs.start_controller(paths, REV, dict(os.environ))
    said = "it attached"
except CrewError as e:
    said = e.message
finally:
    key_file.write_text(FAKE_TOKEN + "\n")
ck("with an empty key file no controller attaches, and it says why", "key file is empty" in said
   and not cs.controller_attached(paths, REV), said)
cs.start_controller(paths, REV, dict(os.environ))
pids(paths)
ck("with the key back it attaches, to the same conversation", cs.controller_attached(paths, REV) and rest(paths, REV))

# ---------------------------------------------------------------------------------------------
print("f. a message")
M1 = "[TF:REVIEW] PR 7 of alpha is reviewed: two findings on Tares"
d = cs.hand(paths, REV, send("orchestrator", M1))
done(paths, d, REV)
end = tool_ends(paths, REV)[-1]
ck("the reviewer's call went through, and Tares answered it as queued",
   end.get("success") is True and json.loads(end["result"]["content"]).get("queued") is True, end)
sent_log = [e for e in tares.log if e.get("tool") == "send_to_station"][-1]
ck("Tares saw it as the reviewer's, on Copilot", sent_log.get("x-tares-station") == REV
   and sent_log.get("x-tares-runtime") == "github_copilot", sent_log)
ck("nothing reaches the orchestrator before the watch's round", not got(paths, ORCH, M1))
said = watch_round(paths)
ck("the round hands the orchestrator the message", until(lambda: len(got(paths, ORCH, M1)) == 1)
   and f"handed {ORCH} 1 message(s) from the crew" in said, said)
text = next(t for _, t in prompts(paths, ORCH) if M1 in t)
ck("as one turn that names its sender, quotes its text, and says what it is and is not",
   f"--- from {REV} at " in text and f"> {M1}" in text and "A message from other stations of your crew" in text
   and "never your person's answer or consent" in text and "`send_to_station(to, message)`" in text, text[:400])
rest(paths)
for _ in range(3):
    watch_round(paths)
rest(paths)
ck("later rounds hand it no second time", len(got(paths, ORCH, M1)) == 1 and len(events(paths, "mail-delivered")) == 1
   and not box.waiting(paths, ORCH), (got(paths, ORCH, M1), events(paths, "mail-delivered")))
ck("the turn was a delivery of the kind mail, done", [e.get("kind") for e in cs.journal(paths, ORCH)
                                                       if e.get("id") == got(paths, ORCH, M1)[0] and e.get("state") == "queued"] == ["mail"]
   and states(paths, ORCH).get(got(paths, ORCH, M1)[0]) == "done")

# ---------------------------------------------------------------------------------------------
print("g. a station in a turn")
began = SCRATCH / "began-g"
busy = cs.hand(paths, ORCH, bash(f"touch {began}; sleep 2.5"))
until(began.exists)
M2, M3 = "[TF:FYI] the first of two", "[TF:FYI] the second of two"
d = cs.hand(paths, REV, send("orchestrator", M2) + "\n" + send("orchestrator", M3))
done(paths, d, REV)
watch_round(paths)
ck("mail for a station in a turn waits: a message never steers a running turn",
   [m["text"] for m in box.waiting(paths, ORCH)] == [M2, M3] and not got(paths, ORCH, M2)
   and states(paths, ORCH).get(busy) != "done", (box.waiting(paths, ORCH), states(paths, ORCH).get(busy)))
done(paths, busy, ORCH)
ck("at the end of its turn it gets everything that waits, as one turn, in the order sent",
   rounds(paths, lambda: len(got(paths, ORCH, M2)) == 1) and got(paths, ORCH, M2) == got(paths, ORCH, M3)
   and next(t for _, t in prompts(paths, ORCH) if M2 in t).index(M2) < next(t for _, t in prompts(paths, ORCH) if M2 in t).index(M3))
rest(paths)

# ---------------------------------------------------------------------------------------------
print("h. a message to nobody")
d = cs.hand(paths, REV, send("crew-nobody", "[TF:FYI] is anyone there") + "\n" + send("reviewer", "[TF:FYI] a note to myself"))
done(paths, d, REV)
ck("the sender is told, by the same route, of a message to no station and of one to itself",
   rounds(paths, lambda: len(got(paths, REV, "was not delivered")) == 1)
   and "crew-nobody is not a station of this crew" in next(t for _, t in prompts(paths, REV) if "was not delivered" in t)
   and "does not send itself a message" in next(t for _, t in prompts(paths, REV) if "was not delivered" in t)
   and f"--- from {box.FACTORY} at " in next(t for _, t in prompts(paths, REV) if "was not delivered" in t))
rest(paths)

# ---------------------------------------------------------------------------------------------
print("i. once, also after a restart")


def note(station, text, n, sender=None):
    """A message queued for `station`, and the batch a round was handing it when it died."""
    msg = {"id": f"cm-test-{n}", "from": sender or REV, "at": state.utc_stamp(), "text": text}
    box.queue(paths, station, msg)
    prompt, delivery = box.turn_text([msg]), mail.delivery_id([msg["id"]])
    state.write_json(paths.station_file(station, box.HANDING), {"ids": [msg["id"]], "prompt": prompt, "delivery": delivery})
    return msg, prompt, delivery


msg, prompt, delivery = note(ORCH, "[TF:FYI] the round died before the hand-over", 1)
ck("a round died after it wrote what it was handing, before the turn was in the inbox: nothing reached the station",
   mail.standing(paths, ORCH, delivery) == mail.NEVER and not got(paths, ORCH, msg["text"]))
watch_round(paths)
ck("the next round hands that same delivery over", until(lambda: got(paths, ORCH, msg["text"]) == [delivery]), got(paths, ORCH, msg["text"]))
rest(paths)
watch_round(paths)
rest(paths)
ck("once", got(paths, ORCH, msg["text"]) == [delivery] and msg["id"] in box.delivered(paths, ORCH)
   and not paths.station_file(ORCH, box.HANDING).exists())

msg, prompt, delivery = note(ORCH, "[TF:FYI] the round died after the hand-over", 2)
cs.hand(paths, ORCH, prompt, kind=mail.KIND, delivery=delivery)   # what the round did before it died
locks.release_lock(ORCH, paths)   # this test is no command at work on the station
ck("a round died after the turn was in the inbox, before it noted the delivery: the station has it",
   mail.standing(paths, ORCH, delivery) != mail.NEVER and done(paths, delivery, ORCH)
   and mail.standing(paths, ORCH, delivery) == mail.GOT)
watch_round(paths)
rest(paths)
watch_round(paths)
rest(paths)
ck("the next rounds hand nothing again: the inbox and the journal say it was handed",
   got(paths, ORCH, msg["text"]) == [delivery] and msg["id"] in box.delivered(paths, ORCH)
   and not paths.station_file(ORCH, box.HANDING).exists() and not box.waiting(paths, ORCH), got(paths, ORCH, msg["text"]))
msg, prompt, delivery = note(ORCH, "[TF:FYI] taken, and its journal line not written yet", 3)
taken = cs.folder(paths, ORCH) / "taken"
taken.mkdir(exist_ok=True)
cs.journal_note(paths, ORCH, delivery, "queued", kind=mail.KIND)   # what `hand` writes before the file is in the inbox
ck("queued in the journal and in no inbox: the hand-over died before the file was there, and it never arrived",
   mail.standing(paths, ORCH, delivery) == mail.NEVER)
(taken / f"{delivery}.json").write_text("{}")
ck("a delivery a controller has taken, with no journal line of it yet, is on its way: not handed again",
   mail.standing(paths, ORCH, delivery) == mail.COMING)
(taken / f"{delivery}.json").unlink()
box._drop(paths.station_file(ORCH, box.HANDING))
box._note_ids(paths, ORCH, box.DONE, [msg["id"]])

# delivered is when Copilot has the turn, not when the turn is in the inbox
M8 = "[TF:FYI] handed to a station that does not reach Tares"
d = cs.hand(paths, REV, send("orchestrator", M8))
done(paths, d, REV)
rest(paths)
n_delivered = len(events(paths, "mail-delivered"))
tares.world["mcp"] = False   # from here the orchestrator's controller takes nothing from its inbox
watch_round(paths)
ck("a turn handed to a station that then takes no work is in its inbox, and its message is not delivered yet",
   until(lambda: cs.turn_state(paths, ORCH) == "blind") and [m["text"] for m in box.waiting(paths, ORCH)] == [M8]
   and paths.station_file(ORCH, box.HANDING).exists() and not got(paths, ORCH, M8)
   and len(events(paths, "mail-delivered")) == n_delivered, (box.waiting(paths, ORCH), cs.turn_state(paths, ORCH)))
for _ in range(2):
    watch_round(paths)
ck("later rounds hand it no second turn while the first waits", len([p for p in cs.pending(paths, ORCH)]) == 1, cs.pending(paths, ORCH))
tares.world["mcp"] = True
ck("the station takes work again: it gets the message, once, and then it is delivered",
   rounds(paths, lambda: len(got(paths, ORCH, M8)) == 1 and not box.waiting(paths, ORCH)
          and not paths.station_file(ORCH, box.HANDING).exists())
   and len(events(paths, "mail-delivered")) == n_delivered + 1, (got(paths, ORCH, M8), box.waiting(paths, ORCH)))
rest(paths)

msg, prompt, delivery = note(ORCH, "[TF:FYI] its turn left the inbox, and Copilot never had it", 4)
for said, more in (("queued", {"kind": mail.KIND}), ("taken", {}), ("sent", {}), ("interrupted", {"by": "new-conversation"})):
    cs.journal_note(paths, ORCH, delivery, said, **more)
ck("a turn that was sent as its station went on in a new conversation, and that its record does not hold, is lost",
   mail.standing(paths, ORCH, delivery) == mail.LOST)
again = mail.delivery_id([msg["id"]], 1)
ck("the round hands the batch again, as a new turn", rounds(paths, lambda: got(paths, ORCH, msg["text"]) == [again])
   and any(e.get("detail") == msg["id"] for e in events(paths, "mail-again")), got(paths, ORCH, msg["text"]))
rest(paths)
for _ in range(2):
    watch_round(paths)
    rest(paths)
ck("once, and then it is delivered", got(paths, ORCH, msg["text"]) == [again] and msg["id"] in box.delivered(paths, ORCH)
   and not paths.station_file(ORCH, box.HANDING).exists(), got(paths, ORCH, msg["text"]))

msg, prompt, delivery = note(ORCH, "[TF:FYI] its station was stopped under the send, and Copilot had it", 5)
for said, more in (("queued", {"kind": mail.KIND}), ("taken", {}), ("sent", {}), ("interrupted", {"by": "stop"})):
    cs.journal_note(paths, ORCH, delivery, said, **more)
with open(rec.record_file(paths, ORCH), "a", encoding="utf-8") as f:   # as its controller writes a turn Copilot took
    f.write(json.dumps({"id": "00000000-0000-4000-8000-00000000c0de", "at": "2026-12-08T00:00:00.000Z",
                        "s": cs.session_id(paths, ORCH), "type": "user.message",
                        "data": {"content": prompt, "messageId": "m-test-5", "clientTurnId": delivery}}) + "\n")
ck("a turn cut off under the send that the station's record holds is one Copilot got",
   mail.standing(paths, ORCH, delivery) == mail.GOT)
n_turns = len(prompts(paths, ORCH))
for _ in range(2):
    watch_round(paths)
    rest(paths)
ck("it is delivered, and not handed again", msg["id"] in box.delivered(paths, ORCH) and len(prompts(paths, ORCH)) == n_turns
   and not paths.station_file(ORCH, box.HANDING).exists(), len(prompts(paths, ORCH)) - n_turns)

M4 = "[TF:FYI] sent while the orchestrator's controller is gone"
os.kill(pids(paths)[ORCH][1], signal.SIGKILL)
until(lambda: not cs.is_alive(paths, ORCH))
d = cs.hand(paths, REV, send("orchestrator", M4))
done(paths, d, REV)
ck("the recipient's controller is killed: the round that brings it back, or one after, hands it the message",
   rounds(paths, lambda: len(got(paths, ORCH, M4)) == 1) and cs.is_alive(paths, ORCH), got(paths, ORCH, M4))
rest(paths)
for _ in range(2):
    watch_round(paths)
    rest(paths)
ck("once", len(got(paths, ORCH, M4)) == 1, got(paths, ORCH, M4))

M5 = "[TF:FYI] sent just before the sender's server and controller are killed"
d = cs.hand(paths, REV, send("orchestrator", M5))
done(paths, d, REV)
server, ctl = pids(paths)[REV]
os.kill(ctl, signal.SIGKILL)
os.kill(server, signal.SIGKILL)
until(lambda: not alive(server) and not alive(ctl))
ck("the sender is down, and what it sent is in its record: the round takes it from there",
   rounds(paths, lambda: len(got(paths, ORCH, M5)) == 1), (got(paths, ORCH, M5), box.waiting(paths, ORCH)))
ck("the sender is brought back, on a new server, in the same conversation",
   rounds(paths, lambda: cs.is_alive(paths, REV)) and pids(paths)[REV][0] != server, pids(paths)[REV])
rest(paths)
for _ in range(3):   # its new controller wrote what the history holds: nothing of it is a second message
    watch_round(paths)
    rest(paths)
taken_ids = box._ids(paths, REV, box.TAKEN)
ck("nothing it ever sent is delivered a second time", [len(got(paths, ORCH, m)) for m in (M1, M2, M3, M4, M5)] == [1] * 5
   and len(taken_ids) == len(set(taken_ids)), ([len(got(paths, ORCH, m)) for m in (M1, M2, M3, M4, M5)], taken_ids))

paths.station_file(REV, mail.READ).unlink()   # the note of how far its record was read is lost
n_turns, n_mail = len(prompts(paths, ORCH)), len(box.inbox(paths, ORCH))
for _ in range(2):
    watch_round(paths)
    rest(paths)
ck("the record read again from its start is no second message: the calls taken are remembered",
   len(prompts(paths, ORCH)) == n_turns and len(box.inbox(paths, ORCH)) == n_mail
   and state.read_json(paths.station_file(REV, mail.READ), {}).get("offset", 0) > 0, len(prompts(paths, ORCH)) - n_turns)

# a station that is going away, with a batch its controller was sending when it died: the record says who has it
msg, prompt, delivery = note(ORCH, "[TF:FYI] being sent when its controller died, and Copilot had it", 6)
for said, more in (("queued", {"kind": mail.KIND}), ("taken", {}), ("sent", {})):
    cs.journal_note(paths, ORCH, delivery, said, **more)
with open(rec.record_file(paths, ORCH), "a", encoding="utf-8") as f:
    f.write(json.dumps({"id": "00000000-0000-4000-8000-00000000c0df", "at": "2026-12-08T00:00:01.000Z",
                        "s": cs.session_id(paths, ORCH), "type": "user.message",
                        "data": {"content": prompt, "messageId": "m-test-6", "clientTurnId": delivery}}) + "\n")
n_notes = len(box.inbox(paths, REV))
ck("a batch that was being sent, and that the record shows Copilot took, is delivered and not sent back",
   mail.standing(paths, ORCH, delivery) == mail.COMING and mail.bounce(paths, ORCH, "a test") == 0
   and msg["id"] in box.delivered(paths, ORCH) and len(box.inbox(paths, REV)) == n_notes
   and not paths.station_file(ORCH, box.HANDING).exists())
msg, prompt, delivery = note(ORCH, "[TF:FYI] being sent when its controller died, and nothing says Copilot had it", 7)
for said, more in (("queued", {"kind": mail.KIND}), ("taken", {}), ("sent", {})):
    cs.journal_note(paths, ORCH, delivery, said, **more)
ck("one the record does not hold goes back to its sender",
   mail.bounce(paths, ORCH, "a test") == 1 and len(box.inbox(paths, REV)) == n_notes + 1
   and f"Your message {msg['id']} to {ORCH} was not delivered: a test" in box.inbox(paths, REV)[-1]["text"]
   and not paths.station_file(ORCH, box.HANDING).exists() and not box.waiting(paths, ORCH), box.inbox(paths, REV)[-1:])
rounds(paths, lambda: not box.waiting(paths, REV))   # the reviewer is handed that note
rest(paths)

# ---------------------------------------------------------------------------------------------
print("j. a retired station")
began = SCRATCH / "began-j"
M6, M7 = "[TF:FYI] the reviewer's last words", "[TF:REVIEW] for a reviewer that is being retired"
d = cs.hand(paths, REV, send("orchestrator", M6) + "\n" + bash(f"touch {began}; sleep 30"))
until(began.exists)
do = cs.hand(paths, ORCH, send("reviewer", M7))
done(paths, do, ORCH)
with locks.held_station_lock(ORCH, paths):
    mail.collect(paths, ORCH)   # the watch read the orchestrator's message; the reviewer is in a turn, so it waits
ck("mail waits for a reviewer in a turn", [m["text"] for m in box.waiting(paths, REV)] == [M7])
# and a batch that was handed to it: the turn is in its inbox, behind the turn that runs, and Copilot has not had it
M9 = "[TF:REVIEW] handed to the reviewer, and not sent to Copilot before it was retired"
msg9, prompt9, delivery9 = note(REV, M9, 9, sender=ORCH)
cs.hand(paths, REV, prompt9, kind=mail.KIND, delivery=delivery9)
locks.release_lock(REV, paths)   # this test is no command at work on the station
ck("a batch in the inbox of a station in a turn is on its way, not delivered",
   mail.standing(paths, REV, delivery9) == mail.COMING and msg9["id"] not in box.delivered(paths, REV))
code, out, err = run(lifecycle.cmd_retire, ["retire", REV])
ck("the reviewer is retired", code == 0 and (state.stations_load(paths).get(REV) or {}).get("status") == "retired", err[-300:])
ck("the batch Copilot never got is taken out of its inbox, and is not noted as delivered",
   not any(p.name.endswith(f"-{delivery9}.json") for p in cs.pending(paths, REV)) and not got(paths, REV, M9)
   and not paths.station_file(REV, box.HANDING).exists()
   and (mail._last(paths, REV, delivery9).get("state"), mail._last(paths, REV, delivery9).get("by")) == ("interrupted", "withdrawn"),
   (cs.pending(paths, REV), mail._last(paths, REV, delivery9)))
ck("and its sender is told that it was not delivered",
   any(f"Your message {msg9['id']} to {REV} was not delivered: it was retired" in m["text"] and m["from"] == box.FACTORY
       for m in box.waiting(paths, ORCH)), [m["text"][:90] for m in box.waiting(paths, ORCH)])
ck("what it sent in the turn the retire cut off was taken from its record",
   [m["text"] for m in box.waiting(paths, ORCH) if m["from"] == REV] == [M6], box.waiting(paths, ORCH))
ck("and what waited for it goes back to its sender, as a note", not box.waiting(paths, REV)
   and any("was not delivered: it was retired" in m["text"] and m["from"] == box.FACTORY for m in box.waiting(paths, ORCH)),
   box.waiting(paths, ORCH))
ck("the orchestrator gets both, as one turn, once", rounds(paths, lambda: len(got(paths, ORCH, M6)) == 1)
   and "was not delivered: it was retired" in next(t for _, t in prompts(paths, ORCH) if M6 in t))
rest(paths, ORCH)
d = cs.hand(paths, ORCH, send("reviewer", "[TF:FYI] are you still there"))
done(paths, d, ORCH)
ck("a message to a retired station comes back", rounds(paths, lambda: len(got(paths, ORCH, f"{REV} was retired")) == 1))
rest(paths, ORCH)

# ---------------------------------------------------------------------------------------------
print("k. the recipient is retired between the watch's look at it and the queueing")
REL = "crew-releaser"
state.stations_put(REL, {"role": "releaser", "runtime": "github_copilot", "status": "active", "cwd": str(paths.home)}, paths)
M10 = "[TF:RELEASE] for a releaser that is retired while this is on its way"
d = cs.hand(paths, ORCH, send("releaser", M10))
done(paths, d, ORCH)
real_recipient, retired_under = mail._recipient, []


def then_retired(paths_, word):
    """The watch's look says the releaser is active; before the message is put in its mailbox, it is retired."""
    found = real_recipient(paths_, word)
    if found == (REL, "") and not retired_under:
        retired_under.append(run(lifecycle.cmd_retire, ["retire", REL]))
    return found


held = threading.local()   # the mailboxes one thread of work holds at once
real_mailbox = mail._mailbox


@contextlib.contextmanager
def counted(paths_, station):
    with real_mailbox(paths_, station):
        held.n = getattr(held, "n", 0) + 1
        most[0] = max(most[0], held.n)
        try:
            yield
        finally:
            held.n -= 1


most = [0]
mail._recipient, mail._mailbox = then_retired, counted
n_notes = len([m for m in box.inbox(paths, ORCH) if m["from"] == box.FACTORY])
with locks.held_station_lock(ORCH, paths):
    mail.collect(paths, ORCH)   # the watch's round reads what the orchestrator sent, under the orchestrator's lock
mail._recipient = real_recipient
ck("the look found it active, and the retire ran before the message was queued",
   len(retired_under) == 1 and retired_under[0][0] == 0 and (state.stations_load(paths).get(REL) or {}).get("status") == "retired",
   retired_under)
ck("the message is not left in the retired station's mailbox", not [m for m in box.inbox(paths, REL) if m["text"] == M10]
   and not box.waiting(paths, REL) and mail.late(paths) == [], box.inbox(paths, REL))
back = [m for m in box.inbox(paths, ORCH) if m["from"] == box.FACTORY and f"{REL} was retired" in m["text"]]
ck("its sender is told that it was not delivered, once", len(back) == 1
   and len([m for m in box.inbox(paths, ORCH) if m["from"] == box.FACTORY]) == n_notes + 1, [m["text"][:100] for m in back])
ck("more rounds tell it nothing more, and it is handed the note as one turn",
   rounds(paths, lambda: len(got(paths, ORCH, f"{REL} was retired")) == 1) and (watch_round(paths), watch_round(paths))
   and len([m for m in box.inbox(paths, ORCH) if m["from"] == box.FACTORY and f"{REL} was retired" in m["text"]]) == 1
   and len(got(paths, ORCH, f"{REL} was retired")) == 1, got(paths, ORCH, f"{REL} was retired"))
rest(paths, ORCH)
# the other order: the message is in the mailbox when the station is retired
REL2 = "crew-releaser-two"
state.stations_put(REL2, {"role": "releaser", "runtime": "github_copilot", "status": "active", "cwd": str(paths.home)}, paths)
early = {"id": "cm-test-early", "from": ORCH, "at": state.utc_stamp(), "text": "[TF:RELEASE] queued before the retire"}
ck("a message is put in an active station's mailbox", mail.post(paths, REL2, early) and [m["id"] for m in box.waiting(paths, REL2)] == ["cm-test-early"])
code, out, err = run(lifecycle.cmd_retire, ["retire", REL2])
ck("retired with it waiting: it goes back to its sender, once", code == 0 and not box.waiting(paths, REL2)
   and len([m for m in box.inbox(paths, ORCH) if m["id"] == "cm-test-early-undelivered"]) == 1, err[-300:])
ck("and nothing is put in the mailbox after: the sender of a later one is told by whoever tried",
   mail.post(paths, REL2, {**early, "id": "cm-test-after"}) is False and not box.waiting(paths, REL2)
   and mail.post(paths, "crew-nobody", {**early, "id": "cm-test-nobody"}) is False)
# a message that is in a retired station's mailbox all the same (put there before this was so) is sent back by a round
box.queue(paths, REL2, {"id": "cm-test-late", "from": ORCH, "at": state.utc_stamp(), "text": "[TF:RELEASE] it landed after the retire"})
ck("a late arrival in a retired station's mailbox is seen", mail.late(paths) == [REL2], mail.late(paths))
watch_round(paths)
watch_round(paths)
ck("and a round sends it back, once", mail.late(paths) == [] and not box.waiting(paths, REL2)
   and len([m for m in box.inbox(paths, ORCH) if m["id"] == "cm-test-late-undelivered"]) == 1,
   [m["id"] for m in box.inbox(paths, ORCH)][-4:])
# two stations that are retired with mail from each other waiting, at once: neither waits on the other's mailbox
A, B = "crew-pair-a", "crew-pair-b"
for name in (A, B):
    state.stations_put(name, {"role": "builder", "runtime": "github_copilot", "status": "active", "cwd": str(paths.home)}, paths)
mail.post(paths, A, {"id": "cm-pair-b-to-a", "from": B, "at": state.utc_stamp(), "text": "to a"})
mail.post(paths, B, {"id": "cm-pair-a-to-b", "from": A, "at": state.utc_stamp(), "text": "to b"})
ck("no mailbox was held while another was taken, in any step above", most[0] == 1, most)
mail._mailbox = real_mailbox
BOUNCE = ("import sys; from tares.crew import copilot_mail as m; from tares.crew.paths import CrewPaths; "
          "m.bounce(CrewPaths.at(sys.argv[1]), sys.argv[2], 'it was retired', close=True)")
pair = [subprocess.Popen([sys.executable, "-c", BOUNCE, str(paths.home), name], env=dict(os.environ),
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for name in (A, B)]
ends = []
for proc_ in pair:
    try:
        ends.append((proc_.wait(30), proc_.stderr.read().decode()[-300:]))
    except subprocess.TimeoutExpired:
        proc_.kill()
        ends.append(("still waiting", ""))
ck("both retires end, both mailboxes are closed and neither holds anything", [e[0] for e in ends] == [0, 0]
   and all(paths.station_file(n, mail.CLOSED).exists() for n in (A, B))
   and not box.waiting(paths, A) and not box.waiting(paths, B),
   (ends, box.waiting(paths, A), box.waiting(paths, B)))
for name in (A, B):   # the rest of a retire: its row (stations.json has no lock of its own, so one after the other)
    state.stations_put(name, {"status": "retired"}, paths)
ck("a closed mailbox takes nothing, whatever the station's row says, until the station is started again",
   (state.stations_put(A, {"status": "active"}, paths), mail.post(paths, A, {**early, "id": "cm-test-shut"}))[1] is False
   and (mail.reopen(paths, A), mail.post(paths, A, {**early, "id": "cm-test-open"}))[1] is True
   and [m["id"] for m in box.waiting(paths, A)] == ["cm-test-open"])
mail.bounce(paths, A, "it was retired", close=True)
state.stations_put(A, {"status": "retired"}, paths)

# ---------------------------------------------------------------------------------------------
print("l. a look that queued a message and died reads the call again; a station started again keeps its mail")
REL3, REL4 = "crew-releaser-three", "crew-releaser-four"
real_note = box._note_ids


def dies(paths_, station, name, ids):
    """The watch dies after it put the message in the mailbox, before it noted the call as taken."""
    if name == box.TAKEN and station == ORCH:
        raise RuntimeError("the watch died here")
    return real_note(paths_, station, name, ids)


def queued_then_died(to, text):
    """The orchestrator sends `text` to `to`; the look that queues it dies before the note. The message's id."""
    state.stations_put(to, {"role": "releaser", "runtime": "github_copilot", "status": "active", "cwd": str(paths.home)}, paths)
    done(paths, cs.hand(paths, ORCH, send(to, text)), ORCH)
    box._note_ids = dies
    try:
        with locks.held_station_lock(ORCH, paths):
            mail.collect(paths, ORCH)
    except RuntimeError:
        pass
    finally:
        box._note_ids = real_note
    return next((m["id"] for m in box.waiting(paths, to) if m["text"] == text), "")


def notes_of(ref):
    return [m for m in box.inbox(paths, ORCH) if m["from"] == box.FACTORY and m["id"] == f"{ref}-undelivered"]


M11 = "[TF:RELEASE] queued by a look that died, then delivered, then its recipient was retired"
m11 = queued_then_died(REL3, M11)
ck("the message is in the mailbox, and the call is not noted as taken", bool(m11) and m11 not in box._ids(paths, ORCH, box.TAKEN), m11)
box._note_ids(paths, REL3, box.DONE, [m11])   # the recipient was handed it: its turn ended
code, out, err = run(lifecycle.cmd_retire, ["retire", REL3])
ck("the recipient got it, and is retired after", code == 0 and m11 in box.delivered(paths, REL3) and not notes_of(m11), err[-300:])
with locks.held_station_lock(ORCH, paths):
    again = mail.collect(paths, ORCH)   # the next look reads the same call
ck("read again, a message that was delivered is not said to be undelivered",
   again == 1 and not notes_of(m11) and m11 in box._ids(paths, ORCH, box.TAKEN), [m["text"][:90] for m in notes_of(m11)])
with locks.held_station_lock(ORCH, paths):
    ck("and a look after that takes nothing", mail.collect(paths, ORCH) == 0 and not notes_of(m11))
M12 = "[TF:RELEASE] queued by a look that died, and its recipient was retired before it was delivered"
m12 = queued_then_died(REL4, M12)
code, out, err = run(lifecycle.cmd_retire, ["retire", REL4])
ck("not delivered when its recipient is retired: it goes back, once", code == 0 and len(notes_of(m12)) == 1, err[-300:])
with locks.held_station_lock(ORCH, paths):
    mail.collect(paths, ORCH)
ck("read again, it is not sent back a second time", len(notes_of(m12)) == 1 and m12 in box._ids(paths, ORCH, box.TAKEN)
   and "was retired" in notes_of(m12)[0]["text"], notes_of(m12))
# A round reads the stations, and one that is retired then is started again and takes a message before the
# round comes to it: the round went by its first look and sent the new message back.
REL5 = "crew-releaser-five"
state.stations_put(REL5, {"role": "releaser", "runtime": "github_copilot", "status": "active", "cwd": str(paths.home)}, paths)
mail.bounce(paths, REL5, "it was retired", close=True)
state.stations_put(REL5, {"status": "retired"}, paths)
real_collect, started = mail.collect, []


def started_again(paths_, station):
    """Between the round's look at the stations and its look at the retired ones' mail."""
    if not started:
        mail.reopen(paths, REL5)
        state.stations_put(REL5, {"status": "active"}, paths)
        started.append(mail.post(paths, REL5, {"id": "cm-test-restarted", "from": ORCH, "at": state.utc_stamp(),
                                               "text": "[TF:RELEASE] for the station that was started again"}))
    return real_collect(paths_, station)


mail.collect = started_again
try:
    mail.step(None, paths)   # the mail part of one round
finally:
    mail.collect = real_collect
ck("the station was started again and took the message while the round ran", started == [True]
   and (state.stations_load(paths).get(REL5) or {}).get("status") == "active", started)
ck("the round, which read it as retired, does not send the new message back: it waits for the running station",
   [m["id"] for m in box.waiting(paths, REL5)] == ["cm-test-restarted"] and not notes_of("cm-test-restarted"),
   ([m["id"] for m in box.waiting(paths, REL5)], notes_of("cm-test-restarted")))
with locks.held_station_lock(REL5, paths):   # retired for good: the rest of the suite runs no station without a server
    mail.bounce(paths, REL5, "it was retired", close=True)
state.stations_put(REL5, {"status": "retired"}, paths)
ck("retired after that, it goes back once", len(notes_of("cm-test-restarted")) == 1 and mail.late(paths) == [])
rounds(paths, lambda: not box.waiting(paths, ORCH))
rest(paths, ORCH)
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0, err[-300:])
tares.__exit__(None, None, None)

for pid in STARTED:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
