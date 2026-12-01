"""The factory Tickets list (TR-806): GET /api/factory/tickets.

One read answers the page: a page of the open tickets (TR-1850: merged and canceled ones when the
state asks) across every factory project, the count of each state
for the filters chosen, the projects and milestones to choose from, and how many canceled tickets
are hidden. The filters (project, milestone, state, text), the four sorts and the paging are the
server's. Nothing in the answer may name a station, a session or a folder of the crew's machine,
and every shown word passes the edition words list.

Run: .venv/bin/python tests/test_factory_tickets.py
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _env import scrub_os_environ
scrub_os_environ()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-tickets-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-tickets"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

import tares
from tares import factory as factory_mod
from tares import words
from tares.store import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def strings(v, path="$", key=""):
    """Every (path, key, string) in a JSON value, `key` being the name of the field holding it."""
    if isinstance(v, str):
        yield path, key, v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from strings(x, f"{path}.{k}", k)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from strings(x, f"{path}[{i}]", key)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    cx_ = lambda token=TOKEN: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t",
        headers={"Authorization": f"Bearer {token}"} if token else {})

    def ago(**kw):
        return now_utc() - timedelta(**kw)

    def changed(tid, at):       # the ticket's last change, written past the methods that stamp `now`
        from sqlalchemy import update
        from tares.session_store.tables import tickets as tickets_t
        with store.sessions_db.begin() as c:
            c.execute(update(tickets_t).where(tickets_t.c.id == tid).values(updated_at=at))

    def project(name, factory=True):
        uid = f"uc_{name.replace('-', '')}"
        store.create_project(uid, name, goal="A project for the test")
        if factory:
            store.set_project_kind(uid, "software_factory")
        return uid

    def ticket(uid, title, **fields):
        ms, deps = fields.pop("milestone", None), fields.pop("depends_on", None)
        tid = store.create_ticket(uid, "tares", title, milestone=ms, depends_on=deps)
        if fields:
            store.update_ticket(tid, **fields)
        return tid

    PATH = "/Users/alex/code/project-x"
    REPO = "example-org/docs-site"
    STATIONS = ["project-x-build-m1", "project-x-build-m2", "crew-orchestrator", "crew-reviewer"]
    SESSIONS = ["sess-b1", "sess-b2", "sess-lead", "sess-rev"]

    async with app.router.lifespan_context(app):
        # ── project-x: a ticket in every state across two milestones ─────────────
        px = project("project-x")
        store.set_handover(px, [{"path": PATH, "name": REPO}], None, None, now_utc())
        for sid, station, role in zip(SESSIONS, STATIONS, ("builder", "builder", "orchestrator", "reviewer")):
            store.set_session_station(sid, station, role, "" if role == "orchestrator" else "crew-orchestrator",
                                      px if role == "builder" else None, now_utc())
        m1 = store.create_milestone(px, "M1: pages", "The pages are live.", [])
        m2 = store.create_milestone(px, "M2: search", "Search works.", [])
        store.create_milestone(px, f"M3: the docs under {PATH}", "The docs are live.", [])
        pr = lambda n, **kw: {"url": f"https://github.com/{REPO}/pull/{n}", "repo": REPO, "number": n,
                              "head": "aaaaaaa1111", **kw}
        t1 = ticket(px, "Add the header", milestone=m1, stage="merged", status="done",
                    pr=pr(11, state="closed", merged=True))
        t2 = ticket(px, "Add the footer", milestone=m1, stage="review", status="in_progress",
                    holder=STATIONS[3], pr=pr(12, state="open", ci="success"))
        t3 = ticket(px, "Add the sitemap", milestone=m1, stage="changes", status="in_progress",
                    holder=STATIONS[0], pr=pr(13, state="open", ci="failure"))
        t4 = ticket(px, "Add the search box", milestone=m2, stage="doing", status="in_progress",
                    holder=STATIONS[1])
        t5 = ticket(px, "Add the results page", milestone=m2, depends_on=[t4])
        t6 = ticket(px, f"Fix links under {PATH}/docs", milestone=m2)
        t7 = ticket(px, "Drop the old theme", milestone=m2, status="canceled")
        t8 = ticket(px, "Write the release notes", stage="blocked", status="in_progress", holder=STATIONS[2])
        t9 = ticket(px, "Tidy the readme")
        t10 = ticket(px, "Check the sitemap links")
        store.add_review(px, t3, None, "aaaaaaa1111", "changes", "ran the tests", None, STATIONS[3],
                         [], {}, factory_mod.finding_kind, now_utc())
        # the last change of each ticket, so the sort is known
        for tid, h in ((t1, 300), (t2, 1), (t3, 2), (t4, 3), (t5, 4), (t6, 5), (t7, 50), (t8, 6), (t9, 7), (t10, 8)):
            changed(tid, ago(hours=h))

        # ── project-y: two tickets; project-z: only a canceled one; a platform project
        py = project("project-y")
        ty1 = ticket(py, "Export the posts")
        ty2 = ticket(py, "Import the posts", depends_on=[ty1])
        for tid, h in ((ty1, 20), (ty2, 21)):
            changed(tid, ago(hours=h))
        pz = project("project-z")
        ticket(pz, "Old idea", status="canceled")
        pw = project("project-w", factory=False)
        ticket(pw, "In a project of another kind")

        async with cx_() as cx:
            async def get(path):
                return await cx.get("/api/factory/tickets" + path)

            def refs(r):
                return [t["ref"] for t in r.json()["tickets"]]

            # every ticket but the canceled ones: the open ones, and the merged ones asked for
            by_title = {t["title"]: t for t in (await get("?limit=200")).json()["tickets"]
                        + (await get("?limit=200&state=merged")).json()["tickets"]}

            print("== the whole list ==")
            r = await get("")
            a = r.json()
            ck("200 and the shape", r.status_code == 200 and all(
                k in a for k in ("tickets", "total", "offset", "limit", "more", "counts", "projects",
                                 "milestones", "hidden_canceled", "now")), list(a))
            ck("canceled and merged tickets are hidden by default (TR-1850)",
               all(t["state"] not in ("canceled", "merged") for t in a["tickets"]) and "Drop the old theme" not in by_title
               and "Old idea" not in by_title)
            ck("the total counts the open tickets (8 in project-x, 2 in project-y)", a["total"] == 10, a["total"])
            ck("a project of another kind has no tickets here", "In a project of another kind" not in by_title)
            ck("two canceled tickets are hidden", a["hidden_canceled"] == 2, a["hidden_canceled"])
            ck("newest change first", [t["title"] for t in a["tickets"]][:3]
               == ["Add the footer", "Add the sitemap", "Add the search box"],
               [t["title"] for t in a["tickets"]][:3])
            ck("limit is 25 and offset 0 by default", (a["limit"], a["offset"], a["more"]) == (25, 0, False))

            print("== a ticket in words ==")
            foot = by_title["Add the footer"]
            ck("a ticket carries its ref, title, project, milestone, who, state, pull request, review, change, link",
               foot["state"] == "in review" and foot["state_key"] == "in_review"
               and foot["project"] == {"id": px, "name": "project-x"}
               and foot["milestone"]["number"] == "M1" and foot["milestone"]["name"] == "M1: pages"
               and foot["who"] == "Reviewer"
               and foot["pr"] == {"number": 12, "url": f"https://github.com/{REPO}/pull/12",
                                  "state_text": "open, checks passed"}
               and foot["changed"] == "1 hour ago" and foot["changed_at"]
               and foot["href"] == f"/projects/{px}/tickets/{foot['ref']}", foot)
            site = by_title["Add the sitemap"]
            ck("a builder is the builder for its ticket's milestone", site["who"] == "Builder for M1", site["who"])
            ck("a review in words", site["review"] == "round 1: changes asked"
               and foot["review"] is None, (site["review"], foot["review"]))
            ck("changes asked is its own state", site["state"] == "changes asked", site["state"])
            ck("a ticket in the work, and its builder", by_title["Add the search box"]["state"] == "in progress"
               and by_title["Add the search box"]["who"] == "Builder for M2")
            res = by_title["Add the results page"]
            ck("a ticket that waits on another is blocked and says by what",
               res["state"] == "blocked" and res["blocked_by"] == [factory_mod.label(store.get_ticket(px, t4))],
               res)
            ck("a ticket nobody holds says so", by_title["Tidy the readme"]["who"] == "Not picked up yet"
               and by_title["Tidy the readme"]["state"] == "to do")
            ck("a merged ticket has no one working on it",
               by_title["Add the header"]["state"] == "merged" and by_title["Add the header"]["who"] is None)
            ck("the lead is the lead", by_title["Write the release notes"]["who"] == "Lead")
            ck("a ticket without a pull request has none", by_title["Tidy the readme"]["pr"] is None)
            ck("a folder of the crew's machine shows the repo",
               PATH not in json.dumps(a) and f"Fix links under {REPO}/docs" in by_title, list(by_title))

            print("== counts ==")
            c = a["counts"]
            ck("counts by state, whatever the state asked for",
               c == {"total": 11, "moving": 3, "to_do": 4, "in_progress": 1, "in_review": 1,
                     "changes_asked": 1, "blocked": 3, "merged": 1, "canceled": 2}, c)
            c2 = (await get("?state=merged")).json()["counts"]
            ck("the state does not change the counts", c2 == c, c2)
            c3 = (await get(f"?project={py}")).json()["counts"]
            ck("a project narrows the counts", c3["total"] == 2 and c3["to_do"] == 1 and c3["blocked"] == 1
               and c3["canceled"] == 0, c3)
            c4 = (await get(f"?project={px}&milestone={m2}")).json()["counts"]
            ck("a milestone narrows them again (canceled and blocked count)",
               c4["total"] == 3 and c4["in_progress"] == 1 and c4["blocked"] == 1 and c4["canceled"] == 1, c4)

            print("== filters ==")
            ck("a project", set(t["project"]["name"] for t in (await get(f"?project={py}")).json()["tickets"])
               == {"project-y"})
            ck("a milestone", sorted(t["title"] for t in (await get(f"?project={px}&milestone={m1}")).json()["tickets"])
               == ["Add the footer", "Add the sitemap"])
            for spelled in ("in review", "in-review", "in_review", "IN REVIEW"):
                ck(f"state {spelled!r}", refs(await get(f"?state={spelled.replace(' ', '%20')}")) == [foot["ref"]])
            mv = (await get("?state=moving")).json()
            ck("moving is in progress, in review and changes asked", mv["total"] == 3 and
               {t["state"] for t in mv["tickets"]} == {"in progress", "in review", "changes asked"}, mv["total"])
            can = (await get("?state=canceled")).json()
            ck("canceled shows only when asked for, and nothing is then hidden",
               sorted(t["title"] for t in can["tickets"]) == ["Drop the old theme", "Old idea"]
               and can["hidden_canceled"] == 0, can["total"])
            ck("text matches the title, any case", refs(await get("?q=ADD%20THE%20SITEMAP")) == [site["ref"]])
            tidy = by_title["Tidy the readme"]
            ck("text matches the ref", refs(await get(f"?q={tidy['ref']}")) == [tidy["ref"]], tidy["ref"])
            # the search reads the stored title (TR-1850): the folder finds the ticket, which shows the repo
            ck("text matches the stored title: the crew's folder finds the ticket, shown with the repo",
               [t["title"] for t in (await get("?q=alex/code")).json()["tickets"]] == [f"Fix links under {REPO}/docs"]
               and (await get("?q=example-org/docs-site/docs")).json()["tickets"] == [])
            ck("text with nothing matching gives an empty page and keeps the lists",
               (await get("?q=zzzz")).json()["tickets"] == [] and len((await get("?q=zzzz")).json()["projects"]) == 3)
            ck("filters combine", refs(await get(f"?project={px}&milestone={m1}&state=merged")) == [by_title["Add the header"]["ref"]])
            ck("blank filters are no filter", refs(await get("?state=&q=&project=&milestone=")) == refs(await get("")))

            print("== sorts and paging ==")
            old = (await get("?sort=old")).json()["tickets"]
            ck("oldest change first", old[0]["title"] == "Import the posts", old[0]["title"])
            ck("oldest change first, merged ones asked for",
               (await get("?sort=old&state=merged")).json()["tickets"][0]["title"] == "Add the header")
            byref = (await get("?sort=ref")).json()["tickets"]
            ck("by project, then the number in the ref",
               [t["project"]["name"] for t in byref] == sorted(t["project"]["name"] for t in byref))
            nums = [int(t["ref"].lstrip("T")) for t in byref if t["project"]["id"] == px]
            ck("the number in the ref is a number: T2 comes before T10", nums == sorted(nums) and nums[-1] == 10
               and len(nums) == 8 and nums.index(2) < nums.index(10), nums)
            opn = (await get("?sort=open&state=")).json()["tickets"] + (await get("?state=merged")).json()["tickets"]
            states = [t["state"] for t in opn]
            ck("open first: every merged ticket comes after every other one",
               "merged" in states and all(st == "merged" for st in states[states.index("merged"):]), states)
            newest = [t["title"] for t in (await get("")).json()["tickets"] if t["state"] != "merged"]
            ck("open first: newest change first within the open ones",
               [t["title"] for t in opn if t["state"] != "merged"] == newest)
            few = (await get("?sort=open&limit=3")).json()["tickets"]
            ck("open first: a small limit still takes open tickets before merged ones",
               all(t["state"] != "merged" for t in few), [t["state"] for t in few])
            merged_last = (await get(f"?sort=open&project={px}&milestone={m1}&limit=200&state=merged")).json()["tickets"]
            ck("merged tickets show when the state asks for them", [t["title"] for t in merged_last] == ["Add the header"])
            p1 = (await get("?limit=4")).json()
            p2 = (await get("?limit=4&offset=4")).json()
            p3 = (await get("?limit=4&offset=8")).json()
            ck("a page is the limit, with more to come", len(p1["tickets"]) == 4 and p1["more"] and p1["total"] == 10)
            ck("pages do not overlap and the last says there is no more",
               not set(refs_ := [t["ref"] + t["project"]["id"] for t in p1["tickets"]]) &
               set(t["ref"] + t["project"]["id"] for t in p2["tickets"]) and len(p3["tickets"]) == 2 and not p3["more"])

            print("== the lists to choose from ==")
            ck("the projects, the ones with tickets, with their counts",
               {p["name"]: p["count"] for p in a["projects"]} == {"project-x": 9, "project-y": 2, "project-z": 0},
               a["projects"])
            ck("the projects in the Projects page order: by status, then the latest change (all open, made z last)",
               [p["name"] for p in a["projects"]] == ["project-z", "project-y", "project-x"],
               [p["name"] for p in a["projects"]])
            ck("no project chosen: no milestones to choose (TR-1850)", a["milestones"] == [], a["milestones"])
            pxm = (await get(f"?project={px}")).json()["milestones"]
            ck("the chosen project's milestones, numbered", [(m["number"], m["name"], m["project"]) for m in pxm]
               == [("M1", "M1: pages", px), ("M2", "M2: search", px), ("M3", f"M3: the docs under {REPO}", px)], pxm)
            only = (await get(f"?project={py}")).json()
            ck("a project with no milestone has none to choose", only["milestones"] == [])

            print("== assignees (TR-1240) ==")
            ck("no ticket is assigned yet: every ticket says so, nobody to choose",
               all(t["assignee"] is None and t["assignee_raw"] is None for t in a["tickets"])
               and a["assignees"] == [], a["assignees"])
            ann = store.create_person("Ann Lee", "ann@example.com")
            bob = store.create_person("Bob Ray", "bob@example.com")
            store.update_ticket(t2, assignee_person_id=ann["id"])
            store.update_ticket(t3, assignee_person_id=ann["id"])
            store.update_ticket(t4, assignee_person_id=bob["id"])
            store.update_ticket(t7, assignee_person_id=bob["id"])           # canceled
            store.update_ticket(ty1, assignee_person_id=bob["id"])
            store.update_ticket(t9, assignee_raw="carol@elsewhere.example")  # nobody here
            r = await cx.post("/api/keys", json={"name": "ann-key", "scopes": ["admin"],
                                                 "person": {"email": "ann@example.com"}})
            ck("Ann gets a key", r.status_code == 201, r.text[:200])
            ann_h = {"Authorization": f"Bearer {r.json()['secret']}"}
            al = (await get("?limit=200")).json()
            byt = {t["title"]: t for t in al["tickets"]}
            ck("a ticket carries its assignee",
               byt["Add the footer"]["assignee"] == {"id": ann["id"], "name": "Ann Lee"}
               and byt["Add the footer"]["assignee_raw"] is None
               and byt["Add the search box"]["assignee"]["name"] == "Bob Ray", byt["Add the footer"])
            ck("an assignee nobody here matches shows as the source named them",
               byt["Tidy the readme"]["assignee"] is None
               and byt["Tidy the readme"]["assignee_raw"] == "carol@elsewhere.example", byt["Tidy the readme"])
            ck("the people to choose, by name, open tickets counted (canceled left out)",
               [(x["name"], x["count"]) for x in al["assignees"]] == [("Ann Lee", 2), ("Bob Ray", 2)],
               al["assignees"])
            ck("the root credential has no person", al["me"] is None, al["me"])
            ck("a project narrows the people to choose",
               [(x["name"], x["count"]) for x in (await get(f"?project={px}")).json()["assignees"]]
               == [("Ann Lee", 2), ("Bob Ray", 1)])
            ck("assignee: a person", sorted(t["title"] for t in (await get(f"?assignee={bob['id']}")).json()["tickets"])
               == ["Add the search box", "Export the posts"])
            ck("assignee: none is every ticket nobody here holds (a raw name counts as none)",
               "Tidy the readme" in [t["title"] for t in (await get("?assignee=none&limit=200")).json()["tickets"]]
               and all(t["assignee"] is None for t in (await get("?assignee=none&limit=200")).json()["tickets"]))
            c5 = (await get(f"?assignee={bob['id']}")).json()["counts"]
            ck("the assignee narrows the counts", c5["total"] == 2 and c5["canceled"] == 1 and c5["in_progress"] == 1, c5)
            ck("mine with no person is nothing", (await get("?assignee=mine")).json()["tickets"] == [])
            ck("an unknown person is nothing", (await get("?assignee=nobody")).json()["tickets"] == [])
            async with cx_(None) as plain:
                r = await plain.get("/api/factory/tickets?assignee=mine", headers=ann_h)
                mine = r.json()
            ck("mine is the caller's tickets, and the caller comes first in the list",
               sorted(t["title"] for t in mine["tickets"]) == ["Add the footer", "Add the sitemap"]
               and mine["me"] == ann["id"] and mine["assignees"][0]["id"] == ann["id"], r.text[:300])

            print("== a draft lists its tickets (TR-1832) ==")
            pd = project("project-d")
            ticket(pd, "In a draft")
            store.update_project(pd, status="draft")
            d = await get(f"?project={pd}")
            ck("a project being specced shows its tickets", d.status_code == 200
               and [t["title"] for t in d.json()["tickets"]] == ["In a draft"], d.text[:300])

            print("== bad requests ==")
            for q_, want in (("?state=nonsense", 400), ("?sort=random", 400), ("?limit=0", 400), ("?limit=201", 400),
                             ("?offset=-1", 400), ("?project=uc_nothing", 404),
                             (f"?project={pw}", 404)):
                ck(f"{q_} is {want}", (await get(q_)).status_code == want, (await get(q_)).status_code)

            print("== no internal names ==")
            r = await get("?limit=200&state=")
            text = r.text
            a = r.json()
            hits = [n for n in STATIONS + SESSIONS if n in text]
            ck("no station name and no session id", hits == [], hits)
            bad = [(p, k, s) for p, k, s in strings(a) if s[:1] in ("/", "~") and k not in ("url", "href")]
            ck("no value starts with / or ~ except a link", bad == [], bad)
            raw = [(p, s) for p, k, s in strings(a) if k not in ("state", "state_key", "id", "kind")
                   and re.search(r"\b(in_progress|ready_to_close|waiting_on_you|not_started|software_factory)\b", s)]
            ck("no raw stage or state key in a shown string", raw == [], raw)
            found = words.offenders_in(a, ("name", "title"))
            ck("the words list finds nothing", found == [], found)
            run = subprocess.run([sys.executable, "-m", "tares.words", "--skip", "name,title"],
                                 input=r.text, capture_output=True, text=True,
                                 env={**os.environ, "PYTHONPATH": ROOT})
            ck("python -m tares.words says 0 problems", run.stdout.strip() == "0 problems" and run.returncode == 0,
               run.stdout + run.stderr)
            ck("no em dash", "\u2014" not in text)

            print("== no projects, and a platform cell ==")
            for uid in (px, py, pz, pd):
                store.update_project(uid, status="paused")
                store.set_project_kind(uid, None)
            e = (await get("")).json()
            ck("no factory project: an empty list, nothing to choose",
               e["tickets"] == [] and e["projects"] == [] and e["total"] == 0 and e["counts"]["total"] == 0, e)
            for uid in (px, py, pz):
                store.set_project_kind(uid, "software_factory")

            print("== auth ==")
            async with cx_("wrong-token") as bad_cx:
                ck("a wrong token is refused", (await bad_cx.get("/api/factory/tickets")).status_code in (401, 403))


print("== the code under test ==")
ck("the module comes from this checkout", os.path.abspath(tares.__file__).startswith(ROOT), tares.__file__)
asyncio.run(main())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
