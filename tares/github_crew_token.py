"""A GitHub token for one repository, for the crew: `GET /api/factory/github/token`.

Who may ask: a key that belongs to a person (the stations of their crew included), the system
credential, or, with auth off, a program that is not a browser and calls the cell by `localhost`
or an IP address. The repository must be one that a project the caller can see names, on its
hand-over or on a ticket. The credential is one for the cell's GitHub host that follows the repository, App
credentials before personal tokens. For a key that is not an admin (the system credential and auth
off count as one), a personal token is never considered, and a broker credential only when the
caller's projects name every repository on its list.

An App token is asked for with PERMISSIONS only (a self-held App also narrows it to the one
repository). A personal token is handed out as stored. The answer carries the identity to commit
as. Nothing here prints a token or puts one in an error.

A person who chose to commit as themselves (tares/commit_as.py) gets their own GitHub user token
from Tares Cloud, through a broker credential that follows the repository, under the same rules, or
409 `user_not_linked`: never the bot's token or a stored one instead.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
from datetime import datetime, timezone
from typing import NamedTuple

import httpx

from . import commit_as, factory, github_app, github_credentials, github_hosts
from .factory_api import NO_PERSON

PERMISSIONS = {"contents": "write", "pull_requests": "write", "checks": "write",
               "metadata": "read"}
MIN_LIFE = 600                      # seconds an App token handed out has left, at least
IDENTITY_KEY = "commit_identity"    # where a credential's config keeps the looked-up identity
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
# a Host header: a name or address, an IPv6 address in brackets, either with a port
_HOST = re.compile(r"(?:\[(?P<v6>[^\[\]]+)\]|(?P<name>[^:\[\]@/]+))(?::[0-9]+)?")
_NOBODY = {"login": None, "name": None, "email": None}


class Refused(Exception):
    """No token: the HTTP status and the answer's body."""

    def __init__(self, status: int, detail: str, code: str | None = None, **more):
        super().__init__(detail)
        self.status = status
        self.body = ({"code": code} if code else {}) | more | {"detail": detail}


class Follow(NamedTuple):
    """How a credential follows a repository: for an App, the installation to mint on and (self-held
    App) the repository's name as GitHub lists it. Both None for a personal token."""
    installation: int | None = None
    repo_name: str | None = None


async def token_for_repo(store, h, request, repo_param: str) -> dict:
    """The answer for `?repo=`: {token, expires_at, kind, login, name, email}. Refused otherwise."""
    _check_caller(h, request)
    repo = _parse_repo(repo_param)
    # a credential for another GitHub host is never used: its token must not travel to this one
    creds = [c for c in await asyncio.to_thread(store.list_github_credentials)
             if github_app.on_cell_host(c)]
    if not creds:
        raise Refused(404, f"no {github_hosts.web_host()} credential is stored (Settings > GitHub)",
                      "no_credential")
    named = _named_by_projects(store, h)
    if repo.lower() not in named:
        raise Refused(403, f"no project you can see names the repository {repo}",
                      "repo_not_allowed")
    admin = h.is_admin(request)
    found = commit_as.urls()    # None: "me" is not offered here, and a stored "me" counts as bot
    person = await asyncio.to_thread(commit_as.chose_me, store, h, request) if found else None
    if found and person:
        return await _own_token(found, person, creds, repo, admin, named)
    if not admin:
        creds = [c for c in creds if _open_to_non_admin(c, named)]
    creds.sort(key=lambda c: not github_credentials.is_app(c))     # stable: stored order within
    cred, follow = await _first_following(creds, repo, admin)
    token, expires_at, grant = await _token(store, cred, follow)
    identity = await _identity(store, cred, token, grant)
    kind = cred.get("kind") or "token"
    return {"token": token, "expires_at": expires_at,
            "kind": "pat" if kind == "token" else kind, **identity}


async def _own_token(found: commit_as.Urls, person: dict, creds: list[dict], repo: str,
                     admin: bool, named: set[str]) -> dict:
    """The answer for a person who commits as themselves: their own user token and identity, asked
    through a broker credential that follows the repository. Refused otherwise."""
    def unlinked(detail: str) -> Refused:
        return Refused(409, f"{detail}, or set Commit as to the Tares bot", "user_not_linked",
                       link_url=found.link)

    following = [c for c in commit_as.brokers(creds) if repo.lower() in _listed(c)]
    allowed = [c for c in following if admin or _open_to_non_admin(c, named)]
    if following and not allowed:
        raise _not_followed(repo, admin)
    if not allowed:
        raise unlinked(f"no Tares Cloud GitHub connection follows {repo}: add it under "
                       "Settings > GitHub")
    if not person.get("email"):
        raise unlinked("Tares has no email address for you, which is how your GitHub account is "
                       "found: add one")
    cred, follow = await _first_following(allowed, repo, admin)
    try:
        answer = await commit_as.user_token(found, cred, follow.installation, person["email"])
    except commit_as.NotLinked:
        commit_as.forget(person["id"])
        raise unlinked("your GitHub account is not linked: link it on the factory Setup screen")
    except commit_as.Failed as e:
        raise Refused(502, f"could not get your GitHub token: {e}")
    return {**answer, "kind": "user"}


def _check_caller(h, request) -> None:
    if h.auth_off() and not _program_by_address(request):
        raise Refused(403, "with auth off, a GitHub token goes only to a program (not a browser) "
                           "that calls the cell by localhost or an IP address",
                      "repo_not_allowed")
    if not h.is_system(request) and not h.current_person(request):
        raise Refused(403, NO_PERSON, "repo_not_allowed")


def _program_by_address(request) -> bool:
    """Whether the request carries no browser header and is addressed to `localhost` or an IP
    address rather than to another name."""
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        return False
    # the header as sent: `request.url` stands in the server's own address for a malformed one
    sent = _HOST.fullmatch(request.headers.get("host", ""))
    if not sent:
        return False
    host = (sent["v6"] or sent["name"]).lower()
    if host == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _parse_repo(value: str) -> str:
    try:
        repo = factory.repo_ok(value)
    except ValueError:
        repo = None
    # `.` and `..` pass as characters but would change the path of a GitHub request
    if not repo or any(part in (".", "..") for part in repo.split("/")):
        raise Refused(400, "give the repository as ?repo=owner/name")
    return repo


def _named_by_projects(store, h) -> set[str]:
    """The repositories, in lower case, that the projects the caller can see name on a hand-over or
    as a ticket's own repository. A repository seen only in a pull request link does not count."""
    ids = [p["id"] for p in store.list_projects() if h.can_see(p)]
    names = [r.get("name") for handover in store.handovers_by_project(ids).values()
             for r in handover.get("repos") or []]
    names += [t.get("repo") for tickets in store.tickets_by_project(ids).values() for t in tickets]
    return {str(n).lower() for n in names if n}


def _listed(cred: dict) -> set[str]:
    """A broker credential's repository list, in lower case."""
    return {str(r).lower() for r in (cred.get("config") or {}).get("repositories") or []}


def _open_to_non_admin(cred: dict, named: set[str]) -> bool:
    """Whether a key that is not an admin may be handed `cred`'s token: a self-held App's, yes; a
    broker's, when `named` holds every repository on its list; a personal token, never."""
    if cred.get("kind") == "app_broker":
        return _listed(cred) <= named
    return github_credentials.is_app(cred)


async def _follows(cred: dict, repo: str) -> Follow | None:
    """How `cred` follows `repo`, or None when it does not. Raises when that could not be told."""
    want = repo.lower()
    kind = cred.get("kind") or "token"
    if kind == "app_broker":
        if want not in _listed(cred):
            return None
        installations = github_app.installations(cred)
        if not installations:
            raise ValueError("the credential has no installation")
        return Follow(installations[0]["id"])
    if kind == "app":
        failed = None
        for inst in github_app.installations(cred):
            try:
                listed = await github_app.installation_repos(cred, inst["id"])
            except ValueError as e:     # another installation may still cover the repository
                failed = failed or e
                continue
            for r in listed:
                if r["full_name"].lower() == want:
                    return Follow(inst["id"], r["full_name"].split("/", 1)[-1])
        if failed:
            raise failed
        return None
    if kind != "token" or not cred.get("token"):
        return None
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{github_app._api(cred)}/repos/{repo}",
                         headers=github_credentials._headers(cred["token"]))
    if r.status_code == 404:
        return None
    if r.status_code != 200:
        raise ValueError(f"GitHub returned {r.status_code} for {repo}")
    permissions = r.json().get("permissions") or {}
    return Follow() if permissions.get("push") is True else None


def _plain(e: Exception, what: str) -> str:
    """`what` and why. Only a ValueError's own words are passed on (ours, written to be read);
    any other error is named by its type, since its text may quote a request."""
    return f"{what}: {e}" if type(e) is ValueError else f"{what} ({type(e).__name__})"


async def _first_following(creds: list[dict], repo: str, admin: bool) -> tuple[dict, Follow]:
    failed = None
    for cred in creds:
        try:
            follow = await _follows(cred, repo)
        except Exception as e:      # a later credential may still follow the repository
            failed = failed or _plain(e, f"could not check GitHub credential {cred['name']!r}")
            continue
        if follow:
            return cred, follow
    if failed:
        raise Refused(502, failed)
    raise _not_followed(repo, admin)


def _not_followed(repo: str, admin: bool) -> Refused:
    why = f"no GitHub credential follows the repository {repo}"
    if not admin:
        why = (f"no GitHub credential for this key follows the repository {repo}: personal tokens "
               "go to admin keys only, and a broker token goes to another key only when its "
               "projects name every repository on the credential")
    return Refused(403, f"{why} (Settings > GitHub)", "repo_not_allowed")


async def _token(store, cred: dict, follow: Follow):
    """(token, expires_at or None, the App's Grant or None)."""
    try:
        if not github_credentials.is_app(cred):
            return await github_credentials.get_token(store, cred["name"]), None, None
        grant = await github_app.installation_grant(cred, follow.installation, MIN_LIFE,
                                                    PERMISSIONS, follow.repo_name)
    except github_app.PermissionsMissing:
        raise Refused(409, "the GitHub App lacks a permission the crew needs (contents, pull "
                           "requests and checks: write; metadata: read). Approve it for the App "
                           "on GitHub, then ask again", "app_permissions_missing")
    except Exception as e:
        raise Refused(502, _plain(e, f"could not get a token from GitHub credential "
                                     f"{cred['name']!r}"))
    expires = datetime.fromtimestamp(grant.exp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return grant.token, expires, grant


# ── who to commit as ────────────────────────────────────────────────────────────

def _noreply(account_id: int | None, handle: str) -> str | None:
    """The commit address of an account that keeps its email private. GitHub documents this form for
    github.com only; another host gets none, as a wrong one would credit the commit to another person."""
    if account_id and github_hosts.web_url() == github_hosts.WEB_GITHUB_COM:
        return f"{account_id}+{handle}@users.noreply.github.com"
    return None


def _bot(slug: str | None, bot_id: int | None) -> dict:
    if not slug:
        return dict(_NOBODY)
    handle = f"{slug}[bot]"
    return {"login": handle, "name": handle,
            "email": _noreply(bot_id, handle)}


async def _lookup(cred: dict, path: str, token: str) -> dict:
    """A GitHub user object, {} when it could not be read."""
    try:
        async with httpx.AsyncClient(timeout=15) as cx:
            r = await cx.get(f"{github_app._api(cred)}{path}",
                             headers=github_credentials._headers(token))
        if r.status_code == 200 and isinstance(r.json(), dict):
            return r.json()
        why = f"GitHub returned {r.status_code}"
    except Exception as e:
        why = type(e).__name__
    print(f"[github {cred['name']}] could not look up who to commit as: {why}")
    return {}


def _saved(cred: dict, key: str) -> dict | None:
    """The identity kept on the credential, if it was looked up for `key` (an App's slug, or a
    digest of a personal token)."""
    saved = (cred.get("config") or {}).get(IDENTITY_KEY)
    return saved if isinstance(saved, dict) and saved.get("for") == key else None


def _save(store, name: str, key: str, identity: dict) -> None:
    fresh = store.get_github_credential(name)     # a webhook may have changed the config meanwhile
    if fresh:
        store.update_github_credential_config(
            name, {**(fresh.get("config") or {}), IDENTITY_KEY: {"for": key, **identity}})


async def _identity(store, cred: dict, token: str, grant) -> dict:
    """{login, name, email} to commit as, all None when it cannot be told and none is kept."""
    kind = cred.get("kind") or "token"
    if kind == "app_broker":
        return _bot(grant.app_slug, grant.bot_id)
    if kind == "app":
        slug = str((cred.get("config") or {}).get("slug") or "")
        if not _SLUG.fullmatch(slug):
            return dict(_NOBODY)
        saved = _saved(cred, slug)
        if saved:
            return _bot(slug, saved.get("bot_id"))
        user = await _lookup(cred, f"/users/{slug}[bot]", token)
        bot_id = github_app.positive_int(user.get("id"))
        if not bot_id:
            return dict(_NOBODY)
        _save(store, cred["name"], slug, {"bot_id": bot_id})
        return _bot(slug, bot_id)
    key = "token:" + hashlib.sha256(token.encode()).hexdigest()[:16]
    saved = _saved(cred, key)
    if saved:
        return {k: saved.get(k) for k in _NOBODY}
    user = await _lookup(cred, "/user", token)
    login = user.get("login")
    if not login:
        return dict(_NOBODY)
    user_id = github_app.positive_int(user.get("id"))
    identity = {"login": login, "name": user.get("name") or login,
                "email": user.get("email")
                or _noreply(user_id, login)}
    if identity["email"]:
        _save(store, cred["name"], key, identity)
    return identity
