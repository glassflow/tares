"""The questions `tares factory crew up` asks the first time, in a box like Claude Code's: tabs across
the top, one question at a time, ↑/↓ through the options, ←/→ between questions, a last tab that
shows every answer before anything is saved. Then the trust of the crew's own folder, in the same
box. Only in a real terminal; scripts and `--yes` get the plain prompts of the factory CLI.

`Form` is the state of the box and draws itself as lines, so it is tested without a terminal;
`run_form` puts it on the screen and feeds it keys."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .crew.client import _detail, looser_than_team, team_settings
from .crew.state import trust_keys
from .words import team_choices

if os.name == "nt":
    import msvcrt
else:
    import select

PROD_PATTERN = "(^|[-_.])(prod|production)([-_.]|$)"


@dataclass
class Option:
    value: str
    label: str
    hint: str = ""
    text: bool = False        # choosing it opens a line to type in (a grant in the person's words)


@dataclass
class Question:
    key: str
    tab: str
    ask: str
    options: list[Option]
    default: int = 0          # the recommended option, preselected
    note: str = ""            # a line of why, under the question


def crew_questions(missing: list[str]) -> list[Question]:
    """The questions for the settings the crew does not have yet, in the order the box shows them."""
    qs = {
        "autonomy": Question("autonomy", "Merging", "Who approves merging pull requests?", [
            Option("L4-ship", "The crew, once its reviewer approves and tests pass",
                   "Tares merges on its own; you answer only what the crew can't decide."),
            Option("L3-review", "You, each one",
                   "Every merge waits for your yes on the desk."),
        ]),
        "releaser": Question("releaser", "Releasing", "Should the crew release and deploy finished work?", [
            Option("no", "No, it stops when work is merged to main",
                   "You release yourself, the way you do today."),
            Option("yes", "Yes, a releaser tags and deploys each finished milestone",
                   "Production always waits for you."),
        ]),
        "challenger": Question("challenger", "Codex check",
                               "Should a second AI (Codex) check every commit before review?", [
            Option("no", "No", "The crew's reviewer checks every pull request either way."),
            Option("yes", "Yes", "Needs the Codex CLI installed and signed in."),
        ]),
        "builders_max": Question("builders_max", "Builders",
                                 "How many builders may work at the same time, across all projects?", [
            Option("2", "2", "Each builder is a Claude Code session working on one repo."),
            Option("1", "1", "One thing at a time."),
            Option("3", "3", ""),
            Option("4", "4", "Uses the most of your plan's limits."),
        ]),
    }
    out = [qs[k] for k in ("autonomy", "releaser", "challenger", "builders_max") if k in missing]
    if "release_profile" in missing:   # a releaser already chosen, its shipping not yet
        out.append(SHIPPING)
    out.append(Question("grant", "Grants", "Anything you always allow the crew, in your own words?", [
        Option("", "Nothing more", "Your answers above already cover routine work."),
        Option("", "Add one in my own words",
               "For example: builders may bump patch versions of dependencies.", text=True),
    ]))
    return out


SHIPPING = Question("release_profile", "Shipping", "How does the releaser ship?", [
    Option("kind", "To a local kind cluster first", "Rehearses every release on your machine."),
    Option("github-release", "Tags and GitHub releases only", ""),
    Option("custom", "Each project's own steps", "From the project's AGENTS.md."),
])

# key codes the box understands
UP, DOWN, LEFT, RIGHT, ENTER, ESC, BACKSPACE, TAB = ("up", "down", "left", "right", "enter",
                                                     "esc", "backspace", "tab")


@dataclass
class Form:
    questions: list[Question]
    done_label: str = "Save and start the crew"
    single: bool = False                          # one question: answering it finishes the box
    at: int = 0                                   # the tab shown; len(questions) is the review tab
    cursor: dict = field(default_factory=dict)    # question key → highlighted option
    answers: dict = field(default_factory=dict)   # question key → index chosen
    typing: str | None = None                     # the line being typed for a text option
    texts: dict = field(default_factory=dict)     # question key → words typed
    result: str | None = None                     # "save" or "cancel" once finished
    ask_shipping: bool = True                     # False when Tares already says how a releaser ships

    def __post_init__(self):
        for q in self.questions:
            self.cursor.setdefault(q.key, q.default)

    # ── state ────────────────────────────────────────────────────────────────
    @property
    def on_review(self) -> bool:
        return self.at >= len(self.questions)

    def value(self, key: str) -> str | None:
        q = next(x for x in self.questions if x.key == key)
        i = self.answers.get(key, q.default)
        o = q.options[i]
        return self.texts.get(key, "") if o.text else o.value

    def values(self) -> dict:
        return {q.key: self.value(q.key) for q in self.questions}

    def _add_shipping(self):
        """A releaser asked for brings the question of how it ships, right after it."""
        has = any(q.key == "release_profile" for q in self.questions)
        want = self.value("releaser") == "yes" if any(q.key == "releaser" for q in self.questions) else False
        if want and not has and self.ask_shipping:
            i = next(n for n, q in enumerate(self.questions) if q.key == "releaser")
            self.questions.insert(i + 1, SHIPPING)
            self.cursor.setdefault(SHIPPING.key, SHIPPING.default)
        elif not want and has:
            self.questions = [q for q in self.questions if q.key != "release_profile"]
            self.answers.pop("release_profile", None)

    def key(self, k: str) -> None:
        """One key press."""
        if self.result:
            return
        if self.typing is not None:
            q = self.questions[self.at]
            if k == ENTER:
                words = " ".join(self.typing.split())
                self.typing = None
                if words:
                    self.texts[q.key] = words
                    self.answers[q.key] = self.cursor[q.key]
                    self._next()
                else:   # nothing typed: back to the list, nothing chosen
                    self.cursor[q.key] = q.default
            elif k == ESC:
                self.typing = None
            elif k == BACKSPACE:
                self.typing = self.typing[:-1]
            elif len(k) == 1 and k.isprintable():
                self.typing = (self.typing + k)[:300]
            return
        if k == ESC:
            self.result = "cancel"
            return
        if k in (LEFT,):
            self.at = max(0, self.at - 1)
            return
        if k in (RIGHT, TAB):
            self.at = min(len(self.questions), self.at + 1)
            return
        if self.on_review:
            c = self.cursor.get("__done", 0)
            if k in (UP, DOWN):
                self.cursor["__done"] = 1 - c
            elif k in ("1", "2"):
                self.cursor["__done"] = int(k) - 1
            elif k == ENTER:
                if c == 0:
                    self.result = "save"
                else:
                    self.result = "cancel"
            return
        q = self.questions[self.at]
        c = self.cursor[q.key]
        if k == UP:
            self.cursor[q.key] = (c - 1) % len(q.options)
        elif k == DOWN:
            self.cursor[q.key] = (c + 1) % len(q.options)
        elif k.isdigit() and 1 <= int(k) <= len(q.options):
            self.cursor[q.key] = int(k) - 1
            self.key(ENTER)
        elif k == ENTER:
            o = q.options[self.cursor[q.key]]
            if o.text:
                self.typing = self.texts.get(q.key, "")
                return
            self.answers[q.key] = self.cursor[q.key]
            self.texts.pop(q.key, None)
            if q.key == "releaser":
                self._add_shipping()
            self._next()

    def _next(self) -> None:
        if self.single:
            self.result = "save"
        else:
            self.at = min(len(self.questions), self.at + 1)

    def shown(self, q: Question) -> str:
        """The answer to one question, as the review and the summary say it."""
        o = q.options[self.answers.get(q.key, q.default)]
        if o.text:
            return f'"{self.texts[q.key]}"' if q.key in self.texts else "Nothing more"
        return o.label

    # ── drawing ──────────────────────────────────────────────────────────────
    def lines(self, width: int = 80, color: bool = True) -> list[str]:
        B, D, C, R, INV = (("\x1b[1m", "\x1b[2m", "\x1b[36m", "\x1b[0m", "\x1b[7m") if color
                           else ("", "", "", "", ""))
        width = max(40, min(width, 100))
        tabs = []
        for i, q in enumerate(self.questions):
            mark = "✔" if q.key in self.answers else "☐"
            t = f" {mark} {q.tab} "
            tabs.append(f"{INV}{t}{R}" if i == self.at else t)
        done = " ✔ Done " if self.on_review else " Done "
        if not self.single:
            tabs.append(f"{INV}{done}{R}" if self.on_review else done)
        out = ([" ←" + "".join(tabs) + "→", ""] if not self.single else [])
        if self.on_review:
            out.append(f" {B}Your answers{R}")
            out.append("")
            for q in self.questions:
                out.append(f"   {q.tab:<12} {self.shown(q)}")
            out.append("")
            c = self.cursor.get("__done", 0)
            for i, label in enumerate((self.done_label, "Cancel")):
                pointer = f"{C}❯{R}" if i == c else " "
                out.append(f" {pointer} {i + 1}. {(C + label + R) if i == c else label}")
            out += ["", f" {D}Enter to choose · ←/→ to change an answer · Esc to cancel{R}"]
            return out
        q = self.questions[self.at]
        out += [f" {B}{line}{R}" for line in textwrap.wrap(q.ask, width - 2)]
        out += [f" {D}{line}{R}" for line in textwrap.wrap(q.note, width - 2)] if q.note else []
        out.append("")
        for i, o in enumerate(q.options):
            sel = i == self.cursor[q.key]
            pointer = f"{C}❯{R}" if sel else " "
            label = o.label + ("   (recommended)" if i == q.default and not o.text else "")
            out.append(f" {pointer} {i + 1}. {(C + label + R) if sel else label}")
            for h in textwrap.wrap(o.hint, width - 7) if o.hint else []:
                out.append(f"      {D}{h}{R}")
        if self.typing is not None:
            out += ["", f"   > {self.typing}{C}▏{R}", f" {D}Enter to keep it · Esc to go back{R}"]
        else:
            moves = "" if self.single else " · ←/→ between questions"
            out += ["", f" {D}Enter to select · ↑/↓ to move{moves} · Esc to cancel{R}"]
        return out


def read_key(fd: int) -> str:
    """One key press from a terminal in cbreak mode."""
    b = os.read(fd, 1)
    if b == b"\x1b":
        r, _, _ = select.select([fd], [], [], 0.05)
        if not r:
            return ESC
        seq = os.read(fd, 2)
        return {b"[A": UP, b"[B": DOWN, b"[C": RIGHT, b"[D": LEFT}.get(seq, "")
    if b in (b"\r", b"\n"):
        return ENTER
    if b in (b"\x7f", b"\x08"):
        return BACKSPACE
    if b == b"\t":
        return TAB
    if b == b"\x03":
        raise KeyboardInterrupt
    if b and b[0] >= 0xC0:          # the rest of a UTF-8 character
        b += os.read(fd, 1 if b[0] < 0xE0 else 2 if b[0] < 0xF0 else 3)
    return b.decode("utf-8", "replace")


# The Windows console sends an arrow key as a prefix character then a letter.
_WIN_ARROWS = {"H": UP, "P": DOWN, "M": RIGHT, "K": LEFT}


def read_key_windows() -> str:
    """One key press from the Windows console (msvcrt reads it without echo or line buffering)."""
    c = msvcrt.getwch()
    # A special key is a prefix then a code, and the code is already waiting. A typed a-grave is also U+00E0 but
    # nothing follows it, so it is only a prefix when another key is waiting.
    if c == "\x00" or (c == "\xe0" and msvcrt.kbhit()):
        return _WIN_ARROWS.get(msvcrt.getwch(), "")
    if c == "\x1b":
        return ESC
    if c in ("\r", "\n"):
        return ENTER
    if c in ("\x7f", "\x08"):
        return BACKSPACE
    if c == "\t":
        return TAB
    if c == "\x03":
        raise KeyboardInterrupt
    return c


def _windows_vt_on() -> None:
    """Have the Windows console honour the escape codes the box draws with (cursor moves, colour)."""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)                     # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except (AttributeError, OSError):
        pass


def run_form(form: Form) -> Form:
    """Shows the box until the person saves or cancels; redraws it in place."""
    windows = os.name == "nt"
    if windows:
        _windows_vt_on()
        fd, old = -1, None
    else:
        import termios   # here, not at the top: Windows has no termios, and the daemon imports this module (TR-862)
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
    color = not os.environ.get("NO_COLOR")
    drawn = 0
    out = sys.stdout
    try:
        if not windows:
            tty.setcbreak(fd)
        out.write("\x1b[?25l")
        while not form.result:
            width = shutil.get_terminal_size((80, 24)).columns
            lines = form.lines(width, color)
            if drawn:
                out.write(f"\x1b[{drawn}F\x1b[J")
            out.write("\n".join(lines) + "\n")
            out.flush()
            drawn = len(lines)
            form.key(read_key_windows() if windows else read_key(fd))
    except KeyboardInterrupt:
        form.result = "cancel"
    finally:
        if not windows:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        if drawn:
            out.write(f"\x1b[{drawn}F\x1b[J")
        out.write("\x1b[?25h")
        out.flush()
    return form


# ── talking to Tares and to Claude Code ────────────────────────────────────

def _req(url: str, token: str, method: str = "GET", body: dict | None = None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read() or b"{}")


def missing_settings(s: dict, codex: bool = False) -> list[str]:
    """The settings the person has to choose (the release ones only with a releaser). A crew on Codex (`codex`)
    is not asked for the challenger, which no Codex station runs (TR-1853)."""
    out = [k for k in ("autonomy", "releaser", "challenger", "builders_max")
           if s.get(k) is None and not (k == "challenger" and codex)]
    if s.get("autonomy") not in (None, "L3-review", "L4-ship") and "autonomy" not in out:
        out.insert(0, "autonomy")   # a level the crew no longer has
    if s.get("releaser") and s.get("release_profile") is None:
        out.append("release_profile")
    return out


def crew_runtime(tares: str, token: str, home: Path) -> str:
    """The runtime the crew of `home` runs on, or will, as `crew up` decides it (proc.planned_runtime): the one
    its recorded stations were started on, else the cell's runtime slot. "" when neither says."""
    from .crew.launch import crew_runtime as recorded   # here: the crew's launch code is heavier than the box
    from .crew.paths import CrewPaths
    have = recorded(CrewPaths.at(home))
    if have:
        return have
    try:
        doc = _req(f"{tares}/api/factory/integrations/effective", token)
    except (urllib.error.URLError, OSError, ValueError):
        return ""
    for row in (doc.get("slots") if isinstance(doc, dict) else None) or []:
        if isinstance(row, dict) and row.get("slot") == "runtime":
            return str(row.get("integration") or "")
    return ""


def _team_line(tares: str, token: str, settings: dict) -> str:
    """"Using your team's choices: ..." (`tares.words.team_choices`), "" when Tares does not say."""
    if settings.get("autonomy") is None and settings.get("builders_max") is None:
        return ""   # nothing to say whoever set it, so Tares is not asked
    try:
        home = _req(f"{tares}/api/home", token)
    except (urllib.error.URLError, OSError, ValueError):
        return ""
    return team_choices(team_settings(home), settings)


def home_trusted(home: Path) -> bool:
    try:
        cfg = json.loads((Path.home() / ".claude.json").read_text())
    except (OSError, ValueError):
        return False
    projects = cfg.get("projects") or {}
    paths = {k for p in (str(home), str(home.resolve())) for k in trust_keys(p)}
    return any((projects.get(p) or {}).get("hasTrustDialogAccepted") is True for p in paths)


def short(p: Path) -> str:
    """A path the way a person reads it: the home folder as ~."""
    s, h = str(p), str(Path.home())
    return "~" + s[len(h):] if s == h or s.startswith(h + os.sep) else s


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def ask_trust(home: Path, claude: str) -> bool:
    """The crew's own folder must be trusted by Claude Code: offer to open Claude Code there."""
    if home_trusted(home):
        return True
    form = Form(single=True, questions=[Question("trust", "Crew folder",
                          f"Open Claude Code in {short(home)} to trust it?", note=(
                              "The crew works from this folder of its own, whichever folder you run "
                              "this from, and Claude Code runs sessions only in folders you trust."),
                          options=[
                              Option("yes", "Yes, open it",
                                     'Pick "Yes, I trust this folder", then type /exit.'),
                              Option("no", "Not now", "The crew can't start until it is trusted."),
                          ])])
    run_form(form)
    if form.result != "save" or form.value("trust") != "yes":
        say(f"Not starting the crew: Claude Code doesn't trust {short(home)} yet.")
        return False
    home.mkdir(parents=True, exist_ok=True)
    subprocess.run([claude], cwd=str(home))
    if not home_trusted(home):
        say(f"Claude Code still doesn't trust {short(home)}. Run `claude` there, pick "
            '"Yes, I trust this folder", then try again.')
        return False
    say(f" ✓ Claude Code trusts {short(home)}")
    return True


def copilot_unready(env=None, platform: str | None = None) -> bool:
    """Can no crew on GitHub Copilot CLI start on this machine (the preview is off, or it is Windows)? What
    `crew up` asks before it asks or writes anything (tares.crew.copilot.ready)."""
    from .crew import copilot
    from .crew.errors import CrewError
    try:
        copilot.ready(env, platform)
    except CrewError:
        return True
    return False


def copilot_refused(env=None, platform: str | None = None, again: bool = False) -> bool:
    """Would `crew up` refuse a crew on GitHub Copilot CLI on this machine before it writes anything: no SDK, no
    `copilot` a station starts on, or a Copilot that finds no sign-in when it is started as a station's is
    (tares.crew.copilot.preflight, TR-1883)? Asked before the box is shown, so nothing is asked for a crew that
    does not start, and again (`again`) when the box is answered, before its answers are saved, so nothing is
    saved for one; crew up is answered as the last of these was (copilot.preflight), and says why."""
    from .crew import copilot
    from .crew.errors import CrewError
    try:
        copilot.preflight(env, platform, again=again)
    except CrewError:
        return True
    return False


def setup(tares: str, token: str, home: Path, claude: str, env=None, platform: str | None = None) -> bool:
    """Before `crew up`: trust the crew's folder and ask the settings it lacks. False when the person
    cancelled; True to go on (also when Tares can't be reached: the factory CLI then says so). `env` is the
    environment crew up runs in (this process's when None); `platform` is for tests ("win32")."""
    try:
        settings = _req(f"{tares}/api/crew/settings", token)
    except (urllib.error.URLError, OSError, ValueError):
        return True
    # A crew on Codex loads nothing of Claude Code's, so Claude Code is not asked to trust its folder, and it is
    # not asked for the challenger, which no Codex station runs (TR-1853). When its team requires one, crew up
    # refuses the crew before it asks anything and says why: nothing is asked here either. A crew on GitHub
    # Copilot CLI is the same in both (TR-1881).
    runtime = crew_runtime(tares, token, home)
    codex = runtime in ("codex", "github_copilot")
    if codex and "challenger" in (settings.get("team_requires") or []):
        return True
    # A crew on GitHub Copilot CLI that this machine cannot start (the preview is off, or it is Windows) is
    # refused by crew up before it asks or writes anything, and crew up says why: nothing is asked or saved
    # here either (TR-1881).
    if runtime == "github_copilot" and copilot_unready(env, platform):
        return True
    if not codex and not ask_trust(home, claude):
        return False
    missing = missing_settings(settings, codex=codex)
    if not missing:
        return True
    # The rest of what crew up asks of a Copilot crew before it writes anything (the SDK, the `copilot`, a
    # sign-in): asked here only when the box would open, since Copilot is started for it. Refused: crew up
    # says why, and no box is shown for a crew that does not start (TR-1883). It is asked again below, when the
    # box is answered and before anything is saved.
    if runtime == "github_copilot" and copilot_refused(env, platform):
        return True
    print("\n Setting up your crew. Asked once, saved on Tares.\n")
    line = _team_line(tares, token, settings)
    if line:
        print(f" {line}\n")
    form = run_form(Form(crew_questions(missing), ask_shipping=settings.get("release_profile") is None))
    cancelled = "Cancelled: nothing was saved and the crew did not start."
    if form.result != "save":
        say(cancelled)
        return False
    v = form.values()
    body: dict = {}
    if "autonomy" in v:
        body["autonomy"] = v["autonomy"]
    if "releaser" in v:
        body["releaser"] = v["releaser"] == "yes"
    if "challenger" in v:
        body["challenger"] = v["challenger"] == "yes"
    if "builders_max" in v:
        body["builders_max"] = int(v["builders_max"])
    if v.get("release_profile"):
        body["release_profile"] = v["release_profile"]
        if settings.get("prod_pattern") is None:   # one already set (a team's) is not copied
            body["prod_pattern"] = PROD_PATTERN
    try:
        while True:
            # A person may be at the box for minutes. What decides the start is asked now, with the answers
            # in hand and nothing saved yet: a sign-in that went meanwhile (or a `copilot` that did) refuses the
            # start, crew up says why, and no answer is saved for a crew that did not start. Crew up goes by
            # this answer (copilot.preflight), so nothing that is saved below is saved for a start it refuses.
            if runtime == "github_copilot" and copilot_refused(env, platform, again=True):
                return True
            try:
                _req(f"{tares}/api/crew/settings", token, "PUT", body)
                break
            except urllib.error.HTTPError as e:
                detail = _detail(e.read())
                key = looser_than_team(e.code, detail)
                if key not in body:
                    raise
            # the team set it while the person was answering: show why, and ask that one again
            say(detail)
            again = run_form(Form(crew_questions([key])[:1], single=True))
            if again.result != "save":
                say(cancelled)
                return False
            pick = again.value(key)
            body[key] = pick if key == "autonomy" else pick == "yes"
            form.answers.update(again.answers)
        if v.get("grant"):
            _req(f"{tares}/api/grants", token, "POST", {"words": v["grant"], "scope": "all"})
    except (urllib.error.URLError, OSError, ValueError) as e:
        say(f"Could not save the answers on Tares at {tares}: {e}")
        return False
    print(" Saved on Tares\n" + "\n".join(f"  ✓ {q.tab}: {form.shown(q)}" for q in form.questions))
    return True
