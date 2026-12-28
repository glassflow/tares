#!/usr/bin/env python3
"""The CodeRabbit review gate on an installed Tares, from setup to the merge and back (TR-1974).

    python scripts/coderabbit_candidate_smoke.py --python <venv>/bin/python [--older <venv>/bin/python] [--dsn <url>]

`<venv>` is a fresh environment with only the candidate wheel installed. The script starts that Tares as a
process of its own, away from any checkout, and works it over HTTP as an admin, a project's lead and another
person would. It stops the process and starts it again on the same data where a step says "restart".

GitHub, CodeRabbit and Linear are stand-ins: a small server in this script answers for api.github.com and
api.linear.app, with reviews and checks in the shape CodeRabbit gave on public pull requests (TR-1969). So this shows what the packaged Tares
does with CodeRabbit's answers. It does not show that a CodeRabbit installation gives them: that needs a real
run on a disposable repository. Nothing here reaches the network.

Four things are changed in the started process: calls to those two go to the stand-in; the clock can be
moved on (the first 60 second wait of an approval, with a restart in it, runs in real time); a stand-in
guardrail refuses the merges of one repository; and the Enterprise licence is one the test root signed, trusted
in that process alone. Everything else is the installed package.

Takes about 4 minutes. Exit codes: 0 everything held, 1 something did not.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
BOT, APP, CHECK = 136622811, 347564, "CodeRabbit"

LAUNCH = r'''
import os, sys
from datetime import date, datetime, timedelta, timezone
tmp, hub, licence = sys.argv[1:4]
sys.path.insert(0, os.path.join(tmp, "kit"))
import tares.envelope as envelope
def now_utc():
    try:
        with open(os.path.join(tmp, "offset")) as f:
            more = float(f.read() or 0)
    except OSError:
        more = 0
    return datetime.now(timezone.utc) + timedelta(seconds=more)
envelope.now_utc = now_utc
import httpx, tares, tares_ee
assert "site-packages" in tares.__file__ and "site-packages" in tares_ee.__file__, (tares.__file__, tares_ee.__file__)
from tares import factory_github, linear
class ToHub(httpx.AsyncBaseTransport):
    def __init__(self):
        self.real = httpx.AsyncHTTPTransport()
    async def handle_async_request(self, request):
        assert request.url.host in ("api.github.com", "api.linear.app"), request.url.host
        request.url = httpx.URL(hub).copy_with(raw_path=request.url.raw_path)
        return await self.real.handle_async_request(request)
    async def aclose(self):
        pass
factory_github._transport = linear._transport = ToHub()
from tares.integrations import hooks
from tares.integrations.types import Decision
decide = hooks.run
async def run(stage, project, payload, *a, **k):      # a guardrail that refuses one repository's merges
    more = [Decision(allow=False, reason="the scan found a secret", integration="stand-in scan")] \
        if stage == "pre_merge" and payload.get("repo") == "acme/guarded" else []
    return list(await decide(stage, project, payload, *a, **k) or []) + more
hooks.run = run
import licence_testkit as kit, tares.licence as L
_, root = kit.keypair(kit.ROOT_PHRASE)
L._set_root_keys_for_tests({kit.kid_of(root): root})
if licence == "valid":
    priv, _ = kit.keypair(kit.ROOT_PHRASE)
    iss, pub = kit.keypair(kit.ISSUER_PHRASE)
    today = date.today()
    cert = kit.issuer_cert(priv, pub, (today + timedelta(days=1800)).isoformat())
    os.environ["TARES_LICENSE"] = kit.sign(iss, cert, "Candidate", 5, ["enterprise"],
        (today - timedelta(days=1)).isoformat() + "T00:00:00Z", (today + timedelta(days=300)).isoformat(), "lic_candidate")
from tares.cli import run_daemon
run_daemon()
'''

RESULTS: list[tuple[bool, str]] = []


def ck(label: str, ok, detail="") -> bool:
    RESULTS.append((bool(ok), label))
    print(("  ok   " if ok else "  FAIL ") + label + ("" if ok else f"  {str(detail)[:700]}"), flush=True)
    return bool(ok)


def step(text: str) -> None:
    print(f"\n== {text} ==", flush=True)


def stamp(at: datetime | None = None) -> str:
    return (at or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── the stand-in for GitHub and CodeRabbit ───────────────────────────────────
class Hub:
    STATES = [{"id": f"s{n}", "name": name, "type": kind, "position": n} for n, (name, kind) in enumerate((
        ("Todo", "unstarted"), ("In Progress", "started"), ("In Review", "started"), ("Done", "completed")))]

    def __init__(self):
        self.lock = threading.RLock()
        self.prs: dict[str, dict] = {}
        self.merges: list[tuple[str, str, float]] = []        # every merge GitHub made: repo, commit, when
        self.asked: list[str] = []                            # every merge call, a refused one too
        self.ids = iter(range(900001, 999999))
        self.issue = {"id": "lin-1", "identifier": "LIN-1", "title": "Work in Linear", "url": "https://linear.app/x/LIN-1",
                      "sortOrder": 1.0, "updatedAt": stamp(), "state": self.STATES[0]}
        self.moves: list[str] = []                            # every state the issue in Linear was moved to
        self.stuck = threading.Event()                        # a move arrived while `hold` is set
        self.hold: threading.Event | None = None              # moves wait for it, and are lost
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                u = urlparse(self.path)
                if u.path == "/graphql" and "issueUpdate" in body.get("query", "") and hub.hold:
                    hub.stuck.set()
                    hub.hold.wait(60)
                    self.close_connection = True
                    return
                with hub.lock:
                    code, got = hub.answer(self.command, u.path.strip("/").split("/"), parse_qs(u.query), body)
                raw = b"" if got is None else json.dumps(got).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _go

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, method, p, q, body):
        if p == ["graphql"]:
            return 200, {"data": self.linear(body.get("query", ""), body.get("variables") or {})}
        repo = "/".join(p[1:3])
        if p[0] != "repos" or repo not in self.prs:
            return (200, {"login": "someone"}) if p == ["user"] else (404, {"message": "Not Found"})
        pr, what, end = self.prs[repo], p[3] if len(p) > 3 else "", p[-1]
        api = f"https://api.github.com/repos/{repo}"
        whole = {"number": 1, "title": "Work", "state": pr["state"], "merged": pr["merged"], "draft": pr["draft"],
                 "html_url": f"https://github.com/{repo}/pull/1", "url": f"{api}/pulls/1", "updated_at": stamp(),
                 "head": {"sha": pr["head"], "ref": "factory/T1", "repo": {"full_name": repo}},
                 "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": repo}},
                 "mergeable": True, "mergeable_state": "clean", "changed_files": len(pr["files"])}
        if not what:
            return 200, {"full_name": repo, "default_branch": "main", "permissions": {"push": True}}
        if what == "pulls" and method == "PUT" and end == "merge":
            self.asked.append(repo)
            if body.get("sha") != pr["head"]:
                return 409, {"message": "Head branch was modified. Review and try the merge again."}
            self.merges.append((repo, pr["head"], time.time()))
            pr.update(merged=True, state="closed")
            return 200, {"merged": True, "sha": "c" * 40}
        if what == "pulls" and end == "reviews" and method == "GET":
            if pr["answer"] != 200:
                return pr["answer"], {"message": "no"}
            if pr.pop("closes", None):       # a person closes the issue in Linear right now
                self.issue["state"] = self.STATES[-1]
            return 200, list(pr["reviews"])
        if what == "pulls" and end == "comments" and method == "GET":
            if pr["details"] != 200:
                return pr["details"], {"message": "Resource not accessible by integration"}
            return 200, list(pr["comments"])
        if what == "pulls" and end == "files":
            return 200, [{"filename": f, "additions": 1, "deletions": 0, "status": "modified"} for f in pr["files"]]
        if what == "pulls":
            return 200, [whole] if len(p) == 4 else whole
        if what == "compare":
            return 200, {"behind_by": 0, "ahead_by": 1, "files": []}
        if what == "git":
            return 204, None
        if what == "commits" and end == "status":
            return 200, {"statuses": []}
        if what == "commits" and end == "check-suites":
            left = [{"id": 1, "app": {"id": APP}, "created_at": stamp()}] if pr["suites"] else []
            return 200, {"total_count": len(left), "check_suites": left}
        if what == "commits" and end == "check-runs":
            named = {"pull_requests": [{"number": 1, "url": f"{api}/pulls/1"}]}
            runs = [{**r, **named} for r in pr["checks"] if r["head_sha"] == p[4]]
            if "check_name" not in q:
                runs.insert(0, {"id": 1, "name": "build", "status": "completed", "conclusion": pr["ci"],
                                "head_sha": p[4], "started_at": stamp(), "app": {"id": 15368, "slug": "github-actions"}})
            return 200, {"total_count": len(runs), "check_runs": runs}
        return 404, {"message": "Not Found"}

    def linear(self, query: str, v: dict) -> dict:
        """The one project in Linear, with one issue."""
        end = {"hasNextPage": False, "endCursor": None}
        if "viewer" in query:
            return {"viewer": {"id": "u1", "name": "Ada", "email": "ada@example.com", "organization": {"name": "X", "urlKey": "x"}}}
        if "issueUpdate" in query:
            self.issue["state"] = next(s for s in self.STATES if s["id"] == v["state"])
            self.moves.append(self.issue["state"]["name"])
            return {"issueUpdate": {"success": True}}
        if "team {" in query:
            return {"issue": {"id": "lin-1", "state": self.issue["state"], "team": {
                "id": "tm", "name": "Team", "states": {"nodes": self.STATES}}}}
        if "projectMilestones" in query:
            return {"project": {"projectMilestones": {"nodes": [], "pageInfo": end}}}
        if "issues(" in query:
            return {"project": {"issues": {"nodes": [self.issue], "pageInfo": end}}}
        return {"project": {"id": "lp-1", "name": "Stops", "url": "https://linear.app/x/project/stops"}}

    # what people, the builder and CodeRabbit do on GitHub
    def opened(self, repo: str, **more) -> str:
        with self.lock:
            self.prs[repo] = {"head": secrets.token_hex(20), "state": "open", "merged": False, "draft": False,
                              "reviews": [], "comments": [], "checks": [], "answer": 200, "ci": "success",
                              "details": 200, "suites": False,
                              "files": ["app.py"], **more}
            return self.prs[repo]["head"]

    def pushed(self, repo: str) -> str:
        with self.lock:
            self.prs[repo]["head"] = secrets.token_hex(20)
            return self.prs[repo]["head"]

    def checked(self, repo: str, conclusion="success", title="Review completed", status="completed") -> None:
        with self.lock:
            pr = self.prs[repo]
            pr["checks"].append({"id": next(self.ids), "name": CHECK, "status": status, "head_sha": pr["head"],
                                 "conclusion": conclusion if status == "completed" else None, "started_at": stamp(),
                                 "app": {"id": APP, "slug": "coderabbitai"}, "output": {"title": title}})

    def reviewed(self, repo: str, state: str, finding: str = "") -> int:
        with self.lock:
            self.checked(repo)
            pr, rid = self.prs[repo], next(self.ids)
            user = {"id": BOT, "login": "coderabbitai[bot]", "type": "Bot"}
            link = f"https://github.com/{repo}/pull/1#pullrequestreview-{rid}"
            pr["reviews"].append({"id": rid, "state": state, "commit_id": pr["head"], "body": "", "user": user,
                                  "submitted_at": stamp(), "html_url": link})
            if finding:
                pr["comments"].append({"id": next(self.ids), "pull_request_review_id": rid, "user": user,
                                       "path": "app.py", "line": 7, "body": finding, "html_url": link})
            return rid

    def dismissed(self, repo: str) -> None:
        with self.lock:
            self.prs[repo]["reviews"][-1]["state"] = "DISMISSED"

    def set(self, repo: str, **fields) -> None:
        with self.lock:
            self.prs[repo].update(fields)

    def merged(self, repo: str) -> list[tuple[str, str, float]]:
        with self.lock:
            return [m for m in self.merges if m[0] == repo]


# ── the installed Tares ──────────────────────────────────────────────────────
class Tares:
    def __init__(self, python: str, hub: Hub, dsn: str = ""):
        self.dsn = dsn
        self.python, self.hub, self.child = python, hub, None
        self.tmp = tempfile.mkdtemp(prefix="tares-coderabbit-candidate-")
        self.root = secrets.token_urlsafe(24)
        os.makedirs(os.path.join(self.tmp, "kit"))
        shutil.copy(os.path.join(HERE, "..", "tests", "licence_testkit.py"), os.path.join(self.tmp, "kit"))
        with open(os.path.join(self.tmp, "launch.py"), "w") as f:
            f.write(LAUNCH)
        self.offset = 0
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.log = os.path.join(self.tmp, "tares.log")

    def start(self, licence="valid") -> None:
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
        env = {**keep, "HOME": self.tmp, "TARES_HOME": os.path.join(self.tmp, "home"), "TARES_PORT": str(self.port),
               "TARES_AUTH_TOKEN": self.root, "TARES_OTLP_GRPC_PORT": "off", "TARES_EDITION": "factory",
               "TARES_PR_SYNC_SECONDS": "1", **({"TARES_STATE_DSN": self.dsn} if self.dsn else {})}
        with open(self.log, "ab") as log:
            self.child = subprocess.Popen([self.python, "launch.py", self.tmp, self.hub.url, licence], cwd=self.tmp,
                                          env=env, stdout=log, stderr=log)
        for _ in range(240):
            if self.child.poll() is not None:
                break
            try:
                if urllib.request.urlopen(f"{self.base}/health", timeout=2).status == 200:
                    return
            except OSError:
                time.sleep(0.25)
        with open(self.log, errors="replace") as f:
            raise SystemExit("the candidate did not start:\n" + f.read()[-3000:])

    def stop(self) -> None:
        if self.child and self.child.poll() is None:
            self.child.send_signal(signal.SIGTERM)
            try:
                self.child.wait(20)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()

    def kill(self) -> None:
        """Stopped with no warning, as a crash or a lost machine does."""
        self.child.kill()
        self.child.wait()

    def restart(self, licence="valid") -> None:
        self.stop()
        self.start(licence)

    def later(self, minutes: float) -> None:
        """The clock of the started process moves on; this machine's does not."""
        self.offset += minutes * 60
        path = os.path.join(self.tmp, "offset")
        with open(path + ".new", "w") as f:
            f.write(str(self.offset))
        os.replace(path + ".new", path)

    def call(self, method: str, path: str, body=None, key: str | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key or self.root}",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw or b"{}")
            except ValueError:
                return e.code, {"raw": raw[:300].decode(errors="replace")}


def until(cond, seconds: float = 25):
    """What `cond` gives once it is true, or its last answer after `seconds`."""
    end = time.time() + seconds
    while True:
        got = cond()
        if got or time.time() > end:
            return got
        time.sleep(0.3)


def run(t: Tares, hub: Hub, older: str | None = None) -> None:
    FACT = "/api/factory/integrations/review"

    def available() -> dict:
        got = t.call("GET", "/api/factory/integrations")[1]
        slot = next(s for s in got["slots"] if s["slot"] == "review")
        return next((a for a in slot["available"] if a["name"] == "coderabbit"), {})

    def pick(uid):
        return f"/api/projects/{uid}/integrations/review"

    step("without a licence")
    t.start("none")
    ck("the wheel has the integration, marked Enterprise and not usable", available().get("ee") is True
       and available().get("allowed") is False, available())
    ck("connecting it answers 402", t.call("PUT", FACT, {"name": "coderabbit", "settings": {}})[0] == 402)
    code, page = t.call("GET", "/api/factory/setup")
    ck("and setup says it needs a licence", code == 200 and "CodeRabbit" in json.dumps(page) and "licence" in json.dumps(page))
    with urllib.request.urlopen(t.base + "/", timeout=10) as r:
        ck("the wheel serves the console", r.status == 200 and b"<div id=\"root\"" in r.read())

    step("with a licence: an admin connects it, a lead picks it")
    t.restart()
    lee = t.call("POST", "/api/keys", {"name": "lee", "scopes": ["read", "ingest"],
                                       "person": {"email": "lee@example.com", "name": "Lee"}})[1]
    kim = t.call("POST", "/api/keys", {"name": "kim", "scopes": ["read", "ingest"],
                                       "person": {"email": "kim@example.com", "name": "Kim"}})[1]
    t.call("POST", "/api/integrations/github", {"name": "main", "token": "stand-in-not-a-token"})

    def project(name: str, reviewer: str | None = "coderabbit", autonomy="L4-ship", settings=None, tickets="tares",
                **pr) -> tuple[str, str, str]:
        """A project of Lee's with one ticket in review on pull request 1 of its own repository."""
        repo = f"acme/{name}"
        hub.opened(repo, **pr)
        uid = t.call("POST", "/api/projects", {"name": name, "goal": "A goal", "kind": "software_factory"})[1]["id"]
        t.call("PATCH", f"/api/projects/{uid}", {"lead_person_id": lee["person"]["id"]})
        code, got = t.call("POST", f"/api/projects/{uid}/handover",
                           {"repos": [{"name": repo, "path": f"/w/{name}"}], "autonomy": autonomy})
        assert code < 300, got
        if reviewer:
            code, got = t.call("PUT", pick(uid), {"name": reviewer, "settings": settings or {}}, lee["secret"])
            assert code == 200, got
        if tickets != "tares":
            t.call("PUT", f"/api/projects/{uid}/integrations/tickets", {"name": tickets, "settings": {}})
            code, got = t.call("PUT", f"/api/projects/{uid}/tickets/link", {"integration": tickets,
                                                                          "link_fields": {"project": "lp-1"}})
            assert code < 300, got
            return uid, "", repo
        code, got = t.call("POST", f"/api/projects/{uid}/tickets", {"title": "Work", "repo": repo})
        assert code < 300, got
        ref = (got.get("ticket") or got).get("id")
        code, got = t.call("POST", f"/api/projects/{uid}/tickets/{ref}/stage", {"stage": "review", "pr": f"{repo}#1"})
        assert code < 300, got
        return uid, ref, repo

    def removed_app() -> bool:
        """GitHub keeps the check suite of an app that is gone."""
        x, _, x_r = project("removed")
        hub.set(x_r, suites=True)
        r = t.call("POST", pick(x) + "/test", {"name": "coderabbit", "settings": {}}, lee["secret"])[1]
        said = (r.get("repos") or [{}])[0]
        return (r.get("ok") is False and said.get("state") == "seen" and "is installed on" not in said["message"]
                and "does not tell Tares whether the app is installed there now" in said["message"])

    def stage(uid, ref):
        return ticket(uid, ref).get("stage")

    def ticket(uid, ref):
        got = t.call("GET", f"/api/projects/{uid}/tickets/{ref}")[1]
        return got.get("ticket") or got

    def ready(repo):
        return t.call("GET", f"/api/factory/merge-ready?pr={repo}%231")[1]

    def why(repo):
        return "; ".join(ready(repo).get("reasons") or [])

    def desk(uid, asked="Tares review wait"):
        got = t.call("GET", "/api/desk")[1]
        return [d for d in got.get("items", got.get("desk", [])) if d.get("project") == uid and (
            d.get("asked_by") == asked)]

    ck("a lead cannot pick it before an admin connected it", t.call(
        "PUT", pick(t.call("POST", "/api/projects", {"name": "early", "goal": "g", "kind": "software_factory"})[1]["id"]),
        {"name": "coderabbit"})[0] in (400, 409, 422))
    ck("the lead's key cannot connect it", t.call("PUT", FACT, {"name": "coderabbit", "settings": {}}, lee["secret"])[0] == 403)
    code, got = t.call("PUT", FACT, {"name": "coderabbit", "settings": {}, "default": False})
    ck("an admin connects it", code == 200, got)
    code, got = t.call("POST", FACT + "/test", {"name": "coderabbit", "settings": {}})
    ck("its connection test does not pass on a credential alone", code == 200 and got.get("ok") is False
       and got.get("state") == "unverified", got)
    a, a_t, a_r = project("orders", None)
    ck("the default stays the Tares reviewer", t.call("GET", pick(a))[1]["effective"]["integration"] == "tares")
    ck("another person cannot change the project's reviewer", t.call("PUT", pick(a), {"name": "coderabbit"}, kim["secret"])[0] == 403)
    ck("its lead can", t.call("PUT", pick(a), {"name": "coderabbit", "settings": {}}, lee["secret"])[0] == 200
       and t.call("GET", pick(a))[1]["effective"]["integration"] == "coderabbit")
    code, got = t.call("POST", pick(a) + "/test", {"name": "coderabbit", "settings": {}}, lee["secret"])
    ck("the repository check says it is not verified", [r["state"] for r in got.get("repos") or []] == ["unverified"], got)

    step("changes requested, the builder's fix, a fresh approval, 60 seconds, the merge")
    hub.checked(a_r, status="in_progress", title="Review in progress")
    ck("a running review holds the merge", until(lambda: "still pending" in why(a_r)), why(a_r))
    hub.set(a_r, checks=[])
    first = hub.prs[a_r]["head"]
    hub.reviewed(a_r, "CHANGES_REQUESTED", "**Check the empty cart.** The total is wrong for no items.")
    ck("the request for changes sends the ticket back to the builder", until(lambda: stage(a, a_t) == "changes" or t.later(1.1), 40))
    rounds = ticket(a, a_t).get("reviews") or []
    ck("with the finding on it, once", len(rounds) == 1 and [("empty cart" in f["text"]) for f in rounds[0]["findings"]] == [True], rounds)
    second = hub.pushed(a_r)
    ck("the fix puts it back in review", until(lambda: stage(a, a_t) == "review" or t.later(1.1), 40))
    ck("the new commit has no review yet", first != second and not ready(a_r)["ready"] and "older commit" in why(a_r), why(a_r))
    ck("the repository check now says a review was seen here", [r["state"] for r in t.call(
        "POST", pick(a) + "/test", {"name": "coderabbit", "settings": {}}, lee["secret"])[1].get("repos") or []] == ["reviewed"])
    at = time.time()
    hub.reviewed(a_r, "APPROVED")
    ck("the approval alone does not merge it", until(lambda: "60 seconds" in why(a_r)), why(a_r))
    time.sleep(20)
    t.restart()
    ck("restart 20 seconds in: still waiting", not hub.merged(a_r) and "60 seconds" in why(a_r), why(a_r))
    until(lambda: hub.merged(a_r), 80)
    got = hub.merged(a_r)
    ck("the merge queue merges the approved commit, once, 60 seconds after the approval was seen",
       len(got) == 1 and got[0][1] == second and 59 <= got[0][2] - at <= 75, [(m[1] == second, m[2] - at) for m in got])
    ck("the ticket says merged", until(lambda: stage(a, a_t) in ("merged", "shipped"), 20), stage(a, a_t))
    ledger = t.call("GET", f"/api/projects/{a}/merge-queue")[1]
    ck("the merge queue page shows it", a_r in json.dumps(ledger) or "Nothing is waiting" in json.dumps(ledger), ledger)

    step("held: dismissed, skipped, refused, not readable")
    b, b_t, b_r = project("dismissed")
    hub.reviewed(b_r, "APPROVED")
    ck("an approval starts its wait", until(lambda: "60 seconds" in why(b_r)), why(b_r))
    hub.dismissed(b_r)
    t.later(3)
    time.sleep(4)
    ck("dismissed before the merge: not merged, though 60 seconds have passed", not hub.merged(b_r) and "dismissed" in why(b_r), why(b_r))
    c, c_t, c_r = project("skipped")
    hub.checked(c_r, "skipped", "Review skipped")
    ck("a skipped review holds it", until(lambda: "skipped" in why(c_r)), why(c_r))
    hub.set(c_r, checks=[])
    hub.checked(c_r)
    ck("so does a green check with no approval", until(lambda: "without approving" in why(c_r)), why(c_r))
    hub.set(c_r, answer=403)
    ck("missing permission: held, and it names what is missing", until(lambda: "Pull requests: read" in why(c_r)), why(c_r))
    hub.set(c_r, answer=502)
    ck("GitHub down: held", until(lambda: "502" in why(c_r)), why(c_r))
    ck("none of them merged", not hub.merged(b_r) and not hub.merged(c_r), hub.asked)

    ck("what a removed app leaves behind is told as that, not as an installation", removed_app(), hub.prs["acme/removed"])

    step("killed while the ticket's status is on its way, and a review whose comments GitHub refuses")
    code, got = t.call("PUT", "/api/factory/integrations/tickets",
                       {"name": "linear", "settings": {"api_key": "stand-in-not-a-key"}, "default": False})
    ck("Linear is connected", code == 200, got)
    s, _, s_r = project("stops", tickets="linear")
    s_t = t.call("GET", f"/api/projects/{s}/tickets")[1]["tickets"][0]["id"]
    code, got = t.call("POST", f"/api/projects/{s}/tickets/{s_t}/stage", {"stage": "review", "pr": f"{s_r}#1"})
    ck("its ticket lives there, in review", code < 300 and hub.moves == ["In Review"], (got, hub.moves))
    hub.set(s_r, details=403)
    hub.hold = threading.Event()
    hub.reviewed(s_r, "CHANGES_REQUESTED", "**Check the empty cart.** The total is wrong for no items.")
    until(lambda: hub.stuck.is_set() or t.later(1.1), 40)
    moved = stage(s, s_t)
    t.kill()
    hold, hub.hold = hub.hold, None
    hold.set()
    ck("the ticket went to changes and Tares was killed before Linear had it", hub.stuck.is_set() and moved == "changes"
       and hub.moves == ["In Review"], (moved, hub.moves))
    t.start()
    ck("started again, it moves the issue in Linear", until(lambda: hub.moves == ["In Review", "In Progress"], 40), hub.moves)
    one = ticket(s, s_t).get("reviews") or []
    ck("one round, with one finding that points at the review, and it says what could not be read",
       stage(s, s_t) == "changes" and len(one) == 1 and len(one[0]["findings"]) == 1
       and "could not be read" in one[0]["findings"][0]["text"] and "could not read" in (one[0].get("not_verified") or ""), one)
    hub.set(s_r, details=200)
    until(lambda: "empty cart" in json.dumps(ticket(s, s_t).get("reviews")) or t.later(1.1), 40)
    t.later(1.1)
    time.sleep(3)
    one = ticket(s, s_t).get("reviews") or []
    ck("once GitHub gives the comments the finding is on that round, once", len(one) == 1 and ["empty cart" in f["text"]
       for f in one[0]["findings"]] == [True] and not one[0].get("not_verified"), one)
    ck("and the issue was moved once", hub.moves == ["In Review", "In Progress"] and not hub.merged(s_r), hub.moves)

    hub.set(s_r, closes=True)
    hub.reviewed(s_r, "APPROVED")
    for _ in range(4):                  # one read of the pull request at a time, so the 60 seconds never pass
        t.later(1.1)
        if until(lambda: stage(s, s_t) != "changes", 10):
            break
    ck("the approval brings the ticket back to review", stage(s, s_t) != "changes", stage(s, s_t))
    time.sleep(2)
    hub.set(s_r, state="closed")        # nothing here is to merge
    ck("a person closed the issue before that move was written: Tares does not open it again",
       hub.moves == ["In Review", "In Progress"] and hub.issue["state"]["name"] == "Done", (hub.moves, hub.issue["state"]))
    t.restart()                         # a start reads Linear at once
    ck("and the next sync closes the ticket too", until(lambda: ticket(s, s_t).get("status") == "done", 40)
       and not hub.merged(s_r), ticket(s, s_t).get("status"))

    step("a review that does not come")
    d, d_t, d_r = project("late")
    until(lambda: ticket(d, d_t).get("review_wait"), 5)
    until(lambda: t.later(1.1) or ticket(d, d_t).get("review_wait"), 20)
    ck("the ticket says what it waits for", "Waiting for CodeRabbit" in ((ticket(d, d_t).get("review_wait") or {}).get("text") or ""), ticket(d, d_t))
    ck("no question before 30 minutes", desk(d) == [])
    t.restart()
    t.later(31)
    ck("restart, 31 minutes later: one question to a person", until(lambda: len(desk(d)) == 1, 90), desk(d))
    t.restart()
    t.later(20)
    time.sleep(5)
    asked = desk(d)
    ck("another restart and 20 minutes: still one", len(asked) == 1, asked)
    code, got = t.call("POST", f"/api/desk/{asked[0]['id']}/reply", {"words": "Yes, merge it", "choice": "Yes, merge"})
    t.later(2)
    time.sleep(4)
    ck("a person's yes to it merges nothing", code < 300 and not hub.merged(d_r) and not ready(d_r)["ready"], (code, got))
    hub.reviewed(d_r, "APPROVED")
    ck("CodeRabbit's late approval does, after its own 60 seconds", until(lambda: "60 seconds" in why(d_r)))
    t.later(1.1)
    ck("and only then", until(lambda: hub.merged(d_r)), why(d_r))

    step("CI, a guardrail and a person still decide")
    e, e_t, e_r = project("red-ci", ci="failure")
    hub.reviewed(e_r, "APPROVED")
    until(lambda: "CI is failing" in why(e_r) or stage(e, e_t) == "changes")
    t.later(2)
    time.sleep(4)
    ck("approved with failing CI: not merged", not hub.merged(e_r) and "CI is failing" in why(e_r), why(e_r))
    g, g_t, g_r = project("guarded")
    hub.reviewed(g_r, "APPROVED")
    until(lambda: "Blocked by" in why(g_r) or stage(g, g_t) == "changes")
    t.later(2)
    time.sleep(4)
    ck("approved with a guardrail against it: not merged", not hub.merged(g_r) and "Blocked by" in why(g_r), why(g_r))
    p, p_t, p_r = project("asks-person", autonomy="L3-review")
    hub.reviewed(p_r, "APPROVED")
    until(lambda: "60 seconds" in why(p_r))
    t.later(1.1)
    q = until(lambda: desk(p, "merge-queue"))
    ck("at L3-review a person is asked once the approval has stood", len(q or []) == 1 and not hub.merged(p_r), q)
    if q:
        t.call("POST", f"/api/desk/{q[0]['id']}/reply", {"words": "Yes, merge", "choice": "Yes, merge"}, lee["secret"])
        t.call("POST", f"/api/desk/{q[0]['id']}/reply", {"words": "Yes, merge", "choice": "Yes, merge"})
    ck("and their yes merges it", until(lambda: hub.merged(p_r)), why(p_r))

    step("back to the Tares reviewer, and a project that never left it")
    f, f_t, f_r = project("back", autonomy="L3-review")
    hub.reviewed(f_r, "APPROVED")
    until(lambda: "60 seconds" in why(f_r))
    ck("the lead goes back to the workspace's reviewer", t.call("DELETE", pick(f), None, lee["secret"])[0] in (200, 204)
       and t.call("GET", pick(f))[1]["effective"]["integration"] == "tares")
    t.later(3)
    time.sleep(4)
    ck("CodeRabbit's approval does not count for it", not ready(f_r)["ready"] and "not reviewed yet" in why(f_r)
       and not hub.merged(f_r), why(f_r))
    h, h_t, h_r = project("own-reviewer", None)
    hub.reviewed(h_r, "APPROVED")
    time.sleep(3)
    ck("nor on a project that always had the Tares reviewer", not ready(h_r)["ready"] and not hub.merged(h_r), why(h_r))
    code, got = t.call("POST", f"/api/projects/{h}/tickets/{h_t}/reviews", {
        "head": hub.prs[h_r]["head"], "verdict": "pass", "verified": "read the diff"})
    ck("there the Tares reviewer's own pass merges it, with no 60 second wait", code == 201
       and bool(until(lambda: hub.merged(h_r), 20)), (code, got, why(h_r)))

    step("the licence ends")
    n, n_t, n_r = project("lapsed")
    hub.reviewed(n_r, "APPROVED")
    until(lambda: "60 seconds" in why(n_r))
    t.restart("none")
    t.later(3)
    time.sleep(4)
    ck("the pick is kept, the Tares reviewer reviews, and CodeRabbit's approval does not count",
       (t.call("GET", pick(n))[1].get("choice") or {}).get("integration", (t.call("GET", pick(n))[1].get("choice") or {}).get("name")) == "coderabbit"
       and t.call("GET", pick(n))[1]["effective"]["integration"] == "tares" and not ready(n_r)["ready"]
       and not hub.merged(n_r), (t.call("GET", pick(n))[1], why(n_r)))

    if older:
        step("an older Tares on the same data, and back")
        v, v_r = n, n_r
        t.stop()
        newer, t.python = t.python, older
        t.start()
        code, got = t.call("GET", pick(v))
        t.later(3)
        time.sleep(5)
        ck("it starts, and gives the review back to the Tares reviewer", code == 200
           and got["effective"]["integration"] == "tares", got)
        ck("it takes no CodeRabbit approval for a pass of its own reviewer", not ready(v_r)["ready"] and not hub.merged(v_r), why(v_r))
        t.stop()
        t.python = newer
        t.start()
        ck("the candidate again: the project's pick is still there", t.call("GET", pick(v))[1]["effective"]["integration"]
           == "coderabbit", t.call("GET", pick(v))[1])
        ck("and the approval it had seen before merges the commit", until(lambda: t.later(0.2) or hub.merged(v_r), 40), why(v_r))
    ck("every merge was of the commit that was approved", len(hub.merges) == len({m[0] for m in hub.merges})
       == 4 + bool(older),
       [m[0] for m in hub.merges])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--python", required=True, help="the python of an environment with only the candidate wheel")
    ap.add_argument("--older", help="the python of an environment with an older Tares, to go back to on the same data")
    ap.add_argument("--dsn", default="", help="run it on this empty PostgreSQL database instead of SQLite "
                                              "(the environment needs the postgres-state extra)")
    ap.add_argument("--keep", action="store_true", help="leave the scratch folder (its store and log) behind")
    a = ap.parse_args()
    hub = Hub()
    t = Tares(os.path.abspath(a.python), hub, a.dsn)
    print("Stand-ins for GitHub and CodeRabbit; no CodeRabbit installation is used.", flush=True)
    try:
        run(t, hub, a.older and os.path.abspath(a.older))
    finally:
        t.stop()
        hub.server.shutdown()
        if a.keep:
            print(f"\nkept: {t.tmp}")
        else:
            shutil.rmtree(t.tmp, ignore_errors=True)
    bad = [label for ok, label in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)} passed, {len(bad)} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
