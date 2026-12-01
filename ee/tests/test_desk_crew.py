# Tares enterprise licence, see ee/LICENSE
"""A desk question keeps the crew that asked it (TR-1835).

When a station asks (POST /api/desk), the item gets the asking crew (`crew_id`) and that crew's
person (`crew_person_id`), found from the station's name: the asking key's own crew first. The
waiting list's "From ..." reads those columns and never the Crew page's roll-up: the person's own
crew reads "Your crew", another person's crew reads as that person, and an item no crew is known
for comes from the person who put it on the desk, else the person's crew.

Run: .venv/bin/python ee/tests/test_desk_crew.py
Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_desk_crew.py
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

_TMP = tempfile.mkdtemp(prefix="tares-desk-crew-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-desk-crew"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares import factory_home as fh
from tares.store import now_utc

P = F = 0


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

    async def call(who, method, path, body=None, headers=None, content=None):
        hdr = {**(root if who == "root" else keys[who]), **(headers or {})}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=hdr) as cx:
            if content is not None:
                return await cx.request(method, path, content=content)
            return await cx.request(method, path, json=body)

    def stamp(minutes):
        return (now_utc() - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def st_line(sid, station, role, crew):
        return {"type": "session_station", "sessionId": sid, "cwd": "/w/crew", "timestamp": stamp(5),
                "station": station, "role": role, "parent": "", "factory_station": station,
                "factory_crew": crew, "crew": crew, "factory_machine": "m1", "machine": "m1"}

    async def from_of(who, label):
        fh.clear_cache()
        r = await call(who, "GET", "/api/home")
        return next((i["from"] for i in r.json()["waiting_for_you"] if i["id"] == f"desk:{label}"), "missing")

    async with app.router.lifespan_context(app):
        for who in ("alex", "kim"):
            r = await call("root", "POST", "/api/keys", {"name": f"{who}-laptop", "scopes": ["admin"],
                                                         "person": {"email": f"{who}-crew@example.com",
                                                                    "name": who.capitalize()}})
            keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
            pid[who] = r.json()["person"]["id"]
        r = await call("alex", "POST", "/api/projects", {"name": "Atlas", "kind": "software_factory"})
        atlas = r.json()["id"]
        for who, crew, sid in (("kim", "k", "k-1"), ("alex", "a", "a-1")):
            r = await call(who, "POST", "/ingest/claude_code",
                           content=json.dumps(st_line(sid, f"{crew}-orchestrator", "orchestrator", crew)) + "\n",
                           headers={"Content-Type": "application/x-ndjson"})
            ck(f"{who}'s crew line is taken in", r.status_code < 300, r.text)
        await asyncio.sleep(0.3)
        crews = {c["person_id"]: c["id"] for c in store.list_crews()}

        print("== the crew that asks is kept on the item ==")
        station = {"X-Tares-Station": "k-orchestrator", "X-Tares-Role": "orchestrator", "X-Tares-Crew": "k"}
        r = await call("kim", "POST", "/api/desk", {"question": "Which font?", "recommendation": "serif",
                                                    "why": "it reads well", "project": atlas, "to": pid["alex"]},
                       headers=station)
        ck("Kim's orchestrator asks Alex", r.status_code == 201, r.text)
        d = store.get_desk_item(r.json()["label"])
        ck("the item keeps Kim's crew and Kim", d["crew_id"] == crews[pid["kim"]] and d["crew_person_id"] == pid["kim"], d)
        ck("Alex's Home says it comes from Kim", await from_of("alex", d["label"]) == {"id": pid["kim"], "name": "Kim"},
           await from_of("alex", d["label"]))
        r = await call("root", "POST", "/api/desk", {"question": "Which colour?", "recommendation": "blue", "why": "calm",
                                                     "project": atlas, "to": pid["alex"], "station": "a-orchestrator"})
        d2 = store.get_desk_item(r.json()["label"])
        ck("the cell's own credential asking for Alex's station: Alex's crew and Alex",
           d2["crew_id"] == crews[pid["alex"]] and d2["crew_person_id"] == pid["alex"], d2)
        ck("so on Alex's Home it comes from Your crew", await from_of("alex", d2["label"]) == {"crew": True, "name": "Your crew"})
        r = await call("kim", "POST", "/api/desk", {"question": "Which logo?", "recommendation": "the round one",
                                                    "why": "it fits", "project": atlas, "to": pid["alex"]})
        d3 = store.get_desk_item(r.json()["label"])
        ck("asked with no station a crew has: no crew kept", d3["crew_id"] is None and d3["crew_person_id"] is None, d3)
        ck("it comes from the person who put it on the desk", await from_of("alex", d3["label"]) == {"id": pid["kim"], "name": "Kim"},
           await from_of("alex", d3["label"]))

        print("== the waiting list reads no roll-up ==")
        from tares_ee import team_home as th
        called = []
        real = th.HomeRead.stations
        th.HomeRead.stations = lambda self: called.append(1) or real(self)
        try:
            r = await call("alex", "GET", f"/api/factory/projects/{atlas}")
        finally:
            th.HomeRead.stations = real
        ck("the project page builds its desk items without the Crew page's roll-up", r.status_code == 200 and not called,
           (r.status_code, len(called)))

    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
