# Tares enterprise licence, see ee/LICENSE
"""Each person's Claude plan on the Crew page, and each crew paced on its own person's plan (TR-1857).

Three people, each with a crew. Kim's and Lee's crews report the plan's limits from the status line, Lee's
last; Max's crew reports none. Kim's crew works on project-a, Lee's on project-b. Then:

  - the Crew page, for the person chosen in the dropdown: "Your Claude plan" with your own limits and your
    crews' spending by project, "<Name>'s Claude plan" with theirs, whatever order the reports came in; no
    section under All crews when the crews shown belong to more than one person; a person whose crew sent
    no reading sees "No Claude plan reading from this crew yet.";
  - pacing (GET /api/crew/pace and GET /api/crew) and the Crew tab's pacing line follow the person's own
    reading, never the newest of anyone;
  - a reply counted before its session's station line, or before a project link, counts for that crew and
    project once the line arrives (the labels on the hourly totals are written again);
  - the Crew tab reads one saved reading and the person's crews' hourly totals: no statement on
    session_meters, project_sessions or session_stations, and no LIKE;
  - Home has no plan.

Run: .venv/bin/python ee/tests/test_crew_plan_by_person.py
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

_TMP = tempfile.mkdtemp(prefix="tares-crew-plan-by-person-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-crew-plan-by-person"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx
from sqlalchemy import event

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


def st_line(sid, station, role, machine, project="", ago=30):
    o = {"type": "session_station", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
         "station": station, "role": role, "parent": "", "factory_station": station,
         "factory_crew": "crew", "crew": "crew", "factory_machine": machine, "machine": machine}
    return {**o, "tares_project": project} if project else o


def reply(sid, mid, ago, out=10_000):
    return {"type": "assistant", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
            "message": {"id": mid, "role": "assistant", "model": "claude-opus-5-5", "content": "ok",
                        "usage": {"input_tokens": 2, "output_tokens": out}}}


def status(sid, ago, five, week):
    resets = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())
    return {"type": "session_status", "sessionId": sid, "timestamp": ts(ago), "status": {
        "model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"},
        "context_window": {"context_window_size": 200000, "used_percentage": 10},
        "rate_limits": {"five_hour": {"used_percentage": five, "resets_at": resets},
                        "seven_day": {"used_percentage": week, "resets_at": resets + 86400}}}}


def linked(sid, project, ago):
    return {"type": "session_project", "sessionId": sid, "cwd": "/w/crew", "timestamp": ts(ago),
            "tares_project": project}


def nd(lines) -> str:
    return "\n".join(json.dumps(x) for x in lines) + "\n"


def limits(plan) -> list:
    return [(x["label"], x["pct"]) for x in (plan or {}).get("limits") or []]


async def main():
    from tares.daemon import make_app
    from tares import claude_usage_hourly as hourly
    app = make_app()
    root = {"Authorization": f"Bearer {TOKEN}"}
    mk = lambda h=None: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                          headers=h or root)
    nd_h = {"Content-Type": "application/x-ndjson"}
    async with app.router.lifespan_context(app):
        store = app.state.store
        for _ in range(200):           # the start-up fill of the hourly totals
            if hourly.ready(store):
                break
            await asyncio.sleep(0.05)
        ck("the hourly totals are ready", hourly.ready(store))
        async with mk() as cx:
            keys, pid = {}, {}
            for who, name in (("kim", "Kim"), ("lee", "Lee"), ("max", "Max"), ("bo", "Bo")):
                r = await cx.post("/api/keys", json={"name": f"{who}-laptop", "scopes": ["admin", "ingest", "read"],
                                                     "person": {"email": f"{who}@example.com", "name": name}})
                keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
                pid[who] = r.json()["person"]["id"]
            ids = {}
            for name in ("project-a", "project-b", "project-c"):
                ids[name] = (await cx.post("/api/projects", json={"name": name, "goal": "Build it",
                                                                  "kind": "software_factory"})).json()["id"]
            for who in ("kim", "lee", "max", "bo"):   # pacing on for all four
                r = await cx.put("/api/crew/settings", json={"pace": True}, headers=keys[who])
                assert r.status_code < 300, r.text

        async def push(who, lines):
            async with mk(keys[who]) as cx:
                r = await cx.post("/ingest/claude_code", content=nd(lines), headers=nd_h)
                assert r.status_code < 300, r.text

        async def get(who, path, **params):
            async with mk(keys[who]) as cx:
                r = await cx.get(path, params=params)
                assert r.status_code == 200, (path, r.text)
                return r.json()

        # Kim's crew: a builder on project-a and an orchestrator; Kim's report first, at 86% of the window
        await push("kim", [st_line("k-b", "a-build-m1", "builder", "kim-mbp", "project-a", 40),
                           st_line("k-o", "crew-orchestrator", "orchestrator", "kim-mbp", ago=40),
                           reply("k-b", "km1", 30), reply("k-b", "km2", 29), reply("k-o", "km3", 28, out=1000),
                           status("k-b", 20, 86, 40)])
        # Lee's crew on project-b, reporting later, at 10%
        await push("lee", [st_line("l-b", "b-build-m1", "builder", "lee-mbp", "project-b", 40),
                           reply("l-b", "lm1", 30), status("l-b", 5, 10, 3)])
        # Max's crew, no reading
        await push("max", [st_line("m-b", "c-build-m1", "builder", "max-mbp", "project-c", 40), reply("m-b", "mm1", 30)])

        print("== the plan of the person chosen ==")
        kim = await get("kim", "/api/factory/crew")
        ck("Kim's own: titled Your Claude plan, with Kim's limits though Lee reported last",
           kim["plan"]["title"] == "Your Claude plan" and limits(kim["plan"]) == [("Current 5 hours", 86), ("This week", 40)]
           and kim["plan"]["empty_text"] is None, kim["plan"])
        ck("and Kim's crews' week, by project: project-a only",
           [x["name"] for x in kim["plan"]["by_project"]] == ["project-a"], kim["plan"]["by_project"])
        lee = await get("kim", "/api/factory/crew", person=pid["lee"])
        ck("Lee's, seen by Kim: titled with Lee's name, Lee's limits and Lee's week",
           lee["plan"]["title"] == "Lee's Claude plan" and limits(lee["plan"]) == [("Current 5 hours", 10), ("This week", 3)]
           and [x["name"] for x in lee["plan"]["by_project"]] == ["project-b"], lee["plan"])
        ck("Lee reads their own as Your Claude plan",
           (await get("lee", "/api/factory/crew"))["plan"]["title"] == "Your Claude plan")
        mx = await get("kim", "/api/factory/crew", person=pid["max"])
        ck("a person whose crew sent no reading: the heading and the line, no limits",
           mx["plan"]["title"] == "Max's Claude plan" and mx["plan"]["known"] is False and mx["plan"]["limits"] == []
           and mx["plan"]["empty_text"] == "No Claude plan reading from this crew yet.", mx["plan"])
        ck("and their crews' week all the same", [x["name"] for x in mx["plan"]["by_project"]] == ["project-c"],
           mx["plan"]["by_project"])
        every = await get("kim", "/api/factory/crew", person="all")
        ck("All crews, of three people: no plan section",  every["plan"] is None, every["plan"])
        ck("... but Kim's own crews are among them: Kim's own pacing line",
           (every["pacing"] or "").startswith("Pacing: the 5-hour window is at 86%"), every["pacing"])
        ck("... and a reader with no crew among them has none",
           (await get("bo", "/api/factory/crew", person="all"))["pacing"] is None)

        print("== pacing follows the person's own reading ==")
        ck("Kim's Crew tab says Kim's window presses", (kim["pacing"] or "").startswith("Pacing: the 5-hour window is at 86%"),
           kim["pacing"])
        ck("Lee's, seen by Kim, has room", lee["pacing"] is None, lee["pacing"])
        kp = await get("kim", "/api/crew/pace")
        lp = await get("lee", "/api/crew/pace")
        ck("Kim's crew is slowed by Kim's 86%", kp["level"] == 1 and kp["session_pct"] == 86, kp)
        ck("Lee's crew is not, on Lee's 10%, though Kim's crew reported first", lp["level"] == 0
           and lp["session_pct"] == 10, lp)
        ck("GET /api/crew carries the same pace", (await get("kim", "/api/crew"))["pace"]["session_pct"] == 86)
        mp = await get("max", "/api/crew/pace")
        ck("Max's crew has no reading of its own: not known, never another person's",
           mp["known"] is False and mp["session_pct"] is None, mp)

        print("== an older report does not replace a newer one, and is not written at all ==")
        written: list = []

        def on_write(conn, cursor, statement, parameters, context, executemany):
            if "plan_readings" in statement and not statement.lstrip().upper().startswith("SELECT"):
                written.append(statement)
        event.listen(store.sessions_db.engine, "before_cursor_execute", on_write)
        try:
            await push("kim", [status("k-o", 60, 1, 1)])
        finally:
            event.remove(store.sessions_db.engine, "before_cursor_execute", on_write)
        ck("Kim's plan keeps the newer reading",
           limits((await get("kim", "/api/factory/crew"))["plan"]) == [("Current 5 hours", 86), ("This week", 40)])
        ck("the older report wrote nothing to the person's reading: it was read and skipped", written == [],
           [x[:80] for x in written])

        print("== each person's /usage report is their own ==")
        from tares import claude_usage

        def usage_line(ago, pct):
            return {"type": "claude_plan", "timestamp": ts(ago), "usage_report": {"rate_limits": {"limits": [
                {"kind": "weekly_scoped", "percent": pct, "scope": {"model": {"display_name": "Fable"}},
                 "severity": "normal", "is_active": False}]}}}

        def scoped(person):
            got = claude_usage.plan_for(store, person) or {}
            return [x["percent"] for x in got.get("limits") or [] if x["kind"] == "weekly_scoped"]
        await push("kim", [usage_line(4, 21)])
        await push("lee", [usage_line(3, 64)])
        await push("kim", [usage_line(2, 22)])
        await push("lee", [usage_line(1, 65)])
        ck("two people's /usage reports in turn: each keeps their own newest",
           scoped(pid["kim"]) == [22] and scoped(pid["lee"]) == [65], (scoped(pid["kim"]), scoped(pid["lee"])))
        ck("and a person with none has none of theirs", scoped(pid["max"]) == [], scoped(pid["max"]))
        ck("Kim's crew is still paced on Kim's status line, beside it",
           (await get("kim", "/api/crew/pace"))["session_pct"] == 86)
        await push("max", [usage_line(1, 30)])
        mx = (await get("kim", "/api/factory/crew", person=pid["max"]))["plan"]
        ck("a reading with neither the window nor the week is a reading: known, no limit shown, no no-reading line",
           mx["known"] is True and mx["limits"] == [] and mx["empty_text"] is None, mx)
        # Bo's crew: a reading with neither, and nothing spent: the section says so, rather than an empty card
        await push("bo", [st_line("b-o", "crew-orchestrator", "orchestrator", "bo-mbp", ago=5), usage_line(1, 10)])
        bp = (await get("kim", "/api/factory/crew", person=pid["bo"]))["plan"]
        ck("a reading with no limit shown and no week: nothing to show yet, in a line",
           bp["known"] is True and bp["limits"] == [] and bp["by_project"] == []
           and bp["empty_text"] == "Nothing to show from this crew's plan yet.", bp)

        print("== labels written later ==")
        # a session whose replies came before its station line, and a builder with no project linked later
        await push("lee", [reply("l-late", "ll1", 25, out=50_000)])
        before = await get("lee", "/api/factory/crew")
        ck("a reply with no station yet is no crew's", [x["name"] for x in before["plan"]["by_project"]] == ["project-b"],
           before["plan"]["by_project"])
        await push("lee", [st_line("l-late", "b-build-m2", "builder", "lee-mbp", ago=24)])
        await push("lee", [linked("l-late", "project-c", 23)])
        after = await get("lee", "/api/factory/crew")
        ck("once its station line and its link arrive, it counts for Lee's crew and the project it worked in",
           [x["name"] for x in after["plan"]["by_project"]] == ["project-c", "project-b"], after["plan"]["by_project"])

        print("== what the Crew tab reads ==")
        seen: list = []

        def on(conn, cursor, statement, parameters, context, executemany):
            seen.append(" ".join(statement.split()))
        event.listen(store.sessions_db.engine, "before_cursor_execute", on)
        try:
            await get("kim", "/api/factory/crew")
        finally:
            event.remove(store.sessions_db.engine, "before_cursor_execute", on)
        for table in ("session_meters", "project_sessions", "session_stations"):
            bad = [x[:120] for x in seen if f" {table}" in x]
            ck(f"no statement on {table}", not bad, bad)
        ck("no LIKE", not [x for x in seen if " LIKE " in x.upper()], [x[:120] for x in seen if " LIKE " in x.upper()])
        ck("one read of the saved readings, by person",
           len([x for x in seen if "plan_readings" in x]) == 1, [x[:120] for x in seen if "plan_readings" in x])
        ck("one read of the hourly totals, by crew", len([x for x in seen if "session_usage_hourly" in x]) == 1,
           [x[:160] for x in seen if "session_usage_hourly" in x])

        print("== Home ==")
        home = await get("kim", "/api/home")
        ck("Home shows no plan and no team's crews", "plan" not in home and "crews" not in home
           and "crews_quiet" not in home, sorted(home))
        ck("and keeps Your crew", "crew" in home, sorted(home))

    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


asyncio.run(main())
