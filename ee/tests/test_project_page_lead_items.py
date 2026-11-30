# Tares enterprise licence, see ee/LICENSE
"""On a team cell, what a project asks of its lead waits for the lead only, on every screen.

Seen on the factory cell: Kiran leads tares-desktop. Ashish (the cell's owner) is not on it, yet its
page showed him four "Milestone to check" items and "crew answers to confirm" under "Waiting for you", and
the project as "Waiting on you". His home showed none of them. The project page read the
single-person list, which asks nobody who an item is for. Now every screen reads the team home's
rule:

  - for Ashish the lead's items are under `waiting_others`, named for Kiran, with nothing to press;
    his `waiting` is empty and the project is not "Waiting on you" on its page, on Projects, or in
    the Tickets order;
  - for Kiran they are his, and the project is "Waiting on you";
  - the home and the project page list the same items for each person;
  - a project Ashish leads keeps its items for him.

Run: .venv/bin/python ee/tests/test_project_page_lead_items.py
"""
import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-project-page-lead-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-project-page-lead"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    from datetime import timedelta
    from tares import factory_home as fh
    from tares.daemon import make_app
    from tares.envelope import now_utc
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {TOKEN}"}
    mk = lambda h=None: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                          headers=h or root)

    def project(name, lead):
        uid = f"uc_{name.replace('-', '')}"
        store.create_project(uid, name, goal="A project for the test", status="draft")
        store.set_project_kind(uid, "software_factory")
        store.set_project_lead(uid, lead)
        return uid

    async def lead_items(uid):
        """A milestone whose tickets all merged (no item since TR-1835), a question, and a call the
        crew made, put on the desk for the project's lead (TR-1832: the crew's answers reach a
        person only as a desk question)."""
        async with mk() as cx:
            r = await cx.post(f"/api/projects/{uid}/milestones", json={
                "name": "M1 The app shows the crew", "checks": [{"check": "open the app", "expect": "the crew shows"}]})
            ck(f"{uid}: milestone made", r.status_code < 300, r.text)
            await cx.post(f"/api/projects/{uid}/milestones", json={"name": "M2 Tray"})
        ms = {m["name"][:2]: m["id"] for m in store.milestones_by_project([uid])[uid]}
        tid = store.create_ticket(uid, "tares", "Crew list", milestone=ms["M1"])
        store.update_ticket(tid, stage="merged", status="done")
        store.create_ticket(uid, "tares", "Tray icon", milestone=ms["M2"])
        call = store.add_assumption(uid, "Which tray library?", "the built-in one", "no new package", "", [],
                                    "crew-orchestrator", "orchestrator", now_utc() - timedelta(hours=2))
        store.add_desk_item(uid, "Keep the crew's call?", "", [], "keep it", "a default", "", [], False,
                            "crew-orchestrator", [call["label"]], now_utc() - timedelta(hours=2))
        # a milestone to check is no item since TR-1835: the second lead item is a question nobody
        # was named for, which falls to the lead
        store.add_desk_item(uid, "Which tray icon?", "", [], "the round one", "it reads at 16 px", "", [],
                            False, "crew-orchestrator", [], now_utc() - timedelta(hours=1))

    async with app.router.lifespan_context(app):
        # the owner is `local`, claimed, as on a cloud cell; Kiran and Adam are two more people
        store.claim_local("ashish@example.com", "Ashish")
        keys, pid = {}, {}
        async with mk() as cx:
            for who in ("ashish", "kiran", "adam"):
                r = await cx.post("/api/keys", json={"name": f"{who}-laptop", "scopes": ["admin"],
                                                     "person": {"email": f"{who}@example.com", "name": who.capitalize()}})
                assert r.status_code < 300, r.text
                keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
                pid[who] = r.json()["person"]["id"]
        ck("Ashish is the claimed local", pid["ashish"] == "local", pid)

        desktop = project("tares-desktop", pid["kiran"])
        store.add_project_member(desktop, pid["adam"], added_by=pid["kiran"])
        own = project("ashish-own", pid["ashish"])
        await lead_items(desktop)
        await lead_items(own)

        async def get(who, path):
            fh.clear_cache()
            async with mk(keys[who]) as cx:
                r = await cx.get(path)
                assert r.status_code == 200, (path, r.text)
                return r.json()

        page = lambda who, uid: get(who, f"/api/factory/projects/{uid}")
        home_ids = lambda h, uid: sorted(w["id"] for w in h["waiting_for_you"]
                                         if (w.get("project") or {}).get("id") == uid)

        print("== Ashish, not on tares-desktop ==")
        a = await page("ashish", desktop)
        others = {w["label"]: w for w in a["waiting_others"]}
        ck("nothing waits for him there", a["waiting"] == [], [w["label"] for w in a["waiting"]])
        ck("the project is not Waiting on you", a["state"] != "waiting_on_you", a["state"])
        ck("the lead's question waits for Kiran, nothing to press",
           "Question for Kiran" in others and others["Question for Kiran"]["actions"] == []
           and others["Question for Kiran"]["for_person"]["id"] == pid["kiran"], list(others))
        ck("the call waits for Kiran", "1 crew answer to confirm for Kiran" in others, list(others))
        ck("no item is named for anyone but Kiran", all(w["label"].endswith("for Kiran") for w in a["waiting_others"]),
           list(others))
        h = await get("ashish", "/api/home")
        ck("his home agrees with the page", home_ids(h, desktop) == [], home_ids(h, desktop))
        ps = {p["id"]: p for p in (await get("ashish", "/api/factory/projects"))["projects"]}
        ck("Projects does not say Waiting on you", ps[desktop]["state"] != "waiting_on_you", ps[desktop]["state"])

        print("== Ashish, lead of his own project ==")
        o = await page("ashish", own)
        kinds = sorted(w["kind"] for w in o["waiting"])
        ck("its question and its call are his", kinds == ["desk", "desk"], kinds)
        ck("the project is Waiting on you", o["state"] == "waiting_on_you", o["state"])
        ck("nothing there waits for others", o["waiting_others"] == [], o["waiting_others"])
        ck("his home lists the same items", home_ids(h, own) == sorted(w["id"] for w in o["waiting"]),
           (home_ids(h, own), [w["id"] for w in o["waiting"]]))
        ck("Projects says Waiting on you", ps[own]["state"] == "waiting_on_you", ps[own]["state"])
        t = await get("ashish", "/api/factory/tickets")
        order = [p["id"] for p in t["projects"]]
        ck("Tickets lists the project that waits on him before Kiran's",
           own in order and desktop in order and order.index(own) < order.index(desktop), order)

        print("== Kiran, the lead ==")
        k = await page("kiran", desktop)
        kinds = sorted(w["kind"] for w in k["waiting"])
        ck("the question and the call are his", kinds == ["desk", "desk"], kinds)
        ck("tares-desktop is Waiting on you for him", k["state"] == "waiting_on_you", k["state"])
        ck("nothing of his is under others", not any("Kiran" in w["label"] for w in k["waiting_others"]),
           [w["label"] for w in k["waiting_others"]])
        hk = await get("kiran", "/api/home")
        ck("his home lists the same items as the page", home_ids(hk, desktop) == sorted(w["id"] for w in k["waiting"]),
           (home_ids(hk, desktop), [w["id"] for w in k["waiting"]]))
        ck("Ashish's project is not on Kiran's page lists", home_ids(hk, own) == [], home_ids(hk, own))

        print("== Adam, a member who does not lead ==")
        d = await page("adam", desktop)
        ck("nothing waits for Adam", d["waiting"] == [] and d["state"] != "waiting_on_you",
           ([w["label"] for w in d["waiting"]], d["state"]))
        ck("he sees what waits for Kiran", any(w["label"] == "Question for Kiran" for w in d["waiting_others"]),
           [w["label"] for w in d["waiting_others"]])

        print("== a passed pull request waits for Kiran by his how-far, not the viewer's ==")
        from tares import factory as factory_mod
        store.update_project(desktop, status="active")
        pr = store.create_ticket(desktop, "tares", "Tray menu", repo="example-org/desktop")
        store.update_ticket(pr, stage="review", pr={
            "url": "https://github.com/example-org/desktop/pull/9", "number": 9, "repo": "example-org/desktop",
            "head": "dddd444", "ci": "success", "title": "Tray menu"})
        store.add_review(desktop, pr, None, "dddd444", "pass", "ran the tests", None, "crew-reviewer",
                         [], {}, factory_mod.finding_kind, now_utc())
        # the merge queue's tick asks for the merge (TR-1832): the PR item is its question
        from tares import merge_queue as mq
        row = store.merge_queue_add("example-org/desktop", "main", 9, "dddd444", pr, desktop)
        mq._ask(store, row, store.get_ticket(desktop, pr))
        # Adam, not Ashish: the person `local` (Ashish) writes the cell's default, not their own
        async with mk(keys["adam"]) as cx:
            r = await cx.put("/api/crew/settings", json={"autonomy": "L4-ship"})
            ck("Adam saves L4-ship for his own crew", r.status_code == 200, r.text)
        a = await page("adam", desktop)
        ck("the PR waits for Kiran, who merges at L3-review",
           any(w["label"] == "PR to review for Kiran" for w in a["waiting_others"]),
           [w["label"] for w in a["waiting_others"]])
        k = await page("kiran", desktop)
        ck("and it is Kiran's own", any(w["kind"] == "prs_to_review" for w in k["waiting"]),
           [w["kind"] for w in k["waiting"]])

        print("== the milestone's checks say whom they wait for (the Milestones tab's read, TR-1839) ==")
        tab = lambda who: get(who, f"/api/factory/projects/{desktop}/milestones")
        a = await tab("ashish")
        m1 = next(m for m in a["milestones"] if m["name"].startswith("M1"))
        ck("for Ashish the checks are Kiran's, not his to answer",
           m1["yours"] is False and [w["name"] for w in m1["checks_for"]] == ["Kiran"] and m1["can_accept"] is False, m1)
        k = await tab("kiran")
        ck("for Kiran they are his", next(m for m in k["milestones"] if m["name"].startswith("M1"))["yours"] is True)

        print("== Reviews: another person's pull request is under Waiting for others ==")
        rv = await get("ashish", "/api/factory/reviews")
        ck("not in Ashish's Waiting for you", not any(r["ticket"]["title"] == "Tray menu" for r in rv["waiting_for_you"]),
           [r["ticket"]["title"] for r in rv["waiting_for_you"]])
        ck("under waiting_for_others, named for Kiran",
           any(r["ticket"]["title"] == "Tray menu" and [w["name"] for w in r["for_people"]] == ["Kiran"]
               for r in rv["waiting_for_others"]), rv["waiting_for_others"])
        rk = await get("kiran", "/api/factory/reviews")
        ck("Kiran's own", any(r["ticket"]["title"] == "Tray menu" for r in rk["waiting_for_you"]))

        print("== every ticket merged: nothing asks to close it, and Close is the lead's ==")
        done = project("all-merged", pid["kiran"])
        t1 = store.create_ticket(done, "tares", "Only ticket")
        store.update_ticket(t1, stage="merged", status="done")
        a, k = await page("ashish", done), await page("kiran", done)
        ck("no Close the project item for anyone, on the page (TR-1832)",
           "can_close" not in a and not any(w["kind"] == "signoff" for w in a["waiting"] + a["waiting_others"])
           and not any(w["kind"] == "signoff" for w in k["waiting"] + k["waiting_others"]),
           (a["waiting"], a["waiting_others"], k["waiting"]))

        async with mk(keys["adam"]) as cx:
            r = await cx.post(f"/api/projects/{done}/finish", json={"words": "done"})
        ck("Adam, with an admin key but not its lead, may not close it", r.status_code == 403, r.text)

        print("== the root credential is shown only what it may act on ==")
        async with mk() as cx:
            rh = (await cx.get("/api/home")).json()
            r = await cx.post("/api/desk", json={"question": "Ship the tray today?", "recommendation": "yes",
                                                 "why": "w", "project": desktop, "to": "kiran@example.com"})
            ck("a question for Kiran", r.status_code < 300, r.text)
            fh.clear_cache()
            rh = (await cx.get("/api/home")).json()
        ck("root's home does not list Kiran's questions",
           not any("tray today" in (w.get("detail") or "") for w in rh["waiting_for_you"])
           and not any((w.get("project") or {}).get("id") == desktop for w in rh["waiting_for_you"]),
           [w["label"] for w in rh["waiting_for_you"]])

        print("== tares crew desk and status: the crew's person's own desk (mine=1) ==")
        mine_desk = lambda who: get(who, "/api/desk?state=open&mine=1")
        ck("Ashish's crew desk leaves Kiran's question out",
           not any("tray today" in d["question"] for d in (await mine_desk("ashish"))["desk"]))
        ck("Kiran's has it", any("tray today" in d["question"] for d in (await mine_desk("kiran"))["desk"]))

        print("== a desk item of a project kept for later stays on its page ==")
        later = project("kept-later", pid["kiran"])
        store.update_project(later, status="later")
        async with mk() as cx:
            r = await cx.post("/api/desk", json={"question": "Which icon set?", "recommendation": "a", "why": "w",
                                                 "project": later, "to": "kiran@example.com"})
            ck("the desk takes it", r.status_code < 300, r.text)
        k = await page("kiran", later)
        ck("Kiran sees it on the project's page", any("icon set" in w["detail"] for w in k["waiting"]),
           [w["detail"] for w in k["waiting"]])
        a = await page("ashish", later)
        ck("Ashish sees it for Kiran", any("icon set" in w["detail"] and w["label"] == "Question for Kiran"
                                           for w in a["waiting_others"]), [w["label"] for w in a["waiting_others"]])

        print("== the lead leaves: the work falls to the admins, marked no lead ==")
        gone = project("left-behind", pid["adam"])
        await lead_items(gone)
        async with mk() as cx:
            r = await cx.delete(f"/api/people/{pid['adam']}")
            ck("Adam is removed", r.status_code < 300, r.text)
        ck("the project no longer names him as lead", store.get_project(gone).get("lead_person_id") is None)
        merged = next(t for t in store.list_tickets(gone) if t["stage"] == "merged")
        ck("a finished ticket of his keeps his name", merged.get("assignee_person_id") in (None, pid["adam"]))
        a = await page("ashish", gone)
        ck("Ashish, an admin, has its items, each saying it has no lead",
           sorted(w["kind"] for w in a["waiting"]) == ["desk", "desk"]
           and all(w["no_lead"] and w["meta"].startswith("No lead, set one") for w in a["waiting"]), a["waiting"])
        h = await get("ashish", "/api/home")
        ck("and so has his home", sorted(w["kind"] for w in h["waiting_for_you"] if (w.get("project") or {}).get("id") == gone)
           == ["desk", "desk"])
        k = await page("kiran", gone)
        ck("for Kiran they wait for Ashish", k["waiting"] == []
           and sorted(w["label"] for w in k["waiting_others"]) == ["1 crew answer to confirm for Ashish", "Question for Ashish"],
           [w["label"] for w in k["waiting_others"]])

        print("== no admin on the cell: an orphan waits for no one, never for everyone ==")
        store.update_person("local", is_admin=False)
        a, k = await page("ashish", gone), await page("kiran", gone)
        ck("on nobody's list", a["waiting"] == [] and k["waiting"] == [], (a["waiting"], k["waiting"]))
        ck("on the page it is for no one, with No lead, set one",
           all(w["label"].endswith("for no one") and w["meta"].startswith("No lead, set one") for w in a["waiting_others"])
           and len(a["waiting_others"]) == 2, [(w["label"], w["meta"]) for w in a["waiting_others"]])
        async with mk() as cx:
            rh = (await cx.get("/api/home")).json()
        ck("the cell's own credential still sees it", sum(1 for w in rh["waiting_for_you"]
                                                          if (w.get("project") or {}).get("id") == gone) == 2)
        store.update_person("local", is_admin=True)

        print("== a private project with no lead: never to an admin who cannot open it ==")
        secret = project("secret", pid["kiran"])
        store.set_project_scope(secret, "private")
        store.set_project_lead(secret, None)
        store.add_project_member(secret, pid["kiran"], added_by=pid["kiran"])
        await lead_items(secret)
        k = await page("kiran", secret)
        ck("for its member Kiran the question waits for no one, with No lead, set one, not for Ashish",
           any(w["label"] == "Question for no one" and w["meta"].startswith("No lead, set one")
               for w in k["waiting_others"]), [w["label"] for w in k["waiting_others"]])
        h = await get("ashish", "/api/home")
        ck("and nothing of it is on Ashish's home", home_ids(h, secret) == [])

        print("== a key with no person on a team cell: nothing is addressed to it ==")
        async with mk() as cx:
            r = await cx.post("/api/keys", json={"name": "no-person", "scopes": ["admin"]})
            nobody = {"Authorization": f"Bearer {r.json()['secret']}"}
        async with mk(nobody) as cx:
            fh.clear_cache()
            r = await cx.get(f"/api/factory/projects/{desktop}")
        ck("its project page lists nothing as its own", r.status_code == 200 and r.json()["waiting"] == []
           and r.json()["state"] != "waiting_on_you", r.text[:300])

        print("== without a licence the rule holds: each person sees their own ==")
        # the licence comes from the environment here, so a DELETE would not end it: take the ee
        # team away, as a cell without a licence runs
        from tares import team as team_mod
        team_mod._set_ee_for_tests(None)
        ck("no ee team now", not team_mod.enabled())
        a, k = await page("ashish", desktop), await page("kiran", desktop)
        ck("Ashish: nothing of Kiran's as his, and named for Kiran",
           a["waiting"] == [] and a["state"] != "waiting_on_you"
           and any(w["label"] == "Question for Kiran" for w in a["waiting_others"]),
           ([w["label"] for w in a["waiting"]], [w["label"] for w in a["waiting_others"]]))
        ck("Kiran: his", any(w["kind"] == "question" for w in k["waiting"]) and k["state"] == "waiting_on_you")
        h = await get("ashish", "/api/home")
        ck("Ashish's home agrees", home_ids(h, desktop) == [], home_ids(h, desktop))

    print(f"{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
