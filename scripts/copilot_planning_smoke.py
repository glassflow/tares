#!/usr/bin/env python3
"""Smoke run of planning on a real GitHub Copilot CLI, from `tares factory spec` to the crew (TR-1888).

Run it by hand, from a terminal where `copilot` is signed in. It builds a throwaway crew end to end:

  1. a scratch Tares (its own port, data dir and MCP endpoint, auth off, never the hosted cell) with the
     runtime slot set to GitHub Copilot CLI,
  2. a clone of a throwaway GitHub repo (default glassflow/tares-codex-smoke) in the scratch folder,
  3. `tares factory crew up --yes orchestrator` with a scratch crew home and a crew called smoke-<pid>,
  4. `tares factory spec --project <name> "<idea>"` in that clone, in this terminal: your own Copilot opens,
     interviews you, writes the spec, the milestones and the tickets with their dependencies into a project
     on the scratch Tares, and asks whether to hand it to the crew. Say yes, then leave Copilot (/exit),
  5. it reads the scratch Tares: the project and its tickets, which of them are ready and which wait on
     another, the hand-over with the repo's folder, and the project in the list the crew works from. It
     checks that the running crew was left alone: the orchestrator has the conversation, the server and
     the controller it had,
  6. with --wake it hands the orchestrator the hand-over message as its next turn (`tares factory
     restart orchestrator "<message>"`, what the spec manual tells the person on Copilot) and checks that
     it arrived in the same conversation. Off by default on a real Copilot: an orchestrator on Copilot has
     no manual of its own yet (TR-1889), so what it does with the message is not part of this test,
  7. `tares factory crew down` for that scratch crew, then the scratch Tares is stopped.

It ends with a block of results to paste into the ticket. Exit codes: 0 everything asked for held, 1 failed,
2 refused to start, 3 timed out, 10 dry run ok.

--dry-run swaps the stand-in Copilot of the tests in (tests/factory/fake_copilot.py) for the station and for
the sign-in that is asked, inside a scratch HOME, and plays the planning session's part itself: started by
the real `tares factory spec`, it reads the manual and the MCP server it was given and plans a two-ticket
project through the real Tares MCP tools, the second ticket waiting on the first, and hands it over. The dry
run then also hands the orchestrator its turn, and opens `tares factory session <project>` to take the
project back from the crew. It checks the plumbing, spends nothing, and exits 10, never 0.

What a real run needs, and says when it is missing:
  - `copilot` signed in as you: the planning session is your own Copilot, with your own home;
  - `gh` signed in, for the clone;
  - a sign-in the scratch crew's orchestrator finds: a station runs with a home of its own, so a sign-in kept
    only in your home's files is not found there, and `crew up` refuses to start it (a GitHub token in this
    terminal's environment is found, e.g. `export GH_TOKEN="$(gh auth token)"`, or the system keychain).

Isolation is scripts/crew_smoke.py's (TR-1164), as for scripts/copilot_builder_smoke.py, which this script
builds on and does not change. It reads no token and prints none.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

PROJECT = "copilot-plan-smoke"
IDEA = "Add multiply(a, b) and test it"
SESSION_LOG = "SMOKE_PLANNING_LOG"     # the stand-in session's own record, one JSON line a call
SPEC_OPENING = "You run on GitHub Copilot CLI as the person's own planning session"
SESSION_OPENING = "You run on GitHub Copilot CLI as the person's own project session"


# ---------------------------------------------------------------------------------------------
# the dry run's planning session: what `copilot` is for a call that is neither --version nor --headless


def mcp_call(server: dict, tool: str, arguments: dict) -> str:
    """One tool call to the MCP server Copilot was told of, with the headers it was told to send; its text."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    req = urllib.request.Request(server["url"], data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(server.get("headers") or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read().decode("utf-8", "replace")
    if not raw.lstrip().startswith("{"):   # an event stream: the answer is its last data line
        raw = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")][-1]
    result = json.loads(raw).get("result") or {}
    return "".join(str(c.get("text") or "") for c in result.get("content") or [])


def stand_in(argv: list) -> int:
    """The planning session of a dry run, started by `tares factory spec` or `session` as Copilot is: it has
    no model, so it does what the manual asks of one by rote, through the tools it was given."""
    def after(name):
        return argv[argv.index(name) + 1] if name in argv else ""
    log = open(os.environ[SESSION_LOG], "a", encoding="utf-8")

    def note(**row):
        log.write(json.dumps(row) + "\n")
        log.flush()
    dirs = [d for d in os.environ.get("COPILOT_CUSTOM_INSTRUCTIONS_DIRS", "").split(",") if d]
    manual = Path(dirs[0], "AGENTS.md").read_text(encoding="utf-8") if dirs else ""
    config = json.loads(Path(after("--additional-mcp-config")[1:]).read_text(encoding="utf-8"))
    server = config["mcpServers"]["tares"]
    role = "spec" if manual.startswith(SPEC_OPENING) else "session" if manual.startswith(SESSION_OPENING) else "?"
    note(start=role, cwd=os.getcwd(), prompt=after("-p") or after("-i"), interactive="-i" in argv,
         allowed=[argv[i + 1] for i, a in enumerate(argv) if a == "--allow-tool"], manual=len(manual),
         headers=sorted(server.get("headers") or {}), project=os.environ.get("TARES_PROJECT", ""),
         takeover=os.environ.get("TARES_SESSION_TAKEOVER", ""), home=os.environ.get("HOME", ""))

    def call(tool, **arguments):
        text = mcp_call(server, tool, arguments)
        note(tool=tool, arguments=arguments, text=text)
        if text.startswith("error "):
            raise SystemExit(f"stand-in session: {tool} answered {text[:300]}")
        return text
    if role == "session":      # a project's own session: it reads its tickets with no project named
        call("list_tickets")
        return 0
    if role != "spec":
        raise SystemExit("stand-in session: the instructions hold no manual of a person's session")
    repo = os.environ.get("SMOKE_REPO_NAME", "")
    call("create_project", name=PROJECT, goal="Smoke test of planning on GitHub Copilot CLI")
    call("write_doc", kind="spec", title="Spec: multiply", project=PROJECT,
         body="A smoke test of planning on GitHub Copilot CLI, run by a script. Two tickets: multiply(a, b), "
              "then its test. Nothing is built by this run.")
    call("write_doc", kind="agents", title="AGENTS.md: multiply", project=PROJECT,
         body="Change only calc.py and test_calc.py. The check is `python3 test_calc.py`.")
    call("write_milestone", name="M1 multiply", goal="multiply(a, b) is there and tested.", project=PROJECT,
         checks=[{"check": "python3 test_calc.py", "expect": "prints ok, exits 0"}])
    first = json.loads(call("write_ticket", title="Add multiply(a, b) to calc.py", milestone="M1 multiply",
                            project=PROJECT, **({"repo": repo} if repo else {})))
    one = str(first["label"])
    call("write_ticket", title="Test multiply(a, b)", milestone="M1 multiply", depends_on=[one], project=PROJECT,
         **({"repo": repo} if repo else {}))
    call("hand_over", project=PROJECT, repos=[{"path": os.getcwd(), **({"name": repo} if repo else {})}])
    return 0


if "--stand-in-session" in sys.argv[1:2]:
    sys.exit(stand_in(sys.argv[2:]))

import copilot_builder_smoke as builder  # noqa: E402
import crew_smoke as base  # noqa: E402
from crew_smoke import Failed, Refused, http, rows, run, say, wait_until  # noqa: E402


class PlanningSmoke(builder.BuilderSmoke):
    def __init__(self, args):
        args.interrupt = "none"
        super().__init__(args)
        self.wake = args.wake or self.dry
        self.idea = args.idea
        self.log = self.work / "planning-session.jsonl"
        self.result = {}

    # -- setup --

    def prepare(self) -> None:
        super().prepare()
        if self.dry:   # one `copilot`: the tests' server for a station and the sign-in, this script for a session
            fake = self.bin / "copilot"
            fake.write_text('#!/bin/sh\ncase " $* " in\n  *" --headless "*|*" --version "*) exec '
                            f'"{sys.executable}" "{base.FACTORY_DIR / "fake_copilot.py"}" "$@" ;;\nesac\n'
                            f'exec "{sys.executable}" "{Path(__file__).resolve()}" --stand-in-session "$@"\n', encoding="utf-8")
            fake.chmod(0o755)
            self.env.update({SESSION_LOG: str(self.log), "SMOKE_REPO_NAME": self.repo})

    def crew_up(self) -> None:
        super().crew_up()
        mine = [str(x.get("station")) for x in self.roster() if x.get("role") == "orchestrator"]
        if len(mine) != 1:
            raise Failed(f"the scratch crew has no one orchestrator ({mine})")
        self.builder = mine[0]   # the station BuilderSmoke's readers (session, pids, at_rest, said_to) look at
        if self.station_row().get("runtime") != builder.RUNTIME:
            raise Failed(f"{self.builder} was started on {self.station_row().get('runtime')!r}, not on GitHub Copilot CLI")
        say(f"{self.builder} is up on GitHub Copilot CLI")

    def crew_as_it_is(self) -> tuple:
        return (self.session(), *self.pids(), self.station_row().get("runtime"))

    # -- the person's sessions --

    def person(self, argv: list, repo_dir: Path, typed: str | None = None) -> subprocess.CompletedProcess:
        """`tares factory <argv>` in the repo, as the person types it. A real run has this terminal: Copilot is
        in the foreground, and Ctrl-C is its own. A dry run has no terminal and `typed` as what is answered."""
        cmd = base.TARES + ["factory", *argv]
        if not self.dry:
            say("your own Copilot opens now. Plan the project with it, say yes to the hand-over, then leave it (/exit).")
            with base.ignoring_signals():
                return subprocess.run(cmd, cwd=repo_dir, env=self.env)
        r = subprocess.run(cmd, cwd=repo_dir, env={**self.env, "TARES_PLANNING_EXEC": "1"}, input=typed or "",
                           capture_output=True, text=True, timeout=600)
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
        return r

    def session_log(self) -> list:
        try:
            return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]
        except OSError:
            return []

    def spec(self, repo_dir: Path) -> None:
        before = self.crew_as_it_is()
        r = self.person(["spec", "--project", PROJECT, self.idea], repo_dir)
        if r.returncode:
            raise Failed(f"`tares factory spec` exited {r.returncode}")
        self.result["crew_untouched"] = self.crew_as_it_is() == before
        if not self.result["crew_untouched"]:
            raise Failed(f"the crew changed under the planning session: {before} became {self.crew_as_it_is()}")
        if self.dry:
            start = next((x for x in self.session_log() if x.get("start")), {})
            if start.get("start") != "spec" or os.path.realpath(start.get("cwd", "")) != os.path.realpath(repo_dir) \
                    or not start.get("prompt", "").startswith(f"Plan a project with me, as your spec manual says. (project name: {PROJECT}) {self.idea}"):
                raise Failed(f"the planning session was not started as one, in the repo, on the prompt: {start}")
            if start.get("home") != str(self.hdir) or "X-Tares-Crew" not in start.get("headers", []):
                raise Failed(f"the planning session did not get the person's home and the crew's name: {start}")
            say(f"the planning session opened in {start['cwd']} with the spec manual ({start['manual']} characters)")

    def read_plan(self, repo_dir: Path) -> None:
        found = [p for p in rows(http("GET", self.url + "/api/projects"), "projects") if p.get("kind") == "software_factory"]
        named = [p for p in found if p.get("name") == PROJECT] or found[-1:]
        if not named:
            raise Failed("the scratch Tares has no project: the session planned nothing")
        self.project, name = named[0]["id"], named[0]["name"]
        api = f"{self.url}/api/projects/{self.project}"
        tickets = rows(http("GET", api + "/tickets"), "tickets")
        if not tickets:
            raise Failed(f"project {name} has no ticket")
        known = {t.get("id"): str(t.get("label") or t.get("id")) for t in tickets}   # a dependency by its label
        self.result.update(project=name, tickets=[
            {"ticket": known[t.get("id")], "title": t.get("title"), "ready": bool(t.get("ready")),
             "depends_on": [known.get(d, str(d)) for d in t.get("depends_on") or []]} for t in tickets])
        handover = http("GET", api + "/crew").get("handover") or {}
        paths = [os.path.realpath(str(x.get("path") or "")) for x in handover.get("repos") or []]
        if os.path.realpath(repo_dir) not in paths:
            raise Failed(f"project {name} is not handed over with the repo's folder ({handover or 'no hand-over'})")
        self.result["handed_to"] = handover.get("crew")
        with_crew = rows(http("GET", f"{self.url}/api/crew/projects?crew={self.crew_name}&progress=1"), "projects")
        row = next((p for p in with_crew if p.get("id") == self.project), None)
        if row is None or handover.get("crew") != self.crew_name:
            raise Failed(f"project {name} is not in the list crew {self.crew_name} works from "
                         f"(handed to {handover.get('crew')!r}; the list: {[p.get('name') for p in with_crew]})")
        self.result["in_crew_list"] = f"{row.get('tickets_done')} of {row.get('tickets_total')} tickets done"
        ready = [t["ticket"] for t in self.result["tickets"] if t["ready"]]
        if not ready:
            raise Failed(f"no ticket of {name} is ready for the crew: {self.result['tickets']}")
        say(f"project {name}: {len(tickets)} ticket(s), ready for the crew: {', '.join(ready)}; handed to crew "
            f"{handover.get('crew')} with {paths[0]}; in the crew's list ({self.result['in_crew_list']})")
        if self.dry:
            two = self.result["tickets"]
            if len(two) != 2 or two[1]["depends_on"] != [two[0]["ticket"]] or not two[0]["ready"] or two[1]["ready"]:
                raise Failed(f"the second ticket does not wait on the first: {two}")
            say(f"{two[1]['ticket']} waits on {two[0]['ticket']}, which is ready")

    def ship_message(self) -> str:
        """The hand-over message for the orchestrator: the one the tool returned to the session in a dry run,
        the same words made here in a real one (the session's own conversation is not read)."""
        for x in self.session_log():
            if x.get("tool") == "hand_over" and "[TF:SHIP]" in x.get("text", ""):
                return x["text"][x["text"].index("[TF:SHIP]"):]
        if self.dry:
            raise Failed("the hand_over tool did not answer with a message for a running orchestrator: "
                         + str([x.get("text") for x in self.session_log() if x.get("tool") == "hand_over"]))
        return f"[TF:SHIP] {self.result['project']} is ready to build\nproject: {self.result['project']}"

    def hand_the_turn(self) -> None:
        message = self.ship_message()
        wait_until("the orchestrator to be at rest", self.at_rest, 300, every=2)
        before, told = self.session(), len(self.said_to())
        r = self.tares_factory("restart", "orchestrator", message, timeout=300)
        if r.returncode:
            raise Failed(f"restart orchestrator exited {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
        wait_until("the hand-over message as the orchestrator's next turn",
                   lambda: any("[TF:SHIP]" in x for x in self.said_to()[told:]), 120, every=1)
        self.result["ship_delivered"] = self.session() == before
        if not self.result["ship_delivered"]:
            raise Failed("the orchestrator got the message in another conversation")
        say(f"{self.builder} was handed the hand-over message as its next turn, in the conversation it had")

    def take_back(self, repo_dir: Path) -> None:
        """The dry run opens the project's own session: the crew holds it, so it is taken over first."""
        before = len(self.session_log())
        r = self.person(["session", self.result["project"]], repo_dir, typed="1\nsmoke: taking it back\n")
        if r.returncode:
            raise Failed(f"`tares factory session {self.result['project']}` exited {r.returncode}")
        mine = self.session_log()[before:]
        start = next((x for x in mine if x.get("start")), {})
        listed = next((x.get("text", "") for x in mine if x.get("tool") == "list_tickets"), "")
        if start.get("start") != "session" or start.get("project") != self.project or start.get("takeover") != "1" \
                or "taken over from the crew" not in start.get("prompt", "") or "X-Tares-Project" not in start.get("headers", []):
            raise Failed(f"the project's session was not opened bound to it, as taken over: {start}")
        if not all(t["title"] in listed for t in self.result["tickets"]):
            raise Failed(f"the project's session did not read its own tickets with no project named: {listed[:300]}")
        releasing = rows(http("GET", f"{self.url}/api/crew/projects?crew={self.crew_name}"), "releasing")
        if not any(p.get("id") == self.project for p in releasing):
            raise Failed(f"the scratch Tares does not hold the takeover of {self.result['project']}: {releasing}")
        self.result["taken_back"] = True
        say(f"`tares factory session {self.result['project']}` took the project back from the crew and opened bound to it")

    def report(self, code: int) -> None:
        r = self.result
        head = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], self.env, 30).stdout.strip()
        yes = lambda key, never="not checked": "yes" if r.get(key) else ("NO" if key in r else never)   # noqa: E731
        lines = ["", "---- TR-1888 smoke result ----",
                 f"tested commit: {head}",
                 f"Copilot CLI: {'the stand-in of the tests (dry run)' if self.dry else self.copilot_version()}",
                 f"command: tares factory spec --project {PROJECT} \"{self.idea}\", in a clone of {self.repo}",
                 f"project on the scratch Tares: {r.get('project', 'none')}",
                 "tickets: " + (json.dumps(r["tickets"]) if r.get("tickets") else "none"),
                 f"handed over to crew: {r.get('handed_to', 'no')}",
                 f"in the list the crew works from: {r.get('in_crew_list', 'no')}",
                 f"the running crew was left alone (conversation, server, controller): {yes('crew_untouched')}",
                 f"hand-over message handed to the orchestrator as its next turn: {yes('ship_delivered', 'not asked for (--wake)')}"]
        if self.dry:
            lines.append(f"`tares factory session` took the project back and opened bound to it: {yes('taken_back')}")
        lines += [f"exit code: {code}", "------------------------------"]
        print("\n".join(lines), flush=True)


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--repo", default=builder.DEFAULT_REPO, help=f"the throwaway GitHub repo (default {builder.DEFAULT_REPO})")
    ap.add_argument("--idea", default=IDEA, help=f'what to plan (default "{IDEA}")')
    ap.add_argument("--wake", action="store_true", help="hand the orchestrator the hand-over message as its next turn")
    ap.add_argument("--timeout", type=int, default=3600, help="seconds the whole run may take (default 3600)")
    ap.add_argument("--dry-run", action="store_true", help="stand-in Copilot, scratch HOME; exits 10 when the plumbing works")
    ap.add_argument("--keep", action="store_true", help="keep the scratch folder (logs are in it)")
    ap.add_argument("--workdir", help="the scratch folder (default: a new temp folder)")
    ap.add_argument("--crew-home", help="the crew home (default <workdir>/crew); refused when it is the live one")
    ap.add_argument("--crew-name", help="the crew name (default smoke-<pid>); must start with smoke-")
    args = ap.parse_args(argv)
    made = not args.workdir
    if made:
        args.workdir = tempfile.mkdtemp(prefix="copilot-planning-smoke-")
    s = PlanningSmoke(args)
    try:
        s.prepare()
    except Refused as e:
        print(f"copilot_planning_smoke: refusing to start: {e}", file=sys.stderr)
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
        s.crew_up()
        s.spec(repo_dir)
        s.read_plan(repo_dir)
        if s.wake:
            s.hand_the_turn()
        if s.dry:
            s.take_back(repo_dir)
            say("dry run ok: the plumbing works; no model planned anything")
            code = base.EXIT_DRY_OK
        else:
            code = base.EXIT_OK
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
