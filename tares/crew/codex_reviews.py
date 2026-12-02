"""What Codex's approval reviewer decided for a Codex station, recorded (TR-1599).

A Codex station's requests beyond its sandbox are judged by Codex's own reviewer against the policy the
station is started with: its rule sentences, the person's grants among them
(tares/integrations/builtin/runtime_codex.py, "Grants and approvals"). Nobody stays connected to a station, so
the reviewer's notifications reach no one. Codex keeps each review as a conversation of its own in the
station's Codex folder (`sessions/**/rollout-*.jsonl`), measured on 0.171.0:

  * its first line names the station's conversation as its parent;
  * each review is one turn of it, started by `guardian_review` (the `turn_trigger` of its `task_started`
    line). Codex goes on in the same review conversation for the station's later requests ("Continue the same
    review conversation"), so one file holds as many reviews as it has such turns;
  * the action a turn judged is in its prompt, after the text "Planned action JSON:" (for a command:
    {command: [shell, "-lc", script], cwd, justification, ...}; the guard runs the script with its standard
    input closed, `exec </dev/null` first, which is left out here);
  * its decision is the turn's last answer, a JSON object {outcome: allow|deny, risk_level,
    user_authorization, rationale}.

Once a round (the watch's Codex round, `tares.crew.codex_round`), for every Codex station, each review not
recorded yet becomes one event, `codex-review`, and one line from the watch: allowed or refused, the command,
the risk and the reviewer's reason. A review without a decision yet (still running) is left for a later round;
one whose turn ended without a decision (it timed out, or was cut off) is recorded as that: nothing was allowed.
What was recorded is kept in stations/<station>.codex.reviews.json as `<file>#<turn>` (and `<file>#-` for a
conversation that is not a review), each for as long as its file is there, so a watch started again records
nothing twice. It is written after the round's events: a watch killed in between records those again rather
than never.

Standard library and the crew's own modules.
"""
from __future__ import annotations

import json
import os

from . import codex as cx
from . import locks, state
from .paths import CrewPaths

KEPT = "codex.reviews.json"   # stations/<station>.codex.reviews.json: ["<file>#<turn>", "<file>#-", ...]
TRIGGER = "guardian_review"
ENDED = ("task_complete", "turn_aborted")   # a conversation's turn ended, with or without an answer
PLANNED = "Planned action JSON:"
STDIN_CLOSED = "exec </dev/null\n"   # what the guard puts before every command it lets through


def _lines(path: str) -> list:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict):
                    out.append(doc)
    except OSError:
        return []
    return out


def _payload(line: dict) -> dict:
    p = line.get("payload")
    return p if isinstance(p, dict) else {}


def _texts(payload: dict) -> list:
    return [str(c.get("text") or "") for c in payload.get("content") or [] if isinstance(c, dict)]


def _command(action) -> str:
    """The command a planned action runs, as the station wrote it."""
    if not isinstance(action, dict):
        return ""
    cmd = action.get("command")
    if isinstance(cmd, list) and cmd:
        cmd = cmd[-1] if len(cmd) == 3 and cmd[1] in ("-lc", "-c") else " ".join(str(x) for x in cmd)
    text = str(cmd or "")
    if text.startswith(STDIN_CLOSED):
        text = text[len(STDIN_CLOSED):]
    return text or str(action.get("tool") or action.get("type") or "")


def _parent(path: str) -> str:
    """The conversation a conversation file was started from (its first line), "" for one of its own: a
    station's main conversation, read no further."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.loads(f.readline())
    except (OSError, ValueError):
        return ""
    if not isinstance(doc, dict) or doc.get("type") != "session_meta":
        return ""
    return str(_payload(doc).get("parent_thread_id") or "")


NOT_A_REVIEW = {"outcome": ""}   # a conversation started from the station's for something else (a helper agent)
OTHER = "-"   # the turn key that marks a file as not a review


def reviews(path: str):
    """The decided reviews of one review conversation, oldest first: [{file, turn, at, parent, outcome, risk,
    authorization, why, command}]; NOT_A_REVIEW for a conversation started for something else; [] for one with
    no decided turn yet. A turn still running is left out; one that ended without a decision has outcome
    `none`."""
    lines = _lines(path)
    starts = [i for i, x in enumerate(lines) if _payload(x).get("type") == "task_started"]
    if not starts:
        return []
    if not any((_payload(lines[i]).get("turn_attribution") or {}).get("turn_trigger") == TRIGGER for i in starts):
        return NOT_A_REVIEW
    meta = next((_payload(x) for x in lines if x.get("type") == "session_meta"), {})
    out = []
    for n, i in enumerate(starts):
        head = _payload(lines[i])
        if (head.get("turn_attribution") or {}).get("turn_trigger") != TRIGGER:
            continue
        turn = str(head.get("turn_id") or i)
        part = lines[i + 1:starts[n + 1] if n + 1 < len(starts) else len(lines)]
        action, answer = None, ""
        for x in part:
            p = _payload(x)
            if p.get("type") != "message":
                continue
            texts = _texts(p)
            if p.get("role") == "user":
                for j, t in enumerate(texts):
                    if t.strip() == PLANNED and j + 1 < len(texts):
                        try:
                            action = json.loads(texts[j + 1])
                        except ValueError:
                            action = None
            elif p.get("role") == "assistant" and texts:
                answer = texts[-1]
        try:
            decision = json.loads(answer) if answer else None
        except ValueError:
            decision = None
        if not isinstance(decision, dict) or decision.get("outcome") not in ("allow", "deny"):
            if not any(_payload(x).get("type") in ENDED for x in part):
                continue   # still running
            decision = {"outcome": "none"}   # it ended without one (timed out, or cut off): nothing was allowed
        out.append({"file": os.path.basename(path), "turn": turn, "at": str(meta.get("timestamp") or ""),
                    "when": str(lines[i].get("timestamp") or meta.get("timestamp") or ""),   # this review's own start
                    "parent": str(meta.get("parent_thread_id") or ""), "outcome": decision["outcome"],
                    "risk": str(decision.get("risk_level") or ""),
                    "authorization": str(decision.get("user_authorization") or ""),
                    "why": " ".join(str(decision.get("rationale") or "").split()), "command": _command(action)})
    return out


SLACK = 2.0   # seconds a review may seem to start before the guard let the call through (two clocks, rounding)


def _secs(text: str):
    """Epoch seconds of an ISO time as Codex writes it, None when it is not one."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _same(a: str, b: str) -> bool:
    return " ".join(str(a or "").split()) == " ".join(str(b or "").split())


def never_ran(paths: CrewPaths, station: str, rows: list) -> set:
    """The calls among `rows` (as `codex_station.unknown_of` gives them: call, command, at) that Codex's own
    approval reviewer refused, or ended on without a decision: the command never ran (TR-1893). The guard lets a
    call through before the reviewer is asked, and a refused command is never listed as an item, so without this
    a refusal reads as a call cut off with an unknown outcome. A call's review is the first one, in the station's
    Codex folder, of the same command started when or after the guard let it through; a call whose review
    allowed it may have run and is not here, nor is one with no review, nor one with no command (a tool's call).
    A call with no time takes every review of its command: it is here only when none of them allowed it."""
    wanted = [r for r in rows if isinstance(r, dict) and r.get("call") and str(r.get("command") or "").strip()]
    if not wanted:
        return set()
    found = []
    for path in _files(str(cx.station_home(paths, station))):
        if not _parent(path):
            continue
        got = reviews(path)
        if got is not NOT_A_REVIEW:
            found += got
    out = set()
    for r in wanted:
        mine = [(_secs(v.get("when")) or 0.0, v) for v in found if _same(v.get("command"), r["command"])]
        at = r.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            later = sorted((w for w in mine if w[0] >= at - SLACK), key=lambda w: w[0])
            if later and later[0][1]["outcome"] in ("deny", "none"):
                out.add(r["call"])
        elif mine and all(v["outcome"] in ("deny", "none") for _, v in mine):
            out.add(r["call"])
    return out


def read(path: str):
    """The last decided review of a review conversation, NOT_A_REVIEW, or None (see `reviews`)."""
    got = reviews(path)
    if got is NOT_A_REVIEW:
        return got
    return got[-1] if got else None


def _files(home: str) -> list:
    out = []
    for root, _dirs, names in os.walk(os.path.join(home, "sessions")):
        out += [os.path.join(root, n) for n in names if n.startswith("rollout-") and n.endswith(".jsonl")]
    return sorted(out, key=os.path.basename)


def line_for(station: str, review: dict) -> str:
    if review["outcome"] == "none":
        return (f"Codex's reviewer ended without a decision for {station}, so it was not allowed: "
                f"{review['command'] or 'an action'}")
    what = "allowed" if review["outcome"] == "allow" else "refused"
    text = f"Codex's reviewer {what} for {station}, by its rules: {review['command'] or 'an action'}"
    if review["risk"]:
        text += f" (risk {review['risk']})"
    return text + (f": {review['why']}" if review["why"] else "")


def new(paths: CrewPaths, station: str) -> list:
    """The reviews of the station not recorded yet, oldest first, each recorded now (an event), and kept as
    recorded."""
    seen = state.read_json(paths.station_file(station, KEPT), None)
    seen = [s for s in seen if isinstance(s, str) and "#" in s] if isinstance(seen, list) else []
    known = set(seen)
    out = []
    changed = False
    for path in _files(str(cx.station_home(paths, station))):
        name = os.path.basename(path)
        if f"{name}#{OTHER}" in known or not _parent(path):
            continue
        got = reviews(path)
        if got is NOT_A_REVIEW:
            seen.append(f"{name}#{OTHER}")
            known.add(f"{name}#{OTHER}")
            changed = True
            continue
        for review in got:   # a turn still running is not among them: looked at again next round
            key = f"{name}#{review['turn']}"
            if key in known:
                continue
            seen.append(key)
            known.add(key)
            changed = True
            state.event("codex-review", station, line_for(station, review)[:1000], paths=paths)
            out.append(review)
    if changed:
        # every key whose file is still there stays: one dropped would be read, and recorded, again
        there = {os.path.basename(p) for p in _files(str(cx.station_home(paths, station)))}
        state.write_json(paths.station_file(station, KEPT), [k for k in seen if k.split("#", 1)[0] in there],
                         mode=0o600)
    return out


def step(client, paths: CrewPaths, say=None) -> list:
    """The watch's part: every Codex station's new reviews, recorded and said. Returns [(station, review)]. Each
    station's are read and kept under its lock, so two watches at once never record one review twice; a station
    whose lock another command holds is looked at next round (TR-1600)."""
    from .errors import StationLockedError
    done = []
    for station, row in sorted(state.stations_load(paths).items()):
        if not isinstance(row, dict) or row.get("runtime") != cx.RUNTIME:
            continue
        try:
            with locks.held_station_lock(station, paths):
                got = new(paths, station)
        except StationLockedError:
            continue
        for review in got:
            done.append((station, review))
            if say:
                say(line_for(station, review))
    return done
