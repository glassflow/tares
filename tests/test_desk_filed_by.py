"""A desk item records who filed it, and the crew's work list says so (TR-1947).

The orchestrator's idle wake wakes it once for a desk item someone else filed and skips the ones it
filed itself, so the cell keeps `filed_by` on each item: the role of the station that filed it through
the desk route (`orchestrator` for its own desk_add), empty for an item Tares files itself (the merge
queue's question) and for one a person's own session files. `/api/crew/my-work` lists it on each desk
item.

Run: .venv/bin/python tests/test_desk_filed_by.py
"""
import asyncio
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _env import scrub_os_environ
scrub_os_environ()

TMP = tempfile.mkdtemp(prefix="tares-desk-filed-by-")
os.environ["TARES_HOME"] = os.path.join(TMP, "t")
os.environ["TARES_CATALOG"] = os.path.join(TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = AUTH = "root-token-desk-filed-by"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"
os.environ["TARES_PR_SYNC_SECONDS"] = "off"

import httpx

from tares import team as team_mod

team_mod._set_ee_for_tests(None)   # no ee team, whatever is installed on this machine

from tares.daemon import make_app
from tares.envelope import now_utc

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


async def main():
    app = make_app()
    store = app.state.store
    root = {"Authorization": f"Bearer {AUTH}"}

    def mk(**headers):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                 headers={**root, **headers}, timeout=30)

    uid = "uc_" + re.sub(r"\W", "", "shop")
    store.create_project(uid, "Shop", goal="A project for the test")
    store.set_project_kind(uid, "software_factory")
    store.update_project(uid, status="active")
    store.set_handover(uid, [{"path": f"/w/{uid}", "name": f"acme/{uid}"}], None, None, now_utc())

    body = {"question": "Which colour?", "recommendation": "blue", "why": "it reads", "project": "Shop"}
    async with mk(**{"X-Tares-Station": "crew-orchestrator", "X-Tares-Role": "orchestrator"}) as cx:
        r = await cx.post("/api/desk", json=body)
    ck("the orchestrator files a desk item", r.status_code == 201, r.text)
    own = r.json()
    ck("...and it records the orchestrator as its filer", own.get("filed_by") == "orchestrator", str(own))

    async with mk() as cx:
        r = await cx.post("/api/desk", json={**body, "question": "Which font?"})
    ck("a person's own session files one", r.status_code == 201, r.text)
    person = r.json()
    ck("...with no filer role", person.get("filed_by") is None, str(person))

    tares_item = store.add_desk_item(uid, "Merge PR #2?", "", ["merge", "wait"], "merge", "it passed", "",
                                     [], False, "merge-queue", [], now_utc())
    ck("an item Tares files itself has no filer", tares_item.get("filed_by") is None, str(tares_item))
    ck("...and reads back the same", store.get_desk_item(tares_item["id"]).get("filed_by") is None)

    async with mk() as cx:
        r = await cx.get("/api/crew/my-work")
    ck("my-work answers", r.status_code == 200, r.text)
    desk = {d["label"]: d for d in r.json().get("desk") or []}
    ck("my-work lists each desk item with its filer",
       desk.get(own["label"], {}).get("filed_by") == "orchestrator"
       and "filed_by" in desk.get(person["label"], {}) and desk[person["label"]]["filed_by"] is None
       and "filed_by" in desk.get(tares_item["label"], {}) and desk[tares_item["label"]]["filed_by"] is None,
       str(desk))

    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)


if __name__ == "__main__":
    asyncio.run(main())
