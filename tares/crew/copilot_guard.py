"""The factory guard on a GitHub Copilot CLI station (TR-1882): `tares hook copilot-guard`, and the same rules
as a callback a station's controller registers.

The rules are the Claude plugin's `hooks/guard.py`, loaded from the station's kit and asked as they are.
Copilot runs a hook registered under Claude Code's event name `PreToolUse` with Claude Code's payload
(`tool_name`, `tool_input.command`, `cwd`, `tool_use_id`), names its shell tool `Bash` there, and takes Claude
Code's deny answer (TR-1880 measured this on Copilot CLI 1.0.119). This file adds what a Copilot station needs
before the rules are asked (`check`):

  * MCP tools. Copilot names one `<server>-<tool>`; the rules read `mcp__<server>__<tool>`. The station's MCP
    servers are known, it is started with them (FACTORY_COPILOT_MCP_SERVERS, comma separated), and a name
    `<server>-<tool>` of one of them is handed to the rules in their form.
  * Tools a station does not have (FACTORY_COPILOT_DENY_TOOLS): refused outright. A station is also started
    without them; this is the second lock.
  * Detached commands. Copilot's `bash` takes `detach: true`, which starts a process that outlives the server
    and its process group, so nothing that stops a station would reach it. Refused.
  * Windows (TR-1961). Copilot's shell tool there is `powershell`, and it is a shell command like `bash`'s: the
    rules read it as `Bash`, and read the command as PowerShell, cmd and Git Bash each would besides
    (tares.crew.shell_readings, loaded only for it): the rules were written for bash. Text typed into a running
    PowerShell (`write_powershell`) is refused as `write_bash` is. The file hook's deadline is kept by a timer
    thread there, where there is no SIGALRM.
  * No merge (TR-1890). A Claude Code station is started with `gh pr merge` denied (launch.py), and the merge
    queue merges a pull request once its gate holds. A Copilot station cannot be started with that one
    command denied (Copilot's shell rules name `gh pr`, which `gh pr create` needs too), so this guard
    refuses `gh pr merge` and GitHub's merge API for every role, also with a person's grant: a Desk Approve
    must never let a station merge past the gate. On Windows every reading of the command is looked at for it.
  * No repeat of a call whose outcome is not known. A turn cut off when the station's controller or server
    was lost can leave a command that was started and never reported an end. The crew writes such calls to
    stations/<station>.copilot.unknown.json (`tares.crew.copilot_station`), and the same command is refused
    until the station has looked at what it left and said so (`tares factory outcome`).

Two locks, the same rules:

  1. The file hook (`tares hook copilot-guard`, the payload on stdin). Copilot lets a call run when a hook
     times out, or ends with 0 and output that is not JSON. So the hook keeps a deadline of its own
     (FACTORY_COPILOT_GUARD_DEADLINE seconds, 10 when unset), well inside the timeout Copilot gives it: rules
     that have not answered by then are a deny. Anything else that goes wrong ends with 2, which Copilot takes
     as a deny.
  2. The callback (`callback`), which every controller registers on the session when it creates it and every
     time it joins it again. Copilot asks it after the file hooks, also when one of them timed out, and a
     settings file of the repository does not switch it off. A callback that raises lets the call run, so
     this one catches everything and denies.

Every decision appends one line to stations/<station>.copilot.guard in the crew home: the call, the tool, what
was said and which lock said it.

Standard library only, and of the package only `codex_guard`, which is as light: a hook starts at every tool
call (tests/test_hook_start.py holds the limit for `tares hook`).
"""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time

from . import codex_guard

RECORD = "copilot.guard"            # stations/<station>.copilot.guard in the crew home
UNKNOWN = "copilot.unknown.json"    # stations/<station>.copilot.unknown.json: calls whose outcome is not known
BLOCK = 2                           # the exit code Copilot takes as a deny
DEADLINE = 10.0                     # seconds the rules get before the file hook refuses
SERVERS_ENV = "FACTORY_COPILOT_MCP_SERVERS"
DENY_ENV = "FACTORY_COPILOT_DENY_TOOLS"
DEADLINE_ENV = "FACTORY_COPILOT_GUARD_DEADLINE"

load_rules = codex_guard.load_rules
read_record = codex_guard.read_record
read_unknown = codex_guard.read_unknown
repeat_reason = codex_guard.repeat_reason


def record_file(home: str, station: str) -> str:
    return os.path.join(home, "stations", f"{station}.{RECORD}")


def unknown_file(home: str, station: str) -> str:
    return os.path.join(home, "stations", f"{station}.{UNKNOWN}")


def mcp_name(tool: str, servers) -> str:
    """`<server>-<tool>` of a known server as `mcp__<server>__<tool>`; anything else as it is. The longest
    server name that fits wins, so `a-b-c` is the tool `c` of the server `a-b` when both `a` and `a-b` are
    servers."""
    for server in sorted((s for s in servers if s), key=len, reverse=True):
        if tool.startswith(server + "-") and len(tool) > len(server) + 1:
            return f"mcp__{server}__{tool[len(server) + 1:]}"
    return tool


def _names(env, key: str) -> list:
    return [s.strip() for s in str(env.get(key) or "").split(",") if s.strip()]


def repeats(env, command: str):
    """The unknown call (its row) when `command` is one whose earlier run never reported an end, else None."""
    home, station = env.get("FACTORY_HOME", ""), env.get("FACTORY_STATION", "")
    want = " ".join(str(command or "").split())
    if not home or not station or not want:
        return None
    for row in read_unknown(unknown_file(home, station)):
        if row.get("command") and row.get("call") and " ".join(str(row["command"]).split()) == want:
            return row
    return None


# Refused whatever the station's settings name: text typed into a shell that already runs is a command the rules
# never read. Copilot CLI 1.0.119 has no such tool (TR-1880); a later one that adds it does not open it by that.
NEVER = ("write_bash", "write_powershell")
# Copilot's shell tools, by the names the callback and the file hook give them: the rules read each as `Bash`.
SHELLS = ("bash", "powershell")


def shell_tool(raw_tool: str) -> bool:
    """Is `raw_tool` one of Copilot's shell tools (`bash`, `Bash`, `powershell`, `PowerShell`)?"""
    return str(raw_tool or "").lower() in SHELLS


def readings(raw_tool: str, command: str, platform: str | None = None) -> list:
    """The texts besides `command` the rules read: the command as PowerShell, cmd and Git Bash read it, on Windows
    and for a `powershell` call wherever it is made (tares.crew.shell_readings, loaded only then); else none.
    `platform` is for tests ("win32")."""
    if not command or ((platform or sys.platform) != "win32" and str(raw_tool or "").lower() != "powershell"):
        return []
    from . import shell_readings
    return shell_readings.readings(command)


def takes_readings(rules) -> bool:
    """Does the kit's guard.py read more than the command (`decide(..., readings=)`, TR-1906)?"""
    code = getattr(getattr(rules, "decide", None), "__code__", None)
    return bool(code) and "readings" in code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]


def decide(rules, env, tool: str, cmd: str, cwd: str, more: list) -> None:
    """Ask the kit's rules about the call: `cmd` and its other readings `more`. Raises the rules' Deny. A kit that
    takes no readings is asked about each reading as if it were the command."""
    if not more:
        rules.decide(env, tool, cmd, cwd)
    elif takes_readings(rules):
        rules.decide(env, tool, cmd, cwd, readings=more)
    else:
        for text in (cmd, *more):
            rules.decide(env, tool, text, cwd)


MERGE_REASON = ("Crew stations never merge a pull request: Tares's merge queue merges it once its gate holds (CI and "
                "the review of its head, and the person's yes where the project's autonomy asks for it). Leave the "
                "pull request open and ready; `merge_ready` says what it still waits on.")


def check(rules, env, raw_tool: str, tool_input, cwd: str, platform: str | None = None) -> tuple:
    """(the name the rules read, the reason to refuse or None). `raw_tool` is the name Copilot gives the call:
    `Bash` in the file hook, `bash` in the callback (`powershell` on Windows), `<server>-<tool>` for an MCP
    tool. `platform` is for tests ("win32")."""
    tool = "Bash" if shell_tool(raw_tool) else mcp_name(raw_tool, _names(env, SERVERS_ENV))
    inp = tool_input if isinstance(tool_input, dict) else {}
    if raw_tool in _names(env, DENY_ENV) or raw_tool in NEVER:
        return tool, f"The tool {raw_tool} is not open to crew stations."
    if tool == "Bash" and inp.get("detach") not in (None, False, "false"):   # a string the CLI might coerce too
        return tool, ("Crew stations run no detached commands: one would outlive the station. "
                      "Run it in the foreground, or in the background without detach.")
    cmd = rules.jq_text(inp.get("command")).rstrip("\n") if tool == "Bash" else ""
    more = readings(raw_tool, cmd, platform) if tool == "Bash" else []
    if cmd and any(rules.grep(rules.PR_MERGE, rules.blank_prose(text)) for text in (cmd, *more)):
        return tool, MERGE_REASON
    try:
        decide(rules, env, tool, cmd, cwd or "", more)
    except rules.Deny as d:
        return tool, str(d)
    again = repeats(env, cmd) if tool == "Bash" and cmd else None
    if again:
        return tool, repeat_reason(str(again["call"]))
    return tool, None


def note(env, line: dict) -> None:
    """Append one line to the station's record. Raises OSError when it cannot be written: the caller refuses."""
    home, station = env.get("FACTORY_HOME", ""), env.get("FACTORY_STATION", "")
    if not home or not station:
        raise OSError("FACTORY_HOME and FACTORY_STATION are not both set")
    data = (json.dumps({"at": round(time.time(), 3), **line}, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(record_file(home, station), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)   # one write of one short line: lines of the hook and the callback do not mix
    finally:
        os.close(fd)


class _Late(Exception):
    pass


def _deadline(env) -> float:
    try:
        return float(env.get(DEADLINE_ENV) or DEADLINE)
    except ValueError:
        return DEADLINE


def _late_reason(deadline: float) -> str:
    return f"The factory guard did not answer within {deadline:g} s, so the call is refused."


def _within(ask, deadline: float, raw_tool: str) -> tuple:
    """`ask()` (the rules, the name they read, the reason or None), run in a thread that gets `deadline` seconds
    (Windows): rules that have not answered by then are a deny, and the hook ends without waiting for them.
    What they raise is raised here."""
    done: list = []

    def work():
        try:
            done.append((True, ask()))
        except BaseException as e:  # noqa: BLE001 - handed to the hook, which fails shut
            done.append((False, e))
    worker = threading.Thread(target=work, name="copilot-guard", daemon=True)
    worker.start()
    worker.join(deadline)
    if not done:
        return None, raw_tool, _late_reason(deadline)
    ok, found = done[0]
    if not ok:
        raise found
    return found


def run(guard_py, env, raw: str, out) -> int:
    """One run of the file hook: `raw` is the payload, `out` takes the answer's bytes. Returns the exit code."""
    if not env.get("FACTORY_ROLE"):   # the person's own session: never touched
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("the payload is not an object")
    raw_tool = data.get("tool_name") if isinstance(data.get("tool_name"), str) else ""
    call = data.get("tool_use_id") if isinstance(data.get("tool_use_id"), str) else ""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
    deadline = _deadline(env)

    def late(_sig, _frame):
        raise _Late()

    def ask():
        found = load_rules(guard_py)
        return (found, *check(found, env, raw_tool, data.get("tool_input"), cwd))
    alarm = getattr(signal, "SIGALRM", None)   # none on Windows: a timer thread keeps the deadline there
    rules = None
    if alarm is None:
        rules, tool, reason = _within(ask, deadline, raw_tool)
    else:
        old = signal.signal(alarm, late)
        signal.setitimer(signal.ITIMER_REAL, deadline)
        try:
            rules, tool, reason = ask()
        except _Late:
            tool, reason = raw_tool, _late_reason(deadline)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(alarm, old)
    note(env, {"call": call, "tool": raw_tool, "as": tool, "said": "deny" if reason else "allow", "by": "hook"})
    if reason:
        answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                         "permissionDecisionReason": reason}}
        out.write((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
        out.flush()
        if rules is not None and hasattr(rules, "log_deny"):
            rules.log_deny(env, tool, reason)
    return 0


def callback(guard_py, env: dict):
    """The same rules as the handler a controller registers for every tool call of the session. `env` is the
    station's environment (the callback runs in the controller, not in the station). Fails shut: whatever
    goes wrong in here is a deny."""
    def handler(inp, _invocation=None):
        raw_tool = ""
        try:
            inp = inp if isinstance(inp, dict) else {}
            raw_tool = inp.get("toolName") or ""
            rules = load_rules(guard_py)
            tool, reason = check(rules, env, raw_tool, inp.get("toolArgs"), inp.get("workingDirectory") or "")
            note(env, {"call": inp.get("toolCallId") or "", "tool": raw_tool, "as": tool,
                       "said": "deny" if reason else "allow", "by": "callback"})
            if reason:
                if hasattr(rules, "log_deny"):
                    rules.log_deny(env, tool, reason)
                return {"permissionDecision": "deny", "permissionDecisionReason": reason}
            return None
        except Exception as e:  # noqa: BLE001 - a callback that raises lets the call run: refuse instead
            try:
                note(env, {"call": (inp.get("toolCallId") if isinstance(inp, dict) else "") or "", "tool": raw_tool,
                           "said": "deny", "by": "callback", "error": type(e).__name__})
            except Exception:  # noqa: BLE001
                pass
            return {"permissionDecision": "deny",
                    "permissionDecisionReason": f"The factory guard could not run ({type(e).__name__}), so the call "
                                                "is refused."}
    return handler


def main(guard_py) -> int:
    """`tares hook copilot-guard`: the payload on stdin, the answer on stdout. Anything that goes wrong blocks."""
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        return run(guard_py, os.environ, raw, sys.stdout.buffer)
    except Exception as e:  # noqa: BLE001 - failing shut is the point
        print(f"tares hook copilot-guard: the guard could not run ({type(e).__name__}: {e}); the call is blocked",
              file=sys.stderr)
        return BLOCK
