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
  * abort ends the turn and kills the running command; the session goes idle.

The "model" does what the prompt says: every line `STEP {"tool": "bash", "args": {"command": "..."}}` is one tool
call, in order (the form of the TR-1880 probe's stand-in model). A prompt with no such line is a turn with no call.

For the tests: SIGUSR1 closes every connection and leaves the server running (a controller's connection that
is lost while both processes live).

Environment: FAKE_COPILOT_VERSION is the version `--version` prints (1.0.119 when unset). Standard library only.
"""
from __future__ import annotations

import json
import os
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

    def events(self) -> list:
        try:
            with open(os.path.join(self.dir, "events.jsonl"), encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
        except OSError:
            return []

    def emit(self, kind: str, data: dict | None = None) -> None:
        event = {"type": kind, "data": data or {}, "at": round(time.time(), 3)}
        with LOCK:
            os.makedirs(self.dir, exist_ok=True)
            with open(os.path.join(self.dir, "events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")
            for c in list(self.controllers):
                c.push({"event": event})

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

    # -- a turn ------------------------------------------------------------------------------------------
    def run_turn(self, prompt: str, turn_id: str) -> None:
        cwd = str(self.opts.get("working_directory") or os.getcwd())
        self.emit("user.message", {"content": prompt, "clientTurnId": turn_id})
        steps = []
        for line in prompt.splitlines():
            if line.startswith("STEP "):
                try:
                    steps.append(json.loads(line[5:]))
                except ValueError:
                    pass
        for step in steps:
            if self.cut:
                break
            tool, args = str(step.get("tool") or ""), step.get("args") if isinstance(step.get("args"), dict) else {}
            call = "call_" + uuid.uuid4().hex[:12]
            self.emit("tool.execution_start", {"toolCallId": call, "toolName": tool, "arguments": args})
            why = self._file_hooks(tool, args, call, cwd) or self._callbacks(tool, args, call, cwd)
            if self.cut:
                self.emit("tool.execution_complete", {"toolCallId": call, "success": False,
                                                      "error": {"code": "interrupted", "message": "interrupted"}})
                break
            if why:
                self.emit("tool.execution_complete", {"toolCallId": call, "success": False,
                                                      "error": {"code": "denied", "message": why}})
                continue
            if tool != "bash":
                self.emit("tool.execution_complete", {"toolCallId": call, "success": True})
                continue
            env = {k: v for k, v in os.environ.items() if k != "COPILOT_CONNECTION_TOKEN"}   # --secret-env-vars
            env["COPILOT_AGENT_SESSION_ID"] = self.id
            with LOCK:
                self.child = subprocess.Popen(["bash", "-c", str(args.get("command") or "true")], cwd=cwd, env=env,
                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL, start_new_session=True)
            code = self.child.wait()
            with LOCK:
                self.child = None
            if self.cut:
                self.emit("tool.execution_complete", {"toolCallId": call, "success": False,
                                                      "error": {"code": "interrupted", "message": "interrupted"}})
                break
            self.emit("tool.execution_complete", {"toolCallId": call, "success": code == 0,
                                                  "shellExecution": {"exitCode": code}})
        cut = self.cut
        with LOCK:
            self.turn, self.cut = None, ""
        if cut == "shutdown":
            self.emit("session.shutdown", {"shutdownType": "routine"})
            return
        if cut == "abort":
            self.emit("abort", {"reason": "user initiated"})
        else:
            self.emit("assistant.message", {"content": f"did {len(steps)} step(s)"})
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

    def ask(self, kind: str, inp: dict, wait: float = 20):
        key = uuid.uuid4().hex
        got = threading.Event()
        self.waiting[key] = [got, None]
        self.push({"ask": key, "kind": kind, "input": inp})
        got.wait(wait)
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
        if op == "sessions":
            try:
                return sorted(os.listdir(home()))
            except OSError:
                return []
        if op in ("create", "resume"):
            sid = str(doc.get("session_id") or uuid.uuid4())
            with LOCK:
                known = os.path.isdir(os.path.join(home(), sid))
                if op == "resume" and not known:
                    raise LookupError(f"no session {sid}")
                if op == "create" and known:
                    raise FileExistsError(f"session {sid} exists")
                s = SESSIONS.setdefault(sid, Session(sid))
                s.opts = doc.get("opts") or {}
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
