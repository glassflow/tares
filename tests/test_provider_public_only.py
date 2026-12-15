"""TARES_PROVIDER_PUBLIC_ONLY (tares/outbound.py, TR-1968): on a hosted cell, a model provider address
typed into the console must be a public one, when it is saved and on every call.

Run: .venv/bin/python tests/test_provider_public_only.py   (in-process daemon, no external services)
"""
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DB = os.path.join(tempfile.mkdtemp(), "provider_public_only")
shutil.rmtree(DB, ignore_errors=True)
os.environ["TARES_HOME"] = DB
os.environ["TARES_OTLP_GRPC_PORT"] = "off"
for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "TARES_ANTHROPIC_BASE",
            "OPENAI_API_KEY", "OPENAI_BASE_URL", "TARES_MODEL_PROVIDER", "TARES_AUTH_TOKEN",
            "TARES_PLATFORM_PROVIDER_URL", "TARES_PLATFORM_PROVIDER_KIND", "TARES_PROVIDER_PUBLIC_ONLY"):
    os.environ.pop(var, None)

import httpx

from tares import outbound
from tares import providers as pv

PASS = FAIL = 0
HITS: list = []          # every request the local server got
ANSWER = [200, {"data": [{"id": "m-1"}]}]


def ck(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1; print(f"  ok   {label}")
    else:
        FAIL += 1; print(f"  FAIL {label}  {detail}")


class Stub(BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append(self.path)
        out = json.dumps(ANSWER[1]).encode()
        self.send_response(ANSWER[0])
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self.do_GET()

    def log_message(self, *a):
        pass


NAMES: dict = {}         # what a host name resolves to, for the tests that need a public one
_real = socket.getaddrinfo


def _lookup(host, *a, **k):
    if host in NAMES:
        if NAMES[host] is None:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
                for ip in NAMES[host]]
    return _real(host, *a, **k)


socket.getaddrinfo = _lookup


class Inner(httpx.AsyncBaseTransport):
    """Stands where the network would be: records the request, fails for the addresses in `down`."""
    def __init__(self, down=(), redirect=None):
        self.seen, self.down, self.redirect = [], down, redirect

    async def handle_async_request(self, request):
        self.seen.append(request)
        if request.url.host in self.down:
            raise httpx.ConnectError("down")
        if self.redirect:
            return httpx.Response(302, headers={"location": self.redirect})
        return httpx.Response(200, json={"ok": True})


async def raised(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        return e
    return None


async def model_calls(store, pid):
    """Both ways a summary or an answer calls the model; the errors they raise."""
    provider = pv.resolve_provider(store, pid)[0]
    args = dict(model="m", system="", tools=[], messages=[{"role": "user", "content": "hi"}], max_tokens=5)

    async def streamed():
        async for _ in provider.stream(**args):
            pass
    return await raised(provider.complete(**args)), await raised(streamed())


def says_internal(e):
    return isinstance(e, outbound.AddressRefused) and e.reason == "internal"


async def main():
    from tares.daemon import make_app
    server = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{server.server_port}"
    app = make_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                     timeout=30) as cx:
            store = app.state.store

            async def save(url, name="Mine", kind="openai_compatible", pid="new"):
                return await cx.put(f"/api/settings/providers/{pid}", json={
                    "kind": kind, "name": name, "base_url": url, "key": "k"})

            def row(d, pid):
                return next((p for p in d["providers"] if p["id"] == pid), None)

            print("== self-hosted: a local model is fine ==")
            r = await save(f"{local}/v1", "Local")
            ck("saved, and its models are read", r.status_code == 200 and row(r.json(), "local")["models"] == ["m-1"], r.text[:200])
            r = await cx.put("/api/settings/gateway", json={"url": local, "token": "t"})
            ck("a local gateway saves", r.status_code == 200, r.text[:200])

            print("== an endpoint's answer is not shown ==")
            ANSWER[:] = [422, {"detail": "PRIVATE-BODY"}]
            r = await cx.post("/api/settings/providers/local/models")
            ck("the status is, the body is not", "422" in r.json()["error"] and "PRIVATE-BODY" not in r.text, r.text[:300])
            ANSWER[0] = 401
            r = await cx.post("/api/settings/providers/local/models")
            ck("the same for a refused key", "rejected the key (401)" in r.json()["error"] and "PRIVATE-BODY" not in r.text, r.text[:300])
            ANSWER[:] = [200, {"data": [{"id": "m-1"}]}]

            print("== hosted: entries saved before are not called ==")
            os.environ["TARES_PROVIDER_PUBLIC_ONLY"] = "1"
            HITS.clear()
            r = await cx.post("/api/settings/providers/local/models")
            ck("listing models is refused", "internal address" in r.json()["error"], r.text[:300])
            ck("the row says what to do", row(r.json(), "local")["models_problem"] == "this is an internal address; use a public URL", r.text[:300])
            for pid in ("local", "anthropic"):
                done, streamed = await model_calls(store, pid)
                ck(f"{pid}: a model call is refused", says_internal(done), repr(done))
                ck(f"{pid}: a streamed call is refused", says_internal(streamed), repr(streamed))
            ck("nothing was sent", HITS == [], str(HITS))

            print("== hosted: an internal address is not saved ==")
            NAMES.update({"inside.example": ["10.1.2.3"], "mixed.example": ["93.184.216.34", "10.1.2.3"],
                          "public.example": ["93.184.216.34"], "gone.example": None})
            before = store.get_setting(pv.SETTING)
            for url in (f"{local}/v1", "http://localhost:4000/v1", "http://[::1]/v1", "http://10.0.0.5/v1",
                        "http://172.16.0.1", "http://192.168.1.1", "http://100.64.0.1", "http://169.254.169.254/latest",
                        "http://[::ffff:10.0.0.5]/v1", "http://[fd00::1]/v1", "http://0.0.0.0", "http://2130706433/",
                        "https://inside.example/v1", "https://mixed.example/v1", "http://u:p@127.0.0.1/config?"):
                r = await save(url, "Bad")
                ck(f"refused: {url}", r.status_code == 400 and "internal address" in r.text, r.text[:200])
            ck("nothing was stored", store.get_setting(pv.SETTING) == before)
            r = await save(local, pid="anthropic", kind="anthropic")
            ck("the Anthropic base URL too", r.status_code == 400, r.text[:200])
            r = await cx.put("/api/settings/gateway", json={"url": "http://10.0.0.5", "token": ""})
            ck("and the gateway setting", r.status_code == 400 and store.get_setting("gateway_url") == local, r.text[:200])
            r = await save("not a url", "Bad")
            ck("a bad URL still says so", r.status_code == 400 and "http(s) URL" in r.text, r.text[:200])
            ck("nothing was sent", HITS == [], str(HITS))
            r = await save("https://gone.example/v1", "Gone")
            ck("a name that does not resolve is saved, and says why", r.status_code == 200
               and "does not resolve" in row(r.json(), "gone")["models_problem"], r.text[:300])
            NAMES["gone.example"] = ["127.0.0.1"]
            r = await cx.post("/api/settings/providers/gone/models")
            ck("...and is refused once it points inside", "internal address" in r.json()["error"], r.text[:300])

            print("== hosted: the platform's own provider may be internal ==")
            os.environ["TARES_PLATFORM_PROVIDER_URL"] = f"{local}/v1"
            os.environ["TARES_PLATFORM_PROVIDER_KEY"] = "pk"
            HITS.clear()
            r = await cx.post("/api/settings/providers/platform/models")
            ck("it lists its models", r.json()["error"] == "" and r.json()["models"] == ["m-1"], r.text[:300])
            done, _ = await model_calls(store, "platform")
            ck("and takes calls", done is None and any("chat/completions" in h for h in HITS), f"{done!r} {HITS}")

            print("== the request goes to the address that was checked ==")
            inner = Inner()
            async with httpx.AsyncClient(transport=outbound.PublicTransport(inner)) as c:
                r = await c.post("https://public.example/v1/x?q=1", json={"a": 1})
            got = inner.seen[0]
            ck("by address, with the name kept for Host and TLS", r.status_code == 200
               and str(got.url) == "https://93.184.216.34/v1/x?q=1" and got.headers["host"] == "public.example"
               and got.extensions["sni_hostname"] == "public.example", f"{got.url} {got.headers} {got.extensions}")
            NAMES["two.example"] = ["2606:4700::1111", "93.184.216.34"]
            inner = Inner(down=("2606:4700::1111",))
            async with httpx.AsyncClient(transport=outbound.PublicTransport(inner)) as c:
                r = await c.get("https://two.example/")
            ck("the next address is tried when one is down", r.status_code == 200 and len(inner.seen) == 2)
            inner = Inner(redirect="http://127.0.0.1/secret")
            async with httpx.AsyncClient(transport=outbound.PublicTransport(inner), follow_redirects=True) as c:
                e = await raised(c.get("https://public.example/"))
            ck("a redirect inside is refused", says_internal(e) and len(inner.seen) == 1, repr(e))
    server.shutdown()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


sys.exit(asyncio.run(main()))
