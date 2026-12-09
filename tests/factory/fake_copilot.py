#!/usr/bin/env python3
"""A stand-in for the GitHub Copilot CLI, for the crew's tests of a Copilot station (TR-1882).

    fake_copilot.py --version
    fake_copilot.py --headless --port <p> [other arguments, ignored]

It is the server a station's controller talks to through tests/factory/fake_copilot_sdk.py (JSON lines over
loopback TCP; the wire is this pair's own, not Copilot's). What it keeps of the real server is what TR-1880
measured on Copilot CLI 1.0.119 and the crew relies on:

  * a connection is refused without the token the server was started with (COPILOT_CONNECTION_TOKEN);
  * a session has the id its controller chose, is kept on disk (COPILOT_HOME/session-state/<id>/events.jsonl)
    and can be joined again under that id, by this server or by a new one on the same COPILOT_HOME;
  * a session ends when its last controller disconnects: the running command is killed, its call is recorded
    as interrupted, the rest of the turn does not run, and the history ends with session.shutdown;
  * before a tool call runs, the file hooks of the session's hook folders are run (event PreToolUse, Claude
    Code's payload; exit 2 or a JSON deny refuses; a hook that times out or prints no JSON lets the call run)
    and then every attached controller that registered a callback is asked; one deny refuses the call;
  * a refused call ends as tool.execution_complete with success false and error.code "denied"; a command that
    ran carries its exit code; a user message carries the id it was sent with (clientTurnId);
  * abort ends the turn and kills the running command; the session goes idle;
  * permissions (TR-1884, run on 1.0.119). A session whose options say `permissions.mode: manual` asks before
    every tool call, after the hooks: a shell command (`kind: shell`, with `readOnly: true` only when every
    part of it only reads and nothing is redirected into a file), a file write (`write`), a file read (`read`),
    an MCP tool (`mcp`). The request has an id, is in the history as `permission.requested`, and is asked of
    the attached controllers that registered a handler; with none, it is refused. The answer may take as long
    as it takes. A yes runs the call, a no ends it as denied with the words given, and the turn goes on;
  * a request that waits when the last controller leaves stays with the session: nothing runs, the history has
    no end for the call, and a controller that joins later is not asked. It is listed (`pending`) and answered
    by id (`settle`), which runs or refuses the call and carries on with the rest of the turn it was part of;
  * `ask_user` asks the controllers that registered a question handler and gives the tool the words they answer;
  * what TR-1885 reads (run on 1.0.119). Every event has an id of its own and a time, the same in the history as
    when it was told. A command that ran ends with `success` true whatever it returned, its exit code in
    `shellExecution.exitCode`, what it printed in `result.content` and the folder in `result.contents`. Every
    model reply is told once as `assistant.usage` (tokens, and the account's quota snapshots when it has any)
    and kept in no history. A model that refuses the prompt ends the turn with `session.error` (kept) and the
    session goes idle: 402 at once (`errorType` "query"), 429 as "rate_limit". `account.getQuota` answers
    with the quota snapshots, or fails when nobody is signed in.

The "model" does what the prompt says: every line `STEP {"tool": "bash", "args": {"command": "..."}}` is one tool
call, in order (the form of the TR-1880 probe's stand-in model). A prompt with no such line is a turn with no call.
`bash` runs its command; `create` writes `file_text` to `path`; a tool of one of the session's MCP servers
(`<server>-<tool>`) is called at the server's address with the session's headers (TR-1886); any other tool does
nothing and succeeds.

  * MCP servers (TR-1886, run on 1.0.119). A session's server is `pending` until its first use, which connects
    to it (the server's first request). A connection that fails leaves the server `failed`, told once as
    `session.mcp_server_status_changed` (kept in no history), and it stays failed, every call failing with no
    request made, also once the server answers again: until a reload (`mcp_reload`), which connects anew.
    `mcp_list` says each server's status. A call to a connected server that gets no answer fails as that call,
    and the next one is tried as any other. A prompt
with a line `FAIL {"status": 402, "body": {"error": {...}}}` is one the model refuses (tests/factory/copilot_standin.py
takes the same line).

For the tests: SIGUSR1 closes every connection and leaves the server running (a controller's connection that
is lost while both processes live).

Environment: FAKE_COPILOT_MCP_LIST names a file; while it is there `mcp_list` fails with its text (a Copilot
that does not say how its MCP servers are). FAKE_COPILOT_VERSION is the version `--version` prints (1.0.119 when unset). FAKE_COPILOT_QUOTA names
a file with what `account.getQuota` answers ({"quotaSnapshots": {...}}), read at every call, so a test changes the
account's quota under a running server; unset, or no such file, nobody is signed in. FAKE_COPILOT_USAGE is JSON
with the tokens every model reply reports (inputTokens, outputTokens, cacheReadTokens, ...). FAKE_COPILOT_MODELS
lists the models the account has, with commas: a session asked for another is not made, in the words the SDK
has for a signed-in account's Copilot 1.0.122 ("... session construction failed: Model "x" is not available.").
Unset, every model is given but Claude Code's short names (opus, sonnet, haiku, also `opus[1m]`), which are no
model of Copilot's. FAKE_COPILOT_ACCOUNT names a file with the sign-in the server reports (TR-1883), read at
every call: {"auth": what `auth.getStatus` answers, "models": what `models.list` lists, or "models_error": why
it does not}. With "about_error" the server does not say at all (the read fails with that text). Unset, or no
such file, the stand-in's own account is signed in (ACCOUNT below), so a test that asks nothing of the sign-in
has one. FAKE_COPILOT_PENDING
names a file; while it is there the list of waiting permission requests (`pending`) fails with its text, and a
text that starts with "timeout" is a call that got no answer (the SDK stand-in raises TimeoutError for it): a
server that cannot say what waits, which is not one where nothing waits. Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid

LOCK = threading.RLock()
SESSIONS: dict = {}
CONNS: set = set()


# What the stand-in takes for a part of a command that only reads, as Copilot marks `ls`, `cat` or `git status`.
READS = ("ls", "cat", "head", "pwd", "true", "git status", "git log", "git diff")


def model_given(model: str) -> bool:
    """Does the account have `model`? See FAKE_COPILOT_MODELS in the module's note."""
    listed = os.environ.get("FAKE_COPILOT_MODELS")
    if listed is not None:
        return model in [m.strip() for m in listed.split(",")]
    return not re.match(r"^(opus|sonnet|haiku)(\[[^\]]*\])?$", model, re.IGNORECASE)


def quota() -> dict:
    """What `account.getQuota` answers now: the file FAKE_COPILOT_QUOTA names, {} when nobody is signed in."""
    try:
        with open(os.environ.get("FAKE_COPILOT_QUOTA") or "", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) and isinstance(doc.get("quotaSnapshots"), dict) else {}


# The account a server reports when the test names none: signed in, with two models, one of them off by policy.
ACCOUNT = {"auth": {"isAuthenticated": True, "authType": "user", "host": "https://github.com", "login": "fake-octo",
                    "statusMessage": "Logged in as fake-octo"},
           "models": [{"id": "fake", "name": "Fake", "policy": {"state": "enabled"}},
                      {"id": "fake-large", "name": "Fake Large", "policy": {"state": "disabled"}}]}
SIGNED_OUT = "Not authenticated. Please authenticate first."


def account() -> dict:
    """The sign-in the server reports now: the file FAKE_COPILOT_ACCOUNT names, ACCOUNT without one."""
    try:
        with open(os.environ.get("FAKE_COPILOT_ACCOUNT") or "", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return ACCOUNT
    return doc if isinstance(doc, dict) else ACCOUNT


def home() -> str:
    return os.path.join(os.environ.get("COPILOT_HOME") or os.path.join(os.environ.get("HOME", "."), ".copilot"),
                        "session-state")


class Session:
    def __init__(self, sid: str):
        self.id = sid
        self.dir = os.path.join(home(), sid)
        self.opts: dict = {}
        self.controllers: list = []     # the connections attached now
        self.turn = None                # the thread of the running turn
        self.child = None               # the running command
        self.cut = ""                   # why the running turn is being ended: "abort", "shutdown"
        self.settled: dict = {}         # request id -> [verdict, why], given by id while its turn still runs
        self.mcp: dict = {}             # MCP server -> {"status", "error"}: pending until its first use

    def events(self) -> list:
        try:
            with open(os.path.join(self.dir, "events.jsonl"), encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def emit(self, kind: str, data: dict | None = None, keep: bool = True) -> None:
        """Tell an event to the attached controllers and, unless `keep` is False (an event Copilot tells once
        and keeps in no history), write it to the session's history."""
        now = time.time()
        event = {"type": kind, "data": data or {}, "at": round(now, 3), "id": str(uuid.uuid4()),
                 "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1000):03d}Z"}
        with LOCK:
            if keep:
                os.makedirs(self.dir, exist_ok=True)
                with open(os.path.join(self.dir, "events.jsonl"), "a", encoding="utf-8") as f:
                    f.write(json.dumps(event) + "\n")
            for c in list(self.controllers):
                c.push({"event": event})

    def _reply(self) -> None:
        """One model reply: its usage, told once and kept in no history."""
        try:
            usage = json.loads(os.environ.get("FAKE_COPILOT_USAGE") or "{}")
        except ValueError:
            usage = {}
        usage = usage if isinstance(usage, dict) and usage else {"inputTokens": 10, "outputTokens": 2, "cacheReadTokens": 4,
                                                                  "cacheWriteTokens": 0}
        call = "chatcmpl-" + uuid.uuid4().hex[:12]
        self.emit("assistant.usage", {"model": str(self.opts.get("model") or "fake"), "apiCallId": call,
                                      "accounting": {"usageId": call}, "cost": 1.0, **usage,
                                      "quotaSnapshots": quota().get("quotaSnapshots") or {}}, keep=False)

    # -- the guard's two locks ---------------------------------------------------------------------------
    def _file_hooks(self, tool: str, args: dict, call: str, cwd: str) -> str:
        """The reason a file hook refuses the call, "" when none does."""
        for folder in (self.opts.get("hooks") or {}).get("directories") or []:
            try:
                names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
            except OSError:
                continue
            for name in names:
                try:
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        table = (json.load(f).get("hooks") or {}).get("PreToolUse") or []
                except (OSError, ValueError):
                    continue
                payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash" if tool == "bash" else tool,
                                      "tool_input": args, "cwd": cwd, "tool_use_id": call, "session_id": self.id})
                for hook in table:
                    try:
                        done = subprocess.run(["bash", "-c", hook.get("bash") or "true"], input=payload, text=True,
                                              capture_output=True, timeout=hook.get("timeoutSec") or 30, cwd=cwd or None)
                    except subprocess.TimeoutExpired:
                        continue   # a hook that times out lets the call run
                    if done.returncode != 0:
                        return (done.stderr or "the hook refused the call").strip()[:500]
                    try:
                        out = json.loads(done.stdout).get("hookSpecificOutput") or {}
                    except (ValueError, AttributeError):
                        continue   # output that is not JSON lets the call run
                    if out.get("permissionDecision") == "deny":
                        return str(out.get("permissionDecisionReason") or "denied")
        return ""

    def _callbacks(self, tool: str, args: dict, call: str, cwd: str) -> str:
        for c in list(self.controllers):
            if "pre_tool_use" not in c.callbacks:
                continue
            answer = c.ask("pre_tool_use", {"toolName": tool, "toolArgs": args, "toolCallId": call,
                                            "workingDirectory": cwd})
            if isinstance(answer, dict) and answer.get("permissionDecision") == "deny":
                return str(answer.get("permissionDecisionReason") or "denied")
        return ""

    # -- permissions --------------------------------------------------------------------------------------
    def _manual(self) -> bool:
        return (self.opts.get("permissions") or {}).get("mode") == "manual"

    def _pending_file(self) -> str:
        return os.path.join(self.dir, "pending.json")

    def pending(self):
        try:
            with open(self._pending_file(), encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    def _request(self, tool: str, args: dict, call: str) -> dict:
        """The permission request of one call, as Copilot's wire has it."""
        if tool == "bash":
            cmd = str(args.get("command") or "")
            parts = [p.strip() for p in re.split(r"&&|\|\||[;|]", cmd.split(">")[0]) if p.strip()]
            reads = [any(p == r or p.startswith(r + " ") for r in READS) for p in parts]
            req = {"kind": "shell", "fullCommandText": cmd, "intention": "Running command", "toolCallId": call,
                   "commands": [{"identifier": p.split()[0], "readOnly": r} for p, r in zip(parts, reads)],
                   "hasWriteFileRedirection": ">" in cmd, "possiblePaths": [], "possibleUrls": []}
            if parts and all(reads) and ">" not in cmd:
                req["readOnly"] = True
            return req
        if tool in ("create", "edit"):
            return {"kind": "write", "fileName": str(args.get("path") or ""), "intention": "Create file",
                    "diff": "+" + str(args.get("file_text") or ""), "toolCallId": call}
        if tool == "view":
            return {"kind": "read", "path": str(args.get("path") or ""), "toolCallId": call,
                    "intention": f"Read file: {args.get('path') or ''}"}
        for server in sorted((self.opts.get("mcp") or {}).get("servers") or {}, key=len, reverse=True):
            if tool.startswith(server + "-"):
                return {"kind": "mcp", "serverName": server, "toolName": tool[len(server) + 1:], "toolTitle": tool,
                        "readOnly": False, "args": args, "toolCallId": call}
        return {"kind": "custom-tool", "toolName": tool, "toolDescription": "", "args": args, "toolCallId": call}

    def _mcp(self, tool: str):
        """(the server's name, the tool's own name, the server's settings) for a tool of one of the session's
        MCP servers, which Copilot names `<server>-<tool>`; None for any other tool."""
        servers = (self.opts.get("mcp") or {}).get("servers") or {}
        for server in sorted(servers, key=len, reverse=True):
            if tool.startswith(server + "-") and isinstance(servers[server], dict):
                return server, tool[len(server) + 1:], servers[server]
        return None

    def _start(self, call: str, tool: str, args: dict) -> None:
        """A call's start, as Copilot tells it: an MCP tool's with its server and its own name."""
        found = self._mcp(tool)
        more = {"mcpServerName": found[0], "mcpToolName": found[1]} if found else {}
        self.emit("tool.execution_start", {"toolCallId": call, "toolName": tool, "arguments": args, **more})

    @staticmethod
    def _mcp_post(cfg: dict, method: str, params: dict) -> tuple:
        """One request to an MCP server's address with the session's headers: (the answer, "") or ({}, why not)."""
        import urllib.error
        import urllib.request
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   **{str(k): str(v) for k, v in (cfg.get("headers") or {}).items()}}
        try:
            req = urllib.request.Request(str(cfg.get("url") or ""), data=body, headers=headers, method="POST")
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
                doc = json.loads(r.read().decode("utf-8", errors="replace") or "{}")
        except urllib.error.HTTPError as e:
            return {}, f"Client error: HTTP {e.code} {e.reason}: {e.read().decode('utf-8', errors='replace')[:200]}"
        except (OSError, ValueError) as e:
            return {}, f"{type(e).__name__}: {e}"
        return (doc if isinstance(doc, dict) else {}), ""

    def mcp_servers(self) -> dict:
        """The session's MCP servers and what became of each connection, for `mcp_list`."""
        servers = (self.opts.get("mcp") or {}).get("servers") or {}
        with LOCK:
            for gone in [n for n in self.mcp if n not in servers]:
                del self.mcp[gone]
            for name in servers:
                self.mcp.setdefault(name, {"status": "pending", "error": ""})
            return {n: dict(v) for n, v in self.mcp.items()}

    def mcp_connect(self, server: str, cfg: dict) -> dict:
        """Connect to one MCP server, as Copilot does at its first use and at a reload (run on 1.0.119): the
        server's first request. One that fails leaves the server failed, and it stays failed, also once the
        server answers again, until a reload."""
        _doc, why = self._mcp_post(cfg, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                       "clientInfo": {"name": "fake-copilot", "version": "0"}})
        now = {"status": "connected", "error": ""} if not why else {
            "status": "failed", "error": f"failed to initialize MCP client: transport failure during send initialize request: {why}"}
        with LOCK:
            self.mcp[server] = now
        self.emit("session.mcp_server_status_changed", {"serverName": server, **{k: v for k, v in now.items() if v}}, keep=False)
        return now

    def mcp_reload(self) -> None:
        for name, cfg in ((self.opts.get("mcp") or {}).get("servers") or {}).items():
            if isinstance(cfg, dict) and cfg.get("url"):
                self.mcp_connect(name, cfg)

    def _mcp_call(self, call: str, server: str, name: str, cfg: dict, args: dict) -> None:
        """Make an MCP tool's call as Copilot does (run on 1.0.119): the server is connected to at its first
        use; a call is one request of its own to the server's address, with the headers the session was created
        with. Its text is the tool's result, a JSON text written again without spaces. A server whose
        connection failed fails every call, with no request made; a connected one that does not answer, or
        answers with an error status, is that call's failure only. Either way the turn goes on."""
        now = self.mcp_servers().get(server) or {}
        if now.get("status") == "pending":
            now = self.mcp_connect(server, cfg)
        if now.get("status") != "connected":
            self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": {
                "code": "failure", "message": f"MCP server '{server}': {now.get('error') or now.get('status')}"}})
            return
        doc, why = self._mcp_post(cfg, "tools/call", {"name": name, "arguments": args})
        if why:
            self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": {
                "code": "failure", "message": f"MCP server '{server}': MCP request failed: Transport send error: {why}"}})
            return
        result = doc.get("result") if isinstance(doc.get("result"), dict) else {}
        text = "".join(str(c.get("text") or "") for c in result.get("content") or [] if isinstance(c, dict))
        try:
            text = json.dumps(json.loads(text), separators=(",", ":"), ensure_ascii=False)
        except ValueError:
            pass
        self.emit("tool.execution_complete", {"toolCallId": call, "success": not result.get("isError"),
                                              "result": {"content": text}})

    @staticmethod
    def _listed(req: dict) -> dict:
        """A request as the list of waiting ones gives it: a shell command in the form a prompt shows."""
        if req.get("kind") != "shell":
            return req
        return {"kind": "commands", "fullCommandText": req["fullCommandText"], "intention": req["intention"],
                "commandIdentifiers": [c["identifier"] for c in req["commands"]], "toolCallId": req["toolCallId"],
                "canOfferSessionApproval": True}

    def _permit(self, req: dict, steps: list, index: int) -> tuple:
        """Ask for one call: ("approve" | "reject", the words) once answered, ("left", "") when the turn was
        ended first. A request that waits when the last controller leaves is kept for whoever joins next."""
        rid = str(uuid.uuid4())
        self.emit("permission.requested", {"requestId": rid, "permissionRequest": req})
        os.makedirs(self.dir, exist_ok=True)
        with open(self._pending_file(), "w", encoding="utf-8") as f:
            json.dump({"requestId": rid, "request": self._listed(req), "steps": steps, "index": index}, f)
        gone = lambda: bool(self.cut) or rid in self.settled   # noqa: E731
        askers = [c for c in list(self.controllers) if "permission" in c.callbacks]
        verdict = None if askers else ["reject", "No one is available to approve this request."]
        for c in askers:   # one that abstains leaves it to the next
            got = c.ask("permission", {**req, "id": rid}, wait=None, until=gone)
            if isinstance(got, list) and got and got[0] in ("approve", "reject"):
                verdict = got
                break
            if gone():
                break
        while verdict is None and not gone():
            time.sleep(0.05)
        if verdict is None and rid in self.settled:
            verdict = self.settled.pop(rid)
        if verdict is None:
            if self.cut != "shutdown":   # an abort ends the request with its turn
                self._drop_pending()
            return "left", ""
        self._drop_pending()
        return self._answered(rid, req, verdict)

    def _answered(self, rid: str, req: dict, verdict) -> tuple:
        said, why = str(verdict[0]), str(verdict[1] if len(verdict) > 1 else "")
        result = {"kind": "approved"} if said == "approve" else {"kind": "denied-interactively-by-user", "feedback": why}
        self.emit("permission.completed", {"requestId": rid, "result": result, "toolCallId": req.get("toolCallId")})
        return said, why

    def _drop_pending(self) -> None:
        try:
            os.remove(self._pending_file())
        except OSError:
            pass

    def settle(self, rid: str, verdict: str, why: str) -> None:
        """Answer a waiting request by id: one a running turn still waits on, or one an earlier controller left."""
        kept = self.pending()
        if not kept or kept.get("requestId") != rid:
            raise LookupError(f"no pending permission request {rid}")
        with LOCK:
            if self.turn is not None:   # its turn runs and waits: the answer reaches it there
                self.settled[rid] = [verdict, why]
                return
            self._drop_pending()
            self.turn = threading.Thread(target=self._resume, args=(kept, [verdict, why]), daemon=True)
            self.turn.start()

    def _resume(self, kept: dict, verdict: list) -> None:
        """Carry on with the turn a kept request was part of, now that it is answered."""
        steps, index = kept.get("steps") or [], int(kept.get("index") or 0)
        req = kept.get("request") or {}
        decided = self._answered(kept["requestId"], req, verdict)
        self._steps(steps, index, decided, str(req.get("toolCallId") or ""))
        self._finish(len(steps))

    def _question(self, args: dict, call: str):
        """`ask_user`: the words a controller answers, None when nobody can be asked or the turn ended first."""
        rid = str(uuid.uuid4())
        asked = {"requestId": rid, "question": str(args.get("question") or ""),
                 "choices": [str(c) for c in args.get("choices") or []], "allowFreeform": True}
        self.emit("user_input.requested", {**asked, "toolCallId": call})
        for c in [c for c in list(self.controllers) if "question" in c.callbacks]:
            got = c.ask("question", asked, wait=None, until=lambda: bool(self.cut))
            if isinstance(got, dict) and isinstance(got.get("answer"), str):
                self.emit("user_input.completed", {"requestId": rid, "answer": got["answer"]})
                return got["answer"]
            if self.cut:
                break
        return None

    # -- a turn ------------------------------------------------------------------------------------------
    def run_turn(self, prompt: str, turn_id: str) -> None:
        self.emit("user.message", {"content": prompt, "clientTurnId": turn_id, "messageId": str(uuid.uuid4())})
        steps = []
        for line in prompt.splitlines():
            if line.startswith("STEP "):
                try:
                    steps.append(json.loads(line[5:]))
                except ValueError:
                    pass
            elif line.startswith("FAIL "):   # the model refuses the prompt: the turn ends with an error
                try:
                    fail = json.loads(line[5:])
                except ValueError:
                    continue
                status = fail.get("status")
                error = (fail.get("body") or {}).get("error") or {}
                self.emit("session.error", {
                    "errorType": "rate_limit" if status == 429 else "query", "statusCode": status,
                    "message": f"{status} {error.get('message') or ''}".strip(),
                    "providerErrorCode": error.get("code"), "providerErrorType": error.get("type"), "turnId": "0"})
                with LOCK:
                    self.turn, self.cut = None, ""
                self.emit("session.idle", {})
                return
        self._steps(steps)
        self._finish(len(steps))

    def _steps(self, steps: list, first: int = 0, decided=None, decided_call: str = "") -> None:
        """Run `steps` from `first` on. `decided` is the answer already given to the permission request of
        step `first` (a kept request, answered by id): that call is not asked about again."""
        cwd = str(self.opts.get("working_directory") or os.getcwd())
        interrupted = {"code": "interrupted", "message": "interrupted"}
        for index in range(first, len(steps)):
            step = steps[index]
            if self.cut:
                break
            tool, args = str(step.get("tool") or ""), step.get("args") if isinstance(step.get("args"), dict) else {}
            if decided is None:
                self._reply()   # the model's reply that asks for this call
            if decided is not None:
                call, (said, why), decided = decided_call, decided, None
                if said == "approve":   # as Copilot does: the call's start is said again once it is let through
                    self._start(call, tool, args)
            else:
                call = "call_" + uuid.uuid4().hex[:12]
                self._start(call, tool, args)
                why = self._file_hooks(tool, args, call, cwd) or self._callbacks(tool, args, call, cwd)
                if self.cut:
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": interrupted})
                    break
                if why:
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": False,
                                                          "error": {"code": "denied", "message": why}})
                    continue
                said = "approve"
                if tool == "ask_user":
                    answer = self._question(args, call)
                    if self.cut:
                        if self.cut != "shutdown":
                            self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": interrupted})
                        break
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": answer is not None,
                                                          "result": {"content": answer or "nobody can be asked"}})
                    continue
                if self._manual():
                    said, why = self._permit(self._request(tool, args, call), steps, index)
                if said == "left":
                    if self.cut != "shutdown":   # the last controller left: the call has no end in the history
                        self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": interrupted})
                    break
            if said != "approve":
                self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": {
                    "code": "denied", "message": f"The user rejected this tool call. User feedback: {why}"}})
                continue
            if tool == "create":
                try:
                    with open(str(args.get("path") or ""), "w", encoding="utf-8") as f:
                        f.write(str(args.get("file_text") or ""))
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": True})
                except OSError as e:
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": False,
                                                          "error": {"code": "failed", "message": str(e)}})
                continue
            if tool != "bash":
                found = self._mcp(tool)
                if found and found[2].get("url"):
                    self._mcp_call(call, found[0], found[1], found[2], args)
                else:
                    self.emit("tool.execution_complete", {"toolCallId": call, "success": True})
                continue
            env = {k: v for k, v in os.environ.items() if k != "COPILOT_CONNECTION_TOKEN"}   # --secret-env-vars
            env["COPILOT_AGENT_SESSION_ID"] = self.id
            with LOCK:
                self.child = subprocess.Popen(["bash", "-c", str(args.get("command") or "true")], cwd=cwd, env=env,
                                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                              stderr=subprocess.STDOUT, start_new_session=True)
            printed = self.child.stdout.read().decode("utf-8", errors="replace")   # until it ends, or is killed
            code = self.child.wait()
            with LOCK:
                self.child = None
            if self.cut:
                self.emit("tool.execution_complete", {"toolCallId": call, "success": False, "error": interrupted})
                break
            # as Copilot does: a command that ran is a success whatever it returned; its exit code says the rest
            text = f"{printed}{'' if printed.endswith(chr(10)) or not printed else chr(10)}<shellId: 0 completed with exit code {code}>"
            self.emit("tool.execution_complete", {
                "toolCallId": call, "success": True, "shellExecution": {"exitCode": code},
                "result": {"content": text, "contents": [{"type": "shell_exit", "shellId": "0", "exitCode": code,
                                                          "cwd": cwd, "outputPreview": printed[:2000]}]}})

    def _finish(self, steps: int) -> None:
        cut = self.cut
        with LOCK:
            self.turn, self.cut = None, ""
        if cut == "shutdown":
            self.emit("session.shutdown", {"shutdownType": "routine"})
            return
        if cut == "abort":
            self.emit("abort", {"reason": "user initiated"})
        else:
            self._reply()
            self.emit("assistant.message", {"content": f"did {steps} step(s)", "messageId": str(uuid.uuid4())})
        self.emit("session.idle", {"aborted": cut == "abort"})

    def end_turn(self, why: str) -> None:
        """End the running turn: kill its command (its whole process group) and let the turn's thread finish."""
        with LOCK:
            turn, child = self.turn, self.child
            if turn is None:
                return
            self.cut = why
            if child is not None:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except OSError:
                    pass
        turn.join(15)

    def left(self, conn) -> None:
        """A controller left. The last one out ends the session."""
        with LOCK:
            if conn in self.controllers:
                self.controllers.remove(conn)
            last = not self.controllers
        if not last:
            return
        if self.turn is not None:
            self.end_turn("shutdown")
        else:
            self.emit("session.shutdown", {"shutdownType": "routine"})


class Conn(socketserver.StreamRequestHandler):
    def setup(self):
        super().setup()
        self.out = threading.Lock()
        self.session = None
        self.callbacks: list = []
        self.waiting: dict = {}
        self.authed = False
        with LOCK:
            CONNS.add(self)

    def push(self, doc: dict) -> None:
        try:
            with self.out:
                self.wfile.write((json.dumps(doc) + "\n").encode("utf-8"))
                self.wfile.flush()
        except OSError:
            pass

    def ask(self, kind: str, inp: dict, wait: float | None = 20, until=None):
        """Ask this controller and give its answer; None when it gave none within `wait` seconds (None: however
        long it takes), when its connection closed, or once `until()` says the question no longer stands."""
        key = uuid.uuid4().hex
        got = threading.Event()
        self.waiting[key] = [got, None]
        self.push({"ask": key, "kind": kind, "input": inp})
        end = None if wait is None else time.monotonic() + wait
        while not got.wait(0.05):
            if (until is not None and until()) or (end is not None and time.monotonic() >= end):
                break
        return self.waiting.pop(key)[1]

    def handle(self):
        try:
            for raw in self.rfile:
                try:
                    doc = json.loads(raw)
                except ValueError:
                    continue
                if "answer" in doc:
                    slot = self.waiting.get(doc["answer"])
                    if slot:
                        slot[1] = doc.get("result")
                        slot[0].set()
                    continue
                try:
                    result = self.op(doc)
                    self.push({"id": doc.get("id"), "ok": True, "result": result})
                except Exception as e:  # noqa: BLE001 - said to the client
                    self.push({"id": doc.get("id"), "ok": False, "error": str(e)})
        except OSError:
            pass
        finally:
            with LOCK:
                CONNS.discard(self)
            for slot in list(self.waiting.values()):
                slot[0].set()
            if self.session is not None:
                self.session.left(self)

    def op(self, doc: dict):
        op = doc.get("op")
        if op == "hello":
            if doc.get("token") != os.environ.get("COPILOT_CONNECTION_TOKEN", ""):
                raise PermissionError("the connection token is wrong or missing")
            self.authed = True
            return {"version": version()}
        if not self.authed:
            raise PermissionError("say hello with the connection token first")
        if op == "ping":
            return {}
        if op == "quota":
            found = quota()
            if not found:
                raise PermissionError("Request account.getQuota failed with message: Not authenticated. "
                                      "Please authenticate first.")
            return found
        if op == "about":
            if account().get("about_error"):   # a server that does not say: a timeout, as the SDK raises it
                raise TimeoutError(str(account()["about_error"]))
            return {"status": {"version": version(), "protocolVersion": 4},
                    "auth": account().get("auth") or {"isAuthenticated": False, "statusMessage": "Not authenticated"}}
        if op == "models":
            acct = account()
            if not (acct.get("auth") or {}).get("isAuthenticated") or acct.get("models_error"):
                raise PermissionError(f"Request models.list failed with message: {acct.get('models_error') or SIGNED_OUT}")
            return {"models": acct.get("models") or []}
        if op == "sessions":
            try:
                return sorted(os.listdir(home()))
            except OSError:
                return []
        if op in ("create", "resume"):
            model = str((doc.get("opts") or {}).get("model") or "")
            if model and not model_given(model):
                raise ValueError(f'JSON-RPC Error -32603: Request session.{op} failed with message: session '
                                 f'construction failed: Model "{model}" is not available.')
            sid = str(doc.get("session_id") or uuid.uuid4())
            with LOCK:
                known = os.path.isdir(os.path.join(home(), sid))
                if op == "resume" and not known:
                    raise LookupError(f"no session {sid}")
                if op == "create" and known:
                    raise FileExistsError(f"session {sid} exists")
                s = SESSIONS.setdefault(sid, Session(sid))
                s.opts = doc.get("opts") or {}
                s.mcp = {}   # the session's servers are given anew: each is connected to at its first use
                self.callbacks = list(doc.get("callbacks") or [])
                self.session = s
            s.emit("session.start" if op == "create" else "session.resume", {"sessionId": sid})
            with LOCK:
                s.controllers.append(self)
            return {"session_id": sid}
        s = self.session
        if s is None:
            raise LookupError("no session on this connection")
        if op == "send":
            with LOCK:
                if s.turn is not None:
                    raise RuntimeError("a turn is running")
                s.turn = threading.Thread(target=s.run_turn, args=(str(doc.get("prompt") or ""),
                                                                   str(doc.get("turn_id") or "")), daemon=True)
                s.turn.start()
            return {}
        if op == "abort":
            s.end_turn("abort")
            return {}
        if op == "events":
            return s.events()
        if op == "pending":
            fails = os.environ.get("FAKE_COPILOT_PENDING") or ""
            if fails and os.path.exists(fails):   # the server cannot say what waits (see the module's note)
                with open(fails, encoding="utf-8") as f:
                    raise RuntimeError(f.read().strip() or "pending_requests failed")
            kept = s.pending()
            return [{"requestId": kept["requestId"], "request": kept.get("request") or {}}] if kept else []
        if op == "settle":
            s.settle(str(doc.get("request_id") or ""), str(doc.get("verdict") or ""), str(doc.get("why") or ""))
            return {"success": True}
        if op == "model":   # the one it was created with, else the one this "Copilot" gives a session that names none
            return {"modelId": str(s.opts.get("model") or "fake")}
        if op == "mcp_list":
            try:   # the file FAKE_COPILOT_MCP_LIST names, while it is there: Copilot does not say (its text is why)
                with open(os.environ.get("FAKE_COPILOT_MCP_LIST") or "", encoding="utf-8") as f:
                    raise RuntimeError(f.read().strip() or "Request session.mcp.list failed")
            except OSError:
                pass
            return {"servers": [{"name": n, **{k: v for k, v in st.items() if v}} for n, st in s.mcp_servers().items()]}
        if op == "mcp_reload":
            s.mcp_reload()
            return {}
        if op == "disconnect":
            self.session = None
            s.left(self)
            return {}
        raise ValueError(f"unknown op {op!r}")


def drop_connections(*_a) -> None:
    """Close every connection, and keep serving: what a controller sees when only its connection is lost."""
    with LOCK:
        conns = list(CONNS)
    for c in conns:
        try:
            c.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def version() -> str:
    return os.environ.get("FAKE_COPILOT_VERSION") or "1.0.119"


def main(argv: list) -> int:
    if "--version" in argv:
        print(f"GitHub Copilot CLI {version()}")
        return 0
    if "--headless" not in argv or "--port" not in argv:
        print("fake copilot: only --version and --headless --port <p>", file=sys.stderr)
        return 2
    port = int(argv[argv.index("--port") + 1])
    server = Server(("127.0.0.1", port), Conn)
    signal.signal(signal.SIGTERM, lambda *_a: threading.Thread(target=server.shutdown, daemon=True).start())
    signal.signal(signal.SIGUSR1, lambda *_a: threading.Thread(target=drop_connections, daemon=True).start())
    print(f"CLI server listening on port {port}", flush=True)
    server.serve_forever()
    for s in list(SESSIONS.values()):   # a clean stop: what runs ends with the server
        s.end_turn("shutdown")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
