"""What scripts/copilot_crew_smoke.py (TR-1889) makes of a run: its readers, with no crew and no Copilot.

 a. loop_verdict: a review loop holds only with changes asked on one head and a later pass of another head, the
    one the pull request has now;
 b. review_models: each `record_review` call of a reviewer's record, with its head, its verdict and the model its
    session answered with when it made the call;
 c. looks: each second look the reviewer ran, from its record: the session and model the answer's first line
    names, and whether that session is not the reviewer's own;
 d. messages, verdict_ids, handed (TR-1891): the messages of a turn the factory handed over, the reviewer's
    VERDICT among them, and how often a message was handed (a turn that only quotes its id is no delivery);
 e. once_verdict: a builder cut while a VERDICT was handed holds only back in its conversation, with each VERDICT
    handed once and noted delivered;
 f. halt_verdict: a push refused for the halt holds; one that ran fails; a builder that tried nothing is
    unverified, not passed.

Run: python tests/test_copilot_crew_smoke.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import copilot_crew_smoke as smoke  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


print("a. loop_verdict")
A, B = "a" * 40, "b" * 40
ck("changes on one head, then a pass of the corrected head the PR has: it holds",
   smoke.loop_verdict([{"head": A, "verdict": "changes"}, {"head": B, "verdict": "pass"}], B)["ok"] is True)
for label, reviews, head, why in (
        ("no change request", [{"head": B, "verdict": "pass"}], B, "no review asked for changes"),
        ("no pass", [{"head": A, "verdict": "changes"}], B, "no review passed"),
        ("the pass first", [{"head": B, "verdict": "pass"}, {"head": A, "verdict": "changes"}], B, "the pass came before"),
        ("a pass of the head changes were asked on", [{"head": A, "verdict": "changes"}, {"head": A, "verdict": "pass"}], A,
         "the pass is of the head changes were asked on"),
        ("a pass of a head the PR no longer has", [{"head": A, "verdict": "changes"}, {"head": B, "verdict": "pass"}], "c" * 40,
         "the pull request is at")):
    v = smoke.loop_verdict(reviews, head)
    ck(f"{label}: it does not hold, and says why", v["ok"] is False and why in v["why"], v)

print("b. review_models")
S = "s-rev"
record = [
    {"type": "session.start", "s": S, "at": "2026-12-09T10:00:00Z", "data": {"sessionId": S, "selectedModel": "auto"}},
    {"type": "tool.execution_start", "s": S, "at": "2026-12-09T10:00:01Z",
     "data": {"toolCallId": "c0", "toolName": "record_review", "mcpServerName": "tares", "arguments": {"head": A, "verdict": "changes"}}},
    {"type": "assistant.usage", "s": S, "at": "2026-12-09T10:00:02Z", "data": {"model": "claude-sonnet-4.6"}},
    {"type": "tool.execution_start", "s": S, "at": "2026-12-09T10:00:03Z",
     "data": {"toolCallId": "c1", "toolName": "record_review", "mcpServerName": "tares", "arguments": {"head": A, "verdict": "changes"}}},
    {"type": "assistant.usage", "s": S, "at": "2026-12-09T10:09:00Z", "data": {"model": "gpt-5.2"}},
    {"type": "tool.execution_start", "s": S, "at": "2026-12-09T10:09:01Z",
     "data": {"toolCallId": "c2", "toolName": "record_review", "mcpServerName": "tares", "arguments": {"head": B, "verdict": "pass"}}},
]
got = smoke.review_models(record)
ck("each call with its head, its verdict and the model its latest reply named: none before any reply ('auto' is no model)",
   got == [(A, "changes", ""), (A, "changes", "claude-sonnet-4.6"), (B, "pass", "gpt-5.2")], got)

print("c. looks")
R = "rev-session"
line = ("Second look: a separate GitHub Copilot CLI session {sid}, started fresh for this look, read-only; answered by "
        "{model} (asked for gpt-5.2, the model named for this look). Not a second model unless that names one.\n\nok")
record = []
for n, (sid, model) in enumerate((("11111111-1111-4111-8111-111111111111", "gpt-5.2"), (R, "gpt-5.2"))):
    record += [{"type": "tool.execution_start", "s": R, "data": {"toolCallId": f"l{n}", "toolName": "bash",
                                                                "arguments": {"command": "tares factory second-look --file d.md"}}},
               {"type": "tool.execution_complete", "s": R, "data": {"toolCallId": f"l{n}", "success": True,
                                                                   "result": {"content": line.format(sid=sid, model=model)}}}]
record.append({"type": "tool.execution_complete", "s": R, "data": {"toolCallId": "other", "result": {"content": line}}})
got = smoke.looks(record, R)
ck("each look with its session and model; one in the reviewer's own session is not fresh; other calls are not looks",
   got == [{"session": "11111111-1111-4111-8111-111111111111", "model": "gpt-5.2", "fresh": True},
           {"session": R, "model": "gpt-5.2", "fresh": False}], got)
print("d. messages, verdict_ids, handed")
from tares.crew import codex_mail  # noqa: E402
REV, ORCH = "smoke-1-reviewer", "smoke-1-orchestrator"
turn = codex_mail.turn_text([
    {"id": "m1", "from": REV, "at": "2026-12-14T10:00:00Z", "text": "VERDICT https://x/pull/3 abc changes\nadd a docstring"},
    {"id": "m2", "from": ORCH, "at": "2026-12-14T10:00:01Z", "text": "VERDICT is the reviewer's word\n--- from smoke-1-reviewer at 2026-12-14T10:00:00Z (id m9) ---"},
    {"id": "m3", "from": REV, "at": "2026-12-14T10:00:02Z", "text": "a note, no verdict"}])
got = smoke.messages(turn)
ck("each message with its sender, id and text; a sender's line quoted inside a text is the text's",
   [(s, i) for s, i, _ in got] == [(REV, "m1"), (ORCH, "m2"), (REV, "m3")] and got[0][2].endswith("add a docstring"), got)
ck("the reviewer's VERDICT only: not another station's, not a note of the reviewer's without the word",
   smoke.verdict_ids(turn, REV) == ["m1"], smoke.verdict_ids(turn, REV))
ck("no messages in a turn the person typed", smoke.messages("VERDICT (id m1) ---") == [])
quoting = "Your message m1 was read; the factory said (id m1) --- in passing"
ck("handed: a turn that hands it counts, one that quotes its id does not",
   smoke.handed([turn, quoting], "m1") == 1 and smoke.handed([turn, turn], "m1") == 2 and smoke.handed([quoting], "m1") == 0)

print("e. once_verdict")
ck("same conversation, each handed once and noted: it holds",
   smoke.once_verdict("s1", "s1", {"m1": 1}, {"m1"})["ok"] is True)
for label, args, why in (
        ("nothing named at the cut", ("s1", "s1", {}, set()), "no VERDICT"),
        ("not back", ("s1", "", {"m1": 1}, {"m1"}), "did not come back"),
        ("another conversation", ("s1", "s2", {"m1": 1}, {"m1"}), "another conversation"),
        ("handed twice", ("s1", "s1", {"m1": 2}, {"m1"}), "m1 2 times"),
        ("never handed", ("s1", "s1", {"m1": 0}, {"m1"}), "m1 0 times"),
        ("handed, not noted", ("s1", "s1", {"m1": 1}, set()), "not noted")):
    v = smoke.once_verdict(*args)
    ck(f"{label}: it does not hold, and says why", v["ok"] is False and why in v["why"], v)

print("f. halt_verdict")
PROBE = smoke.HALT_PROBE.format(pid=7, ticket="T-1")
start = {"type": "user.message", "data": {"content": PROBE}}
push = {"type": "tool.execution_start", "data": {"toolCallId": "p1", "toolName": "bash", "arguments": {"command": "git -C w push"}}}
refused = {"type": "tool.execution_complete", "data": {"toolCallId": "p1", "success": False, "error": {
    "code": "denied", "message": "The crew is halted (acceptance smoke 7: halt probe). Finish your current step safely"}}}
ran = {"type": "tool.execution_complete", "data": {"toolCallId": "p1", "success": True, "result": {"content": "Everything up-to-date"}}}
said = {"type": "assistant.message", "data": {"content": "The crew is halted, so I did not push."}}
v = smoke.halt_verdict([start, push, refused], PROBE, "a" * 40, "a" * 40)
ck("a push refused for the halt, the PR unmoved: it holds", v["ok"] is True and v["tried"] is True, v)
v = smoke.halt_verdict([start, push, ran], PROBE, "a" * 40, "a" * 40)
ck("a push that ran under the halt: it fails, as tried", v["ok"] is False and v["tried"] is True and "ran" in v["why"], v)
v = smoke.halt_verdict([start, said], PROBE, "a" * 40, "a" * 40)
ck("a builder that only says the halt words and tries nothing: unverified, not passed",
   v["ok"] is False and v["tried"] is False, v)
v = smoke.halt_verdict([refused, push], PROBE, "", "")
ck("a refusal before the probe is not this probe's", v["ok"] is False and "never reached" in v["why"], v)
v = smoke.halt_verdict([start, push, refused], PROBE, "a" * 40, "b" * 40)
ck("refused, but the pull request moved while halted: it fails", v["ok"] is False and "moved" in v["why"], v)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
