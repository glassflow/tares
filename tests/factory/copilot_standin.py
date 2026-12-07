"""A stand-in for the model behind a Copilot CLI station: no login, no account, nothing spent.

The stand-in of the TR-1880 probes (tests/factory/copilot_probe/standin_model.py on the spike's branch), kept here
for tests/test_crew_copilot_live.py (TR-1882) because the probes are not on main.

Copilot CLI takes a model provider of its own (BYOK): `inference.providers` on the SDK's session, type "openai",
the chat completions wire. This serves that wire on 127.0.0.1. It does what a prompt tells it, so the real Copilot
CLI runs its real tools, hooks and permission checks on calls the probe chose, the way the Codex probe for
Windows (TR-1906) drives the real Codex.

A prompt holds one or more lines `STEP {"tool": "<name>", "args": {...}}`. The stand-in answers the prompt's first
model request with the first step as a tool call, the request that carries that call's result with the second
step, and so on; after the last step it answers `done`. Any request without steps (a title, a summary) also gets
`done`. Every request is kept (`requests`): the tools the CLI offered the model, and the tool results it sent back.

A prompt with a line `FAIL {"status": 402, "body": {...}}` is refused instead: every model request that carries it
gets that HTTP status and body, the way an account's API answers when a quota or a rate limit is reached (TR-1885).
`usage` is what every reply says it used, for a test to set and see what the CLI makes of it.
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEP = re.compile(r"^STEP (\{.*\})\s*$", re.M)
FAIL = re.compile(r"^FAIL (\{.*\})\s*$", re.M)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


class StandIn:
    USAGE = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}

    def __init__(self):
        self.requests: list = []      # every chat request body, as sent
        self.usage = dict(self.USAGE)   # what every reply says it used; a test sets it to see what the CLI makes of it
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_a):
                pass

            def _send(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip("/").endswith("/models"):
                    body = json.dumps({"object": "list", "data": [{"id": "standin", "object": "model"}]}).encode()
                    return self._send(200, body, "application/json")
                self._send(404, b"{}", "application/json")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    doc = json.loads(raw or b"{}")
                except ValueError:
                    doc = {}
                with outer.lock:
                    outer.requests.append(doc)
                refused = outer.refusal(doc)
                if refused:
                    return self._send(int(refused.get("status") or 500),
                                      json.dumps(refused.get("body") or {}).encode(), "application/json")
                msg = outer.answer(doc)
                if doc.get("stream"):
                    self._send(200, outer.sse(msg), "text/event-stream")
                else:
                    body = {"id": f"chatcmpl-{int(time.time() * 1000)}", "object": "chat.completion",
                            "created": int(time.time()), "model": doc.get("model", "standin"),
                            "choices": [{"index": 0, "message": msg,
                                         "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                            "usage": outer.usage}
                    self._send(200, json.dumps(body).encode(), "application/json")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # -- the answer --------------------------------------------------------------------------------------------
    @staticmethod
    def refusal(doc: dict) -> dict:
        """{status, body} when the newest prompt of the request asks to be refused, {} when it does not."""
        messages = doc.get("messages") if isinstance(doc.get("messages"), list) else []
        users = [m for m in messages if isinstance(m, dict) and m.get("role") == "user"]
        found = FAIL.search(_text(users[-1].get("content"))) if users else None
        try:
            return json.loads(found.group(1)) if found else {}
        except ValueError:
            return {}

    @staticmethod
    def answer(doc: dict) -> dict:
        messages = doc.get("messages") if isinstance(doc.get("messages"), list) else []
        last_user = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"
                         and STEP.search(_text(m.get("content")))), default=None)
        if last_user is None:
            return {"role": "assistant", "content": "done"}
        steps = [json.loads(s) for s in STEP.findall(_text(messages[last_user].get("content")))]
        done = sum(1 for m in messages[last_user + 1:] if isinstance(m, dict) and m.get("role") == "tool")
        if done >= len(steps):
            return {"role": "assistant", "content": "done"}
        step = steps[done]
        call = f"call_{last_user}_{done}_{abs(hash(json.dumps(step, sort_keys=True))) % 10**8}"
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": call, "type": "function",
            "function": {"name": step["tool"], "arguments": json.dumps(step.get("args") or {})}}]}

    def sse(self, msg: dict) -> bytes:
        base = {"id": f"chatcmpl-{int(time.time() * 1000)}", "object": "chat.completion.chunk",
                "created": int(time.time()), "model": "standin"}
        chunks = []
        if msg.get("tool_calls"):
            calls = [dict(c, index=i) for i, c in enumerate(msg["tool_calls"])]
            chunks.append({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": calls},
                                                "finish_reason": None}]})
            finish = "tool_calls"
        else:
            chunks.append({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": msg["content"]},
                                                "finish_reason": None}]})
            finish = "stop"
        chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                       "usage": self.usage})
        return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()

    # -- what a probe reads back -------------------------------------------------------------------------------
    def offered_tools(self) -> list:
        """The tool names the CLI offered the model in its newest request that had any."""
        for doc in reversed(self.requests):
            tools = doc.get("tools")
            if isinstance(tools, list) and tools:
                return sorted(t.get("function", {}).get("name", "") for t in tools if isinstance(t, dict))
        return []

    def tool_results(self) -> list:
        """(call id, text) of every tool result the CLI sent back, newest request first deduplicated."""
        seen, out = set(), []
        for doc in self.requests:
            for m in doc.get("messages") or []:
                if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") not in seen:
                    seen.add(m.get("tool_call_id"))
                    out.append((m.get("tool_call_id"), _text(m.get("content"))))
        return out


def step(tool: str, **args) -> str:
    return "STEP " + json.dumps({"tool": tool, "args": args})
