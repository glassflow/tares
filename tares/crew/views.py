"""The crew's read-only views: desk, status, roster, attach and logs (TR-957).

Ports cmd_desk, cmd_status, cmd_roster, cmd_attach and cmd_logs of claude-plugin/bin/factory, with the
read-only helpers they lean on (the kit fingerprint, the grants and Claude Code version checks, the pace
line, the watch's pid, adopt_unrecorded). Each prints its lines in a fixed order.

Helpers that a later ticket owns (the kit freeze, the Claude Code move, the pace) are read-only copies
here, so the default output of a command that runs in Python is the same as bash's. The ticket that ports
the owner moves them next to it and keeps this file calling them.

`settings` and a bare `crew` stay in bash: write_settings is ported with TR-953.

Untested on real Windows: the views read process command lines through psutil (watch_pid, attached) and
`attach` and `logs` start Claude Code through subprocess there, where bash `exec`s it.
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
from pathlib import Path

from .. import status_words  # standard library only, so the dispatcher stays light
from . import claude, codex_station, contract, copilot_station, launch, proc, state
from .cc_update import cc_behind, cc_retry_in, station_cc  # moved there by TR-963, TR-964; status and roster read them
from .client import TaresClient, TaresHTTPError, cksum
from .errors import ClaudeNotFoundError, CrewError, SessionListUnreadableError
from .kit import Frozen, frozen_phys, kit_version, plugin_root, stale_kit  # noqa: F401  (moved there by TR-965; status, roster and doctor read them)
from .lifecycle import watch_pid  # moved there by TR-955; the status view reads it
from .paths import ME, CrewPaths
from .regrant import regranted  # moved there by TR-960; the status view reads it
from .watch_revive import stuck_on_context  # moved there by TR-959; status and roster read it

LETTERS = "ABCDEFGH"
DESK_END = f"Answer in the orchestrator's session, one at a time: {ME} crew attach orchestrator"
ROW = "%-30s %-12s %-14s %-30s %-8s %s\n"


# ---------- small helpers ----------


def _say(message: str) -> None:
    sys.stdout.flush()  # keep stdout and stderr in the order bash prints them when both go to one pipe
    print(f"{ME}: {message}", file=sys.stderr)


def _truthy(value) -> bool:
    """jq's truthiness: everything but null and false."""
    return value is not None and value is not False


def _text(value) -> str:
    """A value inside a jq string interpolation: a string as is, anything else as compact JSON."""
    return value if isinstance(value, str) else state.dumps_compact(value)


def _field(obj, key: str, default: str = "") -> str:
    """`jq -r '.key // default'`."""
    value = obj.get(key) if isinstance(obj, dict) else None
    return state.jq_raw(value) if _truthy(value) else default


def _tsv(value) -> str:
    """One value as jq's @tsv prints it."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    return state.dumps_compact(value)


def _start(env: dict, *, local_only: bool):
    """What bash does before a command: a crew name that cannot be one stops here; a command that only
    touches this machine's sessions works with Tares down, the others need it."""
    paths = CrewPaths.from_env()
    state.crew_name(paths)
    client = TaresClient(paths, env)
    if local_only:
        state.merge_crew_defaults(paths)
        client.tares_on()
        client.keep_token()
    else:
        client.prime()
    return paths, client


def _guarded(fn):
    """Run fn(argv, env); a refusal prints its line to stderr and exits 1, as bash's `die` does. With --json
    it prints the error shape on stdout instead (contract.py)."""
    def run(argv: list, env: dict) -> int:
        try:
            return fn(argv, env)
        except CrewError as e:
            sys.stdout.flush()
            if not contract.refuse(e, argv):
                print(e.line, file=sys.stderr)
            return 1
    run.__name__ = fn.__name__
    run.__doc__ = fn.__doc__
    return run


def _sessions_or_none(binary: str):
    """`claude agents --json` as a list; None when it cannot be read."""
    try:
        return claude.active_json(binary)
    except SessionListUnreadableError:
        return None


_NO_ROW = object()


def _turn_of(agents: list, sid):
    """The turn of the first live session with this id, _NO_ROW when none is live."""
    for row in agents:
        if row.get("id") == sid and not claude.gone(row):
            return claude.turn(row)
    return _NO_ROW


# ---------- the desk ----------


def desk_block(item: dict) -> str:
    """One desk item as the person reads it: its question, options and recommendation (desk_block)."""
    head = f"{_text(item.get('label'))}{' (blocks work)' if _truthy(item.get('blocking')) else ''}"
    if _truthy(item.get("project_name")):
        head += f" · {_text(item['project_name'])}"
    lines = [f"{head}: {_text(item.get('question'))}"]
    options = item.get("options")
    if isinstance(options, list):
        for i, value in enumerate(options):
            lines.append(f"  {LETTERS[i] if i < len(LETTERS) else i + 1}) {_text(value)}")
    why = f", since {_text(item['why'])}" if _truthy(item.get("why")) else ""
    lines.append(f"  recommended: {_text(item.get('recommendation'))}{why}")
    blocks = item.get("blocks")
    if _truthy(blocks) and blocks != "":
        lines.append(f"  blocks: {_text(blocks)}")
    assumptions = item.get("assumptions")
    if isinstance(assumptions, list) and assumptions:
        lines.append(f"  confirms: {', '.join(_text(a) for a in assumptions)}")
    if _truthy(item.get("command")):
        who = _text(item["station"]) if _truthy(item.get("station")) else None
        lines.append(f"  {who or 'a station'} was refused: {_text(item['command']).replace(chr(10), ' ')}")
        lines.append("  allow it in Tares, on the project page or the Crew page: the watch restarts "
                     f"{who or 'the station'} with it")
    return "\n".join(lines)


def cmd_desk(argv: list, env: dict) -> int:
    """`desk` and `crew desk`: the questions waiting for the person (their own, not other people's), in full."""
    paths, client = _start(env, local_only=False)
    state.require_crew(paths)
    items = client.desk_json(mine=True)
    if contract.wants_json(argv):
        contract.emit({"items": items}, "desk")
        return 0
    if not items:
        print("Nothing waits for you on the desk.")
        return 0
    sys.stdout.write("".join(desk_block(item) + "\n\n" for item in items) + DESK_END + "\n")
    return 0


# ---------- the kit and the freeze: kit.py has them (TR-965); these names stay importable from here ----------


# ---------- grants, context, Claude Code versions ----------


def _active(paths: CrewPaths) -> list:
    return [s for s, row in state.stations_load(paths).items()
            if isinstance(row, dict) and row.get("status") == "active"]


# ---------- the watch and the pace ----------


def pace_status_line(client: TaresClient) -> str:
    """The pace in one line for crew status; "" when it is off or Tares cannot say."""
    if not client.tares_on():
        return ""
    from . import pace   # here: the pace step imports the modules this one is imported by
    try:
        p = state.loads_json(client.tares_http("GET", pace.pace_path(client.paths)))
    except (TaresHTTPError, ValueError):
        return ""
    if not isinstance(p, dict) or p.get("on") is not True:
        return ""
    if p.get("known") is not True:
        if p.get("source") == "codex":   # a crew on Codex: say which kind of nothing it is (TR-1597)
            why = {"stale": "the last reading of the Codex account's limits is too old to use",
                   "unsupported": "this Codex account reports no limits"}.get(
                       p.get("reading"), "no reading of the Codex account's limits yet")
            return f"pace: on, {why}"
        if p.get("source") == "github_copilot":   # a crew on GitHub Copilot CLI, the same (TR-1885)
            why = {"stale": "the last reading of the Copilot account's quota is too old to use",
                   "unsupported": "this Copilot account reports no quota that stops it"}.get(
                       p.get("reading"), "no reading of the Copilot account's quota yet")
            return f"pace: on, {why}"
        return "pace: on, no reading of the plan limits yet"

    def pc(v):
        return "-" if v is None else f"{_text(v)}%"

    until = _text(p["until"]) if _truthy(p.get("until")) else "the reset"
    st = p.get("state")
    if st == "ok":
        how = "ok"
    elif st == "slow":
        how = f"slow, no new builders and the longest ticks, until {until}"
    elif st == "hold":
        how = f"hold, builders finish their step and wait, until {until}"
    else:
        how = f"at the limit, stopped stations wait for the reset, until {until}"
    if p.get("source") == "github_copilot":   # one quota paces a crew on Copilot: its premium requests (TR-1885)
        used = next((x.get("percent") for x in p.get("limits") or [] if isinstance(x, dict) and x.get("paces")), None)
        return f"pace: {how} (premium requests {pc(used)})"
    return f"pace: {how} (5-hour {pc(p.get('session_pct'))}, week {pc(p.get('weekly_pct'))})"


# ---------- adopt_unrecorded ----------


def _background(job: dict) -> int:
    """How many background tasks a session between turns still runs, from its job file's `inFlight`: the
    kinds other than its own schedule (a session cron, which `quiet` does not count either), else `tasks`."""
    inflight = job.get("inFlight") if isinstance(job, dict) else None
    if not isinstance(inflight, dict):
        return 0
    kinds = inflight.get("kinds")
    if isinstance(kinds, list) and kinds:
        return sum(1 for k in kinds if k != "session_cron")
    n = inflight.get("tasks")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def _ago(ts) -> str:
    """"5 minutes ago", "just now": the time since an ISO time; "" when it does not parse."""
    from datetime import datetime, timezone
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return ""
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    span = status_words.plain_wait(int((datetime.now(timezone.utc) - t).total_seconds() // 60))
    return span if span == "just now" else f"{span} ago"


def _asked(item: dict) -> str:
    """The open item a station waits on, as the NEEDS column says it: "D3: Allow git push?, asked 5 minutes ago"."""
    q = " ".join(_text(item.get("question")).split())
    label = _text(item.get("label"))
    when = _ago(item.get("created_at"))
    return (f"{label}: {q}" if label else q) + (f", asked {when}" if when else "")


def _job(sid: str) -> dict:
    try:
        return claude.job_state(sid)
    except CrewError:
        return {}


def _flag(flags, name: str) -> str:
    """`index(name) as $i | if $i then .[$i+1] else "" end`, as text."""
    if isinstance(flags, list) and name in flags:
        i = flags.index(name) + 1
        value = flags[i] if i < len(flags) else None
        return state.jq_raw(value) if value is not None else ""
    return ""


def adopt_unrecorded(paths: CrewPaths, client: TaresClient, binary: str) -> list | None:
    """Record a live station session stations.json does not list (a spawn whose output could not be
    read), so status, roster and the duplicate check see it. It asks Claude Code for the sessions itself;
    when they cannot be read nothing is recorded. It returns the list it read (adopting changes
    stations.json, not that list), so a command that needs the sessions next can use it instead of
    starting Claude Code again; None when there was no crew or the list could not be read."""
    if not paths.crew_cfg.is_file():
        return None
    live = _sessions_or_none(binary)
    if live is None:
        return None
    crew = state.crew_name(paths)
    pattern = re.compile("^" + re.escape(crew) + "-|-build-")
    rows = None
    for row in live:
        name = row.get("name")
        name = name if isinstance(name, str) else ""
        if not pattern.search(name) or claude.gone(row):
            continue
        sid = _tsv(row.get("id"))
        if not sid:
            continue
        # The folder as Claude Code writes it, not as jq @tsv prints it (TR-1167). Compared with the recorded one
        # through claude.same_dir, so `C:\x\shop` and `C:/x/shop` are one folder on Windows (TR-1308).
        session, cwd = _tsv(row.get("sessionId")), _text(row.get("cwd")) if row.get("cwd") is not None else ""
        # A second live session under a recorded live station is a duplicate for status to show, not a replacement.
        recorded = state.stations_get(name, "id", paths=paths)
        if any(r.get("id") == recorded and not claude.gone(r) for r in live):
            continue
        project = repo = ""
        if name in (f"{crew}-orchestrator", f"{crew}-reviewer", f"{crew}-releaser"):
            role = name[len(crew) + 1:]
            if not claude.same_dir(cwd, paths.raw):
                continue
        elif "-build-" in name:
            role, repo = "builder", cwd
            # Ours only when the name is this crew's builder name for a project of that repo.
            if rows is None:
                rows = client.project_repo_rows()
            for pname, prepo in rows:
                mine = state.builder_name(state.slugify(_text(pname)), "", paths)
                if claude.same_dir(prepo, cwd) and name.startswith(mine):
                    project = _text(pname)
                    break
            if not project:
                continue
        else:
            continue
        flags = _job(sid).get("respawnFlags")
        flags = flags if _truthy(flags) else []
        state.stations_put(name, {
            "role": role, "parent": state.crew_orchestrator(paths) if role == "builder" else "",
            "project": project, "repo": repo, "id": sid, "sessionId": session,
            "model": _flag(flags, "--model"), "effort": _flag(flags, "--effort"), "cwd": cwd,
            "settings": f"{paths.raw}/stations/{name}.settings.json", "status": "active",
            "startedAt": state.utc_stamp(), "adopted": True}, paths)
    return live


OTHER = (proc.CODEX, proc.COPILOT)   # the runtimes whose crews ask nothing of Claude Code


def _codex_or_claude(paths: CrewPaths, client: TaresClient, env: dict) -> tuple:
    """(the runtime of a crew that is not on Claude Code, "" for one that is; the `claude` program for a crew
    on Claude Code). A crew recorded on Codex or on GitHub Copilot CLI (TR-1883) needs no `claude`. Neither
    does one that has recorded nothing on a machine without `claude`, when the cell's runtime slot holds one
    of the two: it is about to start on it. Any other crew without `claude` is told so (ClaudeNotFoundError),
    as before."""
    have = launch.crew_runtime(paths)
    if have in OTHER:
        return have, ""
    try:
        return "", claude.claude_bin(env)
    except ClaudeNotFoundError:
        planned = proc.planned_runtime(client)
        if planned not in OTHER:
            raise
        return planned, ""


# ---------- status ----------


def _codex_line(env) -> str:
    """`runtime: Codex <version>`, with the version the crew was tested on when this one differs, or why there
    is none (TR-1600)."""
    from . import codex as cx
    tested = ".".join(str(n) for n in cx.TESTED_VERSION)
    try:
        found = cx.check_version(cx.codex_version(cx.codex_bin(env)))
    except CrewError as e:
        return f"runtime: Codex ({e})"
    return f"runtime: Codex {found}" + ("" if found == tested else f" (tested on {tested})")


def _copilot_line(env) -> str:
    """`runtime: GitHub Copilot CLI <version>`, with the version the station contract was measured on when
    this one differs, or why a station would not start here (TR-1883): the preview, the platform, the SDK,
    the program, its version. The sign-in is each station's own word (its row), and the doctor's."""
    from . import copilot as cp
    tested = ".".join(str(n) for n in cp.TESTED_CLI)
    try:
        _binary, found = cp.machine(env)
    except CrewError as e:
        return f"runtime: {cp.TITLE} ({e})"
    return f"runtime: {cp.TITLE} {found}" + ("" if found == tested else f" (tested on {tested})")


def _copilot_station(paths: CrewPaths, s: str) -> tuple:
    """(turn, state, model, detail) of a station on GitHub Copilot CLI (TR-1883). `turn` is what the station's
    words are chosen by (working, done, blocked; "" when it does not run). `state` is the station's own word
    (copilot_station.turn_state: also held, by the account's limit, and blind, while Tares does not take it;
    gone when it does not run). `model` is the one its session asks now, as its own server says. `detail` is
    why it does no work, when something other than a person's answer keeps it from it."""
    from . import copilot_account as account
    from . import copilot_pace
    said = copilot_station.turn_state(paths, s)
    if said == "down":
        return "", "gone", "", ""
    found = account.load(paths, s)
    model = str(found.get("model") or "")
    detail = ""
    if account.verdict(found) == account.SIGNED_OUT:
        detail = (f"NOT SIGNED IN: Copilot says {str(found.get('message') or 'Not authenticated').rstrip('.')}; "
                  f"{ME} doctor says how to mend it")
    elif said == "blind":
        detail = f"CANNOT REACH TARES: {copilot_station.blind(paths, s)}"
    elif said == "held":
        detail = "HELD: " + (copilot_pace.held(paths, s) or "the account's limit holds it")
    else:
        why = account.model_problem(found, state.stations_get(s, "model", paths=paths))
        if why:
            detail = f"MODEL: {why}"
    turn = {"working": "working", "done": "done"}.get(said, "blocked")   # held and blind wait, on no person
    return turn, said, model, detail


def _stopped_codex(paths: CrewPaths) -> list:
    """The Codex stations the crew stopped and that are not running again: [{station, why}] (TR-1600). One
    whose guard was found off, or whose last turn could not be compared with the guard's record."""
    out = []
    for name, row in sorted(state.stations_load(paths).items()):
        if (not isinstance(row, dict) or row.get("status") != "active" or not proc.on_codex(name, paths)
                or codex_station.is_alive(paths, name)):
            continue
        why = codex_station.guard_off(paths, name) or str(codex_station.unverified(paths, name).get("why") or "")
        if why:
            out.append({"station": name, "why": why})
    return out


def cmd_status(argv: list, env: dict) -> int:
    """`status` and `crew status`."""
    paths, client = _start(env, local_only=False)
    client.want_progress = True     # the project lines below print each one's progress (TR-1846)
    state.require_crew(paths)
    js = contract.wants_json(argv)
    out = io.StringIO() if js else sys.stdout  # --json builds the document below; the text goes nowhere
    doc = {"crew": state.crew_name(paths), "orchestrator": state.crew_orchestrator(paths), "stations": [],
           "running": 0}
    # A crew on Codex has no Claude Code to ask: each of its stations says where it is itself (TR-1593).
    on_codex, binary = _codex_or_claude(paths, client, env)
    if not on_codex:
        adopt_unrecorded(paths, client, binary)
    if not paths.stations.is_file():
        _say(f"no stations yet; run {ME} crew up")
        if js:
            contract.emit(doc, "status")
        return 0
    agents = [] if on_codex else _sessions_or_none(binary)
    if agents is None:
        raise SessionListUnreadableError(claude.UNREAD)
    # Stations keep the Tares they were started with. After `tares login` to another workspace,
    # say so instead of letting the person think the crew moved.
    ran = state.jq_get(state.read_json(paths.station_file(state.crew_orchestrator(paths), "settings.json"), None),
                       ("env", "TARES_FACTORY_URL"))
    if ran and ran.rstrip("/") != client.tares_url():
        _say(f"the crew still runs against {ran}, not {client.tares_url()}: {ME} crew down, then {ME} crew up, "
             "to move it")
    frozen = Frozen(paths, client)
    kit = kit_version(plugin_root(paths, env))
    active = _active(paths)
    running = len(active)
    doc["running"] = running
    old = 0
    # the open items for a person, fetched once: a station's NEEDS is the item that names it (the
    # status-words spec, decisions 4 and 5), and the desk line below counts them
    items = client.desk_json(mine=True)
    asks: dict = {}
    for i in items:
        asks.setdefault(_text(i.get("station")), i)
    stopped = _stopped_codex(paths) if on_codex == proc.CODEX else []
    stopped_why = {row["station"]: row["why"] for row in stopped}
    if running > 0:
        out.write(ROW % ("STATION", "ROLE", "MODEL", "STATE", "TEMPO", "DOING / NEEDS"))
    else:
        out.write(f"no stations running; {ME} crew up starts them\n")
    for s in active:
        role = state.stations_get(s, "role", paths=paths)
        if role != "helper" and stale_kit(paths, s, kit, frozen) and not paths.done_file(s).exists():
            old += 1
        sid = state.stations_get(s, "id", paths=paths)
        model = state.stations_get(s, "model", paths=paths)
        effort = state.stations_get(s, "effort", paths=paths)
        own_state = runs_model = own_detail = ""
        if proc.on_codex(s, paths):   # no job file of Claude Code's: its app-server says working, done or blocked
            st, job = codex_station.turn_state(paths, s), {}
        elif proc.on_copilot(s, paths):   # nor here: its controller says, with the model its session asks (TR-1883)
            st, own_state, runs_model, own_detail = _copilot_station(paths, s)
            job = {}
        else:
            turn = _turn_of(agents, sid)
            st = "" if turn is _NO_ROW else state.jq_raw(turn)
            job = _job(sid)
        tempo = _field(job, "tempo", "-")
        detail = _field(job, "detail")
        needs = _field(job, "needs")
        ask = asks.get(s)
        if ask:
            detail = _asked(ask)
        elif needs:
            # the station's own note says what it wants; only an item makes it a wait for you
            when = _ago(job.get("updatedAt"))
            detail = f"Its note: {needs}" + (f" ({when})" if when else "")
        shown = status_words.station_state(st, _background(job), bool(ask))
        if own_detail and not ask:   # what keeps a Copilot station from its work, when it is not a person's answer
            detail = own_detail
        if s in stopped_why:   # the crew stopped it (TR-1600)
            detail = f"STOPPED by the crew: {stopped_why[s]}"
        if stuck_on_context(paths, binary, s, agents):
            detail = f"STUCK on autocompact: {ME} crew watch starts it fresh"
        if (st and state.stations_get(s, "sessionId", paths=paths) and not paths.done_file(s).exists()
                and regranted(paths, client, s)):
            if proc.attached(s, paths=paths):
                detail = "NEW PERMISSIONS: restarted with them once you leave its session"
            else:
                detail = "NEW PERMISSIONS: the watch restarts it with them between turns"
        runs = f"{model}/{effort}"
        if not model and proc.on_codex(s, paths):   # no model named for it: the one Codex gives the account
            runs = f"default/{effort}" if effort else "default"
        if proc.on_copilot(s, paths):   # the model its session asks, as Copilot says; else the one it is set to
            named = runs_model or ("" if launch.cp.claude_code_name(model) else model) or "default"
            runs = f"{named}/{effort}" if effort else named
        out.write(ROW % (s, role, runs, shown, tempo, detail[:70]))
        row = {"station": s, "runtime": proc.runtime(s, paths), "role": role, "model": model,
               "effort": effort,
               "state": own_state or st or "gone", "shown": shown, "asked": ask.get("label") if ask else None,
               "tempo": "" if tempo == "-" else tempo, "detail": detail}
        if proc.on_copilot(s, paths):
            row["runs_model"] = runs_model
        doc["stations"].append(row)
    # two live sessions under one station name
    pattern = re.compile("^" + re.escape(state.crew_name(paths)) + "-|-build-")
    groups: dict = {}
    for r in ([] if on_codex else _sessions_or_none(binary)) or []:  # bash asks again here
        name = r.get("name")
        name = name if isinstance(name, str) else ""
        if pattern.search(name) and not claude.gone(r):
            groups.setdefault(name, []).append(_tsv(r.get("id")))
    doc["two_sessions"] = [{"name": n, "ids": groups[n]} for n in sorted(groups) if len(groups[n]) > 1]
    for name in sorted(groups):
        if len(groups[name]) > 1:
            out.write(f"TWO SESSIONS named {name}: {', '.join(groups[name])}; "
                      "stop the one stations.json does not list (tares factory roster)\n")
    doc["runtime"] = on_codex or launch.RUNTIME_DEFAULT
    if on_codex == proc.COPILOT:   # what the crew runs on, and whether a station starts on this machine (TR-1883)
        out.write(_copilot_line(env) + "\n")
    elif on_codex:   # what the crew runs on, and the stations it stopped (TR-1600); a Claude Code crew's text is as before
        out.write(_codex_line(env) + "\n")
        doc["stopped"] = stopped
        for row in stopped:
            out.write(f"STOPPED {row['station']}: {row['why'][:160]}; {ME} revive {row['station']} starts it again "
                      "once you have looked at what it ran\n")
    is_frozen = frozen.on
    doc["plugin"] = {"older": old}
    if old == 0:
        pass
    elif is_frozen:
        out.write(f"plugin: {old} station(s) run an older version; the freeze holds them ({ME} crew unfreeze "
                  "lets the watch move each onto the checkout's)\n")
    else:
        out.write(f"plugin: {old} station(s) run an older version; {ME} crew watch moves each onto this one "
                  "when it's idle\n")
    if on_codex:   # no Claude Code runs here, so none is behind
        target, cc_old, cc_retry = "", 0, 0
    else:
        target = claude.claude_version(binary)
        cc_old = cc_behind(paths, target, agents)
        cc_retry = sum(1 for s in active
                       if state.stations_get(s, "cc_failed", paths=paths) == target
                       and claude.older_than(station_cc(paths, s, agents), target))
    doc["claude_code"] = {"target": target, "older": cc_old, "retrying": cc_retry}
    if cc_old == 0:
        pass
    elif is_frozen:
        out.write(f"claude code: {cc_old} station(s) run an older Claude Code than {target}; the freeze stops the "
                  f"watch moving them ({ME} crew unfreeze lets it; {ME} crew update does it now; one that "
                  f"restarts starts on {target})\n")
    else:
        retry = f"; {cc_retry} retrying after coming back on an old spare" if cc_retry else ""
        out.write(f"claude code: {cc_old} station(s) run an older Claude Code than {target}; {ME} crew watch "
                  f"moves each onto it when it's idle ({ME} crew update does it now; {ME} roster shows each "
                  f"version){retry}\n")
    doc["halted"] = state.halt_reason(paths) if state.halted(paths) else None
    if state.halted(paths):
        out.write(f"HALTED: {state.halt_reason(paths)}\n")
    doc["frozen"] = None
    if is_frozen:
        newer = "" if kit == frozen.field("version") else " (a newer kit is available)"
        doc["frozen"] = {"kit": frozen.text(), "newer_kit": bool(newer)}
        out.write(f"FROZEN: the kit {frozen.text()}; stations that start or revive use it, running ones keep "
                  f"reading the checkout until they restart; the watch moves no station onto a newer kit{newer}\n")
    doc["idle_wake"] = bool(frozen.idle_wake)
    if frozen.idle_wake:
        out.write("idle_wake: on, the watch wakes a station when it has work and holds its tick (a liveness "
                  "wake after 15, 20 or 30 minutes of quiet, then 30, then every 45)\n")
    line = pace_status_line(client)
    doc["pace"] = line or None
    if line:
        out.write(line + "\n")
    from . import strays
    try:
        n_claude, n_other = strays.counts(strays.scan(paths, env))
    except Exception:   # a process that cannot be read must not end status
        n_claude = n_other = 0
    doc["strays"] = {"claude": n_claude, "other": n_other}
    if n_claude or n_other:
        out.write(f"strays: {n_claude} claude, {n_other} other ({ME} doctor)\n")
    pid = watch_pid(paths)
    doc["watch"] = {"running": bool(pid), "pid": int(pid) if str(pid).isdigit() else None}
    if pid:
        out.write(f"watch: running (pid {pid}), it revives any station that stops and gives one a permission "
                  f"you allowed in Tares; log in {paths.shown('watch.log')}\n")
    else:
        out.write(f"watch: not running; {ME} crew up starts it (or run {ME} crew watch yourself)\n")
    # a finished project's questions only matter to a crew that is still running (TR-559)
    if running <= 0:
        items = [i for i in items if not _truthy(i.get("project_finished"))]
    doc["desk"] = {"waiting": len(items), "next": items[0] if items else None}
    if items:
        out.write(f"desk: {len(items)} waiting for you; the next one ({ME} crew desk lists yours; answer in the "
                  "orchestrator's session):\n")
        out.write("".join("  " + ln + "\n" for ln in desk_block(items[0]).split("\n")))
    else:
        out.write("desk: nothing waits for you\n")
    doc["projects"] = []
    for p in client.crew_projects():
        total = p.get("tickets_total")
        ms = p.get("milestone")
        if _truthy(ms):
            tail = f", on {_text(ms.get('name'))} {_text(ms.get('done'))}/{_text(ms.get('total'))}"
        elif isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
            tail = ", all done"
        else:
            tail = ", no tickets yet"
        out.write(f"project {_text(p.get('name'))}: {_text(p.get('tickets_done'))}/{_text(total)} tickets done{tail}\n")
        doc["projects"].append({"name": p.get("name"), "tickets_done": p.get("tickets_done"), "tickets_total": total,
                                "milestone": ({"name": ms.get("name"), "done": ms.get("done"), "total": ms.get("total")}
                                              if _truthy(ms) and isinstance(ms, dict) else None)})
    out.write(f"Crew page: {client.tares}/crew\n")
    doc["crew_page"] = f"{client.tares}/crew"
    if js:
        contract.emit(doc, "status")
    return 0


# ---------- roster ----------


def cmd_roster(argv: list, env: dict) -> int:
    """`roster`: compact, for stations. One line per running station: name, role, project, turn, Claude Code."""
    paths, client = _start(env, local_only=True)
    js = contract.wants_json(argv)
    if not js:
        sys.stdout.write(f"crew: {state.crew_name(paths)} (orchestrator: {state.crew_orchestrator(paths)})\n")
    state.require_crew(paths)
    on_codex, binary = _codex_or_claude(paths, client, env)
    if on_codex:
        return _roster_codex(paths, js, on_codex)
    listed = adopt_unrecorded(paths, client, binary)
    doc = {"crew": state.crew_name(paths), "orchestrator": state.crew_orchestrator(paths), "stations": []}
    if not paths.stations.is_file():
        if js:
            contract.emit(doc, "roster")
        else:
            print("no stations")
        return 0
    # the list adopt_unrecorded read is still the list (a Claude Code start is most of this command's time);
    # when it could not be read, ask once more, as before
    agents = listed if listed is not None else _sessions_or_none(binary)
    if agents is None:
        raise SessionListUnreadableError(claude.UNREAD)
    stations = state.stations_load(paths)
    # Messages go to a station by its session title. An orchestrator that runs under another title
    # (the crew was renamed since it started) gets none of them.
    title = ""
    for row in stations.values():
        if isinstance(row, dict) and row.get("status") == "active" and row.get("role") == "orchestrator":
            for a in agents:
                if a.get("id") == row.get("id") and not claude.gone(a):
                    title = state.jq_raw(a.get("name"))
                    break
            if title:
                break
    if title and title != state.crew_orchestrator(paths):
        _say(f"Orchestrator session title is {title}, expected {state.crew_orchestrator(paths)}: "
             "messages to it will not arrive")
    # the fifth column is the Claude Code each station's process runs, flagged when it is older than the one installed
    target = claude.claude_version(binary)
    lines = []
    for s, row in stations.items():
        if not isinstance(row, dict) or row.get("status") != "active":
            continue
        turn = _turn_of(agents, row.get("id"))
        st = state.jq_raw(turn) if turn is not _NO_ROW and _truthy(turn) else "gone"
        v = station_cc(paths, s, agents)
        if claude.older_than(v, target):
            v = f"{v} (older than {target}"
            if state.stations_get(s, "cc_failed", paths=paths) == target:
                v += f", retrying in {cc_retry_in(paths, s)}"
            v += ")"
        project = _field(row, "project")
        lines.append(f"{s}\t{_field(row, 'role', 'null')}\t{project}\t{st}\t{v}\n")
        doc["stations"].append({"station": s, "role": row.get("role") if isinstance(row.get("role"), str) else None,
                                "project": project, "turn": st, "claude_code": v})
    if js:
        contract.emit(doc, "roster")
    else:
        sys.stdout.write("".join(lines))  # in one write, so a reader that stops early never breaks a pipe
    return 0


def _roster_codex(paths: CrewPaths, js: bool, runtime: str = proc.CODEX) -> int:
    """The roster of a crew on Codex (TR-1593): the same lines, with no Claude Code to ask. Each station's
    app-server says where it is in its turn (done, working, blocked; gone when it does not run), and the
    fifth column is the Codex it was started on. A station is messaged by its name in stations.json, so
    there is no session title to compare. As JSON `claude_code` is "", and `runtime` and `codex` say what
    it runs.

    A crew on GitHub Copilot CLI the same way (TR-1883): a station's controller says where it is (also held,
    by the account's limit, and blind, while Tares does not take it), the fifth column is the Copilot CLI it
    was started on, and as JSON `runtime` and `copilot` say what it runs."""
    doc = {"crew": state.crew_name(paths), "orchestrator": state.crew_orchestrator(paths), "stations": []}
    if not paths.stations.is_file():
        if js:
            contract.emit(doc, "roster")
        else:
            print("no stations")
        return 0
    lines = []
    for s, row in state.stations_load(paths).items():
        if not isinstance(row, dict) or row.get("status") != "active":
            continue
        on = proc.runtime(s, paths)   # the station's own, which is its crew's
        key = "copilot" if on == proc.COPILOT else "codex"
        if on == proc.COPILOT:
            st = copilot_station.turn_state(paths, s)
            st = "gone" if st == "down" else st
        else:
            st = codex_station.turn_state(paths, s) or "gone"
        rec = row.get(key)
        version = _text(rec.get("version")) if isinstance(rec, dict) else ""
        project = _field(row, "project")
        lines.append(f"{s}\t{_field(row, 'role', 'null')}\t{project}\t{st}\t{key} {version or '?'}\n")
        doc["stations"].append({"station": s, "role": row.get("role") if isinstance(row.get("role"), str) else None,
                                "project": project, "turn": st, "claude_code": "",
                                "runtime": on, key: version})
    if js:
        contract.emit(doc, "roster")
    else:
        sys.stdout.write("".join(lines))
    return 0


# ---------- attach and logs ----------


def _through(verb: str, argv: list, env: dict) -> int:
    """Open or follow a station's session: `claude <verb> <id>`, which replaces this process as bash's exec does."""
    paths, _client = _start(env, local_only=True)
    state.require_crew(paths)
    word = (argv[2:3] if argv[:1] == ["crew"] else argv[1:2])
    if not word:
        raise CrewError(f"usage: {ME} crew {verb} <role|station>")
    word = word[0]
    station = f"{state.crew_name(paths)}-{word}" if word in ("orchestrator", "reviewer", "releaser") else word
    if state.stations_get(station, "role", paths=paths) and proc.on_codex(station, paths):
        log = state.jq_get(state.stations_load(paths).get(station), ("codex", "log"))
        raise CrewError(f"{station} runs on Codex, as an app-server with no session to open: what it asks is on the "
                        f"desk ({ME} desk), and what its app-server wrote is in {log or paths.station_file(station, 'codex.log')}")
    if state.stations_get(station, "role", paths=paths) and proc.on_copilot(station, paths):
        log = state.jq_get(state.stations_load(paths).get(station), ("copilot", "log"))
        raise CrewError(f"{station} runs on GitHub Copilot CLI, as a server with no session to open: what it asks is "
                        f"on the desk ({ME} desk), and what its server wrote is in "
                        f"{log or copilot_station.folder(paths, station) / 'server.log'}")
    sid = state.stations_get(station, "id", paths=paths)
    if not sid:
        raise CrewError(f"unknown station {word}")
    binary = claude.claude_bin(env)
    cmd = claude.claude_command(binary, [verb, sid], env=env)
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name != "nt" and isinstance(cmd, list):
        try:
            os.execvpe(cmd[0], cmd, env)
        except OSError as e:
            raise CrewError(f"could not run {binary}: {e.strerror or e}") from e
    try:
        return subprocess.call(cmd, env=env)
    except OSError as e:
        raise CrewError(f"could not run {binary}: {e.strerror or e}") from e


def cmd_attach(argv: list, env: dict) -> int:
    """`attach <role|station>` and `crew attach ...`."""
    return _through("attach", argv, env)


def cmd_logs(argv: list, env: dict) -> int:
    """`logs <role|station>` and `crew logs ...`."""
    return _through("logs", argv, env)


COMMANDS = {
    "desk": _guarded(cmd_desk),
    "status": _guarded(cmd_status),
    "roster": _guarded(cmd_roster),
    "attach": _guarded(cmd_attach),
    "logs": _guarded(cmd_logs),
}
