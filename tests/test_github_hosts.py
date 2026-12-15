"""One pair of settings points the cell's GitHub calls at any GitHub (github.com, a ghe.com tenant,
GitHub Enterprise Server); with neither set every address is what it was.

Run: python tests/test_github_hosts.py
"""
import asyncio
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for k in ("TARES_GITHUB_API_URL", "TARES_GITHUB_WEB_URL"):
    os.environ.pop(k, None)

import httpx

from tares import github_app, github_credentials, github_crew_token, github_hosts as gh

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def hosts(api=None, web=None):
    for k, v in (("TARES_GITHUB_API_URL", api), ("TARES_GITHUB_WEB_URL", web)):
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


async def called(fn, *a):
    """The URL `fn` POSTs or GETs, with GitHub faked: (the url, what fn returned)."""
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(201 if req.method == "POST" else 200, json={"id": 1, "login": "u"})
    real = httpx.AsyncClient
    github_app.httpx.AsyncClient = lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    try:
        out = await fn(*a)
    finally:
        github_app.httpx.AsyncClient = real
    return seen[0], out


async def main():
    # defaults: github.com, exactly the addresses the cell used before the settings existed
    ck("default api", gh.api_url() == "https://api.github.com")
    ck("default web", gh.web_url() == "https://github.com" and gh.web_host() == "github.com")
    ck("default graphql", gh.graphql_url() == "https://api.github.com/graphql")
    ck("default links", gh.repo_url("o/r") == "https://github.com/o/r"
       and gh.pr_url("o/r", 7) == "https://github.com/o/r/pull/7")
    ck("default manifest action", github_app.manifest_action() == "https://github.com/settings/apps/new"
       and github_app.manifest_action("acme") == "https://github.com/organizations/acme/settings/apps/new")
    ck("default install url", github_app.install_url("app", "s") == "https://github.com/apps/app/installations/new?state=s")
    url, _ = await called(github_app.convert_manifest, "c0de")
    ck("default conversion", url == "https://api.github.com/app-manifests/c0de/conversions", url)
    ck("a default credential is github.com", github_app.on_github_com({}))

    # a ghe.com tenant: the API is its own host, GraphQL next to REST
    hosts("https://api.acme.ghe.com/", "https://acme.ghe.com/")
    ck("tenant urls", gh.api_url() == "https://api.acme.ghe.com" and gh.web_host() == "acme.ghe.com"
       and gh.graphql_url() == "https://api.acme.ghe.com/graphql"
       and gh.pr_url("o/r", 7) == "https://acme.ghe.com/o/r/pull/7")

    # Enterprise Server: REST under /api/v3, GraphQL at /api/graphql
    hosts("https://ghe.example.com/api/v3", "https://ghe.example.com")
    ck("ghes graphql", gh.graphql_url() == "https://ghe.example.com/api/graphql")
    ck("graphql of a credential's own api", gh.graphql_url("https://api.github.com") == "https://api.github.com/graphql")
    ck("manifest action follows the host", github_app.manifest_action("acme")
       == "https://ghe.example.com/organizations/acme/settings/apps/new")
    ck("install url follows the host", github_app.install_url("app", "s")
       == "https://ghe.example.com/apps/app/installations/new?state=s")
    url, _ = await called(github_app.convert_manifest, "c0de")
    ck("conversion follows the host", url == "https://ghe.example.com/api/v3/app-manifests/c0de/conversions", url)
    url, _ = await called(github_credentials.test_credential, "tok")
    ck("token test follows the host", url == "https://ghe.example.com/api/v3/user", url)
    url, _ = await called(github_credentials.test_credential, "tok", "https://api.github.com")
    ck("a credential's own api wins", url == "https://api.github.com/user", url)
    ck("a credential on the configured host is not github.com", not github_app.on_github_com({})
       and github_app.on_github_com({"api_url": "https://api.github.com"}))

    ck("a credential's api_url is trimmed", github_app._api({"api_url": " https://x.test/api/v3/ "}) == "https://x.test/api/v3")
    ck("a blank api_url falls back to the cell's host", github_app._api({"api_url": "  "}) == gh.api_url())
    # the ticket sync's GraphQL call goes to the cell's host
    from tares import github_tickets
    seen = []
    github_tickets._transport = httpx.MockTransport(lambda req: seen.append(str(req.url)) or httpx.Response(200, json={"data": {}}))
    try:
        await github_tickets._post("tok", {})
    finally:
        github_tickets._transport = None
    ck("the ticket sync posts GraphQL to the cell's host", seen == ["https://ghe.example.com/api/graphql"], str(seen))

    # a github.com credential keeps its token on github.com while the cell's host is another one
    com = {"name": "c", "kind": "token", "token": "tok", "api_url": "https://api.github.com"}
    url, _ = await called(github_crew_token._follows, com, "o/r")
    ck("a github.com token is checked on github.com", url == "https://api.github.com/repos/o/r", url)
    url, _ = await called(github_crew_token._lookup, com, "/user", "tok")
    ck("a github.com token is looked up on github.com", url == "https://api.github.com/user", url)

    # the minimum Enterprise Server version is stated
    ck("GHES_MINIMUM is a version", re.fullmatch(r"3\.\d+", gh.GHES_MINIMUM) is not None, gh.GHES_MINIMUM)
    hosts()


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
