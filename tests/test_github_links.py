"""Links and pasted addresses follow the cell's GitHub: a PR, repo or remote on the configured web
host is recognised and built, and github.com keeps working.

Run: python tests/test_github_links.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for k in ("TARES_GITHUB_API_URL", "TARES_GITHUB_WEB_URL"):
    os.environ.pop(k, None)

from tares import factory, factory_github, github_hosts as gh, standup
from tares.crew import stations
from tares.session_store import pr_columns

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def web(url):
    if url is None:
        os.environ.pop("TARES_GITHUB_WEB_URL", None)
    else:
        os.environ["TARES_GITHUB_WEB_URL"] = url


GHE = "https://ghe.example.com"
for host, label in ((None, "github.com"), (GHE, "ghe.example.com")):
    web(host)
    base = host or "https://github.com"
    pr = f"{base}/acme/app/pull/12"
    ck(f"{label}: a PR url is read", factory_github.parse_pr(pr) == ("acme/app", 12), str(factory_github.parse_pr(pr)))
    ck(f"{label}: a PR url without a scheme is read", factory_github.parse_pr(pr.split("://")[1] + "/files") == ("acme/app", 12))
    ck(f"{label}: a stored PR url gives its row", pr_columns.pr_key({"url": pr}) == ("acme/app", 12, "acme/app"), str(pr_columns.pr_key({"url": pr})))
    ck(f"{label}: a pasted repo url is owner/name", factory.repo_ok(f"{base}/acme/app.git") == "acme/app")
    ck(f"{label}: a pasted repo is normalised", factory.norm_repo(f"{base}/Acme/App/tree/main") == "acme/app")
    h = base.split("://")[1]
    ck(f"{label}: an ssh remote is read", factory.repo_ok(f"git@{h}:acme/app.git") == "acme/app")
    ck(f"{label}: a link is built on the host", gh.pr_url("acme/app", 12) == pr and standup._pr_url({"pr": {"repo": "acme/app", "number": 12}}) == pr)

# on a Enterprise cell github.com addresses are still read, and another host's are not
web(GHE)
ck("a github.com PR url is still read", factory_github.parse_pr("https://github.com/acme/app/pull/3") == ("acme/app", 3))
ck("another host's PR url is not", factory_github.parse_pr("https://other.example.com/acme/app/pull/3") is None)
try:
    factory.repo_ok("https://other.example.com/acme/app")
    ck("another host's repo url is refused", False)
except factory.DocError:
    ck("another host's repo url is refused", True)
rx = gh.url_pattern(stations._GITHUB_REMOTE)
ck("the crew reads an https remote on the host", rx.match("https://ghe.example.com/acme/app.git") is not None)
ck("the crew reads an ssh remote on the host", rx.match("git@ghe.example.com:acme/app.git") is not None)
ck("a dot in the host is not a wildcard", gh.url_pattern(r"{host}/x").search("gheXexample.com/x") is None)

# a host given in capitals still matches the lower-cased remote the crew reads
web("https://GHE.Example.com")
ck("the host is matched in lower case", gh.url_pattern(stations._GITHUB_REMOTE).match("git@ghe.example.com:acme/app.git") is not None)
web(None)
ck("unset: github.com only", factory_github.parse_pr("https://ghe.example.com/acme/app/pull/3") is None)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
