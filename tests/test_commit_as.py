"""Commit as: the Tares bot, or the person's own GitHub account (TR-1426).

Run: .venv/bin/python tests/test_commit_as.py   (no network: Tares Cloud is a server on 127.0.0.1,
GitHub is faked in-process)

Covers, against in-process cells:
 - the choice: "bot" by default; PUT /api/factory/setup/commit-as saves a person's own choice; a bad
   value, a station, a key with no person, a key that only acts as the one person, a read key, a
   project key and the system credential cannot choose; the system credential always gets the bot;
 - where "me" is not offered (an address unset or unusable, no Tares Cloud credential): Setup shows
   the bot only, "me" is refused and a stored "me" counts as bot;
 - the token route with "me": the user's token and identity as kind "user", the request the cloud is
   sent, nothing kept between calls; 409 user_not_linked (not linked, no email, no broker credential
   following the repository) with the page that links an account and no token of any kind; the
   refusals that came before it still apply; the broker secret goes only to the token broker's
   origin, redirects are not followed, and every other failure is a 502 that quotes nothing;
 - GET /api/factory/setup: the commit_as block when linked, not linked and not answered, over one
   and over several Tares Cloud credentials; how long each answer is kept (linked five minutes, not
   linked ten seconds, not answered thirty), per person and credential, never read by the token
   route; a saved "me" still told once the last such credential is gone, so it can be switched back;
 - no user token, installation token, personal token or broker secret is printed, logged, answered
   outside the token field, or written anywhere but the credential that holds it.
"""
import asyncio
import contextlib
import io
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, ROOT)
from _env import scrub_os_environ
scrub_os_environ()

_TMP = tempfile.mkdtemp(prefix="tares-commit-as-")
DATA = os.path.join(_TMP, "data")
os.makedirs(DATA)
os.environ["TARES_HOME"] = os.path.join(DATA, "on")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = ROOT_KEY = "root-secret"
os.environ["TARES_PUBLIC_URL"] = "https://cell.example.com"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
LINK_ENV, CONNECT_ENV = "TARES_GITHUB_USER_LINK_URL", "TARES_GITHUB_CONNECT_URL"
for name in (LINK_ENV, CONNECT_ENV, "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
             "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(name, None)

import httpx

ROUTE = "/api/factory/github/token"
SETUP = "/api/factory/setup"
CHOOSE = "/api/factory/setup/commit-as"
BROKER_SECRET = "brk-secret-91c7e2"
PAT = "github_pat_ADM111"
# every fake token starts with one of these, which is what the leak check looks for
MARKS = ("ghu_", "ghs_", "github_pat")
OFF = {"value": "bot", "linked": False, "login": None, "link_url": None}
USER_FIELDS = {"token", "expires_at", "kind", "login", "name", "email"}
# the GitHub accounts Tares Cloud knows, by email
ACCOUNTS = {"ann@example.com": ("annhub", "Ann Hub", "11+annhub@users.noreply.github.com"),
            "bob.alt@example.com": ("bobhub", "Bob Hub", "bob@users.noreply.github.com"),
            "solo@example.com": ("solohub", "Solo Hub", "solo@users.noreply.github.com")}
# "how:field", the cloud's answer with one field changed. A display name may be missing from the
# GitHub account (null, empty, blank); every other change here leaves an answer that cannot be used.
NAMELESS = ("null:name", "empty:name", "blank:name")
BAD_FIELDS = ("null:token", "empty:token", "blank:token", "absent:token",
              "null:login", "empty:login", "absent:login",
              "null:email", "empty:email", "blank:email", "number:email", "newline:email",
              "empty:expires_at", "blank:expires_at", "number:expires_at", "newline:expires_at",
              "absent:name", "number:name", "newline:name", "newline:login")

PASS = FAIL = 0


def check(label, cond, detail=""):
    """Printed past the capture below, so a failure's detail is not read back as a leak."""
    global PASS, FAIL
    if cond:
        PASS += 1; print(f"  ok   {label}", file=sys.__stdout__)
    else:
        FAIL += 1; print(f"  FAIL {label}  {detail}", file=sys.__stdout__)


def section(title):
    print(f"== {title} ==", file=sys.__stdout__)


# ── Tares Cloud, on this machine ───────────────────────────────────────────────

STATE = {"mode": "ok", "n": 0, "by": {}}     # "by": a mode for one installation id
HITS: list = []           # (server, method, path, bearer, body) of every request a server got
ISSUED: list = []         # every user token the cloud issued


def issue(email):
    login, name, commit_email = ACCOUNTS[email]
    STATE["n"] += 1
    token = f"ghu_{login}_{STATE['n']}"
    ISSUED.append(token)
    return {"token": token, "expires_at": "2027-01-01T00:00:00Z", "login": login, "name": name,
            "email": commit_email}


class Cloud(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body=None, raw=None, location=None):
        data = raw if raw is not None else json.dumps(body).encode()
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body = json.loads(raw) if raw else None
        bearer = (self.headers.get("authorization") or "").removeprefix("Bearer ")
        HITS.append((self.server.label, self.command, self.path, bearer, body))
        if self.path == "/api/github/token":        # the broker: a token for the App's bot
            STATE["n"] += 1
            return self._send(200, {"token": f"ghs_bot_{STATE['n']}",
                                    "expires_at": "2027-01-01T00:00:00Z",
                                    "app_slug": "tares-cloud", "bot_id": 5550})
        if self.path != "/api/github/user-token":   # where a followed redirect would land
            return self._send(200, issue("ann@example.com"))
        if bearer != BROKER_SECRET:
            return self._send(401, {"detail": "unknown installation or wrong secret"})
        mode = STATE["by"].get((body or {}).get("installation_id"), STATE["mode"])
        marked = "ghu_in_error"
        if mode == "unlinked":
            return self._send(404, {"detail": "not_linked"})
        if mode == "401":
            return self._send(401, {"detail": "unknown installation or wrong secret",
                                    "token": marked})
        if mode in ("500", "503"):
            return self._send(int(mode), {"detail": f"{marked} {bearer}", "token": marked})
        if mode == "404-other":
            return self._send(404, {"detail": f"Not Found {marked}"})
        if mode == "409":
            return self._send(409, {"detail": "not_linked", "token": marked})
        if mode == "text":
            return self._send(200, raw=f"<html>{marked} {bearer}</html>".encode())
        if mode == "list":
            return self._send(200, [marked])
        if mode == "redirect":
            return self._send(307, {"token": marked}, location="/elsewhere")
        if mode == "drop":
            self.close_connection = True
            return None
        if mode == "slow":
            time.sleep(1.0)
        if body["email"] not in ACCOUNTS:
            return self._send(404, {"detail": "not_linked"})
        answer = issue(body["email"])
        if mode == "incomplete":
            del answer["email"]
        if mode == "blank-login":
            answer["login"] = " "
        if mode == "newline":
            answer["token"] += "\npassword=other"
        if mode == "number-token":
            answer["token"] = 12345
        if mode == "no-expiry-field":
            del answer["expires_at"]
        if mode == "null-expiry":
            answer["expires_at"] = None
        if mode == "extra":
            answer["refresh_token"] = "ghu_in_error_refresh"
        how, _, field = mode.partition(":")        # "null:name": one field of the answer changed
        if field:
            if how == "absent":
                del answer[field]
            else:
                answer[field] = {"null": None, "empty": "", "blank": " \t ", "number": 7,
                                 "newline": f"{answer[field]}\nx"}[how]
        return self._send(200, answer)


def serve(label):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Cloud)
    server.label = label
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


CLOUD_SERVER, CLOUD = serve("cloud")
OTHER_SERVER, OTHER = serve("other")
ENDPOINT = f"{CLOUD}/api/github/user-token"
CONNECT = f"{CLOUD}/api/github/connect?workspace=acme%20co&from=cell"
LINK = f"{CLOUD}/api/github/signin?workspace=acme%20co&from=cell"


def offered(endpoint=ENDPOINT, connect=CONNECT):
    for name, value in ((LINK_ENV, endpoint), (CONNECT_ENV, connect)):
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


# ── GitHub, in-process ─────────────────────────────────────────────────────────

GITHUB_CALLS: list = []


def fake_github(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    GITHUB_CALLS.append((request.method, path))
    if path == "/user":
        return httpx.Response(200, json={"login": "pat-owner", "id": 4, "name": "Pat",
                                         "email": "pat@example.com"})
    if path.startswith("/repos/"):
        return httpx.Response(200, json={"permissions": {"pull": True, "push": True}})
    return httpx.Response(404, json={"message": "Not Found"})


class Routed(httpx.AsyncHTTPTransport):
    """GitHub is faked, this machine is reached, nothing else is."""

    async def handle_async_request(self, request):
        if request.url.host == "api.github.com":
            return fake_github(request)
        if request.url.host not in ("127.0.0.1", "localhost"):
            return httpx.Response(599, text="unexpected host")
        return await super().handle_async_request(request)


_RealClient = httpx.AsyncClient


class PatchedClient(_RealClient):
    def __init__(self, *a, **kw):
        if "transport" not in kw:
            kw["transport"] = Routed()
        super().__init__(*a, **kw)


httpx.AsyncClient = PatchedClient

from tares import commit_as, daemon, github_app, github_credentials, session_store

SEEN: list = []           # every response of this run, minus the one field that may hold a token
HANDED: list = []         # the tokens the route answered with
CAPTURED = io.StringIO()  # what the cell printed and logged


class _Capture(logging.Handler):
    def emit(self, record):
        CAPTURED.write(self.format(record) + "\n")


def H(key, **more):
    return {"Authorization": f"Bearer {key}", **more} if key else dict(more)


def client(app, base_url="http://t"):
    return _RealClient(transport=httpx.ASGITransport(app=app), base_url=base_url, timeout=30)


def keep(r):
    """Remember a response for the leak check, without the route's own `token` field."""
    SEEN.append(str(dict(r.headers)))
    if r.request.url.path == ROUTE and r.status_code == 200:
        body = r.json()
        HANDED.append(body.pop("token", None))
        SEEN.append(json.dumps(body))
    else:
        SEEN.append(r.text)
    return r


def forget_calls():
    HITS.clear(); GITHUB_CALLS.clear()


def user_calls():
    return [h for h in HITS if h[2] == "/api/github/user-token"]


def bot_calls():
    return [h for h in HITS if h[2] == "/api/github/token"]


async def ask(cx, repo="acme/app", key=None, params=None, **headers):
    forget_calls()
    github_app.forget("cloud")        # a bot token is minted afresh, so a mint is seen
    hdrs = H(key, **{k.replace("_", "-"): v for k, v in headers.items()})
    return keep(await cx.get(ROUTE, params={"repo": repo, **(params or {})}, headers=hdrs))


async def choose(cx, value, key, **headers):
    return keep(await cx.put(CHOOSE, headers=H(key, **headers), json={"value": value}))


async def setup(cx, key):
    """(response, the commit_as block or None)."""
    forget_calls()
    r = keep(await cx.get(SETUP, headers=H(key)))
    block = r.json()["tools"]["github"].get("commit_as") if r.status_code == 200 else None
    return r, block


async def add_broker(cx, repositories, key=ROOT_KEY, name="cloud", installation=101,
                     token_url=f"{CLOUD}/api/github/token"):
    r = keep(await cx.post("/api/integrations/github", headers=H(key), json={
        "name": name, "kind": "app_broker", "token_url": token_url,
        "broker_secret": BROKER_SECRET, "installation_id": installation, "account": "acme",
        "webhook_secret": "whsec", "repositories": repositories}))
    assert r.status_code == 201, r.text


async def relist(cx, repositories, name="cloud"):
    r = keep(await cx.put(f"/api/integrations/github/{name}", headers=H(ROOT_KEY),
                          json={"name": name, "repositories": repositories}))
    assert r.status_code < 300, r.text


def drop_credentials(store):
    for c in store.list_github_credentials():
        store.delete_github_credential(c["name"])
        github_credentials.forget_repos(c["name"])


def projects(store):
    store.create_project("uc_team", "Team")
    store.set_handover("uc_team", [{"path": "/src/app", "name": "acme/app"}], None, "test",
                       datetime.now(timezone.utc))
    for repo in ("acme/other", "acme/second"):
        store.create_ticket("uc_team", "builder", f"work in {repo}", repo=repo)


def refused_unlinked(r):
    body = r.json()
    return (r.status_code == 409 and set(body) == {"code", "link_url", "detail"}
            and body["code"] == "user_not_linked" and body["link_url"] == LINK
            and "Tares bot" in body["detail"])


@contextlib.contextmanager
def quoting_errors():
    """The real transports fail with an error whose text quotes the whole request: the broker
    secret, the email and all. Yields the texts raised. The test's own client is not touched."""
    raised: list = []

    def fail(self, request):
        raised.append(f"cannot send to {request.url}: {dict(request.headers)} {request.content!r}")
        raise httpx.ConnectError(raised[-1])

    async def fail_async(self, request):
        fail(self, request)

    real = httpx.AsyncHTTPTransport.handle_async_request, httpx.HTTPTransport.handle_request
    httpx.AsyncHTTPTransport.handle_async_request = fail_async
    httpx.HTTPTransport.handle_request = fail
    try:
        yield raised
    finally:
        httpx.AsyncHTTPTransport.handle_async_request, httpx.HTTPTransport.handle_request = real


# ── scenarios ──────────────────────────────────────────────────────────────────

async def the_choice(cx, store, k, who):
    section("the choice")
    offered()
    r = await ask(cx, key=k["ann"])
    check("by default a person's key gets the bot",
          r.status_code == 200 and r.json()["kind"] == "app_broker"
          and r.json()["login"] == "tares-cloud[bot]" and not user_calls(), r.text)
    _, block = await setup(cx, k["ann_admin"])
    check("by default Setup says bot", block and block["value"] == "bot", str(block))
    r = await choose(cx, "me", k["ann"])
    check("a person's own key, not an admin, chooses me",
          r.status_code == 200 and r.json() == {"value": "me"}, f"{r.status_code} {r.text}")
    check("it is stored per person",
          store.get_setting(f"commit_as:{who['ann']}") == "me"
          and store.get_setting(f"commit_as:{who['bob']}") is None)
    _, block = await setup(cx, k["ann_admin"])
    check("Setup says me", block and block["value"] == "me", str(block))
    _, block = await setup(cx, k["bob_admin"])
    check("another person still has the bot", block and block["value"] == "bot", str(block))
    r = await choose(cx, "bot", k["ann_admin"])
    check("and back to bot, with another key of the same person",
          r.status_code == 200 and store.get_setting(f"commit_as:{who['ann']}") == "bot", r.text)
    await choose(cx, "me", k["ann"])

    for bad in ("you", "", "Me", None, 1, ["me"], {"value": "me"}):
        r = await choose(cx, bad, k["ann"])
        check(f"value {bad!r}: 400", r.status_code == 400, f"{r.status_code} {r.text}")
    r = keep(await cx.put(CHOOSE, headers=H(k["ann"]), json={}))
    check("no value: 400", r.status_code == 400, f"{r.status_code} {r.text}")
    check("a refused value changes nothing", store.get_setting(f"commit_as:{who['ann']}") == "me")

    r = await choose(cx, "bot", k["ann"], **{"X-Tares-Station": "crew-build-x"})
    check("a station: 403, nothing changes",
          r.status_code == 403 and "station" in r.text
          and store.get_setting(f"commit_as:{who['ann']}") == "me", f"{r.status_code} {r.text}")
    for key, label, status in ((k["nobody"], "a key with no person", 403),
                               (k["ann_read"], "a read key", 403),
                               (k["project"], "a project key", 403),
                               (None, "no key", 401),
                               (ROOT_KEY, "the system credential", 403)):
        for value in ("me", "bot"):
            r = await choose(cx, value, key)
            check(f"{label} cannot choose {value}: {status}", r.status_code == status,
                  f"{r.status_code} {r.text}")
    check("no setting was written for anyone else",
          store.get_setting(f"commit_as:{who['ann']}") == "me"
          and all(store.get_setting(f"commit_as:{p}") is None
                  for p in (who["bob"], who["cat"], "local")))
    r = await ask(cx, key=ROOT_KEY)
    check("the system credential gets the bot",
          r.status_code == 200 and r.json()["kind"] == "app_broker" and not user_calls(), r.text)
    _, block = await setup(cx, ROOT_KEY)
    check("Setup for the system credential: the bot only, no call",
          block == OFF and not user_calls(), f"{block} {HITS}")


async def own_token(cx, store, k, who):
    section("me, linked")
    offered()
    STATE["mode"] = "ok"
    r = await ask(cx, key=k["ann"])
    first = r.json()
    check("the person's own token and identity, as kind user",
          r.status_code == 200 and set(first) == USER_FIELDS and first["kind"] == "user"
          and first["token"].startswith("ghu_annhub_") and first["login"] == "annhub"
          and first["name"] == "Ann Hub" and first["email"] == "11+annhub@users.noreply.github.com"
          and first["expires_at"] == "2027-01-01T00:00:00Z", r.text)
    check("Cache-Control: no-store", r.headers.get("cache-control") == "no-store", str(r.headers))
    check("the cloud is sent the broker secret, the installation and the primary email, once",
          HITS == [("cloud", "POST", "/api/github/user-token", BROKER_SECRET,
                    {"installation_id": 101, "email": "ann@example.com"})], str(HITS))
    check("no bot token is minted and GitHub is not asked", not bot_calls() and not GITHUB_CALLS,
          f"{HITS} {GITHUB_CALLS}")
    here: list = []          # where this request ran a database statement on the event loop
    watched = session_store.ON_LOOP_HERE.set(here)
    try:
        r = await ask(cx, key=k["ann"])
    finally:
        session_store.ON_LOOP_HERE.reset(watched)
    check("finding whose token to hand out runs no statement on the event loop",
          r.status_code == 200 and r.json()["kind"] == "user"
          and not [w for w in here if "commit_as.py" in w], str(here))
    r = await ask(cx, key=k["ann"])
    check("no token is kept: asked again, the cloud answers a new one",
          r.status_code == 200 and r.json()["token"] != first["token"] and len(user_calls()) == 1,
          r.text)
    r = await ask(cx, key=k["ann"], X_Tares_Station="crew-build-x", X_Tares_Role="builder")
    check("a station of that person gets the person's token",
          r.status_code == 200 and r.json()["login"] == "annhub", r.text)
    r = await ask(cx, key=k["ann"], params={"person": who["bob"], "email": "bob.alt@example.com"})
    check("the person is the key's, never a request parameter",
          r.status_code == 200 and r.json()["login"] == "annhub"
          and user_calls()[0][4]["email"] == "ann@example.com", f"{r.text} {HITS}")
    r = await ask(cx, key=k["bob"])
    check("another person who did not choose me gets the bot",
          r.status_code == 200 and r.json()["kind"] == "app_broker" and not user_calls(), r.text)
    STATE["mode"] = "null-expiry"
    r = await ask(cx, key=k["ann"])
    check("a token with no expiry is passed on",
          r.status_code == 200 and r.json()["expires_at"] is None, r.text)
    STATE["mode"] = "extra"
    r = await ask(cx, key=k["ann"])
    check("anything else the cloud answers is dropped",
          r.status_code == 200 and set(r.json()) == USER_FIELDS, str(sorted(r.json())))
    for mode in NAMELESS:
        STATE["mode"] = mode
        r = await ask(cx, key=k["ann"])
        body = r.json()
        check(f"{mode}: an account with no display name commits under its login",
              r.status_code == 200 and set(body) == USER_FIELDS and body["name"] == "annhub"
              and body["login"] == "annhub" and body["token"].startswith("ghu_annhub_")
              and body["email"] == "11+annhub@users.noreply.github.com",
              f"{r.status_code} {r.text}")
    STATE["mode"] = "ok"

    section("me, not linked")
    await choose(cx, "me", k["bob"])
    r = await ask(cx, key=k["bob"])
    check("not linked: 409 user_not_linked with the page that links, and no token",
          refused_unlinked(r), f"{r.status_code} {r.text}")
    check("only the primary email is sent, and no other token is asked for",
          [h[4] for h in HITS] == [{"installation_id": 101, "email": "bob@example.com"}]
          and not GITHUB_CALLS, str(HITS))
    r = await ask(cx, key=k["ann"])
    check("one person not linked changes nothing for another", r.json().get("login") == "annhub",
          r.text)
    await choose(cx, "me", k["cat"])
    r = await ask(cx, key=k["cat"])
    check("no email: 409, nothing is sent anywhere",
          refused_unlinked(r) and "email" in r.json()["detail"] and not HITS and not GITHUB_CALLS,
          f"{r.status_code} {r.text} {HITS}")


async def which_repository(cx, store, k):
    section("me, which repository")
    offered()
    STATE["mode"] = "ok"
    for key in ("ann", "ann_admin"):
        r = await ask(cx, "acme/other", k[key])
        check(f"{key}: no broker credential follows it: 409, no token, no call",
              refused_unlinked(r) and "acme/other" in r.json()["detail"] and not HITS,
              f"{r.status_code} {r.text} {HITS}")
    store.upsert_github_credential("pat", PAT, "token", "", "pat-owner")
    r = await ask(cx, "acme/other", k["ann_admin"])
    check("a personal token that follows it is not used instead",
          refused_unlinked(r) and not HITS and not GITHUB_CALLS, f"{r.text} {GITHUB_CALLS}")
    r = await ask(cx, "acme/other", k["bob_admin"])
    check("nor for another person who chose me", refused_unlinked(r) and not GITHUB_CALLS, r.text)
    r = await ask(cx, "acme/app", k["ann_admin"])
    check("with a personal token stored, a followed repository still gives the user token",
          r.status_code == 200 and r.json()["kind"] == "user" and not GITHUB_CALLS, r.text)
    r = await ask(cx, "acme/other", ROOT_KEY)
    check("(the personal token does follow it: the system credential gets it)",
          r.status_code == 200 and r.json()["kind"] == "pat", r.text)
    store.delete_github_credential("pat")

    r = await ask(cx, "acme/nowhere", k["ann"])
    check("a repository no project names: 403, no call",
          r.status_code == 403 and r.json()["code"] == "repo_not_allowed" and not HITS, r.text)
    r = await ask(cx, "acme", k["ann"])
    check("a malformed repository: 400, no call", r.status_code == 400 and not HITS, r.text)
    await relist(cx, ["acme/app", "acme/second", "acme/unnamed"])
    r = await ask(cx, "acme/app", k["ann"])
    check("a key that is not an admin, and a credential listing more than its projects name: 403, "
          "no call", r.status_code == 403 and r.json()["code"] == "repo_not_allowed" and not HITS,
          f"{r.status_code} {r.text} {HITS}")
    r = await ask(cx, "acme/app", k["ann_admin"])
    check("an admin key of the same person gets the user token",
          r.status_code == 200 and r.json()["kind"] == "user", r.text)
    await relist(cx, ["acme/app", "acme/second"])


async def cloud_failures(cx, store, k):
    section("me, the cloud fails")
    offered()
    for mode in ("401", "503", "500", "404-other", "409", "text", "list", "incomplete",
                 "blank-login", "newline", "number-token", "no-expiry-field", "redirect", "drop",
                 *BAD_FIELDS):
        STATE["mode"] = mode
        r = await ask(cx, key=k["ann"])
        body = r.json()
        check(f"{mode}: 502 with a plain detail and nothing else",
              r.status_code == 502 and set(body) == {"detail"}
              and body["detail"].startswith("could not get your GitHub token:")
              and not any(m in r.text for m in MARKS) and BROKER_SECRET not in r.text
              and "wrong secret" not in r.text, f"{r.status_code} {r.text}")
        check(f"{mode}: one call, no redirect followed, no bot token",
              len(HITS) == 1 and len(user_calls()) == 1 and not GITHUB_CALLS, str(HITS))
    STATE["mode"] = "ok"

    section("an error that quotes the request")
    with quoting_errors() as raised:
        r = await ask(cx, key=k["ann"])
        check("the token route says the error's type and nothing of its text",
              r.status_code == 502 and r.json() == {"detail": "could not get your GitHub token: "
                                                    "could not reach Tares Cloud (ConnectError)"},
              f"{r.status_code} {r.text}")
        commit_as._statuses.clear()
        before = len(CAPTURED.getvalue())
        r, block = await setup(cx, k["ann_admin"])
        said = CAPTURED.getvalue()[before:]
        check("Setup cannot tell, and logs the error's type and nothing of its text",
              r.status_code == 200 and block["linked"] is None
              and "[commit as] could not check whether a GitHub account is linked: ConnectError\n"
              in said and BROKER_SECRET not in said and "ann@example.com" not in said,
              f"{block} {said[-400:]}")
        check("(both errors did quote the secret and the email)",
              len(raised) == 2 and all(BROKER_SECRET in t and "ann@example.com" in t
                                       for t in raised), str(len(raised)))
    commit_as._statuses.clear()

    section("the broker secret stays on its origin")
    for endpoint, label in ((f"{OTHER}/api/github/user-token", "another port"),
                            (ENDPOINT.replace("127.0.0.1", "localhost"), "another host name"),
                            (ENDPOINT.replace("http://", "https://"), "another scheme")):
        offered(endpoint)
        r = await ask(cx, key=k["ann"])
        check(f"{label}: 502 and nothing is sent",
              r.status_code == 502 and "nothing was sent" in r.json()["detail"] and not HITS
              and BROKER_SECRET not in r.text, f"{r.status_code} {r.text} {HITS}")
        commit_as._statuses.clear()
        r, block = await setup(cx, k["ann_admin"])
        check(f"{label}: Setup cannot tell, and sends nothing",
              r.status_code == 200 and block["linked"] is None and not HITS, f"{block} {HITS}")
    offered(f"{CLOUD.replace('127.0.0.1', 'localhost')}/api/github/user-token")
    found = commit_as.Urls("https://c.example:443/u", "")
    cred = {"name": "x", "config": {"broker_secret": "s", "token_url": "https://C.example/t"}}
    check("a default port written out is the same origin",
          commit_as._post(found, cred, 1, "e@x.y")["url"] == "https://c.example:443/u")
    offered()


async def not_offered(cx, store, k, who):
    section("where me is not offered")
    store.set_setting(f"commit_as:{who['ann']}", "me")
    cases = ((None, CONNECT, "the user-link address unset"),
             (ENDPOINT, None, "the connect address unset"),
             ("", CONNECT, "the user-link address empty"),
             ("ftp://127.0.0.1/u", CONNECT, "a user-link address that is not http"),
             ("not an address", CONNECT, "a user-link address that is not an address"),
             (ENDPOINT.replace("//", "//who:pw@"), CONNECT, "a user-link address with a login"),
             (ENDPOINT, f"{CLOUD}/api/github/install", "a connect address with another path"),
             (ENDPOINT, "/api/github/connect", "a connect address with no host"))
    for endpoint, connect, label in cases:
        offered(endpoint, connect)
        commit_as._statuses.clear()
        r, block = await setup(cx, k["ann_admin"])
        check(f"{label}: Setup shows the bot only, no call", block == OFF and not user_calls(),
              f"{block} {HITS}")
        r = await choose(cx, "me", k["ann"])
        check(f"{label}: me is refused with a reason",
              r.status_code == 409 and "Tares bot" in r.json()["detail"], f"{r.status_code} {r.text}")
        r = await ask(cx, key=k["ann"])
        check(f"{label}: a stored me counts as bot",
              r.status_code == 200 and r.json()["kind"] == "app_broker" and not user_calls(), r.text)
    offered(None, None)
    r = await choose(cx, "bot", k["bob"])
    check("bot can still be chosen", r.status_code == 200, r.text)
    store.set_setting(f"commit_as:{who['bob']}", "me")
    offered()
    r = await ask(cx, key=k["ann"])
    check("offered again, the stored me is back",
          r.status_code == 200 and r.json()["kind"] == "user", r.text)

    saved = store.list_github_credentials()
    drop_credentials(store)
    gone = {"value": "me", "linked": False, "login": None, "link_url": None}
    r, block = await setup(cx, k["ann_admin"])
    check("no credential left: a saved me is still told, not offered, no call",
          block == gone and not HITS, str(block))
    _, block = await setup(cx, ROOT_KEY)
    check("no credential left: the system credential still sees the bot", block == OFF, str(block))
    offered(None, None)
    _, block = await setup(cx, k["ann_admin"])
    check("no credential and no address: the bot only", block == OFF and not HITS, str(block))
    offered()
    r = await choose(cx, "me", k["ann"])
    check("no credential at all: me is refused",
          r.status_code == 409 and "Tares Cloud" in r.json()["detail"], r.text)
    r = await ask(cx, key=k["ann"])
    check("no credential at all: 404 no_credential",
          r.status_code == 404 and r.json()["code"] == "no_credential", r.text)
    r = await choose(cx, "bot", k["ann"])
    _, block = await setup(cx, k["ann_admin"])
    check("no credential left: they switch back to bot", r.status_code == 200 and block == OFF,
          f"{r.status_code} {block}")
    store.set_setting(f"commit_as:{who['ann']}", "me")
    store.upsert_github_credential("pat", PAT, "token", "", "pat-owner")
    r, block = await setup(cx, k["ann_admin"])
    check("only a personal token: a saved me is still told, no call",
          block == gone and not HITS, str(block))
    r = await choose(cx, "me", k["ann"])
    check("only a personal token: me is refused", r.status_code == 409, r.text)
    r = await ask(cx, key=k["ann_admin"])
    check("only a personal token, stored me: 409, the token is not used",
          refused_unlinked(r) and not GITHUB_CALLS, f"{r.text} {GITHUB_CALLS}")
    await choose(cx, "bot", k["ann"])
    r = await ask(cx, key=k["ann_admin"])
    check("only a personal token: back on bot, the token route answers again",
          r.status_code == 200 and r.json()["kind"] == "pat", r.text)
    store.delete_github_credential("pat")
    assert [c["name"] for c in saved] == ["cloud"]
    cloud = saved[0]
    store.upsert_github_credential(cloud["name"], cloud.get("token") or "", "app_broker",
                                   "https://ghe.example.com/api/v3", "acme", cloud["config"])
    commit_as._statuses.clear()
    r, block = await setup(cx, k["ann_admin"])
    check("only a connection for another GitHub host: not offered, no call",
          block == OFF and not HITS, f"{block} {HITS}")
    r = await choose(cx, "me", k["ann"])
    check("only a connection for another GitHub host: me is refused", r.status_code == 409,
          f"{r.status_code} {r.text}")
    drop_credentials(store)
    await add_broker(cx, ["acme/app", "acme/second"])


async def setup_screen(cx, store, k, who):
    section("Setup")
    offered()
    for person in ("ann", "bob", "cat"):
        await choose(cx, "me", k[person])
    clock = [1000.0]
    real_now = commit_as._now
    commit_as._now = lambda: clock[0]
    try:
        commit_as._statuses.clear()
        STATE["mode"] = "ok"
        r, block = await setup(cx, k["ann_admin"])
        check("linked", block == {"value": "me", "linked": True, "login": "annhub",
                                  "link_url": LINK}, str(block))
        check("asked with the same request as the token",
              [h[1:] for h in HITS] == [("POST", "/api/github/user-token", BROKER_SECRET,
                                         {"installation_id": 101, "email": "ann@example.com"})],
              str(HITS))
        check("the connection and detail of the GitHub tool are still there",
              set(r.json()["tools"]["github"]) == {"connected", "detail", "commit_as"},
              str(r.json()["tools"]["github"]))
        kept = repr(commit_as._statuses)
        check("what is kept holds no token and no secret", "annhub" in kept
              and not any(m in kept for m in (*MARKS, BROKER_SECRET)), kept)
        _, block = await setup(cx, k["ann_admin"])
        check("a linked answer is reused", block["linked"] is True and not HITS, str(HITS))
        _, block = await setup(cx, k["bob_admin"])
        check("not linked, and another person's linked answer is not theirs",
              block == {"value": "me", "linked": False, "login": None, "link_url": LINK}
              and len(user_calls()) == 1, f"{block} {HITS}")
        clock[0] = 1009.0
        _, block = await setup(cx, k["bob_admin"])
        check("a not-linked answer is reused", block["linked"] is False and not HITS, str(HITS))
        clock[0] = 1011.0
        await setup(cx, k["bob_admin"])
        check("for ten seconds only", len(user_calls()) == 1, str(HITS))
        clock[0] = 1000.0
        _, block = await setup(cx, k["cat_admin"])
        check("no email: not linked, no call",
              block == {"value": "me", "linked": False, "login": None, "link_url": LINK}
              and not HITS, f"{block} {HITS}")
        check("linked 300 s, not linked 10 s, not told 30 s",
              commit_as.STATUS_TTL == {True: 300, False: 10, None: 30}, str(commit_as.STATUS_TTL))
        clock[0] += 299
        await setup(cx, k["ann_admin"])
        check("still kept just under five minutes", not HITS, str(HITS))
        clock[0] += 2
        _, block = await setup(cx, k["ann_admin"])
        check("asked again after five minutes", len(user_calls()) == 1 and block["linked"] is True,
              str(HITS))

        STATE["mode"] = "unlinked"
        _, block = await setup(cx, k["ann_admin"])
        check("(the kept answer still stands)", block["linked"] is True and not HITS, str(block))
        await ask(cx, key=k["ann"])
        _, block = await setup(cx, k["ann_admin"])
        check("a token request that finds no account drops the kept answer",
              block["linked"] is False and block["login"] is None and len(user_calls()) == 1,
              f"{block} {HITS}")
        STATE["mode"] = "ok"
        clock[0] += 11
        _, block = await setup(cx, k["ann_admin"])
        check("linked again once the not-linked answer is old", block["linked"] is True, str(block))
        store.update_person(who["ann"], email="ann.new@example.com")
        _, block = await setup(cx, k["ann_admin"])
        check("a new email is asked about afresh",
              block["linked"] is False and len(user_calls()) == 1, f"{block} {HITS}")
        store.update_person(who["ann"], email="ann@example.com", emails=[])

        for mode in NAMELESS:
            commit_as._statuses.clear()
            STATE["mode"] = mode
            _, block = await setup(cx, k["ann_admin"])
            check(f"{mode}: Setup says linked",
                  block == {"value": "me", "linked": True, "login": "annhub", "link_url": LINK},
                  str(block))

        cannot = {"value": "me", "linked": None, "login": None, "link_url": LINK}

        def said():
            return CAPTURED.getvalue().count("[commit as] could not check")

        for mode in ("401", "503", "500", "404-other", "text", "incomplete", "redirect", "drop",
                     "null:token", "empty:login", "null:email", "absent:name"):
            commit_as._statuses.clear()
            STATE["mode"] = mode
            before = said()
            r, block = await setup(cx, k["ann_admin"])
            check(f"{mode}: Setup still loads and says it cannot tell",
                  r.status_code == 200 and block == cannot, f"{r.status_code} {block}")
            check(f"{mode}: one call, no redirect followed, one line said",
                  len(HITS) == 1 and said() == before + 1, f"{HITS} {said() - before}")
            clock[0] += 29
            _, block = await setup(cx, k["ann_admin"])
            check(f"{mode}: just under thirty seconds later, no call and no new line",
                  block == cannot and not HITS and said() == before + 1, f"{block} {HITS}")
            clock[0] += 2
            await setup(cx, k["ann_admin"])
            check(f"{mode}: asked again after thirty seconds", len(HITS) == 1, str(HITS))
        commit_as._statuses.clear()
        STATE["mode"] = "slow"
        real_timeout, commit_as.STATUS_TIMEOUT = commit_as.STATUS_TIMEOUT, 0.2
        check("the cloud gets about five seconds", real_timeout == 5, str(real_timeout))
        r, block = await setup(cx, k["ann_admin"])
        commit_as.STATUS_TIMEOUT = real_timeout
        check("a cloud that does not answer in time: cannot tell",
              r.status_code == 200 and block["linked"] is None, str(block))
        STATE["mode"] = "ok"
        clock[0] += 31
        _, block = await setup(cx, k["ann_admin"])
        check("and linked once it answers", block["linked"] is True, str(block))
        r, _ = await setup(cx, k["ann"])
        check("Setup stays an admin's page", r.status_code == 403 and not HITS, r.text)
    finally:
        commit_as._now = real_now
        commit_as._statuses.clear()
        STATE["mode"] = "ok"


async def several_connections(cx, store, k):
    """The cloud's answer is narrowed to the installation asked about, so one does not speak for
    another."""
    section("Setup, several Tares Cloud connections")
    offered()
    await add_broker(cx, ["elsewhere/app"], name="cloud2", installation=202)
    clock = [0.0]
    real_now = commit_as._now
    commit_as._now = lambda: clock[0]

    async def at(seconds, person="ann_admin"):
        """(linked, the installations asked) of a Setup read `seconds` into the case."""
        clock[0] = 5000.0 + seconds
        _, block = await setup(cx, k[person])
        return block["linked"], [h[4]["installation_id"] for h in HITS]

    def case(**modes):
        commit_as._statuses.clear()
        STATE["by"] = {int(i[1:]): mode for i, mode in modes.items()}

    async def reads(label, *when):
        for seconds, linked, asked in when:
            got = await at(seconds)
            check(f"{label}, at {seconds} s", got == (linked, asked), f"{got} != {(linked, asked)}")

    try:
        case()
        await reads("the first says linked: nobody else is asked",
                    (0, True, [101]), (1, True, []))
        case(i101="unlinked")
        r = await at(0)
        _, block = await setup(cx, k["ann_admin"])
        check("first not linked, second linked: linked, with its login",
              r == (True, [101, 202]) and block["login"] == "annhub" and not HITS, f"{r} {block}")
        await reads("a kept linked answer settles it, nobody asked",
                    (9, True, []), (11, True, []), (299, True, []), (301, True, [101, 202]))
        case(i101="500")
        await reads("first failing, second linked",
                    (0, True, [101, 202]), (4, True, []), (31, True, []))
        case(i101="unlinked", i202="unlinked")
        await reads("neither linked: false, kept ten seconds",
                    (0, False, [101, 202]), (4, False, []), (9, False, []),
                    (11, False, [101, 202]))
        case(i101="500", i202="unlinked")
        await reads("one failing, one not linked: cannot tell, each kept for its own time",
                    (0, None, [101, 202]), (4, None, []), (11, None, [202]), (29, None, [202]),
                    (31, None, [101]))
        case(i101="unlinked", i202="503")
        await reads("one not linked, one failing: cannot tell",
                    (0, None, [101, 202]), (4, None, []), (11, None, [101]), (31, None, [101, 202]))

        case(i101="unlinked", i202="unlinked")
        await at(0)
        await at(0, "bob_admin")
        STATE["by"] = {}
        r = await ask(cx, key=k["ann"])
        check("the token route does not read what Setup keeps: asked, and answered",
              r.status_code == 200 and r.json()["kind"] == "user" and len(user_calls()) == 1, r.text)
        STATE["by"] = {101: "unlinked"}
        check("(Setup still reuses its own answer)", await at(1) == (False, []), str(HITS))
        r = await ask(cx, key=k["ann"])
        got = await at(2)
        check("a token request that finds no account drops all that is kept about the person",
              refused_unlinked(r) and got == (True, [101, 202]), f"{r.status_code} {got}")
        got = await at(3, "bob_admin")
        check("and nothing kept about another person", got == (False, []), str(got))
        kept = repr(commit_as._statuses)
        check("what is kept holds no token and no secret", "annhub" in kept
              and not any(m in kept for m in (*MARKS, BROKER_SECRET)), kept)

        # two that cannot be asked, both listed before the others
        await add_broker(cx, ["abroad/app"], name="abroad", installation=303,
                         token_url=f"{OTHER}/api/github/token")
        store.upsert_github_credential("anon", "", "app_broker", "", "x", {
            "token_url": f"{CLOUD}/api/github/token", "broker_secret": BROKER_SECRET})
        check("(both come first)", [c["name"] for c in commit_as.brokers(
            store.list_github_credentials())] == ["abroad", "anon", "cloud", "cloud2"])
        case()
        r = await at(0)
        check("connections that cannot be asked do not stop the others, and are sent nothing",
              r == (True, [101]) and {h[0] for h in HITS} == {"cloud"}, f"{r} {HITS}")
        case(i101="unlinked", i202="unlinked")
        await reads("nobody linked and two that cannot be asked: cannot tell",
                    (0, None, [101, 202]), (4, None, []))
    finally:
        commit_as._now = real_now
        commit_as._statuses.clear()
        STATE["by"] = {}
        for name in ("abroad", "anon", "cloud2"):
            store.delete_github_credential(name)
            github_credentials.forget_repos(name)


async def key_for(cx, name, **body):
    r = await cx.post("/api/keys", headers=H(ROOT_KEY), json={"name": name, **body})
    assert r.status_code < 300, r.status_code
    return r.json()["secret"]


async def many_people():
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with client(app) as cx:
            # straight into the store: adding people over HTTP is limited by the edition's seats
            who = {"ann": store.create_person("Ann", "ann@example.com")["id"],
                   "bob": store.create_person("Bob", "bob@example.com",
                                              emails=["bob.alt@example.com"])["id"],
                   "cat": store.create_person("Cat")["id"]}
            projects(store)
            await add_broker(cx, ["acme/app", "acme/second"])
            k = {}
            for person, pid in who.items():
                k[person] = await key_for(cx, person, scopes=["ingest"], person_id=pid)
                k[f"{person}_admin"] = await key_for(cx, f"{person}-admin", scopes=["admin"],
                                                     person_id=pid)
            k["ann_read"] = await key_for(cx, "ann-read", scopes=["read"], person_id=who["ann"])
            k["nobody"] = await key_for(cx, "nobody", scopes=["ingest"])
            k["project"] = await key_for(cx, "project", project="uc_team")
            await the_choice(cx, store, k, who)
            await own_token(cx, store, k, who)
            await which_repository(cx, store, k)
            await cloud_failures(cx, store, k)
            await not_offered(cx, store, k, who)
            await setup_screen(cx, store, k, who)
            await several_connections(cx, store, k)
            for path in ("/api/integrations/github", "/api/settings", "/api/keys",
                         "/api/catalog/export", "/api/factory/setup/progress", "/api/whoami"):
                keep(await cx.get(path, headers=H(ROOT_KEY)))


async def one_person():
    section("a cell with one person")
    offered()
    daemon.DATA_DIR = tempfile.mkdtemp(prefix="one-", dir=DATA)
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with client(app) as cx:
            projects(store)
            await add_broker(cx, ["acme/app"])
            store.update_person("local", email="solo@example.com")
            unbound = await key_for(cx, "unbound", scopes=["admin"])
            own = await key_for(cx, "own", scopes=["ingest"], person_id="local")
            r = await choose(cx, "me", unbound)
            check("a key that only acts as the one person cannot choose: 403",
                  r.status_code == 403, f"{r.status_code} {r.text}")
            r = await choose(cx, "me", own)
            check("a key bound to them can", r.status_code == 200, r.text)
            r = await ask(cx, key=own)
            check("and gets their token", r.status_code == 200 and r.json()["login"] == "solohub",
                  r.text)
            r = await ask(cx, key=unbound)
            check("the unbound key gets the bot",
                  r.status_code == 200 and r.json()["kind"] == "app_broker" and not user_calls(),
                  r.text)
            _, block = await setup(cx, unbound)
            check("Setup for the unbound key: the bot only", block == OFF and not HITS, str(block))


async def auth_off():
    section("auth off")
    offered()
    daemon.AUTH_TOKEN = ""
    daemon.DATA_DIR = tempfile.mkdtemp(prefix="off-", dir=DATA)
    app = daemon.make_app()
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with client(app, "http://127.0.0.1:8787") as cx:
            projects(store)
            await add_broker(cx, ["acme/app"], key=None)
            store.update_person("local", email="solo@example.com")
            store.set_setting("commit_as:local", "me")
            r = await ask(cx)
            check("with auth off the token is the bot's",
                  r.status_code == 200 and r.json()["kind"] == "app_broker" and not user_calls(),
                  r.text)
            r = await choose(cx, "me", None)
            check("with auth off nobody chooses: 403", r.status_code == 403, r.text)
            _, block = await setup(cx, None)
            check("with auth off Setup shows the bot only", block == OFF and not HITS, str(block))


async def main():
    handler = _Capture()
    handler.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    logging.captureWarnings(True)
    with contextlib.redirect_stdout(CAPTURED), contextlib.redirect_stderr(CAPTURED):
        await many_people()
        await one_person()
        await auth_off()


def database_tables(path: str):
    """(table, its rows) of every table of the database a file stands for: a SQLite file, or the
    Postgres schema a ".pgschema" note names (tests/pg_harness keeps a Store's state there).
    Nothing for any other file."""
    if path.endswith(".pgschema"):
        import psycopg
        with open(path) as f:
            schema = f.read().strip()
        with psycopg.connect(os.environ["TARES_TEST_PG"], autocommit=True) as con:
            for (t,) in con.execute("SELECT table_name FROM information_schema.tables "
                                    "WHERE table_schema = %s", [schema]).fetchall():
                yield t, con.execute(f'SELECT * FROM "{schema}"."{t}"').fetchall()
        return
    if not path.endswith(".sqlite"):
        return
    con = sqlite3.connect(path)
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        yield t, con.execute(f'SELECT * FROM "{t}"').fetchall()
    con.close()


def rows_holding(needle: str) -> tuple[int, list]:
    """(tables read, "file:table" of every database row that holds `needle`), over every database
    of the data folder. Files are read from a copy: this process still holds the originals open,
    and a byte search of a file is not enough."""
    read, found = 0, []
    copy = os.path.join(tempfile.mkdtemp(prefix="tares-commit-as-copy-"), "data")
    shutil.copytree(DATA, copy)
    for folder, _, files in os.walk(copy):
        for f in files:
            for table, rows in database_tables(os.path.join(folder, f)):
                read += 1
                if any(needle in str(row) for row in rows):
                    found.append(f"{f.removesuffix('.pgschema')}:{table}")
    return read, found


def files_holding(needle: str) -> list:
    out = []
    for folder, _, files in os.walk(_TMP):
        for f in files:
            with open(os.path.join(folder, f), "rb") as fh:
                if needle.encode() in fh.read():
                    out.append(os.path.relpath(os.path.join(folder, f), _TMP))
    return out


def leaks():
    section("no token or secret anywhere it does not belong")
    printed, answered = CAPTURED.getvalue(), "\n".join(SEEN)
    check("the run handed out user, bot and personal tokens, and the cloud issued user tokens",
          all(any(str(t).startswith(m) for t in HANDED) for m in MARKS) and len(ISSUED) > 10,
          f"{len(HANDED)} {len(ISSUED)}")
    check("the capture saw the cell's own lines", "[commit as] could not check" in printed,
          printed[-2000:])
    for needle in (*MARKS, BROKER_SECRET):
        where = [line for line in printed.splitlines() if needle in line]
        check(f"nothing printed or logged holds {needle}", not where, str(where[:5]))
        at = answered.find(needle)
        check(f"no response holds {needle} outside a token field", at < 0,
              answered[max(0, at - 200):at + 80])
    # user and installation tokens are never written: not in any file, not in any database row
    for needle in ("ghu_", "ghs_"):
        check(f"no file holds {needle}", not files_holding(needle), str(files_holding(needle)))
        read, found = rows_holding(needle)
        check(f"no database row holds {needle}", read > 20 and not found, f"{read} {found}")
    # the broker secret and a personal token are stored credentials: only their own table has them
    for needle in (BROKER_SECRET, "github_pat"):
        read, found = rows_holding(needle)
        outside = [f for f in found if not f.endswith(":github_credentials")]
        check(f"no database row but a credential's holds {needle}", read > 20 and not outside,
              f"{read} {outside}")
        others = [f for f in files_holding(needle)
                  if not f.endswith((".sqlite", "-wal", "-shm"))]
        check(f"no file but a database holds {needle}", not others, str(others))
    # the two searches find what is there, on whichever database the state is in
    _, found = rows_holding(BROKER_SECRET)
    check("(the row search finds the broker secret in its credential)",
          any(f.endswith(":github_credentials") for f in found), str(found))
    with open(os.path.join(_TMP, "planted.txt"), "w") as f:
        f.write("planted-91c7e2")
    check("(the file search finds a text planted in a file)",
          files_holding("planted-91c7e2") == ["planted.txt"], str(files_holding("planted-91c7e2")))


asyncio.run(main())
leaks()
CLOUD_SERVER.shutdown()
OTHER_SERVER.shutdown()
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
