# Tares enterprise licence, see ee/LICENSE
"""The brain clones and links a repo on the GitHub the cell is set to (github.com, a ghe.com tenant, GitHub
Enterprise Server), and sends the clone's token only from a connection on that host.

Run: python ee/tests/test_brain_index_hosts.py
"""
import asyncio, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings, puts the repo, ee/ and tests/ on sys.path

from tares_ee.brain import index as idx

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def cell(api, web):
    for k, v in (("TARES_GITHUB_API_URL", api), ("TARES_GITHUB_WEB_URL", web)):
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


class Store:
    def __init__(self, *creds):
        self.creds = list(creds)

    def list_github_credentials(self):
        return self.creds


async def target(store, repo="acme/web", api=False):
    """Which connection the indexer picks: every one 'reads' the repo, its token says which it was."""
    async def repos(cred):
        return [{"full_name": repo}]

    async def token(store, name, repo):
        return "tok-" + name

    idx.github_credentials.list_repos_for, idx.github_credentials.get_token = repos, token
    try:
        got = idx.Indexer(store, lambda: None)
        return await got.github_target(repo) if api else await got.github_token(repo)
    except ValueError:
        return None


for name, api, web, host in (("github.com", None, None, "github.com"),
                             ("ghe.com tenant", "https://api.acme.ghe.com", "https://acme.ghe.com", "acme.ghe.com"),
                             ("Enterprise Server", "https://ghe.example.com/api/v3", "https://ghe.example.com", "ghe.example.com")):
    print(f"-- {name}")
    cell(api, web)
    ck("the clone address is on the cell's host", idx.remote_url("acme/web") == f"https://{host}/acme/web.git", idx.remote_url("acme/web"))
    ck("the code link is on the cell's host", idx.web_url_template("acme/web")
       == f"https://{host}/acme/web/blob/{{commit}}/{{path}}#L{{start}}-L{{end}}", idx.web_url_template("acme/web"))
    other = {"name": "other", "api_url": "https://api.github.com" if api else "https://x.test/api/v3"}
    ck("a connection on another host is not used", asyncio.run(target(Store(other))) is None)
    broker = {"name": "broker", "kind": "app_broker"}
    ck("a broker is used for the clone on github.com only", asyncio.run(target(Store(broker))) == ("tok-broker" if api is None else None))
    ck("API reads keep a connection on another host and its own address", asyncio.run(target(Store(other), api=True)) == ("tok-other", other["api_url"]))
    ck("a connection with no address is used", asyncio.run(target(Store(other, {"name": "mine"}))) == "tok-mine")
    ck("a connection with the cell's own address is used", asyncio.run(target(Store(other, {"name": "own", "api_url": (api or "https://api.github.com") + "/"}))) == "tok-own")
cell(None, None)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
