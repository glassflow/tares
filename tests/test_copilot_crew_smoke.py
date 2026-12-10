"""What scripts/copilot_crew_smoke.py (TR-1889) makes of a run: its readers, with no crew and no Copilot.

 a. loop_verdict: a review loop holds only with changes asked on one head and a later pass of another head, the
    one the pull request has now;
 b. review_models: each `record_review` call of a reviewer's record, with its head, its verdict and the model its
    session answered with when it made the call;
 c. looks: each second look the reviewer ran, from its record: the session and model the answer's first line
    names, and whether that session is not the reviewer's own.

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
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
