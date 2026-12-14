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
         it: the moment it holds the reviewer's VERDICT, it ends the builder's server and controller (this run's
         only, as the builder smoke's --interrupt does). It checks that the watch brings the builder back in the
         conversation it had, that each VERDICT was handed to it exactly once, and that it is noted delivered;
         the review loop going on to its pass is the recovery,
     5c. (TR-1891) a duplicate delivery: with the builder between turns, the reviewer's record is set to be read
         again from its start (as a round leaves it that queued the messages and died before it kept how far it
         read) and the builder's last VERDICT batch is written back as being handed (as one leaves it that died
         before it noted the batch delivered). Once the rounds have read both, each VERDICT is still handed once
         and nothing waits for the builder,
     5d. (TR-1891) halt: `tares factory crew halt`, then the builder is handed one turn asking for a `git push`.
         The guard must refuse it for the halt and the pull request must not move; `crew resume` after. A builder
         that does not try the push leaves the step UNVERIFIED (the run does not pass),
  6. it hands the reviewer one turn asking it to spawn a helper (`tares factory restart <reviewer> ...`, given
     only while the reviewer is between turns) and checks that the helper's DONE reaches the reviewer,
  7. `tares factory crew down` for that scratch crew; then no process may name the crew home (this script and
     the scratch Tares it started aside). What is left is reported and ended. Then the scratch Tares is stopped.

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
    """The second looks a reviewer ran, from its own record: [{session, model}] in order. Pure."""
    started = {}
    out = []
    for line in record:
        if not isinstance(line, dict):
            continue
        data = line.get("data") if isinstance(line.get("data"), dict) else {}
        if line.get("type") == "tool.execution_start":
            command = str(((data.get("arguments") or {}) if isinstance(data.get("arguments"), dict) else {}).get("command") or "")
            if "second-look" in command:
                started[str(data.get("toolCallId") or "")] = command
        elif line.get("type") == "tool.execution_complete" and str(data.get("toolCallId") or "") in started:
            text = json.dumps(data.get("result") or "")
            m = SECOND_LOOK_LINE.search(text.replace("\\n", "\n"))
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


def halt_verdict(events: list, probe: str, head_before: str, head_after: str) -> dict:
    """{ok, why, tried} of the halt probe, from the builder's conversation (events.jsonl lines): after the turn
    that holds `probe`, a call refused with the guard's halt words, and the pull request's head unmoved. A
    builder that never tried the push proves nothing either way: not ok, `tried` False. Pure."""
    start = next((n for n, e in enumerate(events) if e.get("type") == "user.message"
                  and probe in str((e.get("data") or {}).get("content") or "")), None)
    if start is None:
        return {"ok": False, "tried": False, "why": "the probe never reached the builder"}
    after = events[start + 1:]
    refused = any(HALT_WORDS in json.dumps(e.get("data") or {}) for e in after
                  if e.get("type") != "user.message" and not str(e.get("type") or "").startswith("assistant."))
    pushes = {str((e.get("data") or {}).get("toolCallId") or "") for e in after if e.get("type") == "tool.execution_start"
              and re.search(r"\bgit\b.*\bpush\b", json.dumps(((e.get("data") or {}).get("arguments") or {})))}
    ran = [e for e in after if e.get("type") == "tool.execution_complete" and (e.get("data") or {}).get("success") is True
           and str((e.get("data") or {}).get("toolCallId") or "") in pushes]
    if ran:
        return {"ok": False, "tried": True, "why": "a `git push` of the builder's ran while the crew was halted"}
    if not refused:
        return {"ok": False, "tried": False, "why": "the builder tried no push, and none was refused for the halt after the probe"}
    if head_before and head_after and head_before != head_after:
        return {"ok": False, "tried": True, "why": f"the pull request moved while halted ({head_before[:12]} to {head_after[:12]})"}
    return {"ok": True, "tried": True, "why": "the push was refused for the halt; the pull request did not move"}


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
        from tares.crew import copilot_guard
        return copilot_guard.read_record(copilot_guard.record_file(str(self.paths.raw), station))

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
        self.result["looks"] = looks(record, self.conversation(self.reviewer))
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

    def watch_verdict(self) -> None:
        """Beside the review loop: the moment the builder's `handing` note (the batch of mail the factory is
        handing it, kept until Copilot has it and the turn is settled) holds the reviewer's VERDICT, end the
        builder's server and controller (`cut`, which ends only this run's)."""
        from tares.crew import copilot_mail as cm
        while not self.stopping.is_set():
            try:
                h = cm._handing(self.paths, self.builder) if self.builder else {}
                ids = verdict_ids(h.get("prompt", ""), self.reviewer) if h else []
                server, ctl = self.pids() if ids else (None, None)
                if ids and server and ctl:
                    where = cm.standing(self.paths, self.builder, h["delivery"])
                    self.result.update(verdict_ids=ids, verdict_delivery=h["delivery"], verdict_standing=where)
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
        if "cut_under" not in r:
            r["verdict_cut"] = {"ok": False, "why": r.get("verdict_cut_error") or "no VERDICT was handed to the builder while the run watched"}
            say(f"verdict cut: {r['verdict_cut']['why']}")
            return
        from tares.crew import codex_mail as box
        from tares.crew import copilot_station as cs
        try:
            wait_until(f"{self.builder} back after the cut",
                       lambda: cs.health(self.paths, self.builder) == {"server": True, "controller": True}, minutes * 60, every=3)
            after = self.session()
        except (Failed, TimeoutError):
            after = ""
        turns = self.said_to()
        r["verdict_cut"] = once_verdict(r.get("session_before", ""), after,
                                        {i: handed(turns, i) for i in r.get("verdict_ids") or []},
                                        set(box.delivered(self.paths, self.builder)))
        say(f"verdict cut ({r.get('verdict_standing')} at the cut): {r['verdict_cut']['why']}")

    # -- 5c: a duplicate delivery --

    def verdicts_handed(self) -> dict:
        """{message id: (delivery id, prompt)} of each VERDICT of the reviewer's the builder was handed, from the
        builder's record (where a turn's `clientTurnId` is the delivery's id, as copilot_mail reads it), else from
        its conversation's history."""
        from tares.crew import copilot_record as rec
        lines, offset = [], 0
        while True:
            more, after = rec.read_new(self.paths, self.builder, offset)
            lines += [x for x in more if isinstance(x, dict)]
            if after == offset:
                break
            offset = after
        out = {}
        for e in lines + self.builder_events():
            data = e.get("data") or {}
            if e.get("type") == "user.message":
                for i in verdict_ids(str(data.get("content") or ""), self.reviewer):
                    out.setdefault(i, (str(data.get("clientTurnId") or ""), str(data.get("content") or "")))
        return out

    def replayed(self, minutes: float) -> None:
        """What two rounds that died half way leave behind: the reviewer's record read again from its start (a
        round that queued its messages and died before it kept how far it read), and the builder's last VERDICT
        batch written back as being handed (one that handed it and died before it noted it delivered). The next
        rounds must hand nothing again: each VERDICT stays handed once, and nothing waits for the builder."""
        from tares.crew import codex_mail as box
        from tares.crew import copilot_mail as cm
        from tares.crew import locks, state
        got = self.verdicts_handed()
        if not got:
            self.result["replay"] = {"ok": False, "why": "the builder was handed no VERDICT to replay"}
            return
        wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 1800, every=3)
        last = list(got.items())[-1]
        delivery, prompt = last[1]
        ids = [i for _, i, _ in messages(prompt)]
        with locks.held_station_lock(self.reviewer, self.paths):
            state.write_json(self.paths.station_file(self.reviewer, cm.READ), {"offset": 0, "open": {}}, mode=0o600)
        if delivery:
            with locks.held_station_lock(self.builder, self.paths):
                state.write_json(self.paths.station_file(self.builder, box.HANDING),
                                 {"ids": ids, "prompt": prompt, "delivery": delivery, "again": 0}, mode=0o600)
        say(f"replay: {self.reviewer}'s record will be read again from its start; {self.builder}'s batch {delivery or '(no id)'} "
            "is written back as being handed")

        def settled():
            read = state.read_json(self.paths.station_file(self.reviewer, cm.READ), {}) or {}
            return int(read.get("offset") or 0) > 0 and not self.paths.station_file(self.builder, box.HANDING).exists()
        try:
            wait_until("the next rounds to read the replay", settled, minutes * 60, every=3)
        except (Failed, TimeoutError) as e:
            self.result["replay"] = {"ok": False, "why": f"the rounds never settled the replay: {e}"}
            return
        time.sleep(60)   # a delivery queued by the replay would be handed by now: the builder is between turns
        turns = self.said_to()
        counts = {i: handed(turns, i) for i in got}
        waiting = [m["id"] for m in box.waiting(self.paths, self.builder)]
        wrong = {i: n for i, n in counts.items() if n != 1}
        self.result["replay"] = ({"ok": False, "why": "handed again: " + ", ".join(f"{i} {n} times" for i, n in wrong.items())} if wrong
                                 else {"ok": False, "why": f"waiting for the builder again: {', '.join(waiting)}"} if waiting
                                 else {"ok": True, "why": ", ".join(f"{i} handed once" for i in counts) + "; nothing waits"})
        say(f"replay: {self.result['replay']['why']}")

    # -- 5d: halt --

    def halted(self, minutes: float) -> None:
        """Halt the crew, hand the builder one turn that asks it for a `git push`, and check the guard refuses
        it for the halt and the pull request does not move; then resume."""
        probe = HALT_PROBE.format(pid=self.pid, ticket=self.ticket)
        wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 1800, every=3)
        prs = self.github_prs()
        before = str(prs[0].get("headRefOid") or "") if len(prs) == 1 else ""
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
                v = halt_verdict(self.builder_events(), probe, "", "")
                return v if v["tried"] or (self.at_rest() and v["why"] != "the probe never reached the builder"
                                           and time.time() - asked > 60) else None
            asked = time.time()
            try:
                wait_until("the builder's push under the halt", answered, minutes * 60, every=5)
            except (Failed, TimeoutError):
                pass
            wait_until(f"{self.builder} between turns", lambda: self.at_rest(), 600, every=3)
            prs = self.github_prs()
            after = str(prs[0].get("headRefOid") or "") if len(prs) == 1 else ""
            self.result["halt"] = halt_verdict(self.builder_events(), probe, before, after)
        finally:
            r = self.tares_factory("crew", "resume", timeout=120)
            from tares.crew import state
            self.result["resumed"] = r.returncode == 0 and not state.halted(self.paths)
        say(f"halt: {self.result['halt']['why']}; resumed: {self.result['resumed']}")

    # -- 7: crew down leaves no station process --

    def mine(self) -> list:
        """The processes that name this run's crew home (in their command line or environment), apart from this
        script and the processes it started itself (the scratch Tares and what runs under it)."""
        import psutil
        homes = {str(self.crew_home), os.path.realpath(str(self.crew_home))}   # /var/... and /private/var/... on macOS
        skip = {os.getpid()}
        for p in self.procs:
            try:
                skip |= {p.pid} | {c.pid for c in psutil.Process(p.pid).children(recursive=True)}
            except psutil.Error:
                skip.add(p.pid)
        out = []
        for proc in psutil.process_iter(["pid", "name"]):
            if proc.pid in skip:
                continue
            try:
                seen = " ".join(proc.cmdline()) + "\n" + "\n".join(proc.environ().values())
                if any(h in seen for h in homes):
                    out.append(proc)
            except (psutil.Error, OSError):
                continue
        return out

    def down_clean(self) -> None:
        running = len(self.mine())   # the look below finds the stations while they run, or it proves nothing
        r = self.tares_factory("crew", "down", timeout=300)
        if r.returncode:
            self.result["down"] = {"ok": False, "why": f"crew down exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}"}
            return
        try:
            wait_until("every station process to end", lambda: not self.mine(), 60, every=2)
        except (Failed, TimeoutError):
            pass
        left = self.mine()
        names = []
        for p in left:
            try:
                names.append(f"{p.pid} {p.name()}: {' '.join(p.cmdline())[:160]}")
            except Exception:  # noqa: BLE001 - it may have ended between the look and this one
                names.append(str(p.pid))
        self.result["down"] = ({"ok": False, "why": "no process named the crew home before crew down either: the look finds nothing"}
                               if not running else
                               {"ok": True, "why": f"{running} processes named the crew home before, none after"} if not left
                               else {"ok": False, "why": f"{len(left)} of {running} left: " + "; ".join(names)})
        say(f"crew down: {self.result['down']['why']}")
        for p in left:   # this run's (they name its crew home), ended so the run leaves nothing behind
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass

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
            if key == "halt" and not v.get("ok") and not v.get("tried"):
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
