"""Recording a station on GitHub Copilot CLI (TR-1885): what the station did, sent to Tares.

A Claude Code station is recorded by the plugin's hooks and a Codex station by visits of the watch
(`codex_record`). A Copilot station is held by a controller of the crew's that stays connected to it
(`copilot_controller`), and Copilot tells that controller everything the session does, as events, through its
SDK. So the record has two halves:

  the controller   writes down each event it is told, as it comes, in the station's own folder
                   (stations/<station>.copilot/record.jsonl, `Recorder`). When it attaches it first writes
                   what the session's history holds and it has not written yet (what an earlier controller
                   missed when it died), then a line of its own that says so (`ATTACHED`).
  the watch        once a round reads what is new in that file and posts it to /ingest/github_copilot
                   (`step`), where `tares.session_copilot` turns it into the session lines the cell keeps.

What is read from which event (the shapes are those of Copilot CLI 1.0.119 with SDK 2.0.6):

  a command's start    `tool.execution_start`: the call, the tool, its arguments. Copilot says it before the
                       permission request and before the command runs.
  a command's end      `tool.execution_complete`: `shellExecution.exitCode` is the real exit code (`success`
                       is true for a command that ran, whatever it returned), `result.content` what it
                       printed, and `result.contents[].cwd` the folder it ended in. A call that was refused
                       ends with `error.code` "denied" (it never ran), one that was cut off with
                       "interrupted".
  messages             `user.message` and `assistant.message`.
  tokens               `assistant.usage`, one per model reply. Copilot tells it once, to the controllers
                       attached at that moment, and keeps it in no history: a reply whose event no controller
                       heard has tokens nobody knows, and nothing is written for it. Never 0.
  the state            what the station's controller says of it now: working, waiting (on an approval or an
                       answer), idle; a station that is not up has ended.

An outcome nobody measured stays unknown. A command ended only when Copilot gave its exit code. One that was
interrupted, and one whose start has no end once a later controller has attached and read the history (the
controller or the server died under it), is sent as `unknown`: it may have done all of its work, part of it or
none, and it proves nothing (`tares.factory` lets no command verify a check unless it ended). A call that still
waits for a person's approval is left open: it has not run yet.

A command is kept whole, from its start alone: its end says nothing of its text, so nothing is written over it.
One longer than `COMMAND_KEPT` is cut and marked, and its end is sent as `unknown`: a part of a command is not
the command, and must not verify a check that names the part.

Sending twice is harmless. What was read is kept in stations/<station>.copilot.sent (how far into the record,
and the calls that are open), written after Tares took the post. A post that fails is sent again next round;
one whose answer was lost is sent twice; a record read again from its start sends everything again. Every line
the cell makes of a fact is keyed by the session and the event or call it is about, so it is taken once.

`step` never raises and never changes a station. It takes no lock: it only reads the record.
"""
from __future__ import annotations

import json
import os
import threading

from . import copilot_station as cs
from . import state
from .codex_record import machine
from .errors import CrewError
from .paths import CrewPaths

RECORD = "record.jsonl"    # in the station's Copilot folder: the events its controllers were told
SENT = "copilot.sent"      # stations/<station>.copilot.sent: how far the record was sent
ATTACHED = "tares.attached"   # the controller's own line: it attached, and the history before it is written
OUTPUT_KEPT = 20000        # characters of a command's output kept: its end, where a test run sums up
TEXT_KEPT = 20000          # characters of a message kept
ARGS_KEPT = 8000           # characters of a tool call's arguments kept, as JSON
COMMAND_KEPT = 100000      # characters of a shell command kept. A longer one is cut and said to be (`commandCut`)
MAIL_SERVER, MAIL_TOOL = "tares", "send_to_station"   # the call that sends another station a message
MAIL_KEPT = 20000          # characters of that message kept: all of one Tares takes (tares/mcp_factory.py)
POST_FACTS = 50            # facts in one post
CLOSED_KEPT = 200          # calls sent as unknown that are remembered, so a late end of one is not sent
READ_BYTES = 4_000_000     # of the record read in one look
SHELLS = ("bash", "powershell")   # Copilot's shell tools: their calls are commands
KEPT = ("session.start", "session.resume", "user.message", "assistant.message", "tool.execution_start",
        "tool.execution_complete", "permission.requested", "permission.completed", "assistant.usage",
        "session.error", "abort", "session.shutdown")
NOT_RUNNING = "the station is not running"
CUT_OFF = "its turn was cut off with no record of how the call ended"
GIVEN_UP = "the conversation was given up before its end was recorded"
INTERRUPTED = "it was interrupted before it ended"
NO_EXIT = "Copilot reported no exit code for it"


def record_file(paths: CrewPaths, station: str):
    return cs.folder(paths, station) / RECORD


# ---------- the controller's half ----------


def _cut(text, limit: int, tail: bool = False) -> str:
    text = text if isinstance(text, str) else ""
    return text if len(text) <= limit else (text[-limit:] if tail else text[:limit])


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def slim(kind: str, data: dict) -> dict:
    """What is kept of one event's data: what a fact is made of, and nothing else of Copilot's own. Pure."""
    data = data if isinstance(data, dict) else {}
    if kind in ("session.start", "session.resume"):
        return {k: data[k] for k in ("sessionId", "selectedModel", "copilotVersion") if data.get(k)}
    if kind == "user.message":
        return {"content": _cut(data.get("content"), TEXT_KEPT), "messageId": data.get("messageId"),
                "clientTurnId": data.get("clientTurnId") or data.get("client_turn_id")}
    if kind == "assistant.message":
        return {"content": _cut(data.get("content"), TEXT_KEPT), "messageId": data.get("messageId"),
                "model": data.get("model")}
    if kind == "tool.execution_start":
        args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
        cut = {}
        if tool_name(data) == "Bash":
            # a command is what a check is verified against: it is kept whole, never as a prefix that reads
            # like a command of its own. One too long to keep is cut, and the line says so.
            command = args.get("command") if isinstance(args.get("command"), str) else ""
            if len(command) > COMMAND_KEPT:
                cut = {"commandCut": True}
            args = {"command": command[:COMMAND_KEPT]}
        elif data.get("mcpServerName") == MAIL_SERVER and data.get("mcpToolName") == MAIL_TOOL:
            # a message to another station is carried from this very line (`copilot_mail`, TR-1886): kept whole.
            # Tares refuses one longer than MAIL_KEPT, so a call that went through never has more.
            args = {"to": _cut(args.get("to"), 200), "message": _cut(args.get("message"), MAIL_KEPT)}
        elif len(json.dumps(args, default=str)) > ARGS_KEPT:
            args = {k: _cut(v, ARGS_KEPT // 4) if isinstance(v, str) else v for k, v in list(args.items())[:20]}
            if len(json.dumps(args, default=str)) > ARGS_KEPT:
                args = {"cut": True}
        return {"toolCallId": data.get("toolCallId"), "toolName": data.get("toolName"), "arguments": args,
                "turnId": data.get("turnId"), **cut,
                **{k: data[k] for k in ("mcpServerName", "mcpToolName") if data.get(k)}}
    if kind == "tool.execution_complete":
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        shell = data.get("shellExecution") if isinstance(data.get("shellExecution"), dict) else {}
        error = data.get("error") if isinstance(data.get("error"), dict) else {}
        code = shell.get("exitCode")
        cwd = ""
        for part in result.get("contents") if isinstance(result.get("contents"), list) else []:
            if isinstance(part, dict) and part.get("type") == "shell_exit" and isinstance(part.get("cwd"), str):
                cwd = part["cwd"]
        return {"toolCallId": data.get("toolCallId"), "success": data.get("success") is True,
                "exitCode": code if isinstance(code, int) and not isinstance(code, bool) else None,
                "cwd": cwd, "output": _cut(result.get("content"), OUTPUT_KEPT, tail=True),
                "error": {"code": str(error.get("code") or ""), "message": _cut(error.get("message"), 2000)}
                if error else {}, "turnId": data.get("turnId")}
    if kind == "permission.requested":
        asked = data.get("permissionRequest") if isinstance(data.get("permissionRequest"), dict) else {}
        return {"requestId": data.get("requestId"), "toolCallId": asked.get("toolCallId") or data.get("toolCallId")}
    if kind == "permission.completed":
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        return {"requestId": data.get("requestId"), "toolCallId": data.get("toolCallId"), "kind": result.get("kind")}
    if kind == "assistant.usage":
        accounting = data.get("accounting") if isinstance(data.get("accounting"), dict) else {}
        return {"model": data.get("model"), "apiCallId": data.get("apiCallId"), "usageId": accounting.get("usageId"),
                **{k: data[k] for k in ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens",
                                        "reasoningTokens", "cost") if _number(data.get(k)) is not None}}
    if kind == "session.error":
        return {k: data.get(k) for k in ("errorType", "statusCode", "providerErrorCode", "providerErrorType", "turnId")
                } | {"message": _cut(data.get("message"), 2000)}
    if kind == "abort":
        return {"reason": data.get("reason")}
    if kind == "session.shutdown":
        return {"shutdownType": data.get("shutdownType")}
    return {}


class Recorder:
    """The controller's half: one line a kept event, once. The SDK may tell an event on a thread of its own,
    so a line is written under a lock; a line that cannot be written is said and dropped (the history gives
    it back to the next controller, a reply's tokens excepted). What Copilot tells before `attached` has
    written the history is kept back and written right after it, so the record is in the session's order."""

    def __init__(self, paths: CrewPaths, station: str, say=None):
        self.path = record_file(paths, station)
        self.session = ""
        self.say = say or (lambda _text: None)
        self._lock = threading.Lock()
        self._seen = set()
        self._ready = False   # `attached` has written the history
        self._early = []      # what was told before that
        try:
            with open(self.path, encoding="utf-8", errors="replace") as f:
                for raw in f:
                    try:
                        doc = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(doc, dict) and doc.get("id"):
                        self._seen.add(doc["id"])
        except OSError:
            pass

    def _write(self, line: dict) -> None:
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (state.dumps_compact(line) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        except (OSError, ValueError, TypeError) as e:
            self.say(f"an event was not written to the record ({type(e).__name__}: {e})")

    def _take(self, event: dict) -> bool:
        kind, eid = event.get("type"), str(event.get("id") or "")
        if kind not in KEPT or not eid or eid in self._seen:
            return False
        self._seen.add(eid)
        self._write({"id": eid, "at": event.get("at") or state.utc_stamp(), "s": self.session, "type": kind,
                     "data": slim(kind, event.get("data"))})
        return True

    def take(self, event: dict) -> bool:
        """Write one event down; False when it is not kept, was written before, or waits for `attached`."""
        if not isinstance(event, dict) or event.get("type") not in KEPT:
            return False
        with self._lock:
            if not self._ready:
                self._early.append(event)
                return False
            return self._take(event)

    def attached(self, history: list, epoch: int) -> int:
        """A controller attached to `self.session`: write what the history holds that no controller wrote,
        then the line that says the history up to here is written, then what Copilot told in the meantime.
        Returns how many events of the history were new."""
        with self._lock:
            new = sum(1 for e in history if isinstance(e, dict) and self._take(e))
            self._write({"id": f"attached-{self.session}-{epoch}", "at": state.utc_stamp(), "s": self.session,
                         "type": ATTACHED, "data": {"epoch": epoch}})
            early, self._early, self._ready = self._early, [], True
            for e in early:
                self._take(e)
        return new


# ---------- the watch's half ----------


def stamps(paths: CrewPaths, station: str, row: dict, env=None) -> dict:
    """What every fact of a station carries: who it is, its crew, machine, project and folder."""
    doc = state.read_json(paths.station_file(station, "settings.json"), {})
    senv = doc.get("env") if isinstance(doc, dict) and isinstance(doc.get("env"), dict) else {}
    out = {"factory_station": station, "factory_crew": str(senv.get("FACTORY_CREW") or state.crew_name(paths)),
           "factory_machine": machine(env), "cwd": str(row.get("cwd") or ""), "model": str(row.get("model") or ""),
           "station": station, "role": str(row.get("role") or ""), "parent": str(row.get("parent") or "")}
    project = str(senv.get("TARES_PROJECT") or "")
    if project:
        out["tares_project"] = project
    return {k: v for k, v in out.items() if v}


def new_sent() -> dict:
    """What is kept of a station's record: `offset` how far it was read, `open` the calls whose start was
    sent and whose end was not, by session and call ({tool, at}), `waiting` the permission requests not
    answered yet (request -> call), `announced` the sessions said to be the station's, `session` the one the
    state was last said for, with that `state` and `reason`, `closed` the calls last sent as unknown
    ("<session>:<call>": an end that turns up for one later is not sent)."""
    return {"offset": 0, "open": {}, "waiting": {}, "announced": [], "session": "", "state": "", "reason": "",
            "closed": []}


def _fact(base: dict, session: str, kind: str, at, **more) -> dict:
    return {"type": "copilot", "v": 1, "kind": kind, "timestamp": at or state.utc_stamp(), **base,
            "sessionId": session, **more}


def tool_name(data: dict) -> str:
    """The tool of a call as the cell names it: Bash for Copilot's shell, an MCP tool as the guard's rules read
    it (`mcp__<server>__<tool>`) when Copilot names its server, else Copilot's own name."""
    name = str(data.get("toolName") or "")
    if name in SHELLS:
        return "Bash"
    if data.get("mcpServerName") and data.get("mcpToolName"):
        return f"mcp__{data['mcpServerName']}__{data['mcpToolName']}"
    return name or "tool"


def end_of(tool: str, data: dict) -> dict:
    """How a call ended, from its `tool.execution_complete` as `slim` kept it: {outcome, exit_code, output,
    failed}. A command ended only with an exit code; a refused one was declined; an interrupted one, and one
    Copilot gave no exit code for, is unknown. Pure."""
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code, said = data.get("exitCode"), str(error.get("code") or "")
    output = data.get("output") if isinstance(data.get("output"), str) else ""
    if tool != "Bash":
        return {"outcome": "", "exit_code": None, "failed": data.get("success") is not True,
                "output": output or str(error.get("message") or "")}
    if isinstance(code, int) and not isinstance(code, bool):
        return {"outcome": "ended", "exit_code": code, "failed": code != 0, "output": output}
    if said == "denied":
        return {"outcome": "declined", "exit_code": None, "failed": True, "output": str(error.get("message") or output)}
    if said == "interrupted":
        return {"outcome": "unknown", "exit_code": None, "failed": True, "output": f"outcome unknown: {INTERRUPTED}"}
    if data.get("success") is not True:
        return {"outcome": "failed", "exit_code": None, "failed": True, "output": str(error.get("message") or output)}
    return {"outcome": "unknown", "exit_code": None, "failed": True,
            "output": f"outcome unknown: {NO_EXIT}" + (f"\n{output}" if output else "")}


def facts(lines: list, sent: dict, base: dict, status: tuple | None = None, session: str = "") -> tuple:
    """(the facts to send, what will have been sent once they are taken). Pure.

    `lines` are the record's new lines, `sent` what was sent before (`new_sent`), `base` what every fact
    carries (the station's stamps). `status` is (state, reason) of the station now, said for `session` (its
    session now) when it changed; None says nothing of the state."""
    sent = json.loads(json.dumps(sent))   # the caller keeps the old one until the post is taken
    out = []

    def announce(sid: str, at) -> None:
        if sid and sid not in sent["announced"]:
            out.append(_fact(base, sid, "session", at))
            sent["announced"] = (sent["announced"] + [sid])[-20:]

    for line in lines:
        if not isinstance(line, dict):
            continue
        kind, at, sid = line.get("type"), line.get("at"), str(line.get("s") or "")
        data = line.get("data") if isinstance(line.get("data"), dict) else {}
        if not sid:
            continue
        announce(sid, at)
        opened = sent["open"].setdefault(sid, {})
        # the model the session answers with now (TR-1889): what its latest reply names, never what it was
        # asked to use ("auto" answers with a model of Copilot's choice). A call carries it, so a review
        # recorded on Tares says which model made it, which need not be the station's own
        said = data.get("model") if kind in ("assistant.message", "assistant.usage") else None
        if said:
            models = sent.setdefault("models", {})
            models.pop(sid, None)
            models[sid] = str(said)
            while len(models) > 20:
                models.pop(next(iter(models)))
        if kind == ATTACHED:
            # the history up to here is written: a start with no end has none that anyone will record, unless
            # the call still waits for an answer (it has not run). Calls of a session the station gave up
            # are all closed.
            waits = set(sent["waiting"].values())
            for other, calls in list(sent["open"].items()):
                for call in list(calls):
                    if other == sid and call in waits:
                        continue
                    out.append(_fact(base, other, "unknown", at, call=call, why=CUT_OFF if other == sid else GIVEN_UP))
                    sent["closed"] = (sent["closed"] + [f"{other}:{call}"])[-CLOSED_KEPT:]
                    del calls[call]
                if not calls and other != sid:
                    del sent["open"][other]
        elif kind == "user.message":
            if data.get("content"):
                out.append(_fact(base, sid, "message", at, role="user", id=str(data.get("messageId") or line.get("id")),
                                 text=data["content"]))
        elif kind == "assistant.message":
            if data.get("content"):
                out.append(_fact(base, sid, "message", at, role="assistant",
                                 id=str(data.get("messageId") or line.get("id")), text=data["content"],
                                 **({"model": data["model"]} if data.get("model") else {})))
        elif kind == "tool.execution_start":
            call = str(data.get("toolCallId") or "")
            if not call or call in opened:
                continue   # Copilot says a call's start again once a waiting request for it was approved
            tool = tool_name(data)
            args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
            more = {"command": str(args.get("command") or "")} if tool == "Bash" else {"arguments": args}
            cut = {"cut": True} if tool == "Bash" and data.get("commandCut") else {}
            answered = (sent.get("models") or {}).get(sid)
            out.append(_fact(base, sid, "start", at, call=call, tool=tool, turn=data.get("turnId"), **more, **cut,
                             **({"model": answered} if answered else {})))
            # the command itself is not kept here: the start said it whole, and the end says it again to nobody
            opened[call] = {"tool": tool, "at": at, **cut}
        elif kind == "tool.execution_complete":
            call = str(data.get("toolCallId") or "")
            if not call:
                continue
            if call not in opened and f"{sid}:{call}" in sent["closed"]:
                continue   # sent as unknown already: what Copilot wrote of it at the resume changes nothing
            start = opened.pop(call, None) or {}
            # a call whose start was never read: one with an exit code was a command
            tool = start.get("tool") or ("Bash" if data.get("exitCode") is not None else "tool")
            end = end_of(tool, data)
            out.append(_fact(base, sid, "end", at, call=call, tool=tool, turn=data.get("turnId"),
                             outcome=end["outcome"], exit_code=end["exit_code"], failed=end["failed"],
                             output=end["output"], command_cwd=data.get("cwd") or "",
                             **({"cut": True} if start.get("cut") else {})))
            sent["waiting"] = {r: c for r, c in sent["waiting"].items() if c != call}
        elif kind == "permission.requested":
            if data.get("requestId") and data.get("toolCallId"):
                sent["waiting"][str(data["requestId"])] = str(data["toolCallId"])
        elif kind == "permission.completed":
            sent["waiting"].pop(str(data.get("requestId") or ""), None)
        elif kind == "assistant.usage":
            usage = {new: data[old] for old, new in (("inputTokens", "input_tokens"), ("outputTokens", "output_tokens"),
                                                      ("cacheReadTokens", "cache_read_tokens"),
                                                      ("cacheWriteTokens", "cache_write_tokens"),
                                                      ("reasoningTokens", "reasoning_tokens"))
                     if isinstance(data.get(old), int) and not isinstance(data.get(old), bool)}
            if usage:
                out.append(_fact(base, sid, "usage", at, id=str(data.get("usageId") or data.get("apiCallId") or line.get("id")),
                                 usage=usage, **({"model": data["model"]} if data.get("model") else {}),
                                 **({"premium_cost": data["cost"]} if _number(data.get("cost")) is not None else {})))
        elif kind == "session.error":
            out.append(_fact(base, sid, "state", at, state="idle",
                             reason=f"its turn ended with an error: {data.get('message') or data.get('errorType') or ''}"[:400]))
            if sent["session"] == sid:
                sent["state"] = ""   # what the station is now is said again below
    if status is not None and session:
        said, why = status
        announce(session, None)
        if said and (sent["session"], sent["state"], sent["reason"]) != (session, said, why):
            out.append(_fact(base, session, "state", None, state=said, reason=why))
            sent["session"], sent["state"], sent["reason"] = session, said, why
    return out, sent


def closing(sent: dict, base: dict, why: str) -> list:
    """The last facts of a station that is gone: every start with no end has an outcome nobody will know, and
    its session has ended."""
    out = [_fact(base, sid, "unknown", None, call=call, why=why)
           for sid, calls in sorted((sent.get("open") or {}).items()) for call in sorted(calls)]
    if sent.get("session") and sent.get("state") != "ended":
        out.append(_fact(base, sent["session"], "state", None, state="ended", reason=why))
    return out


def status_of(paths: CrewPaths, station: str) -> tuple:
    """(state, reason) of the station now, in the words the cell's session states use."""
    from . import copilot_pace
    said = cs.turn_state(paths, station)
    if said == "down":
        return "ended", NOT_RUNNING
    if said == "blocked":
        return "waiting", "waiting for an approval or an answer"
    held = copilot_pace.held(paths, station)
    if held:
        return "waiting", held
    if said == "blind":
        return "waiting", f"cannot reach Tares: {cs.blind(paths, station)}"[:300]
    return ("working", "") if said == "working" else ("idle", "")


def _sent_file(paths: CrewPaths, station: str):
    return paths.station_file(station, SENT)


def _load(paths: CrewPaths, station: str) -> dict:
    doc = state.read_json(_sent_file(paths, station), None)
    if not isinstance(doc, dict) or not isinstance(doc.get("open"), dict) or not isinstance(doc.get("offset"), int):
        return new_sent()
    doc = {**new_sent(), **doc}
    if not isinstance(doc.get("closed"), list):
        doc["closed"] = []
    return doc


def _keep(paths: CrewPaths, station: str, sent: dict) -> None:
    state.atomic_write_text(_sent_file(paths, station), state.dumps_compact(sent) + "\n", mode=0o600)


def _post(client, found: list) -> None:
    for i in range(0, len(found), POST_FACTS):
        client.tares_http("POST", "/ingest/github_copilot", found[i:i + POST_FACTS])


def read_new(paths: CrewPaths, station: str, offset: int) -> tuple:
    """(the record's whole lines after `offset`, where the next look starts). A record shorter than `offset`
    was replaced: it is read from its start, and what is sent again is taken once. A line that is not whole
    yet (its controller is writing it) waits for the next look."""
    path = record_file(paths, station)
    try:
        size = os.path.getsize(path)
        if size < offset:
            offset = 0
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read(READ_BYTES)
    except OSError:
        return [], offset
    end = raw.rfind(b"\n")
    if end < 0:
        return [], offset
    lines = []
    for one in raw[:end].split(b"\n"):
        try:
            doc = json.loads(one.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(doc, dict):
            lines.append(doc)
    return lines, offset + end + 1


def record_station(client, paths: CrewPaths, station: str, row: dict | None = None) -> dict:
    """One look at one station: post what is new of its record. Returns {station, sent, error}; never raises.
    `row` is the station's record (read when not given)."""
    result = {"station": station, "sent": 0, "error": ""}
    try:
        row = row if row is not None else (state.stations_load(paths).get(station) or {})
        sent = _load(paths, station)
        lines, offset = read_new(paths, station, sent["offset"])
        if offset < sent["offset"]:
            sent = {**new_sent(), "announced": sent["announced"]}   # the record was replaced: read from its start
        session = cs.session_id(paths, station)
        out, after = facts(lines, sent, stamps(paths, station, row, getattr(client, "env", None)),
                           status_of(paths, station) if session else None, session)
        after["offset"] = offset
        if row.get("status") == "retired" and after["open"]:
            # it will not run again: nobody will record how its open calls ended
            base = stamps(paths, station, row, getattr(client, "env", None))
            out += [_fact(base, sid, "unknown", None, call=call, why="the station was retired")
                    for sid, calls in sorted(after["open"].items()) for call in sorted(calls)]
            after["open"], after["waiting"] = {}, {}
        if out:
            _post(client, out)   # raises when Tares does not take it: nothing is kept, and it is sent again
        if out or after != sent:
            _keep(paths, station, after)
        result["sent"] = len(out)
    except CrewError as e:   # Tares did not take the post, or a file of the crew cannot be read: next round
        result["error"] = str(e)[:300]
    except (OSError, ValueError) as e:
        result["error"] = f"{type(e).__name__}: {e}"[:300]
    return result


def _gone(client, paths: CrewPaths, known: dict) -> list:
    """The stations that left a `.copilot.sent` and have no record any more (retired): what they left open
    is closed and the file removed."""
    out = []
    try:
        names = [p.name[:-len(SENT) - 1] for p in paths.stations_dir.glob(f"*.{SENT}")]
    except OSError:
        return out
    for station in sorted(names):
        if station in known:
            continue
        result = {"station": station, "sent": 0, "error": ""}
        try:
            sent = _load(paths, station)
            base = {"factory_station": station, "factory_crew": state.crew_name(paths),
                    "factory_machine": machine(getattr(client, "env", None))}
            lines, offset = read_new(paths, station, sent["offset"])
            found, sent = facts(lines, sent, base)
            found += closing(sent, base, "the station was retired")
            if found:
                _post(client, found)
            result["sent"] = len(found)
            _sent_file(paths, station).unlink(missing_ok=True)
        except CrewError as e:
            result["error"] = str(e)[:300]
        except (OSError, ValueError) as e:
            result["error"] = f"{type(e).__name__}: {e}"[:300]
        out.append(result)
    return out


def step(client, paths: CrewPaths | None = None, say=None) -> list:
    """The watch's recording step, once a round: every Copilot station of the crew is looked at and what is
    new of its record is posted to Tares. Returns one {station, sent, error} per station looked at. Never
    raises; a post Tares does not take waits for the next round."""
    from .copilot import RUNTIME
    paths = paths or client.paths
    try:
        rows = state.stations_load(paths)
    except CrewError:
        return []
    known = {name: row for name, row in rows.items() if isinstance(row, dict) and row.get("runtime") == RUNTIME}
    out = [record_station(client, paths, name, row) for name, row in sorted(known.items())]
    out += _gone(client, paths, rows)
    for row in out if say else []:
        if row.get("error"):
            say(f"the session of {row['station']} was not recorded this round: {row['error']}")
    return out

