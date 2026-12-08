"""The one place the crew touches GitHub's Copilot SDK (TR-1882).

A station's controller (`tares.crew.copilot_controller`) talks to the station's `copilot --headless` server
through the SDK (`microsoft-copilot-sdk`, the Python package `copilot`). Everything it needs of the SDK is the
few calls below, with plain data in and out, so the controller's own logic (the lease, the journal, what is
read from the history, what is never sent twice) runs the same against the SDK and against the stand-in the
tests use.

    link = await connect("127.0.0.1", port, token)       the server's connection, with its token
    await link.sessions()                                the ids of the sessions the server keeps
    session = await link.create(session_id, opts, handlers)
    session = await link.resume(session_id, opts, handlers)
    session.on(fn)                                       fn({"type": "tool.execution_start", "data": {...},
                                                             "id": the event's own id, "at": its time})
    await session.send(text, turn_id)                    one turn's prompt; does not wait for the turn
    await session.abort()                                end the running turn
    await session.events()                               the session's history, oldest first, as `on` gives it
    await session.pending()                              [{"id", "request"}]: permission requests left waiting
    await session.settle(request_id, verdict, why)       answer one of them by id ("approve" or "reject")
    await session.disconnect()
    await link.probe()                                   "open", "closed" or "silent": is the connection there?
    await link.quota()                                   the account's quota snapshots, by quota type (TR-1885)
    await link.about()                                   the server's version and whether it is signed in (TR-1883)
    await link.models()                                  [{"id", "name", "policy"}]: the models the account may ask
    await session.model()                                the model the session asks now, "" when Copilot names none
    await link.close()

`opts` is the `session` part of the station's settings (plain data: the model, the system message, the hook
folders, the tools left out, the MCP servers). `handlers` is what cannot be data:

    pre_tool_use(inp) -> None | {"permissionDecision": "deny", "permissionDecisionReason": ...}
        the guard's callback (`copilot_guard.callback`), asked before every tool call;
    permission(request) -> ("approve", "") | ("reject", why) | ("abstain", ""), or a coroutine that gives one
        how a permission request is answered. `request` is the request as the wire has it (`kind`,
        `fullCommandText`, `fileName`, `toolCallId`, ...) with its id as `id`. "approve" lets that one call
        through, once; "abstain" leaves it unanswered, for another controller of the session. The answer may
        take as long as a person takes: the turn waits (TR-1880, pending_permission);
    question(request) -> the answer's words, or a coroutine that gives them
        what the station asks a person in words (its `ask_user` tool): {id, question, choices, allowFreeform}.
        A station has the tool only when this is given.

A request that waited when its controller was lost stays with the session and is not asked of the next
controller's handler (run on Copilot CLI 1.0.119): `pending` lists what is left, `settle` answers one by id.

The SDK tells a session nothing when its connection to the server closes: it drops the session's listeners and
callbacks, and no event follows. So a controller asks (`probe`), every heartbeat: a connection that closed under
a controller whose process and whose server both still run is found by nothing else.

The SDK is not a dependency of Tares: only a machine that runs a crew on Copilot needs it
(`pip install "tares[copilot]"`). It is imported when a controller starts, never when this module loads. The SDK
pins the Copilot CLI it speaks to; TESTED is the pair TR-1880 and TR-1882 were run on.

Test hook: TARES_FAKE_COPILOT_SDK names a Python file with the same `connect` and `version`
(tests/factory/fake_copilot_sdk.py), loaded instead of the SDK.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os

from .errors import CrewError

PACKAGE = "microsoft-copilot-sdk"
TESTED = "2.0.6"
FAKE_ENV = "TARES_FAKE_COPILOT_SDK"
PROBE_WAIT = 5.0      # seconds the server has to answer a probe
MISSING = (f"the Copilot SDK is not installed for this Tares ({PACKAGE} {TESTED}): a station on GitHub Copilot CLI "
           f"is held through it. Install it next to Tares (pip install \"{PACKAGE}=={TESTED}\"), then start the "
           "station again")


def load(env=None):
    """The module a controller talks through: this one, or the stand-in a test names. Dies (CrewError) when the
    SDK is not installed."""
    env = os.environ if env is None else env
    fake = str(env.get(FAKE_ENV) or "")
    if fake:
        spec = importlib.util.spec_from_file_location("tares_fake_copilot_sdk", fake)
        if spec is None or spec.loader is None:
            raise CrewError(f"{FAKE_ENV} names {fake}, which cannot be loaded")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    if importlib.util.find_spec("copilot") is None:
        raise CrewError(MISSING)
    import sys
    return sys.modules[__name__]


@contextlib.contextmanager
def quiet():
    """The SDK logs every request that fails, with its traceback, through `logging`: on a controller that is a
    line in its own log, on a command a person runs it is a screen of noise for an answer that was expected
    (a server nobody is signed in to fails `models.list`). What is asked under this is not logged."""
    import logging
    log = logging.getLogger("copilot")
    was = log.level
    log.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        log.setLevel(was)


def installed(env=None) -> bool:
    """Is there an SDK to talk through (or a stand-in named)?"""
    env = os.environ if env is None else env
    return bool(env.get(FAKE_ENV)) or importlib.util.find_spec("copilot") is not None


def version() -> str:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as of
    try:
        return of(PACKAGE)
    except PackageNotFoundError:
        return ""


def _plain(event) -> dict:
    """An SDK event as {"type", "data", "id", "at"} with the wire's own key names. `id` is the event's own
    (the same in the history as when it was told), `at` its time as ISO text; "" when the SDK gave none."""
    kind = getattr(event.type, "value", None) or str(event.type)
    data = event.data
    if hasattr(data, "to_dict"):
        try:
            data = data.to_dict()
        except Exception:  # noqa: BLE001 - an event this SDK cannot spell out is still an event
            data = {}
    at = getattr(event, "timestamp", None)
    try:
        at = at.isoformat().replace("+00:00", "Z") if hasattr(at, "isoformat") else str(at or "")
    except Exception:  # noqa: BLE001
        at = ""
    return {"type": kind, "data": data if isinstance(data, dict) else {}, "id": str(getattr(event, "id", "") or ""),
            "at": at}


def _wire(thing) -> dict:
    """An SDK object as the plain data the wire carries, {} when it has none."""
    if isinstance(thing, dict):
        return thing
    if hasattr(thing, "to_dict"):
        try:
            data = thing.to_dict()
        except Exception:  # noqa: BLE001 - what this SDK cannot spell out is asked about with nothing known
            return {}
        return data if isinstance(data, dict) else {}
    return {}


class Session:
    def __init__(self, inner):
        self._inner = inner
        self.id = inner.session_id

    def on(self, fn):
        return self._inner.on(lambda e: fn(_plain(e)))

    async def send(self, text: str, turn_id: str = "") -> None:
        await self._inner.send(text, **({"client_turn_id": turn_id} if turn_id else {}))

    async def abort(self) -> None:
        await self._inner.abort()

    async def events(self) -> list:
        return [_plain(e) for e in await self._inner.get_events()]

    async def pending(self) -> list:
        doc = _wire(await self._inner.rpc.permissions.pending_requests())
        return [{"id": str(i.get("requestId") or ""), "request": i.get("request") if isinstance(i.get("request"), dict) else {}}
                for i in doc.get("items") or [] if isinstance(i, dict) and i.get("requestId")]

    async def settle(self, request_id: str, verdict: str, why: str = "") -> None:
        from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject, PermissionDecisionRequest
        result = PermissionDecisionApproveOnce() if verdict == "approve" else PermissionDecisionReject(feedback=why)
        await self._inner.rpc.permissions.handle_pending_permission_request(
            PermissionDecisionRequest(request_id=request_id, result=result))

    async def mcp_servers(self) -> dict:
        """Copilot's own word on the session's MCP servers (`session.mcp.list`): {name: {status, error}}, the
        status one of connected, pending (not used yet: Copilot connects at the first use), failed, needs-auth,
        disabled, stopped, not_configured."""
        doc = _wire(await self._inner.rpc.mcp.list())
        return {str(x["name"]): {"status": str(x.get("status") or ""), "error": str(x.get("error") or "")}
                for x in doc.get("servers") or [] if isinstance(x, dict) and x.get("name")}

    async def model(self) -> str:
        """The model the session asks now, as Copilot says it (`session.model.getCurrent`): the one it was
        created with, or the one Copilot chose for a session that named none. "" when it names none."""
        return str(_wire(await self._inner.rpc.model.get_current()).get("modelId") or "")

    async def mcp_reload(self) -> None:
        """Make Copilot connect to the session's MCP servers anew (`session.mcp.reload`). Run on 1.0.119: a
        server whose connection failed stays failed, also once it answers again, until this is asked."""
        await self._inner.rpc.mcp.reload()

    async def disconnect(self) -> None:
        await self._inner.disconnect()


class Link:
    def __init__(self, client):
        self._client = client

    async def sessions(self) -> list:
        return [s.session_id for s in await self._client.list_sessions()]

    def _options(self, opts: dict, handlers: dict) -> dict:
        import inspect

        from copilot import PermissionNoResult
        from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
        kw = dict(opts)
        pre, perm, question = handlers.get("pre_tool_use"), handlers.get("permission"), handlers.get("question")
        hooks = dict(kw.get("hooks") or {})
        if pre is not None:
            hooks["handlers"] = {"on_pre_tool_use": lambda inp, inv=None: pre(inp)}
        kw["hooks"] = hooks
        permissions = dict(kw.get("permissions") or {})
        if perm is not None:
            async def on_request(request, invocation=None):
                try:
                    asked = {**_wire(request), "id": str((invocation or {}).get("request_id") or "")}
                    got = perm(asked)
                    said, why = (await got) if inspect.isawaitable(got) else got
                except Exception as e:  # noqa: BLE001 - a handler that fails approves nothing
                    said, why = "reject", f"The request could not be decided ({type(e).__name__}), so it is refused."
                if said == "abstain":
                    return PermissionNoResult()
                if said == "approve":
                    return PermissionDecisionApproveOnce()   # this call, once: never for the session
                return PermissionDecisionReject(feedback=why)   # anything else refuses: nothing runs unasked
            permissions["on_request"] = on_request
        kw["permissions"] = permissions
        if question is not None:
            async def on_input(request, _invocation=None):
                req = dict(request) if isinstance(request, dict) else {}
                asked = {"id": str(req.get("requestId") or ""), "question": str(req.get("question") or ""),
                         "choices": [str(c) for c in req.get("choices") or []],
                         "allowFreeform": req.get("allowFreeform") is not False}
                got = question(asked)
                words = str((await got) if inspect.isawaitable(got) else got)
                return {"answer": words, "wasFreeform": words not in asked["choices"]}
            kw["interaction"] = {**(kw.get("interaction") or {}), "on_user_input_request": on_input}
        return kw

    async def create(self, session_id: str, opts: dict, handlers: dict) -> Session:
        # a name makes the session one the server keeps, so it is there to join again before its first turn
        return Session(await self._client.create_session(session_id=session_id, **self._options(opts, handlers)))

    async def resume(self, session_id: str, opts: dict, handlers: dict) -> Session:
        kw = self._options(opts, handlers)
        kw.pop("name", None)
        # continue_pending_work: a permission request that waited is handed to this controller again; a call
        # that was cut off is not run again (TR-1880, controller_killed)
        return Session(await self._client.resume_session(session_id, **kw, continue_pending_work=True))

    async def quota(self) -> dict:
        """The account's quota as Copilot gives it now (`account.getQuota`, which asks no model): the
        snapshots by quota type, each with the wire's own key names. Raises what the SDK raises when the
        account cannot be asked (not signed in, no network)."""
        from copilot.rpc import AccountGetQuotaRequest
        got = _wire(await self._client.rpc.account.get_quota(AccountGetQuotaRequest()))
        snaps = got.get("quotaSnapshots")
        return {str(k): v for k, v in snaps.items() if isinstance(v, dict)} if isinstance(snaps, dict) else {}

    async def about(self) -> dict:
        """What the server says of itself and of the sign-in it would ask a model with (`status.get` and
        `auth.getStatus`, neither of which asks a model or GitHub): {version, protocol, authenticated,
        auth_type, host, login, message}. Run on Copilot CLI 1.0.119 with nobody signed in: `authenticated`
        is False and `message` is "Not authenticated", also for a server that runs offline on a provider of
        its own (COPILOT_OFFLINE), which needs no sign-in."""
        status = _wire(await self._client.get_status())
        auth = _wire(await self._client.get_auth_status())
        return {"version": str(status.get("version") or ""), "protocol": status.get("protocolVersion"),
                "authenticated": auth.get("isAuthenticated") is True, "auth_type": str(auth.get("authType") or ""),
                "host": str(auth.get("host") or ""), "login": str(auth.get("login") or ""),
                "message": str(auth.get("statusMessage") or "")}

    async def models(self) -> list:
        """The models the signed-in account may ask (`models.list`): [{id, name, policy}], `policy` the state
        the account's organisation gives the model ("enabled", "disabled", "unconfigured"; "" when Copilot
        names none). Raises what the SDK raises when the account cannot be asked: run on 1.0.119 with
        nobody signed in it is "Not authenticated. Please authenticate first."."""
        out = []
        for m in await self._client.list_models():
            doc = _wire(m)
            policy = doc.get("policy") if isinstance(doc.get("policy"), dict) else {}
            if doc.get("id"):
                out.append({"id": str(doc["id"]), "name": str(doc.get("name") or ""),
                            "policy": str(policy.get("state") or "")})
        return out

    async def probe(self) -> str:
        """Is the connection to the server there? "open": the server answered; "closed": the connection is
        gone, and with it the session's listeners and callbacks (the SDK says so by failing the request, at
        once); "silent": the server did not answer in PROBE_WAIT seconds."""
        import asyncio
        from copilot import JsonRpcError
        try:
            await asyncio.wait_for(self._client.ping(), PROBE_WAIT)
        except asyncio.TimeoutError:
            return "silent"
        except JsonRpcError:
            return "open"   # the server answered, with an error: the connection carried both
        except Exception:  # noqa: BLE001 - whatever the SDK raises for a connection it no longer has
            return "closed"
        return "open"

    async def close(self) -> None:
        import asyncio
        try:
            await asyncio.wait_for(self._client.stop(), 15)
        except Exception:  # noqa: BLE001 - a link that will not close cleanly is dropped
            try:
                await self._client.force_stop()
            except Exception:  # noqa: BLE001
                pass


async def connect(host: str, port: int, token: str) -> Link:
    """Connect to a station's server. Raises OSError (or what the SDK raises) when nobody listens there or the
    token is refused."""
    from copilot import CopilotClient, RuntimeConnection
    client = CopilotClient(mode="coding-agent", runtime=RuntimeConnection.for_tcp(host, port, connection_token=token))
    await client.start()
    return Link(client)
