"""`tares factory doctor [--json]`: check everything the crew needs and say what to fix.

The port of cmd_doctor, doctor_keys and doctor_kit from the old bash crew (removed in TR-975). An `engine` key
in crew.json is ignored. The text output is the old bash output for every check
bash made: a header, one `  ok`, `  warn` or `  FIX` line per check, then `all good` or
`fix the items marked FIX`, and exit 1 when any line is FIX. `--json` prints the same checks as one
contract document, {schema_version, ok, checks: [{id, ok, message, fix, level}]} (schemas/doctor.json), for the desktop
app, and exits the same way: 1 when a check is FIX, with the document still on stdout. `ok` is false only for FIX
(a warning is still ok); `level` says which of the three it is; `fix` is what to do, "" for an ok line.

Checks bash does not make are marked `new` and their text starts with a fixed label (NEW_LABELS), so a
test can set them aside when it compares the output with the old bash doctor line by line: the installed
tares against the plugin's min_tares (TR-1064), `tares` and `tares hook` on PATH (TR-1068), the login key
in the keychain or in a file only its owner reads (TR-949), the crew key file's permissions, git, Git for
Windows on Windows, and GitHub through the cell's token endpoint (github_console, TR-1718) on a cell that
gives tokens. Where that check reaches every repository, the checks of gh, git's identity and a project's
GitHub access do not ask for what stations have no use for.

The cmux and language-server checks (doctor_cmux, doctor_lsp) are not here: TR-970 ports them, and until
then this doctor prints no line for them.

Several helpers bash shares with other commands are not ported yet (the freeze, the plugin clash, the
trust file, the watch's pid, a station's Claude Code version). They are small readers here, named for the
bash function they stand in for; the ticket that ports the original takes them over.

Standard library, httpx and psutil, like the rest of tares.crew.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import psutil

from . import claude, codex_challenger, contract, doctor_codex, doctor_copilot, doctor_lsp, github_access, proc, state, version
from .client import TaresClient, _say as client_say, cksum, key_name, settings_missing
from .errors import ClaudeNotFoundError, CrewError, JobStateUnreadableError, SessionListUnreadableError
from .paths import ME, CrewPaths

USAGE = f"usage: {ME} doctor [--json]"
LABELS = {"ok": "ok   ", "warn": "warn ", "fix": "FIX  "}
# What the new checks' text starts with (after the level word), for a test that sets them aside.
NEW_LABELS = ("tares on PATH", "tares version", "login key", "crew key file", "git", "Git for Windows",
              "Claude processes", "Claude's background service", "orphaned crew processes",
              "idle_wake is off", "GitHub through the console")
TEMP_FLAGS = re.compile(r"/var/folders/|/tmp/cmux|cmux-claude-settings")
RUN_TIMEOUT = 60
GITHUB_API = "https://api.github.com"   # the one address the cell's token is sent to; nothing configures it
ASK_FOR_A_CHECK = 10   # seconds the doctor waits for the cell's token answer
GITHUB_TIMEOUT = 20    # seconds GitHub may take to answer for a repository
WINDOWS_ALLOWED = ("NT AUTHORITY\\SYSTEM", "BUILTIN\\ADMINISTRATORS", "OWNER RIGHTS", "CREATOR OWNER")


@dataclass
class Check:
    id: str
    level: str          # "ok", "warn" or "fix"
    message: str
    fix: str = ""
    new: bool = False   # a check bash does not make

    @property
    def ok(self) -> bool:
        return self.level != "fix"

    def as_json(self) -> dict:
        return {"id": self.id, "ok": self.ok, "message": self.message, "fix": self.fix, "level": self.level}

    def line(self) -> str:
        return f"  {LABELS[self.level]} {self.message}"


def repo_ids(rows: list) -> list:
    """One id part per (project, repo) row, unique within its project: the repo's folder name, with -2, -3
    after the first when two repos of a project share a folder name or the same repo is listed twice (and
    on to the next free number when that name is a folder name too). The desktop app tells checks apart
    by id, so a project with several repos needs one per repo."""
    used: set = set()
    out = []
    for project, repo in rows:
        base = re.split(r"[\\/]", str(repo).rstrip("/\\"))[-1] or "repo"
        part, n = base, 1
        while (project, part) in used:
            n += 1
            part = f"{base}-{n}"
        used.add((project, part))
        out.append(part)
    return out


def _windows() -> bool:
    """A function so a test can patch it."""
    return sys.platform == "win32"


def slashes(path: str) -> str:
    """A path as JSON and messages show it: forward slashes, on every platform."""
    return path.replace("\\", "/")


def _run(cmd, cwd=None, timeout=RUN_TIMEOUT):
    """A finished command with its output as UTF-8 text, or None when it can't start or takes too long."""
    try:
        return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---------- readers for helpers bash shares with other commands ----------


def kit_version(root) -> str:
    """bash kit_version: the cksum of every file of the kit read in byte order of its `./relative` path,
    leaving out __pycache__, .pyc, dotfiles, editor leftovers and the like. Never fails."""
    skip_names = {"4913"}
    skip_ends = (".pyc", "~", ".orig", ".rej", ".swp")
    rels = []
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            full = os.path.join(top, name)
            if name.startswith(".") or name in skip_names or name.endswith(skip_ends) or os.path.islink(full):
                continue
            if os.path.isfile(full):
                rels.append("./" + os.path.relpath(full, root).replace(os.sep, "/"))
    rels.sort(key=lambda r: r.encode("utf-8"))
    data = b""
    for r in rels:
        try:
            data += Path(root, r[2:]).read_bytes()
        except OSError:
            continue
    return str(cksum(data))


def installed_tares(home: str, my_version: str) -> list:
    """bash installed_tares: "name version scope[ (projectPath)]" for each installed tares plugin of
    another version, from Claude Code's installed_plugins.json."""
    doc = state.read_json(Path(home, ".claude", "plugins", "installed_plugins.json"), None)
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    out = []
    if not isinstance(plugins, dict):
        return out
    for k, entries in plugins.items():
        if not k.startswith("tares@") or not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict) or e.get("version") == (my_version or ""):
                continue
            ver = e.get("version")
            line = f"{k} {state.jq_raw(ver)} {state.jq_raw(e.get('scope'))}"
            if e.get("projectPath"):
                line += f" ({state.jq_raw(e['projectPath'])})"
            out.append(line)
    return out


def clash_text(lines: list, kit_plugin: str, my_version: str) -> str:
    """bash clash_text: what to do about another installed version of the plugin."""
    first = lines[0]
    k = first.split(" ", 1)[0]
    joined = ";".join(lines).replace(";", "; ")
    tail = ""
    if " project (" in first:
        where = re.sub(r".*\((.*)\).*", r"\1", first)
        tail = f" --scope project (run it in {where})"
    return (f"another version of the tares plugin is installed from a marketplace ({joined}). Where Claude Code "
            f"loads it, it takes the place of this one ({kit_plugin}, version {my_version}) and stations run "
            f"without the factory skills. If they report missing skills, remove it: claude plugin uninstall {k}{tail}")


def frozen_text(frozen) -> str:
    """bash frozen_text: "since <time> by <who>" from the freeze Tares recorded."""
    at = state.jq_get(frozen, ("at",))
    if at:
        return f"since {at} by {state.jq_get(frozen, ('by',))}"
    return "(Tares does not say since when)"


def cc_retry_in(stations_at: str, now=None) -> str:
    """bash cc_retry_in: how long until the watch tries a station again, "10 min" or "3 h"."""
    at = int(stations_at) if stations_at.isdigit() else 0
    n = max((at - int(time.time() if now is None else now) + 59) // 60, 1)
    return f"{(n + 59) // 60} h" if n >= 120 else f"{n} min"


def watch_running(paths: CrewPaths) -> bool:
    """bash watch_pid: watch.pid names a live process whose command line holds "crew watch" (and, for a Python
    watch, that started when its meta file says)."""
    from . import watch
    return watch.running_pid(paths) is not None


# ---------- GitHub through the cell's token ----------


def github_repo_status(repo: str, token: str) -> int:
    """The HTTP status of GitHub's `GET /repos/<owner>/<name>` with this token. A redirect is not followed."""
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
               "Authorization": f"Bearer {token}"}
    return httpx.get(f"{GITHUB_API}/repos/{repo}", headers=headers, timeout=GITHUB_TIMEOUT,
                     follow_redirects=False).status_code


def names_identity(body: dict) -> bool:
    """Whether a token answer holds a name and an email to commit as: the test a station's launch makes."""
    return all(isinstance(v, str) and v.strip() and "\0" not in v for v in (body.get("name"), body.get("email")))


def drop_login_fix(env) -> str:
    """How to take gh's own github.com login away, so a station's gh gets the cell's token. A token in the
    environment is such a login too, and `gh auth logout` leaves it in place. Its value is never read out."""
    held = [k for k in ("GH_TOKEN", "GITHUB_TOKEN") if env.get(k)]
    if held:
        return f"remove {' and '.join(held)} from the environment"
    return f"gh auth logout --hostname {github_access.HOST}"


def console_repo(c: TaresClient, repo: str) -> tuple:
    """One repository through the cell: (what is wrong, what to do, whether the answer names who to commit
    as). The first two are "" when GitHub answers 200 for it with the cell's token. Neither ever holds the
    token, the answer's detail or an exception's text."""
    again = f"then run {ME} doctor again"
    look = f"check GitHub in the console (Setup, GitHub), {again}"
    try:
        status, body = c.github_token(repo, ASK_FOR_A_CHECK)
    except Exception as e:  # noqa: BLE001 - named by its type: its text may quote a request
        return f"no answer from Tares ({type(e).__name__})", f"check that Tares answers, {again}", False
    code = body.get("code")
    if status == 404 and code == "no_credential":
        return ("the console holds no GitHub credential (404 no_credential)",
                "Connect GitHub in the console: Setup, GitHub", False)
    if status == 403 and code == "repo_not_allowed":
        return ("the console does not allow a token for this repository (403 repo_not_allowed): no project you "
                "can see names it, or no GitHub credential for your key covers it",
                f"name {repo} on a project and give the console's GitHub access to it: Setup, GitHub", False)
    if status == 409 and code == "app_permissions_missing":
        return ("the console's GitHub App lacks a permission the crew needs (409 app_permissions_missing)",
                "approve the App's permissions on GitHub (contents, pull requests and checks: write; metadata: "
                f"read), {again}", False)
    if status != 200:
        return f"Tares answered {status} to the token request", look, False
    token = body.get("token")
    if not github_access._usable(token):
        return "Tares answered 200 with no usable token", look, False
    try:
        answered = github_repo_status(repo, token)
    except Exception as e:  # noqa: BLE001 - named by its type: its text may quote the request
        return (f"no answer from api.github.com ({type(e).__name__})",
                f"check this machine's connection to api.github.com, {again}", False)
    if answered != 200:
        return (f"GitHub answered {answered} to the console's token",
                f"check that {repo} is the repository's current name and that the console's GitHub access covers "
                "it: Setup, GitHub", False)
    return "", "", names_identity(body)


# ---------- Windows: who can read a file ----------


def acl_extras(path, user: str, run=None) -> list | None:
    """The principals on a file's access list besides the current user, SYSTEM and Administrators; [] when
    only they can read it, None when icacls could not be read. Read from `icacls <path>`, whose lines are
    `<path> <who>:(<rights>)` and then `   <who>:(<rights>)`. Denying entries are not grants and are skipped."""
    r = (run or _run)(["icacls", os.fspath(path)])
    if r is None or r.returncode != 0:
        return None
    me = {user.upper(), user.upper().rsplit("\\", 1)[-1]}
    extras = []
    for i, line in enumerate(r.stdout.splitlines()):
        text = line.strip()
        p = os.fspath(path)
        if i == 0 and text.startswith(p):
            text = text[len(p):].strip()
        elif i == 0 and len(text) > len(p) and text[len(p)] == " ":
            # icacls writes the path in the console code page, so a name with accents reads back changed
            text = text[len(p):].strip()
        m = re.match(r"^(.+?):\((.*)$", text)
        if not m or "(DENY" in text.upper() or text.startswith("Successfully"):
            continue
        who = m.group(1).strip()
        if who.upper() in me or who.upper() in WINDOWS_ALLOWED or who.upper().rsplit("\\", 1)[-1] in me:
            continue
        extras.append(who)
    return extras


def owner_only_state(path, run=None) -> tuple:
    """(True, "") when only the owner can read path, (False, who) when others can, (None, why) when it can't be told."""
    p = os.fspath(path)
    if not _windows():
        try:
            mode = stat.S_IMODE(os.stat(p).st_mode)
        except OSError as e:
            return None, e.strerror or str(e)
        return (True, "") if mode & 0o077 == 0 else (False, f"mode {mode:04o}")
    from . import perms
    extras = acl_extras(p, perms.windows_user(), run)
    if extras is None:
        return None, "icacls could not read its access list"
    return (True, "") if not extras else (False, ", ".join(extras))


# ---------- the doctor ----------


class Doctor:
    def __init__(self, env: dict, paths: CrewPaths | None = None, root=None, run=None, platform: str | None = None):
        self.env = env
        self.platform = platform      # for tests: "win32" gives a crew on Codex the Windows FIX (TR-1852)
        self.paths = paths or CrewPaths(env.get("FACTORY_CREW_HOME") or CrewPaths.from_env().raw)
        self._root = root
        self.run = run or _run
        self.checks: list = []
        self.client: TaresClient | None = None
        self.claude_path = ""
        self.codex = False            # is this a crew on Codex (its stations', else the cell's runtime slot)?
        self.codex_version = ""       # the installed Codex, for such a crew
        self.copilot = False          # is this a crew on GitHub Copilot CLI (TR-1883)? The same two say so
        self.copilot_version = ""     # the installed Copilot CLI, for such a crew
        self.copilot_account: dict = {}   # what Copilot, started as a station's is, said of the sign-in
        self.sessions = None          # the session list, when it could be read (bash: $list)
        self._trust = None
        self.github_console_ok = False   # the cell's token reaches every github.com repository of the crew
        self.github_identity_ok = False  # that, each answer names who to commit as, and every folder is on github.com
        self.console_repos: dict = {}    # project folder -> owner/name, for the folders such a repository is in
        self._gh_login: dict = {}        # gh -> has_login's answer, asked once

    # -- plumbing --

    @property
    def root(self) -> str:
        """KIT_PLUGIN: the plugin this CLI ships with."""
        if self._root is None:
            self._root = self.env.get("TARES_PLUGIN_DIR") or str(__import__("tares.cli", fromlist=["x"]).plugin_dir())
        return os.path.realpath(self._root)

    @property
    def home(self) -> str:
        return claude._home(self.env)

    def add(self, level: str, id: str, message: str, fix: str = "", new: bool = False) -> None:
        self.checks.append(Check(id, level, message, fix, new))

    def ok(self, id, msg, new=False):
        self.add("ok", id, msg, "", new)

    def no(self, id, msg, fix, new=False):
        self.add("fix", id, msg, fix, new)

    def warn(self, id, msg, fix, new=False):
        self.add("warn", id, msg, fix, new)

    def trusted_map(self) -> dict:
        if self._trust is None:
            doc = state.read_json(Path(self.home, ".claude.json"), None)
            projects = doc.get("projects") if isinstance(doc, dict) else None
            self._trust = projects if isinstance(projects, dict) else {}
        return self._trust

    def accepted(self, path: str) -> bool:
        rows = (self.trusted_map().get(k) for k in state.trust_keys(path))
        return any(isinstance(row, dict) and row.get("hasTrustDialogAccepted") is True for row in rows)

    def trusted(self, path: str) -> bool:
        """bash trusted: Claude Code trusts the path, or a linked worktree's main repo."""
        if self.accepted(path):
            return True
        r = self.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"])
        if r is None or r.returncode != 0:
            return False
        main = os.path.dirname(r.stdout.strip())
        return main != path and self.accepted(main)

    # -- the checks --

    @property
    def other(self) -> bool:
        """Is the crew on a runtime that loads nothing of Claude Code's (Codex, GitHub Copilot CLI)?"""
        return self.codex or self.copilot

    def add_rows(self, rows) -> None:
        """The rows of doctor_codex and doctor_copilot. They are not marked `new`: that mark sets a check aside when a Claude Code
        crew's output is compared with the old bash doctor's, and bash never ran a crew on Codex."""
        for level, cid, message, fix in rows:
            self.add(level, cid, message, fix)

    def check_basics(self) -> None:
        if self.codex:   # a crew on Codex is never asked for claude (TR-1593)
            rows, self.codex_version = doctor_codex.machine(self.env, self.platform)
            self.add_rows(rows)
            self.ok("crew_home", f"crew home: {self.paths.raw}")
            self.check_tares_version()
            self.check_tares_path()
            return
        if self.copilot:   # nor is a crew on GitHub Copilot CLI (TR-1883)
            rows, self.copilot_version, self.copilot_account = doctor_copilot.machine(self.env, self.platform)
            self.add_rows(rows)
            self.ok("crew_home", f"crew home: {self.paths.raw}")
            self.check_tares_version()
            self.check_tares_path()
            return
        try:
            self.claude_path = claude.claude_bin(self.env)
        except ClaudeNotFoundError as e:
            self.no("claude", e.message, "install Claude Code, or set CLAUDE_BIN to its path")
        else:
            r = None
            try:
                r = claude.run_claude(["--version"], self.claude_path, claude.VERSION_TIMEOUT)
            except (OSError, subprocess.SubprocessError, CrewError):
                pass
            first = (r.stdout.splitlines() or [""])[0] if r is not None else ""
            self.ok("claude", f"claude: {self.claude_path} ({first})")
        self.ok("crew_home", f"crew home: {self.paths.raw}")
        self.check_tares_version()
        self.check_tares_path()

    def check_tares_version(self) -> None:
        need = version.plugin_min_version(self.root)
        have = version.installed_version()
        if not need:
            self.ok("min_tares", f"tares version: {have or 'unknown'}, and the plugin names no minimum", True)
            return
        nk, hk = version.parse_version(need), version.parse_version(have)
        if nk is None or hk is None:
            self.warn("min_tares", f"tares version: could not compare the installed {have or 'unknown'} "
                      f"with the {need} the plugin needs", version.upgrade_advice("uv tool upgrade tares, or pip install -U tares"), True)
        elif hk < nk:
            self.no("min_tares", f"tares version: the installed tares {have} is older than the {need} the plugin needs",
                    version.upgrade_advice("uv tool upgrade tares, or pip install -U tares"), True)
        else:
            self.ok("min_tares", f"tares version: the installed tares {have} meets the {need} the plugin needs", True)

    def check_tares_path(self) -> None:
        """Hooks call `tares`: it must resolve on PATH. `tares hook` is newer; hooks keep to today's commands
        until a release has it (TR-1103), so a tares without it is a warning."""
        found = shutil.which("tares", path=self.env.get("PATH"))
        if not found:
            self.no("tares_path", "tares on PATH: no tares resolves on PATH, and the plugin's hooks call it",
                    version.upgrade_advice("uv tool install tares (or pip install tares), then open a new terminal",
                                           stop_crew=False), True)
            return
        r = self.run([found, "--version"], timeout=30)
        ver = (r.stdout.strip().splitlines() or [""])[0] if r is not None and r.returncode == 0 else ""
        shown = f"{found} ({ver})" if ver else found
        h = self.run([found, "hook", "--help"], timeout=30)
        if h is not None and h.returncode == 0:
            self.ok("tares_path", f"tares on PATH: {shown}, and it has tares hook", True)
        else:
            self.warn("tares_path", f"tares on PATH: {shown} has no tares hook, which the plugin's hooks will call",
                      version.upgrade_advice("uv tool upgrade tares, or pip install -U tares"), True)

    def check_tares(self, c: TaresClient) -> bool:
        src = self.env.get("TARES_FACTORY_SOURCE") or "environment"
        if not c.tares_on():
            self.no("tares", f"no Tares answers at {c.tares} (from the {src}): start one with `tares up`, connect to "
                    "your Tares Cloud workspace with `tares login`, or set TARESD_URL to where yours runs",
                    "tares up, or tares login, or set TARESD_URL")
            return False
        self.ok("tares", f"Tares answers at {c.tares} (from the {src})")
        try:
            c.tares_http("GET", "/api/crew/settings")
        except CrewError:
            if src == "saved login":
                self.no("tares_access", f"Tares at {c.tares} refuses the crew: run `tares login` again", "tares login")
            else:
                self.no("tares_access", f"Tares at {c.tares} refuses the crew: run `tares login` again, or set "
                        "TARES_AUTH_TOKEN to an admin key or the root token of your own Tares",
                        "tares login, or set TARES_AUTH_TOKEN")
        else:
            self.ok("tares_access", "Tares lets this crew in")
        self.check_keys(c)
        return True

    def saved_key(self, c: TaresClient) -> str:
        """The saved login's key when it is for this Tares (doctor_keys' `saved`)."""
        data = state.read_json(self.login_path(), None)
        if not isinstance(data, dict):
            return ""
        url = state.jq_raw(data.get("cell_url")) if data.get("cell_url") else ""
        if url.rstrip("/") != c.tares:
            return ""
        return state.jq_raw(data["key"]) if data.get("key") else ""

    def login_path(self) -> Path:
        return Path(self.env.get("TARES_HOME") or Path(self.home, ".tares"), "login.json")

    def check_keys(self, c: TaresClient) -> None:
        saved = self.saved_key(c)
        mine = self.env.get("TARES_AUTH_TOKEN") or ""
        src = self.env.get("TARES_FACTORY_KEY_SOURCE") or ""
        file = self.env.get("TARES_FACTORY_TOKEN_FILE") or str(self.paths.token_file)
        if mine:
            if src == "environment" and saved and mine != saved:
                self.no("terminal_key", f"TARES_AUTH_TOKEN in this terminal ({key_name(mine)}) overrides your saved "
                        f"login ({key_name(saved)}): unset TARES_AUTH_TOKEN, then run this again", "unset TARES_AUTH_TOKEN")
            else:
                self.ok("terminal_key", f"this terminal uses {key_name(mine)}, from the {src or 'environment'}")
        if not self.paths.home.is_dir():
            return
        theirs = c.crew_key()
        if not theirs:
            if not c.key_ok(""):
                self.no("crew_key", f"the stations have no key in {file}: run tares login (for a Tares of your own, "
                        f"run {ME} doctor with TARES_AUTH_TOKEN set)", "tares login")
        elif c.key_ok(theirs):
            self.ok("crew_key", f"stations use {key_name(theirs)} from {file}, and Tares accepts it")
            if saved and theirs != saved:
                self.warn("crew_key_saved", f"the stations' key is not your saved login's ({key_name(saved)})",
                          "tares login")
        else:
            self.no("crew_key", f"stations use {key_name(theirs)} from {file}, and Tares refuses it: run tares login",
                    "tares login")

    def check_key_files(self) -> None:
        """New: the crew's key file, and the login key, are readable by their owner alone (TR-949)."""
        file = self.env.get("TARES_FACTORY_TOKEN_FILE") or str(self.paths.token_file)
        if os.path.isfile(file):
            how = "an access list for you alone" if _windows() else "mode 0600"
            good, why = owner_only_state(file, self.run)
            if good:
                self.ok("crew_key_file", f"crew key file: {file} is readable by you only", new=True)
            elif good is False:
                self.no("crew_key_file", f"crew key file: {file} can be read by others ({why})",
                        f"tares login rewrites it with {how}", True)
            else:
                self.warn("crew_key_file", f"crew key file: could not tell who can read {file} ({why})",
                          f"check it has {how}", True)
        self.check_login_key()

    def check_login_key(self) -> None:
        path = self.login_path()
        data = state.read_json(path, None)
        if not isinstance(data, dict) or not data.get("cell_url"):
            if not self.env.get("TARES_AUTH_TOKEN"):
                self.ok("login_key", "login key: no saved login (a Tares without auth needs none)", new=True)
            return
        if data.get("key_store") == "keychain":
            from .. import login
            key, problem = login._kc_get(login._account(data))
            if key:
                self.ok("login_key", "login key: in the OS keychain", new=True)
                return
            why = {"off": "TARES_KEYRING is not on here, so tares cannot read it",
                   "unusable": "no keychain works here",
                   "error": "the keychain refused (locked, or access denied)"}.get(problem, "the keychain has no entry for it")
            self.no("login_key", f"login key: it is kept in the OS keychain, but {why}",
                    "tares login (or set TARES_KEYRING=on)" if problem == "off" else "tares login", True)
            return
        if not data.get("key"):
            self.warn("login_key", f"login key: {path} holds no key", "tares login", True)
            return
        good, why = owner_only_state(path, self.run)
        if good:
            self.ok("login_key", f"login key: in {path}, readable by you only", new=True)
        elif good is False:
            self.no("login_key", f"login key: {path} holds the key and others can read it ({why})",
                    "tares login (it rewrites the file for you alone)", True)
        else:
            self.warn("login_key", f"login key: could not tell who can read {path} ({why})", "check the file's permissions", True)

    def check_sessions(self) -> None:
        try:
            rows = claude.active_json(self.claude_path or None)
        except (SessionListUnreadableError, ClaudeNotFoundError):
            self.no("sessions", f"{claude.UNREAD}; the watch can't tell which stations run", "check claude agents --json")
            return
        self.sessions = rows
        if all(r.get("kind") == "interactive" or all(k in r for k in ("id", "name", "cwd", "state")) for r in rows):
            self.ok("sessions", f"Claude Code's session list reads ({len(rows)} active)")
        else:
            self.no("sessions", "claude agents --json lists sessions without a name, cwd or state; the watch can't "
                    "tell which stations run", "update Claude Code")

    def check_trust_and_plugin(self) -> None:
        raw = self.paths.raw
        if self.accepted(raw):
            self.ok("home_trusted", f"Claude Code trusts {raw}")
        else:
            self.no("home_trusted", f"Claude Code has not trusted the crew home {raw} (the crew's own folder, whichever "
                    f"folder you run from; its stations run there). {ME} crew up offers to open Claude Code there to "
                    f"trust it, or: mkdir -p {raw} && cd {raw} && claude, accept the trust prompt, /exit",
                    f"{ME} crew up, or: cd {raw} && claude, accept the trust prompt, /exit")
        mine = state.jq_get(state.read_json(Path(self.root, ".claude-plugin", "plugin.json"), None), ("version",))
        clash = installed_tares(self.home, mine)
        if clash:
            first = clash[0].split(" ", 1)[0]
            self.warn("plugin", clash_text(clash, self.root, mine), f"claude plugin uninstall {first}")
        else:
            self.ok("plugin", f"stations load the plugin at {self.root}")

    def check_mcp(self, c: TaresClient) -> None:
        if c.mcp_on():
            self.ok("mcp", f"MCP endpoint answers at {c.mcp_url()}")
        else:
            self.no("mcp", f"no MCP server answers at {c.mcp_url()}; start one with tares mcp --transport "
                    "streamable-http (or set TARES_FACTORY_MCP_URL)", "tares mcp --transport streamable-http")

    def check_crew(self, c: TaresClient) -> None:
        if not self.paths.crew_cfg.is_file():
            self.warn("crew", f"no crew yet in {self.paths.raw}: {ME} crew up creates it", f"{ME} crew up")
            return
        if self.codex:   # auto mode and its models are Claude Code's; a Codex crew is told what a Claude model does
            self.add_rows(doctor_codex.models(self.paths))
        if self.copilot:   # a model's name is handed to Copilot as written: one the account may not ask is said
            self.add_rows(doctor_copilot.models(self.paths, self.copilot_account))
        for r in () if self.other else ("orchestrator", "reviewer", "releaser", "builder"):
            m = state.ccfg("stations", r, "model", paths=self.paths)
            if "haiku" in m:
                self.no(f"model_{r}", f"station {r} uses {m}: auto mode doesn't run on Haiku, use sonnet or opus",
                        "set the model to sonnet or opus in crew.json")
        if not c.tares_on():
            return
        try:
            raw = c.settings_raw()
        except CrewError:
            raw = {}
        missing = settings_missing(raw, codex=self.other)
        settings = {}
        try:
            settings = c.crew_settings()
        except CrewError:
            pass
        if not missing and settings:
            shown = {k: v for k, v in settings.items() if k != "kit"}
            self.ok("settings", f"crew settings on Tares: {state.dumps_compact(shown)}")
        else:
            self.warn("settings", f"crew settings not answered yet ({' '.join(missing)}); {ME} crew up asks them",
                      f"{ME} crew up")
        self.check_kit(settings)
        if settings.get("idle_wake") is True:
            if watch_running(self.paths):
                self.ok("idle_wake", "idle_wake is on: the watch wakes stations when they have work and holds their ticks")
            else:
                self.warn("idle_wake", "idle_wake is on but the watch is not running: nothing wakes the stations and "
                          f"they hold no tick ({ME} crew watch)", f"{ME} crew watch")
        elif settings.get("idle_wake") is False:
            self.warn("idle_wake", "idle_wake is off: each station wakes on its own tick (reviewer every 15 minutes, "
                      "orchestrator 20, releaser 30) even with nothing to do, and every quiet tick re-reads the whole "
                      "conversation; turn it on so the watch wakes stations only for work",
                      "set_crew_settings(idle_wake=True), or PUT /api/crew/settings {\"idle_wake\": true}", new=True)
        if not missing and settings.get("releaser") is True and settings.get("release_profile") == "kind":
            for tool, msg, fix in (("docker", "docker not installed (release profile kind)", "install Docker"),
                                   ("kind", "kind not installed (release profile kind): brew install kind", "brew install kind"),
                                   ("kubectl", "kubectl not installed (release profile kind)", "install kubectl")):
                if shutil.which(tool, path=self.env.get("PATH")):
                    self.ok(tool, tool)
                else:
                    self.no(tool, msg, fix)
        if settings.get("claude_update") is False and not self.other:
            self.warn("claude_update", "crew setting claude_update is off: the watch does not move stations onto a new "
                      "Claude Code (one that restarts for another reason starts on it); "
                      f"{ME} crew update moves them", f"{ME} crew update")
        try:
            from . import docker_cleanup
            for cid, status, text, fix in docker_cleanup.preview(self.paths, self.env, raw):   # TR-700
                if status == "ok":
                    self.ok(cid, text)
                else:
                    self.warn(cid, text, fix)
        except Exception:
            pass
        if self.other:   # TR-1599, TR-1853: said, never silently off, and never held as met by the second look
            title = doctor_copilot.cp.TITLE if self.copilot else "Codex"
            why = codex_challenger.held(c, raw)
            if why == codex_challenger.TEAM:
                self.no("challenger", codex_challenger.refusal(f"{ME} crew up does not start this crew", title),
                        "use a crew on Claude Code, or turn the team's challenger off")
            elif why == codex_challenger.MINE:
                self.warn("challenger", f"{codex_challenger.warning(title)} (builders say so in their pull requests)",
                          f"{codex_challenger.OFF_HERE}, or keep it for a crew on Claude Code")
        if not missing and settings.get("challenger") is True and not self.other:   # a Codex crew's codex is checked first
            if shutil.which("codex", path=self.env.get("PATH")):
                self.ok("codex", "codex (challenger on)")
            else:
                self.no("codex", "challenger is on but the Codex CLI is not installed", "install the Codex CLI")
        self.check_projects(c)

    def check_kit(self, settings: dict) -> None:
        """doctor_kit: the freeze, and whether the checkout has a kit the crew is not following."""
        if not settings:
            return
        frozen = (settings.get("kit") or {}).get("frozen")
        if frozen is None:
            self.ok("kit", "the kit follows the plugin checkout (not frozen)")
            return
        text = frozen_text(frozen)
        copy = self.paths.frozen_kit
        if not copy.is_dir():
            self.no("kit", f"the kit is frozen {text}, but its copy {self.paths.shown('frozen-kit')} is missing, so new "
                    f"starts use the checkout: {ME} crew unfreeze, then {ME} crew freeze",
                    f"{ME} crew unfreeze, then {ME} crew freeze")
        elif kit_version(self.root) != state.jq_get(frozen, ("version",)):
            self.warn("kit", f"the kit is frozen {text}, and the checkout has a newer kit that no station moves onto: "
                      f"{ME} crew unfreeze lets them follow it", f"{ME} crew unfreeze")
        else:
            self.ok("kit", f"the kit is frozen {text}; the checkout has nothing newer")

    def check_github_console(self, c: TaresClient) -> None:
        """github_console, on a cell that gives GitHub tokens (TR-1718): whether the cell's token reaches every
        github.com repository of the crew's project folders. It sets github_console_ok, github_identity_ok and
        console_repos, which the gh, git identity and project checks read. No line and no token request on a
        cell without the capability, or when no project folder is on github.com."""
        if github_access.CAPABILITY not in c.capabilities():
            return
        try:
            rows = c.project_repo_rows()
        except CrewError:
            return
        repos: dict = {}       # lowercased owner/name -> owner/name, one token request each
        elsewhere: dict = {}   # existing folders with no github.com origin, in order, once each
        for _project, folder in rows:
            if not isinstance(folder, str) or not os.path.isdir(folder):
                continue   # check_projects reports a folder that is not there
            repo = github_access._station_repo([folder], self.env)   # the name a station's launch would ask for
            if repo:
                self.console_repos[folder] = repo
                repos.setdefault(repo.lower(), repo)
            else:
                elsewhere[folder] = True
        if not repos:
            return
        failed, fixes, nameless = [], {}, []
        for repo in repos.values():
            wrong, fix, named = console_repo(c, repo)
            if wrong:
                failed.append(f"{repo}: {wrong}")
                fixes[fix] = True
            elif not named:
                nameless.append(repo)
        if failed:
            self.no("github_console", f"GitHub through the console: {'; '.join(failed)}", "; ".join(fixes), True)
            return
        self.github_console_ok = True
        self.github_identity_ok = not nameless and not elsewhere
        reached = f"GitHub through the console: {len(repos)} repo{'' if len(repos) == 1 else 's'} reachable"
        if self.github_identity_ok:
            self.ok("github_console", reached, True)
            return
        notes, todo = [], []
        if nameless:
            notes.append(f"no name and email to commit as for {', '.join(nameless)} (stations there use this "
                         "machine's git identity)")
            todo.append("set user.name and user.email in git on this machine")
        if elsewhere:
            notes.append(f"no github.com origin in {', '.join(elsewhere)} (stations there use this machine's git "
                         "setup)")
            todo.append("add a github.com origin to those folders, or set up git for them on this machine")
        self.warn("github_console", f"{reached}; {'; '.join(notes)}", "; ".join(todo), True)

    def has_login(self, gh: str) -> bool | None:
        """github_access.has_login, asked once a run: gh's exit code is read, never what it prints."""
        if gh not in self._gh_login:
            self._gh_login[gh] = github_access.has_login(gh, os.environ)
        return self._gh_login[gh]

    def check_projects(self, c: TaresClient) -> None:
        try:
            rows = c.project_repo_rows()
        except CrewError:
            return
        for (p, repo), rid in zip(rows, repo_ids(rows)):
            if not os.path.isdir(repo):
                self.no(f"project_{p}_{rid}", f"project {p}: {repo} does not exist on this machine", "fix the repo path on Tares")
                continue
            if self.other:
                pass   # a Codex station marks its folder not trusted itself; Claude Code's trust is not asked
            elif self.trusted(repo):
                self.ok(f"project_{p}_{rid}_trust", f"project {p}: {repo} trusted")
            else:
                self.no(f"project_{p}_{rid}_trust", f"project {p}: Claude Code has not trusted {repo} (its git root must be "
                        "trusted itself); run `claude` there once", f"cd {repo} && claude, accept the trust prompt")
            gh = shutil.which("gh", path=self.env.get("PATH"))
            if not gh:
                continue
            r = self.run([gh, "repo", "view", "--json", "nameWithOwner,viewerPermission", "-q",
                          '.nameWithOwner + " " + .viewerPermission'], cwd=repo)
            line = r.stdout.rstrip("\n") if r is not None and r.returncode == 0 else ""
            name, _, perm = line.rpartition(" ")
            if not _:
                name, perm = line, line
            if perm in ("ADMIN", "MAINTAIN", "WRITE"):
                self.ok(f"project_{p}_{rid}_github", f"project {p}: {repo} is {name} on GitHub ({perm})")
            elif perm == "":
                reached = self.console_repos.get(repo) if self.github_console_ok else None
                if reached and self.has_login(gh) is False:
                    self.ok(f"project_{p}_{rid}_github",
                            f"project {p}: {repo} is {reached} on GitHub (through the console)")
                    continue
                fix = (f"give gh's own login access to {reached}, or take that login away: {drop_login_fix(os.environ)}"
                       if reached else "gh auth login, and add a GitHub remote")
                self.no(f"project_{p}_{rid}_github", f"project {p}: gh can't read the GitHub repo of {repo} (no GitHub remote, "
                        "or no access); builders open PRs there", fix)
            else:
                self.no(f"project_{p}_{rid}_github", f"project {p}: gh has {perm} on {name}; builders need write access to "
                        "push branches and open PRs", "ask for write access to the repo")

    def check_allow(self) -> None:
        """One line per role: the MCP servers and plugins its stations keep, a warning for a name Claude Code lacks."""
        if not self.paths.crew_cfg.is_file():
            return
        from . import allow
        for r in allow.ALLOW_ROLES:
            text = allow.line(self.paths, r)
            missing = allow.unknown_names(self.paths, r, self.home)
            if missing:
                names = ", ".join(f"{n}" for v in missing.values() for n in v)
                self.warn(f"allow_{r}", f"{text}; Claude Code has no {names}", f"{ME} allow {r} mcp|plugins <names>", True)
            else:
                self.ok(f"allow_{r}", text, True)

    def check_cmux(self) -> None:
        found = doctor_lsp.cmux_check(self.env)
        if found:
            self.add(found[0], "cmux", found[1])

    def check_lsp(self, c: TaresClient) -> None:
        try:
            rows = c.project_repo_rows()
        except CrewError:
            return
        if not rows:
            return
        plugins = doctor_lsp.read_plugins(self.claude_path)
        for row, rid in zip(rows, repo_ids(rows)):
            for level, project, lang, msg, cmds in doctor_lsp.doctor_rows([row], plugins, self.env):
                self.add(level, f"lsp_{project}_{rid}_{lang.lower()}", msg, " && ".join(cmds))

    def check_git(self) -> None:
        r = self.run(["git", "--version"], timeout=30)
        if r is None or r.returncode != 0:
            self.no("git", "git: not installed, and the crew's worktrees need it",
                    "winget install Git.Git" if _windows() else "brew install git", True)
        else:
            self.ok("git", f"git: {(r.stdout.strip().splitlines() or [''])[0]}", True)
            self.check_git_identity()
        if _windows():
            found = self.env.get("CLAUDE_CODE_GIT_BASH_PATH") or shutil.which("bash", path=self.env.get("PATH")) or ""
            for d in (self.env.get("ProgramFiles"), self.env.get("ProgramFiles(x86)"), r"C:\Program Files"):
                if not found and d and os.path.isfile(os.path.join(d, "Git", "bin", "bash.exe")):
                    found = os.path.join(d, "Git", "bin", "bash.exe")
            if found and os.path.isfile(found):
                shown = slashes(found)
                self.ok("git_windows", f"Git for Windows: {shown}", True)
            else:
                self.no("git_windows", "Git for Windows: not found, and Claude Code on Windows runs its shell commands "
                        "through Git Bash", "winget install Git.Git", True)

    def check_git_identity(self) -> None:
        """git's global user.name and user.email. Without them a builder's first commit in a repo that sets
        none of its own stops with "Author identity unknown", and crew up names the person "the user". A
        fresh Windows machine often has neither. A warn, not a FIX: each repo can set its own. No line when
        git cannot be asked. Neither is needed where stations get their identity from the cell
        (github_identity_ok)."""
        missing = []
        for key in ("user.name", "user.email"):
            r = self.run(["git", "config", "--global", "--get", key], timeout=30)
            if r is None:
                return
            if r.returncode != 0 or not r.stdout.strip():
                missing.append(key)
        if missing and self.github_identity_ok:
            self.ok("git_identity", "git identity: stations commit as the console's GitHub identity", True)
        elif missing:
            self.warn("git_identity", f"git identity: no {' or '.join(missing)} in git's global config, so a builder's "
                      "commit in a repo that sets none fails with \"Author identity unknown\"",
                      "; ".join(f'git config --global {k} "<your {k.split(".")[1]}>"' for k in missing), True)
        else:
            self.ok("git_identity", "git identity: user.name and user.email are set in git's global config", True)

    def check_gh(self) -> None:
        gh = shutil.which("gh", path=self.env.get("PATH"))
        if gh:
            r = self.run([gh, "auth", "status"])
            if r is not None and r.returncode == 0:
                self.ok("gh", "gh signed in")
            elif self.github_console_ok:
                self.check_gh_beside_console(gh)
            else:
                self.no("gh", "gh not signed in: gh auth login", "gh auth login")
        else:
            self.no("gh", "gh not installed (needed for PRs and reviews): brew install gh", "brew install gh")

    def check_gh_beside_console(self, gh: str) -> None:
        """A gh whose `auth status` fails, where the cell's token works. A station's gh gets that token only when
        gh has no github.com login at all; one with a login of its own keeps it, so that login has to work."""
        if self.has_login(gh) is False:
            self.ok("gh", "gh: stations use the console's GitHub token, no sign in needed")
            return
        r = self.run([gh, "auth", "status", "--hostname", github_access.HOST])
        if r is not None and r.returncode == 0:
            self.ok("gh", "gh signed in to github.com")
        else:
            self.no("gh", "gh auth status fails for github.com, and stations use gh's own login when it has one",
                    drop_login_fix(os.environ))

    def check_stations(self) -> None:
        if not self.paths.stations.is_file():
            return
        try:
            stations = state.stations_load(self.paths)
        except CrewError:
            return
        active = [(s, row) for s, row in stations.items() if isinstance(row, dict) and row.get("status") == "active"]
        if self.codex:
            for s, row in active:
                if not (self.paths.home / "stations" / f"{s}.done").is_file():
                    self.add_rows(doctor_codex.station(self.paths, s, row, self.env, self.codex_version))
            return
        if self.copilot:
            for s, row in active:
                if not (self.paths.home / "stations" / f"{s}.done").is_file():
                    self.add_rows(doctor_copilot.station(self.paths, s, row, self.env, self.copilot_version))
            return
        if self.sessions is not None:
            target = claude.claude_version(self.claude_path or None)
            for s, _row in active:
                if (self.paths.home / "stations" / f"{s}.done").is_file():
                    continue
                v = claude.running_version(state.stations_get(s, "id", paths=self.paths), self.sessions,
                                           self.claude_path or None)
                older = claude.older_than(v, target)
                if older and state.stations_get(s, "cc_failed", paths=self.paths) == target:
                    when = cc_retry_in(state.stations_get(s, "cc_retry_at", paths=self.paths))
                    self.warn(f"cc_{s}", f"{s} runs Claude Code {v}, older than the {target} installed, and keeps coming "
                              f"back on an old spare; the watch retries in {when}, or {ME} crew update now",
                              f"{ME} crew update now")
                elif older:
                    self.warn(f"cc_{s}", f"{s} runs Claude Code {v}, older than the {target} installed; {ME} crew update "
                              "moves it when it's idle", f"{ME} crew update")
                elif v:
                    self.ok(f"cc_{s}", f"{s} runs Claude Code {v}")
                else:
                    self.warn(f"cc_{s}", f"could not tell which Claude Code {s} runs", "claude agents --json")
        for _s, row in active:
            job = row.get("id")
            if not job:
                continue
            try:
                flags = claude.job_state(str(job)).get("respawnFlags") or []
            except JobStateUnreadableError:
                continue
            if isinstance(flags, list) and any(isinstance(f, str) and TEMP_FLAGS.search(f) for f in flags):
                self.no(f"job_{job}", f"station job {job} has temp paths in its saved launch flags; it will fail to "
                        f"respawn. {ME} crew down + {ME} crew up", f"{ME} crew down, then {ME} crew up")

    def check_strays(self) -> None:
        """Claude processes the crew does not own, the background service's session (Windows), and orphaned crew
        processes (TR-1332). Reported only: nothing is stopped."""
        from . import strays
        try:
            found = strays.scan(self.paths, self.env)
        except Exception:   # a process that cannot be read must not end the doctor
            return
        cl = found["claude"]
        if self.other:
            pass   # a crew on Codex owns no Claude process and needs no background service of Claude Code's
        else:
            if cl:
                self.warn("claude_processes", f"Claude processes the crew does not own ({len(cl)}): {strays.listing(cl)}",
                          strays.CLAUDE_FIX, True)
            else:
                self.ok("claude_processes", "Claude processes: none the crew does not own", True)
            if found["service"]:
                self.no("claude_service", "Claude's background service runs in the wrong session", found["service"], True)
            else:
                self.ok("claude_service", "Claude's background service: runs where the crew does", True)
        orph = found["orphan"]
        if orph:
            self.warn("orphan_processes", f"orphaned crew processes older than an hour ({len(orph)}): "
                      f"{strays.listing(orph)}", strays.ORPHAN_FIX, True)
        else:
            self.ok("orphan_processes", "orphaned crew processes: none older than an hour", True)

    # -- the whole run --

    def collect(self) -> list:
        # bash runs this before a local-only command such as doctor: the template's defaults under crew.json,
        # then the person's key copied for the stations (and its warning, on stderr, when Tares refuses it)
        state.merge_crew_defaults(self.paths)
        with TaresClient(self.paths, self.env, say=lambda _m: None) as c:
            self.client = c
            # A crew on Codex (its recorded stations say so; for a crew that has started none, the cell's
            # runtime slot does) gets the checks of doctor_codex and none of Claude Code's.
            planned = proc.planned_runtime(c, self.paths)
            self.codex = planned == proc.CODEX
            self.copilot = planned == proc.COPILOT   # doctor_copilot's, the same way (TR-1883)
            self.check_basics()
            c.tares_on()
            quiet, c.say = c.say, client_say
            try:
                c.keep_token()
            finally:
                c.say = quiet
            on = self.check_tares(c)
            self.check_key_files()
            if self.codex:   # no session list of Claude Code's, no trust of its, no plugin loaded by it
                self.add_rows(doctor_codex.kit(self.root, self.env))
            elif self.copilot:
                self.add_rows(doctor_copilot.kit(self.root, self.env))
            else:
                self.check_sessions()
                self.check_trust_and_plugin()
            self.check_mcp(c)
            if on:
                self.check_github_console(c)   # before check_crew: the project checks read its result
            self.check_crew(c) if on else self.check_crew_offline()
            if not self.other:   # the MCP servers and plugins a role keeps, cmux and the language servers are Claude Code's
                self.check_allow()
                self.check_cmux()
                if on:
                    self.check_lsp(c)
        self.check_git()
        self.check_gh()
        self.check_stations()
        self.check_strays()
        return self.checks

    def check_crew_offline(self) -> None:
        """Tares does not answer: bash still reads crew.json (models, or no crew yet)."""
        if not self.paths.crew_cfg.is_file():
            self.warn("crew", f"no crew yet in {self.paths.raw}: {ME} crew up creates it", f"{ME} crew up")
            return
        if self.codex:
            self.add_rows(doctor_codex.models(self.paths))
            return
        if self.copilot:
            self.add_rows(doctor_copilot.models(self.paths, self.copilot_account))
            return
        for r in ("orchestrator", "reviewer", "releaser", "builder"):
            m = state.ccfg("stations", r, "model", paths=self.paths)
            if "haiku" in m:
                self.no(f"model_{r}", f"station {r} uses {m}: auto mode doesn't run on Haiku, use sonnet or opus",
                        "set the model to sonnet or opus in crew.json")


def cmd_doctor(argv: list, env: dict) -> int:
    """`doctor [--json]`. argv starts with the word doctor."""
    args = argv[1:]
    if any(a != "--json" for a in args):
        if contract.wants_json(args):
            contract.fail("usage", USAGE, contract.EXIT_USAGE)
        print(USAGE, file=sys.stderr)
        return 2
    try:
        checks = Doctor(env).collect()
    except CrewError as e:
        if not contract.refuse(e, args):
            print(e.line, file=sys.stderr)
        return 1
    bad = any(not c.ok for c in checks)
    if args:
        contract.emit({"ok": not bad, "checks": [c.as_json() for c in checks]}, "doctor")
        return 1 if bad else 0
    print(f"{ME} doctor")
    for c in checks:
        print(c.line())
    print("fix the items marked FIX" if bad else "all good")
    return 1 if bad else 0
