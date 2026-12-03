"""The factory guard as a Copilot CLI station would run it (TR-1880 probe; not product code).

Copilot CLI runs a hook registered under Claude Code's event name `PreToolUse` with Claude Code's payload
(`tool_name`, `tool_input.command`, `cwd`, `tool_use_id`) and takes Claude Code's deny answer, and it names its
shell tool `Bash` there. So `claude-plugin/hooks/guard.py` decides a shell command unchanged. Two things differ, and
this thin adapter covers them before it asks the guard's own `decide`:

  * MCP tools. Copilot names them `<server>-<tool>`, not `mcp__<server>__<tool>`, so the guard's Slack rules,
    which read the `mcp__` form, would never fire. The station's MCP servers are known (it is started with them):
    `TARES_COPILOT_MCP_SERVERS` lists them, comma separated, and a name `<server>-<tool>` of one of them is handed
    to the guard as `mcp__<server>__<tool>`.
  * Tools a station must not have. `TARES_COPILOT_DENY_TOOLS` lists tool names refused outright (a station is
    also started without them; this is the second lock).
  * Detached commands. Copilot's `bash` takes `detach: true`, which starts a process that outlives the CLI and
    its process group, so nothing that stops a station would reach it. Refused.

Every run appends one line to `stations/<station>.copilot.guard` in the crew home: the call, the tool and what was
said, so the crew can prove the guard ran for every call the CLI reports. Anything that goes wrong ends with 2;
Copilot denies the call when a preToolUse hook fails (`copilot help hooks`), which the probe checks.

Run as: `python copilot_guard.py <guard.py>` with the hook payload on stdin. Standard library only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time

BLOCK = 2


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


def run(guard_py: str, env, raw: str, out) -> int:
    if not env.get("FACTORY_ROLE"):
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("payload is not an object")
    rules = load_rules(guard_py)
    servers = [s.strip() for s in env.get("TARES_COPILOT_MCP_SERVERS", "").split(",") if s.strip()]
    denied_tools = {s.strip() for s in env.get("TARES_COPILOT_DENY_TOOLS", "").split(",") if s.strip()}
    raw_tool = data.get("tool_name") if isinstance(data.get("tool_name"), str) else ""
    tool = mcp_name(raw_tool, servers)
    _, cmd = rules.parse(raw)
    call = data.get("tool_use_id") if isinstance(data.get("tool_use_id"), str) else ""
    try:
        if raw_tool in denied_tools:
            raise rules.Deny(f"The tool {raw_tool} is not open to crew stations.")
        inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
        if tool == "Bash" and inp.get("detach") not in (None, False, "false"):   # a string the CLI might coerce too
            raise rules.Deny("Crew stations run no detached commands: one would outlive the station. "
                             "Run it in the foreground, or in the background without detach.")
        rules.decide(env, tool, cmd, rules.payload_cwd(raw))
    except rules.Deny as d:
        note(env, {"call": call, "tool": raw_tool, "as": tool, "said": "deny"})
        out.write(rules.deny_output(str(d)))
        out.flush()
        rules.log_deny(env, tool, str(d))
        return 0
    note(env, {"call": call, "tool": raw_tool, "as": tool, "said": "allow"})
    return 0


def main() -> int:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        return run(sys.argv[1], os.environ, raw, sys.stdout.buffer)
    except Exception as e:  # noqa: BLE001 - failing shut
        print(f"copilot guard: could not run ({type(e).__name__}: {e}); the call is blocked", file=sys.stderr)
        return BLOCK


if __name__ == "__main__":
    sys.exit(main())
