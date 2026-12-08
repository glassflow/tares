"""Messages between the stations of a crew on GitHub Copilot CLI (TR-1886).

A Copilot station has no tool of its own to message another station, as a Codex station has none: the
factory carries the message, through the crew's mailbox (`codex_mail`, TR-1599: the same queue, the same
notes, the same words around a message). What is Copilot's own:

  sending    the station calls the Tares MCP tool `send_to_station(to, message)` (Copilot lists it as
             `tares-send_to_station`). Tares checks the call and answers that it is queued; it stores nothing.
  collecting the call is read from the station's record (`copilot_record`: every event its controllers were
             told, and what the session's history held that none was told), not from a running server. So a
             station that is stopped, or whose controller or server died under the call, loses nothing it
             sent: the record is on disk, and the controller that attaches next writes what was missed. The
             sender is the station whose record holds the call. A call counts when Copilot says it went
             through and Tares answered it as queued. The message's id is made of the conversation and the
             call (`message_id`), so a call read again is the same message: it is queued once (`taken`).
  delivery   every message waiting for a station that is up and between turns is handed over as one turn, in
             the station's inbox (`copilot_station.hand`), behind whatever waits there. A station in a turn,
             waiting for its person, held at the account's limit or not reaching Tares gets it afterwards; a
             stopped one after the watch has brought it back.
  delivered  a message counts as delivered once Copilot has it, not once it is in the inbox: the inbox is the
             controller's, and a turn waiting there may never be sent (the station does not reach Tares, is
             held, is stopped, is retired). The batch is written to the `handing` note before the turn is
             handed, and the note stays until the station's journal says where the turn went (`standing`):
             `done`, or cut off with the turn in Copilot's history, and its messages are noted in `done`;
             still in the inbox, taken or being sent, and the round looks again next time (nothing more is
             handed to the station meanwhile); cut off with nothing that says Copilot got it (the station's
             record holds no such turn), and the batch is handed again, as a new turn. A station retired
             with a batch that Copilot never got has it taken out of its inbox, and each sender is told.
  once       the delivery's id is made of the messages' ids and of how often the batch was handed. A round
             that finds a `handing` left by one that did not finish asks the same journal: the turn never
             reached the inbox, and it is handed under the same id; anything else, and it was handed. A
             restart of the watch, of the controller or of the station between any two of these steps
             delivers each message once.
  identity   as for Codex: the turn names each message's sender and says it is a station's message, never
             the person's answer or consent. An approval is answered on the desk only (`copilot_asks`).

A message to a station that is not one of the crew, is retired or is not on Copilot is not delivered, and its
sender is told so by the same route. A station retired with mail waiting sends each sender a note that its
message was not delivered.

  retiring   a message is put in a station's mailbox, and a retired station's mailbox is closed, under the
             mailbox's own lock (`_mailbox`, a flock held for those file operations only): a retire writes
             the `closed` note there before it takes what waits (`bounce`), and `post` looks for the note
             there. (The station's row is not what closes it: stations.json is read and written whole, with
             no lock of its own, so a row written by another command at that moment could say it is active
             again.) So a message that is on its way while its recipient is retired is either in the mailbox
             when it is emptied, and goes back to its sender, or it finds the mailbox closed, and its
             sender is told so: once either way, and never left in a retired station's mailbox. A start of
             the station under its name opens the mailbox again (`reopen`). No mailbox
             lock is held while another is taken (a note to a sender is posted after the retired station's
             mailbox is let go), so two stations that message each other, or are retired at once, cannot
             wait on one another. A message that is in a retired station's mailbox all the same (one that
             arrived before this was so, a retire that died half way) is sent back by the next round, which
             asks under the station's lock whether it is still retired: one started again since the round
             began keeps its mail.
  replay     a look that queued a message and died before it noted the call as taken reads the call again.
             The message is in its recipient's mailbox (`_there`), so it is noted and nothing else: whether
             it was delivered, or went back when its recipient was retired, was said once already.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os

from . import codex_mail as box
from . import copilot_record, locks, proc, state
from . import copilot_station as cs
from .errors import CrewError, StationLockedError
from .paths import ME, CrewPaths

TOOL = box.TOOL
SERVER = box.SERVER
READ = "copilot.mail.read"   # {offset, open}: how far the station's record was read for its mail, and the
#                              calls whose start was read and whose end was not yet
KIND = "mail"
OPEN_KEPT = 50   # calls whose start was read and whose end was not, kept from one look to the next


def message_id(session: str, call: str) -> str:
    """The id of the message a call sent: the same for the same call of the same conversation, whoever reads it."""
    return "cm-" + hashlib.sha1(f"{session}:{call}".encode()).hexdigest()[:14]


def delivery_id(ids: list, again: int = 0) -> str:
    """The id of the turn that hands these messages over: the same for the same messages handed the same
    time (`again` counts the times the batch was handed anew, after a turn Copilot never got)."""
    return "mail-" + hashlib.sha1("\n".join([*ids, *([f"again:{again}"] if again else [])]).encode()).hexdigest()[:16]


# ---------- collecting ----------


def _queued(output) -> bool:
    """Did Tares answer the call as queued? Copilot hands a tool's JSON text on rewritten (no spaces), so the
    answer is read as JSON, not looked for as text."""
    try:
        doc = json.loads(output) if isinstance(output, str) else None
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("queued") is True


def calls(lines: list, open_calls: dict) -> list:
    """The `send_to_station` calls that ended in `lines` (the record's lines, in order) and that Tares answered
    as queued: [{id, to, text}]. `open_calls` ({session:call: {to, text}}) holds the calls whose start was read
    and whose end was not; it is changed in place, so a call that starts in one look and ends in the next is
    found. Pure but for that."""
    out = []
    for line in lines:
        data = line.get("data") if isinstance(line.get("data"), dict) else {}
        call, sid = str(data.get("toolCallId") or ""), str(line.get("s") or "")
        if not call:
            continue
        key = f"{sid}:{call}"
        if line.get("type") == "tool.execution_start":
            if data.get("mcpServerName") == SERVER and data.get("mcpToolName") == TOOL:
                args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
                open_calls[key] = {"to": str(args.get("to") or "").strip(), "text": str(args.get("message") or "").strip()}
        elif line.get("type") == "tool.execution_complete" and key in open_calls:
            sent = open_calls.pop(key)
            if data.get("success") is True and _queued(data.get("output")):
                out.append({"id": message_id(sid, call), **sent})
    return out


LOCK = "copilot.mail.lock"   # the mailbox's lock file, next to the mailbox
CLOSED = "copilot.mail.closed"   # {at, why}: the station was retired, and nothing more is put in its mailbox


@contextlib.contextmanager
def _mailbox(paths: CrewPaths, station: str):
    """The station's mailbox, held for one look at it and one change of it (flock, waited for: it is held for
    file operations only). Never taken while another mailbox is held."""
    import fcntl
    paths.stations_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.station_file(station, LOCK), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def post(paths: CrewPaths, to: str, msg: dict) -> bool:
    """Put `msg` in the mailbox of `to`, unless that station is retired or no station of the crew: asked under
    the mailbox's lock, where a retire closes it (`bounce`). True when the message is in the mailbox (now, or
    since an earlier look), False when the mailbox is closed and nothing was put there."""
    with _mailbox(paths, to):
        row = state.stations_load(paths).get(to)
        if not isinstance(row, dict) or row.get("status") == "retired" or paths.station_file(to, CLOSED).exists():
            return False
        box.queue(paths, to, msg)
        return True


def reopen(paths: CrewPaths, station: str) -> None:
    """A station that is started (again, under a name that was retired) takes messages again."""
    with _mailbox(paths, station):
        box._drop(paths.station_file(station, CLOSED))


def _there(paths: CrewPaths, word: str, ref: str) -> bool:
    """Is the message `ref` in the mailbox of the station `word` names already, whatever became of it since?
    A look that queued it and died before it noted the call as taken reads the call again: the message was
    handed to that mailbox once, and what happened to it there (it was delivered; its station was retired and
    it went back) is that mailbox's to say, not this look's."""
    from . import stations
    to = stations.station_name(word, paths) if word else ""
    if not to or not isinstance(state.stations_load(paths).get(to), dict):
        return False
    with _mailbox(paths, to):
        return any(m["id"] == ref for m in box.inbox(paths, to))


def _recipient(paths: CrewPaths, word: str) -> tuple:
    """(the station's name, "") or ("", why the message cannot go to it)."""
    from . import stations
    rows = state.stations_load(paths)
    to = stations.station_name(word, paths) if word else ""
    row = rows.get(to)
    if not isinstance(row, dict):
        return "", f"{to or '(no name)'} is not a station of this crew ({', '.join(sorted(rows)) or 'none'})"
    if row.get("status") == "retired":
        return "", f"{to} was retired"
    if not proc.on_copilot(to, paths):
        return "", f"{to} does not run on GitHub Copilot CLI"
    return to, ""


def _read(paths: CrewPaths, station: str) -> dict:
    doc = state.read_json(paths.station_file(station, READ), None)
    if not (isinstance(doc, dict) and isinstance(doc.get("offset"), int) and isinstance(doc.get("open"), dict)):
        return {"offset": 0, "open": {}}
    return {"offset": doc["offset"], "open": {str(k): v for k, v in doc["open"].items() if isinstance(v, dict)}}


def collect(paths: CrewPaths, station: str) -> int:
    """Take the station's new `send_to_station` calls from its record into the recipients' mail. The number
    taken. The caller holds the station's lock. A call is noted in `taken` when it is queued, and how far the
    record was read is kept after: a look that dies in between reads the same lines again and takes nothing
    twice."""
    read = _read(paths, station)
    lines, offset = copilot_record.read_new(paths, station, read["offset"])
    if offset < read["offset"]:
        read["open"] = {}   # the record was replaced: it is read from its start, and `taken` keeps what was taken
    if not lines and offset == read["offset"]:
        return 0
    taken = set(box._ids(paths, station, box.TAKEN))
    new = [c for c in calls(lines, read["open"]) if c["id"] not in taken]
    for c in new:
        if _there(paths, c["to"], c["id"]):
            # queued by a look that died before the note below: the recipient may have been handed it, and
            # may be retired by now. Asked first, or a message that was delivered is said not to have been
            box._note_ids(paths, station, box.TAKEN, [c["id"]])
            continue
        to, why = _recipient(paths, c["to"])
        if to and to != station and not post(paths, to, {"id": c["id"], "from": station, "at": state.utc_stamp(),
                                                         "text": c["text"]}):
            to, why = "", f"{to} was retired"   # between the look above and the mailbox: it took nothing
        if not to or to == station:
            why = why or "a station does not send itself a message; write it to your report"
            # the sender's own mailbox, whatever its row says: a station that is being retired is told nothing
            # more, and `bounce` takes a note of the factory's out of what it sends back
            with _mailbox(paths, station):
                box.queue(paths, station, {"id": c["id"] + "-undelivered", "from": box.FACTORY, "at": state.utc_stamp(),
                                           "text": f"Your message {c['id']} was not delivered: {why}. "
                                                   f"`{ME} roster` lists the stations of your crew."})
        box._note_ids(paths, station, box.TAKEN, [c["id"]])
    # a call whose end never comes (its turn was cut off) is not kept for good: the newest OPEN_KEPT are
    still_open = dict(list(read["open"].items())[-OPEN_KEPT:])
    state.write_json(paths.station_file(station, READ), {"offset": offset, "open": still_open}, mode=0o600)
    return len(new)


# ---------- delivery ----------


def _handing(paths: CrewPaths, station: str) -> dict:
    got = state.read_json(paths.station_file(station, box.HANDING), None)
    if not (isinstance(got, dict) and isinstance(got.get("ids"), list) and isinstance(got.get("prompt"), str)
            and isinstance(got.get("delivery"), str) and got["delivery"]):
        return {}
    again = got.get("again")
    return {"ids": [str(i) for i in got["ids"]], "prompt": got["prompt"], "delivery": got["delivery"],
            "again": again if isinstance(again, int) and not isinstance(again, bool) and again > 0 else 0}


GOT, COMING, NEVER, LOST = "got", "coming", "never", "lost"
RECORD_TAIL = 4_000_000   # bytes of a station's record looked through for a turn, from its end


def _last(paths: CrewPaths, station: str, delivery: str) -> dict:
    """The last line the station's journal has of the delivery; {} when it has none."""
    last = {}
    for line in cs.journal(paths, station):
        if line.get("id") == delivery and line.get("state") in cs.STATES:
            last = line
    return last


def _in_record(paths: CrewPaths, station: str, delivery: str) -> bool:
    """Does the station's record hold the turn as one Copilot took (its `user.message` carries the delivery's
    id)? The record has every event a controller was told, and what a session's history held that none was."""
    try:
        with open(copilot_record.record_file(paths, station), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - RECORD_TAIL))
            raw = f.read()
    except OSError:
        return False
    for line in raw.splitlines():
        if delivery.encode() not in line:
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        data = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else {}
        if doc.get("type") == "user.message" and data.get("clientTurnId") == delivery:
            return True
    return False


def standing(paths: CrewPaths, station: str, delivery: str) -> str:
    """Where a turn that was to be handed to the station is now:

      GOT     Copilot has it: the turn ended, or was cut off with the turn in the session's history or in the
              station's record;
      COMING  it waits in the inbox, or a controller took it and is sending it;
      NEVER   it never reached the inbox (the round that was to hand it died first);
      LOST    it left the inbox and nothing says Copilot got it: the station was stopped under the send, or
              went on in a new conversation, and its record holds no such turn.

    Asked in the order a delivery moves (the inbox, then the journal), so one taken between the looks is found."""
    if any(p.name.endswith(f"-{delivery}.json") for p in cs.pending(paths, station)):
        return COMING
    last = _last(paths, station, delivery)
    said = last.get("state")
    if said is None:
        return NEVER
    if said == "queued":   # written before the file is in the inbox; taken from it before `taken` is written
        return COMING if (cs.folder(paths, station) / "taken" / f"{delivery}.json").exists() else NEVER
    if said == "done" or (said == "interrupted" and last.get("by") == "history"):
        return GOT
    if said == "interrupted":
        return GOT if _in_record(paths, station, delivery) else LOST
    return COMING   # taken, sent, requeued


def _delivered(paths: CrewPaths, station: str, h: dict) -> None:
    box._note_ids(paths, station, box.DONE, [i for i in h["ids"] if i not in set(box.delivered(paths, station))])
    box._drop(paths.station_file(station, box.HANDING))
    state.event("mail-delivered", station, ",".join(h["ids"]), paths=paths)


def _note(paths: CrewPaths, station: str, ids: list, prompt: str, again: int = 0) -> str:
    """Write the batch down before it is handed; the delivery's id."""
    delivery = delivery_id(ids, again)
    state.write_json(paths.station_file(station, box.HANDING),
                     {"ids": ids, "prompt": prompt, "delivery": delivery, "again": again}, mode=0o600)
    return delivery


def _settle_handing(paths: CrewPaths, station: str) -> bool:
    """Look at the batch the `handing` note names. True when the station can be handed more (there is no
    note, or Copilot has the batch and it is noted as delivered); False while the batch is still on its way.
    Dies (CrewError) when it has to be handed and cannot be now; the note stays."""
    file = paths.station_file(station, box.HANDING)
    if not file.exists():
        return True
    h = _handing(paths, station)
    if not h:
        box._drop(file)   # a note that cannot be read names no batch: the waiting mail is handed again
        return True
    where = standing(paths, station, h["delivery"])
    if where == GOT:
        _delivered(paths, station, h)
        return True
    if where == NEVER:
        cs.hand(paths, station, h["prompt"], kind=KIND, delivery=h["delivery"])
    elif where == LOST and cs.is_alive(paths, station):
        # only once the station is up again: the controller that attached has written to the record what the
        # session's history held, so a turn Copilot did take is not handed a second time
        delivery = _note(paths, station, h["ids"], h["prompt"], h["again"] + 1)
        cs.hand(paths, station, h["prompt"], kind=KIND, delivery=delivery)
        state.event("mail-again", station, ",".join(h["ids"]), paths=paths)
    return False


def deliver(paths: CrewPaths, station: str) -> int:
    """Hand the station its waiting mail as one turn, when it is up and between turns. The number of messages
    handed (0 when nothing was, or it has to wait). A batch handed earlier is settled first, and while
    Copilot does not have it nothing more is handed. The caller holds the station's lock."""
    if not _settle_handing(paths, station):
        return 0
    msgs = box.waiting(paths, station)
    if not msgs or cs.turn_state(paths, station) != "done":
        return 0
    ids = [m["id"] for m in msgs]
    prompt = box.turn_text(msgs)
    cs.hand(paths, station, prompt, kind=KIND, delivery=_note(paths, station, ids, prompt))
    return len(msgs)


def final(paths: CrewPaths, station: str) -> int:
    """The last look at what the station sent, made when it is retired (its record stays on disk, so nothing
    it sent can be out of reach). The caller holds the station's lock."""
    return collect(paths, station)


def bounce(paths: CrewPaths, station: str, why: str, close: bool = False) -> int:
    """Send each message still waiting for `station` back to its sender, as a note that it was not delivered.
    A batch that was handed to it is settled first: one Copilot has is delivered, and is not sent back; one
    Copilot never got is taken out of the station's inbox (nothing sends it any more) and goes back with the
    rest. The number sent back. `close` (a retire) closes the mailbox first, under its lock, so nothing is put
    in it after what waits has been read (`post`)."""
    h = _handing(paths, station)
    # the station is stopped for good: a turn its controller was sending is settled by nobody any more, so the
    # record is asked here too (a turn Copilot took is in it, whatever the journal's last word)
    if h and (standing(paths, station, h["delivery"]) == GOT or _in_record(paths, station, h["delivery"])):
        _delivered(paths, station, h)
    elif h:
        for p in cs.pending(paths, station):
            if p.name.endswith(f"-{h['delivery']}.json"):
                box._drop(p)
        if _last(paths, station, h["delivery"]):
            cs.journal_note(paths, station, h["delivery"], "interrupted", by="withdrawn")
    box._drop(paths.station_file(station, box.HANDING))
    # What waits is read under the mailbox's lock, the same one a message is put in it under (`post`). For a
    # retire the mailbox is closed there first: a message on its way is in `back`, or finds it closed.
    with _mailbox(paths, station):
        if close:
            state.write_json(paths.station_file(station, CLOSED), {"at": state.utc_stamp(), "why": why}, mode=0o600)
        back = box.waiting(paths, station)
    # The notes go out with this mailbox let go (no two mailboxes are held at once), and before the messages
    # are noted as settled: a bounce that dies in between is made again by the next round (`step`), and a note
    # that is in its sender's mailbox already is not put there twice (its id is the message's).
    rows = state.stations_load(paths)
    n = 0
    for m in back:
        sender = str(m.get("from") or "")
        if sender == box.FACTORY or not isinstance(rows.get(sender), dict):
            continue
        post(paths, sender, {"id": f"{m['id']}-undelivered", "from": box.FACTORY, "at": state.utc_stamp(),
                             "text": f"Your message {m['id']} to {station} was not delivered: {why}."})
        n += 1
    with _mailbox(paths, station):
        done = set(box.delivered(paths, station))
        box._note_ids(paths, station, box.DONE, [m["id"] for m in back if m["id"] not in done])
    return n


def late(paths: CrewPaths, rows: dict | None = None) -> list:
    """The retired Copilot stations of the crew with a message still waiting in their mailbox: it is sent back
    by the next round."""
    rows = state.stations_load(paths) if rows is None else rows
    return [s for s, r in rows.items() if isinstance(r, dict) and r.get("status") == "retired"
            and paths.station_file(s, box.MAIL).exists() and proc.on_copilot(s, paths) and box.waiting(paths, s)]


def step(client, paths: CrewPaths, say=None) -> int:
    """The Copilot round's mail part: collect from every Copilot station of the crew, running or not, then
    deliver to each with mail. The number of messages handed over. A station another command is at work on
    (a start, a stop) is left to the next round."""
    say = say or (lambda _msg: None)
    if not paths.stations.is_file():
        return 0
    rows = state.stations_load(paths)
    mine = [s for s, r in rows.items() if isinstance(r, dict) and r.get("status") != "retired" and proc.on_copilot(s, paths)]
    for s in mine:
        try:
            with locks.held_station_lock(s, paths):
                collect(paths, s)
        except StationLockedError:
            continue
        except (CrewError, OSError, ValueError) as e:
            say(f"could not read the messages {s} sent: {e}; will look again next round")
    for s in late(paths, rows):
        try:
            with locks.held_station_lock(s, paths):
                # asked again under its lock: `rows` is the round's first look, and a start of the station
                # since (which holds this lock, and opens the mailbox) made what waits there mail of a
                # running station's, to be delivered
                if s not in late(paths):
                    continue
                back = bounce(paths, s, "it was retired")
        except StationLockedError:
            continue
        except (CrewError, OSError, ValueError) as e:
            say(f"could not send back the messages that waited for {s}: {e}; will try again next round")
            continue
        state.event("mail-returned", s, str(back), paths=paths)
    n = 0
    for s in mine:
        if not (box.waiting(paths, s) or paths.station_file(s, box.HANDING).exists()):
            continue
        try:
            with locks.held_station_lock(s, paths):
                got = deliver(paths, s)
        except StationLockedError:
            continue
        except (CrewError, OSError, ValueError) as e:
            say(f"could not hand {s} its messages: {e}; will try again next round")
            continue
        if got:
            say(f"handed {s} {got} message(s) from the crew")
            n += got
    return n
