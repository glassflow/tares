"""A cell API key can expire (TR-1759): POST /api/keys takes ttl_seconds, the key works until then
and no lookup finds it after; a key without a TTL never expires. The clock is patched in the store,
since the shortest TTL is 60 seconds.

Run: python tests/test_api_key_expiry.py
"""
import asyncio
import os
import tempfile
from datetime import timedelta

TMP = tempfile.mkdtemp(prefix="tares-key-expiry-")
ROOT = "root-token-key-expiry"
os.environ["TARES_HOME"] = os.path.join(TMP, "home")
os.environ["TARES_AUTH_TOKEN"] = ROOT
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-not-a-real-key"

import hashlib

import httpx

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def H(tok):
    return {"Authorization": f"Bearer {tok}"}


async def main():
    from tares import daemon
    from tares import store as store_mod
    app = daemon.make_app()
    store = app.state.store
    async with app.router.lifespan_context(app):
        cx = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers=H(ROOT))

        async def mk(**body):
            return await cx.post("/api/keys", json={"name": "k", "scopes": ["read"], **body})

        async def who(secret):
            return (await cx.get("/api/whoami", headers=H(secret))).status_code

        forever, short, long_ = await mk(), await mk(ttl_seconds=60), await mk(ttl_seconds=3600)
        ck("a key with no TTL has expires_at null", forever.status_code == 201
           and forever.json()["expires_at"] is None, forever.text)
        ck("a key with a TTL answers its expires_at", short.status_code == 201
           and short.json()["expires_at"] is not None, short.text)
        listed = {k["id"]: k["expires_at"] for k in (await cx.get("/api/keys")).json()["keys"]}
        ck("GET /api/keys lists expires_at", listed[forever.json()["id"]] is None
           and listed[short.json()["id"]] is not None, str(listed))
        for bad in (59, 2592001, "60", 1.5, True, 0, -5):
            r = await mk(ttl_seconds=bad)
            ck(f"ttl_seconds {bad!r} is refused", r.status_code == 400, r.text)
        r = await mk(ttl_seconds=2592000)
        ck("the longest TTL is accepted", r.status_code == 201, r.text)

        secrets = [forever.json()["secret"], short.json()["secret"], long_.json()["secret"]]
        ck("every key works before its time", [await who(s) for s in secrets] == [200, 200, 200])
        bound = await mk(ttl_seconds=60, person_id="local")
        kid = bound.json()["id"]
        ck("a bound key names its person", store.key_person_id(kid) == "local", bound.text)

        real = store_mod.now_utc
        store_mod.now_utc = lambda: real() + timedelta(seconds=61)
        try:
            ck("a 60 second key answers 401 after its time", await who(secrets[1]) == 401)
            ck("find_api_key does not find it", store.find_api_key(
                hashlib.sha256(secrets[1].encode()).hexdigest()) is None)
            ck("key_person_id does not find an expired key", store.key_person_id(kid) is None)
            ck("a key with no TTL still works", await who(secrets[0]) == 200)
            ck("a longer TTL still works", await who(secrets[2]) == 200)
            ck("the expired key is still listed, for the admin to see",
               any(k["id"] == short.json()["id"] for k in (await cx.get("/api/keys")).json()["keys"]))
        finally:
            store_mod.now_utc = real
        await cx.aclose()


asyncio.run(main())
print(f"\n{P} passed, {F} failed")
raise SystemExit(1 if F else 0)
