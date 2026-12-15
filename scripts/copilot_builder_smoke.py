#!/usr/bin/env python3
"""Smoke run of one Builder on a real GitHub Copilot CLI, from its ticket to a pull request (TR-1887).

Run it by hand, from a terminal where `copilot` is signed in. It builds a throwaway crew end to end:

  1. a scratch Tares (its own port, data dir and MCP endpoint, auth off, never the hosted cell) with the
     runtime slot set to GitHub Copilot CLI,
  2. a one-ticket project handed over on a throwaway GitHub repo (default glassflow/tares-codex-smoke): a
     small function with an empty-input case and a regression test for it, in a folder of this run's own,
  3. `tares factory crew up --yes orchestrator` with a scratch crew home and a crew called smoke-<pid> (the
     watch runs: it takes what the builder asks to the desk and brings a station back),
  4. `tares factory spawn builder`, the way every builder is started, and the ticket assigned to it,
  5. it waits for the ticket's pull request (confirmed on GitHub) and prints what waits for you meanwhile:
     a Copilot station runs nothing that writes without your yes, so the commit, the test run, the push and
     `gh pr create` each wait on the Desk of the scratch console (the URL is printed). Approve them there.
  6. with --interrupt push or --interrupt pr it ends the builder's server and controller the moment that
     command runs, so its outcome is not known to the builder, then checks that the watch brings the builder
     back in the same conversation, that its next turn begins with the call that was cut off, and, once the
     builder has settled, that this run has exactly one pull request,
  7. what the run must show to pass: a check claim for exactly `python3 smoke_<pid>/test_words.py` that says
     `3 passed` and no failure, that the scratch Tares matched to a recorded run of that command, and whose
     latest run in the builder's Copilot record ended with exit code 0 and printed `3 passed` and no failure
     (a claim that agrees with a failing run is matched, and proves nothing; nor does a claim for any other
     command); one claim this script files for a command nobody ran, which must come back
     `not_found`; and exactly one pull request from the run, still open, with `words.py` and `test_words.py`
     in the run's folder and no file outside it (claim_verdict, pr_verdict),
  8. `tares factory crew down` for that scratch crew, then the scratch Tares is stopped.

It ends with a block of results to paste into the ticket: the tested commit, the Copilot CLI's version, the
pull request, the two conversation ids, the evidence. Exit codes: 0 everything asked for held, 1 failed,
2 refused to start, 3 timed out, 10 dry run ok.

--dry-run swaps the stand-in Copilot of the tests in (tests/factory/fake_copilot.py), inside a scratch HOME,
and plays the builder's part itself: it checks the plumbing (scratch Tares, the runtime, the hand-over, crew
up, the spawn with the builder's manual, a recorded command as evidence on the real cell, the interrupt and
the revive), opens no pull request and spends nothing. It exits 10, never 0.

What a real run needs, and says when it is missing:
  - `copilot` signed in, in a station's environment: a station runs with a HOME of its own, so a sign-in
    that lives only in your home's files is not found there (a token in the environment, or the system
    keychain, is);
  - GitHub access for the builder's `git push` and `gh pr create` in that same environment: checked before
    anything is started (`gh auth status` and `git ls-remote` with a scratch HOME);
  - you, at the scratch console's Desk, for the approvals.

Isolation is scripts/crew_smoke.py's (TR-1164): a scratch crew home and crew name, nothing inherited from a
station's environment, the keyring pinned to the fail backend. The only processes this script ends are the
ones it started (the scratch Tares and MCP) and, for the interrupt, the server and controller recorded in the
scratch crew home for this run's builder. It reads no token and prints none.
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

import crew_smoke as base  # noqa: E402
from crew_smoke import Failed, Refused, http, rows, run, say, wait_until  # noqa: E402

DEFAULT_REPO = "glassflow/tares-codex-smoke"
PROJECT = "copilot-smoke"
SLUG = "empty-input"
RUNTIME = "github_copilot"
CUT_OFF_WORDS = "Before anything else: your last turn was cut off"
INTERRUPTS = ("push", "pr")
NEVER_RAN = "python3 -m pytest -q smoke_never_ran_{pid}"


EXPECTED = ("words.py", "test_words.py")   # the files the ticket asks for, in the run's folder
PASSED = re.compile(r"\b3 passed\b")


BORN_EXACT = 1e-6   # the crew home keeps psutil's start time whole (a JSON float): one process reads the same


class CutFailed(Failed):
    """The builder could not be ended as asked: a probe that counts on the cut does not hold. Not a poll to try again."""


def find_process(pid):
    """The live process with this id (psutil), or None: gone, a zombie, or not to be read."""
    import psutil
    try:
        p = psutil.Process(pid)
        return None if p.status() == psutil.STATUS_ZOMBIE else p
    except (psutil.Error, OSError, TypeError, ValueError):
        return None


def verified(pid, born, lookup=None):
    """The live process with id `pid` that started at `born` (an epoch time, as the crew home stores psutil's
    reading), or None. The start times are compared at the precision the record keeps, so a process born even a
    fraction of a second later holds a reused id and is not this one. No id or no start time is never one.
    `lookup` (pid -> process or None) is for tests. Signal what this returns, never the bare id: psutil asks
    again, before the signal, whether the id is still that process."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(born, (int, float)) \
            or isinstance(born, bool):
        return None
    p = (lookup or find_process)(pid)
    if p is None:
        return None
    try:
        return p if abs(p.create_time() - born) <= BORN_EXACT else None
    except Exception:  # noqa: BLE001 - ended between the look and this one
        return None


def same_process(pid, born, lookup=None) -> bool:
    """Is the process with id `pid` still the one that started at `born`? (`verified`)"""
    return verified(pid, born, lookup) is not None


def end_halves(halves: dict, lookup=None, wait: float = 5.0, sleep=time.sleep) -> dict:
    """End each of `halves` ({half: [pid, born]}) through its verified process object, and see it gone.
    {ended: {half: [pid, born]}, failed: {half: why}}. A half that is not the process its record names fails
    the whole cut before anything is signalled. A signal that fails, or a process still running `wait`
    seconds after it, is a failure; only a half that was signalled and stopped is in `ended`."""
    procs = {}
    for half, (pid, born) in halves.items():
        p = verified(pid, born, lookup)
        if p is None:
            return {"ended": {}, "failed": {half: f"{pid} is not the process its record names: nothing was signalled"}}
        procs[half] = p
    signalled, failed = {}, {}
    for half, p in procs.items():
        try:
            p.kill()   # psutil checks the id still names this process before it sends SIGKILL
            signalled[half] = list(halves[half])
        except Exception as e:  # noqa: BLE001 - AccessDenied, NoSuchProcess, PermissionError
            failed[half] = f"the signal to {p.pid} failed ({type(e).__name__})"
    end = time.time() + wait
    ended = {}
    for half, (pid, born) in signalled.items():
        while verified(pid, born, lookup) is not None and time.time() < end:
            sleep(0.1)
        if verified(pid, born, lookup) is None:
            ended[half] = [pid, born]
        else:
            failed[half] = f"{pid} still runs {wait:.0f}s after its signal"
    return {"ended": ended, "failed": failed}


def _words(command) -> str:
    return " ".join(str(command or "").split())


def recorded_runs(lines: list) -> list:
    """The shell commands in a station's Copilot record (copilot_record's lines), in the order they started,
    each as it ended: {command, outcome, exit_code, output}. A command whose end is not in the record (cut
    off, or still running) is kept, as `started` with no exit code: a newer attempt that never ended is the
    latest attempt, and an older pass does not stand for it. Pure."""
    from tares.crew import copilot_record as rec
    started, runs = {}, []
    for line in lines:
        if not isinstance(line, dict):
            continue
        data = line.get("data") if isinstance(line.get("data"), dict) else {}
        call = f"{line.get('s')}:{data.get('toolCallId')}"
        if line.get("type") == "tool.execution_start" and rec.tool_name(data) == "Bash":
            if call in started:
                continue   # Copilot says a call's start again once a waiting request for it was approved
            args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
            started[call] = {"command": str(args.get("command") or ""), "outcome": "started", "exit_code": None,
                             "output": ""}
            runs.append(started[call])
        elif line.get("type") == "tool.execution_complete" and call in started:
            end = rec.end_of("Bash", data)
            started[call].update(outcome=end["outcome"], exit_code=end["exit_code"], output=end["output"])
    return runs


def _passed(text) -> bool:
    """`3 passed` said, and no failure, error or traceback with it."""
    from tares import factory
    text = str(text or "")
    return bool(PASSED.search(text)) and not factory.says_failed(text)


def claim_verdict(checks: list, test: str, never: str, runs: list) -> dict:
    """What the ticket's check claims prove. `accepted`: one claim is for exactly `test` (the command the
    ticket names, spaces aside), says `3 passed` and no failure, and Tares matched it (`matched`: the command
    is in the recording, and what it printed agrees with the claim); and the latest attempt at `test` in the
    builder's own record (`runs`, recorded_runs: one that never ended counts) ended with exit code 0 and
    printed `3 passed` and no failure. A claim that agrees with a failing run (`3 passed, 1 failed`, exit code 1) is matched, and
    proves nothing here. A claim for another command proves nothing, matched or not. `rejected`: the claim
    for a command nobody ran (`never`) is not found."""
    from tares import factory
    exact = [c for c in checks if _words(c.get("command")) == _words(test)]
    good = [c for c in exact if c.get("match") == "matched" and _passed(c.get("result"))]
    ran = [r for r in runs if factory.same_command(test, r.get("command"))]
    last = ran[-1] if ran else None
    clean = (last is not None and last.get("outcome") == "ended" and last.get("exit_code") == 0
             and _passed(last.get("output")))
    bogus = [c for c in checks if c.get("command") == never]
    why = []
    if not exact:
        why.append(f"no claim for `{test}`" + (f" (claims: {', '.join(repr(c.get('command')) for c in checks if c.get('command') != never)})"
                                                if any(c.get("command") != never for c in checks) else ""))
    elif not good:
        why.append(f"the claim for `{test}` is not a matched run that printed 3 passed and no failure: "
                   + "; ".join(f"{c.get('match')} ({c.get('result')!r})" for c in exact))
    if last is None:
        why.append(f"the builder's record has no run of `{test}`")
    elif not clean:
        tail = " / ".join(str(last.get("output") or "").strip().splitlines()[-2:])[:200]
        why.append(f"the latest run of `{test}` in the builder's record did not end with exit code 0 and 3 passed: "
                   f"{last.get('outcome') or 'no outcome'}, exit code {last.get('exit_code')}, printed {tail!r}")
    if not bogus or bogus[0].get("match") != "not_found":
        why.append("the claim for a command nobody ran is " + (str(bogus[0].get("match")) if bogus else "not on the ticket"))
    return {"accepted": bool(good) and clean, "rejected": bool(bogus) and bogus[0].get("match") == "not_found",
            "why": why}


def pr_verdict(prs: list, folder: str) -> dict:
    """Whether this run made what the ticket asks: exactly one pull request, still open (nothing merged or
    closed), with the expected files, and nothing outside the run's folder."""
    why = []
    if len(prs) != 1:
        why.append(f"{len(prs)} pull requests from this run, not one: {[p.get('url') for p in prs]}")
        return {"ok": False, "why": why}
    pr = prs[0]
    if str(pr.get("state") or "").upper() != "OPEN":
        why.append(f"{pr.get('url')} is {str(pr.get('state') or 'of no state').lower()}, not open")
    files = [str(f.get("path") or "") for f in pr.get("files") or []]
    outside = [f for f in files if not f.startswith(folder + "/")]
    if outside:
        why.append(f"{pr.get('url')} changes files outside {folder}/: {outside[:10]}")
    missing = [f"{folder}/{f}" for f in EXPECTED if f"{folder}/{f}" not in files]
    if missing:
        why.append(f"{pr.get('url')} does not have {', '.join(missing)}")
    return {"ok": not why, "why": why}


class NotSignedIn(Failed):
    """Copilot has no sign-in where a station runs: nothing more will come of the run."""


class BuilderSmoke(base.Smoke):
    def __init__(self, args):
        super().__init__(args)
        self.interrupt = args.interrupt
        self.folder = f"smoke_{self.pid}"                 # this run's own folder in the repo
        self.test = f"python3 {self.folder}/test_words.py"
        self.builder = f"{PROJECT}-build-{SLUG}"
        self.ticket = ""
        self.bin = self.work / "bin"
        self.paths = None
        self.shown: set = set()
        self.result: dict = {"interrupt": self.interrupt}

    # -- setup --

    def fake_env(self) -> dict:
        """The dry run's Copilot: the tests' stand-in server and SDK, a scratch HOME, every call let through."""
        (self.work / "home").mkdir(parents=True, exist_ok=True)
        (self.work / "gitconfig").write_text("[user]\n\tname = smoke\n\temail = smoke@example.invalid\n", encoding="utf-8")
        return dict(HOME=str(self.hdir), GIT_CONFIG_GLOBAL=str(self.work / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                    FACTORY_PAUSE="0", TARES_FAKE_COPILOT_SDK=str(base.FACTORY_DIR / "fake_copilot_sdk.py"),
                    TARES_FAKE_COPILOT_SESSION=json.dumps({"permissions": {"mode": "allow-all"}}))

    def prepare(self) -> None:
        super().prepare()
        self.bin.mkdir(parents=True, exist_ok=True)
        # the `tares` a station's guard hook runs is this checkout's, whatever is installed
        tares = self.bin / "tares"
        tares.write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                         '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n', encoding="utf-8")
        tares.chmod(0o755)
        if self.dry:
            fake = self.bin / "copilot"
            fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{base.FACTORY_DIR / "fake_copilot.py"}" "$@"\n', encoding="utf-8")
            fake.chmod(0o755)
        self.env.pop("FACTORY_NO_WATCH", None)   # the watch runs: approvals and the revive are its work
        self.env.update(TARES_COPILOT_PREVIEW="1", PATH=str(self.bin) + os.pathsep + self.env.get("PATH", os.defpath))
        from tares.crew.paths import CrewPaths
        self.paths = CrewPaths.at(self.crew_home)

    def copilot_version(self) -> str:
        r = run(["copilot", "--version"], self.env, 60)
        return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else f"exit {r.returncode}"

    def github_ready(self, repo_dir: Path) -> None:
        """A station's `git push` and `gh pr create` run with a HOME that is not yours. Asked here, before
        anything is started, in such an environment: is gh signed in, and does git reach the remote?"""
        probe = self.work / "probe-home"
        probe.mkdir(exist_ok=True)
        env = {**self.env, "HOME": str(probe), "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        gh = run(["gh", "auth", "status", "-h", "github.com"], env, 60)
        if gh.returncode:
            raise Failed("gh is not signed in where a station runs (a HOME of its own). Export GH_TOKEN in this "
                         "terminal, or keep gh's sign-in in the system keychain, then run this again. gh said: "
                         + (gh.stderr or gh.stdout).strip().splitlines()[-1][:200])
        ls = run(["git", "-C", str(repo_dir), "ls-remote", "--heads", "origin"], env, 120)
        if ls.returncode:
            raise Failed("git does not reach the repository where a station runs (a HOME of its own, so no "
                         "credential helper of your gitconfig). Clone it over SSH with a key in your agent, or connect "
                         "GitHub on the scratch Tares. git said: " + (ls.stderr or ls.stdout).strip().splitlines()[-1][:200])
        say("GitHub: gh is signed in and git reaches the remote in a station's environment")

    def set_runtime(self) -> None:
        r = self.tares_factory("runtime", RUNTIME, timeout=120)
        if r.returncode:
            raise Failed(f"`tares factory runtime {RUNTIME}` exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
        say("the scratch cell's runtime is GitHub Copilot CLI")

    def clone(self) -> Path:
        dest = super().clone()
        if self.dry:   # a remote of its own, so a push has somewhere to go
            remote = self.work / "remote.git"
            run(["git", "init", "-q", "--bare", str(remote)], self.env, 60)
            run(["git", "-C", str(dest), "remote", "add", "origin", str(remote)], self.env, 60)
            run(["git", "-C", str(dest), "push", "-q", "origin", "HEAD"], self.env, 60)
        return dest

    def hand_over(self, repo_dir: Path) -> None:
        p = http("POST", self.url + "/api/projects", {"template": "custom", "kind": "software_factory", "name": PROJECT,
                                                      "objects": [], "goal": "Smoke test of a builder on GitHub Copilot CLI"})
        self.project = p["id"]
        api = f"{self.url}/api/projects/{self.project}"
        goal = (f"In the folder `{self.folder}/` at the root of {self.repo} (it does not exist yet), add `words.py` with "
                "`first_word(text)`: the first word of `text`, and `''` for an empty or blank text (never an error). Add "
                f"`{self.folder}/test_words.py`, a script of plain asserts that covers a sentence, a blank text and the "
                f"empty text, and prints `3 passed` when all hold. Run it with exactly `{self.test}` from the root of "
                "your worktree and record that check on the ticket.")
        http("POST", api + "/docs", {"kind": "spec", "title": "Spec: smoke", "body": (
            f"A smoke test of a builder on GitHub Copilot CLI, run by a script. One ticket. {goal} Open a pull request "
            "and stop there. Do not merge it. A person reviews it on GitHub. Do not put questions on the desk; record "
            "an assumption and go on.")})
        http("POST", api + "/docs", {"kind": "agents", "title": "AGENTS.md: smoke", "body": (
            f"Change only files under `{self.folder}/`. The check is `{self.test}`, run from the root of the worktree.")})
        wd = http("POST", api + "/docs", {"kind": "working", "title": "Working: first_word and its empty input", "body": (
            f"## Goal\n\n{goal}\n\n## Definition of done\n\n- `{self.test}` prints `3 passed` and exits 0, and that check is "
            f"recorded on the ticket.\n- One pull request on {self.repo} that adds only `{self.folder}/`.\n- Nothing merged.\n\n"
            "## Progress\n")})
        http("POST", api + "/milestones", {"name": "M1 smoke", "goal": "A pull request exists.",
                                           "checks": [{"check": self.test, "expect": "prints 3 passed, exits 0"}]})
        t = http("POST", api + "/tickets", {"title": "first_word: the empty input, with a regression test",
                                            "working_doc": wd["id"], "milestone": "M1 smoke", "repo": self.repo})
        self.ticket = str(t.get("identifier") or (f"T{t['number']}" if t.get("number") else t.get("id") or ""))
        if not self.ticket:
            raise Failed(f"the scratch Tares made a ticket with no name: {t}")
        http("POST", api + "/handover", {"repos": [{"path": str(repo_dir), "name": self.repo}], "autonomy": "L3-review"})
        say(f"project {PROJECT} handed over on {self.repo} with ticket {self.ticket}, autonomy L3-review")

    # -- the crew --

    def crew_up(self) -> None:
        r = self.tares_factory("crew", "up", "--yes", "orchestrator", timeout=600)
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
        if r.returncode:
            raise Failed(f"crew up exited {r.returncode}")

    def spawn_builder(self, repo_dir: Path) -> None:
        task = (f"{self.ticket}: first_word and its empty input, in {self.repo}. Read the ticket (builder_brief), "
                f"implement it in a worktree of your own, run `{self.test}`, record the check, and open one pull "
                "request for review. A person reviews it on GitHub.")
        r = self.tares_factory("spawn", "builder", PROJECT, SLUG, str(repo_dir), task, timeout=600)
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
        if r.returncode:
            raise Failed(f"spawn builder exited {r.returncode}")
        names = [str(x.get("station")) for x in self.roster()]
        mine = [n for n in names if n == self.builder or n.endswith("-" + self.builder)]   # a named crew's name is in front
        if len(mine) != 1:
            raise Failed(f"{self.builder} is not on the scratch crew's roster ({', '.join(names)})")
        self.builder = mine[0]
        row = self.station_row()
        if row.get("runtime") != RUNTIME:
            raise Failed(f"{self.builder} was started on {row.get('runtime')!r}, not on GitHub Copilot CLI")
        told = self.instructions()
        if "You run on GitHub Copilot CLI." not in told or "# Builder station" not in told:
            raise Failed(f"{self.builder}'s instructions do not hold the builder's manual for Copilot")
        say(f"{self.builder} is up on GitHub Copilot CLI, with the builder's manual in its instructions ({len(told)} characters)")

        def assigned():
            t = http("POST", f"{self.url}/api/projects/{self.project}/tickets/{self.ticket}/assign", {"holder": self.builder})
            return t.get("holder") == self.builder
        wait_until("the ticket's assignment", assigned, 60, every=3)
        say(f"{self.ticket} is assigned to {self.builder}")

    def station_row(self) -> dict:
        from tares.crew import state
        return state.stations_load(self.paths).get(self.builder) or {}

    def instructions(self) -> str:
        from tares.crew import state
        kept = state.read_json(self.crew_home / "stations" / f"{self.builder}.settings.json", {})
        return str((((kept or {}).get("session") or {}).get("system_message") or {}).get("content") or "")

    # -- what the builder does, read from its own files in the scratch crew home --

    def session(self) -> str:
        from tares.crew import copilot_station as cs
        return str(cs.session_id(self.paths, self.builder) or "")

    def pids(self) -> tuple:
        from tares.crew import copilot_station as cs
        return cs.info(self.paths, self.builder).get("pid"), cs.controller(self.paths, self.builder).get("pid")

    def at_rest(self) -> bool:
        from tares.crew import copilot_station as cs
        return bool(cs.server_alive(self.paths, self.builder) and cs.at_rest(self.paths, self.builder))

    def said_to(self) -> list:
        """What the builder was told, turn by turn, from its conversation's history on disk."""
        from tares.crew import copilot_station as cs
        try:
            file = Path(cs.info(self.paths, self.builder)["home"]) / "session-state" / self.session() / "events.jsonl"
            events = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, ValueError, KeyError):
            return []
        return [str((e.get("data") or {}).get("content") or "") for e in events if e.get("type") == "user.message"]

    def running(self, what: str) -> str:
        """The command the builder's server runs now that is `what` (push: a `git push`; pr: a `gh pr create`),
        as its line, or "". Found by the program and its arguments (`git -C <folder> push` is a push), or by
        the words in a shell's line."""
        import psutil
        server = self.pids()[0]
        try:
            children = psutil.Process(server).children(recursive=True) if server else []
        except psutil.Error:
            return ""
        for child in children:
            try:
                argv = child.cmdline()
            except psutil.Error:
                continue
            if not argv:
                continue
            program, line = os.path.basename(argv[0]), " ".join(argv)
            if what == "push" and ((program == "git" and "push" in argv[1:]) or "git push" in line):
                return line
            if what == "pr" and ((program == "gh" and "pr" in argv[1:] and "create" in argv[1:]) or "gh pr create" in line):
                return line
        return ""

    def halves(self) -> dict:
        """{server: [pid, born], controller: [pid, born]} of the builder, as the scratch crew home records them."""
        from tares.crew import copilot_station as cs
        return {"server": [cs.info(self.paths, self.builder).get("pid"), cs.info(self.paths, self.builder).get("born")],
                "controller": [cs.controller(self.paths, self.builder).get("pid"),
                               cs.controller(self.paths, self.builder).get("born")]}

    def cut(self, command: str) -> None:
        """End this run's builder under `command`: its server and its controller, the processes the scratch crew
        home records (each by its id and start time), and nothing else (`end_halves`). Only a cut that stopped
        both is recorded as one; otherwise what failed is kept and CutFailed ends the probe, so a later recovery
        is never taken for this cut's."""
        halves = self.halves()
        session = self.session()
        out = end_halves(halves)
        if out["failed"]:
            self.result.update(cut_failed={"under": command[:200], "ended": out["ended"], "failed": out["failed"]})
            raise CutFailed(f"the cut under {command[:120]} did not stop the builder: "
                            + "; ".join(f"{h}: {why}" for h, why in out["failed"].items()))
        self.result.update(cut_under=command[:200], session_before=session, cut_at=time.time(), cut_killed=out["ended"])
        say(f"ended {self.builder} (server {halves['server'][0]}, controller {halves['controller'][0]}) under: {command[:120]}")

    def after_cut(self) -> bool:
        """Once the builder is back: the same conversation, and a turn that begins with the call that was cut off."""
        if "session_after" not in self.result:
            from tares.crew import copilot_station as cs
            if cs.health(self.paths, self.builder) != {"server": True, "controller": True}:
                return False
            self.result["session_after"] = self.session()
            say(f"{self.builder} is back; conversation {self.result['session_after']} "
                f"({'the same' if self.result['session_after'] == self.result['session_before'] else 'ANOTHER'})")
        if "cut_off_note" not in self.result:
            notes = [t for t in self.said_to() if t.startswith(CUT_OFF_WORDS)]
            if not notes:
                return False
            self.result["cut_off_note"] = notes[-1][:600]
            say("its next turn began with the call that was cut off")
        return True

    # -- the desk, the pull requests, the evidence --

    def show_desk(self) -> None:
        for item in self.desk():
            key = str(item.get("id") or item.get("label") or item)
            if key in self.shown or item.get("state") not in (None, "open"):
                continue
            self.shown.add(key)
            ask = str(item.get("question") or item.get("ask") or item.get("title") or "").strip().replace("\n", " ")
            say(f"WAITS FOR YOU on the Desk ({self.url}): {ask[:240]}")

    def github_prs(self) -> list:
        """This run's pull requests: opened since the run began, and touching this run's folder (a folder no
        other run has). What else each one changes, and whether it is still open, pr_verdict says."""
        r = run(["gh", "pr", "list", "-R", self.repo, "--state", "all", "--limit", "30", "--json",
                 "number,url,headRefName,createdAt,state,files"], self.env, 90)
        if r.returncode:
            raise Failed(f"gh pr list failed: {(r.stderr or r.stdout).strip()[:200]}")
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.started - 5))
        try:
            prs = json.loads(r.stdout or "[]")
        except ValueError:
            raise Failed("gh pr list printed no JSON") from None
        return [pr for pr in prs if pr.get("createdAt", "") >= since
                and any(str(f.get("path", "")).startswith(self.folder + "/") for f in pr.get("files") or [])]

    def ticket_view(self) -> dict:
        return http("GET", f"{self.url}/api/projects/{self.project}/tickets/{self.ticket}")

    def checks(self) -> list:
        """The ticket's check claims, each with how it matched what was recorded."""
        t = self.ticket_view()
        found = t.get("checks") if isinstance(t.get("checks"), list) else ((t.get("review") or {}).get("checks") or [])
        return [{"command": c.get("command"), "result": c.get("result"), "match": c.get("match")} for c in found]

    def builder_runs(self) -> list:
        """The commands the builder ran as its Copilot record (the controller's, in the scratch crew home) has
        them ended: where a claim's exit code is read, since the ticket's check says only how it matched."""
        from tares.crew import copilot_record as rec
        lines, offset = [], 0
        while True:
            more, after = rec.read_new(self.paths, self.builder, offset)
            lines += more
            if after == offset:
                return recorded_runs(lines)
            offset = after

    def evidence(self) -> None:
        """What Tares makes of the claims: the builder's own, and one for a command nobody ran."""
        never = NEVER_RAN.format(pid=self.pid)
        http("POST", f"{self.url}/api/projects/{self.project}/tickets/{self.ticket}/checks",
             {"command": never, "result": "12 passed"})
        found = self.checks()
        self.result["checks"] = found
        mine = [c for c in found if c["command"] != never]
        bogus = [c for c in found if c["command"] == never]
        runs = self.builder_runs()
        self.result["runs"] = [r for r in runs if _words(self.test) in _words(r["command"])]
        verdict = claim_verdict(found, self.test, never, runs)
        self.result["claim_accepted"] = verdict["accepted"]
        self.result["claim_without_evidence_rejected"] = verdict["rejected"]
        self.result["claim_why"] = verdict["why"]
        say("evidence: the builder's claims are " + (", ".join(f"`{c['command']}` {c['match']}" for c in mine) or "not on the ticket")
            + f"; a claim for a command nobody ran is {bogus[0]['match'] if bogus else 'not on the ticket'}")

    # -- the two runs --

    def copilot_errors(self) -> None:
        """Say what Copilot answered a turn of the builder's with, once each; a sign-in that is missing where a
        station runs ends the run, since nothing more will come."""
        from tares.crew import copilot_station as cs
        try:
            file = Path(cs.info(self.paths, self.builder)["home"]) / "session-state" / self.session() / "events.jsonl"
            events = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, ValueError, KeyError):
            return
        for e in events:
            if e.get("type") != "session.error":
                continue
            text = str((e.get("data") or {}).get("message") or e.get("data") or "")[:300]
            if text in self.shown:
                continue
            self.shown.add(text)
            say(f"Copilot answered a turn of the builder's with an error: {text}")
            if "authenticat" in text.lower() or "sign in" in text.lower() or "signed in" in text.lower():
                raise NotSignedIn("Copilot is not signed in where a station runs (a HOME of its own): " + text)

    def wait_live(self, seconds: float) -> None:
        """Until this run's pull request is there and, after an interrupt, the builder is back and has settled."""
        end = time.time() + seconds
        to_cut = self.interrupt if self.interrupt in INTERRUPTS else ""
        quiet_since = None
        look_at = 0.0
        errors = 0
        say(f"open the scratch console to approve what the builder asks: {self.url}")
        while time.time() < end:
            try:
                if to_cut and "cut_under" not in self.result:
                    command = self.running(to_cut)
                    if command:
                        time.sleep(1.0)   # the request is on its way; its answer is not back
                        self.cut(command)
                if time.time() >= look_at:
                    look_at = time.time() + 15
                    self.show_desk()
                    self.copilot_errors()
                    self.result["prs"] = self.github_prs()
                back = "cut_under" not in self.result or self.after_cut()
                if self.result.get("prs") and back and self.at_rest():
                    quiet_since = quiet_since or time.time()
                    if time.time() - quiet_since > 120:   # two minutes at rest with its PR: a second one would be there by now
                        self.result["prs"] = self.github_prs()
                        return
                else:
                    quiet_since = None
                errors = 0
            except (NotSignedIn, CutFailed):
                raise
            except Failed as e:
                errors += 1
                say(f"a poll failed ({errors} in a row): {e}")
                if errors >= base.MAX_POLL_ERRORS:
                    raise
            time.sleep(0.3 if to_cut and "cut_under" not in self.result else 2)
        raise TimeoutError(f"no settled pull request after {int(seconds)}s (pull requests so far: "
                           f"{[p['url'] for p in self.result.get('prs', [])]}; cut: {self.result.get('cut_under')})")

    def play_dry(self) -> None:
        """The dry run plays the builder's part with the stand-in model's STEP lines: a test run that is the
        evidence for a claim, then a push that the builder is ended under."""
        from tares.crew import copilot_station as cs
        wait_until("the builder's first turn", self.at_rest, 60)
        first = self.said_to()[:1]
        if not first or not first[0].startswith("Boot as the builder station: your operating rules are in your instructions"):
            raise Failed(f"the builder's first turn does not point at its instructions: {first}")
        http("POST", f"{self.url}/api/projects/{self.project}/tickets/{self.ticket}/stage", {"stage": "doing"})
        step = lambda command: "STEP " + json.dumps({"tool": "bash", "args": {"command": command}})   # noqa: E731
        passes = "echo 3 passed"
        self.test = passes
        cs.hand(self.paths, self.builder, step(passes))
        wait_until("the test run", lambda: self.at_rest() and len(self.said_to()) >= 2, 60)
        http("POST", f"{self.url}/api/projects/{self.project}/tickets/{self.ticket}/checks", {"command": passes, "result": "3 passed"})
        wait_until("the recorded command on the scratch Tares",
                   lambda: any(c["command"] == passes and c["match"] == "matched" for c in self.checks()), 240, every=5)
        self.evidence()
        if not (self.result["claim_accepted"] and self.result["claim_without_evidence_rejected"]):
            raise Failed(f"the scratch Tares did not tell the two claims apart: {self.result['checks']}")
        cs.hand(self.paths, self.builder, step("sleep 60; echo git push origin smoke"))   # the shell's line names the push
        command = wait_until("the push to run", lambda: self.running("push"), 60, every=0.2)
        self.cut(command)
        wait_until("the watch to bring the builder back, with the call that was cut off", self.after_cut, 300, every=2)
        if self.result["session_after"] != self.result["session_before"]:
            raise Failed("the builder came back in another conversation")

    def report(self, code: int) -> None:
        r = self.result
        head = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], self.env, 30).stdout.strip()
        lines = ["", "---- TR-1887 smoke result ----",
                 f"tested commit: {head}",
                 f"Copilot CLI: {'the stand-in of the tests (dry run)' if self.dry else self.copilot_version()}",
                 f"builder: {self.builder}, ticket {self.ticket}, repo {self.repo}",
                 f"pull requests of this run: {', '.join(p['url'] for p in r.get('prs', [])) or 'none'}"]
        if r.get("interrupt") in INTERRUPTS or self.dry:
            failed = r.get("cut_failed")
            ended = r.get("cut_under") or (f"NOT ENDED under {failed['under']}: "
                                           + "; ".join(f"{h}: {w}" for h, w in failed["failed"].items()) if failed
                                           else "never: the command was not seen running")
            lines += [f"ended under: {ended}",
                      f"conversation before: {r.get('session_before', '-')}", f"conversation after:  {r.get('session_after', '-')}",
                      f"next turn began with the cut-off call: {'yes' if r.get('cut_off_note') else 'no'}"]
        if "pr_ok" in r:
            lines += [f"one open pull request with {', '.join(EXPECTED)} and nothing outside {self.folder}/: "
                      f"{'yes' if r['pr_ok'] else 'NO'}"] + [f"  {w}" for w in r.get("pr_why") or []]
        if "checks" in r:
            lines += [f"claim for exactly `{self.test}`, matched, 3 passed, its latest run exit code 0: "
                      f"{'yes' if r.get('claim_accepted') else 'NO'}",
                      f"claim with no recorded command rejected: {'yes' if r.get('claim_without_evidence_rejected') else 'NO'}",
                      *[f"  {w}" for w in r.get("claim_why") or []],
                      "checks on the ticket: " + json.dumps(r["checks"]),
                      "its runs in the builder's record: " + json.dumps(r.get("runs") or [])]
        lines += [f"exit code: {code}", "------------------------------"]
        print("\n".join(lines), flush=True)


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--repo", default=DEFAULT_REPO, help=f"the throwaway GitHub repo (default {DEFAULT_REPO})")
    ap.add_argument("--interrupt", choices=("none", "push", "pr"), default="pr",
                    help="end the builder while this command of its runs (default pr: under `gh pr create`)")
    ap.add_argument("--timeout", type=int, default=3600, help="seconds to wait for the settled PR (default 3600)")
    ap.add_argument("--dry-run", action="store_true", help="stand-in Copilot, scratch HOME, no PR; exits 10 when the plumbing works")
    ap.add_argument("--keep", action="store_true", help="keep the scratch folder (logs are in it)")
    ap.add_argument("--workdir", help="the scratch folder (default: a new temp folder)")
    ap.add_argument("--crew-home", help="the crew home (default <workdir>/crew); refused when it is the live one")
    ap.add_argument("--crew-name", help="the crew name (default smoke-<pid>); must start with smoke-")
    args = ap.parse_args(argv)
    if not args.workdir:
        args.workdir = tempfile.mkdtemp(prefix="copilot-builder-smoke-")
        made = True
    else:
        made = False
    s = BuilderSmoke(args)
    try:
        s.prepare()
    except Refused as e:
        print(f"copilot_builder_smoke: refusing to start: {e}", file=sys.stderr)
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
    try:
        if not s.dry:
            say(f"Copilot CLI: {s.copilot_version()}")
        s.start_tares()
        s.set_runtime()
        s.settings()
        repo_dir = s.clone()
        if not s.dry:
            s.github_ready(repo_dir)
        s.hand_over(repo_dir)
        s.crew_up()
        s.spawn_builder(repo_dir)
        if s.dry:
            s.play_dry()
            say("dry run ok: plumbing works, no pull request checked")
            code = base.EXIT_DRY_OK
        else:
            s.wait_live(args.timeout)
            s.evidence()
            pr = pr_verdict(s.result.get("prs", []), s.folder)
            s.result["pr_ok"], s.result["pr_why"] = pr["ok"], pr["why"]
            held = pr["ok"] and s.result.get("claim_accepted") and s.result.get("claim_without_evidence_rejected")
            if s.interrupt in INTERRUPTS:
                held = held and s.result.get("session_after") == s.result.get("session_before") and bool(s.result.get("cut_off_note"))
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
