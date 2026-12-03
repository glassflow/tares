"""How the guard reads a command that a Codex station runs on Windows (TR-1906).

The guard's rules (the Claude plugin's hooks/guard.py) were written for bash: they find `git push` or `gh pr merge`
in a command's text, after blanking the prose of a quoted commit message or pull request body. On Windows Codex runs
a command through PowerShell, or through cmd or Git Bash when the station names one in the call (the `shell` of its
exec_command tool, which the hook is not shown). Each of them reads quotes and escapes its own way, and Windows finds
a program by more names than one: `git.exe`, `GIT`, `C:\\Program Files\\Git\\cmd\\git.exe`, `& "C:\\...\\gh.exe"`,
`Start-Process gh -ArgumentList ...`. So the rules are asked about the command as each of these shells reads it
(`readings`), each reading written so that bash's rules see what that shell would run:

  * a string is one the shell itself takes as one, and the rules can blank prose only there. A quote the shell does
    not take as one (an escaped one, a `'` to cmd) is no quote in the reading, and no quote character is left inside
    a string, so no rule can find a string that starts or ends anywhere else;
  * a backslash is a `/`: PowerShell and cmd do not escape with it, so bash's `\\"` must not hide a quote's end;
  * a PowerShell escape (`` `x ``) or a cmd escape (`^x`) is the character it stands for, a line that goes on
    (an escaped line break) is a space, a comment to the end of the line is text with no quote in it, and a
    delimited comment (`<# #>`) or the stop-parsing token (`--%`) is a space, as PowerShell reads them;
  * a PowerShell subexpression in a string (`"$(git push)"`) is code, outside the string;
  * a program the rules name is its plain name, whatever its case, folder or extension, also when it is a quoted
    string of its own (`& "C:\\...\\git.exe" push` reads `git push`);
  * Start-Process (`saps`, `start`) is also read as the program it starts followed by its argument list, and a
    script handed to powershell or pwsh as -EncodedCommand is read too.

A call that any reading refuses is refused, so the readings err toward refusing: a single-quoted message, which cmd
splits into words, is read as code there. As on bash, the guard reads text for a station that cooperates: a command
built out of variables, or a script file, is not read.

Standard library only: the guard hook loads this at every tool call on Windows.
"""
from __future__ import annotations

import base64
import binascii
import re

# The programs the rules name, by the name bash's rules know them by.
PROGRAMS = ("git", "gh", "kubectl", "helm", "docker", "claude", "tares", "factory", "govulncheck", "kind", "trivy",
            "snyk")
_PROGRAM = re.compile(r"(?<![\w.-])(" + "|".join(PROGRAMS) + r")(?:\.(?:exe|cmd|bat|com|ps1))?(?![\w.-])",
                      re.IGNORECASE | re.ASCII)
# a program that is a quoted string of its own, its folder in front of it or not (after _PROGRAM)
_QUOTED_PROGRAM = re.compile(r"""(["'])(?:[^"'\n]*[\\/])?(""" + "|".join(PROGRAMS) + r")\1")
# Start-Process by its name or an alias, where a command starts (also after `=`, as in `$p = Start-Process ...`)
_START_PROCESS = re.compile(r"(?:^|(?<=[;|&({}=\n]))[ \t]*(?:start-process|saps|start)(?![\w-])",
                            re.IGNORECASE | re.ASCII | re.MULTILINE)
# Start-Process's own parameters for the program and its arguments, by any prefix PowerShell takes for them
_START_PARAMS = re.compile(r"(?<!\S)-(?:a\w*|f\w*|path|pspath)(?::|(?=\s|$))", re.IGNORECASE | re.ASCII)
_ENCODED = re.compile(r"(?<!\S)(?i:-e\w*)\s+([A-Za-z0-9+/]{8,}={0,2})(?![\w+/=])", re.ASCII)

SQ = "'\u2018\u2019\u201a\u201b"   # PowerShell takes the typographic single quotes as ' too
DQ = '"\u201c\u201d\u201e'          # and the typographic double quotes as "
QUOTES = SQ + DQ + "`"
TOKEN_START = " \t\n;|&(){}=,"      # after one of these, a # starts a PowerShell comment


def _clean(c: str) -> str:
    """A character inside a string or a comment of a reading: no quote, backtick or backslash."""
    return "_" if c in QUOTES else "/" if c == "\\" else c


def _comment_start(text: str, i: int) -> bool:
    return i == 0 or text[i - 1] in TOKEN_START


def _here_end(text: str, i: int, quotes: str) -> bool:
    """Does a here-string end at text[i]: a line break, then one of `quotes` and `@` at the start of the next line?"""
    return text[i] == "\n" and i + 2 < len(text) and text[i + 1] in quotes and text[i + 2] == "@"


def powershell(text: str) -> str:
    """The command as PowerShell reads it, written for bash's rules (see the module note)."""
    text = text.replace("\r\n", "\n")
    out: list = []
    n = len(text)
    i = 0
    # what is open: "code" (with the depth of the parentheses of a subexpression in a string, or None at the
    # top), "dq", "sq", "dq_here", "sq_here"
    stack: list = [["code", None]]
    while i < n:
        mode = stack[-1][0]
        c = text[i]
        if mode == "code":
            depth = stack[-1][1]
            if c == "`":
                nxt = text[i + 1] if i + 1 < n else ""
                out.append(" " if nxt == "\n" else _clean(nxt) if nxt else "")
                i += 2
                continue
            if text.startswith("--%", i) and (i == 0 or text[i - 1].isspace()):
                # the stop-parsing token: PowerShell drops it and hands the rest of the line to the program as it
                # is, so the reading has a space for the token and the rest as text (no string in it)
                end = text.find("\n", i)
                end = n if end < 0 else end
                out.append(" " + "".join(_clean(ch) for ch in text[i + 3:end]))
                i = end
                continue
            if c == "#" and _comment_start(text, i):
                end = text.find("\n", i)
                end = n if end < 0 else end
                out.append("".join(_clean(ch) for ch in text[i:end]))
                i = end
                continue
            if text.startswith("<#", i) and _comment_start(text, i):
                # a delimited comment is whitespace to PowerShell wherever it stands, also between two words of
                # one command: a space in the reading, so the words around it stay one command
                end = text.find("#>", i + 2)
                end = n if end < 0 else end + 2
                out.append(" ")
                i = end
                continue
            if c == "@" and i + 1 < n and (text[i + 1] in SQ or text[i + 1] in DQ):
                line_end = text.find("\n", i + 2)
                if line_end >= 0 and not text[i + 2:line_end].strip():
                    here = "sq_here" if text[i + 1] in SQ else "dq_here"
                    out.append("'" if here == "sq_here" else '"')
                    stack.append([here, None])
                    i = line_end + 1
                    continue
            if c in SQ:
                out.append("'")
                stack.append(["sq", None])
                i += 1
                continue
            if c in DQ:
                out.append('"')
                stack.append(["dq", None])
                i += 1
                continue
            if depth is not None and c == "(":
                stack[-1][1] = depth + 1
            elif depth is not None and c == ")":
                if depth == 1:   # the subexpression ends: back in its string
                    stack.pop()
                    out.append(')"')
                    i += 1
                    continue
                stack[-1][1] = depth - 1
            out.append("/" if c == "\\" else c)
            i += 1
            continue
        if mode in ("dq", "dq_here"):
            if mode == "dq_here" and _here_end(text, i, DQ):
                out.append('"')
                stack.pop()
                i += 3
                continue
            if c == "`":
                nxt = text[i + 1] if i + 1 < n else ""
                out.append(_clean(nxt) if nxt else "")
                i += 2
                continue
            if mode == "dq" and c in DQ:
                if i + 1 < n and text[i + 1] in DQ:   # "" is a quote inside the string
                    out.append("_")
                    i += 2
                    continue
                out.append('"')
                stack.pop()
                i += 1
                continue
            if text.startswith("$(", i):   # code inside the string: the string is closed around it
                out.append('"$(')
                stack.append(["code", 1])
                i += 2
                continue
            out.append(_clean(c))
            i += 1
            continue
        # sq, sq_here: nothing is code in them
        if mode == "sq_here" and _here_end(text, i, SQ):
            out.append("'")
            stack.pop()
            i += 3
            continue
        if mode == "sq" and c in SQ:
            if i + 1 < n and text[i + 1] in SQ:   # '' is a quote inside the string
                out.append("_")
                i += 2
                continue
            out.append("'")
            stack.pop()
            i += 1
            continue
        out.append(_clean(c))
        i += 1
    for mode, _depth in reversed(stack[1:]):   # what the text left open (PowerShell would not run it) is closed
        out.append(")" if mode == "code" else "'" if mode.startswith("sq") else '"')
        if mode == "code":
            out.append('"')
    return "".join(out)


def cmd(text: str) -> str:
    """The command as cmd reads it, written for bash's rules: `"` opens and closes a string (a line ends one), `^`
    escapes outside one, and a `'` is no quote."""
    text = text.replace("\r\n", "\n")
    out: list = []
    quoted = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            if quoted:
                out.append('"')
                quoted = False
            out.append("\n")
        elif c == '"':
            quoted = not quoted
            out.append('"')
        elif quoted:
            out.append(_clean(c))
        elif c == "^" and i + 1 < n:
            nxt = text[i + 1]
            out.append(" " if nxt == "\n" else _clean(nxt))
            i += 1
        else:
            out.append(_clean(c))
        i += 1
    if quoted:
        out.append('"')
    return "".join(out)


def programs(text: str) -> str:
    """`text` with each program the rules name written as they know it: lower case, no extension, and not quoted
    when it is a string of its own (see the module note)."""
    text = _PROGRAM.sub(lambda m: m.group(1).lower(), text)
    return _QUOTED_PROGRAM.sub(lambda m: " " + m.group(2), text)


def started(reading: str) -> str:
    """A PowerShell reading with Start-Process read as the program it starts: the cmdlet, its parameters for the
    program and the argument list, its quotes, commas and parentheses taken out. "" when it starts nothing."""
    if not _START_PROCESS.search(reading):
        return ""
    flat = re.sub(r"""[@(),'"]""", " ", reading)
    flat = _START_PROCESS.sub(" ", flat)
    return _START_PARAMS.sub(" ", flat)


def encoded(text: str) -> list:
    """The scripts handed to powershell or pwsh as -EncodedCommand (UTF-16 in base64) in `text`."""
    scripts = []
    for m in _ENCODED.finditer(text):
        try:
            script = base64.b64decode(m.group(1), validate=True).decode("utf-16-le")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
        if script.strip():
            scripts.append(script)
    return scripts


def readings(command: str, depth: int = 0) -> list:
    """The texts the guard's rules read for `command` on Windows, besides the command itself: as Git Bash, PowerShell
    and cmd read it (see the module note). The same text is given once."""
    ps = programs(powershell(command))
    texts = [programs(command), ps, started(ps), programs(cmd(command))]
    if depth < 2:
        for script in encoded(command):
            texts += [script, *readings(script, depth + 1)]
    seen, out = {command}, []
    for t in texts:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out
