"""The cell's platform provider can be an Anthropic endpoint (tares/providers.py): with
TARES_PLATFORM_PROVIDER_KIND=anthropic the default provider's completion call reaches a Messages
API gateway with the key in x-api-key; the default kind stays OpenAI-compatible.

Run: python tests/test_platform_provider_kind.py   (a local fake gateway, no external services)
"""
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for var in list(os.environ):
    if var.startswith(("ANTHROPIC_", "OPENAI_", "TARES_PLATFORM_PROVIDER_", "TARES_MODEL")):
        os.environ.pop(var)

from tares import providers as pv
from tares.models import AnthropicProvider, OpenAIProvider

SEEN = []


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self):
        SEEN.append({"path": self.path, "key": self.headers.get("x-api-key")})
        out = json.dumps({"data": [{"id": "claude-gw-1"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"path": self.path, "key": self.headers.get("x-api-key"), "body": body})
        out = json.dumps({"content": [{"type": "text", "text": "standup ok"}], "model": body["model"],
                          "usage": {"input_tokens": 3, "output_tokens": 2}}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a):
        pass


class Store:
    """providers.py reads and writes only settings; a cell with none saved."""
    def __init__(self):
        self.settings = {}

    def get_setting(self, key):
        return self.settings.get(key)

    def set_setting(self, key, value):
        self.settings[key] = value


FAIL = 0


def ck(label, cond, detail=""):
    global FAIL
    FAIL += not cond
    print(f"  {'ok  ' if cond else 'FAIL'} {label}  {'' if cond else detail}")


async def main():
    server = HTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    store = Store()
    os.environ.update({"TARES_PLATFORM_PROVIDER_URL": url + "/", "TARES_PLATFORM_PROVIDER_KEY": "sk-gw"})

    print("== default kind: unchanged ==")
    p, _ = pv.resolve_provider(store)
    ck("an OpenAI-compatible provider with the key as a bearer",
       isinstance(p, OpenAIProvider) and p.headers == {"Authorization": "Bearer sk-gw"}, str(p.__dict__))

    print("== kind anthropic ==")
    os.environ["TARES_PLATFORM_PROVIDER_KIND"] = "anthropic"
    os.environ["TARES_PLATFORM_PROVIDER_MODEL"] = "claude-gw-1"
    p, origin = pv.resolve_provider(store)
    ck("the platform entry is the default and an Anthropic provider", isinstance(p, AnthropicProvider)
       and pv.default_id(store) == "platform" and origin == "env:TARES_PLATFORM_PROVIDER_URL", str(p))
    model = pv.default_model_for(store, None)
    ck("TARES_PLATFORM_PROVIDER_MODEL is the entry's default model", model == "claude-gw-1", model)
    reply = await p.complete(model=model, system="s", tools=[], max_tokens=50, tools_allowed=False,
                             messages=[{"role": "user", "content": "the day"}])
    ck("the call reached the gateway's Messages route with the key in x-api-key",
       reply.text == "standup ok" and SEEN[-1]["path"] == "/v1/messages" and SEEN[-1]["key"] == "sk-gw"
       and SEEN[-1]["body"]["model"] == "claude-gw-1", str(SEEN[-1:]))
    await pv.discover_env_entries(store)
    stored = next((e for e in pv._stored(store) if e["id"] == "platform"), {})
    ck("startup discovery listed the models from /v1/models with x-api-key",
       SEEN[-1] == {"path": "/v1/models", "key": "sk-gw"} and stored.get("models") == ["claude-gw-1"]
       and not stored.get("models_error"), f"{SEEN[-1:]} {stored}")
    del os.environ["TARES_PLATFORM_PROVIDER_KEY"]
    ck("no key, no provider", pv.resolve_provider(store)[0] is None)
    os.environ["TARES_PLATFORM_PROVIDER_KEY"] = "sk-gw"

    print("== an unknown kind falls back ==")
    os.environ["TARES_PLATFORM_PROVIDER_KIND"] = "bedrock"
    p, _ = pv.resolve_provider(store)
    ck("to OpenAI-compatible", isinstance(p, OpenAIProvider) and pv._platform_env()["kind"] == "openai_compatible", str(p))
    server.shutdown()


asyncio.run(main())
sys.exit(1 if FAIL else 0)
