"""The factory guard on a Codex station (TR-1594): `tares hook codex-guard`, the hook a Codex station runs.

The rules are the Claude plugin's `hooks/guard.py`, loaded from the station's kit and asked as they are: Codex
hands a `PreToolUse` hook the payload Claude Code does (`tool_name` "Bash" or `mcp__server__tool`,
`tool_input.command`, `cwd`) and takes the same deny answer (TR-1576). This file adds what a Codex station
needs and a Claude Code station does not:

  * A command let through runs with its standard input closed. Codex can start a command and type into it
    later (`write_stdin`), and what it types is shown to no hook: a station could start `bash` and type
    `git push` past a halt. So the allow answer carries the command with `exec </dev/null` in front. A shell
    that waits for input ends at once and nothing typed later reaches anything; a pipe, a here-document and
    the exit code are untouched. A station then has what a Claude Code station has: one checked command per
    call. `asked` gives a stored command back without the added line.

    Not on Windows (TR-1906): Codex runs a command through PowerShell there, where the line is not a command,
    and a Windows station is started without `unified_exec` (codex.plan), so it has no `write_stdin` and every
    command runs with its standard input closed by Codex itself (the shell tool's own stdin is null). A command
    is let through there as it was asked.

  * On Windows the rules read a command as each shell there would (`readings`, tares.crew.shell_readings):
    PowerShell runs it unless the station names cmd or Git Bash in the call, which the hook is not shown. The
    rules were written for bash; these readings give them a PowerShell or cmd command with that shell's own
    strings and escapes and a program by any of its Windows names (`git.exe`, `& "C:\\...\\gh.exe"`,
    Start-Process). A call any reading refuses is refused.

  * A record that the guard ran. Codex skips a hook it was not told to trust, without an error, and the
    command runs. So every run of this hook appends one line to stations/<station>.codex.guard in the crew
    home, and the crew compares (`tares.crew.codex_station`): a turn must leave its line before the model
    is asked (the same command is registered for `UserPromptSubmit`, which Codex runs at the start of every
    turn), and every command or MCP call a turn made must have its line, saying it was let through. A
    station that fails either is stopped.

    The line of a call that is let through also holds its folder and what was asked (the command, or another
    tool's input; see `started`): Codex lists a call only once it has ended, and not at all when the
    app-server died while it ran.

  * Failing shut. A hook that ends with 1 lets the call through on Codex, as on Claude Code. Whatever goes
    wrong in here (a kit without its guard, a record that cannot be written) ends with 2, which blocks the
    call: a Codex station whose guard cannot run does no work.

  * No repeat of a call whose outcome is not known (TR-1593). A turn cut off by a crash can leave a command
    that was let through and never reported an end: it may have pushed, or opened a pull request, or done
    nothing. The crew writes such calls to stations/<station>.codex.unknown.json
    (`tares.crew.codex_station`), and this hook refuses the same command again until the station has looked
    at what it left and said so (`tares factory outcome`). Looking is not refused: only the same command is.

What the guard does not stop, on Codex as on Claude Code: it reads the text of a command, for a station that
cooperates. A script file with a push in it is not read. On Codex, a command that opens the terminal for
itself (`bash </dev/tty`) gets around the closed input; a station has no terminal (its app-server is started
without one), so there is none to open.

Reads the hook payload on stdin. Standard library only, and nothing else of the package: a hook starts at
every tool call (tests/test_hook_start.py holds the limit for `tares hook`).
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import sys
import time
from pathlib import Path

CLOSE_STDIN = "exec </dev/null\n"   # the line put in front of a command that is let through


def closes_input(platform: str | None = None) -> bool:
    """Does the guard put CLOSE_STDIN in front of a command here? Everywhere but Windows (see the note).
    `platform` is for tests ("win32")."""
    return (platform or sys.platform) != "win32"


def readings(command: str, platform: str | None = None) -> list:
    """The texts besides `command` the rules read: on Windows, the command as PowerShell, cmd and Git Bash read it
    (tares.crew.shell_readings, loaded only there); elsewhere none. `platform` is for tests ("win32")."""
    if closes_input(platform) or not command:
        return []
    from . import shell_readings
    return shell_readings.readings(command)


RECORD = "codex.guard"              # stations/<station>.codex.guard in the crew home
BLOCK = 2                           # the exit code that blocks the call (1 would let it through)
UNKNOWN = "codex.unknown.json"      # stations/<station>.codex.unknown.json: calls whose outcome is not known
KEPT = 4096                         # characters of a command, or of another tool's input, the record keeps


def record_file(home: str, station: str) -> str:
    return os.path.join(home, "stations", f"{station}.{RECORD}")


def note(env, line: dict) -> None:
    """Append one line to the station's record. Raises OSError when it cannot be written: the caller blocks."""
    home, station = env.get("FACTORY_HOME", ""), env.get("FACTORY_STATION", "")
    if not home or not station:
        raise OSError("FACTORY_HOME and FACTORY_STATION are not both set")
    data = (json.dumps({"at": round(time.time(), 3), **line}, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(record_file(home, station), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)   # one write of one short line: lines of two hooks at once do not mix
    finally:
        os.close(fd)


def read_record(path) -> list:
    """The lines of a station's record, oldest first; a line that is not a JSON object is passed over."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    out = []
    for raw in text.split("\n"):
        try:
            doc = json.loads(raw)
        except ValueError:
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


def asked(command: str) -> str:
    """A command as the station asked for it: the added line taken off. Takes the bare text, or the form
    Codex stores (`/bin/zsh -lc '<text>'`), which is given back as the bare text when it carries the line."""
    if not isinstance(command, str):
        return ""
    if command.startswith(CLOSE_STDIN):
        return command[len(CLOSE_STDIN):]
    for word in _words(command):
        if word.startswith(CLOSE_STDIN):
            return word[len(CLOSE_STDIN):]
    return command


def input_closed(item: dict) -> bool:
    """Does a stored command (a `commandExecution` item) carry the added line? Looked for in the command
    Codex ran (`command`, the text wrapped in the login shell) and in what Codex read out of it
    (`commandActions`)."""
    command = item.get("command") if isinstance(item, dict) else None
    if isinstance(command, str) and (command.startswith(CLOSE_STDIN)
                                     or any(w.startswith(CLOSE_STDIN) for w in _words(command))):
        return True
    actions = item.get("commandActions") if isinstance(item, dict) else None
    return any(isinstance(a, dict) and isinstance(a.get("command"), str) and a["command"].startswith(CLOSE_STDIN)
               for a in actions or [])


def _words(command: str) -> list:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def load_rules(guard_py):
    """The plugin's guard.py as a module (its rules are asked, never copied)."""
    spec = importlib.util.spec_from_file_location("tares_guard_rules", str(guard_py))
    if spec is None or spec.loader is None:
        raise OSError(f"cannot load {guard_py}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _payload(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def unknown_file(home: str, station: str) -> str:
    return os.path.join(home, "stations", f"{station}.{UNKNOWN}")


def read_unknown(path) -> list:
    """The calls whose outcome is not known, [] for no file or one that cannot be read."""
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def repeats(env, command: str):
    """The unknown call (its row) when `command` is one whose earlier run never reported an end, else None."""
    home, station = env.get("FACTORY_HOME", ""), env.get("FACTORY_STATION", "")
    want = " ".join(asked(command).split())
    if not home or not station or not want:
        return None
    for row in read_unknown(unknown_file(home, station)):
        if row.get("command") and row.get("call") and " ".join(str(row["command"]).split()) == want:
            return row
    return None


def repeat_reason(call: str) -> str:
    """What a station is told when a repeat is refused. The call is named by its own id, which does not
    change when another call is settled first (a place in a list would)."""
    return (f"This command was started in a turn that was cut off, and what it did is not known (call {call}). "
            "Running it again could do it twice. Look at what it left first (git status and git log, the remote, the "
            "pull requests, the ticket), then say what you found: "
            f"`tares factory outcome {call} done \"<what you found>\"` when it had done its work, or "
            f"`tares factory outcome {call} not-done \"<what you found>\"` when it had not. After that it is let through.")


def started(tool: str, cmd, cwd, tool_input=None) -> dict:
    """What the record keeps of a call that is let through, besides who and when: the folder (`cwd`), and
    what was asked. For a shell command that is `command`, as the station asked for it; for any other tool
    (a patch, an MCP call) it is `input`, the tool's input as Codex handed it to the hook. One shape for
    every tool: {at, turn, call, tool, said, cwd, command or input, cut}.

    Why it is kept: Codex lists a call only once it has ended. A command that was running when the app-server
    died is in no stored conversation, and a call that waits for an approval is told in full only to whoever
    was connected when it began. This line is the one durable place that saw the call before it ran (the
    recorder, TR-1595, and the approvals of TR-1593 read it). What is longer than KEPT characters is cut and
    the line says so (`cut`): an input that was cut is kept as the start of its JSON text."""
    line = {}
    if isinstance(cwd, str) and cwd:
        line["cwd"] = cwd
    if tool == "Bash":
        if isinstance(cmd, str) and cmd:
            asked_for = asked(cmd)
            line["command"] = asked_for[:KEPT]
            if len(asked_for) > KEPT:
                line["cut"] = True
        return line
    if tool_input is not None:
        text = json.dumps(tool_input, separators=(",", ":"), ensure_ascii=False)
        if len(text) > KEPT:
            line.update(input=text[:KEPT], cut=True)
        else:
            line["input"] = tool_input
    return line


def takes_readings(rules) -> bool:
    """Does the kit's guard.py read more than the command (`decide(..., readings=)`, TR-1906)? A kit from before
    does not, and a frozen crew runs its stations from the kit it froze (tares.crew.kit) while this hook is the
    installed Tares."""
    code = getattr(rules.decide, "__code__", None)
    return bool(code) and "readings" in code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]


def decide(rules, env, tool: str, cmd: str, cwd: str, more) -> None:
    """Ask the kit's rules about the call: `cmd` and its other readings `more` (Windows). Raises the rules' Deny.

    A kit that takes no readings is asked once per reading, about `cmd` itself: its decide() reads the rules in
    `blank_prose(cmd)` and matches a grant against `cmd` (every kit since Codex, v1.61.0), so for each reading its
    blank_prose gives that reading's text. Every rule then reads every reading and a grant matches only the command
    as it was asked, as with a newer kit."""
    if not more:
        rules.decide(env, tool, cmd, cwd)
    elif takes_readings(rules):
        rules.decide(env, tool, cmd, cwd, readings=more)
    else:
        blank = rules.blank_prose
        try:
            for text in (cmd, *more):
                rules.blank_prose = lambda _cmd, text=text: blank(text)
                rules.decide(env, tool, cmd, cwd)
        finally:
            rules.blank_prose = blank


def run(guard_py, env, raw: str, out, platform: str | None = None) -> int:
    """One run of the hook: `raw` is the payload, `out` takes the answer's bytes. Returns the exit code.
    `platform` is for tests ("win32")."""
    if not env.get("FACTORY_ROLE"):   # the person's own session: never touched
        return 0
    data = _payload(raw)
    turn = _text(data.get("turn_id"))
    if data.get("hook_event_name") == "UserPromptSubmit":
        note(env, {"turn": turn, "armed": True})
        return 0
    rules = load_rules(guard_py)
    tool, cmd = rules.parse(raw)
    call = _text(data.get("tool_use_id"))
    more = readings(cmd, platform) if tool == "Bash" else []
    try:
        decide(rules, env, tool, cmd, rules.payload_cwd(raw), more)
    except rules.Deny as d:
        reason = str(d)
        note(env, {"turn": turn, "call": call, "tool": tool, "said": "deny"})
        out.write(rules.deny_output(reason))
        out.flush()
        rules.log_deny(env, tool, reason)
        return 0
    again = repeats(env, cmd) if tool == "Bash" and cmd else None
    if again:
        note(env, {"turn": turn, "call": call, "tool": tool, "said": "deny"})
        out.write(rules.deny_output(repeat_reason(again["call"])))
        out.flush()
        return 0
    note(env, {"turn": turn, "call": call, "tool": tool, "said": "allow", **started(tool, cmd, rules.payload_cwd(raw), data.get("tool_input"))})
    if tool == "Bash" and cmd and not cmd.startswith(CLOSE_STDIN) and closes_input(platform):
        answer = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                         "updatedInput": {"command": CLOSE_STDIN + cmd}}}
        out.write((json.dumps(answer) + "\n").encode("utf-8"))
        out.flush()
    return 0


def main(guard_py: Path) -> int:
    """`tares hook codex-guard`: the payload on stdin, the answer on stdout. Anything that goes wrong blocks."""
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        return run(guard_py, os.environ, raw, sys.stdout.buffer)
    except Exception as e:   # noqa: BLE001 - failing shut is the point: 1 would let the call through
        print(f"tares hook codex-guard: the guard could not run ({type(e).__name__}: {e}); the call is blocked",
              file=sys.stderr)
        return BLOCK
