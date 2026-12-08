"""The factory Crew page (TR-736, TR-1856, TR-1859): GET /api/factory/crew, the opened crew
(GET /api/factory/crew/{crew_id}), the person dropdown (GET /api/factory/crew/people), the Autonomy tab
(GET /api/factory/crew/autonomy) and the Rules tab (GET /api/factory/crew/rules).

Who is on the crew by role, each member's state in words, the builders on the crew now grouped by
project (no finished builder, helpers counted under their builder), a quiet member's last state, the
Autonomy tab's controls and words, the pacing sentence, the plan with the share of each project, the rule proposals
and no standup (the Standup tab's, TR-1858), plus the cases that must not break the page: nothing started, a station never heard
from, text with markup in it. The body is checked against tares/words.py. The Crew page has no
questions of its own: Home answers them (TR-1856).

Run: .venv/bin/python tests/test_factory_crew_page.py
"""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-factory-crew-page-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-crew-page"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

import tares.mcp_factory as mf
import tares.mcp_server as m
from session_helpers import seed_usage, wait_usage_ready
from tares import factory_home, words
from tares.screens import factory_crew as fc

P = F = 0

MEMBER_KEYS = {"station", "role_label", "state", "state_text", "doing", "heard", "memory_pct",
               "memory_text", "helpers", "crew", "runtime", "runtime_text", "usage_text", "stopped", "can_end",
               "ticket"}
LINE_KEYS = {"id", "person", "machine", "name", "mine", "machine_shown", "ended", "last_active", "last_seen"}
# the orchestrator's assign: its station, and what the machine header says (a cell with no licence keeps no
# machine, so any name finds the crew)
ORCH = {"X-Tares-Station": "crew-orchestrator", "X-Tares-Role": "orchestrator"}
MACHINE = {**ORCH, "X-Tares-Machine": "mac"}


async def opened(cx, headers=None) -> dict:
    """The Crew tab with its first crew opened: the crew line's fields and its members, as one dict, the
    way the page shows the crew it opens; the tab's own keys stay as they are. No crew: the tab alone."""
    r = await cx.get("/api/factory/crew", headers=headers or {})
    assert r.status_code == 200, r.text
    a = r.json()
    if not a["crews"]:
        return {**a, "summary": "Not started", "talk_to": None, "reviewer": None, "releaser": None, "builders": []}
    r = await cx.get(f"/api/factory/crew/{a['crews'][0]['id']}", headers=headers or {})
    assert r.status_code == 200, r.text
    return {**a, **r.json(), "line": a["crews"][0]}


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def ts(seconds_ago: float) -> str:
    t = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def st_line(sid, station, role, parent="", project="", ago=3600):
    o = {"type": "session_station", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
         "station": station, "role": role, "parent": parent, "factory_station": station}
    if project:
        o["tares_project"] = project
    return o


def state(sid, s, ago, reason=""):
    return {"type": "session_state", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
            "state": s, "reason": reason}


def context(sid, pct, ago=5):
    return {"type": "session_status", "sessionId": sid, "timestamp": ts(ago),
            "status": {"session_id": sid, "context_window": {
                "context_window_size": 200000, "used_percentage": pct,
                "current_usage": {"input_tokens": 2, "output_tokens": 40,
                                  "cache_creation_input_tokens": 300, "cache_read_input_tokens": 90000}}}}


def reply(sid, mid, ago, project="", text="ok"):
    o = {"type": "assistant", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
         "message": {"id": mid, "role": "assistant", "model": "claude-opus-5-5", "content": text,
                     "usage": {"input_tokens": 2, "output_tokens": 10,
                               "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 50000,
                               "cache_creation": {"ephemeral_1h_input_tokens": 0,
                                                  "ephemeral_5m_input_tokens": 1000}}}}
    if project:
        o["tares_project"] = project
    return o


def plan_line(session_pct, weekly_pct):
    now = datetime.now(timezone.utc)
    return {"type": "claude_plan", "timestamp": ts(1), "usage_report": {
        "session": {"total_cost_usd": 0},
        "rate_limits": {"limits": [
            {"kind": "session", "group": "session", "percent": session_pct, "scope": None,
             "resets_at": (now + timedelta(hours=2)).isoformat(), "severity": "normal",
             "is_active": True},
            {"kind": "weekly_all", "group": "weekly", "percent": weekly_pct, "scope": None,
             "resets_at": (now + timedelta(days=2)).isoformat(), "severity": "normal",
             "is_active": False}],
            "extra_usage": {"is_enabled": False, "monthly_limit": None}}}}


def fc_state(store, session):
    """The state a session reported, as stored."""
    return (store.session_state(session) or {}).get("state")


def units():
    print("== the helpers ==")
    ck("a cost in dollars, or under one", [fc._cost(12.4), fc._cost(0.2), fc._cost(None), fc._cost("x")]
       == ["$12 at API prices", "under $1 at API prices", "", ""], fc._cost(12.4))
    a = fc._autonomy({"autonomy": None, "releaser": None})
    ck("autonomy: nothing set is L3, releases wait, 3 builders, no second check, pacing off", a == {
        "how_far": {"value": "L3-review", "releases": True}, "release_profile": False,
        "releases_text": "Releases wait for you.", "builders_max": 3, "builders_text": "Up to 3 builders at once",
        "challenger": False, "pace": False,
        "pace_text": "Pacing is off. The crew keeps starting builders whatever the plan has left."}, a)
    a = fc._autonomy({"autonomy": "L4-ship", "releaser": False, "builders_max": 4, "challenger": True, "pace": True})
    ck("autonomy: L4 with no releaser, 4 builders, the second check, pacing on in words that read no plan",
       a["how_far"] == {"value": "L4-ship", "releases": False} and a["releases_text"] == "No releases."
       and a["builders_text"] == "Up to 4 builders at once" and a["challenger"] is True
       and a["pace_text"] == "Pacing is on. The crew slows down before the plan's limits.", a)
    ck("autonomy: a release profile gives the Releases switch its Settings words; one builder; a junk limit is 3",
       fc._autonomy({"release_profile": "milestone", "releaser": True})["releases_text"]
       == "The crew may ship a finished milestone when you say so."
       and fc._autonomy({"release_profile": "milestone", "releaser": False})["releases_text"]
       == "The crew does not ship. Merged work waits."
       and fc._autonomy({"builders_max": 1})["builders_text"] == "Up to 1 builder at once"
       and fc._autonomy({"builders_max": "x"})["builders_max"] == 3
       and fc._autonomy({"builders_max": True})["builders_max"] == 3)
    now = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
    ck("no pacing sentence while pacing is off or the plan has room",
       fc._pacing({"on": False, "level": 1}, now) is None and fc._pacing({"on": True, "level": 0}, now) is None
       and fc._pacing(None, now) is None)
    ck("pacing, slow", fc._pacing({"on": True, "level": 1, "session_pct": 86, "weekly_pct": 61,
                                   "until": "2026-11-02T21:50:00Z"}, now) ==
       "Pacing: the 5-hour window is at 86%, so no new builder starts until 21:50.")
    ck("pacing, hold with both limits and no end time",
       fc._pacing({"on": True, "level": 2, "session_pct": 96, "weekly_pct": 91, "until": None}, now) ==
       "Pacing: the 5-hour window is at 96% and this week's limit is at 91%, so builders finish their "
       "step and wait, and no new builder starts.")


async def main():
    from tares.daemon import make_app
    app = make_app()
    m.TARESD = mf.TARESD = "http://t"
    mk = lambda timeout=10: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                   headers={"Authorization": f"Bearer {TOKEN}"})
    m._cx = mf._cx = mk
    store = app.state.store

    async def ingest(cx, lines):
        r = await cx.post("/ingest/claude_code", content="\n".join(json.dumps(x) for x in lines) + "\n",
                          headers={"Content-Type": "application/x-ndjson"})
        assert r.status_code < 300, r.text
        factory_home.clear_cache()   # the page is kept 5 s (TR-1630)

    async def page(cx):
        return await opened(cx)

    async def rules(cx):
        r = await cx.get("/api/factory/crew/rules")
        assert r.status_code == 200, r.text
        return r.json()

    def clean(label, body):
        found = words.offenders_in(body, ("name", "doing", "text"))
        ck(label + ": no forbidden word or dash outside the names and the crew's own words", found == [], found)

    async with app.router.lifespan_context(app):
        async with mk() as cx:
            print("== a cell where the crew never started ==")
            r = await cx.get("/api/factory/crew")
            a = r.json()
            ck("the page answers", r.status_code == 200, r.text)
            ck("every key of the shape", set(a) == {"person", "mine", "crews_total", "crews", "open_crew", "rules_open",
               "pacing", "plan", "now"}, sorted(a))
            p = (await cx.get("/api/factory/crew/people")).json()
            ck("no crew yet: the cell's own person is the viewer, with none, and the page opens on their crews (TR-1859)",
               a["crews"] == [] and a["crews_total"] == 0 and a["person"] == "local" and a["mine"] is True
               and p["person"] == "local"
               and p["people"] == [{"id": "local", "name": None, "crews": 0, "you": True}], (a, p))
            ck("no pacing, no rules, and no plan section for a person with no crew (TR-1857)",
               a["pacing"] is None and a["rules_open"] == 0 and (await rules(cx))["rule_proposals"] == []
               and a["plan"] is None, a["plan"])
            au = (await cx.get("/api/factory/crew/autonomy")).json()
            ck("the Autonomy tab: the cell's own person's settings are the cell's, changed here, no team line",
               au["whose"] == "mine" and au["person"] == "local" and au["title"] == "Your autonomy"
               and au["team_line"] is None and au["can_change"] is True and au["read_only"] is None
               and au["how_far"] == {"value": "L3-review", "releases": True}
               and au["releases_text"] == "Releases wait for you.", au)
            team = (await cx.get("/api/factory/crew/autonomy", params={"person": "all"})).json()
            ck("all crews: the team's ceiling, which the cell's own credential may change",
               team["whose"] == "team" and team["person"] == "all" and team["title"] == "The team's ceiling"
               and team["can_change"] is True and team["read_only"] is None, team)
            clean("an empty cell", a)
            clean("the Autonomy tab", au)
            clean("the team's ceiling", team)

            print("== a crew at work ==")
            px = json.loads(await m.create_project("project-x", "Ship the docs site"))["id"]
            await mf.write_milestone("M1: first pages", project="project-x")
            for t in ("Home page", "Footer", "Search box", "Search index"):
                await m.write_ticket(t, milestone="M1: first pages", project="project-x",
                                     repo="example-org/docs-site")
            py = json.loads(await m.create_project("project-y", "Move the blog"))["id"]
            await m.write_ticket("Export", project="project-y")
            pd = json.loads(await m.create_project("project-d", "Old work"))["id"]
            await m.write_ticket("Old", project="project-d")
            for p in (px, py, pd):
                await cx.post(f"/api/projects/{p}/handover",
                              json={"repos": [{"path": "/w/docs-site", "name": "example-org/docs-site"}]})
            for n in ("T1",):
                assert (await cx.post(f"/api/projects/{pd}/tickets/{n}/stage",
                                      json={"stage": "merged"})).status_code == 200
            assert (await cx.post(f"/api/projects/{pd}/finish", json={"words": "done"})).status_code == 200
            assert (await cx.post(f"/api/projects/{px}/tickets/T1/stage",
                                  json={"stage": "merged"})).status_code == 200
            sh = {"X-Tares-Station": "project-x-build-m1", "X-Tares-Role": "builder"}
            # the orchestrator's crew is on the cell before it assigns: its own session reported first
            store.resolve_crew("crew", "local", "", datetime.now(timezone.utc) - timedelta(hours=2))
            await cx.post(f"/api/projects/{px}/tickets/T2/assign", json={"holder": "project-x-build-m1"},
                          headers=MACHINE)
            assert (await cx.post(f"/api/projects/{px}/tickets/T2/stage", json={"stage": "doing"},
                                  headers=sh)).status_code == 200
            # an orchestrator's assign that names no machine (an older plugin, a remote cell) finds the
            # person's only crew of that name (review of TR-1856)
            await cx.post(f"/api/projects/{px}/tickets/T3/assign", json={"holder": "project-x-build-m2"},
                          headers=ORCH)
            assert (await cx.post(f"/api/projects/{px}/tickets/T3/stage", json={"stage": "doing"},
                                  headers={"X-Tares-Station": "project-x-build-m2",
                                           "X-Tares-Role": "builder"})).status_code == 200
            assert (await cx.post(f"/api/projects/{px}/tickets/T3/stage", json={"stage": "review"},
                                  headers={"X-Tares-Station": "project-x-build-m2",
                                           "X-Tares-Role": "builder"})).status_code == 200
            # the PR the review waits on, as the builder's review records it (the number read from the url)
            t3 = store.get_ticket(px, "T3")
            store.update_ticket(t3["id"], pr={"url": "https://github.com/example-org/docs-site/pull/41",
                                              "repo": "example-org/docs-site"})
            await ingest(cx, [
                st_line("o1", "crew-orchestrator", "orchestrator"), state("o1", "working", 12),
                context("o1", 82), reply("o1", "o-1", 30),
                st_line("r1", "crew-reviewer", "reviewer"), state("r1", "idle", 70),
                context("r1", 41),
                st_line("l1", "crew-releaser", "releaser"), state("l1", "idle", 7200),
                st_line("b1", "project-x-build-m1", "builder", "crew-orchestrator", project=px),
                state("b1", "working", 20), context("b1", 58), reply("b1", "m1", 30, px),
                reply("b1", "m2", 25, px, "Reading <script>alert(1)</script> & more"),
                st_line("h1", "project-x-build-m1-lint", "helper", "project-x-build-m1", project=px),
                state("h1", "working", 10),
                st_line("h2", "project-x-build-m1-old", "helper", "project-x-build-m1", project=px),
                state("h2", "ended", 100),
                st_line("b2", "project-x-build-m2", "builder", "crew-orchestrator", project=px),
                state("b2", "idle", 480), context("b2", 63),
                st_line("b3", "project-x-build-old", "builder", "crew-orchestrator", project=px),
                state("b3", "ended", 86400),
                st_line("b4", "project-d-build-m1", "builder", "crew-orchestrator", project=pd),
                state("b4", "ended", 172800),
                st_line("b5", "project-y-build-m1", "builder", "crew-orchestrator", project=py, ago=7200),
                state("b5", "working", 7200), context("b5", 88),
                plan_line(1, 11),
            ])
            a = await page(cx)
            print("   ", json.dumps(a)[:300])
            t, rv, rl = a["talk_to"], a["reviewer"], a["releaser"]
            line = a["line"]
            ck("one crew line, the cell's own, from the crews table: its name and when it was last active",
               len(a["crews"]) == 1 and set(line) == LINE_KEYS and line["mine"] is True and line["ended"] is False
               and line["name"] == "crew" and line["last_active"].startswith("Last active ")
               and a["person"] == "local" and (await cx.get("/api/factory/crew/people")).json()["people"][0]["crews"] == 1,
               a["crews"])
            ck("the orchestrator: role, working, with its memory", t["role_label"] == "Orchestrator"
               and t["state"] == "working" and t["state_text"] == "Working" and t["memory_pct"] == 82
               and t["memory_text"] == "Memory 82% full" and t["helpers"] == 0, t)
            ck("heard is to the second under a minute", t["heard"].endswith(" seconds ago"), t["heard"])
            ck("the summary says the lead works and when it was heard",
               a["summary"].startswith("Working, last heard ") and a["summary"].endswith(" ago"), a["summary"])
            ck("the reviewer: idle for a minute",
               rv["role_label"] == "Reviewer" and rv["state"] == "idle" and rv["state_text"] == "Idle for 1 minute"
               and rv["memory_text"] == "Memory 41% full", rv)
            ck("the releaser: shown while the setting is not off, with no memory reading",
               rl["role_label"] == "Releaser" and rl["state_text"] == "Idle for 2 hours"
               and rl["memory_pct"] is None and rl["memory_text"] is None, rl)
            ck("every member has exactly the shared keys and no version",
               all(set(x) == MEMBER_KEYS for x in [t, rv, rl] + [b for g in a["builders"] for b in g["members"]])
               and "claude_version" not in json.dumps(a), "")
            groups = {g["project"]["name"]: g for g in a["builders"]}
            ck("builders are grouped by project, in order of name, no ended builder",
               [g["project"]["name"] for g in a["builders"]] == ["project-x", "project-y"]
               and "project-d" not in groups and groups["project-x"]["project"]["id"] == px,
               [g["project"]["name"] for g in a["builders"]])
            xs = {b["station"]: b for b in groups["project-x"]["members"]}
            ck("a project's builders: working, waiting for the review; helpers counted not listed",
               sorted(xs) == ["project-x-build-m1", "project-x-build-m2"]
               and xs["project-x-build-m1"]["state"] == "working" and xs["project-x-build-m1"]["helpers"] == 1
               and xs["project-x-build-m1"]["doing"] == "Working on Footer"
               and xs["project-x-build-m1"]["role_label"] == "Builder", xs)
            b2 = xs["project-x-build-m2"]
            ck("an idle builder with a ticket in review says what it waits for",
               b2["state"] == "idle" and b2["state_text"] == "Idle for 8 minutes"
               and b2["doing"] == "Waiting for the review of Search box" and b2["memory_pct"] == 63, b2)
            ck("a working builder's ticket: its ref, title, stage, its page and the repo, no PR yet (TR-1899)",
               xs["project-x-build-m1"]["ticket"] == {"ref": "T2", "title": "Footer", "stage": "doing",
                                                      "href": f"/projects/{px}/tickets/T2",
                                                      "repo": "example-org/docs-site", "pr": None},
               xs["project-x-build-m1"]["ticket"])
            ck("a ticket in review carries its PR, the number read from the url",
               b2["ticket"] is not None and b2["ticket"]["ref"] == "T3" and b2["ticket"]["stage"] == "review"
               and b2["ticket"]["pr"] == {"number": 41, "url": "https://github.com/example-org/docs-site/pull/41"},
               b2["ticket"])
            ck("the leads hold no ticket on the page", t["ticket"] is None and rv["ticket"] is None and rl["ticket"] is None,
               [t["ticket"], rv["ticket"], rl["ticket"]])
            bad = {"stage": "review", "title": "x", "project": px, "number": 9, "id": "t9",
                   "pr": {"url": "javascript:alert(1)//pull/7", "number": 7}}
            ck("a PR url that is not a web address never reaches the page, the number stays",
               fc._held_ticket([bad])["pr"] == {"number": 7, "url": None}, fc._held_ticket([bad]))
            ck("nor is a number read out of one", fc._held_ticket([{**bad, "pr": {"url": "javascript://x/pull/7"}}])["pr"] is None)
            ck("a finished builder is not read or shown (TR-1856)", "project-x-build-old" not in json.dumps(a), "")
            y = groups["project-y"]["members"][0]
            ck("a builder not heard from for two hours is 'not heard', and says what it was last doing",
               y["state"] == "not heard" and y["state_text"] == "Not heard from in 2 hours, last seen working"
               and y["memory_text"] == "Memory 88% full" and y["can_end"] is True, y)
            ck("the members that are heard from cannot be marked ended",
               not any(m["can_end"] for m in (t, rv, rl, b2)) and a["all_quiet"] is False
               and a["can_end"] is False, a["can_end"])
            ck("the plan, with its by-project share and what it cost",
               a["plan"]["known"] is True and [x["label"] for x in a["plan"]["limits"]] ==
               ["Current 5 hours", "This week"]
               and a["plan"]["limits"][0]["text"].startswith("1% used, resets ")
               and a["plan"]["limits"][1]["text"].startswith("11% used, resets ")
               and a["plan"]["by_project"] and all(set(x) == {"name", "share_text", "cost_text"}
                                                   for x in a["plan"]["by_project"])
               and a["plan"]["by_project"][0]["share_text"].endswith("%")
               and a["plan"]["by_project"][0]["cost_text"].endswith(" at API prices"), a["plan"])
            ck("no pacing while the plan has room", a["pacing"] is None, a["pacing"])
            ck("the Crew tab has no standup line (TR-1858)", "standup" not in a, sorted(a))
            clean("a crew at work", a)

            print("== the lines a member shows come from the member route ==")
            r = await cx.get("/api/crew/project-x-build-m1?recent=30")
            d = r.json()
            ck("the detail has the lines, kept as text, and the attach command",
               r.status_code == 200 and d["attach"] == "tares factory crew attach project-x-build-m1"
               and any("<script>" in x["text"] for x in d["recent"]), d.get("attach"))
            r = await cx.post("/api/crew/project-x-build-m1/context")
            ck("a new reading of its memory can be asked for", r.status_code == 200 and "asked_at" in r.json(),
               r.text)

            print("== how far it may go, the releaser, pacing ==")
            r = await cx.put("/api/crew/settings", json={"autonomy": "L4-ship", "releaser": False,
                                                         "builders_max": 4, "pace": True})
            ck("the settings are changed", r.status_code == 200, r.text)
            a = await page(cx)
            au = (await cx.get("/api/factory/crew/autonomy")).json()
            ck("L4 with no releaser: the releaser leaves the page and the Autonomy tab's words follow",
               a["releaser"] is None and au["how_far"] == {"value": "L4-ship", "releases": False}
               and au["releases_text"] == "No releases." and au["builders_text"] == "Up to 4 builders at once"
               and au["pace"] is True
               and au["pace_text"] == "Pacing is on. The crew slows down before the plan's limits.", au)
            r = await cx.put("/api/crew/settings/team", json={"builders_max": 5})
            team = (await cx.get("/api/factory/crew/autonomy", params={"person": "all"})).json()
            ck("the team's ceiling is saved by its own route, and it is the cell's default the tab shows",
               r.status_code == 200 and r.json()["builders_max"] == 5 and team["builders_max"] == 5
               and (await cx.get("/api/factory/crew/autonomy")).json()["builders_max"] == 5, r.text)
            r = await cx.put("/api/crew/settings/team", json={"kit": {"frozen": None}})
            r2 = await cx.put("/api/crew/settings/team", json={"autonomy": "L9"})
            ck("the team route refuses the kit, which stays the cell credential's, and a bad value",
               r.status_code == 403 and "kit" in r.json()["detail"] and r2.status_code == 400, (r.text, r2.text))
            r = await cx.put("/api/factory/integrations/runtime", json={"name": "codex"})
            r2 = await cx.put("/api/crew/settings", json={"challenger": True})
            au = (await cx.get("/api/factory/crew/autonomy")).json()
            ck("on a factory whose crews start on Codex the Second check row says none happens (TR-1853)",
               r.status_code == 200 and r2.status_code == 200 and au["runtime"] == "codex" and au["challenger"] is True
               and au["challenger_required"] is False
               and "a Codex crew has no second check" in (au["challenger_note"] or ""), au)
            await cx.put("/api/crew/settings", json={"challenger": False})
            await cx.put("/api/factory/integrations/runtime", json={"name": "claude_code"})
            au = (await cx.get("/api/factory/crew/autonomy")).json()
            ck("and on Claude Code the row words itself", au["runtime"] == "claude_code" and au["challenger_note"] is None, au)
            await ingest(cx, [plan_line(86, 61)])
            a = await page(cx)
            ck("pacing on with the window at 86%: the sentence names it and when it ends",
               a["pacing"] is not None and a["pacing"].startswith("Pacing: the 5-hour window is at 86%, so no "
               "new builder starts until ") and a["pacing"].endswith("."), a["pacing"])
            ck("and the plan shows the new numbers",
               a["plan"]["limits"][0]["text"].startswith("86% used, resets "), a["plan"]["limits"])
            clean("a paced crew", a)

            print("== rule proposals ==")
            store.upsert_rule_proposal("example-org/docs-site", "missing tests", py, "project",
                                       "In example-org/docs-site, check for missing tests before asking "
                                       "for review: it came back in 3 tickets.", ["T1", "T2"],
                                       datetime.now(timezone.utc) - timedelta(days=2))
            store.upsert_rule_proposal("example-org/service-a", "<b>markup</b>", None, "all",
                                       "Never merge <i>on a red check</i>.", ["T9"],
                                       datetime.now(timezone.utc) - timedelta(hours=6))
            factory_home.clear_cache()   # written to the store directly, past the page's 5 s (TR-1630)
            a = await page(cx)
            ck("the Crew tab counts the open ones", a["rules_open"] == 2, a["rules_open"])
            rr = await rules(cx)
            props = rr["rule_proposals"]
            ck("the Rules tab links to the shared rules on Docs and memory",
               rr["rules_href"].startswith("/docs"), rr["rules_href"])
            ck("the open ones, each with who proposed it and when",
               len(props) == 2 and all(set(p) == {"id", "text", "from", "when", "for", "tickets", "project"}
                                       for p in props)
               and all(p["from"] == "the reviewer" for p in props)
               and sorted(p["when"] for p in props) == ["2 days ago", "6 hours ago"], props)
            by_text = {p["text"][:5]: p for p in props}
            ck("each says where it goes: its project's, or every project's (TR-1223)",
               by_text["In ex"]["for"].startswith("For ") and by_text["In ex"]["for"] != "For every project"
               and by_text["Never"]["for"] == "For every project" and by_text["Never"]["project"] is None
               and by_text["In ex"]["project"] == {"id": py, "name": "project-y"}, [(p["for"]) for p in props])
            ck("and the tickets it came back in, so nobody reads it as one crew's",
               by_text["In ex"]["tickets"] == ["T1", "T2"] and by_text["Never"]["tickets"] == ["T9"], props)
            ck("text with markup comes through as it was written", any("<i>on a red check</i>" in p["text"]
                                                                       for p in props), props)
            first = props[0]["id"]
            r = await cx.post(f"/api/rule-proposals/{first}/reject")
            ck("a rule is rejected with the route that exists", r.status_code == 200
               and r.json()["state"] == "rejected", r.text)
            ck("and then it leaves the page", [p["id"] for p in (await rules(cx))["rule_proposals"]]
               == [p["id"] for p in props if p["id"] != first] and (await page(cx))["rules_open"] == 1)

            print("== the order in a group ==")
            await ingest(cx, [
                st_line("b6", "project-y-build-a-old", "builder", "crew-orchestrator", project=py),
                state("b6", "ended", 3600),
                st_line("b7", "project-y-build-z", "builder", "crew-orchestrator", project=py),
                state("b7", "working", 20),
            ])
            a = await page(cx)
            ys = next(g for g in a["builders"] if g["project"]["name"] == "project-y")["members"]
            ck("the builders on the crew by name, a quiet one with them, the finished one not there",
               [b["station"] for b in ys] == ["project-y-build-m1", "project-y-build-z"]
               and [b["state"] for b in ys] == ["not heard", "working"], [b["station"] for b in ys])
            ck("a quiet builder keeps its own words",
               ys[0]["state_text"].startswith("Not heard from in "), ys[0])

            print("== a crew that ended ==")
            await ingest(cx, [state("o1", "ended", 1)])
            a = await page(cx)
            ck("the lead ended: not running, and the member is ended",
               a["summary"] == "Not running" and a["talk_to"]["state"] == "ended"
               and a["talk_to"]["memory_pct"] is None, (a["summary"], a["talk_to"]))
            clean("a quiet crew", a)

            print("== a station that waits ==")
            await ingest(cx, [st_line("o1", "crew-orchestrator", "orchestrator", ago=1), state("o1", "waiting", 1,
                                                                                                "4 reviewed pull requests wait")])
            a = await page(cx)
            ck("a waiting lead shows as 'waiting for you' and says why",
               a["talk_to"]["state"] == "waiting for you" and a["talk_to"]["state_text"] == "Waiting for you"
               and a["talk_to"]["doing"] == "4 reviewed pull requests wait", a["talk_to"])


async def holes():
    """A cell of its own: a lead gone quiet, and values the crew did not report."""
    import tares.daemon as daemon_mod
    # a folder of its own: the session store (tares.sqlite) sits next to the database, and a
    # shared one would carry the first cell's sessions and their times over (TR-1499)
    holes_dir = os.path.join(_TMP, "holes")
    os.makedirs(holes_dir, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(holes_dir, "holes")
    from tares.daemon import make_app
    from tares.factory_home import crew_member
    app = make_app()
    store = app.state.store
    mk = lambda timeout=10: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                              headers={"Authorization": f"Bearer {TOKEN}"})
    print("== a lead that went quiet ==")
    async with app.router.lifespan_context(app):
        async with mk() as cx:
            r = await cx.post("/ingest/claude_code", content="\n".join(json.dumps(x) for x in [
                st_line("o1", "crew-orchestrator", "orchestrator", ago=7200), state("o1", "idle", 7200)]) + "\n",
                headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            a = await opened(cx)
            ck("silent for two hours: the summary and the member say so, and what it was last doing",
               a["summary"] == "Not heard from in 2 hours, last seen idle" and a["talk_to"]["state"] == "not heard"
               and a["talk_to"]["state_text"] == "Not heard from in 2 hours, last seen idle"
               and a["talk_to"]["heard"] == "2 hours ago", (a["summary"], a["talk_to"]))
            ck("and the page is still free of forbidden words",
               words.offenders_in(a, ("name", "doing", "text")) == [])

            print("== a quiet crew, marked ended by hand ==")
            ck("every member is quiet: the crew may be marked ended, and so may the member",
               a["all_quiet"] is True and a["can_end"] is True and a["talk_to"]["can_end"] is True
               and a["line"]["ended"] is False, a)
            # a helper of the orchestrator still works: it is no member of the card, but the crew runs
            r = await cx.post("/ingest/claude_code", content="\n".join(json.dumps(x) for x in [
                st_line("hh1", "crew-orchestrator-lint", "helper", "crew-orchestrator", ago=30),
                state("hh1", "working", 10)]) + "\n", headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            w = await opened(cx)
            ck("a helper that still works keeps the crew from being marked ended (review of TR-1856)",
               w["all_quiet"] is False and w["can_end"] is False and w["talk_to"]["can_end"] is True, w)
            r = await cx.post(f"/api/factory/crew/{w['id']}/end")
            ck("and the route refuses it, 409, leaving the helper at work",
               r.status_code == 409 and fc_state(store, "hh1") == "working", (r.status_code, r.text))
            r = await cx.post("/ingest/claude_code", content=json.dumps(state("hh1", "ended", 1)) + "\n",
                              headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            w = await opened(cx)
            ck("once the helper ended, the crew may be marked ended again", w["can_end"] is True, w)
            r = await cx.post(f"/api/factory/crew/{w['id']}/end",
                              headers={"X-Tares-Station": "crew-orchestrator-lint", "X-Tares-Role": "builder"})
            ck("a builder's station may not mark the crew ended, as it may not end a station (review of TR-1856)",
               r.status_code == 403 and fc_state(store, "o1") != "ended", (r.status_code, r.text))
            r = await cx.post(f"/api/factory/crew/{w['id']}/end")
            ck("Mark crew as ended is one POST that answers with the opened crew", r.status_code == 200
               and r.json()["id"] == w["id"] and r.json()["ended"] is True, r.text[:300])
            factory_home.clear_cache()
            b = await opened(cx)
            ck("the crew is ended at once, whenever it was last active, and its line says so",
               b["line"]["ended"] is True and b["ended"] is True and b["summary"] == "Not running"
               and b["can_end"] is False and fc_state(store, "o1") == "ended", (b["line"], b["summary"]))
            r = await cx.post("/ingest/claude_code", content=json.dumps(
                st_line("o2", "crew-orchestrator", "orchestrator", ago=1)) + "\n",
                headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            c = await opened(cx)
            ck("a station that reports in again brings the crew back",
               c["line"]["ended"] is False and c["summary"].startswith(("Working", "Running")), (c["line"], c["summary"]))
    print("== missing and odd values ==")
    odd = [
        {"name": "crew-orchestrator", "role": "orchestrator", "state": "idle", "parent": None,
         "project": None, "project_name": None, "state_reason": None, "state_at": None,
         "last_at": None, "context": None, "children": []},
        {"name": "crew-reviewer", "role": "reviewer", "state": "working", "parent": None,
         "project": None, "project_name": None, "state_reason": "", "state_at": None,
         "last_at": None, "context": {"pct": None}, "children": None},
        {"name": "x-build", "role": "builder", "state": "working", "parent": None,
         "project": "gone", "project_name": None, "state_reason": None, "state_at": None,
         "last_at": None, "context": {"pct": "n/a"}, "children": ["nope"]},
        {"name": "h-1", "role": "helper", "state": "idle", "parent": "x-build", "project": None,
         "project_name": None, "state_reason": None, "state_at": None, "last_at": None,
         "context": None, "children": []},
    ]
    now = datetime.now(timezone.utc)
    by = {s["name"]: s for s in odd}
    odd[2]["children"] = ["h-1", "nope"]
    ms = [crew_member(s, {}, 0, now, by) for s in odd[:3]]
    ck("a station never heard from has no heard line and no memory, and still has its words",
       ms[0]["heard"] == "" and ms[0]["state_text"] == "Idle" and ms[0]["memory_pct"] is None
       and ms[1]["memory_text"] is None and ms[2]["memory_pct"] is None, ms)
    ck("only helpers count as helpers, a name nobody reported is not one", ms[2]["helpers"] == 1, ms[2])


async def private_shares():
    """A cell of its own: a private project's cost is in nobody's shares but its members'."""
    import tares.daemon as daemon_mod
    own = os.path.join(_TMP, "private")
    os.makedirs(own, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(own, "private")
    from tares.daemon import make_app
    app = make_app()
    mk = lambda timeout=10: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                              headers={"Authorization": f"Bearer {TOKEN}"})
    print("== a private project the viewer is not on ==")
    async with app.router.lifespan_context(app):
        store = app.state.store
        an_hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
        # 1000 spent this week: 800 on the private project, 200 on what everybody sees
        spent = {"secret": 800, "a": 60, "b": 34, "c": 26, "d": 22, "e": 18, "f": 14, "g": 12,
                 "h": 8, "i": 0.6}
        wait_usage_ready(store)   # a seed written while the start-up fill runs is missed by it
        # the week the page shows is the crews' (TR-1857): every session is a builder of the cell's own crew
        crew = store.resolve_crew("crew", None, "", an_hour_ago)

        def crew_usage(sid, mid, project=None, cost=0.0):
            store.set_session_station(sid, f"{sid}-build", "builder", "crew-orchestrator", None, an_hour_ago, crew)
            seed_usage(store, sid, mid, project=project, replied_at=an_hour_ago, cost_usd=cost)
        for n, cost in spent.items():
            store.create_project(f"uc_{n}", f"project-{n}", goal="A project with a cost")
            store.set_project_kind(f"uc_{n}", "software_factory")
            crew_usage(f"s-{n}", f"m-{n}", f"uc_{n}", cost)
        crew_usage("s-own", "m-own", None, 5.4)   # no project
        store.set_project_scope("uc_secret", "private")
        mia = store.create_person("Mia", "mia@example.com")["id"]
        bo = store.create_person("Bo", "bo@example.com")["id"]
        store.add_project_member("uc_secret", mia)

        def key(kid, person=None):
            token = f"nvf_{kid}_{kid}-secret-for-the-test"
            store.insert_api_key(kid, kid, f"nvf_{kid}", hashlib.sha256(token.encode()).hexdigest(),
                                 ["read"], person_id=person)
            return {"Authorization": f"Bearer {token}"}

        def rows(*xs):
            return [{"name": f"project-{n}", "share_text": f"{pct}%", "cost_text": f"${usd} at API prices"}
                    for n, pct, usd in xs]

        everything = rows(("secret", 80, 800), ("a", 6, 60), ("b", 3, 34), ("c", 3, 26), ("d", 2, 22), ("e", 2, 18))
        # over 200, and the list stops at six
        without = rows(("a", 30, 60), ("b", 17, 34), ("c", 13, 26), ("d", 11, 22), ("e", 9, 18), ("f", 7, 14))
        async with mk() as cx:
            async def read(headers):
                # every crew: they are the cell's own person's, so the page shows that person's plan
                r = await cx.get("/api/factory/crew?person=all", headers=headers)
                assert r.status_code == 200, r.text
                return r

            for who, headers in (("the cell's token", {}), ("a person on every project", key("kmia", mia))):
                plan = (await read(headers)).json()["plan"]
                ck(f"{who}: by project, over all the cost, the six biggest",
                   plan["by_project"] == everything, plan["by_project"])
                ck(f"{who}: no week line beside it (TR-1857)", "share_text" not in plan, sorted(plan))
            for who, headers in (("a person not on it", key("kbo", bo)),
                                 ("a key with no person", key("knobody")),
                                 ("the cell's token narrowed to the team", {"x-tares-viewer": "public"})):
                r = await read(headers)
                plan = r.json()["plan"]
                ck(f"{who}: by project, over the cost in view, the six biggest",
                   plan["by_project"] == without, plan["by_project"])
                ck(f"{who}: neither the private name nor its id",
                   "project-secret" not in r.text and "uc_secret" not in r.text, r.text)
            # a lot more spent on project-a: every other project in view falls under half a percent,
            # and the list has room for six, so only the 1% line keeps them off
            crew_usage("s-a2", "m-a2", "uc_a", 10000)
            factory_home.clear_cache()   # written to the store directly, past the page's 5 s (TR-1630)
            plan = (await read(key("kbo2", bo))).json()["plan"]
            got = [(x["name"], x["share_text"]) for x in plan["by_project"]]
            ck("a project in view under 1% is left out", got == [("project-a", "99%")], got)
            # who may not read the page at all (these were in test_factory_crew_cache, TR-1828)
            token = "nvf_kproj_kproj-secret-for-the-test"
            store.insert_api_key("kproj", "kproj", "nvf_kproj", hashlib.sha256(token.encode()).hexdigest(),
                                 ["read"], project="uc_a")
            r = await cx.get("/api/factory/crew", headers={"Authorization": f"Bearer {token}"})
            ck("a project key may not read the page", r.status_code == 403, r.status_code)
            r = await cx.get("/api/factory/crew", headers={"Authorization": "Bearer nope"})
            ck("nor may an unknown token", r.status_code == 401, r.status_code)


def desk(store, text, hours_ago, to=None, project=None, blocking=False, assumptions=(), **more) -> str:
    """One question on the desk, about no project unless `project` names one; its label."""
    at = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=hours_ago)
    return store.add_desk_item(project, text, "", [], "yes", "why", "", [], blocking,
                               "crew-orchestrator", list(assumptions), at, to_person_id=to,
                               **more)["label"]


async def no_questions():
    """The Crew page has no questions of its own (TR-1856): an open question about no project is
    answered on Home, and neither Home nor the Report links to the Crew page for it."""
    import tares.daemon as daemon_mod
    from tares import factory_home as fh
    from tares import report
    own = os.path.join(_TMP, "questions")
    os.makedirs(own, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(own, "questions")
    app = daemon_mod.make_app()
    print("== questions about no project are not on the Crew page ==")
    async with app.router.lifespan_context(app):
        store = app.state.store
        texts = [("Where do the release notes go?", {}),
                 ("crew-reviewer was refused a command. Allow it?",
                  {"station": "crew-reviewer", "command": "gh pr comment 12 --body ok"}),
                 ("Which region for every project?", {"blocking": True})]
        labels = [desk(store, t, i + 1, **more) for i, (t, more) in enumerate(texts)]
        report.rebuild_all(store)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            r = await cx.get("/api/factory/crew")
            ck("the Crew tab has no list of questions", r.status_code == 200
               and "questions_for_you" not in r.json() and not any(t in r.text for t, _ in texts), r.text[:300])
            fh.clear_cache()
            home = (await cx.get("/api/home")).json()
            hrefs = [x.get("href", "") for i in home["waiting_for_you"] for x in i["actions"]]
            asks = [x for i in home["waiting_for_you"] for x in i["actions"] if x.get("do") == "answer"]
            ck("Home answers them itself and links nowhere on the Crew page for them",
               not [x for x in hrefs if x.startswith("/crew#desk-")]
               and {x.get("desk") for x in asks} >= set(labels[:1]), (hrefs, asks))


async def codex_members():
    """A crew on Codex (TR-1600): what each member runs on, its model, a wait for an approval in words, a
    cost nobody knows said so, and a member the crew stopped, with why. Recorded the way a crew's recorder
    sends a Codex station (/ingest/codex)."""
    import tares.daemon as daemon_mod
    d = os.path.join(_TMP, "codex")
    os.makedirs(d, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(d, "codex")
    from tares.daemon import make_app
    app = make_app()
    stamps = {"cwd": "/w/crew", "factory_crew": "crew"}

    def fact(kind, sid, ago, **more):
        return {"type": "codex", "kind": kind, "sessionId": sid, "timestamp": ts(ago), **stamps, **more}
    facts = [
        fact("session", "cx-rev", 120, station="crew-reviewer", role="reviewer", factory_station="crew-reviewer",
             model="gpt-5.6-luna"),
        fact("state", "cx-rev", 60, state="waiting", reason="waiting for an approval", factory_station="crew-reviewer"),
        fact("usage", "cx-rev", 50, n=1, usage={"input_tokens": 1200, "output_tokens": 300}, model="gpt-5.6-luna",
             factory_station="crew-reviewer"),
        fact("session", "cx-orch", 120, station="crew-orchestrator", role="orchestrator",
             factory_station="crew-orchestrator"),
        fact("state", "cx-orch", 30, state="ended", factory_station="crew-orchestrator",
             reason="the crew stopped it: it ran `git push` with no record from its guard"),
    ]
    print("== a crew on Codex ==")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            r = await cx.post("/ingest/codex", content="\n".join(json.dumps(x) for x in facts) + "\n",
                              headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            a = await opened(cx)
            rv, t = a.get("reviewer") or {}, a.get("talk_to") or {}
            ck("a Codex member says it runs on Codex, with the model it was started on",
               rv.get("runtime") == "codex" and rv.get("runtime_text") == "Codex, gpt-5.6-luna", rv)
            ck("one started with no model named runs on its account's default, and says so",
               t.get("runtime_text") == "Codex, its account's default model", t)
            ck("a wait for an approval is said in words", rv.get("state") == "waiting for you"
               and rv.get("doing") == "waiting for an approval", rv)
            ck("its tokens are counted for its current session only (TR-1856)",
               rv.get("usage_text") == "1,500 tokens this session", rv.get("usage_text"))
            ck("one with no token counts says its usage is unknown",
               (t.get("usage_text") or "").startswith("Usage unknown"), t.get("usage_text"))
            ck("a member the crew stopped says so and why, not that it finished its work",
               t.get("stopped") is True and t.get("doing") == "Stopped by the crew: it ran `git push` with no record "
               "from its guard", t)
            ck("the page is still free of forbidden words", words.offenders_in(a, ("name", "doing", "text")) == [])


async def copilot_members():
    """A crew on GitHub Copilot CLI (TR-1885): the same card, from what its recorder posts
    (/ingest/github_copilot)."""
    import tares.daemon as daemon_mod
    d = os.path.join(_TMP, "copilot")
    os.makedirs(d, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(d, "copilot")
    from tares.daemon import make_app
    app = make_app()
    stamps = {"cwd": "/w/crew", "factory_crew": "crew"}

    def fact(kind, sid, ago, **more):
        return {"type": "copilot", "kind": kind, "sessionId": sid, "timestamp": ts(ago), **stamps, **more}
    facts = [
        fact("session", "cp-rev", 120, station="crew-reviewer", role="reviewer", factory_station="crew-reviewer",
             model="gpt-5.6"),
        fact("state", "cp-rev", 60, state="waiting", reason="the account's limit ended its last turn (quota)",
             factory_station="crew-reviewer"),
        fact("usage", "cp-rev", 50, id="u1", usage={"input_tokens": 1240, "cache_read_tokens": 40, "output_tokens": 300},
             model="gpt-5.6", factory_station="crew-reviewer"),
        fact("usage", "cp-rev", 40, id="u1", usage={"input_tokens": 1240, "cache_read_tokens": 40, "output_tokens": 300},
             model="gpt-5.6", factory_station="crew-reviewer"),   # the same reply, posted twice
        fact("session", "cp-orch", 120, station="crew-orchestrator", role="orchestrator",
             factory_station="crew-orchestrator"),
        fact("state", "cp-orch", 30, state="idle", factory_station="crew-orchestrator"),
    ]
    print("== a crew on GitHub Copilot CLI ==")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            r = await cx.post("/ingest/github_copilot", content="\n".join(json.dumps(x) for x in facts) + "\n",
                              headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            a = await opened(cx)
            rv, t = a.get("reviewer") or {}, a.get("talk_to") or {}
            ck("a Copilot member says what it runs on, with the model it was started on",
               rv.get("runtime") == "github_copilot" and rv.get("runtime_text") == "GitHub Copilot CLI, gpt-5.6", rv)
            ck("one started with no model named runs on its account's default, and says so",
               t.get("runtime_text") == "GitHub Copilot CLI, its account's default model", t)
            ck("a station the account's limit holds says so", rv.get("doing") == "the account's limit ended its last turn (quota)"
               or "limit" in str(rv.get("doing")), rv)
            ck("its tokens are counted once, though the reply was posted twice",
               rv.get("usage_text") == "1,540 tokens this session", rv.get("usage_text"))
            ck("one with no token counts says its usage is unknown, not 0",
               t.get("usage_text") == "Usage unknown: Copilot has given no token counts yet.", t.get("usage_text"))
            ck("the page is still free of forbidden words", words.offenders_in(a, ("name", "doing", "text")) == [])


def ended_mark():
    """A crew's ended mark (TR-1856): its last station's newest session ending sets it; a late `idle` of
    an older session of that station leaves it (review of TR-1856); the newest session working again
    clears it."""
    from tares.store import Store
    print("== the crew's ended mark ==")
    st = Store(tempfile.mkdtemp(prefix="tares-ended-mark-"))
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
    cid = st.resolve_crew("k", "local", "mac", t0)
    mark = lambda: next(c["ended_at"] for c in st.list_crews() if c["id"] == cid)
    st.set_session_station("o1", "k-orchestrator", "orchestrator", "", None, t0, cid)
    st.set_session_state("o1", "working", None, t0 + timedelta(minutes=1))
    st.set_session_station("o2", "k-orchestrator", "orchestrator", "", None, t0 + timedelta(hours=1), cid)
    st.set_session_state("o2", "ended", None, t0 + timedelta(hours=1, minutes=1))
    ck("its only station's newest session ended: the crew is marked ended, then",
       mark() == t0 + timedelta(hours=1, minutes=1), mark())
    st.set_session_state("o1", "idle", None, t0 + timedelta(hours=2))
    ck("a late idle of the station's older session leaves the crew ended", mark() is not None, mark())
    st.set_session_station("o1", "k-orchestrator", "orchestrator", "", None, t0 + timedelta(hours=2), cid)
    ck("and so does that older session reporting its station again", mark() is not None, mark())
    st.set_session_state("o2", "working", None, t0 + timedelta(hours=3), force=True)
    ck("the newest session working again clears it", mark() is None, mark())
    st.close()


def late_first_line():
    """A station's session that reports for the first time takes over the tickets its station holds only
    when it is the station's newest: a late first line of an older session moves nothing (review of
    TR-1856)."""
    from tares.store import Store
    print("== a late first line of an older session ==")
    st = Store(tempfile.mkdtemp(prefix="tares-late-first-"))
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
    cid = st.resolve_crew("k", "local", "mac", t0)
    st.create_project("uc_late", "late", goal="Build it")
    tid = st.create_ticket("uc_late", "tares", "A ticket")
    st.set_session_station("b-new", "k-build-m1", "builder", "", "uc_late", t0 + timedelta(hours=2), cid)
    st.update_ticket(tid, holder="k-build-m1", holder_crew_id=cid, holder_session="b-new", stage="doing")
    st.set_session_station("b-old", "k-build-m1", "builder", "", "uc_late", t0 + timedelta(hours=1), cid)
    ck("the older session's late first line leaves the ticket on the newest session",
       st.ticket_holder(tid) == (cid, "b-new"), st.ticket_holder(tid))
    st.set_session_station("b-next", "k-build-m1", "builder", "", "uc_late", t0 + timedelta(hours=3), cid)
    ck("a newer session's first line takes it over", st.ticket_holder(tid) == (cid, "b-next"), st.ticket_holder(tid))
    st.close()


def concurrent_ends():
    """Two stations of a crew ending at once (review of TR-1856): each end sees the other still running
    unless they take turns; the crew's row is locked first, so the crew is marked ended every time. Run
    on Postgres with tests/pg_harness, where the two writes do run at once."""
    import threading
    from tares.store import Store
    print("== two stations of a crew ending at once ==")
    st = Store(tempfile.mkdtemp(prefix="tares-concurrent-ends-"))
    t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
    missed = []
    for trial in range(12):
        cid = st.resolve_crew(f"k{trial}", "local", "mac", t0)
        for name in ("o", "r"):
            st.set_session_station(f"{name}{trial}", f"k{trial}-{name}", "orchestrator", "", None, t0, cid)
            st.set_session_state(f"{name}{trial}", "working", None, t0 + timedelta(minutes=1))
        go = threading.Barrier(2)

        def end(sid):
            go.wait()
            st.set_session_state(sid, "ended", None, t0 + timedelta(minutes=5))
        threads = [threading.Thread(target=end, args=(f"{n}{trial}",)) for n in ("o", "r")]
        for x in threads:
            x.start()
        for x in threads:
            x.join()
        if next(c["ended_at"] for c in st.list_crews() if c["id"] == cid) is None:
            missed.append(trial)
    ck("every crew whose two stations ended at once is marked ended", missed == [], missed)
    st.close()


async def lapsed_licence():
    """A cell of its own (review of TR-1856): a crew recorded with its machine while a licence was on, then
    the licence lapsed, so the team keeps no machine: an orchestrator's assign naming the machine still
    finds that crew, as its station lines do. A crew with no station is not marked ended (404). And a
    station whose rows have no time does not keep its crew from being marked ended."""
    import tares.daemon as daemon_mod
    d = os.path.join(_TMP, "lapsed")
    os.makedirs(d, exist_ok=True)
    daemon_mod.DATA_DIR = os.path.join(d, "lapsed")
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    print("== a crew recorded with its machine, after the licence lapsed ==")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as cx:
            then = datetime.now(timezone.utc) - timedelta(hours=1)
            cid = store.resolve_crew("crew", "local", "mbp", then)   # filed with its machine, licence on
            uid = (await cx.post("/api/projects", json={"template": "custom", "name": "lapsed-x", "objects": [],
                                                        "kind": "software_factory"})).json()["id"]
            assert (await cx.post(f"/api/projects/{uid}/tickets", json={"title": "A ticket"})).status_code < 300
            r = await cx.post("/ingest/claude_code", content=json.dumps(
                st_line("lb1", "lapsed-build-m1", "builder", "crew-orchestrator", project=uid)) + "\n",
                headers={"Content-Type": "application/x-ndjson"})
            assert r.status_code < 300, r.text
            ck("its builder's line, with no machine now, joins the crew recorded with one",
               (store.session_station("lb1") or {}).get("station") == "lapsed-build-m1"
               and len(store.list_crews()) == 1, store.list_crews())
            r = await cx.post(f"/api/projects/{uid}/tickets/T1/assign", json={"holder": "lapsed-build-m1"},
                              headers={**ORCH, "X-Tares-Machine": "mbp"})
            tid = store.list_tickets(uid)[0]["id"]
            ck("the orchestrator's assign naming the machine still records that crew and the builder's session",
               r.status_code == 200 and store.ticket_holder(tid) == (cid, "lb1"), (r.text[:200], store.ticket_holder(tid)))
            empty = store.resolve_crew("spare", "local", "", then)
            r = await cx.post(f"/api/factory/crew/{empty}/end")
            ck("a crew with no station is not marked ended: 404", r.status_code == 404
               and "no stations" in r.text, (r.status_code, r.text))
        # a station whose only row has no time: crew_heads skips it, and so does the ended rule
        t0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
        nid = store.resolve_crew("timeless", "local", "", t0)
        store.set_session_station("tl-x", "timeless-x", "builder", "", None, None, nid)
        store.set_session_station("tl-o", "timeless-orchestrator", "orchestrator", "", None, t0, nid)
        store.set_session_state("tl-o", "ended", None, t0 + timedelta(minutes=1))
        ck("a station whose rows have no time does not keep its crew from being marked ended",
           next(c["ended_at"] for c in store.list_crews() if c["id"] == nid) is not None, store.list_crews())


units()
ended_mark()
late_first_line()
concurrent_ends()
asyncio.run(main())
asyncio.run(codex_members())
asyncio.run(copilot_members())
asyncio.run(holes())
asyncio.run(private_shares())
asyncio.run(no_questions())
asyncio.run(lapsed_licence())
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
