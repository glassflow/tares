"""A Copilot station's way to the crew's Tares MCP server (TR-1886): is it there, and is the station taken?

A station on GitHub Copilot CLI is created with one MCP server, the crew's Tares endpoint, and every request
Copilot makes to it carries what the session was created with: the crew's key (`Authorization: Bearer ...`)
and who the station is (`X-Tares-Station`, `-Role`, `-Crew`, `-Runtime`, `-Machine`, and its parent and
project when it has them). Measured on Copilot CLI 1.0.119: the headers are on every request, a tool call is
one request of its own (the endpoint keeps no connection), a call made while the endpoint is down fails as
that call's error and the turn goes on, and the next call after it is back goes through with nothing done
in between.

What that leaves open is a station that works blind. The Tares endpoint takes any bearer at `initialize` and
passes it to the cell with each call, and the cell's refusal of a wrong key comes back as a tool's text
("error 401: ..."), not as a failed call: a station with a wrong key starts, lists its tools and is told
"error 401" by every one of them. And a turn handed over while the endpoint is down does its work without
its ticket, its brief or its crew.

So the station's controller asks before it takes each delivery (`ask`): the endpoint's first request, then
one read as the station (`CHECK`, the read a Codex station is asked for: TR-1596), over HTTP with exactly the
address and the headers its session was created with. Not through Copilot: the question is whether Tares
takes this station's key and identity, and Copilot adds nothing to either. While the answer is no, no
delivery is taken: it stays in line, in order; the controller says why (controller.json `mcp`, the crew's
events, the station's state on Tares) and asks again every RETRY seconds; the first yes takes the work up
where it stood. Nothing is sent twice for it: a delivery that was not taken was not sent.

The key is never in what this module says: a reason names the server, the tool and the endpoint's own words.
"""
from __future__ import annotations

import json
import re

import httpx

SERVER = "tares"
CHECK = {"tool": "list_crew", "arguments": {"mine": True}}   # one read, as the station: who is in its crew
RETRY = 10.0       # seconds between two asks while the answer is no
TIMEOUT = 10.0     # seconds each request may take
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                         "clientInfo": {"name": "tares-crew", "version": "1"}}}
_REFUSAL = re.compile(r"\s*error \d{3}\b")   # the cell's refusal, as the endpoint hands it on in a tool's text
_ACCEPT = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


def target(opts: dict, settings: dict) -> dict:
    """Where the station's session reaches Tares, from the options it is created with: {server, url, headers,
    check}; {} for a session with no such server (the controller then asks nothing). `check` is the read the
    launch spec names (`mcp_check`), CHECK without one."""
    auth = settings.get("mcp_auth") if isinstance(settings.get("mcp_auth"), dict) else {}
    spec = settings.get("mcp_check") if isinstance(settings.get("mcp_check"), dict) else {}
    name = str(spec.get("server") or auth.get("server") or SERVER)
    server = ((opts.get("mcp") or {}).get("servers") or {}).get(name)
    if not isinstance(server, dict) or not server.get("url"):
        return {}
    check = {"tool": str(spec.get("tool") or CHECK["tool"]),
             "arguments": spec.get("arguments") if isinstance(spec.get("arguments"), dict) else CHECK["arguments"]}
    return {"server": name, "url": str(server["url"]),
            "headers": {str(k): str(v) for k, v in (server.get("headers") or {}).items()}, "check": check}


def _short(text, limit: int = 300) -> str:
    return " ".join(str(text or "").split())[:limit]


def _answer(body: str):
    """The JSON-RPC answer in a response's body: plain JSON, or the last `data:` line of an event stream.
    None when there is none."""
    body = body.strip()
    if not body:
        return None
    if not body.startswith("{"):
        lines = [line[5:].strip() for line in body.splitlines() if line.startswith("data:")]
        body = lines[-1] if lines else ""
    try:
        doc = json.loads(body)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _detail(r) -> str:
    try:
        doc = r.json()
    except ValueError:
        doc = None
    said = doc.get("detail") if isinstance(doc, dict) else None
    return _short(said if isinstance(said, str) else r.text, 200)


def ask(where: dict, *, timeout: float = TIMEOUT, client=None) -> str:
    """"" when the endpoint answers its first request and the read `where["check"]` goes through as the
    station; else why not, in one sentence that holds no key. `where` is `target`'s answer; an empty one asks
    nothing."""
    if not where:
        return ""
    name = where["server"]
    headers = {**where["headers"], **_ACCEPT}
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": where["check"]["tool"], "arguments": where["check"]["arguments"]}}
    tool = f"{name}.{where['check']['tool']}"
    own = client is None
    # no redirects, as the crew's own calls to Tares: the key is never carried to another address
    client = httpx.Client(timeout=httpx.Timeout(timeout), follow_redirects=False) if own else client
    try:
        try:
            r = client.post(where["url"], headers=headers, content=json.dumps(INITIALIZE))
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            return f"the MCP server {name} does not answer ({type(e).__name__})"
        if r.status_code in (401, 403):
            return (f"the MCP server {name} refused the station's key at its first request "
                    f"(HTTP {r.status_code}: {_detail(r) or 'no reason given'})")
        if r.status_code >= 400:
            return f"the MCP server {name} does not answer as one (HTTP {r.status_code}: {_detail(r) or 'no reason given'})"
        if '"serverInfo"' not in r.text:
            return f"what answers at the address of the MCP server {name} is not an MCP server"
        try:
            r = client.post(where["url"], headers=headers, content=json.dumps(call))
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            return f"{tool} did not go through ({type(e).__name__})"
        if r.status_code >= 400:
            return f"{tool} did not go through (HTTP {r.status_code}: {_detail(r) or 'no reason given'})"
        doc = _answer(r.text)
        if doc is None:
            return f"{tool} did not go through (no answer that can be read)"
        if isinstance(doc.get("error"), dict):
            return f"{tool} did not go through ({_short(doc['error'].get('message')) or 'no reason given'})"
        got = doc.get("result") if isinstance(doc.get("result"), dict) else {}
        text = " ".join(str(c.get("text") or "") for c in got.get("content") or [] if isinstance(c, dict))
        if got.get("isError") or _REFUSAL.match(text):
            return f"{tool} was refused ({_short(text) or 'no reason given'})"
        return ""
    finally:
        if own:
            client.close()
