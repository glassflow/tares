"""Where GitHub is. `TARES_GITHUB_API_URL` and `TARES_GITHUB_WEB_URL` point every GitHub call of the
cell at github.com (the default), a `<name>.ghe.com` tenant or a GitHub Enterprise Server. A
credential that names its own `api_url` still wins over them."""
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit

API_GITHUB_COM = "https://api.github.com"
WEB_GITHUB_COM = "https://github.com"
# The first GitHub Enterprise Server with every GitHub feature Tares uses: issue dependencies
# (`blockedBy`) and `stateReason(enableDuplicate: true)`.
GHES_MINIMUM = "3.19"


def api_url() -> str:
    return (os.getenv("TARES_GITHUB_API_URL") or API_GITHUB_COM).strip().rstrip("/")


def web_url() -> str:
    return (os.getenv("TARES_GITHUB_WEB_URL") or WEB_GITHUB_COM).strip().rstrip("/")


def web_host() -> str:
    return urlsplit(web_url()).netloc


@lru_cache(maxsize=None)
def _compile(template: str, host: str) -> re.Pattern:
    hosts = sorted({"github.com", host.lower()})
    return re.compile(template.replace("{host}", "(?:" + "|".join(map(re.escape, hosts)) + ")"))


def url_pattern(template: str) -> re.Pattern:
    """`template` with `{host}` read as github.com or the configured web host, so a pasted link or
    a git remote on either is recognised."""
    return _compile(template, web_host())


def graphql_url(api: str | None = None) -> str:
    """GraphQL lives at `/graphql` on api.github.com and a ghe.com tenant, at `/api/graphql` on a
    GitHub Enterprise Server (whose REST base ends in `/api/v3`)."""
    api = (api or api_url()).rstrip("/")
    return api[:-len("/v3")] + "/graphql" if api.endswith("/api/v3") else api + "/graphql"


def repo_url(repo: str) -> str:
    return f"{web_url()}/{repo}"


def pr_url(repo: str, number: int) -> str:
    return f"{repo_url(repo)}/pull/{number}"
