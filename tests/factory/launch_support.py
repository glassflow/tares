#!/usr/bin/env python3
"""Support for the launch tests (tests/test_crew_launch.py, the `launch_*` scenarios of parity.py): a fake
Tares, a copy of the kit, and a driver that runs one function of the launch code.

    launch_support.py <function> [arguments]

The driver runs in a throwaway crew (the environment parity.crew_env gives: the crew home is
<tmp>/crew, the fake Claude Code is CLAUDE_BIN). It starts a fake Tares on a free port of its own, makes
<tmp>/kit as a copy of claude-plugin, and then calls the function of tares.crew.launch with a TaresClient on
the same fake Tares. It prints what the function prints and exits as it does. Functions:
write_settings, launch, boot_prompt, compact_window, kit_version, parent_role,
level_rank, level_text, check_model, plugin_flags, idle_wake_on, idle_wake_note, pace_round (the pace pass of one
watch round), pace_down (what the revive step asks of the pace for stations that are down or up), idle_wake_round (the
idle-wake pass of one watch round), and the whole commands `spawn` (cmd_spawn of tares.crew.stations), `revive`,
`restart` and `retire` (cmd_revive, cmd_restart and cmd_retire of tares.crew.lifecycle), and `launch_plan` (cmd_launch_plan of
tares.crew.stations, TR-867). `watch_regrant` is one
round of the watch's regrant step (TR-960): regrant.step of tares.crew. The word {TMP} in an argument is the temp
folder.

Environment: LAUNCH_WORLD is JSON for the fake Tares (settings, projects, grants, token, health,
grants_status, launch_status, launch_detail, launch; the fake serves the launch route with a spec the real
runtime builds, tests/factory/fake_launch.py); LAUNCH_SETUP is JSON for the crew home, made on the first call (crew: keys merged into
crew.json, stations: stations.json, token: the crew's key file; a later call's crew: keys are merged
into the crew.json again). {TMP} in either is the temp folder.

Standard library only.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from fake_launch import launch_answer  # noqa: E402

IDENTITY_HEADERS = ("X-Tares-Station", "X-Tares-Role", "X-Tares-Parent", "X-Tares-Crew", "X-Tares-Machine",
                    "X-Tares-Project", "X-Tares-Runtime")
from fake_rules import RULES_PATH, grants_answer, rules_answer  # noqa: E402

# What the fake's /mcp lists as its tools: the two a station's crew code relies on (the check before a prompt,
# and a message to another station), with the shapes the real server gives them.
MCP_TOOLS = [
    {"name": "list_crew", "description": "The stations of your crew.",
     "inputSchema": {"type": "object", "properties": {"mine": {"type": "boolean"}}}},
    {"name": "send_to_station", "description": "Send another station of your crew a message.",
     "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}, "message": {"type": "string"}},
                     "required": ["to", "message"]}},
]


def send_to_station_answer(headers, arguments) -> str:
    """What the real `send_to_station` answers (tares/mcp_factory.py), from the caller's identity headers."""
    args = arguments if isinstance(arguments, dict) else {}
    me, runtime = headers.get("X-Tares-Station") or "", headers.get("X-Tares-Runtime") or ""
    to, message = str(args.get("to") or "").strip(), str(args.get("message") or "").strip()
    if not me:
        return json.dumps({"error": "only a factory station sends a station a message; a person answers on the desk"})
    if runtime not in ("codex", "github_copilot"):
        return json.dumps({"error": "send_to_station is for a station on Codex or GitHub Copilot CLI"})
    if not to or not message:
        return json.dumps({"error": "name the station (`to`) and give the message"})
    return json.dumps({"queued": True, "from": me, "to": to,
                       "delivery": "between that station's turns, once; kept while it is stopped"})
PLUGIN = ROOT / "claude-plugin"

DEFAULT_WORLD = {
    "settings": {"autonomy": "L4-ship", "releaser": False, "release_profile": "kind",
                 "prod_pattern": "(^|[-_.])(prod|production)([-_.]|$)", "challenger": False, "builders_max": 2},
    "projects": [],
    "grants": {"all": "", "projects": {}},
    "token": "",             # when set, Tares wants this key as a Bearer token
    "health": True,
    "mcp": True,             # does POST /mcp answer `initialize` like an MCP server (the spawn command wants one)
    "mcp_tool": "[]",        # the text a tool call at /mcp answers with, for a key the cell takes
    "mcp_key": None,         # the key the cell takes from a tool call at /mcp, when it is another than `token`
    "mcp_wait": 0.0,         # seconds POST /mcp takes before it answers (an endpoint that hangs)
    "desk": [],              # the desk's items, as POST /api/desk files them (FakeTares.reply answers one as a person)
    "answers": [],           # the cell's record of answers people gave (GET /api/answers)
    "ingested": [],          # every fact a station's recorder posted to /ingest/codex or /ingest/github_copilot, in order
    "ingest_fail": 0,        # how many of those posts to take and then answer 500, as if the answer was lost
    "copilot_limits": [],    # every reading a Copilot crew sent (PUT /api/crew/copilot-limits), in order; the pace
                             # GET /api/crew/pace?runtime=github_copilot answers is the cell's own, worked out from
                             # the last one (tares/copilot_usage.py), unless `routes` answers that path
    "copilot_plan": None,    # the reading the cell keeps of them (the one read last), with when it was read (a
                             # test may age it)
    "settings_status": 200,  # the status of GET /api/crew/settings
    "grants_status": 200,    # the status of GET /api/grants
    "capabilities": ["integrations", "merge_queue", "guardrail_rules", "launch_spec"],   # what /health lists
    "rules_status": 200,     # the status of GET /api/factory/guardrails/rules
    "rules": None,           # its body; None: Tares renders the defaults and the world's grants (fake_rules.py)
    "launch_status": 200,    # the status of GET /api/factory/stations/<station>/launch (not 200: that status, {"detail": ...})
    "launch_detail": "launch",   # the "detail" of that answer
    "launch": None,          # its body; None: the real runtime builds the spec (fake_launch.py), from the rules above
    "runtime": "claude_code",   # the factory's runtime: the spec is built by that one (`codex` for the Codex runtime)
    "runtime_param": True,   # the launch route builds the runtime a crew names (TR-1881); False: a cell from before it
    "routes": {},            # any other GET: "<path>[?query]" -> [status, body] (the full path with its query wins over the path)
}


class _Settings:
    """The one cell setting the fake keeps, for the cell's own code to save and read a Copilot crew's quota."""

    def __init__(self, world: dict):
        self.world = world

    def set_setting(self, _key: str, value: str) -> None:
        self.world["copilot_plan"] = value

    def get_setting(self, _key: str):
        return self.world.get("copilot_plan")

    def change_setting(self, _key: str, decide):
        """As the cell's store: what `decide` answers is written, None leaves the value (one thread serves a request)."""
        new = decide(self.world.get("copilot_plan"))
        if new is not None:
            self.world["copilot_plan"] = new
        return self.world.get("copilot_plan")


class FakeTares:
    """A Tares that answers /health, /api/crew/settings, /api/crew/projects and /api/grants from a world."""

    def __init__(self, world: dict | None = None):
        self.world = {**copy.deepcopy(DEFAULT_WORLD), **(world or {})}
        self.log: list = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a):
                pass

            def _send(self, code, body):
                raw = (body if isinstance(body, str) else json.dumps(body)).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True   # the client left before the answer (`mcp_wait`): nothing to say

            def do_PUT(self):
                # the factory's runtime slot (tares factory runtime, TR-1600): an admin key sets it
                w = outer.world
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.log.append({"path": self.path, "method": "PUT", "body": raw.decode("utf-8", "replace")})
                if w["token"] and self.headers.get("Authorization") != f"Bearer {w['token']}":
                    return self._send(401, {"detail": "unauthorized"})
                if urlparse(self.path).path == "/api/factory/integrations/runtime":
                    if not w.get("admin", True):
                        return self._send(403, {"detail": "this needs the admin scope"})
                    w["runtime"] = json.loads(raw or b"{}").get("name") or w["runtime"]
                    return self._send(200, {"slot": "runtime", "integration": w["runtime"]})
                if urlparse(self.path).path == "/api/crew/settings":   # the setup's answers (TR-1853)
                    w["settings"].update(json.loads(raw or b"{}"))
                    return self._send(200, w["settings"])
                if urlparse(self.path).path == "/api/crew/copilot-limits":   # a Copilot crew's quota (TR-1885)
                    from datetime import datetime, timezone

                    from tares import copilot_usage
                    body = json.loads(raw or b"{}")
                    if not isinstance(body.get("quota"), dict):
                        return self._send(400, {"detail": "quota must be an object"})
                    w["copilot_limits"].append(body)
                    reading, kept = copilot_usage.keep(_Settings(w), body, "local", datetime.now(timezone.utc))
                    return self._send(200, {"quotas": len(reading["quotas"]), "kept": kept})
                return self._send(404, {"detail": "no"})

            def do_POST(self):
                # /mcp answers as the real endpoint does (tares/mcp_server.py): `initialize` wants a bearer, any
                # bearer, when the server has a key of its own; a tool call is passed on to the cell, and a key the
                # cell refuses comes back as the tool's text, "error 401: ...", with no error flag
                auth = self.headers.get("Authorization")
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/mcp" and outer.world.get("mcp_wait"):
                    time.sleep(float(outer.world["mcp_wait"]))
                try:
                    asked = json.loads(raw.decode() or "{}")
                except ValueError:
                    asked = {}
                asked_list = asked if isinstance(asked, list) else [asked]
                asked = asked if isinstance(asked, dict) else {}
                params = asked.get("params") if isinstance(asked.get("params"), dict) else {}
                outer.log.append({"path": self.path, "auth": auth, "post": True, "method": asked.get("method"),
                                  "tool": params.get("name"), "arguments": params.get("arguments"),
                                  **{h.lower(): self.headers.get(h) for h in IDENTITY_HEADERS if self.headers.get(h)}})
                w = outer.world
                if self.path == "/mcp" and w["mcp"]:
                    if w["token"] and not auth:
                        return self._send(401, {"detail": "unauthorized"})
                    method = str(asked.get("method") or "")
                    if method.startswith("notifications/"):
                        return self._send(202, "")
                    if method == "tools/list":
                        return self._send(200, {"jsonrpc": "2.0", "id": asked.get("id"), "result": {"tools": MCP_TOOLS}})
                    if method == "tools/call":
                        text = w["mcp_tool"]
                        if w["token"] and auth != f"Bearer {w['mcp_key'] or w['token']}":
                            text = "error 401: authentication required"
                        elif params.get("name") == "send_to_station":
                            text = send_to_station_answer(self.headers, params.get("arguments"))
                        return self._send(200, {"jsonrpc": "2.0", "id": asked.get("id"),
                                                "result": {"content": [{"type": "text", "text": text}]}})
                    if method == "ping":
                        return self._send(200, {"jsonrpc": "2.0", "id": asked.get("id"), "result": {}})
                    return self._send(200, {"jsonrpc": "2.0", "id": asked.get("id", 1), "result": {
                        "protocolVersion": params.get("protocolVersion") or "2025-03-26",
                        "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}}})
                # the desk, as the cell keeps it (tares/factory_api.py): a station files nothing unless it is the
                # orchestrator, and answers nothing at all
                u = urlparse(self.path)
                if w["token"] and auth != f"Bearer {w['token']}":
                    return self._send(401, {"detail": "unauthorized"})
                if u.path in ("/ingest/codex", "/ingest/github_copilot"):
                    w["ingested"].extend(asked_list)
                    if w["ingest_fail"]:
                        w["ingest_fail"] -= 1
                        return self._send(500, {"detail": "the answer was lost"})
                    return self._send(200, {"ok": True})
                if u.path == "/api/desk":
                    if self.headers.get("X-Tares-Station") and self.headers.get("X-Tares-Role") != "orchestrator":
                        return self._send(403, {"detail": "only the orchestrator may do this"})
                    n = len(w["desk"]) + 1
                    item = {"id": f"dk_{n:04d}", "number": n, "label": f"D{n}", "state": "open",
                            **{k: asked.get(k) for k in ("question", "recommendation", "why", "options", "context",
                                                         "station", "project", "blocking", "asked_by", "command")}}
                    w["desk"].append(item)
                    return self._send(201, item)
                parts = u.path.strip("/").split("/")
                if len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "takeover":
                    # the person takes a project back (tares/factory_api.py): it leaves the crew's list for releasing
                    w.setdefault("takeovers", []).append({"project": parts[2], "words": asked.get("words")})
                    held = [x for x in w.get("projects") or [] if isinstance(x, dict) and x.get("id") == parts[2]]
                    if held:
                        w["projects"] = [x for x in w["projects"] if x not in held]
                        w["releasing"] = [*(w.get("releasing") or []), {"id": parts[2], "name": held[0].get("name")}]
                    return self._send(200, {"ok": True})
                if len(parts) == 4 and parts[:2] == ["api", "desk"]:
                    found = [d for d in w["desk"] if parts[2] in (d["label"], d["id"])]
                    if not found:
                        return self._send(404, {"detail": f"no desk item {parts[2]!r}"})
                    if parts[3] in ("reply", "allow", "answer") and self.headers.get("X-Tares-Station"):
                        return self._send(403, {"detail": "a person answers this in the console"})
                    if parts[3] == "withdraw":
                        if found[0]["state"] != "open":
                            return self._send(409, {"detail": f"{found[0]['label']} is already {found[0]['state']}"})
                        found[0].update(state="withdrawn", reason=asked.get("reason"))
                        return self._send(200, found[0])
                return self._send(404, {"detail": "no"})

            def do_GET(self):
                w = outer.world
                u = urlparse(self.path)
                outer.log.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if u.path == "/health":
                    return self._send(200 if w["health"] else 503, {"status": "ok", "capabilities": list(w["capabilities"]),
                                                                          **({"github_web_url": w["github_web_url"]} if "github_web_url" in w else {})})
                if u.path == "/mcp":   # the endpoint keeps no stream open for a client (tares/mcp_server.py: stateless)
                    return self._send(405, {"detail": "Method Not Allowed"})
                if w["token"] and self.headers.get("Authorization") != f"Bearer {w['token']}":
                    return self._send(401, {"detail": "unauthorized"})
                if u.path == "/api/crew/settings":
                    # a world that names no idle_wake is a crew that ticks, as the scenarios were recorded; the default
                    # (on) is tested by passing idle_wake None
                    return self._send(w["settings_status"], {"settings": {"idle_wake": False, **w["settings"]}})
                if u.path == "/api/crew/projects":
                    # `releasing`: the projects a person took over that are still being released, when a world has any
                    return self._send(200, {"projects": w["projects"],
                                            **({"releasing": w["releasing"]} if w.get("releasing") else {})})
                if u.path == "/api/grants":
                    if w["grants_status"] != 200:
                        return self._send(w["grants_status"], {"detail": "grants"})
                    q = parse_qs(u.query)
                    if "project" in q:
                        mine = w["grants"]["projects"]
                        if q["project"][0] not in mine:
                            return self._send(404, {"detail": "unknown project"})
                        return self._send(200, grants_answer({"all": w["grants"]["all"], "project": mine[q["project"][0]]}))
                    return self._send(200, grants_answer({"all": w["grants"]["all"]}))
                if "/launch" in u.path:
                    if w["launch_status"] != 200:
                        return self._send(w["launch_status"], {"detail": w["launch_detail"]})
                    if w["launch"] is not None:
                        return self._send(200, w["launch"])
                    hit = launch_answer(self.path, self.headers, w["projects"], outer.rules_for,
                                        w["settings"].get("autonomy", "L4-ship"), outer.url, runtime=w["runtime"],
                                        honour_asked=w.get("runtime_param", True))
                    if hit:
                        return self._send(*hit)
                if u.path == RULES_PATH:
                    if not self.headers.get("X-Tares-Station"):   # the real route: a key alone, with no station, is refused
                        return self._send(403, {"detail": "this needs an admin or a crew station"})
                    if w["rules_status"] != 200:
                        return self._send(w["rules_status"], {"detail": "rules"})
                    if w["rules"] is not None:
                        return self._send(200, w["rules"])
                    q = parse_qs(u.query)
                    ref = (q.get("project") or [""])[0]
                    named = [p for p in w["projects"] if ref in (p.get("id"), p.get("name"))]
                    name = named[0]["name"] if named else ref
                    return self._send(200, rules_answer((q.get("station") or [""])[0], (q.get("role") or ["builder"])[0], name,
                                                        w["grants"]["all"], w["grants"]["projects"].get(name, "")))
                hit = w["routes"].get(self.path) or w["routes"].get(u.path)
                if hit is None and u.path == "/api/crew/pace" and parse_qs(u.query).get("runtime") == ["github_copilot"]:
                    from datetime import datetime, timezone

                    from tares import copilot_usage, factory
                    return self._send(200, copilot_usage.pace(_Settings(w), {"pace": True, **w["settings"]},
                                                              datetime.now(timezone.utc), factory.pace_now))
                if hit:
                    return self._send(hit[0], hit[1])
                if u.path == "/api/desk":
                    want = (parse_qs(u.query).get("state") or ["open"])[0]
                    return self._send(200, {"desk": [d for d in w["desk"] if d["state"] == want]})
                if u.path == "/api/answers":
                    # as the cell does: a desk item is found under any of its ids (question:, permission:, desk:)
                    label = (parse_qs(u.query).get("item") or [""])[0].partition(":")[2]
                    return self._send(200, {"answers": [a for a in w["answers"] if a["id"].partition(":")[2] == label]})
                if u.path == "/api/factory/integrations/effective":   # what a crew that has started nothing asks
                    return self._send(200, {"project": None, "slots": [
                        {"slot": "runtime", "integration": w["runtime"], "title": w["runtime"], "source": "factory",
                         "reason": ""}]})
                return self._send(404, {"detail": "no"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # a short poll interval: shutdown() waits for one, which was half a second per step
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.02), daemon=True)

    def reply(self, label: str, said: str, via: str = "console", by: str = "Pat") -> None:
        """A person answers a desk item, as the console's reply does: the item is closed and the cell's record
        of answers gets a row. `via` and `by` are what that row says of where and who."""
        kind = "question"
        for d in self.world["desk"]:
            if d["label"] == label:
                d["state"] = "answered"
                kind = "permission" if d.get("command") else "question"   # as the cell records it
        self.world["answers"].append({"id": f"{kind}:{label}", "kind": kind, "choice": None, "said": said,
                                      "via": via, "by": by})

    def allow(self, label: str, by: str = "Pat") -> None:
        """A person allows a permission request in the console (a desk item with a command): the item is closed
        and the cell records a decision, not words. The grant it makes is the world's `grants` to change."""
        for d in self.world["desk"]:
            if d["label"] == label:
                d["state"] = "answered"
        self.world["answers"].append({"id": f"permission:{label}", "kind": "permission", "choice": "yes",
                                      "said": "Allowed for every project", "via": "console", "by": by})

    def rules_for(self, name: str, role: str) -> dict:
        """The rendered rules the launch route gives a station of `role` under project `name`."""
        w = self.world
        if w["rules"] is not None:
            return w["rules"]
        return rules_answer("", role, name, w["grants"]["all"], w["grants"]["projects"].get(name, ""))

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------------------------------------
# The throwaway crew

def crew_template() -> dict:
    return json.loads((PLUGIN / "templates" / "crew.json").read_text(encoding="utf-8"))


def merge(base, over):
    """jq's `*`: objects merge key by key, anything else is replaced."""
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = merge(base[k], v) if k in base else v
        return out
    return over


def make_kit(tmp: Path) -> Path:
    """<tmp>/kit: a copy of claude-plugin. Made once."""
    kit = tmp / "kit"
    if not kit.exists():
        shutil.copytree(PLUGIN, kit, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return kit


def make_crew(tmp: Path, setup: dict) -> None:
    """The crew home of a test: crew.json (the template and setup['crew']), stations.json, the key file."""
    home = tmp / "crew"
    if (home / "crew.json").exists():  # a later step: only its crew.json changes are applied
        if setup.get("crew"):
            cfg = merge(json.loads((home / "crew.json").read_text(encoding="utf-8")), setup["crew"])
            (home / "crew.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return
    for d in ("stations", "reports", "worktrees"):
        (home / d).mkdir(parents=True, exist_ok=True)
    cfg = merge(crew_template(), {"human": {"name": "Pat"}, "authorized": {"by": "Pat", "at": "2026-01-01"}})
    cfg = merge(cfg, setup.get("crew") or {})
    (home / "crew.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    (home / "stations.json").write_text(json.dumps(setup.get("stations") or {}, indent=2) + "\n", encoding="utf-8")
    if setup.get("token"):
        (home / ".tares-token").write_text(setup["token"] + "\n", encoding="utf-8")
    for d in setup.get("mkdirs") or []:
        Path(d).mkdir(parents=True, exist_ok=True)
    if setup.get("halt"):  # the crew is halted, for this reason (HALT holds {at, reason}, compact)
        (home / "HALT").write_text(json.dumps({"at": "2026-01-01T00:00:00Z", "reason": setup["halt"]}, separators=(",", ":")) + "\n",
                                   encoding="utf-8")
    for d in setup.get("gitrepos") or []:  # a folder that is a git repository
        Path(d).mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", d], check=True)


def _sub(text: str, tmp: Path) -> str:
    """{TMP} as the plain path, for an argument."""
    return text.replace("{TMP}", str(tmp))


def _sub_json(text: str, tmp: Path) -> str:
    """{TMP} as the path escaped for the inside of a JSON string (a Windows path has backslashes)."""
    return text.replace("{TMP}", json.dumps(str(tmp))[1:-1])


# ---------------------------------------------------------------------------------------------
# The functions

FUNCTIONS = {"write_settings", "launch", "boot_prompt", "compact_window", "kit_version",
             "parent_role", "level_rank", "level_text", "check_model", "plugin_flags", "idle_wake_on",
             "idle_wake_note", "spawn", "revive", "restart", "retire", "pace_round", "pace_down", "watch_regrant",
             "idle_wake_round", "launch_plan"}
NEEDS_TARES = {"write_settings", "launch", "boot_prompt", "idle_wake_on", "spawn", "revive", "restart", "retire", "pace_round",
               "pace_down", "idle_wake_round", "launch_plan"}


def run_python(fn: str, args: list) -> int:
    from tares.crew import launch as L
    from tares.crew import state
    from tares.crew.client import TaresClient
    from tares.crew.errors import CrewError
    from tares.crew.paths import ME, CrewPaths
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", newline="\n")
    paths = CrewPaths.from_env()
    client = TaresClient(paths)
    try:
        if fn in NEEDS_TARES:
            client.prime()
        if fn == "write_settings":
            print(L.write_settings(client, *args))
        elif fn == "launch":
            L.launch(client, *args)
        elif fn == "boot_prompt":
            print(L.boot_prompt(client, *args))
        elif fn == "compact_window":
            print(L.compact_window(paths, client.say))
        elif fn == "kit_version":
            print(L.kit_version(*args))
        elif fn == "parent_role":
            print(L.parent_role(args[0], paths))
        elif fn == "level_rank":
            rank = L.level_rank(args[0])
            if rank is None:
                return 1
            print(rank)
        elif fn == "level_text":
            print(L.level_text(args[0]))
        elif fn == "check_model":
            L.check_model(*args)
        elif fn == "plugin_flags":
            print("\n".join(L.plugin_flags()))
        elif fn == "idle_wake_on":
            return 0 if L.idle_wake_on(client) else 1
        elif fn == "idle_wake_note":
            print(L.idle_wake_note())
        elif fn == "pace_round":
            from tares.crew import pace
            pace.step(paths)
        elif fn == "pace_down":
            from tares.crew import pace
            seam = pace.Seam()
            for a in args:
                s, _, o = a.rpartition(":")
                if o == "up":
                    seam.revived(paths, s)
                    continue
                if seam.closed(paths):
                    seam.hold_down(paths, s)
                    continue
                fresh, pprompt = "", ""
                if seam.stopped(paths, s):
                    if seam.tried(paths, s):
                        fresh, pprompt = " --fresh", seam.fresh_prompt(paths, s)
                    else:
                        pprompt = seam.resume_prompt(paths)
                print(f"revive {s}{fresh}: {pprompt}")
                if o == "ok":
                    seam.revived(paths, s)
                elif pprompt and not fresh:
                    seam.mark_tried(paths, s)
        elif fn == "idle_wake_round":
            from tares.crew import idle_wake
            idle_wake.step(paths)
        elif fn == "spawn":
            from tares.crew import stations
            return stations.cmd_spawn(["spawn", *args], dict(os.environ))
        elif fn == "launch_plan":
            from tares.crew import stations
            return stations.cmd_launch_plan(["launch-plan", *args], dict(os.environ))
        elif fn in ("revive", "restart", "retire"):
            from tares.crew import lifecycle
            return getattr(lifecycle, f"cmd_{fn}")([fn, *args], dict(os.environ))
        elif fn == "watch_regrant":
            from tares.crew import regrant
            regrant.step(paths)
        else:
            print(f"launch_support: no function {fn}", file=sys.stderr)
            return 2
    except CrewError as e:
        print(f"{ME}: {e}", file=sys.stderr)
        return 1
    finally:
        client.close()
    return 0


def main(argv: list) -> int:
    if not argv or argv[0] not in FUNCTIONS:
        print(__doc__, file=sys.stderr)
        return 2
    fn, args = argv[0], argv[1:]
    tmp = Path(os.environ["FACTORY_CREW_HOME"]).parent
    args = [_sub(a, tmp) for a in args]
    setup = json.loads(_sub_json(os.environ.get("LAUNCH_SETUP") or "{}", tmp))
    world = json.loads(_sub_json(os.environ.get("LAUNCH_WORLD") or "{}", tmp))
    kit = make_kit(tmp)
    make_crew(tmp, setup)
    with FakeTares(world) as tares:
        try:
            os.environ.update(TARESD_URL=tares.url, TARES_PLUGIN_DIR=str(kit))
            if fn == "spawn":  # the spawn command wants the crew's MCP endpoint, which the settings checks leave at its default
                os.environ["TARES_FACTORY_MCP_URL"] = tares.url + "/mcp"
            sys.path.insert(0, str(ROOT))
            return run_python(fn, args)
        finally:
            # the address of every GET the command made, appended to <tmp>/urls, read from the Tares side
            with open(tmp / "urls", "a", encoding="utf-8", newline="\n") as f:
                f.writelines(e["path"] + "\n" for e in tares.log if not e.get("post"))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
