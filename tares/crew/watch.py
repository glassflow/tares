"""The watch: a detached background loop, its pid file and its stop file (TR-958).

Port of these functions from the old bash crew (removed in TR-975): cmd_watch (the loop skeleton), nap, watch_pid, start_watch
and stop_watch. What the loop does each round (revive a stopped station, regrant, wake an idle one, pace, move onto
an updated plugin) is not here: those steps are separate tickets, and each registers itself with `register` when it
lands (revive, regrant and idle_wake have: `tares/crew/watch_revive.py`, `regrant.py`, `idle_wake.py`; the Claude Code
move of the updates step has: `cc_update.py`). Every step not yet registered falls back to nothing.

Standard library plus the crew modules and psutil (no fastapi or daemon).

How the watch runs
  * start() launches it detached, so closing the terminal or quitting the app does not end it: a new session on
    Mac and Linux (`start_new_session`), `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` with `pythonw.exe` (no
    console window) on Windows. It gets the environment, and so the PATH, of the process that started it.
  * The pid file `watch.pid` holds the pid alone, as bash's does, so the bash `watch_pid`, `crew down` and
    doctor read it. A second file, `watch.pid.meta`, holds `<pid> <create time> <engine>` on one line: the
    process's create time (seconds since the epoch) and the engine that runs it (`python`; a meta file
    written before the bash crew was removed may say `bash`). The meta file is used only while its pid is the
    pid file's; a pid file with no meta (the old bash watch's) has no create time and no engine.
  * A process is the watch only when its pid is alive, its command line has `crew watch`, and its create time is
    the one in the meta file (when there is one). After a reboot a pid is reused by some other process: the
    create time differs, and the pid file is ignored.
  * stop() asks the loop to stop with a stop file (`watch.stop`) instead of a signal, which means the same on
    every platform. The loop looks for the file at the start of each round and on every tick of its nap. Only when
    the process is still there after a timeout is it terminated, and killed if it ignores that. A watch that does
    not read the stop file (an old bash watch, or a pid file with no engine line, both from before the upgrade)
    is terminated at once, as before.

Differences from bash
  * The bash watch is stopped with `kill`; this one first gets a chance to finish its round and clean up.
  * A meta file next to the pid file has the create time and the engine.
  * The loop leaves on a stop file, and on SIGTERM where the platform has it, removing its pid file and stop file.
  * Only the steps registered so far run; see above.
  * When the kit step sees the plugin updated, `restart_self` runs the watch again on the new code: `os.execve` where
    the platform has it (same pid, same pid file), a new detached watch on Windows (untested there, TR-946).

Untested on real Windows (TR-946 is deferred): the creation flags, `pythonw.exe` and the launcher case below.
On Windows a venv's `python.exe` starts the real interpreter as a child, so `Popen.pid` is the launcher's; the
loop then writes its own pid over the launcher's in the pid file (`claim_pidfile`, tried at the start of every
round, in case it ran before start() had written the file).
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time

import psutil

from . import locks, state
from .errors import CrewError
from .paths import ME, CrewPaths

PID_FILE = "watch.pid"
META_FILE = "watch.pid.meta"
LOG_FILE = "watch.log"
STOP_FILE = "watch.stop"

DEFAULT_INTERVAL = 180      # seconds between rounds, as bash's FACTORY_WATCH_INTERVAL
DEFAULT_POLL = 5.0          # seconds between ticks of a nap, as bash's FACTORY_ASK_POLL
MIN_POLL = 0.05             # a loop that polls a file must pause: see the Windows replace retries in state
DEFAULT_STOP_TIMEOUT = 30.0  # seconds a stop file may wait before the process is terminated
TERMINATE_WAIT = 3.0        # seconds a terminated watch has before it is killed
IDENTITY_SLACK = 1.0        # seconds the create time in the pid file may differ from the process's own

WATCH_USAGE = "usage: tares factory crew watch [--once] [--interval <seconds>]"
RESTART_USAGE = "usage: tares factory crew watch --restart [--if-running] [--only-under <folder>] [--json]"
RESTART_FLAGS = ("--restart", "--if-running", "--only-under", "--json")

# What a round does, in this order. A later ticket registers the function for its name.
# "codex" (a Codex crew's own round, TR-1593) comes first: it records what each station did before any other
# step can start another turn, and does nothing for a crew on Claude Code.
STEP_NAMES = ("codex", "revive", "copilot", "mail", "regrant", "idle_wake", "pace", "updates", "docker", "strays")
# What a nap does on each of its ticks (the readings the Crew page asks for, TR-967).
TICK_NAME = "readings"
# What a nap also does on each tick: look for a desk answer, so the orchestrator hears it at once.
CONSOLE_TICK_NAME = "console"
# What a round does before its first step: bash reads the pace at the top of a round (TR-1157).
ROUND_NAME = "round_start"

_STEPS: dict = {}


def register(name: str, fn) -> None:
    """Give the watch the function for a step: fn(paths) is called once a round (the readings step: once a
    tick of the nap). A name that is not a step is refused, so a typo does not silently do nothing."""
    if name not in STEP_NAMES and name not in (TICK_NAME, CONSOLE_TICK_NAME, ROUND_NAME):
        raise ValueError(f"no watch step called {name!r}")
    _STEPS[name] = fn


def unregister(name: str) -> None:
    _STEPS.pop(name, None)


def _idle_wake_step(paths: CrewPaths) -> None:
    from . import idle_wake   # here, not at the top: lifecycle imports this module and idle_wake imports lifecycle
    idle_wake.step(paths)


register("idle_wake", _idle_wake_step)   # TR-961


def _console_tick(paths: CrewPaths) -> None:
    from . import idle_wake
    idle_wake.console_tick(paths)


register(CONSOLE_TICK_NAME, _console_tick)


def _updates_step(paths: CrewPaths) -> None:
    """The kit part of the round (TR-965), then the Claude Code part: bash moves one station in a round, onto a new
    kit or a new Claude Code, and the kit comes first. A kit part that fails does not stop the Claude Code part."""
    from . import cc_update, kit   # here, not at the top: they import crew modules that import this one
    upgraded = False
    try:
        upgraded = kit.step(paths)
    except Exception as e:
        _say(f"the kit step failed: {type(e).__name__}: {e}")
    cc_update.step(paths, kit_upgraded=upgraded)


register("updates", _updates_step)  # TR-963


def _say(msg: str) -> None:
    print(f"{ME}: {msg}", file=sys.stderr, flush=True)


def _note(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------- the pid file ----------


def _num(text: str):
    try:
        return float(text)
    except ValueError:
        return None


def read_pidfile(paths: CrewPaths):
    """(pid, create_time or None, engine or "") from the pid file and its meta file; None when there is no
    usable pid file. A meta file that names another pid (bash rewrote the pid file) is ignored."""
    try:
        lines = state.read_text(paths.home / PID_FILE).split()
    except OSError:
        return None
    if not lines:
        return None
    try:
        pid = int(lines[0])
    except ValueError:
        return None
    try:
        meta = state.read_text(paths.home / META_FILE).split()
    except OSError:
        meta = []
    if len(meta) >= 3 and meta[0] == str(pid):
        return pid, _num(meta[1]), meta[2]
    return pid, None, ""


def write_pidfile(paths: CrewPaths, pid: int, created: float, engine: str) -> None:
    """The meta file first, so a reader that sees the new pid also finds what goes with it."""
    state.atomic_write_text(paths.home / META_FILE, f"{pid} {created:.3f} {engine}\n")
    state.atomic_write_text(paths.home / PID_FILE, f"{pid}\n")


def remove_pidfile(paths: CrewPaths) -> None:
    _unlink(paths.home / PID_FILE)
    _unlink(paths.home / META_FILE)


def _unlink(path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def is_the_watch(pid: int, created) -> bool:
    """Does this pid name the watch we started: alive, a command line with `crew watch`, and (when the pid file
    has one) the create time we wrote down. A reused pid fails the last two."""
    if not locks.pid_alive(pid):
        return False
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if "crew watch" not in " ".join(proc.cmdline()):
            return False
        return created is None or abs(proc.create_time() - created) <= IDENTITY_SLACK
    except (psutil.Error, OSError, SystemError):   # psutil on macOS can leak SystemError
        return False


def running_pid(paths: CrewPaths):
    """The pid of the background watch when it runs, else None."""
    row = read_pidfile(paths)
    if row is None or not is_the_watch(row[0], row[1]):
        return None
    return row[0]


def claim_pidfile(paths: CrewPaths) -> None:
    """If the pid file names this process's parent (a Windows venv launcher), name this process instead."""
    row = read_pidfile(paths)
    if row is None or row[0] == os.getpid():
        return
    try:
        me = psutil.Process()
        if me.ppid() != row[0]:
            return
        write_pidfile(paths, me.pid, me.create_time(), row[2] or "python")
    except (psutil.Error, OSError, SystemError):   # psutil on macOS can leak SystemError
        return


def stop_requested(paths: CrewPaths) -> bool:
    return (paths.home / STOP_FILE).exists()


# ---------- start and stop ----------


def _watch_command(env: dict) -> tuple:
    """(argv, engine): the command that runs the watch, always the Python one."""
    exe = sys.executable
    if os.name == "nt":
        gui = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(gui):
            exe = gui   # no console window
    return [exe, "-m", "tares.crew", "crew", "watch"], "python"


def _spawn(paths: CrewPaths, argv: list, env: dict) -> tuple:
    """Run `argv` detached from this process, its output in the watch log: (pid, create time)."""
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    else:
        kwargs["start_new_session"] = True
    with open(paths.home / LOG_FILE, "ab") as out:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                env=env, **kwargs)
    try:
        return proc.pid, psutil.Process(proc.pid).create_time()
    except (psutil.Error, OSError, SystemError):   # psutil on macOS can leak SystemError
        raise CrewError("the watch stopped as it started; see " + paths.shown(LOG_FILE))


def restart_self(paths: CrewPaths, interval: float, env: dict | None = None) -> None:
    """The plugin was updated: run the watch again on the new code (bash: `exec watch --interval`). Where the platform
    has exec, this process becomes the new watch (same pid, same pid file). On Windows there is none: a new watch is
    started, takes over the pid file, and this one leaves. Does not return. Untested on real Windows (TR-946)."""
    env = dict(os.environ if env is None else env)
    argv, engine = _watch_command(env)
    argv = [*argv, "--interval", f"{interval:g}"]
    if os.name == "nt":
        pid, created = _spawn(paths, argv, env)
        write_pidfile(paths, pid, created, engine)   # the pid file names the new watch, so this one's exit leaves it alone
        raise SystemExit(0)
    sys.stdout.flush()
    sys.stderr.flush()
    held = locks.release_for_exec()   # exec runs no atexit: a station lock this image holds would stay, named for the same pid
    try:
        os.execve(argv[0], argv, env)
    except OSError:   # this watch keeps running, so it keeps the locks it held
        locks.retake_locks(held)
        raise


def start(paths: CrewPaths, env: dict | None = None, *, note=None) -> None:
    """Start the watch in the background, unless it already runs (or FACTORY_NO_WATCH is set)."""
    env = dict(os.environ if env is None else env)
    note = note or _note
    if env.get("FACTORY_NO_WATCH"):
        return
    pid = running_pid(paths)
    if pid is not None:
        note(f"  ✓ the watch keeps the crew alive (already running, pid {pid})")
        return
    argv, engine = _watch_command(env)
    _unlink(paths.home / STOP_FILE)   # a stop asked for the watch that ran before is not for this one
    proc_pid, created = _spawn(paths, argv, env)
    write_pidfile(paths, proc_pid, created, engine)
    note(f"  ✓ started the watch, which revives any station that stops (log: {paths.shown(LOG_FILE)})")


def _gone(pid: int, created) -> bool:
    return not is_the_watch(pid, created)


def _wait_gone(pid: int, created, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        if _gone(pid, created):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)


def stop(paths: CrewPaths, say, timeout: float | None = None, env: dict | None = None) -> None:
    """Stop the background watch and drop its pid file. A pid file that names nothing running is just removed.
    A Python watch is asked with the stop file and given `timeout` seconds (FACTORY_WATCH_STOP_TIMEOUT, else 30)
    to finish its round; then it is terminated, and killed if it is still there. Any other watch is terminated at
    once. `env` is where FACTORY_WATCH_STOP_TIMEOUT is read (default os.environ). A process that is already gone,
    or that may not be stopped, is left as it is."""
    row = read_pidfile(paths)
    if row is None or not is_the_watch(row[0], row[1]):
        remove_pidfile(paths)
        return
    pid, created, engine = row
    if timeout is None:
        try:
            timeout = float((os.environ if env is None else env).get("FACTORY_WATCH_STOP_TIMEOUT", DEFAULT_STOP_TIMEOUT))
        except ValueError:
            timeout = DEFAULT_STOP_TIMEOUT
    stopped = False
    if engine == "python":
        state.atomic_write_text(paths.home / STOP_FILE, "stop\n")
        stopped = _wait_gone(pid, created, timeout)
    if not stopped:
        try:
            proc = psutil.Process(pid)
            # On Windows the pid may be a venv launcher whose child is the real loop: end both.
            kids = proc.children(recursive=True) if os.name == "nt" else []
            for p in [proc, *kids]:
                with contextlib.suppress(psutil.Error, OSError):
                    p.terminate()
            if not _wait_gone(pid, created, TERMINATE_WAIT):
                for p in [proc, *kids]:
                    with contextlib.suppress(psutil.Error, OSError):
                        p.kill()
                _wait_gone(pid, created, TERMINATE_WAIT)
        except (psutil.Error, OSError, SystemError):   # psutil on macOS can leak SystemError
            pass
    if not _gone(pid, created):   # refused (access denied): it runs, so its pid file stays and we say so
        say(f"could not stop the watch (pid {pid}); its pid file is left as it is")
        return
    _unlink(paths.home / STOP_FILE)
    remove_pidfile(paths)
    say("stopped the watch")


# ---------- the loop ----------


# What a round does for a crew on GitHub Copilot CLI (TR-1882): it looks at each station's server and controller
# and brings back what is missing, it takes what a station asks to the desk and the person's answer back, with
# the station's grants kept current ("copilot", TR-1884), it sends what each station did to Tares (the same step,
# TR-1885), it carries the messages its stations send each other (the same step, TR-1886: `copilot_mail`) and
# paces the crew by the Copilot account's quota ("pace", TR-1885), and it cleans up as for any crew. It wakes a
# station when Tares shows it work ("idle_wake", TR-1889: a ready ticket, a PR to review, a verdict, a takeover,
# a desk answer), as on Codex: the wake is handed as the station's next turn (lifecycle._restart_copilot), never
# into a turn it is in. The other steps read Claude Code's or Codex's own state (regrants, Codex's mail,
# updates, the readings of a tick) and are not run until Copilot has each (TR-1883).
COPILOT_STEPS = ("revive", "copilot", "idle_wake", "pace", "docker", "strays")


def _on_copilot(paths: CrewPaths) -> bool:
    from . import proc   # here, not at the top: proc imports launch, which imports the pace, which imports this
    try:
        return proc.crew_on_copilot(paths)
    except Exception:   # a crew home that cannot be read is no Copilot crew's
        return False


def run_steps(paths: CrewPaths) -> None:
    """One round: each registered step in order. A step that raises is reported and the round goes on, so one
    broken step does not end the watch. A crew on GitHub Copilot CLI runs COPILOT_STEPS only."""
    only = COPILOT_STEPS if _on_copilot(paths) else None
    start = _STEPS.get(ROUND_NAME)
    if start is not None and only is None:
        try:
            start(paths)
        except Exception as e:
            _say(f"the {ROUND_NAME} step failed: {type(e).__name__}: {e}")
    for name in STEP_NAMES:
        fn = _STEPS.get(name)
        if fn is None or (only is not None and name not in only):
            continue
        try:
            fn(paths)
        except Exception as e:   # a bug in a step must not end the watch
            _say(f"the {name} step failed: {type(e).__name__}: {e}")


def nap(paths: CrewPaths, seconds: float, poll: float = DEFAULT_POLL, *, sleep=time.sleep) -> bool:
    """Wait `seconds` out, serving readings and looking for the stop file on every tick. True when asked to stop."""
    poll = max(poll, MIN_POLL)
    end = time.monotonic() + seconds
    ticks = not _on_copilot(paths)   # the ticks read Claude Code's sessions: none on a Copilot crew (COPILOT_STEPS)
    while time.monotonic() < end:
        if stop_requested(paths):
            return True
        if not ticks:
            sleep(min(poll, max(0.0, end - time.monotonic())))
            continue
        fn = _STEPS.get(TICK_NAME)
        if fn is not None:
            try:
                fn(paths)
            except Exception as e:
                _say(f"the {TICK_NAME} step failed: {type(e).__name__}: {e}")
        fn = _STEPS.get(CONSOLE_TICK_NAME)
        if fn is not None:
            try:
                fn(paths)
            except Exception as e:
                _say(f"the {CONSOLE_TICK_NAME} step failed: {type(e).__name__}: {e}")
        sleep(min(poll, max(end - time.monotonic(), 0)))
    return stop_requested(paths)


class Loop:
    """How the running loop was asked to go (bash's ONCE and INTERVAL), for the steps that need it: the kit step
    restarts the watch on new code after the same interval, and never in a --once run."""

    def __init__(self):
        self.once = False
        self.interval = float(DEFAULT_INTERVAL)


LOOP = Loop()


def watch(paths: CrewPaths, interval: float, once: bool = False, poll: float = DEFAULT_POLL) -> None:
    """The loop: a round of steps, then a nap, until a stop file shows or SIGTERM comes."""
    LOOP.once, LOOP.interval = once, interval
    if once:
        run_steps(paths)
        return
    try:
        while not stop_requested(paths):
            claim_pidfile(paths)   # every round: the first try may have run before start() wrote the file
            run_steps(paths)
            if nap(paths, interval, poll):
                break
        _say("the watch was asked to stop; leaving")
    finally:
        row = read_pidfile(paths)
        if row is None or row[0] == os.getpid():   # a stop file or pid file that is another watch's stays
            _unlink(paths.home / STOP_FILE)
        if row is not None and row[0] == os.getpid():
            remove_pidfile(paths)


def _on_term(signum, frame):
    raise SystemExit(0)   # leave through the loop's finally, so the pid file goes


def _say_unreadable_settings(paths: CrewPaths, env: dict) -> None:
    """Bash's prime asks Tares for the crew settings before the watch starts and, when it can't read them, says why
    (TR-1171). Say the same, once, on stderr; the rounds go on with what each step can do without them. A Tares
    that does not answer at all is left to the steps, as before."""
    from .client import TaresClient   # here, not at the top: the client imports crew modules that import this one
    if not paths.crew_cfg.is_file():
        return
    with TaresClient(paths, env) as client:
        if not client.tares_on():
            return
        try:
            client.crew_settings()
        except CrewError as e:
            print(e.line, file=sys.stderr, flush=True)


def _under(path: str, folder: str) -> bool:
    """Is `path` the folder itself or inside it: case-insensitive on Windows. It counts when the path as written or
    with its links resolved is inside the folder as written or resolved (a venv's python links outside the venv)."""
    def forms(p: str) -> set:
        return {os.path.normcase(os.path.abspath(p)), os.path.normcase(os.path.realpath(p))}
    for f in forms(folder):
        base = f.rstrip(os.sep) + os.sep
        if any(x == f or x.startswith(base) for x in forms(path)):
            return True
    return False


def _program_paths(proc) -> list:
    """The program paths of one process: its own executable, then the first word of its command line."""
    out: list = []
    for get in (proc.exe, lambda: proc.cmdline()[0]):
        with contextlib.suppress(psutil.Error, OSError, IndexError, SystemError):
            out.append(get())
    return [p for p in out if p]


def _watch_executables(pid: int) -> list:
    """The program paths of the watch: its process's own executable, then the first word of its command line
    when that is an absolute path (a relative one is dropped, not resolved; a venv's python is a link to the base one on
    macOS and Linux, so the resolved path alone would miss it), then
    the same two of its parent when that is a `crew watch` launcher. A Windows venv's python.exe is a launcher
    that runs the base interpreter as the loop (a uv venv on 3.12 does), so the loop alone never names the venv."""
    out: list = []
    try:
        proc = psutil.Process(pid)
        out = _program_paths(proc)
        with contextlib.suppress(psutil.Error, OSError, SystemError):
            parent = psutil.Process(proc.ppid())
            if (parent.pid != pid and "crew watch" in " ".join(parent.cmdline())
                    and parent.create_time() <= proc.create_time()):   # a reused pid is younger than the watch
                out += _program_paths(parent)
    except (psutil.Error, OSError, SystemError):
        pass
    return [p for p in out if os.path.isabs(p)]   # a bare name would be read against the caller's folder by _under


def restart_watch(paths: CrewPaths, env: dict, *, if_running: bool = False, only_under: str = "") -> dict:
    """Stop the background watch and start a new one, touching no station. The `watch` object of the JSON document:
    action `restarted`, `started`, `none_running` or `other_install` (then with the `executable` that runs it)."""
    pid = running_pid(paths)
    if pid is None:
        if if_running:
            return {"action": "none_running"}
        action = "started"
    else:
        if only_under:
            exes = _watch_executables(pid)
            if not any(_under(e, only_under) for e in exes):
                return {"action": "other_install", "executable": exes[0] if exes else "unknown"}
        if env.get("FACTORY_NO_WATCH"):
            raise CrewError(f"FACTORY_NO_WATCH is set, so a new watch would not start: the running watch (pid {pid}) is left alone")
        said: list = []
        stop(paths, said.append, env=env)
        if running_pid(paths) is not None:
            raise CrewError(said[0] if said else f"could not stop the watch (pid {pid})")
        action = "restarted"
    start(paths, env, note=lambda m: None)
    new_pid = running_pid(paths)
    if new_pid is None:
        why = "FACTORY_NO_WATCH is set" if env.get("FACTORY_NO_WATCH") else "see " + paths.shown(LOG_FILE)
        raise CrewError(f"the watch did not start: {why}")
    return {"action": action, "pid": new_pid}


def _restart_line(doc: dict) -> str:
    action = doc["action"]
    if action == "none_running":
        return "no watch is running"
    if action == "other_install":
        return f"the watch runs from another install ({doc['executable']}): left alone"
    return f"watch {action}, pid {doc['pid']}"


def _cmd_restart(args: list, env: dict) -> int:
    from . import contract   # here, not at the top: contract is only needed by this branch
    as_json = contract.wants_json(args)
    if_running, only_under, restart = False, "", False
    rest = list(args)
    problem = ""
    while rest and not problem:
        a = rest.pop(0)
        if a == "--restart":
            restart = True
        elif a == "--if-running":
            if_running = True
        elif a == "--json":
            pass
        elif a == "--only-under" and rest and rest[0].strip() and not rest[0].startswith("--"):
            only_under = rest.pop(0)
        elif a == "--only-under":
            problem = "--only-under needs a folder"
        else:
            problem = f"unknown option {a}"
    if not problem and not restart:
        problem = "--if-running, --only-under and --json go with --restart"
    if problem:
        if as_json:
            contract.fail("usage", f"{RESTART_USAGE}: {problem}", contract.EXIT_USAGE)
        print(f"{RESTART_USAGE}: {problem}", file=sys.stderr)
        return contract.EXIT_USAGE
    try:
        paths = CrewPaths.from_env()
        state.require_crew(paths)
        doc = restart_watch(paths, env, if_running=if_running, only_under=only_under)
    except CrewError as e:
        if not contract.refuse(e, args):
            print(e.line, file=sys.stderr)
        return 1
    if as_json:
        contract.emit({"watch": doc}, "watch")
    else:
        print(_restart_line(doc))
    return 0


def cmd_watch(argv: list, env: dict) -> int:
    """tares factory [crew] watch [--once] [--interval <seconds>] | --restart [--if-running] [--only-under <folder>] [--json]"""
    args = list(argv)
    if args and args[0] == "crew":
        args = args[1:]
    if args and args[0] == "watch":
        args = args[1:]
    if any(a in RESTART_FLAGS for a in args):
        return _cmd_restart(args, env)
    paths = CrewPaths.from_env()
    state.require_crew(paths)
    state.merge_crew_defaults(paths)   # bash primes before every command but a local one: the crew's defaults are filled in
    _say_unreadable_settings(paths, env)
    once = False
    try:
        interval = float(env.get("FACTORY_WATCH_INTERVAL") or DEFAULT_INTERVAL)
    except ValueError:
        interval = DEFAULT_INTERVAL
    while args:
        if args[0] == "--once":
            once = True
            args = args[1:]
        elif args[0] == "--interval" and len(args) > 1:
            try:
                interval = float(args[1])
            except ValueError:
                raise CrewError(f"{WATCH_USAGE}: {args[1]!r} is not a number of seconds")
            args = args[2:]
        else:
            raise CrewError(f"unknown option {args[0]}")
    try:
        poll = float(env.get("FACTORY_ASK_POLL") or DEFAULT_POLL)
    except ValueError:
        poll = DEFAULT_POLL
    if not once:
        what = ("it revives stations that stop, and gives one a permission you allowed in Tares" if _STEPS
                else "it has no steps yet, so it does nothing but run")
        if hasattr(signal, "SIGTERM"):
            with contextlib.suppress(ValueError):   # not the main thread
                signal.signal(signal.SIGTERM, _on_term)
        _say(f"watching the crew every {interval:g}s ({what}); Ctrl-C to stop")   # after the handler: the banner means it
    try:
        watch(paths, interval, once, poll)
    except KeyboardInterrupt:
        pass
    return 0


# ---------- the steps that have landed ----------

from . import regrant as _regrant  # noqa: E402  (after the registry above; regrant imports lifecycle, which imports this module)
from . import watch_revive   # noqa: E402  (TR-959: revive a stopped station, restart a stuck one)

register("revive", watch_revive.step)

from . import codex_round as _codex_round  # noqa: E402

register("codex", _codex_round.step)   # TR-1593: what a Codex station needs once a round (its questions to the person)

from . import copilot_round as _copilot_round  # noqa: E402

# what a Copilot station needs once a round: its session recorded (TR-1885), what it asks the person and their
# answer (TR-1884)
register("copilot", _copilot_round.step)

from . import codex_mail as _codex_mail  # noqa: E402

register("mail", _codex_mail.step)   # TR-1599: messages between Codex stations, handed over between turns
register("regrant", _regrant.step)   # TR-960: restart a station between turns when its grants change

from . import pace as _pace  # noqa: E402

watch_revive.pace = _pace.Seam()   # TR-962: the revive loop asks the real pace, not the inert stand-in
register("pace", _pace.step)
register(ROUND_NAME, _pace.round_start)   # TR-1157: the pace is read once, at the top of the round

from . import readings as _readings  # noqa: E402

register("readings", _readings.step)   # TR-1163: the Crew page's asks and the plan's limits, on every tick of a nap

from . import docker_cleanup as _docker_cleanup  # noqa: E402

register("docker", _docker_cleanup.step)   # TR-700: Docker's leftovers, once a day, never during a heavy command

from . import strays as _strays  # noqa: E402

register("strays", _strays.step)   # TR-1332: Claude processes and orphans the crew does not own, reported, never stopped
