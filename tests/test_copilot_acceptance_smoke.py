"""What scripts/copilot_acceptance_smoke.py (TR-1890) makes of a run: its readers and its relay, with no crew,
no Copilot and no GitHub.

 a. rollup_state: a head's CI from `gh pr view --json statusCheckRollup`, check runs and statuses alike;
 b. ci_verdict: CI holds only when an earlier head failed and the final head is green;
 c. refusal_verdict: a refused read holds only when the gate is closed and a reason names the permission;
 d. merge_verdict: merged at the head the reviewer passed; at L3-review after a Desk question, at L4-ship with none;
 e. told_builder: the builder's turns that carry given words;
 f. the relay passes calls on to its upstream (a FakeGitHub here) and refuses, as GitHub does, the CI reads
    (403) or the pull request read (404) when told to; the fake merges on a PUT.

Run: python tests/test_copilot_acceptance_smoke.py
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import copilot_acceptance_smoke as smoke  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


A, B = "a" * 40, "b" * 40

print("a. rollup_state")
run = lambda c, s="COMPLETED": {"__typename": "CheckRun", "name": "tests", "status": s, "conclusion": c}  # noqa: E731
ck("nothing: none", smoke.rollup_state([]) == "none" and smoke.rollup_state(None) == "none")
ck("a green run: success", smoke.rollup_state([run("SUCCESS"), run("SKIPPED")]) == "success")
ck("a failed run beats one still going", smoke.rollup_state([run("FAILURE"), run("", "IN_PROGRESS")]) == "failure")
ck("one still going: pending", smoke.rollup_state([run("SUCCESS"), run("", "QUEUED")]) == "pending")
ck("a cancelled or timed out run fails", all(smoke.rollup_state([run(c)]) == "failure" for c in ("CANCELLED", "TIMED_OUT")))
ck("statuses count too: an error fails, a pending one waits",
   smoke.rollup_state([{"__typename": "StatusContext", "context": "x", "state": "ERROR"}]) == "failure"
   and smoke.rollup_state([{"__typename": "StatusContext", "context": "x", "state": "PENDING"}]) == "pending")

print("b. ci_verdict")
ck("failed on the first head, green on the final one: it holds", smoke.ci_verdict([(A, "failure"), (B, "success")], B)["ok"])
for label, seen, head, why in (
        ("never read", [], B, "never read"),
        ("no head failed", [(B, "success")], B, "no earlier head failed"),
        ("only the final head failed, then passed on a rerun", [(B, "failure"), (B, "success")], B, "no earlier head failed"),
        ("the final head is not green", [(A, "failure"), (B, "failure")], B, "not green")):
    v = smoke.ci_verdict(seen, head)
    ck(f"{label}: no ({why})", not v["ok"] and why in v["why"], v)

print("c. refusal_verdict")
closed = {"ready": False, "reasons": ["CI could not be read on aaaaaaa: GitHub refused a CI read: the credential lacks "
                                      "Checks: read on o/r, so its checks are not known"]}
ck("closed, and a reason names Checks: read: it holds", smoke.refusal_verdict(closed, smoke.PERMS["ci"])["ok"])
ck("open while refused: no", not smoke.refusal_verdict({"ready": True, "reasons": []}, smoke.PERMS["ci"])["ok"])
ck("closed with no permission named (the old 'CI is not finished'): no",
   not smoke.refusal_verdict({"ready": False, "reasons": ["CI is not finished on aaaaaaa"]}, smoke.PERMS["ci"])["ok"])
ck("the pull request's permission is asked for apart",
   not smoke.refusal_verdict(closed, smoke.PERMS["pr"])["ok"]
   and smoke.refusal_verdict({"ready": False, "reasons": ["GitHub could not be read for o/r#1: GitHub answered 404: the "
                                                          "credential lacks Pull requests: read on o/r"]}, smoke.PERMS["pr"])["ok"])

print("d. merge_verdict")
merged = {"state": "MERGED", "headRefOid": B, "mergeCommit": {"oid": "c" * 40}}
ck("L3-review: merged at the passed head after a Desk question", smoke.merge_verdict(merged, B, True, "L3-review")["ok"])
ck("L4-ship: merged at the passed head, nobody asked", smoke.merge_verdict(merged, B, False, "L4-ship")["ok"])
for label, view, head, asked, mode, why in (
        ("not merged", {**merged, "state": "OPEN"}, B, True, "L3-review", "open, not merged"),
        ("another head", merged, A, True, "L3-review", "the reviewer passed"),
        ("L3 with no question", merged, B, False, "L3-review", "no question"),
        ("L4 that asked", merged, B, True, "L4-ship", "asked the person")):
    v = smoke.merge_verdict(view, head, asked, mode)
    ck(f"{label}: no", not v["ok"] and why in v["why"], v)

print("e2. queue_names_refusal")
ck("a blocked row's status names it", smoke.queue_names_refusal(
    {"status": {"lead": "GitHub refused a read:", "text": "GitHub refused a read: the credential lacks Checks: read on o/r."}},
    smoke.PERMS["ci"]))
ck("a waiting row's note names it", smoke.queue_names_refusal(
    {"status": {"lead": "Waiting for your yes.", "note": "GitHub refused a read: the credential lacks Commit statuses: read."}},
    smoke.PERMS["ci"]))
ck("a row that only waits: no", not smoke.queue_names_refusal({"status": {"text": "Waiting for your yes."}}, smoke.PERMS["ci"])
   and not smoke.queue_names_refusal({}, smoke.PERMS["ci"]))

print("e. told_builder")
ck("the turns that hold the words, cut to 200 characters",
   smoke.told_builder(["nothing", "CI failed on   abc " + "x" * 300], "CI failed") == [("CI failed on abc " + "x" * 300)[:200]])
ck("no words: nothing", smoke.told_builder(["CI"], "") == [])

print("f. the relay and the fake GitHub")
fake = smoke.FakeGitHub("o/r")
fake.add(7, A, "factory/a", "A")
relay = smoke.Relay(fake.url)


def get(path, method="GET"):
    req = urllib.request.Request(relay.url + path, method=method, headers={"Authorization": "Bearer t"},
                                 data=b"{}" if method == "PUT" else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    ck("off: the pull request and its checks pass through",
       get("/repos/o/r/pulls/7")[1].get("head", {}).get("sha") == A
       and get(f"/repos/o/r/commits/{A}/check-runs")[1]["total_count"] == 1)
    relay.mode = "ci"
    ck("ci: statuses and check runs are refused with 403, the pull request still reads",
       get(f"/repos/o/r/commits/{A}/status")[0] == 403 and get(f"/repos/o/r/commits/{A}/check-runs")[0] == 403
       and get("/repos/o/r/pulls/7")[0] == 200)
    relay.mode = "pr"
    ck("pr: the pull request is 404, its files are not refused",
       get("/repos/o/r/pulls/7")[0] == 404 and get("/repos/o/r/pulls/7/files")[0] == 200)
    ck("what was refused is kept", len(relay.refused) == 3, relay.refused)
    relay.mode = "off"
    ck("a PUT merges on the fake; the pull request then reads merged",
       get("/repos/o/r/pulls/7/merge", "PUT")[1].get("merged") is True and fake.merged == [7]
       and get("/repos/o/r/pulls/7")[1]["merged"] is True)
    ck("the queue's compare of a branch with its base: not behind",
       get(f"/repos/o/r/compare/main...{A}")[1].get("behind_by") == 0)
    ck("a call the fake does not know is 404 and kept", get("/repos/o/r/rulesets")[0] == 404
       and "GET /repos/o/r/rulesets" in fake.unknown)
finally:
    relay.stop()
    fake.stop()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
