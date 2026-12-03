"""Starting a station on Codex (TR-1592): one `codex app-server` of its own, detached, on a private socket.

`launch.launch` comes here when the cell's launch spec is the Codex runtime's
(`tares.integrations.builtin.runtime_codex`). What a start does, in order, and what stops it:

  1. finds `codex` (CODEX_BIN, else PATH) and reads its version. A version older than TESTED_VERSION is
     refused: the app-server is marked experimental by Codex itself and was measured on that version
     (TR-1576). A newer one starts, with a line saying it was not tested.
  2. makes the station's own Codex folder, <crew home>/stations/<station>.codex (CODEX_HOME). Of the person's
     setup it holds one thing, a link to their login (`auth.json`): no plugin, MCP server, notify program,
     skill or trusted-project record of theirs is read, and the station's conversations are kept there, not
     among the person's. A `config.toml` a last run left there is removed, so the folder never grows a setup
     of its own. Codex writes a renewed login through the link, into the person's file (measured: `codex
     login` kept the link and wrote its target), so the person and their stations stay signed in together.
     The login must be a ChatGPT sign-in (check_login, TR-1854): an API key, an access token or a file that
     cannot be read stops the start here.
  3. clears the way for the socket, <crew home>/stations/<station>.sock (see socket_path for a name too long
     for one): a file nothing listens on (a killed app-server leaves one) is removed; one that answers means
     the station is running, and the start stops. On macOS Codex 0.171.0 keeps the socket itself in
     /tmp/codex-daemon-<uid>/ (a folder of the owner's alone) and makes the path a link to it; everything here
     follows the link.
  4. starts `codex <spec command>` in the station's folder, in a session of its own, with no terminal, its
     output appended to <station>.codex.log, and the station's environment (the FACTORY_* and TARES_*
     variables reach its hooks and commands from here).
  5. waits for the socket and checks what came up (`verify`): the socket is the owner's and theirs alone, the
     app-server answers `initialize` and runs on the station's folder, it has loaded no MCP server the launch
     did not name and has no notify program. A station that fails a check is stopped, not left running.
  6. records the station (stations.json, runtime "codex", the process's id and start time) and hands it its
     first prompt (`codex_station.hand`): a turn on the conversation recorded for it, or on a new one. A
     station that will not take the prompt is stopped, and its record is left as it was.

What happens to a station after its start (is it alive, where is it in its turn, the next prompt, the stop)
is tares.crew.codex_station (TR-1593).

Windows (TR-1906). Python has no Unix sockets there, so the app-server listens on a port of 127.0.0.1 instead
(`transport`): `--listen ws://127.0.0.1:PORT --ws-auth capability-token --ws-token-file FILE`, with a new random
token in the station's own Codex folder at every start, in a file only the current user can read from the moment it
exists (`write_token`). Codex answers 401 to a connection without the token and 403 to one with an Origin header (a
web page), and the token is in no argument list, record or log. The token goes out only on a connection whose far
end the app-server's own process holds (`owned_by`). At the start that is the one process, of the one started and
those under it, found holding it (nothing else runs there yet); the record keeps it with the port and the token
file's path, and every later connection must be held by that very process. Another program that took the port,
before the app-server or after it ended, or a command the station runs, is sent nothing.
`TARES_CODEX_TRANSPORT=ws` picks the port on macOS and Linux too, so the Windows way can run against a real Codex
there. Also on Windows: npm's `codex.cmd` starts `codex.exe` through node, so the station starts that `codex.exe`
itself (`native`); the app-server is started with no window, in a process group of its own; ending one ends what
runs under it too (`stop`); its folder's `config.toml` turns on Codex's unelevated Windows sandbox, without which
every command the sandbox would allow asks for approval; and the login link stays a symbolic link, which Windows
makes only in Developer Mode or for an administrator (a hard link would part from the person's file at Codex's first
renewal, which replaces the file). It is a preview, off until a real Windows run has passed (TR-1897): on Windows a
Codex station is refused before anything of it is written (refuse_windows, TR-1852) unless TARES_CODEX_WINDOWS=1:
`crew up` asks first (up.codex_ready), then spawn, revive, restart and launch, and `start` last. psutil and the
standard library.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform as pyplatform
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import psutil

from . import perms, state
from .codex_wire import LOOPBACK, PeerError, Wire, WireError, ws_port
from .errors import CrewError, GuardOffError, NeverComparedError
from .paths import ME, CrewPaths, home_dir

RUNTIME = "codex"
TESTED_VERSION = (0, 171, 0)
READY_TIMEOUT = 30   # seconds the app-server may take to open its socket; it takes about one
STOP_GRACE = 10      # seconds between asking an app-server to end and ending it
VERSION_TIMEOUT = 30
# The longest path a Unix socket takes, in bytes: the address holds 104 on macOS and 108 on Linux, with
# the zero that ends it.
SOCKET_MAX = 103 if sys.platform == "darwin" else 107
# A crew on Codex on Windows is a preview (TR-1906), off until a real Windows run has passed (TR-1897). What a
# start on Windows says without the opt-in, and what the doctor says there.
WINDOWS_ENV = "TARES_CODEX_WINDOWS"
WINDOWS_WHY = ("a crew on Codex on Windows is a preview, off unless it is turned on: it has not yet been tested on a "
               "real Windows machine")
WINDOWS_FIX = (f"set the variable {WINDOWS_ENV} to 1 to try it; for a tested setup run the crew on macOS or Linux, "
               f"or on Claude Code on Windows ({ME} runtime claude_code, before its first crew up)")
WINDOWS_TEXT = f"{WINDOWS_WHY}. {WINDOWS_FIX[:1].upper()}{WINDOWS_FIX[1:]}."
WINDOWS_PREVIEW = (f"a crew on Codex on Windows is a preview ({WINDOWS_ENV}=1): it has not yet been tested on a real "
                   "Windows machine")

# How a station's app-server is reached (TR-1906): its socket in the crew home, or, on Windows (Python has no Unix
# sockets there) and wherever TRANSPORT_ENV is "ws", a port of 127.0.0.1 with Codex's capability token.
SOCKET, PORT = "unix", "ws"
TRANSPORT_ENV = "TARES_CODEX_TRANSPORT"
TOKEN_NAME = "tares-ws-token"   # in the station's own Codex folder, new at every start
PORT_TRIES = 3                  # ports tried when the app-server ends at once (another program took the one picked)
PEER_WAIT = 2.0                 # seconds a new connection may wait for the app-server to take it (owned_by)

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z.-]+)?")


def _dotted(version: tuple) -> str:
    return ".".join(str(n) for n in version)


# ---------- the platform ----------


def on_windows(platform: str | None = None) -> bool:
    """Is this Windows? `platform` is for tests ("win32"), as in tares.crew.claude."""
    return (sys.platform if platform is None else platform) == "win32"


def windows_preview(env=None) -> bool:
    """Has the person turned on the Windows preview (WINDOWS_ENV=1)?"""
    return str((os.environ if env is None else env).get(WINDOWS_ENV) or "").strip() == "1"


def refuse_windows(platform: str | None = None, env=None) -> None:
    """Dies on Windows unless the preview is on (WINDOWS_TEXT). Every way a station on Codex starts calls it
    before it writes anything of the crew's or the station's."""
    if on_windows(platform) and not windows_preview(env):
        raise CrewError(WINDOWS_TEXT)


def transport(platform: str | None = None, env=None) -> str:
    """How this machine reaches its stations' app-servers: PORT on Windows, and wherever TRANSPORT_ENV is "ws";
    SOCKET everywhere else."""
    if on_windows(platform):
        return PORT
    return PORT if str((os.environ if env is None else env).get(TRANSPORT_ENV) or "").strip().lower() == PORT else SOCKET


# ---------- the codex program ----------


def codex_bin(env=None) -> str:
    """The `codex` program: CODEX_BIN as typed, else the one on PATH."""
    env = os.environ if env is None else env
    if env.get("CODEX_BIN"):
        return env["CODEX_BIN"]
    found = shutil.which("codex", path=env.get("PATH"))
    if not found:
        raise CrewError("codex not found on PATH (set CODEX_BIN to its path)")
    return found


# npm's layout of Codex on Windows: <prefix>/codex.cmd runs node on @openai/codex/bin/codex.js, which starts
# vendor/<triple>/bin/codex.exe of the platform's package (measured on the 0.171.0 packages).
_WINDOWS_TRIPLES = {"amd64": ("x64", "x86_64-pc-windows-msvc"), "x86_64": ("x64", "x86_64-pc-windows-msvc"),
                    "arm64": ("arm64", "aarch64-pc-windows-msvc"), "aarch64": ("arm64", "aarch64-pc-windows-msvc")}


def native(codex: str, platform: str | None = None, machine: str | None = None) -> str:
    """On Windows, the `codex.exe` that npm's `codex.cmd` (or `.ps1`) would start through node, when it is where
    npm puts it: started itself, the station's process is its app-server, with no cmd.exe or node above it.
    Anything else is given back as it is. `platform` and `machine` are for tests ("win32", "AMD64")."""
    if not on_windows(platform) or os.path.splitext(codex)[1].lower() not in (".cmd", ".bat", ".ps1", ""):
        return codex
    found = _WINDOWS_TRIPLES.get(str(machine if machine is not None else pyplatform.machine()).lower())
    if not found:
        return codex
    package, triple = found
    modules = Path(codex).parent / "node_modules" / "@openai"
    for root in (modules / "codex" / "node_modules" / "@openai" / f"codex-win32-{package}",
                 modules / f"codex-win32-{package}", modules / "codex"):
        exe = root / "vendor" / triple / "bin" / "codex.exe"
        if exe.is_file():
            return str(exe)
    return codex


def codex_version(codex: str) -> str:
    """What `codex --version` prints, one line."""
    try:
        done = subprocess.run([codex, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=VERSION_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise CrewError(f"cannot run {codex} --version: {e}") from None
    return (done.stdout or done.stderr or "").strip()


def check_version(text: str, say=None) -> str:
    """The version in `text` (what `codex --version` printed), as `1.2.3`. Dies for a version older than
    TESTED_VERSION, a pre-release of it included, and for a text with no version in it. A newer version
    passes, with a line through `say`."""
    tested = _dotted(TESTED_VERSION)
    m = _VERSION.search(text or "")
    if not m:
        raise CrewError(f"cannot tell the version of Codex from `codex --version` ({(text or '')[:80]!r}); a station "
                        f"starts on Codex {tested} or newer")
    found = tuple(int(n) for n in m.group(1, 2, 3))
    shown = m.group(0)
    if found < TESTED_VERSION or (found == TESTED_VERSION and m.group(4)):
        raise CrewError(f"Codex {shown} is older than {tested}, the oldest version a station starts on: Codex marks "
                        "its app-server experimental, and stations were tested on that version. Update Codex, then "
                        "run this again.")
    if found > TESTED_VERSION and say:
        say(f"Codex {shown} is newer than {tested}, the version stations were tested on")
    return shown


# ---------- the station's own files ----------


def socket_path(paths: CrewPaths, station: str) -> Path:
    """The station's socket: <crew home>/stations/<station>.sock, or, when that is longer than a socket's
    path may be (a builder's name can run to 120 characters), a short name made from the station's:
    <crew home>/stations/<16 hex digits>.sock. The same station always gets the same path."""
    plain = os.path.abspath(paths.station_file(station, "sock"))
    if len(os.fsencode(plain)) <= SOCKET_MAX:
        return Path(plain)
    short = hashlib.sha256(station.encode("utf-8")).hexdigest()[:16]
    return Path(os.path.abspath(paths.stations_dir / f"{short}.sock"))


def station_home(paths: CrewPaths, station: str) -> Path:
    return Path(os.path.abspath(paths.station_file(station, "codex")))


def machine_values(paths: CrewPaths, station: str) -> dict:
    """What fills the Codex runtime's own `{PLACEHOLDER}`s on this machine (see runtime.PLACEHOLDERS)."""
    return {"STATION_SOCKET": str(socket_path(paths, station)), "CODEX_HOME": str(station_home(paths, station))}


def token_path(paths: CrewPaths, station: str) -> Path:
    """The file that holds the capability token of the station's app-server, when it listens on a port."""
    return station_home(paths, station) / TOKEN_NAME


def write_token(path: Path) -> None:
    """A new random token in `path`, a file only the current user can read from the moment it exists
    (perms.create_owner_only): mode 0600, or on Windows an access list made with the file that takes nothing from
    the folder, which FACTORY_CREW_HOME may put in a shared one. Dies when such a file cannot be made: the start
    stops before the token exists."""
    try:
        path.unlink(missing_ok=True)   # on Windows a file another process still has open cannot be unlinked
        fd = perms.create_owner_only(path)
    except OSError as e:
        raise CrewError(f"could not make {path} readable by you only, for the app-server's token: "
                        f"{e.strerror or e}") from None
    with os.fdopen(fd, "wb") as f:
        f.write((secrets.token_hex(32) + "\n").encode("ascii"))


def free_port() -> int:
    """A port of 127.0.0.1 nothing listens on now. Another program may take it before the app-server does; the
    start then tries another (PORT_TRIES)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((LOOPBACK, 0))
        return s.getsockname()[1]
    except OSError as e:
        raise CrewError(f"could not take a port of {LOOPBACK} for the app-server: {e.strerror or e}") from None
    finally:
        s.close()


def on_port(args, address: str, token: Path) -> list:
    """The app-server's arguments with `--listen` on `address` (ws://127.0.0.1:PORT) and Codex's token check
    reading `token`, in place of the socket the spec names."""
    args = list(args)
    at = args.index("--listen") + 1 if "--listen" in args else 0
    if not at or at >= len(args):
        raise CrewError("the Codex launch spec names no --listen address for the app-server")
    args[at] = address
    return [*args, "--ws-auth", "capability-token", "--ws-token-file", str(token)]


def endpoint(rec: dict, paths: CrewPaths, station: str) -> tuple:
    """(address, token file) of the station's app-server, from what its start recorded: its port and token file,
    or its socket (the one recorded, else the one it would have) and None."""
    if rec.get("listen"):
        return str(rec["listen"]), str(rec.get("token_file") or token_path(paths, station))
    return str(rec.get("socket") or socket_path(paths, station)), None


def reach(rec: dict, paths: CrewPaths, station: str, timeout: float = 15) -> Wire:
    """A connection to the station's app-server at the endpoint its start recorded (not greeted). On a port, the
    token goes out only when the app-server's own process, as the start recorded it, holds the connection's far
    end (`owned_by`), and never for a record that does not name that process (WireError)."""
    address, token = endpoint(rec, paths, station)
    if not token:
        return Wire(address, timeout)
    pid = rec.get("pid")
    if not isinstance(pid, int):
        raise WireError(f"no app-server process is recorded for {address}; its token is not sent")
    server = (rec.get("server_pid"), rec.get("server_born"))
    if not isinstance(server[0], int):
        raise WireError(f"the record of {station} does not name the app-server's own process for {address}; its "
                        "token is not sent (a restart of the station records it)")
    return Wire(address, timeout, token_file=token, peer=owned_by(pid, ws_port(address), server=server))


def forget_endpoint(rec: dict, paths: CrewPaths, station: str) -> None:
    """What an app-server that has ended leaves of its endpoint: its socket (remove_socket), or its token file."""
    address, token = endpoint(rec, paths, station)
    if token:
        _unlink(token)
    else:
        remove_socket(address)


def check_socket_path(station: str, sock: Path) -> None:
    n = len(os.fsencode(str(sock)))
    if n > SOCKET_MAX:
        raise CrewError(f"the socket of {station} would be {sock}, {n} bytes long, and a socket's path holds "
                        f"{SOCKET_MAX} at most. Use a crew home with a shorter path.")


def person_login(env=None) -> Path:
    """The file that holds the person's Codex login: `auth.json` of their CODEX_HOME, else of ~/.codex, with
    links followed (a station that starts another has its own folder as CODEX_HOME, and its login is a link)."""
    env = os.environ if env is None else env
    base = env.get("CODEX_HOME") or f"{home_dir(env)}/.codex"
    return Path(os.path.realpath(os.path.join(base, "auth.json")))


# The one login a station runs on (TR-1854): a ChatGPT sign-in, saved in the login file. `auth_mode` is what Codex
# writes in the file; the names are those of Codex 0.171.0 (AuthMode in codex-rs/protocol/src/auth.rs).
CHATGPT = "chatgpt"
KNOWN_MODES = ("apikey", "chatgpt", "chatgptAuthTokens", "headers", "agentIdentity", "personalAccessToken",
               "bedrockApiKey", "bedrockAccessKeys")
# A file with no `auth_mode` (Codex wrote none before it had modes, and writes none for a personal access token):
# Codex 0.171.0 tells its mode by these keys, in this order, the first that holds a value (AuthDotJson::resolved_mode).
# A file with none of them is a ChatGPT sign-in.
MODE_KEYS = (("personal_access_token", "personalAccessToken"), ("bedrock_api_key", "bedrockApiKey"),
             ("bedrock_access_keys", "bedrockAccessKeys"), ("OPENAI_API_KEY", "apikey"))
_MODE_NAME = re.compile(r"[A-Za-z]{1,40}")
LOGIN_RUN = "Run `codex login` and sign in with ChatGPT, then run this again."
# Codex 0.171.0 also signs in from the environment, ahead of the login file: the app-server with CODEX_ACCESS_TOKEN (a
# personal access token or an agent identity), and `codex exec`, which a reviewer station runs for its second look
# (second_look), with that or CODEX_API_KEY. A station gets neither (start), so it and what it runs sign in with the
# login check_login read. OPENAI_API_KEY in the environment is not a login to either.
LOGIN_ENV = ("CODEX_ACCESS_TOKEN", "CODEX_API_KEY")


def login_mode(login: Path) -> tuple:
    """(mode, said) for the login file `login`: its mode as Codex 0.171.0 reads it, and what was found, in words
    with the mode's name and nothing else of the file. `mode` is "" when there is none to tell (the file cannot be
    read, is not a JSON object, or its `auth_mode` is not a mode's name). Only `auth_mode` is read, and of the
    keys in MODE_KEYS only whether they hold a value: no other value of the file is kept, said or logged."""
    try:
        with open(login, "rb") as f:
            raw = f.read()
    except OSError as e:
        return "", f"it cannot be read ({e.strerror or type(e).__name__})"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):   # the error's text is not used: it can quote the file
        return "", "it is not valid JSON"
    if not isinstance(doc, dict):
        return "", "it is not a JSON object"
    mode = doc.get("auth_mode")
    if mode is None:   # as Codex reads a file without one
        mode = next((name for key, name in MODE_KEYS if doc.get(key) is not None), CHATGPT)
        return mode, f"it names no auth_mode, and Codex reads it as {mode}"
    if not isinstance(mode, str) or not _MODE_NAME.fullmatch(mode):
        return "", "its auth_mode is not a mode's name"
    if mode not in KNOWN_MODES:
        return mode, f"its auth_mode is {mode}, which Codex {_dotted(TESTED_VERSION)} does not know"
    return mode, f"its auth_mode is {mode}"


def check_login(env=None) -> Path:
    """The person's login file (person_login) when it holds a ChatGPT sign-in, the one login a station runs on.
    Dies (CrewError) otherwise, with what was found (login_mode) and how to sign in. The one check of the login:
    `crew up`, a station's start and the doctor all make it."""
    login = person_login(env)
    if not login.is_file():
        raise CrewError(f"no Codex login at {login}: a station runs on the ChatGPT sign-in of the person who starts "
                        "it, saved in that file (a login kept in the system keyring, or an API key in the environment, "
                        f"is not used by a station yet). {LOGIN_RUN}")
    mode, said = login_mode(login)
    if mode != CHATGPT:
        raise CrewError(f"the Codex login at {login} is not a ChatGPT sign-in: {said}. A station runs on a ChatGPT "
                        f"sign-in only. {LOGIN_RUN}")
    return login


def _git_folder(cwd: str, *args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", cwd, "rev-parse", *args], capture_output=True, text=True, timeout=5,
                             check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def not_trusted(cwd: str) -> dict:
    """The `projects` table that marks the folder a station works in as not trusted: the folder as given and
    as it resolves, its repository's top, and the main checkout when the folder is a worktree (Codex keeps a
    worktree's trust under the main checkout). One mark is enough on 0.171.0; all are given.

    Why (TR-1594, measured on 0.171.0): a conversation started in a folder nobody marked makes Codex record
    the folder as trusted by itself. It then reads the repository's own `.codex/config.toml`: its MCP servers
    are started for the conversation, and its hooks run next to the guard (the conversation's trust for hooks
    covers them too), where one could change a command after the guard read it. With the mark, in the
    station's own `config.toml` or in the conversation's start, none of that is read and Codex leaves the
    record alone. A repository's skills and AGENTS.md are still read; they are text."""
    if not cwd:
        return {}
    folders = {cwd, os.path.realpath(cwd), _git_folder(cwd, "--show-toplevel")}
    common = _git_folder(cwd, "--path-format=absolute", "--git-common-dir")
    if os.path.basename(common) == ".git":
        folders.add(os.path.dirname(common))
    return {f: {"trust_level": "untrusted"} for f in sorted(folders) if f}


def _toml_text(value: str) -> str:
    """A TOML basic string."""
    out = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + "".join(c if c >= " " and c != "\x7f" else f"\\u{ord(c):04x}" for c in out) + '"'


# On Windows Codex's sandbox is off unless the config names one, and a command the sandbox would allow then asks
# for approval. The unelevated one (a restricted token) needs no administrator's setup and keeps the
# workspace-write policy a station runs with (codex-rs/core/README.md, 0.171.0).
WINDOWS_SANDBOX = "[windows]\nsandbox = \"unelevated\"\n"


def home_config(cwd: str, shell_path: str = "", platform: str | None = None) -> str:
    """The station's own `config.toml`: the marks of `not_trusted`, with `shell_path` the PATH its shell commands
    get, since a login shell orders PATH its own way, and on Windows the sandbox (WINDOWS_SANDBOX). Nothing else."""
    text = "".join(f"[projects.{_toml_text(folder)}]\ntrust_level = {_toml_text(mark['trust_level'])}\n\n"
                   for folder, mark in not_trusted(cwd).items())
    if shell_path:
        text += f"[shell_environment_policy.set]\nPATH = {_toml_text(shell_path)}\n"
    if on_windows(platform):
        text += ("\n" if text and not text.endswith("\n\n") else "") + WINDOWS_SANDBOX
    return text


def prepare_home(paths: CrewPaths, station: str, env=None, cwd: str = "", shell_path: str = "",
                 platform: str | None = None) -> Path:
    """Make the station's own Codex folder, link the person's login into it and write its `config.toml` anew:
    the folder the station works in (`cwd`) marked not trusted and, when given, the shell commands' PATH,
    nothing else. Dies when the person's login file does not hold a ChatGPT sign-in (check_login), or when the
    folder holds a login of its own where the link belongs."""
    login = check_login(env)
    home = station_home(paths, station)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    config = home / "config.toml"
    config.unlink(missing_ok=True)   # whatever a last run left: the folder never grows a setup of its own
    text = home_config(cwd, shell_path, platform)
    if text:
        fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    link = home / "auth.json"
    if link.is_symlink():
        if os.path.realpath(link) != str(login):
            link.unlink()
            link_login(login, link)
    elif link.exists():
        raise CrewError(f"{link} is a file of its own where the link to the person's Codex login belongs. It may hold "
                        f"a newer login than {login}: compare the two, remove it, then run this again.")
    else:
        link_login(login, link)
    return home


LINK_FIX = ("turn on Developer Mode (Settings, System, For developers), which lets programs make symbolic links, "
            "then run this again")


def link_login(login: Path, link: Path) -> None:
    """Make `link` a symbolic link to the person's login. Windows makes one only in Developer Mode or for an
    administrator; a hard link is no substitute, since Codex renews a login by replacing the file, which would
    part the station's copy from the person's (TR-1906). Dies with what to do when the link cannot be made."""
    try:
        os.symlink(login, link)
    except OSError as e:
        raise CrewError(f"cannot link {link} to the person's Codex login {login}: "
                        f"{e.strerror or type(e).__name__}. A station shares the person's login through that link: "
                        f"{LINK_FIX}.") from None


def clear_socket(station: str, sock: Path) -> None:
    """Make room for the station's socket. What Codex leaves at the path is a socket or, on macOS with 0.171.0,
    a link to one it keeps in a folder of its own under /tmp. One nothing listens on is removed (an app-server
    that was killed leaves its file behind; only the path in the crew home is removed, Codex replaces its own
    socket). Dies when something answers on it: the station is running."""
    try:
        mode = os.lstat(sock).st_mode
    except FileNotFoundError:
        return
    target = str(sock)
    if stat.S_ISLNK(mode):
        target = os.path.realpath(sock)
        try:
            mode = os.stat(target).st_mode
        except OSError:   # the link outlived its socket
            _unlink(sock)
            return
    if not stat.S_ISSOCK(mode):
        raise CrewError(f"{sock} is in the way of the socket of {station} and is not a socket; move it away, then "
                        "run this again")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect(target)
    except (ConnectionRefusedError, FileNotFoundError):
        _unlink(sock)
        return
    except OSError as e:
        raise CrewError(f"cannot tell whether {station} is running: {sock} gives {e}") from None
    finally:
        s.close()
    raise CrewError(f"{station} is running: its app-server answers on {sock}")


def _unlink(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def remove_socket(sock) -> None:
    """Remove the socket of an app-server that has ended: the path in the crew home and, where that is a link,
    the socket Codex kept elsewhere. A killed app-server removes neither, and a station that is never started
    again would leave its socket in /tmp for good."""
    target = os.path.realpath(sock) if os.path.islink(sock) else ""
    _unlink(sock)
    try:
        if target and stat.S_ISSOCK(os.lstat(target).st_mode):
            os.unlink(target)
    except OSError:
        pass


# ---------- the process ----------


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except (psutil.Error, OSError):
        return False


def _born(pid: int):
    """When the process started (seconds since 1970), which with its id says which process it is; None when
    it cannot be read."""
    try:
        return psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return None


def under(pid: int) -> list:
    """What runs under the process `pid` now, [psutil.Process]; [] when that cannot be read."""
    try:
        return psutil.Process(pid).children(recursive=True)
    except (psutil.Error, OSError):
        return []


def end_all(procs, grace: float = STOP_GRACE) -> None:
    """End the psutil processes `procs`: ask (on Windows that ends them), then end what is still there after
    `grace` seconds."""
    for p in procs:
        try:
            p.terminate()
        except (psutil.Error, OSError):
            pass
    _, left = psutil.wait_procs(procs, timeout=grace)
    for p in left:
        try:
            p.kill()
        except (psutil.Error, OSError):
            pass
    psutil.wait_procs(left, timeout=grace)


def stop(proc, sock: Path | None = None, token: Path | None = None, platform: str | None = None) -> None:
    """End an app-server this start began: ask, wait STOP_GRACE seconds, then end it. Its socket file goes
    with it, or its token file. On Windows what runs under it is ended too: nothing there ends a process's
    children with it, and through npm's codex.cmd the app-server itself runs under cmd.exe and node."""
    family = under(proc.pid) if on_windows(platform) else []
    try:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(STOP_GRACE)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(STOP_GRACE)
    except (OSError, subprocess.SubprocessError):
        pass
    if family:
        end_all(family)
    if sock is not None:
        remove_socket(sock)
    if token is not None:
        _unlink(token)


def _tail(path: Path, lines: int = 8) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def _mcp_names(wire: Wire) -> list:
    names, cursor = [], None
    for _ in range(50):
        page = wire.request("mcpServerStatus/list", {"cursor": cursor} if cursor else {})
        names += [str(row.get("name")) for row in page.get("data") or [] if isinstance(row, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return names


def _connect(sock, deadline: float, token: Path | None = None, peer=None) -> Wire:
    """A connection to the app-server on `sock` (a socket's path, or ws://127.0.0.1:PORT with its `token` file and
    the `peer` check every connection to it passes before the token goes out), tried again until `deadline`: the
    path can be there a moment before the app-server listens on it. A connection whose far end is not the
    app-server's (PeerError) is not tried again."""
    while True:
        try:
            return Wire(str(sock), token_file=None if token is None else str(token), peer=peer)
        except PeerError:
            raise
        except WireError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def without_token(address: str, timeout: float = 5, peer=None) -> str:
    """What the app-server on `address` (ws://127.0.0.1:PORT) answers a connection that brings no token: its
    status line ("HTTP/1.1 401 Unauthorized" when it checks tokens). `peer` checks first that the answer comes
    from the app-server (see owned_by). Dies when it cannot be asked."""
    port = ws_port(address)
    try:
        with socket.create_connection((LOOPBACK, port), timeout) as s:
            if peer is not None:
                peer(s)
            s.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET / HTTP/1.1\r\nHost: {LOOPBACK}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n" not in head:
                chunk = s.recv(4096)
                if not chunk:
                    break
                head += chunk
    except (OSError, WireError) as e:
        raise CrewError(f"cannot tell whether {address} refuses a connection without its token: {e}") from None
    return head.split(b"\r\n", 1)[0].decode("latin-1").strip() or "no answer"


def verify(station: str, sock, home: Path, allowed_mcp, deadline: float | None = None,
           token: Path | None = None, pid: int | None = None) -> None:
    """Check the app-server that came up on `sock` (its socket, or ws://127.0.0.1:PORT with its `token` file) is
    the station the launch asked for. Dies with what is wrong: no answer to `initialize` (by `deadline`, a
    time.monotonic() value; now when none is given), a socket others can reach or a port that answers without
    the token or is not the app-server's (`pid`, the process this start began: the token goes out only on a
    connection the app-server's own process holds, see owned_by), a Codex folder that is not the station's own, an
    MCP server the launch did not name, a notify program. Returns (pid, born) of the app-server's own process on a
    port, for the record; None on a socket."""
    peer = None
    if token is not None:
        if pid is None:
            raise CrewError(f"no app-server process was named for {sock}; its token is not sent")
        peer = owned_by(pid, ws_port(str(sock)))
    try:
        with _connect(sock, time.monotonic() if deadline is None else deadline, token, peer) as wire:
            if token is None:
                found = os.stat(sock)   # through the link, when the path is one
                mode = stat.S_IMODE(found.st_mode)
                if found.st_uid != os.getuid() or mode & 0o077:
                    raise CrewError(f"the socket of {station} is open to others (mode {mode:o}); it must be the owner's "
                                    "alone")
            else:
                said = without_token(str(sock), peer=peer)
                if " 401 " not in f"{said} ":
                    raise CrewError(f"the app-server of {station} on {sock} does not refuse a connection without its "
                                    f"token (it answers {said!r}); it must")
            hello = wire.initialize()
            runs_on = str(hello.get("codexHome") or "")
            if not runs_on or os.path.realpath(runs_on) != os.path.realpath(home):
                raise CrewError(f"{station} came up on the Codex folder {runs_on or '(not named)'}, not on its own "
                                f"({home}): it would load the person's own Codex setup")
            extra = sorted(n for n in _mcp_names(wire) if n not in set(allowed_mcp))
            if extra:
                raise CrewError(f"{station} loaded an MCP server its launch does not name ({', '.join(extra)}): a "
                                "station loads nothing of the person's account or setup")
            config = wire.request("config/read", {}).get("config")
            if isinstance(config, dict) and config.get("notify"):
                raise CrewError(f"{station} has a notify program configured: Codex would start it at the end of "
                                "each turn and hand it the prompt")
    except (WireError, OSError) as e:
        raise CrewError(f"the app-server of {station} did not answer as one: {e}") from None
    return None if peer is None else peer.server


_CLAUDE_MODEL = re.compile(r"^(claude-|opus|sonnet|haiku)", re.IGNORECASE)


def claude_model(model: str) -> bool:
    """Is `model` the name of a Claude model? The crew's settings file (crew.json) starts from a template
    that names them (opus, sonnet), and Codex takes none: measured on 0.171.0, a turn asked for `opus` fails
    with "The 'opus' model is not supported", while the station reads as started and at rest."""
    return bool(_CLAUDE_MODEL.match(str(model or "").strip()))


def without_claude_model(settings: dict) -> dict:
    """`settings` (a filled spec's) with a Claude model taken out of the conversation's start, and the effort
    that was chosen for that model with it: the station then runs on the model and effort Codex gives the
    account by default. Settings that name any other model, or none, come back as they are."""
    thread = settings.get("thread")
    if not isinstance(thread, dict) or not claude_model(thread.get("model")):
        return settings
    return {**{k: v for k, v in settings.items() if k != "effort"},
            "thread": {k: v for k, v in thread.items() if k != "model"}}


# On Windows a station has no `unified_exec` (TR-1906): Codex runs its commands with the shell tool, whose standard
# input is closed, and gives it no `write_stdin` to type into one later. Elsewhere the guard closes a command's
# input with a shell line (codex_guard.CLOSE_STDIN) that PowerShell, Codex's shell on Windows, does not run.
WINDOWS_FLAGS = ("--disable", "unified_exec")

# A headers helper as a POSIX shell writes it, `NAME=VALUE command ...` (runtime_codex.MCP_HELPER).
_ENV_FIRST = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)=("[^"]*"|[^\s"]+)\s+(\S.*)', re.DOTALL)


def for_cmd(helper: str) -> str:
    """A headers helper `NAME=VALUE command ...` as cmd.exe runs it: `set "NAME=VALUE"&& command ...`. On Windows
    Codex 0.171.0 runs a helper through `cmd.exe /Q /D /C`, where the first form is not a command (TR-1906).
    Anything else is given back as it is."""
    m = _ENV_FIRST.fullmatch(helper.strip())
    if not m:
        return helper
    name, value, rest = m.groups()
    return f'set "{name}={value.strip(chr(34))}"&& {rest}'


def plan(spec: dict, values: dict, tares_bin: str = "", platform: str | None = None) -> dict:
    """What a Codex station starts with, from the cell's spec and not started: {runtime, args, env, settings}
    with every placeholder filled from `values`, and FACTORY_TARES when `tares_bin` is given. A Claude model's
    name is not handed to Codex (see without_claude_model). On Windows an MCP server's headers helper is written
    for cmd.exe (for_cmd), and the app-server starts without `unified_exec` (WINDOWS_FLAGS). `otel`, `otel_file` and `mcp` are there and empty, the shape `launch.launch_plan`
    gives for Claude Code. `platform` is for tests ("win32")."""
    from ..integrations.runtime import fill_placeholders
    env = fill_placeholders(spec["env"], values)
    if tares_bin:
        env["FACTORY_TARES"] = tares_bin
    args = fill_placeholders(spec["command"], values)
    if on_windows(platform) and "unified_exec" not in args:
        args = [*args, *WINDOWS_FLAGS]
    settings = without_claude_model(fill_placeholders(spec["settings"], values))
    servers = settings.get("mcp_servers")
    if on_windows(platform) and isinstance(servers, dict):
        settings = {**settings, "mcp_servers": {
            name: {**server, "http_headers_helper": for_cmd(server["http_headers_helper"])}
            if isinstance(server, dict) and isinstance(server.get("http_headers_helper"), str) else server
            for name, server in servers.items()}}
    return {"runtime": RUNTIME, "args": args, "env": env, "settings": settings, "otel": {}, "otel_file": {},
            "mcp": {}}


def fingerprint(plan: dict, kit: str = "") -> str:
    """One number for what a station is started with (its arguments, environment, settings and kit): a
    restart compares it with the one recorded at the start to tell whether anything changed. PATH and the
    commit identity are left out: PATH follows whichever process composes the plan, and the identity is
    missing from a plan made while the token endpoint cannot be asked."""
    from .client import cksum
    from .github_access import IDENTITY_VARS
    env = plan.get("env")
    if isinstance(env, dict):
        env = {k: v for k, v in env.items() if k != "PATH" and k not in IDENTITY_VARS}
    text = state.dumps_compact([plan.get("args"), env, plan.get("settings"), kit])
    return str(cksum(text.encode("utf-8")))


def _spawn(station: str, argv: list, log: Path, cwd: str, env: dict, platform: str | None = None):
    """Start `argv` detached, its output appended to `log`: in a session of its own on macOS and Linux; on Windows
    in a process group of its own (a Ctrl+C in the person's console does not reach it) with a console nobody sees,
    which the commands it runs share, so none of them opens a window."""
    tries: list = [{"start_new_session": True}]
    if on_windows(platform):
        flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        # out of a job that would end it with this command (a terminal or an editor may run one), where the job
        # lets it go; one that does not refuses the start, which is then made inside it
        tries = [{"creationflags": flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)},
                 {"creationflags": flags}]
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        for n, kwargs in enumerate(tries, 1):
            try:
                return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, cwd=cwd, env=env,
                                        **kwargs)
            except OSError as e:
                if n == len(tries):
                    raise CrewError(f"could not start {station}: {e}") from None
    finally:
        os.close(fd)


def _tcp(pid: int) -> list:
    """(process, TCP socket) for the process `pid` and those under it; [] when that cannot be read."""
    try:
        top = psutil.Process(pid)
        procs = [top, *top.children(recursive=True)]
    except (psutil.Error, OSError):
        return []
    found = []
    for p in procs:
        try:
            found += [(p, c) for c in (getattr(p, "net_connections", None) or p.connections)(kind="tcp")]
        except (psutil.Error, OSError):   # psutil 6 renamed connections to net_connections
            continue
    return found


def listens(pid: int, port: int) -> bool:
    """Does the process `pid`, or one under it, listen on `port` of 127.0.0.1? It tells when an app-server is
    ready. It does not tell who answers a connection made after it (owned_by does)."""
    return any(c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port and c.laddr.ip == LOOPBACK
               for _, c in _tcp(pid))


def holder(pid: int, port: int, near):
    """The process that holds the far end of the connection this process made from `near` ((ip, port), its own
    end) to `port` of 127.0.0.1: `pid` itself or one under it, as psutil.Process; None when none of them does.
    While the near end is open no other connection has these two ends, so the process that holds the far one is
    the one this connection talks to."""
    for p, c in _tcp(pid):
        if (c.laddr and c.raddr and c.laddr.ip == LOOPBACK and c.laddr.port == port and c.raddr.ip == near[0]
                and c.raddr.port == near[1]):
            return p
    return None


class Owner:
    """The check a connection to the app-server started as `pid` on `port` passes before its token goes out (Wire's
    `peer`, and without_token's; owned_by makes one): PeerError unless the app-server's own process holds the
    connection's far end. Which process that is: `server`, (pid, born) as the start recorded it. At the start
    itself nothing is recorded yet, and nothing runs under `pid` but the app-server and what started it (npm's
    codex.cmd and node, or a launcher): then the first process of `pid` and those under it found holding a far end
    is the app-server's own, kept in `server` for the record and for the check's later calls. Later the commands a
    station runs are under `pid` too, and on Windows one of them could bind a port in use and take a connection:
    it is never the recorded process. A port that was the app-server's when it was looked at can be another
    program's by the time a connection is made (the app-server ended and the program took the port): asking the
    connection itself leaves no such gap. An app-server takes a connection a moment after it is made, so its end
    is looked for until `wait` seconds."""

    def __init__(self, pid: int, port: int, wait: float = PEER_WAIT, sleep=time.sleep, server=None):
        self.pid, self.port, self.wait, self.sleep = pid, port, wait, sleep
        self.server = tuple(server) if server else None

    def __call__(self, sock) -> None:
        near = sock.getsockname()[:2]
        end_at = time.monotonic() + self.wait
        while True:
            p = holder(self.pid, self.port, near)
            if p is not None:
                found = (p.pid, _born(p.pid))
                if self.server is None:
                    self.server = found
                    return
                if found == self.server:
                    return
            if time.monotonic() >= end_at:
                whose = (f"pid {self.pid} does not hold it" if self.server is None
                         else f"its process {self.server[0]} does not hold it")
                raise PeerError(f"the connection to {LOOPBACK}:{self.port} is not the app-server's ({whose}): "
                                "another program has the port, and the token was not sent")
            self.sleep(0.02)


def owned_by(pid: int, port: int, wait: float = PEER_WAIT, sleep=time.sleep, server=None) -> Owner:
    """An Owner check for the app-server started as `pid` on `port`: with `server`, (pid, born) of its own process
    as the start recorded it (reach); without, at the start (verify), which finds and keeps it."""
    return Owner(pid, port, wait, sleep, server)


def _ready(proc, sock, address: str) -> bool:
    """Is the app-server's endpoint there: its socket's path, or its port, which it listens on itself?"""
    if sock is not None:
        return os.path.lexists(sock)
    return listens(proc.pid, ws_port(address))


def _wait_ready(proc, sock, address: str, deadline: float, sleep=time.sleep):
    """Wait until the app-server's endpoint is there or `deadline` passes: None then, or the exit code of an
    app-server that ended first."""
    while not _ready(proc, sock, address):
        code = proc.poll()
        if code is not None:
            return code
        if time.monotonic() > deadline:
            return None
        sleep(0.1)
    return None


def _put_back(paths: CrewPaths, station: str, before) -> None:
    """The station's row as it was before a start that did not succeed (no row when it had none)."""
    data = state.stations_load(paths)
    if before is None:
        data.pop(station, None)
    else:
        data[station] = before
    state.write_json(paths.stations, data)


def start(client, station: str, plan: dict, cwd: str, prompt: str, row: dict, *, drop_env=(), codex: str | None = None,
          sleep=time.sleep, platform: str | None = None) -> None:
    """Start the station's app-server, record it and hand it its first prompt (see the module's note for the
    steps). `plan` is `launch.launch_plan`'s answer for the Codex runtime. `row` is what the caller records of
    a station whatever its runtime (role, parent, project, repo, cwd, model, effort, settings, kit, plugin,
    grants, sessionId: the conversation to carry on, "" for a new one). `prompt` may be "" for a station
    that is to get no turn yet. `drop_env` names variables of this process the station must not inherit.
    Dies (CrewError) for anything that stops a start; an app-server that came up wrong, or would not take
    its prompt, is stopped first and the station's record is left as it was. `platform` is for tests ("win32"):
    on Windows the start is refused before anything is written, the last of the checks that refuse it earlier."""
    refuse_windows(platform, client.env)
    from . import codex_station   # here: it imports this module
    from .github_access import shell_path
    paths = client.paths
    codex = native(codex or codex_bin(client.env), platform)
    version = check_version(codex_version(codex), lambda text: print(f"  note: {text}", file=sys.stderr))
    paths.stations_dir.mkdir(parents=True, exist_ok=True)
    port = transport(platform, client.env) == PORT
    # a port leaves no file to find a running app-server by, so its record is asked: on a port now, or then
    if (port or codex_station.info(paths, station).get("listen")) and codex_station.is_alive(paths, station):
        raise CrewError(f"{station} is running: its app-server, pid {codex_station.info(paths, station).get('pid')}, "
                        "has not ended")
    if port:
        sock, token = None, token_path(paths, station)
    else:
        sock, token = socket_path(paths, station), None
        check_socket_path(station, sock)
        clear_socket(station, sock)
    home = prepare_home(paths, station, client.env, cwd or paths.raw,   # the folder its conversations start in
                        shell_path(plan["env"]), platform)
    if token is not None:
        write_token(token)

    env = {k: v for k, v in os.environ.items() if k not in drop_env}
    env.update({k: str(v) for k, v in plan["env"].items()})
    for k in LOGIN_ENV:   # Codex would sign in with them ahead of the login file (TR-1854)
        env.pop(k, None)
    log = paths.station_file(station, "codex.log")
    deadline = time.monotonic() + READY_TIMEOUT
    address, tries = "", PORT_TRIES if port else 1
    for tried in range(1, tries + 1):   # a port another program took meanwhile ends the app-server at once
        args = plan["args"]
        if port:
            address = f"ws://{LOOPBACK}:{free_port()}"
            args = on_port(args, address, token)
        proc = _spawn(station, [codex, *args], log, cwd, env, platform)
        code = _wait_ready(proc, sock, address, deadline, sleep)
        if code is None:
            break
        if tried == tries:
            print(_tail(log), file=sys.stderr)
            if token is not None:
                _unlink(token)
            raise CrewError(f"could not start {station}: codex app-server ended at once (exit {code}); see {log}")
    if time.monotonic() > deadline and not _ready(proc, sock, address):
        stop(proc, sock, token, platform)
        raise CrewError(f"could not start {station}: its app-server did not open {sock or address} in {READY_TIMEOUT} s; "
                        f"see {log}")
    try:
        server = verify(station, sock or address, home, (plan["settings"].get("mcp_servers") or {}).keys(),
                        deadline, token, proc.pid)
    except CrewError:
        stop(proc, sock, token, platform)
        raise

    before = state.stations_load(paths).get(station)
    where = ({"socket": str(sock)} if sock is not None
             else {"listen": address, "token_file": str(token), "server_pid": server[0], "server_born": server[1]})
    state.stations_put(station, {
        **row, "runtime": RUNTIME, "id": "", "status": "active", "startedAt": state.utc_stamp(),
        "codex": {"pid": proc.pid, "born": _born(proc.pid), "version": version, **where,
                  "home": str(home), "log": str(log), "launched": fingerprint(plan, str(row.get("kit") or ""))}}, paths)
    if prompt:
        try:
            got = codex_station.hand(paths, station, prompt, fresh=not row.get("sessionId"))
        except GuardOffError as e:   # already stopped; the row as it was, marked, so the watch leaves it down
            stop(proc, sock, token, platform)
            _put_back(paths, station, before)
            codex_station.mark_off(paths, station, e.why, e.turn)
            raise
        except NeverComparedError as e:   # the row as it was, with the conversation marked: only a person gives it up
            stop(proc, sock, token, platform)
            _put_back(paths, station, before)
            codex_station.mark_unverified(paths, station, e.thread, f"its conversation cannot be loaded ({e.why})",
                                          event=False)   # `hand` recorded the event; the row was put back since
            raise
        except CrewError:
            stop(proc, sock, token, platform)
            _put_back(paths, station, before)
            raise
        if got["replaced"]:
            print(f"  note: the last conversation of {station} could not be carried on; it starts a new one",
                  file=sys.stderr)
    state.event("started", station, f"codex {version}, pid {proc.pid}", paths=paths)
    print(f"  \u2713 started {station} on Codex {version} ({row.get('model') or 'its default model'}, "
          f"{row.get('effort') or 'its default effort'})", file=sys.stderr)
