"""Linear (TR-408): the tickets slot's connection (TR-1878) and the sync that keeps a project's tickets current.

Runs against a fake Linear (httpx.MockTransport answering like Linear's GraphQL endpoint), never
the live API. Covers connecting with an API key (refused key, account shown, token never
returned), the Tares Cloud connection the control plane hands over (set, renewed, refused,
expired, cleared; TR-537), all on the tickets slot (TR-1878), linking a project by URL (tickets, events on the
`linear` source, the source in the project), changes made in Linear (status, rename, new issue,
reorder, an issue leaving the project) picked up by the connector's poll, a revoked credential
leaving the tickets as they were, and unlinking.

Run: .venv/bin/python tests/test_linear.py
"""
import asyncio
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="tares-linear-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-linear"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx

from tares import linear


class LinearPoll:
    """What the 1.x Linear connector's poll did, kept here: every linked project synced through
    tares.linear.sync_project, the change events returned (the sync runner does it on a cell now)."""

    def __init__(self, store):
        self.store = store

    async def poll(self):
        out, errors = [], []
        for uid, _link in self.store.linear_projects():
            try:
                out.extend(await linear.sync_project(self.store, uid))
            except linear.LinearError as e:
                errors.append(str(e))
        if errors and not out:
            raise linear.LinearError(errors[0])
        return out


P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# ── the fake Linear ──────────────────────────────────────────────────────────
GOOD_KEY = "lin_api_good"
STATE = {
    "valid_tokens": {GOOD_KEY, "Bearer cloud-access-1", "Bearer cloud-access-2"},
    "issues": [
        {"id": "i1", "identifier": "FAC-1", "title": "Parse invoices", "url": "https://linear.app/acme/issue/FAC-1",
         "sortOrder": 1.0, "updatedAt": "2026-10-07T10:00:00Z", "state": {"name": "Todo", "type": "unstarted"}},
        {"id": "i2", "identifier": "FAC-2", "title": "Store invoices", "url": "https://linear.app/acme/issue/FAC-2",
         "sortOrder": 2.0, "updatedAt": "2026-10-07T10:00:00Z", "state": {"name": "Backlog", "type": "backlog"}},
        {"id": "i3", "identifier": "FAC-3", "title": "Email invoices", "url": "https://linear.app/acme/issue/FAC-3",
         "sortOrder": 3.0, "updatedAt": "2026-10-07T10:00:00Z", "state": {"name": "Todo", "type": "unstarted"}},
    ],
}
PROJECT = {"id": "lp-uuid-1", "name": "Invoicing", "url": "https://linear.app/acme/project/invoicing-ab12cd34ef56",
           "slugId": "ab12cd34ef56"}


def handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url != linear.API_URL:
        return httpx.Response(404)
    if request.headers.get("authorization") not in STATE["valid_tokens"]:
        return httpx.Response(400, json={"errors": [{"message": "Authentication required, not authenticated"}]})
    body = json.loads(request.content)
    q, v = body["query"], body.get("variables") or {}
    if "viewer" in q:
        return httpx.Response(200, json={"data": {"viewer": {
            "id": "u1", "name": "Ada", "email": "ada@acme.dev",
            "organization": {"name": "Acme", "urlKey": "acme"}}}})
    if "issues(" in q:
        if v["id"] != PROJECT["id"]:
            return httpx.Response(200, json={"data": {"project": None}})
        more = bool(STATE.get("more_pages"))   # Linear says there is a next page, whatever we read
        return httpx.Response(200, json={"data": {"project": {"issues": {
            "nodes": STATE["issues"],
            "pageInfo": {"hasNextPage": more, "endCursor": "c1" if more else None}}}}})
    if "project(id" in q:
        hit = v["id"] in (PROJECT["id"], PROJECT["slugId"])
        if not hit:
            return httpx.Response(200, json={"errors": [{"message": "Entity not found: Project"}]})
        return httpx.Response(200, json={"data": {"project": PROJECT}})
    if "projects(" in q:
        n = (v.get("n") or v.get("q") or "").lower()
        nodes = [PROJECT] if not n or n in PROJECT["name"].lower() else []
        return httpx.Response(200, json={"data": {"projects": {"nodes": nodes}}})
    return httpx.Response(400, json={"errors": [{"message": "unexpected query"}]})


linear._transport = httpx.MockTransport(handler)


async def main():
    from tares.daemon import make_app
    app = make_app()
    store = app.state.store
    async with app.router.lifespan_context(app):
        cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                               headers={"Authorization": f"Bearer {TOKEN}"})
        r = await cx.post("/api/keys", json={"name": "reader", "scopes": ["read"]})
        reader = {"Authorization": f"Bearer {r.json()['secret']}"}

        print("== connecting: the tickets slot holds the credential (TR-1878) ==")
        pub = lambda: linear.public_connection(store)
        ck("not connected", pub()["connected"] is False)
        put = lambda settings, **kw: cx.put("/api/factory/integrations/tickets",
                                            json={"name": "linear", "settings": settings,
                                                  "default": False}, **kw)
        r = await put({"api_key": GOOD_KEY}, headers=reader)
        ck("a read key cannot connect -> 403", r.status_code == 403, r.text)
        r = await put({"api_key": "lin_api_bad"})
        ck("a refused key -> 422 that says so", r.status_code == 422
           and "did not accept" in r.json()["detail"], r.text)
        ck("and nothing is saved", store.get_connection("tickets", "linear") is None)
        r = await put({})
        ck("neither a key nor a sign-in -> 422", r.status_code == 422 and "API key" in r.json()["detail"], r.text)
        r = await put({"api_key": GOOD_KEY})
        ck("a good key connects the slot", r.status_code == 200 and pub()["connected"]
           and pub()["kind"] == "api_key" and pub()["account"]["org"] == "Acme", r.text)
        ck("the key never comes back", GOOD_KEY not in r.text
           and GOOD_KEY not in (await cx.get("/api/factory/integrations")).text)
        r = await cx.get("/api/linear/projects", params={"q": "invo"})
        ck("project picker uses the slot's key", [p["name"] for p in r.json()["projects"]] == ["Invoicing"], r.text)
        for gone in (("GET", "/api/linear"), ("POST", "/api/linear"), ("DELETE", "/api/linear"),
                     ("PUT", "/api/settings/linear-connection"),
                     ("DELETE", "/api/settings/linear-connection")):
            r = await cx.request(gone[0], gone[1], json={} if gone[0] in ("POST", "PUT") else None)
            ck(f"no cell-level route {gone[0]} {gone[1]}", r.status_code in (404, 405), r.text[:80])
        ck("no cell-level setting", store.get_setting("linear_connection") is None)

        print("== Tares Cloud: the control plane hands the sign-in to the slot ==")
        CLOUD = "/api/factory/integrations/tickets/linear/cloud"
        acct = {"name": "Ada", "email": "ada@acme.dev", "org": "Acme", "url_key": "acme"}
        r = await cx.put(CLOUD, headers=reader,
                         json={"token": "cloud-access-1", "expires_at": int(time.time()) + 86000})
        ck("a read key cannot hand one over -> 403", r.status_code == 403, r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-1", "expires_at": int(time.time()) + 86000,
                                      "account": acct})
        ck("a renewal while the slot holds no sign-in -> 410", r.status_code == 410, r.text)
        r = await cx.put(CLOUD, json={"account": acct, "sign_in": True})
        ck("no token and no error -> 422", r.status_code == 422, r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-1", "expires_at": int(time.time()) + 86000,
                                      "account": acct, "sign_in": True, "scopes": ["read", "write"]})
        ck("a sign-in takes the key's place: cloud, as whom, token not shown", r.status_code == 200
           and r.json()["connected"] and r.json()["kind"] == "cloud"
           and r.json()["account"]["org"] == "Acme" and "cloud-access-1" not in r.text, r.text)
        ck("and the key is gone from the slot",
           not store.stored_settings("tickets", "linear").get("api_key"))
        since = r.json()["connected_at"]
        data = await linear.query(store, "query { viewer { id name email organization { name urlKey } } }")
        ck("queries go out with it as a bearer token", data["viewer"]["name"] == "Ada")
        r = await put({"api_key": GOOD_KEY})
        ck("a key is refused while the sign-in is kept", r.status_code == 422
           and "disconnect it first" in r.json()["detail"], r.text)
        r = await put({})
        ck("saving the form with the sign-in keeps it", r.status_code == 200
           and linear.get_connection(store)["token"] == "cloud-access-1", r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-2", "expires_at": int(time.time()) + 86000,
                                      "account": acct})
        ck("a renewal replaces the token and keeps 'since'", r.json()["connected_at"] == since
           and linear.get_connection(store)["token"] == "cloud-access-2", r.text)
        cloud = store.stored_settings("tickets", "linear")["cloud"]
        store.patch_connection("tickets", "linear", {"cloud": {**cloud, "expires_at": int(time.time()) - 5}})
        try:
            await linear.query(store, "query { viewer { id } }")
            ck("an expired cloud token is not used", False)
        except linear.LinearError as e:
            ck("an expired cloud token is not used, and says what to do",
               "connect Linear again" in str(e), str(e))
        r = await cx.put(CLOUD, json={"error": "Linear refused to renew the sign-in", "account": acct})
        ck("a refused renewal: not connected, says why", r.json()["connected"] is False
           and "refused" in r.json()["error"] and linear.get_connection(store)["token"] is None,
           r.text)
        r = await cx.delete(CLOUD)
        ck("cleared: the sign-in and the connection go", r.json()["connected"] is False
           and linear.get_connection(store) is None
           and store.get_connection("tickets", "linear") is None, r.text)
        r = await put({"api_key": GOOD_KEY})
        ck("connected with the key again", r.status_code == 200 and pub()["kind"] == "api_key", r.text)

        print("== linking a project ==")
        uid = (await cx.post("/api/projects", json={"template": "custom", "name": "Invoices",
                                                    "objects": []})).json()["id"]
        r = await cx.put(f"/api/projects/{uid}/tickets/link", json={"integration": "linear", "link_fields": {"project": "https://linear.app/acme/nope-000"}})
        ck("an unknown Linear project -> 400", r.status_code == 400, r.text)
        r = await cx.put(f"/api/projects/{uid}/tickets/link", json={"integration": "linear", "link_fields": {"project": PROJECT["url"] + "/overview"}})
        tickets = r.json()["tickets"]
        ck("link by URL: three tickets in Linear's order", r.status_code == 200
           and [t["identifier"] for t in tickets] == ["FAC-1", "FAC-2", "FAC-3"]
           and all(t["owner"] == "linear" for t in tickets), r.text)
        ck("statuses mapped from Linear's state types",
           [t["status"] for t in tickets] == ["todo", "todo", "todo"], tickets)
        ck("the link records the sync", r.json()["linear"]["name"] == "Invoicing"
           and r.json()["linear"]["synced_at"] and r.json()["linear"]["error"] is None, r.text)
        ck("linking makes no source: the sync runner keeps the tickets in step (TR-1806)",
           not hasattr(app.state, "runtime"))
        r = await cx.post(f"/api/projects/{uid}/tickets", json={"title": "x", "status": "done"})
        ck("a status is not set when a ticket is made: 409, Linear's to change", r.status_code == 409
           and "Linear" in r.json()["detail"], r.text)
        r = await cx.post(f"/api/projects/{uid}/tickets", json={"title": "x"})
        ck("a new ticket goes to Linear, never made in Tares alone: its refusal is passed on and nothing is added",
           r.status_code >= 400 and "team" in r.json()["detail"]
           and len((await cx.get(f"/api/projects/{uid}/tickets")).json()["tickets"]) == 3, r.text)

        print("== changes made in Linear ==")
        iss = STATE["issues"]
        iss[0] = {**iss[0], "state": {"name": "In Progress", "type": "started"}}
        iss[1] = {**iss[1], "title": "Store invoices in Postgres", "sortOrder": 0.5}
        removed = iss.pop(2)
        iss.append({"id": "i4", "identifier": "FAC-4", "title": "Retry failed emails",
                    "url": "https://linear.app/acme/issue/FAC-4", "sortOrder": 4.0,
                    "updatedAt": "2026-10-07T11:00:00Z", "state": {"name": "Todo", "type": "unstarted"}})
        conn_src = LinearPoll(store)
        envs = await conn_src.poll()
        kinds = sorted(e.event_type for e in envs)
        ck("the poll sees each change once", kinds == sorted(
            ["ticket_status", "ticket_renamed", "ticket_reordered", "ticket_removed",
             "ticket_created"]), kinds)
        ck("events keyed by the Linear identifier with the project label",
           all(e.labels["project"] == "Invoices" and e.key_value.startswith("FAC-") for e in envs))
        store.append(envs)
        t = {x["identifier"]: x for x in (await cx.get(f"/api/projects/{uid}/tickets")).json()["tickets"]}
        ck("status moved", t["FAC-1"]["status"] == "in_progress", t["FAC-1"])
        ck("renamed and reordered", t["FAC-2"]["title"] == "Store invoices in Postgres"
           and t["FAC-2"]["position"] == 0.5, t["FAC-2"])
        ck("the one that left Linear is canceled, not dropped", t["FAC-3"]["status"] == "canceled")
        ck("the new one is there, without a working doc", t["FAC-4"]["working_doc"] is None)
        ck("a second poll with nothing new emits nothing", await conn_src.poll() == [])
        r = await cx.post(f"/api/projects/{uid}/docs", json={"kind": "working", "title": "W",
                                                             "body": "steps"})
        r = await cx.put(f"/api/projects/{uid}/tickets/FAC-4", json={"working_doc": r.json()["id"]})
        ck("the new ticket can get a working doc", r.json()["working_doc_body"] == "steps", r.text)
        iss.append(removed)
        await conn_src.poll()
        t = {x["identifier"]: x for x in (await cx.get(f"/api/projects/{uid}/tickets")).json()["tickets"]}
        ck("an issue back in the project comes back to its state", t["FAC-3"]["status"] == "todo")
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("sync now", r.status_code == 200 and len(r.json()["tickets"]) == 4, r.text)

        print("== a revoked credential ==")
        STATE["valid_tokens"].clear()
        before = store.list_tickets(uid)
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("sync now says the credential is refused", r.status_code == 400
           and "did not accept" in r.json()["detail"], r.text)
        ck("the error is on the project", "did not accept" in
           ((await cx.get(f"/api/projects/{uid}/tickets")).json()["linear"]["error"] or ""))
        ck("the tickets stay as they were", store.list_tickets(uid) == before)
        try:
            await conn_src.poll()
            ck("the poll fails so the source's health shows it", False)
        except linear.LinearError:
            ck("the poll fails so the source's health shows it", True)

        print("== a project Linear answers for in part, or not at all (TR-1024) ==")
        STATE["valid_tokens"].add(GOOD_KEY)
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("sync works again with the key back", r.status_code == 200, r.text)
        before = store.list_tickets(uid)
        real_cap, linear.MAX_ISSUES = linear.MAX_ISSUES, 2   # the fake's one page is 4 issues
        STATE["more_pages"] = True
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("more pages than the cap: the sync is refused and says why", r.status_code == 400
           and "more than 2 issues" in r.json()["detail"], r.text)
        ck("the error is on the link", "more than 2 issues" in
           ((await cx.get(f"/api/projects/{uid}/tickets")).json()["linear"]["error"] or ""))
        ck("no ticket changed, none canceled", store.list_tickets(uid) == before)
        STATE["more_pages"] = False
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("a project that fits the cap exactly still syncs", r.status_code == 200
           and r.json()["linear"]["error"] is None, r.text)
        linear.MAX_ISSUES = real_cap
        kept, STATE["issues"] = STATE["issues"], []
        before = store.list_tickets(uid)
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("an empty answer: the sync is refused and says why", r.status_code == 400
           and "no issues" in r.json()["detail"], r.text)
        ck("the empty answer is on the link", "no issues" in
           ((await cx.get(f"/api/projects/{uid}/tickets")).json()["linear"]["error"] or ""))
        ck("no ticket changed, none canceled", store.list_tickets(uid) == before)
        try:
            await conn_src.poll()
            ck("the poll fails so the source's health shows it", False)
        except linear.LinearError:
            ck("the poll fails so the source's health shows it", True)
        STATE["issues"] = kept
        r = await cx.post(f"/api/projects/{uid}/linear/sync")
        ck("once Linear answers again the error clears", r.status_code == 200
           and r.json()["linear"]["error"] is None, r.text)

        print("== unlink and disconnect ==")
        STATE["valid_tokens"].add("Bearer oauth-access-2")
        r = await cx.delete(f"/api/projects/{uid}/linear")
        ck("unlink: tickets stay, now Tares's", r.status_code == 200 and r.json()["linear"] is None
           and all(x["owner"] == "tares" for x in r.json()["tickets"]), r.text)
        r = await cx.put(f"/api/projects/{uid}/tickets/FAC-1", json={"status": "done"})
        ck("and can be edited in Tares", r.json()["status"] == "done", r.text)
        uid2 = (await cx.post("/api/projects", json={"template": "custom", "name": "Other",
                                                     "objects": []})).json()["id"]
        await cx.post(f"/api/projects/{uid2}/tickets", json={"title": "mine"})
        r = await cx.put(f"/api/projects/{uid2}/tickets/link", json={"integration": "linear", "link_fields": {"project": PROJECT["id"]}})
        ck("a project with its own tickets cannot be linked", r.status_code == 409, r.text)
        r = await cx.delete("/api/factory/integrations/tickets/connections/linear")
        ck("disconnect the slot: no Linear token is left", r.status_code == 200
           and linear.get_connection(store) is None, r.text)
        await cx.aclose()


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
