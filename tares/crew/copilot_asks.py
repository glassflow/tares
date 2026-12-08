"""What a GitHub Copilot CLI station asks goes to the desk, and the person's answer goes back to it (TR-1884).

A Copilot station runs with `permissions.mode: manual`: before a tool call runs, Copilot asks whoever holds the
session, after the guard's two locks (`copilot_guard`) let the call through. Run on Copilot CLI 1.0.119 with the
SDK 2.0.6: it asks for every shell command (and says itself which ones only read), every file write, every
file read and every MCP tool, and a station can put a question in words (`ask_user`). The station's controller
answers (`Asked`), in this order:

  1. The guard's rules, asked again: a halt and the role rules hold here as on the call itself. A refusal is
     the answer.
  2. What a station may do without asking: a call to the crew's own MCP server, a file read, a command Copilot
     marks as only reading (and that redirects nothing into a file), a file written inside the station's own
     working folder (not under its `.git`), and a command the person allowed for this station by an
     exact-command grant (`guard.granted`, TR-644). Each is let through once: nothing is approved for the
     rest of the session.
  3. What the person could not see whole is refused: a command longer than a desk item shows (COMMAND_SHOWN,
     counted as the item shows it, with runs of blanks and line breaks as one blank), and a file whose path
     is. An approval is for what the person read, and the rest of such a text would run unread.
  4. Everything else waits for the person. The controller writes what waits (asks.json in the station's
     Copilot folder), the watch files a desk item for it and brings the answer back as one file a request
     (answers/<request id>.json), and the controller gives the answer to that request only.

Whose answer counts, and for what:

  * "Approve" lets that one call through, once. Any other words decline it, and the station is told them. An
    item the person withdrew is a no.
  * A yes counts only when the person gave it on the desk, signed in to the console (ON_THE_DESK). A session
    is where a person guides the crew, not where they authorize an action: the cell takes an answer a station
    passes on from the person's session when it finds the words there, and one typed "Approve" would then
    answer every request that waits. Such a yes is not used: the request goes on waiting and its item is
    filed again (RELAYS times, then the call is refused). A no that came through a session is still a no, and
    a question in words is answered from either.
  * "Allow" in the console is a standing grant for exactly that command, which can wait for someone's consent
    before it is in effect. It is never taken as a yes by itself: the watch keeps the station's grants current
    (stations/<station>.grants, each round), and the grant lets the waiting call through once it is in effect
    (the controller asks `guard.granted` for what waits). One that is not in effect within APPROVAL_EXPIRY is
    a no.
  * An approval is applied to the request it answered and to nothing else: the request's id, and for a
    command its exact text, must be the ones the person saw (so a command the item could not show whole is
    never approved from the desk; a grant for exactly it still lets it through). Before the call is let through the guard's rules
    are asked once more, so a halt called while the request waited still holds.
  * An approval expires: one given more than APPROVAL_EXPIRY seconds before it reaches the request (the watch
    or the station was away that long) is a no, and the station is told to ask again.
  * A request is answered once. Its id is Copilot's own and names one call; once answered it never waits
    again, so an answer handed over twice, or one that arrives after the request is gone (its turn ended, the
    station was stopped or started on a new conversation), finds nothing to answer and is dropped.

A station that was retired (`crew down`, `retire`) asks nothing: the items of what it still asked are withdrawn.

A request outlives its controller. One that waits when the controller is lost stays with the session; the
next controller is not asked about it, it finds it in the session's list of waiting requests (`adopt`), and
answers it by id. The desk item, the kept file and the answer are the same ones: the id does not change. The
call then runs or is refused and the turn it was part of goes on. A question in words does not outlive its
controller: its item is withdrawn, and an answer the person had already given is handed to the station as its
next turn.

A session that does not give that list (the call fails or times out) has not said that nothing waits. The
controller then goes on saying what the station was last said to wait on, so no item is withdrawn under a
request Copilot still holds; it takes no answer for a request it has not found yet (the answer's file stays
where the watch left it), sends no delivery into the session, and asks again until the session answers. Then
the requests are taken over as above, and what no longer waits is said to be gone.

The watch's part (`step`) runs once a round for every Copilot station, under the station's lock. What it
filed is kept in stations/<station>.copilot.asks.json, so a watch that is started again files nothing twice
and answers nothing twice. A watch that ended after it filed an item and before it wrote that down finds the
item again by the request's id, which the item's context carries, among the open items and among the ones the
person has answered or withdrawn since (`_filed`): the item is the request's, and so is its answer. When the
desk cannot be searched, nothing is filed that round. It also keeps the station's grants current, and tells a station of a grant that
names it and that it has not seen (the answer to a command the guard refused it, TR-644).

Standard library and the crew's own modules.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime, timezone

from . import copilot_guard, locks, state
from . import copilot_station as cs
from .errors import CrewError, StationLockedError
from .paths import CrewPaths

WAITING = "asks.json"          # in the station's Copilot folder: what its controller waits on now
ANSWERS = "answers"            # the folder beside it: one file a request, written by the watch
KEPT = "copilot.asks.json"     # stations/<station>.copilot.asks.json: {key: {ask, desk, label, state, at, ...}}
APPROVE, DECLINE = "Approve", "Decline"
BY_A_PERSON = ("console", "feed", "message", "session")   # where the cell records a person's answer from
ON_THE_DESK = ("console", "feed", "message")   # of those, the console's own surfaces: the person, signed in
RELAYS = 2                     # times a request is filed again after a yes that came through a session
APPROVAL_EXPIRY = 3600.0       # seconds an approval stays good for the request it answered
PENDING_WAIT = 20.0            # seconds the session may take to say which requests wait in it
CLOSED_KEPT = 50               # answered and gone requests kept per station, newest first
SHOWN = 2000                   # characters of a file change kept to show the person
MAX_COMMAND = 2000             # the longest command a desk item carries (tares.factory.MAX_COMMAND)
COMMAND_SHOWN = 900            # characters of a command a desk item shows: a longer one is not put to the person
PATH_SHOWN = 500               # the same for the path of a file
DIFF_SHOWN = 600               # characters of a file's change a desk item shows; the item says when there is more

NO_ID = "The request carries no id an answer could be matched to. It is refused."
UNDECIDED = "The request could not be decided ({}), so it is refused."
NOT_RECORDED = "The decision could not be written to the station's record, so the call is refused."
MISMATCH = ("The answer on the desk was given to another request than this one, so it is not used. Ask again "
            "if you still need this.")
WITHDRAWN = "The person withdrew the request without answering it. Go on without it."
DECLINED = "The person declined this"
EXPIRED = ("The person's approval is more than {} minutes old, so it is not used for this call any more. "
           "Nothing ran. Ask again if you still need it.")
NOT_IN_EFFECT = ("The person allowed this as a standing grant, and the grant is not in effect after {} minutes: "
                 "it may wait for someone's consent. Nothing ran. Go on without it; you are told when the "
                 "grant is in effect.")
STOPPED = "The station was stopped while this waited for an answer. Nothing ran."
NOT_ON_DESK = ("The person's yes to this came through a session {} times and never on the desk. An action is "
               "authorized on the desk in the console only, so nothing ran. Go on without it, or ask again and "
               "tell the person that it waits for them on the desk.")
DESK_ONLY = (" Answer it here on the desk: a yes typed in a session and passed on by a station authorizes "
             "nothing for a station's call.")
TOO_LONG = ("This command is {} characters long and a desk item shows the person {}: they would approve text they "
            "cannot see, so it is not put to them. Nothing ran. Put it in a script file in your own folder and "
            "ask to run that file, or run it in shorter steps.")
PATH_TOO_LONG = ("The path of this file is {} characters long and a desk item shows the person {}: they would "
                 "approve a file they cannot see the name of, so it is not put to them. Nothing was written.")
NO_ANSWER = "the person withdrew the question without answering it"
NOBODY = "nobody can be asked right now; go on with your best judgement and say on your ticket what you assumed"


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")   # a request's id names a file: Copilot's are UUIDs


def plain_key(key) -> bool:
    return isinstance(key, str) and _KEY.fullmatch(key) is not None


def _cut(text, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


# ---------- a request, and what may run without asking ----------


def ask_from(request: dict, session: str = "", cwd: str = "") -> dict:
    """One permission request as the crew keeps it. `request` is what Copilot's wire carries, with the
    request's id as `id` (`copilot_sdk`); a command comes as `shell` to a handler and as `commands` in the
    session's list of waiting requests, and only the first says what only reads."""
    kind = str(request.get("kind") or "")
    ask = {"key": str(request.get("id") or ""), "session": session, "call": str(request.get("toolCallId") or ""),
           "cwd": cwd, "intention": _cut(request.get("intention"), 200), "asked": round(time.time(), 3)}
    if kind in ("shell", "commands"):
        ask.update(kind="command", command=str(request.get("fullCommandText") or ""),
                   read_only=request.get("readOnly") is True and request.get("hasWriteFileRedirection") is False)
    elif kind == "write":
        diff = str(request.get("diff") or "")
        ask.update(kind="file", path=str(request.get("fileName") or ""), diff=diff[:SHOWN], diff_chars=len(diff))
    elif kind == "read":
        ask.update(kind="read", path=str(request.get("path") or ""))
    elif kind == "mcp":
        ask.update(kind="mcp", server=str(request.get("serverName") or ""), tool=str(request.get("toolName") or ""))
    else:
        ask.update(kind="other", what=kind or "unknown", url=_cut(request.get("url"), 400))
    return ask


def inside(path: str, root: str) -> bool:
    """Is `path` a file inside the folder `root`, and not under a `.git` of it? Links are followed first."""
    if not path or not root:
        return False
    real, base = os.path.realpath(path), os.path.realpath(root)
    try:
        rel = os.path.relpath(real, base)
    except ValueError:   # another drive
        return False
    parts = rel.split(os.sep)
    return rel != os.curdir and parts[0] != os.pardir and not os.path.isabs(rel) and ".git" not in parts


def refused(rules, env, ask: dict) -> str:
    """The guard's reason to refuse what `ask` asks for, "" when it has none."""
    if ask["kind"] == "command":
        return copilot_guard.check(rules, env, "bash", {"command": ask["command"]}, ask.get("cwd") or "")[1] or ""
    if ask["kind"] == "mcp":
        return copilot_guard.check(rules, env, f"{ask['server']}-{ask['tool']}", {}, ask.get("cwd") or "")[1] or ""
    return ""


def granted(rules, env, ask: dict) -> bool:
    """Did the person allow exactly this command for this station (TR-644)?"""
    return bool(ask["kind"] == "command" and ask["command"].strip()
                and rules.granted(env, rules.station_role(env), ask["command"]))


def decide(rules, env, ask: dict) -> tuple:
    """("reject", why), ("approve", what let it through) or ("desk", ""): see the module's note."""
    why = refused(rules, env, ask)
    if why:
        return "reject", why
    kind = ask["kind"]
    if kind == "read":
        return "approve", "a read"
    if kind == "mcp" and ask["server"] in copilot_guard._names(env, copilot_guard.SERVERS_ENV):
        return "approve", "the crew's own MCP server"
    if kind == "command" and ask["read_only"]:
        return "approve", "a command that only reads"
    if granted(rules, env, ask):
        return "approve", "a grant for this exact command"
    if kind == "file" and inside(ask["path"], ask.get("cwd") or ""):
        return "approve", "a file in the station's own folder"
    hidden = unseen(ask)
    if hidden:
        return "reject", hidden
    return "desk", ""


def unseen(ask: dict) -> str:
    """Why this request is not put to the person, "" when it is: what they approve must be in the desk item
    whole (`item_for` shows a command and a path with their blanks and line breaks as one blank each)."""
    if ask["kind"] == "command":
        n = len(" ".join(ask["command"].split()))
        return TOO_LONG.format(n, COMMAND_SHOWN) if n > COMMAND_SHOWN else ""
    if ask["kind"] == "file":
        n = len(" ".join(ask["path"].split()))
        return PATH_TOO_LONG.format(n, PATH_SHOWN) if n > PATH_SHOWN else ""
    return ""


def verdict(rules, env, ask: dict, answer: dict, now: float | None = None) -> tuple:
    """What an answer from the desk does for the request `ask`: ("approve", "") or ("reject", why). Pure but
    for the rules it asks."""
    if not isinstance(answer, dict) or answer.get("key") != ask["key"]:
        return "reject", MISMATCH
    how, words = answer.get("verdict"), _cut(answer.get("words"), 600)
    if how == "withdrawn":
        return "reject", WITHDRAWN
    if how != "approve":
        return "reject", words if how == "refuse" else (f"{DECLINED}: {words}" if words else f"{DECLINED}.")
    if ask["kind"] == "command" and answer.get("command") != ask["command"]:
        return "reject", MISMATCH
    if answer.get("by") != "grant" and unseen(ask):
        return "reject", unseen(ask)   # no item showed this whole: a person's yes is not for what they did not read
    try:
        age = (time.time() if now is None else now) - float(answer.get("answered"))
    except (TypeError, ValueError):
        return "reject", MISMATCH
    if age > APPROVAL_EXPIRY:
        return "reject", EXPIRED.format(int(APPROVAL_EXPIRY // 60))
    why = refused(rules, env, ask)   # the guard once more: what was called while the request waited holds
    return ("reject", why) if why else ("approve", "")


# ---------- the files between the controller and the watch ----------


def waiting(paths: CrewPaths, station: str) -> dict:
    """{key: ask}: what the station's controller last said it waits on."""
    doc = state.read_json(cs.folder(paths, station) / WAITING, None)
    asks = doc.get("asks") if isinstance(doc, dict) else None
    return {a["key"]: a for a in asks or [] if isinstance(a, dict) and plain_key(a.get("key")) and a.get("kind")}


def answer_file(paths: CrewPaths, station: str, key: str):
    return cs.folder(paths, station) / ANSWERS / f"{key}.json"


def give(paths: CrewPaths, station: str, answer: dict) -> None:
    """Leave one answer for the station's controller. The file appears whole."""
    path = answer_file(paths, station, answer["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    state.write_json(tmp, answer, mode=0o600)
    os.replace(tmp, path)


# ---------- the controller's part ----------


class Asked:
    """What one controller holds of its station's requests. `settle(key, said, why)` is the controller's: it
    answers a request by id and says whether that went through. `changed()` is called when what waits changes."""

    def __init__(self, paths: CrewPaths, station: str, env: dict, guard_py: str, cwd: str, settle=None, changed=None):
        self.paths, self.station, self.env, self.guard_py, self.cwd = paths, station, env, guard_py, cwd
        self.session_id = ""
        self.waiting: dict = {}    # key -> {"ask": ask, "fut": the handler's future, None for a request it found}
        # The session could not say which requests an earlier controller left waiting in it (`adopt`): why,
        # "" once it has said. Until then nothing is known to be gone: `held` is what the station was last
        # said to wait on, and it goes on being said.
        self.unknown = ""
        self.held: dict = {}       # key -> ask
        self._settle, self._changed = settle, changed

    # -- what waits --
    def count(self) -> int:
        return len(self.waiting) + len([k for k in self.held if k not in self.waiting])

    def found(self) -> list:
        """The keys of the requests an earlier controller left, still waiting."""
        return [k for k, w in self.waiting.items() if w["fut"] is None]

    def publish(self) -> None:
        try:
            state.write_json(cs.folder(self.paths, self.station) / WAITING, {
                "session": self.session_id, "at": round(time.time(), 3),
                "asks": [w["ask"] for w in self.waiting.values()]
                + [ask for k, ask in self.held.items() if k not in self.waiting]}, mode=0o600)
        except (OSError, ValueError, CrewError):
            pass   # said again at the next change; the watch reads what was last written
        if self._changed:
            self._changed()

    def clear(self) -> None:
        """Nothing waits any more: the turn was ended with the station."""
        self.waiting.clear()
        self.held.clear()
        self.unknown = ""
        self.publish()

    # -- deciding --
    def _rules(self):
        return copilot_guard.load_rules(self.guard_py)

    def _decide(self, ask: dict) -> tuple:
        try:
            return decide(self._rules(), self.env, ask)
        except Exception as e:  # noqa: BLE001 - what cannot be decided is refused
            return "reject", UNDECIDED.format(type(e).__name__)

    def _verdict(self, ask: dict, answer: dict) -> tuple:
        try:
            return verdict(self._rules(), self.env, ask, answer)
        except Exception as e:  # noqa: BLE001
            return "reject", UNDECIDED.format(type(e).__name__)

    def _close(self, ask: dict, said: str, why: str, by: str) -> tuple:
        """Write the decision to the station's record and give it back. A yes that cannot be written is a no."""
        try:
            copilot_guard.note(self.env, {"call": ask.get("call") or "", "tool": ask["kind"], "request": ask["key"],
                                          "said": said, "by": by, **({"why": _cut(why, 300)} if why else {})})
        except OSError:
            if said == "approve":
                return "reject", NOT_RECORDED
        return said, (why if said == "reject" else "")

    async def _wait(self, ask: dict):
        """Wait for the answer to `ask`: the answer's document."""
        fut = asyncio.get_running_loop().create_future()
        self.waiting[ask["key"]] = {"ask": ask, "fut": fut}
        self.publish()
        try:
            return await fut
        finally:
            if self.waiting.get(ask["key"], {}).get("fut") is fut:
                del self.waiting[ask["key"]]
                self.publish()

    async def permission(self, request: dict) -> tuple:
        """The session's permission handler (`copilot_sdk`): ("approve", "") or ("reject", why)."""
        ask = ask_from(request if isinstance(request, dict) else {}, self.session_id, self.cwd)
        said, why = self._decide(ask)
        if said != "desk":
            return self._close(ask, said, why, "rules")
        if not plain_key(ask["key"]):
            return self._close(ask, "reject", NO_ID, "rules")
        self._close(ask, "desk", "", "rules")
        answer = await self._wait(ask)
        said, why = self._verdict(ask, answer)
        return self._close(ask, said, why, str(answer.get("by") or "desk"))

    async def question(self, asked: dict) -> str:
        """The session's handler for a question in words: the person's answer."""
        key = str((asked or {}).get("id") or "")
        if not plain_key(key):
            return NOBODY
        ask = {"key": key, "session": self.session_id, "kind": "question", "call": "", "cwd": self.cwd,
               "question": _cut(asked.get("question"), 1500), "choices": [_cut(c, 280) for c in asked.get("choices") or []][:8],
               "asked": round(time.time(), 3)}
        answer = await self._wait(ask)
        if not isinstance(answer, dict) or answer.get("key") != key or answer.get("verdict") == "withdrawn":
            return NO_ANSWER
        return str(answer.get("words") or "")

    # -- the requests an earlier controller left --
    async def adopt(self, session) -> int:
        """Take over what waits in the session from an earlier controller, and say what waits now. A request
        the rules decide is answered at once; returns how many were (the turn of each goes on).

        A session that does not say what waits in it (the call fails, or gets no answer in PENDING_WAIT) has
        not said that nothing does. `unknown` then holds why, and what the station was last said to wait on
        (asks.json, when this conversation wrote it) is said on, so the watch leaves its desk items alone and
        keeps the person's answers for it. The controller asks again, and sends nothing into the session
        until this has gone through."""
        try:
            left = await asyncio.wait_for(session.pending(), PENDING_WAIT)
        except Exception as e:  # noqa: BLE001 - not known is not none
            first = not self.unknown
            self.unknown = f"{type(e).__name__}: {e}".strip(": ")[:200] or "no answer"
            if first:
                was = state.read_json(cs.folder(self.paths, self.station) / WAITING, None)
                if isinstance(was, dict) and was.get("session") == self.session_id:
                    # a question in words ended with the controller that asked it: only a call can wait on
                    self.held = {a["key"]: a for a in was.get("asks") or []
                                 if isinstance(a, dict) and plain_key(a.get("key")) and a.get("kind")
                                 and a["kind"] != "question"}
                self.publish()
            return 0
        self.unknown = ""
        self.held = {}
        self.waiting = {k: w for k, w in self.waiting.items() if w["fut"] is not None}
        answered = 0
        for item in left:
            ask = ask_from({**item["request"], "id": item["id"]}, self.session_id, self.cwd)
            ask["found"] = True
            said, why = self._decide(ask)
            if said == "desk" and not plain_key(ask["key"]):
                said, why = "reject", NO_ID
            if said == "desk":
                self.waiting[ask["key"]] = {"ask": ask, "fut": None}
                self._close(ask, "desk", "", "rejoined")
                continue
            said, why = self._close(ask, said, why, "rejoined")
            if self._settle and await self._settle(ask["key"], said, why):
                answered += 1
        self.publish()
        return answered

    async def _give(self, key: str, answer: dict) -> None:
        held = self.waiting.get(key)
        if held is None:
            return
        if held["fut"] is not None:
            if not held["fut"].done():
                held["fut"].set_result(answer)
            return
        said, why = self._verdict(held["ask"], answer)
        said, why = self._close(held["ask"], said, why, str(answer.get("by") or "desk"))
        if self._settle and await self._settle(key, said, why):
            self.waiting.pop(key, None)
            self.publish()

    async def poll(self) -> None:
        """One look: an answer the watch left is given to its request, an answer to nothing is dropped, and a
        command that waits is let through once a grant for exactly it is in effect."""
        base = cs.folder(self.paths, self.station) / ANSWERS
        try:
            names = sorted(n for n in os.listdir(base) if n.endswith(".json"))
        except OSError:
            names = []
        for name in names:
            key = name[:-len(".json")]
            if self.unknown and key not in self.waiting:
                continue   # its request may wait in the session still: the answer is kept until that is known
            answer = state.read_json(base / name, None)
            try:
                os.remove(base / name)   # taken before it is used: an answer is given once
            except OSError:
                continue
            if key not in self.waiting or not isinstance(answer, dict):
                state.event("answer-late", self.station, key, paths=self.paths)   # its request is gone: no call is its
                continue
            await self._give(key, answer)
        for key, held in list(self.waiting.items()):
            ask = held["ask"]
            if ask["kind"] != "command":
                continue
            try:
                allowed = granted(self._rules(), self.env, ask)
            except Exception:  # noqa: BLE001
                allowed = False
            if allowed:
                await self._give(key, {"key": key, "verdict": "approve", "command": ask["command"],
                                       "answered": time.time(), "by": "grant"})


# ---------- the cell ----------


def kept(paths: CrewPaths, station: str) -> dict:
    """What the station asked and what became of it: {key: row}."""
    doc = state.read_json(paths.station_file(station, KEPT), None)
    return {k: v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


def _keep(paths: CrewPaths, station: str, rows: dict) -> None:
    closed = sorted((k for k, r in rows.items() if r.get("state") in ("gone", "closed")),
                    key=lambda k: rows[k].get("at") or 0)
    for k in closed[:-CLOSED_KEPT] if len(closed) > CLOSED_KEPT else []:
        del rows[k]
    state.write_json(paths.station_file(station, KEPT), rows, mode=0o600)


def marker(key: str) -> str:
    """The words in an item's context that name the request it asks about."""
    return f"Request {key}."


def item_for(station: str, ask: dict, project: str = "", again: str = "") -> dict:
    """The desk item for one request: the body of POST /api/desk. Pure. `again` is the label of the item this
    one replaces, whose yes came through a session and was not used."""
    kind = ask["kind"]
    options = [APPROVE, DECLINE]
    recommendation = "Approve it if the station's task calls for this; decline it otherwise."
    why = ("The station's turn waits for your answer and nothing runs until then. Approve lets this one call "
           "through, once. Decline tells the station no, and it goes on without it.") + DESK_ONLY
    if again:
        why += f" The yes given to {again} came through a session and was not used."
    folder = f"Folder: {ask.get('cwd') or 'not given'}"
    body = {}
    if kind == "command":
        question = f"{station} asks to run a command: `{_cut(ask['command'], 400)}`"
        detail = f"Command: {_cut(ask['command'], COMMAND_SHOWN)}\n{folder}"
        # a command a grant can name (one line, of a length the desk takes) is handed over whole, so the
        # console can allow exactly it for good
        if ask["command"].strip() and "\n" not in ask["command"] and len(ask["command"].strip()) <= MAX_COMMAND:
            body["command"] = ask["command"]
            why += " Allow makes it a standing grant for exactly this command."
    elif kind == "file":
        question = f"{station} asks to write a file outside its own folder: {_cut(ask['path'], 400)}"
        diff = " ".join(str(ask.get("diff") or "").split())
        total = max(int(ask.get("diff_chars") or 0), len(str(ask.get("diff") or "")))
        part = (f"The change (it is {total} characters long; only its first {DIFF_SHOWN} are shown here)"
                if len(diff) > DIFF_SHOWN or total > len(str(ask.get("diff") or "")) else "The change")
        detail = f"File: {_cut(ask['path'], PATH_SHOWN)}\n{_cut(folder, 200)}\n{part}: {_cut(diff, DIFF_SHOWN) or 'not given'}"
    elif kind == "mcp":
        question = f"{station} asks to use the tool {_cut(ask['tool'], 120)} of the MCP server {_cut(ask['server'], 120)}"
        detail = f"The server is not the crew's own.\n{folder}"
    elif kind == "question":
        question = f"{station} asks: {_cut(ask['question'], 800)}"
        options = list(ask.get("choices") or [])
        recommendation = "Answer in your own words" + (", or pick one of its options." if options else ".")
        why = "The station's turn waits for your answer. Your words are handed to it as you give them."
        detail = ""
    else:
        question = f"{station} asks for something the crew does not know ({_cut(ask.get('what'), 60)})"
        detail = (_cut(ask.get("url"), 400) and f"Address: {_cut(ask.get('url'), 400)}\n") + folder
    if kind != "question" and ask.get("intention"):
        question += f". What it says it is for: {ask['intention']}"
    names = f"GitHub Copilot CLI station {station}, conversation {ask.get('session') or 'not given'}"
    if ask.get("call"):
        names += f", call {ask['call']}"
    names += f", first asked at {_stamp(ask.get('asked'))}. {marker(ask['key'])}"
    body.update({"question": _cut(question, 990), "recommendation": recommendation, "why": why, "options": options,
                 # the names end with the request's marker, which is how a filed item is found again: they are
                 # kept whole, and what is cut when the two do not fit is the end of the detail
                 "context": ((detail or "")[:max(0, 1490 - len(names) - 1)] + "\n" + names).strip()[:1490],
                 "station": station, "blocking": True,
                 "asked_by": f"{station} (asked by GitHub Copilot CLI, filed by the crew's watch)"})
    if project:
        body["project"] = project
    return body


def _stamp(at) -> str:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(at)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "a time that was not kept"


def _when(at, now: float) -> float:
    """An answer's time as the cell gives it (an ISO stamp, or seconds), `now` when it gives none that reads."""
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return float(at)
    try:
        stamp = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return now
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def _json(client, method: str, path: str, body=None):
    return state.loads_json(client.tares_http(method, path, body))


def _desk(client, how: str, project: str = "") -> list:
    """The desk's items in one state, of one project when it is given. CrewError when the cell cannot say: "it
    could not be read" is never taken for "there is none"."""
    from urllib.parse import quote
    try:
        doc = _json(client, "GET", f"/api/desk?state={how}" + (f"&project={quote(project, safe='')}" if project else ""))
    except ValueError as e:
        raise CrewError(f"the desk's {how} items cannot be read ({e})") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("desk"), list):
        raise CrewError(f"the desk's {how} items cannot be read")
    return [d for d in doc["desk"] if isinstance(d, dict)]


def _number(item) -> int | None:
    """The number of a desk item, or of the item a kept row names: its `number`, or the one in its label (the
    cell's labels are `D<number>`). A row kept before the number was kept has its label alone, and is as much
    a note of which item it was."""
    if not isinstance(item, dict):
        return None
    n = item.get("number")
    if isinstance(n, int) and not isinstance(n, bool):
        return n
    named = re.fullmatch(r"D(\d+)", str(item.get("label") or ""))
    return int(named.group(1)) if named else None


def _filed(client, key: str, row: dict | None = None, project: str = ""):
    """The desk item that already names this request and that the watch has no note of, or None: a watch that
    ended between filing an item and writing it down must not file a second one. The request's id is in the
    item's context (`marker`), so the item is found whatever became of it since: open, or answered or withdrawn
    by the person before a watch ran again, which is then the answer to the request. `row` is what the watch
    kept of the request so far, when it kept something: an open item is taken as before, and of the closed
    ones only an item filed after the row's own (the row's own, and the ones before it, are done with).
    The closed items are every one the cell ever had, so they are asked for the station's project alone
    (`project`, the one its items are filed under) when it has one.
    CrewError when the desk cannot be read: the caller then files nothing this round."""
    have = _number(row) if row is not None else None
    for how in ("open", "answered", "withdrawn"):
        named = [d for d in _desk(client, how, project if how != "open" else "")
                 if marker(key) in str(d.get("context") or "")]
        if how != "open" and row is not None:
            named = [d for d in named if have is not None and _number(d) is not None and _number(d) > have]
        if named:
            return max(named, key=lambda d: _number(d) or 0)   # the newest one that names it
    return None


def _decided(client, row: dict, now: float) -> tuple:
    """(how, the person's words, when): how is "words" once a person answered the item, "allow" when they made
    it a standing grant in the console, "relayed" when a yes to a call came through a session and not on the
    desk (it authorizes nothing), "withdrawn" when it was withdrawn, "" while it waits. CrewError when the cell
    cannot say."""
    call = (row.get("ask") or {}).get("kind") != "question"   # an action to authorize, not a question in words
    doc = _json(client, "GET", f"/api/answers?item=question:{row['label']}")
    for a in (doc.get("answers") if isinstance(doc, dict) else None) or []:
        if isinstance(a, dict) and a.get("via") in BY_A_PERSON and a.get("by"):
            words = str(a.get("said") or a.get("choice") or "")
            desk = a.get("via") in ON_THE_DESK
            yes = a.get("kind") == "permission" and str(a.get("choice") or "").lower() == "yes"
            if call and not desk and (yes or _yes(words)):
                return "relayed", words, _when(a.get("at"), now)
            if yes:
                return "allow", words, _when(a.get("at"), now)
            return "words", words, _when(a.get("at"), now)
    gone = _json(client, "GET", "/api/desk?state=withdrawn")
    for d in (gone.get("desk") if isinstance(gone, dict) else None) or []:
        if isinstance(d, dict) and d.get("id") == row.get("desk"):
            return "withdrawn", "", now
    return "", "", now


def _withdraw(client, row: dict, reason: str) -> None:
    try:
        client.tares_http("POST", f"/api/desk/{row['label']}/withdraw", {"reason": reason})
    except CrewError:
        pass   # answered or withdrawn meanwhile: there is nothing left to withdraw


def _yes(words: str) -> bool:
    return " ".join(str(words).lower().split()).strip(" .!\"'") == APPROVE.lower()


# ---------- grants ----------


def regrant(client, paths: CrewPaths, station: str, row: dict) -> str:
    """Keep the station's grants as Tares has them now (stations/<station>.grants, which the guard reads at
    every call: no restart is needed). Returns the grant lines that are new and name the station or its role;
    "" when nothing is, or Tares cannot say."""
    from .client import grants_sum
    try:
        text = client.grants_read(str(row.get("project") or "")).rstrip("\n")
    except CrewError:
        return ""
    file = paths.station_file(station, "grants")
    try:
        was = state.read_text(file)
    except OSError:
        was = None
    if was is not None and was.rstrip("\n") == text:
        return ""
    state.atomic_write_text(file, text + "\n")
    state.stations_put(station, {"grants": str(grants_sum(text + "\n"))}, paths)
    have = set((was or "").split("\n"))
    role = str(row.get("role") or "")
    if role == "helper":
        from . import launch
        role = launch.parent_role(str(row.get("parent") or ""), paths) or role
    mine = [line for line in text.split("\n") if line.strip() and line not in have and "`" in line
            and (station in line or (role and f"the {role}" in line.lower()))]
    return "\n".join(mine)


GRANTED = ("{human} allowed this for you in Tares, and it is in effect now:\n{lines}\n"
           "If something you tried was refused for want of it and is still needed, run it again now, exactly as "
           "it is written there.")
LATE_ANSWER = ("You asked the person: {question}\nYour turn ended before their answer reached you. They "
               "answered: {words}")


def _human(paths: CrewPaths) -> str:
    from . import launch
    try:
        return launch._ccfg_or("the user", "human", "name", paths=paths) or "the user"
    except Exception:  # noqa: BLE001 - a name is a courtesy
        return "the user"


# ---------- the watch's step ----------


def _station(client, paths: CrewPaths, station: str, srow: dict) -> list:
    did = []
    now = time.time()
    rows = kept(paths, station)
    was = state.dumps_compact(rows)
    retired = srow.get("status") == "retired"   # stopped for good: it asks nothing, and is told nothing
    try:
        new = "" if retired else regrant(client, paths, station, srow)
        asks = {} if retired else waiting(paths, station)
        if new and cs.folder(paths, station).is_dir():
            waits_for = [a["command"] for a in asks.values() if a["kind"] == "command"]
            lines = "\n".join(line for line in new.split("\n")
                              if not any("`" + " ".join(c.split()) + "`" in line for c in waits_for))
            if lines:   # a grant for what waits lets that call through; any other is news to the station
                cs.hand(paths, station, GRANTED.format(human=_human(paths), lines=lines), kind="grants")
                state.event("granted", station, _cut(lines, 300), paths=paths)
                did.append(f"{station} was told of a new grant that names it")
        for key, row in rows.items():
            if key in asks or row.get("state") in ("gone", "closed"):
                continue
            if row.get("state") != "open":   # answered, and the request took the answer or ended
                row.update(state="closed", at=now)
                continue
            ask = row.get("ask") or {}
            how, words = "", ""
            if ask.get("kind") == "question":
                try:
                    how, words, _at = _decided(client, row, now)
                except CrewError:
                    continue   # the cell cannot say whether the person answered: looked at again next round
            if how == "words" and cs.folder(paths, station).is_dir():
                cs.hand(paths, station, LATE_ANSWER.format(question=ask.get("question") or "", words=words), kind="answer")
                did.append(f"{station} no longer asks {row['label']}; the person's answer is handed to it as its next turn")
            else:
                _withdraw(client, row, f"{station} no longer asks this: its turn ended, it was stopped, or a grant "
                                       "already allows it")
                did.append(f"{station} no longer asks {row['label']}; the item is withdrawn")
            row.update(state="gone", at=now)
            state.event("ask-gone", station, f"{row['label']} {key}", paths=paths)
        project = str(srow.get("project_id") or "")
        for key, ask in asks.items():
            row = rows.get(key)
            if row is None or row.get("state") in ("gone", "closed"):
                # an item that names the request already was filed by a round that ended before it wrote that
                # down. It is taken as it is, also when the person has answered it since: the next round
                # reads its answer. A desk that cannot be searched stops the round here, with nothing filed.
                item = _filed(client, key, row, project)
                again = item is not None
                if item is None:
                    item = _json(client, "POST", "/api/desk", item_for(station, ask, project))
                if not isinstance(item, dict) or not item.get("label"):
                    raise CrewError(f"Tares gave no desk item for what {station} asks")
                if again and ask["kind"] == "command" and isinstance(item.get("command"), str):
                    ask = {**ask, "command": item["command"]}   # what that item showed the person: an answer is for it
                rows[key] = {"ask": ask, "desk": item.get("id"), "label": item["label"], "number": _number(item),
                             "state": "open", "at": now}
                state.event("ask-found" if again else "asked", station, f"{item['label']} {ask['kind']} {key}", paths=paths)
                did.append(f"{station} waits for an answer: {item['label']} on the desk"
                           + (" (filed by an earlier round, found again by the request it names)" if again else ""))
                continue
            if row.get("state") == "answered":
                if not answer_file(paths, station, key).exists():   # the controller that took it ended before it used it
                    give(paths, station, row["answer"])
                continue
            if row.get("state") == "allowed":
                if now - float(row.get("allowed") or now) > APPROVAL_EXPIRY:
                    answer = {"key": key, "verdict": "refuse", "words": NOT_IN_EFFECT.format(int(APPROVAL_EXPIRY // 60)),
                              "answered": now, "label": row["label"], "by": "desk"}
                    give(paths, station, answer)
                    row.update(state="answered", answer=answer, gave="not in effect", at=now)
                    did.append(f"{station} was told that the grant for {row['label']} is not in effect")
                continue
            how, words, at = _decided(client, row, now)
            if not how:
                continue
            if how == "relayed":
                # a yes that came through a session: the request goes on waiting, on an item of its own. An
                # open item that names it already was filed by a round that ended before it wrote that down.
                n = int(row.get("relayed") or 0) + 1
                state.event("ask-relayed", station, f"{row['label']} {key}", paths=paths)
                item = _filed(client, key, row, project)
                if item is None and n > RELAYS:
                    answer = {"key": key, "verdict": "refuse", "words": NOT_ON_DESK.format(n), "answered": now,
                              "label": row["label"], "by": "desk"}
                    give(paths, station, answer)
                    row.update(state="answered", answer=answer, gave="not on the desk", relayed=n, at=now)
                    did.append(f"{station} was told that {row['label']} was never approved on the desk")
                    continue
                if item is None:
                    item = _json(client, "POST", "/api/desk", item_for(station, ask, project, row["label"]))
                if not isinstance(item, dict) or not item.get("label"):
                    raise CrewError(f"Tares gave no desk item for what {station} asks")
                did.append(f"the yes to {row['label']} came through a session and is not used: what {station} asks "
                           f"waits on the desk again as {item['label']}")
                rows[key] = {"ask": ask, "desk": item.get("id"), "label": item["label"], "number": _number(item),
                             "state": "open", "at": now, "relayed": n}
                continue
            if how == "allow":
                row.update(state="allowed", allowed=at, at=now)
                state.event("ask-allowed", station, f"{row['label']} {key}", paths=paths)
                did.append(f"{row['label']} was allowed as a standing grant: what {station} asks runs once the grant is in effect")
                continue
            said = "withdrawn" if how == "withdrawn" else "answer" if ask["kind"] == "question" else \
                "approve" if _yes(words) else "decline"
            answer = {"key": key, "verdict": said, "words": words, "answered": at, "label": row["label"], "by": "desk"}
            if ask["kind"] == "command":
                answer["command"] = (row.get("ask") or {}).get("command")   # what the person saw, not what waits now
            give(paths, station, answer)
            row.update(state="answered", answer=answer, gave=said, at=now)
            state.event("ask-answered", station, f"{row['label']} {said} {key}", paths=paths)
            did.append(f"{station} was given the answer to {row['label']} ({said})")
    finally:
        # also when the cell failed for one request: what was already done for another (an answer handed over,
        # an item withdrawn) is written down, or the next round would do it again
        if state.dumps_compact(rows) != was:
            _keep(paths, station, rows)
    return did


def step(client, paths: CrewPaths, say=None) -> list:
    """One round for every Copilot station of the crew (see the module's note). Returns what it did, one line
    each, and says each through `say`. A station another command holds is left for the next round; a cell
    that does not answer leaves everything as it is."""
    from . import copilot as cp
    did = []
    for station, row in sorted(state.stations_load(paths).items()):
        if not isinstance(row, dict) or row.get("runtime") != cp.RUNTIME:
            continue
        with locks.scope():
            try:
                locks.station_lock(station, paths)
            except StationLockedError:
                continue
            try:
                did += _station(client, paths, station, row)
            except CrewError as e:
                did.append(f"what {station} asks could not be handled this round: {e}")
    for line in did if say else []:
        say(line)
    return did


def round_step(paths: CrewPaths, env=None) -> None:
    """The watch's step for a crew on GitHub Copilot CLI: `step`, with this round's Tares."""
    import sys

    from . import proc
    from .client import TaresClient
    from .paths import ME
    if not proc.crew_on_copilot(paths):
        return
    client = TaresClient(paths, dict(os.environ if env is None else env))
    try:
        client.tares_on()   # this round's Tares, asked once
    except CrewError:
        pass
    step(client, paths, lambda msg: print(f"{ME}: {msg}", file=sys.stderr, flush=True))
