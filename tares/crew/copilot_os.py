"""What a Copilot station does differently on Windows (TR-1961): its locks, how its processes are started
detached and how they are ended. Everywhere else these are the POSIX calls the station was built on.

  * Locks. macOS and Linux: flock on the lock file, which goes with the process that held it however it ended.
    Windows: a byte-range lock (msvcrt.locking) on the first byte of the same file, which Windows also drops
    when the process that holds it ends. A lock that is waited for is tried again every STEP seconds.
  * Detached starts. macOS and Linux: a new session (start_new_session). Windows: a new process group with a
    console of its own that is never shown (CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW): no window opens for
    the server, its controller or a command the server runs, and closing the terminal that ran `crew up` does
    not end them.
  * Ending a process. macOS and Linux: SIGTERM, then SIGKILL. Windows has neither as a request: os.kill with
    SIGTERM ends the process at once (TerminateProcess), and there is no SIGKILL. So a controller is asked to
    leave by a file (`ask_to_stop`) that it looks for while it runs (`stop_asked`), and is ended after its grace
    when it has not; a server is ended at once, as Copilot's own stop does, and what it had started is ended
    with it by the station's stop (copilot_station.end_leftovers).

Standard library only.
"""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time

STEP = 0.02           # seconds between tries of a lock that is waited for (Windows)
# What msvcrt.locking says when another holds the byte: "permission denied", or "resource deadlock" (EDEADLOCK,
# 36 on Windows). Any other error is no contention and is raised: tried again, it would never end.
BUSY = frozenset({errno.EACCES, getattr(errno, "EDEADLOCK", 36)})
STOP_FILE = "controller.stop"   # in the station's Copilot folder: the pid of the controller asked to leave


def windows(platform: str | None = None) -> bool:
    """Is this Windows? `platform` is for tests ("win32")."""
    return (sys.platform if platform is None else platform) == "win32"


# ---------- locks ----------


def lock(fd: int, wait: bool = True) -> bool:
    """Take the lock on the open file `fd`. With `wait`, until it is taken; without, True when it was taken now
    and False when another holds it. Raises OSError for anything else."""
    if not windows():
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            return False
        return True
    import msvcrt
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as e:
            if e.errno not in BUSY:
                raise
            if not wait:
                return False
        time.sleep(STEP)


def unlock(fd: int) -> None:
    """Let go of the lock `lock` took on `fd`."""
    if not windows():
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


# ---------- detached starts ----------


def detached() -> dict:
    """The keyword arguments of subprocess.Popen that start a process apart from this one (see the module's note)."""
    if windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {"start_new_session": True}


# ---------- ending ----------


def stop_signals() -> tuple:
    """The signals that end a process, the asking one first: (SIGTERM, SIGKILL), or on Windows (SIGTERM,),
    which ends it at once."""
    kill = getattr(signal, "SIGKILL", None)
    return (signal.SIGTERM,) if windows() or kill is None else (signal.SIGTERM, kill)


def ask_to_stop(folder, pid: int) -> None:
    """Ask the controller `pid` of the station whose Copilot folder is `folder` to leave (Windows, see the note).
    Never fails: a controller that is not asked is ended after its grace."""
    try:
        with open(os.path.join(folder, STOP_FILE), "w", encoding="utf-8") as f:
            f.write(f"{int(pid)}\n")
    except (OSError, ValueError):
        pass


def stop_asked(folder, pid: int) -> bool:
    """Has this controller (`pid`) been asked to leave? A request for another pid is an old one, and is not."""
    try:
        with open(os.path.join(folder, STOP_FILE), encoding="utf-8") as f:
            return f.read().strip() == str(int(pid))
    except (OSError, ValueError):
        return False


def forget_stop(folder) -> None:
    """Remove a request to leave: a new controller is not one that was asked."""
    try:
        os.remove(os.path.join(folder, STOP_FILE))
    except OSError:
        pass
