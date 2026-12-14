"""A Copilot station on native Windows (TR-1961), as far as it can be told without Windows: the preview of its own
(TARES_COPILOT_WINDOWS), npm's copilot.cmd passed over for its copilot.exe, the guard's hook with a PowerShell
command, the guard reading `powershell` calls as commands and as each Windows shell reads them, its deadline
without SIGALRM, the station's locks, the request a controller is asked to leave by, and what the doctor says.
Runs everywhere; on Windows the locks and the deadline are the Windows ones. tests/test_crew_copilot_windows_live.py
runs a station on the real copilot.exe there.
"""
import errno
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_guard, copilot_os  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew import doctor_copilot  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def refused(fn):
    try:
        fn()
    except CrewError as e:
        return e.message
    return ""


SCRATCH = Path(tempfile.mkdtemp(prefix="tcw-"))
ON = {cp.PREVIEW_ENV: "1"}
WIN = {**ON, cp.WINDOWS_ENV: "1"}

print("the preview of its own")
said = refused(lambda: cp.ready(ON, "win32"))
ck("on Windows a crew on Copilot is refused unless its own preview is on, and the person is told how",
   said == cp.WINDOWS_TEXT and cp.WINDOWS_ENV in said and "claude_code" in said, said)
ck("with it on, nothing stops it", refused(lambda: cp.ready(WIN, "win32")) == "")
ck("only 1 turns it on", refused(lambda: cp.ready({**ON, cp.WINDOWS_ENV: "yes"}, "win32")) == cp.WINDOWS_TEXT)
ck("the Copilot preview is still asked first", refused(lambda: cp.ready({cp.WINDOWS_ENV: "1"}, "win32")) == cp.PREVIEW_TEXT)
ck("macOS and Linux need no more than the preview", refused(lambda: cp.ready(ON, "darwin")) == ""
   and refused(lambda: cp.ready(ON, "linux")) == "")

print("npm's copilot.cmd")
prefix = SCRATCH / "npm prefix"
nested = prefix / "node_modules" / "@github" / "copilot" / "node_modules" / "@github" / "copilot-win32-x64"
flat = prefix / "node_modules" / "@github" / "copilot-win32-arm64"
for d in (nested, flat):
    d.mkdir(parents=True)
    (d / "copilot.exe").write_bytes(b"MZ")
cmd = str(prefix / "copilot.cmd")
ck("copilot.cmd is passed over for the copilot.exe npm put under its own package",
   cp.native(cmd, "win32", "AMD64") == str(nested / "copilot.exe"), cp.native(cmd, "win32", "AMD64"))
ck("on an Arm machine, the Arm one, where npm put it beside the package",
   cp.native(str(prefix / "copilot.ps1"), "win32", "ARM64") == str(flat / "copilot.exe"))
ck("the bare script npm writes for Git Bash too", cp.native(str(prefix / "copilot"), "win32", "AMD64") == str(nested / "copilot.exe"))
ck("a copilot.exe is kept as it is", cp.native(str(SCRATCH / "copilot.exe"), "win32", "AMD64") == str(SCRATCH / "copilot.exe"))
ck("a copilot.cmd with no copilot.exe where npm puts it is kept as it is",
   cp.native(str(SCRATCH / "copilot.cmd"), "win32", "AMD64") == str(SCRATCH / "copilot.cmd"))
ck("nothing changes on macOS or Linux", cp.native(cmd, "darwin", "AMD64") == cmd and cp.native(cmd, "linux", "x86_64") == cmd)
ck("COPILOT_BIN is read the same way", cp.copilot_bin({"COPILOT_BIN": cmd}, "win32").endswith("copilot.exe")
   if cp.pyplatform.machine().lower() in ("amd64", "x86_64") else True)

print("the guard's hook file")
guard = {"hook": 'tares hook copilot-guard --plugin-root "C:/Users/Jane Doe/kit"', "timeout": 30}
doc = json.loads(cp.write_hook_file(SCRATCH / "hooks-win", guard, "win32").read_text(encoding="utf-8"))
entry = doc["hooks"]["PreToolUse"][0]
ck("on Windows the hook has a PowerShell command, the same as its bash one", entry.get("powershell") == guard["hook"]
   and entry.get("bash") == guard["hook"] and entry.get("timeoutSec") == 30, entry)
doc = json.loads(cp.write_hook_file(SCRATCH / "hooks-mac", guard, "darwin").read_text(encoding="utf-8"))
ck("elsewhere it has the bash one only, as before", "powershell" not in doc["hooks"]["PreToolUse"][0], doc)

print("the guard on a powershell call")
RULES = copilot_guard.load_rules(str(ROOT / "claude-plugin" / "hooks" / "guard.py"))
home = SCRATCH / "home"
(home / "stations").mkdir(parents=True)
ENV = {"FACTORY_HOME": str(home), "FACTORY_STATION": "crew-reviewer", "FACTORY_ROLE": "reviewer", "FACTORY_CREW": "crew",
       "FACTORY_COPILOT_MCP_SERVERS": "tares"}


def check(tool, command, platform="win32"):
    return copilot_guard.check(RULES, ENV, tool, {"command": command}, str(SCRATCH), platform)


for name in ("powershell", "PowerShell", "bash", "Bash"):
    ck(f"`{name}` is read as a shell command: a reviewer's merge is refused", check(name, "gh pr merge 3 --squash")[0] == "Bash"
       and check(name, "gh pr merge 3 --squash")[1], check(name, "gh pr merge 3 --squash"))
for how in ("& 'C:\\Program Files\\GitHub CLI\\gh.exe' pr merge 3 --squash", 'gh.exe pr merge 3', "gh pr `merge 3",
            'cmd /c "gh pr merge 3"'):
    ck(f"as PowerShell or cmd reads it: {how}", bool(check("powershell", how)[1]), check("powershell", how))
BUILDER = {**ENV, "FACTORY_STATION": "crew-builder-1", "FACTORY_ROLE": "builder"}
merge = copilot_guard.check(RULES, BUILDER, "powershell", {"command": "gh pr `merge 3 --squash"}, str(SCRATCH), "win32")
ck("no station merges, a builder neither, however PowerShell spells it (TR-1890)", merge[1] == copilot_guard.MERGE_REASON, merge)
ck("a powershell call is read that way on any platform", bool(check("powershell", "gh pr `merge 3", "darwin")[1]))
ck("a command the rules allow still runs", check("powershell", "Get-ChildItem")[1] is None, check("powershell", "Get-ChildItem"))
ck("text typed into a running PowerShell is refused", "not open to crew stations"
   in (copilot_guard.check(None, {}, "write_powershell", {"input": "gh pr merge 3"}, "")[1] or ""))


class OldRules:
    """A kit from before TR-1906: its decide() reads one command."""
    Deny = RULES.Deny
    seen: list = []

    @classmethod
    def decide(cls, env, tool, cmd, cwd=""):
        cls.seen.append(cmd)
        RULES.decide(env, tool, cmd, cwd)


ck("a kit whose rules read one command is asked about each reading",
   copilot_guard.takes_readings(RULES) and not copilot_guard.takes_readings(OldRules))
try:
    copilot_guard.decide(OldRules, ENV, "Bash", "gh pr `merge 3", "", copilot_guard.readings("powershell", "gh pr `merge 3"))
    old_said = ""
except RULES.Deny as e:
    old_said = str(e)
ck("and refuses what one reading of it is", bool(old_said) and len(OldRules.seen) >= 2, OldRules.seen)

print("the file hook's deadline, without SIGALRM")
began = time.monotonic()
rules, tool, reason = copilot_guard._within(lambda: time.sleep(5) or (None, "Bash", None), 0.3, "powershell")
ck("rules that do not answer in time are a deny, and the hook does not wait for them",
   reason and "did not answer within" in reason and tool == "powershell" and time.monotonic() - began < 2, reason)
ck("an answer in time is the answer", copilot_guard._within(lambda: ("r", "Bash", None), 2, "x") == ("r", "Bash", None))
try:
    copilot_guard._within(lambda: 1 / 0, 2, "x")
    raised = False
except ZeroDivisionError:
    raised = True
ck("what the rules raise is raised (the hook then fails shut)", raised)
out = io.BytesIO()
payload = json.dumps({"tool_name": "PowerShell", "tool_input": {"command": "gh pr `merge 3"}, "tool_use_id": "c-1", "cwd": str(SCRATCH)})
code = copilot_guard.run(str(ROOT / "claude-plugin" / "hooks" / "guard.py"), ENV, payload, out)
answer = json.loads(out.getvalue().decode("utf-8") or "{}")
ck("the file hook refuses it with Claude Code's deny", code == 0
   and answer.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", answer)

print("the station's locks")
lock_file = SCRATCH / "a.lock"
a = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
b = os.open(lock_file, os.O_RDWR)
ck("a lock is taken", copilot_os.lock(a, wait=False))
ck("another holder is refused while it is held", copilot_os.lock(b, wait=False) is False)
copilot_os.unlock(a)
ck("and takes it once it is let go", copilot_os.lock(b, wait=False))
copilot_os.unlock(b)


class FakeMsvcrt:   # Windows' msvcrt.locking, saying what `errors` holds, one per try, then taking the lock
    LK_NBLCK, LK_UNLCK = 2, 0

    def __init__(self, *errors):
        self.errors, self.tries = list(errors), 0

    def locking(self, fd, mode, n):
        self.tries += 1
        if self.errors:
            code = self.errors.pop(0)
            raise OSError(code, os.strerror(code))


def windows_lock(fake, wait):
    saved, was = sys.modules.get("msvcrt"), copilot_os.windows
    sys.modules["msvcrt"], copilot_os.windows = fake, (lambda platform=None: True)
    try:
        return copilot_os.lock(a, wait=wait)
    except OSError as e:
        return e
    finally:
        copilot_os.windows = was
        if saved is None:
            sys.modules.pop("msvcrt", None)
        else:
            sys.modules["msvcrt"] = saved


fake = FakeMsvcrt(errno.EACCES, getattr(errno, "EDEADLOCK", 36))
ck("on Windows a lock that is held is waited for, and taken once it is free", windows_lock(fake, True) is True and fake.tries == 3,
   fake.tries)
ck("and without waiting it is refused", windows_lock(FakeMsvcrt(errno.EACCES), False) is False)
for wait in (True, False):
    fake = FakeMsvcrt(errno.EINVAL, errno.EINVAL)
    got = windows_lock(fake, wait)
    ck(f"any other error is raised at once, not tried again as a held lock ({'waiting' if wait else 'not waiting'})",
       isinstance(got, OSError) and got.errno == errno.EINVAL and fake.tries == 1, (got, fake.tries))
os.close(a)
os.close(b)
ck("Windows ends a process at once and has no SIGKILL: one signal there, SIGTERM then SIGKILL elsewhere",
   len(copilot_os.stop_signals()) == (1 if sys.platform == "win32" else 2))
ck("a detached start is a new process group without a window on Windows, a new session elsewhere",
   set(copilot_os.detached()) == ({"creationflags"} if sys.platform == "win32" else {"start_new_session"}))

print("a controller asked to leave")
folder = SCRATCH / "station.copilot"
folder.mkdir()
copilot_os.ask_to_stop(folder, 4242)
ck("the controller asked is the one that is told", copilot_os.stop_asked(folder, 4242) and not copilot_os.stop_asked(folder, 4243))
copilot_os.forget_stop(folder)
ck("a new controller starts with no request", not copilot_os.stop_asked(folder, 4242))
copilot_os.forget_stop(folder)
ck("forgetting none is no error", True)

print("the controller a venv's launcher starts")
_windows = copilot_os.windows
copilot_os.windows = lambda platform=None: True
child_of_launcher = cs._started(os.getpid(), os.getppid())
copilot_os.windows = lambda platform=None: False
posix_child = cs._started(os.getpid(), os.getppid())
copilot_os.windows = _windows
ck("on Windows the controller may be the child of the process started: python.exe of a venv is a launcher",
   child_of_launcher and cs._started(os.getpid(), os.getpid()))
ck("elsewhere only the process started is; and no pid is none", not posix_child and not cs._started(None, os.getpid())
   and not cs._started(0, 0))


class FakePs:
    """psutil over a made-up process table, {pid: (name, created)}: a Process remembers when the one it names was
    created and, as psutil does, refuses to signal a pid another process has taken since."""
    class Error(Exception):
        pass

    class NoSuchProcess(Error):
        pass

    STATUS_ZOMBIE = "zombie"

    def __init__(self, table, events, reuse=None):
        self.table, self.events, self.reuse = table, events, reuse
        ps = self

        class Process:
            def __init__(self, pid):
                if pid not in ps.table:
                    raise ps.NoSuchProcess(pid)
                self.pid, self.created = pid, ps.table[pid][1]

            def _same(self):
                if ps.table.get(self.pid, (None, None))[1] != self.created:
                    raise ps.NoSuchProcess(self.pid)
                return ps.table[self.pid][0]

            def children(self):
                kids = [Process(pid) for pid in ps.table if ps.table[pid][0].startswith("child")]
                if ps.reuse:   # that child ends and Windows gives its pid to another process, after the listing
                    ps.table[ps.reuse] = ("replacement", 99)
                return kids

            def status(self):
                self._same()
                return "running"

            def terminate(self):
                ps.events.append(("terminate", self._same()))

            def kill(self):
                ps.events.append(("kill", self._same()))

        self.Process = Process

    def wait_procs(self, procs, timeout=None):
        self.waited = [p.pid for p in procs]
        return procs, []


class FakePopen:
    def __init__(self, pid, events):
        self.pid, self.events = pid, events

    def terminate(self):
        self.events.append(("terminate", "launcher"))

    def kill(self):
        self.events.append(("kill", "launcher"))

    def wait(self, timeout=None):
        return 0


def end_launched(windows, reuse):
    events, kills = [], []
    table = {100: ("launcher", 1), 201: ("child owned", 2), 202: ("child that ends", 3)}
    saved = cs.psutil, os.kill, copilot_os.windows, cs.codex_station._gone
    ps = cs.psutil = FakePs(table, events, reuse)
    cs.codex_station._gone = lambda pid, wait, sleep: True   # it ended once signalled: no look at a real pid
    os.kill = lambda pid, sig: kills.append((pid, table.get(pid, ("gone",))[0]))   # never a real signal
    copilot_os.windows = lambda platform=None: windows
    try:
        cs._end_launched(FakePopen(100, events), 0.01, lambda s: None)
    finally:
        cs.psutil, os.kill, copilot_os.windows, cs.codex_station._gone = saved
    return events, kills, getattr(ps, "waited", None)


events, kills, waited = end_launched(True, 202)
ck("a child whose pid another process took after the listing: that process is left alone, nor waited for",
   not kills and all(who != "replacement" for _, who in events) and waited == [201], (events, kills, waited))
ck("the child still the launcher's is ended, and the launcher after it through its own handle",
   events == [("terminate", "child owned"), ("terminate", "launcher")], events)
events, kills, _ = end_launched(True, None)
ck("with no pid taken: both children, then the launcher",
   events == [("terminate", "child owned"), ("terminate", "child that ends"), ("terminate", "launcher")], events)
events, kills, _ = end_launched(False, None)
ck("elsewhere only the process started is ended, by its pid as before", not events and kills
   and {pid for pid, _ in kills} == {100}, (events, kills))

print("the doctor")
rows, _, _ = doctor_copilot.machine({**ON, "COPILOT_BIN": str(SCRATCH / "none.exe")}, "win32", ask=False)
plat = [r for r in rows if r[1] == "copilot_platform"]
ck("on Windows without the preview: a FIX that says how to turn it on", plat and plat[0][0] == "fix"
   and cp.WINDOWS_ENV in plat[0][2], plat)
rows, _, _ = doctor_copilot.machine({**WIN, "COPILOT_BIN": str(SCRATCH / "none.exe")}, "win32", ask=False)
plat = [r for r in rows if r[1] == "copilot_platform"]
ck("with it: a WARN that it is a preview", plat and plat[0][0] == "warn" and plat[0][2] == cp.WINDOWS_PREVIEW, plat)
rows, _, _ = doctor_copilot.machine({**ON, "COPILOT_BIN": str(SCRATCH / "none")}, "darwin", ask=False)
ck("nothing about it elsewhere", not [r for r in rows if r[1] == "copilot_platform"], rows)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
