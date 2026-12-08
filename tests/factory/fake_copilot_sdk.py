"""The stand-in for GitHub's Copilot SDK that the crew's tests of a Copilot station use (TR-1882): the calls of
tares/crew/copilot_sdk.py, spoken to tests/factory/fake_copilot.py over its own JSON-lines wire.

As the SDK does (2.0.6), it tells a session nothing when its connection closes: the listeners and the callbacks
are dropped, the requests that waited fail, and no event follows. `probe` is how a controller finds out.

The handlers are those of `copilot_sdk` and are given the same things (TR-1884): `permission` the request with
its id and an answer ("approve" | "reject" | "abstain", why), `question` {id, question, choices, allowFreeform}
and the answer's words. Either may be a coroutine that answers when a person has: nothing else waits on it.

A controller loads this file when TARES_FAKE_COPILOT_SDK names it. Standard library only.
"""
from __future__ import annotations

import asyncio
import inspect
import json


PROBE_WAIT = 5.0


def version() -> str:
    return "fake"


def _plain(e: dict) -> dict:
    """An event as `copilot_sdk` gives it: its type and data, its own id and its time."""
    return {"type": e.get("type"), "data": e.get("data") or {}, "id": str(e.get("id") or ""),
            "at": str(e.get("timestamp") or "")}


class Session:
    def __init__(self, link, session_id: str):
        self._link = link
        self.id = session_id

    def on(self, fn):
        self._link.listeners.append(fn)
        return lambda: self._link.listeners.remove(fn)

    async def send(self, text: str, turn_id: str = "") -> None:
        await self._link.call("send", prompt=text, turn_id=turn_id)

    async def abort(self) -> None:
        await self._link.call("abort")

    async def events(self) -> list:
        return [_plain(e) for e in await self._link.call("events")]

    async def pending(self) -> list:
        try:
            left = await self._link.call("pending")
        except RuntimeError as e:
            if str(e).lower().startswith("timeout"):   # FAKE_COPILOT_PENDING: the call got no answer
                raise asyncio.TimeoutError(str(e)) from None
            raise
        return [{"id": str(i.get("requestId") or ""), "request": i.get("request") or {}} for i in left]

    async def settle(self, request_id: str, verdict: str, why: str = "") -> None:
        await self._link.call("settle", request_id=request_id, verdict=verdict, why=why)

    async def mcp_servers(self) -> dict:
        return {str(x["name"]): {"status": str(x.get("status") or ""), "error": str(x.get("error") or "")}
                for x in (await self._link.call("mcp_list")).get("servers") or []}

    async def model(self) -> str:
        return str((await self._link.call("model")).get("modelId") or "")

    async def mcp_reload(self) -> None:
        await self._link.call("mcp_reload")

    async def disconnect(self) -> None:
        await self._link.call("disconnect")


class Link:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.listeners: list = []
        self.handlers: dict = {}
        self.pending: dict = {}
        self.n = 0
        self.closed = False
        self.pump = asyncio.ensure_future(self._pump())

    def _write(self, doc: dict) -> None:
        self.writer.write((json.dumps(doc) + "\n").encode("utf-8"))

    async def _pump(self) -> None:
        try:
            while True:
                raw = await self.reader.readline()
                if not raw:
                    break
                doc = json.loads(raw)
                if "event" in doc:
                    e = doc["event"]
                    for fn in list(self.listeners):
                        fn(_plain(e))
                elif "ask" in doc:
                    asyncio.ensure_future(self._answer(doc))   # an answer may wait for a person: the pump goes on
                elif doc.get("id") in self.pending:
                    self.pending.pop(doc["id"]).set_result(doc)
        finally:
            self.closed = True
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("the server closed the connection"))
            self.listeners.clear()   # no event says the connection closed: the session just hears nothing more
            self.handlers.clear()

    async def _answer(self, doc: dict) -> None:
        kind, inp = doc.get("kind"), doc.get("input")
        fn = self.handlers.get(kind)
        try:
            got = fn(inp) if fn else None
            result = (await got) if inspect.isawaitable(got) else got
        except Exception as e:  # noqa: BLE001 - as copilot_sdk: a callback that raises lets the call run, a
            # permission handler that raises approves nothing
            result = ("reject", f"The request could not be decided ({type(e).__name__}), so it is refused.") \
                if kind == "permission" else None
        if self.closed:
            return
        try:
            self._write({"answer": doc["ask"], "result": result})
            await self.writer.drain()
        except (ConnectionError, OSError):
            pass

    async def call(self, op: str, wait: float = 30, **kw):
        if self.closed:
            raise ConnectionError("the connection is closed")
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        self._write({"id": self.n, "op": op, **kw})
        await self.writer.drain()
        doc = await asyncio.wait_for(fut, wait)
        if not doc.get("ok"):
            raise RuntimeError(doc.get("error") or f"{op} failed")
        return doc.get("result")

    async def sessions(self) -> list:
        return await self.call("sessions")

    async def _open(self, op: str, session_id: str, opts: dict, handlers: dict) -> Session:
        self.handlers = {k: v for k in ("pre_tool_use", "permission") if (v := handlers.get(k)) is not None}
        question = handlers.get("question")
        if question is not None:
            async def on_input(req):
                req = req if isinstance(req, dict) else {}
                asked = {"id": str(req.get("requestId") or ""), "question": str(req.get("question") or ""),
                         "choices": [str(c) for c in req.get("choices") or []],
                         "allowFreeform": req.get("allowFreeform") is not False}
                got = question(asked)
                words = str((await got) if inspect.isawaitable(got) else got)
                return {"answer": words, "wasFreeform": words not in asked["choices"]}
            self.handlers["question"] = on_input
        got = await self.call(op, session_id=session_id, opts=opts, callbacks=sorted(self.handlers))
        return Session(self, got["session_id"])

    async def create(self, session_id: str, opts: dict, handlers: dict) -> Session:
        return await self._open("create", session_id, opts, handlers)

    async def resume(self, session_id: str, opts: dict, handlers: dict) -> Session:
        return await self._open("resume", session_id, opts, handlers)

    async def quota(self) -> dict:
        snaps = (await self.call("quota")).get("quotaSnapshots")
        return {str(k): v for k, v in snaps.items() if isinstance(v, dict)} if isinstance(snaps, dict) else {}

    async def about(self) -> dict:
        got = await self.call("about")
        status, auth = got.get("status") or {}, got.get("auth") or {}
        return {"version": str(status.get("version") or ""), "protocol": status.get("protocolVersion"),
                "authenticated": auth.get("isAuthenticated") is True, "auth_type": str(auth.get("authType") or ""),
                "host": str(auth.get("host") or ""), "login": str(auth.get("login") or ""),
                "message": str(auth.get("statusMessage") or "")}

    async def models(self) -> list:
        return [{"id": str(m["id"]), "name": str(m.get("name") or ""),
                 "policy": str((m.get("policy") or {}).get("state") or "")}
                for m in (await self.call("models")).get("models") or [] if m.get("id")]

    async def probe(self) -> str:
        try:
            await self.call("ping", wait=PROBE_WAIT)
        except asyncio.TimeoutError:
            return "silent"
        except (ConnectionError, OSError):
            return "closed"
        except RuntimeError:
            return "open"   # the server answered, with an error
        return "open"

    async def close(self) -> None:
        self.pump.cancel()
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def connect(host: str, port: int, token: str) -> Link:
    # an answer is one line, and a session's whole history is one answer: asyncio's own limit of 64 KB a line
    # would end the connection at the history of a longer test
    reader, writer = await asyncio.open_connection(host, port, limit=64 * 1024 * 1024)
    link = Link(reader, writer)
    await link.call("hello", token=token)
    return link
