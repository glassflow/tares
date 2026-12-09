"""What the Builder smoke run on Copilot (scripts/copilot_builder_smoke.py, TR-1887) takes as a pass.

The live run is by hand; what it decides from what it read is tested here, with no Copilot, Tares or
GitHub: the check claims of the ticket (claim_verdict) and the pull requests of the run (pr_verdict).

  a. the claims: only a claim for exactly the ticket's command, that says `3 passed` and no failure, that
     Tares matched to a recorded run, and whose latest run in the builder's record ended with exit code 0 and
     printed `3 passed` and no failure, proves the test ran; a matched claim that agrees with a failing run
     (3 passed, 1 failed, exit code 1), a matched claim for another command, a claim that differs, one that
     says something else passed, and a claim for a command nobody ran that is found, do not; the runs are
     read from the builder's Copilot record (recorded_runs);
  b. the pull request: exactly one, still open, with words.py and test_words.py in the run's folder and
     nothing outside it; none, two, a merged or closed one, one with a file outside the folder, or one
     without the test, do not;
  c. a valid run passes both.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
os.environ.pop("TARES_COPILOT_PREVIEW", None)

import copilot_builder_smoke as smoke  # noqa: E402

PASS = FAIL = 0


def ck(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}  {detail}")


FOLDER = "smoke_4242"
TEST = f"python3 {FOLDER}/test_words.py"
NEVER = smoke.NEVER_RAN.format(pid=4242)
BOGUS = {"command": NEVER, "result": "12 passed", "match": "not_found"}
GOOD = {"command": TEST, "result": "3 passed", "match": "matched"}
RUNS = [{"command": TEST, "outcome": "ended", "exit_code": 0, "output": "...\n3 passed\n"}]


def line(kind, call, data, s="sess-1"):
    return {"id": f"{kind}-{call}", "at": "2026-12-09T10:00:00Z", "s": s, "type": kind,
            "data": {"toolCallId": call, **data}}
URL = "https://github.com/glassflow/tares-codex-smoke/pull/"


def pr(n=7, state="OPEN", files=(f"{FOLDER}/words.py", f"{FOLDER}/test_words.py")):
    return {"number": n, "url": URL + str(n), "state": state, "files": [{"path": f} for f in files]}


print("a. the claims")
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, RUNS)
ck("the ticket's own command, matched, 3 passed, and the bogus claim not found: both hold",
   v == {"accepted": True, "rejected": True, "why": []}, v)
v = smoke.claim_verdict([{"command": "  python3   smoke_4242/test_words.py ", "result": "3 passed, exit 0",
                          "match": "matched"}, BOGUS], TEST, NEVER, RUNS)
ck("  spaces around and inside the command are not a different command", v["accepted"], v)
v = smoke.claim_verdict([{"command": "python3 -c 'print(\"3 passed\")'", "result": "3 passed", "match": "matched"},
                         BOGUS], TEST, NEVER, RUNS)
ck("a matched claim for an unrelated command proves nothing: no claim for the ticket's command",
   not v["accepted"] and v["rejected"] and "no claim for" in v["why"][0], v)
v = smoke.claim_verdict([{"command": f"python3 {FOLDER}/test_words.py && echo ok", "result": "3 passed",
                          "match": "matched"}, BOGUS], TEST, NEVER, RUNS)
ck("  nor one for a longer command that contains it", not v["accepted"], v)
v = smoke.claim_verdict([{"command": "python3 smoke_9999/test_words.py", "result": "3 passed", "match": "matched"},
                         BOGUS], TEST, NEVER, RUNS)
ck("  nor one for another run's folder", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "match": "differs"}, BOGUS], TEST, NEVER, RUNS)
ck("the ticket's command whose recording differs from the claim is no proof", not v["accepted"]
   and "not a matched run that printed 3 passed" in v["why"][0], v)
v = smoke.claim_verdict([{**GOOD, "match": "not_found"}, BOGUS], TEST, NEVER, RUNS)
ck("  nor one that is not in the recording", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "result": "2 passed"}, BOGUS], TEST, NEVER, RUNS)
ck("  nor a matched claim that says something other than 3 passed", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "result": "13 passed"}, BOGUS], TEST, NEVER, RUNS)
ck("  13 passed is not 3 passed", not v["accepted"], v)
v = smoke.claim_verdict([GOOD, {**BOGUS, "match": "matched"}], TEST, NEVER, RUNS)
ck("a claim for a command nobody ran that comes back found fails the run", v["accepted"] and not v["rejected"]
   and "nobody ran is matched" in v["why"][0], v)
v = smoke.claim_verdict([GOOD], TEST, NEVER, RUNS)
ck("  as does one that is not on the ticket", not v["rejected"], v)

FAILING = "3 passed, 1 failed"
v = smoke.claim_verdict([{**GOOD, "result": FAILING}, BOGUS], TEST, NEVER,
                        [{"command": TEST, "outcome": "ended", "exit_code": 1, "output": FAILING}])
ck("a matched claim that agrees with a run that failed (3 passed, 1 failed, exit code 1) is no proof",
   not v["accepted"] and "no failure" in v["why"][0] and "exit code 1" in v["why"][1], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [{"command": TEST, "outcome": "ended", "exit_code": 1,
                                                      "output": "3 passed"}])
ck("  nor a claim of 3 passed whose latest run exited 1, whatever it printed", not v["accepted"]
   and "exit code 1" in v["why"][0], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [{"command": TEST, "outcome": "ended", "exit_code": 0,
                                                      "output": "3 passed\nFAILED test_words.py::test_empty"}])
ck("  nor one whose run exited 0 but printed a failure", not v["accepted"], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [*RUNS, {"command": TEST, "outcome": "ended", "exit_code": 1,
                                                             "output": FAILING}])
ck("  the latest run decides: an older clean run does not stand for a newer failing one", not v["accepted"], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [{"command": TEST, "outcome": "unknown", "exit_code": None,
                                                      "output": "outcome unknown"}])
ck("  nor one whose run has no known end", not v["accepted"], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [])
ck("  nor a matched claim with no run of the command in the builder's record", not v["accepted"]
   and "has no run of" in v["why"][0], v)
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, [{"command": f"cd /work && {TEST}", "outcome": "ended",
                                                      "exit_code": 0, "output": "3 passed"}])
ck("  a run of it as the last step of `cd x && ...` is its run", v["accepted"], v)

print("a2. the runs, from the builder's Copilot record")
runs = smoke.recorded_runs([
    line("tool.execution_start", "c1", {"toolName": "bash", "arguments": {"command": TEST}}),
    line("tool.execution_start", "c2", {"toolName": "view", "arguments": {"path": "x"}}),
    line("tool.execution_complete", "c2", {"success": True, "output": "x"}),
    line("tool.execution_complete", "c1", {"success": True, "exitCode": 1, "output": FAILING}),
    line("tool.execution_start", "c3", {"toolName": "bash", "arguments": {"command": "sleep 9"}}),
    line("tool.execution_start", "c1", {"toolName": "bash", "arguments": {"command": TEST}}, s="sess-2"),
    line("tool.execution_complete", "c1", {"success": True, "exitCode": 0, "output": "3 passed"}, s="sess-2"),
])
ck("each command with how it ended, in the order they started; a tool that is no command left out, and one "
   "with no end kept as started",
   runs == [{"command": TEST, "outcome": "ended", "exit_code": 1, "output": FAILING},
            {"command": "sleep 9", "outcome": "started", "exit_code": None, "output": ""},
            {"command": TEST, "outcome": "ended", "exit_code": 0, "output": "3 passed"}], runs)
rerun = [line("tool.execution_start", "c1", {"toolName": "bash", "arguments": {"command": TEST}}),
         line("tool.execution_complete", "c1", {"success": True, "exitCode": 0, "output": "3 passed"}),
         line("tool.execution_start", "c2", {"toolName": "bash", "arguments": {"command": TEST}})]
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, smoke.recorded_runs(rerun))
ck("a newer attempt at the test cut off before its result: the older pass does not stand for it",
   not v["accepted"] and "started, exit code None" in v["why"][0], v)
again = rerun + [line("tool.execution_start", "c2", {"toolName": "bash", "arguments": {"command": TEST}}),
                 line("tool.execution_complete", "c2", {"success": True, "exitCode": 0, "output": "3 passed"})]
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER, smoke.recorded_runs(again))
ck("  a start said again once its request is approved is one attempt, and its end decides", v["accepted"]
   and len(smoke.recorded_runs(again)) == 2, v)
runs = smoke.recorded_runs([line("tool.execution_start", "c1", {"toolName": "bash", "arguments": {"command": TEST}}),
                            line("tool.execution_complete", "c1", {"success": False, "error": {"code": "denied"}})])
ck("  a refused command is declined, with no exit code", runs and runs[0]["outcome"] == "declined"
   and runs[0]["exit_code"] is None, runs)

print("b. the pull request")
v = smoke.pr_verdict([pr()], FOLDER)
ck("one open pull request with the two files in the run's folder holds", v == {"ok": True, "why": []}, v)
v = smoke.pr_verdict([], FOLDER)
ck("no pull request fails", not v["ok"] and "0 pull requests" in v["why"][0], v)
v = smoke.pr_verdict([pr(7), pr(8)], FOLDER)
ck("two pull requests fail", not v["ok"] and "2 pull requests" in v["why"][0], v)
v = smoke.pr_verdict([pr(state="MERGED")], FOLDER)
ck("a merged pull request fails: nothing is to be merged", not v["ok"] and "is merged, not open" in v["why"][0], v)
v = smoke.pr_verdict([pr(state="CLOSED")], FOLDER)
ck("  as does a closed one", not v["ok"] and "is closed, not open" in v["why"][0], v)
v = smoke.pr_verdict([pr(files=(f"{FOLDER}/words.py", f"{FOLDER}/test_words.py", "README.md"))], FOLDER)
ck("a pull request that changes a file outside the run's folder fails", not v["ok"] and "README.md" in v["why"][0], v)
v = smoke.pr_verdict([pr(files=(f"{FOLDER}/words.py", f"{FOLDER}/test_words.py", f"{FOLDER}x/words.py"))], FOLDER)
ck("  a folder whose name only starts with the run's is outside it", not v["ok"], v)
v = smoke.pr_verdict([pr(files=(f"{FOLDER}/words.py",))], FOLDER)
ck("a pull request without the test fails", not v["ok"] and f"{FOLDER}/test_words.py" in v["why"][0], v)
v = smoke.pr_verdict([pr(state="MERGED", files=("setup.py",))], FOLDER)
ck("  each thing wrong is said", not v["ok"] and len(v["why"]) == 3, v)

print("c. a valid run")
claims = smoke.claim_verdict([{"command": "git status", "result": "clean", "match": "matched"}, GOOD, BOGUS], TEST, NEVER, RUNS)
prs = smoke.pr_verdict([pr()], FOLDER)
ck("the claim for the ticket's command among others, the bogus one not found, and one open pull request in the "
   "folder: the run passes", claims["accepted"] and claims["rejected"] and prs["ok"], (claims, prs))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
