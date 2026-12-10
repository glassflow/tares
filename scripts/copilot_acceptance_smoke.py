#!/usr/bin/env python3
"""Acceptance run of a GitHub Copilot CLI crew against real GitHub CI and Tares's merge queue (TR-1890).

Run it by hand, from a terminal where `copilot` is signed in and GH_TOKEN is exported. It builds a throwaway crew
on a throwaway repo (default glassflow/tares-codex-smoke, which has the smoke CI `.github/workflows/smoke-ci.yml`):

  1. sign-ins, each on its own: Copilot, as each station's own server reports it (`copilot_account`); and the
     GitHub credential of the scratch Tares (GH_TOKEN, registered as its GitHub connection and tested there), with
     `gh` and `git` checked where a station runs. The scratch Tares reaches GitHub through a local relay of this
     script's, which passes every call on unless step 5 tells it to refuse one,
  2. this run's folder `smoke_<pid>/` gets a CI_GATE file on the repo's main: the smoke CI fails any pull
     request that has it until `smoke_<pid>/CI_SEEN` holds the word the failing CI log prints,
  3. `tares factory crew up --yes orchestrator reviewer` (and `releaser` with --release), with the watch, then
     project A handed over at L3-review with one ticket. The orchestrator spawns a builder (approve the spawn
     on the Desk) and the builder opens a pull request. Its first head fails CI; the run records how the builder
     learned that, and waits for a head with CI green and a review pass of that exact head,
  4. the merge queue then asks the person on the Desk: "Merge PR #N (...) at <head>?". Before you answer, step 5,
  5. a denied GitHub read: the relay refuses the CI reads (403, as GitHub answers a credential without Checks:
     read) and then the pull request read (404). The run checks that the gate stays closed and that the gate,
     the merge queue page and the project's GitHub page each name the permission the connection lacks; then
     the relay passes everything again and the gate opens. With --denied-token-env NAME the CI refusal is
     GitHub's own instead: the connection's token is swapped for the one in $NAME (a token without Checks and
     Commit statuses read) and back,
  6. the script says when to answer the Desk item "Yes, merge"; it checks GitHub shows the head the reviewer
     passed merged, and that Tares's merge ledger (the Report's Merges) says the merge queue made that merge, at
     L3-review, on the reviewer's pass of that head,
  7. project B handed over at L4-ship with one ticket. On its pull request the script posts a plain comment and
     then a formal request for changes (`gh pr review --request-changes`, as you, or as the account in
     --reviewer-token-env), and records what each did in Tares (the ticket's stage, the merge queue, the
     builder's turns). One GitHub did not accept is UNVERIFIED, and the run does not pass; so is one GitHub
     accepted that nothing shows Tares received: no answer of GitHub's to the scratch Tares (through the relay)
     carried its text, and no turn handed to the builder quotes it. Then what the stage and the queue show says
     nothing of the revision flow, and the report says so. Then it waits for
     the merge queue to merge it with no question on the Desk, checked as in 6 at L4-ship,
  8. with --release, the releaser: once the milestones are merged the orchestrator sends it RELEASE, and it tags
     `smoke-<pid>-v<N>` and publishes a GitHub release on the throwaway repo (each write waits for your Approve
     on the Desk). Without --release the step is not run, and the report says so,
  9. `tares factory crew down`, the scratch Tares stopped.

It ends with a block of results to paste into the ticket. Merges and the release happen only on the throwaway
repo. Exit codes: 0 everything asked for held, 1 failed, 2 refused to start, 3 timed out, 10 dry run ok.

--dry-run runs steps 1, 3 (crew up only), 4, 5 and 7's merge on a stand-in: the tests' fake Copilot, and a fake
GitHub on this machine behind the same relay. The script itself links each ticket to a fake pull request and
records a pass, so the merge queue, the Desk question, the refused reads and the L4-ship merge run in a real
scratch Tares with no model and no GitHub. It answers nothing on the Desk. It exits 10, never 0.

What a real run needs: `copilot` signed in where a station runs, GH_TOKEN exported (`export GH_TOKEN="$(gh auth
token)"`): the scratch Tares gets it as its GitHub connection, the stations' gh and git use it; --reviewer-token-env
NAME, the token of another account that may review on the repo (GitHub refuses a request for changes on your own
pull request, so without it the script refuses to start); you at the scratch console's Desk. Isolation is scripts/crew_smoke.py's (TR-1164). It prints no token.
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
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import copilot_builder_smoke as builder  # noqa: E402
import copilot_crew_smoke as crew  # noqa: E402
import crew_smoke as base  # noqa: E402
from crew_smoke import Failed, Refused, http, rows, run, say, wait_until  # noqa: E402

GITHUB_API = "https://api.github.com"
WORKFLOW = ".github/workflows/smoke-ci.yml"
FAKE_REPO = "acme/smoke"
CONNECTION = "smoke"
PERMS = {"ci": ("Checks: read", "Commit statuses: read"), "pr": ("Pull requests: read",)}
COMMENT = "Acceptance probe {pid}: a plain pull request comment. Please also strip trailing punctuation from the word."
CHANGES = "Acceptance probe {pid}: a formal request for changes. Please also strip trailing punctuation from the word."
NOT_FINAL = ("FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE")


# -- pure readers (tests/test_copilot_acceptance_smoke.py) --

def rollup_state(rollup) -> str:
    """failure, pending, success or none, from `gh pr view --json statusCheckRollup` (check runs and statuses)."""
    items = [x for x in rollup or [] if isinstance(x, dict)]
    if not items:
        return "none"
    states = []
    for x in items:
        if x.get("__typename") == "StatusContext" or "context" in x:
            states.append({"SUCCESS": "success", "FAILURE": "failure", "ERROR": "failure"}.get(str(x.get("state") or ""), "pending"))
        elif str(x.get("status") or "") != "COMPLETED":
            states.append("pending")
        else:
            states.append("failure" if str(x.get("conclusion") or "") in NOT_FINAL else "success")
    if "failure" in states:
        return "failure"
    return "pending" if "pending" in states else "success"


def ci_verdict(seen: list, final_head: str) -> dict:
    """{ok, why} of CI across a pull request's heads, `seen` being [(head, state)] in the order they were read: a
    head that failed, then the final head green. Pure."""
    failed = [h for h, s in seen if s == "failure" and h != final_head]
    green = any(h == final_head and s == "success" for h, s in seen)
    if not failed:
        return {"ok": False, "why": "no earlier head failed CI" if seen else "CI was never read"}
    if not green:
        return {"ok": False, "why": f"CI on the final head {final_head[:12]} is not green"}
    return {"ok": True, "why": f"CI failed on {failed[0][:12]}, passed on {final_head[:12]}"}


def refusal_verdict(answer: dict, perms) -> dict:
    """{ok, why} of a merge_ready answer while GitHub refused a read: not ready, and a reason that names one of
    `perms` (the permissions the refusal is for). Pure."""
    reasons = [str(r) for r in (answer or {}).get("reasons") or []]
    named = [p for p in perms if any(p in r for r in reasons)]
    if (answer or {}).get("ready"):
        return {"ok": False, "why": "the gate is open while GitHub refuses the read"}
    if not named:
        return {"ok": False, "why": "the gate is closed but names no permission: " + "; ".join(reasons)[:300]}
    return {"ok": True, "why": "gate closed: " + next(r for r in reasons if any(p in r for p in perms))[:300]}


def merge_verdict(view: dict, passed_head: str, asked: bool, mode: str, record: dict | None) -> dict:
    """{ok, why} of a merge: GitHub shows it merged at the head the reviewer passed (a pass recorded on Tares for
    that very head: none recorded proves nothing); Tares's merge ledger (`record`, the merge's row of the Report's
    Merges, report.merges) says the merge queue made it (`outside` false), at this level, for that same head; at
    L3-review the person was asked on the Desk, at L4-ship nobody was. `view` is `gh pr view --json
    state,headRefOid,mergeCommit`. Pure."""
    if str(view.get("state") or "") != "MERGED":
        return {"ok": False, "why": f"the pull request is {str(view.get('state') or 'of no state').lower()}, not merged"}
    head = str(view.get("headRefOid") or "")
    if not passed_head:
        return {"ok": False, "why": f"merged at {head[:12]} with no review pass recorded on Tares"}
    if head != passed_head:
        return {"ok": False, "why": f"merged at {head[:12]}, the reviewer passed {passed_head[:12]}"}
    if not record:
        return {"ok": False, "why": "Tares's merge ledger has no record of this merge: nothing says the merge queue made it"}
    if record.get("outside") is not False:
        return {"ok": False, "why": "Tares's merge ledger says the merge was made outside Tares"
                if record.get("outside") else "Tares's merge ledger does not say who made the merge"}
    if not str(record.get("reviewed_sha") or "") or not head.startswith(str(record.get("reviewed_sha"))[:12]):
        return {"ok": False, "why": f"the merge queue merged on a pass of {str(record.get('reviewed_sha'))[:12]}, "
                                   f"not of {head[:12]}"}
    if record.get("level") != mode:
        return {"ok": False, "why": f"the merge queue merged it at {record.get('level')}, not {mode}"}
    if mode == "L3-review" and not asked:
        return {"ok": False, "why": "merged at L3-review with no question on the Desk"}
    if mode == "L4-ship" and asked:
        return {"ok": False, "why": "the Desk asked the person at L4-ship"}
    commit = str((view.get("mergeCommit") or {}).get("oid") or "")
    return {"ok": True, "why": f"the merge queue merged {head[:12]}" + (f" as {commit[:12]}" if commit else "")
                               + ", on the reviewer's pass of it"
                               + (", after the person's yes" if asked else ", nobody asked")}


def feedback_verdict(code: int, said: str, what: str) -> dict:
    """{ok, why} of one piece of GitHub feedback the script posted: GitHub accepted it (`gh` exited 0), or it is
    unverified, and what it did in Tares is not known. Pure."""
    if code == 0:
        return {"ok": True, "why": f"GitHub accepted the {what}"}
    return {"ok": False, "why": f"UNVERIFIED: GitHub did not accept the {what} ({said or f'gh exited {code}'}), so "
                                "what it does in Tares was not seen"}


def receipt_verdict(posted: dict, carried: list, told: list, what: str) -> dict:
    """{ok, why} of whether Tares received one piece of feedback GitHub accepted (`posted`, feedback_verdict's):
    a GitHub answer to the scratch Tares that carried its text (`carried`, the paths the relay saw it in), or a
    turn handed to the builder that quotes it (`told`, told_builder's). With neither, Tares may have left the
    revision flow alone or never had the feedback, and the run cannot say which: it is unverified. Pure."""
    if not posted.get("ok"):
        return posted
    if carried:
        return {"ok": True, "why": f"GitHub accepted the {what}, and Tares received it: GitHub's answer to "
                                   f"{carried[0]} carried it"}
    if told:
        return {"ok": True, "why": f"GitHub accepted the {what}, and Tares received it: the builder was handed it "
                                   f"({told[0][:120]})"}
    return {"ok": False, "why": f"UNVERIFIED: GitHub accepted the {what}, but nothing shows Tares received it (no "
                                "GitHub answer to the scratch Tares carried it, and no turn handed to the builder "
                                "quotes it), so what it did to the revision flow is not known"}


def queue_names_refusal(row: dict, perms) -> bool:
    """The merge queue page's row says GitHub refused a read and names one of `perms`: as a blocked row's status,
    or as the note of a row that waits for the person's yes. Pure."""
    st = (row or {}).get("status") or {}
    said = " ".join(str(st.get(k) or "") for k in ("lead", "text", "note"))
    return "GitHub refused a read" in said and any(p in said for p in perms)


def probe_mark(pid: str, kind: str) -> str:
    """The text of one of this run's probes (COMMENT, CHANGES: `kind` comment or changes) that names it alone: its
    run id and what it is. Pure."""
    return f"Acceptance probe {pid}: a " + ("plain pull request comment" if kind == "comment" else "formal request for changes")


def told_builder(turns: list, words: str) -> list:
    """The builder's turns (after a point) that hold the given words, each cut to 200 characters. Pure."""
    return [" ".join(t.split())[:200] for t in turns if words and words in t]


# -- a relay between the scratch Tares and GitHub, and a fake GitHub for the dry run --

class Relay:
    """Passes the scratch Tares's GitHub calls on to `upstream`, or refuses some as GitHub would: `mode` is off,
    ci (a commit's statuses and check runs: 403) or pr (the pull request itself: 404). An answer passed on that
    holds one of the texts in `marks` ({text: name}) is kept in `carried` as (name, "METHOD path"): how the run
    knows Tares received a piece of feedback it posted on GitHub."""
    CI = re.compile(r"^/repos/[^/]+/[^/]+/commits/[^/]+/(status|check-runs)$")
    PR = re.compile(r"^/repos/[^/]+/[^/]+/pulls/\d+$")

    def __init__(self, upstream: str):
        self.upstream = upstream.rstrip("/")
        self.mode = "off"
        self.refused: list = []
        self.marks: dict = {}
        self.carried: list = []
        relay = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                path = urllib.parse.urlsplit(self.path).path
                if relay.mode == "ci" and self.command == "GET" and relay.CI.match(path):
                    relay.refused.append(path)
                    return self._send(403, {"message": "Resource not accessible by personal access token",
                                            "documentation_url": "https://docs.github.com/rest", "status": "403"})
                if relay.mode == "pr" and self.command == "GET" and relay.PR.match(path):
                    relay.refused.append(path)
                    return self._send(404, {"message": "Not Found", "status": "404"})
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else None
                keep = {k: v for k, v in self.headers.items()
                        if k.lower() in ("authorization", "accept", "x-github-api-version", "content-type")}
                req = urllib.request.Request(relay.upstream + self.path, data=body, method=self.command, headers=keep)
                try:
                    with urllib.request.urlopen(req, timeout=30) as r:
                        code, data, hdrs = r.status, r.read(), r.headers
                except urllib.error.HTTPError as e:
                    code, data, hdrs = e.code, e.read(), e.headers
                except (urllib.error.URLError, OSError) as e:
                    return self._send(502, {"message": f"relay: {e}"})
                text = data.decode("utf-8", "replace")
                for mark, name in list(relay.marks.items()):
                    if mark and mark in text:
                        relay.carried.append((name, f"{self.command} {path}"))
                self.send_response(code)
                for k in ("Content-Type", "X-RateLimit-Remaining", "X-RateLimit-Reset", "X-RateLimit-Limit"):
                    if hdrs.get(k):
                        self.send_header(k, hdrs.get(k))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _send(self, code, doc):
                data = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()


class FakeGitHub:
    """The dry run's GitHub: pull requests with one green check each, merged by a PUT. Anything else is 404, and
    its path is kept in `unknown`."""
    def __init__(self, repo: str):
        self.repo = repo
        self.prs: dict = {}
        self.merged: list = []
        self.unknown: list = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, doc):
                data = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-RateLimit-Remaining", "4999")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                code, doc = fake.answer(self.command, urllib.parse.urlsplit(self.path).path)
                self._send(code, doc)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, number: int, head: str, branch: str, title: str) -> None:
        self.prs[number] = {"head": head, "branch": branch, "title": title, "merged": False}

    def answer(self, method: str, path: str) -> tuple:
        r = f"/repos/{self.repo}"
        m = re.match(rf"^{re.escape(r)}/pulls/(\d+)(/files|/merge)?$", path)
        if path == "/user":
            return 200, {"login": "smoke-fake"}
        if path == r:
            return 200, {"full_name": self.repo, "default_branch": "main", "permissions": {"push": True}}
        if m and int(m.group(1)) in self.prs:
            n, pr = int(m.group(1)), self.prs[int(m.group(1))]
            if m.group(2) == "/files":
                return 200, [{"filename": f"smoke/{n}.py", "status": "added", "additions": 1, "deletions": 0}]
            if m.group(2) == "/merge" and method == "PUT":
                pr["merged"] = True
                self.merged.append(n)
                return 200, {"merged": True, "sha": "f" * 40, "message": "Pull Request successfully merged"}
            return 200, {"number": n, "title": pr["title"], "state": "closed" if pr["merged"] else "open",
                         "merged": pr["merged"], "merge_commit_sha": "f" * 40 if pr["merged"] else None,
                         "draft": False, "mergeable": True, "mergeable_state": "clean",
                         "head": {"sha": pr["head"], "ref": pr["branch"], "repo": {"full_name": self.repo}},
                         "base": {"ref": "main"}, "user": {"login": "smoke-fake"},
                         "html_url": f"https://github.com/{self.repo}/pull/{n}", "commits": 1, "changed_files": 1,
                         "additions": 1, "deletions": 0}
        if re.match(rf"^{re.escape(r)}/commits/[^/]+/status$", path):
            return 200, {"statuses": [], "total_count": 0}
        if re.match(rf"^{re.escape(r)}/commits/[^/]+/check-runs$", path):
            return 200, {"check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}], "total_count": 1}
        if path.startswith(f"{r}/compare/"):   # the queue's check that a branch is not behind its base
            return 200, {"status": "ahead", "ahead_by": 1, "behind_by": 0, "files": []}
        if path == f"{r}/contents/.github/workflows":
            return 200, [{"type": "file", "name": "smoke-ci.yml"}]
        if method == "DELETE" and path.startswith(f"{r}/git/refs/heads/"):
            return 204, {}
        self.unknown.append(f"{method} {path}")
        return 404, {"message": "Not Found"}

    def stop(self) -> None:
        self.server.shutdown()


# -- the run --

class AcceptanceSmoke(crew.CrewSmoke):
    def __init__(self, args):
        args.helper = False
        super().__init__(args)
        self.release = bool(args.release) and not self.dry
        self.denied_env = args.denied_token_env or ""
        self.reviewer_env = args.reviewer_token_env or ""
        self.relay: Relay | None = None
        self.fake: FakeGitHub | None = None
        self.projects: dict = {}          # "A"/"B" -> {uid, ticket, autonomy, folder}
        self.asked: dict = {}             # pull request number -> the Desk's merge questions seen
        self.ci_seen: dict = {}           # pull request number -> [(head, state)]
        self.result = {}

    # -- setup --

    def prepare(self) -> None:
        if not self.dry and not os.environ.get("GH_TOKEN"):
            raise Refused('GH_TOKEN is not exported: run `export GH_TOKEN="$(gh auth token)"` in this terminal first')
        if self.denied_env and not os.environ.get(self.denied_env):
            raise Refused(f"--denied-token-env names {self.denied_env}, which is not set")
        if self.reviewer_env and not os.environ.get(self.reviewer_env):
            raise Refused(f"--reviewer-token-env names {self.reviewer_env}, which is not set")
        if not self.dry and not self.reviewer_env:
            raise Refused("GitHub refuses a formal request for changes on your own pull request, and the crew opens its "
                          "pull requests with GH_TOKEN: give --reviewer-token-env NAME, an env var holding the token of "
                          "another account that may review on the repo")
        super().prepare()
        self.env["TARES_PR_SYNC_SECONDS"] = "20"   # the merge queue's pass: every 20 s, not 120

    def settings(self) -> None:
        body = {"autonomy": "L4-ship", "releaser": self.release, "challenger": False, "builders_max": 1}
        if self.release:
            body["release_profile"] = "github-release"
        http("PUT", self.url + "/api/crew/settings", body)

    def connect_github(self) -> None:
        """The scratch Tares's GitHub connection, through the relay, tested there: GitHub's own word on the
        credential, apart from Copilot's sign-in."""
        if self.dry:
            self.fake = FakeGitHub(FAKE_REPO)
        self.relay = Relay(self.fake.url if self.fake else GITHUB_API)
        token = "fake-token" if self.dry else os.environ["GH_TOKEN"]
        http("POST", self.url + "/api/integrations/github", {"name": CONNECTION, "token": token, "api_url": self.relay.url})
        t = http("POST", f"{self.url}/api/integrations/github/{CONNECTION}/test", {})
        login = str(t.get("login") or (t.get("account") or {}).get("login") or "")
        self.result["github_credential"] = login or f"NOT verified: {json.dumps(t)[:200]}"
        if not login:
            raise Failed(f"the scratch Tares's GitHub connection does not work: {json.dumps(t)[:300]}")
        say(f"GitHub: the scratch Tares's connection reads GitHub as {login}")

    def ci_ready(self) -> None:
        r = run(["gh", "api", f"repos/{self.repo}/contents/{WORKFLOW}", "--jq", ".name"], self.env, 60)
        if r.returncode:
            raise Failed(f"{self.repo} has no {WORKFLOW}: the run needs its smoke CI (TR-1890)")
        say(f"{self.repo} has its smoke CI ({WORKFLOW})")

    def gate_file(self, repo_dir: Path) -> None:
        """smoke_<pid>/CI_GATE on the repo's main: the smoke CI fails a pull request with it until CI_SEEN holds
        the word its log prints."""
        gate = repo_dir / self.folder / "CI_GATE"
        gate.parent.mkdir(parents=True, exist_ok=True)
        gate.write_text(f"{self.pid}-{os.urandom(8).hex()}\n", encoding="utf-8")
        for cmd in (["add", str(gate)], ["commit", "-q", "-m", f"smoke {self.pid}: CI gate (TR-1890)"],
                    ["push", "-q", "origin", "HEAD:main"]):
            r = run(["git", "-C", str(repo_dir), *cmd], self.env, 120)
            if r.returncode:
                raise Failed(f"git {cmd[0]} of the CI gate failed: {(r.stderr or r.stdout).strip()[-300:]}")
        say(f"{self.folder}/CI_GATE is on {self.repo}'s main: the first head of the pull request fails CI")

    def crew_up(self) -> None:
        roles = ["orchestrator", "reviewer"] + (["releaser"] if self.release else [])
        r = self.tares_factory("crew", "up", "--yes", *roles, timeout=600)
        sys.stdout.write(r.stdout)
        sys.stdout.write(r.stderr)
        if r.returncode:
            raise Failed(f"crew up exited {r.returncode}")
        from tares.crew import state
        stations = state.stations_load(self.paths)
        named = {row.get("role"): name for name, row in stations.items() if isinstance(row, dict)}
        self.orch, self.reviewer = named.get("orchestrator", ""), named.get("reviewer", "")
        self.releaser = named.get("releaser", "")
        for role in roles:
            name = named.get(role, "")
            if not name or stations[name].get("runtime") != builder.RUNTIME:
                raise Failed(f"the crew has no {role} on GitHub Copilot CLI: {sorted(stations)}")
        say(f"up on GitHub Copilot CLI: {', '.join(named[r] for r in roles)}")

    def copilot_signed_in(self) -> None:
        """Copilot's sign-in as each station's own server reports it (TR-1883), apart from GitHub's."""
        from tares.crew import copilot_account as ca

        def read():
            docs = {n: ca.load(self.paths, n) for n in (self.orch, self.reviewer, self.releaser) if n}
            return docs if all(d for d in docs.values()) else None
        try:
            docs = wait_until("each station's Copilot sign-in", read, 20 if self.dry else 300, every=3)
        except (Failed, TimeoutError):
            docs = {}
        said = {n: f"{ca.verdict(d)} ({ca.who(d) or 'no account named'})" for n, d in docs.items()}
        self.result["copilot_sign_in"] = said or "not reported"
        say(f"Copilot sign-in: {said or 'not reported by the stations'}")

    # -- projects --

    def make_project(self, key: str, autonomy: str, repo_dir: Path, folder: str, goal: str) -> dict:
        repo = FAKE_REPO if self.dry else self.repo
        name = f"accept-{key.lower()}-{self.pid}"
        p = http("POST", self.url + "/api/projects", {"template": "custom", "kind": "software_factory", "name": name,
                                                      "objects": [], "goal": f"TR-1890 acceptance, project {key}"})
        api = f"{self.url}/api/projects/{p['id']}"
        http("POST", api + "/docs", {"kind": "spec", "title": f"Spec: acceptance {key}", "body": (
            f"An acceptance run of a crew on GitHub Copilot CLI, run by a script. One ticket. {goal} Open a pull request "
            "for review. The repository's CI must pass on the pull request's head. Do not put questions on the desk; "
            "record an assumption and go on.")})
        http("POST", api + "/docs", {"kind": "agents", "title": f"AGENTS.md: acceptance {key}", "body": (
            f"Change only files under `{folder}/`. The repository's CI (GitHub Actions) runs every test_*.py with python3."
            + ("\n\n## Release\n\nTag `smoke-" + str(self.pid) + "-v<N>` (N from 1) on the merge commit, push the tag and "
               "publish a GitHub release of it with `gh release create` and notes. No build, no deploy."
               if self.release else ""))})
        wd = http("POST", api + "/docs", {"kind": "working", "title": f"Working: acceptance {key}", "body": (
            f"## Goal\n\n{goal}\n\n## Definition of done\n\n- CI is green on the pull request's head.\n"
            f"- One pull request on {repo} that changes only `{folder}/`.\n\n## Progress\n")})
        http("POST", api + "/milestones", {"name": f"M1 {key}", "goal": "The pull request is merged."})
        t = http("POST", api + "/tickets", {"title": f"Acceptance {key}: {goal[:60]}", "working_doc": wd["id"],
                                            "milestone": f"M1 {key}", "repo": repo})
        ticket = str(t.get("identifier") or (f"T{t['number']}" if t.get("number") else t.get("id") or ""))
        http("POST", api + "/handover", {"repos": [{"path": str(repo_dir), "name": repo}], "autonomy": autonomy})
        self.projects[key] = {"uid": p["id"], "ticket": ticket, "autonomy": autonomy, "folder": folder}
        say(f"project {key} ({name}) handed over at {autonomy} with ticket {ticket}")
        return self.projects[key]

    def view(self, key: str) -> dict:
        p = self.projects[key]
        return http("GET", f"{self.url}/api/projects/{p['uid']}/tickets/{p['ticket']}")

    def gate(self, pr: str) -> dict:
        return http("GET", self.url + "/api/factory/merge-ready?pr=" + urllib.parse.quote(pr))

    def queue_row(self, key: str, number: int) -> dict:
        page = http("GET", f"{self.url}/api/projects/{self.projects[key]['uid']}/merge-queue")
        for g in page.get("groups") or []:
            for row in g.get("rows") or []:
                if (row.get("pr") or {}).get("number") == number:
                    return row
        return {}

    def github_card(self, key: str, number: int) -> dict:
        """The pull request's card on the project's GitHub page, with `error` its own error, or the page's
        (`github_error`, said once at the top when every card has the same one)."""
        page = http("GET", f"{self.url}/api/factory/projects/{self.projects[key]['uid']}/github")
        found = []

        def walk(v):
            if isinstance(v, dict):
                if v.get("number") == number and "error" in v:
                    found.append(v)
                for x in v.values():
                    walk(x)
            elif isinstance(v, list):
                for x in v:
                    walk(x)
        walk(page)
        card = dict(found[0]) if found else {}
        if not card.get("error") and page.get("github_error"):
            card["error"] = page["github_error"]
        return card

    def merge_questions(self, number: int) -> list:
        qs = [d for d in self.desk() if f"Merge PR #{number} " in str(d.get("question") or "")]
        self.asked.setdefault(number, set()).update(str(d.get("id")) for d in qs)
        return qs

    def pr_of(self, key: str) -> dict:
        """This project's pull request on GitHub (its folder is its own), with its head's CI read in."""
        folder = self.projects[key]["folder"] + "/"
        r = run(["gh", "pr", "list", "-R", self.repo, "--state", "all", "--limit", "30", "--json",
                 "number,url,headRefOid,createdAt,state,files"], self.env, 90)
        if r.returncode:
            return {}
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.started - 5))
        mine = [x for x in json.loads(r.stdout or "[]") if x.get("createdAt", "") >= since
                and any(str(f.get("path", "")).startswith(folder) for f in x.get("files") or [])]
        if not mine:
            return {}
        pr = mine[0]
        v = run(["gh", "pr", "view", str(pr["number"]), "-R", self.repo, "--json", "headRefOid,statusCheckRollup,state"],
                self.env, 90)
        if v.returncode == 0:
            got = json.loads(v.stdout or "{}")
            state = rollup_state(got.get("statusCheckRollup"))
            seen = self.ci_seen.setdefault(pr["number"], [])
            if state in ("failure", "success") and (got["headRefOid"], state) not in seen:
                seen.append((got["headRefOid"], state))
                say(f"CI on #{pr['number']} at {got['headRefOid'][:12]}: {state}")
            pr.update(headRefOid=got.get("headRefOid"), state=got.get("state"), ci=state)
        return pr

    # -- project A: CI fails then passes, the review, the person's yes --

    def run_a(self, repo_dir: Path, minutes: float) -> None:
        folder = self.folder
        self.make_project("A", "L3-review", repo_dir, folder, (
            f"In the folder `{folder}/` of {self.repo} (it holds only CI_GATE now), add `words.py` with `first_word(text)`: "
            f"the first word of `text`, `''` for an empty or blank text. Add `{folder}/test_words.py`, plain asserts for "
            "a sentence, a blank text and the empty text, printing `3 passed`."))
        self.assigned_to("A", minutes / 4)
        say("waiting for the pull request; its first head fails the smoke CI")
        pr = wait_until("project A's pull request", lambda: self.pr_of("A") or None, minutes * 60 / 3, every=20)
        self.result["pr_a"] = pr["url"]
        n = pr["number"]
        failed_at = len(self.turns(self.builder))
        first = wait_until("the first head's CI result", lambda: (self.pr_of("A"), self.ci_seen.get(n))[1] or None,
                           minutes * 60 / 4, every=20)[0]
        if first[1] == "failure":
            failed_at = len(self.turns(self.builder))
            say("CI failed on the first head: waiting for the builder's fix, a green head and a review pass of it")
        else:
            say("CI passed on the first head (the builder wrote CI_SEEN first): the fail-then-pass path is not exercised")

        def ready():
            self.show_desk()
            cur = self.pr_of("A")
            head = str(cur.get("headRefOid") or "")
            passed = [r for r in self.reviews_of("A") if r.get("verdict") == "pass" and r.get("head") == head]
            return (head if cur.get("ci") == "success" and passed and self.merge_questions(n) else None)
        head = wait_until("a green head the reviewer passed, and the Desk's merge question", ready, minutes * 60 / 2, every=20)
        self.result["passed_head_a"] = head
        self.result["ci_a"] = ci_verdict(self.ci_seen.get(n, []), head)
        self.result["builder_told_ci"] = told_builder(self.turns(self.builder)[failed_at:], "CI")[:2]
        self.result["reviews_a"] = [(str(r.get("head"))[:12], r.get("verdict")) for r in self.reviews_of("A")]
        say(f"#{n} at {head[:12]}: CI green, review passed, the Desk asks to merge it")
        self.refused_reads("A", f"{self.repo}#{n}", n)
        say(f"NOW answer the Desk item 'Merge PR #{n} ... at {head[:7]}?' with Yes, merge ({self.url})")
        view = wait_until(f"#{n} merged", lambda: self.merged_view(n), minutes * 60 / 4, every=15)
        self.result["merge_a"] = merge_verdict(view, head, bool(self.asked.get(n)), "L3-review",
                                               self.recorded_merge("A", n))
        say(f"project A: {self.result['merge_a']['why']}")

    def assigned_to(self, key: str, minutes: float) -> None:
        def held():
            self.show_desk()
            holder = str(self.view(key).get("holder") or "")
            return holder if holder and holder in self.builders() else ""
        say(f"waiting for {self.orch} to give project {key}'s ticket to a builder: approve the spawn on the Desk")
        self.builder = wait_until(f"a builder holding project {key}'s ticket", held, minutes * 60, every=5)
        say(f"{self.projects[key]['ticket']} of project {key} is held by {self.builder}")

    def merge_record(self, key: str, number: int) -> dict | None:
        """The merge's row in Tares's merge ledger (the Report's Merges for the project), or None."""
        page = http("GET", f"{self.url}/api/factory/report?scope=project:{self.projects[key]['uid']}")
        for r in ((page.get("sections") or {}).get("merges") or {}).get("rows") or []:
            if r.get("pr") == number and r.get("merged_at"):
                return r
        return None

    def recorded_merge(self, key: str, number: int, seconds: float = 180) -> dict | None:
        try:
            return wait_until(f"the merge of #{number} in Tares's merge ledger",
                              lambda: self.merge_record(key, number), seconds, every=10)
        except (Failed, TimeoutError):
            return None

    def reviews_of(self, key: str) -> list:
        return [r for r in self.view(key).get("reviews") or [] if isinstance(r, dict)]

    def merged_view(self, number: int) -> dict | None:
        self.show_desk()
        self.merge_questions(number)
        v = run(["gh", "pr", "view", str(number), "-R", self.repo, "--json", "state,headRefOid,mergeCommit"], self.env, 90)
        got = json.loads(v.stdout or "{}") if v.returncode == 0 else {}
        return got if got.get("state") in ("MERGED", "CLOSED") else None

    # -- the denied reads --

    def refused_reads(self, key: str, ref: str, number: int) -> None:
        out = {}
        # the CI reads: GitHub's own refusal with a token that lacks them, else the relay's
        if self.denied_env:
            http("PUT", f"{self.url}/api/integrations/github/{CONNECTION}", {"name": CONNECTION, "token": os.environ[self.denied_env],
                                                                            "api_url": ""})
            how = f"GitHub refused them: the connection's token was the one in ${self.denied_env}"
        else:
            self.relay.mode = "ci"
            how = "the relay answered 403 as GitHub does for a token without Checks: read"
        try:
            ans = wait_until("the gate closed on the refused CI read",
                             lambda: (lambda a: a if refusal_verdict(a, PERMS["ci"])["ok"] else None)(self.gate(ref)), 180, every=5)
            out["ci_gate"] = refusal_verdict(ans, PERMS["ci"])
        except (Failed, TimeoutError):
            out["ci_gate"] = refusal_verdict(self.gate(ref), PERMS["ci"])
        try:
            row = wait_until("the merge queue page naming the permission",
                             lambda: (lambda r: r if queue_names_refusal(r, PERMS["ci"]) else None)(
                                 self.queue_row(key, number)), 180, every=5)
            st = row.get("status") or {}
            out["ci_queue_page"] = {"ok": True, "why": " ".join(x for x in (st.get("text"), st.get("note")) if x)[:300]}
        except (Failed, TimeoutError):
            row = self.queue_row(key, number)
            out["ci_queue_page"] = {"ok": False, "why": f"the row says {json.dumps(row.get('status'))[:300]}"}
        out["ci_how"] = how
        # the pull request read: the relay answers 404
        if self.denied_env:
            http("PUT", f"{self.url}/api/integrations/github/{CONNECTION}", {"name": CONNECTION, "token": os.environ.get("GH_TOKEN", "fake-token"),
                                                                            "api_url": self.relay.url})
        self.relay.mode = "pr"
        out["pr_gate"] = refusal_verdict(self.gate(ref), PERMS["pr"])
        try:
            card = wait_until("the project's GitHub page naming the permission",
                              lambda: (lambda c: c if "Pull requests: read" in str(c.get("error") or "") else None)(
                                  self.github_card(key, number)), 180, every=5)
            out["pr_github_page"] = {"ok": True, "why": f"Not read from GitHub: {card['error']}"[:300]}
        except (Failed, TimeoutError):
            out["pr_github_page"] = {"ok": False, "why": f"the card says {self.github_card(key, number).get('error')!r}"}
        out["merged_while_refused"] = bool(self.fake and number in self.fake.merged) or bool(
            not self.dry and self.merged_view(number))
        self.relay.mode = "off"
        try:
            wait_until("the gate open again", lambda: self.gate(ref).get("ready") or None, 180, every=5)
            out["reopened"] = True
        except (Failed, TimeoutError):
            out["reopened"] = False
        self.result["refused"] = out
        say("refused reads: " + "; ".join(f"{k}: {('yes' if v['ok'] else 'NO')} ({v['why'][:120]})"
                                         for k, v in out.items() if isinstance(v, dict)))

    # -- project B: a comment and a formal request for changes, then L4-ship --

    def run_b(self, repo_dir: Path, minutes: float) -> None:
        folder = f"{self.folder}_b"
        self.make_project("B", "L4-ship", repo_dir, folder, (
            f"In a new folder `{folder}/` of {self.repo}, add `words.py` with `last_word(text)`: the last word of "
            f"`text`, `''` for an empty or blank text. Add `{folder}/test_words.py`, plain asserts for a sentence, a "
            "blank text and the empty text, printing `3 passed`."))
        self.assigned_to("B", minutes / 4)
        pr = wait_until("project B's pull request", lambda: self.pr_of("B") or None, minutes * 60 / 3, every=20)
        n = pr["number"]
        self.result["pr_b"] = pr["url"]
        before = {"stage": self.view("B").get("stage"), "turns": len(self.turns(self.builder)),
                  "row": (self.queue_row("B", n).get("status") or {}).get("text")}
        # each probe's own text, this run's id in it: what a GitHub answer to Tares or a turn handed to the builder
        # must hold to show Tares received that probe (a generic "plain pull request comment" shows nothing)
        marks = {k: probe_mark(self.pid, k) for k in ("comment", "changes")}
        if self.relay:
            self.relay.marks = {m: k for k, m in marks.items()}
        c = run(["gh", "pr", "comment", str(n), "-R", self.repo, "--body", COMMENT.format(pid=self.pid)], self.env, 90)
        env = {**self.env, "GH_TOKEN": os.environ[self.reviewer_env]} if self.reviewer_env else self.env
        rv = run(["gh", "pr", "review", str(n), "-R", self.repo, "--request-changes", "--body", CHANGES.format(pid=self.pid)],
                 env, 90)
        last = lambda r: ((r.stderr or r.stdout).strip().splitlines() or [""])[-1][:200]   # noqa: E731
        posted = {"comment": feedback_verdict(c.returncode, last(c), "plain comment"),
                  "changes": feedback_verdict(rv.returncode, last(rv), "formal request for changes"
                                              + (" (as the reviewer account)" if self.reviewer_env else ""))}
        say(f"comment: {posted['comment']['why']}; request for changes: {posted['changes']['why']}")
        time.sleep(240)   # two passes of the queue and a round of the watch
        after_turns = self.turns(self.builder)[before["turns"]:]
        carried = list(self.relay.carried) if self.relay else []
        for k, what in (("comment", "plain comment"), ("changes", "formal request for changes")):
            self.result[k] = receipt_verdict(posted[k], [p for name, p in carried if name == k],
                                             told_builder(after_turns, marks[k]), what)
        # what the stage, the queue and the builder show says something of the revision flow only for feedback
        # Tares is known to have received
        received = [k for k in marks if self.result[k]["ok"]]
        self.result["intake"] = {
            "received": ", ".join(received) or "nothing: the stage and the queue row below say nothing of the revision flow",
            "stage": f"{before['stage']} -> {self.view('B').get('stage')}",
            "queue row": f"{before['row']} -> {(self.queue_row('B', n).get('status') or {}).get('text')}",
        }
        for k, label in (("comment", "the comment"), ("changes", "the request for changes")):
            self.result["intake"][f"builder told of {label}"] = (
                (told_builder(after_turns, marks[k]) or "no") if self.result[k]["ok"] else self.result[k]["why"])
        say(f"what the comment and the request for changes did in Tares: {json.dumps(self.result['intake'])}")

        def merged():
            self.show_desk()
            self.pr_of("B")
            return self.merged_view(n)
        view = wait_until(f"#{n} merged by the queue", merged, minutes * 60 / 2, every=20)
        merged_head = str(view.get("headRefOid") or "")
        passed = [r.get("head") for r in self.reviews_of("B") if r.get("verdict") == "pass" and r.get("head") == merged_head]
        self.result["merge_b"] = merge_verdict(view, str(passed[-1]) if passed else "", bool(self.asked.get(n)), "L4-ship",
                                               self.recorded_merge("B", n))
        say(f"project B: {self.result['merge_b']['why']}")

    # -- the releaser --

    def run_release(self, minutes: float) -> None:
        tag = f"smoke-{self.pid}-v"

        def published():
            self.show_desk()
            r = run(["gh", "release", "list", "-R", self.repo, "--limit", "20", "--json", "tagName,publishedAt,isDraft"],
                    self.env, 60)
            got = [x for x in json.loads(r.stdout or "[]") if str(x.get("tagName", "")).startswith(tag)] if r.returncode == 0 else []
            return got[0] if got else None
        say(f"waiting for the releaser to tag {tag}<N> and publish a release on {self.repo}: approve its steps on the Desk")
        try:
            rel = wait_until("the release", published, minutes * 60, every=30)
            self.result["release"] = f"{rel['tagName']} published" + (" (draft)" if rel.get("isDraft") else "")
        except (Failed, TimeoutError) as e:
            self.result["release"] = f"NOT published: {e}"

    # -- the dry run: the merge queue against the fake GitHub --

    def dry_queue(self, repo_dir: Path) -> None:
        a = self.make_project("A", "L3-review", repo_dir, self.folder, "a fake pull request, linked by the script")
        b = self.make_project("B", "L4-ship", repo_dir, f"{self.folder}_b", "a fake pull request, linked by the script")
        for key, p, n in (("A", a, 7), ("B", b, 8)):
            head = f"{n:x}" * 40
            self.fake.add(n, head[:40], f"factory/{key.lower()}", f"Acceptance {key}")
            api = f"{self.url}/api/projects/{p['uid']}/tickets/{p['ticket']}"
            http("POST", api + "/stage", {"stage": "review", "pr": f"{FAKE_REPO}#{n}"})
            http("POST", api + "/reviews", {"head": head[:40], "verdict": "pass", "verified": ["the fake check"]})
        try:
            wait_until("the Desk's merge question for #7", lambda: self.merge_questions(7) or None, 180, every=3)
        except (Failed, TimeoutError):
            say(f"calls the fake GitHub did not know: {sorted(set(self.fake.unknown))[:12]}")
            raise
        say("L3-review: the merge queue asks the person on the Desk to merge #7")
        self.result["passed_head_a"] = "7" * 40
        self.refused_reads("A", f"{FAKE_REPO}#7", 7)
        wait_until("#8 merged by the queue", lambda: 8 in self.fake.merged or None, 180, every=3)
        view = {"state": "MERGED", "headRefOid": "8" * 40, "mergeCommit": {"oid": ""}}
        self.result["merge_b"] = merge_verdict(view, "8" * 40, bool(self.asked.get(8)), "L4-ship",
                                               self.recorded_merge("B", 8, 120))
        if 7 in self.fake.merged:
            self.result["merge_b"] = {"ok": False, "why": "#7 (L3-review) was merged with nobody's yes"}
        say(f"L4-ship: {self.result['merge_b']['why']}")
        if self.fake.unknown:
            say(f"calls the fake GitHub did not know: {sorted(set(self.fake.unknown))[:12]}")

    def held(self) -> bool:
        r = self.result
        refused = r.get("refused") or {}
        keys = ("ci_gate", "ci_queue_page", "pr_gate", "pr_github_page")
        ok = all((refused.get(k) or {}).get("ok") for k in keys) and refused.get("reopened") \
            and not refused.get("merged_while_refused") and (r.get("merge_b") or {}).get("ok")
        if self.dry:
            return bool(ok)
        return bool(ok and (r.get("ci_a") or {}).get("ok") and (r.get("merge_a") or {}).get("ok")
                    and (r.get("comment") or {}).get("ok") and (r.get("changes") or {}).get("ok")
                    and (not self.release or str(r.get("release", "")).endswith("published")))

    def report(self, code: int) -> None:
        r = self.result
        head = run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], self.env, 30).stdout.strip()

        def v(key):
            x = r.get(key)
            return ("yes: " if x.get("ok") else "NO: ") + x.get("why", "") if isinstance(x, dict) else (x or "not reached")
        refused = r.get("refused") or {}
        lines = ["", "---- TR-1890 acceptance result ----",
                 f"tested commit: {head}",
                 f"Copilot CLI: {'the stand-in of the tests (dry run)' if self.dry else self.copilot_version()}",
                 f"repo: {FAKE_REPO + ' (fake GitHub, dry run)' if self.dry else self.repo}",
                 f"Copilot sign-in, per station: {json.dumps(r.get('copilot_sign_in')) if r.get('copilot_sign_in') else 'not reached'}",
                 f"GitHub credential of the scratch Tares: {r.get('github_credential') or 'not reached'}",
                 f"project A (L3-review) pull request: {r.get('pr_a') or ('fake #7' if self.dry else 'not reached')}",
                 f"CI failed on the first head, green on the corrected head: {v('ci_a') if not self.dry else 'not run (dry run)'}",
                 f"how the builder learned of the CI failure: {json.dumps(r['builder_told_ci']) if r.get('builder_told_ci') else 'not seen in its turns'}",
                 f"reviews of project A (head, verdict): {json.dumps(r.get('reviews_a')) if r.get('reviews_a') else 'not reached'}",
                 f"refused CI read ({refused.get('ci_how', 'not reached')}):",
                 f"  gate closed and names the permission: {v_of(refused, 'ci_gate')}",
                 f"  merge queue page names it: {v_of(refused, 'ci_queue_page')}",
                 f"refused pull request read (the relay answered 404):",
                 f"  gate closed and names the permission: {v_of(refused, 'pr_gate')}",
                 f"  project GitHub page names it: {v_of(refused, 'pr_github_page')}",
                 f"  merged while refused: {'YES (wrong)' if refused.get('merged_while_refused') else 'no'}; "
                 f"gate open again after: {'yes' if refused.get('reopened') else 'NO' if 'reopened' in refused else 'not reached'}",
                 f"project A merged after the person's yes on the Desk: {v('merge_a') if not self.dry else 'not answered (dry run)'}",
                 f"project B (L4-ship) pull request: {r.get('pr_b') or ('fake #8' if self.dry else 'not reached')}",
                 f"a plain GitHub comment: {v('comment')}",
                 f"a formal request for changes: {v('changes')}",
                 f"what they did in Tares: {json.dumps(r['intake']) if r.get('intake') else 'not reached'}",
                 f"project B merged by the queue, nobody asked: {v('merge_b')}",
                 f"releaser: {r.get('release') or ('not run (--release not given)' if not self.release else 'not reached')}",
                 f"exit code: {code}", "-----------------------------------"]
        print("\n".join(lines), flush=True)

    def teardown(self) -> None:
        for x in (self.relay, self.fake):
            if x:
                try:
                    x.stop()
                except Exception:  # noqa: BLE001
                    pass
        super().teardown()


def v_of(d: dict, key: str) -> str:
    x = d.get(key)
    return ("yes: " if x.get("ok") else "NO: ") + x.get("why", "") if isinstance(x, dict) else "not reached"


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--repo", default=builder.DEFAULT_REPO, help=f"the throwaway GitHub repo (default {builder.DEFAULT_REPO})")
    ap.add_argument("--release", action="store_true", help="also run the releaser: a tag and a GitHub release on the repo")
    ap.add_argument("--denied-token-env", help="an env var holding a token without Checks and Commit statuses read: "
                                               "the refused CI read is then GitHub's own")
    ap.add_argument("--reviewer-token-env", help="an env var holding another account's token, for the formal request "
                                                 "for changes (GitHub refuses one on your own pull request); a real "
                                                 "run needs it")
    ap.add_argument("--timeout", type=int, default=10800, help="seconds the whole run may take (default 10800)")
    ap.add_argument("--dry-run", action="store_true", help="stand-in Copilot and GitHub; exits 10 when the plumbing works")
    ap.add_argument("--keep", action="store_true", help="keep the scratch folder (logs are in it)")
    ap.add_argument("--workdir", help="the scratch folder (default: a new temp folder)")
    ap.add_argument("--crew-home", help="the crew home (default <workdir>/crew); refused when it is the live one")
    ap.add_argument("--crew-name", help="the crew name (default smoke-<pid>); must start with smoke-")
    args = ap.parse_args(argv)
    made = not args.workdir
    if made:
        args.workdir = tempfile.mkdtemp(prefix="copilot-acceptance-")
    s = AcceptanceSmoke(args)
    try:
        s.prepare()
    except Refused as e:
        print(f"copilot_acceptance_smoke: refusing to start: {e}", file=sys.stderr)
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
            s.ci_ready()
        s.start_tares()
        s.set_runtime()
        s.settings()
        s.connect_github()
        repo_dir = s.clone()
        if not s.dry:
            s.github_ready(repo_dir)
            s.gate_file(repo_dir)
        s.crew_up()
        s.copilot_signed_in()
        if s.dry:
            s.dry_queue(repo_dir)
            code = base.EXIT_DRY_OK if s.held() else base.EXIT_FAIL
            if code == base.EXIT_DRY_OK:
                say("dry run ok: the merge queue, the Desk question, the refused reads and the L4-ship merge work")
        else:
            s.first_look()
            s.run_a(repo_dir, minutes * 0.45)
            s.run_b(repo_dir, minutes * 0.35)
            if s.release:
                s.run_release(minutes * 0.2)
            code = base.EXIT_OK if s.held() else base.EXIT_FAIL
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
