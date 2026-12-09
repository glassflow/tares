"""`tares factory crew up` in Python (TR-956), and the setup contract the desktop app asks its questions through.

    crew up [--yes] [--no-watch] [role...]
    crew setup --questions [--json]        every outstanding setup question, as one document (schemas/setup_questions.json)
    crew setup --answers <file.json> [--json]  validate the answers and save them, as the prompts would; --json says what was saved (schemas/setup_answers.json)

Port of cmd_crew_up and its helpers from the old bash crew (removed in TR-975).

What is ported here (bash name -> Python): installed_tares, clash_text, home_trusted, ensure_home_trusted,
store_crew_name, people_count, suggest_crew_name, setup_crew_name, ask, choose, ask_settings, ask_grants,
ensure_settings, cmd_crew_up; prime is TR-949's (tares.crew.client) and is used as it is. crew_name_ok,
crew_name and crew_orchestrator are TR-948's and are used from tares.crew.state.

The setup questions are one table (QUESTIONS below). The prompts ask them one at a time; the contract
lists them as data and takes the answers as data. Both end in the same two functions, save_settings
and add_grant, so the same settings are saved on Tares either way. In a terminal, `tares factory` runs
the box of tares/factory_setup.py before it calls this; the plain prompts here are what
`python -m tares.crew` and a pipe get, as in bash.

Differences from the old bash crew (each one a decision, none an accident):

 1. `crew setup` is new: bash had no such command (it answered "crew takes up, down, ...").
 2. The watch is started here (watch.start, TR-958, wired in TR-1155). The language server offer (lsp_offer,
    TR-970) is Up.lsp_offer, which calls tares.crew.doctor_lsp.offer.
 3. The stations are started by start_stations (launch, boot_prompt, is_alive), the second half of bash's
    cmd_crew_up: the roles loop and its "Starting the crew" line, the orchestrator first.
 4. The claude binary: CLAUDE_BIN, else the first `claude` on PATH that is not a cmux wrapper script
    (the old bash claude_bin). It is looked up when crew up starts, as
    bash does at its own start. A machine without one is not stopped there when the crew is on Codex
    (its recorded stations', else the cell's runtime slot: proc.planned_runtime): such a crew is asked
    for `codex`, its version and its login instead (codex_ready), and nothing of Claude Code's.
 5. The terminal box (tares/factory_setup.py) is not imported here: it stays out of the engine, so the plain prompts need no terminal.
    `tares factory` runs it before the dispatcher, so a terminal user still sees the box.
 6. prod_pattern is saved with the release profile as the default pattern, as bash does, but only when
    Tares has none: a pattern already set (a team's) is not written over, nor copied into a person's
    settings. The box and the contract do the same.
 7. The contract refuses an answer for a question that is not outstanding, an unknown answer, and any
    invalid answer, and saves nothing in that case. The prompts re-ask instead.
 8. A crew on Codex is not asked for the challenger, which no Codex station runs (TR-1853, codex_challenger): a
    person's own setting that turns it on is said once before the stations start, and a team that requires it
    stops `crew up` before anything is asked or started.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from ..words import team_choices
from . import codex_challenger, contract, doctor_lsp, jsonrun, state
from . import watch as watch_mod
from .client import (TaresClient, TaresHTTPError, looser_than_team, settings_defaults, settings_missing,
                     team_settings)
from .errors import CrewError, CrewHomeUntrusted, LooserThanTeam, SetupNeededError, UsageError
from .paths import CREW_NAME_RULE, ME, CrewPaths

NAME_PATTERN = "^[a-z0-9][a-z0-9-]{0,30}$"

# ---------------------------------------------------------------------------------------------
# The questions. One table: the prompts and the contract both read it.
#
# kind: "choice" (one of choices), "bool" (choices are the two answers, true and false) or "text".
# choices: [{"value": ..., "label": ...}], the first is the one the prompt numbers 1.
# recommended: the value Enter (and --yes) takes. why: the reason given with it.

_SHIPPING = [("kind", "To a local kind cluster first"), ("github-release", "Tags and GitHub releases only"),
             ("custom", "Each project's own steps")]

QUESTIONS = {
    "autonomy": {
        "text": "Who approves merging pull requests?", "kind": "choice",
        "choices": [("L4-ship", "The crew, once its reviewer approves and tests pass"), ("L3-review", "You, each one")],
        "recommended": "L4-ship", "why": "Tares merges on its own; you answer only what the crew can't decide.",
    },
    "releaser": {
        "text": "Should the crew release and deploy finished work?", "kind": "bool",
        "choices": [(False, "No, it stops when work is merged to main"),
                    (True, "Yes, a releaser tags and deploys each finished milestone")],
        "recommended": False, "why": "You release yourself, the way you do today.",
    },
    "release_profile": {
        "text": "How does the releaser ship?", "kind": "choice", "choices": _SHIPPING,
        "recommended": "kind", "why": "Rehearses every release on your machine.",
    },
    "challenger": {
        "text": "Should a second AI (Codex) check every commit before review?", "kind": "bool",
        "choices": [(False, "No"), (True, "Yes, needs the Codex CLI")],
        "recommended": False, "why": "The crew's reviewer checks every pull request either way.",
    },
    "builders_max": {
        "text": "How many builders may work at the same time?", "kind": "choice",
        "choices": [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")],
        "recommended": "2", "why": "Each builder is a Claude Code session working on one repo.",
    },
}
GRANT_TEXT = "Anything you always allow the crew, in your own words?"
GRANT_WHY = "Your answers above already cover routine work."


def _choices_json(spec) -> list:
    return [{"value": v, "label": label} for v, label in spec["choices"]]


def question_json(qid: str, *, when=None, text=None, default=None, why=None, pattern="") -> dict:
    """One question as the contract prints it: {id, text, kind, choices, default, recommendation, why, pattern},
    and `when` (null, or {"releaser": true}: ask it only after that answer)."""
    if qid == "grant":
        return {"id": "grant", "text": GRANT_TEXT, "kind": "text", "choices": [], "default": "",
                "recommendation": "", "why": GRANT_WHY, "pattern": "", "when": None}
    if qid == "crew_name":
        return {"id": "crew_name", "text": text, "kind": "text", "choices": [], "default": default,
                "recommendation": default, "why": why, "pattern": NAME_PATTERN, "when": None}
    spec = QUESTIONS[qid]
    return {"id": qid, "text": spec["text"], "kind": spec["kind"], "choices": _choices_json(spec),
            "default": spec["recommended"], "recommendation": spec["recommended"], "why": spec["why"],
            "pattern": "", "when": when}


# ---------------------------------------------------------------------------------------------
# Small helpers

def _terminal() -> bool:
    """[ -t 0 ] && [ -t 1 ]"""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _read_line():
    """`IFS= read -r`: one line without its newline; None at the end of the input."""
    try:
        line = sys.stdin.readline()
    except (OSError, ValueError, AttributeError):
        return None
    if line == "":
        return None
    return line[:-1] if line.endswith("\n") else line


def _err(text: str) -> None:
    sys.stderr.write(text)
    sys.stderr.flush()


def _home_of(env: dict) -> str:
    return env.get("HOME") or os.path.expanduser("~")


def paths_from(env: dict) -> CrewPaths:
    return CrewPaths(env.get("FACTORY_CREW_HOME") or f"{_home_of(env)}/factory")


def claude_bin(env: dict) -> str:
    """CLAUDE_BIN as typed, else the first `claude` on PATH that is not a cmux wrapper script
    (bash's claude_bin; TR-950 owns the full one)."""
    if env.get("CLAUDE_BIN"):
        return env["CLAUDE_BIN"]
    seen = set()
    for d in (env.get("PATH") or "").split(os.pathsep):
        for name in (("claude.exe", "claude.cmd", "claude.bat", "claude") if os.name == "nt" else ("claude",)):
            c = os.path.join(d, name) if d else name
            if c in seen or not (os.path.isfile(c) and os.access(c, os.X_OK)):
                continue
            seen.add(c)
            try:
                with open(c, "rb") as f:
                    body = f.read()
            except OSError:
                body = b""
            if body[:2] == b"#!" and b"cmux" in body:
                continue
            return c
    raise CrewError("claude not found on PATH (set CLAUDE_BIN to its path)")


def kit_plugin(paths: CrewPaths) -> str:
    """The kit this run belongs to (bash's KIT_PLUGIN): the plugin folder, physical; a run from the frozen
    copy means the checkout the copy was taken from."""
    from ..cli import plugin_dir  # not at import: tares.cli is heavy and the dispatcher must stay light
    kit = os.path.realpath(plugin_dir())
    if paths.checkout_file.is_file():
        home = os.path.realpath(paths.raw) if paths.home.is_dir() else paths.raw
        if (kit + "/").startswith(home + "/frozen-kit/"):
            c = state.read_text(paths.checkout_file).rstrip("\n")
            if os.path.isdir(c):
                kit = c
    return kit


def kit_version(kit: str) -> str:
    return state.jq_get(state.read_json(Path(kit) / ".claude-plugin" / "plugin.json", None), ["version"])


# ---------------------------------------------------------------------------------------------
# The plugin installed from a marketplace

def installed_tares(env: dict, my_version: str) -> list:
    """'name version scope' for each installed tares plugin of another version (a project install adds its path)."""
    doc = state.read_json(Path(_home_of(env)) / ".claude" / "plugins" / "installed_plugins.json", None)
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    out = []
    if not isinstance(plugins, dict):
        return out
    for key, rows in plugins.items():
        if not key.startswith("tares@") or not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("version") == my_version:
                continue
            line = f"{key} {state.jq_raw(row.get('version'))} {state.jq_raw(row.get('scope'))}"
            path = row.get("projectPath")
            if path is not None and path is not False:
                line += f" ({state.jq_raw(path)})"
            out.append(line)
    return out


def clash_text(lines: list, kit: str, my_version: str) -> str:
    first = lines[0]
    key = first.split(" ", 1)[0]
    joined = ";".join(lines).replace(";", "; ")
    extra = ""
    if " project (" in first:
        where = re.sub(r".*[(](.*)[)].*", r"\1", first)
        extra = f" --scope project (run it in {where})"
    return (f"another version of the tares plugin is installed from a marketplace ({joined}). Where Claude Code "
            f"loads it, it takes the place of this one ({kit}, version {my_version}) and stations run without the "
            f"factory skills. If they report missing skills, remove it: claude plugin uninstall {key}{extra}")


# ---------------------------------------------------------------------------------------------
# Trust

def home_trusted(paths: CrewPaths, env: dict) -> bool:
    """Has Claude Code trusted the crew home, by the path as typed or the physical one?"""
    if not paths.home.is_dir():
        return False
    real = os.path.realpath(paths.raw)
    doc = state.read_json(Path(_home_of(env)) / ".claude.json", None)
    projects = doc.get("projects") if isinstance(doc, dict) else None
    if not isinstance(projects, dict):
        return False
    return any(isinstance(projects.get(k), dict) and projects[k].get("hasTrustDialogAccepted") is True
               for p in (paths.raw, real) for k in state.trust_keys(p))


# ---------------------------------------------------------------------------------------------
# crew up

class Up:
    """One `crew up` or `crew setup`: the crew's files, Tares, and the person's answers."""

    def __init__(self, env: dict, paths: CrewPaths | None = None, client: TaresClient | None = None):
        self.env = env
        self.paths = paths or paths_from(env)
        self.client = client or TaresClient(self.paths, env)
        self.assume_yes = False
        self.input_ended = False
        self._asked_over: dict = {}   # the settings the outstanding questions were made from
        self._kit = None
        self.codex = None             # is the crew on Codex? None until asked (on_codex)

    def say(self, msg: str) -> None:
        _err(f"{ME}: {msg}\n")

    def lsp_offer(self, claude_path: str) -> list:
        """Recommend the missing language servers of the handed-over repos; install only on a yes (bash lsp_offer).
        Claude Code is asked which plugins are on first, as bash does, even when no project has a repo."""
        plugins = doctor_lsp.read_plugins(claude_path)
        try:
            rows = self.client.project_repo_rows()
        except CrewError:
            rows = []
        return doctor_lsp.offer(doctor_lsp.missing(rows, plugins, self.env), self.assume_yes, claude_path, say=self.say)

    def on_codex(self) -> bool:
        """Is this crew on Codex: its recorded stations', else the cell's runtime slot (proc.planned_runtime)?
        Setup does not ask a Codex crew for the challenger, which no Codex station runs (TR-1853)."""
        if self.codex is None:
            from . import proc
            from .codex import RUNTIME
            self.codex = proc.planned_runtime(self.client) == RUNTIME
        return self.codex

    @property
    def kit(self) -> str:
        if self._kit is None:
            self._kit = kit_plugin(self.paths)
        return self._kit

    # -- prompts (bash: ask, choose) --

    def ask(self, question: str, rec: str, why: str, pattern: str) -> str:
        """One line of text; Enter takes the recommendation; an answer that does not match is asked again."""
        while True:
            ans = ""
            if not self.assume_yes:
                _err(f"\n{question}\n  recommended: {rec} ({why})\n  press enter to take it, or type your answer\n> ")
                got = _read_line()
                if got is None:
                    _err("\n")
                    got = ""
                ans = got
            ans = ans or rec
            if re.search(pattern, ans):
                return ans
            self.say(f'"{ans}" is not one of the choices')

    def choose(self, question: str, default: int, options: list) -> str:
        """One question with numbered choices; Enter takes the default. options: [(value, label)]. The number
        or the value picks one. Returns the value as text."""
        values = [str(v) for v, _ in options]
        if self.assume_yes:
            return values[default - 1]
        _err(f"\n{question}\n")
        for i, (_, label) in enumerate(options, 1):
            _err(f"  {i}) {label}{'   (recommended)' if i == default else ''}\n")
        while True:
            _err(f"  Choice [{default}]: ")
            got = _read_line()
            self.input_ended = got is None
            if got is None:
                _err("\n")
                got = ""
            ans = got or str(default)
            if re.fullmatch(r"[0-9]+", ans) and 1 <= int(ans) <= len(values):
                return values[int(ans) - 1]
            if ans in values:
                return ans
            _err(f"  Pick a number from 1 to {len(values)}.\n")

    def _choose_q(self, qid: str, prefix: str):
        spec = QUESTIONS[qid]
        options = [(("yes" if v else "no") if spec["kind"] == "bool" else v, label) for v, label in spec["choices"]]
        rec = spec["recommended"]
        rec = ("yes" if rec else "no") if spec["kind"] == "bool" else rec
        default = [v for v, _ in options].index(rec) + 1
        return self.choose(f"{prefix}{spec['text']}", default, options)

    # -- the settings --

    def team_line(self, raw: dict) -> str:
        """"Using your team's choices: ..." for a member of a team that decided some of what is not asked.
        "" for the owner, and when Tares does not say what the team set."""
        if raw.get("autonomy") is None and raw.get("builders_max") is None:
            return ""   # nothing to say whoever set it, so Tares is not asked
        try:
            home = state.loads_json(self.client.tares_http("GET", "/api/home"))
        except (TaresHTTPError, ValueError):
            return ""
        return team_choices(team_settings(home), raw)

    def ask_settings(self, missing: list, raw: dict) -> dict:
        """Ask for each missing setting and save the answers on Tares. `raw` is the settings as they are.
        Returns what was saved."""
        answers: dict = {}
        total = len(missing)
        n = 0
        _err("\nSetting up your crew. Asked once, saved on Tares.\n")
        line = self.team_line(raw)
        if line:
            _err(f"{line}\n")
        prefixes = {}
        for k in missing:
            if k == "autonomy":
                n += 1
                prefixes[k] = f"{n}/{total}  "
                answers["autonomy"] = self._choose_q("autonomy", prefixes[k])
            elif k == "releaser":
                n += 1
                answers["releaser"] = self._choose_q("releaser", f"{n}/{total}  ") == "yes"
                if answers["releaser"] and raw.get("release_profile") is None:
                    self._ask_shipping(answers, raw, "     ")
            elif k == "challenger":
                n += 1
                prefixes[k] = f"{n}/{total}  "
                answers["challenger"] = self._choose_q("challenger", prefixes[k]) == "yes"
            elif k == "builders_max":
                n += 1
                answers["builders_max"] = int(self._choose_q("builders_max", f"{n}/{total}  "))
            elif k in ("release_profile", "prod_pattern"):  # a releaser chosen earlier, its shipping not yet
                if "release_profile" in answers:
                    continue
                self._ask_shipping(answers, raw, "")
        while True:
            try:
                self.save_settings(answers)
                return answers
            except LooserThanTeam as e:
                # the team set it while the person was answering: show why, and ask that one again
                if self.assume_yes or self.input_ended or e.setting not in answers:
                    raise
                _err(f"\n{e}\n")
                got = self._choose_q(e.setting, prefixes[e.setting])
                answers[e.setting] = got == "yes" if e.setting == "challenger" else got

    def _ask_shipping(self, answers: dict, raw: dict, prefix: str) -> None:
        """How the releaser ships, and the default prod pattern with it when Tares has none."""
        answers["release_profile"] = self._choose_q("release_profile", prefix)
        if raw.get("prod_pattern") is None:
            answers["prod_pattern"] = settings_defaults()["prod_pattern"]

    def save_settings(self, body: dict) -> None:
        """Both paths save the settings here: PUT /api/crew/settings."""
        try:
            self.client.tares_http("PUT", "/api/crew/settings", state.dumps_compact(body))
        except TaresHTTPError as e:
            setting = looser_than_team(e.status, e.detail)
            if setting:
                raise LooserThanTeam(e.detail, setting) from None
            raise CrewError(f"could not save the crew settings on Tares at {self.client.tares}") from None
        self.client._settings = None

    def add_grant(self, words: str) -> None:
        """Both paths save a grant here: POST /api/grants for all projects."""
        try:
            self.client.tares_http("POST", "/api/grants", state.dumps_compact({"words": words, "scope": "all"}))
        except TaresHTTPError:
            raise CrewError("could not save the grant on Tares") from None

    def ask_grants(self) -> None:
        """Standing grants for all projects, one per question, until an empty answer."""
        if self.assume_yes:
            return
        while True:
            _err("\nAnything you always allow the crew, in your own words? Press Enter to skip.\n"
                 "  (for example: builders may bump patch versions of dependencies)\n> ")
            words = _read_line() or ""
            if not words:
                _err("\n")
                return
            self.add_grant(words)
            _err("  saved\n")

    def report_machine(self) -> None:
        """Tell Tares which machine runs the crew and which tares it is (TR-1312), so the home's first-run
        steps tick. Best effort: starting the crew never waits on it, but a refusal or no answer prints one
        quiet line (an older Tares that does not know the call, a 404, says nothing, and neither does a 401:
        crew up already says the key is refused)."""
        from ..login import _installed_version, _machine
        try:
            self.client.tares_http("POST", "/api/crew/machine", state.dumps_compact(
                {"machine": _machine(), "version": _installed_version()}))
        except Exception as e:   # noqa: BLE001 (starting the crew never waits on this)
            status = getattr(e, "status", None)
            if status not in (401, 404):
                _err("  could not tell Tares which machine this is "
                     f"({'no answer' if status is None else f'HTTP {status}'}), so its first-run steps may not tick\n")

    def ensure_settings(self) -> None:
        raw = self.client.settings_raw()
        missing = settings_missing(raw, codex=self.on_codex())
        if not missing:
            return
        self.ask_settings(missing, raw)
        self.ask_grants()

    # -- the crew's name --

    def store_crew_name(self, name: str) -> None:
        cfg = state.read_json(self.paths.crew_cfg, None)
        try:
            if not isinstance(cfg, dict):
                raise ValueError("not an object")
            cfg["crew_name"] = name
            state.write_json(self.paths.crew_cfg, cfg)
        except (OSError, ValueError):
            raise CrewError(f"could not save the crew name in {self.paths.shown('crew.json')}") from None

    def people_count(self) -> int:
        """People on this Tares other than the built-in local one; 0 when Tares can't say (an older Tares has
        no /api/people)."""
        try:
            doc = state.loads_json(self.client.tares_http("GET", "/api/people"))
            people = doc.get("people") if isinstance(doc, dict) else None
            return len([p for p in people if not (isinstance(p, dict) and p.get("id") == "local")]) if isinstance(people, list) else 0
        except (TaresHTTPError, ValueError, CrewError):
            return 0

    def suggest_crew_name(self, hostname: str | None = None) -> str:
        """<first name>-<short hostname>, lowercased."""
        full = (state.ccfg("human", "name", paths=self.paths) or "").strip()
        first = state.slugify(full.split(" ", 1)[0]) if full else ""
        if hostname is None:
            try:
                hostname = socket.gethostname().split(".")[0]
            except OSError:
                hostname = ""
        host = state.slugify(hostname)
        s = f"{first}{'-' if first and host else ''}{host}"[:31]
        s = re.sub(r"-$", "", s.replace("build", "bld"))
        return s if state.crew_name_ok(s) else "crew"

    def crew_name_state(self) -> tuple:
        """What setup_crew_name would do: ("keep", None), ("store", name) for FACTORY_CREW_NAME, or
        ("ask", suggestion). Raises the refusals bash dies with."""
        p = self.paths
        stored = state.ccfg("crew_name", paths=p)
        wanted = self.env.get("FACTORY_CREW_NAME") or ""
        if stored:
            if wanted and wanted != stored:
                raise CrewError(f"this crew is named {stored} (crew_name in {p.shown('crew.json')}), but "
                                f"FACTORY_CREW_NAME says {wanted}. Its stations carry the stored name: change "
                                f"crew_name in {p.shown('crew.json')} after `{ME} crew down`, or unset FACTORY_CREW_NAME.")
            return "keep", None
        # A crew already running with no stored name is the default crew: renaming it would start a second
        # orchestrator and reviewer beside the running ones, so it keeps "crew" until it is taken down.
        stations = state.read_json(p.stations, None)
        if isinstance(stations, dict) and any(isinstance(s, dict) and s.get("status") == "active" for s in stations.values()):
            if wanted and wanted != "crew":
                raise CrewError(f"this crew is already running under the name crew, but FACTORY_CREW_NAME says "
                                f"{wanted}. Take it down first (`{ME} crew down`) to give it a new name.")
            return "keep", None
        if wanted:
            return "store", wanted
        if self.people_count() <= 1:
            return "keep", None
        return "ask", self.suggest_crew_name()

    def setup_crew_name(self) -> None:
        """A crew shared with other people (TR-541) is named once at its first start, so its sessions are told
        apart from the same person's crew on another machine. One person keeps "crew"."""
        what, value = self.crew_name_state()
        if what == "store":
            self.store_crew_name(value)
        elif what == "ask":
            while True:
                n = self.ask("More than one person works on this Tares. What should this crew be called, so it is "
                             "told apart from the crews of the others (and from yours on another machine)?",
                             value, f"used in the station names: {value}-orchestrator, {value}-reviewer", NAME_PATTERN)
                if state.crew_name_ok(n):
                    break
                self.say(f'"{n}" is not a valid crew name: it is {CREW_NAME_RULE}')
            self.store_crew_name(n)

    # -- trust --

    def ensure_home_trusted(self, claude: str) -> None:
        if home_trusted(self.paths, self.env):
            return
        home = str(self.paths.home)
        how = f'cd {home} && claude, pick "Yes, I trust this folder", then /exit'
        if self.assume_yes or not _terminal():
            raise CrewHomeUntrusted(f"Claude Code has not trusted the crew home {home} yet, and the stations run there. "
                                    f"Trust it once ({how}), then run crew up again.", home)
        _err(f"\nThe crew keeps its own folder, {home}, whichever folder you run this from (FACTORY_CREW_HOME moves it).\n"
             "Its stations run there, and Claude Code starts no session in a folder you have not trusted.\n"
             'Open Claude Code there now to trust it? Pick "Yes, I trust this folder", then type /exit.\n'
             "  recommended: yes\n  press enter to take it, or type no\n> ")
        ans = _read_line()
        if ans is None:
            ans = "no"
        if (ans or "yes") not in ("y", "Y", "yes", "Yes"):
            raise CrewHomeUntrusted(f"not starting the crew: its home {home} is not trusted. Trust it once ({how}), then run crew up again.", home)
        try:
            subprocess.run([claude], cwd=home, env=self.env)
        except OSError:
            pass
        if not home_trusted(self.paths, self.env):
            raise CrewHomeUntrusted(f"Claude Code still has not trusted {home} (did the trust prompt get a no?). "
                                    f"Trust it once ({how}), then run crew up again.", home)
        self.say("the crew home is trusted")

    # -- the contract --

    def outstanding(self) -> list:
        """Every question crew up would ask now, in the order it asks them (the crew's name, the settings, a grant)."""
        out = []
        what, value = self.crew_name_state()
        if what == "ask":
            out.append(question_json("crew_name", default=value, why=f"used in the station names: {value}-orchestrator, {value}-reviewer",
                                     text="More than one person works on this Tares. What should this crew be called, so it is "
                                          "told apart from the crews of the others (and from yours on another machine)?"))
        self._asked_over = self.client.settings_raw()
        missing = settings_missing(self._asked_over, codex=self.on_codex())
        shipping_done = False
        for k in missing:
            if k == "releaser":
                out.append(question_json("releaser"))
                if self._asked_over.get("release_profile") is None:
                    out.append(question_json("release_profile", when={"releaser": True}))
                shipping_done = True
            elif k in ("release_profile", "prod_pattern"):
                if not shipping_done:
                    out.append(question_json("release_profile"))
                    shipping_done = True
            else:
                out.append(question_json(k))
        if missing:
            out.append(question_json("grant"))
        return out

    def check_answers(self, questions: list, answers) -> tuple:
        """(crew_name or None, settings body, grants, problems). Nothing is saved here."""
        problems = []
        if not isinstance(answers, dict):
            return None, {}, [], ["the answers must be a JSON object: {\"<question id>\": <answer>, ...}"]
        by_id = {q["id"]: q for q in questions}
        for k in answers:
            if k not in by_id:
                problems.append(f'"{k}" is not an outstanding question (outstanding: {", ".join(by_id) or "none"})')
        values: dict = {}
        for q in questions:
            qid = q["id"]
            if qid == "grant":
                continue
            if qid not in answers:
                if q["when"] is None or answers.get("releaser") is True or str(answers.get("releaser")).lower() in ("yes", "true"):
                    problems.append(f'no answer for "{qid}"')
                continue
            ans = answers[qid]
            if q["kind"] == "text":
                if not isinstance(ans, str) or not re.search(q["pattern"], ans) or not state.crew_name_ok(ans):
                    problems.append(f'"{ans}" is not a valid crew name: it is {CREW_NAME_RULE}')
                else:
                    values[qid] = ans
            elif q["kind"] == "bool":
                yes = ans is True or (isinstance(ans, str) and ans.lower() in ("yes", "true"))
                no = ans is False or (isinstance(ans, str) and ans.lower() in ("no", "false"))
                if yes or no:
                    values[qid] = yes
                else:
                    problems.append(f'"{ans}" is not one of the choices for "{qid}" (true, false)')
            else:
                allowed = [str(c["value"]) for c in q["choices"]]
                if isinstance(ans, bool) or str(ans) not in allowed:
                    problems.append(f'"{ans}" is not one of the choices for "{qid}" ({", ".join(allowed)})')
                else:
                    values[qid] = str(ans)
        if "release_profile" in answers and values.get("releaser") is False:
            problems.append('"release_profile" only applies when the crew has a releaser')
        grants = []
        if "grant" in answers:
            g = answers["grant"]
            items = g if isinstance(g, list) else [g]
            if "grant" not in by_id:
                pass  # already reported as not outstanding
            elif not all(isinstance(x, str) for x in items):
                problems.append('"grant" must be text, or a list of text')
            else:
                grants = [x for x in items if x]
        body: dict = {}
        for k in ("autonomy", "releaser", "release_profile", "challenger", "builders_max"):
            if k not in values:
                continue
            if k == "release_profile":
                if values.get("releaser") is False:
                    continue
                body["release_profile"] = values[k]
                if self._asked_over.get("prod_pattern") is None:
                    body["prod_pattern"] = settings_defaults()["prod_pattern"]
            elif k == "builders_max":
                body[k] = int(values[k])
            else:
                body[k] = values[k]
        return values.get("crew_name"), body, grants, problems

    def save_answers(self, name, body: dict, grants: list) -> None:
        """What the prompts do after the last answer, for answers that came as data."""
        if name:
            self.store_crew_name(name)
        if body:
            self.save_settings(body)
        for words in grants:
            self.add_grant(words)


def start_stations(client: TaresClient, env: dict, roles: list, claude: str | None = None,
                   platform: str | None = None) -> int:
    """Start the crew's stations, the orchestrator first so the others can check in with it. A station that
    already runs is left alone. FACTORY_PAUSE seconds (default 5) pass after the orchestrator starts.
    `platform` is for tests ("win32"): a crew on Codex is refused on Windows before anything is written."""
    from . import codex as cx
    from . import copilot as cp
    from . import launch
    from .proc import is_alive
    from .locks import station_lock
    from .stations import station_name
    paths = client.paths
    from .proc import CODEX, planned_runtime
    # A Codex station's sandbox may write the folder it runs in. A crew-wide station on Codex runs in the crew's
    # worktrees folder, not the crew home: stations.json, HALT, the stations' settings and their mail stay out of
    # its reach (TR-1599: one could have forged another station's message). Its report folder is added to what it
    # may write. A station on Claude Code runs in the crew home, as before.
    cwd = paths.raw
    planned = planned_runtime(client)
    if planned == CODEX:
        cx.refuse_windows(platform)   # before its folder and its first station's lock (TR-1852)
        paths.worktrees_dir.mkdir(parents=True, exist_ok=True)
        cwd = str(paths.worktrees_dir)
    if planned == cp.RUNTIME:
        # as on Codex, a crew-wide station does not run in the crew home: what a Copilot station may write is
        # its own folder, and the crew's records stay out of it (TR-1881)
        cp.ready(env, platform)
        paths.worktrees_dir.mkdir(parents=True, exist_ok=True)
        cwd = str(paths.worktrees_dir)
    ordered = [r for r in roles if r == "orchestrator"][:1] + [r for r in roles if r != "orchestrator"]
    _err("\nStarting the crew\n")
    for r in ordered:
        if r not in ("orchestrator", "reviewer", "releaser"):
            raise CrewError(f"unknown crew role '{r}' (crew roles: orchestrator, reviewer, releaser; builders start with {ME} spawn)")
        station = station_name(r, paths)
        station_lock(station, paths)
        if is_alive(station, "", claude, paths):
            _err(f"  \u2713 {station} is already running\n")
            continue
        launch.launch(client, station, r, "", "", "", cwd,
                      state.ccfg("stations", r, "model", paths=paths), state.ccfg("stations", r, "effort", paths=paths),
                      launch.boot_prompt(client, r), claude=claude)
        if r == "orchestrator":
            try:
                pause = float(env.get("FACTORY_PAUSE") or 5)
            except ValueError:
                pause = 5.0
            time.sleep(pause)
    return 0


def cmd_crew_up(argv: list, env: dict, platform: str | None = None) -> int:
    """With `--json` (TR-1283) the run is silent and ends with one result document on stdout. A program cannot
    answer the questions, so `--json` needs `--yes`, and settings that still need an answer are refused
    (`setup_needed`) rather than taken at their recommended value. `platform` is for tests ("win32")."""
    def body(args: list) -> int:
        if jsonrun.FLAG in argv:
            if not any(a in ("--yes", "-y") for a in args[2:]):
                raise UsageError(f"usage: {ME} crew up --json --yes [--no-watch] [role...]  (a program cannot answer the setup questions)")
        return _crew_up(args, env, json_mode=jsonrun.FLAG in argv, platform=platform)

    def text_fail(e: CrewError) -> None:
        _err(e.line + "\n")

    return jsonrun.run(argv, "crew up", body, text_fail=text_fail)


def entry_crew_up(argv: list, env: dict) -> int:
    """What the dispatcher calls for `crew up`."""
    return cmd_crew_up(argv, env)


def codex_ready(env: dict, platform: str | None = None) -> str:
    """What a crew on Codex needs on this machine before a station is started, checked once at the start of
    `crew up` so a missing piece stops here and not halfway: a platform it runs on (not Windows, TR-1852), the
    `codex` program, a version stations start on, and the person's login file, which must hold a ChatGPT sign-in
    (codex.check_login). Returns the version. Dies (CrewError) with what is missing. `platform` is for tests
    ("win32")."""
    from . import codex as cx
    cx.refuse_windows(platform)
    version = cx.check_version(cx.codex_version(cx.codex_bin(env)), lambda text: _err(f"  note: {text}\n"))
    cx.check_login(env)
    return version


def _crew_up(argv: list, env: dict, json_mode: bool = False, platform: str | None = None) -> int:
    from . import copilot as cp
    from . import proc
    from .codex import RUNTIME as CODEX
    # bash looks for claude before it does anything else. A machine without it may still start a crew on
    # Codex: the crew's own stations say so, else the cell's runtime slot does (TR-1593).
    try:
        claude, no_claude = claude_bin(env), None
    except CrewError as e:
        claude, no_claude = "", e
    up = Up(env)
    planned = proc.planned_runtime(up.client)
    on_codex = planned == CODEX
    on_copilot = planned == proc.COPILOT
    # what follows asks `on_codex` wherever a crew loads nothing of Claude Code's and runs no challenger: that
    # holds for a crew on GitHub Copilot CLI too (TR-1881)
    other = on_codex or on_copilot
    if no_claude is not None and not other:
        raise no_claude
    state.crew_name(up.paths)                      # a name that is not valid stops here, not halfway
    # A crew on Codex is checked before anything is written or asked: on Windows, or with no codex or no login,
    # no crew home, key, settings or station file is made and no setup question is put (TR-1852).
    if on_codex:
        codex_ready(env, platform)
    # A crew on GitHub Copilot CLI the same way (TR-1881, TR-1883): without the preview switched on, on Windows,
    # without the SDK or a `copilot` a station starts on, or with a Copilot that finds no sign-in when it is
    # started as a station's is, nothing is written or asked.
    if on_copilot:
        cp.preflight(env, platform, lambda text: _err(f"  note: {text}\n"))
    c = up.client
    c.prime()
    roles: list = []
    watch = True
    for a in argv[2:]:
        if a in ("--yes", "-y"):
            up.assume_yes = True
        elif a == "--no-watch":
            watch = False
        else:
            roles.append(a)
    c.need_capability("integrations")
    c.need_capability("merge_queue")
    c.require_mcp()
    up.codex = other
    # No challenger runs on a Codex crew (TR-1853): a team that requires one stops the crew here, before a
    # question is asked or a station started; a person's own setting is said once, before the stations start.
    # None runs on a Copilot crew either.
    challenger_note = ""
    if other:
        challenger_note = codex_challenger.check(c, c.settings_raw(),
                                                 "Codex" if on_codex else cp.TITLE)
    if json_mode:
        ids = [q["id"] for q in up.outstanding()]
        if ids:
            raise SetupNeededError(f"setup needs answers before crew up --json can run: {', '.join(ids)}. "
                                   f"Read them with {ME} crew setup --questions, give them with {ME} crew setup --answers <file>, "
                                   f"then run crew up --json --yes again")
    # What follows of Claude Code's (a plugin of the same name installed for it, its trust of the crew home,
    # its language servers) is not asked of a crew on Codex, which loads nothing of Claude Code's.
    if not other:
        my_version = kit_version(up.kit)
        clash = installed_tares(env, my_version)
        if clash:
            up.say(f"warning: {clash_text(clash, up.kit, my_version)}")
    state.ensure_crew_home(up.paths)
    if on_copilot:
        # the crew's choice, on the crew itself, before its first station: from here on this crew home is a
        # Copilot crew's whatever the factory's runtime becomes (TR-1881). A Codex crew gets the same record
        # once its first station runs (launch.launch); a crew on Claude Code names no runtime.
        from . import launch
        launch.record_crew_runtime(up.paths, planned)
    if not other:
        up.ensure_home_trusted(claude)
    c.keep_token()
    up.setup_crew_name()
    up.report_machine()
    up.ensure_settings()
    c.prime()
    if not other:
        up.lsp_offer(claude)
    if not roles:
        roles = c.crew_roles()
    if challenger_note:
        up.say(challenger_note)
    code = start_stations(c, env, roles, claude or None, platform)
    if code:
        return code
    if watch:
        watch_mod.start(up.paths, env)   # FACTORY_NO_WATCH is read there, as in bash
        from . import docker_cleanup   # TR-700: say once that the watch cleans up Docker
        line = docker_cleanup.onboarding_note(env) if not env.get("FACTORY_NO_WATCH") else None
        if line:
            _err(line + "\n")
    elif idle_wake_on(c):
        _err(f"idle_wake is on and the watch is off: nothing wakes the stations and they hold no tick. "
             f"Run {ME} crew watch.\n")
    # nobody attaches to a Codex or a Copilot station: what it asks is on the desk
    answer = (f"  Answer its questions  {ME} desk\n" if other else
              f"  Answer its questions  {ME} crew attach orchestrator   (← to leave it running)\n")
    # planning has no Copilot session yet (person.refuse_on_copilot): a crew on Copilot is not sent to a command
    # that refuses it, or, with another `tares` first on the PATH, to one that opens Claude Code in its place
    project = (f"  Give it a project     not with {ME} spec yet: planning does not run on {cp.TITLE} in this "
               "preview. The crew works on a project that is handed to it on Tares\n" if on_copilot else
               f"  Give it a project     {ME} spec \"what to build\"   (in the project's repo)\n")
    _err(f"\nThe crew takes a few minutes to check in. Next:\n"
         f"  Watch it              {c.tares}/crew\n"
         f"{answer}"
         f"{project}"
         f"  Stop it               {ME} crew down\n")
    return 0


def idle_wake_on(c) -> bool:
    from . import launch
    return launch.idle_wake_on(c)


def cmd_crew_setup(argv: list, env: dict) -> int:
    """With `--json` a failure is the error document on stdout (schemas/error.json); otherwise a line on stderr."""
    try:
        return _crew_setup(argv, env) or 0
    except CrewError as e:
        if not contract.refuse(e, argv):
            _err(e.line + "\n")
        return 1


def entry_crew_setup(argv: list, env: dict) -> int:
    return cmd_crew_setup(argv, env)


def _setup_usage(args: list) -> int:
    text = f"usage: {ME} crew setup --questions [--json] | {ME} crew setup --answers <file.json> [--json]"
    if "--json" in args:
        contract.fail("usage", text, contract.EXIT_USAGE)
    raise CrewError(text)


def _crew_setup(argv: list, env: dict) -> int:
    args = argv[2:]
    flags = [a for a in args if a != "--json"]
    answers_file = None
    mode = ""
    i = 0
    while i < len(flags):
        if flags[i] == "--questions":
            mode, i = "questions", i + 1
        elif flags[i] == "--answers" and i + 1 < len(flags):
            mode, answers_file, i = "answers", flags[i + 1], i + 2
        else:
            return _setup_usage(args)
    if not mode:
        return _setup_usage(args)
    up = Up(env)
    state.crew_name(up.paths)
    up.client.prime()
    questions = up.outstanding()
    if mode == "questions":
        contract.emit({"questions": questions}, "setup_questions")
        return 0
    try:
        answers = state.loads_json(state.read_text(Path(answers_file)))
    except (OSError, ValueError) as e:
        raise CrewError(f"could not read the answers from {answers_file}: {e}") from None
    name, body, grants, problems = up.check_answers(questions, answers)
    if problems:
        if "--json" in args:  # the reader gets them in the error document, not on stderr
            raise CrewError("the answers were not saved: " + "; ".join(problems))
        for p in problems:
            _err(f"{ME}: {p}\n")
        raise CrewError("the answers were not saved: fix the ones listed above")
    state.ensure_crew_home(up.paths)
    up.save_answers(name, body, grants)
    saved = ([] if not name else ["crew_name"]) + list(body) + (["grant"] if grants else [])
    if "--json" in args:
        contract.emit({"saved": saved, "grants": len(grants)}, "setup_answers")
    else:
        sys.stdout.write(f"saved on Tares: {', '.join(saved) or 'nothing'}\n")
    return 0
