"""Tell a person on Slack when something new waits for them (TR-1458).

Every minute the cell reads what waits for each person, the same list their home calls "Waiting
for you" (factory_api.waiting_for_person), and sends one direct message for each item that is new
since the last read: the decision, what it holds up, and a link to Home at that item. The person is found
in Slack by their email, through the cell's own bot token, so a cell with no Slack sends nothing.
Each person can switch it off for themselves (Settings, Slack); it is on until they do.

New means new to this reader. The first read of a person's list only records what is there, and
so does a read after the reader was away for more than an hour (Slack disconnected, the daemon
down): a gap never turns into a burst of old items. An item is recorded before its message goes,
so a crash or a restart cannot send it twice; a message that fails is logged and not sent again.
More than three new items in one read (one minute) become one message that lists them (TR-1460).

When an item no longer waits, its message is edited, not followed by another: "Answered by Alex
on Home", from the answers record (answers.py), or "No longer waits for you." when nothing
recorded an answer. The message's address is kept with the sent record, so this works after a
restart too. An edit Slack refuses for a while (rate limit, outage) is tried again on the next read.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx
from fastapi import Body, Request

from . import answers as answers_mod
from . import factory_owners as owners_mod
from . import slack as slack_mod
from .envelope import now_utc
from .deps import Deps

log = logging.getLogger("tares.waiting_slack")

SETTING = "waiting_slack"                 # per person: f"{SETTING}:{person id}" is "on" or "off"
LAST_READ = "waiting_slack:last_read"     # when the reader last read everyone's list
TICK_SECONDS = 60
GAP = timedelta(hours=1)                  # away longer than this: what waits now is not new
BURST = 3                                 # more new items than this in one read: one message lists them
LIST_MAX = 10                             # lines a list message shows, then "and N more"
LOOKUP_TTL = timedelta(hours=6)           # how long a Slack account found by email is kept
TIMEOUT = 15
SEEN = "*"                                # the item that says a person's list was read once

NO_SCOPE = ("the Slack app cannot look people up by email: add the users:read.email bot scope "
            "and reinstall it")

# Why Slack refused, in words a person can read (Settings shows them, sentence-cased, with a full
# stop). A refusal about the app itself is the whole cell's problem, whoever's message met it; a
# refusal about one conversation is that person's. Anything else (a message Slack found malformed)
# is a fault on our side: the person is told it did not go, the log has the code.
APP_REFUSED = {
    **dict.fromkeys(("invalid_auth", "not_authed", "token_revoked", "token_expired"),
                    "Slack no longer accepts the workspace's bot token: connect Slack again with a new one"),
    **dict.fromkeys(("account_inactive", "team_access_not_granted", "ekm_access_denied", "org_login_required"),
                    "Slack refuses the app: its Slack workspace is gone, or no longer lets the app in"),
    **dict.fromkeys(("missing_scope", "no_permission"),
                    "the Slack app cannot send messages: add the chat:write bot scope and reinstall it"),
}
PERSON_REFUSED = {
    **dict.fromkeys(("channel_not_found", "is_archived", "not_in_channel", "user_not_found",
                     "cannot_dm_bot", "user_disabled"),
                    "Slack would not deliver your last message: the conversation is closed or your "
                    "account is deactivated"),
    **dict.fromkeys(("restricted_action", "restricted_action_read_only_channel",
                     "restricted_action_thread_only_channel"),
                    "Slack would not deliver your last message: your workspace does not let the app "
                    "message you"),
}
OTHER_REFUSED = "Slack would not take your last message: the workspace's log has the reason"


def slack_code(err: str | None) -> str:
    """Slack's error code in what `slack.classify` or a lookup returned ("slack: channel_not_found
    (hint)", or the bare code)."""
    s = (err or "").strip()
    s = s[len("slack:"):].strip() if s.startswith("slack:") else s
    return s.split(" ", 1)[0]


def is_on(store, person_id: str) -> bool:
    """The person's own choice; on until they switch it off."""
    return (store.get_setting(f"{SETTING}:{person_id}") or "").strip().lower() != "off"


def set_on(store, person_id: str, on: bool) -> None:
    store.set_setting(f"{SETTING}:{person_id}", "on" if on else "off")


def item_link(item_id: str | None = None) -> str:
    """Home, opened at `item_id` when given, or "" while the cell has no public address
    (slack.public_base: a link to 127.0.0.1 is worse than none)."""
    base = slack_mod.public_base()
    if not base:
        return ""
    return f"{base}/" + (f"?item={quote(item_id, safe='')}" if item_id else "")


def _ask(item: dict) -> str:
    return str(item.get("ask") or item.get("label") or "Something waits for you").strip()


def _link_block(link: str) -> dict:
    if link:
        return {"type": "actions", "elements": [{"type": "button", "text": {"type": "plain_text",
                "text": "Open in Tares"}, "url": link, "action_id": "open_item"}]}
    return slack_mod._context("Open Tares to answer it.")


def message(user: str, item: dict, link: str) -> dict:
    """One direct message for one item: the ask, what it holds up, the project, a link."""
    ask = _ask(item)
    lines = [f"*{slack_mod.escape_text(ask)}*"]
    if item.get("holds_up"):
        lines.append(f"Holds up {slack_mod.escape_text(str(item['holds_up']))}.")
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)}}]
    project = (item.get("project") or {}).get("name")
    if project:
        blocks.append(slack_mod._context(slack_mod.escape_text(f"Waiting for you in {project}")))
    blocks.append(_link_block(link))
    return {"channel": user, "text": "Waiting for you: " + slack_mod.escape_text(ask), "blocks": blocks,
            "unfurl_links": False, "unfurl_media": False}


VIA = {"feed": "from the feed", "console": "on Home", "session": "in the crew lead's session",
       "message": "from a message"}    # the feed's own words for where an answer came from
GONE = "No longer waits for you."


def closed_line(answer: dict | None, person_id: str) -> str:
    """What a message says once its item no longer waits: who answered it and where, from the
    record, or that it no longer waits when nothing recorded an answer (it was withdrawn, merged
    elsewhere, or answered outside Tares)."""
    if not answer:
        return GONE
    who = answer.get("person") or {}
    by = "you" if who.get("id") == person_id else who.get("name")
    where = VIA.get(answer.get("via") or "", "")
    return " ".join(w for w in ("Answered", f"by {by}" if by else "", where) if w) + "."


def closed_message(channel: str, ask: str, line: str) -> dict:
    """One item's message, edited once it no longer waits: the ask, no longer bold, and what became
    of it. No button: there is nothing left to open it for."""
    return {"channel": channel, "text": f"{line} {slack_mod.escape_text(ask)}",
            "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": slack_mod.escape_text(ask)}},
                       slack_mod._context(slack_mod.escape_text(line))]}


def _waits(n: int) -> str:
    return f"{n} {'thing waits' if n == 1 else 'things wait'} for you"


def list_message(channel: str, rows: list[dict], link: str) -> dict:
    """Several items in one message: one line each, at most LIST_MAX and then how many more. `rows`
    are {ask, closed} in order; a closed one is struck through and says what became of it, so the
    same message can be redrawn as they are answered."""
    open_ = sum(1 for r in rows if not r.get("closed"))
    head = _waits(open_) if open_ else "None of these wait for you any more."
    lines = []
    for r in rows[:LIST_MAX]:
        ask = slack_mod.escape_text(r.get("ask") or "")
        lines.append(f"• ~{ask}~ {slack_mod.escape_text(r['closed'])}" if r.get("closed") else f"• {ask}")
    if len(rows) > LIST_MAX:
        lines.append(f"and {len(rows) - LIST_MAX} more")
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{head}*\n" + "\n".join(lines)}}]
    if open_:
        blocks.append(_link_block(link))
    return {"channel": channel, "text": head if open_ else head.rstrip("."), "blocks": blocks,
            "unfurl_links": False, "unfurl_media": False}


def _parse(v) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


class WaitingSlack:
    """The reader. `waiting_for(person, now)` is factory_api.waiting_for_person; `send` and
    `lookup` default to Slack's API and are handed in by tests."""

    def __init__(self, store, waiting_for, *, send=None, update=None, lookup=None, clock=now_utc):
        self.store, self.waiting_for, self.clock = store, waiting_for, clock
        self._send = send or self._post
        self._update = update or self._post_update
        self._lookup = lookup or self._lookup_email
        self._users: dict[str, tuple[str | None, datetime]] = {}
        self._logged: set[str] = set()
        self._no_scope = False                 # the last lookup said the bot lacks users:read.email
        self._refused: str | None = None       # Slack refused the app itself (a revoked token, a scope)
        self._token: str | None = None         # a hash of the token the two above were learned with
        self.not_found: set[str] = set()       # people whose email Slack does not know
        self.send_failed: dict[str, str] = {}  # person -> why Slack refused their last message

    # ── Slack ──
    async def _call(self, method: str, token: str, msg: dict) -> tuple[dict | None, str | None, bool]:
        """(Slack's answer, None, _) when it took the call, else (None, error, retry)."""
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as cx:
                r = await cx.post(f"{slack_mod.API_BASE}/{method}", json=msg,
                                  headers={"authorization": f"Bearer {token}"})
            try:
                data = r.json()
            except ValueError:
                data = None
        except httpx.HTTPError as e:
            return None, f"could not reach Slack: {type(e).__name__}", True
        ok, error, retry = slack_mod.classify(r.status_code, data)
        return (data, None, False) if ok else (None, error, retry)

    async def _post(self, token: str, msg: dict) -> tuple[dict | None, str | None, bool]:
        """Send a message: ({channel, ts} of the message Slack made, None, False) or (None, error, retry).
        A message to a user id lands in the bot's DM with them, whose channel id is what an edit names."""
        data, err, retry = await self._call("chat.postMessage", token, msg)
        return ({"channel": data.get("channel"), "ts": data.get("ts")} if data else None), err, retry

    async def _post_update(self, token: str, msg: dict) -> tuple[bool, str | None, bool]:
        """Edit a message (`msg` names its channel and ts): (ok, error, retry)."""
        data, err, retry = await self._call("chat.update", token, msg)
        return data is not None, err, retry

    async def _lookup_email(self, token: str, email: str) -> tuple[str | None, str | None]:
        """(Slack user id, None), (None, None) when Slack knows no one by this email, or
        (None, Slack's error) when it could not say."""
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT) as cx:
                r = await cx.get(f"{slack_mod.API_BASE}/users.lookupByEmail", params={"email": email},
                                 headers={"authorization": f"Bearer {token}"})
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            return None, f"could not reach Slack: {type(e).__name__}"
        if data.get("ok"):
            return (data.get("user") or {}).get("id"), None
        if data.get("error") == "users_not_found":
            return None, None
        return None, str(data.get("error") or f"HTTP {r.status_code}")

    async def slack_user(self, token: str, email: str, now: datetime) -> tuple[str | None, str | None]:
        """The person's Slack user id by email, kept for LOOKUP_TTL (a miss too, so a person who
        is not in the workspace is not looked up every minute)."""
        key = email.strip().lower()
        hit = self._users.get(key)
        if hit and now - hit[1] < LOOKUP_TTL:
            return hit[0], None
        return await self._look_up(token, key, now)

    async def _look_up(self, token: str, key: str, now: datetime) -> tuple[str | None, str | None]:
        """One lookup by email, kept when Slack answered. It is also what says whether the bot can
        look people up at all: a missing scope stays known until a lookup gets an answer again."""
        uid, err = await self._lookup(token, key)
        code = slack_code(err)
        if err is None:
            self._users[key] = (uid, now)
            self._no_scope = False
            self._refused = None               # Slack took the token: whatever it refused is past
        elif code == "missing_scope":
            self._no_scope = True
        elif code in APP_REFUSED:
            self._refused = APP_REFUSED[code]
        return uid, err

    @property
    def problem(self) -> str | None:
        """The cell-wide reason nobody gets a message, for everyone's Settings."""
        return NO_SCOPE if self._no_scope else self._refused

    def _sync_token(self, token: str | None) -> None:
        """A new token, or none: what Slack refused under the old one says nothing about this one.
        So disconnecting Slack, or connecting it again, clears every notice it left (the missing
        email scope too; the next lookup learns it again if it still holds)."""
        h = hashlib.sha256(token.encode()).hexdigest() if token else None
        if h != self._token:
            self._token = h
            self._refused, self._no_scope = None, False
            self.send_failed.clear()

    def switched(self, person_id: str, on: bool) -> None:
        """The person switched their messages on or off: a notice about an old message goes."""
        set_on(self.store, person_id, on)
        self.send_failed.pop(person_id, None)

    def _log_once(self, key: str, text: str) -> None:
        if key not in self._logged:
            self._logged.add(key)
            log.warning("%s", text)
            print(f"[tares] waiting on Slack: {text}", flush=True)

    # ── one read ──
    def people(self) -> list[dict]:
        """Everyone who could be told: on the cell, someone (not the unclaimed `local`), with an email."""
        return [p for p in self.store.list_people()
                if not p.get("removed_at") and owners_mod.claimed(p) and (p.get("email") or "").strip()]

    async def read_once(self) -> dict:
        """Read every person's list once and send what is new. Returns {sent, people} for tests
        and the log; {skipped} when Slack is not connected."""
        token = slack_mod.resolve_token(self.store)[0]
        self._sync_token(token)
        if not token:
            return {"skipped": "slack is not connected", "sent": 0}
        now = self.clock()
        last = _parse(self.store.get_setting(LAST_READ))
        away = last is None or now - last > GAP
        self.store.set_setting(LAST_READ, now.isoformat())
        people = self.people()
        if self._no_scope and people:
            # the scope was missing: ask once whether it is there now, so the notice in Settings
            # goes as soon as the app is reinstalled, not only when something new waits
            await self._look_up(token, people[0]["email"].strip().lower(), now)
        sent = 0
        for p in people:
            try:
                n = await self._read_person(token, p, now, away)
            except asyncio.CancelledError:
                raise
            except Exception as e:      # one person's list never stops the others'
                self._log_once(f"read:{p['id']}:{type(e).__name__}",
                               f"could not read what waits for {p['id']}: {type(e).__name__}: {e}")
                continue
            sent += n
        return {"sent": sent}

    async def _read_person(self, token: str, p: dict, now: datetime, away: bool) -> int:
        pid = p["id"]
        items = await asyncio.to_thread(self.waiting_for, p, now)
        await self._close_gone(token, pid, {i["id"] for i in items})
        told = await asyncio.to_thread(self.store.told_items, pid)
        new = [i for i in items if i["id"] not in told]
        if SEEN not in told or away or not is_on(self.store, pid):
            # what waits now was not new to this reader: recorded, never sent
            await asyncio.to_thread(self.store.mark_waiting_told, pid, [SEEN, *[i["id"] for i in new]], False, now)
            return 0
        if not new:
            return 0
        user, err = await self.slack_user(token, p["email"], now)
        if err == "missing_scope":
            self._log_once("missing_scope", NO_SCOPE)
            await asyncio.to_thread(self.store.mark_waiting_told, pid, [i["id"] for i in new], False, now)
            return 0
        if err:
            # Slack could not say who they are this time: the items stay new for the next read
            self._log_once(f"lookup:{err}", f"could not find {pid} on Slack: {err}")
            return 0
        if user is None:
            self.not_found.add(pid)
            await asyncio.to_thread(self.store.mark_waiting_told, pid, [i["id"] for i in new], False, now)
            return 0
        self.not_found.discard(pid)
        # recorded first: a crash between the two can lose a message, never send one twice
        await asyncio.to_thread(self.store.mark_waiting_told, pid, [i["id"] for i in new], True, now)
        if len(new) > BURST:
            # many at once (a crew that just reached a gate): one message that lists them
            rows = [{"ask": _ask(i), "closed": None} for i in new]
            batches = [(new, list_message(user, rows, item_link()))]
        else:
            batches = [([i], message(user, i, item_link(i["id"]))) for i in new]
        sent, again = 0, []
        for its, msg in batches:
            ref, err, retry = await self._send(token, msg)
            if not ref:
                self._log_once(f"send:{err}", f"could not message {pid} about {its[0]['id']}: {err}")
                if retry:
                    # Slack was busy or down: the items are new again for the next read
                    again += [i["id"] for i in its]
                elif slack_code(err) in APP_REFUSED:
                    # the app itself was refused: everyone's Settings says so, not only this person's
                    self._refused = APP_REFUSED[slack_code(err)]
                else:
                    # Slack will not take it (a closed DM, a deactivated user): say so in their Settings
                    self.send_failed[pid] = PERSON_REFUSED.get(slack_code(err), OTHER_REFUSED)
                continue
            sent += 1
            self.send_failed.pop(pid, None)
            self._refused = None
            if ref.get("channel") and ref.get("ts"):
                await asyncio.to_thread(self.store.set_told_message, pid, [(i["id"], _ask(i)) for i in its],
                                        ref["channel"], ref["ts"])
        if again:
            await asyncio.to_thread(self.store.forget_waiting_told, pid, again)
        return sent

    async def _close_gone(self, token: str, pid: str, waiting: set[str]) -> None:
        """Edit the message of every item it told about that no longer waits, to say who answered it
        and where (or that it no longer waits). One edit per message, however many of its items went."""
        gone = [r for r in await asyncio.to_thread(self.store.open_told, pid) if r["item"] not in waiting]
        by_msg: dict[tuple[str, str], dict[str, str]] = {}
        for r in gone:
            answer = await asyncio.to_thread(self.store.last_answer, answers_mod.item_ids(r["item"]))
            by_msg.setdefault((r["channel"], r["ts"]), {})[r["item"]] = closed_line(answer, pid)
        for (channel, ts), closed in by_msg.items():
            rows = await asyncio.to_thread(self.store.told_message, pid, channel, ts)
            rows = [{**r, "closed": r["closed"] or closed.get(r["item"])} for r in rows]
            if len(rows) == 1:
                msg = closed_message(channel, rows[0]["ask"] or "", rows[0]["closed"])
            else:
                msg = list_message(channel, rows, item_link())
            ok, err, retry = await self._update(token, {**msg, "ts": ts})
            if ok or not retry:
                # a refusal that will not change (the message was deleted) is not tried every minute
                await asyncio.to_thread(self.store.close_told, pid, closed)
            if not ok:
                self._log_once(f"update:{err}", f"could not edit the message to {pid}: {err}")

    async def run(self, stop: asyncio.Event) -> None:
        """Read every TICK_SECONDS until `stop`. The first read waits one tick, so a daemon's
        start does not reach Slack at once. Never stops on an error."""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=TICK_SECONDS)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await self.read_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log_once(f"read:{type(e).__name__}", f"read failed: {type(e).__name__}: {e}")

    def status_for(self, person: dict | None) -> dict:
        """What Settings shows the person: their choice, whether Slack is connected, whether the
        reader could find them there (None until it tried), and a problem: the cell-wide one (the
        app's scope or token), else why Slack refused this person's last message. `claimed` is
        false for the unclaimed `local` of a cell of one, whom the reader never messages."""
        pid = (person or {}).get("id")
        token = slack_mod.resolve_token(self.store)[0]
        self._sync_token(token)
        connected = bool(token)
        found = None
        if pid and pid in self.not_found:
            found = False
        elif person and self._users.get((person.get("email") or "").strip().lower(), (None,))[0]:
            found = True
        return {"on": bool(pid) and is_on(self.store, pid), "connected": connected,
                "claimed": bool(person) and owners_mod.claimed(person),
                "has_email": bool((person or {}).get("email")), "found": found,
                "problem": (self.problem or (self.send_failed.get(pid) if pid else None)) if connected else None}


def register(app, h: Deps) -> None:
    """GET and PUT /api/me/slack: the caller's own switch for these messages, and what Settings
    says about it. A credential with no person has nothing to switch. The reader is
    `h.waiting_slack`."""
    store, reader = h.store, h.waiting_slack

    def person_of(request: Request) -> dict:
        person = h.current_person(request)
        if not person or not person.get("id"):
            h.err(ValueError("this key is no person, so nothing waits for it on Slack"), 400)
        return store.get_person(person["id"]) or person

    @app.get("/api/me/slack")
    def get_my_slack(request: Request):
        """Whether the caller is told on Slack when something new waits for them (on until they
        switch it off), whether Slack is connected, and whether Slack knows their email."""
        return reader.status_for(person_of(request))

    @app.put("/api/me/slack")
    def put_my_slack(request: Request, body: dict = Body(...)):
        """Switch the caller's messages on or off: {"on": true|false}."""
        if not isinstance(body.get("on"), bool):
            h.err(ValueError("send on as true or false"), 400)
        p = person_of(request)
        reader.switched(p["id"], body["on"])
        return reader.status_for(p)
