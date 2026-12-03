"""Talking to a station's Codex app-server on its socket (TR-1592) or its loopback port (TR-1906).

`codex app-server --listen unix://PATH` speaks JSON-RPC without the "jsonrpc" field. On the socket each JSON
document is one WebSocket text frame (RFC 6455). On Windows, where Python has no Unix sockets, a station
listens on `ws://127.0.0.1:PORT` instead, with Codex's capability-token check (`--ws-auth capability-token`):
the same frames over TCP, and the upgrade carries `Authorization: Bearer <token>`, read from the token file
the start wrote, sent only on a connection the caller's `peer` check found to be the app-server's. The token is
never put in a message or an error. This is just enough of both to ask a question and read its
answer: the upgrade handshake, masked text frames out, frames in, a pong for a ping. A notification that
arrives while an answer is awaited is kept (the last KEPT of them) and given out by `next`, which also waits
for the one after. A request of the server's own (an approval, a question to the person: a document with both
`id` and `method`) is kept too, and given out by `asked`; `answer` sends its answer. The id of such a request
belongs to this connection: the same request put to another connection has another id (TR-1593).

Measured against Codex 0.171.0 (TR-1576, tests/factory/codex_probe/appserver.py, the fuller client the
probes use). Standard library only.
"""
from __future__ import annotations

import base64
import collections
import json
import os
import re
import socket
import struct
import time


class WireError(Exception):
    """The app-server could not be reached, hung up, or answered with an error."""


class PeerError(WireError):
    """The far end of a connection to a port is not the app-server's: nothing was sent on it."""


KEPT = 500   # notifications kept while nobody reads them
ASKED = 100  # requests of the server's own kept while nobody reads them


LOOPBACK = "127.0.0.1"   # the only address a station's app-server listens on, when it is not a socket
_WS = re.compile(r"ws://127\.0\.0\.1:(\d{1,5})")


def ws_port(address: str):
    """The port of `ws://127.0.0.1:PORT`, or None for anything else (a socket's path)."""
    m = _WS.fullmatch(str(address or ""))
    return int(m.group(1)) if m and 0 < int(m.group(1)) < 65536 else None


def read_token(token_file) -> str:
    """The capability token in `token_file`, without the spaces and line breaks around it. WireError, which
    names the file and never its content, when there is none."""
    if not token_file:
        raise WireError("no token file was given for the app-server's port")
    try:
        with open(token_file, "rb") as f:
            token = f.read().decode("ascii").strip()
    except (OSError, UnicodeDecodeError) as e:
        raise WireError(f"cannot read the app-server's token from {token_file}: "
                        f"{getattr(e, 'strerror', None) or type(e).__name__}") from None
    if not token or any(c.isspace() for c in token):
        raise WireError(f"{token_file} holds no token for the app-server")
    return token


class Wire:
    """One connection to an app-server. `Wire(path)` connects and upgrades; `request` asks and waits;
    `notify` tells; `next` gives the next notification; `close` hangs up. `timeout` is seconds for the
    connection and for each answer.

    `path` is the socket's path, or `ws://127.0.0.1:PORT` for an app-server on a loopback port, which then
    needs `token_file`, the file that holds its capability token, and `peer`, a check of the connection once it
    is made and before the token is sent on it: it raises PeerError unless the app-server holds the far end
    (tares.crew.codex.owned_by). A port with no `peer` is not connected to. A socket's path may be a link to it: Codex
    0.171.0 on macOS keeps the socket in a folder of its own and makes the path it was given a link. The link
    is followed before connecting, since the address of a Unix socket holds about a hundred bytes and the path
    given may be longer."""

    def __init__(self, path: str, timeout: float = 15, token_file: str | None = None, peer=None):
        self.timeout = timeout
        self._next = 0
        self._buf = b""
        self._part = b""
        self._kept = collections.deque(maxlen=KEPT)
        self._asked = collections.deque(maxlen=ASKED)
        port = ws_port(path)
        if port is None:
            if not hasattr(socket, "AF_UNIX"):   # Python on Windows: a station there listens on a port
                raise WireError(f"cannot reach {path}: this Python has no Unix sockets")
            path = os.path.realpath(path)
            host, auth = "localhost", ""
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        else:
            if peer is None:
                raise WireError(f"cannot reach {path}: nothing would check that the port is the app-server's, so "
                                "its token is not sent")
            host, auth = f"{LOOPBACK}:{port}", f"Authorization: Bearer {read_token(token_file)}\r\n"
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        try:
            self.sock.connect(path if port is None else (LOOPBACK, port))
            if port is not None:
                peer(self.sock)   # this very connection, before the token goes out on it
            key = base64.b64encode(os.urandom(16)).decode()
            self.sock.sendall((f"GET / HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                               f"{auth}Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            auth = ""
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise WireError("the app-server hung up during the handshake")
                head += chunk
        except OSError as e:
            self.sock.close()
            raise WireError(f"cannot reach the app-server on {path}: {e}") from None
        except WireError:
            self.sock.close()
            raise
        status = head.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            self.sock.close()
            if port is not None and b" 401 " in status:
                raise WireError(f"the app-server on {path} refused the token in {token_file}")
            raise WireError(f"{path} does not answer as an app-server: " + status[:120].decode("latin-1").strip())
        self._buf = head.split(b"\r\n\r\n", 1)[1]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    # ---- frames ----

    def _frame(self, opcode: int, payload: bytes) -> None:
        n, mask = len(payload), os.urandom(4)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _fill(self, n: int) -> None:
        """Wait until `n` bytes are in the buffer. A timeout leaves the buffer as it is: nothing is lost."""
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise WireError("the app-server hung up")
            self._buf += chunk

    def _message(self) -> dict | None:
        """The next JSON document, or None for a frame that is not one (a ping, which is answered). A frame is
        taken from the buffer only once all of it has arrived, so a timeout in the middle of one (`next` polls
        with short ones) loses nothing; the part of a message split over frames is kept in between."""
        while True:
            self._fill(2)
            b0, b1 = self._buf[0], self._buf[1]
            n, at = b1 & 0x7F, 2
            if n == 126:
                self._fill(4)
                n, at = struct.unpack(">H", self._buf[2:4])[0], 4
            elif n == 127:
                self._fill(10)
                n, at = struct.unpack(">Q", self._buf[2:10])[0], 10
            masked = bool(b1 & 0x80)
            self._fill(at + (4 if masked else 0) + n)
            mask = self._buf[at:at + 4] if masked else None
            at += 4 if masked else 0
            payload, self._buf = self._buf[at:at + n], self._buf[at + n:]
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            opcode = b0 & 0x0F
            if opcode == 0x9:
                self._frame(0xA, payload)
                return None
            if opcode == 0x8:
                raise WireError("the app-server closed the connection")
            if opcode in (0x0, 0x1, 0x2):
                self._part += payload
                if b0 & 0x80:
                    message, self._part = self._part, b""
                    try:
                        doc = json.loads(message)
                    except ValueError:
                        return None
                    return doc if isinstance(doc, dict) else None
            else:
                return None

    # ---- questions ----

    def _send(self, doc: dict) -> None:
        try:
            self._frame(0x1, json.dumps(doc).encode())
        except OSError as e:
            raise WireError(f"the app-server hung up: {e}") from None

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"method": method} if params is None else {"method": method, "params": params})

    def request(self, method: str, params: dict | None = None) -> dict:
        """The `result` of `method`. WireError when the answer is an error, or none comes in `timeout`."""
        self._next += 1
        mine = self._next
        self._send({"id": mine, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise WireError(f"no answer to {method} in {self.timeout:g} s")
            self.sock.settimeout(left)
            try:
                doc = self._message()
            except socket.timeout:
                raise WireError(f"no answer to {method} in {self.timeout:g} s") from None
            except OSError as e:
                raise WireError(f"the app-server hung up: {e}") from None
            if not doc or doc.get("id") != mine or "method" in doc:
                self._keep(doc)
                continue
            if doc.get("error") is not None:
                err = doc["error"]
                raise WireError(f"{method}: {err.get('message') if isinstance(err, dict) else err}")
            result = doc.get("result")
            return result if isinstance(result, dict) else {}

    def _keep(self, doc) -> None:
        """Put away a document that is not the answer awaited: a notification, or a request of the server's own."""
        if doc and "method" in doc:
            (self._asked if "id" in doc else self._kept).append(doc)

    def _wait(self, kept, timeout: float) -> dict | None:
        """The oldest document in `kept`, waiting up to `timeout` seconds for one to arrive."""
        deadline = time.monotonic() + max(timeout, 0)
        while not kept:
            self.sock.settimeout(max(deadline - time.monotonic(), 0.001))
            try:
                self._keep(self._message())
            except socket.timeout:
                return None
            except OSError as e:
                raise WireError(f"the app-server hung up: {e}") from None
            if not kept and time.monotonic() >= deadline:
                return None
        return kept.popleft()

    def next(self, timeout: float) -> dict | None:
        """The next notification ({"method", "params"}): one kept while an answer was awaited, else the one
        that arrives within `timeout` seconds; None when none does. WireError when the app-server hung up."""
        return self._wait(self._kept, timeout)

    def asked(self, timeout: float) -> dict | None:
        """The next request of the server's own ({"id", "method", "params"}), kept or arriving within `timeout`
        seconds; None when none does. It waits for `answer`: nothing is answered by reading it."""
        return self._wait(self._asked, timeout)

    def answer(self, request_id, result: dict) -> None:
        """Answer a request of the server's own, by the id it had on this connection."""
        self._send({"id": request_id, "result": result})

    def initialize(self, version: str = "0") -> dict:
        """The handshake every connection starts with. The answer names the Codex folder in use (`codexHome`)."""
        result = self.request("initialize", {
            "clientInfo": {"name": "tares-factory", "title": "Tares Factory", "version": version},
            "capabilities": {"experimentalApi": True}})
        self.notify("initialized")
        return result

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
