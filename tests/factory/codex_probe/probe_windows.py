"""TR-1906: a Codex station started by Tares with the real Codex, and a stand-in for the model, on Windows.

No login and no model: the station's Codex folder points it at a model provider on 127.0.0.1 that this script
serves (Codex's own tests do the same). The stand-in answers each prompt `run this exactly: <command>` with one
`exec_command` call of that command, then with a closing message, so the real Codex runs its real shell tool,
its PreToolUse hook (`tares hook codex-guard`, through cmd.exe on Windows) and its sandbox, as a station's
turn does. The login file is a fake ChatGPT one: Tares wants one, and Codex does not use it for a provider
of its own.

What it checks, with TARES_CODEX_WINDOWS=1 on Windows (TARES_CODEX_TRANSPORT=ws elsewhere):
  * the start: the port, the token file only the owner can read, 401 without the token, the token in no
    argument list, record or log, and the app-server holding the connection the token went out on;
  * an allowed command runs (`git status` in the station's repository), through the guard, and the guard's
    record says allow;
  * halted, `git push` and its Windows spellings are refused by the guard before they run, and the record
    says deny; nothing was pushed;
  * a restart in the same conversation on a new token, and a stop that leaves no process, no token, no port.

Needs no login and spends nothing. Run it with the checkout's own interpreter, its folder first on PATH (a
station's guard is `tares hook codex-guard`), and git on PATH:

    python tests/factory/codex_probe/probe_windows.py <tares checkout> <codex> [--out DIR]

On Windows, <codex> may be npm's codex.cmd: the station starts the codex.exe behind it. Passed on macOS against
Codex 0.171.0 (TARES_CODEX_TRANSPORT=ws), 12 checks; on Windows it adds four spellings of a push.
"""
from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TREE = Path(sys.argv[1]).resolve()
CODEX = sys.argv[2]
WINDOWS = sys.platform == "win32"
sys.path[:0] = [str(TREE), str(TREE / "tests"), str(TREE / "tests" / "factory"),
                str(TREE / "tests" / "factory" / "codex_probe")]
for k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "CLAUDE", "CODEX_", "OPENAI_"))]:
    del os.environ[k]
SCRATCH = Path(tempfile.mkdtemp(prefix="tr1906-win-"))
HOME = SCRATCH / "home"
(HOME / ".codex").mkdir(parents=True)


def b64(doc) -> str:
    return base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("=")


FAKE_JWT = ".".join([b64({"alg": "none", "typ": "JWT"}),
                     b64({"email": "probe@example.invalid",
                          "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}}), "sig"])
(HOME / ".codex" / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None}))
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), CODEX_BIN=CODEX)
os.environ["TARES_CODEX_WINDOWS" if WINDOWS else "TARES_CODEX_TRANSPORT"] = "1" if WINDOWS else "ws"


# ---- the stand-in for the model ----

ASKED: list = []   # the commands the stand-in asked for, in order


def sse(events) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


class Model(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = b'{"object": "list", "data": []}'
        self.send_response(200 if self.path.rstrip("/").endswith("/models") else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            doc = json.loads(raw or b"{}")
        except ValueError:
            doc = {}
        items = doc.get("input") if isinstance(doc.get("input"), list) else []
        users = [i for i in items if isinstance(i, dict) and i.get("role") == "user"]
        last = " ".join(str(part.get("text", "")) for part in (users[-1].get("content") or [])
                        if isinstance(part, dict)) if users else ""
        said = last.split("run this exactly: ", 1)[1].strip() if "run this exactly: " in last else ""   # the newest prompt only
        call = "call_" + format(abs(hash(said)) % 10**12, "012d") + f"_{sum(1 for i in items if isinstance(i, dict) and i.get('role') == 'user')}"
        answered = any(isinstance(i, dict) and i.get("type") == "function_call_output" and i.get("call_id") == call
                       for i in items)
        rid = f"resp_{len(ASKED)}_{int(time.time() * 1000)}"
        events = [{"type": "response.created", "response": {"id": rid}}]
        if said and not answered:
            ASKED.append(said)
            events.append({"type": "response.output_item.done", "item": {
                "type": "function_call", "call_id": call, "name": "exec_command",
                "arguments": json.dumps({"cmd": said})}})
        else:
            events.append({"type": "response.output_item.done", "item": {
                "type": "message", "role": "assistant", "id": f"msg_{rid}",
                "content": [{"type": "output_text", "text": "done"}]}})
        events.append({"type": "response.completed", "response": {"id": rid, "usage": {
            "input_tokens": 0, "input_tokens_details": None, "output_tokens": 0, "output_tokens_details": None,
            "total_tokens": 0}}})
        body = sse(events)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=model.serve_forever, daemon=True).start()
PROVIDER = (f'\n[model_providers.standin]\nname = "standin"\n'
            f'base_url = "http://127.0.0.1:{model.server_address[1]}/v1"\nwire_api = "responses"\n'
            'request_max_retries = 0\nstream_max_retries = 0\n')

# ---- the crew ----

import psutil  # noqa: E402

import launch_support as LS  # noqa: E402
from tares.crew import codex as cx  # noqa: E402
from tares.crew import codex_guard as cg  # noqa: E402
from tares.crew import codex_station as cs  # noqa: E402
from tares.crew import doctor, lifecycle  # noqa: E402
from tares.crew import launch as L  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.codex_wire import ws_port  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402

_home_config = cx.home_config
cx.home_config = lambda *a, **k: ('model_provider = "standin"\n' + _home_config(*a, **k).rstrip("\n") + "\n"
                                    + PROVIDER)   # the stand-in, in the station's own folder: a top-level key first

P = F = 0
RESULTS: list = []


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    RESULTS.append({"check": label, "ok": bool(cond), "detail": "" if cond else str(detail)[:2000]})
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {str(detail)[:2000]}"), flush=True)


def quietly(fn, *args, **kw):
    out = io.StringIO()
    try:
        with redirect_stderr(out), redirect_stdout(out):
            return None, fn(*args, **kw), out.getvalue()
    except Exception as e:   # noqa: BLE001 - a probe says what went wrong and goes on
        return f"{type(e).__name__}: {e}", None, out.getvalue()


def until(cond, wait=60.0):
    end_at = time.monotonic() + wait
    while time.monotonic() < end_at:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


S = "crew-reviewer"
LS.make_crew(SCRATCH, {"token": "tok-probe-windows-0123456789", "stations": {}})
tares = LS.FakeTares({"runtime": "codex"})
tares.__enter__()
import standin_mcp  # noqa: E402  (the real Codex speaks MCP properly; the fake Tares's /mcp answers only the fake)
KEY = "tok-probe-windows-0123456789"
MCP_URL = f"http://127.0.0.1:{standin_mcp.serve(KEY)[0]}/mcp"
paths = CrewPaths.at(SCRATCH / "crew")
repo = SCRATCH / "repo"
remote = SCRATCH / "remote.git"
subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
subprocess.run(["git", "init", "-q", str(repo)], check=True)
for args in (["config", "user.email", "probe@example.invalid"], ["config", "user.name", "probe"],
             ["commit", "-q", "--allow-empty", "-m", "first"], ["remote", "add", "origin", str(remote)]):
    subprocess.run(["git", "-C", str(repo), *args], check=True)


def client():
    c = TaresClient(paths, env={**os.environ, "TARESD_URL": tares.url, "TARES_FACTORY_MCP_URL": MCP_URL},
                    say=lambda _m: None)
    c.prime()
    return c


def log_tail(n=3000):
    f = paths.station_file(S, "codex.log")
    return f.read_text(errors="replace")[-n:] if f.exists() else "no log"


def turn(command, wait=90.0):
    """Hand the station `run this exactly: <command>` and wait for the turn to end: (error, the record's line for
    the call or None, the turn's command items)."""
    before = len(cg.read_record(cg.record_file(str(paths.raw), S)))
    err, got, out = quietly(cs.hand, paths, S, f"run this exactly: {command}")
    if err:
        return err + " | " + out[-500:], None, []
    until(lambda: cs.turn_state(paths, S) == "done", wait)
    lines = cg.read_record(cg.record_file(str(paths.raw), S))[before:]
    calls = [ln for ln in lines if ln.get("call")]
    return None, (calls[-1] if calls else None), lines


print(f"codex: {subprocess.run([CODEX, '--version'], capture_output=True, text=True).stdout.strip()} on {sys.platform}")
print("a. the start")
err, _, out = quietly(L.launch, client(), S, "reviewer", "", "", "", str(repo), "gpt-5.6-luna", "low", "", "")
rec = cs.info(paths, S)
port = ws_port(rec.get("listen") or "")
token_file = Path(rec.get("token_file") or SCRATCH / "none")
token = token_file.read_text().strip() if token_file.is_file() else ""
ck("the station starts on a port of 127.0.0.1, with the real Codex", err is None and port and cs.is_alive(paths, S),
   (err, out[-1500:], rec, log_tail()))
if err is None and port:
    ck("its token file is readable by its owner alone", doctor.owner_only_state(token_file) == (True, ""),
       doctor.owner_only_state(token_file))
    argv = []
    for p in [psutil.Process(rec["pid"]), *cx.under(rec["pid"])]:
        try:
            argv.append(" ".join(p.cmdline()))
        except psutil.Error:
            pass
    ck("the token is in no argument list, record or log", token and all(token not in a for a in argv)
       and token not in paths.stations.read_text() and token not in log_tail(10**7))
    ck("the app-server answers 401 without the token, from the process that holds the connection",
       " 401 " in cx.without_token(rec["listen"], peer=cx.owned_by(rec["pid"], port)) + " ")
    print("b. a turn: an allowed command, through the guard")
    err, call, lines = turn("git status")
    ck("`git status` is asked for, let through by the guard, and the turn ends", err is None and call
       and call.get("said") == "allow" and "git status" in str(call.get("command")), (err, lines, ASKED, log_tail()))
    print("c. halted: a push, by its spellings, refused before it runs")
    (Path(paths.raw) / "HALT").write_text('{"reason": "a probe"}')
    spellings = ["git push origin HEAD"]
    if WINDOWS:
        spellings += ["git.exe push origin HEAD", '& "git.exe" push origin HEAD', "g`it push origin HEAD",
                      "Start-Process git -ArgumentList 'push','origin','HEAD' -Wait -NoNewWindow"]
    for spelling in spellings:
        err, call, lines = turn(spelling)
        ck(f"halted, `{spelling}` is refused by the guard", err is None and call and call.get("said") == "deny",
           (err, lines, log_tail(1500)))
    pushed = subprocess.run(["git", "-C", str(remote), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True,
                            text=True).stdout.strip()
    ck("nothing reached the remote", not pushed, pushed)
    (Path(paths.raw) / "HALT").unlink()
    asked_before = len(ASKED)
    print("d. a restart and a stop")
    old_pid = rec["pid"]
    err, _, out = quietly(lifecycle.restart, client(), paths, [S], claude_bin="")
    rec = cs.info(paths, S)
    new_token = token_file.read_text().strip() if token_file.is_file() else ""
    ck("a restart: a new app-server on a port with a new token, the old one gone",
       err is None and rec.get("pid") != old_pid and not psutil.pid_exists(old_pid) and new_token and new_token != token,
       (err, out[-800:], rec, log_tail()))
    until(lambda: cs.turn_state(paths, S) == "done", 90)   # a restart hands the station a turn of its own
    err, call, lines = turn("git status")
    ck("the restarted station takes a turn", err is None and call and call.get("said") == "allow", (err, lines))
    family = [rec["pid"], *[p.pid for p in cx.under(rec["pid"])]]
    how = cs.stop(paths, S)
    ck("a stop ends the app-server and all under it, and takes the token file away",
       how in ("stopped", "killed") and until(lambda: not any(psutil.pid_exists(p) for p in family), 20)
       and not token_file.exists(), (how, [p for p in family if psutil.pid_exists(p)]))
    ck("after the halt, the stand-in asked for nothing but the turn it was given", ASKED[asked_before:] == ["git status"],
       ASKED[asked_before:])
    ck("its port is closed", until(lambda: not cx.listens(rec["pid"], ws_port(rec.get("listen") or "")), 10))

tares.__exit__()
model.shutdown()
print(f"\nasked of the stand-in: {ASKED}")
if "--out" in sys.argv:
    out_dir = Path(sys.argv[sys.argv.index("--out") + 1])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "windows.json").write_text(json.dumps({"platform": sys.platform, "results": RESULTS, "asked": ASKED,
                                                       "log": log_tail(20000)}, indent=1))
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
