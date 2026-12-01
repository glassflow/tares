"""A Linear connection that can only read says so on the tickets slot (TR-1243, TR-1878).

Runs against a fake Linear (httpx.MockTransport), never the live API. Tares writes to Linear
(status moves, new issues), so a connection Linear refuses a write on for its scope ("Invalid
scope") must show that on the connection, with the way to fix it for its kind, and a new
connection must clear it. A refusal for any other reason, and a call made with a credential that
is not the saved one, must not mark the connection.

Run: .venv/bin/python tests/test_linear_write_scope.py
"""
import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="tares-linear-scope-")
os.environ["TARES_HOME"] = os.path.join(_TMP, "api")
os.environ["TARES_CATALOG"] = os.path.join(_TMP, "none.yaml")
os.environ["TARES_AUTH_TOKEN"] = TOKEN = "root-token-linear-scope"
os.environ["TARES_OTLP_GRPC_PORT"] = "off"

import httpx

from tares import linear

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


GOOD_KEY = "lin_api_good"
MUTATION = "mutation($id: String!) { issueUpdate(id: $id, input: {}) { success } }"
SCOPE = "Invalid scope: `write` required"
STATE = {"write_error": SCOPE, "swap": None}
STORE = None


def refusal(msg):
    # what Linear sends for a refused call: HTTP 400, the reason in the errors body
    return httpx.Response(400, json={"errors": [{"message": msg, "extensions": {
        "type": "forbidden", "code": "FORBIDDEN", "userPresentableMessage": msg}}]})


def handler(request: httpx.Request) -> httpx.Response:
    if str(request.url) != linear.API_URL:
        return httpx.Response(404)
    if request.headers.get("authorization") not in (GOOD_KEY, "Bearer cloud-access-1"):
        return httpx.Response(400, json={"errors": [{"message": "Authentication required, not authenticated"}]})
    q = json.loads(request.content)["query"]
    if "viewer" in q:
        return httpx.Response(200, json={"data": {"viewer": {
            "id": "u1", "name": "Ada", "email": "ada@acme.dev",
            "organization": {"name": "Acme", "urlKey": "acme"}}}})
    if q.startswith("mutation"):
        if STATE["swap"]:
            STATE["swap"]()
        if STATE["write_error"] is None:
            return httpx.Response(200, json={"data": {"issueUpdate": {"success": True}}})
        return refusal(STATE["write_error"])
    if "issues" in q:
        return refusal(SCOPE)
    return httpx.Response(400, json={"errors": [{"message": "unexpected query"}]})


linear._transport = httpx.MockTransport(handler)


async def read(store, **kw):
    try:
        await linear.query(store, "{ issues { nodes { id } } }", None, **kw)
        return None
    except linear.LinearError as e:
        return str(e)


async def write(store, **kw):
    try:
        await linear.query(store, MUTATION, {"id": "i1"}, **kw)
        return None
    except linear.LinearError as e:
        return str(e)


async def main():
    from tares.daemon import make_app
    app = make_app()
    global STORE
    store = STORE = app.state.store
    async with app.router.lifespan_context(app):
        cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                               headers={"Authorization": f"Bearer {TOKEN}"})
        acct = {"name": "Ada", "email": "ada@acme.dev", "org": "Acme", "url_key": "acme"}
        CLOUD = "/api/factory/integrations/tickets/linear/cloud"
        pub = lambda: linear.public_connection(store)

        async def save_key(key=GOOD_KEY):
            # the key goes in the tickets slot's form; a cloud sign-in must go first
            await cx.delete(CLOUD)
            return await cx.put("/api/factory/integrations/tickets",
                                json={"name": "linear", "settings": {"api_key": key}, "default": False})

        async def forget():
            await cx.delete(CLOUD)
            await cx.delete("/api/factory/integrations/tickets/connections/linear")

        print("== a key that can only read ==")
        r = await save_key()
        ck("connects", r.status_code == 200 and pub()["connected"], r.text)
        ck("nothing to say while no write was refused", "write_error" not in pub(), pub())
        err = await write(store)
        ck("the refused write still raises Linear's words", err is not None and "Invalid scope" in err, err)
        ck("the slot now says it can only read, and what to do for a key",
           pub()["connected"] and "only read" in pub().get("write_error", "")
           and "key that has write access" in pub()["write_error"], pub())
        ck("no token in it", GOOD_KEY not in json.dumps(pub()))
        first = linear.get_connection(store)["write_refused_at"]
        await write(store)
        ck("a second refusal keeps the first time", linear.get_connection(store)["write_refused_at"] == first)

        print("== a new connection clears it ==")
        r = await save_key()
        ck("saving the key again clears the reason", "write_error" not in pub()
           and "write_refused_at" not in linear.get_connection(store), r.text)

        print("== the Tares Cloud connection ==")
        r = await cx.put(CLOUD, json={"token": "cloud-access-1", "expires_at": 4102444800,
                                      "account": acct, "sign_in": True})
        ck("connected as cloud", r.json()["kind"] == "cloud" and "write_error" not in r.json(), r.text)
        await write(store)
        ck("a refused write says to connect Linear again",
           "Connect Linear again" in pub().get("write_error", ""), pub())
        r = await cx.put(CLOUD, json={"token": "cloud-access-1", "expires_at": 4102444800,
                                      "account": acct})
        ck("a renewal does not clear it: the token's scopes did not change",
           "Connect Linear again" in r.json().get("write_error", ""), r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-2", "expires_at": 4102444800,
                                      "account": acct, "sign_in": True, "scopes": "read,write"})
        ck("signing in again (Connect again) clears it", "write_error" not in r.json(), r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-3", "expires_at": 4102444800,
                                      "account": acct, "sign_in": True, "scopes": ["read"]})
        ck("a sign-in granted without write says so at once",
           "Connect Linear again" in r.json().get("write_error", ""), r.text)
        r = await cx.put(CLOUD, json={"token": "cloud-access-1", "expires_at": 4102444800,
                                      "account": acct, "sign_in": True})
        ck("a sign-in that names no scopes is not marked", "write_error" not in r.json(), r.text)

        print("== what does not mark the connection ==")
        STATE["write_error"] = "Entity not found: Issue"
        err = await write(store)
        ck("another refusal raises", err is not None and "Entity not found" in err, err)
        ck("and leaves the connection alone", "write_error" not in pub())
        STATE["write_error"] = SCOPE
        other = {"kind": "api_key", "token": GOOD_KEY}
        err = await write(store, conn=other)
        ck("a write made with a credential that is not the saved one raises",
           err is not None and "Invalid scope" in err, err)
        ck("and does not mark the saved connection", "write_error" not in pub())
        err = await read(store)
        ck("a refused read raises but is not a refused write", err is not None and "Invalid scope" in err, err)
        ck("and does not mark the connection", "write_error" not in pub())
        r = await save_key()
        STATE["swap"] = lambda: STORE.patch_connection("tickets", "linear", {"api_key": "lin_api_newer"})
        err = await write(store)
        STATE["swap"] = None
        ck("a write refused with a key that was replaced meanwhile raises", err is not None and "Invalid scope" in err, err)
        ck("and does not mark the new key", "write_refused_at" not in linear.get_connection(store))

        print("== a write that goes through clears it ==")
        r = await save_key()
        await write(store)
        ck("marked again by a refusal", "only read" in pub().get("write_error", ""))
        STATE["write_error"] = None
        ck("a write that goes through returns no error", await write(store) is None)
        ck("and clears the reason", "write_error" not in pub()
           and "write_refused_at" not in linear.get_connection(store))
        STATE["write_error"] = SCOPE

        await forget()
        err = await write(store)
        ck("with no connection there is nothing to mark", err is not None and "not connected" in err, err)
        ck("and the slot shows none", pub()["connected"] is False and "write_error" not in pub(), pub())

        print("== old console words are gone ==")
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        text = ""                                  # every console file: the Linear copy may sit in any
        for root, _, files in os.walk(os.path.join(here, "ui", "src")):
            for f in files:
                if f.endswith((".ts", ".tsx")):
                    text += open(os.path.join(root, f), encoding="utf-8").read().lower()
        ck("the console no longer says Tares only reads Linear", bool(text) and "never writes" not in text
           and "only reads" not in text and "read access is enough" not in text)
        await cx.aclose()


if __name__ == "__main__":
    asyncio.run(main())
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)
