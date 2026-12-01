"""What the guardrails did (TR-1682): the `guardrail_events` table of the session store.

Three things write here:

- a connected guardrail check that says no, at a hook point (`record_hook`, from
  integrations/hooks.py);
- the crew guard's refusals and grant uses, which the Claude Code plugin sends as session lines
  (`record_lines`, from store.append);
- a challenger finding someone waived, from the line the plugin writes for it (also
  `record_lines`).

The Report (report.py) reads them (`section`).

A row's key is a hash of what makes the event one event, so a resend or a repeated check adds
nothing. Every text is scrubbed (`clean`) before it is stored: project secrets, the token shapes
session lines are redacted for, and a few more. A writer never raises, so a failed write never
holds an action up or fails an ingest: it says so once in the log.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable

from sqlalchemy import and_, or_, select, update

from .envelope import now_utc
from .session_store.tables import grants as grants_table
from .session_store.tables import guardrail_events, people

log = logging.getLogger("tares.guardrails")

LIMIT = 200            # characters kept of an action, a reason and a grant's words
RULE_LIMIT = 80
NAME_LIMIT = 200       # a station, a session or a person's name
READ_LIMIT = 20_000    # characters of a text looked at before it is trimmed
FINDINGS = 50          # findings read of one waiver line
WAIVERS_SHOWN = 50
GRANTS_SHOWN = 50
TOP_RULES = 5

GUARD_TYPE = "guard_event"
WAIVER_TYPE = "challenge_waived"
LINE_TYPES = (GUARD_TYPE, WAIVER_TYPE)
CHALLENGER_RULE = "challenger review"
# the rule names claude-plugin/hooks/guard.py and the challenger give. A newer plugin may send one
# more, which is stored and shown as sent, except from a session the reader cannot open.
KNOWN_RULES = frozenset((
    "message people", "write to Slack", "crew halted", "heavy command", "finish a project",
    "review a pull request", "merge a pull request", "set a commit status", "tag or release",
    "deploy", "start or stop crew sessions", CHALLENGER_RULE))


# ── scrubbing ────────────────────────────────────────────────────────────────

GONE = "[REDACTED]"
# token shapes beyond the ones session lines are redacted for (session_map._redact), short ones
# included: a command may hold a cut or a made-up key, and the report needs none of it.
# The repeats around a name are bounded, so a long made-up text cannot make a pattern take seconds.
_TOKENS = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gh[pousr]_[A-Za-z0-9_]{6,}"
    r"|github_pat_[A-Za-z0-9_]{6,}"
    r"|sk-(?:proj|ant|svcacct|admin)-[A-Za-z0-9_-]{8,}"
    r"|sk-[A-Za-z0-9_-]{0,100}?[A-Za-z0-9]{16,}[A-Za-z0-9_-]*"
    r"|xox[a-z]-[A-Za-z0-9-]{6,}"
    r"|glpat-[A-Za-z0-9_-]{8,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{12,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|npm_[A-Za-z0-9]{20,}"
    r"|pypi-AgE[A-Za-z0-9_-]{16,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|nvf_[A-Za-z0-9]+_[A-Za-z0-9_-]{6,}"
    r")")
_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s"'&;|,]+)"""
# name=value and "name": "value", where the name says it holds a secret
_ASSIGNED = re.compile(
    r"(?i)((?:token|password|passwd|secret|key)[A-Za-z0-9_.-]{0,60}[\"']?\s*=\s*)(" + _VALUE + ")")
_QUOTED = re.compile(
    r"""(?i)((["'])[A-Za-z0-9_.-]{0,60}(?:token|password|passwd|secret|api[_-]?key)[A-Za-z0-9_.-]{0,60}\2"""
    r"""\s*:\s*)("[^"]*"|'[^']*')""")
_FLAG = re.compile(
    r"(?i)(?<![A-Za-z0-9-])(--[A-Za-z0-9-]{0,60}(?:token|password|passwd|secret|api-key)(?:=|\s+))"
    r"(?!-)(" + _VALUE + ")")
_HEADER = re.compile(
    r"(?i)(?<![A-Za-z0-9-])((?:authorization|x-[A-Za-z0-9-]{0,60}(?:key|token|secret)|api-key|apikey)"
    r"\s*:\s*(?:(?:bearer|token|basic)\s+)?)(?!(?:bearer|token|basic)\s)([^\s\"']+)")
_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,20}://)[^/\s:@\"']*:[^/\s@\"']+@")
_BASIC = re.compile(                      # -u user:password; a numeric uid:gid is not one
    r"(?<!\S)((?:-u|--user)(?:\s+|=)[\"']?[^\s:\"']+:)(?!\$|\d+(?:[\s\"']|$))([^\s\"']+)")
# a long run of the letters keys are made of. "/" and "." are left out, so a path is read part by
# part
_RUN = re.compile(r"[A-Za-z0-9+_=-]{32,}")
_WORD = re.compile(r"[A-Z]?[a-z]{3,}")


def _value(m: re.Match) -> str:
    """The match with its last group, the value, taken out; a `$VARIABLE` names a secret and holds
    none, so it stays."""
    value = m.group(m.lastindex)
    if value.lstrip("\"'").startswith("$") or value.strip("\"'") in ("", GONE):
        return m.group(0)
    return m.group(0)[:m.start(m.lastindex) - m.start(0)] + GONE


def _random(m: re.Match) -> str:
    """A long run that reads like a key: one part of it mixes small letters, capitals and digits
    and holds few words. A commit id (no capitals), a UUID (short parts), a branch name and a name
    in CamelCase are kept."""
    for part in re.split(r"[-_+=]+", m.group(0)):
        if (len(part) >= 20 and re.search(r"[a-z]", part) and re.search(r"[A-Z]", part)
                and re.search(r"[0-9]", part)
                and sum(len(w) for w in _WORD.findall(part)) < len(part) / 2):
            return GONE
    return m.group(0)


def redact(text: str) -> str:
    """`text` with what reads like a token or a password replaced."""
    from .session_map import _redact
    text = _redact(text)
    text = _TOKENS.sub(GONE, text)
    text = _USERINFO.sub(lambda m: m.group(1) + GONE + "@", text)
    for pattern in (_HEADER, _QUOTED, _FLAG, _ASSIGNED, _BASIC):
        text = pattern.sub(_value, text)
    return _RUN.sub(_random, text)


def clean(text, pairs: list = (), limit: int | None = LIMIT) -> str:
    """`text` as a row keeps it: no NULs, no project secret (`pairs`, from
    project_secrets.scrub_pairs), nothing that reads like a token, on one line, and at most
    `limit` characters. Trimmed last, so that a cut never leaves half a secret behind."""
    text = ("" if text is None else str(text)).replace("\x00", "")
    if len(text) > READ_LIMIT:      # up to the last space: a cut word may be half a secret
        whole = re.match(r"(?s).*\s", text[:READ_LIMIT])
        text = whole.group(0) if whole else ""
    if pairs:
        from .project_secrets import scrub
        text = scrub(text, list(pairs))
    text = _storable(" ".join(redact(text).split()))
    if limit is not None and len(text) > limit:
        text = text[:limit - 3] + "..."
    return text


def _storable(text: str) -> str:
    """`text` with half a surrogate pair, which a store cannot take, replaced."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _pairs(store) -> list:
    from .project_secrets import scrub_pairs
    return scrub_pairs(store)


# ── writing ──────────────────────────────────────────────────────────────────

_said: set[str] = set()


def _could_not(what: str, e: Exception) -> None:
    if what not in _said:
        _said.add(what)
        log.warning("could not record %s: %s (said once)", what, type(e).__name__)


def _id(*parts) -> str:
    return hashlib.sha256(json.dumps([str(p) for p in parts]).encode()).hexdigest()


def _name(value) -> str:
    return _storable(str(value or "").replace("\x00", "")[:NAME_LIMIT])


def _row(**values) -> dict:
    return {"project": "", "station": "", "session": "", "rule": "", "action": "",
            "action_key": "", "reason": "", "words": "", "warn_only": False, "waived_at": None,
            "waived_by": "", "waived_reason": "", "waived_session": "", **values}


def _insert(store, conn, rows: list[dict]) -> None:
    rows = list({r["id"]: r for r in rows}.values())
    for i in range(0, len(rows), 100):
        conn.execute(store.sessions_db.upsert(guardrail_events).values(rows[i:i + 100])
                     .on_conflict_do_nothing())


def _hook_action(stage: str, payload: dict) -> str:
    """What a check at `stage` stops, in words."""
    if stage == "pre_merge":
        head = str(payload.get("head") or "")[:12]
        return f"merge {payload.get('repo')}#{payload.get('pr')}" + (f" at {head}" if head else "")
    if stage == "pre_release":
        milestone = str(payload.get("milestone") or "")
        return (f"release {payload.get('repo')} {str(payload.get('commit') or '')[:12]}"
                + (f" ({milestone})" if milestone else ""))
    if stage == "pre_build":
        return "hand the project to the crew"
    return stage


def _hook_subject(stage: str, payload: dict) -> list:
    """What tells one stopped action from the next: the pull request and its head, the commit, or
    for a hand-over what was asked to be built."""
    if stage == "pre_merge":
        return [payload.get("repo"), payload.get("pr"), payload.get("head")]
    if stage == "pre_release":
        return [payload.get("repo"), payload.get("commit")]
    return [payload.get("goal"), payload.get("spec_text")]


def record_hook(store, stage: str, project: str, payload: dict, decisions: list,
                default_rule: str = "") -> None:
    """One row for each of `decisions` that says no to `stage`; a warn-only one stopped nothing and
    is stored as such. The same refusal of the same thing is one row, however often it is asked.
    Never raises."""
    try:
        denied = [d for d in decisions if not d.allow]
        if not denied:
            return
        pairs, at = _pairs(store), now_utc()
        action = clean(_hook_action(stage, payload), pairs)
        rows = []
        for d in denied:
            rule = clean(d.integration or default_rule, pairs, RULE_LIMIT)
            rows.append(_row(
                id=_id("hook", project, stage, rule, d.reason, *_hook_subject(stage, payload)),
                at=at, project=_name(project), source="hook", kind="denial", rule=rule,
                action=action, reason=clean(d.reason, pairs), warn_only=bool(d.warn_only)))
        with store._swrite, store.sessions_db.begin() as conn:
            _insert(store, conn, rows)
    except Exception as e:  # noqa: BLE001 - recording must never change what the check answered
        _could_not("a guardrail refusal", e)


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)


def _when(value, otherwise: datetime) -> datetime:
    """The time a line gives, else `otherwise`."""
    try:
        return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except (ValueError, OverflowError):
        return otherwise


def _guard_rows(envelope, base: dict, pairs: list) -> list[dict]:
    """The row of one `guard_event` line, none when the line does not hold what a row needs."""
    line = envelope.payload.get("guard")
    if not isinstance(line, dict) or line.get("kind") not in ("denial", "grant"):
        return []
    rule = clean(line.get("rule"), pairs, RULE_LIMIT) if isinstance(line.get("rule"), str) else ""
    if not rule:
        return []

    def text(key: str) -> str:
        return line[key] if isinstance(line.get(key), str) else ""

    kind, tool, command, key = line["kind"], text("tool"), text("command"), text("action_key")
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        key = ""
    session = _name(text("session")) or base["session"]
    at = _when(line.get("at"), base["at"])
    words = clean(text("words"), pairs) if kind == "grant" else ""
    return [_row(**{**base, "session": session, "at": at},
                 id=_id("guard", base["station"], session, at.isoformat(), kind, rule, key, tool,
                        words),
                 source="guard", kind=kind, rule=rule, action_key=key, words=words,
                 action=clean(command or tool, pairs))]


def _waiver_rows(envelope, base: dict, pairs: list) -> list[dict]:
    """One row for each finding a `challenge_waived` line waives. `waived_by` is filled with the
    id of the person who sent the line, or the crew member; `_name_waivers` puts the name there."""
    challenge = envelope.payload.get("challenge")
    findings = challenge.get("findings") if isinstance(challenge, dict) else None
    rows = []
    for f in (findings if isinstance(findings, list) else [])[:FINDINGS]:
        if not isinstance(f, dict) or f.get("waived") is False or not f.get("title"):
            continue
        priority = str(f.get("priority") or "")[:8]
        rows.append(_row(
            **base,
            id=_id("challenger", base["session"], challenge.get("sha"), priority, f["title"]),
            source="challenger", kind="waiver", rule=CHALLENGER_RULE,
            action=clean(f"{priority} {f['title']}", pairs), waived_at=base["at"],
            waived_reason=clean(f.get("reason"), pairs), waived_session=base["session"]))
    return rows


def record_lines(store, envelopes: list) -> None:
    """The rows of the session lines among `envelopes` that say what a guardrail did: the crew
    guard's refusals and grant uses, and the challenger's waivers. A grant that arrives for a
    command the same crew member was refused marks that refusal as waived. Never raises."""
    try:
        pairs, projects, rows, persons = _pairs(store), {}, [], {}
        for e in envelopes:
            if not isinstance(e.payload, dict):
                continue
            session = _name(e.key_value)
            ref = str(e.payload.get("tares_project") or "").strip()
            if (ref, session) not in projects:
                projects[ref, session] = (store.usage_project(ref, session) if ref else None) or ""
            station = e.payload.get("factory_station")
            base = {"at": _utc(e.event_time),
                    "project": projects[ref, session], "session": session,
                    "station": clean(station, pairs, NAME_LIMIT) if station else ""}
            if e.event_type == GUARD_TYPE:
                rows += _guard_rows(e, base, pairs)
            elif e.event_type == WAIVER_TYPE:
                found = _waiver_rows(e, base, pairs)
                person = (e.labels or {}).get("tares_person")
                for r in found:
                    persons[r["id"]] = str(person or "")
                rows += found
        if not rows:
            return
        touched = {(r["station"], r["action_key"]) for r in rows
                   if r["source"] == "guard" and r["station"] and r["action_key"]}
        with store._swrite, store.sessions_db.begin() as conn:
            _name_waivers(conn, rows, persons)
            _insert(store, conn, rows)
            if touched:
                _match_waivers(conn, touched, pairs)
    except Exception as e:  # noqa: BLE001 - recording must never fail an ingest
        _could_not("a guardrail line", e)


def _names(conn, ids: set) -> dict[str, str]:
    """{person id: name, or the email of a person with none}."""
    if not ids:
        return {}
    return {r[0]: r[1] or r[2] or "" for r in conn.execute(
        select(people.c.id, people.c.name, people.c.email).where(people.c.id.in_(sorted(ids))))}


def _name_waivers(conn, rows: list[dict], persons: dict[str, str]) -> None:
    """Who waived each challenger finding: the person whose key sent the line, else the crew
    member."""
    names = _names(conn, {p for p in persons.values() if p})
    for r in rows:
        if r["kind"] == "waiver":
            r["waived_by"] = clean(names.get(persons.get(r["id"])) or r["station"], (), NAME_LIMIT)


def _match_waivers(conn, touched: set[tuple], pairs: list) -> None:
    """Each refusal of the crew guard among the commands `touched` ((station, action key)) that
    nothing has waived yet is waived by the first later grant of the same command, for the same
    rule and crew member."""
    t = guardrail_events
    rows = conn.execute(
        select(t.c.id, t.c.kind, t.c.station, t.c.action_key, t.c.rule, t.c.at, t.c.words,
               t.c.session, t.c.waived_at)
        .where(t.c.source == "guard", t.c.station.in_(sorted({s for s, _ in touched})),
               t.c.action_key.in_(sorted({k for _, k in touched})))
        .order_by(t.c.at, t.c.id)).mappings().all()
    allowed: dict = defaultdict(list)
    for r in rows:
        if r["kind"] == "grant":
            allowed[r["station"], r["action_key"], r["rule"]].append(r)
    found = []
    for r in rows:
        if r["kind"] != "denial" or r["waived_at"] is not None:
            continue
        later = next((g for g in allowed.get((r["station"], r["action_key"], r["rule"]), [])
                      if g["at"] >= r["at"]), None)
        if later is not None:
            found.append((r["id"], later))
    if not found:
        return
    givers = _givers(conn, {g["words"] for _, g in found}, pairs)
    for rid, g in found:
        conn.execute(update(t).where(t.c.id == rid, t.c.waived_at.is_(None)).values(
            waived_at=g["at"], waived_by=givers.get(g["words"], ""), waived_reason=g["words"],
            waived_session=g["session"]))


def _givers(conn, lines: set[str], pairs: list) -> dict[str, str]:
    """{grant line: the name of the person who gave it}, for the lines whose quoted words are the
    words of team or project grants one person gave. A line no grant or two people's grants fit has
    none. A personal grant and one that waits are never in a crew member's grants, so neither is
    looked at."""
    t = grants_table
    cell = [(clean(words, pairs, None), by) for words, by in conn.execute(
        select(t.c.words, t.c.given_by).where(t.c.kind != "personal", t.c.state != "waiting"))]
    by_line = {}
    for line in lines:
        quoted = line[line.find('"') + 1:] if '"' in line else ""
        if line.endswith("..."):       # trimmed: the words begin as the line's do
            start = quoted[:-3]
            fit = {by for words, by in cell if len(start) >= 40 and words.startswith(start)}
        else:
            fit = {by for words, by in cell if words and f'"{words}"' in line}
        if len(fit) == 1 and next(iter(fit)):
            by_line[line] = next(iter(fit))
    names = _names(conn, set(by_line.values()))
    return {line: clean(names.get(by), (), NAME_LIMIT) for line, by in by_line.items()}


# ── reading ──────────────────────────────────────────────────────────────────

_FIGURES = ("denials", "waivers", "grants", "warnings")


def _read(store, projects: list[str], since: datetime, until: datetime) -> list[dict]:
    """The rows of these projects with the event or its waiver in the span."""
    if not projects:
        return []
    t = guardrail_events
    with store.sessions_db.read() as conn:
        rows = conn.execute(select(t).where(
            t.c.project.in_(projects),
            or_(and_(t.c.at >= since, t.c.at < until),
                and_(t.c.waived_at >= since, t.c.waived_at < until)))
            .order_by(t.c.at, t.c.id)).mappings().all()
    return [dict(r) for r in rows]


def _by_rule(found: list) -> list[dict]:
    """[{rule, denials}] of these (when, row) refusals, the most first."""
    count = Counter(r["rule"] for _, r in found)
    return [{"rule": rule, "denials": n}
            for rule, n in sorted(count.items(), key=lambda c: (-c[1], c[0].lower()))]


def section(store, visible: dict[str, dict], ids: list[str], weeks: list[date], rest: bool,
            unread: Callable[[list[str]], set[str]] = set) -> dict:
    """The Guardrails section of the Report: what the rows of the projects `ids` (all of them in
    `visible`), and with `rest` those of no project, say of the weeks of the Mondays `weeks`.

    {totals, weeks, projects, rules, waivers, grants}. A refusal counts in the week it was made, a
    waiver in the week of the waiver and a grant use in the week of the command. A warn-only check
    stopped nothing, so it is a warning and never a denial. `rules` are the TOP_RULES that stopped
    the most, each with its newest example; `waivers` and `grants` hold the newest of each and the
    total.

    `unread` gives those of some session ids the caller must not read. A row of such a session
    counts, and none of its text is given (`hidden`). Without `unread`, no row of any session
    gives text."""
    from .report import week_of
    since = datetime.combine(weeks[0], time(), timezone.utc)
    until = datetime.combine(weeks[-1] + timedelta(days=7), time(), timezone.utc)
    rows = _read(store, list(ids) + ([""] if rest else []), since, until)
    sessions = sorted({s for r in rows for s in (r["session"], r["waived_session"]) if s})
    closed = unread(sessions) if sessions else set()
    for r in rows:
        r["hidden"] = r["session"] in closed or r["waived_session"] in closed
        if r["hidden"]:
            r.update(station="", action="", reason="", words="", waived_by="", waived_reason="",
                     rule=r["rule"] if r["rule"] in KNOWN_RULES or r["source"] == "hook" else "")

    def within(at) -> bool:
        return at is not None and since <= at < until

    found = {   # figure -> its (when, row), oldest first
        "denials": [(r["at"], r) for r in rows
                    if r["kind"] == "denial" and not r["warn_only"] and within(r["at"])],
        "waivers": sorted(((r["waived_at"], r) for r in rows if within(r["waived_at"])),
                          key=lambda f: (f[0], f[1]["id"])),
        "grants": [(r["at"], r) for r in rows if r["kind"] == "grant" and within(r["at"])],
        "warnings": [(r["at"], r) for r in rows if r["warn_only"] and within(r["at"])],
    }
    cells: dict = defaultdict(list)     # (project or None for all, Monday, figure) -> found
    for figure, items in found.items():
        for at, r in items:
            cells[None, week_of(at), figure].append((at, r))
            cells[r["project"], week_of(at), figure].append((at, r))

    def week(project, w: date) -> dict:
        return {"week": w.isoformat(), **{f: len(cells.get((project, w, f), ())) for f in _FIGURES},
                "rules": _by_rule(cells.get((project, w, "denials"), []))}

    def named(project: str) -> dict:
        return {"project": project, "name": visible[project]["name"] if project else "No project"}

    def shown(r: dict) -> dict:
        return {**named(r["project"]), "rule": r["rule"], "action": r["action"],
                "station": r["station"], "hidden": r["hidden"]}

    projects = []
    for p in {r["project"] for items in found.values() for _, r in items}:
        mine = [week(p, w) for w in weeks]
        projects.append({**named(p), **{f: sum(w[f] for w in mine) for f in _FIGURES},
                         "rules": _by_rule([d for d in found["denials"] if d[1]["project"] == p]),
                         "weeks": [w for w in mine if any(w[f] for f in _FIGURES)]})
    projects.sort(key=lambda p: (-p["denials"], -p["waivers"], -p["grants"],
                                 p["name"].lower(), p["project"]))
    rules = []
    for top in _by_rule(found["denials"])[:TOP_RULES]:
        its = [(at, r) for at, r in found["denials"] if r["rule"] == top["rule"]]
        # the newest one the caller can read; with none, the newest, with no text
        at, r = next((f for f in reversed(its) if not f[1]["hidden"]), its[-1])
        rules.append({**top, "example": {**shown(r), "reason": r["reason"], "at": at.isoformat()}})
    waivers = [{**shown(r), "at": at.isoformat(), "by": r["waived_by"],
                "reason": r["waived_reason"]}
               for at, r in reversed(found["waivers"][-WAIVERS_SHOWN:])]
    uses = [{**shown(r), "at": at.isoformat(), "words": r["words"]}
            for at, r in reversed(found["grants"][-GRANTS_SHOWN:])]
    return {"totals": {f: len(found[f]) for f in _FIGURES},
            "weeks": [week(None, w) for w in weeks],
            "projects": projects, "rules": rules,
            "waivers": {"total": len(found["waivers"]), "rows": waivers},
            "grants": {"total": len(found["grants"]), "rows": uses}}
