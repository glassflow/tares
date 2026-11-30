"""What `tares factory roster` costs through the dispatcher (TR-951): the processes it starts and the
requests it makes, counted; its time, printed.

roster goes dispatcher -> tares.crew.views. The whole path runs from a fresh interpreter: start Python,
import tares.cli, resolve the address, dispatch, read the sessions, print the roster. Against a throwaway
crew (tests/_crew_fake.py): no stations, a fake Claude Code, no Tares.

The gate is a count (TR-1840): every run exits 0 and prints the roster, a roster asks Claude Code for the
session list once, starts at most SPAWNS processes in all and makes at most REQUESTS requests to Tares.
The time is printed, not a gate: five timed runs after one untimed warm-up (the first run reads the
modules from disk), with the same five for the dispatcher alone (`help`, which prints the usage and does
nothing else), against the limits below, marked "timing, not a gate". With --enforce-timing (on a quiet
machine, by hand) the limits are checks: the median under 300 ms (or, on a machine where the dispatcher
alone is slow, 6.5 times its median, at most 450 ms), and the dispatcher's own share under DISPATCH_MS.

Run: .venv/bin/python tests/test_crew_startup_time.py [--enforce-timing]
"""
import http.server
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _crew_fake import fake_crew_env  # noqa: E402
from _timing import timing  # noqa: E402

# The counts (TR-1840): a roster starts Claude Code twice (`claude agents --json` for the session list,
# `claude --version` for the version it shows) and asks Tares once (/health).
SPAWNS = 2
REQUESTS = 1
LIMIT_MS = 300
RUNS = 5
# A slower machine (a CI runner) takes proportionally longer to start Python and import the engine, so the limit
# grows with the dispatcher-alone median measured in the same run. Measured on Linux CI (TR-1276), the roster
# median is 4.5 to 5.2 times the dispatcher-alone median (186/41, 223/46, 271/56, 272/55, 281/56, 283/59,
# 302/58 and 310/64 ms); 6.5 keeps a quarter of margin over the worst. The dispatcher run imports the engine
# too, so a slowdown on the shared path lifts it; two bounds keep that honest: the scaled limit never goes
# above CAP_MS (the slowest CI median seen is 310 ms), and the dispatcher alone must stay under
# DISPATCH_MS (41 to 66 ms on CI, 33 ms on M1). On a fast machine the limit stays 300 ms, so the M1 check
# keeps its meaning there. Windows starts processes more slowly and nothing measured it against 100 ms, so
# there the bound stays at the 150 ms it had before.
RATIO = 6.5
CAP_MS = 450
DISPATCH_MS = 150 if os.name == "nt" else 100
# Windows pays more for the same roster: the fake Claude Code is a second Python start (about 190 ms there), and the HTTP
# client builds its SSL context (about 170 ms), so a CI run measured 633 ms against a dispatcher alone of 91 ms (TR-1228).
# The ratio is no guide there, so Windows has one bound: 800 ms, well under the 2.6 s a refused connect cost before.
WIN_LIMIT_MS = 800

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


T = Path(tempfile.mkdtemp(prefix="tares crew startup "))
ENV = fake_crew_env(T)
ENV["PYTHONPATH"] = str(ROOT)
ENV.pop("PYTHONSTARTUP", None)
# The roster looks for sessions someone has open by reading every process's command line. That costs the machine's
# process count, which says nothing about the engine, so the test hands the engine an empty process list instead
# (the hook a suite's fake ps uses).
(T / "fake-ps").mkdir()
ENV["TARES_FAKE_PS_DIR"] = str(T / "fake-ps")

# The roster asks once whether Tares answers (/health), and a refused connect to the throwaway crew's closed port takes
# 2 s on Windows (the profile of a CI run: socket.connect, 2.000 s of 2.6 s) where Linux and macOS refuse at once. That
# wait says nothing about the engine, so on Windows a local stand-in answers /health and the roster gets its answer
# at once. Elsewhere the closed port stays, as the limits were measured with it.
if os.name == "nt":
    class _Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    _srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=_srv.serve_forever, daemon=True).start()
    ENV["TARESD_URL"] = f"http://127.0.0.1:{_srv.server_address[1]}"

# what `tares factory roster` does, from the interpreter up (the installed `tares` is this same entry point)
FACTORY = [sys.executable, "-c", "import sys; sys.argv = ['tares', 'factory'] + sys.argv[1:]; from tares.cli import main; main()", "roster"]
DISPATCH_ONLY = [sys.executable, "-c",
                 "import os; from tares.crew.dispatch import run; run(['help'], dict(os.environ))"]


def timed(cmd, n=RUNS):
    """Wall time in ms of n runs after a warm-up, and the exit codes and the first stdout line."""
    subprocess.run(cmd, capture_output=True, env=ENV, cwd=str(T))
    ms, codes, first = [], [], ""
    for _ in range(n):
        t = time.perf_counter()
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=ENV, cwd=str(T))
        ms.append((time.perf_counter() - t) * 1000)
        codes.append(r.returncode)
        if not first and r.stdout:
            first = r.stdout.splitlines()[0]
    return ms, codes, first


def show(label, ms):
    print(f"  {label}: " + ", ".join(f"{m:.0f}" for m in ms) + f" ms, median {statistics.median(ms):.0f} ms")


ms, codes, first = timed(FACTORY)
show("tares factory roster ", ms)
d_ms, d_codes, _ = timed(DISPATCH_ONLY)
show("dispatcher + help    ", d_ms)

ck("every run exits 0", codes == [0] * RUNS, str(codes))
ck("...and prints the roster", first == "crew: crew (orchestrator: crew-orchestrator)", first)
ck("the dispatcher alone (interpreter, imports, usage) exits 0 every time", d_codes == [0] * RUNS, str(d_codes))
if os.name == "nt":
    limit, why = WIN_LIMIT_MS, f"{WIN_LIMIT_MS} ms (Windows)"
else:
    limit = min(CAP_MS, max(LIMIT_MS, RATIO * statistics.median(d_ms)))
    why = f"{limit:.0f} ms" + ("" if limit == LIMIT_MS else f" ({RATIO} times the dispatcher alone on this slower machine, at most {CAP_MS} ms)")
timing(ck, f"median of {RUNS} runs of `tares factory roster` is under {why}", statistics.median(ms) < limit,
       f"median {statistics.median(ms):.0f} ms; dispatcher alone {statistics.median(d_ms):.0f} ms")
if statistics.median(ms) >= limit:  # where the time goes, for the log of a slow machine
    # a script file: `python -m cProfile -c` needs Python 3.13
    (T / "roster_main.py").write_text("import sys\nsys.argv = ['tares', 'factory', 'roster']\nfrom tares.cli import main\nmain()\n", encoding="utf-8")
    prof = subprocess.run([sys.executable, "-m", "cProfile", "-s", "cumulative", str(T / "roster_main.py")],
                          capture_output=True, env=ENV, cwd=str(T))
    print("\n".join((prof.stdout + prof.stderr).decode("utf-8", "replace").splitlines()[:45]))
timing(ck, f"the dispatcher's own share (interpreter, imports, exec) is under {DISPATCH_MS} ms",
       statistics.median(d_ms) < DISPATCH_MS, f"median {statistics.median(d_ms):.0f} ms")

# What the time is spent on: each call to Claude Code is a process start (the fake one is a second Python), a
# third to half of the roster. One `claude agents --json` per roster, not one for adopting and one for listing.
# Every process the roster starts is noted (subprocess.Popen, in the roster's own interpreter), and every request
# to Tares (the engine's test hook TARES_URL_LOG).
calls = Path(ENV["FAKE_CLAUDE_STATE"]) / "calls.jsonl"
calls.unlink(missing_ok=True)
spawn_log, url_log = T / "spawns.jsonl", T / "urls.log"
COUNTED = [sys.executable, "-c",
           "import json, os, subprocess, sys\n"
           "_init = subprocess.Popen.__init__\n"
           "def counted(self, args, *a, **k):\n"
           "    with open(os.environ['SPAWN_LOG'], 'a', encoding='utf-8') as f:\n"
           "        f.write(json.dumps(args if isinstance(args, str) else [str(x) for x in args]) + '\\n')\n"
           "    _init(self, args, *a, **k)\n"
           "subprocess.Popen.__init__ = counted\n"
           "sys.argv = ['tares', 'factory', 'roster']\n"
           "from tares.cli import main\nmain()\n"]
r = subprocess.run(COUNTED, capture_output=True, text=True, encoding="utf-8", cwd=str(T),
                   env=dict(ENV, SPAWN_LOG=str(spawn_log), TARES_URL_LOG=str(url_log)))
ck("the counted roster exits 0 and prints the roster", r.returncode == 0
   and r.stdout.startswith("crew: crew (orchestrator: crew-orchestrator)"), (r.returncode, r.stdout[:200], r.stderr[-300:]))
asked = [json.loads(line)["args"] for line in calls.read_text(encoding="utf-8").splitlines() if line.strip()] if calls.is_file() else []
ck("a roster asks Claude Code for the session list once", asked.count(["agents", "--json"]) == 1, str(asked))
spawned = [json.loads(line) for line in spawn_log.read_text(encoding="utf-8").splitlines()] if spawn_log.is_file() else []
ck(f"a roster's process starts: {len(spawned)}, at most {SPAWNS}", len(spawned) <= SPAWNS, str(spawned))
urls = url_log.read_text(encoding="utf-8").split() if url_log.is_file() else []
ck(f"a roster's requests to Tares: {len(urls)}, at most {REQUESTS}", len(urls) <= REQUESTS, str(urls))

shutil.rmtree(T, ignore_errors=True)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
