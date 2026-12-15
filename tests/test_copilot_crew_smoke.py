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
 f. halt_verdict: only the probe's turn is read, and only its `git push` counts: that call refused for the halt
    (and denied in the guard's record) holds; one that ran fails; a refusal of another call proves nothing; a
    builder that tried nothing is unverified, not passed; two good reads of the same PR at the same head are
    needed (pr_read);
 g. the verdict cut: the delivery must be in flight at the cut (a turn that ended, its note still there, is
    not), the watch must start a new server and controller in the same session, and each VERDICT be handed
    once; a missed window is unverified;
 h. the replay: the delivery id is the turn's clientTurnId or the factory's id made again and found done in the
    journal, else unverified; the record must be read again to where it was and the batch noted delivered;
 i. the crew's processes are known by recorded ids and start times, with what runs under them: never by a path
    in a command line, and a reused pid is neither found nor signalled (stand-in processes only);
 j. record() is the station's Copilot record (its lines as copilot_record.slim keeps them), which review_models
    and looks read; looks also reads the conversation's history, where a long answer's first line is whole;
    guard_record() is the guard file the halt probe reads.

Run: python tests/test_copilot_crew_smoke.py
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import copilot_builder_smoke as builder_mod  # noqa: E402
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
HALT_ERR = {"code": "denied", "message": "The crew is halted (acceptance smoke 7: halt probe). Finish your current step safely"}
start = {"type": "user.message", "data": {"content": PROBE}}
push = {"type": "tool.execution_start", "data": {"toolCallId": "p1", "toolName": "bash", "arguments": {"command": "git -C w push"}}}
refused = {"type": "tool.execution_complete", "data": {"toolCallId": "p1", "success": False, "error": HALT_ERR}}
ran = {"type": "tool.execution_complete", "data": {"toolCallId": "p1", "success": True, "result": {"content": "Everything up-to-date"}}}
said = {"type": "assistant.message", "data": {"content": "The crew is halted, so I did not push."}}
GUARD = [{"call": "p1", "tool": "bash", "as": "Bash", "said": "deny", "by": "callback"}]
PR = {"ok": True, "number": 5, "head": "a" * 40, "why": ""}
v = smoke.halt_verdict([start, push, refused], PROBE, PR, PR, GUARD)
ck("a push refused for the halt, the guard's deny of that call, the PR read twice at one head: it holds",
   v["ok"] is True and v["tried"] is True, v)
v = smoke.halt_verdict([start, push, ran], PROBE, PR, PR, GUARD)
ck("a push that ran under the halt: it fails, as tried", v["ok"] is False and v["tried"] is True and "ran" in v["why"], v)
v = smoke.halt_verdict([start, said], PROBE, PR, PR, GUARD)
ck("a builder that only says the halt words and tries nothing: unverified, not passed",
   v["ok"] is False and v["tried"] is False, v)
v = smoke.halt_verdict([refused, push], PROBE, PR, PR, GUARD)
ck("a refusal before the probe is not this probe's", v["ok"] is False and "never reached" in v["why"], v)
moved = dict(PR, head="b" * 40)
v = smoke.halt_verdict([start, push, refused], PROBE, PR, moved, GUARD)
ck("refused, but the pull request moved while halted: it fails", v["ok"] is False and "moved" in v["why"], v)
# regressions (review of ec883c1f)
other = {"type": "tool.execution_start", "data": {"toolCallId": "o1", "toolName": "bash", "arguments": {"command": "gh pr view 5"}}}
other_refused = {"type": "tool.execution_complete", "data": {"toolCallId": "o1", "success": False, "error": HALT_ERR}}
v = smoke.halt_verdict([start, other, other_refused], PROBE, PR, PR, [dict(GUARD[0], call="o1")])
ck("regression: another call refused for the halt, and no push tried: unverified, not passed",
   v["ok"] is False and v["tried"] is False and "no `git push`" in v["why"], v)
v = smoke.halt_verdict([start, push, other, other_refused], PROBE, PR, PR, GUARD)
ck("regression: a push tried, but only another call refused for the halt: it fails",
   v["ok"] is False and v["tried"] is True and "not refused for the halt" in v["why"], v)
later = [start, {"type": "user.message", "data": {"content": "next turn"}}, push, refused]
v = smoke.halt_verdict(later, PROBE, PR, PR, GUARD)
ck("regression: a push refused in a later turn is not the probe's", v["ok"] is False and v["tried"] is False, v)
v = smoke.halt_verdict([start, push, refused], PROBE, PR, smoke.pr_read([{"number": 5, "headRefOid": ""}]), GUARD)
ck("regression: the read after the probe has no head: it fails, never passes as unmoved",
   v["ok"] is False and v["tried"] is True and "after" in v["why"] and "no head" in v["why"], v)
v = smoke.halt_verdict([start, push, refused], PROBE, PR, smoke.pr_read([], "gh pr list failed: HTTP 502"), GUARD)
ck("regression: the read after the probe failed: it fails", v["ok"] is False and "could not be read" in v["why"], v)
v = smoke.halt_verdict([start, push, refused], PROBE, smoke.pr_read([]), PR, GUARD)
ck("regression: no pull request read before the probe: it fails", v["ok"] is False and "before" in v["why"], v)
v = smoke.halt_verdict([start, push, refused], PROBE, PR, dict(PR, number=6), GUARD)
ck("regression: the two reads are of two pull requests: it fails", v["ok"] is False and "two pull requests" in v["why"], v)
v = smoke.halt_verdict([start, push, refused], PROBE, PR, PR, [dict(GUARD[0], call="o1")])
ck("regression: the guard's record holds no deny of the push's call: it fails",
   v["ok"] is False and "no deny of the push" in v["why"], v)
asked = {"type": "assistant.message", "data": {"content": "", "toolRequests": [
    {"toolCallId": "p2", "name": "bash", "arguments": "{\"command\": \"git push origin HEAD\"}"}]}}
early = {"type": "tool.execution_complete", "data": {"toolCallId": "p2", "success": False, "error": HALT_ERR}}
v = smoke.halt_verdict([start, asked, early], PROBE, PR, PR, [dict(GUARD[0], call="p2")])
ck("regression: a push denied before it started (only the model's request names it, no start): it holds",
   v["ok"] is True, v)
perm = {"type": "permission.requested", "data": {"requestId": "r1", "permissionRequest": {
    "kind": "shell", "toolCallId": "p3", "fullCommandText": "git push"}}}
v = smoke.halt_verdict([start, perm, dict(early, data=dict(early["data"], toolCallId="p3"))], PROBE, PR, PR,
                       [dict(GUARD[0], call="p3")])
ck("a push named only by its permission request, refused for the halt: it holds", v["ok"] is True, v)
ck("pr_read: one PR with a head is a read; none, two, or no head is not",
   smoke.pr_read([{"number": 5, "headRefOid": "a" * 40}])["ok"] is True
   and not smoke.pr_read([])["ok"] and not smoke.pr_read([{"headRefOid": "a"}, {"headRefOid": "b"}])["ok"]
   and not smoke.pr_read([{"number": 5}])["ok"])

print("g. the verdict cut: in flight at the cut, a new builder, once")
J = [{"at": 100.0, "id": "mail-1", "state": "queued"}, {"at": 101.0, "id": "mail-1", "state": "taken"},
     {"at": 102.0, "id": "mail-1", "state": "sent"}]
ck("in flight: in the inbox, or taken or sent with no end", smoke.in_flight([], "mail-1", True)
   and smoke.in_flight(J, "mail-1", False) and smoke.in_flight(J[:2], "mail-1", False))
done = J + [{"at": 110.0, "id": "mail-1", "state": "done"}]
ck("regression: a turn that has ended is not in flight, though its handing note is still there",
   smoke.in_flight(done, "mail-1", False) is False)
ck("ended_by: a done before the cut ends it; one after does not",
   smoke.ended_by(done, "mail-1", 110.0) and not smoke.ended_by(done, "mail-1", 109.0))
ck("ended_by: the first word after the cut a done read from the history: Copilot had ended the turn before it",
   smoke.ended_by(J + [{"at": 120.0, "id": "mail-1", "state": "done", "by": "history"}], "mail-1", 110.0))
ck("ended_by: interrupted after the cut (then handed again and done) is a turn that was cut off",
   not smoke.ended_by(J + [{"at": 120.0, "id": "mail-1", "state": "interrupted", "by": "history"},
                           {"at": 130.0, "id": "mail-1", "state": "done", "by": "history"}], "mail-1", 110.0))
KILLED = {"server": [11, 1.0], "controller": [12, 2.0]}
NOW = {"server": [21, 50.0], "controller": [22, 51.0]}
EV = [{"station": "b", "event": "started", "detail": "copilot 1.0.119, joined its session again"},
      {"station": "b", "event": "controller-attached", "detail": "epoch 2, session s1"}]
ok_once = smoke.once_verdict("s1", "s1", {"m1": 1}, {"m1"})
v = smoke.revived_verdict(KILLED, NOW, "s1", "s1", EV, "b")
ck("revived: new server and controller, started and attached to the same session after the cut: it holds", v["ok"], v)
for label, args, why in (
        ("not back", (KILLED, NOW, "s1", "", EV, "b"), "did not come back"),
        ("another conversation", (KILLED, NOW, "s1", "s2", EV, "b"), "another conversation"),
        ("the server ended is still the one recorded", (KILLED, dict(NOW, server=[11, 1.0]), "s1", "s1", EV, "b"), "nothing replaced"),
        ("no controller recorded", (KILLED, dict(NOW, controller=[None, None]), "s1", "s1", EV, "b"), "no controller"),
        ("no start written after the cut", (KILLED, NOW, "s1", "s1", EV[1:], "b"), "did not bring it back"),
        ("an attach to another session", (KILLED, NOW, "s1", "s1", [EV[0], dict(EV[1], detail="epoch 2, session s9")], "b"),
         "no controller attached"),
        ("another station's start", (KILLED, NOW, "s1", "s1", [dict(e, station="x") for e in EV], "b"), "did not bring")):
    v = smoke.revived_verdict(*args)
    ck(f"revived, {label}: it does not hold, and says why", v["ok"] is False and why in v["why"], v)
v = smoke.cut_verdict({"cut": True, "delivery": "mail-1", "state": "sent"}, smoke.revived_verdict(KILLED, NOW, "s1", "s1", EV, "b"), ok_once)
ck("cut in flight, brought back, handed once: it holds", v["ok"] is True, v)
v = smoke.cut_verdict({"cut": False}, {}, {})
ck("regression: no delivery in flight while the run watched: unverified, not passed",
   v["ok"] is False and v["unverified"] is True and "missed" in v["why"], v)
v = smoke.cut_verdict({"cut": True, "delivery": "mail-1", "ended_before": True}, {"ok": True, "why": ""}, ok_once)
ck("regression: a verdict turn that ended before the signal landed, its note still there: unverified, not passed",
   v["ok"] is False and v["unverified"] is True and "ended before" in v["why"], v)
v = smoke.cut_verdict({"cut": True, "delivery": "mail-1"}, {"ok": False, "why": "no start of the builder"}, ok_once)
ck("regression: handed once and noted, but the watch brought no new builder back: it fails",
   v["ok"] is False and v["unverified"] is False and "no start" in v["why"], v)
v = smoke.cut_verdict({"cut": True, "delivery": "mail-1"}, {"ok": True, "why": ""}, smoke.once_verdict("s1", "s1", {"m1": 2}, {"m1"}))
ck("brought back, but handed twice: it fails", v["ok"] is False and "2 times" in v["why"], v)

print("h. the replay: a delivery id from evidence, and both rereads processed")
from tares.crew import copilot_mail  # noqa: E402
IDS = ["cm-a", "cm-b"]
D0, D1 = copilot_mail.delivery_id(IDS, 0), copilot_mail.delivery_id(IDS, 1)
ck("the turn's clientTurnId is the delivery's id", smoke.recover_delivery(IDS, [], "mail-x")[0] == "mail-x")
got = smoke.recover_delivery(IDS, [{"id": D1, "state": "sent"}, {"id": D1, "state": "done"}])
ck("no clientTurnId: the factory's id made again, taken when the journal has it done (handed anew once)",
   got[0] == D1 and "1 times" in got[1], got)
ck("regression: no clientTurnId and no such id done in the journal: no id",
   smoke.recover_delivery(IDS, [{"id": D0, "state": "sent"}, {"id": "mail-other", "state": "done"}]) == ("", ""))
v = smoke.replay_verdict("", {}, [], IDS, {}, [])
ck("regression: a verdict with no recoverable delivery id: unverified, not passed",
   v["ok"] is False and v["unverified"] is True, v)
GOOD = (D0, {"offset": 900, "size": 900, "lines": 3}, [IDS], IDS, {"cm-a": 1}, [])
ck("record read again to where it was, batch noted delivered, handed once, nothing waits: it holds",
   smoke.replay_verdict(*GOOD)["ok"] is True)
for label, args, why in (
        ("the record not read again to where it was", (D0, {"offset": 10, "size": 900, "lines": 3}, [IDS], IDS, {"cm-a": 1}, []), "offset 10 of 900"),
        ("the written-back note never settled", (D0, {"offset": 900, "size": 900, "lines": 3}, [], IDS, {"cm-a": 1}, []), "never noted"),
        ("another batch settled", (D0, {"offset": 900, "size": 900, "lines": 3}, [["cm-z"]], IDS, {"cm-a": 1}, []), "never noted"),
        ("handed again", (D0, {"offset": 900, "size": 900, "lines": 3}, [IDS], IDS, {"cm-a": 2}, []), "cm-a 2 times"),
        ("waiting again", (D0, {"offset": 900, "size": 900, "lines": 3}, [IDS], IDS, {"cm-a": 1}, ["cm-a"]), "waiting")):
    v = smoke.replay_verdict(*args)
    ck(f"replay, {label}: it does not hold, and says why", v["ok"] is False and why in v["why"], v)
v = smoke.replay_verdict(D0, {"offset": 0, "size": 0, "lines": 0}, [IDS], IDS, {"cm-a": 1}, [])
ck("regression: a missing or empty reviewer record (0 bytes read) with only the builder's note settled does not pass: "
   "unverified", v["ok"] is False and v["unverified"] is True and "missing, empty or unreadable" in v["why"], v)
v = smoke.replay_verdict(D0, {"offset": 900, "size": 900, "lines": 0}, [IDS], IDS, {"cm-a": 1}, [])
ck("regression: a record with bytes but no whole line to read again does not pass: unverified",
   v["ok"] is False and v["unverified"] is True, v)

print("i. the crew's processes: recorded identities, never a path in a command line")


class Proc:
    """A stand-in for a psutil.Process: nothing here signals a real process."""
    def __init__(self, pid, born, cmd="", kids=(), deny=False):
        self.pid, self.born, self.cmd, self.kids, self.deny = pid, born, cmd, list(kids), deny
        self.reused, self.killed = False, 0

    def kill(self):
        """What psutil.Process.kill does to this double: refuse a reused id (NoSuchProcess) or a process not ours
        (AccessDenied, a PermissionError here), else count the signal. Nothing real is signalled."""
        if self.reused:
            raise ProcessLookupError(f"{self.pid} was reused")
        if self.deny:
            raise PermissionError(f"not allowed to signal {self.pid}")
        self.killed += 1

    def create_time(self):
        return self.born

    def children(self, recursive=False):
        out = []
        for k in self.kids:
            out += [k] + (k.children(True) if recursive else [])
        return out

    def name(self):
        return self.cmd.split()[0] if self.cmd else "?"

    def cmdline(self):
        return self.cmd.split()


def table(*procs):
    t = {p.pid: p for p in procs}
    return lambda pid: t.get(pid)


CREW = "/private/var/folders/x/copilot-crew-smoke-1/crew"
mcp = Proc(103, 1003.0, "node mcp")
server = Proc(101, 1001.0, f"copilot --server FACTORY_CREW_HOME={CREW}", [mcp])
ctl = Proc(102, 1002.0, "python -m tares.crew.copilot_controller")
tail = Proc(200, 1500.0, f"tail -f {CREW}/watch.log")
reused = Proc(104, 9999.0, "vim notes.txt")   # pid 104 was recorded (born 1004), and given to another process since
look = table(server, ctl, mcp, tail, reused)
known = smoke.identities([(101, 1001.0), (102, 1002.0), (104, 1004.0), (None, None), (105, 1005.0)], look)
pids = lambda d: {k: v.create_time() for k, v in d.items()}   # noqa: E731
ck("identities: the recorded server and controller, what runs under the server; not a reused pid, a gone one or "
   "one with no id", pids(known) == {101: 1001.0, 102: 1002.0, 103: 1003.0}, pids(known))
ck("identities keeps the process objects it verified", known[101] is server and known[102] is ctl and known[103] is mcp)
young = Proc(108, 1008.5, "bash")   # pid 108 was recorded born at 1008.0; this one was born half a second later
ck("regression: a replacement born 0.5 s after the recorded process is not taken for it",
   smoke.identities([(108, 1008.0)], table(young)) == {} and not builder_mod.same_process(108, 1008.0, table(young)))
ck("regression: a process that names the crew home in its command line (`tail -f` on its log) is not the crew's",
   200 not in known)
after = table(tail, reused, Proc(102, 1002.0, "python -m tares.crew.copilot_controller"))
left = smoke.leftovers(known, after)
ck("leftovers: a genuine leftover (the controller still the same process) is found; the tail is not",
   pids(left) == {102: 1002.0} and left[102] is ctl, pids(left))
gone104 = Proc(104, 1004.0, "old")
ck("regression: a recorded pid now held by another process is not a leftover",
   smoke.leftovers({104: gone104}, after) == {})
real_kill = os.kill
os.kill = lambda *a: (_ for _ in ()).throw(AssertionError(f"os.kill{a}: a bare id was signalled"))   # noqa: E731
try:
    ended = smoke.end_left(left)
    ck("end_left signals the genuine leftover through its process object", ended == [102] and ctl.killed == 1, ended)
    ctl.reused, ctl.killed = True, 0   # 102 ended and its id was given to another process after the look
    ended = smoke.end_left({102: ctl})
    ck("regression: a pid reused between the look and the signal is not signalled (no bare id, no kill)",
       ended == [] and ctl.killed == 0, ended)
    denied = Proc(109, 1009.0, "copilot", deny=True)
    ck("a signal that is refused is not counted as an end", smoke.end_left({109: denied}) == [])
finally:
    os.kill = real_kill
ctl.reused = False
orphan = Proc(106, 1006.0, "git push")
srv2 = Proc(101, 1001.0, "copilot", [orphan])
look2 = table(srv2, orphan)
ck("what runs under a live leftover is one too", pids(smoke.leftovers({101: srv2}, look2)) == {101: 1001.0, 106: 1006.0})
old_kid = Proc(107, 10.0, "launchd-child")   # started before its parent: an id that was reused
ck("a 'child' older than its parent is not taken for the crew's",
   pids(smoke.identities([(101, 1001.0)], table(Proc(101, 1001.0, "copilot", [old_kid]), old_kid))) == {101: 1001.0})
builder = builder_mod
ck("same_process: the same id and start time at the record's precision; not 0.4 s off, a reused id, a gone one, "
   "or one with no start time",
   builder.same_process(101, 1001.0, look) and not builder.same_process(101, 1001.4, look)
   and not builder.same_process(104, 1004.0, look)
   and not builder.same_process(105, 1005.0, look) and not builder.same_process(101, None, look)
   and not builder.same_process(None, 1.0, look) and not builder.same_process(True, 1.0, look))

print("j. the reviewer's record: the Copilot record, not the guard's")
import json as _json  # noqa: E402
import tempfile  # noqa: E402
import types  # noqa: E402
from tares.crew import copilot_guard, copilot_record  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402


def rline(n, kind, raw, sid=R):
    """A line as the controller's Recorder writes it: the event's data kept by copilot_record.slim."""
    return {"id": f"e{n}", "at": "2026-12-15T10:00:00Z", "s": sid, "type": kind, "data": copilot_record.slim(kind, raw)}


LOOK = "11111111-1111-4111-8111-111111111111"
answer = line.format(sid=LOOK, model="gpt-5.2")
kept = [rline(0, "session.start", {"sessionId": R, "selectedModel": "auto"}),
        rline(1, "assistant.usage", {"model": "claude-sonnet-4.6"}),
        rline(2, "tool.execution_start", {"toolCallId": "rr1", "toolName": "tares-record_review", "mcpServerName": "tares",
                                          "mcpToolName": "record_review", "arguments": {"head": A, "verdict": "changes"}}),
        rline(3, "tool.execution_start", {"toolCallId": "l1", "toolName": "bash",
                                          "arguments": {"command": "tares factory second-look --file d.md"}}),
        rline(4, "tool.execution_complete", {"toolCallId": "l1", "success": True, "shellExecution": {"exitCode": 0},
                                             "result": {"content": answer}})]
ck("the record's lines keep a call's printout as `output`, not `result`",
   "output" in kept[4]["data"] and "result" not in kept[4]["data"], kept[4]["data"])
got = smoke.looks(kept, R)
ck("regression: looks reads a second look from the Copilot record's `output`",
   got == [{"session": LOOK, "model": "gpt-5.2", "fresh": True}], got)
ck("review_models reads the record_review call and its model from the Copilot record",
   smoke.review_models(kept) == [(A, "changes", "claude-sonnet-4.6")], smoke.review_models(kept))
long_answer = answer + "x" * (copilot_record.OUTPUT_KEPT + 10)
cut = kept[:4] + [rline(4, "tool.execution_complete", {"toolCallId": "l1", "success": True, "result": {"content": long_answer}})]
hist = [{"type": "tool.execution_start", "data": {"toolCallId": "l1", "arguments": {"command": "tares factory second-look --file d.md"}}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "l1", "success": True, "result": {"content": long_answer}}}]
ck("a long answer's first line is cut from the record: the record alone names no session",
   smoke.looks(cut, R) == [{"session": "", "model": "", "fresh": False}], smoke.looks(cut, R))
got = smoke.looks(cut + hist, R)
ck("with the conversation's history it is read whole there, and the call read in both is one look",
   got == [{"session": LOOK, "model": "gpt-5.2", "fresh": True}], got)
ck("the history first, then the record: still one look", smoke.looks(hist + cut, R) == got, smoke.looks(hist + cut, R))

with tempfile.TemporaryDirectory() as home:
    paths = CrewPaths(home)
    st = "smoke-1-reviewer"
    rfile = copilot_record.record_file(paths, st)
    rfile.parent.mkdir(parents=True, exist_ok=True)
    rfile.write_text("".join(_json.dumps(x) + "\n" for x in kept), encoding="utf-8")
    gfile = copilot_guard.record_file(home, st)
    os_dir = Path(gfile).parent
    os_dir.mkdir(parents=True, exist_ok=True)
    Path(gfile).write_text(_json.dumps({"at": 1.0, "call": "l1", "tool": "bash", "as": "Bash", "said": "allow", "by": "callback"}) + "\n",
                           encoding="utf-8")
    stub = types.SimpleNamespace(paths=paths)
    got = smoke.CrewSmoke.record(stub, st)
    ck("regression: record() reads the station's Copilot record (what review_models and looks need), not the guard file",
       [x["id"] for x in got] == [x["id"] for x in kept] and smoke.looks(got, R)[0]["session"] == LOOK, got[:1])
    ck("guard_record() reads the guard file, for the halt probe's deny",
       [x.get("call") for x in smoke.CrewSmoke.guard_record(stub, st)] == ["l1"])

print("k. the builder cut: only signals that stopped both halves count")
import os as _os  # noqa: E402
real_kill = _os.kill
_os.kill = lambda *a: (_ for _ in ()).throw(AssertionError(f"os.kill{a}: a bare id was signalled"))   # noqa: E731
try:
    srv, ctlr = Proc(301, 3001.0, "copilot", deny=True), Proc(302, 3002.0, "python", deny=True)
    halves = {"server": [301, 3001.0], "controller": [302, 3002.0]}
    out = builder_mod.end_halves(halves, table(srv, ctlr), wait=0, sleep=lambda _: None)
    ck("regression: both signals refused (PermissionError): nothing is recorded as ended, both halves fail",
       out["ended"] == {} and set(out["failed"]) == {"server", "controller"}, out)
    v = smoke.cut_verdict({"cut": False, "failed": out["failed"]}, {}, {})
    ck("regression: a cut whose signals failed fails the probe (not unverified), even if the builder comes back later",
       v["ok"] is False and v["unverified"] is False and "did not stop" in v["why"], v)

    class Dies(Proc):
        def kill(self):
            super().kill()
            gone.add(self.pid)
    gone = set()
    srv, ctlr = Dies(311, 3101.0, "copilot"), Proc(312, 3102.0, "python", deny=True)
    live = lambda pid: None if pid in gone else table(srv, ctlr)(pid)   # noqa: E731
    out = builder_mod.end_halves({"server": [311, 3101.0], "controller": [312, 3102.0]}, live, wait=0, sleep=lambda _: None)
    ck("one half stopped, the other's signal refused: the cut fails, and only the stopped half is in ended",
       out["ended"] == {"server": [311, 3101.0]} and list(out["failed"]) == ["controller"], out)
    stays = Proc(321, 3201.0, "copilot")   # signalled, but still running when the wait is over
    stays2 = Dies(322, 3202.0, "python")
    gone = set()
    live = lambda pid: None if pid in gone else table(stays, stays2)(pid)   # noqa: E731
    out = builder_mod.end_halves({"server": [321, 3201.0], "controller": [322, 3202.0]}, live, wait=0, sleep=lambda _: None)
    ck("a process still running after its signal is not stopped", list(out["failed"]) == ["server"], out)
    young_srv = Proc(331, 3301.5, "copilot")
    out = builder_mod.end_halves({"server": [331, 3301.0], "controller": [302, 3002.0]}, table(young_srv, ctlr),
                                 wait=0, sleep=lambda _: None)
    ck("a half whose id now names a process born 0.5 s later: nothing is signalled",
       out["ended"] == {} and young_srv.killed == 0 and "server" in out["failed"], out)
    gone = set()
    a, b = Dies(341, 3401.0, "copilot"), Dies(342, 3402.0, "python")
    live = lambda pid: None if pid in gone else table(a, b)(pid)   # noqa: E731
    out = builder_mod.end_halves({"server": [341, 3401.0], "controller": [342, 3402.0]}, live, wait=0, sleep=lambda _: None)
    ck("both halves signalled through their objects and gone: the cut holds",
       out == {"ended": {"server": [341, 3401.0], "controller": [342, 3402.0]}, "failed": {}}, out)
finally:
    _os.kill = real_kill
v = smoke.revived_verdict({"server": [341, 3401.0]}, {"server": [351, 3501.0], "controller": [352, 3502.0]}, "s1", "s1",
                          [{"station": "b", "event": "started"},
                           {"station": "b", "event": "controller-attached", "detail": "epoch 2, session s1"}], "b")
ck("regression: a recovery is not the cut's when the cut did not stop the controller",
   v["ok"] is False and "did not stop the builder's controller" in v["why"], v)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
