"""The crew's GitHub access follows the host the cell is set to (github.com, a ghe.com tenant, GitHub
Enterprise Server): the cell hands tokens out for credentials on that host only and names no commit address it
cannot know; a station's launch carries the host, and git's helper and gh act on it and on no other.

Run: python tests/test_github_crew_hosts.py
"""
import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
for k in ("TARES_GITHUB_API_URL", "TARES_GITHUB_WEB_URL"):
    os.environ.pop(k, None)

from tares import github_app, github_crew_token as gct
from tares.crew import github_access as ga

P = F = 0
SHAPES = (  # (name, API address, web address, host as git names it)
    ("github.com", None, None, "github.com"),
    ("ghe.com tenant", "https://api.acme.ghe.com", "https://acme.ghe.com", "acme.ghe.com"),
    ("Enterprise Server", "https://ghe.example.com/api/v3", "https://ghe.example.com:8443", "ghe.example.com:8443"))


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def cell(api, web):
    for k, v in (("TARES_GITHUB_API_URL", api), ("TARES_GITHUB_WEB_URL", web)):
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


class Client:
    """What launch_env reads of a Tares client: the capability, the cell's GitHub address, one token answer."""

    def __init__(self, web, folder):
        self.web, self.env, self.folder = web, {}, folder
        self.paths = type("P", (), {"home": Path(folder) / "crew"})()

    def capabilities(self):
        return [ga.CAPABILITY]

    def github_web_url(self):
        return self.web or ""

    def github_token(self, repo, seconds):
        return 200, {"token": "t", "name": "bot[bot]", "email": None}


def remote(folder: str, url: str) -> str:
    subprocess.run(["git", "init", "-q", folder], check=True)
    subprocess.run(["git", "-C", folder, "remote", "add", "origin", url], check=True)
    return folder


def run_shape(name, api, web, host):
    print(f"-- {name}")
    cell(api, web)
    env_web = {"TARES_GITHUB_WEB_URL": web} if web else {}
    bare = host.split(":")[0]

    # the cell: a credential on another host is not used, a Tares Cloud broker is github.com's only
    mine, other = {"name": "mine"}, {"name": "o", "api_url": "https://api.github.com" if api else "https://x.test/api/v3"}
    broker = {"name": "b", "kind": "app_broker"}
    ck("a credential with no address is on the cell's host", github_app.on_cell_host(mine))
    ck("a credential on another host is not", not github_app.on_cell_host(other))
    ck("a broker is used on github.com only", github_app.on_cell_host(broker) == (api is None))

    class Store:
        def list_github_credentials(self):
            return [other]

    class Caller:
        def auth_off(self): return False
        def is_system(self, request): return True

    try:
        asyncio.run(gct.token_for_repo(Store(), Caller(), None, "acme/widgets"))
        said = ""
    except gct.Refused as e:
        said = f"{e.status} {e.body.get('code')} {e.body['detail']}"
    except Exception:   # past the credentials: the stub holds no projects
        said = "went on"
    ck("no token for a credential of another host", said.startswith("404 no_credential") and bare.split(":")[0] in said, said)
    Store.list_github_credentials = lambda self: [mine]
    try:
        asyncio.run(gct.token_for_repo(Store(), Caller(), None, "acme/widgets"))
    except gct.Refused as e:
        said = f"{e.status} {e.body.get('code')}"
    except Exception:   # past the credentials: the stub holds no projects
        said = "went on"
    ck("a credential on the cell's host is considered", said != "404 no_credential", said)
    mail = gct._noreply(7, "ann")
    ck("a commit address only where GitHub documents one",
       mail == ("7+ann@users.noreply.github.com" if api is None else None), mail)

    # a station's launch
    with tempfile.TemporaryDirectory() as tmp:
        origin = remote(str(Path(tmp) / "r"), f"https://{host}/acme/widgets.git")
        elsewhere = remote(str(Path(tmp) / "e"), "https://gitlab.com/acme/widgets.git")
        out = ga.launch_env(Client(web, tmp), "s", "/bin/tares", lambda: [origin], False)
        key = f"credential.https://{host}"
        ck("the helper is set for the cell's host", out.get("GIT_CONFIG_KEY_1") == key + ".helper"
           and out.get("GIT_CONFIG_KEY_2") == key + ".useHttpPath", out)
        ck("the launch carries the host", out.get("TARES_GITHUB_WEB_URL") == web)
        ck("gh is told the cell's host off github.com only", out.get("GH_HOST") == (bare if api else None), out)
        ck("the shell's PATH is wanted", ga.shell_path(out) != "")
        ck("a repository on another host starts nothing", ga.launch_env(Client(web, tmp), "s", "/bin/tares",
                                                                        lambda: [elsewhere], False) == {})
        if api:
            on_com = remote(str(Path(tmp) / "c"), "https://github.com/acme/widgets.git")
            ck("github.com is another host now", ga.launch_env(Client(web, tmp), "s", "/bin/tares",
                                                                lambda: [on_com], False) == {})

        # git's helper and gh act on that host
        ga._ask = lambda env, repo, seconds: (200, {"token": "tok"})
        ask = lambda h: ga._credential({"protocol": "https", "host": h, "path": "acme/widgets.git"}, env_web)
        ck("the helper answers for the host", "password=tok" in ask(host))
        ck("the helper is silent for another", ask("github.com" if api else "ghe.example.org") == "")
        # what the shim hands gh, and what has_login asks of it
        ran, asked = [], []
        real = (ga.real_gh, ga.has_login, ga._cell_token, ga._run_gh)
        ga.real_gh, ga.has_login, ga._cell_token = lambda *a: "/bin/gh", lambda gh, e: False, lambda e, r: "tok"
        ga._run_gh = lambda cmd, e: ran.append(e) or 0
        os.environ.pop("GH_HOST", None)
        ga.cmd_gh(["gh", "pr", "list", "-R", "acme/widgets"], {})
        got = ran[0] if ran else {}
        ck("the shim gives gh its token, and the host's own variable off github.com",
           got.get("GH_TOKEN") == "tok" and got.get("GH_HOST") == (bare if api else None)
           and got.get("GH_ENTERPRISE_TOKEN") == ("tok" if api else None), str(sorted(got))[:200])
        ga.real_gh, ga.has_login, ga._cell_token, ga._run_gh = real
        run = subprocess.run
        subprocess.run = lambda cmd, **kw: asked.append(cmd) or subprocess.CompletedProcess(cmd, 0)
        ga.has_login("/bin/gh", env_web)
        subprocess.run = run
        ck("has_login asks about the cell's host", asked and asked[0][-1] == bare, str(asked))
        for label, args, env, want in (
                ("GH_HOST of the host", ["pr", "list", "-R", "acme/widgets"], {"GH_HOST": bare}, "acme/widgets"),
                ("a --hostname of another host", ["api", "repos/acme/widgets", "--hostname", "elsewhere.test"], {}, ""),
                ("a repository address on the host", ["repo", "view", f"https://{bare}/acme/widgets"], {}, "acme/widgets"),
                ("a repository address on github.com", ["repo", "view", "https://github.com/acme/widgets"], {},
                 "acme/widgets" if api is None else ""),
                ("the origin remote", ["pr", "status"], {}, "acme/widgets")):
            got = ga.target_repo(args, {**env_web, **env, "GIT_DIR": origin + "/.git"})
            ck(f"gh repository from {label}", got == want, got)


for shape in SHAPES:
    run_shape(*shape)
cell(None, None)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
