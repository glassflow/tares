"""The Start checklist of the factory home (TR-756): tares/start_steps.py, its place in
GET /api/home, and hiding it per credential (POST and DELETE /api/home/start/hide).

Four steps in a fixed order with fixed words (TR-1312): Set up your factory, done on /setup, then three
terminal commands (planning the first project comes after setup, on the home); each is done from one read of the store; the block hides when everything is done or
when the caller hid it, for that caller only; the words pass tares/words.py. A terminal step keeps its
command once done, so /setup can always show it. A person joining a factory has five steps of their own
(TR-1314); here are the steps and their words, tests/test_factory_start_joiner.py reads them from the home.

Run: .venv/bin/python tests/test_factory_start.py
"""
import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-start-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-start"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
for _k in ("TARES_PROJECT", "TARES_PROJECT_NAME", "TARES_FACTORY_URL", "TARES_FACTORY_MCP_URL",
           "TARES_FACTORY_TOKEN_FILE", "TARES_FACTORY_CRED_FILE", "FACTORY_PROJECT",
           "TARES_LOGIN_URL", "TARES_GITHUB_CONNECT_URL", "TARES_LINEAR_CONNECT_URL"):
    os.environ.pop(_k, None)

# a regression in the TARES_KEYRING gate must fail this test, never reach a person's OS keychain
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.fail.Keyring"
try:
    import keyring  # noqa: E402
    import keyring.backends.fail  # noqa: E402
    keyring.set_keyring(keyring.backends.fail.Keyring())
except ImportError:
    pass

import httpx
from fastapi import FastAPI

from tares import crew_onboarding
from tares import factory_api
from tares import factory_home as fh
from tares import start_steps as ss
from tares import words

fh.WAITING_BUILDERS.clear()

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


KEYS = ["setup", "install", "login", "crew"]
ALL = dict(choices_made=True, github_connected=True, cli_version="1.0.0", machine_name="example-laptop",
           crew_up=True)


def done_of(ctx):
    return {s["key"]: s["done"] for s in ss.factory_steps(ctx)}


def step(ctx, key):
    return next(s for s in ss.factory_steps(ctx) if s["key"] == key)


def strings(steps):
    out = []
    for s in steps:
        out += [s["title"], s["gets"], s.get("detail") or ""]
        for a in s["actions"]:
            out += [a["label"], a.get("copy") or ""]
    return out


class Store:
    """The two settings calls the block uses."""
    def __init__(self):
        self.d = {}

    def get_setting(self, k):
        return self.d.get(k)

    def set_setting(self, k, v):
        if v is None:
            self.d.pop(k, None)
        else:
            self.d[k] = v


def units():
    print("== the steps ==")
    steps = ss.factory_steps({})
    ck("four steps in order: planning the first project is not a step of setup", [s["key"] for s in steps] == KEYS, [s["key"] for s in steps])
    ck("the titles and what each gives, word for word",
       [(s["title"], s["gets"]) for s in steps] == [
           ("Set up your factory",
            "How your crew works, your GitHub, and where tickets, reviews and checks live."),
           ("Install Tares", "The command that starts and watches the crew."),
           ("Connect your machine to Tares", "So the crew on your machine reports here. Signing in to your coding program is separate."),
           ("Start the crew",
            "It reads your choices from this workspace and asks only what belongs to your machine.")],
       [(s["title"], s["gets"]) for s in steps])
    ck("the first is done in the console, the last three in a terminal",
       [s["where"] for s in steps] == ["workspace", "terminal", "terminal", "terminal"])
    ck("every row has done and actions, nothing done on an empty cell",
       all(set(s) >= {"key", "title", "gets", "done", "actions", "where"} and isinstance(s["actions"], list)
           for s in steps) and not any(s["done"] for s in steps))
    ck("a ctx as a dict or as the dataclass is the same",
       ss.factory_steps(ss.StartCtx(**ALL)) == ss.factory_steps(ALL))
    ck("a dict with a name it does not know is fine", ss.factory_steps({"nope": 1}) == steps)

    print("== each rule of done ==")
    ck("everything true: everything done, no action anywhere",
       all(done_of(ALL).values()) and all(s["actions"] == [] for s in ss.factory_steps(ALL)))
    ck("everything false: nothing done", not any(done_of({}).values()))
    ck("the choices alone do not finish setup", done_of({"choices_made": True})["setup"] is False)
    ck("GitHub alone does not finish setup", done_of({"github_connected": True})["setup"] is False)
    d = done_of({"choices_made": True, "github_connected": True})
    ck("the choices and GitHub finish setup, and only setup", d["setup"] is True and sum(d.values()) == 1, d)
    d = done_of({"cli_version": "1.2.3"})
    ck("a reported version finishes install only", d["install"] and not d["login"] and sum(d.values()) == 1, d)
    d = done_of({"machine_name": "example-laptop"})
    ck("a machine that signed in finishes install and sign in", d["install"] and d["login"]
       and not d["crew"] and sum(d.values()) == 2, d)
    d = done_of({"crew_up": True})
    ck("a crew that is up finishes install, sign in and the crew", d["install"] and d["login"] and d["crew"]
       and sum(d.values()) == 3, d)
    ck("done rows say what was chosen",
       step({"choices_made": True, "github_connected": True,
             "setup_text": "You approve each merge, 2 builders, no releases. GitHub connected as example-org"},
            "setup")["detail"] == "You approve each merge, 2 builders, no releases. GitHub connected as example-org"
       and step({"cli_version": "1.2.3"}, "install")["detail"] == "Installed: tares 1.2.3."
       and step({"machine_name": "example-laptop"}, "login")["detail"] == "Signed in from example-laptop.")

    print("== what a person can do on each row ==")
    o = {}
    cloud = {"cloud": True}
    ck("Set up your factory opens /setup",
       step(o, "setup")["actions"] == [{"label": "Set up your factory", "to": "/setup"}], step(o, "setup")["actions"])
    ck("the three commands are copied word for word",
       [step(o, k)["actions"] for k in ("install", "login", "crew")] == [
           [{"label": "Copy the command", "copy": "uv tool install tares"}],
           [{"label": "Copy the command", "copy": "tares login"}],
           [{"label": "Copy the command", "copy": "tares factory crew up"}]])
    ck("a terminal step keeps its command, done or not",
       [step(c, k)["command"] for c in (o, ALL) for k in ("install", "login", "crew")]
       == ["uv tool install tares", "tares login", "tares factory crew up"] * 2)
    ck("the command that plans a project is kept for the home", ss.SPEC_COMMAND == "tares factory spec")
    ck("Set up your factory has no command", "command" not in step(o, "setup"))
    ck("a button is one of to, href or copy",
       all(sum(k in a for k in ("to", "href", "copy")) == 1
           for c in (o, cloud) for s in ss.factory_steps(c) for a in s["actions"]))

    print("== the words ==")
    for label, c in (("open source", o), ("cloud", cloud), ("all done", ALL)):
        found = {w for x in strings(ss.factory_steps(c)) for w in words.offenders(x)}
        ck(f"{label}: no forbidden word and no em dash", not found, found)
        ck(f"{label}: no em dash in any string", not any(chr(0x2014) in x for x in strings(ss.factory_steps(c))))

    print("== checklist ==")
    st = Store()
    c = ss.checklist(st, ss.factory_steps({"choices_made": True, "github_connected": True}), "ana")
    ck("the counts and show", c["done"] == 1 and c["total"] == 4 and c["show"] is True
       and len(c["steps"]) == 4, {k: v for k, v in c.items() if k != "steps"})
    c = ss.checklist(st, ss.factory_steps(ALL), "ana")
    ck("show is false when everything is done", c["show"] is False and c["done"] == 4, c["show"])
    ck("show is false when everything is done, for whoever", ss.checklist(Store(), ss.factory_steps(ALL), "bo")["show"] is False)
    ss.hide(st, "ana")
    some = ss.factory_steps({"choices_made": True})
    ck("hidden by one person: not shown to that one", ss.checklist(st, some, "ana")["show"] is False)
    ck("hidden by one person: shown to another", ss.checklist(st, some, "bo")["show"] is True)
    ck("the setting is start_hidden:<who>", st.d == {"start_hidden:ana": "1"}, st.d)
    ss.unhide(st, "ana")
    ck("unhide shows it again and leaves no setting", ss.checklist(st, some, "ana")["show"] is True and st.d == {})


JOIN_KEYS = ["settings", "install", "login", "crew", "project"]


def joiner_units():
    def done(c):
        return [s["key"] for s in ss.joiner_steps(c) if s["done"]]

    def row(c, key):
        return next(s for s in ss.joiner_steps(c) if s["key"] == key)

    joined = dict(ALL, own_settings_set=True, member_of_project=True)

    print("== a joiner: the steps ==")
    steps = ss.joiner_steps({})
    ck("five steps in order", [s["key"] for s in steps] == JOIN_KEYS, [s["key"] for s in steps])
    ck("their titles and what each gives, word for word",
       [(s["title"], s["gets"]) for s in steps] == [
           ("Choose how your crew works", "Your team's choices, or stricter ones for your machine."),
           ("Install Tares", "The command that starts and watches the crew."),
           ("Connect your machine to Tares", "So the crew on your machine reports here. Signing in to your coding program is separate."),
           ("Start the crew",
            "It reads your choices from this workspace and asks only what belongs to your machine."),
           ("Join a project", "So the project shows up as yours, with its plan and tickets.")],
       [(s["title"], s["gets"]) for s in steps])
    ck("the first and the last are done in the console, the others in a terminal",
       [s["where"] for s in steps] == ["workspace", "terminal", "terminal", "terminal", "workspace"])
    ck("the three terminal steps are the owner's own, done or not",
       all(ss.joiner_steps(c)[1:4] == ss.factory_steps(c)[1:4]
           for c in ({}, {"cli_version": "1.2.3"}, {"machine_name": "example-laptop"}, ALL)))
    ck("a ctx as a dict or as the dataclass is the same",
       ss.joiner_steps(ss.StartCtx(**joined)) == ss.joiner_steps(joined))
    ck("the owner's steps do not read a joiner's fields",
       ss.factory_steps({"own_settings_set": True, "member_of_project": True}) == ss.factory_steps({}))

    print("== a joiner: each rule of done ==")
    ck("nothing known: nothing done", done({}) == [], done({}))
    ck("settings of their own finish the settings step only",
       done({"own_settings_set": True}) == ["settings"], done({"own_settings_set": True}))
    ck("the team's choices and GitHub finish nothing",
       done({"choices_made": True, "github_connected": True}) == [])
    ck("a reported version finishes install only", done({"cli_version": "1.2.3"}) == ["install"])
    ck("a machine that signed in finishes install and sign in",
       done({"machine_name": "example-laptop"}) == ["install", "login"])
    ck("a crew that is up finishes the settings step too, and leaves the project",
       done({"crew_up": True}) == ["settings", "install", "login", "crew"], done({"crew_up": True}))
    ck("a membership finishes the project step only", done({"member_of_project": True}) == ["project"])
    ck("everything true: everything done, no action anywhere",
       done(joined) == JOIN_KEYS and all(s["actions"] == [] for s in ss.joiner_steps(joined)))

    print("== a joiner: what a person can do on each row ==")
    ck("the settings step opens the choices",
       row({}, "settings")["actions"] == [{"label": "Review the choices", "to": "/start#settings"}],
       row({}, "settings")["actions"])
    ck("the project step opens the team's projects",
       row({}, "project")["actions"] == [{"label": "See the team's projects", "to": "/projects"}],
       row({}, "project")["actions"])
    ck("the two console steps have no command",
       not any("command" in row(c, k) for c in ({}, joined) for k in ("settings", "project")))
    for label, c in (("nothing done", {}), ("all done", joined)):
        texts = strings(ss.joiner_steps(c))
        found = {w for x in texts for w in words.offenders(x)}
        ck(f"a joiner, {label}: no forbidden word and no em dash",
           not found and not any(chr(0x2014) in x for x in texts), found)

    print("== a joiner: the counts and hiding ==")
    st = Store()
    c = ss.checklist(st, ss.joiner_steps({"own_settings_set": True}), "ana")
    ck("one of five, shown", (c["done"], c["total"], c["show"]) == (1, 5, True), c)
    ss.hide(st, "ana")
    ck("hidden for that person only",
       ss.checklist(st, ss.joiner_steps({}), "ana")["show"] is False
       and ss.checklist(st, ss.joiner_steps({}), "bo")["show"] is True)
    ck("all five done: not shown", ss.checklist(Store(), ss.joiner_steps(joined), "ana")["show"] is False)

    print("== the saved choices as words ==")
    text = crew_onboarding.choices_text
    none = {"autonomy": None, "releaser": None, "builders_max": None, "challenger": None}
    for values, want in (
            ({}, ""),
            ({"autonomy": "L3-review"}, "You approve each merge"),
            ({"autonomy": "L4-ship"}, "The crew merges on its own"),
            ({"autonomy": "L3-review", "releaser": False}, "You approve each merge, no releases"),
            ({"autonomy": "L3-review", "builders_max": 1}, "You approve each merge, 1 builder"),
            ({"autonomy": "L3-review", "challenger": False}, "You approve each merge, second check off"),
            ({"autonomy": "L4-ship", "releaser": True, "builders_max": 4, "challenger": True},
             "The crew merges on its own, 4 builders, releases on, second check on")):
        got = text({**none, **values})
        ck(f"only what is saved: {want or '(nothing)'}", got == want, got)
        ck(f"clean words: {want or '(nothing)'}", words.offenders(got) == [], words.offenders(got))
    got = text(crew_onboarding.choices({"autonomy": "L4-ship", "releaser": True, "builders_max": 1}))
    ck("the owner's three choices are worded as before",
       got == "The crew merges on its own, 1 builder, releases on", got)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    fx = factory_api.register(FastAPI(), SimpleNamespace(store=store, cc_source=lambda: "claude_code", hidden_ids=lambda: set()))
    mk = lambda token=TOKEN: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t",
        headers={"Authorization": f"Bearer {token}"} if token else {})

    def start_of():
        fh.clear_cache()
        return fh.home(store, fx, fh.now_utc())["start"]

    def done_now():
        return {s["key"]: s["done"] for s in start_of()["steps"]}

    async with app.router.lifespan_context(app):
        print("== the block in the home of a new cell ==")
        s0 = start_of()
        ck("four steps, none done, shown", [s["key"] for s in s0["steps"]] == KEYS and s0["done"] == 0
           and s0["total"] == 4 and s0["show"] is True, s0["done"])
        ck("Set up your factory opens /setup",
           s0["steps"][0]["actions"] == [{"label": "Set up your factory", "to": "/setup"}])

        print("== each step reads the store ==")
        async with mk() as cx:
            await cx.put("/api/crew/settings", json={"autonomy": "L3-review", "builders_max": 2,
                                                     "releaser": False})
        ck("the three choices alone do not finish setup (no GitHub yet)", done_now()["setup"] is False)
        store.upsert_github_credential("main", "ghp_example", "token", "", "example-org")
        ck("the choices and GitHub finish setup", done_now()["setup"] is True)
        ck("and the row says what was chosen",
           next(s for s in start_of()["steps"] if s["key"] == "setup")["detail"]
           == "You approve each merge, 2 builders, no releases. GitHub connected as example-org")
        async with mk() as cx:
            await cx.post("/api/projects", json={"template": "custom", "name": "billing-export",
                                                 "goal": "Invoices as a CSV file", "objects": [],
                                                 "kind": "software_factory"})
            ck("a project is not a step: the steps stay the four", list(done_now()) == KEYS)
            real = fx.stations
            now = fh.now_utc()
            row = lambda role, state: {"name": "crew-" + role, "role": role, "state": state,
                                       "project": None, "last_at": now}
            fx.stations = lambda project=None: [row("orchestrator", "idle")]
            try:
                ck("an orchestrator alone does not finish the crew step", done_now()["crew"] is False)
                fx.stations = lambda project=None: [row("orchestrator", "idle"), row("reviewer", "working")]
                d = done_now()
                ck("the orchestrator and the reviewer finish the crew step, and install and sign in with it",
                   d["crew"] and d["install"] and d["login"], d)
            finally:
                fx.stations = real
            ck("no station: not done again", done_now()["crew"] is False)

        print("== a cloud cell ==")
        before = start_of()
        os.environ["TARES_LOGIN_URL"] = "https://cp.example.test/login"
        os.environ["TARES_GITHUB_CONNECT_URL"] = "https://cp.example.test/connect/github"
        try:
            ck("the connect links live on /setup: the cloud's environment changes no step here",
               start_of() == before)
        finally:
            os.environ.pop("TARES_LOGIN_URL")
            os.environ.pop("TARES_GITHUB_CONNECT_URL")

        print("== hiding, per credential ==")
        async with mk() as cx:
            ka = (await cx.post("/api/keys", json={"name": "key-a", "scopes": ["read"]})).json()["secret"]
            kb = (await cx.post("/api/keys", json={"name": "key-b", "scopes": ["admin"]})).json()["secret"]
        async with mk(ka) as ax, mk(kb) as bx, mk(None) as nx:
            fh.clear_cache()
            a0 = (await ax.get("/api/home")).json()["start"]
            b0 = (await bx.get("/api/home")).json()["start"]
            ck("both see the block", a0["show"] is True and b0["show"] is True)
            r = await ax.post("/api/home/start/hide")
            ck("a read key may hide its own block", r.status_code == 200, r.text)
            ck("and gets its new start block back", r.json()["show"] is False and r.json()["total"] == 4
               and len(r.json()["steps"]) == 4, r.text[:200])
            ck("key-a sees it hidden at once, not after the cache",
               (await ax.get("/api/home")).json()["start"]["show"] is False)
            ck("key-b still sees it", (await bx.get("/api/home")).json()["start"]["show"] is True)
            ck("the setting is key-a's own", store.get_setting("start_hidden:key-a") == "1"
               and store.get_setting("start_hidden:key-b") is None)
            r = await ax.delete("/api/home/start/hide")
            ck("delete shows it again and returns the block", r.status_code == 200
               and r.json()["show"] is True, r.text[:200])
            ck("and the home agrees", (await ax.get("/api/home")).json()["start"]["show"] is True)
            ck("the setting is gone", store.get_setting("start_hidden:key-a") is None)
            await bx.post("/api/home/start/hide")
            ck("key-b hides its own", (await bx.get("/api/home")).json()["start"]["show"] is False
               and (await ax.get("/api/home")).json()["start"]["show"] is True)
            await bx.delete("/api/home/start/hide")
            ck("a call with no credential is refused",
               (await nx.post("/api/home/start/hide")).status_code == 401
               and (await nx.delete("/api/home/start/hide")).status_code == 401)
            async with mk() as rx:
                r = await rx.post("/api/home/start/hide")
                ck("the root token may", r.status_code == 200 and r.json()["show"] is False, r.text[:200])
                ck("and key-a is not touched", (await ax.get("/api/home")).json()["start"]["show"] is True)
                await rx.delete("/api/home/start/hide")

        print("== the home ==")
        async with mk() as cx:
            body = (await cx.get("/api/home")).json()
            ck("the home carries start", "start" in body and body["edition"] == "factory")


def local_units():
    print("== on this machine: the steps ==")
    base = dict(local=True, address="http://127.0.0.1:8787", here_machine="example-mbp", here_version="2.1.0")
    st = ss.factory_steps(base)
    ck("no sign-in: setup, running here, the crew", [s["key"] for s in st] == ["setup", "install", "crew"],
       [s["key"] for s in st])
    run = st[1]
    ck("Tares is running here is done, with its version, machine and address, and no command",
       run["title"] == "Tares is running on this machine" and run["done"] is True and run["actions"] == []
       and run["detail"] == "tares 2.1.0 on example-mbp, at http://127.0.0.1:8787." and "command" not in run, run)
    ck("on port 8787 the crew command is the plain one", st[2]["command"] == "tares factory crew up", st[2])
    other = ss.factory_steps(dict(base, address="http://127.0.0.1:8790"))
    ck("on another port the command names it",
       other[2]["command"] == "TARESD_URL=http://127.0.0.1:8790 tares factory crew up"
       and other[2]["actions"] == [{"label": "Copy the command", "copy": other[2]["command"]}], other[2])
    auth = ss.factory_steps(dict(base, auth_on=True))
    key = auth[2]
    ck("started with sign-in on: a key step before the crew", [s["key"] for s in auth] == ["setup", "install", "login", "crew"])
    ck("the key step links to the keys and gives the login for this address",
       key["title"] == "Give the crew a key"
       and key["actions"] == [{"label": "Create a key", "to": "/settings?tab=keys"},
                              {"label": "Copy the command",
                               "copy": "tares login --cell http://127.0.0.1:8787 --key-stdin"}], key)
    ck("the key step ticks once the machine signs in", ss.factory_steps(dict(base, auth_on=True, machine_name="m"))[2]["done"])
    ck("the crew ticks once it is up", ss.factory_steps(dict(base, crew_up=True))[2]["done"])
    ck("a joiner on this machine gets the same terminal steps",
       [s["key"] for s in ss.joiner_steps(base)] == ["settings", "install", "crew", "project"])
    for label, c in (("here", base), ("here with sign-in", dict(base, auth_on=True))):
        found = {w for x in strings(ss.factory_steps(c)) for w in words.offenders(x)}
        ck(f"{label}: no forbidden word and no em dash", not found and not any(
            chr(0x2014) in x for x in strings(ss.factory_steps(c))), found)

    print("== on this machine: when it is ==")
    req = lambda host: SimpleNamespace(url=SimpleNamespace(hostname=host))
    alone = SimpleNamespace(only_local_person=lambda: True)
    team = SimpleNamespace(only_local_person=lambda: False)
    env0 = {k: os.environ.get(k) for k in ("TARES_WORKSPACE_API_URL", "TARES_PORT", "TARES_AUTH_TOKEN")}
    try:
        os.environ.pop("TARES_WORKSPACE_API_URL", None)
        os.environ["TARES_PORT"] = "8790"
        os.environ.pop("TARES_AUTH_TOKEN", None)
        h = fh.here(alone, req("127.0.0.1"))
        ck("a loopback address on a cell of one: here, with this daemon's port",
           h["local"] is True and h["address"] == "http://127.0.0.1:8790" and h["auth"] is False and h["machine"], h)
        ck("localhost too", fh.here(alone, req("localhost"))["local"] is True)
        ck("another address is not here", fh.here(alone, req("tares.example.com")) == {"local": False})
        ck("a cell with people of its own is not here", fh.here(team, req("127.0.0.1")) == {"local": False})
        ck("no request is not here", fh.here(alone, None) == {"local": False})
        os.environ["TARES_AUTH_TOKEN"] = "t"
        ck("a token says sign-in is on", fh.here(alone, req("127.0.0.1"))["auth"] is True)
        os.environ["TARES_WORKSPACE_API_URL"] = "https://cp.example.com/w/x"
        ck("a Tares Cloud cell is never here", fh.here(alone, req("127.0.0.1")) == {"local": False})
    finally:
        for k, v in env0.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


units()
joiner_units()
local_units()
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
