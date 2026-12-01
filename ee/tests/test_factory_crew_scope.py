# Tares enterprise licence, see ee/LICENSE
"""Factory Settings, the Crew page and the home card read the setting the save writes (TR-893).

A signed-in owner (an admin key that names a person) saves the crew's settings as their own, not
as the cell's default. Every screen that shows those settings must read the same scope, or the
control snaps back after a reload. The owner changes how far the crew may go, the number of
builders, the challenger and pacing; each of the three screens shows the new value on the next
read. The cell's own credential still sets the default, which a second person who set nothing sees.

Run: .venv/bin/python ee/tests/test_factory_crew_scope.py
"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

TMP = tempfile.mkdtemp(prefix="tares-factory-crew-scope-")
os.environ["TARES_HOME"] = os.path.join(TMP, "t")
os.environ["TARES_CATALOG"] = os.path.join(TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-crew-scope"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx

P = F = 0
MERGES = "The crew merges"


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    from tares.daemon import make_app
    app = make_app()
    keys, pids = {}, {}

    async def call(who, method, path, body=None):
        hdr = {"Authorization": f"Bearer {TOKEN}"} if who == "root" else keys[who]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr) as cx:
            return await cx.request(method, path, json=body)

    async with app.router.lifespan_context(app):
        for who in ("alex", "kim"):
            r = await call("root", "POST", "/api/keys", {
                "name": f"{who}-laptop", "scopes": ["admin"],
                "person": {"email": f"{who}-cs@example.com", "name": who.capitalize()}})
            keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
            pids[who] = r.json()["person"]["id"]
        store = app.state.store
        store.create_project("prj-x", "Project X", goal="Build X")

        async def seen(who):
            """What the three screens show, for this person, right now."""
            s = (await call(who, "GET", "/api/factory/settings")).json()["crew"]
            c = (await call(who, "GET", "/api/factory/crew/autonomy")).json()   # the Crew page's Autonomy tab
            hm = (await call(who, "GET", "/api/home")).json()["crew"]["how_far"]
            rv = (await call(who, "GET", "/api/factory/reviews")).json()["autonomy_text"]
            return {"reviews": rv, "settings": (s["how_far"]["value"], s["builders_max"], s["challenger"], s["pace"]),
                    "crew": c, "home": hm}

        print("== before: the cell's default ==")
        before = await seen("alex")
        ck("the owner starts on the cell's default", before["settings"][0] != "L4-ship", str(before))

        print("== the owner saves their own ==")
        r = await call("alex", "PUT", "/api/crew/settings", {"autonomy": "L4-ship", "builders_max": 5,
                                                              "challenger": True, "pace": True})
        ck("the save answers", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        ck("and stores a personal setting, not the cell's default",
           (await call("root", "GET", "/api/crew/settings")).json()["autonomy"] != "L4-ship")
        now = await seen("alex")
        ck("Settings shows the saved value after a reload", now["settings"] == ("L4-ship", 5, True, True),
           str(now["settings"]))
        ck("the Crew page's Autonomy tab shows it", now["crew"]["how_far"]["value"] == "L4-ship"
           and now["crew"]["builders_text"] == "Up to 5 builders at once" and now["crew"]["whose"] == "mine",
           str(now["crew"]))
        ck("the home card shows it", now["home"]["autonomy"] == "L4-ship", str(now["home"]))
        ck("the Reviews page says who merges", MERGES in now["reviews"], now["reviews"])

        print("== another person and the cell are unchanged ==")
        other = await seen("kim")
        ck("a second person sees the cell's default", other["settings"][0] != "L4-ship", str(other))
        ck("on every screen", other["home"]["autonomy"] != "L4-ship"
           and other["crew"]["how_far"]["value"] != "L4-ship" and MERGES not in other["reviews"], str(other))
        r = await call("kim", "GET", f"/api/factory/crew/autonomy?person={pids['alex']}")
        ck("and Kim sees Alex's own on the Autonomy tab, read only",
           r.json()["whose"] == "person" and r.json()["how_far"]["value"] == "L4-ship"
           and r.json()["can_change"] is False and r.json()["title"] == "Alex's autonomy", r.text)

        print("== what waits on the person follows the saved how-far ==")
        from tares import claude_usage, factory as factory_mod
        from tares.envelope import now_utc
        store.set_project_kind("prj-x", "software_factory")
        store.update_project("prj-x", status="active")
        # a pull request waits for the owner of its ticket (factory_owners), at the level the merge
        # queue merges its project at: the hand-over's, else the crew of whoever handed it over
        # (merge_queue.autonomy_of). Never the viewer's own how-far.
        store.set_project_lead("prj-x", pids["kim"])
        t = store.create_ticket("prj-x", "tares", "Page", repo="example-org/svc")
        store.update_ticket(t, assignee_person_id=pids["kim"])
        store.update_ticket(t, stage="review", pr={
            "url": "https://github.com/example-org/svc/pull/7", "number": 7, "repo": "example-org/svc",
            "head": "cccc333", "ci": "success", "title": "PR: Page"})
        store.add_review("prj-x", t, None, "cccc333", "pass", "ran the tests", None, "crew-reviewer",
                         [], {}, factory_mod.finding_kind, now_utc())
        # the merge queue's tick asks for the merge (TR-1832); its question goes to the lead, Kim
        from tares import merge_queue as mq
        row = store.merge_queue_add("example-org/svc", "main", 7, "cccc333", t, "prj-x")
        mq._ask(store, row, store.get_ticket("prj-x", t))

        async def waits(who):
            """Does the pull request wait on this person, on the project page? (The Projects row says
            nothing of what waits since TR-1831.)"""
            pg = (await call(who, "GET", "/api/factory/projects/prj-x")).json()
            return any(w["kind"] == "prs_to_review" for w in pg["waiting"])

        ck("not handed over, under the cell's L3-review default, a passed PR waits on its ticket's owner",
           await waits("kim") is True, str(await waits("kim")))
        ck("not on Alex, whose ticket it is not, whatever Alex saved",
           await waits("alex") is False, str(await waits("alex")))

        print("== the Tickets filter orders its projects as the Projects list does ==")
        # by status, then the newest change, the same for everyone: what waits on a person does
        # not move a project (TR-1831). The busier project is newer.
        store.create_project("prj-y", "Project Y", goal="Build Y")
        store.set_project_kind("prj-y", "software_factory")
        store.update_project("prj-y", status="active")
        # prj-x keeps its passed PR in review (a done ticket would leave review, TR-1008)
        store.create_ticket("prj-x", "tares", "Next", repo="example-org/svc")   # and one still to do
        busy = store.create_ticket("prj-y", "tares", "Busy", repo="example-org/svc2")
        store.update_ticket(busy, stage="doing")

        async def order(who):
            r = (await call(who, "GET", "/api/factory/tickets")).json()
            return [p["id"] for p in r["projects"]]

        ok_kim, ok_alex = await order("kim"), await order("alex")
        ck("the person who must merge sees the newer project first too", ok_kim[0] == "prj-y", str(ok_kim))
        ck("and so does someone it does not wait on", ok_alex[0] == "prj-y", str(ok_alex))

        print("== handed over by the owner who saved L4-ship: the crew merges it ==")
        store.set_handover("prj-x", [], None, "alex", now_utc(), person_id=pids["alex"])
        # at L4-ship the queue's next tick asks nobody: its question goes and the row is the crew's
        mq._withdraw(store, row, "the crew merges it")
        store.merge_queue_update(row["id"], state="queued", desk_item=None)
        ck("the hand-over person's L4-ship has the crew merge it: nothing waits on Kim",
           await waits("kim") is False, str(await waits("kim")))

        print("== pacing follows the saved value ==")
        from datetime import timedelta
        soon = (now_utc() + timedelta(hours=1)).isoformat()
        # the /usage reading Alex's crew sent: it paces Alex's crew only, and the Crew page says so while
        # Alex has a crew (TR-1857)
        store.resolve_crew("crew", pids["alex"], "alex-mbp", now_utc())
        store.set_setting(claude_usage.PLAN_SETTING, json.dumps({"at": now_utc().isoformat(), "plan": {"limits": [
            {"kind": "session", "label": "5-hour", "percent": 96, "resets_at": soon,
             "severity": "high", "active": True}]}, "person_id": pids["alex"]}))
        fh_clear = __import__("tares.factory_home", fromlist=["clear_cache"]).clear_cache
        fh_clear()
        a = (await call("alex", "GET", "/api/factory/settings")).json()["crew"]
        k = (await call("kim", "GET", "/api/factory/settings")).json()["crew"]
        ck("Settings tells the owner the crew is slowed", "96%" in a["pace_text"], a["pace_text"])
        ck("and tells the second person pacing is off", "Pacing is off" in k["pace_text"], k["pace_text"])
        ca = (await call("alex", "GET", "/api/factory/crew")).json()
        ck("the Crew page says so for the owner only",
           bool(ca.get("pacing")) and not (await call("kim", "GET", "/api/factory/crew")).json().get("pacing"),
           str(ca.get("pacing")))

        print("== a save that lands while the home is being built is not lost to the kept copy ==")
        from tares import factory_home as fh
        real = fh.home
        def slow_home(*a, **k):
            out = real(*a, **k)
            fh.clear_cache()          # the owner's save lands while this read is still building
            return out
        fh.home = slow_home
        try:
            fh.clear_cache()
            await call("kim", "GET", "/api/home")
        finally:
            fh.home = real
        ck("the build that was overtaken by a clear is not kept", not fh._cache, str(list(fh._cache)))

        print("== the cell's own credential sets the default ==")
        r = await call("root", "PUT", "/api/crew/settings", {"autonomy": "L3-review"})
        ck("the default saves", r.status_code == 200, r.text[:200])
        root = await seen("root")
        ck("and shows on every screen for it", root["settings"][0] == "L3-review"
           and root["home"]["autonomy"] == "L3-review" and root["crew"]["how_far"]["value"] == "L3-review", str(root))
        print("== an admin signed in as themselves saves the team's ceiling from All crews (TR-1859) ==")
        r = await call("kim", "PUT", "/api/crew/settings/team", {"autonomy": "L4-ship", "builders_max": 6})
        team = (await call("kim", "GET", "/api/factory/crew/autonomy?person=all")).json()
        ck("Kim, an admin, saves the cell's default, not her own", r.status_code == 200
           and team["how_far"]["value"] == "L4-ship" and team["builders_max"] == 6 and team["can_change"] is True
           and json.loads(store.get_setting("crew_settings"))["autonomy"] == "L4-ship"
           and store.get_setting(f"crew_settings:{pids['kim']}") is None, (r.text, team))
        mine = (await call("kim", "GET", "/api/factory/crew/autonomy")).json()
        ck("and her own follow it, with the team's line", mine["how_far"]["value"] == "L4-ship"
           and mine["team_line"] == "The team allows merging on its own after review and green CI. Yours can be "
                                    "stricter, not looser.", mine)
        r = await call("root", "PUT", "/api/crew/settings/team", {"autonomy": "L3-review"})
        ck("the cell's own credential may save it too", r.status_code == 200, r.text[:200])

        # the licensed Home answers in place, so its rows are read by id, not by a link; the Crew page
        # has no questions of its own (TR-1856)
        print("== a question about no project waits on Home, for whom it asks, and not on the Crew page ==")
        asked = {}
        for who, text, to in (("kim", "Kim, where do the notes go?", pids["kim"]),
                              ("root", "Which region for every project?", None)):
            asked[who] = (store.add_desk_item(None, text, "", [], "yes", "why", "", [], False,
                                              "crew-orchestrator", [], now_utc(),
                                              to_person_id=to)["label"], text)
        for who in ("kim", "alex", "root"):
            fh.clear_cache()
            r = await call(who, "GET", "/api/factory/crew")
            home = (await call(who, "GET", "/api/home")).json()["waiting_for_you"]
            homes = [i["id"][len("desk:"):] for i in home if str(i.get("id", "")).startswith("desk:")]
            want = [asked[who][0]] if who in asked else []
            ck(f"{who}: Home asks them what is theirs", homes == want, (homes, want))
            ck(f"{who}: and the Crew page has no question's text",
               "questions_for_you" not in r.json() and not [t for _, t in asked.values() if t in r.text], r.text[:400])

    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
