"""What the guardrails did (TR-1682): the `guardrail_events` rows, from the three things that write
them, and the Guardrails section of the Report.

One in-process cell with auth on for each group. The crew guard and the shipper run as processes, as
a station runs them; a fake Tares takes the shipper's posts, which are then handed to the cell.
Covered:
 - the text a row keeps: which token shapes and passwords are taken out, which ids, paths and names
   stay, project secrets, NULs, and the cut that comes last;
 - the crew guard's spool: no crew home or name, broken lines, its size cap, and how much waits for
   a cell that does not take it;
 - a hook check that says no writes one scrubbed row and the same refusal no second one; an allowed
   pass writes nothing; a warn-only check is stored as a warning; a check that does not answer is a
   refusal; a store that cannot be written never breaks the check;
 - a command the crew guard refuses is spooled, sent by the shipper and stored as one row; an entry
   the cell did not take stays spooled; a grant used later writes its own row and marks the refusal
   as waived, by the person who gave it; a resend changes nothing; another crew member's grant, an
   earlier one and one for another rule waive nothing;
 - the same from a Codex station: its guard hook spools, the recorder sends;
 - a waived second check finding writes one row; lines that do not hold what a row needs are ignored
   and the ingest still answers 202;
 - the Report counts denials, waivers and grant uses, counts a warning apart, leaves out projects the
   caller cannot read, gives no text of a session the caller cannot read, and shows rows of no
   project in the factory's scope only;
 - deleting a project deletes its rows.

Run: PYTHONPATH=.:ee python tests/test_guardrail_log.py
"""
import asyncio
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, ROOT)
from _env import clean_env, scrub_os_environ

scrub_os_environ()

_TMP = tempfile.mkdtemp(prefix="tares-guardrail-log-")
TOKEN = "root-token-guardrail-log"
os.environ.update({"TARES_HOME": _TMP, "TARES_CATALOG": os.path.join(_TMP, "none.yaml"),
                   "TARES_AUTH_TOKEN": TOKEN, "TARES_EDITION": "factory",
                   "TARES_OTLP_GRPC_PORT": "off", "TARES_SECRETS_KEY": "a-key-for-this-test-only",
                   "TARES_PLUGIN_DIR": os.path.join(ROOT, "claude-plugin")})

import httpx
from sqlalchemy import select

from tares import daemon, factory, guardrail_log, project_secrets, session_codex
from tares.crew import codex_guard, codex_record
from tares.integrations import hooks, registry
from tares.integrations.guardrails import Guardrail
from tares.integrations.types import Decision
from tares.session_store.tables import guardrail_events

GUARD = os.path.join(ROOT, "claude-plugin", "hooks", "guard.py")
SHIP = os.path.join(ROOT, "claude-plugin", "scripts", "ship.py")

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def bearer(secret: str) -> dict:
    return {"Authorization": f"Bearer {secret}"}


@contextlib.asynccontextmanager
async def cell():
    """A factory cell with auth on and a database of its own: (store, root client)."""
    daemon.DATA_DIR = os.path.join(tempfile.mkdtemp(dir=_TMP), "api")
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t",
                                     headers=bearer(TOKEN)) as root:
            yield app.state.store, root


def project(s, uid, name, lead=None, private=False):
    s.create_project(uid, name, status="active", goal="g", lead_person_id=lead)
    s.set_project_kind(uid, "software_factory")
    if private:
        s.set_project_scope(uid, "private")
    return uid


def key(s, kid, scopes, person=None) -> str:
    secret = f"nvf_{kid}_{kid}-secret-for-the-test"
    s.insert_api_key(kid, kid, f"nvf_{kid}", hashlib.sha256(secret.encode()).hexdigest(), scopes,
                     person_id=person)
    return secret


def rows(s, **where) -> list[dict]:
    t = guardrail_events
    with s.sessions_db.begin() as conn:
        found = [dict(r) for r in conn.execute(select(t).order_by(t.c.at, t.c.id)).mappings()]
    return [r for r in found if all(r[k] == v for k, v in where.items())]


def digest(command: str) -> str:
    return hashlib.sha256(" ".join(command.split()).encode()).hexdigest()


# Made-up secrets, put together here so that the file holds none a scanner would report.
GH = "gh" + "p_" + "Ab1cD2eF3g" * 4
SK = "sk-" + "ant-" + "Xy7_" * 8
SLACK = "xo" + "xb-" + "1234567890-abcdefghij"
RANDOM = "Zk3fQ9aLm2Xc7Vb1Np8Rt4Wy6Hj0Dg5S" + "q2E"
PROJECT_SECRET = "correct horse battery"
# The CI secret scan reads this file, so a made-up credential and the command that carries one are put
# together here.
CURL = "cu" + "rl"
PLAIN = "abc123" + "def456"
BEARER = "abcDEF" + "123456"


# ── the text a row keeps ──────────────────────────────────────────────────────
def patterns():
    print("== the text a row keeps ==")
    spec = __import__("importlib.util").util.spec_from_file_location("guard_under_test", GUARD)
    guard = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    both = {"the cell": guardrail_log.redact, "the guard's spool": guard.spooled}
    gone = [("a GitHub token", f"git push https://x/{GH} main", GH),
            ("an API key", f"run --with {SK}", SK),
            ("a Slack token", f"post {SLACK}", SLACK),
            ("token=", f"deploy token={PLAIN}", PLAIN),
            ("password= in capitals", "DB_PASSWORD='s3cr3t pass' make up", "s3cr3t pass"),
            ("secret=", "x --env secret=qwerty12", "qwerty12"),
            ("key=", f"{CURL} 'https://x/y?key=AbC123xyz'", "AbC123xyz"),
            ("--password with a space", "login --password hunter22 now", "hunter22"),
            ("an authorization header", f"{CURL} -H 'Authorization: Bearer {BEARER}'", BEARER),
            ("a password in an address", "psql postgres://me:pa55word@db/x", "pa55word")]
    for label, text, secret in gone:
        for who, take in both.items():
            ck(f"{who} takes out {label}", secret not in take(text), take(text))
    ck("the cell takes out a long random run", RANDOM not in guardrail_log.redact(f"use {RANDOM} here"))
    ck("the cell takes out -u user:password",
       "pa55word" not in guardrail_log.redact(f"{CURL} -u me:pa55word https://x"))
    kept = [("a commit id", "git tag v2 4f2a9c1e8b7d6a5f4e3c2b1a0f9e8d7c6b5a4f3e"),
            ("a branch name", "git push origin feature/tr-1682-guardrail-events-and-the-report"),
            ("a file path", "kubectl apply -f deploy/overlays/production-eu/argus-api/deployment.yaml"),
            ("a UUID", "claude attach 3f2b8c1a-9d4e-4f6a-b2c7-1a9e8d7c6b5a"),
            ("a name in CamelCase", "pytest TestTheGuardRefusesACommandOfAnotherStation2"),
            ("a variable", "deploy token=$DEPLOY_TOKEN"),
            ("a user id and group id", "docker run -u 1000:1000 img")]
    for label, text in kept:
        ck(f"the cell keeps {label}", guardrail_log.redact(text) == text, guardrail_log.redact(text))
        if label != "a user id and group id":
            ck(f"the guard's spool keeps {label}", guard.spooled(text) == text, guard.spooled(text))
    got = guardrail_log.clean("a\x00b\n  c")
    ck("no NUL, and one line", got == "ab c", repr(got))
    ck("a project secret goes, by its name",
       guardrail_log.clean(f"say {PROJECT_SECRET}", [(PROJECT_SECRET, "[secret PHRASE]")])
       == "say [secret PHRASE]")
    got = guardrail_log.clean("x" * 190 + " " + GH)
    ck("the cut comes last: no part of a secret at the end is left, 200 characters at most",
       len(got) <= 200 and "gh" + "p_" not in got, got)
    got = guardrail_log.clean("word " * 100)
    ck("a long text is cut to 200 and says so", len(got) == 200 and got.endswith("..."), (len(got), got[-10:]))


# ── the spool's edges ─────────────────────────────────────────────────────────
def spool_edges():
    print("== the spool's edges ==")
    spec = __import__("importlib.util").util.spec_from_file_location("guard_spool_under_test", GUARD)
    guard = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    home = tempfile.mkdtemp(prefix="spool-", dir=_TMP)
    folder = os.path.join(home, guard.SPOOL)
    ck("no crew home, no name or a name that is a path: no spool",
       [guard.spool_file(h, n) for h, n in (("", "a"), (home, ""), (home, "../a"), (home, ".a"))]
       == [""] * 4)
    for env in ({}, {"FACTORY_HOME": home}, {"FACTORY_HOME": os.path.join(home, "gone"),
                                             "FACTORY_STATION": "a"}):
        guard.spool_event(env, "denial", "deploy", "Bash", "make up")
    ck("and nothing is written", os.listdir(home) == [], os.listdir(home))
    sent: list = []

    def take(entries):
        sent.extend(entries)
        return True

    guard.drain_spool(home, "a", take)
    ck("with no spool, nothing is sent", sent == [], sent)
    os.makedirs(folder)
    path = guard.spool_file(home, "a")
    with open(path, "w") as f:
        f.write('\nnot json\n[1]\nnull\n{"rule": "deploy"}\n{"rule": "cut')
    guard.drain_spool(home, "a", take)
    ck("empty, broken and non-object lines are left out and the spool is removed",
       sent == [{"rule": "deploy"}] and os.listdir(folder) == [], (sent, os.listdir(folder)))
    env = {"FACTORY_HOME": home, "FACTORY_STATION": "a"}

    def fill():
        for _ in range(guard.SPOOL_LIMIT // 500):
            guard.spool_event(env, "denial", "deploy", "Bash", "word " * 200)

    fill()
    full = os.path.getsize(path)
    guard.spool_event(env, "denial", "deploy", "Bash", "word " * 200)
    ck("a full spool takes no more",
       guard.SPOOL_LIMIT - 1000 < full <= guard.SPOOL_LIMIT and os.path.getsize(path) == full,
       (full, os.path.getsize(path)))
    guard.drain_spool(home, "a", lambda entries: False)
    guard.spool_event(env, "denial", "deploy", "Bash", "word " * 200)
    held = sorted(os.listdir(folder))
    ck("a spool the cell did not take is kept, and a new one starts",
       len(held) == 2 and held[0] == "a.jsonl" and held[1].endswith(".sending"), held)
    # what waits is just under a whole spool, so one more is claimed; after that none is
    guard.drain_spool(home, "a", lambda entries: False)
    guard.spool_event(env, "denial", "deploy", "Bash", "word " * 200)
    guard.drain_spool(home, "a", lambda entries: False)
    held = sorted(os.listdir(folder))
    ck("while a whole spool's worth waits, no more is claimed",
       len(held) == 3 and held[0] == "a.jsonl", held)


# ── a connected guardrail check ───────────────────────────────────────────────
ANSWERS: dict = {}


def make_rail(name):
    class Rail(Guardrail):
        async def check(self, stage, payload):
            answer = ANSWERS.get(name)
            if isinstance(answer, Exception):
                raise answer
            return answer
    Rail.name = name
    Rail.title = f"Fake {name}"
    Rail.settings_schema = []
    Rail.ee = False
    Rail.__init__ = lambda self, store=None: setattr(self, "store", store)
    return Rail


async def hook_checks():
    print("== a connected guardrail check ==")
    async with cell() as (s, _root):
        uid = project(s, "uc_g_hook", "hooked")
        s.set_secret(uid, "PHRASE", project_secrets.seal(PROJECT_SECRET), "test")
        for name in ("gr_block", "gr_warn"):
            registry.load()[("guardrails", name)] = make_rail(name)
        s.save_guardrail_pair("factory", None, "pre_merge", "gr_block", "block")
        s.save_guardrail_pair("factory", None, "pre_merge", "gr_warn", "warn")
        payload = {"repo": "example/shop", "pr": 7, "head": "b" * 40}
        ANSWERS.update(gr_block=Decision(allow=True), gr_warn=None)
        await hooks.run("pre_merge", uid, payload)
        ck("an allowed pass writes nothing", rows(s) == [], rows(s))
        reason = f"The diff holds {PROJECT_SECRET} and {GH}"
        ANSWERS["gr_block"] = Decision(allow=False, reason=reason)
        await hooks.run("pre_merge", uid, payload)
        got = rows(s)
        ck("a refusal writes one row: whose, which check, what it stopped",
           len(got) == 1 and (got[0]["project"], got[0]["source"], got[0]["kind"], got[0]["rule"],
                              got[0]["action"], got[0]["warn_only"])
           == (uid, "hook", "denial", "gr_block", "merge example/shop#7 at bbbbbbbbbbbb", False), got)
        ck("its reason holds neither the project's secret nor the token",
           got and got[0]["reason"] == "The diff holds [secret PHRASE] and [REDACTED]", got)
        await hooks.run("pre_merge", uid, payload)
        await hooks.run("pre_merge", uid, payload)
        ck("asked again, the same refusal is still one row", len(rows(s)) == 1, rows(s))
        await hooks.run("pre_merge", uid, {**payload, "head": "c" * 40})
        ck("a new head is a new refusal", len(rows(s)) == 2, rows(s))
        ANSWERS.update(gr_block=None, gr_warn=Decision(allow=False, reason="The change is large"))
        await hooks.run("pre_merge", uid, payload)
        warned = rows(s, rule="gr_warn")
        ck("a warn-only check is stored as a warning",
           len(warned) == 1 and warned[0]["warn_only"] is True, warned)
        ANSWERS.update(gr_block=RuntimeError("boom " + GH), gr_warn=None)
        await hooks.run("pre_merge", uid, payload)
        silent = [r for r in rows(s, rule="gr_block") if "did not answer" in r["reason"]]
        ck("a check that does not answer is a refusal, without its error",
           len(silent) == 1 and silent[0]["reason"] == "guardrail did not answer: gr_block"
           and silent[0]["warn_only"] is False, silent)
        broken = SimpleNamespace(secrets_version=s.secrets_version, all_secret_rows=s.all_secret_rows)
        try:
            guardrail_log.record_hook(broken, "pre_merge", uid, payload,
                                      [Decision(allow=False, reason="no", integration="x")])
            guardrail_log.record_lines(broken, [SimpleNamespace(payload={}, key_value="s")])
            said = "nothing raised"
        except Exception as e:  # noqa: BLE001 - the check is that there is none
            said = repr(e)
        ck("a store that cannot be written raises nothing", said == "nothing raised", said)


# ── the crew guard, the shipper and the cell ──────────────────────────────────
class FakeTares:
    """Takes the shipper's posts; `refuse` makes it fail the guard's lines."""

    def __init__(self):
        self.posts, self.refuse, outer = [], False, self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                bad = outer.refuse and b'"guard_event"' in body
                if not bad:
                    outer.posts.append((self.path, body))
                self.send_response(500 if bad else 202)
                self.end_headers()
                self.wfile.write(b"{}")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Station:
    """A crew builder's home, its guard hook and its ship hook."""

    def __init__(self, name, project_name, url):
        self.name, self.home = name, tempfile.mkdtemp(prefix="home-", dir=_TMP)
        os.makedirs(os.path.join(self.home, "stations"))
        self.env = clean_env(CLAUDE_PLUGIN_DATA=os.path.join(self.home, "plugin-data"),
                             CLAUDE_PLUGIN_OPTION_tares_url=url, FACTORY_HOME=self.home,
                             FACTORY_STATION=name, FACTORY_ROLE="builder", FACTORY_CREW="shop",
                             TARES_PROJECT=project_name)

    def grant(self, words: str):
        with open(os.path.join(self.home, "stations", self.name + ".grants"), "a") as f:
            f.write(factory.grant_line(words, "2026-12-01") + "\n")

    def guard(self, command: str, session="sess-1") -> str:
        r = subprocess.run([sys.executable, GUARD], env=self.env, capture_output=True, text=True,
                           timeout=60, input=json.dumps({
                               "tool_name": "Bash", "tool_input": {"command": command},
                               "session_id": session, "cwd": self.home}))
        return "deny" if '"deny"' in r.stdout else ("allow" if not r.returncode else r.stderr)

    def ship(self, session="sess-1"):
        subprocess.run([sys.executable, SHIP], env=self.env, capture_output=True, text=True,
                       timeout=120, input=json.dumps({"hook_event_name": "Stop",
                                                      "session_id": session, "cwd": self.home}))

    def spool(self) -> list:
        folder = os.path.join(self.home, "guard-spool")
        out = []
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            with open(os.path.join(folder, name)) as f:
                out += [json.loads(line) for line in f if line.strip()]
        return out


async def forward(root, fake) -> list:
    """The fake's posts of session lines, handed to the cell: the statuses it answered."""
    out = []
    for path, body in fake.posts:
        if path.startswith("/ingest/"):
            out.append((await root.post(path, content=body, headers={
                "Content-Type": "application/x-ndjson"})).status_code)
    return out


async def crew_guard():
    print("== the crew guard, the shipper and the cell ==")
    async with cell() as (s, root):
        ada = s.create_person("Ada")["id"]
        uid = project(s, "uc_g_crew", "shop")
        command = "kubectl apply -f deploy.yaml"
        secretive = f"kubectl apply -f other.yaml --token={GH}"
        fake = FakeTares()
        try:
            st = Station("shop-build", "shop", fake.url)
            ck("the guard refuses a deploy by a builder", st.guard(secretive) == "deny")
            kept = st.spool()
            ck("and spools it without the token",
               len(kept) == 1 and kept[0]["rule"] == "deploy" and GH not in json.dumps(kept), kept)
            fake.refuse = True
            st.ship()
            ck("an entry the cell did not take stays spooled", st.spool() == kept, st.spool())
            fake.refuse = False
            st.ship()
            ck("taken, it leaves the spool", st.spool() == [], st.spool())
            answered = await forward(root, fake)
            got = rows(s)
            ck("the cell takes the lines", answered and set(answered) == {202}, answered)
            ck("one row: the project, the crew member, the session, the rule and the command",
               len(got) == 1 and (got[0]["project"], got[0]["station"], got[0]["session"],
                                  got[0]["source"], got[0]["kind"], got[0]["rule"])
               == (uid, "shop-build", "sess-1", "guard", "denial", "deploy"), got)
            ck("the stored command holds no token", got and got[0]["action"] ==
               "kubectl apply -f other.yaml --token=[REDACTED]", got)
            await forward(root, fake)
            ck("sent again, it is still one row", len(rows(s)) == 1, rows(s))

            fake.posts.clear()
            ck("the guard refuses a second command", st.guard(command) == "deny")
            st.ship()
            await forward(root, fake)
            words = f"The builder shop-build may run `{command}`"
            s.add_grant_row("team", words, given_by=ada)
            grace = s.create_person("Grace")["id"]
            s.add_grant_row("personal", words, holder=grace, given_by=grace)
            s.add_grant_row("project", words, project=uid, given_by=grace, state="waiting")
            st.grant(words)
            fake.posts.clear()
            ck("with a grant for it, the same command is allowed", st.guard(command) == "allow")
            ck("a command that needs no grant spools nothing",
               st.guard("ls -la") == "allow" and len(st.spool()) == 1, st.spool())
            st.ship()
            await forward(root, fake)
            uses = rows(s, kind="grant")
            ck("the grant used writes a row with the grant's words",
               len(uses) == 1 and uses[0]["action"] == command and words in uses[0]["words"]
               and uses[0]["station"] == "shop-build", uses)
            waived = [r for r in rows(s, kind="denial") if r["waived_at"] is not None]
            ck("the refusal of that command, and no other, is waived",
               [r["action"] for r in waived] == [command] and len(rows(s, kind="denial")) == 2, waived)
            ck("by the person who gave the grant, with the grant's words, when it was used",
               waived and uses and waived[0]["waived_by"] == "Ada"
               and words in waived[0]["waived_reason"]
               and waived[0]["waived_at"] == uses[0]["at"], waived)
            before = rows(s)
            await forward(root, fake)
            ck("a resend changes nothing", rows(s) == before, (before, rows(s)))
        finally:
            fake.close()

        # what does not waive: lines handed to the cell directly
        def line(station, kind, rule, command, at, words=""):
            return {"type": "guard_event", "sessionId": f"sess-{station}", "timestamp": at,
                    "uuid": f"g:{station}:{kind}:{rule}:{at}", "factory_station": station,
                    "tares_project": "shop",
                    "guard": {"kind": kind, "rule": rule, "tool": "Bash", "command": command, "at": at,
                              "action_key": digest(command), "words": words,
                              "session": f"sess-{station}"}}

        def at(hour):
            return f"2026-11-25T{hour:02d}:00:00Z"

        said = '"may run it" (today)'
        await root.post("/ingest/claude_code", json=[
            line("w-1", "denial", "deploy", "kubectl apply -f a", at(10)),
            line("w-2", "grant", "deploy", "kubectl apply -f a", at(11), said),
            line("w-1", "grant", "deploy", "kubectl apply -f a", at(9), said),
            line("w-1", "grant", "tag or release", "kubectl apply -f a", at(11), said),
            line("w-1", "grant", "deploy", "kubectl apply -f b", at(11), said)])
        mine = rows(s, station="w-1", kind="denial")
        ck("another crew member's grant, an earlier one, one for another rule and one for another "
           "command waive nothing", len(mine) == 1 and mine[0]["waived_at"] is None, mine)
        await root.post("/ingest/claude_code", json=[
            line("w-3", "grant", "deploy", "kubectl apply -f c", at(11), said),
            line("w-3", "denial", "deploy", "kubectl apply -f c", at(10))])
        both = rows(s, station="w-3", kind="denial")
        ck("a refusal and its grant in one batch, the grant first: waived",
           len(both) == 1 and both[0]["waived_at"] is not None and both[0]["waived_by"] == "", both)


async def codex_station():
    print("== a Codex station ==")
    async with cell() as (s, root):
        uid = project(s, "uc_g_codex", "codex-shop")
        st = Station("shop-codex", "codex-shop", "http://127.0.0.1:9")
        payload = {"tool_name": "Bash", "tool_input": {"command": "kubectl apply -f z.yaml"},
                   "session_id": "thread-1", "cwd": st.home, "tool_use_id": "c1", "turn_id": "t1"}
        out = io.BytesIO()
        codex_guard.run(GUARD, st.env, json.dumps(payload), out)
        ck("the Codex guard hook refuses and spools",
           b'"deny"' in out.getvalue() and [e["rule"] for e in st.spool()] == ["deploy"], st.spool())
        facts: list = []
        real = codex_record._post
        codex_record._post = lambda client, found: facts.extend(found)
        try:
            sent = codex_record._send_guard_spool(
                None, SimpleNamespace(raw=st.home), "shop-codex",
                {"sessionId": "thread-1", "factory_station": "shop-codex",
                 "tares_project": "codex-shop"})
        finally:
            codex_record._post = real
        ck("the recorder sends the entry and empties the spool",
           sent == 1 and len(facts) == 1 and st.spool() == [], (sent, facts, st.spool()))
        ck("as a fact the runtime makes one line of",
           [x["type"] for x in session_codex.session_lines(facts)] == ["guard_event"], facts)
        r = await root.post("/ingest/codex", json=facts)
        await root.post("/ingest/codex", json=facts)
        got = rows(s)
        ck("the cell stores one row for it",
           r.status_code == 202 and len(got) == 1 and (got[0]["project"], got[0]["station"],
                                                       got[0]["session"], got[0]["rule"])
           == (uid, "shop-codex", "thread-1", "deploy"), (r.text, got))


async def waivers_and_bad_lines():
    print("== a waived finding, and lines a row cannot be made of ==")
    async with cell() as (s, root):
        ada = s.create_person("Ada")["id"]
        uid = project(s, "uc_g_waive", "reviewed")
        adas = key(s, "adakey", ["read", "write", "ingest"], person=ada)

        def waive(sha, **extra):
            return {"type": "challenge_waived", "sessionId": "sess-w", "uuid": f"w:{sha}",
                    "timestamp": "2026-11-25T10:00:00Z", "tares_project": uid,
                    "factory_station": "build-w",
                    "challenge": {"sha": sha, "findings": [
                        {"priority": "P1", "title": f"A key in the log {GH}", "waived": True,
                         "reason": "It is a test value"},
                        {"priority": "P2", "title": "Not waived", "waived": False}]}, **extra}

        r = await root.post("/ingest/claude_code", json=[waive("aaa")], headers=bearer(adas))
        await root.post("/ingest/claude_code", json=[waive("aaa")], headers=bearer(adas))
        got = rows(s)
        ck("one row for the waived finding, once, none for the other",
           r.status_code == 202 and len(got) == 1, (r.text, got))
        ck("what it was, who waived it and why",
           got and (got[0]["project"], got[0]["source"], got[0]["kind"], got[0]["rule"],
                    got[0]["action"], got[0]["waived_by"], got[0]["waived_reason"],
                    got[0]["station"])
           == (uid, "challenger", "waiver", "challenger review", "P1 A key in the log [REDACTED]",
               "Ada", "It is a test value", "build-w") and got[0]["waived_at"] is not None, got)
        await root.post("/ingest/claude_code", json=[waive("bbb")])
        other = [r for r in rows(s) if r["waived_by"] != "Ada"]
        ck("with no person on the credential, the crew member waived it",
           [r["waived_by"] for r in other] == ["build-w"], other)

        base = {"type": "guard_event", "sessionId": "sess-bad", "timestamp": "2026-11-25T10:00:00Z",
                "factory_station": "build-bad", "tares_project": uid}
        good = {"kind": "denial", "rule": "deploy", "tool": "Bash", "command": "x", "at": "not a time"}
        bad = ["text", None, [], {**good, "kind": "waiver"}, {**good, "kind": ["denial"]},
               {**good, "rule": ""}, {**good, "rule": {"a": 1}}]
        n = len(rows(s))
        r = await root.post("/ingest/claude_code",
                            json=[{**base, "uuid": f"b{i}", "guard": g} for i, g in enumerate(bad)]
                            + [{**base, "type": "challenge_waived", "uuid": "bw",
                                "challenge": {"findings": "none"}}])
        ck("lines that hold no row are ignored, and the ingest answers",
           r.status_code == 202 and len(rows(s)) == n, (r.status_code, r.text, rows(s)))
        r = await root.post("/ingest/claude_code", json=[{**base, "uuid": "long", "guard": {
            **good, "rule": "r" * 500, "command": "c " * 5000, "action_key": "x" * 900,
            "words": 5, "session": 9}}])
        got = rows(s, station="build-bad")
        ck("long and mistyped fields are cut or left empty",
           r.status_code == 202 and len(got) == 1 and len(got[0]["rule"]) == 80
           and len(got[0]["action"]) == 200 and got[0]["action_key"] == ""
           and got[0]["words"] == "" and got[0]["session"] == "sess-bad", got)


# ── the Report ────────────────────────────────────────────────────────────────
async def report_and_delete():
    print("== the Report's Guardrails section ==")
    async with cell() as (s, root):
        ada = s.create_person("Ada")["id"]
        bo = s.create_person("Bo")["id"]
        project(s, "uc_g_open", "open")
        project(s, "uc_g_other", "other")
        project(s, "uc_g_secret", "secret", lead=bo, private=True)
        s.link_session("uc_g_secret", "sess-closed")
        now = datetime.now(timezone.utc)
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        last = monday - timedelta(days=5)

        def line(uid, member, at, kind, rule, command, words="", session=None):
            return {"type": "guard_event", "sessionId": session or f"sess-{member}",
                    "uuid": f"r:{member}:{kind}:{command}", "timestamp": at.isoformat(),
                    "factory_station": member, "tares_project": uid,
                    "guard": {"kind": kind, "rule": rule, "tool": "Bash", "command": command,
                              "at": at.isoformat(), "action_key": digest(command), "words": words}}

        said = '"the builder may deploy" (today)'
        await root.post("/ingest/claude_code", json=[
            line("uc_g_open", "o-1", last, "denial", "deploy", "apply one"),
            line("uc_g_open", "o-1", last + timedelta(hours=1), "grant", "deploy", "apply one", said),
            line("uc_g_open", "o-1", last + timedelta(hours=2), "denial", "deploy", "apply two"),
            line("uc_g_open", "o-2", last + timedelta(hours=3), "denial", "merge a pull request",
                 "merge in a closed session", session="sess-closed"),
            line("uc_g_secret", "s-1", last, "denial", "tag or release", "the private release"),
            line("", "n-1", last, "denial", "crew halted", "no project here")])
        guardrail_log.record_hook(s, "pre_merge", "uc_g_open", {"repo": "e/r", "pr": 1, "head": "a" * 40},
                                  [Decision(allow=False, reason="Large", integration="size", warn_only=True)])

        async def section(who=None, **params):
            r = await root.get("/api/factory/report", params=params,
                               headers=bearer(who) if who else {})
            return (r.json().get("sections") or {}).get("guardrails") if r.status_code == 200 else r.text

        got = await section()
        ck("the factory's totals: denials, waivers, grant uses, and the warning apart",
           got["totals"] == {"denials": 5, "waivers": 1, "grants": 1, "warnings": 1}, got["totals"])
        week = {w["week"]: w for w in got["weeks"]}.get((monday - timedelta(days=7)).date().isoformat())
        ck("last week's counts, by rule",
           week and (week["denials"], week["waivers"], week["grants"], week["warnings"]) == (5, 1, 1, 0)
           and week["rules"] == [{"rule": "deploy", "denials": 2},
                                 {"rule": "crew halted", "denials": 1},
                                 {"rule": "merge a pull request", "denials": 1},
                                 {"rule": "tag or release", "denials": 1}], week)
        by = {p["name"]: p for p in got["projects"]}
        ck("per project, with the rows of no project in the factory's scope",
           {n: p["denials"] for n, p in by.items()} == {"open": 3, "secret": 1, "No project": 1},
           {n: p["denials"] for n, p in by.items()})
        ck("a warning is not a denial of its project",
           by["open"]["warnings"] == 1 and by["open"]["denials"] == 3
           and "size" not in [r["rule"] for r in got["rules"]], got["rules"])
        ck("the rule that stopped the most comes first, with its newest example",
           got["rules"][0]["rule"] == "deploy" and got["rules"][0]["example"]["action"] == "apply two",
           got["rules"][0])
        ck("who waived and why, and which grant who used",
           [(w["station"], w["action"], w["reason"]) for w in got["waivers"]["rows"]]
           == [("o-1", "apply one", said)]
           and [(g["station"], g["words"]) for g in got["grants"]["rows"]] == [("o-1", said)],
           (got["waivers"], got["grants"]))

        adas = key(s, "adaread", ["read"], person=ada)
        theirs = await section(adas)
        everything = json.dumps(theirs)
        ck("a person not on the private project sees none of it",
           theirs["totals"]["denials"] == 4 and "secret" not in everything
           and "private release" not in everything, everything)
        ck("a row of a session they cannot read is counted with no text of it",
           "closed session" not in everything and "o-2" not in everything, everything)
        merged = [r for r in theirs["rules"] if r["rule"] == "merge a pull request"]
        ck("and says it is not shown",
           merged and merged[0]["example"]["hidden"] is True and merged[0]["example"]["action"] == "",
           merged)
        full = await section(key(s, "boread", ["read"], person=bo))
        ck("the private project's lead sees it, and the session's text",
           full["totals"]["denials"] == 5 and "the private release" in json.dumps(full)
           and "merge in a closed session" in json.dumps(full), full)
        one = await section(scope="project:uc_g_open")
        ck("one project's scope holds its rows only",
           one["totals"]["denials"] == 3 and [p["name"] for p in one["projects"]] == ["open"]
           and "no project here" not in json.dumps(one), one["totals"])
        none = await section(scope="project:uc_g_other")
        ck("a project with none: every figure 0",
           none["totals"] == {"denials": 0, "waivers": 0, "grants": 0, "warnings": 0}
           and none["projects"] == [] and none["rules"] == [], none)
        unasked = guardrail_log.section(s, {"uc_g_open": s.get_project("uc_g_open")}, ["uc_g_open"],
                                        [(monday - timedelta(days=7)).date(), monday.date()], False)
        ck("asked for with no word of who reads, no session's text is given",
           "apply one" not in json.dumps(unasked) and unasked["totals"]["denials"] == 3, unasked)

        s.delete_project("uc_g_open")
        left = sorted(r["project"] for r in rows(s))
        ck("deleting a project deletes its rows and no others", left == ["", "uc_g_secret"], left)


async def main():
    patterns()
    spool_edges()
    await hook_checks()
    await crew_guard()
    await codex_station()
    await waivers_and_bad_lines()
    await report_and_delete()


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
