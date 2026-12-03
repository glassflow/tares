# Tares enterprise licence, see ee/LICENSE
"""The Crew page shows the crews of one person, or all of them, and opens each crew on its own (TR-1223, TR-1856).

Two people, each with a crew whose stations are called the same (crew-orchestrator, crew-reviewer, a
builder proj-build-m1): Ashish's orchestrator is working, Adam's crew ended an hour ago but for a builder
that went quiet. Now:

  - the page opens on the caller's crews, also for a person with no crew yet (TR-1859); the dropdown
    above the tabs (GET /api/factory/crew/people) lists "your crews", then every other person with a crew,
    and all crews counts them all; `?person=<id>` and `?person=all` choose;
  - a crew line comes from the crews table: its name, machine and when it was last active; a crew whose
    stations all ended is marked ended;
  - an opened crew has only its own members, each member names its crew, and the detail call with that
    crew opens that crew's station;
  - two crews with a builder of the same name each show only the ticket their own builder holds;
  - a quiet member may be marked ended by its crew's person or an admin, nobody else;
  - a person with two machines has two crews, and only then is the machine shown.

Run: .venv/bin/python ee/tests/test_crew_page_by_person.py
"""
import asyncio
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-crew-page-by-person-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-crew-page-by-person"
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


def ts(minutes_ago: float) -> str:
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def st_line(sid, station, role, machine, parent="", ago=30, project=""):
    o = {"type": "session_station", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
         "station": station, "role": role, "parent": parent, "factory_station": station,
         "factory_crew": "crew", "crew": "crew", "factory_machine": machine, "machine": machine}
    if project:
        o["tares_project"] = project
    return o


def say(sid, station, text, ago):
    return {"type": "assistant", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
            "factory_station": station, "message": {"role": "assistant", "content": text}}


def state(sid, s, ago):
    return {"type": "session_state", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago), "state": s,
            "reason": ""}


def nd(lines) -> str:
    return "\n".join(json.dumps(x) for x in lines) + "\n"


async def main():
    from tares.daemon import make_app
    app = make_app()
    root = {"Authorization": f"Bearer {TOKEN}"}
    mk = lambda h=None: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                          headers=h or root)
    nd_h = {"Content-Type": "application/x-ndjson"}
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with mk() as cx:
            keys, pid = {}, {}
            for who, name, scopes in (("ashish", "Ashish", ["admin", "ingest", "read"]),
                                      ("adam", "Adam", ["ingest", "read"]), ("bo", "Bo", ["read"])):
                r = await cx.post("/api/keys", json={"name": f"{who}-laptop", "scopes": scopes,
                                                     "person": {"email": f"{who}@example.com", "name": name}})
                keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
                pid[who] = r.json()["person"]["id"]
            # the key Adam's crew runs with (an orchestrator's assign is an admin write)
            r = await cx.post("/api/keys", json={"name": "adam-crew", "scopes": ["admin", "ingest", "read"],
                                                 "person": {"email": "adam@example.com", "name": "Adam"}})
            keys["adam-crew"] = {"Authorization": f"Bearer {r.json()['secret']}"}
            uid = (await cx.post("/api/projects", json={"name": "proj", "goal": "Build it",
                                                        "kind": "software_factory"})).json()["id"]
            for title in ("Ashish's ticket", "Adam's ticket", "Console ticket", "Remote ticket"):
                r = await cx.post(f"/api/projects/{uid}/tickets", json={"title": title})
                assert r.status_code < 300, r.text

        async def push(who, lines):
            async with mk(keys[who] if who else root) as cx:
                r = await cx.post("/ingest/claude_code", content=nd(lines), headers=nd_h)
                ck(f"{who}'s lines are taken in", r.status_code < 300, r.text)

        async def get(who, path, **params):
            async with mk(keys[who]) as cx:
                r = await cx.get(path, params=params)
                assert r.status_code == 200, (path, r.text)
                return r.json()

        await push("ashish", [st_line("a-o", "crew-orchestrator", "orchestrator", "ashish-mbp", ago=50),
                              say("a-o", "crew-orchestrator", "handing out work", 1), state("a-o", "working", 1),
                              st_line("a-r", "crew-reviewer", "reviewer", "ashish-mbp", ago=50),
                              say("a-r", "crew-reviewer", "reviewing", 3), state("a-r", "idle", 3)])
        await push("adam", [st_line("d-o", "crew-orchestrator", "orchestrator", "adam-mbp", ago=120),
                            say("d-o", "crew-orchestrator", "done for today", 60), state("d-o", "ended", 60),
                            st_line("d-r", "crew-reviewer", "reviewer", "adam-mbp", ago=120),
                            say("d-r", "crew-reviewer", "done", 60), state("d-r", "ended", 60)])
        # each orchestrator assigns its ticket to its builder, which has not started yet: the builders share a name
        for who, machine, ref in (("ashish", "ashish-mbp", "T1"), ("adam-crew", "adam-mbp", "T2")):
            hdr = {**keys[who], "X-Tares-Station": "crew-orchestrator", "X-Tares-Role": "orchestrator",
                   "X-Tares-Crew": "crew", "X-Tares-Machine": machine}
            async with mk(hdr) as cx:
                r = await cx.post(f"/api/projects/{uid}/tickets/{ref}/assign", json={"holder": "proj-build-m1"})
                ck(f"{who}'s orchestrator assigns {ref}", r.status_code == 200, r.text)
        await push("ashish", [st_line("a-b", "proj-build-m1", "builder", "ashish-mbp", "crew-orchestrator", ago=20),
                              say("a-b", "proj-build-m1", "building", 2), state("a-b", "working", 2)])
        await push("adam", [st_line("d-b", "proj-build-m1", "builder", "adam-mbp", "crew-orchestrator", ago=200),
                            say("d-b", "proj-build-m1", "building", 180), state("d-b", "working", 180)])
        # a builder of Adam's on a private project only Adam is on, quiet too: hidden from Ashish
        store.create_project("uc_vault", "Vault", goal="Keep it")
        store.set_project_kind("uc_vault", "software_factory")
        store.set_project_lead("uc_vault", pid["adam"])
        store.set_project_scope("uc_vault", "private")
        await push("adam", [st_line("d-v", "vault-build-m1", "builder", "adam-mbp", "crew-orchestrator", ago=200,
                                    project="uc_vault"),
                            say("d-v", "vault-build-m1", "building", 180), state("d-v", "working", 180)])
        for ref, sh in (("T1", "proj-build-m1"), ("T2", "proj-build-m1")):
            async with mk() as cx:
                r = await cx.post(f"/api/projects/{uid}/tickets/{ref}/stage", json={"stage": "doing"},
                                  headers={"X-Tares-Station": sh, "X-Tares-Role": "builder"})
                ck(f"{ref} is in the work", r.status_code == 200, r.text)
        held = {t["id"]: t for t in (store.tickets_held_in(c["id"], ["a-b", "d-b"]) for c in store.list_crews())
                for t in t}
        ck("each ticket names the crew and the session of the builder that holds it",
           sorted(t["holder_session"] for t in held.values()) == ["a-b", "d-b"], held)
        t1 = next(t["id"] for t in held.values() if t["holder_session"] == "a-b")
        before = store.ticket_holder(t1)
        async with mk() as cx:   # the console, with no crew and no machine of the orchestrator's
            r = await cx.post(f"/api/projects/{uid}/tickets/T1/assign", json={"holder": "proj-build-m1"})
        ck("a console reassign to the same builder keeps the crew and session the ticket names (review of TR-1856)",
           r.status_code == 200 and store.ticket_holder(t1) == before and before[1] == "a-b", (r.text[:200], before))
        adams_crew = next(c["id"] for c in store.list_crews() if c["machine"] == "adam-mbp")
        ashish_crew = next(c["id"] for c in store.list_crews() if c["machine"] == "ashish-mbp")
        tid = lambda ref: next(t["id"] for t in store.list_tickets(uid) if f"T{t['number']}" == ref)
        async with mk(keys["ashish"]) as cx:   # Ashish, from the console, gives a ticket to Adam's builder
            r = await cx.post(f"/api/projects/{uid}/tickets/T3/assign", json={"holder": "vault-build-m1"})
        ck("a console assign to another person's builder files it under that builder's crew, never the caller's",
           r.status_code == 200 and store.ticket_holder(tid("T3")) == (adams_crew, "d-v"), store.ticket_holder(tid("T3")))
        hdr = {**keys["ashish"], "X-Tares-Station": "crew-orchestrator", "X-Tares-Role": "orchestrator",
               "X-Tares-Crew": "crew"}
        async with mk(hdr) as cx:   # Ashish's orchestrator on a cell elsewhere: its plugin sends no machine
            r = await cx.post(f"/api/projects/{uid}/tickets/T4/assign", json={"holder": "proj-build-m1"})
        ck("an orchestrator's assign with no machine finds the person's only crew of that name",
           r.status_code == 200 and store.ticket_holder(tid("T4")) == (ashish_crew, "a-b"), store.ticket_holder(tid("T4")))
        d = await get("ashish", "/api/crew/proj-build-m1", crew=adams_crew)
        ck("a member's detail of Adam's builder lists Adam's ticket alone, not the same-named builder's of Ashish",
           [t["title"] for t in d["tickets"]] == ["Adam's ticket"], d["tickets"])

        page = await get("ashish", "/api/factory/crew")
        ck("the page opens on the caller's crews", page["person"] == pid["ashish"] and page["mine"] is True
           and [c["person"]["name"] for c in page["crews"]] == ["Ashish"] and page["crews"][0]["mine"], page["crews"])
        people = await get("ashish", "/api/factory/crew/people")
        ck("the dropdown: your crews, then every other person with a crew; a person with none is not listed",
           [(x["id"], x["name"], x["crews"], x["you"]) for x in people["people"]]
           == [(pid["ashish"], None, 1, True), (pid["adam"], "Adam", 1, False)] and people["crews_total"] == 2
           and people["person"] == pid["ashish"] and set(people) == {"person", "people", "crews_total", "rules_open", "now"},
           people)
        chosen = [(await get("ashish", "/api/factory/crew/people", person=x))["person"]
                  for x in ("all", pid["adam"], pid["bo"], "nobody")]
        ck("the dropdown chooses all crews or a listed person; anyone else falls back on the caller",
           chosen == ["all", pid["adam"], pid["ashish"], pid["ashish"]], chosen)
        bo_page, bo_people = await get("bo", "/api/factory/crew"), await get("bo", "/api/factory/crew/people")
        ck("a person with no crew yet opens on their own crews, empty: Your crews (0) (TR-1859)",
           bo_page["person"] == pid["bo"] and bo_page["mine"] is True and bo_page["crews"] == []
           and bo_page["crews_total"] == 2 and bo_people["person"] == pid["bo"]
           and bo_people["people"][0] == {"id": pid["bo"], "name": None, "crews": 0, "you": True}, (bo_page, bo_people))
        line = page["crews"][0]
        ck("a crew line is the crews table's: its name, machine and when it was last active, nothing more",
           set(line) == {"id", "person", "machine", "name", "mine", "machine_shown", "ended", "last_active",
                         "last_seen"} and line["machine"] == "ashish-mbp" and line["last_active"].startswith("Last active"),
           line)
        every = await get("ashish", "/api/factory/crew", person="all")
        ck("all crews: every crew, the running ones first, Adam's not ended while his builder is quiet",
           every["person"] == "all" and [c["person"]["name"] for c in every["crews"]] == ["Ashish", "Adam"]
           and not any(c["ended"] for c in every["crews"]), every["crews"])
        adams = await get("ashish", "/api/factory/crew", person=pid["adam"])
        ck("choosing a person shows only that person's crews",
           adams["person"] == pid["adam"] and [c["person"]["name"] for c in adams["crews"]] == ["Adam"], adams["crews"])
        mine_id, theirs_id = line["id"], adams["crews"][0]["id"]
        # Home's "Open in Crew" links /crew?member=<station>&crew=<id> (review of TR-1856)
        linked = await get("bo", "/api/factory/crew", crew=theirs_id, member="proj-build-m1")
        ck("a link to Adam's crew opens it for Bo: Adam's crews chosen, and that crew to open",
           linked["person"] == pid["adam"] and linked["open_crew"] == theirs_id
           and [c["id"] for c in linked["crews"]] == [theirs_id], linked)
        plain = await get("bo", "/api/factory/crew")
        ck("without the link Bo's page opens on his own crews, none yet, none to open (TR-1859)", plain["person"] == pid["bo"]
           and plain["crews"] == [] and plain["open_crew"] is None, (plain["person"], plain["open_crew"]))
        ck("and the dropdown follows the link the same way",
           (await get("bo", "/api/factory/crew/people", crew=theirs_id))["person"] == pid["adam"]
           and (await get("bo", "/api/factory/crew/autonomy", crew=theirs_id))["person"] == pid["adam"])
        mine = await get("ashish", f"/api/factory/crew/{mine_id}")
        theirs = await get("ashish", f"/api/factory/crew/{theirs_id}")
        ck("Ashish's crew runs: its own orchestrator is working",
           mine["summary"].startswith("Working") and mine["talk_to"]["state"] == "working", mine["summary"])
        ck("Adam's crew is not running: its own orchestrator ended",
           theirs["summary"] == "Not running" and theirs["talk_to"]["state"] == "ended", theirs["summary"])
        ck("each crew has only its own members",
           mine["reviewer"]["crew"] == mine_id and theirs["reviewer"]["crew"] == theirs_id
           and mine["talk_to"]["crew"] == mine_id, (mine["reviewer"], theirs["reviewer"]))
        mb = [b for g in mine["builders"] for b in g["members"]]
        tb = [b for g in theirs["builders"] for b in g["members"]]
        ck("two builders of the same name each say they work on their own crew's ticket",
           [b["doing"] for b in mb] == ["Working on Ashish's ticket"]
           and [b["ticket"]["title"] for b in tb] == ["Adam's ticket"] and tb[0]["state"] == "not heard", (mb, tb))
        ck("a member says nothing of what it does when that is only what its role does",
           [b["doing"] for b in tb] == [""], tb)
        ck("a quiet member says what it was last doing", tb[0]["state_text"].endswith(", last seen working"), tb)
        ck("an admin may mark another person's quiet member ended, and its crew, whose members are all quiet",
           tb[0]["can_end"] is True and theirs["all_quiet"] is True and theirs["can_end"] is True, theirs)
        ck("a station of a private project Ashish is not on is not shown to him", "vault-build-m1" not in json.dumps(theirs)
           and "Vault" not in json.dumps(theirs), theirs["builders"])
        as_adam = await get("adam", f"/api/factory/crew/{theirs_id}")
        as_bo = await get("bo", f"/api/factory/crew/{theirs_id}")
        ck("the crew's own person may too, and anyone else sees the quiet state with no button",
           all(b["can_end"] for g in as_adam["builders"] for b in g["members"]) and as_adam["can_end"]
           and [b["can_end"] for g in as_bo["builders"] for b in g["members"]] == [False]
           and as_bo["can_end"] is False
           and [b["state"] for g in as_bo["builders"] for b in g["members"]] == ["not heard"], as_bo)
        async with mk(keys["bo"]) as cx:
            r = await cx.post("/api/crew/proj-build-m1/end", params={"crew": theirs_id})
        ck("and the route refuses them", r.status_code == 403, r.text)
        async with mk(keys["bo"]) as cx:
            r = await cx.post(f"/api/factory/crew/{theirs_id}/end")
        ck("nor may they mark the crew ended", r.status_code == 403, r.text)
        async with mk(keys["adam"]) as cx:
            r = await cx.post("/api/crew/proj-build-m1/end", params={"crew": theirs_id}, json={"reason": "marked ended"})
        ck("Adam marks his quiet builder ended, and the answer is that station's row",
           r.status_code == 200 and r.json()["name"] == "proj-build-m1" and r.json()["state"] == "ended"
           and r.json()["crew_id"] == theirs_id, r.text[:300])
        every = await get("ashish", "/api/factory/crew", person="all")
        ck("his private builder still runs, quiet, so the crew is not ended",
           sorted((c["person"]["name"], c["ended"]) for c in every["crews"]) == [("Adam", False), ("Ashish", False)],
           every["crews"])
        async with mk(keys["ashish"]) as cx:
            r = await cx.post(f"/api/factory/crew/{theirs_id}/end")
        ck("Ashish, an admin, marks the crew ended: the station he does not see is ended too (review of TR-1856)",
           r.status_code == 200 and (store.session_state("d-v") or {}).get("state") == "ended"
           and "vault-build-m1" not in r.text, r.text[:300])
        every = await get("ashish", "/api/factory/crew", person="all")
        async with mk(keys["ashish"]) as cx:   # Adam's crew has ended: a console reassign to the shared name
            r = await cx.post(f"/api/projects/{uid}/tickets/T3/assign", json={"holder": "proj-build-m1"})
        ck("a console reassign to a name an ended crew also ran goes to the crew still running (review)",
           r.status_code == 200 and store.ticket_holder(tid("T3")) == (ashish_crew, "a-b"), store.ticket_holder(tid("T3")))
        from sqlalchemy import text as sql_text
        with store.sessions_db.begin() as c:   # as if it ended before the mark existed
            c.execute(sql_text("UPDATE crews SET ended_at = NULL WHERE id = :c"), {"c": theirs_id})
        async with mk(keys["adam"]) as cx:
            r = await cx.post(f"/api/factory/crew/{theirs_id}/end")
        ck("Mark crew as ended on a crew with nothing running but no mark gives it the mark, not 409",
           r.status_code == 200 and r.json()["ended"] is True, r.text[:200])
        ck("his crew is ended at once, and goes after the running ones",
           [(c["person"]["name"], c["ended"]) for c in every["crews"]] == [("Ashish", False), ("Adam", True)],
           every["crews"])
        page = await get("adam", "/api/factory/crew")
        people = await get("adam", "/api/factory/crew/people")
        ck("Adam's page opens on his own crews, and lists Ashish as another person",
           page["person"] == pid["adam"] and [c["person"]["name"] for c in page["crews"]] == ["Adam"]
           and [x["name"] for x in people["people"]] == [None, "Ashish"], people["people"])

        # the Autonomy tab (TR-1859): the chosen person's settings, read from the settings alone
        au = {who: await get(who, "/api/factory/crew/autonomy") for who in ("ashish", "adam", "bo")}
        ck("on Your crews each person sees their own, which a key that may write changes",
           [(au[w]["whose"], au[w]["person"], au[w]["can_change"]) for w in ("ashish", "adam", "bo")]
           == [("mine", pid["ashish"], True), ("mine", pid["adam"], True), ("mine", pid["bo"], False)]
           and au["bo"]["read_only"] == "Your key can look but not change these.", au)
        # a fresh cell: the team set no autonomy, which is no limit (second review of TR-1859)
        ck("the team set no autonomy: no team line, nothing locked",
           au["adam"]["team_line"] is None and au["adam"]["locked"] == {"merge_on_its_own": None, "second_check_off": None}, au["adam"])
        async with mk(keys["adam"]) as cx:
            r = await cx.put("/api/crew/settings", json={"autonomy": "L4-ship"})
        ck("so Adam's own may merge on its own", r.status_code == 200
           and (await get("adam", "/api/factory/crew/autonomy"))["how_far"]["value"] == "L4-ship", r.text)
        fresh = await get("ashish", "/api/factory/crew/autonomy", person="all")
        ck("on All crews neither choice is picked while the team set none", fresh["how_far"]["value"] is None, fresh["how_far"])
        async with mk(keys["ashish"]) as cx:
            r = await cx.put("/api/crew/settings/team", json={"autonomy": "L3-review"})
        team_now = await get("ashish", "/api/factory/crew/autonomy", person="all")
        held = await get("adam", "/api/factory/crew/autonomy")
        ck("picking You approve each merge there saves the ceiling, and Adam's own is then held to it, locked",
           r.status_code == 200 and json.loads(store.get_setting("crew_settings"))["autonomy"] == "L3-review"
           and team_now["how_far"]["value"] == "L3-review" and held["how_far"]["value"] == "L3-review"
           and held["locked"]["merge_on_its_own"] == "The team requires you to approve each merge."
           and held["team_line"] == "The team allows up to merge. Yours can be stricter, not looser.", (team_now["how_far"], held))
        async with mk(keys["ashish"]) as cx:
            r = await cx.put("/api/crew/settings/team", json={"clear": ["autonomy"]})
        ck("and cleared again, it is no limit once more", r.status_code == 200
           and (await get("adam", "/api/factory/crew/autonomy"))["locked"]["merge_on_its_own"] is None, r.text)
        async with mk(keys["adam"]) as cx:
            r = await cx.put("/api/crew/settings", json={"challenger": True, "builders_max": 2})
        ck("Adam saves his own, for all his crews", r.status_code == 200, r.text)
        theirs_au = await get("ashish", "/api/factory/crew/autonomy", person=pid["adam"])
        ck("another person's: theirs, by name, read only",
           theirs_au["whose"] == "person" and theirs_au["title"] == "Adam's autonomy"
           and theirs_au["challenger"] is True and theirs_au["builders_max"] == 2
           and theirs_au["can_change"] is False and theirs_au["read_only"] == "Only Adam can change these."
           and theirs_au["team_line"] is None, theirs_au)
        ck("and Ashish's own are untouched", (await get("ashish", "/api/factory/crew/autonomy"))["challenger"] is False)
        team_ashish = await get("ashish", "/api/factory/crew/autonomy", person="all")
        team_adam = await get("adam", "/api/factory/crew/autonomy", person="all")
        ck("All crews: the team's ceiling, which only an admin changes",
           team_ashish["whose"] == team_adam["whose"] == "team" and team_ashish["can_change"] is True
           and team_adam["can_change"] is False and team_adam["read_only"] == "Only an admin can change these."
           and team_ashish["team_line"] is None, (team_ashish, team_adam))
        async with mk(keys["adam"]) as cx:
            r = await cx.put("/api/crew/settings/team", json={"autonomy": "L4-ship"})
        ck("a person who is no admin cannot save the team's ceiling", r.status_code == 403, r.text)
        async with mk(keys["ashish"]) as cx:
            r = await cx.put("/api/crew/settings/team", json={"challenger": True})
            r2 = await cx.put("/api/crew/settings", json={"challenger": False})
        ck("Ashish, an admin, turns the team's second check on; then no person may turn theirs off",
           r.status_code == 200 and r2.status_code == 400 and "looser" in r2.text, (r.text, r2.text))
        ck("every crew is held to it", (await get("bo", "/api/factory/crew/autonomy"))["challenger"] is True)
        held = await get("bo", "/api/factory/crew/autonomy")
        ck("and the second check is locked on, with why, while merging on its own is not yet",
           held["locked"] == {"merge_on_its_own": None, "second_check_off": "The team requires the second check."}, held["locked"])
        async with mk(keys["ashish"]) as cx:
            r = await cx.put("/api/crew/settings/team", json={"autonomy": "L3-review"})
        held = await get("adam", "/api/factory/crew/autonomy")
        ck("the team has each merge approved again: merging on its own is locked too",
           r.status_code == 200 and held["locked"]["merge_on_its_own"] == "The team requires you to approve each merge.", held)
        ck("the team's own view and another person's lock nothing: they are not the caller's own",
           (await get("ashish", "/api/factory/crew/autonomy", person="all"))["locked"] == {"merge_on_its_own": None, "second_check_off": None}
           and (await get("ashish", "/api/factory/crew/autonomy", person=pid["adam"]))["locked"]["second_check_off"] is None)
        # the tab and the dropdown choose the person by one rule (review of TR-1859)
        for asked in ("", "all", pid["adam"], pid["bo"], "nobody", "local"):
            d = await get("ashish", "/api/factory/crew/people", person=asked)
            a = await get("ashish", "/api/factory/crew/autonomy", person=asked)
            ck(f"person={asked or '(none)'}: the Autonomy tab shows whom the dropdown shows", a["person"] == d["person"], (a["person"], d["person"]))
        async with mk() as cx:
            r_people, r_page = await cx.get("/api/factory/crew/people"), await cx.get("/api/factory/crew")
            r = await cx.get("/api/factory/crew/autonomy")
        ck("the cell's own credential on a cell with people is no person: the dropdown and the Crew tab open on All crews",
           r_people.json()["person"] == "all" and r_page.json()["person"] == "all" and r_page.json()["mine"] is False,
           (r_people.json()["person"], r_page.json()["person"]))
        ck("the cell's own credential on a cell with people sees the team's ceiling, not 'Your autonomy'",
           r.json()["whose"] == "team" and r.json()["title"] == "The team's ceiling" and r.json()["can_change"] is True, r.text)

        # the cell's own crew (the system credential's lines are filed under `local`), and a key that is
        # bound to nobody: on a cell of several people it is nobody, not `local` (review of TR-1856)
        await push(None, [st_line("l-o", "crew-orchestrator", "orchestrator", "", ago=150), state("l-o", "working", 140)])
        local_crew = next(c["id"] for c in store.list_crews() if c["person_id"] == "local")
        async with mk() as cx:
            r = await cx.post("/api/keys", json={"name": "unbound", "scopes": ["ingest", "read"]})
            unbound = {"Authorization": f"Bearer {r.json()['secret']}"}
        async with mk(unbound) as cx:
            codes = [(await cx.post("/api/crew/crew-orchestrator/end", params=p)).status_code
                     for p in ({"crew": local_crew}, {})]
            codes.append((await cx.post(f"/api/factory/crew/{local_crew}/end")).status_code)
        linked = await get("ashish", "/api/factory/crew", crew=local_crew)
        ck("a link to the cell's own crew, whose person is not listed, opens every crew and that one",
           linked["person"] == "all" and linked["open_crew"] == local_crew, (linked["person"], linked["open_crew"]))
        ck("an ingest key with no person ends nothing of local's crew: 403 on each end route",
           codes == [403, 403, 403] and (store.session_state("l-o") or {}).get("state") == "working", codes)

        d = await get("ashish", "/api/crew/crew-orchestrator", crew=theirs_id)
        ck("the detail call with a member's crew opens that crew's station",
           d["crew_id"] == theirs_id and d["session"] == "d-o", (d.get("crew_id"), d.get("session")))

        await push("ashish", [st_line("a2-o", "crew-orchestrator", "orchestrator", "ashish-studio", ago=10),
                              say("a2-o", "crew-orchestrator", "second machine", 1), state("a2-o", "working", 1)])
        page = await get("ashish", "/api/factory/crew", person="all")
        rows = [(c["person"]["name"], c["machine"], c["machine_shown"]) for c in page["crews"]]
        ck("a second machine is a second crew of the same person, and then the machine is shown",
           sorted(r for r in rows if r[0] == "Ashish") == [("Ashish", "ashish-mbp", True), ("Ashish", "ashish-studio", True)]
           and ("Adam", "adam-mbp", False) in rows, rows)
        page = await get("ashish", "/api/factory/crew")
        people = await get("ashish", "/api/factory/crew/people")
        ck("and the dropdown counts both", people["people"][0]["crews"] == 2 and len(page["crews"]) == 2, people["people"])

        # a person row whose name is empty (the console never writes one, an older cell may hold one)
        from sqlalchemy import update
        from tares.session_store.tables import people as people_table
        with store.sessions_db.begin() as conn:
            conn.execute(update(people_table).where(people_table.c.id == pid["adam"]).values(name=""))
        nameless = await get("ashish", "/api/factory/crew/autonomy", person=pid["adam"])
        ck("a person with no name has sentences of their own",
           (nameless["title"], nameless["lead"], nameless["read_only"])
           == ("Their autonomy", "These apply to all their crews.", "Only they can change these."), nameless)

        # Adam's crew on a second machine: its orchestrator's newest session linked Proj (Ashish sees it), then
        # Vault (he does not): it worked in a project he sees, so it stays, with nothing of Vault (review)
        await push("adam", [st_line("e-o", "crew-orchestrator", "orchestrator", "adam-box", ago=15),
                            say("e-o", "crew-orchestrator", "handing out work", 2), state("e-o", "working", 2)])
        store.link_session(uid, "e-o", None)
        store.link_session("uc_vault", "e-o", None)
        box = next(c["id"] for c in store.list_crews() if c["machine"] == "adam-box")
        boxed = await get("ashish", f"/api/factory/crew/{box}")
        ck("an orchestrator whose newest session also worked in a private project stays listed, naming none of it",
           boxed["talk_to"] is not None and boxed["summary"] != "Not started"
           and "Vault" not in json.dumps(boxed) and "uc_vault" not in json.dumps(boxed), boxed)
        mine_box = await get("adam", f"/api/factory/crew/{box}")
        ck("its own person, on the project, sees it the same", mine_box["talk_to"] is not None, mine_box["summary"])

        # Adam's builder's session also worked in Vault, which Bo is not on: his fold of it blanks the
        # session, and still lists only that crew's station's tickets (review of TR-1856)
        store.link_session(uid, "d-b", None)
        store.link_session("uc_vault", "d-b", None)
        fold = await get("bo", "/api/crew/proj-build-m1", crew=adams_crew)
        ck("Bo's fold of Adam's builder has no session, and no ticket of Ashish's same-named builder",
           fold.get("session") is None and "Ashish's ticket" not in json.dumps(fold["tickets"])
           and [t["title"] for t in fold["tickets"]] == ["Adam's ticket"], (fold.get("session"), fold["tickets"]))

    print(f"{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
