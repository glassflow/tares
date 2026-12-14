"""A station on GitHub Copilot CLI, as the crew's commands and the watch see it (TR-1882).

A Copilot station is two processes of the crew's (TR-1880 picked this ownership):

  * its server, `copilot --headless` on a loopback port of its own, started detached by `tares.crew.copilot`;
  * its controller (`tares.crew.copilot_controller`), a long-lived process that stays connected to the server
    and holds the station's one session. A Copilot session ends when its last controller disconnects: the
    running command is killed and the turn stops, even though the server lives on. So a station is up only
    while both run and the controller is attached (`is_alive`, `health`), and the watch brings back whichever
    is missing.

Nothing here talks to the server. The crew's commands leave work for the controller and read what it wrote:

  stations/<station>.copilot/         the station's own folder (`copilot.station_dir`)
      home/, copilot-home/, hooks/    its HOME, its Copilot folder (the sessions are kept there), its hook file
      token                           the server's connection token (0600); in no argument list, no settings file
      server.log, controller.log
      controller.lock                 held (flock) by the one controller that may deliver to the station
      lease.json                      {epoch, pid}: which controller holds the station now
      controller.json                 what that controller last said: attached, the session, the turn, a heartbeat
      inbox/<n>-<id>.json             work handed to the station and not yet taken (`hand`)
      taken/<id>.json                 a delivery a controller took (one rename: only one controller can)
      journal.jsonl                   every step of every delivery: queued, taken, sent, done, interrupted
      deliveries.lock                 held (flock) while a delivery moves between inbox/ and taken/, and while
                                      a delivery that must be on its way once is looked for and handed
  stations/<station>.copilot.guard    the guard's record (`copilot_guard`)
  stations/<station>.copilot.unknown.json   calls that were started and never reported an end (`unknown`)

Work is never delivered twice. A delivery is one file; the controller that renames it into taken/ owns it, and
writes `sent` in the journal before it hands the text to the session. A controller that starts later reads the
journal and the session's history first: a delivery that was sent and is in the history was received, whatever
became of its turn, and is not sent again; one that never reached the session goes back in line.

An interrupted action keeps its doubt. A tool call the history shows as started and never ended, or ended as
interrupted, may have done all of its work, part of it, or none (a `gh pr create` may have opened the pull
request). Such calls are written down (`note_unknown`), the station is told of them before any other work
(`unknown_note`), and the guard refuses the same command again until the station has looked and said what it
found (`tares factory outcome`).

Standard library, psutil and the crew modules.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psutil

from . import codex_station, copilot_guard, copilot_os, state
from . import copilot as cp
from .errors import CrewError
from .paths import CrewPaths

BEAT = 2.0            # seconds between two heartbeats of a controller
STALE = 20.0          # seconds without a heartbeat after which a controller no longer counts as attached
ATTACH_WAIT = 45.0    # seconds a new controller may take to attach (connect, create or join the session, read its history)
STOP_GRACE = 10.0     # seconds between asking a process to end and ending it
PORT_WAIT = 0.5       # seconds a look at the server's port may take
STATES = ("queued", "taken", "sent", "done", "interrupted", "requeued")

# Tools whose interrupted call changed nothing, so its outcome needs no look: they only read, or only ask the
# person something (`ask_user`).
READ_ONLY = ("view", "grep", "glob", "read_bash", "list_bash", "read_powershell", "list_powershell", "list_agents",
             "read_agent", "skill", "ask_user")

_same_process = codex_station._same_process


# ---------- where things are ----------


def folder(paths: CrewPaths, station: str) -> Path:
    return cp.station_dir(paths, station)


def _file(paths: CrewPaths, station: str, name: str) -> Path:
    return folder(paths, station) / name


def token_file(paths: CrewPaths, station: str) -> Path:
    return _file(paths, station, "token")


def info(paths: CrewPaths, station: str) -> dict:
    """What the station's row records of its server: {pid, born, port, version, session, home, log, launched}."""
    row = state.stations_load(paths).get(station)
    rec = row.get("copilot") if isinstance(row, dict) else None
    return rec if isinstance(rec, dict) else {}


def session_id(paths: CrewPaths, station: str) -> str:
    return str(info(paths, station).get("session") or "")


# ---------- is it up ----------


def listening(port, wait: float = PORT_WAIT) -> bool:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=wait):
            return True
    except OSError:
        return False


def server_alive(paths: CrewPaths, station: str) -> bool:
    """Does the station's server run: the recorded process, still that process, listening on its port?"""
    rec = info(paths, station)
    return _same_process(rec) and listening(rec.get("port"))


def lease_held(paths: CrewPaths, station: str) -> bool:
    """Does a live process hold the station's controller lock? The lock is the system's (flock, or on Windows a
    byte-range lock, copilot_os.lock): it goes with the process that held it, however that ended, so no dead
    controller is ever taken for a live one."""
    path = _file(paths, station, "controller.lock")
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        if not copilot_os.lock(fd, wait=False):
            return True
        copilot_os.unlock(fd)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def controller(paths: CrewPaths, station: str) -> dict:
    """What the station's controller last wrote of itself: {pid, born, epoch, attached, session, server, turn,
    delivery, mcp, beat, why}; {} when none ever did."""
    doc = state.read_json(_file(paths, station, "controller.json"), None)
    return doc if isinstance(doc, dict) else {}


def controller_attached(paths: CrewPaths, station: str, now: float | None = None) -> bool:
    """Is a controller connected to the station's session right now? Its process runs, it holds the lock, says
    it is attached to the server that runs now, and said so within STALE seconds. The process is asked as well
    as the lock (TR-1962): on Linux a controller that was killed is a zombie a moment before the system lets
    its lock go, and a look in that moment took it for attached, so the watch's round left it down."""
    doc = controller(paths, station)
    if not doc.get("attached") or not _same_process(doc) or not lease_held(paths, station):
        return False
    if doc.get("server") != info(paths, station).get("pid"):
        return False   # attached to a server that is gone
    beat, mono = doc.get("beat"), doc.get("mono")
    if now is None and isinstance(mono, (int, float)):
        # the machine's own clock of running time, the same for every process: a laptop that slept, or a clock
        # that was set, does not make a healthy controller look gone
        return 0 <= time.monotonic() - mono <= STALE
    now = time.time() if now is None else now
    return isinstance(beat, (int, float)) and now - beat <= STALE


def health(paths: CrewPaths, station: str) -> dict:
    """Both halves of a station, for the watch and the doctor: {server, controller}."""
    return {"server": server_alive(paths, station), "controller": controller_attached(paths, station)}


def is_alive(paths: CrewPaths, station: str) -> bool:
    """A station is up while its server runs and a controller is attached to its session. With the server up
    and no controller the session has ended, and no work reaches the station: that is down."""
    return server_alive(paths, station) and controller_attached(paths, station)


def turn_state(paths: CrewPaths, station: str) -> str:
    """"blocked" while the station waits for a person's answer (`copilot_asks`), "working" while a turn runs or
    work waits to be taken, "held" while the account's limit holds it (TR-1885, `copilot_pace`: it takes no
    work until the pace step carries it on), "blind" while Tares does not take it (TR-1886, `copilot_mcp`: its
    key is refused or the crew's MCP server does not answer, and its work waits in line until it does), "done"
    between turns, "down" when the station is not up."""
    if not is_alive(paths, station):
        return "down"
    # the inbox is looked at before the controller's word, the order a delivery moves in: its controller says
    # it runs before it takes the file. Read the other way round, a delivery claimed between the two looks
    # would be in neither: not yet running in the first, no longer waiting in the second
    waiting = bool(pending(paths, station))
    doc = controller(paths, station)
    if doc.get("asks"):
        return "blocked"
    if doc.get("turn") != "running" and paths.station_file(station, "copilot.limit").is_file():
        return "held"
    if doc.get("turn") != "running" and doc.get("mcp"):
        return "blind"
    if doc.get("turn") == "running" or waiting:
        return "working"
    return "done"


def blind(paths: CrewPaths, station: str) -> str:
    """Why the station would work without Tares now, as its controller last said; "" when it reaches it."""
    return str(controller(paths, station).get("mcp") or "") if is_alive(paths, station) else ""


def at_rest(paths: CrewPaths, station: str) -> bool:
    return turn_state(paths, station) == "done"


def updated(paths: CrewPaths, station: str):
    """When the station last did anything (a delivery's step in its journal), as an epoch time; None when it
    never did."""
    try:
        return _file(paths, station, "journal.jsonl").stat().st_mtime
    except OSError:
        return None


# ---------- work for the station ----------


def journal(paths: CrewPaths, station: str) -> list:
    """Every line of the station's delivery journal, oldest first."""
    return copilot_guard.read_record(_file(paths, station, "journal.jsonl"))


def journal_note(paths: CrewPaths, station: str, delivery: str, what: str, **more) -> None:
    line = json.dumps({"at": round(time.time(), 3), "id": delivery, "state": what, **more}, separators=(",", ":")) + "\n"
    path = _file(paths, station, "journal.jsonl")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)   # the journal is what a later controller trusts: `sent` must be on disk before the send
    finally:
        os.close(fd)


def last_states(lines: list) -> dict:
    """{delivery id: its last state} from a journal's lines, in the order the deliveries were first seen."""
    out: dict = {}
    for line in lines:
        if isinstance(line.get("id"), str) and line.get("state") in STATES:
            out[line["id"]] = line["state"]
    return out


def cut_off(lines: list) -> bool:
    """Does a journal hold a turn that was cut off and that no prompt has told the station of since? A turn is
    cut off by whatever wrote `interrupted`: a controller that found it so in the history, and one that ended
    it itself on being stopped (a restart, a stop), which the controller after it finds nothing of when it
    attaches. The prompt sent next carries the word (`copilot_controller.preface`), so the first `sent` after
    it settles that; when that prompt turns out never to have arrived (it is put back in line), the word is
    owed again. A turn that went on after all and ended (a request in it was answered) owes none."""
    owed = told = ""
    for line in lines:
        ref, what = line.get("id"), line.get("state")
        if not isinstance(ref, str) or what not in STATES:
            continue
        if what == "interrupted":
            owed, told = ref, ""
        elif what == "done" and ref == owed:
            owed = ""
        elif what == "sent" and owed:
            owed, told = "", ref
        elif what == "requeued" and ref == told:
            owed, told = ref, ""
    return bool(owed)


def pending(paths: CrewPaths, station: str) -> list:
    """The files of the deliveries that wait to be taken, in the order they were handed over."""
    try:
        names = sorted(n for n in os.listdir(_file(paths, station, "inbox")) if n.endswith(".json"))
    except OSError:
        return []
    return [_file(paths, station, "inbox") / n for n in names]


def hand(paths: CrewPaths, station: str, text: str, kind: str = "", *, delivery: str = "", first: bool = False,
         keys: list | None = None) -> str:
    """Leave `text` for the station as its next turn, after whatever waits already; returns the delivery's id.
    The file appears whole (written beside the inbox, then renamed in), so a controller never takes half of
    one. Dies when the station has no folder yet (it was never started on Copilot). `delivery` is an id the
    caller chose (so it can tell later whether this very delivery was handed over); `first` puts it ahead of
    what waits (TR-1885: the one prompt that carries a station on after a limit); `keys` are the wake keys
    the delivery carries (the watch's, idle_wake), for `on_its_way` to find."""
    if not str(text or "").strip():
        raise CrewError(f"nothing to hand to {station}")
    base = folder(paths, station)
    if not base.is_dir():
        raise CrewError(f"{station} was never started on {cp.TITLE}: there is nowhere to leave its work")
    inbox = base / "inbox"
    inbox.mkdir(exist_ok=True)
    delivery = delivery or uuid.uuid4().hex[:16]
    seq = 0 if first else time.time_ns()
    name = f"{seq:020d}-{delivery}.json"
    tmp = base / f".{name}.tmp"
    doc = {"id": delivery, "text": text, "kind": kind, "at": state.utc_stamp(), "seq": seq}
    if keys:
        doc["keys"] = [str(k) for k in keys]
    state.write_json(tmp, doc, mode=0o600)
    journal_note(paths, station, delivery, "queued", kind=kind)
    os.replace(tmp, inbox / name)
    return delivery


DELIVERIES_LOCK = "deliveries.lock"


@contextlib.contextmanager
def deliveries(paths: CrewPaths, station: str):
    """Held while a delivery moves between inbox/ and taken/ (`take`, `requeue`) and while `hand_once` looks for
    one and hands it (flock on deliveries.lock, waited for: it is held for file operations only), so a look
    never finds a delivery in neither place because it moved between the two reads. Never taken by `hand`, so
    `hand_once` may hand under it. A station with no folder has nothing to move, so there is nothing to hold."""
    base = folder(paths, station)
    if not base.is_dir():
        yield
        return
    fd = os.open(base / DELIVERIES_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        copilot_os.lock(fd)
        yield
    finally:
        try:
            copilot_os.unlock(fd)
        finally:
            os.close(fd)


def on_its_way(paths: CrewPaths, station: str, tag: str = "", key: str = "") -> bool:
    """Whether a delivery whose id starts with `tag`, or that carries the wake key `key` (`hand`'s `keys`), is on
    its way to the station: waiting in its inbox, or taken by its controller and not done. The journal alone does not say so: `hand` notes a delivery queued
    before its file is in the inbox, so a hand-over that failed in between leaves a `queued` line and nothing
    to take. A delivery is taken by moving its file to `taken/` before that is noted, so a taken one always
    has its file somewhere while it still reads `queued`. Read under `deliveries`, so a take or a requeue
    cannot move the file from where it is not looked for yet to where it was looked for already."""
    def carries(doc) -> bool:
        return bool(key) and isinstance(doc, dict) and isinstance(doc.get("keys"), list) and key in doc["keys"]

    for p in pending(paths, station):
        if (tag and f"-{tag}" in p.name) or carries(state.read_json(p, None)):
            return True
    taken = folder(paths, station) / "taken"
    for d, st in last_states(journal(paths, station)).items():
        if st in ("done", "interrupted"):
            continue
        doc = state.read_json(taken / f"{d}.json", None) if key else None
        if not ((tag and d.startswith(tag)) or carries(doc)):
            continue
        if st in ("taken", "sent") or (taken / f"{d}.json").exists():
            return True
    return False


def hand_once(paths: CrewPaths, station: str, text: str, kind: str, tag: str, key: str = "", after=None,
              needed=None) -> str:
    """Hand `text` as a delivery whose id starts with `tag` (and that carries the wake key `key`, when given),
    unless one is on its way already (`on_its_way`, by `tag` or `key`): the look and the hand-over as one step
    under `deliveries`, so of every caller that hands the same thing (two commands at once, the watch and a
    command) and every take and requeue of a controller, the look sees the line as it stands. `needed`, when
    given, is asked next, under the lock too, whether it is still to be handed at all: one handed and done
    since the caller decided to hand it is not on its way any more, and may have done what this would ask
    (the takeover asks Tares whether the project is still being released). `after`, when given, is called once
    it is handed, still under the lock (the takeover marks the watch's wake told there). Returns the new
    delivery's id, or "" when one was on its way or it is not needed."""
    with deliveries(paths, station):
        if on_its_way(paths, station, tag, key):
            return ""
        if needed is not None and not needed():
            return ""
        delivery = hand(paths, station, text, kind=kind, delivery=tag + uuid.uuid4().hex[:8], keys=[key] if key else None)
        if after is not None:
            after()
        return delivery


def take(paths: CrewPaths, station: str, path: Path):
    """Take one waiting delivery for the calling controller: its document, or None when another controller took
    it first. One rename, so of two controllers that try, one gets it; made under `deliveries`."""
    with deliveries(paths, station):
        return _take(paths, station, path)


def _take(paths: CrewPaths, station: str, path: Path):
    taken = _file(paths, station, "taken")
    taken.mkdir(exist_ok=True)
    doc = state.read_json(path, None)
    if not isinstance(doc, dict) or not isinstance(doc.get("id"), str):
        try:
            os.replace(path, taken / f"unreadable-{path.name}")   # out of the way: it would stop the line for good
        except OSError:
            pass
        return None
    try:
        os.rename(path, taken / f"{doc['id']}.json")
    except OSError:
        return None
    return doc


def requeue(paths: CrewPaths, station: str, delivery: str) -> bool:
    """Put a taken delivery back in line, in the place it had (ahead of what was handed over after it): it
    never reached the session. Made under `deliveries`."""
    with deliveries(paths, station):
        return _requeue(paths, station, delivery)


def _requeue(paths: CrewPaths, station: str, delivery: str) -> bool:
    src = _file(paths, station, "taken") / f"{delivery}.json"
    inbox = _file(paths, station, "inbox")
    inbox.mkdir(exist_ok=True)
    doc = state.read_json(src, None)
    seq = doc.get("seq") if isinstance(doc, dict) and isinstance(doc.get("seq"), int) else 0
    try:
        os.rename(src, inbox / f"{seq:020d}-{delivery}.json")
    except OSError:
        return False
    return True


# ---------- calls whose outcome is not known ----------


def unknown(paths: CrewPaths, station: str) -> list:
    return copilot_guard.read_unknown(paths.station_file(station, copilot_guard.UNKNOWN))


def _shell_exit(data: dict):
    shell = data.get("shellExecution")
    return shell.get("exitCode") if isinstance(shell, dict) else None


def unknown_from(events: list) -> list:
    """The tool calls a session's history shows as started and never ended, or ended as interrupted: what may
    have run in part. `events` is the history as `copilot_sdk` gives it. Calls that only read are left out, and
    so is a call the guard refused (it never ran), and one that still waited for permission: a call runs only
    once every request made for it was approved (TR-1884), so one with a request that was not never ran. Pure."""
    started: dict = {}
    ended: dict = {}
    requests: dict = {}    # request id -> [the call it was made for, was it approved]
    for e in events:
        data = e.get("data") if isinstance(e, dict) else None
        if not isinstance(data, dict):
            continue
        if e.get("type") == "permission.requested":
            asked = data.get("permissionRequest") if isinstance(data.get("permissionRequest"), dict) else {}
            requests[data.get("requestId")] = [asked.get("toolCallId") or data.get("toolCallId"), False]
            continue
        if e.get("type") == "permission.completed":
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            held = requests.setdefault(data.get("requestId"), [data.get("toolCallId"), False])
            held[1] = str(result.get("kind") or "").startswith("approved")
            continue
        call = data.get("toolCallId")
        if not isinstance(call, str) or not call:
            continue
        if e.get("type") == "tool.execution_start":
            started[call] = data
        elif e.get("type") == "tool.execution_complete":
            ended[call] = data
    never_ran = {call for call, approved in requests.values() if call and not approved}
    rows = []
    for call, data in started.items():
        tool = str(data.get("toolName") or "")
        if tool in READ_ONLY or call in never_ran:
            continue
        end = ended.get(call)
        if end is not None:
            code = (end.get("error") or {}).get("code") if isinstance(end.get("error"), dict) else None
            if end.get("success") is True or code != "interrupted":
                continue   # it ended, or was refused: its outcome is known
        args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
        command = args.get("command") if isinstance(args.get("command"), str) else ""
        rows.append({"call": call, "tool": tool, "command": command[:4096],
                     "cwd": str(args.get("cwd") or data.get("workingDirectory") or "")})
    return rows


def note_unknown(paths: CrewPaths, station: str, found: list) -> list:
    """Add `found` to the station's unknown calls (one row a call); the rows that are new. A call that was
    settled before (`reconcile`) is not added again: the history shows it as interrupted for ever."""
    rows = unknown(paths, station)
    settled = state.read_json(paths.station_file(station, "copilot.settled.json"), None)
    seen = {x.get("call") for x in rows} | set(settled if isinstance(settled, list) else [])
    new = [r for r in found if r["call"] not in seen]
    if new:
        state.write_json(paths.station_file(station, copilot_guard.UNKNOWN), rows + new, mode=0o600)
        for r in new:
            state.event("outcome-unknown", station, (r["command"] or r["tool"] or r["call"])[:300], paths=paths)
    return new


def reconcile(paths: CrewPaths, station: str, ref: str, verdict: str, words: str) -> dict:
    """Take one call off the station's unknown calls, by its call id: what `tares factory outcome` does. Dies
    when there is no such call, the verdict is not one, or the account is empty."""
    rows = unknown(paths, station)
    at = next((i for i, r in enumerate(rows) if r.get("call") and r.get("call") == str(ref)), -1)
    if at < 0:
        named = ", ".join(str(r.get("call")) for r in rows) or "none"
        raise CrewError(f"{station} has no call {ref} with an unknown outcome; name it by its call id ({named})")
    if verdict not in ("done", "not-done"):
        raise CrewError("say what you found: done (it had done its work) or not-done (it had not)")
    if not str(words or "").strip():
        raise CrewError("say what you looked at and what you found, in a sentence")
    row = rows.pop(at)
    state.write_json(paths.station_file(station, copilot_guard.UNKNOWN), rows, mode=0o600)
    settled = state.read_json(paths.station_file(station, "copilot.settled.json"), None)
    settled = (settled if isinstance(settled, list) else []) + [row["call"]]
    state.write_json(paths.station_file(station, "copilot.settled.json"), settled[-500:], mode=0o600)
    state.event("outcome-reconciled", station,
                f"{verdict}: {row.get('command') or row.get('tool') or row.get('call')} | {' '.join(str(words).split())}"[:500],
                paths=paths)
    return row


unknown_note = codex_station.unknown_note


# ---------- the controller, as a process ----------


def controller_command(station: str) -> list:
    return [sys.executable, "-m", "tares.crew", "_copilot-controller", station]


def _started(pid, launched: int) -> bool:
    """Is `pid` the controller `launched` is: that process, or on Windows its child. A venv's python.exe on
    Windows is a launcher that runs the real interpreter as a child, and the controller writes that one's pid
    (TR-1961), as the watch's pid file does (watch.claim_pidfile)."""
    if not pid or pid == launched:
        return bool(pid)
    if not copilot_os.windows():
        return False
    try:
        return psutil.Process(pid).ppid() == launched
    except (psutil.Error, OSError):
        return False


def _end_launched(proc, grace: float, sleep) -> None:
    """End a controller that did not attach (`proc`, the Popen that started it): on Windows its launcher's
    children first, which outlive the launcher. They are ended through the psutil.Process objects the listing
    gave, which refuse a pid that another process has taken since (psutil raises NoSuchProcess), never by their
    bare pid; and the launcher through its own Popen handle."""
    if not copilot_os.windows():
        _end(proc.pid, grace, sleep)
        return
    kids = []
    with contextlib.suppress(psutil.Error, OSError):
        kids = psutil.Process(proc.pid).children()
    asked = []   # only these are waited for: a pid taken since is another process's, and none of this one's
    for kid in kids:
        with contextlib.suppress(psutil.Error, OSError):
            kid.terminate()
            asked.append(kid)
    with contextlib.suppress(psutil.Error, OSError):
        _, alive = psutil.wait_procs(asked, timeout=grace)
        for kid in alive:
            with contextlib.suppress(psutil.Error, OSError):
                kid.kill()
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5.0)


def start_controller(paths: CrewPaths, station: str, env: dict | None = None, *, wait: float = ATTACH_WAIT,
                     sleep=time.sleep) -> int:
    """Start the station's controller, detached, and wait until it is attached to the station's session.
    Returns its pid. Dies (CrewError) when it ends first or does not attach in `wait` seconds, with what it
    said; a controller that did not attach is ended. A station that has one attached already is left alone."""
    if controller_attached(paths, station):
        return int(controller(paths, station).get("pid") or 0)
    stop_controller(paths, station, sleep=sleep)   # one that hangs, or is attached to a server that is gone
    base = folder(paths, station)
    base.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ if env is None else env)
    env["FACTORY_CREW_HOME"] = str(paths.raw)
    # the crew's own process, not one of the station whose command asked for this start (an orchestrator that
    # spawns or revives): with that station's name on it, a stop of that station would end it as a leftover
    for name in ("FACTORY_STATION", "FACTORY_ROLE", "FACTORY_PARENT"):
        env.pop(name, None)
    log = base / "controller.log"
    before = controller(paths, station).get("epoch")
    copilot_os.forget_stop(base)   # a request to leave that an earlier controller never read is not this one's
    with open(log, "ab") as out:
        try:
            proc = subprocess.Popen(controller_command(station), stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, env=env, cwd=str(base), **copilot_os.detached())
        except OSError as e:
            raise CrewError(f"could not start the controller of {station}: {e}") from None
    deadline = time.monotonic() + wait
    while True:
        doc = controller(paths, station)
        if doc.get("epoch") != before and doc.get("attached") and _started(doc.get("pid"), proc.pid):
            return int(doc["pid"])
        code = proc.poll()
        if code is not None:
            why = str(controller(paths, station).get("why") or "") or _tail(log)
            raise CrewError(f"the controller of {station} ended as it started (exit {code}): {why}")
        if time.monotonic() > deadline:
            _end_launched(proc, STOP_GRACE, sleep)
            raise CrewError(f"the controller of {station} did not attach to its session in {wait:g} s; see {log}")
        sleep(0.1)


def _tail(path: Path, lines: int = 6) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " | ".join(text.strip().split("\n")[-lines:])


def _end(pid: int, grace: float, sleep, asked: bool = False) -> bool:
    """SIGTERM, then SIGKILL after `grace` seconds. True when it ended on being asked. On Windows SIGTERM ends it
    at once (copilot_os): `asked` says it was asked another way already (copilot_os.ask_to_stop), and it is
    given `grace` seconds to leave before it is ended."""
    if asked and codex_station._gone(pid, grace, sleep):
        return True
    for i, sig in enumerate(copilot_os.stop_signals()):
        try:
            os.kill(pid, sig)
        except OSError:
            return i == 0 and not asked
        if codex_station._gone(pid, grace if i == 0 else 5.0, sleep):
            return i == 0 and not asked and len(copilot_os.stop_signals()) > 1
    return False


def stop_controller(paths: CrewPaths, station: str, *, grace: float = STOP_GRACE, sleep=time.sleep) -> bool:
    """End the station's controller. Asked first (SIGTERM): it ends the running turn, leaves the session and
    says so. True when one ran."""
    doc = controller(paths, station)
    if not _same_process(doc) or not lease_held(paths, station):
        return False
    asked = copilot_os.windows()
    if asked:   # Windows has no signal that asks (copilot_os): the controller looks for this file
        copilot_os.ask_to_stop(folder(paths, station), doc["pid"])
    _end(doc["pid"], grace, sleep, asked=asked)
    return True


# ---------- what a station leaves running ----------


def _children_file(paths: CrewPaths, station: str) -> Path:
    return paths.station_file(station, "copilot.children")


def note_children(paths: CrewPaths, station: str) -> None:
    """Write down what runs under the station's server now (each process's id and start time), so that what
    outlives the server can be told from any other process afterwards. The watch does this every round, and a
    stop right before it ends the server. Never fails."""
    rec = info(paths, station)
    if not _same_process(rec):
        return
    try:
        seen = psutil.Process(rec["pid"]).children(recursive=True)
    except (psutil.Error, OSError):
        return
    # one written down before stays written down while it runs, with what runs under it: a command that
    # outlives its shell is handed to the system's first process, and the next look under the server misses it
    earlier = state.read_json(_children_file(paths, station), None)
    for row in earlier if isinstance(earlier, list) else []:
        try:
            pid, born = row
            p = psutil.Process(pid)
            if p.status() != psutil.STATUS_ZOMBIE and abs(p.create_time() - born) <= codex_station.BORN_SLACK:
                seen.append(p)
                seen.extend(p.children(recursive=True))
        except (psutil.Error, OSError, TypeError, ValueError):
            continue
    rows = {}
    for p in seen:
        try:
            rows[p.pid] = p.create_time()
        except (psutil.Error, OSError):
            continue
    rows = [[pid, born] for pid, born in rows.items()]
    try:
        state.write_json(_children_file(paths, station), sorted(rows), compact=True)
    except (OSError, ValueError, CrewError):
        pass


def leftovers(paths: CrewPaths, station: str) -> list:
    """The processes the station started that still run, apart from its server and its controller: what
    `note_children` wrote down and what runs under those, and every process whose environment says it is this
    station's (the server hands its environment to each command). Never this process or the ones above it."""
    mine = {os.getpid()}
    try:
        mine.update(p.pid for p in psutil.Process().parents())
    except (psutil.Error, OSError):
        pass
    for rec in (info(paths, station), controller(paths, station)):
        if _same_process(rec):
            mine.add(rec["pid"])
    found = {}
    rows = state.read_json(_children_file(paths, station), None)
    for row in rows if isinstance(rows, list) else []:
        try:
            pid, born = row
            p = psutil.Process(pid)
            if p.status() != psutil.STATUS_ZOMBIE and abs(p.create_time() - born) <= codex_station.BORN_SLACK:
                found[p.pid] = p
                found.update({c.pid: c for c in p.children(recursive=True)})
        except (psutil.Error, OSError, TypeError, ValueError):
            continue
    for p in psutil.process_iter():
        if p.pid in mine or p.pid in found:
            continue
        try:
            if p.status() != psutil.STATUS_ZOMBIE and codex_station._marked(p.environ(), paths, station):
                found[p.pid] = p
        except (psutil.Error, OSError):   # not ours to read, or gone meanwhile
            continue
    return [p for pid, p in sorted(found.items()) if pid not in mine]


def end_leftovers(paths: CrewPaths, station: str, *, grace: float = STOP_GRACE) -> list:
    """End what `leftovers` finds: SIGTERM, then SIGKILL for what is still there after `grace` seconds. Call it
    only when the station's server is not running. Returns the programs' names, and records an event when
    there were any."""
    found = leftovers(paths, station)
    if not found:
        return []
    names = sorted({codex_station._name(p) for p in found})
    for sig in copilot_os.stop_signals():
        for p in found:
            try:
                p.send_signal(sig)
            except (psutil.Error, OSError):
                pass
        _, found = psutil.wait_procs(found, timeout=grace)
        if not found:
            break
    _children_file(paths, station).unlink(missing_ok=True)
    state.event("left-behind", station, f"{len(names)} program(s) ended: {', '.join(names)}"[:200], paths=paths)
    return names


# ---------- stopping ----------


def stop_server(paths: CrewPaths, station: str, *, grace: float = STOP_GRACE, sleep=time.sleep) -> bool:
    """End the station's server and remove its token. True when one ran."""
    rec = info(paths, station)
    ran = _same_process(rec)
    if ran:
        _end(rec["pid"], grace, sleep)
    token_file(paths, station).unlink(missing_ok=True)
    return ran


def end_started(paths: CrewPaths, station: str, pid, born, *, grace: float = STOP_GRACE, sleep=time.sleep) -> bool:
    """End the server a start has just made, by what making it returned (its process id and start time), for a
    start that could not write the station's record: the record then names no server, or an earlier one, and
    `stop` would not find this one, nor would the watch. Only that process is ended, and only while it is
    still that process; then what it had started (its children as they are now, and every process whose
    environment says it is this station's), and its token is removed. Call it only when no other server of
    the station runs. True when the server ran."""
    rec = {"pid": pid, "born": born}
    ran = _same_process(rec)
    under = []
    if ran:
        try:
            under = psutil.Process(pid).children(recursive=True)
        except (psutil.Error, OSError):
            under = []
        _end(pid, grace, sleep)
    token_file(paths, station).unlink(missing_ok=True)
    for sig in copilot_os.stop_signals():
        for p in under:
            try:
                p.send_signal(sig)
            except (psutil.Error, OSError):
                pass
        _, under = psutil.wait_procs(under, timeout=grace)
        if not under:
            break
    end_leftovers(paths, station, grace=grace)
    return ran


def _record_now(paths: CrewPaths, station: str) -> None:
    """Send the station's record to Tares now (TR-1885): one look. Never fails: what Tares does not take is
    sent again by the watch's next round."""
    from . import copilot_record   # here: it imports this module
    from .client import TaresClient
    client = None
    try:
        client = TaresClient(paths, dict(os.environ))
        copilot_record.record_station(client, paths, station)
    except Exception:   # noqa: BLE001 - a stop is never kept from ending a station by its recording
        pass
    finally:
        try:
            if client is not None:
                client.close()
        except Exception:   # noqa: BLE001
            pass


def stop(paths: CrewPaths, station: str, *, grace: float = STOP_GRACE, sleep=time.sleep) -> str:
    """Stop the station: the running turn is ended (the controller is asked to, and leaves the session), then
    the server is ended, then whatever the station had started and left running. The conversation stays in
    the station's Copilot folder, for a start to carry on. Returns what was stopped, for the record."""
    note_children(paths, station)
    rec = info(paths, station)
    had_controller = stop_controller(paths, station, grace=grace, sleep=sleep)
    had_server = stop_server(paths, station, grace=grace, sleep=sleep)
    left = end_leftovers(paths, station, grace=grace)
    if not had_controller and not had_server:
        return "not running"
    _record_now(paths, station)   # what its last turn did, while the watch may be stopping too (TR-1885)
    what = f"pid {rec.get('pid')}" if had_server else "its controller"
    return what + (f", {len(left)} program(s) it left ended" if left else "")
