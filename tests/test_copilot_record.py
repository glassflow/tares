"""Recording a station on GitHub Copilot CLI and reading its account's quota (TR-1885): the pure parts.

The controller's recorder (`tares.crew.copilot_record.Recorder`) writes the events Copilot tells it to a file;
the watch's half builds facts from that file's lines; the cell (`tares.session_copilot`) turns facts into
session lines; `tares.copilot_usage` keeps the account's quota and turns it into the plan the pace takes. The
events here are shaped as Copilot CLI 1.0.119 gave them through SDK 2.0.6 (copied from a run on the real CLI
against a stand-in model): a command that ran is `success: true` whatever it returned and its exit code is in
`shellExecution`; a refused call ends with `error.code` "denied", a cut-off one with "interrupted"; a reply's
`assistant.usage` is told once and is in no history. A station run end to end against the fakes is
tests/test_crew_copilot_evidence.py.

  a. what is kept of an event, and the recorder's file: once per event, the history merged at attach
  b. facts from the record: starts, ends, outcomes, what a repeat sends
  c. a start with no end: a waiting approval, a controller that died, a conversation given up, a retired station
  d. the cell's lines
  e. tokens
  f. through a store: rows, replay, check verification, usage
  g. the account's quota: readings, unknown is not zero, the pace
  h. a limit that ended a turn, as the controller reads it

Run: .venv/bin/python tests/test_copilot_record.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tares import copilot_usage as cu  # noqa: E402
from tares import factory  # noqa: E402
from tares import session_copilot as cell  # noqa: E402
from tares.crew import copilot_pace as pace  # noqa: E402
from tares.crew import copilot_record as rec  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
from tares.session_map import ClaudeCodeLines  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"   {detail}"))


SID = "20e77f38-1e64-46ff-84fc-4605ec3c1d3c"
BASE = {"factory_station": "crew-builder", "factory_crew": "crew", "factory_machine": "box", "station": "crew-builder",
        "role": "builder", "parent": "crew-orchestrator", "tares_project": "uc_1", "cwd": "/w", "model": "gpt-5.6"}
_n = [0]


def ev(kind, data, eid=None):
    """An event as the controller is told it (`copilot_sdk._plain`): {type, data, id, at}."""
    _n[0] += 1
    return {"type": kind, "data": data, "id": eid or f"e-{_n[0]:04d}", "at": f"2026-12-07T11:08:{_n[0] % 60:02d}.000Z"}


def start(call, command, tool="bash", **more):
    args = {"command": command} if tool == "bash" else more.pop("arguments", {})
    return ev("tool.execution_start", {"toolCallId": call, "toolName": tool, "arguments": args, "model": "standin",
                                       "toolTitle": "Running command", "turnId": "0", **more})


def complete(call, code, output, cwd="/w/app"):
    """A command that ran to its end: `success` is true whatever it returned."""
    text = f"{output}\n<shellId: 0 completed with exit code {code}>"
    return ev("tool.execution_complete",
              {"success": True, "toolCallId": call, "model": "standin", "turnId": "0",
               "result": {"content": text, "detailedContent": text,
                          "contents": [{"exitCode": code, "shellId": "0", "type": "shell_exit", "cwd": cwd,
                                        "outputPreview": output}]},
               "shellExecution": {"exitCode": code}})


def refused(call, code="denied", message="The user rejected this tool call."):
    return ev("tool.execution_complete", {"success": False, "toolCallId": call, "model": "standin", "turnId": "0",
                                          "error": {"code": code, "message": message}})


def usage(uid, **counts):
    return ev("assistant.usage", {"model": "standin", "apiCallId": uid, "accounting": {"sequence": 1, "usageId": uid},
                                  "cost": 1.0, "quotaSnapshots": {}, **counts})


def lines_of(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


# ---------------------------------------------------------------------------------------------
print("a. what is kept of an event, and the recorder's file")
tmp = Path(tempfile.mkdtemp(prefix="tcor-"))
home = tmp / "crew"
(home / "stations").mkdir(parents=True)
paths = CrewPaths.at(home)
cs.folder(paths, "crew-builder").mkdir(parents=True)

kept = rec.slim("tool.execution_complete", complete("c1", 3, "err-line\nout-line")["data"])
ck("of a command's end: the real exit code, what it printed, the folder it ended in",
   kept["exitCode"] == 3 and kept["success"] is True and kept["cwd"] == "/w/app"
   and kept["output"].startswith("err-line\nout-line") and kept["error"] == {}, kept)
kept = rec.slim("tool.execution_complete", refused("c1")["data"])
ck("of a refused call: no exit code, and the error's code", kept["exitCode"] is None and kept["error"]["code"] == "denied", kept)
long = rec.slim("tool.execution_complete", complete("c1", 0, "x" * 50000 + "\n14 passed")["data"])
ck("a long output keeps its end, where a test run sums up",
   len(long["output"]) == rec.OUTPUT_KEPT and "14 passed" in long["output"])
kept = rec.slim("assistant.usage", usage("u1", inputTokens=100, outputTokens=7, cacheReadTokens=40)["data"])
ck("of a reply's usage: the counts Copilot gave, and no count it did not give",
   kept["inputTokens"] == 100 and kept["cacheReadTokens"] == 40 and "cacheWriteTokens" not in kept
   and kept["usageId"] == "u1" and "quotaSnapshots" not in kept, kept)
ck("an event of a kind nobody reads is not kept", rec.slim("assistant.turn_start", {"turnId": "0"}) == {})

said = []
r1 = rec.Recorder(paths, "crew-builder", said.append)
r1.session = SID
e_early = ev("session.resume", {"sessionId": SID})
ck("what Copilot tells before the controller has attached is kept back", not r1.take(e_early) and not r1.path.exists())
ck("and written once it has: after the history, and after the line that says so",
   r1.attached([], 1) == 0 and [x["type"] for x in lines_of(r1.path)] == [rec.ATTACHED, "session.resume"]
   and lines_of(r1.path)[1]["s"] == SID, lines_of(r1.path))
e_user = ev("user.message", {"content": "Run the tests.", "messageId": "m-user-1", "clientTurnId": "d-1", "turnId": "0"})
e_start = start("call_1", "pytest -q")
e_end = complete("call_1", 0, "14 passed")
ck("the recorder writes an event once", r1.take(e_user) and r1.take(e_start) and not r1.take(e_start)
   and len(lines_of(r1.path)) == 4)
ck("and not one of a kind it does not keep, or one with no id",
   not r1.take(ev("assistant.turn_start", {})) and not r1.take({"type": "user.message", "data": {"content": "x"}})
   and len(lines_of(r1.path)) == 4)
ck("a line names its session and the event's own time",
   lines_of(r1.path)[2]["s"] == SID and lines_of(r1.path)[2]["at"] == e_user["at"] and lines_of(r1.path)[2]["id"] == e_user["id"])
r2 = rec.Recorder(paths, "crew-builder", said.append)   # a later controller: it reads what is written
r2.session = SID
missed = r2.attached([e_user, e_start, e_end], 2)
written = lines_of(r2.path)
ck("a later controller adds only what the history holds and the record lacks, then says it attached",
   missed == 1 and [x["type"] for x in written][2:] == ["user.message", "tool.execution_start", "tool.execution_complete",
                                                        rec.ATTACHED] and written[-1]["data"] == {"epoch": 2}, written)
ck("attaching again with the same history adds only the attach line",
   rec.Recorder(paths, "crew-builder").attached([e_user, e_start, e_end], 3) == 0 and len(lines_of(r2.path)) == 7)
ck("nothing was said of a line that could not be written", said == [])

# ---------------------------------------------------------------------------------------------
print("b. facts from the record")


def line(event, sid=SID):
    return {"id": event["id"], "at": event["at"], "s": sid, "type": event["type"],
            "data": rec.slim(event["type"], event["data"])}


def attach(epoch, sid=SID):
    return {"id": f"attached-{sid}-{epoch}", "at": "2026-12-07T11:09:00.000Z", "s": sid, "type": rec.ATTACHED,
            "data": {"epoch": epoch}}


e_say = ev("assistant.message", {"content": "I will run them.", "messageId": "m-asst-1", "model": "standin",
                                 "toolRequests": [{"toolCallId": "call_1"}]})
e_fail_start, e_fail_end = start("call_2", "echo out-line; echo err-line >&2; exit 3"), complete("call_2", 3, "err-line\nout-line")
e_no_start, e_no_end = start("call_3", "gh pr merge 3"), refused("call_3")
e_cut_start, e_cut_end = start("call_4", "sleep 40"), refused("call_4", "interrupted", "The operation was aborted.")
e_mcp = start("call_5", "", tool="tares-read_ticket", mcpServerName="tares", mcpToolName="read_ticket",
              arguments={"ticket": "TR-1"})
e_mcp_end = ev("tool.execution_complete", {"success": True, "toolCallId": "call_5", "result": {"content": "the ticket"}})
first = [line(x) for x in (e_user, e_say, e_start, e_end, e_fail_start, e_fail_end, e_no_start, e_no_end,
                           e_cut_start, e_cut_end, e_mcp, e_mcp_end)]
facts1, sent1 = rec.facts(first, rec.new_sent(), BASE, ("idle", ""), SID)
by = {(f["kind"], f.get("call") or f.get("id") or ""): f for f in facts1}
ck("the first fact says whose session it is", facts1[0]["kind"] == "session" and facts1[0]["sessionId"] == SID
   and facts1[0]["station"] == "crew-builder" and facts1[0]["role"] == "builder", facts1[0])
ck("a prompt and what the station said are messages, keyed by Copilot's own message ids",
   by[("message", "m-user-1")]["role"] == "user" and by[("message", "m-user-1")]["text"] == "Run the tests."
   and by[("message", "m-asst-1")]["role"] == "assistant" and by[("message", "m-asst-1")]["model"] == "standin")
ck("a command's start carries the command", by[("start", "call_1")]["tool"] == "Bash" and by[("start", "call_1")]["command"] == "pytest -q")
end1 = by[("end", "call_1")]
ck("a command that returned 0 ended, with its exit code, output and folder; the command is its start's alone",
   (end1["outcome"], end1["exit_code"], end1["failed"], end1["command_cwd"]) == ("ended", 0, False, "/w/app")
   and "14 passed" in end1["output"] and "command" not in end1, end1)
end2 = by[("end", "call_2")]
ck("a command that returned 3 ended and failed: Copilot's `success` says nothing of it",
   (end2["outcome"], end2["exit_code"], end2["failed"]) == ("ended", 3, True), end2)
end3 = by[("end", "call_3")]
ck("a refused command was declined: it never ran, and has no exit code",
   (end3["outcome"], end3["exit_code"], end3["failed"]) == ("declined", None, True), end3)
end4 = by[("end", "call_4")]
ck("an interrupted command is unknown, with no exit code", (end4["outcome"], end4["exit_code"]) == ("unknown", None)
   and "outcome unknown" in end4["output"], end4)
ck("a tool of an MCP server is named as the guard's rules name it, with its arguments",
   by[("start", "call_5")]["tool"] == "mcp__tares__read_ticket" and by[("start", "call_5")]["arguments"] == {"ticket": "TR-1"}
   and by[("end", "call_5")]["failed"] is False and by[("end", "call_5")]["output"] == "the ticket")
ck("the station's state is said last", facts1[-1]["kind"] == "state" and facts1[-1]["state"] == "idle")
ck("nothing is left open", sent1["open"] == {SID: {}} and sent1["waiting"] == {})
ck("every fact carries the station's stamps", all(f["factory_station"] == "crew-builder" and f["tares_project"] == "uc_1" for f in facts1))
again, sent_again = rec.facts([], sent1, BASE, ("idle", ""), SID)
ck("a look with nothing new sends nothing", again == [] and sent_again == sent1, again)
moved, _ = rec.facts([], sent1, BASE, ("working", ""), SID)
ck("a state that changed is said", [f["state"] for f in moved] == ["working"])
ck("a command Copilot gave no exit code for is unknown, not ended",
   rec.end_of("Bash", {"success": True, "output": "done"})["outcome"] == "unknown"
   and rec.end_of("Bash", {"success": False, "error": {"code": "other", "message": "boom"}})["outcome"] == "failed")
ck("true is not an exit code", rec.end_of("Bash", {"success": True, "exitCode": True})["outcome"] == "unknown")
late, _ = rec.facts([line(complete("call_9", 0, "ok"))], rec.new_sent(), BASE)
ck("an end whose start was never read is still a command's end, by its exit code",
   [(f["kind"], f.get("tool"), f.get("outcome")) for f in late if f["kind"] == "end"] == [("end", "Bash", "ended")], late)

# ---------------------------------------------------------------------------------------------
print("c. a start with no end")
e_wait = start("call_6", "git push")
e_ask = ev("permission.requested", {"requestId": "r-1", "permissionRequest": {"kind": "shell", "toolCallId": "call_6"}})
e_run = start("call_7", "sleep 40")
facts2, sent2 = rec.facts([line(e_wait), line(e_ask), line(e_run)], sent1, BASE, ("waiting", "x"), SID)
ck("two starts are open, one of them waiting for an approval",
   sorted(sent2["open"][SID]) == ["call_6", "call_7"] and sent2["waiting"] == {"r-1": "call_6"}, sent2)
died, sent3 = rec.facts([attach(2)], sent2, BASE, ("waiting", "x"), SID)
unknown = [f for f in died if f["kind"] == "unknown"]
ck("a later controller attached: the command that was running has an outcome nobody will know",
   [(f["call"], f["why"]) for f in unknown] == [("call_7", rec.CUT_OFF)], died)
ck("the call that still waits for an approval is left open: it has not run",
   sent3["open"][SID].keys() == {"call_6"} and sent3["waiting"] == {"r-1": "call_6"})
late_end, sent3b = rec.facts([line(refused("call_7", "interrupted", "The operation was aborted.")),
                             line(complete("call_7", 0, "late"))], sent3, BASE)
ck("what Copilot writes later of a call that was sent as unknown is not sent: unknown stays unknown",
   late_end == [] and sent3b["closed"] == [f"{SID}:call_7"], late_end)
approved, sent4 = rec.facts([line(ev("permission.completed", {"requestId": "r-1", "result": {"kind": "approve-once"}})),
                             line(e_wait), line(complete("call_6", 0, "pushed"))], sent3, BASE)
ck("once approved it runs: Copilot says its start again, which is one start, and its end closes it",
   [(f["kind"], f.get("outcome")) for f in approved] == [("end", "ended")] and sent4["open"][SID] == {}
   and sent4["waiting"] == {}, approved)
OTHER = "4838ba70-7bb3-47b4-a3fd-0f56bc550418"
gone, sent5 = rec.facts([attach(3, OTHER)], sent2, BASE)
ck("a new conversation: every call the old one left open was given up, the waiting one too",
   sorted((f["sessionId"], f["call"], f["why"]) for f in gone if f["kind"] == "unknown")
   == [(SID, "call_6", rec.GIVEN_UP), (SID, "call_7", rec.GIVEN_UP)] and SID not in sent5["open"], gone)
ck("and the new one is said to be the station's", [f["sessionId"] for f in gone if f["kind"] == "session"] == [OTHER])
closed = rec.closing({**sent2, "session": SID, "state": "waiting"}, BASE, "the station was retired")
ck("a station that is gone: its open calls are unknown and its session has ended",
   [(f["kind"], f.get("call") or f.get("state")) for f in closed]
   == [("unknown", "call_6"), ("unknown", "call_7"), ("state", "ended")], closed)
err, sent6 = rec.facts([line(ev("session.error", {"errorType": "query", "statusCode": 402,
                                                 "message": "402 You have exceeded your premium request allowance.",
                                                 "providerErrorCode": "quota_exceeded"}))], sent1, BASE, ("waiting", "held"), SID)
ck("a turn that ended with an error is said, and then what the station is now",
   [(f["kind"], f["state"]) for f in err] == [("state", "idle"), ("state", "waiting")] and "402" in err[0]["reason"], err)

# ---------------------------------------------------------------------------------------------
print("d. the cell's lines")
lines1 = cell.session_lines(facts1)
by_uuid = {x["uuid"]: x for x in lines1}
ck("every line has a uuid of the session and what it is about, and no two share one",
   len(by_uuid) == len(lines1) and all(u.startswith(f"copilot:{SID}:") for u in by_uuid), sorted(by_uuid))
ck("every line says its runtime", all(x["runtime"] == "github_copilot" for x in lines1))
use = by_uuid[f"copilot:{SID}:call_1:start"]
ck("a command's start is a Bash tool_use, keyed by session and call, not ended yet",
   use["message"]["content"][0] == {"type": "tool_use", "id": f"copilot:{SID}:call_1", "name": "Bash",
                                    "input": {"command": "pytest -q"}} and use["copilot"]["outcome"] == "started", use)
res = by_uuid[f"copilot:{SID}:call_2:end"]
ck("its end is the tool_result of that call, with the exit code, folder and outcome",
   res["message"]["content"][0]["tool_use_id"] == f"copilot:{SID}:call_2" and res["message"]["content"][0]["is_error"] is True
   and res["copilot"] == {"turn": "0", "exit_code": 3, "cwd": "/w/app", "outcome": "ended"}, res)
ck("a declined and an interrupted command keep their outcome and no exit code",
   by_uuid[f"copilot:{SID}:call_3:end"]["copilot"]["outcome"] == "declined"
   and by_uuid[f"copilot:{SID}:call_4:end"]["copilot"] ["outcome"] == "unknown"
   and by_uuid[f"copilot:{SID}:call_4:end"]["copilot"]["exit_code"] is None)
ck("a prompt from the crew is the crew's, not a person's", by_uuid[f"copilot:{SID}:m-user-1"]["origin"] == {"kind": "crew"})
station_line = next(x for x in lines1 if x["type"] == "session_station")
ck("the session is its station's, with the project", station_line["station"] == "crew-builder"
   and by_uuid[f"copilot:{SID}:project"]["from_env"] is True)
ck("the station's line is keyed by what it says: another model is another line",
   station_line["uuid"] == cell.session_lines(facts1[:1])[0]["uuid"]
   and station_line["uuid"] != cell.session_lines([{**facts1[0], "model": "other"}])[0]["uuid"])
ck("the same facts give the same lines", cell.session_lines(facts1) == lines1)
fact = {"type": "copilot", "kind": "end", "sessionId": SID, "call": "c", "tool": "Bash"}
ck("an end that says `ended` with no exit code is kept as unknown",
   cell.session_lines([{**fact, "outcome": "ended"}])[0]["copilot"]["outcome"] == "unknown"
   and cell.session_lines([{**fact, "outcome": "ended", "exit_code": True}])[0]["copilot"]["outcome"] == "unknown")
ck("an exit code is not kept for a command that did not end",
   cell.session_lines([{**fact, "outcome": "declined", "exit_code": 0}])[0]["copilot"]["exit_code"] is None)
ck("an outcome the cell does not know is unknown", cell.session_lines([{**fact, "outcome": "fine", "exit_code": 0}])[0]["copilot"]["outcome"] == "unknown")
ck("what is no fact of Copilot's is dropped",
   cell.session_lines([{"type": "codex", "kind": "end", "sessionId": SID, "call": "c"}, {"type": "copilot", "kind": "end"},
                       {"type": "copilot", "kind": "nope", "sessionId": SID}, "x", None]) == [])

# ---------------------------------------------------------------------------------------------
print("e. tokens")
u_lines = [line(usage("chatcmpl-1", inputTokens=100, outputTokens=7, cacheReadTokens=40, cacheWriteTokens=0)),
           line(usage("chatcmpl-2", outputTokens=9)), line(usage("chatcmpl-3"))]
u_facts, _ = rec.facts(u_lines, sent1, BASE)
ck("one fact a reply whose usage Copilot told, none for a reply with no count",
   [(f["id"], f["usage"]) for f in u_facts] == [("chatcmpl-1", {"input_tokens": 100, "output_tokens": 7, "cache_read_tokens": 40,
                                                              "cache_write_tokens": 0}), ("chatcmpl-2", {"output_tokens": 9})], u_facts)
ck("the premium request multiplier goes with it", u_facts[0]["premium_cost"] == 1.0)
u_out = cell.session_lines(u_facts)
ck("Copilot counts cached tokens inside its input; the line keeps them apart",
   u_out[0]["usage"] == {"input_tokens": 60, "cache_read_input_tokens": 40, "cache_creation_input_tokens": 0, "output_tokens": 7}
   and u_out[0]["message_id"] == "copilot:usage:chatcmpl-1" and u_out[0]["model"] == "standin", u_out[0])
ck("a count Copilot did not give is left out, never written as 0", u_out[1]["usage"] == {"output_tokens": 9}, u_out[1])
ck("a reply nobody heard the usage of has no line at all: the history holds no usage",
   not [f for f in facts1 if f["kind"] == "usage"])

# ---------------------------------------------------------------------------------------------
print("f. through a store")
from tares.store import Store  # noqa: E402

store = Store(str(tmp / "t"))
conn = ClaudeCodeLines(store, source="claude_code", source_type="agent_session")
everything = facts1 + u_facts
envelopes = conn.map_payload(cell.session_lines(everything))
store.append(envelopes)
rows = {c["command"]: c for c in store.recorded_commands("claude_code", [SID])}
ck("the commands are rows with their exit code, folder and outcome",
   rows["pytest -q"]["outcome"] == "ended" and rows["pytest -q"]["exit_code"] == 0 and rows["pytest -q"]["cwd"] == "/w/app"
   and "14 passed" in rows["pytest -q"]["output"] and rows["gh pr merge 3"]["outcome"] == "declined"
   and rows["sleep 40"]["outcome"] == "unknown" and rows["sleep 40"]["exit_code"] is None, rows)
store.append(conn.map_payload(cell.session_lines(everything)))
store.append(conn.map_payload(cell.session_lines(everything[::-1])))
ck("the same facts posted again, in any order, add no row and take no end back",
   len(store.recorded_commands("claude_code", [SID])) == 4
   and {c["command"]: c["outcome"] for c in store.recorded_commands("claude_code", [SID])}["pytest -q"] == "ended")
all_rows = store.recorded_commands("claude_code", [SID])
ck("a command that ended with 0 verifies a passing claim",
   factory.match_check({"command": "pytest -q", "result": "passed"}, all_rows)[0] == "matched",
   factory.match_check({"command": "pytest -q", "result": "passed"}, all_rows))
ck("an interrupted command verifies nothing", factory.match_check({"command": "sleep 40", "result": "passed"}, all_rows)[0] == "differs",
   factory.match_check({"command": "sleep 40", "result": "passed"}, all_rows))
ck("nor does one that was declined", factory.match_check({"command": "gh pr merge 3", "result": "passed"}, all_rows)[0] == "differs")
ck("one that returned 3 does not back a passing claim",
   factory.match_check({"command": "echo out-line; echo err-line >&2; exit 3", "result": "passed"}, all_rows)[0] == "differs")
# a long command (review of #1135): the row keeps the whole of it, and a part of it verifies nothing
LONG_SID = "02b3-long"
LONG = "echo " + "x" * 6000 + " && echo 3 passed"          # longer than what the end once wrote over it
LONGER = "echo " + "y" * 9000 + " && echo 3 passed"        # longer than a tool call's arguments are kept
HUGE = "echo 3 passed && echo " + "z" * (rec.COMMAND_KEPT + 500)   # too long to keep whole
kept_long = rec.slim("tool.execution_start", start("call_l1", LONG)["data"])
kept_huge = rec.slim("tool.execution_start", start("call_l3", HUGE)["data"])
ck("a long command is kept whole in the record", kept_long["arguments"] == {"command": LONG} and "commandCut" not in kept_long
   and rec.slim("tool.execution_start", start("call_l2", LONGER)["data"])["arguments"] == {"command": LONGER})
ck("one too long to keep is cut, and the line says so",
   kept_huge.get("commandCut") is True and kept_huge["arguments"]["command"] == HUGE[:rec.COMMAND_KEPT], list(kept_huge))
long_lines = [line(x, LONG_SID) for x in (start("call_l1", LONG), complete("call_l1", 0, "3 passed"),
                                         start("call_l2", LONGER), complete("call_l2", 0, "3 passed"),
                                         start("call_l3", HUGE), complete("call_l3", 0, "3 passed"))]
long_facts, long_sent = rec.facts(long_lines, rec.new_sent(), BASE)
long_by = {(f["kind"], f.get("call") or ""): f for f in long_facts}
ck("its start says the whole command, and its end says none",
   long_by[("start", "call_l1")]["command"] == LONG and long_by[("start", "call_l2")]["command"] == LONGER
   and not any("command" in f for f in long_facts if f["kind"] == "end"))
ck("the cut one is marked at its start and at its end",
   long_by[("start", "call_l3")].get("cut") is True and long_by[("end", "call_l3")].get("cut") is True
   and "cut" not in long_by[("start", "call_l1")] and "cut" not in long_by[("end", "call_l1")])
ck("what is remembered of an open call holds no command", "command" not in json.dumps(
    rec.facts(long_lines[:1], rec.new_sent(), BASE)[1]["open"]))
store.append(conn.map_payload(cell.session_lines(long_facts)))
long_rows = store.recorded_commands("claude_code", [LONG_SID])
texts = {c["command"]: c for c in long_rows}
ck("the cell's rows hold the whole commands, after their ends too", LONG in texts and LONGER in texts, [len(c["command"]) for c in long_rows])
ck("the whole command verifies a passing claim",
   factory.match_check({"command": LONG, "result": "3 passed"}, long_rows)[0] == "matched"
   and factory.match_check({"command": LONGER, "result": "3 passed"}, long_rows)[0] == "matched")
ck("a part of it is not in the recording, and verifies nothing",
   factory.match_check({"command": LONG[:4096], "result": "3 passed"}, long_rows)[0] == "not_found"
   and factory.match_check({"command": LONGER[:2000], "result": "3 passed"}, long_rows)[0] == "not_found",
   factory.match_check({"command": LONG[:4096], "result": "3 passed"}, long_rows))
huge_row = texts.get(HUGE[:rec.COMMAND_KEPT])
ck("the command that was cut is kept as one whose outcome is unknown, with no exit code",
   huge_row and huge_row["outcome"] == "unknown" and huge_row["exit_code"] is None
   and "too long to record whole" in huge_row["output"] and "3 passed" in huge_row["output"], huge_row)
ck("so the part that was kept verifies no claim, by itself or as a step of its chain",
   factory.match_check({"command": HUGE[:rec.COMMAND_KEPT], "result": "3 passed"}, long_rows)[0] == "differs"
   and factory.match_check({"command": "echo 3 passed", "result": "3 passed"}, long_rows)[0] == "differs",
   factory.match_check({"command": "echo 3 passed", "result": "3 passed"}, long_rows))
store.append(conn.map_payload(cell.session_lines(long_facts)))
ck("sent again, the rows are the same", sorted(c["command"] for c in store.recorded_commands("claude_code", [LONG_SID]))
   == sorted(c["command"] for c in long_rows) and len(long_rows) == 3)

CRASH = "01a2-crash"
crash = [{**f, "sessionId": CRASH} for f in facts2 + died]
store.append(conn.map_payload(cell.session_lines(crash)))
crash_rows = store.recorded_commands("claude_code", [CRASH])
cut = next(c for c in crash_rows if c["command"] == "sleep 40")
ck("a command whose controller died reaches the cell as unknown, with no invented exit code",
   cut["outcome"] == "unknown" and cut["exit_code"] is None and "outcome unknown" in cut["output"], cut)
ck("and cannot back a passing claim", factory.match_check({"command": "sleep 40", "result": "passed"}, crash_rows)[0] == "differs")
waiting = next(c for c in crash_rows if c["command"] == "git push")
ck("a command that only started proves nothing either",
   waiting["outcome"] == "started" and factory.match_check({"command": "git push", "result": "passed"}, crash_rows)[0] == "differs", waiting)
with store.sessions_db.begin() as c:
    from sqlalchemy import select  # noqa: E402

    from tares.session_store.tables import session_usage  # noqa: E402
    used = c.execute(select(session_usage.c.message, session_usage.c.input_tokens, session_usage.c.cache_read_tokens,
                            session_usage.c.output_tokens).where(session_usage.c.session == SID)
                     .order_by(session_usage.c.message)).fetchall()
ck("the tokens are counted once per reply, and a count nobody gave is unknown in the store, not 0",
   [tuple(r) for r in used] == [("copilot:usage:chatcmpl-1", 60, 40, 7), ("copilot:usage:chatcmpl-2", None, None, 9)], used)
ck("a prompt from the crew is not a person's turn",
   store.person_turns("claude_code", [SID], datetime(2020, 1, 1, tzinfo=timezone.utc)) == [])
ck("the session's state is the last one sent", (store.session_state(SID) or {}).get("state") == "idle", store.session_state(SID))
mine = [r for r in store.station_sessions("claude_code") if r["session"] == SID]
ck("the session is listed as its station's, with its role",
   len(mine) == 1 and mine[0]["station"] == "crew-builder" and mine[0]["role"] == "builder", mine)
from tares import crew_conversation  # noqa: E402

shown, _ = crew_conversation.build([{"event_type": e.event_type, "event_time": e.event_time, "payload": e.payload,
                                     "text": e.text} for e in sorted(envelopes, key=lambda e: e.event_time)])
tools = {i["id"]: i for i in shown if i.get("kind") == "tool"}
ck("the Crew page's conversation shows each command as one call with its output",
   tools[f"copilot:{SID}:call_1"]["name"] == "Bash" and "14 passed" in tools[f"copilot:{SID}:call_1"]["output"]
   and tools[f"copilot:{SID}:call_1"]["failed"] is False and tools[f"copilot:{SID}:call_2"]["failed"] is True
   and len(tools) == 5, tools)
store.close()

# ---------------------------------------------------------------------------------------------
print("g. the account's quota")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
RESET = "2027-01-01T00:00:00Z"


def snap(left, **more):
    return {"entitlementRequests": 300, "usedRequests": round(300 * (100 - left) / 100), "remainingPercentage": left,
            "overage": 0, "isUnlimitedEntitlement": False, "usageAllowedWithExhaustedQuota": False,
            "overageAllowedWithExhaustedQuota": False, "resetDate": RESET, **more}


class Kept:
    def __init__(self):
        self.value = None

    def set_setting(self, _key, value):
        self.value = value

    def get_setting(self, _key):
        return self.value

    def change_setting(self, _key, decide):   # the cell's store does the two as one step (tests/test_copilot_usage.py)
        new = decide(self.value)
        self.value = self.value if new is None else new
        return self.value


def paced(quota, at=NOW, now=NOW, settings=None):
    kept = Kept()
    if quota is not None:
        cu.save(kept, {"quota": quota, "taken_at": "2026-12-07T12:00:00Z"}, "p-1", at)
    return cu.pace(kept, {"pace": True} if settings is None else settings, now, factory.pace_now)


ok = paced({"premium_interactions": snap(60.0), "chat": snap(100.0, entitlementRequests=-1, isUnlimitedEntitlement=True)})
ck("a reading with room: known, level 0, and the premium requests at their real percent",
   (ok["reading"], ok["known"], ok["level"], ok["at_limit"], ok["state"]) == ("ok", True, 0, False, "ok")
   and [(x["kind"], x["percent"], x["paces"]) for x in ok["limits"]] == [("copilot_premium", 40.0, True)], ok)
ck("every quota Copilot reported is shown, the unlimited one as never pacing",
   [(q["name"], q["percent"], q["unlimited"], q["paces"]) for q in ok["quotas"]]
   == [("chat", 0.0, True, False), ("premium_interactions", 40.0, False, True)], ok["quotas"])
ck("the answer says where it is from, and when the reading arrived",
   ok["source"] == "github_copilot" and ok["read_at"] == "2026-12-07T12:00:00Z")
slow = paced({"premium_interactions": snap(8.0)})
ck("at 90% used the crew slows, until the reset date", (slow["level"], slow["state"], slow["at_limit"], slow["until"])
   == (1, "slow", False, RESET), slow)
full = paced({"premium_interactions": snap(0.0)})
ck("at 100% the account is at its limit", (full["level"], full["state"], full["at_limit"]) == (1, "limit", True), full)
ck("just under 90% does not slow", paced({"premium_interactions": snap(10.5)})["level"] == 0)
none = paced(None)
ck("no reading: unknown, said as `none`, and not read as room",
   (none["reading"], none["known"], none["level"], none["at_limit"]) == ("none", False, 0, False)
   and none["limits"] == [] and none["quotas"] == [] and "no reading" in none["note"], none)
stale = paced({"premium_interactions": snap(0.0)}, at=NOW - timedelta(minutes=31))
ck("a reading older than 30 minutes is not used, even one that said the account was full",
   (stale["reading"], stale["known"], stale["at_limit"]) == ("stale", False, False) and "older than 30 minutes" in stale["note"], stale)
ck("one of 29 minutes is", paced({"premium_interactions": snap(0.0)}, at=NOW - timedelta(minutes=29))["at_limit"] is True)
kept_at = Kept()
cu.save(kept_at, {"quota": {"premium_interactions": snap(0.0)}, "age_s": 840}, "p-1", NOW)
ck("a reading sent again is as old as the crew says it is, not as new as its arrival",
   json.loads(kept_at.value)["at"] == "2026-12-07T11:46:00Z"
   and cu.pace(kept_at, {"pace": True}, NOW + timedelta(minutes=15), factory.pace_now)["reading"] == "ok"
   and cu.pace(kept_at, {"pace": True}, NOW + timedelta(minutes=17), factory.pace_now)["reading"] == "stale")
for bad in (-5, 10 ** 9, "old", True, None):
    cu.save(kept_at, {"quota": {"premium_interactions": snap(0.0)}, "age_s": bad}, "p-1", NOW)
    ck(f"an age that is not one ({bad!r}) is taken as none", json.loads(kept_at.value)["at"] == "2026-12-07T12:00:00Z")
ck("where the percentage and the counts disagree the counts are taken: 120 of 300 used is 40%, whatever unit the percentage is in",
   cu.percent_used({"remaining": 0.6, "entitlement": 300, "used": 120}) == 40.0
   and cu.percent_used({"remaining": 60.0, "entitlement": 300, "used": 120}) == 40.0)
ck("with no counts the percentage stands, and with no percentage nothing is known",
   cu.percent_used({"remaining": 25.0}) == 75.0 and cu.percent_used({"entitlement": 300, "used": 120}) is None
   and cu.percent_used({"remaining": 25.0, "entitlement": -1, "used": 9}) == 75.0)
blank = paced({"premium_interactions": {"entitlementRequests": 300, "resetDate": RESET}})
ck("a quota with no measure is not a limit and not 0%: nothing to pace by",
   (blank["reading"], blank["known"]) == ("unsupported", False) and blank["quotas"][0]["percent"] is None
   and blank["quotas"][0]["paces"] is False, blank)
over = paced({"premium_interactions": snap(0.0, overageAllowedWithExhaustedQuota=True)})
ck("a quota the account may run over never paces", (over["reading"], over["at_limit"]) == ("unsupported", False)
   and over["quotas"][0]["usable_when_used_up"] is True, over)
free = paced({"premium_interactions": snap(0.0, entitlementRequests=-1)})
ck("nor does an unlimited one", free["reading"] == "unsupported" and free["quotas"][0]["unlimited"] is True)
ck("only the premium requests pace: a full chat quota does not",
   paced({"chat": snap(0.0)})["reading"] == "unsupported" and paced({"chat": snap(0.0), "premium_interactions": snap(50.0)})["at_limit"] is False)
after = paced({"premium_interactions": snap(0.0)}, at=datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc),
              now=datetime(2027, 1, 1, 0, 2, tzinfo=timezone.utc))
ck("a full quota whose reset date has passed counts as reset", (after["at_limit"], after["level"]) == (False, 0), after)
off = paced({"premium_interactions": snap(0.0)}, settings={"pace": False})
ck("with pace off the state is off whatever the quota", (off["state"], off["level"], off["on"]) == ("off", 0, False), off)
kept = cu.compact_reading({"quota": {"premium_interactions": {**snap(50.0), "login": "someone", "token": "t"}, "x": "no"},
                           "taken_at": "2026-12-07T12:00:00Z"})
ck("only the quota's own numbers are kept",
   list(kept["quotas"][0]) == ["name", "entitlement", "used", "remaining", "overage", "unlimited", "usable_when_used_up", "resets_at"]
   and len(kept["quotas"]) == 1, kept)
ck("a reading that is not one keeps nothing", cu.compact_reading({"quota": "x"})["quotas"] == [] and cu.plan_now({"at": "x"}, NOW) == (None, "none"))
ck("the thresholds: slow at 90%, and no hold level of its own",
   factory.PACE_SLOW["copilot_premium"] == 90 and "copilot_premium" in factory.PACE_NAME)

# ---------------------------------------------------------------------------------------------
print("h. a limit that ended a turn")
quota_err = {"type": "session.error", "id": "err-1",
             "data": {"errorType": "query", "message": "402 You have exceeded your premium request allowance.",
                      "providerErrorCode": "quota_exceeded", "providerErrorType": "insufficient_quota", "statusCode": 402}}
rate_err = {"type": "session.error", "id": "err-2",
            "data": {"errorType": "rate_limit", "statusCode": 429, "providerErrorCode": "rate_limit_exceeded",
                     "message": "Failed to get response from the AI model; retried 5 times Last error: 429 Rate limit reached"}}
other_err = {"type": "session.error", "id": "err-3", "data": {"errorType": "query", "statusCode": 500, "message": "boom"}}
ck("a 402 with the provider's quota code is the account's quota",
   pace.limit_of(quota_err) == {"error": "err-1", "kind": "quota", "message": "402 You have exceeded your premium request allowance."})
ck("a 429 after Copilot's own retries is a rate limit", (pace.limit_of(rate_err) or {}).get("kind") == "rate_limit")
ck("Copilot's own `quota` error type is one too", (pace.limit_of({"type": "session.error", "id": "e", "data": {"errorType": "quota"}}) or {}).get("kind") == "quota")
ck("another error is no limit", pace.limit_of(other_err) is None and pace.limit_of({"type": "session.idle"}) is None and pace.limit_of(None) is None)
ck("the newest turn's limit is found in a history", pace.last_limit([{"type": "user.message"}, quota_err])["error"] == "err-1")
ck("not one the station was told something after", pace.last_limit([quota_err, {"type": "user.message"}, other_err]) is None)
T0 = 1796640000.0
ck("the controller marks it once", pace.limit_note(paths, "crew-builder", pace.limit_of(quota_err), "d-1", now=T0)
   and not pace.limit_note(paths, "crew-builder", pace.limit_of(quota_err), "d-1", now=T0 + 5))
mark = pace.mark_read(paths, "crew-builder")
ck("the mark names the error, its kind, the delivery it ended and when",
   (mark["error"], mark["kind"], mark["delivery"], mark["at"], mark["until"], mark["seen"]) == ("err-1", "quota", "d-1", T0, None, False), mark)
ck("a held station says why", "limit ended its last turn (quota)" in pace.held(paths, "crew-builder"))
ck("lifting it keeps the error as done", pace.release(paths, "crew-builder", "") and pace.mark_read(paths, "crew-builder") is None
   and not pace.held(paths, "crew-builder"))
ck("the same error read again in a history marks nothing", not pace.limit_note(paths, "crew-builder", pace.limit_of(quota_err)))
ck("a later error is a new limit", pace.limit_note(paths, "crew-builder", pace.limit_of(rate_err)) and pace.release(paths, "crew-builder"))
ck("an error that is being lifted is seen in the mark or in the done file, whichever is read",
   pace.limit_note(paths, "crew-builder", {"error": "err-9", "kind": "quota", "message": "m"})
   and pace.release(paths, "crew-builder") and not pace.limit_note(paths, "crew-builder", {"error": "err-9", "kind": "quota", "message": "m"}))
ck("no limit marks nothing", not pace.limit_note(paths, "crew-builder", None) and not pace.release(paths, "crew-builder"))

doc = pace.quota_write(paths, "crew-builder", {"premium_interactions": snap(60.0)}, now=T0)
ck("a quota read is kept with when", doc["at"] == T0 and doc["snapshots"]["premium_interactions"]["remainingPercentage"] == 60.0)
doc = pace.quota_write(paths, "crew-builder", None, "JSON-RPC Error -32603: Not authenticated", now=T0 + 300)
ck("a read that failed keeps the earlier snapshots and their time, and says the error: old is not new, nothing is not 0",
   doc["at"] == T0 and doc["failed_at"] == T0 + 300 and "Not authenticated" in doc["error"]
   and doc["snapshots"]["premium_interactions"]["remainingPercentage"] == 60.0, doc)
part = pace.quota_write(paths, "crew-builder", {"chat": snap(100.0)}, now=T0 + 200)
ck("a reply's usage that carries one quota only does not make the others new: the reading is as old as its oldest quota",
   part["at"] == T0 and part["read"] == {"premium_interactions": T0, "chat": T0 + 200}
   and part["snapshots"]["premium_interactions"]["remainingPercentage"] == 60.0, part)
ck("a read of them all makes the reading new", pace.quota_write(paths, "crew-builder", {"premium_interactions": snap(60.0),
                                                                                   "chat": snap(100.0)}, now=T0)["at"] == T0)
ck("a read that answered with no snapshot is a failed read too",
   pace.quota_write(paths, "crew-builder", {}, now=T0 + 301)["at"] == T0 and pace.snapshots({"a": 1, "b": {"x": 1}}) == {"b": {"x": 1}})
(home / "stations.json").write_text(json.dumps({"crew-builder": {"status": "active", "runtime": "github_copilot", "role": "builder"}}))
ck("the watch takes a reading younger than 15 minutes, with its age",
   (pace.take(paths, now=T0 + 600) or {}).get("station") == "crew-builder" and pace.take(paths, now=T0 + 600)["age_s"] == 600
   and pace.take(paths, now=T0 + 600)["quota"]["premium_interactions"]["remainingPercentage"] == 60.0, pace.take(paths, now=T0 + 600))
ck("and none that is older: nothing is sent, and Tares says the reading is missing or old",
   pace.take(paths, now=T0 + 901) is None)
# Review of #1135, second round. One station finds the premium requests used up and still holds the chat quota
# it read ten minutes ago; another read both ten seconds before that, with room. Dated by its oldest quota, the
# first station's reading was the older of the two and the watch sent the second one's.
cs.folder(paths, "crew-reviewer").mkdir(parents=True)
(home / "stations.json").write_text(json.dumps({
    n: {"status": "active", "runtime": "github_copilot", "role": r} for n, r in (("crew-builder", "builder"), ("crew-reviewer", "reviewer"))}))
T1 = T0 + 5000
pace.quota_write(paths, "crew-builder", {"chat": snap(100.0), "premium_interactions": snap(60.0)}, now=T1 - 600)
pace.quota_write(paths, "crew-builder", {"premium_interactions": snap(0.0)}, now=T1)
pace.quota_write(paths, "crew-reviewer", {"chat": snap(90.0), "premium_interactions": snap(40.0)}, now=T1 - 10)
got = pace.take(paths, now=T1 + 0.25)
ck("the watch takes each quota from the station that read it last: an old chat quota does not hide a fresh premium reading",
   got["quota"]["premium_interactions"]["remainingPercentage"] == 0.0 and got["quota"]["chat"]["remainingPercentage"] == 90.0
   and got["station"] == "crew-builder", got)
ck("each with its own age, and a fraction of a second is not cut off: two crews' readings a moment apart stay in order",
   got["ages"] == {"premium_interactions": 0.25, "chat": 10.25} and got["age_s"] == 10.25, got)
late = pace.take(paths, now=T1 + 895)
ck("a quota older than 15 minutes is left out, and the fresh ones are still sent",
   set(late["quota"]) == {"premium_interactions"} and late["ages"] == {"premium_interactions": 895.0}, late)
kept2 = Kept()
cu.keep(kept2, {k: got[k] for k in ("quota", "taken_at", "age_s", "ages")}, "p-2", NOW)
plan2 = cu.plan_now(cu.saved(kept2, "p-2"), NOW)[0]
ck("and Tares keeps them so: the account is at its limit",
   [(x["kind"], x["percent"]) for x in plan2["limits"] if x["paces"]] == [("copilot_premium", 100.0)], plan2)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
