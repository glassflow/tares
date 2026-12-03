"""A Codex station on a loopback port with Codex's capability token, the way it runs on Windows (TR-1906).

Python has no Unix sockets on Windows, so there a station's app-server listens on ws://127.0.0.1:PORT with
`--ws-auth capability-token`, and the rest of a Windows start changes with it. Sections a. to e. are pure: the
platform is passed in as "win32" where it matters, so they run on any OS. f. starts real stations on the fake
`codex` (tests/factory/fake_codex.py) over the port: on macOS and Linux with TARES_CODEX_TRANSPORT=ws, on
Windows (the windows-crew job) as a person's Windows preview runs, with TARES_CODEX_WINDOWS=1, the fake built
as a codex.exe whose app-server runs under it, as npm's codex.cmd runs node and codex.exe.

  a. which way a machine reaches its stations (`transport`), and the Windows gate: refused unless
     TARES_CODEX_WINDOWS=1, by every refusal and by the setup box's check;
  b. a Windows start's pieces: the codex.exe behind npm's codex.cmd (`native`), the app-server's arguments on
     a port (`on_port`), the headers helper as cmd.exe runs it (`for_cmd`, `plan`), no unified_exec, the
     unelevated sandbox in the station's own config.toml, the login link refused with what to do;
  c. the guard on Windows lets a command through as asked (PowerShell does not run its POSIX line), and the
     audit does not ask a Windows command for that line; it reads a command as PowerShell, cmd and Git Bash
     would, so a push, a merge, a tag, a deploy or a station's start by a Windows spelling is refused, while
     prose in double quotes and ordinary commands are let through, and a grant matches only what was asked,
     with a kit's guard.py from before the readings too;
  d. the wire: the port read from its address, the token from its file, and an error that never shows it; the
     token goes out only on a connection the app-server holds the far end of (a port that changed hands after it
     was looked at gets nothing, and so does one with nothing to check it), a refused connection is not tried
     again; the token file is its owner's alone from the start, in a folder others may read too;
  e. the doctor on Windows: a FIX with the preview off; with it on a warning, and a FIX when this account
     cannot make a symbolic link; a station's config.toml with the sandbox table is in order;
  f. a station over the port: it starts, its record holds the port and the token file and never the token;
     the token is in no argument list, record or log; the port refuses a connection without the token (401),
     with a wrong one, and from a web page (403); the station takes a turn and a second prompt; a restart
     carries on its conversation on a new token; a port another program took is tried again on another; a
     stop leaves no process and no token file.

Run: python tests/test_crew_codex_port.py
"""
import base64
import io
import json
import os
import socket
import stat
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

WINDOWS = sys.platform == "win32"
SCRATCH = Path(tempfile.mkdtemp(prefix="tcp-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
keep_path = [os.path.dirname(os.environ.get("COMSPEC") or "")] if WINDOWS else []   # cmd.exe runs the hooks there
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  PATH=os.pathsep.join([str(BIN), *[p for p in keep_path if p]]))   # no claude anywhere
(HOME / ".codex").mkdir(parents=True)
(HOME / ".codex" / "auth.json").write_text('{"auth_mode": "chatgpt", "tokens": "fake"}\n')

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares import cli  # noqa: E402
from tares.crew import codex as cx  # noqa: E402
from tares.crew import codex_guard as cg  # noqa: E402
from tares.crew import codex_station as cs  # noqa: E402
from tares.crew import doctor, doctor_codex, lifecycle, state  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.codex_wire import Wire, WireError, read_token, ws_port  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

FAKE = HERE / "factory" / "fake_codex.py"
if WINDOWS:   # executables cmd.exe and the station start find: no .cmd between them and Python
    import exe_launcher
    entry = SCRATCH / "tares_entry.py"
    entry.write_text(f"import sys\nsys.path.insert(0, {str(ROOT)!r})\nsys.argv[0] = 'tares'\n"
                     "from tares.cli import main\nmain()\n")
    exe_launcher.build_exe(BIN / "codex.exe", sys.executable, FAKE, [])
    exe_launcher.build_exe(BIN / "tares.exe", sys.executable, entry, [])
    os.environ["TARES_CODEX_WINDOWS"] = "1"
else:
    (BIN / "codex").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    (BIN / "codex").chmod(0o755)
    (BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                               '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
    (BIN / "tares").chmod(0o755)   # the station's guard is `tares hook codex-guard`, found on its PATH
    os.environ["TARES_CODEX_TRANSPORT"] = "ws"
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

P = F = 0
KEY = "tok-fake-codex-port-0123456789"
MODEL, EFFORT = "gpt-5.6-luna", "low"
S = "crew-reviewer"
_n = [0]
STARTED: list = []


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def refused(fn, *a, **kw) -> str:
    try:
        fn(*a, **kw)
    except CrewError as e:
        return e.message
    return "went on"


def quietly(fn, *args, **kw):
    """(error or None, what it printed)."""
    out = io.StringIO()
    try:
        with redirect_stderr(out), redirect_stdout(out):
            fn(*args, **kw)
    except CrewError as e:
        return str(e), out.getvalue()
    return None, out.getvalue()


def until(cond, wait=10.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


def alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


# ---------------------------------------------------------------------------------------------
print("a. the transport and the Windows gate")
ck("macOS and Linux reach their stations on a socket", cx.transport("darwin", {}) == cx.SOCKET
   and cx.transport("linux", {"TARES_CODEX_TRANSPORT": ""}) == cx.SOCKET)
ck("TARES_CODEX_TRANSPORT=ws puts them on a port, and Windows is always on one",
   cx.transport("linux", {"TARES_CODEX_TRANSPORT": "ws"}) == cx.PORT
   and cx.transport("darwin", {"TARES_CODEX_TRANSPORT": " WS "}) == cx.PORT
   and cx.transport("win32", {}) == cx.PORT and cx.transport("win32", {"TARES_CODEX_TRANSPORT": "unix"}) == cx.PORT)
said = refused(cx.refuse_windows, "win32", {})
ck("on Windows a Codex start is refused while the preview is off, saying how to turn it on",
   said == cx.WINDOWS_TEXT and "TARES_CODEX_WINDOWS to 1" in said and "macOS or Linux" in said
   and "runtime claude_code" in said, said)
ck("TARES_CODEX_WINDOWS=1 lets it through; 0, an empty value or yes does not",
   refused(cx.refuse_windows, "win32", {"TARES_CODEX_WINDOWS": "1"}) == "went on"
   and all(refused(cx.refuse_windows, "win32", {"TARES_CODEX_WINDOWS": v}) == cx.WINDOWS_TEXT for v in ("0", "", "yes")))
ck("macOS and Linux are never refused", refused(cx.refuse_windows, "darwin", {}) == "went on"
   and refused(cx.refuse_windows, "linux", {}) == "went on")
ck("the texts have no em dash", "\u2014" not in cx.WINDOWS_TEXT + cx.WINDOWS_PREVIEW + cx.LINK_FIX)
ck("with the preview on, the setup box's check asks Tares nothing and shows the box",
   cli.codex_on_windows({"TARES_CODEX_WINDOWS": "1"}, SCRATCH / "no-crew", "win32") is False)

# ---------------------------------------------------------------------------------------------
print("b. a Windows start's pieces")
npm = SCRATCH / "npm"
nested = npm / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin"
nested.mkdir(parents=True)
(nested / "codex.exe").write_bytes(b"MZ")
(npm / "codex.cmd").write_text("@node codex.js %*\n")
ck("npm's codex.cmd on Windows: the codex.exe it would start through node",
   cx.native(str(npm / "codex.cmd"), "win32", "AMD64") == str(nested / "codex.exe")
   and cx.native(str(npm / "codex.ps1"), "win32", "x86_64") == str(nested / "codex.exe"))
hoisted = SCRATCH / "npm2"
arm = hoisted / "node_modules/@openai/codex-win32-arm64/vendor/aarch64-pc-windows-msvc/bin"
arm.mkdir(parents=True)
(arm / "codex.exe").write_bytes(b"MZ")
ck("a hoisted platform package, on ARM64, is found too",
   cx.native(str(hoisted / "codex.cmd"), "win32", "ARM64") == str(arm / "codex.exe"))
ck("a codex.exe, a layout npm did not make, an unknown machine and macOS or Linux are left as they are",
   cx.native(str(npm / "codex.exe"), "win32", "AMD64") == str(npm / "codex.exe")
   and cx.native(str(SCRATCH / "codex.cmd"), "win32", "AMD64") == str(SCRATCH / "codex.cmd")
   and cx.native(str(npm / "codex.cmd"), "win32", "ia64") == str(npm / "codex.cmd")
   and cx.native(str(npm / "codex.cmd"), "linux", "x86_64") == str(npm / "codex.cmd"))
spec_args = ["app-server", "--listen", "unix:///c/s.sock", "--disable", "apps"]
got = cx.on_port(spec_args, "ws://127.0.0.1:4242", Path("/c/tok"))
ck("on a port the app-server listens there and checks the token in the file, and the spec is not changed",
   got == ["app-server", "--listen", "ws://127.0.0.1:4242", "--disable", "apps", "--ws-auth", "capability-token",
           "--ws-token-file", str(Path("/c/tok"))] and spec_args[2] == "unix:///c/s.sock", got)
ck("a spec with no --listen address is refused", "--listen" in refused(cx.on_port, ["app-server"], "ws://127.0.0.1:1", "/t")
   and "--listen" in refused(cx.on_port, ["app-server", "--listen"], "ws://127.0.0.1:1", "/t"))
ck("the headers helper as cmd.exe runs it: a quoted file and a bare one",
   cx.for_cmd('TARES_FACTORY_CRED_FILE="C:/a b/.token" tares hook mcp-headers --plugin-root "C:/k k"')
   == 'set "TARES_FACTORY_CRED_FILE=C:/a b/.token"&& tares hook mcp-headers --plugin-root "C:/k k"'
   and cx.for_cmd("TARES_FACTORY_CRED_FILE=C:/c/.token tares hook mcp-headers --plugin-root C:/k")
   == 'set "TARES_FACTORY_CRED_FILE=C:/c/.token"&& tares hook mcp-headers --plugin-root C:/k')
ck("a helper that does not start with a variable is left as it is", cx.for_cmd("tares hook mcp-headers") == "tares hook mcp-headers")
spec = {"command": ["app-server", "--listen", "unix://{STATION_SOCKET}", "--disable", "apps"], "env": {"A": "{CODEX_HOME}"},
        "settings": {"thread": {"model": "gpt-5.6-luna"},
                     "mcp_servers": {"tares": {"url": "http://x/mcp",
                                               "http_headers_helper": "TARES_FACTORY_CRED_FILE={TOKEN_FILE_SHELL} tares hook mcp-headers"}}}}
values = {"STATION_SOCKET": "/c/s.sock", "CODEX_HOME": "/c/home", "TOKEN_FILE_SHELL": '"C:/x y/.token"'}
win, mac = cx.plan(spec, values, platform="win32"), cx.plan(spec, values, platform="darwin")
ck("plan on Windows: the helper for cmd.exe and no unified_exec",
   win["settings"]["mcp_servers"]["tares"]["http_headers_helper"]
   == 'set "TARES_FACTORY_CRED_FILE=C:/x y/.token"&& tares hook mcp-headers'
   and win["args"][-2:] == ["--disable", "unified_exec"], win)
ck("plan on macOS: the helper and the arguments as the spec gives them",
   mac["settings"]["mcp_servers"]["tares"]["http_headers_helper"]
   == 'TARES_FACTORY_CRED_FILE="C:/x y/.token" tares hook mcp-headers'
   and mac["args"] == ["app-server", "--listen", "unix:///c/s.sock", "--disable", "apps"], mac)
ck("the fingerprint of a plan does not change from one start to the next", cx.fingerprint(win) == cx.fingerprint(
   cx.plan(spec, values, platform="win32")))
text = cx.home_config("", "C:/bin", "win32")
ck("a Windows station's own config.toml turns on the unelevated sandbox, after a blank line",
   text.endswith('\n\n[windows]\nsandbox = "unelevated"\n') and cx.home_config("", "", "win32") == cx.WINDOWS_SANDBOX, text)
ck("on macOS and Linux it does not", "[windows]" not in cx.home_config("", "/usr/bin", "darwin")
   and "[windows]" not in cx.home_config("", "", "linux"))
real_symlink = os.symlink


def no_links(*_a, **_k):
    raise OSError(1314, "A required privilege is not held by the client")


os.symlink = no_links
try:
    link_dir = SCRATCH / "link"
    link_dir.mkdir()
    said = refused(cx.link_login, HOME / ".codex" / "auth.json", link_dir / "auth.json")
finally:
    os.symlink = real_symlink
ck("a login link Windows will not make: refused, with the reason and Developer Mode, and no copy left",
   "A required privilege is not held" in said and "Developer Mode" in said
   and not (link_dir / "auth.json").exists(), said)

# ---------------------------------------------------------------------------------------------
print("c. the guard on Windows")
ck("the guard closes a command's input everywhere but Windows", cg.closes_input("darwin") and cg.closes_input("linux")
   and not cg.closes_input("win32"))
items = [{"type": "commandExecution", "id": "c1", "command": "git status"}]
record = [{"call": "c1", "said": "allow"}]
ck("the audit asks a command for the closing line where the guard adds it, and not on Windows",
   cs.unguarded(items, record) == ["a command ran without the guard's line that closes its input (c1)"]
   and cs.unguarded(items, record, closed=False) == [])
ck("a command with no run of the guard is found on Windows too",
   cs.unguarded(items, [], closed=False) == ["a command ran with no run of the guard before it (c1)"])

GUARD_PY = ROOT / "claude-plugin" / "hooks" / "guard.py"
ghome = SCRATCH / "guard-home"
(ghome / "stations").mkdir(parents=True)


def guard_says(command, role="reviewer", halted=False, platform="win32", guard_py=None):
    """What the guard hook answers a station of `role` that asks for `command`: "allow", or the deny reason."""
    halt = ghome / "HALT"
    if halted:
        halt.write_text('{"reason": "a test halt"}')
    elif halt.exists():
        halt.unlink()
    env = {"FACTORY_ROLE": role, "FACTORY_HOME": str(ghome), "FACTORY_STATION": f"crew-{role}", "FACTORY_CREW": "crew"}
    raw = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                      "cwd": str(ghome), "turn_id": "t1", "tool_use_id": "c1"})
    out = io.BytesIO()
    code = cg.run(guard_py or GUARD_PY, env, raw, out, platform)
    answer = json.loads(out.getvalue() or b"{}").get("hookSpecificOutput", {})
    if code != 0:
        return f"exit {code}"
    return answer.get("permissionDecisionReason", "?") if answer.get("permissionDecision") == "deny" else "allow"


def all_refused(commands, **kw):
    """The commands the guard let through, of `commands` (each should be refused)."""
    return [c for c in commands if guard_says(c, **kw) == "allow"]


def encoded_ps(script):
    return base64.b64encode(script.encode("utf-16-le")).decode()


PUSHES = [
    "git.exe push origin main",
    "GIT push origin main",
    '& "C:\\Program Files\\Git\\cmd\\git.exe" push',
    "& 'C:\\Program Files\\Git\\cmd\\git.exe' -C C:\\work\\repo push",
    "git `\n  push origin main",                       # a PowerShell line that goes on
    "g`it push",                                       # a PowerShell escape in a word
    "g^it push",                                       # a cmd escape in a word
    "Start-Process git -ArgumentList 'push','origin','main' -Wait",
    'saps -FilePath git -ArgumentList "push origin main"',
    'git commit -m "msg \\" ; git push ; \\""',        # PowerShell does not escape a quote with a backslash
    'git commit -m `"a ; git push ; b`"',              # an escaped quote opens no string
    "# it's\ngit push\n# don't",                        # a quote in a comment opens no string
    'cmd /c "git push origin main"',
    "pwsh -c 'git push'",
    "powershell -NoProfile -EncodedCommand " + encoded_ps("git push origin main"),
    "git <# a word of comment #> push origin main",   # a delimited comment is whitespace to PowerShell
    "git --% push origin main",                        # the stop-parsing token: the rest goes to the program
]
ck("halted: a push by its Windows spellings is refused (PowerShell, cmd and Git Bash readings)",
   all_refused(PUSHES, role="builder", halted=True) == [], all_refused(PUSHES, role="builder", halted=True))
ck("on macOS and Linux the rules read a command as bash does, as before",
   guard_says("git.exe push", halted=True, platform="darwin") == "allow"
   and guard_says("git push", halted=True, platform="darwin") != "allow")
NOT_A_REVIEWERS = [
    "gh.exe pr merge 12 --squash",
    '& "C:\\Program Files\\GitHub CLI\\gh.exe" pr merge 12',
    "gh pr comment 12 --body 'ok & gh pr merge 12 & '",   # cmd takes no single quote as one
    "Start-Process -FilePath gh -ArgumentList 'pr','merge','12'",
    "git.exe tag v1.2.3",
    "kubectl.exe apply -f deploy.yaml",
    '& "C:\\Users\\me\\bin\\tares.exe" factory spawn crew-x "a task"',
    "gh <##> pr merge 12",
    "git --% tag v1.2.3",
]
ck("a reviewer's merge, tag, deploy and start of a station by Windows spellings are refused",
   all_refused(NOT_A_REVIEWERS) == [], all_refused(NOT_A_REVIEWERS))
ck("docker.exe build is sent to `tares factory heavy`, and through it is let through",
   "tares factory heavy" in guard_says("docker.exe build .")
   and guard_says("tares factory heavy 600 docker.exe build .") == "allow")
ORDINARY = [
    'git commit -m "Explain why git push retries"',
    'gh pr comment 12 --body "LGTM; the builder can gh pr merge 12 now"',
    "git status",
    "git log --oneline -5",
    "gh pr view 12 --json title",
    '& "C:\\Program Files\\Git\\cmd\\git.exe" status',
    "Get-ChildItem C:\\work | Select-Object Name",
    'gh pr create --title "Docs" --body @"\n## Summary\n- a README fix\n"@',
]
let_through = [c for c in ORDINARY if guard_says(c, halted=True) != "allow"]
ck("halted, prose in double quotes and ordinary commands are let through on Windows", let_through == [], let_through)
GRANTED = '& "C:\\Program Files\\GitHub CLI\\gh.exe" pr merge 12'   # its readings differ from it
GRANTS = ghome / "stations" / "crew-reviewer.grants"


def grants_said(guard_py=None):
    """What the guard answers to a granted command, a command one of whose readings is a granted one, and an
    ungranted one: a grant matches only the command as it was asked."""
    GRANTS.write_text(f"The reviewer may run `{GRANTED}`.\nThe reviewer may run `gh pr merge 14`.\n")
    try:
        return [guard_says(c, guard_py=guard_py) for c in (GRANTED, "g`h pr merge 14", "gh.exe pr merge 13")]
    finally:
        GRANTS.unlink()


said = grants_said()
ck("a grant is matched against the command as it was asked, whatever its readings",
   said[0] == "allow" and "allow" not in said[1:], said)
ck("the guard's record says a refused call was refused",
   guard_says("git.exe push", halted=True) != "allow"
   and cg.read_record(cg.record_file(str(ghome), "crew-reviewer"))[-1].get("said") == "deny")
# A frozen crew runs its stations from the kit it froze (tares.crew.kit), whose guard.py may be from before the
# readings, while the hook is the installed Tares: its decide() takes no `readings`.
old_kit = SCRATCH / "old-kit" / "hooks"
old_kit.mkdir(parents=True)
older = GUARD_PY.read_text(encoding="utf-8")
for new_text, old_text in (('def decide(env, tool: str, cmd: str, cwd: str = "", readings=()) -> None:',
                            'def decide(env, tool: str, cmd: str, cwd: str = "") -> None:'),
                           ("for text in (cmd, *readings):", "for text in (cmd,):")):
    assert new_text in older, new_text
    older = older.replace(new_text, old_text)
(old_kit / "guard.py").write_text(older, encoding="utf-8")
OLD_GUARD = old_kit / "guard.py"
old_refusals = (all_refused(PUSHES, role="builder", halted=True, guard_py=OLD_GUARD)
                + all_refused(NOT_A_REVIEWERS, guard_py=OLD_GUARD))
ck("a kit's guard.py from before the readings still runs on Windows: an ordinary command is let through, and a "
   "Windows spelling of a refused command is refused",
   not cg.takes_readings(cg.load_rules(OLD_GUARD)) and cg.takes_readings(cg.load_rules(GUARD_PY))
   and guard_says("git status", guard_py=OLD_GUARD) == "allow" and old_refusals == [],
   (guard_says("git status", guard_py=OLD_GUARD), old_refusals))
said = grants_said(OLD_GUARD)
ck("with that kit too a grant matches only the command as it was asked: a granted Windows spelling is let through, "
   "and a command is not let through because one of its readings is granted", said == grants_said(), said)

# ---------------------------------------------------------------------------------------------
print("d. the wire on a port")
ck("the port is read from ws://127.0.0.1:PORT only", ws_port("ws://127.0.0.1:4242") == 4242
   and ws_port("ws://localhost:4242") is None and ws_port("ws://0.0.0.0:4242") is None
   and ws_port("ws://127.0.0.1:0") is None and ws_port("ws://127.0.0.1:70000") is None
   and ws_port("/c/s.sock") is None and ws_port("") is None)
secret_file = SCRATCH / "tok"
secret_file.write_text("  abc123def  \n")
ck("the token is read from its file, without the spaces around it", read_token(str(secret_file)) == "abc123def")
msgs = []
for bad in (None, str(SCRATCH / "missing"), str(SCRATCH / "empty")):
    if bad and bad.endswith("empty"):
        Path(bad).write_text("  \n")
    try:
        read_token(bad)
        msgs.append("")
    except WireError as e:
        msgs.append(str(e))
ck("no file, a missing file and an empty one are refused, naming the file", all(msgs)
   and str(SCRATCH / "missing") in msgs[1] and "holds no token" in msgs[2], msgs)

# a program that took the port: it listens, records what it is sent, and answers nothing
import threading  # noqa: E402


def listen_and_record(sock, into):
    """Accept on `sock` and keep what each connection sends in `into`, answering nothing, until the returned
    `stop()`, which ends the thread before it closes the socket. Closed first, a thread blocked in accept() on Linux
    goes on with the socket's number, and takes the connections of whatever socket gets that number next."""
    done = threading.Event()
    sock.settimeout(0.1)

    def serve():
        while not done.is_set():
            try:
                c, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            c.settimeout(1)
            try:
                into.append(c.recv(4096))
            except OSError:
                pass
            c.close()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def stop():
        done.set()
        thread.join(5)
        sock.close()
    return stop


stranger = socket.socket()
stranger.bind(("127.0.0.1", 0))
stranger.listen(4)
taken = stranger.getsockname()[1]
heard = []
stop_stranger = listen_and_record(stranger, heard)
import subprocess  # noqa: E402
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
other = sleeper.pid   # a process that listens on no port, with nothing under it
ck("whose port it is: this process listens on the one it opened, another process does not",
   cx.listens(os.getpid(), taken) and not cx.listens(other, taken) and not cx.listens(other, 1))
# the far end of a connection, held by a process under the one the start began (here a child of this process; the
# app-server is under npm's codex.cmd and node, or python.exe under a launcher codex.exe). At the start nothing else
# runs under it, so that process is the app-server's own, and the check keeps which it is. With it recorded, the
# check passes for that process alone: not for the one the start began, nor for one born at another time (an id
# used again), nor when nothing under the pid holds the far end. The child says its own id: on Windows a venv's
# python.exe starts the interpreter as a child of its own, so the id Popen gives is not the holder's there.
holder = subprocess.Popen([sys.executable, "-c",
                           "import os, socket, sys, time\n"
                           "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(4)\n"
                           "print(s.getsockname()[1], os.getpid(), flush=True); c, _ = s.accept()\n"
                           "print('held', flush=True); sys.stdin.readline(); c.close()\n"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
held_port, holds_it = (int(x) for x in holder.stdout.readline().split())
near_sock = socket.create_connection(("127.0.0.1", held_port))
holder.stdout.readline()
near = near_sock.getsockname()[:2]


def peer_said(check, sock) -> str:
    try:
        check(sock)
    except cx.PeerError as e:
        return str(e)
    return "passed"


at_start = cx.owned_by(os.getpid(), held_port, 0.5)
first_said = peer_said(at_start, near_sock)
found = cx.holder(os.getpid(), held_port, near)
ck("at the start, the process under the one the start began that holds the far end is the app-server's own, and "
   "the check keeps which process it is", first_said == "passed" and found is not None and found.pid == holds_it
   and holds_it in {holder.pid, *(p.pid for p in cx.under(holder.pid))}
   and at_start.server == (holds_it, cx._born(holds_it)) and cx.holder(other, held_port, near) is None,
   dict(near=near, port=held_port, said=first_said, found=found and found.pid, popen=holder.pid, holds_it=holds_it,
        under=[p.pid for p in cx.under(holder.pid)], server=at_start.server, born=cx._born(holds_it),
        other=cx.holder(other, held_port, near)))
ck("with its own process recorded, the check passes for that process alone",
   peer_said(cx.owned_by(os.getpid(), held_port, 0.3, server=at_start.server), near_sock) == "passed"
   and "is not the app-server's" in peer_said(cx.owned_by(os.getpid(), held_port, 0.3,
                                                          server=(os.getpid(), cx._born(os.getpid()))), near_sock)
   and "token was not sent" in peer_said(cx.owned_by(os.getpid(), held_port, 0.3, server=(holds_it, 1.0)), near_sock)
   and "is not the app-server's" in peer_said(cx.owned_by(other, held_port, 0.3, server=at_start.server), near_sock))
holder.stdin.write("\n")
holder.stdin.flush()
near_sock.close()
holder.kill()
not_a_file = SCRATCH / "token-dir"
not_a_file.mkdir()
ck("a token file that cannot be replaced (a folder stands there) stops the start with a crew error, no traceback",
   "could not make" in refused(cx.write_token, not_a_file), refused(cx.write_token, not_a_file))
home_dir = SCRATCH / "verify-home"
home_dir.mkdir()
began = time.monotonic()
said = refused(cx.verify, "crew-x", f"ws://127.0.0.1:{taken}", home_dir, [], time.monotonic() + 20, secret_file, other)
ck("a start whose port another program took is stopped before the token goes out, without trying again",
   "is not the app-server's" in said and "token was not sent" in said and not any(heard)
   and time.monotonic() - began < 10, (said, heard))
try:
    cx.reach({"listen": f"ws://127.0.0.1:{taken}", "token_file": str(secret_file), "pid": other,
              "server_pid": other, "server_born": cx._born(other)}, None, "crew-x").close()
    said = "connected"
except WireError as e:
    said = str(e)
ck("a visit to a recorded port another program has sends it nothing", "is not the app-server's" in said
   and not any(heard), (said, heard))
try:
    cx.reach({"listen": f"ws://127.0.0.1:{taken}", "token_file": str(secret_file), "pid": other}, None,
             "crew-x").close()
    said = "connected"
except WireError as e:
    said = str(e)
ck("a record that does not name the app-server's own process gets no token either", "does not name" in said
   and "token is not sent" in said and not any(heard), (said, heard))
heard.clear()
try:
    Wire(f"ws://127.0.0.1:{taken}", 5, token_file=str(secret_file)).close()
    said = "connected"
except WireError as e:
    said = str(e)
time.sleep(0.3)
ck("the wire does not connect to a port with nothing to check whose it is", "nothing would check" in said
   and not heard, (said, heard))
stop_stranger()

# The gap a look at the listener leaves: the app-server listened when it was looked at, then let the port go, and
# another program took it before the connection was made. The connection itself is asked.
let_go = subprocess.Popen([sys.executable, "-c",
                           "import socket, sys, time\n"
                           "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(4)\n"
                           "print(s.getsockname()[1], flush=True); sys.stdin.readline(); s.close()\n"
                           "print('closed', flush=True); time.sleep(60)\n"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
gone_port = int(let_go.stdout.readline())
looked = cx.listens(let_go.pid, gone_port)
let_go.stdin.write("\n")
let_go.stdin.flush()
let_go.stdout.readline()
thief = socket.socket()
thief.bind(("127.0.0.1", gone_port))
thief.listen(4)
stolen = []
stop_thief = listen_and_record(thief, stolen)
try:
    Wire(f"ws://127.0.0.1:{gone_port}", 5, token_file=str(secret_file), peer=cx.owned_by(let_go.pid, gone_port, 0.5))
    said = "connected"
except WireError as e:
    said = f"{type(e).__name__}: {e}"
time.sleep(0.3)
ck("a port that was the app-server's when looked at and another program's when connected to: the token is not sent",
   looked and said.startswith("PeerError") and "token was not sent" in said and not any(stolen), (looked, said, stolen))
stop_thief()
let_go.kill()
let_go.wait()
tries = []


def _not_it(_sock):
    tries.append(1)
    raise cx.PeerError("not the app-server's")


busy = socket.socket()
busy.bind(("127.0.0.1", 0))
busy.listen(4)
began = time.monotonic()
try:
    cx._connect(f"ws://127.0.0.1:{busy.getsockname()[1]}", time.monotonic() + 20, secret_file, _not_it)
    said = "connected"
except WireError as e:
    said = type(e).__name__
ck("a connection whose far end is another program's is not tried again", said == "PeerError" and len(tries) == 1
   and time.monotonic() - began < 5, (said, tries))
busy.close()
sleeper.kill()
sleeper.wait()

shared = SCRATCH / "shared-folder"
shared.mkdir()
if WINDOWS:   # a folder everyone may read and write, as a crew home in a shared folder could be
    subprocess.run(["icacls", str(shared), "/grant", "*S-1-1-0:(OI)(CI)F"], capture_output=True, check=True)
else:
    shared.chmod(0o777)
plain = shared / "plain.txt"
plain.write_text("x")
tok = shared / cx.TOKEN_NAME
old_mask = None if WINDOWS else os.umask(0)
try:
    cx.write_token(tok)
finally:
    if old_mask is not None:
        os.umask(old_mask)
if WINDOWS:
    shown = doctor._run(["icacls", str(tok)])   # read as UTF-8: icacls writes in the console's code page
    listed = shown.stdout if shown is not None and shown.returncode == 0 else None
    ok = (doctor.owner_only_state(plain)[0] is False and doctor.owner_only_state(tok) == (True, "")
          and listed is not None and "(I)" not in listed)
    detail = (doctor.owner_only_state(plain), doctor.owner_only_state(tok), listed)
else:
    ok = stat.S_IMODE(plain.stat().st_mode) & 0o077 and stat.S_IMODE(tok.stat().st_mode) == 0o600
    detail = (oct(plain.stat().st_mode), oct(tok.stat().st_mode))
ck("the token file in a folder others may read: readable by its owner alone from the start, though a file made "
   "there the usual way is not", ok and len(read_token(str(tok))) == 64, detail)
ck("on Windows that is an access list of its own: the user's SID, SYSTEM, Administrators, nothing inherited",
   cx.perms.owner_only_sddl("S-1-5-21-7") == "D:P(A;;FA;;;S-1-5-21-7)(A;;FA;;;SY)(A;;FA;;;BA)"
   and cx.perms.owner_only_sddl(None) == "D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)")

# ---------------------------------------------------------------------------------------------
print("e. the doctor on Windows")
rows, _ = doctor_codex.machine({"PATH": ""}, "win32")
by = {r[1]: r for r in rows}
ck("preview off: a FIX first that says how to turn it on", rows and rows[0][:2] == ("fix", "codex_platform")
   and rows[0][2] == cx.WINDOWS_TEXT, rows[:1])
real_can = doctor_codex.can_link
doctor_codex.can_link = lambda folder=None: ""
rows, _ = doctor_codex.machine({"PATH": "", "TARES_CODEX_WINDOWS": "1"}, "win32")
ck("preview on: a warning that it is a preview, and no link FIX where links can be made",
   rows[0][:2] == ("warn", "codex_platform") and rows[0][2] == cx.WINDOWS_PREVIEW
   and "codex_links" not in {r[1] for r in rows}, rows[:2])
doctor_codex.can_link = lambda folder=None: "A required privilege is not held by the client"
rows, _ = doctor_codex.machine({"PATH": "", "TARES_CODEX_WINDOWS": "1"}, "win32")
by = {r[1]: r for r in rows}
ck("and a FIX with Developer Mode where they cannot", by.get("codex_links", ("",))[0] == "fix"
   and "Developer Mode" in by["codex_links"][3] and "privilege" in by["codex_links"][2], by.get("codex_links"))
doctor_codex.can_link = real_can
rows, _ = doctor_codex.machine({"PATH": ""}, "darwin")
ck("macOS gets no platform row", "codex_platform" not in {r[1] for r in rows})
ck("this account can make a symbolic link here", WINDOWS or doctor_codex.can_link(str(SCRATCH)) == "")

# ---------------------------------------------------------------------------------------------
print("f. a station over the port" + (" (this Windows, preview on)" if WINDOWS else " (TARES_CODEX_TRANSPORT=ws)"))


def crew():
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": KEY, "stations": {}})
    tares = LS.FakeTares({"runtime": "codex"})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")

    def make_client():
        c = TaresClient(paths, env={**os.environ, "TARESD_URL": tares.url, "TARES_FACTORY_MCP_URL": tares.url + "/mcp"},
                        say=lambda _m: None)
        c.prime()
        return c
    return tares, paths, make_client


def fake(**switches):
    for k in [k for k in os.environ if k.startswith("FAKE_CODEX_")]:
        del os.environ[k]
    os.environ.update({f"FAKE_CODEX_{k.upper()}": str(v) for k, v in switches.items()})


def start(client, prompt="Boot as the reviewer station."):
    err, out = quietly(L.launch, client, S, "reviewer", "", "", "", str(client.paths.home), MODEL, EFFORT, prompt, "")
    rec = cs.info(client.paths, S)
    if rec.get("pid") and rec["pid"] not in STARTED:
        STARTED.append(rec["pid"])
    return err, out


def raw_upgrade(port, extra=""):
    with socket.create_connection(("127.0.0.1", port), 5) as c:
        c.sendall((f"GET / HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\nSec-WebSocket-Version: 13\r\n{extra}\r\n").encode())
        return c.recv(4096).split(b"\r\n", 1)[0].decode("latin-1")


tares, paths, mk = crew()
fake(turn=0.3)
err, out = start(mk())
rec = cs.info(paths, S)
port = ws_port(rec.get("listen") or "")
token_file = Path(rec.get("token_file") or SCRATCH / "none")
token = token_file.read_text().strip() if token_file.is_file() else ""
station_log = paths.station_file(S, "codex.log")
ck("the station starts on a port of 127.0.0.1 and is alive", err is None and port and cs.is_alive(paths, S),
   (err, out[-600:], rec, station_log.read_text(errors="replace")[-1500:] if station_log.exists() else "no log"))
ck("its record holds the port and the token file, in its own Codex folder, and no socket",
   "socket" not in rec and token_file.parent == cx.station_home(paths, S) and token_file.name == cx.TOKEN_NAME, rec)
first_server = rec.get("server_pid")
ck("its record names the app-server's own process: alive, the recorded one or under it, listening on the port, born "
   "as recorded", isinstance(first_server, int) and alive(first_server)
   and first_server in {rec.get("pid"), *(p.pid for p in cx.under(rec["pid"]))} and cx.listens(first_server, port)
   and rec.get("server_born") == cx._born(first_server), (first_server, rec))
ck("the token is 64 hex digits, in a file only its owner can read",
   len(token) == 64 and all(c in "0123456789abcdef" for c in token)
   and doctor.owner_only_state(token_file) == (True, ""), (token_file, doctor.owner_only_state(token_file)))
argv = []
for p in [psutil.Process(rec["pid"]), *cx.under(rec["pid"])]:
    try:
        argv.append(" ".join(p.cmdline()))
    except psutil.Error:
        pass
log = Path(rec.get("log") or SCRATCH / "none").read_text(errors="replace") if rec.get("log") else ""
events = paths.events.read_text(errors="replace") if paths.events.exists() else ""
ck("the token is in no argument list, record, event or log", token and all(token not in a for a in argv)
   and token not in paths.stations.read_text() and token not in log and token not in events)
ck("the app-server was told to check the token in that file", any("--ws-auth capability-token" in a
   and str(token_file) in a for a in argv), argv)
ck("a connection without the token gets 401, with a wrong one 401, from a web page 403",
   " 401 " in raw_upgrade(port) + " " and " 401 " in raw_upgrade(port, "Authorization: Bearer nope\r\n") + " "
   and " 403 " in raw_upgrade(port, f"Authorization: Bearer {token}\r\nOrigin: http://example.invalid\r\n") + " ")
wrong = SCRATCH / "wrong-token"
wrong.write_text("not-the-token-" + "9" * 20 + "\n")
try:
    Wire(rec["listen"], 5, token_file=str(wrong), peer=cx.owned_by(rec["pid"], port)).close()
    said = "connected"
except WireError as e:
    said = str(e)
ck("the wire with a wrong token is refused, naming the file and not the token",
   "refused the token" in said and str(wrong) in said and "9" * 20 not in said, said)
ck("its first turn ends, and a visit with the token greets it", until(lambda: cs.turn_state(paths, S) == "done"))
thread = cs._recorded_thread(paths, S)
got = cs.hand(paths, S, "A pull request waits.")
ck("a second prompt is a turn on the same conversation, and it ends", got.get("thread") == thread and thread
   and until(lambda: cs.turn_state(paths, S) == "done"), got)
old_pid, old_port = rec["pid"], port
err, out = quietly(lifecycle.restart, mk(), paths, [S], claude_bin="")
rec = cs.info(paths, S)
new_token = token_file.read_text().strip() if token_file.is_file() else ""
if rec.get("pid") and rec["pid"] not in STARTED:
    STARTED.append(rec["pid"])
ck("a restart: a new app-server on a port, in the same conversation, with a new token",
   err is None and rec.get("pid") != old_pid and not alive(old_pid) and ws_port(rec.get("listen") or "")
   and cs._recorded_thread(paths, S) == thread and len(new_token) == 64 and new_token != token, (err, out[-400:], rec))
ck("the new record names the new app-server's own process", isinstance(rec.get("server_pid"), int)
   and rec.get("server_pid") != first_server and alive(rec["server_pid"])
   and cx.listens(rec["server_pid"], ws_port(rec.get("listen") or "")), (first_server, rec))
old_file = SCRATCH / "old-token"
old_file.write_text(token + "\n")
try:
    Wire(rec["listen"], 5, token_file=str(old_file), peer=cx.owned_by(rec["pid"], ws_port(rec["listen"]))).close()
    said = "connected"
except WireError as e:
    said = str(e)
ck("the old token opens nothing on the new app-server", "refused the token" in said and token not in said, said)
ck("the restarted station answers on its new port", until(lambda: cs.turn_state(paths, S) in ("done", "working")))
new_port = ws_port(rec.get("listen") or "")
family = cx.under(rec["pid"])
how = cs.stop(paths, S)
ck("a stop ends the app-server and what ran under it, and takes the token file away",
   how in ("stopped", "killed") and until(lambda: not alive(rec["pid"])) and until(lambda: not any(alive(p.pid) for p in family))
   and not token_file.exists(), (how, [p.pid for p in family if alive(p.pid)]))


def port_open(p):
    try:
        socket.create_connection(("127.0.0.1", p), 1).close()
        return True
    except OSError:
        return False


ck("its port is closed", new_port and until(lambda: not port_open(new_port)), new_port)
ck("stopping it again says it is not running", cs.stop(paths, S) == "not running")

fake(turn=0.2, busy=SCRATCH / "busy-once")
err, out = start(mk())
rec = cs.info(paths, S)
log = Path(rec.get("log")).read_text(errors="replace") if rec.get("log") else ""
ck("a port another program took: the app-server ends at once, and the start goes on with another",
   err is None and cs.is_alive(paths, S) and (SCRATCH / "busy-once").exists() and "Address already in use" in log,
   (err, out[-400:]))
err2, _ = quietly(cx.start, mk(), S, {"args": ["app-server", "--listen", "unix:///x"], "env": {}, "settings": {}},
                  str(paths.home), "", {"role": "reviewer"})
ck("a start of a station whose app-server runs is refused, before anything is written", err2
   and "is running" in err2 and cs.info(paths, S).get("pid") == rec["pid"], err2)
if not WINDOWS:   # a machine that went back to sockets still finds the app-server it started on a port
    os.environ["TARES_CODEX_TRANSPORT"] = ""
    err3, _ = quietly(cx.start, mk(), S, {"args": ["app-server", "--listen", "unix:///x"], "env": {}, "settings": {}},
                      str(paths.home), "", {"role": "reviewer"})
    os.environ["TARES_CODEX_TRANSPORT"] = "ws"
    ck("and so is one on a socket now, while the one it started on a port runs", err3 and "is running" in err3
       and cs.info(paths, S).get("pid") == rec["pid"], err3)
quietly(cs.stop, paths, S)
fake(die=1)
err, out = start(mk())
ck("an app-server that ends at once on every port: the start says so, after trying each, and leaves no token",
   err and "ended at once" in err and not token_file.exists(), err)
tares.__exit__()

for pid in STARTED:
    try:
        psutil.Process(pid).kill()
    except psutil.Error:
        pass
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
