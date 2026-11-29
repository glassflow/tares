# Tares enterprise licence, see ee/LICENSE
"""GET /api/home on a cell with more than one person, what is addressed to the caller (TR-739).

A daemon with auth on and the factory edition. First a cell of one person (only `local`): the
body is what TR-729 and TR-769 give, with no `summary` and the single-person kinds. Then three
people with a key each (Alex owns acme/web, Kim owns acme/api and leads the project, Lee owns
nothing). `waiting_for_you` is then the caller's own: a question a spec asked of Alex, a sign-off
Alex owes before the project goes to a crew, a grant Kim gave over Alex's repo, a desk item
addressed to Alex (a question, and a permission with an Allow action), a milestone Kim leads and a
pull request in Kim's project. Each carries who it comes from, ends when it is done, and is not in
Kim's or Lee's list. Every item is of a known kind, an action is a link or a thing to do, and
every string passes the words check and holds no em dash.

Run: .venv/bin/python ee/tests/test_factory_team_home.py
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-team-home-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-team-home"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares import factory as factory_mod
from tares import factory_home as fh
from tares import words
from tares.store import now_utc
from tares_ee import team_home as th

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def strings(v):
    """Every string in a body, with the path it sits at."""
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from strings(x)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {TOKEN}"}
    keys, pid = {}, {}
    SEEN = {}   # every item any home showed during the run, by id
    BODIES = []   # every whole home body the run read

    def ago(**kw):
        return now_utc() - timedelta(**kw)

    async def call(who, method, path, body=None, **params):
        hdr = root if who == "root" else keys[who]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr) as cx:
            return await cx.request(method, path, json=body, params=params or None)

    async def home(who):
        fh._cache.clear()
        r = await call(who, "GET", "/api/home")
        assert r.status_code == 200, r.text
        for i in r.json()["waiting_for_you"]:
            SEEN[i["id"]] = i
        SEEN["summary:" + who] = {"summary": r.json().get("summary") or ""}
        BODIES.append(r.json())
        return r.json()

    async def home_of(who, view=None):
        """The home with the projects view asked for (mine is the default)."""
        fh._cache.clear()
        r = await call(who, "GET", "/api/home", **({"projects": view} if view else {}))
        assert r.status_code == 200, r.text
        BODIES.append(r.json())
        return r.json()

    async def projects_of(who):
        """GET /api/factory/projects, the Projects page's one read (TR-1277)."""
        r = await call(who, "GET", "/api/factory/projects")
        assert r.status_code == 200, r.text
        BODIES.append(r.json())
        return r.json()

    def by_kind(h):
        out = {}
        for i in h["waiting_for_you"]:
            out.setdefault(i["kind"], []).append(i)
        return out

    async def make_project(who, name):
        r = await call(who, "POST", "/api/projects", {"template": "custom", "name": name,
                                                      "objects": [], "kind": "software_factory"})
        assert r.status_code in (200, 201), r.text
        return r.json()["id"]

    async def ticket(who, uid, title, repo=None, **fields):
        r = await call(who, "POST", f"/api/projects/{uid}/tickets", {"title": title, "repo": repo})
        assert r.status_code == 201, r.text
        tid = r.json()["id"]
        if fields:
            store.update_ticket(tid, **fields)
        return tid

    async with app.router.lifespan_context(app):
        print("== a cell of one person: the body is the single-person one ==")
        ck("only local is on the cell", store.only_local_person())
        solo = await make_project("root", "solo")
        await ticket("root", solo, "Solo work", "solo/app")
        store.add_desk_item(solo, "solo was refused a command. Allow it?", "", [],
                            "solo may read a status", "it needs it", "", [], False,
                            "crew-orchestrator", [], ago(hours=2), station="solo-build-m1",
                            command="gh api repos/acme/web/statuses/abc")
        store.add_desk_item(solo, "Which colour for the links?", "", ["blue"], "blue", "it reads best",
                            "", [], False, "crew-orchestrator", [], ago(hours=1))
        one = await home("root")
        ck("no summary key", "summary" not in one, sorted(one))
        ck("a cell of one reads Your Claude plan, even with no reading", one["plan"]["title"] == "Your Claude plan", one["plan"])
        ck("the single-person kinds, not the team ones", {i["kind"] for i in one["waiting_for_you"]}
           == {"permission", "question"}, [i["kind"] for i in one["waiting_for_you"]])
        real = th.team_home
        th.team_home = lambda c, request, now, stations=None: {}
        try:
            plain = await home("root")
        finally:
            th.team_home = real
        drop = ("now", "start")
        ck("the body equals what the home gives with no team part", (
            {k: v for k, v in one.items() if k not in drop}
            == {k: v for k, v in plain.items() if k not in drop}))
        ck("team_home itself answers {} for a cell of one", th.team_home(
            type("C", (), {"store": store})(), None, now_utc()) == {})
        ck("a key with no person is the cell's own key: same body", (await home("root"))["waiting_total"]
           == one["waiting_total"])

        solo_list = await projects_of("root")
        ck("Projects on a cell of one: no team key, and no row has a lead, scope or mine",
           "team" not in solo_list and solo_list["projects"]
           and not any(k in p for p in solo_list["projects"] for k in ("lead", "members", "scope", "mine")),
           sorted(solo_list))

        print("== a cell of three people ==")
        for who in ("alex", "kim", "lee"):
            r = await call("root", "POST", "/api/keys", {"name": f"{who}-laptop", "scopes": ["admin"],
                                                         "person": {"email": f"{who}-th@example.com",
                                                                    "name": who.capitalize()}})
            keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
            pid[who] = r.json()["person"]["id"]
        ck("three people, each with a key", len(set(pid.values())) == 3 and not store.only_local_person())
        for area, who in (("acme/api", "kim"), ("acme/web", "alex")):
            r = await call("kim", "PUT", f"/api/areas/{area}", {"person_id": pid[who]})
            ck(f"{area} is {who.capitalize()}'s", r.status_code < 300, r.text)
        for who in ("alex", "kim", "lee"):
            h = await home(who)
            ck(f"{who.capitalize()} starts with nothing waiting", h["waiting_for_you"] == []
               and h["waiting_total"] == 0 and h["summary"] == "Nothing waits for you.", h)

        shop = await make_project("kim", "Shop")
        ck("Kim leads Shop", store.get_project(shop)["lead_person_id"] == pid["kim"])
        await ticket("kim", shop, "Web page", "acme/web")
        await ticket("kim", shop, "Api route", "acme/api", stage="merged", status="done")

        print("== a question a spec asked ==")
        r = await call("kim", "POST", f"/api/projects/{shop}/questions",
                       {"repo": "acme/web", "text": "Which page does the checkout live on?"})
        ck("Kim asks the owner of acme/web", r.status_code == 201, r.text)
        qid = r.json()["id"]
        k = by_kind(await home("alex"))
        q = (k.get("question") or [{}])[0]
        ck("it is in Alex's list as a question", len(k.get("question", [])) == 1
           and q["title"] == f"Shop, {qid}" and q["detail"] == "Which page does the checkout live on?"
           and q["repo"] == "acme/web" and q["project"] == {"id": shop, "name": "Shop"}, k)
        ck("it comes from Kim", q["from"] == {"id": pid["kim"], "name": "Kim"}, q.get("from"))
        ck("its ask is the question (TR-1447)", q["ask"] == "Which page does the checkout live on?", q.get("ask"))
        ck("with one Answer action that does answer", q["actions"] == [
            {"label": "Answer", "primary": True, "do": "answer", "project": shop, "question": qid}],
           q.get("actions"))
        ck("not in Kim's or Lee's", "question" not in by_kind(await home("kim"))
           and "question" not in by_kind(await home("lee")))
        row = lambda h: next(p for p in h["projects"] if p["id"] == shop)
        ck("Shop's row reads 'waiting on you' for Alex and not for Kim", row(await home("alex"))["state"]
           == "waiting_on_you" and row(await home("kim"))["state"] != "waiting_on_you",
           (row(await home("alex"))["state"], row(await home("kim"))["state"]))
        # the project page cleans the waiting items it gets in place; they must not be the request's
        # own cached items (TR-1472), which its home and tickets parts read after it
        seen = []
        real_items = th.HomeRead.items

        def watching_items(self, only=None):
            got = real_items(self, only)
            if not seen:
                seen.append((got, [(i, i.get("actions")) for i in got]))
            return got
        th.HomeRead.items = watching_items
        try:
            page = await call("alex", "GET", f"/api/factory/projects/{shop}")
        finally:
            th.HomeRead.items = real_items
        cached, before = seen[0] if seen else ([], [])
        ck("the project page lists what waits for Alex", page.status_code == 200
           and any(w["id"] == f"question:{qid}" or qid in str(w["id"]) for w in page.json().get("waiting", [])),
           page.text[:300])
        ck("it read the request's cached items, and left every one as it was",
           bool(before) and all(i.get("actions") is a for i, a in before), len(before))
        r = await call("alex", "POST", f"/api/projects/{shop}/questions/{qid}/answer", {"answer": "The cart"})
        ck("Alex answers it", r.status_code == 200, r.text)
        ck("it is gone", "question" not in by_kind(await home("alex")))

        print("== nobody owes a sign-off before the project goes to a crew ==")
        ck("Alex owns acme/web, which Shop has a ticket in: nothing asks him to sign off",
           not any(i["id"].startswith(f"signoff:{shop}:") for i in (await home("alex"))["waiting_for_you"]))

        print("== a grant that waits for the owner ==")
        r = await call("kim", "POST", "/api/grants", {"kind": "project", "project": shop,
                                                      "words": "merge to acme/web",
                                                      "areas": ["acme/web"]})
        ck("Kim gives a grant over Alex's repo, waiting", r.status_code == 201
           and r.json()["grant"]["state"] == "waiting", r.text)
        gid = r.json()["grant"]["id"]
        k = by_kind(await home("alex"))
        g = (k.get("grant") or [{}])[0]
        ck("it is in Alex's list as a grant", len(k.get("grant", [])) == 1
           and g["title"] == "merge to acme/web" and g["repo"] == "acme/web"
           and g["project"] == {"id": shop, "name": "Shop"}, k)
        ck("its ask is to agree to it (TR-1447)", g["ask"] == "Agree to the grant: merge to acme/web", g.get("ask"))
        ck("from Kim, with the reason it waits", g["from"] == {"id": pid["kim"], "name": "Kim"}
           and g["detail"] == "Kim gave this for acme/web, which you own. It takes effect when you "
                              "agree.", g.get("detail"))
        ck("Agree and Decline are things to do", g["actions"] == [
            {"label": "Agree", "primary": True, "do": "agree", "grant": gid},
            {"label": "Decline", "primary": False, "do": "decline", "grant": gid}], g["actions"])
        ck("not in Kim's or Lee's", "grant" not in by_kind(await home("kim"))
           and "grant" not in by_kind(await home("lee")))
        r = await call("alex", "POST", f"/api/grants/{gid}/consent")
        ck("Alex agrees", r.status_code < 300, r.text)
        ck("it is gone", "grant" not in by_kind(await home("alex")))

        print("== the desk: items addressed to the person ==")
        perm = store.add_desk_item(
            shop, "shop-build-m1 was refused a command. Allow it?", "", [],
            "shop-build-m1 may read the status of a commit", "it needs it to wait for CI", "", [],
            False, "crew-orchestrator", [], ago(hours=3), station="shop-build-m1",
            command="gh api repos/acme/web/statuses/abc", to_person_id=pid["alex"])
        ask = store.add_desk_item(
            shop, "Which colour for the links?", "", ["blue", "green"], "blue", "it reads best", "",
            [], False, "crew-orchestrator", [], ago(hours=1), to_person_id=pid["alex"])
        store.add_desk_item(
            shop, "Rename the repo?", "", [], "no", "it is fine", "", [], False,
            "crew-orchestrator", [], ago(hours=1), to_person_id=pid["lee"])
        batch = store.add_desk_item(
            shop, "A batch of calls to keep?", "", [], "keep them", "defaults", "", [], False,
            "crew-orchestrator", ["A1"], ago(hours=5), to_person_id=pid["alex"])
        k = by_kind(await home("alex"))
        ck("Alex has three desk items and no single-person permission or question kinds",
           len(k.get("desk", [])) == 3 and "permission" not in k and "question" not in k,
           [i["kind"] for i in (await home("alex"))["waiting_for_you"]])
        # what holds the crew up comes first (TR-1021): the refused command blocks a station
        ck("what holds the crew up comes first, then the oldest", [i["id"] for i in k["desk"]] == [
            f"desk:{perm['label']}", f"desk:{batch['label']}", f"desk:{ask['label']}"],
           [i["id"] for i in k["desk"]])
        dp = next(i for i in k["desk"] if i["id"] == f"desk:{perm['label']}")
        dq = next(i for i in k["desk"] if i["id"] == f"desk:{ask['label']}")
        ck("the permission offers Allow, and says which crew station wants what",
           dp["detail"] == "The builder wants to use: `gh api repos/acme/web/statuses/abc`"
           and [a.get("do") for a in dp["actions"]] == ["answer", "allow"]
           and dp["actions"][1] == {"label": "Allow", "primary": True, "do": "allow",
                                    "desk": perm["label"], "station": "shop-build-m1", "may_limit": True}, dp)
        ck("the permission's Answer carries its desk label and no options",
           dp["actions"][0] == {"label": "Answer", "primary": False, "do": "answer",
                                "desk": perm["label"], "options": []}, dp["actions"][0])
        ck("the question has one primary Answer", dq["detail"] == "Which colour for the links?"
           and dq["actions"] == [{"label": "Answer", "primary": True, "do": "answer",
                                  "desk": ask["label"], "options": ["blue", "green"]}], dq)
        db = next(i for i in k["desk"] if i["id"] == f"desk:{batch['label']}")
        ck("each desk item's ask starts with its verb (TR-1447)",
           (dp["ask"], db["ask"], dq["ask"]) == ("Allow `gh api repos/acme/web/statuses/abc`",
                                                 "Keep the crew's calls on Shop", "Which colour for the links?"),
           (dp["ask"], db["ask"], dq["ask"]))
        ck("what each holds up (TR-1448): the spec, the station's work, nothing for a grant or a batch",
           (q["holds_up"], g["holds_up"], dp["holds_up"], db["holds_up"], dq["holds_up"])
           == ("the spec of Shop", None, "the builder's work", None, None),
           (q["holds_up"], g["holds_up"], dp["holds_up"], db["holds_up"], dq["holds_up"]))
        ck("they come from Alex's own crew", dp["from"] == {"crew": True, "name": "Your crew"}
           and dq["from"]["name"] in ("Your crew", "Alex", "Kim", "Lee"), (dp["from"], dq["from"]))
        ck("Lee has only the item for Lee, Kim has none", len(by_kind(await home("lee")).get("desk", [])) == 1
           and "desk" not in by_kind(await home("kim")))
        r = await call("alex", "POST", f"/api/desk/{perm['label']}/allow", {
            "words": "shop-build-m1 may read the status of a commit", "scope": "project"})
        ck("Alex allows the permission", r.status_code == 200, r.text)
        ck("the permission is gone and the others stay", len(by_kind(await home("alex")).get("desk", [])) == 2)
        for d in store.list_desk("open"):
            store.close_desk_item(d["id"], "answered", None, now_utc())
        ck("answered, the desk items are gone", "desk" not in by_kind(await home("alex")))

        store.set_handover(shop, [{"path": "/w/shop", "name": "acme/api"}], None, None, now_utc())
        print("== a milestone ready to check is the orchestrator's to bring, not an item (TR-1835) ==")
        r = await call("kim", "POST", f"/api/projects/{shop}/milestones", {
            "name": "M1: pages", "checks": [{"check": "open the page", "expect": "it loads", "for": "person"}]})
        ck("Kim adds a milestone", r.status_code < 300, r.text)
        mid = store.milestones_by_project([shop])[shop][0]["id"]
        t1 = await ticket("kim", shop, "Milestone ticket", "acme/api", milestone=mid, stage="merged",
                          status="done")
        lists = [by_kind(await home(who)) for who in ("alex", "kim", "lee")]
        ck("nobody's Home lists it", all("milestone_to_check" not in k for k in lists))
        ms = next(m for m in (await call("kim", "GET", f"/api/projects/{shop}/milestones")).json()["milestones"]
                  if m["id"] == mid)
        ck("its Milestones tab says it needs the person", ms["needs_person"] and not ms["accepted"], ms)

        print("== a pull request that passed review ==")
        pr_t = await ticket("kim", shop, "Add the footer", "acme/api", stage="review",
                            pr={"url": "https://github.com/acme/api/pull/7", "repo": "acme/api",
                                "head": "aaaaaaa1111"})
        store.add_review(shop, pr_t, None, "aaaaaaa1111", "pass", "ran the tests", None,
                         "crew-reviewer", [], {}, factory_mod.finding_kind, now_utc())
        lists = [by_kind(await home(who)) for who in ("alex", "kim", "lee")]
        ck("nobody's list has it until the merge queue asks for the merge (TR-1832)",
           all("prs_to_review" not in k for k in lists))

        print("== the merge asked of someone else, then of the PR's own person (TR-1450) ==")
        from tares import merge_queue as mq
        store.update_ticket(pr_t, pr={"url": "https://github.com/acme/api/pull/7", "repo": "acme/api",
                                      "number": 7, "head": "aaaaaaa1111"})
        store.set_handover(shop, [{"path": "/w/shop", "name": "acme/api"}], None, None, now_utc(),
                           person_id=pid["alex"])
        row = store.merge_queue_add("acme/api", "main", 7, "aaaaaaa1111", pr_t, shop)
        mq._ask(store, row, store.get_ticket(shop, pr_t))
        ck("the queue asks Alex: not in Kim's list", "prs_to_review" not in by_kind(await home("kim")))
        asked = store.get_desk_item(store.merge_queue_get(row["id"])["desk_item"])
        wa = (await home("alex"))["waiting_for_you"]
        pa = next((i for i in wa if i["kind"] == "prs_to_review"), {})
        ck("Alex has it, the PR and the queue's question as one item that merges in one tap",
           pa.get("project") == {"id": shop, "name": "Shop"}
           and (pa.get("actions") or [{}])[0].get("do") == "approve_merge"
           and f"desk:{asked['label']}" not in [i["id"] for i in wa], (pa, [i["id"] for i in wa]))
        ck("not in Lee's, who is not in Shop", "prs_to_review" not in by_kind(await home("lee")))
        mq._withdraw(store, row, "asked again")
        store.merge_queue_update(row["id"], state="queued", desk_item=None)
        store.set_handover(shop, [{"path": "/w/shop", "name": "acme/api"}], None, None, now_utc(),
                           person_id=pid["kim"])
        mq._ask(store, store.merge_queue_get(row["id"]), store.get_ticket(shop, pr_t))
        w = (await home("kim"))["waiting_for_you"]
        pr = next((i for i in w if i["kind"] == "prs_to_review"), {})
        ck("asked of Kim, Kim's PR item merges in one tap", (pr.get("actions") or [{}])[0] == {
            "label": "Merge", "primary": True, "do": "approve_merge", "queue": row["id"]}, pr.get("actions"))
        asked = store.get_desk_item(store.merge_queue_get(row["id"])["desk_item"])
        ck("and the queue's question to Kim shows once, as the PR",
           f"desk:{asked['label']}" not in [i["id"] for i in w], [i["id"] for i in w])
        r = await call("kim", "POST", f"/api/factory/merge-queue/{row['id']}/approve")
        ck("Kim approves", r.status_code == 200, r.text)
        ck("approved, it leaves Kim's list", "prs_to_review" not in by_kind(await home("kim")))

        print("== the whole answer ==")
        for who in ("alex", "kim", "lee"):
            h = await home(who)
            w = h["waiting_for_you"]
            ck(f"{who.capitalize()}: the total is the list, the summary counts it",
               h["waiting_total"] == len(w) and h["summary"] == th.summary(w), h["summary"])
        h = await home("kim")
        w = h["waiting_for_you"]
        key = lambda i: (not i["blocking"], i["older"], i["kind"] == "signoff", i["since"])
        ck("Kim's list: what holds the crew up first, then the rest, oldest first in each (TR-1021)",
           [key(i) for i in w] == sorted(key(i) for i in w), [(i["kind"], i["blocking"], i["since"]) for i in w])
        ck("the summary has a sentence for none, one and many", [th.summary([{}] * n) for n in (0, 1, 4)]
           == ["Nothing waits for you.", "1 thing waits for you.", "4 things wait for you."])
        h = await home("root")
        # the cell's own credential works as the unclaimed `local`: its list is what it may act on,
        # what is addressed to `local` and what nobody a person knows has; never a person's items
        # (factory_owners.mine), so nothing it is shown refuses it when pressed
        theirs = set()
        for who in ("alex", "kim", "lee"):
            theirs |= {i["id"] for i in (await home(who))["waiting_for_you"]}
        rid = {i["id"] for i in h["waiting_for_you"]}
        ck("the cell's own key is shown none of a person's items",
           not (theirs & rid) and h["summary"] == th.summary(h["waiting_for_you"]), (theirs & rid))
        ck("... and every desk item it is shown, it may answer",
           all(i.get("for_people") in ([], ["local"]) for i in h["waiting_for_you"] if i["kind"] == "desk"),
           [(i["id"], i.get("for_people")) for i in h["waiting_for_you"]])
        print("== two keys of one name, two people ==")
        for who in ("alex", "lee"):
            r = await call("root", "POST", "/api/keys", {"name": "shared-name", "scopes": ["admin"],
                                                         "person": {"email": f"{who}-th@example.com"}})
            keys[who + "2"] = {"Authorization": f"Bearer {r.json()['secret']}"}
        store.add_desk_item(shop, "Cache check for Alex?", "", [], "yes", "why", "", [], False,
                            "crew-orchestrator", [], ago(minutes=5), to_person_id=pid["alex"])
        fh._cache.clear()
        titles = {}
        for who in ("alex2", "lee2"):    # no cache clear between them: the home is kept for a few seconds
            r = await call(who, "GET", "/api/home")
            titles[who] = [i["detail"] for i in r.json()["waiting_for_you"]]
        ck("each gets their own home", titles["alex2"] == ["Cache check for Alex?"] and titles["lee2"] == [],
           titles)


        print("== part two: who the person waits on ==")
        atlas = await make_project("kim", "Atlas")
        t_web = await ticket("kim", atlas, "Web part", "acme/web")
        await ticket("kim", atlas, "Api part", "acme/api")
        await ticket("kim", atlas, "Lib part", "other/lib")
        r = await call("kim", "POST", f"/api/projects/{atlas}/questions",
                       {"repo": "acme/web", "text": "Is the cart in scope?"})
        ck("Kim asks Alex a question in Atlas", r.status_code == 201, r.text)
        aq = r.json()["id"]
        h = await home("kim")
        on = {e["project"]["id"]: e for e in h["you_are_waiting_on"]}
        e = on.get(atlas) or {}
        ck("Kim waits on one project: Atlas (Shop went to a crew, no other project depends on anyone)",
           list(on) == [atlas] and e["title"] == "Atlas" and e["project"] == {"id": atlas, "name": "Atlas"},
           list(on))
        ck("the open question names who it is for and how long it has waited",
           [(q["id"], q["to"], q["waited"]) for q in e["open_questions"]]
           == [(aq, {"id": pid["alex"], "name": "Alex"}, "just now")]
           and e["open_questions"][0]["asked_at"], e["open_questions"])
        ck("the detail says in words what is open", e["detail"] == "1 question open for Alex.", e["detail"])
        ck("no repo chips, no Hand over anyway and no Set an owner: nothing to do but wait",
           "repos" not in e and e["actions"] == [], e)
        ck("Atlas is not also Ready to start for Kim while the question is open",
           f"ready_to_start:{atlas}" not in {i["id"] for i in h["waiting_for_you"]})
        ck("the summary adds who Kim waits on, one question",
           h["summary"] == th.summary(h["waiting_for_you"], [("Alex", 1)])
           and h["summary"].endswith("You are waiting on Alex for 1."), h["summary"])
        ck("Alex and Lee lead nothing: an empty list, and no second sentence",
           (await home("alex"))["you_are_waiting_on"] == [] and (await home("lee"))["you_are_waiting_on"] == []
           and "waiting on" not in (await home("alex"))["summary"])
        ck("the cell's one-person home never has the key", "you_are_waiting_on" not in one)
        ck("Atlas has not started, but a question waits for Alex in it: in his mine view, "
           "not in Lee's", atlas in [p["id"] for p in (await home_of("alex"))["projects"]]
           and atlas not in [p["id"] for p in (await home_of("lee"))["projects"]])

        r = await call("alex", "POST", f"/api/projects/{atlas}/questions/{aq}/answer", {"answer": "Yes"})
        ck("Alex answers", r.status_code == 200, r.text)
        r = await call("kim", "PUT", "/api/areas/other/lib", {"person_id": pid["kim"]})
        ck("Kim takes other/lib", r.status_code < 300, r.text)
        h = await home("kim")
        ck("nothing open: Atlas is no longer waited on, though Alex owns acme/web and nobody owns other/lib",
           atlas not in {x["project"]["id"] for x in h["you_are_waiting_on"]}
           and h["summary"] == th.summary(h["waiting_for_you"]), h["summary"])
        solo2 = await make_project("kim", "Kim only")
        await ticket("kim", solo2, "Own repo work", "acme/api")
        ck("a project whose repos are all Kim's, with nothing asked, is left out",
           solo2 not in {x["project"]["id"] for x in (await home("kim"))["you_are_waiting_on"]})
        nolead = await make_project("root", "Nobody leads")
        await ticket("root", nolead, "Web part", "acme/web")
        r = await call("root", "POST", f"/api/projects/{nolead}/questions", {"repo": "acme/web", "text": "Which page?"})
        ck("the cell's own key asks Alex a question there", r.status_code == 201, r.text)
        ck("a project the cell's own key made has no lead", store.get_project(nolead).get("lead_person_id") is None)
        e = {x["project"]["id"]: x for x in (await home("root"))["you_are_waiting_on"]}.get(nolead) or {}
        ck("it waits on Alex; the cell's own key, which waits on every project, lists it marked no_lead, with Set a lead to its People card",
           e.get("no_lead") is True and e.get("actions") == [{"label": "Set a lead", "primary": False,
                                                               "href": f"/projects/{nolead}#people"}], e)
        ck("nobody else sees the project with no lead in their list",
           nolead not in {x["project"]["id"] for x in (await home("kim"))["you_are_waiting_on"]})
        for q in store.list_spec_questions(nolead, state="open"):
            await call("alex", "POST", f"/api/projects/{nolead}/questions/{q['id']}/answer", {"answer": "ok"})
        store.update_project(nolead, status="done")
        await call("kim", "POST", f"/api/projects/{atlas}/questions",
                   {"repo": "acme/web", "text": "Second one?"})
        await call("kim", "POST", f"/api/projects/{solo2}/questions",
                   {"repo": "acme/web", "text": "A ticket for you?"})
        await ticket("kim", solo2, "Web work", "acme/web")
        h = await home("kim")
        ck("a second question in two projects: both listed, the sentence counts both for Alex",
           {x["project"]["id"] for x in h["you_are_waiting_on"]} == {atlas, solo2}
           and h["summary"].endswith("You are waiting on Alex for 2."), (h["summary"]))
        ck("projects Kim leads are not marked no_lead", all(x["no_lead"] is False for x in h["you_are_waiting_on"]))
        ck("the counts sentence for several people names each, most first",
           th.summary([], [("Alex", 2), ("Lee", 1)])
           == "Nothing waits for you. You are waiting on Alex for 2 and Lee for 1.")
        for uid in (atlas, solo2):
            for q in store.list_spec_questions(uid, state="open"):
                r = await call("alex", "POST", f"/api/projects/{uid}/questions/{q['id']}/answer", {"answer": "ok"})
                assert r.status_code == 200, r.text
        ck("Alex answers them all", not store.list_spec_questions(atlas, state="open")
           and not store.list_spec_questions(solo2, state="open"))

        print("== part two: the project list, lead, members, scope, mine and team ==")
        store.update_ticket(t_web, assignee_person_id=pid["alex"])
        r = await call("kim", "POST", f"/api/projects/{atlas}/members", {"person_id": pid["lee"]})
        ck("Kim puts Lee on Atlas", r.status_code < 300, r.text)
        h = await home_of("kim")
        a = next(p for p in h["projects"] if p["id"] == atlas)
        ck("Atlas for Kim: lead, members besides the lead, scope, her tickets in words",
           a["lead"] == {"id": pid["kim"], "name": "Kim"} and a["members"] == [{"id": pid["lee"], "name": "Lee"}]
           and a["scope"] == "team" and a["yours"] == 2 and a["yours_text"] == "2 tickets yours, 1 Alex's"
           and a["mine"] is True, a)
        ck("the rows keep the single-person fields too", a["name"] == "Atlas" and a["state"]
           and "tickets" in a and "repos" in a and a["can_close"] in (True, False), sorted(a))
        h = await home_of("alex", "mine")
        a = next((p for p in h["projects"] if p["id"] == atlas), {})
        ck("Atlas for Alex (one ticket assigned to him): mine, '1 ticket yours, 2 Kim's'",
           a.get("mine") is True and a["yours"] == 1 and a["yours_text"] == "1 ticket yours, 2 Kim's", a)
        h = await home_of("lee")
        ck("Lee is on Atlas but holds no ticket: not in his mine view, in his team view and counts",
           atlas not in [p["id"] for p in h["projects"]]
           and atlas in [p["id"] for p in (await home_of("lee", "team"))["projects"]]
           and h["counts"]["mine"] == 0 and h["counts"]["team"] >= 2, h["counts"])
        hk, ht = await home_of("kim"), await home_of("kim", "team")
        am, at = await home_of("alex", "mine"), await home_of("alex", "team")
        ck("an unknown view reads as mine (Alex's two views differ)",
           [p["id"] for p in am["projects"]] != [p["id"] for p in at["projects"]]
           and [p["id"] for p in (await home_of("alex", "everything"))["projects"]]
           == [p["id"] for p in am["projects"]], (len(am["projects"]), len(at["projects"])))
        ck("Kim's counts are the same in both views and mine is a part of team",
           hk["counts"] == ht["counts"] and hk["counts"]["mine"] <= hk["counts"]["team"]
           and len(hk["projects"]) == hk["counts"]["mine"] and len(ht["projects"]) == hk["counts"]["team"],
           (hk["counts"], len(hk["projects"]), len(ht["projects"])))
        ck("every row of Kim's mine view is in her team view", {p["id"] for p in hk["projects"]} <= {p["id"] for p in ht["projects"]})
        fh._cache.clear()
        r1 = (await call("kim", "GET", "/api/home")).json()
        r2 = (await call("kim", "GET", "/api/home", projects="team")).json()
        r3 = (await call("kim", "GET", "/api/home")).json()
        ck("the home cache is kept per view: team, then mine again, is mine",
           len(r1["projects"]) == r1["counts"]["mine"] and len(r2["projects"]) == r2["counts"]["team"]
           and len(r3["projects"]) == r1["counts"]["mine"])
        req = SimpleNamespace(state=SimpleNamespace(credential={"name": "k", "person": {"id": "p"}}),
                              query_params={})
        req_team = SimpleNamespace(state=req.state, query_params={"projects": "team"})
        fh._cache.clear()
        fh._cache[fh._cache_key(store, req)] = (0, {})
        fh._cache[fh._cache_key(store, req_team)] = (0, {})
        fh._cache[fh._cache_key(store, SimpleNamespace(
            state=SimpleNamespace(credential={"name": "x", "person": {"id": "q"}}), query_params={}))] = (0, {})
        fh.drop_cache(store, req)
        ck("dropping a credential's kept home drops its mine and team views, not another person's",
           len(fh._cache) == 1 and next(iter(fh._cache))[1] == "x", list(fh._cache))
        fh._cache.clear()
        empty = await make_project("kim", "Fresh idea")
        ck("a project Kim leads with no ticket and nothing asked is still hers",
           empty in [p["id"] for p in (await home_of("kim"))["projects"]])
        store.add_project_member(atlas, pid["kim"])   # the lead on the member list too
        dropped = await ticket("kim", atlas, "Dropped work", "acme/api", status="canceled")
        a = next(p for p in (await home_of("kim"))["projects"] if p["id"] == atlas)
        ck("the lead is not listed among the members, and a canceled ticket is not counted",
           a["members"] == [{"id": pid["lee"], "name": "Lee"}] and a["yours"] == 2
           and a["yours_text"] == "2 tickets yours, 1 Alex's", a)

        print("== part two: a private project the person is not on ==")
        r = await call("lee", "POST", "/api/projects", {"template": "custom", "name": "Vault",
                                                        "objects": [], "kind": "software_factory",
                                                        "goal": "Hide the launch codes"})
        assert r.status_code in (200, 201), r.text
        vault = r.json()["id"]
        r = await call("lee", "PATCH", f"/api/projects/{vault}", {"scope": "private"})
        ck("Lee makes Vault private", r.status_code < 300 and store.get_project(vault)["scope"] == "private", r.text)
        await ticket("lee", vault, "Rotate the secret keys", "acme/web")
        r = await call("lee", "POST", f"/api/projects/{vault}/questions", {"repo": "acme/web",
                                                                         "text": "Who holds the codes?"})
        ck("Lee cannot ask Alex, who is not on his private project", r.status_code >= 400, r.text)
        for who in ("alex", "kim"):
            for view in ("mine", "team"):
                h = await home_of(who, view)
                dump = json.dumps(h)
                ck(f"{who.capitalize()} / {view}: nothing of Vault is anywhere in the body",
                   not any(w in dump for w in ("Vault", "launch codes", "secret keys", "vault keys", vault)),
                   [w for w in ("Vault", "launch codes", "secret keys", "vault keys", vault) if w in dump])
        h = await home_of("alex", "team")
        ck("the team view ends with one stub: hidden, and its lead's name only",
           h["projects"][-1] == {"hidden": True, "lead": {"name": "Lee"}}
           and sum(1 for p in h["projects"] if p.get("hidden")) == 1, h["projects"][-1])
        ck("hidden_summary says how many and whose", h["hidden_summary"]
           == "1 private project you are not on, led by Lee", h.get("hidden_summary"))
        ck("counts.team leaves the hidden one out", h["counts"]["team"] == len(h["projects"]) - 1, h["counts"])
        h = await home_of("alex", "mine")
        ck("the mine view has no stub, only the summary", not any(p.get("hidden") for p in h["projects"])
           and h["hidden_summary"] == "1 private project you are not on, led by Lee")
        h = await home_of("lee", "team")
        ck("Lee leads it: his own row, no stub, no summary", next(p for p in h["projects"] if p["id"] == vault)
           ["scope"] == "private" and not any(p.get("hidden") for p in h["projects"])
           and "hidden_summary" not in h)
        print("== part two: the Projects page carries the same team keys (TR-1277) ==")
        for who in ("alex", "kim"):
            dump = json.dumps(await projects_of(who))
            ck(f"{who.capitalize()} / Projects: nothing of Vault is anywhere in the body",
               not any(w in dump for w in ("Vault", "launch codes", "secret keys", vault)),
               [w for w in ("Vault", "launch codes", "secret keys", vault) if w in dump])
        pl, ht = await projects_of("alex"), await home_of("alex", "team")
        open_rows = [p for p in pl["projects"] if p["state"] not in ("done", "later")]
        ck("Alex / Projects: one stub, its lead's name only, apart from the rows",
           pl["team"]["hidden"] == [{"hidden": True, "lead": {"name": "Lee"}}]
           and not any(p.get("hidden") for p in pl["projects"]), pl["team"])
        ck("... the same line about it as Home's",
           pl["team"]["hidden_summary"] == "1 private project you are not on, led by Lee", pl["team"])
        ck("... counts.team is every row, counts.mine the rows marked mine",
           pl["team"]["counts"] == {"team": len(pl["projects"]),
                                    "mine": sum(1 for p in pl["projects"] if p["mine"])}, pl["team"]["counts"])
        home_rows = {p["id"]: p for p in ht["projects"] if not p.get("hidden")}
        same = lambda p, q: all(p[k] == q[k] for k in ("lead", "members", "scope", "yours", "yours_text", "mine"))
        ck("... an open project reads the same lead, members, scope, yours and mine as on Home",
           {p["id"] for p in open_rows} == set(home_rows)
           and all(same(p, home_rows[p["id"]]) for p in open_rows),
           [(p["id"], p.get("mine"), home_rows.get(p["id"], {}).get("mine")) for p in open_rows])
        ck("... Atlas says Kim leads it", next(p for p in pl["projects"] if p["id"] == atlas)["lead"]
           == {"id": pid["kim"], "name": "Kim"})
        lee_list = await projects_of("lee")
        ck("Lee / Projects: his own Vault row, private and his, no stub and no line",
           next(p for p in lee_list["projects"] if p["id"] == vault)["scope"] == "private"
           and next(p for p in lee_list["projects"] if p["id"] == vault)["mine"]
           and lee_list["team"]["hidden"] == [] and "hidden_summary" not in lee_list["team"], lee_list["team"])

        store.add_desk_item(vault, "Rotate the vault keys?", "", [], "yes", "why", "", [], False,
                            "crew-orchestrator", [], ago(minutes=3), to_person_id=pid["alex"])
        ck("a desk item addressed to Alex in a project he is not on is not in his list",
           "vault keys" not in json.dumps(await home_of("alex")))
        store.add_desk_item(vault, "Rotate the vault certificates?", "", [], "yes", "why", "", [], False,
                            "crew-orchestrator", [], ago(minutes=2), to_person_id=pid["lee"])
        desk_of = lambda h: h["crew"]["desk_open"]
        counts = {w: desk_of(await home_of(w)) for w in ("alex", "kim", "lee")}
        mine_open = lambda who, hide=(): len([d for d in store.list_desk("open", None)
                                              if d.get("to_person_id") == pid[who] and d["project"] not in hide])
        # an item addressed to someone who cannot see the private project falls to its lead
        # (factory_owners): Alex is not on Vault, so "Rotate the vault keys?" is Lee's
        ck("the crew's open questions are the ones that wait for the caller's person, not the cell's",
           counts == {"alex": mine_open("alex", (vault,)), "kim": mine_open("kim"), "lee": mine_open("lee") + 1},
           counts)
        ck("... the one addressed to Alex on Vault, which he cannot see, is Lead Lee's, not Alex's",
           counts["lee"] == 2 and counts["alex"] == mine_open("alex") - 1, counts)
        ck("... Kim has none addressed to her, and her headline counts no questions",
           counts["kim"] == 0 and "question" not in (await home_of("kim"))["headline"], counts)
        two = [{"open_questions": [{"to": {"id": "p1", "name": "Sam"}}]},
               {"open_questions": [{"to": {"id": "p2", "name": "Sam"}}, {"to": {"id": "p1", "name": "Sam"}}]}]
        ck("two people of one name are two entries in the waiting counts",
           th.waiting_counts(two) == [("Sam", 2), ("Sam", 1)],
           th.waiting_counts(two))
        ck("the stub has the same shape in two homes with no other key", all(
            set(p) == {"hidden", "lead"} for p in (await home_of("kim", "team"))["projects"] if p.get("hidden")))

        print("== part two: the crews ==")

        def st_line(sid, station, role, ago_min, crew, machine, project=""):
            o = {"type": "session_station", "sessionId": sid, "cwd": "/w/crew",
                 "timestamp": (now_utc() - timedelta(minutes=ago_min)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
                 "station": station, "role": role, "parent": "", "factory_station": station,
                 "factory_crew": crew, "crew": crew, "factory_machine": machine, "machine": machine}
            if project:
                o["tares_project"] = project
            return o

        def state_line(sid, st_, ago_min, reason=""):
            return {"type": "session_state", "sessionId": sid, "cwd": "/w/crew", "state": st_, "reason": reason,
                    "timestamp": (now_utc() - timedelta(minutes=ago_min)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"}

        async def push(who, lines):
            hdr = keys[who]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                         headers={**hdr, "Content-Type": "application/x-ndjson"}) as cx:
                r = await cx.post("/ingest/claude_code", content="\n".join(json.dumps(x) for x in lines) + "\n")
            ck(f"{who}'s crew lines are taken in", r.status_code < 300, r.text)

        await push("alex", [st_line("a1", "a-orchestrator", "orchestrator", 10, "a", "m1"),
                            st_line("a2", "a-build-m1", "builder", 4, "a", "m1", project=atlas),
                            state_line("a2", "working", 4)])
        await push("kim", [st_line("k1", "k-orchestrator", "orchestrator", 6, "k", "m3"),
                           state_line("k1", "idle", 6)])
        await push("lee", [st_line("l1", "l-orchestrator", "orchestrator", 2 * 24 * 60, "l", "m2"),
                           state_line("l1", "idle", 2 * 24 * 60)])
        h = await home_of("alex")
        names = [c["name"] for c in h["crews"]]
        ck("Alex: his own crew first, then Kim's; Lee's, silent for two days, is named apart",
           names == ["Your crew", "Kim's crew"] and h["crews_quiet"] == ["Lee's crew"], (names, h["crews_quiet"]))
        ids = [c["id"] for c in h["crews"]]
        ck("every crew row carries its crew id, and no two are the same", all(ids) and len(set(ids)) == len(ids), ids)
        mine_c = h["crews"][0]
        ck("his crew: machine, person, how many work, and what they are doing",
           mine_c["machine"] == "m1" and mine_c["person"] == {"id": pid["alex"], "name": "Alex"}
           and mine_c["working"] == 1 and mine_c["doing"] == "Building Atlas."
           and mine_c["heard"] == "4 minutes ago" and mine_c["last_seen"], mine_c)
        ck("Kim's crew is idle", h["crews"][1]["doing"] == "Idle." and h["crews"][1]["working"] == 0
           and h["crews"][1]["person"] == {"id": pid["kim"], "name": "Kim"}, h["crews"][1])
        members = lambda h: sorted(m["station"] for m in h["crew"]["members"])
        ck("Alex's Your crew card holds his own stations only, not Kim's or Lee's orchestrator",
           members(h) == ["a-build-m1", "a-orchestrator"], members(h))
        ck("... and its headline and summary read his orchestrator: running, heard 10 minutes ago",
           h["crew"]["running"] and h["crew"]["heard"] == "10 minutes ago", h["crew"])
        ck("Kim's card holds her orchestrator only", members(await home_of("kim")) == ["k-orchestrator"],
           members(await home_of("kim")))
        h = await home_of("lee")
        ck("Lee sees his own silent crew as 'Your crew' among the quiet ones",
           [c["name"] for c in h["crews"]] == ["Alex's crew", "Kim's crew"], [c["name"] for c in h["crews"]])
        ck("... and the quiet list says it is his", h["crews_quiet"] == ["Your crew"], h["crews_quiet"])
        h = await home_of("kim")
        ck("Kim: her crew first, Alex's second, Lee's quiet",
           [c["name"] for c in h["crews"]] == ["Your crew", "Alex's crew"]
           and h["crews_quiet"] == ["Lee's crew"], ([c["name"] for c in h["crews"]], h["crews_quiet"]))

        print("== part two: a crew on a project the reader cannot see ==")
        # Kim's builder station worked on Atlas, which everyone sees, and now works on Vault
        await push("kim", [st_line("k2a", "k-build-x", "builder", 9, "k", "m3", project=atlas),
                           state_line("k2a", "idle", 9),
                           st_line("k2b", "k-build-x", "builder", 3, "k", "m3", project=vault),
                           state_line("k2b", "waiting", 3, "Waiting for the Vault launch codes")])
        kim_doing = lambda h: next(c for c in h["crews"] if c["person"]["id"] == pid["kim"])["doing"]
        h = await home_of("alex")
        ck("Alex: Kim's crew waits on a project he cannot see, and its line says only that",
           kim_doing(h) == "Waiting for an answer.", kim_doing(h))
        ck("... nothing of the project's name or its reason is in his home",
           not any(w in json.dumps(h) for w in ("Vault", "launch codes")),
           [w for w in ("Vault", "launch codes") if w in json.dumps(h)])
        ck("Lee leads the project: he reads the reason word for word",
           kim_doing(await home_of("lee")) == "Waiting for the Vault launch codes", kim_doing(await home_of("lee")))
        print("== part two: a station stuck on a prompt in its terminal (TR-1461) ==")
        stuck = lambda h: [i for i in h["waiting_for_you"] if i["kind"] == "terminal"]
        k_items = stuck(await home("kim"))
        ck("Kim: her builder's prompt waits for her, one item", [i["ask"] for i in k_items]
           == ["Answer k-build-x in its terminal"], [i["ask"] for i in k_items])
        ki = k_items[0] if k_items else {}
        ck("... on a project she cannot see: no project, no reason, the plain words",
           ki.get("project") is None and ki.get("detail") == "It waits for you in its terminal."
           and not any(w in json.dumps(ki) for w in ("Vault", "launch codes")), ki)
        ck("... a link to the station on the Crew page, never yes or no",
           [(a.get("href") or "").split("&")[0] for a in ki.get("actions", [])] == ["/crew?member=k-build-x"]
           and "crew=" in ki["actions"][0]["href"] and not any("do" in a for a in ki["actions"]), ki.get("actions"))
        ck("... it holds the station up", ki.get("blocking") is True and ki.get("holds_up") == "k-build-x", ki)
        ck("Alex and Lee are not asked: it is Kim's terminal",
           stuck(await home("alex")) == [] and stuck(await home("lee")) == [])
        await push("kim", [state_line("k1", "waiting", 3, "Claude Code needs your permission to use Bash")])
        k_items = {i["holds_up"]: i for i in stuck(await home("kim"))}
        ko = k_items.get("k-orchestrator") or {}
        ck("her orchestrator's permission prompt, on no project: its reason is the detail",
           ko.get("detail") == "Claude Code needs your permission to use Bash."
           and ko.get("title") == "Every project", ko)
        ck("an idle station is not an item (a turn that ended is not a prompt)",
           sorted(k_items) == ["k-build-x", "k-orchestrator"], sorted(k_items))
        await push("kim", [state_line("k1", "working", 2)])
        ck("back at work: the orchestrator's item is gone",
           [i["holds_up"] for i in stuck(await home("kim"))] == ["k-build-x"])
        await push("kim", [state_line("k1", "idle", 1)])   # as it was, for the crew's line below
        await push("kim", [state_line("k2b", "working", 2)])
        ck("the builder at work again: nothing is left", stuck(await home("kim")) == [])
        h = await home_of("alex")
        ck("Alex: the same crew at work on it reads 'At work.', never 'Building Vault.'",
           kim_doing(h) == "At work." and "Vault" not in json.dumps(h), kim_doing(h))
        ck("Lee reads 'Building Vault.'", kim_doing(await home_of("lee")) == "Building Vault.",
           kim_doing(await home_of("lee")))
        await push("kim", [state_line("k2b", "ended", 1)])

        print("== part two: the crew's work is the caller's person's ==")
        # Kim's ticket on Atlas is held by a station of the same name as Alex's builder, and made first
        await ticket("kim", atlas, "Wire billing", "acme/web", stage="doing", holder="a-build-m1",
                     assignee_person_id=pid["kim"])
        await ticket("kim", atlas, "Wire the mailer", "acme/web", stage="doing", holder="a-build-m1",
                     assignee_person_id=pid["alex"])
        h = await home_of("alex")
        build = next(m for m in h["crew"]["members"] if m["station"] == "a-build-m1")
        ck("Alex's card: his builder works on his ticket, not on a ticket of Kim's it shares a name with",
           build["doing"] == "Working on Wire the mailer", build)
        ck("... and his headline counts only his one ticket", "working on 1 ticket." in h["headline"], h["headline"])
        h = await home_of("kim")
        ck("Kim's card never shows Alex's builder, whatever its name shares with her ticket",
           not any(m["station"] == "a-build-m1" for m in h["crew"]["members"]), h["crew"]["members"])
        print("   kim headline:", h["headline"])
        print("== part two: a builder holding a ticket assigned to someone else (TR-890) ==")
        await push("alex", [st_line("a8", "a-build-z", "builder", 3, "a", "mz", project=atlas),
                            state_line("a8", "working", 3)])
        await ticket("kim", atlas, "Kim's ticket Alex's builder took", "acme/web", stage="doing", holder="a-build-z",
                     assignee_person_id=pid["kim"])
        h = await home_of("alex")
        taken = next(m for m in h["crew"]["members"] if m["station"] == "a-build-z")
        ck("the builder says what it is working on, though the ticket is Kim's",
           taken["doing"] == "Working on Kim's ticket Alex's builder took", taken)
        ck("and the headline still counts only Alex's own tickets", "working on 1 ticket." in h["headline"], h["headline"])
        await push("alex", [state_line("a8", "ended", 1)])
        nobody = await home_of("root")
        ck("the cell's own credential has no crew: 'not running', and none of the cell's work counted",
           nobody["crew"]["members"] == [] and not nobody["crew"]["running"]
           and nobody["headline"].startswith("The crew is not running.") and "working on" not in nobody["headline"],
           nobody["headline"])

        print("== part two: a station on one project that worked on another the reader cannot see ==")
        # Kim's builder worked on Vault (Alex cannot see it) and now works on Atlas: its reason hides too
        await push("kim", [st_line("k3a", "k-build-y", "builder", 9, "k", "m3", project=vault),
                           state_line("k3a", "idle", 9),
                           st_line("k3b", "k-build-y", "builder", 3, "k", "m3", project=atlas),
                           state_line("k3b", "waiting", 3, "Waiting for the Vault pager number")])
        h = await home_of("alex")
        ck("Alex: no word of Vault in his home, though the station now sits on a project he sees",
           "Vault" not in json.dumps(h) and "pager" not in json.dumps(h), kim_doing(h))
        ck("... it reads as waiting for an answer", kim_doing(h) == "Waiting for an answer.", kim_doing(h))
        await push("kim", [state_line("k3b", "ended", 1)])
        # an orchestrator has no project: another crew's reason on it is not shown either
        await push("kim", [state_line("k1", "waiting", 1, "Which Vault key do you want?")])
        h = await home_of("alex")
        ck("Alex: Kim's orchestrator waits with a reason that names Vault; his home says only that it waits",
           "Vault" not in json.dumps(h) and kim_doing(h) == "Waiting for an answer.", kim_doing(h))
        ck("Kim reads her own reason word for word",
           kim_doing(await home_of("kim")) == "Which Vault key do you want?", kim_doing(await home_of("kim")))
        await push("kim", [state_line("k1", "idle", 0)])

        print("== part two: how far a crew may go ==")
        h = await home_of("alex")
        ck("with no limit set, the team allows up to merge and Alex's is the same, in words",
           h["crew_limit"] == {"mine": "you approve each merge", "team": "you approve each merge",
                               "text": "The team allows up to merge. Yours can be stricter, not looser."},
           h["crew_limit"])
        r = await call("root", "PUT", "/api/crew/settings", {"autonomy": "L4-ship"})
        ck("the team lets the crew merge on its own", r.status_code == 200, r.text)
        r = await call("alex", "PUT", "/api/crew/settings", {"autonomy": "L3-review"})
        ck("Alex keeps his own at review", r.status_code == 200, r.text)
        cl = (await home_of("alex"))["crew_limit"]
        ck("the team's limit and Alex's own, apart", cl["team"] == "Tares merges after the review gate passes "
           "and CI is green" and cl["mine"] == "you approve each merge" and cl["text"] == (
               "The team allows merging on its own after review and green CI. Yours can be stricter, "
               "not looser."), cl)
        cl = (await home_of("kim"))["crew_limit"]
        ck("Kim has set none: hers follows the team's", cl["mine"] == cl["team"], cl)

        print("== part two: the repos a person owns ==")
        h = await home_of("alex")
        ck("Alex owns acme/web: sign-offs and questions that wait for him are in the note",
           [a["repo"] for a in h["areas"]] == ["acme/web"], h["areas"])
        ck("Kim owns acme/api and other/lib, sorted, nothing waiting for her there",
           (await home_of("kim"))["areas"] == [{"repo": "acme/api", "note": "nothing waiting"},
                                               {"repo": "other/lib", "note": "nothing waiting"}])
        ck("Lee owns nothing: an empty list", (await home_of("lee"))["areas"] == [])
        await call("kim", "POST", f"/api/projects/{atlas}/questions", {"repo": "acme/web", "text": "Third?"})
        n_open = len(by_kind(await home("alex")).get("question", []))
        note = next(a for a in (await home_of("alex"))["areas"] if a["repo"] == "acme/web")["note"]
        ck("an open question shows in the repo's note", n_open == 1 and note == "1 question open", note)

        print("== part two: the new keys pass the same checks ==")
        for who in ("alex", "kim", "lee"):
            body = await home_of(who)
            for k_ in ("you_are_waiting_on", "crews", "crews_quiet", "crew_limit", "areas", "counts"):
                ck(f"{who.capitalize()}: {k_} is in the body", k_ in body)
            for e in body["you_are_waiting_on"]:
                for a in e["actions"]:
                    ck(f"{e['title']} / {a['label']}: a link or a thing to do, never both",
                       (("href" in a) != ("do" in a)) and ("do" not in a or a["do"] in fh.ACTIONS), a)
        part2 = []
        for body in BODIES:
            for k_ in ("you_are_waiting_on", "crews", "crews_quiet", "crew_limit", "areas", "summary",
                       "counts", "hidden_summary"):
                if k_ in body:
                    part2.append(body[k_])
            for p in body.get("projects", []):
                part2.append(p.get("yours_text") or "")
        text2 = list(strings(part2))
        bad2 = [(s, words.offenders(s)) for s in text2 if words.offenders(s)]
        ck("every new string passes the words check, names and all", not bad2, bad2[:3])
        ck("no em dash in a new string", not [s for s in text2 if "\u2014" in s])
        whole = words.offenders_in(BODIES, ("name", "title", "detail", "goal", "doing", "text"))
        ck("a whole body, skipping what people wrote, passes", not whole, whole[:3])

        print("== what the single-person home asks of a lead stays with the lead ==")
        orbit = await make_project("kim", "Orbit")
        store.create_doc(orbit, "spec", "Spec", "What to build.")
        await ticket("kim", orbit, "Orbit page", "acme/web")
        store.add_assumption(orbit, "Which logger?", "the standard one", "no new package", "", [],
                             "orbit-build-m1", "builder", ago(hours=3))
        fin = await make_project("kim", "Finished")
        await ticket("kim", fin, "Done thing", "acme/api", stage="merged", status="done")
        mine = await make_project("alex", "Alex Spec")
        store.create_doc(mine, "spec", "Spec", "What to build.")
        await ticket("alex", mine, "Alex page", "acme/web")
        # the starting prompt is the last thing a spec writes: Orbit and Alex Spec leave draft (TR-1832)
        for who, uid in (("kim", orbit), ("alex", mine)):
            r = await call(who, "POST", f"/api/projects/{uid}/docs", {"kind": "start", "title": "Start", "body": "Build it."})
            ck(f"{store.get_project(uid)['name']}: its starting prompt makes it active", r.status_code < 300
               and store.get_project(uid)["status"] == "active", r.text[:200])
        ck("Finished has no starting prompt: still a draft", store.get_project(fin)["status"] == "draft")
        k = by_kind(await home("kim"))
        ck("Kim leads Orbit: the spec is ready to hand to a crew", [i["title"] for i in k.get("ready_to_start", [])]
           == ["Orbit"], k.get("ready_to_start"))
        ck("the crew's open call on it is no item of its own: it reaches her as a desk question (TR-1832)",
           "calls_to_confirm" not in k, k.get("calls_to_confirm"))
        ck("and nothing asks to close Finished: closing is on its Settings", "signoff" not in k, k.get("signoff"))
        ck("not Alex Spec, which Alex leads", "Alex Spec" not in {i["title"] for i in k.get("ready_to_start", [])})
        a = by_kind(await home("alex"))
        ck("Alex has Alex Spec to hand over, and only that", [i["title"] for i in a.get("ready_to_start", [])]
           == ["Alex Spec"], a)
        l = by_kind(await home("lee"))
        ck("Lee leads none of them: no project to start", "ready_to_start" not in l, l)

        print("== a batch of calls on the desk: one step keeps them all ==")
        mk_call = lambda q, c: store.add_assumption(orbit, q, c, "a default", "", [], "orbit-build-m1", "builder", ago(hours=2))["label"]
        c1, c2, c3 = mk_call("Which port?", "8080"), mk_call("Which region?", "eu"), mk_call("Which zone?", "a")
        kims = store.add_desk_item(orbit, "Keep these calls?", "", ["keep all", "change some"], "keep", "defaults", "", [], False,
                                   "crew-orchestrator", [c1, c2], ago(hours=2), to_person_id=pid["kim"])
        lees = store.add_desk_item(orbit, "Keep this call?", "", [], "keep", "defaults", "", [], False,
                                   "crew-orchestrator", [c3], ago(hours=2), to_person_id=pid["lee"])
        k = by_kind(await home("kim"))
        row = next(i for i in k["desk"] if i["id"] == f"desk:{kims['label']}")
        ck("the row says how many and names them", row["label"] == "2 crew answers to confirm" and row["lines"] == ["8080", "eu"], row)
        ck("it keeps them in one step, or opens the calls page, and offers no free answer", row["actions"] == [
            {"label": "Change some", "primary": False, "href": f"/projects/{orbit}/calls"},
            {"label": "Keep both", "primary": True, "do": "keep_batch", "desk": kims["label"], "kept": [c1, c2]}], row["actions"])
        ck("a call on a desk shows once, there, whoever's desk it is", "calls_to_confirm" not in k)
        l = by_kind(await home("lee"))
        ck("someone who is not the lead still gets a batch addressed to them", any(i["id"] == f"desk:{lees['label']}" for i in l.get("desk", [])), l)
        r = await call("kim", "POST", f"/api/desk/{kims['label']}/reply", {"words": "Keep both", "choice": "Keep both", "standing": False, "kept": [c1]})
        ck("an answer that leaves one out is still refused", r.status_code >= 400 and "left out" in r.text, r.text[:200])
        r = await call("kim", "POST", f"/api/projects/{orbit}/assumptions/{c1}/state", {"state": "kept"})
        ck("one is kept on the calls page", r.status_code < 300, r.text[:200])
        row = next(i for i in by_kind(await home("kim"))["desk"] if i["id"] == f"desk:{kims['label']}")
        ck("the row now asks only about the one left", row["label"] == "1 crew answer to confirm" and row["actions"][-1]["kept"] == [c2] and row["actions"][-1]["label"] == "Keep it", row)
        r = await call("kim", "POST", f"/api/desk/{kims['label']}/reply", {"words": "Keep it", "choice": "Keep it", "standing": False, "kept": [c2]})
        ck("and keeping it closes the item", r.status_code < 300 and r.json()["desk_item"]["state"] != "open", r.text[:200])
        ck("every call reads kept", all(store.get_assumption(orbit, x)["state"] == "kept" for x in (c1, c2)))
        ck("the decision holds the person's words", r.json()["decision"]["choice"] == "Keep it" or "Keep it" in str(r.json()["decision"]), r.json()["decision"])
        ck("it left the desk", all(i["id"] != f"desk:{kims['label']}" for i in by_kind(await home("kim")).get("desk", [])))
        await call("lee", "POST", f"/api/desk/{lees['label']}/reply", {"words": "Keep it", "choice": "Keep it", "standing": False, "kept": [c3]})

        print("== behaviours a quick change could drop ==")
        # the crew whose station asks is written on the item when it is asked (TR-1835), as desk_add does
        own = store.add_desk_item(orbit, "Pick a name?", "", [], "Nova", "short", "", [], False,
                                  "crew-orchestrator", [], ago(minutes=9), station="a-build-m1",
                                  to_person_id=pid["alex"], **dict(zip(("crew_id", "crew_person_id"),
                                                                       store.crew_of_station("a-build-m1", pid["alex"]))))
        theirs = store.add_desk_item(orbit, "Pick a colour?", "", [], "blue", "calm", "", [], False,
                                     "crew-orchestrator", [], ago(minutes=8), station="k-orchestrator",
                                     to_person_id=pid["alex"], **dict(zip(("crew_id", "crew_person_id"),
                                                                          store.crew_of_station("k-orchestrator", pid["kim"]))))
        ck("the item keeps the crew that asked and its person",
           store.get_desk_item(theirs["id"])["crew_person_id"] == pid["kim"]
           and store.get_desk_item(own["id"])["crew_person_id"] == pid["alex"],
           (store.get_desk_item(theirs["id"]), store.get_desk_item(own["id"])))
        frm = {i["id"]: i["from"] for i in by_kind(await home("alex"))["desk"]}
        ck("an item from the caller's own crew comes from Your crew",
           frm[f"desk:{own['label']}"] == {"crew": True, "name": "Your crew"}, frm)
        ck("an item from another person's crew comes from that person",
           frm[f"desk:{theirs['label']}"] == {"id": pid["kim"], "name": "Kim"}, frm)
        second = await make_project("kim", "Second shop")
        await ticket("kim", second, "Second page", "acme/web")
        ck("Alex owns acme/web but owes nothing on a project in it that is not handed over", not any(
            (i["project"] or {}).get("id") == second for i in (await home("alex"))["waiting_for_you"]))
        store.set_handover(second, [{"path": None, "name": "acme/web"}], None, "kim", now_utc(),
                           person_id=pid["kim"])
        busy = await make_project("kim", "Busy")
        await ticket("kim", busy, "In flight", "acme/api", stage="doing", status="started")
        mark = lambda kind: [{"project": {"id": busy}, "kind": kind}]
        ck("a desk item holds a project that is building: it waits on you",
           fh.project_state(store.get_project(busy), store.list_tickets(busy), None, mark("desk"))
           == "waiting_on_you")
        ck("a pull request to review does not hold it",
           fh.project_state(store.get_project(busy), store.list_tickets(busy), None, mark("prs_to_review"))
           == "building")
        nobody = type("C", (), {
            "store": type("S", (), {"only_local_person": lambda self: False})(),
            "h": type("H", (), {"current_person": lambda self, r: None,
                                "is_system": lambda self, r: False})()})()
        ck("a project key, which names no person, gets none of the team keys",
           th.team_home(nobody, None, now_utc()) == {})
        r = await call("lee", "POST", "/api/grants", {"kind": "project", "project": vault,
                                                      "words": "ship the Vault launch codes",
                                                      "areas": ["acme/web"]})
        ck("Lee gives a grant over Alex's repo on his private project", r.status_code == 201, r.text)
        g = (by_kind(await home("alex")).get("grant") or [{}])[-1]
        ck("Alex sees it, and its title does not name the private project",
           g.get("title") == "A grant over acme/web" and "Vault" not in json.dumps(g)
           and "launch codes" not in json.dumps(g), g)
        ck("its ask names the repo Alex owns, not the private project", g.get("ask") == "Agree to a grant over acme/web", g.get("ask"))
        print("== the Slack reader's list is the person's own Home list (TR-1458) ==")
        # it builds each person's list with no request; it must be what their Home shows: the
        # grant on Vault names Alex's repo, never the project he is not on
        for who in ("alex", "kim", "lee"):
            built = app.state.waiting_slack.waiting_for(store.get_person(pid[who]), now_utc())
            shown = (await home_of(who))["waiting_for_you"]
            ck(f"{who.capitalize()}: the same items as on Home", [i["id"] for i in built]
               == [i["id"] for i in shown], ([i["id"] for i in built], [i["id"] for i in shown]))
            ck(f"{who.capitalize()}: the same words as on Home", json.dumps(built) == json.dumps(shown))
        built = json.dumps(app.state.waiting_slack.waiting_for(store.get_person(pid["alex"]), now_utc()))
        ck("Alex's holds nothing of Vault", not any(w in built for w in ("Vault", "vault", vault)), built)
        r = await call("alex", "POST", f"/api/grants/{g['id'].split(':', 1)[1]}/consent")
        ck("Alex agrees", r.status_code < 300, r.text)
        rec = [a for a in (await call("alex", "GET", "/api/answers")).json()["answers"] if a["id"] == g["id"]]
        ck("the record of the answer asks what the row asked (TR-1451)",
           len(rec) == 1 and rec[0]["ask"] == g["ask"] and "launch codes" not in json.dumps(rec), rec)
        ck("Alex's own answer on the hidden project is listed for him, naming no project",
           len(rec) == 1 and rec[0]["project"] is None and vault not in json.dumps(rec), rec)
        rec_k = [a for a in (await call("kim", "GET", "/api/answers")).json()["answers"] if a["id"] == g["id"]]
        ck("someone else not on the project does not see it", rec_k == [], rec_k)

        print("== the Claude plan says whose it is (TR-1020) ==")
        stamp = lambda minutes: ago(minutes=minutes).isoformat().replace("+00:00", "Z")
        title = lambda h: h["plan"]["title"]

        async def usage_line(who, minutes):
            limits = [{"kind": "session", "percent": 27, "severity": "normal", "is_active": True},
                      {"kind": "weekly_all", "percent": 5, "severity": "normal", "is_active": False}]
            r = await call(who, "POST", "/ingest/claude_code",
                           {"type": "claude_plan", "timestamp": stamp(minutes),
                            "usage_report": {"rate_limits": {"limits": limits}}})
            assert r.status_code < 300, r.text

        async def status_line(who, minutes, windows):
            r = await call(who, "POST", "/ingest/claude_code",
                           {"type": "session_status", "sessionId": "plan-status", "timestamp": stamp(minutes),
                            "status": {"rate_limits": {w: {"used_percentage": 40} for w in windows}}})
            assert r.status_code < 300, r.text

        before = await home("alex")
        ck("no reading yet: neutral, never Your", not before["plan"]["known"] and title(before) == "Claude plan", before["plan"])
        await usage_line("kim", 20)
        k, a, l = await home("kim"), await home("alex"), await home("lee")
        ck("the person whose Claude reported reads Your Claude plan", title(k) == "Your Claude plan", k["plan"])
        ck("a teammate reads the owner's name", title(a) == "Kim's Claude plan" and title(l) == "Kim's Claude plan", a["plan"])
        ck("the limits are the same for everyone", a["plan"]["limits"] == k["plan"]["limits"] and k["plan"]["known"], a["plan"])
        r = (await call("root", "GET", "/api/home")).json()
        ck("the cell's own token is nobody's: it reads the owner's name", title(r) == "Kim's Claude plan", r["plan"])

        real_person = store.get_person
        store.get_person = lambda p: {**(real_person(p) or {}), "name": None}
        try:
            fh._cache.clear()
            a = await home("alex")
        finally:
            store.get_person = real_person
        ck("an owner with no name to show: neutral", title(a) == "Claude plan", a["plan"])

        await usage_line("root", 15)
        k, a = await home("kim"), await home("alex")
        ck("a reading that names nobody: neutral for everyone, never Your",
           title(k) == "Claude plan" and title(a) == "Claude plan", (k["plan"], a["plan"]))

        await status_line("alex", 10, ["five_hour", "seven_day"])
        k, a = await home("kim"), await home("alex")
        ck("a newer status line for both limits makes it the sender's plan",
           title(a) == "Your Claude plan" and title(k) == "Alex's Claude plan", (a["plan"], k["plan"]))

        await usage_line("kim", 5)
        k, a = await home("kim"), await home("alex")
        ck("a newer /usage reading takes it back", title(k) == "Your Claude plan" and title(a) == "Kim's Claude plan", (k["plan"], a["plan"]))

        await status_line("alex", 2, ["five_hour"])
        k, a = await home("kim"), await home("alex")
        ck("limits from two people: neutral for both", title(k) == "Claude plan" and title(a) == "Claude plan", (k["plan"], a["plan"]))

        print("== kinds, actions and words ==")
        items = [i for i in SEEN.values() if "kind" in i]
        ck("the run saw items of every team kind", {i["kind"] for i in items} >= {
            "question", "ready_to_start", "grant", "desk", "prs_to_review", "terminal"},
           sorted({i["kind"] for i in items}))
        for i in items:
            ck(f"{i['id']} has a known kind", i["kind"] in fh.KINDS, i["kind"])
            for a in i["actions"]:
                ck(f"{i['id']} / {a['label']}: a link or a thing to do, never both",
                   (("href" in a) != ("do" in a)) and ("do" not in a or a["do"] in fh.ACTIONS), a)
        text = list(strings(list(SEEN.values())))
        bad = [(s, words.offenders(s)) for s in text if words.offenders(s)]
        ck("every string passes the words check", not bad, bad[:3])
        ck("no em dash in any string", not [s for s in text if "\u2014" in s])

    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
