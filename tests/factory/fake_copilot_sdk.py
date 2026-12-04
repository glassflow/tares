"""The stand-in for GitHub's Copilot SDK that the crew's tests of a Copilot station use (TR-1882): the calls of
tares/crew/copilot_sdk.py, spoken to tests/factory/fake_copilot.py over its own JSON-lines wire.

A controller loads this file when TARES_FAKE_COPILOT_SDK names it. Standard library only.
"""
from __future__ import annotations

import asyncio
import json


def version() -> str:
    return "fake"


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
        return [{"type": e.get("type"), "data": e.get("data") or {}} for e in await self._link.call("events")]

    async def disconnect(self) -> None:
        await self._link.call("disconnect")


class Link:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.listeners: list = []
        self.handlers: dict = {}
        self.pending: dict = {}
        self.n = 0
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
                        fn({"type": e.get("type"), "data": e.get("data") or {}})
                elif "ask" in doc:
                    fn = self.handlers.get(doc.get("kind"))
                    try:
                        result = fn(doc.get("input")) if fn else None
                    except Exception:  # noqa: BLE001 - a callback that raises lets the call run, as on Copilot
                        result = None
                    self._write({"answer": doc["ask"], "result": result})
                    await self.writer.drain()
                elif doc.get("id") in self.pending:
                    self.pending.pop(doc["id"]).set_result(doc)
        finally:
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("the server closed the connection"))
            for fn in list(self.listeners):   # the session is gone with its server
                fn({"type": "session.shutdown", "data": {"shutdownType": "connection"}})

    async def call(self, op: str, **kw):
        self.n += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[self.n] = fut
        self._write({"id": self.n, "op": op, **kw})
        await self.writer.drain()
        doc = await asyncio.wait_for(fut, 30)
        if not doc.get("ok"):
            raise RuntimeError(doc.get("error") or f"{op} failed")
        return doc.get("result")

    async def sessions(self) -> list:
        return await self.call("sessions")

    async def _open(self, op: str, session_id: str, opts: dict, handlers: dict) -> Session:
        self.handlers = {k: v for k, v in handlers.items() if k == "pre_tool_use" and v is not None}
        got = await self.call(op, session_id=session_id, opts=opts, callbacks=sorted(self.handlers))
        return Session(self, got["session_id"])

    async def create(self, session_id: str, opts: dict, handlers: dict) -> Session:
        return await self._open("create", session_id, opts, handlers)

    async def resume(self, session_id: str, opts: dict, handlers: dict) -> Session:
        return await self._open("resume", session_id, opts, handlers)

    async def close(self) -> None:
        self.pump.cancel()
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def connect(host: str, port: int, token: str) -> Link:
    reader, writer = await asyncio.open_connection(host, port)
    link = Link(reader, writer)
    await link.call("hello", token=token)
    return link
