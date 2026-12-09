"""What the Builder smoke run on Copilot (scripts/copilot_builder_smoke.py, TR-1887) takes as a pass.

The live run is by hand; what it decides from what it read is tested here, with no Copilot, Tares or
GitHub: the check claims of the ticket (claim_verdict) and the pull requests of the run (pr_verdict).

  a. the claims: only a claim for exactly the ticket's command, that says `3 passed` and that Tares matched
     to a recorded run, proves the test ran; a matched claim for another command, a claim that differs, one
     that says something else passed, and a claim for a command nobody ran that is found, do not;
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
URL = "https://github.com/glassflow/tares-codex-smoke/pull/"


def pr(n=7, state="OPEN", files=(f"{FOLDER}/words.py", f"{FOLDER}/test_words.py")):
    return {"number": n, "url": URL + str(n), "state": state, "files": [{"path": f} for f in files]}


print("a. the claims")
v = smoke.claim_verdict([GOOD, BOGUS], TEST, NEVER)
ck("the ticket's own command, matched, 3 passed, and the bogus claim not found: both hold",
   v == {"accepted": True, "rejected": True, "why": []}, v)
v = smoke.claim_verdict([{"command": "  python3   smoke_4242/test_words.py ", "result": "3 passed, exit 0",
                          "match": "matched"}, BOGUS], TEST, NEVER)
ck("  spaces around and inside the command are not a different command", v["accepted"], v)
v = smoke.claim_verdict([{"command": "python3 -c 'print(\"3 passed\")'", "result": "3 passed", "match": "matched"},
                         BOGUS], TEST, NEVER)
ck("a matched claim for an unrelated command proves nothing: no claim for the ticket's command",
   not v["accepted"] and v["rejected"] and "no claim for" in v["why"][0], v)
v = smoke.claim_verdict([{"command": f"python3 {FOLDER}/test_words.py && echo ok", "result": "3 passed",
                          "match": "matched"}, BOGUS], TEST, NEVER)
ck("  nor one for a longer command that contains it", not v["accepted"], v)
v = smoke.claim_verdict([{"command": "python3 smoke_9999/test_words.py", "result": "3 passed", "match": "matched"},
                         BOGUS], TEST, NEVER)
ck("  nor one for another run's folder", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "match": "differs"}, BOGUS], TEST, NEVER)
ck("the ticket's command whose recording differs from the claim is no proof", not v["accepted"]
   and "not a matched run that printed 3 passed" in v["why"][0], v)
v = smoke.claim_verdict([{**GOOD, "match": "not_found"}, BOGUS], TEST, NEVER)
ck("  nor one that is not in the recording", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "result": "2 passed"}, BOGUS], TEST, NEVER)
ck("  nor a matched claim that says something other than 3 passed", not v["accepted"], v)
v = smoke.claim_verdict([{**GOOD, "result": "13 passed"}, BOGUS], TEST, NEVER)
ck("  13 passed is not 3 passed", not v["accepted"], v)
v = smoke.claim_verdict([GOOD, {**BOGUS, "match": "matched"}], TEST, NEVER)
ck("a claim for a command nobody ran that comes back found fails the run", v["accepted"] and not v["rejected"]
   and "nobody ran is matched" in v["why"][0], v)
v = smoke.claim_verdict([GOOD], TEST, NEVER)
ck("  as does one that is not on the ticket", not v["rejected"], v)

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
claims = smoke.claim_verdict([{"command": "git status", "result": "clean", "match": "matched"}, GOOD, BOGUS], TEST, NEVER)
prs = smoke.pr_verdict([pr()], FOLDER)
ck("the claim for the ticket's command among others, the bogus one not found, and one open pull request in the "
   "folder: the run passes", claims["accepted"] and claims["rejected"] and prs["ok"], (claims, prs))

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
