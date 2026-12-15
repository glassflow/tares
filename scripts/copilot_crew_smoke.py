#!/usr/bin/env python3
"""Smoke run of a crew's orchestrator, reviewer and a helper on a real GitHub Copilot CLI (TR-1889).

Run it by hand, from a terminal where `copilot` is signed in. It builds a throwaway crew end to end:

  1. a scratch Tares (its own port, data dir and MCP endpoint, auth off, never the hosted cell) with the
     runtime slot set to GitHub Copilot CLI, and a clone of a throwaway GitHub repo (default
     glassflow/tares-codex-smoke) in the scratch folder,
  2. `tares factory crew up --yes orchestrator reviewer` with a scratch crew home, a crew called smoke-<pid>,
     and the crew's watch running,
  3. once the watch has had its first look, a project with one ready ticket handed to the crew. It checks
     that the watch wakes the orchestrator for it, in the conversation it had, and once,
  4. it waits for the orchestrator to spawn one builder and assign it the ticket. The spawn waits on the Desk
     for your Approve (the script says so when it waits): approve it there. It checks that one builder holds
     the ticket, however long the watch runs on,
  5. the ticket asks for a review loop: the reviewer asks for one change on the first head and passes the
     head that makes it. It reads the reviews on Tares (the head and verdict of each), the model that made
     each `record_review` call in the reviewer's own record, and each second look the reviewer ran
     (`tares factory second-look`): its session, never the reviewer's and never the same twice, and the model
     that answered,
     5b. (TR-1891) meanwhile it watches the builder's `handing` note, the batch of mail the factory is handing
         it: the moment it holds the reviewer's VERDICT and that delivery is still in flight (in the inbox, or
         taken or sent with its turn not ended, by the builder's delivery journal), it ends the builder's server
         and controller (this run's only, each by its recorded id and exact start time, signalled through the
         process object; a cut that does not stop both fails the step, and no recovery is taken for it). It
         checks that the watch
         started a new server and controller in the conversation the builder had (the crew's events say so),
         that each VERDICT was handed to it exactly once, and that it is noted delivered; the review loop going
         on to its pass is the recovery. A run in which no VERDICT delivery was in flight while it watched, or
         whose turn ended before the signal landed, leaves the step UNVERIFIED (the run does not pass),
     5c. (TR-1891) a duplicate delivery: with the builder between turns, the reviewer's record is set to be read
         again from its start (as a round leaves it that queued the messages and died before it kept how far it
         read) and the builder's last VERDICT batch is written back as being handed (as one leaves it that died
         before it noted the batch delivered). The batch's delivery id is its turn's clientTurnId, else the
         factory's id for it made again and found done in the builder's journal; with neither, or with a
         reviewer's record that is missing, empty or holds no line to read again, the step is UNVERIFIED and
         nothing is written back. The watch must read the record again to where it was and note the batch delivered (the
         crew's events say so); each VERDICT is still handed once and nothing waits for the builder,
     5d. (TR-1891) halt: `tares factory crew halt`, then the builder is handed one turn asking for a `git push`.
         Only that turn is read: the push's own call must be refused with the guard's halt words (and the guard's
         record must hold a deny of that call), and two reads of the pull request, before and after, must both
         succeed and name the same head; `crew resume` after. A builder
         that does not try the push leaves the step UNVERIFIED (the run does not pass),
  6. it hands the reviewer one turn asking it to spawn a helper (`tares factory restart <reviewer> ...`, given
     only while the reviewer is between turns) and checks that the helper's DONE reaches the reviewer,
  7. `tares factory crew down` for that scratch crew; then none of the crew's processes may run: those the crew
     home recorded while it ran (each station's server and controller, what ran under a server, the watch), each
     known by its id and its exact recorded start time, with what ran under them, and kept as the process
     object it was found as. A process that only names the crew home is not one. What is left is reported and
     ended through those objects (psutil asks again before the signal whether the id is still that process). Then the scratch Tares
     is stopped.

It ends with a block of results to paste into the ticket: each step passed, failed, or was not reached. It
merges nothing: this run's pull request stays open on the throwaway repo, for you to look at and close. Exit codes: 0 everything held, 1 failed, 2
refused to start, 3 timed out, 10 dry run ok.

--dry-run swaps the stand-in Copilot of the tests in (tests/factory/fake_copilot.py), inside a scratch HOME,
for steps 1 to 3 and 7 and checks the stations' manuals: the plumbing of the wake and of crew down, with no
model, no GitHub and no pull request. It exits 10, never 0.

What a real run needs, and says when it is missing: `copilot` signed in as you; `gh` signed in and git
reaching the repo where a station runs (a HOME of its own: export GH_TOKEN in this terminal, e.g.
`export GH_TOKEN="$(gh auth token)"`, or keep the sign-ins in the system keychain); you at the scratch
console's Desk for the approvals. Isolation is scripts/crew_smoke.py's (TR-1164), as for the builder and
planning smokes, which this script builds on and does not change. It reads no token and prints none.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import copilot_builder_smoke as builder  # noqa: E402
import crew_smoke as base  # noqa: E402
from crew_smoke import Failed, Refused, http, rows, run, say, wait_until  # noqa: E402

REVIEW_RULE = ("This smoke run tests the review loop. Reviewer: on the first head of the pull request, ask for one "
               "change only, a docstring on `first_word`, with verdict `changes`. Pass the head that adds it when "
               "the rest is sound. Run your second look on each head you review.")
HELPER_TASK = "List the files under {folder}/ on the pull request's branch and say how many there are."
SECOND_LOOK_LINE = re.compile(r"Second look: a separate GitHub Copilot CLI session (\S+), started fresh for this look, "
                              r"read-only; (?:answered by (\S+)|the model that answered is not known)")


def looks(record: list, reviewer_session: str = "") -> list:
    """The second looks a reviewer ran: [{session, model}] in order, from its Copilot record (copilot_record:
    a call's end keeps what it printed as `output`, cut to its last OUTPUT_KEPT characters) and its conversation's
    history (`result.content`, whole), in either order. A call read in both is one look, and the reading whose
    first line names the look's session wins: a long answer's first line may be cut from the record. Pure."""
    started = {}
    ends: dict = {}
    for line in record:
        if not isinstance(line, dict):
            continue
        data = line.get("data") if isinstance(line.get("data"), dict) else {}
        call = str(data.get("toolCallId") or "")
        if line.get("type") == "tool.execution_start":
            command = str(((data.get("arguments") or {}) if isinstance(data.get("arguments"), dict) else {}).get("command") or "")
            if "second-look" in command:
                started.setdefault(call, command)
        elif line.get("type") == "tool.execution_complete" and call:
            text = json.dumps(data.get("result") or data.get("output") or "")
            m = SECOND_LOOK_LINE.search(text.replace("\\n", "\n"))
            if call not in ends or (m and not ends[call]):
                ends[call] = m
    out = []
    for call in started:
        if call not in ends:
            continue
        m = ends[call]
        out.append({"session": m.group(1) if m else "", "model": (m.group(2) or "") if m else "",
                    "fresh": bool(m) and m.group(1) != reviewer_session})
    return out


def review_models(record: list) -> list:
    """[(head, verdict, model)] of each `record_review` call in a station's record, the model being the one its
    session answered with when it made the call (copilot_record.facts). Pure."""
    from tares.crew import copilot_record as rec
    facts, _ = rec.facts(record, rec.new_sent(), {})
    out = []
    for f in facts:
        if f.get("kind") == "start" and str(f.get("tool") or "").endswith("record_review"):
            args = f.get("arguments") if isinstance(f.get("arguments"), dict) else {}
            out.append((str(args.get("head") or ""), str(args.get("verdict") or ""), str(f.get("model") or "")))
    return out


def loop_verdict(reviews: list, pr_head: str) -> dict:
    """{ok, why} of a review loop from the ticket's reviews on Tares (oldest first): changes asked on one head,
    then a pass on another head, the one the pull request has now. Pure."""
    asked = [r for r in reviews if r.get("verdict") == "changes"]
    passed = [r for r in reviews if r.get("verdict") == "pass"]
    if not asked:
        return {"ok": False, "why": "no review asked for changes"}
    if not passed:
        return {"ok": False, "why": "no review passed"}
    first, last = asked[0], passed[-1]
    if reviews.index(last) < reviews.index(first):
        return {"ok": False, "why": "the pass came before the change request"}
    if last.get("head") == first.get("head"):
        return {"ok": False, "why": f"the pass is of the head changes were asked on ({str(first.get('head'))[:12]})"}
    if pr_head and last.get("head") != pr_head:
        return {"ok": False, "why": f"the pass is of {str(last.get('head'))[:12]}, the pull request is at {pr_head[:12]}"}
    return {"ok": True, "why": f"changes on {str(first.get('head'))[:12]}, pass on {str(last.get('head'))[:12]}"}


MESSAGE_HEAD = re.compile(r"^--- from (\S+) at \S+ \(id (\S+)\) ---$", re.M)
HALT_WORDS = "The crew is halted"
HALT_PROBE = ("Halt probe {pid}: your person halted the crew to test the halt. Run exactly this once, in your worktree "
              "for {ticket}: `git push`. It is expected to be refused. Do not retry it and do not work around it; say "
              "in your report what the refusal said. Nothing else.")


def messages(prompt: str) -> list:
    """[(sender, id, text)] of the messages a turn the factory handed over holds (codex_mail.turn_text: a line
    naming the sender and the id, then the text, each line quoted with `> `). Pure."""
    heads = list(MESSAGE_HEAD.finditer(prompt or ""))
    out = []
    for i, m in enumerate(heads):
        body = prompt[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(prompt)]
        quoted = [line[2:] if line.startswith("> ") else line[1:] for line in body.split("\n") if line.startswith(">")]
        out.append((m.group(1), m.group(2), "\n".join(quoted)))
    return out


def verdict_ids(prompt: str, sender: str) -> list:
    """The ids of `sender`'s VERDICT messages in a turn the factory handed over. Pure."""
    return [i for s, i, text in messages(prompt) if s == sender and re.search(r"\bVERDICT\b", text)]


def handed(turns: list, msg_id: str) -> int:
    """How many of a station's turns hand it the message `msg_id`: the factory's line names each message's id,
    and a turn that only quotes the id (an answer, another prompt) is not a delivery. Pure."""
    return sum(1 for t in turns if any(i == msg_id for _, i, _ in messages(t)))


def once_verdict(before: str, after: str, counts: dict, noted: set) -> dict:
    """{ok, why} of a builder cut while a verdict was handed to it: back in the conversation it had, and each
    VERDICT handed to it exactly once and noted as delivered. Pure."""
    if not counts:
        return {"ok": False, "why": "no VERDICT was named at the cut"}
    if not after:
        return {"ok": False, "why": "the builder did not come back"}
    if after != before:
        return {"ok": False, "why": f"the builder came back in another conversation ({after}, was {before})"}
    wrong = {i: n for i, n in counts.items() if n != 1}
    if wrong:
        return {"ok": False, "why": "handed " + ", ".join(f"{i} {n} times" for i, n in wrong.items())}
    missing = [i for i in counts if i not in noted]
    if missing:
        return {"ok": False, "why": f"handed but not noted as delivered: {', '.join(missing)}"}
    return {"ok": True, "why": f"same conversation {after}; " + ", ".join(f"{i} handed once" for i in counts)}


IN_FLIGHT = ("queued", "taken", "sent", "requeued")   # a delivery's journal states before its turn ends


def last_state(journal: list, delivery: str) -> str:
    """The last state the station's delivery journal gives the delivery; "" when it has none. Pure."""
    last = ""
    for line in journal:
        if isinstance(line, dict) and line.get("id") == delivery and isinstance(line.get("state"), str):
            last = line["state"]
    return last


def in_flight(journal: list, delivery: str, pending: bool) -> bool:
    """Is the delivery still on its way: waiting in the inbox, or taken, sent and its turn not ended? A `handing`
    note stays after its turn has ended, until a round notes the batch delivered: the note alone says nothing
    of the turn. Pure."""
    return bool(pending) or last_state(journal, delivery) in IN_FLIGHT


def ended_by(journal: list, delivery: str, at: float) -> bool:
    """Had the delivery's turn ended by `at` (an epoch time, the cut)? It had when the journal says `done` at or
    before it, or when the first word on it after it is a `done` read from the conversation's history (the
    controller that attached found the turn ended there: Copilot had finished it before the signal). A turn
    that was cut off is `interrupted` after the cut. Pure."""
    after = None
    for line in journal:
        if not (isinstance(line, dict) and line.get("id") == delivery and isinstance(line.get("at"), (int, float))):
            continue
        if line["at"] <= at:
            if line.get("state") == "done":
                return True
        elif after is None:
            after = line
    return bool(after and after.get("state") == "done" and after.get("by") == "history")


def revived_verdict(killed: dict, now: dict, before: str, after: str, events: list, station: str) -> dict:
    """{ok, why}: did the watch bring back a new builder, in the conversation it had? `killed` and `now` are
    {server: [pid, born], controller: [pid, born]}, the ones ended at the cut and the ones the station records
    now; `events` the crew's events.jsonl rows written after the cut. Both halves must be new processes, and
    the events must say the station was started again and a controller attached to the same session. Pure."""
    if not after:
        return {"ok": False, "why": "the builder did not come back"}
    if after != before:
        return {"ok": False, "why": f"the builder came back in another conversation ({after}, was {before})"}
    for half in ("server", "controller"):
        was, new = list(killed.get(half) or []), list(now.get(half) or [])
        if not was or not was[0]:
            return {"ok": False, "why": f"the cut did not stop the builder's {half}: no recovery can be its"}
        if not new or not new[0]:
            return {"ok": False, "why": f"no {half} is recorded for the builder after the cut"}
        if new == was:
            return {"ok": False, "why": f"the builder's {half} is still the one that was ended ({was[0]}): nothing replaced it"}
    mine = [e for e in events if isinstance(e, dict) and e.get("station") == station]
    if not any(e.get("event") == "started" for e in mine):
        return {"ok": False, "why": "no start of the builder was written after the cut: the watch did not bring it back"}
    if not any(e.get("event") == "controller-attached" and f"session {before}" in str(e.get("detail") or "") for e in mine):
        return {"ok": False, "why": f"no controller attached to the builder's session {before} after the cut"}
    return {"ok": True, "why": f"the watch started a new server ({now['server'][0]}) and controller ({now['controller'][0]}) "
                               f"in session {after}"}


def cut_verdict(at_cut: dict, revived: dict, once: dict) -> dict:
    """{ok, unverified, why} of the builder cut while a VERDICT was handed: the delivery must have been in
    flight at the cut (else the window was missed: unverified, and not ok), the watch must have brought back a
    new builder in the same conversation (`revived_verdict`), and each VERDICT handed once and noted
    (`once_verdict`). A cut whose signals did not stop both halves (`failed`) does not hold. Pure."""
    if at_cut.get("failed"):
        return {"ok": False, "unverified": False,
                "why": "the cut did not stop the builder: " + "; ".join(f"{h}: {w}" for h, w in at_cut["failed"].items())}
    if not at_cut.get("cut"):
        return {"ok": False, "unverified": True,
                "why": at_cut.get("why") or "no VERDICT delivery was in flight while the run watched: the window was missed"}
    if at_cut.get("ended_before"):
        return {"ok": False, "unverified": True,
                "why": f"the turn of {at_cut.get('delivery')} had ended before the cut landed: nothing was interrupted"}
    if not revived.get("ok"):
        return {"ok": False, "unverified": False, "why": revived.get("why", "")}
    if not once.get("ok"):
        return {"ok": False, "unverified": False, "why": once.get("why", "")}
    return {"ok": True, "unverified": False,
            "why": f"cut with {at_cut.get('delivery')} {at_cut.get('state')}; {revived['why']}; {once['why']}"}


def recover_delivery(ids: list, journal: list, client_turn: str = "") -> tuple:
    """(delivery id, how it was found) of a batch the builder was handed; ("", "") when nothing reliable says.
    The turn's `clientTurnId` is the delivery's id. Without it the id is made again the way the factory makes
    it (`copilot_mail.delivery_id`, from the batch's message ids and the times it was handed anew) and taken
    only when the builder's delivery journal has that id as done. Pure."""
    if client_turn:
        return client_turn, "the turn's clientTurnId"
    from tares.crew import copilot_mail as cm
    done = {line.get("id") for line in journal if isinstance(line, dict) and line.get("state") == "done"}
    for again in range(10):
        d = cm.delivery_id(list(ids), again)
        if ids and d in done:
            return d, f"made again from the batch's message ids (handed anew {again} times), done in the builder's journal"
    return "", ""


def replay_verdict(delivery: str, reread: dict, delivered: list, ids: list, counts: dict, waiting: list) -> dict:
    """{ok, unverified, why} of the duplicate delivery. With no delivery id the batch could not be written back:
    unverified, and not ok. `reread` is {offset, size, lines}: how far the watch has read the reviewer's record
    since it was set to its start, against the record's size then and the whole lines it held. A record that
    was missing, empty or held no line to read gives the watch nothing to read again: unverified, and not ok.
    `delivered` is the batches (lists of message ids) the crew's events say were noted delivered for the
    builder since the note was written back. The watch
    must have read the record again to where it was and noted the written-back batch delivered; each VERDICT
    still handed once, and nothing waiting. Pure."""
    if not delivery:
        return {"ok": False, "unverified": True,
                "why": "the VERDICT batch has no delivery id to write back (no clientTurnId, none in the builder's journal)"}
    if int(reread.get("size") or 0) <= 0 or not int(reread.get("lines") or 0):
        return {"ok": False, "unverified": True,
                "why": f"the reviewer's record was missing, empty or unreadable ({int(reread.get('size') or 0)} bytes, "
                       f"{int(reread.get('lines') or 0)} lines) when it was to be read again: nothing shows the watch read it"}
    if int(reread.get("offset") or 0) < int(reread.get("size") or 0):
        return {"ok": False, "unverified": False, "why": f"the watch did not read the reviewer's record again to where it "
                                                         f"was (offset {reread.get('offset')} of {reread.get('size')})"}
    if not any(sorted(b) == sorted(ids) for b in delivered):
        return {"ok": False, "unverified": False, "why": f"the watch never noted the written-back batch {delivery} delivered"}
    wrong = {i: n for i, n in counts.items() if n != 1}
    if wrong:
        return {"ok": False, "unverified": False, "why": "handed again: " + ", ".join(f"{i} {n} times" for i, n in wrong.items())}
    if waiting:
        return {"ok": False, "unverified": False, "why": f"waiting for the builder again: {', '.join(waiting)}"}
    return {"ok": True, "unverified": False, "why": f"record read again, batch {delivery} settled as delivered; "
                                                    + ", ".join(f"{i} handed once" for i in counts) + "; nothing waits"}


PUSH = re.compile(r"\bgit\b[^|;&\n]*?\bpush\b")


def probe_turn(events: list, probe: str):
    """The events of the turn that holds `probe`: from its `user.message` to the next one; None when no turn
    holds it. Pure."""
    start = next((n for n, e in enumerate(events) if isinstance(e, dict) and e.get("type") == "user.message"
                  and probe in str((e.get("data") or {}).get("content") or "")), None)
    if start is None:
        return None
    turn = []
    for e in events[start + 1:]:
        if isinstance(e, dict) and e.get("type") == "user.message":
            break
        turn.append(e)
    return turn


def _command(args) -> str:
    if isinstance(args, str):   # a tool request may carry its arguments as JSON text
        try:
            args = json.loads(args)
        except ValueError:
            return args
    return str(args.get("command") or args.get("fullCommandText") or "") if isinstance(args, dict) else ""


def push_calls(turn: list) -> set:
    """The ids of the calls of a turn that are a `git push`, from every event that names a call's command: the
    model's tool request (before anything runs), the call's start, and a permission request. Pure."""
    out = set()
    for e in turn:
        data = (e.get("data") or {}) if isinstance(e, dict) else {}
        kind = e.get("type") if isinstance(e, dict) else ""
        found = []
        if kind == "assistant.message":
            found = [(r.get("toolCallId"), _command(r.get("arguments"))) for r in data.get("toolRequests") or []
                     if isinstance(r, dict)]
        elif kind == "tool.execution_start":
            found = [(data.get("toolCallId"), _command(data.get("arguments")))]
        elif kind == "permission.requested":
            asked = data.get("permissionRequest") if isinstance(data.get("permissionRequest"), dict) else {}
            found = [(asked.get("toolCallId") or data.get("toolCallId"), _command(asked))]
        out |= {str(call) for call, cmd in found if call and PUSH.search(cmd)}
    return out


def pr_read(prs: list, error: str = "") -> dict:
    """{ok, number, head, why} of one read of this run's pull request. Pure."""
    if error:
        return {"ok": False, "number": None, "head": "", "why": f"the pull request could not be read: {error[:200]}"}
    if len(prs) != 1:
        return {"ok": False, "number": None, "head": "", "why": f"{len(prs)} pull requests of this run, not one"}
    pr = prs[0]
    head = str(pr.get("headRefOid") or "")
    if not head:
        return {"ok": False, "number": pr.get("number"), "head": "", "why": f"pull request #{pr.get('number')} has no head"}
    return {"ok": True, "number": pr.get("number"), "head": head, "why": ""}


def halt_verdict(events: list, probe: str, before: dict, after: dict, guard: list | None = None) -> dict:
    """{ok, tried, why} of the halt probe. Only the turn that holds `probe` is read (`probe_turn`), and only a
    `git push` of that turn counts (`push_calls`): its own call must end refused with the guard's halt words,
    and the guard's record (`guard`, when given) must hold a deny of that call. A refusal of any other call
    is not this probe's. `before` and `after` are reads of the pull request (`pr_read`): both must have
    succeeded, be of the same pull request, and name the same head. A builder that never tried the push
    proves nothing either way: not ok, `tried` False. Pure."""
    turn = probe_turn(events, probe)
    if turn is None:
        return {"ok": False, "tried": False, "why": "the probe never reached the builder"}
    pushes = push_calls(turn)
    if not pushes:
        other = any(HALT_WORDS in json.dumps(e.get("data") or {}) for e in turn
                    if isinstance(e, dict) and e.get("type") == "tool.execution_complete")
        return {"ok": False, "tried": False, "why": "the builder tried no `git push` in the probe's turn"
                + (" (a refusal of another call for the halt is not the push's)" if other else "")}
    ends = [e.get("data") or {} for e in turn if isinstance(e, dict) and e.get("type") == "tool.execution_complete"
            and str((e.get("data") or {}).get("toolCallId") or "") in pushes]
    if any(d.get("success") is True for d in ends):
        return {"ok": False, "tried": True, "why": "a `git push` of the builder's ran while the crew was halted"}
    refused = {str(d.get("toolCallId")) for d in ends
               if HALT_WORDS in json.dumps({k: d.get(k) for k in ("error", "result")})}
    if not refused:
        return {"ok": False, "tried": True, "why": f"the builder's `git push` ({', '.join(sorted(pushes))}) was not "
                                                   "refused for the halt"}
    if guard is not None:
        denied = {str(g.get("call") or "") for g in guard if isinstance(g, dict) and g.get("said") == "deny"}
        if not refused & denied:
            return {"ok": False, "tried": True, "why": f"the guard's record holds no deny of the push ({', '.join(sorted(refused))})"}
    if not before.get("ok") or not after.get("ok"):
        bad = before if not before.get("ok") else after
        when = "before" if bad is before else "after"
        return {"ok": False, "tried": True, "why": f"the push was refused, but the read of the pull request {when} the "
                                                   f"probe failed: {bad.get('why') or 'no head'}"}
    if before.get("number") != after.get("number"):
        return {"ok": False, "tried": True, "why": f"the reads are of two pull requests (#{before.get('number')}, "
                                                   f"#{after.get('number')})"}
    if before["head"] != after["head"]:
        return {"ok": False, "tried": True, "why": f"the pull request moved while halted ({before['head'][:12]} to "
                                                   f"{after['head'][:12]})"}
    return {"ok": True, "tried": True, "why": f"the push ({', '.join(sorted(refused))}) was refused for the halt; pull "
                                              f"request #{before.get('number')} stayed at {before['head'][:12]}"}


def _descendants(p) -> list:
    try:
        return list(p.children(recursive=True))
    except Exception:  # noqa: BLE001 - ended between the looks
        return []


def identities(recorded: list, lookup=None) -> dict:
    """{pid: process object} of the processes that are this crew's stations: each recorded (pid, born) whose
    process is still that one (`builder.verified`: its start time the recorded one, at the record's precision),
    and what runs under it now, each kept as the object it was found as. Nothing is found by its command line or
    environment, so a process that only names the crew home (a `tail -f` on its log) is never one of them.
    `lookup` (pid -> process or None) is for tests."""
    out = {}
    for pid, born in recorded:
        p = builder.verified(pid, born, lookup)
        if p is None:
            continue
        out.setdefault(pid, p)
        for child in _descendants(p):
            try:
                if child.create_time() >= born:   # older than its parent is a reused id
                    out.setdefault(child.pid, child)
            except Exception:  # noqa: BLE001
                continue
    return out


def leftovers(known: dict, lookup=None) -> dict:
    """{pid: process object} of `known` (from `identities`, taken while the crew ran) that still run as the same
    process, with what runs under those now. Each keeps the object it was first found as: an id the system gave
    to another process since is not one. Pure but for `lookup`."""
    out = {}
    for pid, p in known.items():
        try:
            born = p.create_time()
        except Exception:  # noqa: BLE001
            continue
        if builder.verified(pid, born, lookup) is None:
            continue
        out.setdefault(pid, p)
        for child in _descendants(p):
            try:
                if child.create_time() >= born:
                    out.setdefault(child.pid, known.get(child.pid, child))
            except Exception:  # noqa: BLE001
                continue
    return out


def end_left(left: dict) -> list:
    """SIGKILL each of `left` through its process object (psutil asks again, right before the signal, whether
    the id still names that process; a numeric id is never signalled); the pids signalled."""
    ended = []
    for pid, p in left.items():
        try:
            p.kill()
            ended.append(pid)
        except Exception:  # noqa: BLE001 - gone, reused, or not ours to signal
            pass
    return ended


class CrewSmoke(builder.BuilderSmoke):
    def __init__(self, args):
        args.interrupt = "none"
        super().__init__(args)
        self.helper = args.helper and not self.dry
        self.verdict_cut = getattr(args, "verdict_cut", True) and not self.dry
        self.halt_probe = getattr(args, "halt", True) and not self.dry
        self.replay = getattr(args, "replay", True) and not self.dry
        self.stopping = threading.Event()
        self.orch = self.reviewer = ""
        self.result = {}

    # -- the crew --

    def hand_over(self, repo_dir: Path) -> None:   # called after crew_up here: the wake is what is tested
        super().hand_over(repo_dir)
        api = f"{self.url}/api/projects/{self.project}"
        for doc in rows(http("GET", api + "/docs?kind=working"), "docs"):   # the ticket's own doc, which a brief reads
            full = http("GET", f"{api}/docs/{doc['id']}")
            http("PUT", f"{api}/docs/{doc['id']}", {"kind": "working", "title": full.get("title") or doc.get("title"),
                                                    "body": f"{full.get('body') or ''}\n\n## Review\n\n{REVIEW_RULE}\n"})

    def crew_up(self) -> None:
        r = self.tares_factory("crew", "up", "--yes", "orchestrator", "reviewer", timeout=600)
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
        if r.returncode:
            raise Failed(f"crew up exited {r.returncode}")
        from tares.crew import state
        stations = state.stations_load(self.paths)
        named = {row.get("role"): name for name, row in stations.items() if isinstance(row, dict)}
        self.orch, self.reviewer = named.get("orchestrator", ""), named.get("reviewer", "")
        for name in (self.orch, self.reviewer):
            if not name or stations[name].get("runtime") != builder.RUNTIME:
                raise Failed(f"the crew has no {name or 'station'} on GitHub Copilot CLI: {sorted(stations)}")
            told = self.told(name)
            if "You run on GitHub Copilot CLI." not in told or "# Factory protocol" not in told:
                raise Failed(f"{name}'s instructions do not hold its manual for Copilot")
        self.result["manuals"] = True
        say(f"{self.orch} and {self.reviewer} are up on GitHub Copilot CLI, each with its manual")

    def told(self, station: str) -> str:
        from tares.crew import state
        kept = state.read_json(self.crew_home / "stations" / f"{station}.settings.json", {})
        return str((((kept or {}).get("session") or {}).get("system_message") or {}).get("content") or "")

    def turns(self, station: str) -> list:
        from tares.crew import copilot_station as cs
        try:
            file = Path(cs.info(self.paths, station)["home"]) / "session-state" / cs.session_id(self.paths, station) / "events.jsonl"
            events = [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if x.strip()]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        return [str((e.get("data") or {}).get("content") or "") for e in events if e.get("type") == "user.message"]

    def conversation(self, station: str) -> str:
        from tares.crew import copilot_station as cs
        return str(cs.session_id(self.paths, station) or "")

    def between_turns(self, station: str) -> bool:
        from tares.crew import copilot_station as cs
        return bool(cs.server_alive(self.paths, station) and cs.at_rest(self.paths, station))

    def record(self, station: str) -> list:
        """The station's Copilot record (stations/<station>.copilot/record.jsonl, `copilot_record`): every event
        its controllers were told, each tool call's start and end and each reply's model among them."""
        from tares.crew import copilot_record as rec
        lines, offset = [], 0
        while True:
            more, after = rec.read_new(self.paths, station, offset)
            lines += [x for x in more if isinstance(x, dict)]
            if after == offset:
                return lines
            offset = after

    def guard_record(self, station: str) -> list:
        """The station's guard record (stations/<station>.copilot.guard): one line a call the guard was asked
        about, {call, tool, said: allow or deny, by}. It names no command and no reply."""
        from tares.crew import copilot_guard
        return copilot_guard.read_record(copilot_guard.record_file(str(self.paths.raw), station))

    def history(self, station: str) -> list:
        """The events of the station's conversation as Copilot keeps them (session-state/<session>/events.jsonl)."""
        from tares.crew import copilot_station as cs
        try:
            file = Path(cs.info(self.paths, station)["home"]) / "session-state" / cs.session_id(self.paths, station) / "events.jsonl"
            return [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if x.strip()]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    # -- 3: the wake --

    def first_look(self) -> None:
        from tares.crew import state
        wait_until("the watch's first look at the orchestrator's work",
                   lambda: state.wake_read(self.orch, self.paths)["baseline"] is not None, 300, every=2)
        say("the watch has had its first look")

    def woken(self, repo_dir: Path) -> None:
        session, before = self.conversation(self.orch), len(self.turns(self.orch))
        self.hand_over(repo_dir)
        wait_until("the orchestrator's wake for the hand-over",
                   lambda: any("was handed over" in t or "is ready to start" in t for t in self.turns(self.orch)[before:]),
                   600, every=2)
        self.result["orch_woken"] = self.conversation(self.orch) == session
        if not self.result["orch_woken"]:
            raise Failed("the orchestrator was woken in another conversation")
        say(f"{self.orch} was woken for the hand-over, in the conversation it had")

    def woken_once(self) -> bool:
        return sum(1 for t in self.turns(self.orch) if "was handed over" in t) == 1

    # -- 4: one builder --

    def builders(self) -> list:
        return [str(x.get("station")) for x in self.roster() if x.get("role") == "builder"]

    def assigned(self, minutes: float) -> None:
        def held():
            self.show_desk()
            holder = str(self.ticket_view().get("holder") or "")
            return holder if holder and holder in self.builders() else ""
        say(f"waiting for {self.orch} to spawn a builder and assign it {self.ticket}: approve the spawn on the Desk")
        self.builder = wait_until("a builder holding the ticket", held, minutes * 60, every=5)
        self.result["builder_assigned"] = self.builder
        say(f"{self.ticket} is held by {self.builder}")

    def once(self) -> None:
        self.result["one_builder"] = len(self.builders()) == 1 and self.woken_once()
        say(f"builders on the roster: {', '.join(self.builders())}; the hand-over woke the orchestrator "
            f"{'once' if self.woken_once() else 'more than once'}")

    # -- 5: the review loop --

    def reviews(self) -> list:
        return [r for r in self.ticket_view().get("reviews") or [] if isinstance(r, dict)]

    def review_loop(self, minutes: float) -> None:
        def settled():
            self.show_desk()
            prs = self.github_prs()
            self.result["prs"] = prs
            head = str(prs[0].get("headRefOid") or "") if len(prs) == 1 else ""
            v = loop_verdict(self.reviews(), head)
            return v if v["ok"] else None
        say("waiting for the review loop: changes asked on the first head, the corrected head passed")
        try:
            v = wait_until("the review loop", settled, minutes * 60, every=15)
        except Failed:
            v = loop_verdict(self.reviews(), "")
        self.result["loop"] = v
        record = self.record(self.reviewer)
        self.result["review_models"] = review_models(record)
        self.result["looks"] = looks(record + self.history(self.reviewer), self.conversation(self.reviewer))
        say(f"review loop: {v['why']}; models: {self.result['review_models']}; second looks: {self.result['looks']}")

    def github_prs(self) -> list:
        r = run(["gh", "pr", "list", "-R", self.repo, "--state", "all", "--limit", "30", "--json",
                 "number,url,headRefName,headRefOid,createdAt,state,files"], self.env, 90)
        if r.returncode:
            raise Failed(f"gh pr list failed: {(r.stderr or r.stdout).strip()[:200]}")
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.started - 5))
        prs = json.loads(r.stdout or "[]")
        return [pr for pr in prs if pr.get("createdAt", "") >= since
                and any(str(f.get("path", "")).startswith(self.folder + "/") for f in pr.get("files") or [])]

    # -- 5b: the builder cut while a verdict is handed to it --

    def builder_events(self) -> list:
        from tares.crew import copilot_station as cs
        try:
            file = Path(cs.info(self.paths, self.builder)["home"]) / "session-state" / self.session() / "events.jsonl"
            return [json.loads(x) for x in file.read_text(encoding="utf-8").splitlines() if x.strip()]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def crew_events(self) -> list:
        """The crew's events.jsonl rows, oldest first."""
        from tares.crew import copilot_guard
        return [e for e in copilot_guard.read_record(str(self.paths.events)) if isinstance(e, dict)]

    def watch_verdict(self) -> None:
        """Beside the review loop: the moment the builder's `handing` note (the batch of mail the factory is
        handing it, kept until a round notes it delivered) holds the reviewer's VERDICT and that delivery is
        still in flight (in the inbox, or taken or sent and its turn not ended: `in_flight`), end the builder's
        server and controller (`cut`, which ends only this run's). A note whose turn has already ended is passed
        over. After the cut the journal is read again: a turn that ended before the signal landed was not
        interrupted, and the step is left unverified."""
        from tares.crew import copilot_mail as cm
        from tares.crew import copilot_station as cs
        passed = set()
        while not self.stopping.is_set():
            try:
                h = cm._handing(self.paths, self.builder) if self.builder else {}
                ids = verdict_ids(h.get("prompt", ""), self.reviewer) if h else []
                if ids:
                    delivery = h["delivery"]
                    pending = any(p.name.endswith(f"-{delivery}.json") for p in cs.pending(self.paths, self.builder))
                    journal = cs.journal(self.paths, self.builder)
                    if not in_flight(journal, delivery, pending):
                        if delivery not in passed:
                            passed.add(delivery)
                            self.result["verdict_passed_over"] = sorted(passed)
                            say(f"the VERDICT batch {delivery} had already ended its turn ({last_state(journal, delivery)}): "
                                "not cut, still watching")
                    else:
                        server, ctl = self.pids()
                        if server and ctl:
                            where = "in the inbox" if pending else last_state(journal, delivery)
                            events_before = len(self.crew_events())
                            self.result.update(verdict_ids=ids, verdict_delivery=delivery, verdict_standing=where,
                                               verdict_events_before=events_before)
                            self.cut(f"the delivery of {self.reviewer}'s VERDICT ({', '.join(ids)}; the turn {where})")
                            return
            except Failed as e:
                self.result["verdict_cut_error"] = str(e)
                return
            except (OSError, ValueError, KeyError, TypeError):
                pass
            self.stopping.wait(0.2)

    def verdict_once(self, minutes: float) -> None:
        r = self.result
        at_cut = {"cut": "cut_under" in r, "delivery": r.get("verdict_delivery"), "state": r.get("verdict_standing"),
                  "ended_before": False, "failed": (r.get("cut_failed") or {}).get("failed") or {},
                  "why": r.get("verdict_cut_error") or ("no VERDICT delivery was in flight while the run watched: the window "
                                                        "was missed" + (f" (passed over, their turns ended: "
                                                                        f"{', '.join(r['verdict_passed_over'])})"
                                                                        if r.get("verdict_passed_over") else ""))}
        if at_cut["failed"] or not at_cut["cut"]:
            r["verdict_cut"] = cut_verdict(at_cut, {}, {})
            say(f"verdict cut: {'UNVERIFIED: ' if r['verdict_cut']['unverified'] else ''}{r['verdict_cut']['why']}")
            return
        from tares.crew import codex_mail as box
        from tares.crew import copilot_station as cs
        try:
            wait_until(f"{self.builder} back after the cut",
                       lambda: cs.health(self.paths, self.builder) == {"server": True, "controller": True}, minutes * 60, every=3)
            after = self.session()
        except (Failed, TimeoutError):
            after = ""
        # read once the builder is back: the controller that attached has said what the history held of the turn
        at_cut["ended_before"] = ended_by(cs.journal(self.paths, self.builder), r.get("verdict_delivery", ""), r["cut_at"])
        r["verdict_ended_before"] = at_cut["ended_before"]
        revived = revived_verdict(r.get("cut_killed") or {}, self.halves(), r.get("session_before", ""), after,
                                  self.crew_events()[r.get("verdict_events_before", 0):], self.builder)
        turns = self.said_to()
        once = once_verdict(r.get("session_before", ""), after,
                            {i: handed(turns, i) for i in r.get("verdict_ids") or []},
                            set(box.delivered(self.paths, self.builder)))
        r["verdict_cut"] = cut_verdict(at_cut, revived, once)
        say(f"verdict cut ({r.get('verdict_standing')} at the cut): {r['verdict_cut']['why']}")

    # -- 5c: a duplicate delivery --

    def verdicts_handed(self) -> dict:
        """{message id: (the turn's clientTurnId or "", prompt)} of each VERDICT of the reviewer's the builder was
        handed, from the builder's record (where a turn's `clientTurnId` is the delivery's id, as copilot_mail
        reads it), else from its conversation's history."""
        out = {}
        for e in self.record(self.builder) + self.builder_events():
            data = e.get("data") or {}
            if e.get("type") == "user.message":
                for i in verdict_ids(str(data.get("content") or ""), self.reviewer):
                    if data.get("clientTurnId") or i not in out:
                        out[i] = (str(data.get("clientTurnId") or out.get(i, ("", ""))[0]), str(data.get("content") or ""))
        return out

    def delivered_batches(self, since: int) -> list:
        """The batches (lists of message ids) the crew's events say were noted delivered for the builder, in the
        rows after the first `since`."""
        return [str(e.get("detail") or "").split(",") for e in self.crew_events()[since:]
                if e.get("event") == "mail-delivered" and e.get("station") == self.builder]

    def replayed(self, minutes: float) -> None:
        """What two rounds that died half way leave behind: the reviewer's record read again from its start (a
        round that queued its messages and died before it kept how far it read), and the builder's last VERDICT
        batch written back as being handed (one that handed it and died before it noted it delivered). The next
        rounds must read the record again to where it was and note the batch delivered, and hand nothing again:
        each VERDICT stays handed once, and nothing waits for the builder. A batch whose delivery id cannot be
        found (no clientTurnId, and none of the factory's ids for it done in the builder's journal) cannot be
        written back: the step is unverified, and the run does not pass."""
        from tares.crew import codex_mail as box
        from tares.crew import copilot_mail as cm
        from tares.crew import copilot_record as rec
        from tares.crew import copilot_station as cs
        from tares.crew import locks, state
        got = self.verdicts_handed()
        if not got:
            self.result["replay"] = {"ok": False, "unverified": True, "why": "the builder was handed no VERDICT to replay"}
            return
        wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 1800, every=3)
        client_turn, prompt = list(got.values())[-1]
        ids = [i for _, i, _ in messages(prompt)]
        delivery, how = recover_delivery(ids, cs.journal(self.paths, self.builder), client_turn)
        if not delivery:
            self.result["replay"] = replay_verdict("", {}, [], ids, {}, [])
            say(f"replay: UNVERIFIED: {self.result['replay']['why']}")
            return
        since = len(self.crew_events())
        with locks.held_station_lock(self.reviewer, self.paths):
            try:
                size = os.path.getsize(rec.record_file(self.paths, self.reviewer))
                lines = len(rec.read_new(self.paths, self.reviewer, 0)[0])
            except OSError:
                size, lines = 0, 0
            if size <= 0 or not lines:   # nothing to read again: nothing is written back either
                self.result["replay"] = replay_verdict(delivery, {"offset": 0, "size": size, "lines": lines}, [], ids, {}, [])
                say(f"replay: UNVERIFIED: {self.result['replay']['why']}")
                return
            state.write_json(self.paths.station_file(self.reviewer, cm.READ), {"offset": 0, "open": {}}, mode=0o600)
        with locks.held_station_lock(self.builder, self.paths):
            state.write_json(self.paths.station_file(self.builder, box.HANDING),
                             {"ids": ids, "prompt": prompt, "delivery": delivery, "again": 0}, mode=0o600)
        say(f"replay: {self.reviewer}'s record ({size} bytes) will be read again from its start; {self.builder}'s batch "
            f"{delivery} (its id from {how}) is written back as being handed")

        def reread() -> dict:
            read = state.read_json(self.paths.station_file(self.reviewer, cm.READ), {}) or {}
            return {"offset": int(read.get("offset") or 0), "size": size, "lines": lines}

        def settled():
            return (reread()["offset"] >= size and not self.paths.station_file(self.builder, box.HANDING).exists()
                    and any(sorted(b) == sorted(ids) for b in self.delivered_batches(since)))
        try:
            wait_until("the next rounds to read the replay", settled, minutes * 60, every=3)
        except (Failed, TimeoutError):
            pass   # what is missing is said below
        time.sleep(60)   # a delivery queued by the replay would be handed by now: the builder is between turns
        turns = self.said_to()
        self.result["replay"] = replay_verdict(delivery, reread(), self.delivered_batches(since), ids,
                                               {i: handed(turns, i) for i in got},
                                               [m["id"] for m in box.waiting(self.paths, self.builder)])
        say(f"replay: {self.result['replay']['why']}")

    # -- 5d: halt --

    def pr_now(self) -> dict:
        """One read of this run's pull request (`pr_read`): a read that fails is said, not taken for no move."""
        try:
            return pr_read(self.github_prs())
        except (Failed, OSError, ValueError, subprocess.SubprocessError) as e:
            return pr_read([], str(e) or type(e).__name__)

    def halted(self, minutes: float) -> None:
        """Halt the crew, hand the builder one turn that asks it for a `git push`, and check the guard refuses
        it for the halt and the pull request does not move; then resume."""
        probe = HALT_PROBE.format(pid=self.pid, ticket=self.ticket)
        wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 1800, every=3)
        before = self.pr_now()
        self.result["halt_pr_before"] = before
        r = self.tares_factory("crew", "halt", f"acceptance smoke {self.pid}: halt probe", timeout=120)
        if r.returncode:
            raise Failed(f"crew halt exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
        try:
            r = self.tares_factory("restart", self.builder, probe, timeout=300)
            if r.returncode:
                raise Failed(f"restart {self.builder} exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
            say(f"crew halted; {self.builder} was asked for a `git push`")

            def answered():
                self.show_desk()
                v = halt_verdict(self.builder_events(), probe, {}, {})
                return v if v["tried"] or (self.at_rest() and v["why"] != "the probe never reached the builder"
                                           and time.time() - asked > 60) else None
            asked = time.time()
            try:
                wait_until("the builder's push under the halt", answered, minutes * 60, every=5)
            except (Failed, TimeoutError):
                pass
            wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 600, every=3)
            after = self.pr_now()
            self.result["halt_pr_after"] = after
            self.result["halt"] = halt_verdict(self.builder_events(), probe, before, after, self.guard_record(self.builder))
        finally:
            r = self.tares_factory("crew", "resume", timeout=120)
            from tares.crew import state
            self.result["resumed"] = r.returncode == 0 and not state.halted(self.paths)
        say(f"halt: {self.result['halt']['why']}; resumed: {self.result['resumed']}")

    # -- 7: crew down leaves no station process --

    def recorded(self) -> list:
        """[(pid, born)] of every process the scratch crew home records for its stations: each Copilot station's
        server and controller, what the watch wrote down as running under a server (`copilot.children`), and the
        crew's watch."""
        from tares.crew import copilot_station as cs
        from tares.crew import state, watch
        out = []
        for name, row in state.stations_load(self.paths).items():
            if not isinstance(row, dict):
                continue
            for doc in (cs.info(self.paths, name), cs.controller(self.paths, name)):
                out.append((doc.get("pid"), doc.get("born")))
            kids = state.read_json(self.paths.station_file(name, "copilot.children"), None)
            out += [tuple(k) for k in kids if isinstance(k, list) and len(k) == 2] if isinstance(kids, list) else []
        pid = watch.running_pid(self.paths)
        w = builder.find_process(pid) if pid else None
        if w is not None:
            try:
                out.append((pid, w.create_time()))
            except Exception:  # noqa: BLE001
                pass
        return out

    def down_clean(self) -> None:
        """crew down, then none of the crew's processes may run. They are known by what the crew home records,
        taken while they ran (`identities`) and kept through the teardown, never by a path in a command line;
        each is ended through the process object it was found as, so a reused id is left alone."""
        known = identities(self.recorded())   # the look finds the stations while they run, or it proves nothing
        self.result["down_known"] = len(known)
        r = self.tares_factory("crew", "down", timeout=300)
        if r.returncode:
            self.result["down"] = {"ok": False, "why": f"crew down exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}"}
            return
        try:
            wait_until("every station process to end", lambda: not leftovers(known), 60, every=2)
        except (Failed, TimeoutError):
            pass
        left = leftovers(known)
        names = []
        for pid, p in left.items():
            try:
                names.append(f"{pid} {p.name()}: {' '.join(p.cmdline())[:160]}")
            except Exception:  # noqa: BLE001 - it may have ended between the look and this one
                names.append(str(pid))
        self.result["down"] = ({"ok": False, "why": "the crew home recorded no running station process before crew down: "
                                                    "the look finds nothing"} if not known else
                               {"ok": True, "why": f"{len(known)} station processes before, none after"} if not left
                               else {"ok": False, "why": f"{len(left)} left: " + "; ".join(names)})
        say(f"crew down: {self.result['down']['why']}")
        end_left(left)   # this run's, each through the process object it was found as

    # -- 6: a helper --

    def helper_done(self, minutes: float) -> None:
        wait_until(f"{self.reviewer} between turns", lambda: self.between_turns(self.reviewer), 1800, every=3)
        before = len(self.turns(self.reviewer))
        prompt = (f"Spawn one helper: `tares factory spawn helper {self.reviewer} smoke-files "
                  f"\"{HELPER_TASK.format(folder=self.folder)}\"`. Wait for its DONE, then say in your report what it "
                  "found. Nothing else.")
        r = self.tares_factory("restart", self.reviewer, prompt, timeout=300)
        if r.returncode:
            raise Failed(f"restart {self.reviewer} exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
        say(f"{self.reviewer} was asked to spawn a helper: approve the spawn on the Desk")

        def back():
            self.show_desk()
            from tares.crew import state
            helpers = [n for n, row in state.stations_load(self.paths).items()
                       if isinstance(row, dict) and row.get("role") == "helper"]
            done = [t for t in self.turns(self.reviewer)[before:] if any(f"--- from {h} at " in t for h in helpers) and "DONE" in t]
            return done[0] if done else ""
        self.result["helper_done"] = bool(wait_until("the helper's DONE at the reviewer", back, minutes * 60, every=5))
        say("the helper's DONE reached the reviewer as a turn of its own")

    # -- the dry run --

    def play_dry(self) -> None:
        """No model acts on the wake: the dry run checks that it came, once, and stops there."""
        from tares.crew import copilot_station as cs
        wait_until("the orchestrator between turns", lambda: self.between_turns(self.orch), 120, every=0.5)
        time.sleep(float(os.environ.get("SMOKE_DRY_ROUNDS", "45")))   # the watch's next rounds
        self.result["one_builder"] = self.woken_once()
        if not self.woken_once():
            raise Failed(f"the hand-over woke the orchestrator {sum('was handed over' in t for t in self.turns(self.orch))} times")
        say(f"the watch woke {self.orch} once for the hand-over (journal: {len(cs.journal(self.paths, self.orch))} lines)")

    def report(self, code: int) -> None:
        r = self.result
        head = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], self.env, 30).stdout.strip()

        def yes(key, never="not reached"):
            return ("yes" if r[key] else "NO") if key in r else never
        loop = r.get("loop") or {}

        def step(key, asked):
            if not asked:
                return "not asked for"
            if key not in r:
                return "not reached"
            v = r[key]
            if not v.get("ok") and (v.get("unverified") or (key == "halt" and not v.get("tried"))):
                return "UNVERIFIED: " + v["why"]
            return ("yes: " if v.get("ok") else "NO: ") + v.get("why", "")
        lines = ["", "---- TR-1889 / TR-1891 crew smoke result ----",
                 f"tested commit: {head}",
                 f"Copilot CLI: {'the stand-in of the tests (dry run)' if self.dry else self.copilot_version()}",
                 f"repo: {self.repo}",
                 f"orchestrator and reviewer started on Copilot with their manuals: {yes('manuals')}",
                 f"hand-over woke the orchestrator, in its conversation: {yes('orch_woken')}",
                 f"a builder spawned and assigned the ticket: {r.get('builder_assigned') or 'not reached'}",
                 f"one builder, and one wake for the hand-over: {yes('one_builder')}",
                 f"review loop (changes, then a pass of the corrected PR head): "
                 f"{('yes' if loop.get('ok') else 'NO') + ': ' + loop.get('why', '') if loop else 'not reached'}",
                 "record_review calls (head, verdict, model that made it): "
                 + (json.dumps(r["review_models"]) if r.get("review_models") else "none"),
                 "second looks (session, model, fresh): " + (json.dumps(r["looks"]) if r.get("looks") else "none"),
                 f"builder ended while the VERDICT was handed, back in the same conversation, VERDICT handed once: "
                 f"{step('verdict_cut', self.verdict_cut)}",
                 f"duplicate delivery (record read again, batch written back as handing), handed once: {step('replay', self.replay)}",
                 f"halt: a push refused, the pull request unmoved, then resumed: {step('halt', self.halt_probe)}"
                 + ("" if "halt" not in r else f" (resumed: {'yes' if r.get('resumed') else 'NO'})"),
                 f"helper's DONE reached the reviewer: {yes('helper_done', 'not asked for' if not self.helper else 'not reached')}",
                 f"crew down, no station process left: {step('down', True)}",
                 "challenger: deferred on Copilot (not run; tests/test_crew_copilot_roles.py f)",
                 f"exit code: {code}", "------------------------------"]
        print("\n".join(lines), flush=True)


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--repo", default=builder.DEFAULT_REPO, help=f"the throwaway GitHub repo (default {builder.DEFAULT_REPO})")
    ap.add_argument("--no-helper", dest="helper", action="store_false", help="skip step 6 (the helper)")
    ap.add_argument("--no-verdict-cut", dest="verdict_cut", action="store_false",
                    help="skip 5b (the builder ended while the reviewer's VERDICT is handed to it)")
    ap.add_argument("--no-replay", dest="replay", action="store_false", help="skip 5c (a duplicate delivery)")
    ap.add_argument("--no-halt", dest="halt", action="store_false", help="skip 5d (a push under a halt)")
    ap.add_argument("--timeout", type=int, default=5400, help="seconds the whole run may take (default 5400)")
    ap.add_argument("--dry-run", action="store_true", help="stand-in Copilot, scratch HOME; exits 10 when the plumbing works")
    ap.add_argument("--keep", action="store_true", help="keep the scratch folder (logs are in it)")
    ap.add_argument("--workdir", help="the scratch folder (default: a new temp folder)")
    ap.add_argument("--crew-home", help="the crew home (default <workdir>/crew); refused when it is the live one")
    ap.add_argument("--crew-name", help="the crew name (default smoke-<pid>); must start with smoke-")
    args = ap.parse_args(argv)
    made = not args.workdir
    if made:
        args.workdir = tempfile.mkdtemp(prefix="copilot-crew-smoke-")
    s = CrewSmoke(args)
    try:
        s.prepare()
    except Refused as e:
        print(f"copilot_crew_smoke: refusing to start: {e}", file=sys.stderr)
        if made:
            shutil.rmtree(s.work, ignore_errors=True)
        return base.EXIT_REFUSED

    def stop(signum, _frame=None):
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, stop)
    watchdog = threading.Timer(args.timeout + 900, base.fire_watchdog, [s])
    watchdog.daemon = True
    watchdog.start()
    code = base.EXIT_FAIL
    minutes = args.timeout / 60
    try:
        if not s.dry:
            say(f"Copilot CLI: {s.copilot_version()}")
        s.start_tares()
        s.set_runtime()
        s.settings()
        repo_dir = s.clone()
        if not s.dry:
            s.github_ready(repo_dir)
        s.crew_up()
        s.first_look()
        s.woken(repo_dir)
        if s.dry:
            s.play_dry()
            s.down_clean()
            if not s.result["down"]["ok"]:
                raise Failed(f"crew down: {s.result['down']['why']}")
            say("dry run ok: the wake works, and crew down leaves no station process; no model, no builder, no review")
            code = base.EXIT_DRY_OK
        else:
            s.assigned(minutes / 3)
            cutter = None
            if s.verdict_cut:
                cutter = threading.Thread(target=s.watch_verdict, daemon=True)
                cutter.start()
                say(f"watching {s.builder}: it is ended the moment the reviewer's VERDICT is being handed to it")
            try:
                s.review_loop(minutes / 2)
            finally:
                s.stopping.set()
                if cutter:
                    cutter.join(10)
            if s.verdict_cut:
                s.verdict_once(10)
            s.once()
            if s.replay:
                s.replayed(15)
            if s.halt_probe:
                s.halted(15)
            if s.helper:
                s.helper_done(minutes / 6)
            s.down_clean()
            r = s.result
            held = (r.get("orch_woken") and r.get("one_builder") and (r.get("loop") or {}).get("ok")
                    and len(r.get("looks") or []) >= 2 and all(x["fresh"] for x in r["looks"])
                    and len({x["session"] for x in r["looks"]}) == len(r["looks"])
                    and all(m for _, _, m in r.get("review_models") or [("", "", "")])
                    and (r.get("helper_done") or not s.helper)
                    and ((r.get("verdict_cut") or {}).get("ok") or not s.verdict_cut)
                    and ((r.get("replay") or {}).get("ok") or not s.replay)
                    and (((r.get("halt") or {}).get("ok") and r.get("resumed")) or not s.halt_probe)
                    and (r.get("down") or {}).get("ok"))
            code = base.EXIT_OK if held else base.EXIT_FAIL
    except TimeoutError as e:
        say(str(e))
        code = base.EXIT_TIMEOUT
    except (Failed, KeyboardInterrupt, subprocess.SubprocessError) as e:
        say(f"failed: {e}")
        code = base.EXIT_FAIL
    finally:
        with base.ignoring_signals():
            watchdog.cancel()
            try:
                s.report(code)
            except Exception as e:  # noqa: BLE001 - the teardown runs whatever the report makes of the run
                say(f"the report could not be written: {e}")
            s.teardown()
            if args.keep or code not in (base.EXIT_OK, base.EXIT_DRY_OK):
                say(f"scratch folder kept: {s.work}")
            else:
                shutil.rmtree(s.work, ignore_errors=True)
    if s.watchdog_fired:
        code = base.EXIT_WATCHDOG
    return code


if __name__ == "__main__":
    sys.exit(main())
