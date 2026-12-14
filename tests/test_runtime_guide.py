"""Setup, the home and the New project page follow the crew's coding runtime (TR-1963).

  * tares/runtime_guide.py on its own: the needs, sign-in, preview and planning of Claude Code, Codex and
    GitHub Copilot CLI; which runtime counts (the crew's own, else the factory's); its words, and that its
    names and commands are the ones the command line uses.
  * on a scratch cell, for each runtime: set as `tares factory runtime` sets it (PUT
    /api/factory/integrations/runtime, Copilot only with `preview`), then GET /api/factory/setup and
    GET /api/home are read again. Both say the same runtime, and the one the command line reads
    (GET /api/factory/integrations/effective, launch.planned_runtime) says it too. A crew whose members
    reported on another runtime is said to keep it.
  * the setup step that connects the machine to Tares is not the coding program's sign-in.

Run: .venv/bin/python tests/test_runtime_guide.py
"""
import asyncio
import os
import sys
import tempfile
import time
import types
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _env import scrub_os_environ  # noqa: E402

scrub_os_environ()
os.environ["TZ"] = "UTC"
time.tzset() if hasattr(time, "tzset") else None
_TMP = tempfile.mkdtemp(prefix="tares-runtime-guide-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
TOKEN = "root-token-runtime-guide"
os.environ["TARES_AUTH_TOKEN"] = TOKEN
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
for _k in ("TARES_PROJECT", "TARES_PROJECT_NAME", "TARES_WORKSPACE_API_URL", "TARES_LOGIN_URL"):
    os.environ.pop(_k, None)

import httpx  # noqa: E402

from tares import factory_home as fh  # noqa: E402
from tares import runtime_guide as rg  # noqa: E402
from tares import start_steps, words  # noqa: E402
from tares.crew import copilot, launch  # noqa: E402
from tares.crew import proc as crew_proc  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
from tares.integrations.builtin import runtime_github_copilot  # noqa: E402

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from strings(v)


print("== the guide on its own ==")
ck("the three runtimes, named as the command line names them", rg.TITLES == launch.RUNTIME_TITLES, rg.TITLES)
ck("the preview switch is Copilot's own", rg.PREVIEW_ENV == copilot.PREVIEW_ENV)
ck("planning is the setup checklist's command", rg.PLAN_COMMAND == start_steps.SPEC_COMMAND)
ck("the factory's runtime defaults to Claude Code, as launch's", rg.DEFAULT == launch.RUNTIME_DEFAULT)
ck("Claude Code records no runtime; Codex and Copilot do", set(rg.RECORDED) == {crew_proc.CODEX, crew_proc.COPILOT})
tested = ".".join(str(n) for n in copilot.TESTED_CLI)
WANT = {
    "claude_code": (["install", "sign_in"], ["curl -fsSL https://claude.ai/install.sh | bash", "claude"]),
    "codex": (["install", "sign_in"], ["npm install -g @openai/codex@0.171.0", "codex login"]),
    "github_copilot": (["preview", "install", "sign_in"],
                       ["export TARES_COPILOT_PREVIEW=1", f"npm install -g @github/copilot@{tested}", "copilot login"]),
}
for name, (keys, commands) in WANT.items():
    b = rg.block(name)
    ck(f"{name}: a new crew starts on it, and its needs are its own",
       b["runtime"] == b["new"] == name and b["crew"] is None and [n["key"] for n in b["needs"]] == keys
       and [n["command"] for n in b["needs"]] == commands, b)
    ck(f"{name}: planned with tares factory spec, in {rg.TITLES[name]}",
       b["plan"]["command"] == "tares factory spec" and b["plan"]["app"] == rg.TITLES[name]
       and rg.TITLES[name] in b["plan"]["text"] and rg.TITLES[name] in b["plan"]["hand_over"], b["plan"])
    ck(f"{name}: the preview is said only for Copilot", b["preview"] == (name == "github_copilot"))
    sign = next(n for n in b["needs"] if n["key"] == "sign_in")
    ck(f"{name}: its sign-in is said to be apart from the Tares one", "not your Tares one" in sign["text"], sign)
    found = sorted({w for s in strings(b) for w in words.offenders(s)})
    ck(f"{name}: every word passes the console's list", not found, found)
ck("the Copilot SDK is named with the extra that installs it", 'tares[copilot]' in
   next(n["text"] for n in rg.block("github_copilot")["needs"] if n["key"] == "install"))
ck("Copilot's preview says what the cell's runtime says of it", "TARES_COPILOT_PREVIEW=1" in runtime_github_copilot.PREVIEW)

print("== which runtime counts ==")
b = rg.block("codex")
ck("no crew named, none reported: the factory's", b["runtime"] == "codex" and b["crew"] is None
   and b["reported"] is None and b["line"] == "A new crew starts on Codex, the factory's runtime.", b)
b = rg.block("github_copilot", "codex")
ck("a crew reported on Codex before: the guidance is still the factory's, for a new crew",
   b["runtime"] == "github_copilot" and b["preview"] and b["needs"][0]["key"] == "preview"
   and b["plan"]["app"] == "GitHub Copilot CLI" and b["crew"] is None, b)
ck("and what it reported on is said apart", b["reported"] == "codex" and b["reported_title"] == "Codex"
   and b["line"] == ("A new crew starts on GitHub Copilot CLI, the factory's runtime. Your crew last reported on "
                     "Codex: started again from its own crew home, it stays on Codex, and needs what Codex needs."), b)
ck("reported on the factory's runtime: nothing more to say", rg.block("codex", "codex")["line"]
   == "A new crew starts on Codex, the factory's runtime.")
b = rg.block("codex", "github_copilot", "claude_code")
ck("a crew the page names keeps its runtime, and its needs are its own", b["runtime"] == "claude_code"
   and b["crew"] == "claude_code" and b["new"] == "codex" and b["needs"][0]["title"] == "Install Claude Code"
   and b["line"] == ("This crew is on Claude Code: a crew keeps the runtime it was started on. A new crew starts "
                     "on Codex, the factory's runtime."), b)
ck("a named crew on the factory's runtime", rg.block("github_copilot", "", "github_copilot")["line"]
   == "This crew is on GitHub Copilot CLI: a crew keeps the runtime it was started on.")
ck("a runtime this Tares does not know is named, with Claude Code's needs", rg.block("other")["title"] == "other"
   and rg.block("other")["needs"][0]["key"] == "install")
ck("the crew's runtime is its orchestrator's", rg.crew_runtime([{"role": "builder", "runtime": "codex"},
                                                                 {"role": "orchestrator", "runtime": "github_copilot"}])
   == "github_copilot")
ck("of two crews, the one heard from last", rg.crew_runtime([
    {"role": "orchestrator", "runtime": "claude_code", "last_at": "2026-12-01T09:00:00+00:00"},
    {"role": "orchestrator", "runtime": "codex", "last_at": "2026-12-12T09:00:00+00:00"},
    {"role": "orchestrator", "runtime": "github_copilot", "last_at": None}]) == "codex")
ck("a crew asked for by id is that crew's, not the one heard from last", rg.crew_runtime([
    {"role": "orchestrator", "runtime": "codex", "crew_id": "a", "last_at": "2026-12-01T09:00:00+00:00"},
    {"role": "orchestrator", "runtime": "github_copilot", "crew_id": "b", "last_at": "2026-12-12T09:00:00+00:00"}],
    "a") == "codex")
ck("a crew id with no member: none", rg.crew_runtime([{"role": "orchestrator", "crew_id": "a"}], "zzz") == "")
ck("a member that records none is on Claude Code; no member, no crew",
   rg.crew_runtime([{"role": "reviewer"}]) == "claude_code" and rg.crew_runtime([]) == "")

print("== connecting the machine is not the coding program's sign-in ==")
login = next(s for s in start_steps.factory_steps({}) if s["key"] == "login")
ck("the step says it connects to Tares, and that the program's sign-in is separate",
   login["title"] == "Connect your machine to Tares" and "coding program is separate" in login["gets"]
   and login["command"] == "tares login", login)


# ── a scratch cell ────────────────────────────────────────────────────────────────────────────
async def cell():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=120,
            headers={"Authorization": f"Bearer {TOKEN}"}) as cx:

        async def read(tag, want_runtime, want_new, want_crew=None, reported="", crew=""):
            q = f"?crew={crew}" if crew else ""
            fh.clear_cache()
            s = (await cx.get("/api/factory/setup" + q)).json()
            fh.clear_cache()
            h = (await cx.get("/api/home" + q)).json()
            slots = (await cx.get(crew_proc.RUNTIME_SLOT)).json()["slots"]
            slot = next(x["integration"] for x in slots if x["slot"] == "runtime")
            rs, rh = s["onboarding"]["runtime"], h["onboarding"]["runtime"]
            ck(f"{tag}: setup and the home say the same", rs == rh, (rs, rh))
            ck(f"{tag}: the command line reads the same runtime for a new crew", slot == rs["new"] == want_new,
               (slot, rs["new"]))
            ck(f"{tag}: the runtime that counts is {want_runtime}", rs["runtime"] == want_runtime
               and rs["crew"] == want_crew and rs == rg.block(want_new, reported, want_crew or ""), rs)
            step = [st for st in s["steps"] if st["slot"] == "runtime"]
            default = [c.get("id") for st in step for c in st["connected"]
                       if any(t.get("key") == "default" for t in c.get("tags") or [])]
            ck(f"{tag}: the setup runtime step's default is the same", default == [want_new], (default, step))
            return rs

        print("== a fresh cell: Claude Code ==")
        await read("fresh", "claude_code", "claude_code")

        print("== Codex, as tares factory runtime codex sets it ==")
        r = await cx.put("/api/factory/integrations/runtime", json={"name": "codex"})
        ck("set", r.status_code == 200, r.text[:200])
        await read("codex", "codex", "codex")

        print("== GitHub Copilot CLI: only with the preview ==")
        r = await cx.put("/api/factory/integrations/runtime", json={"name": "github_copilot"})
        ck("without the preview it is refused, and nothing changes", r.status_code >= 400, r.status_code)
        await read("refused copilot", "codex", "codex")
        r = await cx.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "preview": True})
        ck("with it, set", r.status_code == 200, r.text[:200])
        await read("copilot", "github_copilot", "github_copilot")
        fh.clear_cache()
        rs = (await cx.get("/api/factory/setup")).json()["onboarding"]["runtime"]
        ck("copilot: the preview comes first among its needs", rs["preview"] and rs["needs"][0]["key"] == "preview")

        print("== the home follows a change at once, though it keeps its answer for a few seconds ==")
        fh.clear_cache()
        before = (await cx.get("/api/home")).json()["onboarding"]["runtime"]["runtime"]
        r = await cx.put("/api/factory/integrations/runtime", json={"name": "codex"})
        after = (await cx.get("/api/home")).json()["onboarding"]["runtime"]["runtime"]
        ck("set to Codex, the next home read says Codex", (before, r.status_code, after) == ("github_copilot", 200, "codex"),
           (before, r.status_code, after))
        r = await cx.put("/api/factory/integrations/runtime/default", json={"name": "codex"})
        ck("making it the default clears the kept home too", r.status_code == 200, r.text[:200])

        print("== back to Claude Code ==")
        r = await cx.put("/api/factory/integrations/runtime", json={"name": "claude_code"})
        ck("set", r.status_code == 200, r.text[:200])
        await read("claude code again", "claude_code", "claude_code")

        print("== a Codex crew reported, then stopped; the factory moves to Copilot; a fresh crew home ==")
        now = datetime.now(timezone.utc)
        c_codex = store.resolve_crew("crew-codex", None, "mac", now)
        store.set_session_station("s-codex", "crew-orchestrator", "orchestrator", "", None, now, c_codex,
                                  runtime="codex")
        store.set_session_state("s-codex", "ended", None, now)
        await cx.put("/api/factory/integrations/runtime", json={"name": "github_copilot", "preview": True})
        rs = await read("fresh crew on copilot", "github_copilot", "github_copilot", None, "codex")
        ck("its needs are Copilot's, the preview first, as `tares factory spec` there asks for it",
           [n["key"] for n in rs["needs"]] == ["preview", "install", "sign_in"]
           and rs["plan"]["app"] == "GitHub Copilot CLI", rs["needs"])
        ck("no Codex sign-in is asked for", not any("codex login" in n["command"] for n in rs["needs"]))
        ck("the stopped crew's Codex is said apart", rs["reported"] == "codex" and "last reported on Codex" in rs["line"],
           rs["line"])
        slot_doc = (await cx.get(crew_proc.RUNTIME_SLOT)).text
        fresh = types.SimpleNamespace(paths=CrewPaths.at(tempfile.mkdtemp()), tares_on=lambda: True,
                                      tares_http=lambda method, path: slot_doc)
        ck("a fresh crew home's crew up and spec start it on the same (launch.planned_runtime)",
           launch.planned_runtime(fresh) == rs["runtime"] == "github_copilot", launch.planned_runtime(fresh))
        rs = await read("the stopped crew, named", "codex", "github_copilot", "codex", "codex", crew=c_codex)
        ck("named, it keeps Codex: its install and ChatGPT sign-in", [n["command"] for n in rs["needs"]]
           == ["npm install -g @openai/codex@0.171.0", "codex login"] and "ChatGPT" in rs["needs"][1]["text"],
           rs["needs"])
        rs = await read("a crew id that is not the caller's", "github_copilot", "github_copilot", None, "codex",
                        crew="c-nobody")
        print("== the home keeps a page that names a crew apart from one that does not ==")
        fh.clear_cache()
        plain = (await cx.get("/api/home")).json()["onboarding"]["runtime"]["runtime"]
        named = (await cx.get(f"/api/home?crew={c_codex}")).json()["onboarding"]["runtime"]["runtime"]
        ck("both read within the kept seconds, each its own", (plain, named) == ("github_copilot", "codex"),
           (plain, named))

        print("== crew ids that name nothing share one kept home, and what has run out goes ==")
        fh.clear_cache()
        made_up = [(await cx.get(f"/api/home?crew=c-made-up-{i}")).json()["onboarding"]["runtime"] for i in range(30)]
        ck("made-up ids: the new crew's guidance", all(r["crew"] is None and r["runtime"] == "github_copilot"
                                                      for r in made_up))
        kept = [k for k in fh._cache if k[0] == id(store)]
        ck("thirty made-up ids keep one body, the one a page that names no crew reads",
           len(kept) == 1 and kept[0][6] == "", [k[6] for k in kept])
        req = types.SimpleNamespace(query_params={"crew": c_codex}, headers={},
                                    state=types.SimpleNamespace(credential={"name": "k", "person": {"id": "p-other"}}, scopes=[]))
        ck("another person's crew is not theirs to name: it keys as none", fh.asked_crew(store, req) == ""
           and fh._cache_key(store, req)[6] == "")
        req.state.credential = {"name": "k", "person": None}
        ck("a credential with no person may name any crew the cell has seen", fh.asked_crew(store, req) == c_codex)
        ck("an id too long to be one is none", fh.asked_crew(store, types.SimpleNamespace(query_params={"crew": "x" * 300})) == "")
        fh._cache[("stale",)] = (time.monotonic() - fh.CACHE_SECONDS - 1, {})
        await cx.get("/api/home?crew=c-made-up-after")   # a hit on the kept body: nothing is stored
        fh._cache.pop(next(k for k in fh._cache if k[0] == id(store)), None)
        await cx.get("/api/home")                          # stores again, and drops what ran out
        ck("storing a body drops what has run out", ("stale",) not in fh._cache, list(fh._cache)[:3])

        print("== the reverse: a Copilot crew reported last, the factory moves to Codex ==")
        later = datetime.now(timezone.utc)
        c_cop = store.resolve_crew("crew-copilot", None, "mac", later)
        store.set_session_station("s-cop", "crew-orchestrator", "orchestrator", "", None, later, c_cop,
                                  runtime="github_copilot")
        store.set_session_state("s-cop", "ended", None, later)
        await cx.put("/api/factory/integrations/runtime", json={"name": "codex"})
        rs = await read("fresh crew on codex", "codex", "codex", None, "github_copilot")
        ck("a fresh crew is told Codex's install and ChatGPT sign-in, no preview",
           [n["command"] for n in rs["needs"]] == ["npm install -g @openai/codex@0.171.0", "codex login"]
           and not rs["preview"] and rs["plan"]["app"] == "Codex", rs["needs"])
        rs = await read("the Copilot crew, named", "github_copilot", "codex", "github_copilot", "github_copilot",
                        crew=c_cop)
        ck("named, it keeps Copilot, the preview first", rs["preview"] and rs["needs"][0]["key"] == "preview")
        await read("the Codex crew, named", "codex", "codex", "codex", "github_copilot", crew=c_codex)

        print("== Claude Code is the factory's again ==")
        await cx.put("/api/factory/integrations/runtime", json={"name": "claude_code"})
        rs = await read("fresh crew on claude code", "claude_code", "claude_code", None, "github_copilot")
        ck("its needs are Claude Code's", [n["command"] for n in rs["needs"]]
           == ["curl -fsSL https://claude.ai/install.sh | bash", "claude"], rs["needs"])


asyncio.run(cell())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
