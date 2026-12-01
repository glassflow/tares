# Tares enterprise licence, see ee/LICENSE
"""A project's status says where its spec stands (TR-1832), and it is closed in one action.

  - every new project starts as a `draft`, from POST /api/projects (the console's New project, the
    spec skill's step 1 and the create_project tool all go through it);
  - it becomes `active` once its starting prompt (a doc of kind `start`) is written and no spec
    question on it is open, whichever comes last;
  - a spec question asked on an active project nobody has started makes it a draft again, until
    it is answered; once it is handed over, a question changes nothing;
  - "Ready to start" is an active project with no hand-over row, and a draft never is;
  - `tares factory session <project>` (POST /api/projects/{id}/session) writes the hand-over row,
    held by the person: the project stops being "Ready to start" and the crew never picks it up;
  - a draft is on the Projects list and its pages open;
  - the person closes a project whatever its tickets say (`with_open_tickets`, the Settings
    button); without it, and always for a station, an open ticket refuses the close;
  - a project kept for later and started again is a draft until its spec is complete.

Run: .venv/bin/python ee/tests/test_project_draft.py
Postgres: TARES_TEST_PG=postgresql://... PYTHONPATH=tests/pg_harness .venv/bin/python ee/tests/test_project_draft.py
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licensed   # scrubs the machine's TARES_* settings and puts the repo and tests/ on sys.path
licensed.install_test_root()

ROOT = licensed.REPO
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix="tares-project-draft-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_LICENSE"] = licensed.test_licence()
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-project-draft"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
os.environ["TARES_EDITION"] = "factory"

import httpx

from tares import factory_home as fh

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

    async def call(who, method, path, body=None, station=None):
        hdr = dict(root if who == "root" else keys[who])
        if station:
            hdr.update({"X-Tares-Station": station, "X-Tares-Role": "orchestrator"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     headers=hdr) as cx:
            return await cx.request(method, path, json=body)

    async def home(who):
        fh.clear_cache()
        r = await call(who, "GET", "/api/home")
        assert r.status_code == 200, r.text
        return r.json()

    def status(uid):
        return store.get_project(uid)["status"]

    async def ready(who, uid):
        return f"ready_to_start:{uid}" in {i["id"] for i in (await home(who))["waiting_for_you"]}

    async def start_doc(who, uid):
        r = await call(who, "POST", f"/api/projects/{uid}/docs", {"kind": "start", "title": "Start", "body": "Build it."})
        assert r.status_code < 300, r.text

    async with app.router.lifespan_context(app):
        for who in ("alex", "kim"):
            r = await call("root", "POST", "/api/keys", {"name": f"{who}-laptop", "scopes": ["admin"],
                                                         "person": {"email": f"{who}-draft@example.com",
                                                                    "name": who.capitalize()}})
            keys[who] = {"Authorization": f"Bearer {r.json()['secret']}"}
            pid[who] = r.json()["person"]["id"]
        r = await call("alex", "PUT", "/api/areas/acme/web", {"person_id": pid["kim"]})
        ck("acme/web is Kim's", r.status_code < 300, r.text)

        print("== a new project is a draft ==")
        r = await call("alex", "POST", "/api/projects", {"name": "Atlas", "kind": "software_factory"})
        atlas = r.json()["id"]
        ck("POST /api/projects makes a draft", r.status_code == 201 and status(atlas) == "draft", r.text)
        ck("a draft is not ready to start", not await ready("alex", atlas))
        ck("a draft is on the Projects list", atlas in {p["id"] for p in (await call("alex", "GET", "/api/factory/projects")).json()["projects"]})
        for path in (f"/api/factory/projects/{atlas}", f"/api/projects/{atlas}/merge-queue",
                     f"/api/factory/tickets?project={atlas}"):
            r = await call("alex", "GET", path)
            ck(f"its page opens: {path.split('?')[0].replace(atlas, '<id>')}", r.status_code == 200, r.text[:200])
        await call("alex", "POST", f"/api/projects/{atlas}/tickets", {"title": "Page", "repo": "acme/web"})
        r = await call("alex", "GET", f"/api/factory/projects/{atlas}/tickets/T1")
        ck("and so does its ticket", r.status_code == 200, r.text[:200])

        print("== the spec completes it ==")
        r = await call("alex", "POST", f"/api/projects/{atlas}/docs", {"kind": "spec", "title": "Spec", "body": "What."})
        ck("a spec alone leaves it a draft", r.status_code < 300 and status(atlas) == "draft")
        r = await call("alex", "POST", f"/api/projects/{atlas}/questions", {"repo": "acme/web", "text": "Which page?"})
        q1 = r.json()["id"]
        ck("a question asked on a draft keeps it a draft", r.status_code == 201 and status(atlas) == "draft", r.text)
        await start_doc("alex", atlas)
        ck("the starting prompt with a question still open: still a draft", status(atlas) == "draft")
        ck("a draft with an open question waits on Kim, not ready to start",
           not await ready("alex", atlas)
           and atlas in {e["project"]["id"] for e in (await home("alex"))["you_are_waiting_on"]})
        r = await call("kim", "POST", f"/api/projects/{atlas}/questions/{q1}/answer", {"answer": "The cart"})
        ck("the last question answered, with the starting prompt written: active", r.status_code == 200
           and status(atlas) == "active", r.text)
        ck("active and not handed over: ready to start", await ready("alex", atlas))

        print("== a question before the hand-over makes it a draft again ==")
        r = await call("alex", "POST", f"/api/projects/{atlas}/questions", {"repo": "acme/web", "text": "Which font?"})
        q2 = r.json()["id"]
        ck("asked on an active project nobody started: a draft again", status(atlas) == "draft")
        ck("and no longer ready to start", not await ready("alex", atlas))
        await call("kim", "POST", f"/api/projects/{atlas}/questions/{q2}/answer", {"answer": "Serif"})
        ck("answered: active again", status(atlas) == "active")

        print("== the other order: the questions answered first, then the starting prompt ==")
        r = await call("alex", "POST", "/api/projects", {"name": "Orbit", "kind": "software_factory"})
        orbit = r.json()["id"]
        r = await call("alex", "POST", f"/api/projects/{orbit}/questions", {"repo": "acme/web", "text": "Which?"})
        await call("kim", "POST", f"/api/projects/{orbit}/questions/{r.json()['id']}/answer", {"answer": "This"})
        ck("answered with no starting prompt: still a draft", status(orbit) == "draft")
        await start_doc("alex", orbit)
        ck("the starting prompt written last: active", status(orbit) == "active")

        print("== once handed over, a question changes nothing ==")
        r = await call("alex", "POST", f"/api/projects/{orbit}/handover", {"repos": [{"path": "/w/orbit", "name": "acme/web"}]})
        ck("Orbit is handed to the crew", r.status_code == 200, r.text)
        ck("handed over: not ready to start", not await ready("alex", orbit))
        await call("alex", "POST", f"/api/projects/{orbit}/questions", {"repo": "acme/web", "text": "And now?"})
        ck("a question after the hand-over leaves it active", status(orbit) == "active")
        r = await call("alex", "POST", "/api/projects", {"name": "Rush", "kind": "software_factory"})
        rush = r.json()["id"]
        await call("alex", "POST", f"/api/projects/{rush}/handover", {"repos": [{"path": "/w/rush", "name": "acme/web"}]})
        ck("a draft handed over is being built: active", status(rush) == "active")

        print("== a build in one session (tares factory session) ==")
        r = await call("alex", "POST", f"/api/projects/{atlas}/session", station="crew-orchestrator")
        ck("a station may not start it", r.status_code == 403, r.text)
        r = await call("alex", "POST", f"/api/projects/{atlas}/session")
        ho = store.get_handover(atlas) or {}
        ck("the person's session writes the hand-over row, held by the person", r.status_code == 200
           and ho.get("takeover") and ho["takeover"].get("released_at") is not None and not ho.get("finished"), r.text)
        ck("so it is no longer ready to start", not await ready("alex", atlas))
        crew = (await call("alex", "GET", "/api/crew/projects")).json()
        ck("and the crew never picks it up", atlas not in {p["id"] for p in crew["projects"]}
           and atlas not in {p["id"] for p in crew.get("releasing") or []}, crew)
        before = dict(ho)
        r = await call("alex", "POST", f"/api/projects/{orbit}/session")
        ck("a project the crew has is left as it is", r.status_code == 200
           and not (store.get_handover(orbit) or {}).get("takeover"), r.text)
        await call("alex", "POST", f"/api/projects/{atlas}/session")
        ck("asking again writes nothing new", (store.get_handover(atlas) or {}).get("at") == before.get("at"))

        print("== Close: the person closes it whatever its tickets say ==")
        r = await call("alex", "POST", f"/api/projects/{atlas}/finish", {"words": "too soon"})
        ck("without the flag an open ticket refuses it", r.status_code == 409 and "open tickets" in r.text, r.text)
        await call("alex", "POST", f"/api/projects/{orbit}/tickets", {"title": "Still open", "repo": "acme/web"})
        r = await call("alex", "POST", f"/api/projects/{orbit}/finish",
                       {"decision": "D1", "with_open_tickets": True}, station="crew-orchestrator")
        ck("a station never closes past an open ticket", r.status_code == 409 and "open tickets" in r.text, r.text)
        r = await call("kim", "POST", f"/api/projects/{atlas}/finish",
                       {"words": "Closed from the project page", "with_open_tickets": True})
        ck("someone who does not own its work may not", r.status_code == 403, r.text)
        r = await call("alex", "POST", f"/api/projects/{atlas}/finish",
                       {"words": "Closed from the project page", "with_open_tickets": True})
        ck("its lead closes it from Settings, open ticket and all", r.status_code == 200 and status(atlas) == "done", r.text)
        ck("closed, nothing of it waits", not any((i.get("project") or {}).get("id") == atlas
                                                for i in (await home("alex"))["waiting_for_you"]))

        print("== kept for later, then started again ==")
        r = await call("alex", "POST", "/api/projects", {"name": "Later one", "kind": "software_factory"})
        later = r.json()["id"]
        await start_doc("alex", later)
        ck("its spec complete: active", status(later) == "active")
        await call("alex", "POST", f"/api/projects/{later}/later", {"later": True})
        ck("kept for later", status(later) == "later")
        await call("alex", "POST", f"/api/projects/{later}/questions", {"repo": "acme/web", "text": "Still?"})
        ck("a question on a project kept for later leaves it there", status(later) == "later")
        await call("alex", "POST", f"/api/projects/{later}/later", {"later": False})
        ck("started again with a question open: a draft", status(later) == "draft")
        q = store.list_spec_questions(later, "open")[0]
        await call("kim", "POST", f"/api/projects/{later}/questions/{q['id']}/answer", {"answer": "Yes"})
        ck("answered: active, ready to start", status(later) == "active" and await ready("alex", later))

    print(f"\n{P} passed, {F} failed")
    return F


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
