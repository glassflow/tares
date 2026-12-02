"""Linear connects and disconnects on the tickets slot only: the slot holds the credential (TR-1878).

Runs against a fake Linear (httpx.MockTransport) that records the credential of every call, never
the live API. A key pasted in the tickets slot's form is saved there and is the one the sync and a
status move send; nothing reads a cell-level connection. A Tares Cloud sign-in is handed to the slot
by the control plane; the slot's Disconnect on the cell leaves no Linear token behind, a renewal
for it afterwards is refused with 410 (so the control plane drops its record), and the control
plane's own disconnect clears the slot and moves the projects that picked it to the default. A sign-in
that lands while a key save waits on Linear never leaves the slot with both.

Run: .venv/bin/python tests/test_linear_slot_credential.py
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="tares-linear-slot-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-linear-slot"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx

from tares import linear

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


SLOT_KEY = "lin_api_pasted_in_the_slot"
SLOW_KEY = "lin_api_checked_slowly"       # Linear answers for it only once GATE opens
CLOUD_TOKEN = "cloud-access-slot"
GATE: dict = {}                           # {"arrived": Event, "open": Event} while a key check is held
SEEN: list[tuple[str, str]] = []          # (credential, first word of the query)
STATES = [{"id": "s-todo", "name": "Todo", "type": "unstarted", "position": 0},
          {"id": "s-prog", "name": "In Progress", "type": "started", "position": 1},
          {"id": "s-rev", "name": "In Review", "type": "started", "position": 2},
          {"id": "s-done", "name": "Done", "type": "completed", "position": 3}]
ISSUE = {"id": "i1", "identifier": "ACM-1", "title": "Bill the customer", "url": "https://linear.app/acme/issue/ACM-1",
         "sortOrder": 1, "updatedAt": "2026-12-01T10:00:00.000Z", "state": {"id": "s-todo", "name": "Todo", "type": "unstarted"},
         "projectMilestone": None, "assignee": None, "inverseRelations": {"nodes": []}}


def handler(request: httpx.Request) -> httpx.Response:
    import json
    auth = request.headers.get("authorization", "")
    body = json.loads(request.content)
    q = body["query"]
    SEEN.append((auth, "mutation" if q.lstrip().startswith("mutation") else "query"))
    if auth not in (SLOT_KEY, SLOW_KEY, f"Bearer {CLOUD_TOKEN}"):
        return httpx.Response(401, json={"errors": [{"message": "Authentication required"}]})
    if "viewer" in q:
        return httpx.Response(200, json={"data": {"viewer": {
            "id": "u1", "name": "Ada", "email": "ada@acme.dev", "organization": {"name": "Acme", "urlKey": "acme"}}}})
    if "projectMilestones" in q:
        return httpx.Response(200, json={"data": {"project": {"projectMilestones": {
            "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}})
    if "issues(" in q:
        return httpx.Response(200, json={"data": {"project": {"issues": {
            "nodes": [ISSUE], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}})
    if "team {" in q and "issue(id" in q:
        return httpx.Response(200, json={"data": {"issue": {"id": "i1", "state": ISSUE["state"],
                                                            "team": {"id": "t1", "name": "Acme", "states": {"nodes": STATES}}}}})
    if q.lstrip().startswith("mutation") and "issueUpdate" in q:
        ISSUE["state"] = next({k: s[k] for k in ("id", "name", "type")} for s in STATES
                              if s["id"] == body["variables"]["state"])
        return httpx.Response(200, json={"data": {"issueUpdate": {"success": True, "issue": {"id": "i1", "state": ISSUE["state"]}}}})
    return httpx.Response(400, json={"errors": [{"message": "unexpected query: " + q[:60]}]})


async def slow_handler(request: httpx.Request) -> httpx.Response:
    """The key SLOW_KEY waits at Linear until the test opens GATE: a save held there while
    something else writes the slot."""
    if request.headers.get("authorization") == SLOW_KEY and GATE:
        GATE["arrived"].set()
        await GATE["open"].wait()
    return handler(request)


linear._transport = httpx.MockTransport(slow_handler)


def credentials(store) -> list[str]:
    """What credential the slot's Linear row holds: "key", "cloud", both or neither."""
    s = store.stored_settings("tickets", "linear") or {}
    return ([k for k in ("key",) if str(s.get("api_key") or "").strip()]
            + [k for k in ("cloud",) if isinstance(s.get("cloud"), dict)])


async def main():
    from tares.daemon import make_app
    from tares.integrations.builtin.tickets_linear import TicketsLinear
    from tares.integrations.types import Status
    app = make_app()
    store = app.state.store
    async with app.router.lifespan_context(app):
        cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                               headers={"Authorization": f"Bearer {TOKEN}"})
        CLOUD = "/api/factory/integrations/tickets/linear/cloud"

        print("== a key pasted in the slot is the one every call sends ==")
        store.set_setting("linear_connection", '{"kind": "api_key", "token": "lin_api_cell_level"}')
        r = await cx.put("/api/factory/integrations/tickets",
                         json={"name": "linear", "settings": {"api_key": SLOT_KEY}})
        ck("the slot's key is saved, checked with Linear and who it is recorded", r.status_code == 200
           and linear.public_connection(store)["account"]["name"] == "Ada", r.text)
        conn = next(c for c in r.json()["connections"] if c["name"] == "linear")
        ck("the key never comes back", SLOT_KEY not in r.text and conn["settings"]["api_key"] == "", conn)

        store.create_project("p1", "Invoices")
        store.set_project_linear("p1", {"id": "lp1", "name": "Invoicing"})
        SEEN.clear()
        b = TicketsLinear(store)
        n = await b.sync("p1")
        ck("the sync reads the project's issues", n == 1, n)
        ck("with the slot's key, never a cell-level setting", SEEN and all(a == SLOT_KEY for a, _ in SEEN), SEEN)
        t = next(x for x in store.list_tickets("p1") if x["owner"] == "linear")
        SEEN.clear()
        await b.set_status(t, Status.in_review)
        ck("a status move reaches Linear", ISSUE["state"]["id"] == "s-rev", ISSUE["state"])
        ck("with the slot's key", ("mutation" in [k for _, k in SEEN])
           and all(a == SLOT_KEY for a, _ in SEEN), SEEN)

        print("== the slot's Disconnect leaves no Linear token on the cell ==")
        await cx.put("/api/factory/integrations/tickets", json={"name": "tares", "settings": {}})
        r = await cx.delete("/api/factory/integrations/tickets/connections/linear")
        ck("the connection is removed", r.status_code == 200 and r.json()["deleted"], r.text)
        ck("and no Linear credential is left", linear.get_connection(store) is None
           and linear.public_connection(store)["connected"] is False)
        try:
            await linear.query(store, "query { viewer { id } }")
            ck("a call has nothing to send", False)
        except linear.LinearError as e:
            ck("a call has nothing to send, and says where to connect", "Tickets step" in str(e), str(e))

        print("== a Tares Cloud sign-in, disconnected on the cell ==")
        r = await cx.put(CLOUD, json={"token": CLOUD_TOKEN, "expires_at": 4102444800, "sign_in": True,
                                      "account": {"name": "Ada", "org": "Acme"}, "scopes": ["read", "write"]})
        ck("the sign-in connects the slot", r.status_code == 200 and r.json()["kind"] == "cloud", r.text)
        ck("not as the default when the factory chose one",
           store.get_choice("tickets")["name"] == "tares", store.get_choice("tickets"))
        SEEN.clear()
        await b.sync("p1")
        ck("the sync sends the sign-in's token", SEEN and all(a == f"Bearer {CLOUD_TOKEN}" for a, _ in SEEN), SEEN)
        r = await cx.post("/api/projects/p1/integrations/tickets/test", json={"name": "linear", "settings": {}})
        ck("a project's Test connection tries the slot's sign-in", r.status_code == 200 and r.json()["ok"]
           and "Ada" in r.json()["message"], r.text)
        r = await cx.delete("/api/factory/integrations/tickets/connections/linear")
        ck("removed on the cell", r.status_code == 200 and linear.get_connection(store) is None, r.text)
        r = await cx.put(CLOUD, json={"token": "renewed", "expires_at": 4102444800,
                                      "account": {"name": "Ada", "org": "Acme"}})
        ck("a renewal after that is refused with 410, so Tares Cloud drops its record",
           r.status_code == 410 and linear.get_connection(store) is None, r.text)

        print("== Tares Cloud's disconnect clears the slot ==")
        r = await cx.put(CLOUD, json={"token": CLOUD_TOKEN, "expires_at": 4102444800, "sign_in": True,
                                      "account": {"name": "Ada", "org": "Acme"}})
        ck("signed in again", r.json()["connected"], r.text)
        store.create_project("p2", "Payroll")
        r1 = await cx.put("/api/projects/p1/integrations/tickets", json={"name": "linear", "settings": {}})
        r2 = await cx.put("/api/projects/p2/integrations/tickets", json={"name": "tares", "settings": {}})
        ck("one project picks Linear, another Tares", r1.status_code == 200 and r2.status_code == 200, r1.text + r2.text)
        ck("a disconnect not done yet on Tares Cloud changes nothing on the cell",
           store.get_project_choice("p1", "tickets")["name"] == "linear" and credentials(store) == ["cloud"])
        r = await cx.delete(CLOUD)
        ck("its disconnect leaves no token and no connection", r.status_code == 200
           and linear.get_connection(store) is None and store.get_connection("tickets", "linear") is None, r.text)
        ck("the project that picked Linear follows the default now", store.get_project_choice("p1", "tickets") is None,
           store.get_project_choice("p1", "tickets"))
        ck("and the one that picked Tares keeps its pick", (store.get_project_choice("p2", "tickets") or {}).get("name") == "tares",
           store.get_project_choice("p2", "tickets"))
        r = await cx.delete(CLOUD)
        ck("and is safe to repeat", r.status_code == 200 and r.json()["connected"] is False, r.text)

        print("== a save with no key and no sign-in names only what the cell offers ==")
        r = await cx.put("/api/factory/integrations/tickets", json={"name": "linear", "settings": {}})
        ck("an open source cell asks for a key, and no Connect with Linear it has no button for",
           r.status_code == 422 and r.json()["detail"] == "paste a Linear API key", r.text)
        os.environ["TARES_WORKSPACE_API_URL"] = "https://workspaces.example.test"
        os.environ["TARES_LINEAR_CONNECT_URL"] = "https://connect.example.test/linear"
        try:
            r = await cx.put("/api/factory/integrations/tickets", json={"name": "linear", "settings": {}})
        finally:
            del os.environ["TARES_WORKSPACE_API_URL"], os.environ["TARES_LINEAR_CONNECT_URL"]
        ck("a Tares Cloud cell also says Connect with Linear",
           r.status_code == 422 and r.json()["detail"] == "paste a Linear API key, or connect with Linear", r.text)

        print("== a first sign-in on a slot nothing was chosen for becomes the default ==")
        from tares.session_store.tables import integration_choices
        with store.sessions_db.begin() as c:
            c.execute(integration_choices.delete())
        r = await cx.put(CLOUD, json={"token": CLOUD_TOKEN, "expires_at": 4102444800, "sign_in": True,
                                      "account": {"name": "Ada", "org": "Acme"}})
        ck("Linear is the default, as the connect form said", store.get_choice("tickets")["name"] == "linear",
           store.get_choice("tickets"))

        print("== a sign-in that lands while a key save waits on Linear ==")
        await cx.delete(CLOUD)
        ck("the slot starts with no credential", credentials(store) == [], credentials(store))
        GATE.update(arrived=asyncio.Event(), open=asyncio.Event())
        save = asyncio.create_task(cx.put("/api/factory/integrations/tickets",
                                          json={"name": "linear", "settings": {"api_key": SLOW_KEY}}))
        await asyncio.wait_for(GATE["arrived"].wait(), 30)
        r = await cx.put(CLOUD, json={"token": CLOUD_TOKEN, "expires_at": 4102444800, "sign_in": True,
                                      "account": {"name": "Ada", "org": "Acme"}})
        ck("the sign-in lands meanwhile", r.status_code == 200 and credentials(store) == ["cloud"], r.text)
        GATE["open"].set()
        r = await asyncio.wait_for(save, 30)
        GATE.clear()
        ck("the key save then goes through", r.status_code == 200, r.text)
        ck("and the slot holds exactly one credential, the key", credentials(store) == ["key"], credentials(store))
        ck("which every call sends", linear.get_connection(store)["token"] == SLOW_KEY)

        print("== a save with the key left blank does not ask Linear again ==")
        store.patch_connection("tickets", "linear", {"account": None})
        SEEN.clear()
        r = await cx.put("/api/factory/integrations/tickets", json={"name": "linear", "settings": {"api_key": ""}})
        ck("the saved key, left blank, is kept", r.status_code == 200 and linear.get_connection(store)["token"] == SLOW_KEY, r.text)
        ck("without a call to Linear, even with who it is not known", SEEN == [], SEEN)
        await cx.aclose()


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
