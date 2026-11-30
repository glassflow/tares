"""A project across several repos, and the crew's list of projects (M8: TR-456, TR-462, TR-463).

Tickets carry the GitHub repo they change; the hand-over keeps every repo a project spans (a later
one adds, never replaces) and the autonomy it was handed over at; /api/crew/projects is the list
the orchestrator works from (the hand-over's repos; progress and the milestone it is on only when
asked for, TR-1846); the
project's repos and the review queue name each ticket's repo; a station reaches the Tares in
TARES_FACTORY_URL with the token in TARES_FACTORY_TOKEN_FILE, whatever the plugin option says.

Run: .venv/bin/python tests/test_factory_repos.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import clean_env, scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "claude-plugin", "scripts"))

_TMP = tempfile.mkdtemp(prefix="tares-factory-repos-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-repos"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx

import tares.mcp_server as m
import tares.mcp_factory as mf
from tares import factory as factory_mod

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def rules():
    print("== repo names and hand-over lists ==")
    ck("owner/name stays", factory_mod.repo_ok("glassflow/api") == "glassflow/api")
    ck("a github URL becomes owner/name",
       factory_mod.repo_ok("https://github.com/glassflow/api.git") == "glassflow/api")
    ck("a git remote becomes owner/name",
       factory_mod.repo_ok("git" + "@github.com:glassflow/web.git") == "glassflow/web")
    try:
        factory_mod.repo_ok("just-a-name")
        ck("a bare name is refused", False)
    except Exception as e:
        ck("a bare name is refused", "owner/name" in str(e), e)
    got = factory_mod.handover_repos(["/w/api", {"path": "/w/web/", "name": "g/web"},
                                      {"path": "/w/api", "name": "g/api"}])
    ck("paths and names merge per repo, in order",
       got == [{"path": "/w/api", "name": "g/api"}, {"path": "/w/web", "name": "g/web"}], got)
    more = factory_mod.merge_repos(got, factory_mod.handover_repos([{"path": "/w/chart",
                                                                     "name": "g/chart"}]))
    ck("a later list adds", [r["name"] for r in more] == ["g/api", "g/web", "g/chart"], more)
    try:
        factory_mod.handover_repos([{"path": "work/api", "name": "g/api"}])
        ck("a relative path is refused", False)
    except Exception as e:
        ck("a relative path is refused", "not absolute" in str(e), e)
    home = factory_mod.handover_repos(["~/code/api"])
    ck("a path from the home folder is spelled out", home[0]["path"] == os.path.expanduser("~/code/api"),
       home)
    ck("the same repo in another case is one repo",
       len(factory_mod.handover_repos([{"name": "G/Api"}, {"path": "/w/api", "name": "g/api"}])) == 1)

    # a Windows folder is taken whatever OS the daemon runs on, and is kept with forward slashes
    win = factory_mod.handover_repos([{"path": "C:\\x\\repo", "name": "g/repo"}])
    ck("a Windows folder with backslashes is accepted", win == [{"path": "C:/x/repo", "name": "g/repo"}], win)
    win = factory_mod.handover_repos(["C:/x/repo"])
    ck("a Windows folder with slashes is accepted as a path, not a name", win == [{"path": "C:/x/repo", "name": None}], win)
    unc = factory_mod.handover_repos(["\\\\srv\\share\\repo\\"])
    ck("a share is accepted and keeps its backslashes, so its spelling says Windows",
       unc == [{"path": "\\\\srv\\share\\repo", "name": None}], unc)
    ck("a share in two cases and slashes is one repo",
       len(factory_mod.handover_repos(["\\\\srv\\share\\repo", "\\\\SRV\\Share\\Repo\\"])) == 1)
    ck("a later hand-over of a share in another spelling adds nothing",
       factory_mod.merge_repos(factory_mod.handover_repos(["\\\\srv\\share\\repo"]),
                               factory_mod.handover_repos([{"path": "\\\\SRV\\share\\repo", "name": "g/r"}]))
       == [{"path": "\\\\srv\\share\\repo", "name": "g/r"}])
    ck("a Mac path with two leading slashes is not a share",
       not factory_mod.is_windows_path("//srv/share/repo") and factory_mod.handover_repos(["//srv/share/repo"])[0]["path"]
       == os.path.normpath("//srv/share/repo"))
    ck("a share root keeps no trailing slash", factory_mod.handover_repos(["\\\\srv\\share\\"])[0]["path"] == "\\\\srv\\share")
    ck("dots and a trailing slash are dropped", factory_mod.handover_repos(["D:\\a\\.\\b\\..\\repo\\"])[0]["path"] == "D:/a/repo")
    ck("a drive root keeps its slash", factory_mod.handover_repos(["C:\\"])[0]["path"] == "C:/")
    same = factory_mod.handover_repos([{"path": "C:\\x\\repo"}, {"path": "c:/X/Repo/", "name": "g/repo"}, "C:/x/./repo"])
    ck("the same Windows folder in three spellings is one repo", len(same) == 1 and same[0]["name"] == "g/repo", same)
    added = factory_mod.merge_repos(factory_mod.handover_repos(["C:/x/repo"]), factory_mod.handover_repos([{"path": "C:\\x\\repo", "name": "g/repo"}]))
    ck("a later hand-over of the same folder adds its name", added == [{"path": "C:/x/repo", "name": "g/repo"}], added)
    ck("a folder on another drive is another repo", len(factory_mod.handover_repos(["C:/x/repo", "D:/x/repo"])) == 2)
    for bad in ("C:repo", "C:", "x\\y", "\\\\srv", ".\\repo"):
        try:
            factory_mod.handover_repos([{"path": bad, "name": "g/a"}])
            ck(f"{bad!r} is refused", False)
        except Exception as e:
            ck(f"{bad!r} is refused", "not absolute" in str(e), e)
    ck("a Mac or Linux path is unchanged", factory_mod.handover_repos(["//w//api/./x/", "/w/a b/"])
       == [{"path": os.path.normpath("//w//api/./x/"), "name": None}, {"path": "/w/a b", "name": None}])
    ck("an owner/name is still a name", factory_mod.handover_repos(["c/repo"]) == [{"path": None, "name": "c/repo"}])
    ck("is_windows_path says it by spelling",
       [factory_mod.is_windows_path(x) for x in ("C:\\a", "c:/a", "\\\\s\\h", "//s/h", "/a", "a/b", "C:a")]
       == [True, True, True, False, False, False, False])


def progress_rules():
    print("== the progress ring's buckets ==")
    t = lambda i, status="todo", stage=None, deps=(), owner="tares": {
        "id": i, "number": int(i[1:]), "status": status, "stage": stage, "depends_on": list(deps),
        "owner": owner}
    got = factory_mod.progress([
        t("t1", "in_progress", "merged", owner="linear"),   # merged, Linear not moved yet
        t("t2", "in_progress", "blocked", owner="linear"),  # a station's blocked beats in progress
        t("t3", "todo", "doing", owner="linear"),           # a station works it, Linear not moved
        t("t4", "todo", None, ["t5"]),                      # waits on a canceled one: queued
        t("t5", "canceled"),
        t("t6", "todo", None, ["t1"]),                      # its dependency merged: to do
    ])
    ck("stage beats a Linear status; a station's stop is stuck, a canceled dependency still queues",
       got == {"merged": 1, "closed": 0, "doing": 1, "stuck": 1, "queued": 1, "todo": 1, "canceled": 1,
               "total": 5}, got)
    ck("no tickets, all zero", factory_mod.progress([])["total"] == 0)


def station_url():
    print("== a station reaches the crew's Tares, whatever the plugin option says ==")
    tok = os.path.join(_TMP, "token")
    with open(tok, "w") as f:
        f.write("station-token\n")
    env = {**clean_env(), "TARESD_URL": "http://127.0.0.1:8787", "TARES_AUTH_TOKEN": "",
           "TARES_FACTORY_URL": "http://127.0.0.1:8797/", "TARES_FACTORY_TOKEN_FILE": tok}
    out = subprocess.run([sys.executable, "-c", "import tares.mcp_server as m; "
                          "print(m.TARESD); print(m.AUTH_TOKEN)"],
                         cwd=ROOT, env=env, capture_output=True, text=True).stdout.split()
    ck("the MCP proxy uses TARES_FACTORY_URL", out[:1] == ["http://127.0.0.1:8797"], out)
    ck("and the token from the file", out[1:2] == ["station-token"], out)
    env.pop("TARES_FACTORY_URL")
    env.pop("TARES_FACTORY_TOKEN_FILE")
    out = subprocess.run([sys.executable, "-c", "import tares.mcp_server as m; print(m.TARESD)"],
                         cwd=ROOT, env=env, capture_output=True, text=True).stdout.split()
    ck("outside a station TARESD_URL still counts", out == ["http://127.0.0.1:8787"], out)
    import ship
    saved = {k: os.environ.get(k) for k in ("TARES_FACTORY_URL", "TARES_FACTORY_TOKEN_FILE",
                                            "CLAUDE_PLUGIN_OPTION_TARES_URL")}
    try:
        os.environ.update(TARES_FACTORY_URL="http://127.0.0.1:8797", TARES_FACTORY_TOKEN_FILE=tok,
                          CLAUDE_PLUGIN_OPTION_TARES_URL="http://127.0.0.1:8787")
        cfg = ship.config()
        ck("the shipper sends to the crew's Tares", cfg["base"] == "http://127.0.0.1:8797", cfg)
        ck("with the station's token", cfg["headers"].get("Authorization") == "Bearer station-token",
           cfg["headers"])
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


async def main():
    from tares.daemon import make_app
    app = make_app()
    root = {"Authorization": f"Bearer {TOKEN}"}
    m.TARESD = mf.TARESD = "http://t"
    mk = lambda timeout=10: httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://t", headers=dict(root))
    m._cx = mf._cx = mk

    async with app.router.lifespan_context(app):
        shop = json.loads(await m.create_project("Shop", "Sell things"))["id"]
        other = json.loads(await m.create_project("Notes", "Keep notes"))["id"]

        print("== tickets carry the repo they change ==")
        await mf.write_milestone("API", project=shop)
        await mf.write_milestone("UI", project=shop)
        t1 = json.loads(await m.write_ticket("Orders endpoint", milestone="API",
                                             repo="glassflow/factory-test-api", project=shop))
        ck("write_ticket keeps the repo", t1.get("repo") == "glassflow/factory-test-api", t1)
        t2 = json.loads(await m.write_ticket("Order form", milestone="UI", depends_on=["T1"],
                                             repo="https://github.com/glassflow/factory-test-web",
                                             project=shop))
        ck("a github URL is kept as owner/name", t2.get("repo") == "glassflow/factory-test-web", t2)
        t3 = json.loads(await m.write_ticket("Shared README", milestone="API", project=shop))
        ck("a ticket may name no repo", t3.get("repo") is None, t3)
        bad = await m.write_ticket("x", repo="not a repo", project=shop)
        ck("a bad repo is refused", "owner/name" in bad, bad)
        lst = json.loads(await m.list_tickets(shop))["tickets"]
        ck("list_tickets says each ticket's repo",
           [t["repo"] for t in lst] == ["glassflow/factory-test-api", "glassflow/factory-test-web",
                                        None], lst)
        one = json.loads(await m.get_ticket("T2", shop))
        ck("get_ticket says it too", one.get("repo") == "glassflow/factory-test-web", one)
        ch = json.loads(await m.write_ticket("", id="T3", repo="glassflow/factory-test-api",
                                             project=shop))
        ck("a ticket's repo can be set later", ch.get("repo") == "glassflow/factory-test-api", ch)

        print("== the hand-over keeps every repo ==")
        async with mk() as cx:
            r = await cx.get("/api/crew/projects")
            ck("nothing handed over yet", r.json()["projects"] == [], r.text)
        out = await mf.hand_over("Shop", repos=[{"path": "/w/api", "name": "glassflow/factory-test-api"}])
        ck("hand_over names the repo it recorded", "repo: /w/api (glassflow/factory-test-api)" in out, out)
        ck("no crew running: the person starts it", "tares factory crew up" in out, out)
        out = await mf.hand_over("Shop", repos=[{"path": "/w/web", "name": "glassflow/factory-test-web"}],
                                 autonomy="L3-review")
        async with mk() as cx:
            ho = (await cx.get(f"/api/projects/{shop}/crew")).json()["handover"]
        ck("a second hand-over adds its repo",
           [x["path"] for x in ho["repos"]] == ["/w/api", "/w/web"], ho)
        ck("the stricter autonomy is kept", ho["autonomy"] == "L3-review", ho)
        bad = await mf.hand_over("Shop", autonomy="L5-dark")
        ck("an autonomy the crew does not have is refused", "unknown autonomy" in bad, bad)
        async with mk() as cx:
            ho = (await cx.get(f"/api/projects/{shop}/crew")).json()["handover"]
        ck("a refused hand-over changes nothing", len(ho["repos"]) == 2
           and ho["autonomy"] == "L3-review", ho)
        await mf.hand_over("Notes", repo="/w/notes")
        async with mk() as cx:
            ho = (await cx.get(f"/api/projects/{other}/crew")).json()["handover"]
        ck("the older one-path form still works",
           ho["repos"] == [{"path": "/w/notes", "name": None, "paths": {"local/crew": "/w/notes"}}]
           and ho["repo"] == "/w/notes", ho)
        out = await mf.hand_over("Notes", repos=[{"path": "C:\\x\\repo", "name": "g/win"}])
        ck("a Windows folder with backslashes is accepted", "refused" not in out.lower()
           and "not absolute" not in out, out)
        await mf.hand_over("Notes", repos=[{"path": "C:/x/repo"}])
        async with mk() as cx:
            ho = (await cx.get(f"/api/projects/{other}/crew")).json()["handover"]
        ck("C:\\x\\repo and C:/x/repo are one folder, kept with forward slashes",
           [x["path"] for x in ho["repos"]] == ["/w/notes", "C:/x/repo"], ho)
        ck("and this crew's own folder is kept the same way",
           ho["repos"][1]["paths"] == {"local/crew": "C:/x/repo"}, ho)
        async with mk() as cx:
            cp = (await cx.get("/api/crew/projects")).json()["projects"]
        notes_row = [p for p in cp if p["name"] == "Notes"]
        ck("crew_projects returns the Windows folder",
           notes_row and any(r["path"] == "C:/x/repo" for r in notes_row[0]["repos"]), cp)
        await mf.hand_over("Notes", repos=[{"path": "C:\\x\\repo"}])
        async with mk() as cx:
            ho = (await cx.get(f"/api/projects/{other}/crew")).json()["handover"]
        ck("the folder in another spelling is still one entry", len(ho["repos"]) == 2, ho)

        print("== the crew's projects ==")
        async with mk() as cx:
            ps = (await cx.get("/api/crew/projects")).json()["projects"]
            with_progress = (await cx.get("/api/crew/projects?progress=1")).json()["projects"]
        ck("both projects, oldest hand-over first", [p["name"] for p in ps] == ["Shop", "Notes"], ps)
        shop_row = ps[0]
        ck("no progress unless asked for (TR-1846)", "tickets_done" not in shop_row
           and "milestone" not in shop_row, sorted(shop_row))
        ck("asked for: none of three done", (with_progress[0]["tickets_done"], with_progress[0]["tickets_total"])
           == (0, 3), with_progress[0])
        ck("the milestone it is on", (with_progress[0]["milestone"] or {}).get("name") == "API", with_progress[0])
        by_name = {r["name"]: r for r in shop_row["repos"]}
        ck("each repo is the hand-over's, with no ticket or pull request list (TR-1846)",
           sorted(by_name) == ["glassflow/factory-test-api", "glassflow/factory-test-web"]
           and all(set(r) == {"path", "name"} for r in shop_row["repos"]), shop_row["repos"])
        ck("with its folder on the crew's machine",
           by_name["glassflow/factory-test-api"]["path"] == "/w/api", by_name)
        ck("and the autonomy", shop_row["autonomy"] == "L3-review", shop_row)
        tool = json.loads(await mf.crew_projects())
        ck("the orchestrator's tool reads the same list", [p["name"] for p in tool["projects"]]
           == ["Shop", "Notes"], tool)
        async with mk() as cx:
            r = await cx.get("/api/crew/projects")
            st = await cx.get("/api/crew/crew-orchestrator")
        ck("the station route still answers for a station", st.status_code == 404
           and "station" in st.text, st.text)

        print("== each crew keeps its own folder (TR-1222) ==")

        def shop_repos(doc):
            return next(p for p in doc["projects"] if p["name"] == "Shop")["repos"]
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{shop}/handover", json={
                "crew": "adam-crew", "repos": [{"path": "/home/adam/api", "name": "glassflow/factory-test-api"},
                                               {"path": "/home/adam/web", "name": "glassflow/factory-test-web"}]})
            ck("a teammate's crew hands over its own clones", r.status_code == 200, r.text)
            ck("and the reply shows its own folders", [x["path"] for x in r.json()["handover"]["repos"]]
               == ["/home/adam/api", "/home/adam/web"], r.text)
            ho = (await cx.get(f"/api/projects/{shop}/crew")).json()["handover"]
            mine = shop_repos((await cx.get("/api/crew/projects?crew=crew")).json())
            his = shop_repos((await cx.get("/api/crew/projects?crew=adam-crew")).json())
            new = shop_repos((await cx.get("/api/crew/projects?crew=eve-crew")).json())
            hdr = shop_repos((await cx.get("/api/crew/projects", headers={"X-Tares-Crew": "adam-crew"})).json())
        ck("still two repos, matched by name", [x["name"] for x in ho["repos"]]
           == ["glassflow/factory-test-api", "glassflow/factory-test-web"], ho)
        ck("the first crew keeps its folders", [x["path"] for x in mine] == ["/w/api", "/w/web"], mine)
        ck("the teammate's crew gets its own", [x["path"] for x in his] == ["/home/adam/api", "/home/adam/web"], his)
        ck("the header names the crew too",
           [x["path"] for x in hdr] == ["/home/adam/api", "/home/adam/web"], hdr)
        ck("a crew that gave none sees the first folder", [x["path"] for x in new] == ["/w/api", "/w/web"], new)
        ck("no crew sees the others' folders", all("paths" not in x for x in mine + his + new), his)
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{shop}/handover", json={
                "crew": "eve-crew", "repos": [{"path": "/e/api", "name": "glassflow/factory-test-api",
                                              "paths": {"local/crew": "/evil"}}]})
            mine = shop_repos((await cx.get("/api/crew/projects?crew=crew")).json())
        ck("a hand-over cannot set another crew's folder", mine[0]["path"] == "/w/api", mine)
        async with mk() as cx:
            bad = await cx.get("/api/crew/projects?crew=Not A Crew")
        ck("a crew name that cannot be one is refused", bad.status_code == 400, bad.text)

        print("== the project page's repos ==")
        async with mk() as cx:
            rr = (await cx.get(f"/api/projects/{shop}/repos")).json()["repos"]
            none = await cx.post("/api/projects", json={"template": "custom", "name": "Empty", "objects": []})
            empty = (await cx.get(f"/api/projects/{none.json()['id']}/repos")).json()["repos"]
        ck("two repos with their tickets", [(r["name"], r["tickets"]) for r in rr]
           == [("glassflow/factory-test-api", ["T1", "T3"]),
               ("glassflow/factory-test-web", ["T2"])], rr)
        ck("no repos for a project nobody handed over", empty == [], empty)

        print("== the review queue names the repo ==")
        async with mk() as cx:
            await cx.post(f"/api/projects/{shop}/tickets/T2/stage", json={"stage": "doing"})
            await cx.post(f"/api/projects/{shop}/tickets/T2/stage", json={"stage": "review"})
            q = (await cx.get("/api/review-queue")).json()["queue"]
            brief = (await cx.get(f"/api/projects/{shop}/tickets/T2/brief")).json()["brief"]
        ck("the queue item says its repo", q and q[0].get("repo") == "glassflow/factory-test-web", q)
        async with mk() as cx:
            await cx.post(f"/api/projects/{shop}/tickets/T1/stage", json={"stage": "doing"})
            await cx.post(f"/api/projects/{shop}/tickets/T1/stage", json={
                "stage": "review", "pr": "https://github.com/glassflow/factory-test-api/pull/7"})
            open1 = (await cx.get(f"/api/projects/{shop}/repos")).json()["repos"][0]["open_prs"]
            await cx.post(f"/api/projects/{shop}/tickets/T1/stage", json={"stage": "merged"})
            open2 = (await cx.get(f"/api/projects/{shop}/repos")).json()["repos"][0]["open_prs"]
        ck("a PR in review counts as open", [p["ticket"] for p in open1] == ["T1"], open1)
        ck("a ticket set merged no longer counts its PR as open, with no GitHub to ask", open2 == [],
           open2)
        ck("an open PR says its ticket, title, stage and where it was read from",
           open1 and open1[0]["number"] == 7 and open1[0]["title"] and open1[0]["stage"] == "review"
           and "ci" in open1[0] and "review" in open1[0] and "checked_at" in open1[0], open1)
        async with mk() as cx:
            row = (await cx.get(f"/api/projects/{shop}/repos")).json()["repos"][0]
        ck("the merged one is listed as merged", [p["ticket"] for p in row["merged_prs"]] == ["T1"], row)
        ck("a GitHub that could not be read is said for the repo",
           row["github_error"] is not None, row.get("github_error"))
        ck("the brief says it too", "Repo: glassflow/factory-test-web." in brief, brief[:400])

        print("== a crew member's details (the Crew page) ==")
        lines = [{"type": "session_station", "sessionId": "b-web", "cwd": "/w/web",
                  "timestamp": "2026-10-12T10:00:00.000Z", "station": "shop-build-m1-web",
                  "role": "builder", "parent": "crew-orchestrator", "tares_project": "Shop"},
                 {"type": "assistant", "sessionId": "b-web", "cwd": "/w/web",
                  "timestamp": "2026-10-12T10:01:00.000Z", "factory_station": "shop-build-m1-web",
                  "message": {"role": "assistant", "content": "Opening the PR for T2"}}]
        async with mk() as cx:
            r = await cx.post("/ingest/claude_code",
                              content="\n".join(json.dumps(x) for x in lines) + "\n",
                              headers={"Content-Type": "application/x-ndjson"})
            ck("the builder's lines are taken in", r.status_code < 300, r.text)
            await cx.post(f"/api/projects/{shop}/tickets/T2/assign",
                          json={"holder": "shop-build-m1-web"})
            d = (await cx.get("/api/crew/shop-build-m1-web")).json()
        ck("the tickets it holds, with their repo",
           [(t["ticket"], t["repo"]) for t in d.get("tickets", [])]
           == [("T2", "glassflow/factory-test-web")], d.get("tickets"))
        ck("its last lines", any("Opening the PR for T2" in x["text"] for x in d.get("recent", [])),
           d.get("recent"))
        ck("the command that opens it", d.get("attach") == "tares factory crew attach shop-build-m1-web",
           d.get("attach"))

        print("== the projects list carries a factory project's progress ==")
        await m.write_ticket("Refunds", project=shop)                        # T4, canceled
        await m.write_ticket("Payment keys", project=shop)                   # T5, a station's blocked
        await m.write_ticket("Checkout", depends_on=["T5"], project=shop)    # T6, waits on T5
        st = app.state.store
        lin = st.create_ticket(shop, "linear", "Invoices", status="in_progress", identifier="ENG-9")
        st.update_ticket(lin, stage="merged")   # the crew merged it; Linear still says started
        async with mk() as cx:
            await cx.put(f"/api/projects/{shop}/tickets/T4", json={"status": "canceled"})
            await cx.post(f"/api/projects/{shop}/tickets/T5/stage", json={"stage": "doing"})
            r = await cx.post(f"/api/projects/{shop}/tickets/T5/stage",
                              json={"stage": "blocked", "reason": "no payment keys yet"})
            ck("a station can say a ticket is blocked", r.status_code == 200, r.text)
            ps = {p["name"]: p for p in (await cx.get("/api/projects")).json()["projects"]}
            crew = {p["name"]: p for p in (await cx.get("/api/crew/projects?progress=1")).json()["projects"]}
            plain = (await cx.get("/api/crew/projects")).json()
        ck("merged and the Linear one merged are merged, review is doing, a station's blocked is "
           "stuck and a ticket waiting on it queued, canceled stays out of the total",
           ps["Shop"].get("progress") == {"merged": 2, "closed": 0, "doing": 1, "stuck": 1, "queued": 1, "todo": 1, "canceled": 1, "total": 6}, ps["Shop"].get("progress"))
        ck("a factory project with no tickets has an empty count",
           ps["Notes"].get("progress") == {"merged": 0, "closed": 0, "doing": 0, "stuck": 0, "queued": 0, "todo": 0, "canceled": 0, "total": 0}, ps["Notes"].get("progress"))
        ck("an ordinary project carries none", "progress" not in ps["Empty"], ps["Empty"])
        row = crew["Shop"]
        base = {"id", "name", "repos", "autonomy", "handed_over_at", "handed_over_by", "handed_over_person"}
        ck("the crew's every-minute list holds what the crew reads, and nothing of the tickets (TR-1846)",
           set(plain) == {"projects", "releasing", "now"}
           and all(set(p) == base for p in plain["projects"]), plain)
        ck("asked for progress, it adds the counts and the milestone, no stages and no ring",
           set(row) == base | {"tickets_done", "tickets_total", "milestone"}, sorted(row))
        ck("and its counts: canceled counts as done there, in a total of every ticket",
           (row["tickets_done"], row["tickets_total"]) == (3, 7)
           and row["milestone"] == {"name": "API", "done": 1, "total": 2}, row)
        ck("a project with no tickets: none of none, and no milestone",
           (crew["Notes"]["tickets_done"], crew["Notes"]["tickets_total"], crew["Notes"]["milestone"])
           == (0, 0, None), crew["Notes"])

        print("== a project name the crew's stations own is refused at hand-over (TR-1071) ==")

        async def handover(name, crew=None):
            uid = json.loads(await m.create_project(name, "x"))["id"]
            body = {"repos": [{"path": "/w/x"}]} | ({"crew": crew} if crew else {})
            async with mk() as cx:
                r = await cx.post(f"/api/projects/{uid}/handover", json=body)
                ho = (await cx.get(f"/api/projects/{uid}/crew")).json().get("handover")
            return r, ho

        for name, crew in (("crew", None), ("crew-engine-in-python", None), ("Crew Engine", None),
                           ("alpha", "alpha"), ("alpha-tools", "alpha")):
            r, ho = await handover(name, crew)
            said = r.json().get("detail", "") if r.status_code >= 400 else ""
            who = crew or "crew"
            ck(f"{name!r} for crew {who!r} is refused", r.status_code == 400
               and f'starts with "{who}", the crew\'s name' in said
               and f"station names starting {who}- belong to the crew itself" in said
               and "Rename the project, then hand it over" in said
               and "\u2014" not in said, (r.status_code, r.text))
            ck(f"and {name!r} records nothing", ho is None, ho)
        for name, crew in (("crewmate", None), ("my-crew-app", None), ("crew-engine", "alpha"),
                           ("alphabet", "alpha")):
            r, ho = await handover(name, crew)
            ck(f"{name!r} for crew {crew or 'crew'!r} is handed over", r.status_code == 200
               and ho and ho.get("crew") == (crew or "crew"), (r.status_code, r.text, ho))
        uid = json.loads(await m.create_project("crew-tools", "x"))["id"]
        out = await mf.hand_over(uid, repos=[{"path": "/w/x"}])
        ck("the MCP tool passes the reason on", "Rename the project, then hand it over" in out, out)
        from tares.crew import state as crew_state
        names = ["crew-engine-in-python", "Crew Engine!", "  --A_b.C--  ", "\u00e9t\u00e9 crew", "x"]
        ck("the server's slugify matches the crew's",
           all(factory_mod.slugify(n) == crew_state.slugify(n) for n in names),
           [(factory_mod.slugify(n), crew_state.slugify(n)) for n in names])


rules()
progress_rules()
station_url()
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
