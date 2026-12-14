"""The controller of a GitHub Copilot CLI station (TR-1882): the long-lived process that holds its session.

    python -m tares.crew _copilot-controller <station>       (started by `copilot_station.start_controller`)

A Copilot session ends when its last controller disconnects, so every station has one controller that stays.
It is a process of its own, apart from the watch: stopping or restarting the watch leaves it connected, and
the conversation goes on. What it does, in order:

  1. Takes the station's controller lock (flock on controller.lock) and holds it for life. A second
     controller for the same station does not get it and ends at once (exit 4), before it connects to
     anything. It then writes a new epoch in lease.json: the number of the controller that holds the station.
  2. Connects to the station's server with the connection token, and creates the station's session under the
     id the station recorded, or joins it again under the same id. The guard's callback is registered with the
     session every time, on a create and on every join: a controller that has not registered it is not
     attached. So are the handlers that answer what the station asks (`copilot_asks`, TR-1884): a permission
     request is decided by the guard's rules and by what a station may do without asking, and what is left
     waits for the person's answer on the desk; a question in words waits for it too.
  3. Reads the session's history before it sends anything. From it: the tool calls that were started and never
     reported an end are written down as calls whose outcome is not known, and every delivery the journal has
     as taken or sent is settled: in the history, it was received (done, or interrupted when its turn did not
     end) and is never sent again; not in the history, it never arrived and goes back in line. It then takes
     over the permission requests an earlier controller left waiting in the session: Copilot keeps them and
     does not ask the new controller, so they are listed and answered by id, now or when the person has
     answered. An answer makes the turn they were part of go on; no delivery is sent before that turn ends.
     A session that does not give that list (the call fails or times out) may still hold a request: the
     controller says so, goes on saying what the station was last said to wait on, sends no delivery, and
     asks again every few seconds until the session answers.
  4. Says it is attached (controller.json), with a heartbeat every few seconds. Before each heartbeat it
     looks at both ends: that its server still runs, and that its own connection to it is still open (a
     probe the server answers). A connection that closed has ended the session on the server, and nothing is
     told to this side: only the probe finds it. It then stops saying it is attached and ends (exit 3).
  5. Delivers what waits in the inbox, one turn at a time: checks it still holds the station (the epoch), asks
     Tares as the station (`copilot_mcp`, TR-1886: a station whose key Tares refuses, or whose MCP server is
     down, gets no turn; its work stays in line and is taken when Tares answers again; a connection Copilot
     itself lost in the meantime is loaded again first, see `mend`), takes the file (one
     rename), writes `sent` in the journal, sends, waits for the turn to end, writes `done`.
     A station with calls of unknown outcome is told of them at the head of its next turn. So is one whose
     last turn was cut off, whoever cut it: a controller that found it so in the history, or the one before
     it that ended the turn itself on being stopped (the journal's `interrupted`, `copilot_station.cut_off`).
     Every event Copilot tells it is written to the station's record as it comes, and what the history holds
     that no controller wrote is written when it attaches (`copilot_record`, TR-1885): the watch sends that
     record to Tares. It also reads the account's quota when it attaches and every few minutes
     (`copilot_pace`). A turn the account's limit ended is marked the moment Copilot says so, and no work is
     taken for the station while the mark is there: the watch's pace step lifts it and carries the station
     on, once.
  6. Ends when asked (SIGTERM, or on Windows a request file, copilot_os: the running turn is ended first, then it
     leaves the session), when its server
     or its connection to it is gone (exit 3), or when another controller holds the station (exit 5). The
     watch starts a new one.

It never repeats work on its own: nothing in here sends a delivery twice or runs a call again.

Exit codes: 0 asked to stop, 1 could not attach (controller.json's `why` says), 3 the server, the session or
the connection to it is gone, 4 another controller holds the station, 5 it lost the station to another controller.

It also asks its server, when it attaches and every few minutes, whether it is signed in, which models the
account may ask and which one the session asks (`copilot_account`, TR-1883), and keeps the answer as the
station's `copilot.account`: the status and the doctor say a station's sign-in and model from it. A sign-in
that goes, or comes back, is an event of the crew's (`signed-out`, `signed-in`).

Test hooks: TARES_FAKE_COPILOT_SESSION is JSON merged into the session's options (the by-hand probe points a
station at a stand-in model with it); TARES_COPILOT_QUOTA_EVERY is the seconds between two reads of the quota;
TARES_COPILOT_ACCOUNT_EVERY the seconds between two reads of the sign-in; TARES_COPILOT_MCP_RETRY is the
seconds between two asks of Tares while it does not take the station.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import threading
import time
import uuid

import psutil

from . import copilot_account, copilot_asks, copilot_guard, copilot_mcp, copilot_os, copilot_pace, copilot_record, copilot_sdk, state
from . import copilot_station as cs
from .errors import CrewError
from .paths import CrewPaths

OK, FAILED, SERVER_GONE, HELD, FENCED = 0, 1, 3, 4, 5
SESSION_ENV = "TARES_FAKE_COPILOT_SESSION"
QUOTA_ENV = "TARES_COPILOT_QUOTA_EVERY"
ACCOUNT_ENV = "TARES_COPILOT_ACCOUNT_EVERY"   # seconds between two reads of the sign-in (copilot_account.EVERY)
MCP_RETRY_ENV = "TARES_COPILOT_MCP_RETRY"
ABORT_WAIT = 15.0
LEAVE_WAIT = 2.5      # seconds each step of leaving may take: together less than a stop's grace (cs.STOP_GRACE)
POLL = 0.25
STOP_LOOK = 0.2      # seconds between two looks for a request to leave (Windows, copilot_os.ask_to_stop)
ASK_POLL = 1.0        # seconds between two looks for an answer the watch left
ADOPT_AGAIN = 1.0     # seconds before the session is asked again which requests wait in it, after it could not say
LEASE_TRIES = 5
PROBE_MISSES = 3      # probes in a row the server may leave unanswered before the connection counts as lost
MCP_WAIT = 15.0       # seconds a look at Copilot's MCP servers, and a reload of them, may each take
MCP_HELD = ("connected", "pending")   # Copilot holds the server: connected, or to be connected at its first use


def _say(text: str) -> None:
    print(f"{state.utc_stamp()} {text}", flush=True)


# ---------- the lease ----------


def take_lease(paths: CrewPaths, station: str):
    """(the lock's descriptor, the new epoch), or (None, 0) when a live controller holds the station."""
    base = cs.folder(paths, station)
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(base / "controller.lock", os.O_RDWR | os.O_CREAT, 0o600)
    for attempt in range(LEASE_TRIES):
        try:
            if copilot_os.lock(fd, wait=False):
                break
        except OSError:
            pass
        # a controller holds it for as long as it lives; a look at the lock (cs.lease_held) for an instant
        if attempt == LEASE_TRIES - 1:
            os.close(fd)
            return None, 0
        time.sleep(0.2)
    lease = state.read_json(base / "lease.json", None)
    epoch = (lease.get("epoch") if isinstance(lease, dict) and isinstance(lease.get("epoch"), int) else 0) + 1
    state.write_json(base / "lease.json", {"epoch": epoch, "pid": os.getpid(), "at": state.utc_stamp()}, mode=0o600)
    return fd, epoch


def holds(paths: CrewPaths, station: str, epoch: int) -> bool:
    """Is `epoch` still the controller that holds the station? Asked before every delivery: a controller that
    was replaced delivers nothing more."""
    lease = state.read_json(cs.folder(paths, station) / "lease.json", None)
    return isinstance(lease, dict) and lease.get("epoch") == epoch and lease.get("pid") == os.getpid()


# ---------- what a session is created with ----------


def session_options(settings: dict, row: dict, station: str, env) -> dict:
    """The session's options: the station's settings (`session`), the folder it works in, the crew's key on the
    calls to the crew's MCP server (read from its file here, so it is in no settings file) with the machine
    the crew runs on, and how permission requests are asked. Dies when the crew has a key file and it cannot
    be read or holds nothing (TR-1886): no session is made that would reach Tares with no key."""
    opts = json.loads(json.dumps(settings.get("session") or {}))
    opts["name"] = station
    if row.get("cwd"):
        opts["working_directory"] = str(row["cwd"])
    auth = settings.get("mcp_auth") if isinstance(settings.get("mcp_auth"), dict) else None
    if auth and auth.get("file"):
        try:
            with open(auth["file"], encoding="utf-8") as f:
                key = f.read().strip()
        except OSError as e:
            raise CrewError(f"the crew's key cannot be read ({e}): {station} would reach Tares with none") from None
        if not key:   # a session made with no key would start, and be told "error 401" by every tool of Tares
            raise CrewError(f"the crew's key file is empty: {station} would reach Tares with none")
        server = ((opts.get("mcp") or {}).get("servers") or {}).get(auth.get("server"))
        if isinstance(server, dict):
            server["headers"] = {**(server.get("headers") or {}), "Authorization": f"Bearer {key}"}
    # the machine the crew runs on, with each call to Tares as a Claude Code or a Codex station sends it
    # (TR-1856): the cell tells two crews of one name on two machines apart by it
    machine = str((settings.get("env") or {}).get("FACTORY_MACHINE") or "").strip()
    for server in ((opts.get("mcp") or {}).get("servers") or {}).values() if machine else ():
        if isinstance(server, dict) and (server.get("headers") or {}).get("X-Tares-Station"):
            server["headers"] = {**server["headers"], "X-Tares-Machine": machine}
    mode = (settings.get("permissions") or {}).get("mode") or "manual"
    opts["permissions"] = {"mode": mode}
    extra = str(env.get(SESSION_ENV) or "")
    if extra:
        opts.update(json.loads(extra))
    return opts


def station_env(settings: dict) -> dict:
    return {k: str(v) for k, v in (settings.get("env") or {}).items()}


def guard_rules(settings: dict) -> str:
    guard = settings.get("guard") if isinstance(settings.get("guard"), dict) else {}
    return str(guard.get("rules") or "")


def handlers(settings: dict, asked) -> dict:
    """What every create and every join registers: the guard's callback, with the station's environment, and
    the answers to what the station asks (`asked`, a `copilot_asks.Asked`)."""
    return {"pre_tool_use": copilot_guard.callback(guard_rules(settings), station_env(settings)),
            "permission": asked.permission, "question": asked.question}


# ---------- reading the history ----------


def received(events: list) -> dict:
    """{delivery id: did its turn end} for every delivery the session's history holds. A delivery is a user
    message that carries the id it was sent with. Its turn ended when the session went idle after it; the real
    server keeps no `session.idle` in a history, so there the end is read from what it does keep: the model's
    last step of the delivery asked for no tool, and no call of the delivery is left open. An abort ends
    nothing."""
    out: dict = {}
    current = None
    asked = False      # did the model's step at hand ask for a tool?
    open_calls: set = set()
    for e in events:
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        kind = e.get("type")
        if kind == "user.message":
            current = data.get("clientTurnId") or data.get("client_turn_id")
            asked, open_calls = False, set()
            if isinstance(current, str) and current:
                out[current] = False
            else:
                current = None
        elif not current:
            continue
        elif kind == "assistant.turn_start":
            asked = False
        elif kind == "tool.execution_start":
            asked = True
            open_calls.add(data.get("toolCallId"))
        elif kind == "tool.execution_complete":
            open_calls.discard(data.get("toolCallId"))
        elif kind == "assistant.turn_end":
            if not asked and not open_calls:
                out[current] = True
        elif kind == "session.idle":
            out[current] = not data.get("aborted")
            current = None
        elif kind == "abort":
            out[current] = False
            current = None
        elif kind == "session.shutdown":
            current = None
    return out


def settle(paths: CrewPaths, station: str, events: list, joined: bool = True) -> dict:
    """Settle what an earlier controller left: {"interrupted": [ids], "requeued": [ids], "unknown": [rows]}.
    See the module's note, step 3. `joined` is False when the session is a new one: its history is empty and
    says nothing of what the conversation before it received, so a delivery that was sent is never put back
    in line there."""
    got = received(events)
    out = {"interrupted": [], "requeued": [], "unknown": cs.note_unknown(paths, station, cs.unknown_from(events))}
    for delivery, last in cs.last_states(cs.journal(paths, station)).items():
        if last in ("queued", "requeued"):
            # claimed by a controller that ended before it wrote so: it was never sent ("sent" is written first)
            if cs.requeue(paths, station, delivery):
                cs.journal_note(paths, station, delivery, "requeued", by="claim")
                out["requeued"].append(delivery)
            continue
        if last not in ("taken", "sent"):
            continue
        if last == "sent" and not joined and delivery not in got:
            cs.journal_note(paths, station, delivery, "interrupted", by="new-conversation")
            out["interrupted"].append(delivery)
            state.event("turn-interrupted", station, delivery, paths=paths)
            continue
        if delivery in got:
            if got[delivery]:
                cs.journal_note(paths, station, delivery, "done", by="history")
            else:
                cs.journal_note(paths, station, delivery, "interrupted", by="history")
                out["interrupted"].append(delivery)
                state.event("turn-interrupted", station, delivery, paths=paths)
        elif cs.requeue(paths, station, delivery):
            cs.journal_note(paths, station, delivery, "requeued", by="history")
            out["requeued"].append(delivery)
        else:   # neither in the history nor on disk: nothing to send, and nothing says it was received
            cs.journal_note(paths, station, delivery, "interrupted", by="lost")
            out["interrupted"].append(delivery)
    return out


CUT_OFF = ("Before anything else: your last turn was cut off before it ended (the factory lost its connection to "
           "you, or you were stopped). Nothing of it is run again for you. Look at what it left (git status and git "
           "log, the remote, your pull request, your ticket on Tares) before you repeat any of it.")


def preface(paths: CrewPaths, station: str, cut_off: bool) -> str:
    """What goes ahead of a delivery's text: that the last turn was cut off, and the calls whose outcome is not
    known."""
    note = cs.unknown_note(cs.unknown(paths, station)).strip()
    parts = [p for p in (CUT_OFF if cut_off and not note else "", note) if p]
    return "\n\n".join(parts)


# ---------- the process ----------


class Controller:
    def __init__(self, paths: CrewPaths, station: str, env: dict):
        self.paths, self.station, self.env = paths, station, env
        self.epoch = 0
        self.lock = None
        self.session = None
        self.link = None
        self.server_pid = None
        self.turn = "idle"
        self.delivery = ""
        self.attached = False
        self.why = ""
        self.cut_off = False
        self.asked = None     # what the station asks and waits on (copilot_asks.Asked), once it has settings
        self.recorder = copilot_record.Recorder(paths, station, _say)   # what the session does, written down (TR-1885)
        self.resumed = False  # a turn an earlier controller's request held open goes on, with no delivery of its own
        self.tares = {}       # where the session reaches Tares (copilot_mcp.target), asked before each delivery
        self.blind = ""       # why the station would work without Tares now; "" when the last ask went through
        self.idle = asyncio.Event()
        self.lost = asyncio.Event()
        self.stopping = asyncio.Event()
        self.born = psutil.Process().create_time()

    def write(self) -> None:
        state.write_json(cs.folder(self.paths, self.station) / "controller.json", {
            "pid": os.getpid(), "born": self.born, "epoch": self.epoch, "attached": self.attached,
            "session": self.session.id if self.session else "", "server": self.server_pid, "turn": self.turn,
            "delivery": self.delivery, "asks": self.asked.count() if self.asked else 0,
            # why the session's waiting requests are not known, when they are not (copilot_asks.Asked.adopt)
            "asks_unknown": self.asked.unknown if self.asked else "",
            "mcp": self.blind, "beat": round(time.time(), 3), "mono": time.monotonic(), "why": self.why},
            mode=0o600)

    def _wrote(self) -> None:
        try:
            self.write()
        except (OSError, ValueError, CrewError):   # the next heartbeat says it
            pass

    async def settle_request(self, key: str, said: str, why: str) -> bool:
        """Answer by id a request an earlier controller left. Its turn goes on from here, so the station
        counts as working until the session is idle again. False when the answer did not go through."""
        self.idle.clear()
        self.resumed, self.turn = True, "running"
        self._wrote()
        try:
            await self.session.settle(key, said, why)
        except Exception as e:  # noqa: BLE001 - the request waits on; the watch hands the answer over again
            _say(f"the answer to request {key} did not go through ({type(e).__name__}: {e})")
            self.resumed, self.turn = False, "idle"
            self._wrote()
            return False
        _say(f"answered request {key} by id ({said}); the turn it was part of goes on")
        state.event("ask-settled", self.station, f"{said} {key}", paths=self.paths)
        return True

    def _note(self, event: dict) -> None:
        """Write one event down, and what it says of the account: a limit that ended the turn, and the quota
        Copilot adds to a reply's usage. Never raises: an event that cannot be written is not the turn's end."""
        try:
            self.recorder.take(event)
            kind = event.get("type")
            if kind == "session.error":
                hit = copilot_pace.limit_of(event)
                if copilot_pace.limit_note(self.paths, self.station, hit, self.delivery):
                    _say(f"the account's limit ended the turn ({hit['kind']}): {hit['message']}; no work is taken "
                         "until the watch carries the station on")
            elif kind == "assistant.usage":
                snaps = copilot_pace.snapshots((event.get("data") or {}).get("quotaSnapshots"))
                if snaps:
                    copilot_pace.quota_write(self.paths, self.station, snaps)
        except Exception as e:  # noqa: BLE001
            _say(f"an event could not be noted ({type(e).__name__}: {e})")

    def _on_event(self, loop):
        def on(event: dict) -> None:
            kind = event.get("type")
            self._note(event)   # before the session's idle is acted on: a limit's mark is there by then
            if kind == "session.idle":
                loop.call_soon_threadsafe(self.idle.set)
            elif kind == "session.shutdown":
                loop.call_soon_threadsafe(self.lost.set)
        return on

    async def attach(self) -> None:
        paths, station = self.paths, self.station
        rec = cs.info(paths, station)
        if not cs.server_alive(paths, station):
            raise CrewError(f"the server of {station} does not run")
        self.server_pid = rec.get("pid")
        try:
            token = cs.token_file(paths, station).read_text(encoding="utf-8").strip()
        except OSError as e:
            raise CrewError(f"the connection token of {station} cannot be read ({e})") from None
        settings = state.read_json(paths.station_file(station, "settings.json"), None)
        if not isinstance(settings, dict) or not isinstance(settings.get("session"), dict):
            raise CrewError(f"{station} has no settings to create its session with")
        row = state.stations_load(paths).get(station) or {}
        sdk = copilot_sdk.load(self.env)
        self.link = await sdk.connect("127.0.0.1", rec["port"], token)
        self.asked = copilot_asks.Asked(paths, station, station_env(settings), guard_rules(settings),
                                        str(row.get("cwd") or ""), settle=self.settle_request, changed=self._wrote)
        opts, hs = session_options(settings, row, station, self.env), handlers(settings, self.asked)
        self.tares = copilot_mcp.target(opts, settings)
        sid = str(rec.get("session") or "")
        known = sid and sid in await self.link.sessions()
        try:
            if known:
                self.session = await self.link.resume(sid, opts, hs)
            else:
                if sid:   # the conversation it recorded is not in its Copilot folder any more
                    state.event("conversation-replaced", station, sid, paths=paths)
                sid = str(uuid.uuid4())
                # recorded before the session is made: a controller that dies in between leaves an id nobody
                # knows, which the next one replaces, never a session nobody recorded
                state.stations_put(station, {"copilot": {**rec, "session": sid}, "sessionId": sid}, paths)
                self.session = await self.link.create(sid, opts, hs)
        except Exception as e:  # noqa: BLE001 - a model the account does not have: say which, and where it is set
            from . import copilot as cp
            refused = cp.model_refused(station, row, opts.get("model"), str(e), str(paths.crew_cfg))
            if not refused:
                raise
            state.event("model-refused", station, f"{opts.get('model')}: {e}"[:300], paths=paths)
            raise CrewError(refused) from None
        self.session.on(self._on_event(asyncio.get_running_loop()))
        self.asked.session_id = sid
        self.recorder.session = sid
        history = await self.session.events()
        found = settle(paths, station, history, joined=bool(known))   # before any work is sent
        missed = self.recorder.attached(history, self.epoch)   # what an earlier controller did not write down
        if known:   # a limit that ended the last turn while no controller could mark it
            copilot_pace.limit_note(paths, station, copilot_pace.last_limit(history))
        else:       # a new conversation: the turn a limit ended is not part of it, and nothing is there to carry on
            copilot_pace.release(paths, station, "a new conversation")
        # every turn that was cut off and that no prompt has told the station of: the ones found just now, and
        # the one an earlier controller ended itself when it was stopped (it wrote that down as it left)
        self.cut_off = cs.cut_off(cs.journal(paths, station))
        # the turn a waiting request is part of is the last one the history holds, and it has not ended
        got = received(history)
        last = list(got)[-1] if got else ""
        self.delivery = last if last and not got[last] else ""
        answered = await self.asked.adopt(self.session) if known else 0
        if not known:
            self.asked.clear()   # a new conversation: nothing an earlier one asked waits in it
        waits = self.asked.found()
        if not answered and not waits and not self.asked.unknown:
            self.delivery = ""
        self.attached = True
        self.write()
        _say(f"attached to {station}: session {sid} ({'joined again' if known else 'new'}), epoch {self.epoch}, "
             f"guard callback registered; {len(found['unknown'])} call(s) of unknown outcome, "
             f"{len(found['interrupted'])} turn(s) cut off, {len(found['requeued'])} delivery(ies) back in line, "
             f"{len(waits)} request(s) still waiting for an answer, {answered} answered by the rules, "
             f"{missed} event(s) of the history added to the record")
        state.event("controller-attached", station, f"epoch {self.epoch}, session {sid}", paths=paths)
        if self.asked.unknown:
            self._asks_unknown()

    def _asks_unknown(self) -> None:
        """The session did not say which requests wait in it: said once, with why."""
        _say(f"the session of {self.station} did not say which requests wait in it ({self.asked.unknown}): what it "
             "was last said to wait on stands, no delivery is sent, and it is asked again")
        state.event("asks-unknown", self.station, self.asked.unknown, paths=self.paths)

    async def _adopt_again(self) -> None:
        """Ask the session again which requests wait in it. Once it says: a request the rules decide or a
        person has answered makes its turn go on (`resumed`), one that still waits is waited for, and with
        none the turn the history left open is over."""
        was = self.asked.unknown
        answered = await self.asked.adopt(self.session)
        if self.asked.unknown:
            if self.asked.unknown != was:
                self._asks_unknown()
            return
        waits = self.asked.found()
        if not answered and not waits:
            self.delivery = ""
        self._wrote()
        _say(f"the session of {self.station} says what waits in it again: {len(waits)} request(s) still waiting "
             f"for an answer, {answered} answered by the rules")
        state.event("asks-known", self.station, f"{len(waits)} waiting, {answered} answered", paths=self.paths)

    def _lose(self, why: str) -> None:
        """The session cannot be reached from here any more: say why, and let whatever waits on it go."""
        self.why = self.why or why
        _say(f"lost {self.station}: {why}")
        state.event("controller-lost", self.station, why, paths=self.paths)
        self.lost.set()

    async def beat(self) -> None:
        silent = 0
        while not self.stopping.is_set():
            await asyncio.sleep(cs.BEAT)
            if not cs.server_alive(self.paths, self.station) or \
                    cs.info(self.paths, self.station).get("pid") != self.server_pid:
                return self._lose("its server is gone")
            # the server's process and port say nothing of this controller's own connection: when that closes
            # the session ends on the server, no event reaches this side, and a turn would be waited for
            # forever under a heartbeat that says attached
            try:
                said = await self.link.probe()
            except Exception:  # noqa: BLE001 - a probe that cannot be made is a connection that is not there
                said = "closed"
            if self.stopping.is_set():
                return
            silent = silent + 1 if said == "silent" else 0
            if said == "closed":
                return self._lose("its connection to the server closed")
            if silent >= PROBE_MISSES:
                return self._lose(f"its server answered none of {PROBE_MISSES} probes in a row")
            try:
                self.write()
            except (OSError, ValueError, CrewError):   # one heartbeat that could not be written is not the last
                pass

    async def _either(self, *events) -> None:
        tasks = [asyncio.ensure_future(e.wait()) for e in events]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()

    async def deliver(self) -> int:
        """The loop of step 5. Returns the exit code."""
        paths, station = self.paths, self.station
        while True:
            if self.stopping.is_set():
                return OK
            if self.lost.is_set():
                return SERVER_GONE
            if self.resumed:   # the turn of a request that was answered by id goes on: nothing is sent into it
                await self._either(self.idle, self.lost, self.stopping)
                if self.idle.is_set():
                    if self.delivery:
                        cs.journal_note(paths, station, self.delivery, "done", by="resumed", epoch=self.epoch)
                    self.resumed, self.cut_off = False, False
                    self.turn, self.delivery = "idle", ""
                    self.write()
                continue
            if self.asked.unknown:   # what waits in the session is not known: nothing is sent into it
                await asyncio.sleep(ADOPT_AGAIN)
                if not self.stopping.is_set() and not self.lost.is_set():
                    await self._adopt_again()
                continue
            if self.asked.found():   # a request an earlier controller left still waits: its turn is not over
                await asyncio.sleep(POLL)
                continue
            if copilot_pace.mark_read(paths, station):   # the account's limit ended its last turn (TR-1885): what
                await asyncio.sleep(POLL)                # waits would fail the same way, so it waits on
                continue
            waiting = cs.pending(paths, station)
            if not waiting:
                await asyncio.sleep(POLL)
                continue
            if not holds(paths, station, self.epoch):
                return FENCED
            if not await self.reaches_tares():   # the work stays in line until Tares takes the station again
                continue
            if self.stopping.is_set() or self.lost.is_set() or copilot_pace.mark_read(paths, station):
                continue   # what changed while Tares was asked is looked at first
            waiting = cs.pending(paths, station)   # the line as it stands now: the ask took a moment
            if not waiting or not holds(paths, station, self.epoch):
                continue
            # said before the claim: between the claim (the file leaves the inbox) and the send the station
            # would else look at rest, with nothing waiting and no turn running, and whoever asks whether it
            # is between turns (the watch's pace, a hand-over, a test) would be told yes
            self.turn = "running"
            self.idle.clear()
            self.write()
            doc = cs.take(paths, station, waiting[0])
            if doc is None:
                self.turn = "idle"
                self.write()
                continue
            delivery = doc["id"]
            cs.journal_note(paths, station, delivery, "taken", epoch=self.epoch)   # right after the claim
            head = preface(paths, station, self.cut_off)
            text = f"{head}\n\n{doc.get('text') or ''}" if head else str(doc.get("text") or "")
            self.turn, self.delivery = "running", delivery
            self.idle.clear()
            self.write()
            cs.journal_note(paths, station, delivery, "sent", epoch=self.epoch)   # on disk before the send
            try:
                await self.session.send(text, delivery)
            except Exception as e:  # noqa: BLE001 - whether it arrived is not known here: the history says, next time
                _say(f"the send of {delivery} failed ({type(e).__name__}: {e})")
                return SERVER_GONE
            self.cut_off = False
            await self._either(self.idle, self.lost, self.stopping)
            if self.idle.is_set():
                limit = copilot_pace.mark_read(paths, station) or {}
                cs.journal_note(paths, station, delivery, "done", epoch=self.epoch,
                                **({"by": "limit"} if limit.get("delivery") == delivery else {}))
                self.turn, self.delivery = "idle", ""
                self.write()

    async def reaches_tares(self) -> bool:
        """Ask Tares, as the station, before a delivery is taken (`copilot_mcp`, TR-1886), and then Copilot
        whether it holds its own connection to Tares (`mend`). True when Tares answers and takes the station's
        key and identity, and Copilot holds the server. False after saying why and waiting RETRY seconds (less
        when the controller is asked to stop or loses its session): the caller looks again."""
        why = await self._ask()
        if why is None:   # asked to stop, or the session is lost, while Tares did not answer: the caller looks
            return False
        if not why:   # Tares takes the station: does Copilot still hold its own connection to it?
            why = await self._unless_gone(self.mend())   # its looks at Copilot may each take MCP_WAIT seconds
            if why is None:
                return False
        if not why:
            if self.blind:
                _say(f"{self.station} reaches Tares again; its work goes on")
                state.event("mcp-back", self.station, self.blind[:300], paths=self.paths)
                self.blind = ""
                self._wrote()
            return True
        if why != self.blind:
            _say(f"{self.station} would work without Tares: {why}; no work is handed to it until Tares answers "
                 f"(asked again every {self._retry():g} seconds)")
            state.event("mcp-blind", self.station, why[:300], paths=self.paths)
            self.blind = why
            self._wrote()
        try:
            await asyncio.wait_for(self._either(self.lost, self.stopping), self._retry())
        except asyncio.TimeoutError:
            pass
        return False

    async def _ask(self):
        """`copilot_mcp.ask` off the loop: its answer, or None when the controller is asked to stop or loses
        its session first. An endpoint that takes a request and never answers holds the ask for its whole
        timeout, longer than a stop's grace: the stop is not kept waiting for it, and neither is the loop's
        end (the ask runs in a thread of its own that nothing waits for, not in the loop's pool)."""
        loop, done = asyncio.get_running_loop(), asyncio.get_running_loop().create_future()

        def tell(why: str) -> None:
            if not done.done():
                done.set_result(why)

        def work() -> None:
            try:
                why = copilot_mcp.ask(self.tares)
            except Exception as e:  # noqa: BLE001 - an ask that cannot be made is no yes
                why = f"Tares could not be asked ({type(e).__name__})"
            try:
                loop.call_soon_threadsafe(tell, why)
            except RuntimeError:   # the loop is closed: the controller has ended, and nobody asks any more
                pass

        threading.Thread(target=work, name="tares-ask", daemon=True).start()
        return await self._unless_gone(done)

    async def _unless_gone(self, what):
        """What `what` (a coroutine or a future) gives; None when the controller is asked to stop or loses its
        session first, and `what` is then given up."""
        task = asyncio.ensure_future(what)
        gone = asyncio.ensure_future(self._either(self.lost, self.stopping))
        try:
            await asyncio.wait({task, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            gone.cancel()
        if task.done() and not task.cancelled():
            return task.result()
        task.cancel()
        return None

    async def _server(self) -> dict:
        """Copilot's word on the session's Tares server now: {status, error}, {} when the session has none."""
        found = await asyncio.wait_for(self.session.mcp_servers(), MCP_WAIT)
        return found.get(self.tares["server"]) or {}

    async def mend(self) -> str:
        """Copilot's own connection to the crew's MCP server, looked at once Tares has answered (TR-1886).
        Run on Copilot CLI 1.0.119: a server whose connection failed (it was down when Copilot first used it,
        or when Copilot checked its tools again) stays failed for the session, and its tools are gone from the
        model, also once it answers again; `session.mcp.reload` connects anew. So a server that is not
        connected, and not waiting for its first use, is loaded again here, before the next turn is handed
        over. "" only when Copilot itself says it holds the server; else why the station would still work
        without Tares. A Copilot that does not say (the look fails, or takes longer than MCP_WAIT) is not
        taken to hold it: that Tares answered the controller says nothing of Copilot's own connection, and
        the delivery stays in line until Copilot says."""
        name = self.tares.get("server")
        if not name:
            return ""
        try:
            now = await self._server()
        except Exception as e:  # noqa: BLE001 - whatever kept Copilot from saying, it has not said
            return f"Copilot did not say whether it holds the MCP server {name} ({type(e).__name__})"
        if now.get("status") in MCP_HELD:
            return ""
        was = f"{now.get('status') or 'not in the session'}: {now.get('error') or 'no reason given'}"[:300]
        try:
            await asyncio.wait_for(self.session.mcp_reload(), MCP_WAIT)
            end = time.monotonic() + MCP_WAIT
            now = await self._server()
            while now.get("status") not in MCP_HELD and time.monotonic() < end and not self.stopping.is_set():
                await asyncio.sleep(POLL)
                now = await self._server()
        except Exception as e:  # noqa: BLE001
            return f"Copilot lost the MCP server {name} ({was}) and could not load it again ({type(e).__name__})"
        if now.get("status") in MCP_HELD:
            _say(f"Copilot had lost the MCP server {name} ({was}); it is loaded again")
            state.event("mcp-reloaded", self.station, was, paths=self.paths)
            return ""
        return (f"Copilot does not connect to the MCP server {name} "
                f"({now.get('status') or 'not in the session'}: {now.get('error') or 'no reason given'})")[:400]

    def _retry(self) -> float:
        try:
            return max(float(self.env.get(MCP_RETRY_ENV) or copilot_mcp.RETRY), 0.2)
        except ValueError:
            return copilot_mcp.RETRY

    async def quota(self) -> None:
        """Read the account's quota now and every few minutes, for the watch's pace step (`copilot_pace`)."""
        try:
            every = float(self.env.get(QUOTA_ENV) or copilot_pace.QUOTA_EVERY)
        except ValueError:
            every = copilot_pace.QUOTA_EVERY
        while not self.stopping.is_set() and not self.lost.is_set():
            await copilot_pace.read_quota(self.paths, self.station, self.link)
            await asyncio.sleep(max(every, 1.0))

    async def account(self) -> None:
        """Ask the station's own server whether it is signed in, which models the account may ask and which one
        the session asks, now and every few minutes (TR-1883, `copilot_account`): what the status and the
        doctor say of the station is this server's word. A sign-in that went, or came back, is an event."""
        try:
            every = float(self.env.get(ACCOUNT_ENV) or copilot_account.EVERY)
        except ValueError:
            every = copilot_account.EVERY
        # What was last said of the sign-in is kept in the station's file, with what Copilot last answered
        # (`copilot_account.note`): a controller that joins a server again starts from what the one before it
        # kept (a new server's start removes the file). A sign-out that controller said is not said again,
        # the sign-in that follows it is, and a change it kept and did not get to say is said now, once. A
        # read that failed (a timeout, a connection that went) says nothing: taken for an answer, it read as
        # "signed in again" after a sign-out.
        try:
            copilot_account.settle(self.paths, self.station, _say)
        except Exception as e:  # noqa: BLE001 - said with the first reading instead
            _say(f"the sign-in kept could not be read ({type(e).__name__}: {e})")
        while not self.stopping.is_set() and not self.lost.is_set():
            try:
                found = await copilot_account.read(self.link, self.session, self.env)
                copilot_account.note(self.paths, self.station, found, _say)
            except Exception as e:  # noqa: BLE001 - a reading that cannot be kept is not the controller's end
                _say(f"the sign-in could not be read ({type(e).__name__}: {e})")
            await asyncio.sleep(max(every, 0.2))

    async def answers(self) -> None:
        """Give the answers the watch leaves to the requests that wait, for as long as the controller runs."""
        while not self.stopping.is_set() and not self.lost.is_set():
            try:
                await self.asked.poll()
            except Exception as e:  # noqa: BLE001 - one look that failed is not the last
                _say(f"a look for answers failed ({type(e).__name__}: {e})")
            await asyncio.sleep(ASK_POLL)

    async def _end_turn(self) -> None:
        """End what the session is in the middle of: a request an earlier controller left is refused by id
        (which makes its turn go on), and the running turn is ended."""
        for key in self.asked.found() if self.asked is not None else []:
            await self.settle_request(key, "reject", copilot_asks.STOPPED)
        if self.turn == "running":
            await self.session.abort()
            await self.idle.wait()

    async def leave(self, code: int) -> None:
        """End the running turn when asked to stop, leave the session, and say so. A station that is stopped
        asks nothing any more: what waited for an answer ends with its turn."""
        self.stopping.set()
        waits = self.asked is not None and bool(self.asked.found())
        if self.session is not None and code == OK and (self.turn == "running" or waits):
            ended = False
            try:
                await asyncio.wait_for(self._end_turn(), 2 * LEAVE_WAIT)
                ended = True
            except Exception:  # noqa: BLE001 - leaving the session ends the turn as well
                pass
            if self.delivery:
                cs.journal_note(self.paths, self.station, self.delivery, "interrupted", by="stop", epoch=self.epoch)
            state.event("turn-interrupted", self.station, self.delivery, paths=self.paths)
            if ended and self.asked is not None:
                self.asked.clear()   # the turn's requests ended with it: the watch withdraws their items
        for close in ((self.session.disconnect if self.session else None), (self.link.close if self.link else None)):
            if close is not None:
                try:
                    await asyncio.wait_for(close(), LEAVE_WAIT)
                except Exception:  # noqa: BLE001
                    pass
        self.attached, self.turn = False, "idle"
        self.why = self.why or {OK: "stopped", SERVER_GONE: "its server, its session or its connection is gone",
                                FENCED: "another controller holds the station"}.get(code, "")
        self.write()
        _say(f"left {self.station}: {self.why}")

    async def run(self) -> int:
        self.lock, self.epoch = take_lease(self.paths, self.station)
        if self.lock is None:
            _say(f"another controller holds {self.station}; this one ends")
            return HELD
        asked = None
        if copilot_os.windows():   # no signal asks there: the stop leaves a file for this controller (copilot_os)
            asked = asyncio.ensure_future(self.stop_asked())
        else:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self.stopping.set)
        try:
            return await self._run()
        finally:
            if asked is not None:
                asked.cancel()

    async def stop_asked(self) -> None:
        """Windows: set `stopping` when the station's stop asks this controller to leave (copilot_os.ask_to_stop)."""
        base = cs.folder(self.paths, self.station)
        while not self.stopping.is_set():
            if copilot_os.stop_asked(base, os.getpid()):
                self.stopping.set()
                return
            await asyncio.sleep(STOP_LOOK)

    async def _run(self) -> int:
        self.write()
        try:
            await self.attach()
        except Exception as e:  # noqa: BLE001 - why it could not attach is for whoever started it
            self.why = str(e.line if isinstance(e, CrewError) else f"{type(e).__name__}: {e}")[:800]
            _say(f"could not attach to {self.station}: {self.why}")
            await self.leave(FAILED)
            return FAILED
        beat, answers = asyncio.ensure_future(self.beat()), asyncio.ensure_future(self.answers())
        quota, account = asyncio.ensure_future(self.quota()), asyncio.ensure_future(self.account())
        try:
            code = await self.deliver()
        finally:
            beat.cancel()
            answers.cancel()
            quota.cancel()
            account.cancel()
        await self.leave(code)
        return code


def main(argv: list, env: dict) -> int:
    """`_copilot-controller <station>`: run the station's controller until it is asked to stop."""
    args = [a for a in argv if a != "_copilot-controller"]
    if len(args) != 1:
        print("usage: python -m tares.crew _copilot-controller <station>", file=sys.stderr)
        return 2
    home = env.get("FACTORY_CREW_HOME") or env.get("FACTORY_HOME")
    paths = CrewPaths.at(home) if home else CrewPaths.from_env()
    return asyncio.run(Controller(paths, args[0], env).run())
