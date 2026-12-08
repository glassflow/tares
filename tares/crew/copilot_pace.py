"""The pace of a crew on GitHub Copilot CLI (TR-1885): the account's quota, read from a station and sent to
Tares, and what the watch's pace step does on Copilot that it does not do on Claude Code or Codex.

A crew on Copilot has no Claude plan and no Codex windows. Its limit is the Copilot account's quota, and
Copilot answers for it without asking a model (`account.getQuota`). A station's controller is connected all
the time, so it asks: when it attaches, every QUOTA_EVERY seconds, and it takes the snapshots Copilot adds to
a reply's usage. What it read last is in the station's folder (quota.json: `read_quota`, `quota_write`), with
when each quota was read. Once a round the pace step (`tares.crew.pace`) takes the newest reading of each quota
that the crew's stations have and sends them to Tares, each with its age (PUT /api/crew/copilot-limits). Tares keeps it and answers GET /api/crew/pace?runtime=github_copilot
from it and from nothing else (tares/copilot_usage.py): a Copilot crew is never paced from a Claude or a Codex
reading.

Unknown is not zero. A reading that failed keeps what was read before, with its age; one older than MAX_AGE
is not sent; when nothing is sent the reading Tares has ages, and after 30 minutes the pace is unknown, which
slows nothing and carries nothing on.

A limit reached in the middle of a turn. Copilot ends the turn with a `session.error` and the session goes
idle: the station is up, with a turn behind it that did not finish. (Run on Copilot CLI 1.0.119: a model
that answers 402 ends the turn at once, `statusCode` 402; one that answers 429 is asked five more times over
about a minute, then the turn ends with `errorType` "rate_limit".) The controller writes that down the moment
it is told (stations/<station>.copilot.limit, `limit_note`) and takes no more work for the station while the
mark is there: what waits in its inbox would only fail the same way and be lost. The pace step then carries
the station on exactly once (`limit_step`): LIMIT_WAIT after the turn ended at the earliest, and only when the
reading says no quota is full. A full quota holds the station until the reading shows room: its reset date
passed (the cell then counts it as reset), or the account was given more before that. A quota limit with no
reading, or an old one, waits: nobody knows whether there is room. A rate limit, which no quota shows, is
carried on after the wait whatever the reading, unless the reading shows a full quota. The one prompt it
hands goes ahead of whatever waits. One error is carried on once: its id is kept (`.copilot.limit.done`), so a
controller that reads the same error again in the history marks nothing.

A person's own restart of the station (`tares factory restart`) lifts the mark: they have decided. So does
turning pace off.

Standard library and the crew modules.
"""
from __future__ import annotations

import sys
import time

from . import copilot_station as cs
from . import locks, state
from .client import TaresClient, TaresHTTPError
from .codex_pace import reset_time, schedule_text
from .copilot import RUNTIME
from .errors import CrewError
from .paths import ME, CrewPaths

PACE_PATH = "/api/crew/pace?runtime=github_copilot"
LIMITS_PATH = "/api/crew/copilot-limits"
QUOTA = "quota.json"        # in the station's Copilot folder: what its controller last read of the quota
QUOTA_EVERY = 300.0         # seconds between two reads of the quota by a controller
QUOTA_WAIT = 20.0           # seconds Copilot may take to answer one
MAX_AGE = 900.0             # seconds after which a station's reading is not sent
MARK = "copilot.limit"      # stations/<station>.copilot.limit
DONE = "copilot.limit.done"   # the error that was last carried on (or lifted), so it is never marked again
LIMIT_WAIT = 900.0          # seconds after a limit ended a turn before the station is carried on, at the earliest
RESUME = "limit-resume"     # the kind of the one delivery that carries a station on
LIMIT_TYPES = ("quota", "rate_limit")
LIMIT_STATUS = (402, 429)
LIMIT_WORDS = ("quota", "rate_limit", "rate limit")


def _say(msg: str) -> None:
    print(f"{ME}: {msg}", file=sys.stderr, flush=True)


# ---------- the reading: the controller's half ----------


def quota_file(paths: CrewPaths, station: str):
    return cs.folder(paths, station) / QUOTA


def quota_read(paths: CrewPaths, station: str) -> dict:
    doc = state.read_json(quota_file(paths, station), None)
    return doc if isinstance(doc, dict) else {}


def snapshots(found) -> dict:
    """The quota snapshots in what Copilot answered, {} when it holds none. Pure."""
    if not isinstance(found, dict):
        return {}
    return {str(k): v for k, v in found.items() if isinstance(v, dict)}


def quota_write(paths: CrewPaths, station: str, found=None, error: str = "", now: float | None = None) -> dict:
    """Keep what a controller just read of the quota: `found` the snapshots, or `error` why there are none.
    A read that failed, or gave nothing, keeps the snapshots read before and their time: old is not new, and
    nothing is not zero. Returns what is kept."""
    now = time.time() if now is None else now
    doc = quota_read(paths, station)
    snaps = snapshots(found)
    if snaps:
        # each quota with when it was read: a reply's usage may carry some of them only, and the reading is
        # as old as the oldest quota in it
        old = doc.get("read") if isinstance(doc.get("read"), dict) else {}
        kept = snapshots(doc.get("snapshots"))
        read = {k: (now if k in snaps else old.get(k) if isinstance(old.get(k), (int, float)) else doc.get("at", now))
                for k in {**kept, **snaps}}
        at = min(read.values())
        doc = {"snapshots": {**kept, **snaps}, "read": read, "at": at, "taken_at": state.utc_stamp(at)}
    else:
        doc = {**doc, "error": (error or "Copilot reported no quota")[:300], "failed_at": now}
    try:
        state.write_json(quota_file(paths, station), doc, compact=True, mode=0o600)
    except OSError:
        pass
    return doc


async def read_quota(paths: CrewPaths, station: str, link) -> dict:
    """Ask Copilot for the account's quota through `link` and keep the answer. Never raises."""
    import asyncio
    try:
        found = await asyncio.wait_for(link.quota(), QUOTA_WAIT)
    except Exception as e:  # noqa: BLE001 - a read that failed is said, with what was read before kept
        return quota_write(paths, station, None, f"{type(e).__name__}: {e}")
    return quota_write(paths, station, found)


# ---------- the reading: the watch's half ----------


def _copilot_stations(paths: CrewPaths) -> list:
    return [n for n, row in state.stations_load(paths).items()
            if isinstance(row, dict) and row.get("status") == "active" and row.get("runtime") == RUNTIME]


def take(paths: CrewPaths, now: float | None = None) -> dict | None:
    """The account's quota as the crew's stations last read it: {quota, ages, age_s, taken_at, station}. Each
    quota is the newest reading of it that any station has and that is younger than MAX_AGE, whatever else that
    station holds: a station that just read the premium requests may still hold a chat quota it read minutes
    ago, and that does not make its premium reading old. `ages` says how long ago each quota was read, in
    seconds with their fraction, which Tares takes off its own clock: a reading sent again is as old as it is,
    not as new as its arrival, and two crews' readings a moment apart stay in their order. `age_s` is the oldest
    of them (what a Tares that knows no `ages` dates the whole reading by) and `station` the one that read
    last. None when no station has one: nothing is then sent, and Tares says the reading is missing or old,
    never that the account has room."""
    now = time.time() if now is None else now
    best: dict = {}   # quota -> (when it was read, the snapshot, the station)
    for s in _copilot_stations(paths):
        doc = quota_read(paths, s)
        read = doc.get("read") if isinstance(doc.get("read"), dict) else {}
        for name, snap in snapshots(doc.get("snapshots")).items():
            at = read.get(name, doc.get("at"))
            if not isinstance(at, (int, float)) or isinstance(at, bool) or now - at > MAX_AGE:
                continue
            if name not in best or at > best[name][0]:
                best[name] = (at, snap, s)
    if not best:
        return None
    ages = {name: round(max(now - at, 0.0), 3) for name, (at, _, _) in best.items()}
    return {"quota": {name: snap for name, (_, snap, _) in best.items()}, "ages": ages, "age_s": max(ages.values()),
            "taken_at": state.utc_stamp(min(at for at, _, _ in best.values())),
            "station": max(best.values(), key=lambda b: b[0])[2]}


_QUIET: dict = {}   # crew home -> what was said last about a reading that could not be taken or sent


def _once(paths: CrewPaths, said: str) -> None:
    if _QUIET.get(str(paths.home)) != said:
        _QUIET[str(paths.home)] = said
        _say(said)


def refresh(client: TaresClient, paths: CrewPaths) -> str:
    """Send the newest reading of the account's quota to Tares. "sent", or why not: "no reading" (no station
    has a fresh one), "tares off", "not sent". Never raises: a round goes on without a new reading."""
    if not client.tares_on():
        return "tares off"
    reading = take(paths)
    if reading is None:
        if _copilot_stations(paths):
            _once(paths, "no station has a fresh reading of the Copilot account's quota; the pace goes on from the "
                         "last one until it is 30 minutes old, and is unknown after that")
        return "no reading"
    try:
        client.tares_http("PUT", LIMITS_PATH, {k: reading[k] for k in ("quota", "taken_at", "age_s", "ages")})
    except TaresHTTPError:
        _once(paths, "could not send the Copilot account's quota to Tares; trying again next round")
        return "not sent"
    _QUIET.pop(str(paths.home), None)
    return "sent"


def forget() -> None:
    _QUIET.clear()


# ---------- a limit reached in the middle of a turn ----------


def limit_of(event) -> dict | None:
    """{error, kind, message} when `event` is a `session.error` that says the account's limit ended the turn,
    else None. `kind` is "quota" or "rate_limit". Pure."""
    if not isinstance(event, dict) or event.get("type") != "session.error":
        return None
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    kind = str(data.get("errorType") or "")
    code = data.get("statusCode")
    words = " ".join(str(data.get(k) or "") for k in ("providerErrorCode", "providerErrorType")).lower()
    if kind not in LIMIT_TYPES:
        if code not in LIMIT_STATUS and not any(w in words for w in LIMIT_WORDS):
            return None
        kind = "rate_limit" if code == 429 or "rate" in words else "quota"
    return {"error": str(event.get("id") or ""), "kind": kind,
            "message": " ".join(str(data.get("message") or "").split())[:300]}


def last_limit(history: list) -> dict | None:
    """The limit that ended the session's newest turn, when nothing was said to the station after it. Pure."""
    hit = None
    for e in history:
        if not isinstance(e, dict):
            continue
        if e.get("type") == "user.message":
            hit = None
        elif e.get("type") == "session.error":
            hit = limit_of(e)
    return hit


def mark_file(paths: CrewPaths, station: str):
    return paths.station_file(station, MARK)


def mark_read(paths: CrewPaths, station: str) -> dict | None:
    doc = state.read_json(mark_file(paths, station), None)
    return doc if isinstance(doc, dict) and doc.get("error") else None


def _mark_write(paths: CrewPaths, station: str, doc: dict) -> None:
    state.write_json(mark_file(paths, station), doc, compact=True)


def _done(paths: CrewPaths, station: str) -> str:
    try:
        return paths.station_file(station, DONE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def limit_note(paths: CrewPaths, station: str, hit: dict | None, delivery: str = "", now: float | None = None) -> bool:
    """The controller's: a limit ended a turn of the station. Writes the mark, once for one error; True when
    it wrote one."""
    if not hit or not hit.get("error"):
        return False
    # the mark first, then the error last carried on: `release` writes that one before it removes the mark, so
    # an error that is being lifted this moment is seen in one of the two
    mark = mark_read(paths, station)
    if (mark and mark.get("error") == hit["error"]) or hit["error"] == _done(paths, station):
        return False
    now = time.time() if now is None else now
    try:
        _mark_write(paths, station, {"error": hit["error"], "kind": hit["kind"], "message": hit["message"],
                                     "delivery": delivery, "at": now, "until": None, "seen": False})
    except OSError:
        return False
    return True


def release(paths: CrewPaths, station: str, why: str = "") -> bool:
    """Lift the mark without carrying the station on: its error is kept as done, so it is not marked again.
    True when there was one."""
    mark = mark_read(paths, station)
    if not mark:
        return False
    try:
        state.atomic_write_text(paths.station_file(station, DONE), f"{mark['error']}\n")
        mark_file(paths, station).unlink()
    except OSError:
        return False
    if why:
        state.event("limit-lifted", station, why, paths=paths)
    return True


def held(paths: CrewPaths, station: str) -> str:
    """Why the station takes no work now, "" when it does: the account's limit ended its last turn."""
    mark = mark_read(paths, station)
    return f"the account's limit ended its last turn ({mark.get('kind')})" if mark else ""


def limit_prompt(client: TaresClient) -> str:
    """For a station whose turn the limit ended, and which is still up."""
    from . import lifecycle
    return ("Your last turn was ended by the account's limit, which has room again. Nothing was lost but that turn. "
            f"Check what it had done before you repeat anything, {lifecycle.REPORT_READ} and your work on Tares, "
            f"{schedule_text(client)}, then carry on.")


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))


@locks.scoped   # the station's lock goes with the prompt it is handed
def limit_step(client: TaresClient, paths: CrewPaths, s: str, reading, *, now: float | None = None) -> bool:
    """One round for one Copilot station (see the module's note). True when the station is held for a limit
    that ended its turn, or was just carried on after it: the caller then tells it nothing else this round.

    Every look at the mark that decides something, and every change to it, is under the station's lock. Two
    rounds at once (two watches of one crew) would else each read a mark with no delivery in it and each choose
    one of their own, and the station would be carried on twice for the one error."""
    if mark_read(paths, s) is None:
        return False
    try:
        locks.station_lock(s, paths)
    except (CrewError, OSError):
        return True   # another command is at work on it (another round, a person's restart): it is theirs this round
    mark = mark_read(paths, s)
    if mark is None:
        return True   # lifted while this round waited: whoever lifted it has said what there was to say
    if reading.state == "off":
        release(paths, s, "pace is off")
        return False
    now = time.time() if now is None else now
    until = reset_time(reading, now) if reading.state == "active" else None
    if not mark.get("seen"):
        when = f", which resets {_stamp(until)}" if until else ""
        state.event("limit", s, f"a turn ended at the account's limit ({mark.get('kind')}){when}: "
                                f"{mark.get('message')}"[:400], paths=paths)
        _say(f"the account's limit ended a turn of {s}{when}; its work is kept, it takes no more until it is carried "
             "on, once, when the account has room")
        mark["seen"] = True
        mark["until"] = until
        _mark_write(paths, s, mark)
    elif until is not None and (mark.get("until") is None or until > mark["until"]):
        mark["until"] = until   # the limit that holds it resets later than was known
        _mark_write(paths, s, mark)
    if reading.closed:
        return True   # a quota is full: until its reset date passes, or the reading shows room before that
    if reading.state != "active" and mark.get("kind") != "rate_limit":
        if not mark.get("said"):
            mark["said"] = True
            _mark_write(paths, s, mark)
            _say(f"{s} is not carried on yet: there is no reading of the Copilot account's quota to say it has room. "
                 f"`{ME} restart {s} \"<prompt>\"` hands it its next prompt whatever the quota")
        return True
    if now < float(mark.get("at") or now) + LIMIT_WAIT or state.halted(paths):
        return True
    if not cs.is_alive(paths, s):
        return True   # the revive step brings it back first; the mark keeps
    # one prompt, once: its id is written in the mark before it is handed over, so a round that dies in
    # between hands the same delivery, never a second one
    delivery = str(mark.get("resume") or "")
    if not delivery:
        import uuid
        delivery = uuid.uuid4().hex[:16]
        mark["resume"] = delivery
        _mark_write(paths, s, mark)
    try:
        # handed over already when it waits in the inbox, or was taken since. The journal alone does not say:
        # `queued` is written before the file is in the inbox, and a round may have died in between. The
        # controller takes nothing while the mark is there, so a delivery that is only `queued` and not in the
        # inbox was never handed over.
        last = cs.last_states(cs.journal(paths, s)).get(delivery)
        waits = any(p.name.endswith(f"-{delivery}.json") for p in cs.pending(paths, s))
        if not waits and last in (None, "queued"):
            client.say(f"pacing: the account has room again; carrying {s} on in the same conversation")
            cs.hand(paths, s, limit_prompt(client), kind=RESUME, delivery=delivery, first=True)
    except (CrewError, OSError) as e:
        client.say(f"could not carry {s} on after the limit ({e}); will try again next round")
        return True
    release(paths, s)
    state.event("pace", s, "resumed after the account's limit", paths=paths)
    return True
