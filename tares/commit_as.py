"""Commit as: the Tares bot, or the person's own GitHub account (TR-1426).

A person chooses on the factory Setup screen (`commit_as:<person id>`, "bot" until they say
otherwise). With "me", `GET /api/factory/github/token` hands out that person's own GitHub user
token, which the cell asks Tares Cloud for: a POST to `TARES_GITHUB_USER_LINK_URL` with the broker
secret of an app_broker credential, its installation id and the person's primary email. "me" is
offered only where that address, the page that links an account (made from
`TARES_GITHUB_CONNECT_URL`) and such a credential are all there; a "me" saved before the last such
credential went is still shown on Setup, so it can be switched back. Setup reuses for a short time
what the cloud said about a link. A user token is never stored, cached or logged, and no error
quotes the broker secret, the cloud's answer or an exception's text.
"""
from __future__ import annotations

import os
import time
from typing import NamedTuple
from urllib.parse import urlsplit, urlunsplit

import httpx

from . import github_app

VALUES = ("bot", "me")
ENDPOINT_ENV = "TARES_GITHUB_USER_LINK_URL"
CONNECT_ENV = "TARES_GITHUB_CONNECT_URL"
TOKEN_TIMEOUT = 20                  # seconds the cloud has when a station asks for the token
STATUS_TIMEOUT = 5                  # seconds the cloud has when Setup asks whether one is linked
# seconds Setup reuses an answer to that question: linked, not linked, could not be told
STATUS_TTL = {True: 300, False: 10, None: 30}
# (person, endpoint, credential, installation, email) -> (good until, linked, login). No token, no secret.
_statuses: dict[tuple, tuple[float, bool | None, str | None]] = {}


class Urls(NamedTuple):
    endpoint: str       # the cloud's POST route for a user token
    link: str           # the page where a person links their GitHub account


class NotLinked(Exception):
    """The cloud has no GitHub account for this person."""


class Failed(Exception):
    """No token from the cloud: why, in words that are safe to show and to log."""


def _web_address(value) -> httpx.URL | None:
    """`value` as an http(s) address with a host and no user name or password, else None."""
    try:
        url = httpx.URL(str(value or "").strip())
    except (httpx.InvalidURL, ValueError):
        return None
    return url if url.scheme in ("http", "https") and url.host and not url.userinfo else None


def _origin(url: httpx.URL) -> tuple:
    return url.scheme, url.host, url.port or (443 if url.scheme == "https" else 80)


def urls() -> Urls | None:
    """Both addresses, read now; None when either cannot be used."""
    endpoint = os.getenv(ENDPOINT_ENV, "").strip()
    connect = os.getenv(CONNECT_ENV, "").strip()
    if not _web_address(endpoint) or not _web_address(connect):
        return None
    page = urlsplit(connect)
    if page.path != "/api/github/connect":
        return None
    return Urls(endpoint, urlunsplit(page._replace(path="/api/github/signin")))


# ── the person's choice ─────────────────────────────────────────────────────────

def own_person(store, h, request) -> dict | None:
    """The caller, when the key is that person's own (bound to them, a console sign-in included).
    None for the system credential, with auth off, and for a key that acts as a person only because
    they are the one person on the cell."""
    person = h.current_person(request)
    kid = str((getattr(request.state, "credential", None) or {}).get("id") or "")
    if not person or not kid.startswith("key:") or store.key_person_id(kid[4:]) != person["id"]:
        return None
    return person


def choice(store, person: dict) -> str:
    return "me" if store.get_setting(f"commit_as:{person['id']}") == "me" else "bot"


def choose(store, person: dict, value: str) -> None:
    store.set_setting(f"commit_as:{person['id']}", value)


def chose_me(store, h, request) -> dict | None:
    """The caller as `own_person` tells it, when their saved choice is "me"; else None. It reads
    the store, so an async route calls it in a thread."""
    person = own_person(store, h, request)
    return person if person and choice(store, person) == "me" else None


def brokers(creds: list[dict]) -> list[dict]:
    """The credentials a user token can be asked through: Tares Cloud's, for github.com."""
    return [c for c in creds if c.get("kind") == "app_broker" and github_app.on_github_com(c)]


def unavailable(store) -> str:
    """Why "me" cannot be chosen on this cell, "" when it can."""
    if not urls():
        return ("this workspace cannot link GitHub accounts, so the crew commits as the Tares bot "
                "(committing as yourself needs Tares Cloud)")
    if not brokers(store.list_github_credentials()):
        return "connect GitHub through Tares Cloud first (Settings > GitHub)"
    return ""


# ── the cloud ───────────────────────────────────────────────────────────────────

def _post(found: Urls, cred: dict, installation: int, email: str) -> dict:
    """The request for the cloud. Failed, with nothing sent, unless the address is on the same
    origin as the credential's token broker: the broker secret goes nowhere else."""
    cfg = cred.get("config") or {}
    secret, broker = cfg.get("broker_secret"), _web_address(cfg.get("token_url"))
    if not secret or not broker:
        raise Failed(f"GitHub credential {cred.get('name')!r} has no broker URL or secret")
    if _origin(httpx.URL(found.endpoint)) != _origin(broker):
        raise Failed(f"{ENDPOINT_ENV} is not on the same address as the token broker of GitHub "
                     f"credential {cred.get('name')!r}, so nothing was sent")
    return {"url": found.endpoint, "headers": {"Authorization": f"Bearer {secret}"},
            "json": {"installation_id": installation, "email": email}}


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip()) and not any(c in v for c in "\r\n\0")


def _read(r: httpx.Response) -> dict:
    """The cloud's answer as {token, expires_at, login, name, email}. NotLinked, or Failed in words
    that quote nothing the cloud sent."""
    try:
        body = r.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    if r.status_code == 404 and body.get("detail") == "not_linked":
        raise NotLinked()
    if r.status_code != 200:
        raise Failed(f"Tares Cloud returned {r.status_code}")
    answer = {k: body.get(k) for k in ("token", "login", "name", "email")}
    name = answer["name"]
    # a GitHub account need not have a display name, and the cloud passes that on: the login does
    # no "name" key at all is refused: the answer is incomplete then, not the account nameless
    if "name" in body and (name is None or isinstance(name, str) and not name.strip()):
        answer["name"] = answer["login"]
    expires = body.get("expires_at")
    if not all(_text(v) for v in answer.values()) or "expires_at" not in body \
            or not (expires is None or _text(expires)):
        raise Failed("Tares Cloud's answer was incomplete")
    return {**answer, "expires_at": expires}


async def user_token(found: Urls, cred: dict, installation: int, email: str) -> dict:
    """{token, expires_at, login, name, email} of the person with `email`. NotLinked or Failed."""
    request = _post(found, cred, installation, email)
    try:
        async with httpx.AsyncClient(timeout=TOKEN_TIMEOUT, follow_redirects=False) as cx:
            r = await cx.post(**request)
    except Exception as e:      # its text may quote the request, so only its type is passed on
        raise Failed(f"could not reach Tares Cloud ({type(e).__name__})") from None
    return _read(r)


# ── what Setup shows ────────────────────────────────────────────────────────────

def _now() -> float:
    return time.monotonic()


def forget(person_id: str) -> None:
    """Drop everything kept about a person's linked account."""
    for key in [k for k in list(_statuses) if k[0] == person_id]:
        _statuses.pop(key, None)


def _ask(found: Urls, cred: dict, email: str) -> tuple[bool | None, str | None]:
    """(linked, login) as the cloud tells it through one credential, from the call that gets a
    token; the token is dropped at once. (None, None) when it could not be told."""
    try:
        request = _post(found, cred, github_app.installations(cred)[0]["id"], email)
        with httpx.Client(timeout=STATUS_TIMEOUT, follow_redirects=False) as cx:
            return True, _read(cx.post(**request))["login"]
    except NotLinked:
        return False, None
    except Exception as e:      # Setup still loads; only our own words or the error's type are said
        why = str(e) if isinstance(e, Failed) else type(e).__name__
        print(f"[commit as] could not check whether a GitHub account is linked: {why}")
        return None, None


def _status(found: Urls, creds: list[dict], person: dict) -> tuple[bool | None, str | None]:
    """(linked, login) of a person. The cloud has no route that only says whether an account is
    linked, and what it says holds for the installation asked about, so each credential is asked
    until one says linked. (None, None) when none did and one could not be told."""
    email = person.get("email")
    if not email:
        return False, None
    keys = [(person["id"], found.endpoint, c.get("name"),
             str((c.get("config") or {}).get("installation_id")), email) for c in creds]
    for key in keys:            # a kept "linked" settles it with nobody asked
        kept = _statuses.get(key)
        if kept and kept[1] and kept[0] > _now():
            return True, kept[2]
    unknown = False
    for key, cred in zip(keys, creds):
        kept = _statuses.get(key)
        if kept and kept[0] > _now():
            linked, login = kept[1:]
        else:
            linked, login = _ask(found, cred, email)
            _statuses[key] = (_now() + STATUS_TTL[linked], linked, login)
        if linked:
            return True, login
        unknown = unknown or linked is None
    return (None if unknown else False), None


def setup_block(store, h, request) -> dict:
    """`tools.github.commit_as` of GET /api/factory/setup, for the caller:
    {value, linked, login, link_url}. With no broker credential left there is nothing to ask or to
    link through, but the saved value is still told: the token route goes by it."""
    found = urls()
    person = own_person(store, h, request) if found else None
    if not found or not person:
        return {"value": "bot", "linked": False, "login": None, "link_url": None}
    creds = brokers(store.list_github_credentials())
    if not creds:
        return {"value": choice(store, person), "linked": False, "login": None, "link_url": None}
    linked, login = _status(found, creds, person)
    return {"value": choice(store, person), "linked": linked, "login": login,
            "link_url": found.link}
