"""The watch's idle-wake step: wake an idle station only when Tares has work for it (TR-961).

Ports these functions of `claude-plugin/bin/factory`: wake_base_min, iw_scan_reviewer, iw_scan_builder,
iw_scan_releaser, iw_scan_orchestrator, iw_work_prompt, idle_wake_plan and idle_wake_send. The wake file
helpers (wake_read, wake_update) live in `state`, `idle_wake_state` and `iw_launch_note` in `launch`,
`station_updated` in `claude`, and `rearm_text` in `lifecycle`.

With the crew setting idle_wake on, a station holds no tick of its own. Each round the watch looks at Tares
and wakes an idle station with one message when it has something to do, and sends a liveness wake when nothing
has happened for a while: after 15 minutes (reviewer), 20 (orchestrator) or 30 (builder, releaser), then 30,
then 45 and every 45 after. A wake is a restart in the same conversation. What a wake has already told a
station lives in stations/<station>.wake. With the setting off none of this runs and no file is written,
except for a station that was told to drop its tick: it is told once to arm it again.

Differences from bash
  * Bash decides what to do for a station in one `elif` chain (stuck, regrant, idle wake, pace, move onto an
    updated plugin), so a station gets at most one restart a round. Here every step is its own pass over the
    stations, in the order of `watch.STEP_NAMES`. A station that an earlier step restarted is not between turns,
    so this step leaves it alone: the one restart a station a round holds.
  * Bash re-reads Tares and the settings for each send (it clears TARES_STATE and SETTINGS); so does this, with
    a client of its own.
  * Bash's first look at the orchestrator only sets the baseline, so what came between its last turn and that look
    (its own question answered, a project handed over, a ticket made ready) was taken as seen. Here the first
    look finds that pending, by the station's start, its last activity and the times Tares gives (TR-1861).

Standard library plus the crew modules.
"""
from __future__ import annotations

import math
import os
import re
import sys
import time

from . import claude, launch, lifecycle, locks, pace, proc, state
from .claude import SessionListUnreadableError
from .client import TaresClient, TaresHTTPError, cksum, uri
from .errors import CrewError, LimitHeldError, NotBetweenTurnsError
from .paths import CrewPaths

ROLES = ("orchestrator", "reviewer", "releaser", "builder")
STALL_AFTER = 45 * 60   # seconds a held ticket may go without news before the orchestrator is told
DESK_ASK_EVERY = 3600   # seconds an open desk item waits before the orchestrator is told to ask again
KEYS_SHOWN = 5
KEY_CHARS = 80
DEFAULT_SETTLE = 600   # seconds a session may be active after a wake before the clock restarts (FACTORY_WAKE_SETTLE)

_RELEASE = re.compile(r"(^|[^A-Za-z])RELEASE([^A-Za-z]|$)")
_CLOSED_AT = re.compile(r"^(?P<t>[0-9T:-]+)(\.[0-9]+)?(?P<z>Z|[+-][0-9]{2}:[0-9]{2})?$")
_SPACE = " \t\r\n\v\f"   # sed's [[:space:]]


class ScanError(Exception):
    """Tares gave an answer a scan cannot read: the scan fails and the station is not woken."""


def wake_base_min(role: str) -> int:
    """Minutes of quiet before the first liveness wake."""
    return {"reviewer": 15, "orchestrator": 20}.get(role, 30)


# ---------- reading what Tares says, the way jq would ----------


def _alt(*values):
    """jq's `a // b // c`: the first value that is neither null nor false."""
    for v in values:
        if v is not None and v is not False:
            return v
    return values[-1]


def _get(obj, key):
    """jq's `.key`: null for null, an error for anything that is not an object."""
    if obj is None:
        return None
    if not isinstance(obj, dict):
        raise ScanError(f"cannot index {type(obj).__name__} with {key!r}")
    return obj.get(key)


def _list(value) -> list:
    """jq's `(x // [])[]`: null and false are an empty list; anything else must be an array."""
    value = _alt(value, [])
    if not isinstance(value, list):
        raise ScanError("expected an array")
    return value


def _text(value) -> str:
    """What a jq string interpolation makes of a value."""
    return value if isinstance(value, str) else state.dumps_compact(value)


def _json(client: TaresClient, path: str):
    try:
        return state.loads_json(client.tares_http("GET", path))
    except (TaresHTTPError, ValueError) as e:
        raise ScanError(str(e)) from None


def _head7(head) -> str:
    if not isinstance(head, str):
        raise ScanError("head is not text")
    return head[:7]


# ---------- what each role has to do ----------
# Each scan gives {pending: [{key, text}], live: bool}; the orchestrator's also carries the baseline it compares
# with. A key names one thing to do once. A scan raises ScanError when Tares cannot be read.


def scan_reviewer(client: TaresClient, paths: CrewPaths, s: str) -> dict:
    """The review queue's PRs without a current verdict, once per head."""
    q = _json(client, "/api/review-queue?mine=1")
    pending = []
    for item in _list(_get(q, "queue")):
        verdict = _get(item, "verdict")
        if verdict is None or not _alt(_get(verdict, "current"), False):
            head = _alt(_get(item, "head"), "")
            project = _get(item, "project")
            pending.append({
                "key": f"rv:{_text(project)}/{_text(_get(item, 'ticket'))}@{_text(head)}",
                "text": f"{_text(_alt(_get(item, 'project_name'), project))} {_text(_get(item, 'ticket'))} "
                        f"at {_head7(head)}"})
    return {"pending": pending, "live": True}


def scan_builder(client: TaresClient, paths: CrewPaths, s: str) -> dict:
    """The tickets it holds that need it: changes asked for, a verdict, or failed CI."""
    project = state.stations_get(s, "project", paths=paths)
    uid = ""
    for p in _list(_get(_json(client, "/api/crew/projects"), "projects")):
        if _get(p, "name") == project or _get(p, "id") == project:
            found = _get(p, "id")
            uid = "" if found is None or found is False else state.jq_raw(found)
            break
    if not uid:
        return {"pending": [], "live": False}
    doc = _json(client, f"/api/projects/{uri(uid)}/tickets")
    mine = [t for t in _list(_get(doc, "tickets"))
            if _get(t, "holder") == s and _get(t, "stage") in ("review", "changes")]
    pending = []
    for t in mine:
        pr = _alt(_get(t, "pr"), {})
        verdict = _get(t, "verdict")
        vd = ""
        if verdict is not None and _alt(_get(verdict, "current"), False) and _get(verdict, "verdict") in ("pass", "changes", "block"):
            vd = verdict["verdict"]
        ci = _get(pr, "ci")
        if not (_get(t, "stage") == "changes" or vd != "" or ci == "failure"):
            continue
        label = _text(_get(t, "label"))
        if vd != "":
            why = f"verdict {vd}"
        elif ci == "failure":
            why = "CI failed"
        else:
            why = "changes asked for"
        pending.append({"key": f"bd:{label}@{_text(_alt(_get(pr, 'head'), ''))}|{vd}|{_text(_alt(ci, ''))}",
                        "text": f"{label} ({why})"})
    return {"pending": pending, "live": bool(mine)}


def scan_releaser(client: TaresClient, paths: CrewPaths, s: str) -> dict:
    """RELEASE lines under Undelivered in the orchestrator's report, once per line."""
    f = paths.reports_dir / f"{state.crew_orchestrator(paths)}.md"
    if not f.is_file():
        return {"pending": [], "live": True}
    try:
        lines = f.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError as e:
        raise ScanError(str(e)) from None
    pending, under = [], False
    for raw in lines:
        if raw.startswith("## "):
            under = raw.startswith("## Undelivered")
        if not (under and _RELEASE.search(raw)):
            continue
        line = raw.strip(_SPACE)
        if line:
            pending.append({"key": f"rl:{cksum(line.encode('utf-8'))}", "text": line})
    return {"pending": pending, "live": True}


def _secs(closed_at):
    """The epoch seconds of a closed_at time (a UTC time with an optional fraction and offset); None when
    it is not one."""
    if not isinstance(closed_at, str):
        return None
    m = _CLOSED_AT.match(closed_at)
    if not m:
        return None
    t = claude.iso_epoch(m.group("t") + "Z")
    if t is None:
        return None
    z = m.group("z") or "Z"
    if z == "Z":
        return t
    sign = -1 if z[0] == "-" else 1
    return t - sign * (int(z[1:3]) * 3600 + int(z[4:6]) * 60)


def _my_work(client: TaresClient):
    """What /api/crew/my-work says, or None from a Tares that does not have the route (older: skip the signal)."""
    try:
        return state.loads_json(client.tares_http("GET", "/api/crew/my-work"))
    except TaresHTTPError as e:
        if e.status == 404:
            return None
        raise ScanError(str(e)) from None
    except ValueError as e:
        raise ScanError(str(e)) from None


def _work_items(doc) -> list:
    """The orchestrator's tickets and milestones that want it, as [{key, text}]: tickets that can start, tickets
    that came back from review enough times to reach a new ladder step, milestones whose tickets are all
    delivered, and led projects with every milestone accepted (`fin:`, TR-1949), ready to ask if they are done."""
    items = []
    for t in _list(_get(doc, "ready")):
        project, ticket = _text(_get(t, "project")), _text(_get(t, "ticket"))
        items.append({"key": f"rd:{project}/{ticket}", "text": f"ticket {ticket} of {project} is ready to start"})
    for t in _list(_get(doc, "bouncing")):
        project, ticket, ladder = _text(_get(t, "project")), _text(_get(t, "ticket")), _text(_get(t, "ladder"))
        items.append({"key": f"bn:{project}/{ticket}@{ladder}",
                      "text": f"ticket {ticket} of {project} bounced again (ladder step {ladder})"})
    for lp in _list(_get(doc, "led_projects")):
        project = _text(_get(lp, "project"))
        for m in _list(_get(lp, "milestones_ready_to_check")):
            items.append({"key": f"ms:{project}/{_text(m)}", "text": f"milestone {_text(m)} of {project} is ready to check"})
        if _get(lp, "ready_to_finish") is True:   # every milestone accepted (TR-1949)
            items.append({"key": f"fin:{project}",
                          "text": f"project {project} has every milestone accepted, ask if it is done"})
    return items


def _stall_items(doc, client: TaresClient, paths: CrewPaths) -> list:
    """The held tickets that stopped moving, as [{key, text}]: a ticket whose builder owes the next step (stage todo,
    doing or changes, or none yet) with no news for STALL_AFTER seconds, and a ticket in changes whose holder is no longer
    running. A ticket whose row has no `updated_at` (a Tares before that field) gives no stall signal; the
    liveness signal needs only the stage and the holder."""
    items, now, running = [], state.now_s(), {}
    known = state.stations_load(paths)
    for t in _list(_get(doc, "in_progress")):
        project, ticket = _text(_get(t, "project")), _text(_get(t, "ticket"))
        stage, holder = _get(t, "stage"), _get(t, "holder")
        if stage not in ("", "todo", "doing", "changes"):   # "" is held but not started: the same as todo
            continue
        at = _get(t, "updated_at")
        when = _secs(at)
        if when is not None and now - when > STALL_AFTER:
            items.append({"key": f"st:{project}/{ticket}@{at}",
                          "text": f"ticket {ticket} of {project} has had no news for {(now - when) // 60} minutes"})
        if stage == "changes" and isinstance(holder, str) and holder in known:   # a station this crew does not know is not ours to call gone
            if holder not in running:
                try:
                    running[holder] = proc.is_alive(holder, "", proc.binary(client.env, paths), paths)
                except (SessionListUnreadableError, CrewError):
                    running[holder] = True   # not known to be gone: no wake on a reading that failed
            if not running[holder]:
                items.append({"key": f"gone:{project}/{ticket}@{_text(_alt(_get(t, 'head'), ''))}",
                              "text": f"ticket {ticket} of {project} is in changes and {holder} is not running"})
    return items


def _desk_items(doc, now: int) -> list:
    """The open desk items to tell the orchestrator about, as [{key, text}]. In its first hour an item someone
    else filed (the merge queue, Tares, a station's block) is new to it: `dk:<label>@0`, once (TR-1947); one it
    filed itself (`filed_by` orchestrator) is not. After that, one key per full hour it has been open, so each
    wakes it at most once an hour to ask again. An item whose `created_at` is not a time is keyed on the clock
    hour instead."""
    items = []
    for d in _list(_get(doc, "desk")):
        label = _text(_alt(_get(d, "label"), ""))
        if not label:
            continue
        since = _secs(_get(d, "created_at"))
        hours = now // DESK_ASK_EVERY if since is None else (now - since) // DESK_ASK_EVERY
        project = _get(d, "project_name")
        where = f" of {_text(project)}" if project else ""
        if hours < 1:
            if _get(d, "filed_by") != "orchestrator":
                items.append({"key": f"dk:{label}@0", "text": f"desk item {label}{where} was filed, ask it"})
            continue
        items.append({"key": f"dk:{label}@{hours}", "text": f"desk item {label}{where} is still open, ask again"})
    return items


def _takeover_items(projs) -> list:
    """The projects the person took over and the orchestrator has not released, as [{key, text}]."""
    items = []
    for p in _list(_get(projs, "releasing")):
        pid = _text(_get(p, "id"))
        items.append({"key": f"rl:{pid}", "text": f"project {_text(_alt(_get(p, 'name'), pid))} was taken over, release it"})
    return items


def _keep_seen(seen: list, current: list) -> list:
    """The work keys already told, without the desk, takeover and finish keys that no longer show: an item
    answered, a project released, or one that got new work after it was ready to finish (TR-1949), is forgotten,
    so the same project taken over again, or ready to finish again, wakes it again."""
    return [k for k in seen if not (isinstance(k, str) and k.startswith(("dk:", "rl:", "fin:"))) or k in current]


def _console(answer) -> bool:
    """Was this desk answer given in the console, or any way but a station recording its person's words from
    their session? Tares says so (`answered_in`, TR-1896); an older Tares does not, and its answers are read as
    before. Only an answer a station recorded is one the orchestrator may have recorded itself: a console answer
    is news to it whatever it did after the answer closed (a turn that started for something else may well have
    missed it: `desk_list` shows open items unless asked for answered ones)."""
    return _get(answer, "answered_in") == "console"


def _first_look(answers: list, project_rows: list, ready_items: list, ready_since: dict, since,
                start=None) -> tuple:
    """(pending, desk mark, project ids, ready keys) of the orchestrator's first look (TR-1861). `since` is when
    it last knew the state: the later of its start and its last activity. A desk answer closed after it, a
    project handed over after it and a ticket made ready after it are pending, though they came before this
    look; nothing older is (a crew started now is not woken for old answers). The baseline the look writes
    leaves them out, so a wake that does not happen is tried again at the next look: the desk mark is the newest
    answer closed before the first pending one, the project ids and ready keys are those not pending. An answer
    given in the console counts from `start` (its start) instead: its last activity does not show it saw it
    (TR-1896)."""
    news = [a for a in answers
            if (_secs(a["closed_at"]) or 0) > (start if start is not None and _console(a) else since)]
    new_projects = [p for p in project_rows if (_secs(_get(p, "handed_over_at")) or 0) > since]
    new_ready = [i for i in ready_items if (ready_since.get(i["key"]) or 0) > since]
    pending = [{"key": f"dk:{_text(_get(a, 'id'))}",
                "text": f"desk answer {_text(_alt(_get(a, 'label'), _get(a, 'id')))} is closed"} for a in news]
    pending += [{"key": f"ph:{_text(_get(p, 'id'))}",
                 "text": f"project {_text(_alt(_get(p, 'name'), _get(p, 'id')))} was handed over"} for p in new_projects]
    pending += new_ready
    low = min((a["closed_at"] for a in news), default=None)
    mark = max((a["closed_at"] for a in answers if a not in news and (low is None or a["closed_at"] < low)),
               default="")
    new_ids = [_get(p, "id") for p in new_projects]
    return (pending, mark, [_get(p, "id") for p in project_rows if _get(p, "id") not in new_ids],
            {i["key"] for i in new_ready})


def scan_orchestrator(client: TaresClient, paths: CrewPaths, s: str) -> dict:
    """Desk answers closed, projects handed over, tickets ready, tickets bouncing to a new ladder step, milestones
    ready to check and held tickets that stalled or lost their holder, since the baseline. The first look sets
    it, and finds pending only what came after the orchestrator last knew the state (`_first_look`, TR-1861)."""
    desk = _json(client, "/api/desk?state=answered&mine=1")
    projs = _json(client, "/api/crew/projects")
    work = _my_work(client)
    items = None if work is None else (_work_items(work) + _stall_items(work, client, paths)
                                       + _desk_items(work, state.now_s()) + _takeover_items(projs))
    work_keys = [] if items is None else [i["key"] for i in items]
    orch = state.crew_orchestrator(paths)
    base = state.wake_read(orch, paths)["baseline"]
    act = proc.station_updated(orch, paths)   # an answer the orchestrator itself recorded is not news to it
    # A permission request (an item with a command) wakes the station it names through its grant: the watch's
    # regrant step restarts that station. One that names the orchestrator itself is also taken here, since an
    # answer that makes no grant (a "no", or an answer given as a reply) restarts nobody (TR-1879); one that was
    # granted restarted the orchestrator after it closed, so `act` below leaves it out.
    answers = [a for a in _list(_get(desk, "desk"))
               if _get(a, "closed_at") is not None and (_get(a, "command") is None or _get(a, "station") == orch)]
    dmax = max((a["closed_at"] for a in answers), default="")
    project_rows = _list(_get(projs, "projects"))
    ids = [_get(p, "id") for p in project_rows]
    try:
        if base is None:
            # It was asked nothing before this look, but it may have been waiting for something that came
            # meanwhile: its own question answered while it waited between turns (TR-1861). Without a start
            # recorded for it (an older stations.json) the look only sets the baseline, as before.
            start = _secs(state.stations_get(orch, "startedAt", paths=paths))
            pending, mark, keep_ids, new_keys = [], dmax, ids, set()
            if start is not None:
                since = start if act is None else max(start, act)
                ready = [] if work is None else [i for i in _work_items(work) if i["key"].startswith("rd:")]
                when = {} if work is None else {
                    f"rd:{_text(_get(t, 'project'))}/{_text(_get(t, 'ticket'))}": _secs(_get(t, "ready_since"))
                    for t in _list(_get(work, "ready"))}
                pending, mark, keep_ids, new_keys = _first_look(answers, project_rows, ready, when, since, start)
            first = {"desk": mark, "projects": keep_ids}
            if items is not None:
                first["work"] = sorted(set(work_keys) - new_keys)
            return {"first": True, "pending": pending, "live": True, "baseline": first}
        base_desk = _alt(_get(base, "desk"), "")
        known = _alt(_get(base, "projects"), [])
        if not isinstance(known, list):
            raise ScanError("baseline projects is not an array")
        pending = []
        for a in answers:
            if not a["closed_at"] > base_desk:
                continue
            if act is not None and not _console(a):   # one it may have recorded itself (TR-1896: not a console one)
                when = _secs(a["closed_at"])
                if (act + 1 if when is None else when) <= act:
                    continue
            pending.append({"key": f"dk:{_text(_get(a, 'id'))}",
                            "text": f"desk answer {_text(_alt(_get(a, 'label'), _get(a, 'id')))} is closed"})
        for p in project_rows:
            if _get(p, "id") not in known:
                pending.append({"key": f"ph:{_text(_get(p, 'id'))}",
                                "text": f"project {_text(_alt(_get(p, 'name'), _get(p, 'id')))} was handed over"})
        baseline = {"desk": max(dmax, base_desk), "projects": sorted(set(known + ids), key=state.dumps_compact)}
        if items is not None:
            seen_work = _get(base, "work")
            if isinstance(seen_work, list):
                pending += [i for i in items if i["key"] not in seen_work]
            else:   # a baseline from before this signal: its first look only sets the work part, and keeps it now
                seen_work = []
                try:
                    state.wake_update(orch, {"baseline": {**base, "work": sorted(set(work_keys))}}, paths)
                except OSError:
                    pass
            kept = _keep_seen(seen_work, work_keys)
            if kept != seen_work:   # forgotten now, not at the next wake, so a quick second takeover still wakes it
                try:
                    state.wake_update(orch, {"baseline": {**base, "work": sorted(set(kept))}}, paths)
                except OSError:
                    pass
            baseline["work"] = sorted(set(kept + work_keys))
        elif isinstance(_get(base, "work"), list):
            baseline["work"] = base["work"]
        return {"live": True, "pending": pending, "baseline": baseline}
    except TypeError as e:   # a time that is not text, an id that cannot be ordered
        raise ScanError(str(e)) from None


SCANS = {"reviewer": scan_reviewer, "builder": scan_builder, "releaser": scan_releaser,
         "orchestrator": scan_orchestrator}


def work_prompt(role: str, items: str) -> str:
    if role == "reviewer":
        return f"There is work in the review queue: {items} have no current verdict. Work the queue."
    if role == "builder":
        return (f"Your tickets changed: {items}. Read the reviewer's verdict and CI on the current head and act "
                "on it, as your manual says.")
    if role == "releaser":
        return (f"A RELEASE is waiting for you in the orchestrator's report under Undelivered: {items}. Take it "
                "as your manual says.")
    return f"Something is waiting for you: {items}. Run the whole Tick section of your manual, not only that."


def woke_on(keys: list) -> str:
    """The keys that woke a station, in one short line: each key on one line and cut at KEY_CHARS."""
    def one(key) -> str:
        text = " ".join(str(key).split())
        return text if len(text) <= KEY_CHARS else text[:KEY_CHARS - 3].rstrip() + "..."

    shown = ", ".join(one(k) for k in keys[:KEYS_SHOWN])
    more = f" and {len(keys) - KEYS_SHOWN} more" if len(keys) > KEYS_SHOWN else ""
    return f"Woke on: {shown}{more}."


def liveness_prompt(role: str) -> str:
    what = ("run the whole Tick section of your manual" if role == "orchestrator" else "check your queue")
    return f"Liveness check, nothing is known to be pending: {what} once, then end the turn."


# ---------- deciding and waking ----------


def pace_level(paths: CrewPaths, env=None) -> int:
    """The pace level of the plan; 0 while nothing is paced or the pace is off or unread. This is the reading of
    the round (`pace.current`, the one the revive step uses): bash reads the pace once at the top of a round, and
    its PACE_LEVEL stays 0 unless the reading is active."""
    reading = pace.current(paths, env)
    return reading.level if reading.state == "active" else 0


def _settle(env) -> int:
    text = env.get("FACTORY_WAKE_SETTLE") or str(DEFAULT_SETTLE)
    try:
        return int(float(text))
    except ValueError:
        raise ScanError(f"FACTORY_WAKE_SETTLE is not a number: {text}") from None


def _after(n: int, base: int, level: int) -> int:
    """Seconds of quiet before the n-th liveness wake; pacing waits the longest at once."""
    if level >= 1:
        return 2700
    if n == 0:
        return base * 60
    return 1800 if n == 1 else 2700


def state_for(client: TaresClient, paths: CrewPaths, s: str) -> str:
    """The idle_wake setting as it applies to station `s`. A Codex station (TR-1598) and a GitHub Copilot CLI
    one (TR-1889) hold no schedule of their own, so the factory is what wakes them: for them the setting is
    always on."""
    st = launch.idle_wake_state(client)
    return "on" if st == "off" and _no_tick_of_its_own(s, paths) else st


def _no_tick_of_its_own(s: str, paths: CrewPaths) -> bool:
    """A station that holds no schedule of its own: one on Codex or on GitHub Copilot CLI."""
    return proc.on_codex(s, paths) or proc.on_copilot(s, paths)


def plan(client: TaresClient, paths: CrewPaths, s: str, *, claude_bin=None, now=None):
    """What to tell station `s` now, or None when it is not to be woken. A dict with the station, the state
    of the setting it was decided under, the time, the reason, the prompt, the keys of what is pending, the
    baseline, the wake count and whether it is a work wake."""
    role = state.stations_get(s, "role", paths=paths)
    if role not in ROLES:
        return None
    if state.halted(paths) or not state.stations_get(s, "sessionId", paths=paths):
        return None
    st = state_for(client, paths, s)
    if st == "off":
        if state.wake_read(s, paths)["released"] is not True:
            return None
    elif st != "on":
        return None
    if proc.attached(s, paths) or not proc.at_rest(s, claude_bin, paths):
        return None
    now = state.now_s() if now is None else now
    out = {"station": s, "state": st, "now": now, "keys": [], "baseline": None, "n": 0, "work": False}
    if st == "off":
        out.update(reason="rearm", prompt="idle_wake is off again: re-arm your tick as your manual says.")
        return out

    w = state.wake_read(s, paths)
    try:
        scan = SCANS[role](client, paths, s)
        settle = _settle(client.env)
    except ScanError:
        return None
    upd = proc.station_updated(s, paths)
    level = pace_level(paths, client.env)
    hold = role == "builder" and level >= 2   # a builder told to hold gets no work wake
    c0 = _alt(w["clock"], now)
    if upd is not None and upd > _alt(w["last_wake"], c0) + settle:
        n, clock = 0, upd
    else:
        n, clock = w["n"], c0
    if not scan["live"]:
        n, clock = 0, now
    pending = scan["pending"]
    seen = w["seen"] if isinstance(w["seen"], list) else []
    new = [] if hold else [p for p in pending if p["key"] not in seen]
    keys = [p["key"] for p in pending]
    due = scan["live"] and now - clock >= _after(n, wake_base_min(role), level)
    # A builder with no PR holds no tick, so it counts as released.
    update = {"clock": clock, "n": n, "seen": [k for k in seen if k in keys]}
    if scan.get("first"):
        update["baseline"] = scan["baseline"]
    if not scan["live"]:
        update["released"] = True
    try:
        _wake_update(paths, s, update, lambda now_seen: [k for k in now_seen if k in keys])
    except OSError:
        pass
    out.update(keys=keys, baseline=scan.get("baseline"), n=n)
    note = launch.idle_wake_note(proc.runtime(s, paths))
    if new:
        texts = "; ".join(p["text"] for p in new)
        out.update(work=True, n=0, reason=f"work: {texts}", new=new, role=role, note=note,
                   prompt=_work_wake(role, new, note))
    elif scan["live"] and w["released"] is not True and not _no_tick_of_its_own(s, paths):
        # (a Codex or Copilot station holds no tick to drop: the release below is for Claude Code's; its wake
        # file is marked released by the send that follows any wake)
        # Switched on under a running station: it still holds the tick it armed itself, so tell it now.
        out.update(n=0, reason="release: idle_wake was switched on, telling the station to drop its tick",
                   prompt=f"idle_wake was switched on. {note} Carry on from your report.")
    elif due:
        out.update(n=n + 1, reason=f"liveness: wake {n + 1} with nothing pending",
                   prompt=f"{liveness_prompt(role)} {note} Carry on from your report.")
    else:
        return None
    return out


def _wake_update(paths: CrewPaths, s: str, fields: dict, seen_of=None) -> None:
    """Write these fields of the station's wake state. On Copilot a person's takeover command marks a wake told
    too (person._told_watch, under copilot_station.deliveries): there `seen` is written under that lock, as
    `seen_of` makes it of the `seen` read under it, so neither write loses the other's. Elsewhere `fields` is
    written as it is."""
    if seen_of is None or not proc.on_copilot(s, paths):
        state.wake_update(s, fields, paths)
        return
    from . import copilot_station as cs
    with cs.deliveries(paths, s):
        now_seen = state.wake_read(s, paths)["seen"]
        state.wake_update(s, {**fields, "seen": seen_of(now_seen if isinstance(now_seen, list) else [])}, paths)


def _work_wake(role: str, new: list, note: str) -> str:
    """The prompt of a work wake for the pending items `new` ({key, text})."""
    texts = "; ".join(x["text"] for x in new)
    return f"{work_prompt(role, texts)} {woke_on([x['key'] for x in new])} {note} Carry on from your report."


def _copilot_wake(fresh: TaresClient, paths: CrewPaths, p: dict, claude_bin: str) -> bool:
    """A work wake of a station on Copilot, handed as one step with the look at what is on its way to it
    (copilot_station.deliveries, as a person's takeover command looks, person.copilot_takeover_turn): an item
    a delivery already carries (its wake key; a takeover the command handed carries `rl:<project>`), or that was
    marked told since the round planned (the command marks its takeover so), is left out of the prompt, and
    nothing is handed when nothing is left. The prompt carries its items' keys. False
    when nothing was handed."""
    from . import copilot_station as cs
    s = p["station"]
    with cs.deliveries(paths, s):
        told = state.wake_read(s, paths)["seen"]
        told = told if isinstance(told, list) else []
        new = [x for x in p["new"] if x["key"] not in told and not cs.on_its_way(paths, s, key=x["key"])]
        if not new:
            fresh.say(f"{s}: what it would be woken for is on its way to it already; not waking it")
            return False
        prompt = p["prompt"] if len(new) == len(p["new"]) else _work_wake(p["role"], new, p["note"])
        lifecycle.restart(fresh, paths, [s, prompt], claude_bin=claude_bin, only_between_turns=True,
                          prompt_wait=math.inf, wake_keys=[x["key"] for x in new], hand_only=True)
    return True


@locks.scoped   # the station's lock goes with its wake, as with the end of bash's per-station subshell (TR-1171)
def send(client: TaresClient, paths: CrewPaths, p: dict, *, claude_bin: str) -> None:
    """Restart the station `plan` chose, in the same conversation. Never raises for a station that cannot be
    woken: it is said, and tried again next round."""
    s = p["station"]
    fresh = TaresClient(paths, client.env, client.say)   # Tares and the settings, read again
    try:
        if not fresh.tares_on():
            return
        if state_for(fresh, paths, s) != p["state"]:
            return   # the setting changed since the round began
        if (state.halted(paths) or proc.attached(s, paths)
                or not proc.at_rest(s, claude_bin, paths)):
            return   # it started something since the first check, or it waits on a prompt
        client.say(f"waking {s} ({p['reason'].split(':')[0]}); restarting it in the same conversation")
        try:
            if p.get("new") and proc.on_copilot(s, paths):
                if not _copilot_wake(fresh, paths, p, claude_bin):
                    return
            else:
                lifecycle.restart(fresh, paths, [s, p["prompt"]], claude_bin=claude_bin, only_between_turns=True,
                                  prompt_wait=math.inf)
        except LimitHeldError as e:   # TR-1597: the wake waits for the account's limit to reset
            client.say(f"{e}; the wake is kept for after the reset")
            return
        except NotBetweenTurnsError:
            client.say(f"{s} started a turn; not waking it, will look again next round")
            return
        except (CrewError, OSError) as e:   # a restart that hits the disk is no different from a refused one
            sys.stdout.flush()
            print(getattr(e, "line", None) or str(e), file=sys.stderr)
            client.say(f"could not wake {s}; will try again next round")
            return
        state.event("idle_wake", s, p["reason"], paths=paths)
    finally:
        fresh.close()
    fields = {"last_wake": p["now"], "clock": p["now"], "n": p["n"], "released": p["state"] == "on"}
    if p["work"]:
        fields["seen"] = p["keys"]
    if p["baseline"] is not None:
        fields["baseline"] = p["baseline"]
    try:   # a mark made since the round planned is kept (_wake_update)
        _wake_update(paths, s, fields, (lambda now_seen: p["keys"] + [k for k in now_seen if k not in p["keys"]])
                     if p["work"] else None)
    except OSError:
        pass


# ---------- the step ----------


def step(paths: CrewPaths, *, env=None, claude_bin=None) -> None:
    """One round of the idle wake: every active, live station of a crew role that is between turns and has work
    (or is due its liveness wake) is restarted with a message. A round the revive step could not read the session
    list for does nothing here either, and a station it skipped, revived or restarted this round is left alone, as bash's
    elif chain leaves it."""
    from . import watch_revive   # the module, not `last`: the revive step rebinds `last` every round
    env = os.environ if env is None else env
    if watch_revive.last.unread:
        return
    names = [k for k, v in state.stations_load(paths).items() if isinstance(v, dict) and v.get("status") == "active"]
    if not names:
        return
    if claude_bin is None:
        claude_bin = proc.binary(env, paths)
    client = TaresClient(paths, env)
    try:
        for s in names:
            role = state.stations_get(s, "role", paths=paths)
            if role == "helper":
                continue
            if role == "builder" and paths.station_file(s, "done").is_file():
                continue
            if s in watch_revive.last.handled:
                continue
            try:
                if not proc.is_alive(s, "", claude_bin, paths):
                    continue
            except SessionListUnreadableError:
                client.say(f"skipping {s} this round")
                continue
            try:
                p = plan(client, paths, s, claude_bin=claude_bin)
                if p is not None:
                    send(client, paths, p, claude_bin=claude_bin)
            except SessionListUnreadableError:
                client.say(f"skipping {s} this round")
            except CrewError as e:
                client.say(e.message)
    finally:
        client.close()


_ANSWERED_OFF: dict = {}     # crew home -> when to ask again, for a Tares without /api/desk/answered (the round wakes meanwhile)
_ANSWERED_DONE: dict = {}    # crew home -> the latest answer time the console tick has already acted on
_ANSWERED_WAIT: dict = {}    # crew home -> when to try again after a wake that did not happen
_OFF_FOR = 600.0             # seconds before a Tares that lacked the route is asked again (it may have been upgraded)
_RETRY_AFTER = 30.0          # seconds before a wake that did not happen is tried again


def console_tick(paths: CrewPaths, *, env=None, claude_bin=None) -> None:
    """One tick of the nap: a desk answer closed since the orchestrator's baseline wakes it now, not at the next
    round. One small call asks whether anything was answered; only a yes reads the desk and plans the wake, and
    only for the orchestrator, between turns. A Tares without the route keeps the round's behaviour."""
    home = str(paths.home)
    now = time.monotonic()
    if now < _ANSWERED_OFF.get(home, 0.0) or now < _ANSWERED_WAIT.get(home, 0.0):
        return
    env = os.environ if env is None else env
    orch = state.crew_orchestrator(paths)
    if (state.stations_get(orch, "status", paths=paths) != "active" or state.halted(paths)
            or not state.stations_get(orch, "sessionId", paths=paths)):
        return
    base = state.wake_read(orch, paths)["baseline"]
    if not isinstance(base, dict) or not isinstance(_alt(_get(base, "desk"), ""), str):
        return   # the first look sets the baseline: the round does that
    since = max(_alt(_get(base, "desk"), ""), _ANSWERED_DONE.get(home, ""))   # nothing already acted on is asked about again
    client = TaresClient(paths, env)
    try:
        if not client.tares_on():
            return
        try:
            doc = state.loads_json(client.tares_http("GET", "/api/desk/answered?mine=1&since=" + uri(since)))
        except TaresHTTPError as e:
            if e.status == 404:
                _ANSWERED_OFF[home] = now + _OFF_FOR
            return
        except ValueError:
            return
        latest, count = _get(doc, "latest"), _get(doc, "count")
        if not isinstance(latest, str) or not isinstance(count, int) or count < 1:
            return
        if latest <= _ANSWERED_DONE.get(home, ""):
            return
        if claude_bin is None:
            claude_bin = proc.binary(env, paths)
        try:
            if (not proc.is_alive(orch, "", claude_bin, paths) or proc.attached(orch, paths)
                    or not proc.at_rest(orch, claude_bin, paths)):
                return   # not now: the next tick asks again
            p = plan(client, paths, orch, claude_bin=claude_bin)
            if p is None or not p["work"]:   # nothing new for it; a release note or a liveness wake waits for the round
                _ANSWERED_DONE[home] = latest
                return
            before = state.wake_read(orch, paths)["last_wake"]
            send(client, paths, p, claude_bin=claude_bin)
            if state.wake_read(orch, paths)["last_wake"] != before:
                _ANSWERED_DONE[home] = latest
            else:
                _ANSWERED_WAIT[home] = now + _RETRY_AFTER   # it was not woken: ask again soon, not every tick
        except SessionListUnreadableError:
            return
        except CrewError as e:
            client.say(e.message)
            _ANSWERED_WAIT[home] = now + _RETRY_AFTER   # the same error every tick helps nobody: look again soon
    finally:
        client.close()
