"""TR-1880: the life of a Copilot CLI station. Who owns the process, and what survives what.

Two ways to own the CLI are compared, both through the real Python SDK:

  * `sdk`: the SDK spawns the CLI as its own child and talks over stdio (`RuntimeConnection.for_spawned_stdio`).
    The controller is the CLI's parent.
  * `external`: the probe starts `copilot --headless --port <p>` as a process of its own (a new session, as the
    watch would), with a connection token, and a controller connects to it (`RuntimeConnection.for_tcp`).

The controller that is killed is `controller.py`, a process of its own, killed with SIGKILL in the middle of a
command. The station's guard is the file hook of `probe_guard.py` (`copilot_guard.py`), so what it records with
nobody connected is the guard's own evidence. The third way, hosting the runtime inside the controller's process
(`RuntimeConnection.for_inprocess`, the SDK's default), is not tried: it downloads a separate runtime build, and a
runtime that lives inside Tares dies with it.

    python tests/factory/copilot_probe/probe_lifecycle.py [--out DIR] [--only NAME ...]

Needs TARES_PROBE_COPILOT (README.md). No login, no network, nothing spent.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import Checks, Run, StandIn, Station, World, cli_path, read_jsonl, step  # noqa: E402
from probe_guard import NOT_FOR_STATIONS, bash, completes, record, station  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONTROLLER = os.path.join(HERE, "controller.py")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def listening(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


class Server:
    """`copilot --headless --port <p>`, started by the probe in a process session of its own."""

    def __init__(self, st: Station, extra_args: list | None = None):
        self.port = free_port()
        self.token = secrets.token_hex(16)
        env = dict(st.env(), COPILOT_CONNECTION_TOKEN=self.token)
        self.log = open(os.path.join(st.dir, "server.log"), "ab")
        self.proc = subprocess.Popen([cli_path(), "--headless", "--no-auto-update", "--port", str(self.port),
                                      *(extra_args or [])],
                                     cwd=st.world.work, env=env, stdin=subprocess.DEVNULL, stdout=self.log,
                                     stderr=self.log, start_new_session=True)
        for _ in range(200):
            if listening(self.port):
                break
            time.sleep(0.1)

    def connection(self, token: str | None = "same"):
        from copilot import RuntimeConnection
        return RuntimeConnection.for_tcp("127.0.0.1", self.port,
                                         connection_token=self.token if token == "same" else token)

    def stop(self, sig=signal.SIGTERM, wait: float = 20) -> float | None:
        """Signal the server; seconds it took to exit, or None when it had to be killed."""
        if self.proc.poll() is not None:
            return 0.0
        t = time.time()
        self.proc.send_signal(sig)
        try:
            self.proc.wait(wait)
            return round(time.time() - t, 2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            return None
        finally:
            self.log.close()


def session_opts(st: Station) -> dict:
    """The session a station gets, as JSON (no callbacks): the stand-in model, the guard hook, no workflow tools."""
    return {"model": "standin", "working_directory": st.world.work, "github": {"capi": {"enabled": False}},
            "inference": {"default_provider": "byok",
                          "providers": [{"name": "byok", "type": "openai", "base_url": st.model.url}]},
            "hooks": {"directories": [st.hooks]}, "tools": {"excluded_tools": NOT_FOR_STATIONS}}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def procs_matching(text: str) -> list:
    r = subprocess.run(["pgrep", "-f", text], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


async def wait_for(pred, timeout: float, every: float = 0.2) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        await asyncio.sleep(every)
    return bool(pred())


async def run_controller(spec: dict, root: str, until_event: str, until_tool: str | None = None,
                         timeout: float = 60, kill=True) -> tuple:
    """Start controller.py with `spec`, read its lines until an event of this kind (for this tool) arrives, then
    SIGKILL it (or, with kill=False, hand back a function that does). Returns (session id, cli pid or None, lines,
    killer)."""
    path = os.path.join(root, f"spec-{uuid.uuid4().hex[:6]}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(spec, f)
    proc = await asyncio.create_subprocess_exec(sys.executable, CONTROLLER, path, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    sid, pid, lines = None, None, []
    end = time.time() + timeout
    try:
        while time.time() < end:
            raw = await asyncio.wait_for(proc.stdout.readline(), max(0.1, end - time.time()))
            if not raw:
                break
            doc = json.loads(raw)
            lines.append(doc)
            sid = doc.get("session", sid)
            pid = doc.get("cli_pid", pid)
            if doc.get("event") == until_event and (until_tool is None or doc.get("tool") == until_tool):
                break
    finally:
        async def killer():
            try:
                os.killpg(proc.pid, signal.SIGKILL) if spec["runtime"] == "tcp" else proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        if kill:
            await killer()
    return sid, pid, lines, killer


# ---- scenarios ----------------------------------------------------------------------------------------------------

async def identity_and_resume(c: Checks):
    """The controller picks the session id; a later controller resumes it and the conversation goes on."""
    S = "identity_and_resume"
    for mode in ("sdk", "external"):
        w, m = World(), StandIn()
        st = station(w, m)
        server = Server(st) if mode == "external" else None
        sid = str(uuid.uuid4())
        rt = server.connection() if server else None
        async with Run(st, runtime=rt, session_kw={"session_id": sid, "hooks": {"directories": [st.hooks]}}) as r:
            await r.turn(bash("echo first-turn-marker"))
            got = r.session.session_id
            shell_sid = None
            await r.turn(bash('echo "sid=$COPILOT_AGENT_SESSION_ID"'))
            shell_sid = completes(r)[-1][2]
        c.check(S, f"{mode}: the session has the id the controller chose", got == sid, got)
        c.check(S, f"{mode}: the station's shell sees it as COPILOT_AGENT_SESSION_ID", f"sid={sid}" in shell_sid,
                shell_sid)
        state = os.path.join(st.copilot_home, "session-state", sid)
        c.check(S, f"{mode}: its state is kept in the station's COPILOT_HOME (events.jsonl)",
                os.path.isfile(os.path.join(state, "events.jsonl")), os.listdir(st.copilot_home))
        rt = server.connection() if server else None
        before = len(m.requests)
        async with Run(st, runtime=rt, resume=sid, session_kw={"hooks": {"directories": [st.hooks]}}) as r:
            listed = [s.session_id for s in await r.client.list_sessions()]
            await r.turn(bash("echo second-turn"))
        later = json.dumps(m.requests[before:])
        c.check(S, f"{mode}: a new controller lists the session", sid in listed, listed)
        c.check(S, f"{mode}: resumed, the model is handed the first turn's conversation", "first-turn-marker" in later)
        if server:
            server.stop()


async def controller_killed_mid_command(c: Checks):
    """SIGKILL the only controller while a command is running (its process seen alive first). What happens to the
    command, the rest of the turn and the session; and whether a resume runs any of it again."""
    S = "controller_killed"
    for mode, secs in (("sdk", "6.4321"), ("external", "6.4322")):
        w, m = World(), StandIn()
        st = station(w, m, role="reviewer")
        server = Server(st) if mode == "external" else None
        started = os.path.join(w.root, "started")
        marker = os.path.join(w.root, "late-marker")
        sleeper = f"sleep {secs}"
        prompt = "\n".join([bash(f"echo $$ >> {started}; {sleeper} && echo late >> {marker}"), bash("gh pr view 3"),
                            bash("gh pr merge 3 --squash")])
        spec = {"runtime": "tcp" if server else "stdio", "port": server and server.port, "token": server and server.token,
                "cli": cli_path(), "env": st.env(), "cwd": w.work, "session_id": str(uuid.uuid4()),
                "session": session_opts(st), "prompt": prompt}
        sid, pid, _, killer = await run_controller(spec, w.root, "tool.execution_start", "bash", kill=False)
        running = await wait_for(lambda: os.path.exists(started) and bool(procs_matching(sleeper)), 15)
        await killer()
        c.check(S, f"{mode}: the command was running when the controller was killed (its process seen)", running,
                procs_matching(sleeper))
        if mode == "sdk":
            c.check(S, "sdk: the CLI ends with its controller",
                    pid is not None and await wait_for(lambda: not alive(pid), 10), pid)
        else:
            c.check(S, "external: the server keeps running", server.proc.poll() is None)
        c.check(S, f"{mode}: the command is killed: no process of it is left",
                await wait_for(lambda: not procs_matching(sleeper), 10), procs_matching(sleeper))
        await asyncio.sleep(float(secs) + 2)
        c.check(S, f"{mode}: it never finished (no marker)", not os.path.exists(marker))
        c.check(S, f"{mode}: the rest of the turn did not run", not w.side_effects(), w.side_effects())
        rt = server.connection() if server else None
        async with Run(st, runtime=rt, resume=sid,
                       session_kw={"hooks": {"directories": [st.hooks]}, "continue_pending_work": True}) as r:
            events = await r.session.get_events()
            kinds = [getattr(e.type, "value", str(e.type)) for e in events]
            ends = [e.data.to_dict() for e in events if getattr(e.type, "value", "") == "tool.execution_complete"]
            await asyncio.sleep(float(secs) + 2)
            starts_after = len(open(started, encoding="utf-8").read().split())
            replayed = os.path.exists(marker) or bool(w.side_effects())
            await r.turn(bash("echo back-again"))
            back = completes(r)
        c.check(S, f"{mode}: the session ended with its controller (session.shutdown in its history)",
                "session.shutdown" in kinds, [k for k in kinds if "shutdown" in k or "abort" in k])
        c.check(S, f"{mode}: the cut-off call is recorded as interrupted",
                [(d.get("success"), (d.get("error") or {}).get("code")) for d in ends] == [(False, "interrupted")],
                [(d.get("success"), (d.get("error") or {}).get("code")) for d in ends])
        c.check(S, f"{mode}: resumed with continue_pending_work, nothing runs again (started once, no marker, "
                   "no later call)", starts_after == 1 and not replayed, (starts_after, w.side_effects()))
        c.check(S, f"{mode}: the resumed session takes a new turn", bool(back) and back[-1][0] is True, back)
        if server:
            server.stop()


async def second_controller(c: Checks):
    """External server, two controllers on one session: the one that created it is killed mid-command while another
    is attached. Does the session, its turn and its guard live on?"""
    S = "second_controller"
    w, m = World(), StandIn()
    st = station(w, m, role="reviewer")
    server = Server(st)
    marker = os.path.join(w.root, "late-marker")
    sleeper = "sleep 4.4323"
    prompt = "\n".join([bash(f"{sleeper} && echo late >> {marker}"), bash("gh pr view 3"), bash("gh pr merge 3 --squash")])
    spec = {"runtime": "tcp", "port": server.port, "token": server.token, "cli": cli_path(), "env": st.env(),
            "cwd": w.work, "session_id": str(uuid.uuid4()), "session": session_opts(st), "prompt": prompt}
    sid, _, _, killer = await run_controller(spec, w.root, "tool.execution_start", "bash", kill=False)
    async with Run(st, runtime=server.connection(), resume=sid, permissions={"on_request": None},
                   session_kw={"hooks": {"directories": [st.hooks]}}) as r:
        running = await wait_for(lambda: bool(procs_matching(sleeper)), 15)
        await killer()
        c.check(S, "the command was running when the first controller was killed (its process seen)", running)
        ran_on = await wait_for(lambda: "gh pr view 3" in w.side_effects(), 20)
        await wait_for(lambda: len(record(w, st)) >= 3, 10)
        kinds = r.event_types()
    rec = record(w, st)
    c.check(S, "with a second controller attached, the turn goes on after the first is killed", ran_on, kinds[-8:])
    c.check(S, "the command that was running finished", os.path.exists(marker))
    c.check(S, "the guard kept refusing: the merge never ran",
            not any("merge" in x for x in w.side_effects()) and "deny" in [x.get("said") for x in rec], rec)
    server.stop()


async def pending_permission(c: Checks):
    """How a permission request reaches Tares, and what happens to one nobody has answered yet.

    With no handler on the session the SDK answers for the controller: nobody is available, the call is refused.
    A desk is a handler that waits for the person: here, one that answers after a delay, one that is killed while it
    waits (the request must die with the session, never run), and a second controller that answers while the first
    abstains (PermissionNoResult)."""
    S = "pending_permission"
    from copilot import CopilotClient, PermissionNoResult
    from copilot.rpc import PermissionDecisionApproveOnce
    cmd = "gh pr comment 4 --body probe"

    # no handler at all
    w, m = World(), StandIn()
    st = station(w, m)
    async with Run(st, hooks={"directories": [st.hooks]}, permissions={"mode": "manual", "on_request": None}) as r:
        await r.turn(bash(cmd))
        done = completes(r)
    c.check(S, "no handler: the request is refused for the controller (nobody available) and nothing runs",
            bool(done) and done[0][0] is False and not w.side_effects(), done)

    # a desk that answers after 3 s
    w, m = World(), StandIn()
    st = station(w, m)
    asked: list = []

    async def desk(req, _inv):
        asked.append(getattr(req, "full_command_text", ""))
        await asyncio.sleep(3)
        return PermissionDecisionApproveOnce()
    async with Run(st, hooks={"directories": [st.hooks]}, permissions={"mode": "manual", "on_request": desk}) as r:
        await r.turn(bash(cmd))
    c.check(S, "a handler that waits for the person gets the command, and its later yes runs it",
            asked == [cmd] and cmd in w.side_effects(), (asked, w.side_effects()))

    # the controller dies while the request waits
    w, m = World(), StandIn()
    st = station(w, m)
    server = Server(st)
    client = CopilotClient(mode="coding-agent", runtime=server.connection())
    await client.start()
    waiting = asyncio.Event()

    async def never(req, _inv):
        waiting.set()
        await asyncio.sleep(3600)
    session = await client.create_session(**session_opts(st), permissions={"mode": "manual", "on_request": never})
    sid = session.session_id
    await session.send(bash(cmd))
    await asyncio.wait_for(waiting.wait(), 30)
    await client.force_stop()
    await asyncio.sleep(3)
    c.check(S, "the controller is gone while the request waits: nothing ran", not w.side_effects(), w.side_effects())
    async with Run(st, runtime=server.connection(), resume=sid, permissions={"on_request": None},
                   session_kw={"hooks": {"directories": [st.hooks]}, "continue_pending_work": True}) as r:
        pending = (await r.session.rpc.permissions.pending_requests()).to_dict()
        await asyncio.sleep(3)
        before = list(w.side_effects())
        items = pending.get("items") or []
        if items:
            from copilot.rpc import PermissionDecisionRequest
            await r.session.rpc.permissions.handle_pending_permission_request(
                PermissionDecisionRequest(request_id=items[0]["requestId"], result=PermissionDecisionApproveOnce()))
        ran = await wait_for(lambda: cmd in w.side_effects(), 20)
    c.check(S, "resumed with continue_pending_work, the new controller is handed the waiting request",
            [i.get("request", {}).get("fullCommandText") for i in items] == [cmd], pending)
    c.check(S, "it did not run on its own after the resume", not before, before)
    c.check(S, "answered yes by the new controller, it runs", ran, w.side_effects())
    server.stop()

    # two controllers: the worker abstains, the desk answers
    w, m = World(), StandIn()
    st = station(w, m)
    server = Server(st)
    desk_asked: list = []

    def abstain(_req, _inv):
        return PermissionNoResult()

    async def desk2(req, _inv):
        desk_asked.append(getattr(req, "full_command_text", ""))
        return PermissionDecisionApproveOnce()
    async with Run(st, runtime=server.connection(), hooks={"directories": [st.hooks]},
                   permissions={"mode": "manual", "on_request": abstain}) as worker:
        async with Run(st, runtime=server.connection(), resume=worker.session.session_id,
                       session_kw={"hooks": {"directories": [st.hooks]}},
                       permissions={"on_request": desk2}):
            await worker.turn(bash(cmd))
    c.check(S, "two controllers: the one that abstains leaves the request to the other, whose yes runs it",
            desk_asked == [cmd] and cmd in w.side_effects(), (desk_asked, w.side_effects()))
    server.stop()


async def cancel_running_command(c: Checks):
    S = "cancel"
    for mode in ("sdk", "external"):
        w, m = World(), StandIn()
        st = station(w, m)
        server = Server(st) if mode == "external" else None
        marker = os.path.join(w.root, "cancel-marker")
        async with Run(st, runtime=server.connection() if server else None) as r:
            started = asyncio.Event()
            r.session.on(lambda e: started.set() if getattr(e.type, "value", "") == "tool.execution_start" else None)
            await r.session.send(bash(f"sleep 5 && echo late > {marker}"))
            await asyncio.wait_for(started.wait(), 30)
            await asyncio.sleep(0.5)
            t = time.time()
            await r.session.abort()
            idle = await wait_for(lambda: "session.idle" in r.event_types()[-3:], 10)
            took = round(time.time() - t, 2)
            await asyncio.sleep(6)
            kinds = r.event_types()
        c.check(S, f"{mode}: abort ends the turn ({took} s)", idle, kinds[-6:])
        c.check(S, f"{mode}: and the running command with it (it never wrote its marker)", not os.path.exists(marker))
        c.check(S, f"{mode}: no process of it is left", not procs_matching(marker), procs_matching(marker))
        c.note(S, f"{mode}: abort events", [k for k in kinds if "abort" in k])
        if server:
            server.stop()


async def shutdown(c: Checks):
    """A clean stop while the turn has a background command running (`mode: async`), and a detached one. The stop
    comes while both still run."""
    S = "shutdown"
    for mode in ("sdk", "external"):
        w, m = World(), StandIn()
        st = station(w, m)
        server = Server(st) if mode == "external" else None
        bg = os.path.join(w.root, "bg-marker")
        det = os.path.join(w.root, "detached-marker")
        info = os.path.join(w.root, "ps-")
        r = Run(st, runtime=server.connection() if server else None)
        await r.__aenter__()
        returned = asyncio.Event()
        n = []

        def on(e):
            if getattr(e.type, "value", "") == "tool.execution_complete":
                n.append(1)
                if len(n) >= 2:
                    returned.set()
        r.session.on(on)
        await r.session.send("\n".join([
            step("bash", command=f"ps -o pgid= -p $$ > {info}bg; sleep 8 && echo bg > {bg}", description="bg",
                 mode="async"),
            step("bash", command=f"ps -o pgid= -p $$ > {info}det; sleep 8 && echo det > {det}", description="det",
                 mode="async", detach=True)]))
        await asyncio.wait_for(returned.wait(), 30)
        await asyncio.sleep(1.0)
        tasks = (await r.session.rpc.tasks.list()).to_dict().get("tasks") or []
        c.check(S, f"{mode}: the session lists its background shells, with their pids, while they run",
                len([t for t in tasks if t.get("type") == "shell" and t.get("pid") and t.get("status") == "running"]) >= 1,
                [{k: t.get(k) for k in ("id", "status", "executionMode", "attachmentMode", "pid")} for t in tasks])
        pid = r.client._cli_process.pid if mode == "sdk" else server.proc.pid
        cli_pgid = os.getpgid(pid)
        groups = {}
        for kind in ("bg", "det"):
            try:
                with open(info + kind, encoding="utf-8") as f:
                    groups[kind] = int(f.read().split()[0]) == cli_pgid
            except (OSError, ValueError, IndexError):
                groups[kind] = None
        c.note(S, f"{mode}: in the CLI's own process group (background, detached)", groups)
        t = time.time()
        await r.__aexit__(None, None, None)
        if mode == "sdk":
            gone = await wait_for(lambda: not alive(pid), 20)
            took = round(time.time() - t, 2)
        else:
            took = server.stop()
            gone = took is not None
        await asyncio.sleep(10)
        c.check(S, f"{mode}: the CLI exits on a clean stop ({took} s)", gone, took)
        c.check(S, f"{mode}: the background command ends with the stop", not os.path.exists(bg))
        c.note(S, f"{mode}: the detached command outlives the stop (wrote its marker)", os.path.exists(det))


async def external_access(c: Checks):
    S = "external_access"
    w, m = World(), StandIn()
    st = station(w, m)
    server = Server(st)
    from copilot import CopilotClient
    for label, token in (("a wrong token", "nope"), ("no token", None)):
        client = CopilotClient(mode="coding-agent", runtime=server.connection(token=token))
        try:
            await asyncio.wait_for(client.start(), 20)
            await client.create_session(**session_opts(st), permissions={"mode": "allow-all"})
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        finally:
            try:
                await client.force_stop()
            except Exception:  # noqa: BLE001
                pass
        c.check(S, f"a controller with {label} is refused", not ok)
    out = subprocess.run(["lsof", "-nP", "-a", "-p", str(server.proc.pid), "-iTCP", "-sTCP:LISTEN"],
                         capture_output=True, text=True).stdout
    addrs = [line.split()[-2] for line in out.splitlines()[1:] if len(line.split()) >= 2]
    c.check(S, "the server listens on loopback only",
            bool(addrs) and all(a.startswith(("127.0.0.1:", "[::1]:")) for a in addrs), addrs)
    c.check(S, "the token is in no argument list", server.token not in " ".join(server.proc.args))
    async with Run(st, runtime=server.connection(), hooks={"directories": [st.hooks]}) as r:
        await r.turn(bash('printf "len=%s" "$(printenv COPILOT_CONNECTION_TOKEN | wc -c | tr -d " ")"'))
        done = completes(r)
    c.check(S, "the connection token is not readable by the station's own shell", bool(done) and "len=0" in done[0][2],
            done)
    server.stop()
    server = Server(st, extra_args=["--secret-env-vars=COPILOT_CONNECTION_TOKEN"])
    async with Run(st, runtime=server.connection(), hooks={"directories": [st.hooks]}) as r:
        await r.turn(bash('printf "len=%s" "$(printenv COPILOT_CONNECTION_TOKEN | wc -c | tr -d " ")"'))
        done = completes(r)
    c.check(S, "with --secret-env-vars it is not, and the controller still connects", bool(done) and "len=0" in done[0][2],
            done)
    server.stop()


async def asks_evidence_usage(c: Checks):
    """What Tares can read from a station: a question for a person, a command's evidence, usage."""
    S = "asks_evidence_usage"
    w, m = World(), StandIn()
    st = station(w, m, role="reviewer")
    questions = []

    def ask(req, _inv):
        questions.append(dict(req))
        return {"answer": "use main", "wasFreeform": True}
    async with Run(st, hooks={"directories": [st.hooks]}, session_kw={"interaction": {"on_user_input_request": ask}}) as r:
        await r.turn(step("ask_user", question="Which branch should I review?", choices=["main", "dev"]),
                     bash("echo out; sh -c 'exit 7'"), bash("gh pr merge 5 --squash"))
        offered = m.offered_tools()
        done = completes(r)
        starts = r.raw("tool.execution_start")
        ends = r.raw("tool.execution_complete")
        usage = r.raw("assistant.usage")
        try:
            from copilot.rpc import AccountGetQuotaRequest
            quota = await r.client.rpc.account.get_quota(AccountGetQuotaRequest())
            quota = quota.to_dict()
        except Exception as e:  # noqa: BLE001
            quota = f"{type(e).__name__}: {str(e)[:160]}"
        sid = r.session.session_id
    c.check(S, "with a handler, the station has ask_user", "ask_user" in offered, offered)
    c.check(S, "the question reaches the controller, choices included",
            questions and questions[0].get("question") == "Which branch should I review?", questions)
    c.check(S, "the answer goes back to the model as the tool's result", done and "use main" in done[0][2], done[:1])
    exit7 = [e for e in ends if (e.get("shellExecution") or {}).get("exitCode") == 7]
    c.check(S, "a command's real exit code is on its completion event", bool(exit7), ends)
    cwd = [x.get("cwd") for e in exit7 for x in (e.get("result") or {}).get("contents") or [] if isinstance(x, dict)]
    c.check(S, "and the folder it ran in", w.work in cwd, cwd)
    c.check(S, "the command text is on its start event",
            any("exit 7" in str((x.get("arguments") or {}).get("command", "")) for x in starts), starts[:2])
    denied_ids = {e.get("toolCallId") for e in ends if (e.get("error") or {}).get("code") == "denied"}
    c.check(S, "a refused command has a completion marked denied", len(denied_ids) == 1, ends)
    c.note(S, "a refused command also has a start event", bool(denied_ids & {x.get("toolCallId") for x in starts}))
    on_disk = read_jsonl(os.path.join(st.copilot_home, "session-state", sid, "events.jsonl"))
    c.check(S, "the same evidence is in the session's events.jsonl on disk",
            any(d.get("type") == "tool.execution_complete" and ((d.get("data") or {}).get("shellExecution") or {})
                .get("exitCode") == 7 for d in on_disk), len(on_disk))
    c.check(S, "usage: each model call reports its tokens", usage and usage[0].get("inputTokens") is not None,
            usage[:1])
    c.note(S, "usage: what a model call reports", {k: usage[0].get(k) for k in ("model", "inputTokens", "outputTokens",
                                                                                "cost", "byokKind", "copilotUsage")}
           if usage else None)
    c.note(S, "account quota with no sign-in (BYOK, offline)", quota)


SCENARIOS = {f.__name__: f for f in (identity_and_resume, controller_killed_mid_command, second_controller,
                                     pending_permission,
                                     cancel_running_command, shutdown, external_access, asks_evidence_usage)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "results"))
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    c = Checks("lifecycle")
    for name, fn in SCENARIOS.items():
        if args.only and name not in args.only:
            continue
        print(f"== {name}")
        try:
            asyncio.run(fn(c))
        except Exception as e:  # noqa: BLE001
            c.check(name, "the scenario ran to the end", False, f"{type(e).__name__}: {e}")
    path = c.write(args.out)
    print(f"\n{sum(1 for r in c.rows if r.get('ok') is True)} passed, {c.failed()} failed -> {path}")
    return 1 if c.failed() else 0


if __name__ == "__main__":
    sys.exit(main())
