"""Ticket sync talks to the GitHub each credential was made for: a credential saved with an Enterprise
Server API address posts to that server's /api/graphql with its own token, a credential with none posts
to the cell's GitHub (github.com unless TARES_GITHUB_API_URL says otherwise), and a token never goes to
another host.

Run: python tests/test_github_tickets_hosts.py
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for k in ("TARES_GITHUB_API_URL", "TARES_GITHUB_WEB_URL"):
    os.environ.pop(k, None)

import httpx

from tares import github_tickets as gt

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


class Store:
    def __init__(self, *creds):
        self.creds = list(creds)

    def list_github_credentials(self):
        return self.creds

    def get_github_credential(self, name):
        return next((c for c in self.creds if c["name"] == name), None)


def cred(name, token, api_url=""):
    return {"name": name, "kind": "token", "token": token, "api_url": api_url}


SEEN = []


def handler(req):
    token = req.headers["authorization"].removeprefix("Bearer ")
    SEEN.append((str(req.url), token))
    repo = {"nameWithOwner": "acme/app", "url": "https://x/acme/app",
            "milestones": {"nodes": [], "pageInfo": {"hasNextPage": False}},
            "issues": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
    return httpx.Response(200, json={"data": {"repository": repo}})


gt._transport = httpx.MockTransport(handler)
LINK = {"repo": "acme/app", "issue_label": "tares:x"}


def sync(store, link=LINK):
    SEEN.clear()
    return asyncio.run(gt.fetch(store, link))


info, _ms, _issues = sync(Store(cred("ghe", "tok-ghe", "https://ghe.example.com/api/v3")))
ck("an Enterprise Server credential posts to its own /api/graphql with its own token",
   SEEN == [("https://ghe.example.com/api/graphql", "tok-ghe")] and info["credential"] == "ghe", SEEN)

sync(Store(cred("tenant", "tok-t", "https://api.acme.ghe.com")))
ck("a ghe.com tenant credential posts to its /graphql", SEEN == [("https://api.acme.ghe.com/graphql", "tok-t")], SEEN)

sync(Store(cred("plain", "tok-p")))
ck("a credential with no address posts to github.com", SEEN == [("https://api.github.com/graphql", "tok-p")], SEEN)

os.environ["TARES_GITHUB_API_URL"] = "https://api.acme.ghe.com"
sync(Store(cred("plain", "tok-p"), cred("ghe", "tok-ghe", "https://ghe.example.com/api/v3")),
     {**LINK, "credential": "plain"})
ck("with the cell on a ghe.com tenant a credential with no address follows it",
   SEEN == [("https://api.acme.ghe.com/graphql", "tok-p")], SEEN)
sync(Store(cred("plain", "tok-p"), cred("ghe", "tok-ghe", "https://ghe.example.com/api/v3")),
     {**LINK, "credential": "ghe"})
ck("a credential with its own address keeps it whatever the cell's is",
   SEEN == [("https://ghe.example.com/api/graphql", "tok-ghe")], SEEN)
os.environ.pop("TARES_GITHUB_API_URL")

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
