"""Planning on a Copilot crew against a real scratch Tares: one dry run of scripts/copilot_planning_smoke.py
(TR-1888).

tests/test_crew_copilot_planning.py checks what `tares factory spec` and `session` start, against a fake Tares.
This is the other half, with a real cell and its real MCP server, both scratch: the session that `tares factory
spec` starts on a Copilot crew plans a project through the Tares tools it was given (a stand-in plays it: no
model), the second ticket waits on the first, and the project is handed over. Read back from the cell: the
tickets, the one that is ready, the hand-over with the repo, the project in the list the crew works from. The
running orchestrator keeps its conversation, is handed the hand-over message as its next turn, and
`tares factory session <project>` takes the project back and opens bound to it.

A real Copilot is the same script without --dry-run, run by hand. Unix only.
Run: python tests/test_crew_copilot_planning_smoke.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: the stand-in copilot is a script\n\n0 passed, 0 failed")
    sys.exit(0)
if not shutil.which("git"):
    print("skipped: it needs git\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "copilot_planning_smoke.py"
P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


tmp = Path(tempfile.mkdtemp(prefix="tcps-", dir="/tmp"))
work = tmp / "w"
env = {k: v for k, v in os.environ.items()
       if not k.startswith(("TARES", "FACTORY", "COPILOT", "FAKE_COPILOT", "GH_", "GITHUB_")) and k != "TARESD_URL"}
try:
    r = subprocess.run([sys.executable, str(SCRIPT), "--dry-run", "--workdir", str(work), "--timeout", "300"], env=env,
                       cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    out = r.stdout + r.stderr
    block = out[out.find("---- TR-1888 smoke result ----"):] if "---- TR-1888 smoke result ----" in out else ""
    ck("the dry run exits 10, never 0: no model planned anything", r.returncode == 10, f"{r.returncode}\n{out[-2500:]}")
    ck("`tares factory spec` of a Copilot crew opened the planning session in the repo, with its manual",
       "opening Copilot as copilot-plan-smoke-spec in" in out and "the planning session opened in" in out, out[-1500:])
    ck("the plan is on the cell: two tickets, the second waiting on the first, which is ready for the crew",
       '"ticket": "T1", "title": "Add multiply(a, b) to calc.py", "ready": true, "depends_on": []' in block
       and '"ticket": "T2", "title": "Test multiply(a, b)", "ready": false, "depends_on": ["T1"]' in block, block)
    ck("it is handed over to this run's crew and is in the list that crew works from",
       "handed over to crew: smoke-" in block and "in the list the crew works from: 0 of 2 tickets done" in block, block)
    ck("the running crew was left alone, and its orchestrator got the hand-over message as its next turn",
       "the running crew was left alone (conversation, server, controller): yes" in block
       and "hand-over message handed to the orchestrator as its next turn: yes" in block, block)
    ck("`tares factory session <project>` took the project back from the crew and opened bound to it",
       "took the project back and opened bound to it: yes" in block, block)
    ck("the crew was stopped and the scratch folder removed", "crew down:" in out and not work.exists(), out[-600:])
    left = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout
    ck("nothing of the run is left running", str(work) not in left, [x for x in left.splitlines() if str(work) in x][:3])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
