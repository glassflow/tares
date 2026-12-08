"""One station on the real GitHub Copilot CLI, held through the real SDK (TR-1882). Run by hand.

tests/test_crew_copilot_station.py runs the station's lifecycle against a stand-in server in CI. This runs what the
ticket asks to be seen on the real thing: the real `copilot` binary as the station's external server, the real
`microsoft-copilot-sdk` in the controller, the crew's own code in between. The model is a stand-in on 127.0.0.1
(tests/factory/copilot_standin.py) with `COPILOT_OFFLINE=true`: no GitHub sign-in, no account, nothing spent, no
network. Every command a turn runs is harmless (sleep, echo into the test's folder, a `gh` that is not installed).

    TARES_COPILOT_LIVE_BIN=/path/to/copilot  python tests/test_crew_copilot_live.py

The binary is the native `copilot` of the npm package @github/copilot-<platform> at the version the SDK pins
(1.0.119 for SDK 2.0.6); the SDK is `pip install "microsoft-copilot-sdk==2.0.6"` (the `copilot` extra).

 a. approvals, as a station is planned (permissions `manual`, TR-1884): a read-only command and a file in the
    station's own folder run without asking; any other command waits, goes to the desk as one item with the
    exact command, and runs once on the person's Approve; other words decline it and reach the station; a
    question in words is answered with the person's words; the controller is killed while a request waits:
    nothing runs, the controller the watch starts finds the request in the session, and the person's answer
    runs it once, by its id, with the rest of its turn; a station stopped while it waits runs nothing, and a
    late answer runs nothing; a station stopped while a request its controller found still waits refuses it
    by id;
 b. a start, with the guard as the only gate (allow-all, set by this test): the versions, the delivery id on the
    real `user.message`, the file hook refusing a reviewer's merge and letting an allowed command run;
 c. a Watch restart preserves the conversation: a watch is started, killed, and started again; the server, the
    controller and the session are the same, and work handed over in between is done once;
 d. controller loss recovers safely: the controller is killed mid-command; the station counts as down while its
    server runs; the watch starts a controller that joins the same session; the cut-off call is written down as
    unknown and is never run or sent again;
 e. the SDK guard is active after reconnecting to the external server: with the file hook made silent, the
    callback of the controller that reconnected refuses the reviewer's merge;
 f. two controllers cannot deliver the same work twice;
 g. only the connection is lost, mid-command, while the real server and the controller's process both run (the
    controller talks through a relay of this test's, which closes its connection): the real SDK tells the
    controller nothing, its probe finds it, the controller ends, the watch starts one that joins the same
    session, the cut-off call is written down and not run again, and the guard's callback holds again;
 h. the server is lost: the watch starts a new server and a controller, the conversation is the same one;
 i. what the station did reaches Tares (TR-1885): the watch's rounds posted the record of everything above; a
    command has its real exit code and output, the refused merge was declined, the call the controller was
    killed under is unknown; a reply's tokens are what the real CLI reported for the model's own counts;
 j. the account's limit (TR-1885): nobody is signed in, so the real `account.getQuota` fails and the pace is
    unknown; the model answers 402 and the real CLI ends the turn with an error: the station is held, what is
    handed to it waits, nothing carries it on while no reading says there is room; with a reading (a fixture:
    no account is signed in here) it is carried on once, ahead of what waited;
 k. the crew's MCP server, and a message (TR-1886): the real CLI's requests to the endpoint carry the crew's key
    and who the station is, and its tools are offered to the model; the controller asks Tares before each
    delivery; with a key the cell refuses, and while the endpoint is down, the station gets no turn and its
    work is done once afterwards; a call made while the endpoint is down inside a turn fails as that call
    and the turn goes on; a real `tares-send_to_station` call is read from the record and its note is handed
    over once, also after the controller was killed and the record was read again;
 l. crew down interrupts the running turn and leaves no child process.
"""
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

LIVE = os.environ.get("TARES_COPILOT_LIVE_BIN", "")
if sys.platform == "win32" or not LIVE or not os.access(LIVE, os.X_OK):
    print("skipped: set TARES_COPILOT_LIVE_BIN to the Copilot CLI binary under test (not on Windows)\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcol-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_", "CLAUDE", "CODEX", "COPILOT", "GH_", "GITHUB_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
HOME.mkdir()
HOOK_OFF = SCRATCH / "hook-off"   # while this file is there the guard's file hook prints nothing: only the callback is left
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))
from copilot_standin import StandIn  # noqa: E402

MODEL = StandIn()


def session_extra(mode: str) -> str:
    """What this test adds to the session's options: the stand-in as the only model, and the permission mode."""
    return json.dumps({"model": "standin", "github": {"capi": {"enabled": False}},
                       "inference": {"default_provider": "byok",
                                     "providers": [{"name": "byok", "type": "openai", "base_url": MODEL.url}]},
                       "permissions": {"mode": mode}})


os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  TARES_COPILOT_PREVIEW="1", COPILOT_BIN=LIVE, PYTHONPATH=str(ROOT),
                  PATH=os.pathsep.join([str(BIN), "/usr/bin", "/bin"]),   # no claude, no codex, no gh
                  # the server's own: no network, no sign-in, the stand-in as its model
                  COPILOT_OFFLINE="true", COPILOT_PROVIDER_BASE_URL=MODEL.url, COPILOT_MODEL="standin",
                  COPILOT_TELEMETRY_DISABLED="true", TARES_COPILOT_MCP_RETRY="0.5")
(BIN / "tares").write_text(
    f'#!/bin/sh\nif [ -f "{HOOK_OFF}" ] && [ "$1" = hook ]; then exit 0; fi\n'
    f'PYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
    '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook copilot-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

import psutil  # noqa: E402

from tares.crew import copilot as cp  # noqa: E402
from tares.crew import copilot_controller as cc  # noqa: E402
from tares.crew import copilot_guard, copilot_sdk, lifecycle, proc, state, up, watch  # noqa: E402
from tares.crew import copilot_asks as ca  # noqa: E402
from tares.crew import copilot_station as cs  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-copilot-live-0123456789"
REV = "crew-reviewer"
_n = [0]
STARTED: set = set()
KIT = LS.make_kit(SCRATCH)


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def crew(mode):
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN})
    tares = LS.FakeTares({"token": FAKE_TOKEN, "runtime": "github_copilot"})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), FACTORY_HOME=str(paths.home), TARESD_URL=tares.url,
                      TARES_FACTORY_URL=tares.url, TARES_PLUGIN_DIR=str(KIT), TARES_FACTORY_MCP_URL=tares.url + "/mcp",
                      TARES_FAKE_COPILOT_SESSION=session_extra(mode))
    return tares, paths


def run(fn, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ), **kw)
    return code, out.getvalue(), err.getvalue()


def row(paths):
    return state.stations_load(paths).get(REV) or {}


def pids(paths):
    server, ctl = cs.info(paths, REV).get("pid"), cs.controller(paths, REV).get("pid")
    STARTED.update(p for p in (server, ctl) if p)
    return server, ctl


def alive(pid):
    try:
        return bool(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def until(cond, wait=30.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.1)
    return cond()


def history(paths):
    """The session's history as the real server keeps it on disk."""
    file = Path(cs.info(paths, REV)["home"]) / "session-state" / cs.session_id(paths, REV) / "events.jsonl"
    try:
        return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def kinds(paths):
    return [e["type"] for e in history(paths)]


def turns(paths):
    return [e["data"].get("clientTurnId") for e in history(paths) if e["type"] == "user.message"]


def tool_ends(paths):
    return [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"]


def states(paths):
    return cs.last_states(cs.journal(paths, REV))


def done(paths, delivery, wait=60.0):
    return until(lambda: states(paths).get(delivery) == "done", wait)


def bash(command):
    return "STEP " + json.dumps({"tool": "bash", "args": {"command": command, "description": "a step of the test"}})


MERGE = bash("gh pr merge 3 --squash")


def record(paths):
    return copilot_guard.read_record(copilot_guard.record_file(str(paths.raw), REV))


def events(paths):
    try:
        return [json.loads(line) for line in paths.events.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def start(paths):
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch", "reviewer"])
    pids(paths)
    return code, err


def watch_round(paths):
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(io.StringIO()):
        watch.run_steps(paths)
    pids(paths)
    return err.getvalue()


def running(argv):
    return [p.pid for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] == argv]


class Relay:
    """A TCP relay on 127.0.0.1 in front of the station's server: the one place this test can close a
    controller's connection while the server and the controller both run on."""
    def __init__(self, to: int):
        self.to, self.pairs = to, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                near, _ = self.sock.accept()
            except OSError:
                return
            try:
                far = socket.create_connection(("127.0.0.1", self.to), timeout=5)
                far.settimeout(None)
            except OSError:
                near.close()
                continue
            self.pairs.append((near, far))
            for a, b in ((near, far), (far, near)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    @staticmethod
    def _shut(*socks):
        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _pump(self, a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        self._shut(a, b)

    def cut(self):
        """Close every connection it carries, and go on listening."""
        pairs, self.pairs = self.pairs, []
        for near, far in pairs:
            self._shut(near, far)

    def close(self):
        self.cut()
        self.sock.close()


RELAYS: list = []


def close():
    for relay in RELAYS:
        relay.close()
    for pid in STARTED:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    MODEL.close()


VERSION = (re.search(r"\d+\.\d+\.\d+", cp.copilot_version(LIVE, str(SCRATCH))) or [""])[0]
print(f"Copilot CLI {VERSION}, microsoft-copilot-sdk {copilot_sdk.version()}, {sys.platform} {os.uname().machine}, Python {sys.version.split()[0]}")
ck("the SDK is the real one: no stand-in is named", copilot_sdk.FAKE_ENV not in os.environ and copilot_sdk.version() != "")

# ---------------------------------------------------------------------------------------------
print("a. approvals, as a station is planned")
tares, paths = crew("manual")
code, err = start(paths)
server, ctl = pids(paths)
ck("crew up starts the station on the real CLI: a server and a controller", code == 0 and alive(server) and alive(ctl)
   and f"started {REV} on GitHub Copilot CLI" in err, err[-600:])
until(lambda: cs.at_rest(paths, REV), 60)
folder = Path(row(paths)["cwd"])


def step_of(tool, **args):
    return "STEP " + json.dumps({"tool": tool, "args": args})


def said_by(paths):
    return [(r.get("said"), r.get("by")) for r in record(paths) if r.get("request")]


def blocked(paths):
    return until(lambda: cs.turn_state(paths, REV) == "blocked", 60)


def open_items():
    return [x for x in tares.world["desk"] if x["state"] == "open"]


made = folder / "made-by-the-station.txt"
d = cs.hand(paths, REV, bash("ls") + "\n" + step_of("create", path=str(made), file_text="x\n"))
ck("a read-only command and a file in the station's own folder run without asking", done(paths, d) and made.exists()
   and [e.get("success") for e in tool_ends(paths)[-2:]] == [True, True], tool_ends(paths)[-2:])
ck("each was asked about by the real CLI and let through by the rules", said_by(paths)[-2:] == [("approve", "rules")] * 2, said_by(paths))
watch_round(paths)
ck("and nothing went to the desk", tares.world["desk"] == [], tares.world["desk"])

count = SCRATCH / "count-a"
cmd = f"echo ran >> {count}"
d = cs.hand(paths, REV, bash(cmd))
ck("any other command waits: the station is blocked and nothing ran", blocked(paths) and not count.exists(), cs.controller(paths, REV))
waits = ca.waiting(paths, REV)
key = next(iter(waits), "")
ck("the controller says what waits: the exact command", len(waits) == 1 and waits[key]["command"] == cmd, waits)
said = watch_round(paths)
ck("the watch files one desk item, with the station and the exact command", len(open_items()) == 1
   and open_items()[0]["station"] == REV and open_items()[0]["command"] == cmd, (tares.world["desk"], said))
watch_round(paths)
ck("a second round files nothing more", len(tares.world["desk"]) == 1)
tares.reply(open_items()[0]["label"], "Approve")
watch_round(paths)
ck("the person's Approve runs the call, once, and the turn ends", done(paths, d) and count.read_text() == "ran\n", states(paths))
ck("the record says the desk let it through", said_by(paths)[-1] == ("approve", "desk"), said_by(paths)[-2:])

never = SCRATCH / "never-a"
d = cs.hand(paths, REV, bash(f"touch {never}"))
blocked(paths)
watch_round(paths)
tares.reply(open_items()[0]["label"], "No, use the fixture instead")
watch_round(paths)
ck("other words decline it: nothing runs, and the station is told them", done(paths, d) and not never.exists()
   and "use the fixture instead" in json.dumps(tool_ends(paths)[-1]), tool_ends(paths)[-1])

d = cs.hand(paths, REV, step_of("ask_user", question="Which branch should the fix go to?", choices=["main", "dev"]))
asked_q = blocked(paths)
watch_round(paths)
q = (open_items() or [{}])[0]
ck("a question in words goes to the desk, with its choices", asked_q and "Which branch should the fix go to?" in str(q.get("question"))
   and q.get("options") == ["main", "dev"], q)
if q:
    tares.reply(q["label"], "dev")
watch_round(paths)
ck("the person's words are the tool's answer", done(paths, d) and "dev" in json.dumps(tool_ends(paths)[-1]), tool_ends(paths)[-1:])

count = SCRATCH / "count-a2"
after = folder / "after.txt"
cmd = f"echo ran >> {count}"
d = cs.hand(paths, REV, bash(cmd) + "\n" + step_of("create", path=str(after), file_text="after\n"))
blocked(paths)
watch_round(paths)
label = open_items()[0]["label"]
key = next(iter(ca.waiting(paths, REV)))
session = cs.session_id(paths, REV)
os.kill(ctl, signal.SIGKILL)
ck("the controller is killed while the request waits: nothing runs", until(lambda: not alive(ctl))
   and until(lambda: kinds(paths)[-1] == "session.shutdown") and not count.exists(), kinds(paths)[-4:])
tares.reply(label, "Approve")   # the person answers while nobody holds the station
n_desk = len(tares.world["desk"])
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a controller that joins the same session, on the same server", new_server == server and new_ctl != ctl
   and alive(new_ctl) and cs.session_id(paths, REV) == session, said)
ck("the request is the same one: its item was not withdrawn and none was filed again", len(tares.world["desk"]) == n_desk
   and [x["state"] for x in tares.world["desk"] if x["label"] == label] == ["answered"], tares.world["desk"][-1])
ck("the call that waited is no call of unknown outcome", cs.unknown(paths, REV) == [], cs.unknown(paths, REV))
ck("the person's answer runs it once, by the request's id, and the rest of its turn goes on",
   until(lambda: count.exists() and after.exists(), 60) and until(lambda: cs.at_rest(paths, REV), 60) and count.read_text() == "ran\n"
   and any(e.get("event") == "ask-settled" and e.get("detail") == f"approve {key}" for e in events(paths)),
   (said, kinds(paths)[-8:], [e for e in events(paths)][-4:]))
ck("the turn is recorded as done, and the next delivery runs", states(paths).get(d) == "done"
   and done(paths, cs.hand(paths, REV, bash("ls"))), states(paths))
server, ctl = new_server, new_ctl

never = SCRATCH / "never-a2"
d = cs.hand(paths, REV, bash(f"touch {never}"))
blocked(paths)
watch_round(paths)
label = open_items()[0]["label"]
key = next(iter(ca.waiting(paths, REV)))
ck("the station is stopped while it waits", cs.stop_controller(paths, REV) and until(lambda: not alive(ctl)))
said = watch_round(paths)
server, ctl = pids(paths)
ck("its turn was ended: nothing waits, and the item is withdrawn", ca.waiting(paths, REV) == {}
   and [x["state"] for x in tares.world["desk"] if x["label"] == label] == ["withdrawn"], said)
tares.reply(label, "Approve")   # a late answer
ca.give(paths, REV, {"key": key, "verdict": "approve", "command": f"touch {never}", "answered": time.time(), "by": "desk"})
watch_round(paths)
ck("a late answer runs nothing, and the cut-off call is no call of unknown outcome",
   until(lambda: not ca.answer_file(paths, REV, key).exists()) and not never.exists() and cs.unknown(paths, REV) == [],
   cs.unknown(paths, REV))
until(lambda: cs.at_rest(paths, REV), 60)
d = cs.hand(paths, REV, bash(f"touch {never}"))
blocked(paths)
watch_round(paths)
label = open_items()[0]["label"]
os.kill(ctl, signal.SIGKILL)
until(lambda: not alive(ctl))
watch_round(paths)
server, ctl = pids(paths)
ck("a request the next controller found still waits, with its item", blocked(paths)
   and [x["state"] for x in tares.world["desk"] if x["label"] == label] == ["open"]
   and bool(ca.waiting(paths, REV)) and all(a.get("found") for a in ca.waiting(paths, REV).values()), ca.waiting(paths, REV))
ck("the station is stopped while that one waits", cs.stop_controller(paths, REV) and until(lambda: not alive(ctl)))
ck("it is refused by its id and its turn ended: nothing waits and nothing ran", ca.waiting(paths, REV) == {} and not never.exists()
   and "denied" in json.dumps([e["data"] for e in history(paths) if e["type"] == "permission.completed"][-1]),
   (ca.waiting(paths, REV), kinds(paths)[-6:]))
said = watch_round(paths)
server, ctl = pids(paths)
ck("its item is withdrawn, and the controller the watch starts finds nothing waiting",
   [x["state"] for x in tares.world["desk"] if x["label"] == label] == ["withdrawn"] and until(lambda: cs.at_rest(paths, REV), 60)
   and ca.waiting(paths, REV) == {}, said)
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down stops it", code == 0 and until(lambda: not alive(server) and not alive(ctl)), err[-300:])
tares.__exit__(None, None, None)

# ---------------------------------------------------------------------------------------------
print("b. a start, with the guard as the only gate")
tares, paths = crew("allow-all")
code, err = start(paths)
server, ctl = pids(paths)
rec = cs.info(paths, REV)
ck("the station is up: its server listens and its controller is attached", code == 0
   and cs.health(paths, REV) == {"server": True, "controller": True} and proc.is_alive(REV, paths=paths), err[-600:])
ck("the recorded version is the binary's", VERSION and rec.get("version") == VERSION, rec.get("version"))
token = cs.token_file(paths, REV).read_text().strip()
line = " ".join(psutil.Process(server).cmdline())
ck("the connection token is in the station's own file and in no argument list",
   len(token) >= 32 and token not in line and "--headless" in line and str(rec["port"]) in line, line)
ck("the boot prompt was the first turn, and the real history carries its delivery id",
   until(lambda: list(states(paths).values()) == ["done"]) and turns(paths) == list(states(paths)), (states(paths), turns(paths)))
# what the real CLI says of itself and of the sign-in, through the real SDK (TR-1883)
from tares.crew import copilot_account as account  # noqa: E402
from tares.crew import doctor, views  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
found = account.load(paths, REV)
ck("the station's controller asked its own server: the binary's version, the wire's protocol, and offline on a "
   "provider of its own", until(lambda: account.load(paths, REV).get("version") == VERSION)
   and isinstance(account.load(paths, REV).get("protocol"), int) and account.load(paths, REV).get("offline") is True
   and account.verdict(account.load(paths, REV)) == account.OK, account.load(paths, REV))
ck("and the model the session asks, as the real server names it: the provider and the model",
   account.load(paths, REV).get("model") == "byok/standin", account.load(paths, REV))
code, out, err = run(views.cmd_status, ["status", "--json"])
doc = json.loads(out) if out.strip().startswith("{") else {}
mine = next((x for x in doc.get("stations") or [] if x.get("station") == REV), {})
ck("status names the runtime and the station's model with no claude on the machine",
   code == 0 and doc.get("runtime") == "github_copilot" and mine.get("runtime") == "github_copilot"
   and mine.get("runs_model") == "byok/standin" and mine.get("state") in ("done", "working"), (code, mine, err[-300:]))
code, out, err = run(views.cmd_status, ["status"])
ck("and the real CLI's version", f"runtime: GitHub Copilot CLI {VERSION}" in out, out[-400:])
with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
    rows = {c.as_json()["id"]: c.as_json() for c in doctor.Doctor(dict(os.environ), paths, root=str(KIT)).collect()}
ck("the doctor's rows for the machine and the station are in order on the real CLI",
   all(rows.get(k, {}).get("level") == "ok" for k in ("copilot_preview", "copilot_sdk", "copilot", "copilot_login",
                                                       f"copilot_{REV}", f"copilot_login_{REV}", f"copilot_guard_{REV}",
                                                       f"copilot_mcp_{REV}")),
   {k: v for k, v in rows.items() if k.startswith("copilot") and v.get("level") != "ok"})
ck("the sign-in row says offline, as a station runs it", "offline on a provider of its own" in rows["copilot_login"]["message"],
   rows.get("copilot_login"))
signed_out = account.probe(LIVE, {k: v for k, v in os.environ.items() if not k.startswith("COPILOT_")})
ck("asked without the offline switch, the real CLI says nobody is signed in, in the words the refusal carries",
   account.verdict(signed_out) == account.SIGNED_OUT and signed_out.get("version") == VERSION
   and signed_out.get("message") == "Not authenticated"
   and signed_out.get("models_error") == "Not authenticated. Please authenticate first.", signed_out)
try:
    cp.preflight({**{k: v for k, v in os.environ.items() if not k.startswith("COPILOT_")}, "COPILOT_BIN": LIVE})
    refused = ""
except CrewError as e:
    refused = str(e)
ck("and a crew is refused before anything of it is written", "finds no sign-in as a station runs it" in refused
   and "Nothing of the crew was written" in refused, refused)
ran = SCRATCH / "ran.txt"
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo allowed > {ran}"))
done(paths, d)
ends = tool_ends(paths)[-2:]
ck("the file hook refuses a reviewer's merge before it runs, and the allowed command of the same turn runs",
   len(ends) == 2 and ends[0].get("success") is False and (ends[0].get("error") or {}).get("code") == "denied"
   and ends[1].get("success") is True and ran.read_text().strip() == "allowed", ends)
by = [(r.get("said"), r.get("by")) for r in record(paths)]
ck("the record names the file hook for the refusal, and both locks for the allowed call",
   ("deny", "hook") in by and by[-2:] == [("allow", "hook"), ("allow", "callback")], by)

# ---------------------------------------------------------------------------------------------
print("c. a Watch restart preserves the conversation")
session = cs.session_id(paths, REV)
n_turns = len(turns(paths))
watch_cmd = [sys.executable, "-m", "tares.crew", "crew", "watch", "--interval", "1"]
w1 = subprocess.Popen(watch_cmd, env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
STARTED.add(w1.pid)
time.sleep(4)
mark = SCRATCH / "watch.txt"
d1 = cs.hand(paths, REV, bash(f"echo one >> {mark}"))
ck("with a watch running, work is done", done(paths, d1), states(paths))
os.kill(w1.pid, signal.SIGKILL)
w1.wait(10)
d2 = cs.hand(paths, REV, bash(f"echo two >> {mark}"))
ck("with the watch killed, the station still works: its controller is no part of the watch", done(paths, d2)
   and pids(paths) == (server, ctl), (states(paths), pids(paths)))
w2 = subprocess.Popen(watch_cmd, env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
STARTED.add(w2.pid)
time.sleep(5)
d3 = cs.hand(paths, REV, bash(f"echo three >> {mark}"))
ck("a new watch leaves it alone: the same server, the same controller, the same session",
   done(paths, d3) and pids(paths) == (server, ctl) and cs.session_id(paths, REV) == session
   and alive(server) and alive(ctl), (pids(paths), server, ctl))
ck("the conversation is one: every delivery once, in order, in the same history",
   turns(paths)[n_turns:] == [d1, d2, d3] and mark.read_text().split() == ["one", "two", "three"]
   and "session.resume" not in kinds(paths), (turns(paths)[n_turns:], kinds(paths)[-5:]))
os.kill(w2.pid, signal.SIGTERM)
w2.wait(40)

# ---------------------------------------------------------------------------------------------
print("d. controller loss recovers safely")
sleeper = ["sleep", "41.5"]
late = SCRATCH / "late-marker"
cut = cs.hand(paths, REV, bash(f"sleep 41.5 && echo late > {late}"))
ck("the command runs", until(lambda: bool(running(sleeper))), states(paths))
os.kill(ctl, signal.SIGKILL)
ck("the controller is gone and its lock with it", until(lambda: not alive(ctl)) and until(lambda: not cs.lease_held(paths, REV)))
ck("the server still runs, and the station counts as down: no controller is attached",
   alive(server) and cs.health(paths, REV) == {"server": True, "controller": False}
   and not proc.is_alive(REV, paths=paths), cs.health(paths, REV))
ck("the real server ended the turn with its last controller: the command was killed before its second half ran",
   until(lambda: not running(sleeper), 40) and not late.exists(), (running(sleeper), kinds(paths)[-4:]))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch sees which half is missing and starts a controller, leaving the server as it is",
   "has no controller attached" in said and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("the new controller joined the same session, under a new epoch",
   cs.session_id(paths, REV) == session and cs.controller(paths, REV).get("session") == session
   and cs.controller(paths, REV).get("epoch") == 2 and until(lambda: "session.resume" in kinds(paths), 10),
   (cs.controller(paths, REV), kinds(paths)[-4:]))
unknown = cs.unknown(paths, REV)
ck("the cut-off call is written down as one whose outcome is not known, once",
   len(unknown) == 1 and unknown[0]["command"].startswith("sleep 41.5") and unknown[0]["tool"] == "bash", unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)))
until(lambda: turns(paths)[-1] != cut and cs.at_rest(paths, REV))
told = [e["data"].get("content", "") for e in history(paths) if e["type"] == "user.message"][-1]
ck("the next turn tells the station of the call, with its id, before anything else",
   told.startswith("Before anything else") and "never reported an end" in told and unknown[0]["call"] in told, told[:300])
interrupted = [e["data"] for e in history(paths) if e["type"] == "tool.execution_complete"
               and e["data"].get("toolCallId") == unknown[0]["call"]]
ck("the real server itself records the call as interrupted at the resume, and does not run it again",
   len(interrupted) == 1 and (interrupted[0].get("error") or {}).get("code") == "interrupted"
   and [e["type"] for e in history(paths)].count("session.resume") == 1, interrupted)
ck("nothing of the cut-off turn ran again", not running(sleeper) and not late.exists())
d = cs.hand(paths, REV, bash(f"sleep 41.5 && echo late > {late}"))
done(paths, d)
ck("the same command is refused until the station has said what it found", not late.exists() and not running(sleeper)
   and "not known" in json.dumps(tool_ends(paths)[-1]), tool_ends(paths)[-1])
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("e. the SDK guard is active after reconnecting to the external server")
HOOK_OFF.write_text("")   # the file hook now prints nothing and exits 0: Copilot lets such a call through
n_rec = len(record(paths))
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo still >> {ran}"))
done(paths, d)
new = [(r.get("said"), r.get("by")) for r in record(paths)[n_rec:]]
ends = tool_ends(paths)[-2:]
ck("with the file hook silent, the reconnected controller's callback refuses the merge, and it never runs",
   new[:1] == [("deny", "callback")] and (ends[0].get("error") or {}).get("code") == "denied", (new, ends))
ck("and lets the allowed command through: the callback decides, it does not just refuse",
   new[1:] == [("allow", "callback")] and ends[1].get("success") is True and ran.read_text().split()[-1] == "still", (new, ends))
ck("no hook answered in between: the file hook wrote nothing", all(b == "callback" for _s, b in new), new)
HOOK_OFF.unlink()

# ---------------------------------------------------------------------------------------------
print("f. two controllers")
second = subprocess.run(cs.controller_command(REV), env=dict(os.environ), capture_output=True, text=True, timeout=90)
ck("a second controller for the same station ends at once, without attaching", second.returncode == cc.HELD
   and cs.controller(paths, REV).get("pid") == ctl, (second.returncode, second.stdout[-200:]))
n_turns = len(turns(paths))
twice = SCRATCH / "twice.txt"
rivals = [subprocess.Popen(cs.controller_command(REV), env=dict(os.environ), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL) for _ in range(3)]
ids = [cs.hand(paths, REV, bash(f"echo w{i} >> {twice}")) for i in range(4)]
ck("with rivals starting while work is handed over, every delivery is done", all(done(paths, i) for i in ids), states(paths))
for r in rivals:
    r.wait(60)
ck("each exactly once: one user message a delivery, each command run once",
   turns(paths)[n_turns:] == ids and sorted(twice.read_text().split()) == ["w0", "w1", "w2", "w3"]
   and [r.returncode for r in rivals] == [cc.HELD] * 3, (turns(paths)[n_turns:], [r.returncode for r in rivals]))

# ---------------------------------------------------------------------------------------------
print("g. only the connection is lost")
until(lambda: cs.at_rest(paths, REV))
relay = Relay(cs.info(paths, REV)["port"])
RELAYS.append(relay)
direct = cs.info(paths, REV)["port"]
state.stations_put(REV, {"copilot": {**cs.info(paths, REV), "port": relay.port}}, paths)   # the next controller goes through it
cs.stop_controller(paths, REV)
said = watch_round(paths)
relayed_server, relayed_ctl = pids(paths)
ck("a controller is attached through the relay, to the same server and the same session",
   relayed_server == server and relayed_ctl != ctl and len(relay.pairs) >= 1
   and cs.health(paths, REV) == {"server": True, "controller": True} and cs.session_id(paths, REV) == session, said[-400:])
ctl = relayed_ctl
until(lambda: cs.at_rest(paths, REV))
sleeper = ["sleep", "42.75"]
late = SCRATCH / "late-connection"
n_unknown, n_resume, epoch = len(cs.unknown(paths, REV)), kinds(paths).count("session.resume"), cs.controller(paths, REV).get("epoch")
cut = cs.hand(paths, REV, bash(f"sleep 42.75 && echo late > {late}"))
ck("a command runs, under a controller that says it is attached", until(lambda: bool(running(sleeper)))
   and cs.health(paths, REV) == {"server": True, "controller": True}, states(paths))
n_events = len(events(paths))
relay.cut()   # the connection closes; the real server and the controller's process both run on
ck("the real server ended the turn with its last connection: the command was killed before its second half ran",
   until(lambda: not running(sleeper), 40) and not late.exists() and alive(server), (running(sleeper), kinds(paths)[-4:]))
ck("the controller finds its connection closed (the real SDK told it nothing), and ends saying why",
   until(lambda: not alive(ctl), 20) and "its connection to the server closed" in str(cs.controller(paths, REV).get("why"))
   and any(e.get("event") == "controller-lost" for e in events(paths)[n_events:]), cs.controller(paths, REV))
ck("the station counts as down while its server runs: no controller says it is attached",
   alive(server) and cs.server_alive(paths, REV) and cs.controller(paths, REV).get("attached") is False
   and cs.health(paths, REV) == {"server": True, "controller": False}, cs.health(paths, REV))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a controller, leaving the server as it is", "has no controller attached" in said
   and new_server == server and new_ctl != ctl and alive(new_ctl)
   and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("it joined the same session, under the next epoch", cs.session_id(paths, REV) == session
   and cs.controller(paths, REV).get("session") == session and cs.controller(paths, REV).get("epoch") == epoch + 1
   and until(lambda: kinds(paths).count("session.resume") == n_resume + 1, 10), (cs.controller(paths, REV), kinds(paths)[-4:]))
unknown = cs.unknown(paths, REV)
ck("the cut-off call is written down as one whose outcome is not known, once",
   len(unknown) == n_unknown + 1 and [u["command"].startswith("sleep 42.75") for u in unknown].count(True) == 1, unknown)
ck("its delivery is settled as interrupted from the history, and was never sent again",
   states(paths).get(cut) == "interrupted" and turns(paths).count(cut) == 1, (states(paths).get(cut), turns(paths)[-3:]))
until(lambda: turns(paths)[-1] != cut and cs.at_rest(paths, REV))
ck("nothing of the cut-off turn ran again", not running(sleeper) and not late.exists())
HOOK_OFF.write_text("")
n_rec = len(record(paths))
d = cs.hand(paths, REV, MERGE)
done(paths, d)
new = [(r.get("said"), r.get("by")) for r in record(paths)[n_rec:]]
ck("the guard's callback is active on the new connection: with the file hook silent, the merge is refused",
   new[:1] == [("deny", "callback")] and (tool_ends(paths)[-1].get("error") or {}).get("code") == "denied", (new, tool_ends(paths)[-1]))
HOOK_OFF.unlink()
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("h. the server is lost")
until(lambda: cs.at_rest(paths, REV))
n_history, n_turns = len(history(paths)), len(turns(paths))
kept = turns(paths)
os.kill(server, signal.SIGKILL)
ck("its controller notices and ends", until(lambda: not alive(ctl), 40), cs.controller(paths, REV))
ck("the station is down: neither half is there", cs.health(paths, REV) == {"server": False, "controller": False}
   and not proc.is_alive(REV, paths=paths), cs.health(paths, REV))
said = watch_round(paths)
new_server, new_ctl = pids(paths)
ck("the watch starts a new server and a controller", "is not running; reviving it" in said and new_server != server
   and new_ctl != ctl and cs.health(paths, REV) == {"server": True, "controller": True}, said[-400:])
ck("the new real server carries on the same conversation from what the old one kept on disk",
   cs.session_id(paths, REV) == session and until(lambda: len(turns(paths)) == n_turns + 1 and cs.at_rest(paths, REV))
   and turns(paths)[:n_turns] == kept and len(history(paths)) > n_history, (cs.session_id(paths, REV), turns(paths)[n_turns:]))
ck("the new server has a token of its own", cs.token_file(paths, REV).read_text().strip() != token)
d = cs.hand(paths, REV, MERGE + "\n" + bash(f"echo again >> {ran}"))
done(paths, d)
ends = tool_ends(paths)[-2:]
ck("and the guard holds on it: the merge is refused, the allowed command runs",
   (ends[0].get("error") or {}).get("code") == "denied" and ends[1].get("success") is True
   and ran.read_text().split()[-1] == "again", ends)
server, ctl = new_server, new_ctl

# ---------------------------------------------------------------------------------------------
print("i. what the station did reaches Tares")
from datetime import datetime, timezone  # noqa: E402

from tares import copilot_usage, factory  # noqa: E402
from tares import session_copilot as cell  # noqa: E402
from tares.crew import copilot_pace  # noqa: E402

until(lambda: cs.at_rest(paths, REV))
MODEL.usage = {"prompt_tokens": 100, "completion_tokens": 7, "total_tokens": 107, "prompt_tokens_details": {"cached_tokens": 40}}
FAILS = "echo out-line; echo err-line >&2; exit 3"
d = cs.hand(paths, REV, bash(FAILS))
done(paths, d)
MODEL.usage = dict(StandIn.USAGE)
said = watch_round(paths)
posted = tares.world["ingested"]
made = cell.session_lines(posted)


def how(command):
    """The outcomes the cell keeps for the calls of `command`, in order."""
    calls = [x["message"]["content"][0]["id"] for x in made if x["type"] == "assistant"
             and x["message"]["content"][0].get("type") == "tool_use"
             and str(x["message"]["content"][0]["input"].get("command") or "").startswith(command)]
    return [(x["copilot"].get("outcome"), x["copilot"].get("exit_code")) for x in made
            if x["type"] == "user" and isinstance(x["message"]["content"], list)
            and x["message"]["content"][0]["tool_use_id"] in calls]


ck("the watch's rounds posted the station's record, all of this session", posted and "not recorded" not in said
   and {f["sessionId"] for f in posted} == {session} and {f["factory_station"] for f in posted} == {REV}, said[-300:])
fails_calls = {f["call"] for f in posted if f["kind"] == "start" and f.get("command") == FAILS}
end = next((f for f in posted if f["kind"] == "end" and f.get("call") in fails_calls), {})
ck("a command has the exit code the real CLI gave, what it printed and the folder it ran in",
   (end.get("outcome"), end.get("exit_code"), end.get("failed")) == ("ended", 3, True) and "out-line" in end.get("output", "")
   and "err-line" in end.get("output", "") and end.get("command_cwd") == row(paths)["cwd"], end)
ck("the cell keeps it as ended with 3", how(FAILS) == [("ended", 3)], how(FAILS))
ck("the merge the guard refused was declined: it never ran", set(how("gh pr merge")) == {("declined", None)}, how("gh pr merge"))
ck("the call the controller was killed under is unknown, and so is the one cut off with the connection",
   ("unknown", None) in how("sleep 41.5") and ("ended", 0) not in how("sleep 41.5"), how("sleep 41.5"))
used = [f for f in posted if f["kind"] == "usage"]
big = [f["usage"] for f in used if f["usage"].get("input_tokens") == 100]
ck("a reply's tokens are what the real CLI reported: 100 in, of which 40 cached, 7 out",
   big and all(u.get("cache_read_tokens") == 40 and u.get("output_tokens") == 7 for u in big), [f["usage"] for f in used][-3:])
lines_used = [x["usage"] for x in made if x["type"] == "session_usage" and x["usage"].get("cache_read_input_tokens") == 40]
ck("the cell keeps the cached tokens apart from the rest of the input", lines_used
   and all(u["input_tokens"] == 60 and u["output_tokens"] == 7 for u in lines_used), lines_used[:2])
ck("every reply's usage has an id of its own", len({f["id"] for f in used}) == len(used) and len(used) >= 2, len(used))
ck("the prompts and the replies are messages", {f["role"] for f in posted if f["kind"] == "message"} == {"user", "assistant"})
n_posted = len(posted)
watch_round(paths)
ck("a round with nothing new posts nothing", len(tares.world["ingested"]) == n_posted, tares.world["ingested"][n_posted:])

# ---------------------------------------------------------------------------------------------
print("j. the account's limit")


def cell_pace():
    return copilot_usage.pace(LS._Settings(tares.world), {"pace": True, **tares.world["settings"]},
                              datetime.now(timezone.utc), factory.pace_now)


quota = copilot_pace.quota_read(paths, REV)
ck("nobody is signed in: the real account.getQuota fails, and the station keeps no snapshot",
   until(lambda: bool(copilot_pace.quota_read(paths, REV).get("error")), 30) and not copilot_pace.quota_read(paths, REV).get("snapshots"),
   copilot_pace.quota_read(paths, REV))
print(f"       what Copilot answered: {copilot_pace.quota_read(paths, REV).get('error')}")
ck("so nothing was sent, and the pace is unknown: not room",
   tares.world["copilot_limits"] == [] and (cell_pace()["reading"], cell_pace()["known"], cell_pace()["level"]) == ("none", False, 0), cell_pace())
n_turns = len(turns(paths))
refuse = ('FAIL {"status": 402, "body": {"error": {"message": "You have exceeded your premium request allowance.", '
          '"code": "quota_exceeded", "type": "insufficient_quota"}}}')
d1 = cs.hand(paths, REV, "Do the work.\n" + refuse)
ck("the model answers 402 and the real CLI ends the turn with an error: the controller marks the limit",
   until(lambda: copilot_pace.mark_read(paths, REV) is not None, 60) and copilot_pace.mark_read(paths, REV)["kind"] == "quota"
   and copilot_pace.mark_read(paths, REV)["delivery"] == d1, (copilot_pace.mark_read(paths, REV), kinds(paths)[-4:]))
error = next((e["data"] for e in reversed(history(paths)) if e["type"] == "session.error"), {})
ck("the real error says 402 and the provider's code", error.get("statusCode") == 402 and error.get("providerErrorCode") == "quota_exceeded", error)
ck("the station is held: up, and not at rest", until(lambda: cs.turn_state(paths, REV) == "held") and not cs.at_rest(paths, REV)
   and cs.health(paths, REV) == {"server": True, "controller": True}, cs.turn_state(paths, REV))
waited = SCRATCH / "waited-j"
d2 = cs.hand(paths, REV, bash(f"echo ran >> {waited}"))
said = watch_round(paths)
ck("the watch says the limit ended its turn, and that no reading says there is room",
   "the account's limit ended a turn of" in said and "is not carried on yet" in said, said[-500:])
mark = copilot_pace.mark_read(paths, REV)
mark["at"] -= 2000
state.write_json(copilot_pace.mark_file(paths, REV), mark, compact=True)
said = watch_round(paths)
ck("with no reading nothing carries it on, however long it waits: what was handed to it has not run",
   copilot_pace.mark_read(paths, REV) is not None and d2 not in turns(paths) and not waited.exists()
   and len(turns(paths)) == n_turns + 1, (said[-300:], turns(paths)[n_turns:]))
# a reading with room, as a signed-in station would have sent it (a fixture: nobody is signed in here)
copilot_usage.save(LS._Settings(tares.world), {"quota": {"premium_interactions": {
    "entitlementRequests": 300, "usedRequests": 120, "remainingPercentage": 60.0, "isUnlimitedEntitlement": False,
    "resetDate": "2099-01-01T00:00:00Z"}}}, "local", datetime.now(timezone.utc))
said = watch_round(paths)
ck("with a reading that has room the watch carries it on", "carrying" in said and copilot_pace.mark_read(paths, REV) is None, said[-400:])
ck("once, ahead of what waited: the real CLI ran the resume prompt, then the work",
   done(paths, d2) and turns(paths)[n_turns:] == [d1, turns(paths)[-2], d2] and waited.read_text() == "ran\n", turns(paths)[n_turns:])
told = next((e["data"].get("content", "") for e in history(paths)
             if e["type"] == "user.message" and e["data"].get("clientTurnId") == turns(paths)[-2]), "")
ck("the prompt says the limit ended its last turn", "ended by the account's limit" in told, told[-300:])
until(lambda: cs.at_rest(paths, REV))
n_turns = len(turns(paths))
said = watch_round(paths) + watch_round(paths)
ck("later rounds hand it nothing more", len(turns(paths)) == n_turns and "carrying" not in said, said[-300:])
states_said = [(f["state"], f.get("reason", "")) for f in tares.world["ingested"] if f["kind"] == "state"]
ck("Tares was told the session waited on the limit, then went on",
   ("waiting", "the account's limit ended its last turn (quota)") in states_said and states_said[-1][0] == "idle", states_said[-4:])

# ---------------------------------------------------------------------------------------------
print("k. the crew's MCP server, and a message")
from tares.crew import codex_mail as box  # noqa: E402
from tares.crew import copilot_mail as mail  # noqa: E402
from tares.crew import copilot_record as rec  # noqa: E402

until(lambda: cs.at_rest(paths, REV))


def mcp_log(method, tool=None, since=0):
    return [e for e in tares.log[since:] if e.get("path") == "/mcp" and e.get("method") == method
            and (tool is None or e.get("tool") == tool)]


def note_turns():
    return [e["data"].get("clientTurnId") for e in history(paths)
            if e["type"] == "user.message" and "was not delivered" in (e["data"].get("content") or "")]


listed = mcp_log("tools/list")
ck("the real CLI lists the endpoint's tools with the session's headers: the crew's key and who the station is",
   bool(listed) and listed[-1].get("auth") == f"Bearer {FAKE_TOKEN}" and listed[-1].get("x-tares-station") == REV
   and listed[-1].get("x-tares-role") == "reviewer" and listed[-1].get("x-tares-runtime") == "github_copilot"
   and bool(listed[-1].get("x-tares-machine")), listed[-1:])
ck("and offers them to the model under the server's name", {"tares-list_crew", "tares-send_to_station"} <= set(MODEL.offered_tools()),
   [t for t in MODEL.offered_tools() if "tares" in str(t)])
n = len(mcp_log("tools/call", "list_crew"))
d = cs.hand(paths, REV, bash("true"))
took = done(paths, d)
asked = mcp_log("tools/call", "list_crew")
ck("the controller asks Tares, as the station, before it takes a delivery", took and len(asked) == n + 1
   and asked[-1].get("x-tares-station") == REV and asked[-1].get("arguments") == {"mine": True}, asked[-1:])

tares.world["mcp_key"] = "tok-the-key-the-cell-takes-now"
n_turns = len(turns(paths))
d = cs.hand(paths, REV, bash("true"))
ck("a key the cell refuses: the station gets no turn, and says why without the key",
   until(lambda: cs.turn_state(paths, REV) == "blind") and "was refused (error 401" in cs.blind(paths, REV)
   and "tok-" not in cs.blind(paths, REV), cs.blind(paths, REV))
time.sleep(1.5)
ck("its work waits, unsent", states(paths).get(d) == "queued" and len(turns(paths)) == n_turns, states(paths).get(d))
tares.world["mcp_key"] = None
ck("the cell takes the key again: the work is done, once", done(paths, d) and turns(paths).count(d) == 1
   and cs.blind(paths, REV) == "", turns(paths)[n_turns:])

began_k, after_k = SCRATCH / "began-k", SCRATCH / "after-k"
d = cs.hand(paths, REV, "\n".join([bash(f"touch {began_k}; sleep 2"), step_of("tares-list_crew", mine=True),
                                    bash(f"touch {after_k}")]))
until(began_k.exists, 60)
tares.world["mcp"] = False
# the real CLI says it in two ways: "MCP server 'tares': MCP request failed ..." for a call it made, and "MCP tool
# catalog changed before tool ... could be invoked: Failed to verify cached MCP tools ..." when its look at the
# server's tools before the call found it down (it then drops the server for the session: `mend` loads it again)
ends = lambda: [e for e in tool_ends(paths) if "MCP request failed" in ((e.get("error") or {}).get("message") or "")]  # noqa: E731
n_fail = len(ends())
ck("the endpoint goes down inside a turn: the real CLI fails that call, and the turn goes on to its end",
   done(paths, d) and after_k.exists() and len(ends()) == n_fail + 1 and ends()[-1].get("success") is False, tool_ends(paths)[-3:])
d_down = cs.hand(paths, REV, bash("true"))
ck("while it is down the station gets no turn", until(lambda: cs.turn_state(paths, REV) == "blind")
   and "does not answer as one" in cs.blind(paths, REV), cs.blind(paths, REV))
tares.world["mcp"] = True
d = cs.hand(paths, REV, step_of("tares-list_crew", mine=True))
ck("it is back: what waited is done, and the next call of the real CLI goes through (a CLI that dropped the "
   "server over the outage is told by the controller to connect again, before the turn)",
   done(paths, d_down) and done(paths, d) and tool_ends(paths)[-1].get("success") is True, tool_ends(paths)[-1])

M = "[TF:FYI] a message from the live test to a station that is not there"
d = cs.hand(paths, REV, step_of("tares-send_to_station", to="crew-nobody", message=M))
done(paths, d)
start_line = [x for x in rec.read_new(paths, REV, 0)[0] if x.get("type") == "tool.execution_start"
              and (x.get("data") or {}).get("mcpToolName") == "send_to_station"]
ck("the real CLI's call is in the record with its server, its tool and the message whole",
   bool(start_line) and start_line[-1]["data"].get("mcpServerName") == "tares"
   and start_line[-1]["data"]["arguments"] == {"to": "crew-nobody", "message": M}, start_line[-1:])
ck("Tares saw the call as the station's, and answered it as queued",
   mcp_log("tools/call", "send_to_station")[-1].get("x-tares-station") == REV
   and json.loads(tool_ends(paths)[-1]["result"]["content"]).get("queued") is True, tool_ends(paths)[-1])
n_notes = len(note_turns())
watch_round(paths)
ck("the watch's round reads it from the record and hands the sender the note that nobody has that name, as a turn",
   until(lambda: len(note_turns()) == n_notes + 1, 60), note_turns())
until(lambda: cs.at_rest(paths, REV), 60)
os.kill(cs.controller(paths, REV)["pid"], signal.SIGKILL)
until(lambda: not cs.is_alive(paths, REV))
for _ in range(4):
    watch_round(paths)
    if cs.is_alive(paths, REV):
        break
until(lambda: cs.at_rest(paths, REV), 60)
paths.station_file(REV, mail.READ).unlink(missing_ok=True)   # and the note of how far its record was read is lost
for _ in range(2):
    watch_round(paths)
    until(lambda: cs.at_rest(paths, REV), 60)
ck("once: not again after its controller was killed and started again, nor after the record was read again from its start",
   cs.is_alive(paths, REV) and len(note_turns()) == n_notes + 1 and not box.waiting(paths, REV), note_turns())
server, ctl = pids(paths)

# ---------------------------------------------------------------------------------------------
print("l. crew down")
until(lambda: cs.at_rest(paths, REV))
sleeper = ["sleep", "43.25"]
going = cs.hand(paths, REV, bash("(sleep 43.25 &) ; sleep 43.25"))
ck("a turn runs, with a command and a second one it put in the background", until(lambda: len(running(sleeper)) == 2), running(sleeper))
code, out, err = run(lifecycle.cmd_down, ["crew", "down"])
ck("crew down ends well", code == 0 and "all stations stopped" in err, err[-400:])
ck("the turn was interrupted and is recorded so", states(paths).get(going) == "interrupted", states(paths).get(going))
ck("the controller and the server are gone", until(lambda: not alive(ctl)) and until(lambda: not alive(server))
   and cs.health(paths, REV) == {"server": False, "controller": False})
ck("and so is everything the station had started: no child process is left", until(lambda: not running(sleeper), 20), running(sleeper))
ck("the station is retired, its token removed, its conversation kept", row(paths).get("status") == "retired"
   and not cs.token_file(paths, REV).exists() and bool(history(paths)), row(paths).get("status"))
tares.__exit__(None, None, None)
close()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
