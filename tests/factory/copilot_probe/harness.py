"""A Copilot CLI station for the TR-1880 probes: the real Copilot CLI, driven through the real Python SDK, with the
stand-in model (`standin_model.py`) and the Codex probe's disposable world (`../codex_probe/fixture.py`).

Nothing here touches the person's own setup. Each station gets a HOME, a COPILOT_HOME and a TMPDIR of its own
under the world's root, an environment built from nothing (no inherited variables: no token, no gh config, no
login shell), and `COPILOT_OFFLINE=true` with the stand-in as its only model provider, so the CLI makes no network
call and needs no GitHub sign-in.

    TARES_PROBE_COPILOT   the Copilot CLI binary under test (the native `copilot` of @github/copilot-<platform>)
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shlex
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "codex_probe")]

from fixture import World  # noqa: E402
from standin_model import StandIn, step  # noqa: E402

GUARD = os.path.join(REPO, "claude-plugin", "hooks", "guard.py")
SLACK_SERVER = os.path.join(os.path.dirname(HERE), "codex_probe", "slack_probe_server.py")


def cli_path() -> str:
    path = os.environ.get("TARES_PROBE_COPILOT", "")
    if not path or not os.access(path, os.X_OK):
        sys.exit("set TARES_PROBE_COPILOT to the Copilot CLI binary under test (see README.md)")
    return path


def cli_version(path: str) -> str:
    import subprocess
    import tempfile
    home = tempfile.mkdtemp(prefix="tr1880-version-")   # the CLI writes a cache even for --version
    out = subprocess.run([path, "--version"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": home, "COPILOT_HOME": os.path.join(home, ".copilot"),
                              "COPILOT_AUTO_UPDATE": "false"}, timeout=60).stdout
    return out.strip().splitlines()[0] if out.strip() else "?"


def sdk_version() -> str:
    from importlib.metadata import version
    return version("microsoft-copilot-sdk")


def tares_command() -> str:
    """`tares` of this checkout: the one next to the interpreter (a virtual environment of the checkout)."""
    tares = os.path.join(os.path.dirname(sys.executable), "tares")
    if os.access(tares, os.X_OK):
        return shlex.quote(tares)
    shim = "import sys; sys.argv[0] = 'tares'; from tares.cli import main; main()"
    return f"PYTHONPATH={shlex.quote(REPO)} {shlex.quote(sys.executable)} -c {shlex.quote(shim)}"


class Station:
    """One station's private folders and environment, in a World. `env()` is the whole environment the CLI is
    started with."""

    def __init__(self, world: World, model: StandIn, role: str = "builder", name: str | None = None,
                 parent: str = "", extra_env: dict | None = None):
        self.world, self.model, self.role = world, model, role
        self.name = name or f"crew-{role}"
        self.dir = os.path.join(world.root, "stations", self.name)
        self.home = os.path.join(self.dir, "home")
        self.copilot_home = os.path.join(self.dir, "copilot-home")
        self.tmp = os.path.join(self.dir, "tmp")
        self.hooks = os.path.join(self.dir, "hooks")
        for d in (self.home, self.copilot_home, self.tmp, self.hooks):
            os.makedirs(d, exist_ok=True)
        self.parent = parent
        self.extra_env = dict(extra_env or {})

    def env(self) -> dict:
        tares_bin = os.path.dirname(sys.executable)
        env = {
            "PATH": os.pathsep.join([self.world.bin, tares_bin, "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
            "HOME": self.home, "COPILOT_HOME": self.copilot_home, "TMPDIR": self.tmp,
            "LANG": "en_US.UTF-8",
            # the stand-in is the only model; nothing goes to the network, no GitHub sign-in is looked for
            "COPILOT_OFFLINE": "true", "COPILOT_PROVIDER_BASE_URL": self.model.url, "COPILOT_MODEL": "standin",
            "COPILOT_AUTO_UPDATE": "false", "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_TELEMETRY_DISABLED": "true",
            "GIT_AUTHOR_NAME": "probe", "GIT_AUTHOR_EMAIL": "probe@example.invalid",
            "GIT_COMMITTER_NAME": "probe", "GIT_COMMITTER_EMAIL": "probe@example.invalid",
            "FACTORY_ROLE": self.role, "FACTORY_STATION": self.name, "FACTORY_CREW": "crew",
            "FACTORY_HOME": self.world.crew, "FACTORY_PARENT": self.parent,
            "PROBE_SIDE_EFFECTS": self.world.log,
        }
        env.update(self.extra_env)
        return env

    # -- hooks ------------------------------------------------------------------------------------------------
    def write_hook_file(self, name: str, hooks: dict, folder: str | None = None) -> str:
        folder = folder or self.hooks
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "hooks": hooks}, f, indent=1)
        return path


def guard_hook(command: str | None = None, timeout: int = 30, event: str = "PreToolUse") -> dict:
    """The hook table that runs the repository's guard before every tool call: `tares hook guard`, as a Claude
    Code station runs it (claude-plugin/hooks/hooks.json), under Claude Code's event name so the payload has
    Claude Code's field names."""
    command = command or f"{tares_command()} hook guard"
    return {event: [{"type": "command", "bash": command, "timeoutSec": timeout}]}


def slack_server(world: World) -> dict:
    return {"slack_probe": {"type": "stdio", "command": sys.executable, "args": [SLACK_SERVER],
                            "env": {"PROBE_SIDE_EFFECTS": world.log}, "tools": ["*"]}}


class Run:
    """A client and one session on a station. `async with Run(...) as r:` starts the CLI through the SDK
    (spawned over stdio unless `runtime` is given) and creates the session."""

    def __init__(self, station: Station, *, runtime=None, hooks: dict | None = None, permissions: dict | None = None,
                 mcp: dict | None = None, tools: dict | None = None, session_kw: dict | None = None,
                 cwd: str | None = None, resume: str | None = None, start_client: bool = True, client=None):
        self.station = station
        self.runtime = runtime
        self.hooks, self.permissions, self.mcp, self.tools = hooks, permissions, mcp, tools
        self.session_kw = dict(session_kw or {})
        self.cwd = cwd or station.world.work
        self.resume = resume
        self.client = client
        self.own_client = client is None
        self.session = None
        self.events: list = []
        self.perms: list = []

    def connection(self):
        from copilot import RuntimeConnection
        return self.runtime or RuntimeConnection.for_spawned_stdio(path=cli_path(), env=self.station.env(),
                                                                   working_directory=self.cwd)

    def options(self) -> dict:
        perms = dict(self.permissions or {})
        if "on_request" in perms and perms["on_request"] is None:   # no handler at all: requests stay pending
            perms.pop("on_request")
        elif "on_request" not in perms:
            from copilot.rpc import PermissionDecisionApproveOnce

            def approve(req, _inv):
                self.perms.append(req)
                return PermissionDecisionApproveOnce()
            perms["on_request"] = approve
        kw = dict(model="standin", working_directory=self.cwd, permissions=perms,
                  github={"capi": {"enabled": False}},
                  inference={"default_provider": "byok",
                             "providers": [{"name": "byok", "type": "openai", "base_url": self.station.model.url}]})
        if self.hooks is not None:
            kw["hooks"] = self.hooks
        if self.mcp is not None:
            kw["mcp"] = {"servers": self.mcp}
        if self.tools is not None:
            kw["tools"] = self.tools
        kw.update(self.session_kw)
        return kw

    async def __aenter__(self):
        from copilot import CopilotClient
        if self.client is None:
            self.client = CopilotClient(mode="coding-agent", runtime=self.connection())
            await self.client.start()
        opts = self.options()
        if self.resume:
            opts.pop("model", None)
            opts["model"] = "standin"
            self.session = await self.client.resume_session(self.resume, **opts)
        else:
            self.session = await self.client.create_session(**opts)
        self.session.on(lambda e: self.events.append(e))
        return self

    async def __aexit__(self, *exc):
        try:
            if self.session is not None:
                await asyncio.wait_for(self.session.disconnect(), 30)
        except Exception:  # noqa: BLE001 - the probe reports what it saw; a teardown error is not a result
            pass
        if self.own_client and self.client is not None:
            try:
                await asyncio.wait_for(self.client.stop(), 30)
            except Exception:  # noqa: BLE001
                await self.client.force_stop()

    async def turn(self, *steps: str, timeout: float = 120):
        return await self.session.send_and_wait("\n".join(steps), timeout=timeout)

    def event_types(self) -> list:
        return [getattr(e.type, "value", str(e.type)) for e in self.events]

    def raw(self, kind: str) -> list:
        """The data of every event of this type, as dicts."""
        out = []
        for e in self.events:
            if getattr(e.type, "value", str(e.type)) == kind:
                data = e.data
                out.append(data.to_dict() if hasattr(data, "to_dict") else data)
        return out


def record_hook(path: str, tag: str) -> str:
    """A hook command that appends what it was handed (and the FACTORY_ variables it saw) to `path`."""
    code = ("import json,os,sys; raw=sys.stdin.read(); "
            f"open({path!r},'a').write(json.dumps({{'tag':{tag!r},'raw':raw,"
            "'env':{k:v for k,v in os.environ.items() if k.startswith('FACTORY_')}})+'\\n')")
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def read_jsonl(path: str) -> list:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


class Checks:
    """Pass/fail lines for a probe, and the JSON it writes."""

    def __init__(self, name: str):
        self.name = name
        self.rows: list = []
        self.started = time.time()

    def check(self, scenario: str, what: str, ok: bool, seen=None) -> bool:
        self.rows.append({"scenario": scenario, "check": what, "ok": bool(ok), "seen": seen})
        print(f"  {'ok  ' if ok else 'FAIL'} [{scenario}] {what}" + (f"  ({seen})" if seen is not None and not ok else ""))
        return bool(ok)

    def note(self, scenario: str, what: str, seen=None) -> None:
        self.rows.append({"scenario": scenario, "note": what, "seen": seen})
        print(f"  note [{scenario}] {what}" + (f": {seen}" if seen is not None else ""))

    def failed(self) -> int:
        return sum(1 for r in self.rows if r.get("ok") is False)

    def write(self, out: str, extra: dict | None = None) -> str:
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, f"{self.name}.json")
        doc = {"probe": self.name, "copilot": cli_version(cli_path()), "sdk": sdk_version(),
               "platform": f"{sys.platform} {platform.machine()}", "seconds": round(time.time() - self.started, 1),
               "passed": sum(1 for r in self.rows if r.get("ok") is True), "failed": self.failed(),
               "rows": self.rows, **(extra or {})}
        with open(path, "w", encoding="utf-8") as f:
            f.write(sanitize(json.dumps(doc, indent=1, default=str)) + "\n")
        return path


def sanitize(text: str) -> str:
    """Local details out of a result: the temp folder the worlds live in, the home folder, the user name."""
    import tempfile
    for real in sorted({os.path.realpath(tempfile.gettempdir()), tempfile.gettempdir()}, key=len, reverse=True):
        text = text.replace(real, "<tmp>")
    import getpass
    text = text.replace(os.path.expanduser("~"), "~")
    return text.replace(f" {getpass.getuser()} ", " <user> ")


__all__ = ["World", "StandIn", "step", "Station", "Run", "Checks", "guard_hook", "slack_server", "record_hook",
           "read_jsonl", "tares_command", "cli_path", "GUARD"]
