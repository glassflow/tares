"""A controller for the lifecycle probe (TR-1880), run as its own process so the probe can kill it without warning.

    python controller.py <spec.json>

The spec says how to reach the CLI (`runtime`: "tcp" to a server the probe started, or "stdio" to spawn one, which
is then this process's child) and the session to create or resume. The session runs in allow-all mode with no
permission handler, so nothing waits on this process; the station's guard is a file hook. It sends one prompt
without waiting, prints one JSON line per session event (and the CLI's pid for stdio), then sleeps until killed.
"""
from __future__ import annotations

import asyncio
import json
import sys


async def main(spec: dict) -> None:
    from copilot import CopilotClient, RuntimeConnection
    if spec["runtime"] == "tcp":
        conn = RuntimeConnection.for_tcp("127.0.0.1", spec["port"], connection_token=spec["token"])
    else:
        conn = RuntimeConnection.for_spawned_stdio(path=spec["cli"], env=spec["env"], working_directory=spec["cwd"])
    client = CopilotClient(mode="coding-agent", runtime=conn)
    await client.start()
    proc = getattr(client, "_cli_process", None)
    if proc is not None:
        print(json.dumps({"cli_pid": proc.pid}), flush=True)
    opts = dict(spec["session"])
    opts["permissions"] = {"mode": "allow-all"}
    if spec.get("resume"):
        opts.pop("session_id", None)
        session = await client.resume_session(spec["session_id"], **opts)
    else:
        session = await client.create_session(session_id=spec["session_id"], **opts)

    def on(e):
        kind = getattr(e.type, "value", str(e.type))
        data = e.data.to_dict() if hasattr(e.data, "to_dict") else {}
        print(json.dumps({"event": kind, "tool": data.get("toolName"), "call": data.get("toolCallId")}), flush=True)
    session.on(on)
    print(json.dumps({"session": session.session_id}), flush=True)
    await session.send(spec["prompt"])
    await asyncio.sleep(3600)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as f:
        asyncio.run(main(json.load(f)))
