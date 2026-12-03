"""The factory guard as a Copilot CLI station would run it (TR-1880 probe; not product code).

Copilot CLI runs a hook registered under Claude Code's event name `PreToolUse` with Claude Code's payload
(`tool_name`, `tool_input.command`, `cwd`, `tool_use_id`) and takes Claude Code's deny answer, and it names its
shell tool `Bash` there. So `claude-plugin/hooks/guard.py` decides a shell command unchanged. What differs, and what
this thin adapter adds before it asks the guard's own `decide`:

  * MCP tools. Copilot names them `<server>-<tool>`, not `mcp__<server>__<tool>`, so the guard's Slack rules,
    which read the `mcp__` form, would never fire. The station's MCP servers are known (it is started with them):
    `TARES_COPILOT_MCP_SERVERS` lists them, comma separated, and a name `<server>-<tool>` of one of them is handed
    to the guard as `mcp__<server>__<tool>`.
  * Tools a station must not have. `TARES_COPILOT_DENY_TOOLS` lists tool names refused outright (a station is
    also started without them; this is the second lock).
  * Detached commands. Copilot's `bash` takes `detach: true`, which starts a process that outlives the CLI and
    its process group, so nothing that stops a station would reach it. Refused.

Two locks, the same rules (`check`):

  1. The file hook (`python copilot_guard.py <guard.py>`, payload on stdin). Copilot lets a call run when a hook
     times out, or exits 0 with output that is not JSON (probe_guard.py, hook_failure_modes). So the hook keeps a
     deadline of its own, `TARES_COPILOT_GUARD_DEADLINE` seconds (default 10), well inside the hook's `timeoutSec`
     (30): rules that have not answered by then are a deny. Anything else that goes wrong ends with 2, which Copilot
     takes as a deny. What is left open is a hook process that cannot answer at all (it never starts its Python, the
     machine stalls past `timeoutSec`): lock 2 covers that.
  2. The SDK callback hook (`callback(...)`), registered by every controller on the session. Copilot calls it
     after the file hooks, also when one of them timed out (probe_guard.py, guard_fails_closed), and it survives a
     repository's `disableAllHooks`. A callback that raises lets the call run, so this one catches everything and
     denies. A callback that does not answer held the call until it did (seen by hand, not in the probe).

Every decision appends one line to `stations/<station>.copilot.guard` in the crew home: the call, the tool, what
was said and which lock said it. Standard library only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import signal
import sys
import time

BLOCK = 2
DEADLINE = 10.0


def load_rules(guard_py: str):
    spec = importlib.util.spec_from_file_location("tares_guard_rules", guard_py)
    if spec is None or spec.loader is None:
        raise OSError(f"cannot load {guard_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def mcp_name(tool: str, servers: list) -> str:
    """`<server>-<tool>` of a known server as `mcp__<server>__<tool>`; anything else as it is. The longest server
    name that fits wins, so `a-b` is not read as server `a` when `a-b` is a server."""
    for server in sorted(servers, key=len, reverse=True):
        if server and tool.startswith(server + "-") and len(tool) > len(server) + 1:
            return f"mcp__{server}__{tool[len(server) + 1:]}"
    return tool


def _names(env, key: str) -> list:
    return [s.strip() for s in env.get(key, "").split(",") if s.strip()]


def check(rules, env, raw_tool: str, tool_input, cwd: str) -> tuple:
    """(the name the rules read, the reason to refuse or None). `raw_tool` is the name Copilot gives the call:
    `Bash` in a Claude-named hook, `bash` in a callback, `<server>-<tool>` for MCP."""
    tool = "Bash" if raw_tool == "bash" else mcp_name(raw_tool, _names(env, "TARES_COPILOT_MCP_SERVERS"))
    inp = tool_input if isinstance(tool_input, dict) else {}
    if raw_tool in _names(env, "TARES_COPILOT_DENY_TOOLS"):
        return tool, f"The tool {raw_tool} is not open to crew stations."
    if tool == "Bash" and inp.get("detach") not in (None, False, "false"):   # a string the CLI might coerce too
        return tool, ("Crew stations run no detached commands: one would outlive the station. "
                      "Run it in the foreground, or in the background without detach.")
    cmd = rules.jq_text(inp.get("command")).rstrip("\n") if tool == "Bash" else ""
    try:
        rules.decide(env, tool, cmd, cwd or "")
    except rules.Deny as d:
        return tool, str(d)
    return tool, None


def note(env, line: dict) -> None:
    home, station = env.get("FACTORY_HOME", ""), env.get("FACTORY_STATION", "")
    if not home or not station:
        raise OSError("FACTORY_HOME and FACTORY_STATION are not both set")
    data = (json.dumps({"at": round(time.time(), 3), **line}, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(os.path.join(home, "stations", f"{station}.copilot.guard"), os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


class _Late(Exception):
    pass


def run(guard_py: str, env, raw: str, out) -> int:
    """One run of the file hook. Returns the exit code; a deny is written to `out`."""
    if not env.get("FACTORY_ROLE"):
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("payload is not an object")
    raw_tool = data.get("tool_name") if isinstance(data.get("tool_name"), str) else ""
    call = data.get("tool_use_id") if isinstance(data.get("tool_use_id"), str) else ""
    deadline = float(env.get("TARES_COPILOT_GUARD_DEADLINE") or DEADLINE)
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""

    def late(_sig, _frame):
        raise _Late()
    old = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, deadline)
    rules = None
    try:
        rules = load_rules(guard_py)
        tool, reason = check(rules, env, raw_tool, data.get("tool_input"), cwd)
    except _Late:
        tool = raw_tool
        reason = f"The factory guard did not answer within {deadline:g} s, so the call is refused."
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    note(env, {"call": call, "tool": raw_tool, "as": tool, "said": "deny" if reason else "allow", "by": "hook"})
    if reason:
        answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                         "permissionDecisionReason": reason}}
        out.write((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
        out.flush()
        if rules is not None and hasattr(rules, "log_deny"):
            rules.log_deny(env, tool, reason)
    return 0


def callback(guard_py: str, env: dict):
    """The same rules as an SDK `on_pre_tool_use` handler, for a controller to register. `env` is the station's
    FACTORY_* environment (the callback runs in the controller, not in the station). Fails shut."""
    def handler(inp, _invocation):
        raw_tool = ""
        try:
            raw_tool = inp.get("toolName") or ""
            rules = load_rules(guard_py)
            tool, reason = check(rules, env, raw_tool, inp.get("toolArgs"), inp.get("workingDirectory") or "")
            note(env, {"call": inp.get("toolCallId") or "", "tool": raw_tool, "as": tool,
                       "said": "deny" if reason else "allow", "by": "callback"})
            if reason:
                rules.log_deny(env, tool, reason)
                return {"permissionDecision": "deny", "permissionDecisionReason": reason}
            return None
        except Exception as e:  # noqa: BLE001 - a callback that raises lets the call run: refuse instead
            try:
                note(env, {"call": inp.get("toolCallId") or "", "tool": raw_tool, "said": "deny", "by": "callback",
                           "error": type(e).__name__})
            except Exception:  # noqa: BLE001
                pass
            return {"permissionDecision": "deny",
                    "permissionDecisionReason": f"The factory guard could not run ({type(e).__name__}), so the call "
                                                "is refused."}
    return handler


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        return run(sys.argv[1], os.environ, raw, sys.stdout.buffer)
    except Exception as e:  # noqa: BLE001 - failing shut
        print(f"copilot guard: could not run ({type(e).__name__}: {e}); the call is blocked", file=sys.stderr)
        return BLOCK


if __name__ == "__main__":
    sys.exit(main())
