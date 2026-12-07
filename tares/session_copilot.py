"""GitHub Copilot CLI station sessions (TR-1885): what a crew's recorder sends of a Copilot station, turned
into session lines.

A Claude Code session reaches Tares as its transcript lines and a Codex station as the facts its crew's
recorder read by visits (`session_codex.py`). A station on GitHub Copilot CLI is held by a controller of the
crew's, which writes down the session's events as Copilot gives them through its SDK; the crew's watch reads
that record and posts what is new to /ingest/github_copilot, one JSON object per fact
(`tares.crew.copilot_record`). `session_lines` turns those facts into lines of the shape the cell already
stores, and the daemon hands them to the cell's session source. So a Copilot station's session is in the same
tables, is read by the same readers and shows on the same pages as the others, and nothing here writes a store.

The facts, each with `sessionId` (the Copilot session), `timestamp`, and the station's stamps
(`factory_station`, `factory_crew`, `factory_machine`, `tares_project`, `cwd`, `model`):

  session   the session is a station's: `station`, `role`, `parent`                   -> session_station
            (and session_project when it has a project)
  state     `state` (working, idle, waiting, ended) and `reason`                      -> session_state
  message   what was said: `role` (user or assistant), `id`, `text`                   -> a line
  start     a tool call as Copilot started it: `call`, `tool`, and `command` for a    -> a tool_use line
            shell command, `arguments` for any other tool
  end       how that call ended, as Copilot reported it: `call`, `tool`, `outcome`,   -> the tool_result of
            `exit_code`, `cwd`, `output`, `failed`                                       its start
  unknown   a call that started and whose end will never be known: `call`, `why`      -> a tool_result line
  usage     the tokens of one model reply: `id`, `usage`                              -> session_usage

What makes a repeat harmless: every line carries a `uuid` made of the session and the event (or call) it is
about, and a command's row in `session_commands` is keyed by `copilot:<session>:<call>`. A fact sent twice (a
post whose answer was lost, a record read again from its start) is taken once.

A command's line carries `copilot`: {exit_code, cwd, outcome}. `outcome` is `started` (no end yet),
`ended` (Copilot gave its exit code), `failed`, `declined` (the guard or a person refused it: it never ran) or
`unknown`. A fact that says `ended` with no exit code is kept as `unknown`: an end nobody measured proves
nothing. `tares.session_ingest` writes these to the command's row, and the check verification
(`tares.factory`) lets no command verify a claim unless it ended.

The command's text is its start's, whole, and an end never writes it again. A fact marked `cut` holds only the
first part of a command too long to record: its line carries `cut`, and its end is kept as `unknown`, so the part
verifies no claim that names it.

Tokens. Copilot counts the cached tokens inside its input (run on Copilot CLI 1.0.119 against a model that
reported 100 prompt tokens of which 40 cached: `inputTokens` 100, `cacheReadTokens` 40); the cell keeps them
apart. A count Copilot did not give stays out of the line: unknown is never written as 0.

Pure: no store, no network. A fact that is not one of the kinds, or lacks what its kind needs, is dropped.
"""
from __future__ import annotations

import hashlib

MARK = "copilot"               # a fact's `type`, and the key of what a line keeps of Copilot's own
RUNTIME = "github_copilot"     # what a line's `runtime` says, as the runtime slot names it
STAMPS = ("cwd", "gitBranch", "factory_station", "factory_crew", "factory_machine", "tares_project", "flow")
STATES = ("working", "idle", "waiting", "ended")
OUTCOMES = ("started", "ended", "failed", "declined", "unknown")
CUT = "the command was too long to record whole"
CREW = {"kind": "crew"}        # a station's prompts come from its crew, never from a person typing


def call_id(session: str, call: str) -> str:
    """The id of a tool call in the session's lines and in `session_commands`: scoped to its session, so the
    same call sent twice is one row and two sessions never share one."""
    return f"{MARK}:{session}:{call}"


def _base(fact: dict, typ: str, key: str) -> dict:
    line = {"type": typ, "sessionId": str(fact["sessionId"]), "uuid": f"{MARK}:{fact['sessionId']}:{key}",
            "timestamp": fact.get("timestamp"), "version": "tares-copilot", "runtime": RUNTIME}
    for k in STAMPS:
        if fact.get(k):
            line[k] = fact[k]
    return line


def _tool_use(fact: dict, call: str, name: str, tool_input: dict, extra: dict) -> dict:
    line = _base(fact, "assistant", f"{call}:start")
    line["message"] = {"role": "assistant", "model": fact.get("model") or None,
                       "content": [{"type": "tool_use", "id": call_id(str(fact["sessionId"]), call),
                                    "name": name, "input": tool_input}]}
    line[MARK] = {"turn": fact.get("turn"), **extra}
    return line


def _tool_result(fact: dict, call: str, text: str, failed: bool, extra: dict) -> dict:
    line = _base(fact, "user", f"{call}:end")
    line["message"] = {"role": "user", "content": [{"type": "tool_result",
                                                    "tool_use_id": call_id(str(fact["sessionId"]), call),
                                                    "content": text, "is_error": bool(failed)}]}
    line[MARK] = {"turn": fact.get("turn"), **extra}
    return line


def _session(fact: dict) -> list:
    if not fact.get("station"):
        return []
    # keyed by what it says: said again it is the same line, and a station that carries its conversation on
    # under another model or parent is a new one
    said = "\x1f".join(str(fact.get(k) or "") for k in ("station", "role", "parent", "model", "factory_crew",
                                                         "factory_machine", "tares_project"))
    line = _base(fact, "session_station", f"station:{hashlib.sha1(said.encode('utf-8')).hexdigest()[:10]}")
    line.update(station=fact["station"], role=fact.get("role") or "", parent=fact.get("parent") or "")
    if fact.get("model"):
        line["model"] = fact["model"]
    for k in ("crew", "machine"):
        if fact.get(f"factory_{k}"):
            line[k] = fact[f"factory_{k}"]
    out = [line]
    if fact.get("tares_project"):
        out.append({**_base(fact, "session_project", "project"), "from_env": True})
    return out


def _state(fact: dict) -> list:
    if fact.get("state") not in STATES:
        return []
    line = _base(fact, "session_state", f"state:{fact.get('timestamp')}")
    line.update(state=fact["state"], reason=str(fact.get("reason") or ""))
    return [line]


def _message(fact: dict) -> list:
    text, mid = fact.get("text"), str(fact.get("id") or "")
    if not isinstance(text, str) or not text or not mid:
        return []
    if fact.get("role") == "user":
        line = _base(fact, "user", mid)
        line.update(origin=dict(CREW), message={"role": "user", "content": text})
        return [line]
    if fact.get("role") == "assistant":
        line = _base(fact, "assistant", mid)
        line["message"] = {"role": "assistant", "id": mid, "model": fact.get("model") or None,
                           "content": [{"type": "text", "text": text}]}
        return [line]
    return []


def _start(fact: dict) -> list:
    call = str(fact.get("call") or "")
    if not call:
        return []
    tool = str(fact.get("tool") or "Bash")
    if tool == "Bash":
        command = fact.get("command") if isinstance(fact.get("command"), str) else ""
        return [_tool_use(fact, call, "Bash", {"command": command},
                          {"outcome": "started", "cwd": fact.get("command_cwd") or None,
                           **({"cut": True} if fact.get("cut") else {})})]
    args = fact.get("arguments")
    return [_tool_use(fact, call, tool, args if isinstance(args, dict) else {}, {})]


def _exit_code(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _end(fact: dict) -> list:
    call = str(fact.get("call") or "")
    if not call:
        return []
    text = fact.get("output") if isinstance(fact.get("output"), str) else ""
    if str(fact.get("tool") or "Bash") != "Bash":
        return [_tool_result(fact, call, text, bool(fact.get("failed")), {"status": fact.get("status")})]
    code = _exit_code(fact.get("exit_code"))
    outcome = fact.get("outcome") if fact.get("outcome") in OUTCOMES else "unknown"
    if outcome == "started" or (outcome == "ended" and code is None):
        outcome = "unknown"   # an end with nothing measured: it proves nothing
    if fact.get("cut") and outcome == "ended":
        # the record holds only the first part of this command: its result is no proof for a check that names
        # that part, so it is kept as one whose outcome nobody can vouch for
        outcome = "unknown"
        text = f"outcome unknown: {CUT} (exit code {code})" + (f"\n{text}" if text else "")
    if outcome != "ended":
        code = None           # an exit code belongs to a command that ran to its end
    # the command is the start's, whole: an end never writes it again
    extra = {"exit_code": code, "cwd": fact.get("command_cwd") or None, "outcome": outcome,
             **({"cut": True} if fact.get("cut") else {})}
    return [_tool_result(fact, call, text, bool(code) or outcome != "ended", extra)]


def _unknown(fact: dict) -> list:
    call = str(fact.get("call") or "")
    if not call:
        return []
    why = str(fact.get("why") or "its end was not recorded")
    return [_tool_result(fact, call, f"outcome unknown: {why}", True, {"exit_code": None, "outcome": "unknown"})]


def _number(v):
    """A count Copilot reported, or None for one it did not (never 0 in its place)."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def _usage(fact: dict) -> list:
    """One reply's tokens as a `session_usage` line. The cost is not here: Copilot bills by request, not by
    token, and the cell prices a reply by its model and prices none it has no price for."""
    usage, uid = fact.get("usage"), str(fact.get("id") or "")
    if not isinstance(usage, dict) or not uid:
        return []
    total, cached = _number(usage.get("input_tokens")), _number(usage.get("cache_read_tokens"))
    out = {}
    if total is not None:
        out["input_tokens"] = max(total - (cached or 0), 0)
    if cached is not None:
        out["cache_read_input_tokens"] = cached
    if _number(usage.get("cache_write_tokens")) is not None:
        out["cache_creation_input_tokens"] = usage["cache_write_tokens"]
    if _number(usage.get("output_tokens")) is not None:
        out["output_tokens"] = usage["output_tokens"]
    if not out:
        return []
    line = _base(fact, "session_usage", f"usage:{uid}")
    line.update(message_id=f"{MARK}:usage:{uid}", model=fact.get("model") or None, usage=out)
    return [line]


KINDS = {"session": _session, "state": _state, "message": _message, "start": _start, "end": _end,
         "unknown": _unknown, "usage": _usage}


def session_lines(body) -> list:
    """The session lines of what a recorder posted: `body` is one fact or a list of them."""
    facts = body if isinstance(body, list) else [body]
    out = []
    for fact in facts:
        if not (isinstance(fact, dict) and fact.get("type") == MARK and fact.get("sessionId")):
            continue
        make = KINDS.get(str(fact.get("kind") or ""))
        if make:
            out.extend(make(fact))
    return out
