"""A Copilot station at the real Tares MCP endpoint and the real cell (TR-1886).

tests/test_crew_copilot_mail.py runs the crew's side against a fake Tares. This runs what the fake stands for:
a real `taresd`, a real `tares mcp` over streamable HTTP in front of it, and the requests a Copilot station's
session and its controller make (the crew's key as a bearer, and who the station is in X-Tares-* headers).

 a. the ask the controller makes before each delivery (tares/crew/copilot_mcp.py), with a person's own key: it
    goes through;
 b. a wrong key and no key are refused, and the reason holds no key;
 c. a key reads only what its person may: a station whose crew belongs to Bob cannot read Ann's private
    project through any tool, whether the project is named in the call or in the station's own
    X-Tares-Project header, while Ann's station reads it and both read the team's project;
 d. `send_to_station` takes a Copilot station's call, by the runtime its headers name.

Run: python tests/test_mcp_copilot_station.py
"""
import asyncio
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))   # this checkout's tares, for the test and for what it starts
from _env import clean_env, scrub_os_environ
scrub_os_environ()

import httpx

from tares.crew import copilot_mcp
from tares.store import Store

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"), flush=True)


def free_port() -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return str(s.getsockname()[1])


ROOT = "root-" + os.urandom(8).hex()
TMP = tempfile.mkdtemp(prefix="mcp_copilot_station_")
DB = os.path.join(TMP, "cell")
_STRIP = ("FACTORY_STATION", "FACTORY_ROLE", "FACTORY_PARENT", "TARES_PROJECT", "TARES_FACTORY_URL",
          "TARES_FACTORY_TOKEN_FILE", "TARES_AUTH_TOKEN", "TARESD_URL")
BASE = {k: v for k, v in clean_env().items() if k not in _STRIP}
BASE.update(TARES_OTLP_GRPC_PORT="off", HOME=TMP, PYTHONPATH=os.path.dirname(HERE))
PROCS: list = []


def spawn(code: str, env: dict, log: str):
    proc = subprocess.Popen([sys.executable, "-c", code], env={**BASE, **env},
                            stdout=open(os.path.join(TMP, log), "a"), stderr=subprocess.STDOUT)
    PROCS.append(proc)
    return proc


def stop(proc) -> None:
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=15)
    except Exception:
        proc.kill()
        proc.wait()
    PROCS.remove(proc)


def wait_for(url: str, ok=lambda r: r.status_code == 200) -> bool:
    for _ in range(120):
        try:
            if ok(httpx.get(url, timeout=1)):
                return True
        except Exception:
            pass
        time.sleep(0.25)
    return False


def daemon(port: str):
    return spawn("from tares.cli import run_daemon; run_daemon()",
                 {"TARES_HOME": DB, "TARES_CATALOG": os.path.join(TMP, "none.yaml"), "TARES_HOST": "127.0.0.1",
                  "TARES_PORT": port, "TARES_AUTH_TOKEN": ROOT}, "taresd.log")


def new_key(store, kid: str, name: str, person_id: str) -> str:
    secret = f"nvf_{kid}_{kid}-secret-for-the-test"
    store.insert_api_key(kid, name, f"nvf_{kid}", hashlib.sha256(secret.encode()).hexdigest(),
                         ["read", "ingest"], person_id=person_id)
    return secret


def station(key: str, name: str, role: str = "builder", **more) -> dict:
    """The headers a Copilot station's session sends with every request to the endpoint."""
    out = {"X-Tares-Station": name, "X-Tares-Role": role, "X-Tares-Crew": "shop", "X-Tares-Runtime": "github_copilot",
           "X-Tares-Machine": "box-1", **more}
    return {**out, "Authorization": f"Bearer {key}"} if key else out


def where(url: str, headers: dict) -> dict:
    return {"server": "tares", "url": url, "headers": headers, "check": dict(copilot_mcp.CHECK)}


async def call(url, headers, tool, args):
    """One MCP session: initialize, call one tool, return its text."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client(url, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            res = await session.call_tool(tool, args)
            return res.content[0].text if res.content else ""


def main() -> None:
    dport, mport = free_port(), free_port()
    cell = f"http://127.0.0.1:{dport}"
    root = {"Authorization": f"Bearer {ROOT}"}

    # the projects, made by the system credential; then the people, their keys, and Ann's project made private
    first = daemon(dport)
    if not wait_for(f"{cell}/health"):
        ck("the cell is up", False)
        return
    ids = {}
    with httpx.Client(base_url=cell, headers=root, timeout=20) as cx:
        for name, title in (("anns-secret", "SECRET-PLAN-OF-ANN"), ("team-work", "TEAM-NOTE")):
            r = cx.post("/api/projects", json={"template": "custom", "name": name, "objects": []})
            ids[name] = r.json().get("id")
            r = cx.post(f"/api/projects/{ids[name]}/docs", json={"kind": "note", "title": title, "body": "x"})
            ck(f"set up: the project {name} and its doc", bool(ids[name]) and r.status_code == 201, r.text[:200])
            ids[title] = str(r.json().get("id") or "")
    stop(first)
    store = Store(DB, state_dsn="")
    try:
        ann, bob = store.create_person("Ann", "ann@x.dev"), store.create_person("Bob", "bob@x.dev")
        keys = {"ann": new_key(store, "ann00001", "ann's crew", ann["id"]),
                "bob": new_key(store, "bob00001", "bob's crew", bob["id"])}
        store.set_project_lead(ids["anns-secret"], ann["id"])
        store.set_project_scope(ids["anns-secret"], "private")
    finally:
        store.close()

    daemon(dport)
    spawn("from tares.cli import run_mcp; run_mcp()",
          {"TARES_MCP_TRANSPORT": "streamable-http", "TARES_MCP_HOST": "127.0.0.1", "TARESD_URL": cell,
           "TARES_MCP_PORT": mport, "TARES_AUTH_TOKEN": ROOT}, "mcp.log")
    url = f"http://127.0.0.1:{mport}/mcp"
    if not wait_for(f"{cell}/health") or not wait_for(url, ok=lambda r: r.status_code < 500):
        ck("the cell and its MCP endpoint are up", False)
        return

    print("a. the ask, with a key the cell takes")
    for who in ("ann", "bob"):
        why = copilot_mcp.ask(where(url, station(keys[who], f"shop-build-{who}")))
        ck(f"{who}'s station is taken: the endpoint answers, and the read of its crew goes through", why == "", why)

    print("b. a wrong key, and none")
    why = copilot_mcp.ask(where(url, station("nvf_bob00001_not-the-secret", "shop-build-bob")))
    ck("a wrong key is refused by the cell, at the read", why.startswith("tares.list_crew was refused (error 401"), why)
    ck("the reason holds no key", "nvf_" not in why and "Bearer" not in why, why)
    why = copilot_mcp.ask(where(url, station("", "shop-build-bob")))
    ck("no key is refused at the endpoint's first request",
       why.startswith("the MCP server tares refused the station's key at its first request (HTTP 401"), why)
    why = copilot_mcp.ask(where(url, {**station("", "shop-build-bob"), "Authorization": "Bearer"}))
    ck("an empty bearer is refused the same way", "refused the station's key at its first request (HTTP 401" in why, why)

    print("c. a key reads only what its person may")
    secret, team = ids["anns-secret"], ids["team-work"]
    got = asyncio.run(call(url, station(keys["ann"], "shop-build-ann", **{"X-Tares-Project": secret}), "list_docs", {}))
    ck("Ann's station reads her private project", "SECRET-PLAN-OF-ANN" in got, got[:200])
    for label, headers, args in (
            ("named in the call, by id", station(keys["bob"], "shop-build-bob"), {"project": secret}),
            ("named in the call, by name", station(keys["bob"], "shop-build-bob"), {"project": "anns-secret"}),
            ("as the station's own project header", station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": secret}), {}),
            ("as that header, with the orchestrator's role", station(keys["bob"], "shop-orchestrator", "orchestrator",
                                                                     **{"X-Tares-Project": "anns-secret"}), {})):
        got = asyncio.run(call(url, headers, "list_docs", args))
        ck(f"Bob's station does not read it, {label}", "SECRET-PLAN-OF-ANN" not in got and "TEAM-NOTE" not in got, got[:300])
    doc = ids["SECRET-PLAN-OF-ANN"]
    got = asyncio.run(call(url, station(keys["ann"], "shop-build-ann", **{"X-Tares-Project": secret}), "get_doc", {"id": doc}))
    ck("Ann's station reads the doc by its id", "SECRET-PLAN-OF-ANN" in got, got[:200])
    for label, headers, args in (
            ("with the project in its header", station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": secret}), {"id": doc}),
            ("with the project named", station(keys["bob"], "shop-build-bob"), {"id": doc, "project": secret}),
            ("under the team's project", station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": team}), {"id": doc})):
        got = asyncio.run(call(url, headers, "get_doc", args))
        ck(f"Bob's station does not read that doc by its id, {label}", "SECRET-PLAN-OF-ANN" not in got, got[:300])
    got = asyncio.run(call(url, station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": secret}), "list_tickets", {}))
    ck("nor its tickets", got.startswith(("error 404", "name the project", "no project")) or "not found" in got.lower(), got[:300])
    got = asyncio.run(call(url, station(keys["bob"], "shop-build-bob"), "list_projects", {}))
    ck("the list of projects shows Bob's station nothing of it but that it is there", "SECRET-PLAN-OF-ANN" not in got, got[:300])
    with httpx.Client(base_url=cell, timeout=20) as cx:
        r = cx.get(f"/api/projects/{secret}", headers=station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": secret}))
        ck("and the cell itself answers Bob's station 404 for it, whatever its headers say", r.status_code == 404, r.status_code)
    got = asyncio.run(call(url, station(keys["bob"], "shop-build-bob", **{"X-Tares-Project": team}), "list_docs", {}))
    ck("the team's project is read by Bob's station", "TEAM-NOTE" in got, got[:200])

    # a key made for one project (TR-335) reads that project only, whoever the headers say the caller is
    with httpx.Client(base_url=cell, headers=root, timeout=20) as cx:
        made = {name: cx.post(f"/api/projects/{ids[name]}/keys", json={"name": f"{name} only"}).json()
                for name in ("anns-secret", "team-work")}
    pk = {name: str(doc.get("secret") or "") for name, doc in made.items()}
    ck("set up: a project key for each project", all(pk.values()), {k: sorted(v) for k, v in made.items()})
    got = asyncio.run(call(url, station(pk["team-work"], "shop-build-x", **{"X-Tares-Project": team}), "list_docs", {}))
    ck("a station with the team project's key reads the team's project", "TEAM-NOTE" in got, got[:200])
    for label, headers, args in (
            ("named in the call", station(pk["team-work"], "shop-build-x", **{"X-Tares-Project": team}), {"project": secret}),
            ("as its project header", station(pk["team-work"], "shop-build-x", **{"X-Tares-Project": secret}), {}),
            ("as its project header, by name", station(pk["team-work"], "shop-build-x", **{"X-Tares-Project": "anns-secret"}), {})):
        got = asyncio.run(call(url, headers, "list_docs", args))
        ck(f"and not the private one, {label}", "SECRET-PLAN-OF-ANN" not in got, got[:300])
    got = asyncio.run(call(url, station(pk["team-work"], "shop-build-x", **{"X-Tares-Project": team}), "get_doc", {"id": doc}))
    ck("nor the private project's doc by its id", "SECRET-PLAN-OF-ANN" not in got, got[:300])
    got = asyncio.run(call(url, station(pk["anns-secret"], "shop-build-y", **{"X-Tares-Project": secret}), "list_docs", {}))
    ck("the private project's own key reads it", "SECRET-PLAN-OF-ANN" in got, got[:200])
    got = asyncio.run(call(url, station(pk["anns-secret"], "shop-build-y", **{"X-Tares-Project": team}), "list_docs", {}))
    ck("and no other project", "TEAM-NOTE" not in got, got[:300])

    print("d. send_to_station")
    got = json.loads(asyncio.run(call(url, station(keys["bob"], "shop-build-bob"), "send_to_station",
                                      {"to": "orchestrator", "message": "[TF:DONE] alpha T-3 is ready for review"})))
    ck("a Copilot station's message is queued, naming it as the sender", got.get("queued") is True
       and got.get("from") == "shop-build-bob" and got.get("to") == "orchestrator", got)
    got = json.loads(asyncio.run(call(url, {**station(keys["bob"], "shop-build-bob"), "X-Tares-Runtime": "claude_code"},
                                      "send_to_station", {"to": "orchestrator", "message": "[TF:DONE] x"})))
    ck("a Claude Code station's is not: nothing would carry it", "SendMessage" in got.get("error", ""), got)
    got = json.loads(asyncio.run(call(url, {"Authorization": f"Bearer {keys['bob']}"}, "send_to_station",
                                      {"to": "orchestrator", "message": "[TF:DONE] x"})))
    ck("nor a caller that is no station", "only a factory station" in got.get("error", ""), got)


try:
    main()
finally:
    for proc in list(PROCS):
        stop(proc)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
