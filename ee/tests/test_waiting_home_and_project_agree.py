# Tares enterprise licence, see ee/LICENSE
"""Home and the project page answer "Waiting for you" item for item (TR-1832).

Home reads each waiting builder's rows for the whole cell; a project's page reads them for its own
project only. Whatever is read, both lists must be the same: an item on a project's page is exactly
the one Home shows for that project, for its person, and the page's "Waiting for others" holds
exactly what the other people's homes show for that project.

The cell has three people and every kind of item, on two projects:

  - Shop (Kim leads, handed over to Kim's crew): a spec question to Alex, a grant waiting for
    Alex, a desk question to Alex, a refused command, a batch of the crew's answers, a milestone
    whose person check is open (no item since TR-1835), a pull request the merge queue asks Kim to
    merge, a builder stuck
    on a prompt in its terminal, and a builder whose old session was left waiting while its new
    one works (not stuck);
  - Atlas (Alex leads): its spec complete and nobody building it (Ready to start), a question, and
    the question Tares asks when the month's budget is spent (TR-1684), from Tares and no crew;
  - Kim's orchestrator stuck on a prompt, on no project: on Kim's Home as "Every project", on no
    project page.

Each person's Home is compared with each project's page, with the ee team and without it (the core
builders, factory_home.waiting_items).

Run: .venv/bin/python ee/tests/test_waiting_home_and_project_agree.py
Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_waiting_home_and_project_agree.py
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-waiting-agree-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-waiting-agree"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from session_helpers import seed_usage
from tares import factory as factory_mod
from tares import factory_home as fh
from tares import merge_queue as mq
from tares.store import now_utc

P = F = 0
PEOPLE = ("alex", "kim", "lee")


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {TOKEN}"}
    keys, pid = {}, {}

    def ago(**kw):
        return now_utc() - timedelta(**kw)

    async def call(who, method, path, body=None, headers=None):
        hdr = {**(root if who == "root" else keys[who]), **(headers or {})}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr) as cx:
            if isinstance(body, str):
                return await cx.request(method, path, content=body)
            return await cx.request(method, path, json=body)

    async def home(who):
        fh.clear_cache()
        r = await call(who, "GET", "/api/home")
        assert r.status_code == 200, r.text
        return r.json()["waiting_for_you"]

    async def page(who, uid):
        fh.clear_cache()
        r = await call(who, "GET", f"/api/factory/projects/{uid}")
        assert r.status_code == 200, r.text
        return r.json()

    async def make_project(who, name):
        r = await call(who, "POST", "/api/projects", {"name": name, "kind": "software_factory"})
        assert r.status_code in (200, 201), r.text
        return r.json()["id"]

    async def ticket(who, uid, title, repo=None, **fields):
        r = await call(who, "POST", f"/api/projects/{uid}/tickets", {"title": title, "repo": repo})
        assert r.status_code == 201, r.text
        tid = r.json()["id"]
        if fields:
            store.update_ticket(tid, **fields)
        return tid

    def stamp(minutes):
        return (now_utc() - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def st_line(sid, station, role, ago_min, crew, machine, project=""):
        o = {"type": "session_station", "sessionId": sid, "cwd": "/w/crew", "timestamp": stamp(ago_min),
             "station": station, "role": role, "parent": "", "factory_station": station,
             "factory_crew": crew, "crew": crew, "factory_machine": machine, "machine": machine}
        if project:
            o["tares_project"] = project
        return o

    def state_line(sid, state, ago_min, reason=""):
        return {"type": "session_state", "sessionId": sid, "cwd": "/w/crew", "state": state, "reason": reason,
                "timestamp": stamp(ago_min)}

    async def push(who, lines):
        r = await call(who, "POST", "/ingest/claude_code", "\n".join(json.dumps(x) for x in lines) + "\n",
                       headers={"Content-Type": "application/x-ndjson"})
        ck(f"{who}'s crew lines are taken in", r.status_code < 300, r.text)

    async with app.router.lifespan_context(app):
        print("== a cell of three, every kind of item ==")
        for who in PEOPLE:
            r = await call("root", "POST", "/api/keys", {"name": f"{who}-laptop", "scopes": ["admin"],
                                                         "person": {"email": f"{who}-agree@example.com",
                                                                    "name": who.capitalize()}})
            keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
            pid[who] = r.json()["person"]["id"]
        for area, who in (("acme/api", "kim"), ("acme/web", "alex")):
            r = await call("kim", "PUT", f"/api/areas/{area}", {"person_id": pid[who]})
            ck(f"{area} is {who.capitalize()}'s", r.status_code < 300, r.text)

        shop = await make_project("kim", "Shop")
        atlas = await make_project("alex", "Atlas")
        ck("both start as drafts", store.get_project(shop)["status"] == store.get_project(atlas)["status"] == "draft")
        store.set_handover(shop, [{"path": "/w/shop", "name": "acme/api"}], None, "kim", now_utc(),
                           person_id=pid["kim"])
        store.update_project(shop, status="active")
        r = await call("alex", "POST", f"/api/projects/{atlas}/docs", {"kind": "start", "title": "Start", "body": "Build it."})
        ck("Atlas's starting prompt makes it active: ready to start", r.status_code < 300
           and store.get_project(atlas)["status"] == "active", r.text)

        r = await call("kim", "POST", f"/api/projects/{shop}/questions",
                       {"repo": "acme/web", "text": "Which page does the checkout live on?"})
        ck("a spec question to Alex", r.status_code == 201, r.text)
        ck("Shop is handed over: the question leaves it active", store.get_project(shop)["status"] == "active")
        r = await call("kim", "POST", "/api/grants", {"kind": "project", "project": shop,
                                                      "words": "merge to acme/web", "areas": ["acme/web"]})
        ck("a grant waiting for Alex", r.status_code == 201, r.text)
        store.add_desk_item(shop, "Which colour for the links?", "", ["blue", "green"], "blue", "it reads best",
                            "", [], False, "crew-orchestrator", [], ago(hours=3), to_person_id=pid["alex"])
        store.add_desk_item(shop, "shop-build-m1 was refused a command. Allow it?", "", [],
                            "shop-build-m1 may read a status", "it needs it", "", [], False, "crew-orchestrator",
                            [], ago(hours=2), station="shop-build-m1", command="gh api repos/acme/api/statuses/abc")
        call_ = store.add_assumption(shop, "Which logger?", "the standard one", "no new package", "", [],
                                     "shop-build-m1", "builder", ago(hours=5))
        store.add_desk_item(shop, "Keep the crew's call?", "", [], "keep it", "a default", "", [], False,
                            "crew-orchestrator", [call_["label"]], ago(hours=4))
        r = await call("kim", "POST", f"/api/projects/{shop}/milestones", {
            "name": "M1: pages", "checks": [{"check": "open the page", "expect": "it loads", "for": "person"}]})
        ck("a milestone with a person's check", r.status_code < 300, r.text)
        mid = store.milestones_by_project([shop])[shop][0]["id"]
        await ticket("kim", shop, "Pages", "acme/api", milestone=mid, stage="merged", status="done")
        pr_t = await ticket("kim", shop, "Add the footer", "acme/api", stage="review",
                            pr={"url": "https://github.com/acme/api/pull/7", "repo": "acme/api", "number": 7,
                                "head": "aaaaaaa1111"})
        store.add_review(shop, pr_t, None, "aaaaaaa1111", "pass", "ran the tests", None, "crew-reviewer",
                         [], {}, factory_mod.finding_kind, now_utc())
        row = store.merge_queue_add("acme/api", "main", 7, "aaaaaaa1111", pr_t, shop)
        mq._ask(store, row, store.get_ticket(shop, pr_t))
        store.add_desk_item(atlas, "Which font?", "", [], "serif", "it reads well", "", [], False,
                            "crew-orchestrator", [], ago(hours=1))
        seed_usage(store, "atlas-spend", "m1", project=atlas, cost_usd=5.0)
        r = await call("alex", "PUT", f"/api/projects/{atlas}/budget", {"budget_usd": 1})
        ck("Atlas's budget is spent", r.status_code == 200 and r.json()["budget"]["state"] == "over", r.text)

        # Kim's crew: a builder of Shop stuck on a prompt, its other builder's old session left waiting
        # while its new one works, and the orchestrator stuck on no project
        await push("kim", [st_line("k-o", "k-orchestrator", "orchestrator", 8, "k", "m1"),
                           state_line("k-o", "waiting", 8, "Claude Code needs your permission to use Bash"),
                           st_line("k-b1", "shop-build-m1", "builder", 6, "k", "m1", project=shop),
                           state_line("k-b1", "waiting", 6, "Claude Code needs your permission to use Bash"),
                           st_line("k-b2-old", "shop-build-m2", "builder", 30, "k", "m1", project=shop),
                           state_line("k-b2-old", "waiting", 30, "A question it asked long ago"),
                           st_line("k-b2-new", "shop-build-m2", "builder", 3, "k", "m1", project=shop),
                           state_line("k-b2-new", "working", 3)])

        homes = {who: await home(who) for who in PEOPLE}
        kinds = {i["kind"] for w in homes.values() for i in w}
        ck("every kind of item is on someone's Home",
           kinds >= {"question", "grant", "desk", "prs_to_review", "ready_to_start", "terminal"},
           sorted(kinds))
        ck("a milestone whose person check is open is no item: the orchestrator brings it (TR-1835)",
           "milestone_to_check" not in kinds, sorted(kinds))
        terminal = {i["holds_up"]: i for i in homes["kim"] if i["kind"] == "terminal"}
        ck("Kim's Home has her stuck builder on Shop and her orchestrator on every project",
           sorted(terminal) == ["k-orchestrator", "shop-build-m1"]
           and terminal["shop-build-m1"]["project"] == {"id": shop, "name": "Shop"}
           and terminal["k-orchestrator"]["title"] == "Every project" and terminal["k-orchestrator"]["project"] is None,
           {k: (v["title"], v["project"]) for k, v in terminal.items()})
        ck("a station whose old session was left waiting, and whose new one works, is not stuck",
           all("shop-build-m2" not in i["id"] for w in homes.values() for i in w))
        ck("the queue's merge question and the PR are one item on Kim's Home",
           [i["kind"] for i in homes["kim"] if i["kind"] == "prs_to_review"] == ["prs_to_review"]
           and not any("Merge PR #7" in (i["detail"] or "") for i in homes["kim"] if i["kind"] == "desk"))
        ck("no item asks to close a project or to confirm the crew's answers on its own",
           not any(i["kind"] in ("signoff", "calls_to_confirm") for w in homes.values() for i in w))

        async def agree(label):
            homes = {who: await home(who) for who in PEOPLE}
            for uid, name in ((shop, "Shop"), (atlas, "Atlas")):
                on = {who: [i for i in homes[who] if (i.get("project") or {}).get("id") == uid] for who in PEOPLE}
                every = {i["id"] for items in on.values() for i in items}
                ck(f"{label}: {name} has items for someone", bool(every))
                for who in PEOPLE:
                    pg = await page(who, uid)
                    mine = sorted(i["id"] for i in on[who])
                    got = sorted(i["id"] for i in pg["waiting"])
                    ck(f"{label}: {who.capitalize()}'s page of {name} lists what their Home lists for it",
                       got == mine, (got, mine))
                    same = {i["id"]: i for i in on[who]} == {i["id"]: i for i in pg["waiting"]}
                    ck(f"{label}: ... item for item, every field", same,
                       [(a, b) for a, b in zip(sorted(on[who], key=lambda i: i["id"]),
                                               sorted(pg["waiting"], key=lambda i: i["id"])) if a != b][:1])
                    others = sorted(i["id"] for i in pg["waiting_others"])
                    ck(f"{label}: ... and under Waiting for others what the others' Homes list for it",
                       others == sorted(every - set(mine)), (others, sorted(every - set(mine))))
                    ck(f"{label}: ... nothing of another project, and no stuck station of no project",
                       all((i.get("project") or {}).get("id") == uid for i in pg["waiting"] + pg["waiting_others"])
                       and not any("k-orchestrator" in i["id"] for i in pg["waiting"] + pg["waiting_others"]))

        async def asked(fragment):
            """Alex's Home item whose words hold `fragment`."""
            got = [i for i in await home("alex") if fragment in (i["detail"] or "")]
            return got[0] if len(got) == 1 else {"from": got, "meta": ""}

        print("== with the ee team ==")
        await agree("team")
        budget, font = await asked("Budget reached:"), await asked("Which font?")
        ck("team: the budget's question is from Tares", budget["from"] == {"name": "Tares"}, budget["from"])
        ck("team: a crew's question is not", bool(font["meta"]) and font["from"] != {"name": "Tares"},
           font["from"])

        print("== without it: the core builders ==")
        from tares import team as team_mod
        team_mod._set_ee_for_tests(None)
        ck("no ee team now", not team_mod.enabled())
        await agree("core")
        budget, font = await asked("Budget reached:"), await asked("Which font?")
        ck("core: the budget's question is asked by Tares", budget["meta"].startswith("Asked by Tares, "),
           budget["meta"])
        ck("core: a crew's question by the crew", font["meta"].startswith("Asked by the crew, "), font["meta"])

    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
