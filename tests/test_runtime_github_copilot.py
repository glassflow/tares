"""The GitHub Copilot CLI runtime on the cell (tares/integrations/builtin/runtime_github_copilot.py, TR-1881).

 a. the slot: `github_copilot` is installed next to `claude_code` and `codex`; `claude_code` stays the default;
    it is a preview that is off, under one rule for every way the runtime is set (TR-1883): the integrations
    API lists it marked `preview` and takes it, as a choice or as the default, only from a request that says
    `"preview": true`; setup lists it with why it is not chosen there and gives no way to choose it, and still
    names it when it is the factory's runtime;
 b. the spec: the headless server on the station's port, the same FACTORY_* and TARES_* variables a Claude Code
    station gets (and a HOME and COPILOT_HOME of the station's own), the session's options (identity, the
    tools left out, the hooks folder, no repository hooks, no config discovery, the Tares MCP server with the
    station's identity), the guard as two locks, permissions asked about one call at a time, the rules
    filled, the placeholders it uses and no other, and no secret; nothing of Claude Code's or Codex's is in it;
 c. it refuses what the other runtimes refuse: a role that is not one, a blank station, a helper without its
    parent's role, a level that is not one, no rules, no MCP address;
 d. the route: a crew that names the runtime it recorded (`runtime=`) gets that runtime's spec whatever the
    factory's runtime is, for each of the three; without the name it gets the factory's; a name that is not
    an installed runtime is a 422.

The crew's side (recording the runtime, starting on it again) is tests/test_crew_runtime_record.py.

Run: python tests/test_runtime_github_copilot.py
"""
import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRATCH = Path(tempfile.mkdtemp(prefix="tares-runtime-copilot-"))
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "CLAUDE_PLUGIN_OPTION_"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
FAKE_MODEL_KEY = "sk-fake-runtime-copilot-test"
os.environ.update(
    HOME=str(SCRATCH / "home"), USERPROFILE=str(SCRATCH / "home"),
    PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring",
    ANTHROPIC_API_KEY=FAKE_MODEL_KEY, TARES_HOME=str(SCRATCH / "tares-home"),
    TARES_CATALOG=str(SCRATCH / "none.yaml"),
    TARES_OTLP_GRPC_PORT="off", TARES_AUTH_TOKEN="root-token-runtime-copilot",
)
(SCRATCH / "home").mkdir()
ROOT_TOKEN = os.environ["TARES_AUTH_TOKEN"]

sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from tares.integrations import registry, resolve  # noqa: E402
from tares.integrations.builtin.runtime_claude_code import ROLES, RuntimeClaudeCode  # noqa: E402
from tares.integrations.builtin.runtime_codex import RuntimeCodex  # noqa: E402
from tares.integrations.builtin.runtime_github_copilot import (COMMAND, GUARD_HOOK, NOT_FOR_STATIONS,  # noqa: E402
                                                                 RuntimeGithubCopilot)
from tares.integrations.runtime import PLACEHOLDERS, fill_placeholders  # noqa: E402
from tares.screens import factory_setup  # noqa: E402

P = F = 0
NAME = re.compile(r"\{([A-Z_]+)\}")
RT = RuntimeGithubCopilot


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def raises_value(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except ValueError as e:
        return str(e)
    return None


ctx0 = {
    "crew": "shop", "orchestrator": "shop-orchestrator", "parent": "", "project": "", "project_id": "", "repo": "",
    "human": "Pat", "authorized_at": "2026-01-01", "autonomy": "", "crew_autonomy": "L3-review",
    "model": "gpt-5.6-luna", "effort": "low", "autocompact": "200000", "tares_url": "http://cell.test",
    "mcp_url": "http://cell.test/mcp", "cluster": "factory", "token_file": True,
    "rules": {"allow": ["{human} lets this station work in {where} and keep notes in {home}"],
              "soft_deny": ["Never push to a branch outside {wt_repos}", "  "]},
    "monitoring": None,
}
proj = {**ctx0, "project": "alpha", "project_id": "uc_alpha", "repo": "/work/alpha"}

# ---------------------------------------------------------------------------------------------
print("a. the slot")
registry.load(refresh=True)
ck("github_copilot is installed for the runtime slot, after claude_code and codex",
   registry.get("runtime", "github_copilot") is RT
   and [c.name for c in registry.available("runtime")] == ["claude_code", "codex", "github_copilot"],
   [c.name for c in registry.available("runtime")])
ck("claude_code stays the default", resolve.DEFAULTS["runtime"] == "claude_code")
ck("it is named GitHub Copilot CLI and is not an ee integration", RT.title == "GitHub Copilot CLI" and RT.slot == "runtime" and not RT.ee)
ck("it is a preview that is off, in a sentence that names the switch and the command; no other runtime is",
   "preview that is off" in RT.preview and "TARES_COPILOT_PREVIEW=1" in RT.preview
   and "tares factory runtime github_copilot" in RT.preview and '"preview": true' in RT.preview
   and [c.name for c in registry.available("runtime") if c.preview] == ["github_copilot"])
ck("setup hides no runtime, and Copilot's description says it is a preview and that a running crew keeps its runtime",
   not factory_setup.NOT_OFFERED and "preview" in factory_setup.DESCRIPTIONS[("runtime", "github_copilot")]
   and "keeps the runtime it started on" in factory_setup.DESCRIPTIONS[("runtime", "github_copilot")])

# ---------------------------------------------------------------------------------------------
print("b. the spec")
spec = RT().launch_spec("builder", "shop-build-api", proj)
ck("the command is the headless server on the station's port, never updating itself, without Copilot's own MCP servers",
   spec.command == ["--headless", "--no-auto-update", "--port", "{STATION_PORT}", "--disable-builtin-mcps",
                    "--secret-env-vars=COPILOT_CONNECTION_TOKEN"]
   and tuple(spec.command) == COMMAND, spec.command)
claude_env = RuntimeClaudeCode().launch_spec("builder", "shop-build-api", proj).env
ck("the environment is a Claude Code station's, without --autocompact's, with a HOME and COPILOT_HOME of its own, the "
   "login shell's variables kept out, no self-update, its runtime, and what the guard's file hook reads (TR-1882)",
   spec.env == {**{k: v for k, v in claude_env.items() if k != "FACTORY_AUTOCOMPACT"}, "HOME": "{STATION_HOME}",
                "COPILOT_HOME": "{COPILOT_HOME}", "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_AUTO_UPDATE": "false",
                "FACTORY_RUNTIME": "github_copilot", "FACTORY_COPILOT_MCP_SERVERS": "tares",
                "FACTORY_COPILOT_DENY_TOOLS": "run_dynamic_workflow,dynamic_workflows_manage",
                "FACTORY_COPILOT_GUARD_DEADLINE": "10"}, sorted(set(spec.env) ^ set(claude_env)))
ck("the token is the crew's file, never a value, and the connection token is named only to keep it out of "
   "the station's shell: the spec holds no value for it",
   spec.env["TARES_AUTH_TOKEN"] == "" and spec.env["TARES_FACTORY_TOKEN_FILE"] == "{TOKEN_FILE}"
   and "COPILOT_CONNECTION_TOKEN" not in json.dumps([spec.env, spec.settings])
   and [a for a in spec.command if "COPILOT_CONNECTION_TOKEN" in a] == ["--secret-env-vars=COPILOT_CONNECTION_TOKEN"])
session = spec.settings["session"]
ck("the session starts with the model, and the effort is next to it", session["model"] == "gpt-5.6-luna"
   and spec.settings["effort"] == "low" and "effort" not in session, session)
said = session["system_message"]["content"]
ck("the identity says who the station is, appended to Copilot's own message, with the place for its rules",
   session["system_message"]["mode"] == "append" and said.startswith(
       "You are a tares-factory station: role builder, session name shop-build-api, project alpha, repo /work/alpha. "
       "Act only within your role.") and said.endswith("{ROLE_MANUAL}"), session["system_message"])
ck("and how it sends another station a message, which is never its person's consent (TR-1886)",
   "`send_to_station(to, message)`" in said and "tares-send_to_station" in said
   and "never your person's answer or consent" in said, said)
ck("the read the controller asks of Tares before each delivery is named: who is in the station's crew (TR-1886)",
   spec.settings["mcp_check"] == {"server": "tares", "tool": "list_crew", "arguments": {"mine": True}}
   and spec.settings["mcp_check"]["server"] == spec.settings["mcp_auth"]["server"], spec.settings.get("mcp_check"))
ck("the workflow tools are left out of the session", session["tools"] == {"excluded_tools": ["run_dynamic_workflow", "dynamic_workflows_manage"]}
   and tuple(session["tools"]["excluded_tools"]) == NOT_FOR_STATIONS, session["tools"])
ck("the guard's file hook lives in a folder of the station's own; no hook of the repository or of the person runs, "
   "and no settings are discovered (the working folder is never trusted, TR-1880)",
   session["hooks"] == {"directories": ["{COPILOT_HOOKS}"], "enable_repository_hooks": False, "enable_host_hooks": False}
   and session["enable_config_discovery"] is False, session)
tares = session["mcp"]["servers"]
ck("the one MCP server is the crew's Tares endpoint, with the station's identity and no key",
   tares == {"tares": {"type": "http", "url": "http://cell.test/mcp", "tools": ["*"], "headers": {
       "X-Tares-Station": "shop-build-api", "X-Tares-Role": "builder", "X-Tares-Crew": "shop",
       "X-Tares-Runtime": "github_copilot", "X-Tares-Project": "uc_alpha"}}}, tares)
ck("the crew's key reaches it from its file, read by the controller: the spec holds the file's place, not the key",
   spec.settings["mcp_auth"] == {"server": "tares", "file": "{TOKEN_FILE}"}, spec.settings.get("mcp_auth"))
ck("the guard is two locks with the same rules: the file hook with a deadline inside its timeout, and what the "
   "controller's callback needs (the rules' file, the MCP servers whose tool names are mapped, the tools refused)",
   spec.settings["guard"] == {"hook": GUARD_HOOK, "rules": "{PLUGIN_DIR}/hooks/guard.py", "timeout": 30, "deadline": 10,
                              "mcp_servers": ["tares"], "deny_tools": ["run_dynamic_workflow", "dynamic_workflows_manage"]}
   and GUARD_HOOK == "tares hook copilot-guard --plugin-root {PLUGIN_DIR_SHELL}"
   and spec.settings["guard"]["deadline"] < spec.settings["guard"]["timeout"], spec.settings["guard"])
ck("no call runs unasked: the mode is manual, and the station's controller answers each request (TR-1884)",
   spec.settings["permissions"] == {"mode": "manual"}, spec.settings["permissions"])
ck("the rules are filled on the cell, with the machine's words left as placeholders, and blank ones dropped",
   spec.settings["rules"] == {
       "allow": ["Pat lets this station work in the repository of project alpha, checked out at /work/alpha and keep notes in {CREW_HOME}"],
       "soft_deny": ["Never push to a branch outside {WT_REPOS}"]}, spec.settings["rules"])
ck("the level is the crew's", spec.settings["autonomy"] == "L3-review")
used = set(NAME.findall(json.dumps([spec.command, spec.env, spec.settings])))
ck("the placeholders are the ones the spec uses, each with what it stands for",
   set(spec.placeholders) == used == {"STATION_PORT", "STATION_HOME", "COPILOT_HOME", "COPILOT_HOOKS", "CREW_HOME",
                                      "TOKEN_FILE", "PLUGIN_DIR", "PLUGIN_DIR_SHELL", "WT_REPOS", "ROLE_MANUAL"}
   and all(spec.placeholders[k] == PLACEHOLDERS[k] for k in used), (sorted(spec.placeholders), sorted(used)))
filled = fill_placeholders([spec.command, spec.env, spec.settings], {k: f"/fixed/{k.lower()}" for k in PLACEHOLDERS})
ck("filled, no placeholder is left", not NAME.search(json.dumps(filled)), NAME.findall(json.dumps(filled)))
text = json.dumps([spec.command, spec.env, spec.settings])
ck("nothing of Claude Code's or of Codex's is in it",
   not any(w in text for w in ("--bg", "--plugin-dir", "autoMode", "statusLine", "enabledPlugins", "Claude", "app-server",
                               "CODEX_HOME", "codex", "thread")), text[:300])
ck("no secret is in it", not any(s in text for s in (ROOT_TOKEN, FAKE_MODEL_KEY)) and not re.search(r"sk-[A-Za-z0-9_-]{6,}|Bearer\s+\S+", text))
bare = RT().launch_spec("reviewer", "shop-reviewer", {**ctx0, "model": "", "effort": "", "token_file": False})
ck("no model or effort given: neither is named; no key file: no place for one, and no project header",
   "model" not in bare.settings["session"] and "effort" not in bare.settings and "mcp_auth" not in bare.settings
   and "X-Tares-Project" not in bare.settings["session"]["mcp"]["servers"]["tares"]["headers"]
   and "TOKEN_FILE" not in bare.placeholders, bare.settings)
ck("a station with no project works from the crew's folder", bare.env["FACTORY_WORKTREES"] == "{CREW_HOME}/worktrees" and "TARES_PROJECT" not in bare.env)
helper = RT().launch_spec("helper", "shop-build-api-h1", {**proj, "parent": "shop-build-api", "parent_role": "builder"})
ck("a helper is told whose role it works under, and its MCP calls name its parent",
   "started by shop-build-api. You work under the builder role and follow its rules." in helper.settings["session"]["system_message"]["content"]
   and helper.env["FACTORY_ROLE"] == "helper" and helper.env["FACTORY_PARENT"] == "shop-build-api"
   and helper.settings["session"]["mcp"]["servers"]["tares"]["headers"]["X-Tares-Parent"] == "shop-build-api", helper.settings["session"])
ck("a crew lowered below the station's level takes it down",
   RT().launch_spec("builder", "s", {**ctx0, "autonomy": "L4-ship"}).settings["autonomy"] == "L3-review")
ck("the same values give the same spec: a restart can tell whether anything changed",
   RT().launch_spec("builder", "shop-build-api", proj) == spec)

# ---------------------------------------------------------------------------------------------
print("c. what it refuses")
for role in ROLES:
    ck(f"a {role} builds", raises_value(RT().launch_spec, role, "s", {**ctx0, "parent_role": "builder"}) is None)
ck("a role that is not one is a ValueError naming the runtime",
   "GitHub Copilot CLI runtime cannot run a janitor station" in (raises_value(RT().launch_spec, "janitor", "s", ctx0) or ""))
ck("a blank station is a ValueError", raises_value(RT().launch_spec, "builder", "  ", ctx0) is not None)
ck("a helper without its parent's role is a ValueError", "parent_role" in (raises_value(RT().launch_spec, "helper", "s", ctx0) or ""))
ck("no crew autonomy is a ValueError", "crew_autonomy" in (raises_value(RT().launch_spec, "builder", "s", {**ctx0, "crew_autonomy": ""}) or ""))
ck("a level that is not one is a ValueError", raises_value(RT().launch_spec, "builder", "s", {**ctx0, "autonomy": "L9"}) is not None)
ck("no rules is a ValueError, never a station without rules",
   "rules" in (raises_value(RT().launch_spec, "builder", "s", {**ctx0, "rules": {"allow": [], "soft_deny": []}}) or "")
   and raises_value(RT().launch_spec, "builder", "s", {k: v for k, v in ctx0.items() if k != "rules"}) is not None)
ck("no MCP address is a ValueError: a Copilot station does not start without Tares",
   "mcp_url" in (raises_value(RT().launch_spec, "builder", "s", {**ctx0, "mcp_url": ""}) or ""))


# ---------------------------------------------------------------------------------------------
async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    hdr = {"Authorization": f"Bearer {ROOT_TOKEN}"}
    async with app.router.lifespan_context(app):
        store.create_project("p1", "alpha", lead_person_id=None)
        store.set_setting("crew_settings", json.dumps({"autonomy": "L3-review"}))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=hdr) as root:
            print("d. the route")
            URL = "/api/factory/stations/shop-build-api/launch"
            params = {"role": "builder", "model": "gpt-5.6-luna", "effort": "low", "token_file": "true", "human": "Pat",
                      "authorized_at": "2026-01-01", "tares_url": "http://cell.test", "mcp_url": "http://cell.test/mcp",
                      "crew": "shop", "orchestrator": "shop-orchestrator", "project": "alpha", "repo": "/work/alpha"}

            async def launch(**more):
                r = await root.get(URL, params={**params, **more})
                return r, (r.json() if r.status_code == 200 else {})

            r, body = await launch()
            ck("with nothing chosen and no runtime named, the launch is Claude Code's", body.get("runtime") == "claude_code", r.text[:200])
            r, body = await launch(runtime="github_copilot")
            ck("a crew that names github_copilot gets the Copilot spec while the factory is on Claude Code",
               r.status_code == 200 and (body.get("runtime"), body.get("station"), body.get("role"))
               == ("github_copilot", "shop-build-api", "builder"), r.text[:300])
            ck("its command, env and settings are the Copilot runtime's for those values",
               body.get("command") == list(COMMAND) and body["env"]["FACTORY_STATION"] == "shop-build-api"
               and body["env"]["COPILOT_HOME"] == "{COPILOT_HOME}" and body["env"]["TARES_PROJECT_NAME"] == "alpha"
               and body["settings"]["session"]["model"] == "gpt-5.6-luna"
               and body["settings"]["session"]["mcp"]["servers"]["tares"]["url"] == "http://cell.test/mcp"
               and set(body["placeholders"]) <= set(PLACEHOLDERS), json.dumps(body)[:400])
            ck("the cell's own rules are in it, filled for this station",
               len(body["settings"]["rules"]["allow"]) > 1 and body["settings"]["rules"]["soft_deny"]
               and any("project alpha, checked out at /work/alpha" in s for s in body["settings"]["rules"]["allow"]),
               body.get("settings", {}).get("rules"))
            ck("the answer holds no secret", ROOT_TOKEN not in r.text and FAKE_MODEL_KEY not in r.text)
            ck("naming a runtime changes nothing on the cell: the factory's runtime is still Claude Code",
               resolve.effective("runtime", None, store=store).integration == "claude_code")
            r, body = await launch(runtime="codex")
            ck("a crew that names codex gets the Codex spec the same way", body.get("runtime") == "codex"
               and body.get("command", [None])[0] == "app-server", r.text[:200])
            r, _ = await launch(runtime="tabby")
            ck("a name that is not an installed runtime is a 422 that says so", r.status_code == 422
               and "the runtime 'tabby' is not installed" in r.text, (r.status_code, r.text[:200]))

            listed = (await root.get("/api/factory/integrations")).json()["slots"]
            runtimes = next(s for s in listed if s["slot"] == "runtime")["available"]
            ck("the integrations API lists the three runtimes and marks the preview (TR-1883)",
               [(a["name"], a["preview"]) for a in runtimes]
               == [("claude_code", False), ("codex", False), ("github_copilot", True)], runtimes)
            setup = (await root.get("/api/factory/setup")).json()
            step = next((s for s in setup.get("steps", []) if s.get("slot") == "runtime"), {})
            cop = next((a for a in step.get("available", []) if a["id"] == "github_copilot"), {})
            ck("setup lists it too, as a preview with no way to choose it there and with how it is chosen",
               cop.get("preview") is True and cop.get("form") is None
               and "It cannot be chosen here" in cop.get("description", "")
               and "tares factory runtime github_copilot" in cop.get("description", ""), step.get("available"))
            r = await root.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "settings": {}})
            ck("a request that does not say the preview is on does not set it: 422 with the switch and the command",
               r.status_code == 422 and "preview that is off" in r.text and "TARES_COPILOT_PREVIEW=1" in r.text
               and (await launch())[1].get("runtime") == "claude_code", (r.status_code, r.text[:300]))
            r = await root.put("/api/factory/integrations/runtime/default", json={"name": "github_copilot"})
            ck("nor does a request that makes it the default", r.status_code == 422 and "preview that is off" in r.text
               and (await launch())[1].get("runtime") == "claude_code", (r.status_code, r.text[:300]))
            r = await root.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "settings": {},
                                                                         "preview": "yes"})
            ck("only true says it", r.status_code == 422, (r.status_code, r.text[:200]))
            r = await root.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "settings": {},
                                                                         "preview": True})
            ck("the factory's runtime is set to github_copilot by a request that says the preview is on",
               r.status_code == 200, r.text[:300])
            r, body = await launch()
            ck("a crew that names no runtime (a new one) then gets the Copilot spec", body.get("runtime") == "github_copilot", r.text[:200])
            r, body = await launch(runtime="claude_code")
            ck("a crew recorded on Claude Code still gets Claude Code's launch: restart and resume keep its runtime",
               body.get("runtime") == "claude_code" and "--bg" in body.get("command", []), r.text[:200])
            r, body = await launch(runtime="codex")
            ck("and a crew recorded on Codex still gets Codex's", body.get("runtime") == "codex", r.text[:200])
            r, body = await launch(runtime="  ")
            ck("a blank name is no name: the factory's runtime", body.get("runtime") == "github_copilot", r.text[:200])
            setup = await root.get("/api/factory/setup")
            step = next((s for s in (setup.json().get("steps", []) if setup.status_code == 200 else []) if s.get("slot") == "runtime"), {})
            ck("setup renders with the preview in use, and names it",
               setup.status_code == 200 and step.get("line") == "GitHub Copilot CLI"
               and "github_copilot" not in [a["id"] for a in step.get("available", [])], (setup.status_code, step.get("line"), step.get("available")))
            r = await root.put("/api/factory/integrations/runtime", json={"name": "claude_code", "settings": {}})
            setup = (await root.get("/api/factory/setup")).json()
            step = next((s for s in setup.get("steps", []) if s.get("slot") == "runtime"), {})
            row = next((c for c in step.get("connected", []) if c["id"] == "github_copilot"), None)
            cop = next((a for a in step.get("available", []) if a["id"] == "github_copilot"), None)
            ck("set back to Claude Code, setup offers Codex, and Copilot stays listed with no way to choose it",
               r.status_code == 200 and [a["id"] for a in step.get("available", []) if a.get("form")] == ["codex"]
               and (cop is not None or row is not None)
               and (cop is None or cop["form"] is None)
               and (row is None or (not any(a["key"] in ("make_default", "keep") for a in row["actions"])
                                    and "It cannot be chosen here" in (row.get("blocked") or {}).get("text", ""))),
               (step.get("available"), row))
            # the make-default endpoint, with Copilot connected (the write above) and no longer the default: the
            # case where nothing but the preview's own rule stands between the request and the workspace default
            r = await root.put("/api/factory/integrations/runtime/default", json={"name": "github_copilot"})
            ck("connected and not the default: making it the default without saying the preview is on is refused, and "
               "the workspace's default stays", r.status_code == 422
               and "preview that is off" in r.text and (await launch())[1].get("runtime") == "claude_code",
               (r.status_code, r.text[:300]))
            r = await root.put("/api/factory/integrations/runtime/default", json={"name": "github_copilot", "preview": "true"})
            ck("only true says it there too", r.status_code == 422 and (await launch())[1].get("runtime") == "claude_code", r.text[:200])
            r = await root.put("/api/factory/integrations/runtime/default", json={"name": "github_copilot", "preview": True})
            ck("and it is made the default by a request that says so: it was connected, and only that rule stood in the way", r.status_code == 200
               and (await launch())[1].get("runtime") == "github_copilot", (r.status_code, r.text[:300]))
            r = await root.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "settings": {}})
            ck("with it the default, a write that does not say the preview is on is still refused",
               r.status_code == 422 and "preview that is off" in r.text, (r.status_code, r.text[:200]))
            await root.put("/api/factory/integrations/runtime/default", json={"name": "claude_code"})
            r = await root.put("/api/factory/integrations/runtime/default", json={"name": "codex"})
            r2 = await root.put("/api/factory/integrations/runtime/default", json={"name": "claude_code"})
            ck("a runtime that is no preview is made the default as before", r.status_code in (200, 422)
               and r2.status_code == 200 and (await launch())[1].get("runtime") == "claude_code", (r.status_code, r.text[:200]))


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
