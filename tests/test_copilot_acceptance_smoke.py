"""What scripts/copilot_acceptance_smoke.py (TR-1890) makes of a run: its readers and its relay, with no crew,
no Copilot and no GitHub.

 a. rollup_state: a head's CI from `gh pr view --json statusCheckRollup`, check runs and statuses alike;
 b. ci_verdict: CI holds only when an earlier head failed and the final head is green;
 c. refusal_verdict: a refused read holds only when the gate is closed and a reason names the permission;
 d. merge_verdict: merged at the head the reviewer passed, a pass recorded for it, and the merge ledger saying the
    merge queue made that merge at that level on a pass of that head; at L3-review after a Desk question, at
    L4-ship with none; feedback_verdict: a comment or request for changes GitHub did not accept is unverified;
    receipt_verdict: one GitHub accepted is unverified too unless a GitHub answer to Tares carried it or the
    builder was handed it; probe_mark: what shows it is this run's probe, not generic words;
 e. told_builder: the builder's turns that carry given words;
 f. the relay passes calls on to its upstream (a FakeGitHub here) and refuses, as GitHub does, the CI reads
    (403) or the pull request read (404) when told to, and keeps the answers that carry a marked text; the fake
    merges on a PUT.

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
L3 = {"pr": 7, "outside": False, "reviewed_sha": B, "level": "L3-review", "merged_at": "2026-12-09T10:00:00+00:00"}
L4 = {**L3, "level": "L4-ship"}
ck("L3-review: merged at the passed head after a Desk question, the queue's merge in the ledger",
   smoke.merge_verdict(merged, B, True, "L3-review", L3)["ok"])
ck("L4-ship: merged at the passed head, nobody asked, the queue's merge in the ledger",
   smoke.merge_verdict(merged, B, False, "L4-ship", L4)["ok"])
ck("  a ledger that keeps a short sha of the head is the same head",
   smoke.merge_verdict(merged, B, False, "L4-ship", {**L4, "reviewed_sha": B[:12]})["ok"])
for label, view, head, asked, mode, record, why in (
        ("not merged", {**merged, "state": "OPEN"}, B, True, "L3-review", L3, "open, not merged"),
        ("no review pass recorded", merged, "", False, "L4-ship", L4, "no review pass recorded"),
        ("another head", merged, A, True, "L3-review", L3, "the reviewer passed"),
        ("no record in the merge ledger", merged, B, False, "L4-ship", None, "no record of this merge"),
        ("merged outside Tares", merged, B, False, "L4-ship", {**L4, "outside": True}, "outside Tares"),
        ("the ledger does not say who", merged, B, False, "L4-ship", {**L4, "outside": None}, "does not say who"),
        ("the queue merged on a pass of another head", merged, B, False, "L4-ship", {**L4, "reviewed_sha": A},
         "on a pass of"),
        ("the queue merged at another level", merged, B, False, "L4-ship", L3, "at L3-review, not L4-ship"),
        ("L3 with no question", merged, B, False, "L3-review", L3, "no question"),
        ("L4 that asked", merged, B, True, "L4-ship", L4, "asked the person")):
    v = smoke.merge_verdict(view, head, asked, mode, record)
    ck(f"{label}: no", not v["ok"] and why in v["why"], v)

print("d2. feedback_verdict")
ck("feedback GitHub accepted holds", smoke.feedback_verdict(0, "", "plain comment")["ok"])
v = smoke.feedback_verdict(1, "HTTP 500: Internal Server Error", "formal request for changes")
ck("feedback GitHub refused (HTTP 500) is unverified, with GitHub's words", not v["ok"]
   and v["why"].startswith("UNVERIFIED") and "HTTP 500" in v["why"], v)
v = smoke.feedback_verdict(1, "", "plain comment")
ck("  one gh said nothing of is unverified too", not v["ok"] and "gh exited 1" in v["why"], v)

print("d3. receipt_verdict")
took = smoke.feedback_verdict(0, "", "plain comment")
v = smoke.receipt_verdict(took, ["GET /repos/o/r/issues/8/comments"], [], "plain comment")
ck("accepted, and a GitHub answer to Tares carried it: received", v["ok"] and "/issues/8/comments" in v["why"], v)
v = smoke.receipt_verdict(took, [], ["Acceptance probe p: a plain pull request comment ..."], "plain comment")
ck("accepted, and the builder was handed it: received", v["ok"] and "handed it" in v["why"], v)
v = smoke.receipt_verdict(took, [], [], "plain comment")
ck("accepted, and nothing shows Tares received it: unverified, the revision flow not concluded on", not v["ok"]
   and v["why"].startswith("UNVERIFIED") and "received" in v["why"] and "not known" in v["why"], v)
refused = smoke.feedback_verdict(1, "HTTP 422", "formal request for changes")
ck("not accepted: GitHub's refusal stands, whatever was carried",
   smoke.receipt_verdict(refused, ["GET x"], ["y"], "formal request for changes") == refused)

print("d4. probe_mark")
m = smoke.probe_mark("p1.2", "comment")
ck("each probe's mark is in its own text, with the run id, and not in the other's",
   m in smoke.COMMENT.format(pid="p1.2") and "p1.2" in m
   and smoke.probe_mark("p1.2", "changes") in smoke.CHANGES.format(pid="p1.2")
   and m not in smoke.CHANGES.format(pid="p1.2"), m)
generic = ["Address the plain pull request comment and the formal request for changes on your PR."]
ck("a builder turn of generic words holds neither mark; one that quotes this run's probe holds it",
   not smoke.told_builder(generic, smoke.probe_mark("p1", "comment"))
   and not smoke.told_builder(generic, smoke.probe_mark("p1", "changes"))
   and not smoke.told_builder([smoke.COMMENT.format(pid="p0")], smoke.probe_mark("p1", "comment"))
   and smoke.told_builder([smoke.COMMENT.format(pid="p1")], smoke.probe_mark("p1", "comment")))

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
    fake.add(9, B, "factory/b", "Acceptance probe p1: a plain pull request comment")
    relay.marks = {"Acceptance probe p1: a plain pull request comment": "comment",
                   "Acceptance probe p1: a formal request for changes": "changes"}
    get("/repos/o/r/pulls/7")
    get("/repos/o/r/pulls/9")
    ck("an answer that carries a marked text is kept, by its name; one that does not is not",
       relay.carried == [("comment", "GET /repos/o/r/pulls/9")], relay.carried)
finally:
    relay.stop()
    fake.stop()

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
