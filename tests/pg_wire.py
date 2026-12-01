"""A TCP proxy in front of Postgres that counts round trips on the wire (TR-1829). A helper for the
round-trip tests, not a test.

Every frontend Query ('Q') or Sync ('S') message is one round trip: the client sends it and waits
for the answer. The proxy sees what a statement counter in the app cannot: the pool's ping, BEGIN
and COMMIT. Each round trip is also sorted by what it ran (`ping`, `begin`, `commit`, `rollback`,
`statement`), from the text of the Query, or of the last Parse before the Sync. A pool's ping is a
`SELECT 1`, as is a health probe's own statement: a caller that knows how many statements the app ran
tells the two apart.

It runs in a process of its own, so its threads and its delay do not share the app's GIL. `delay_ms`
holds every round trip back by that long before it goes on to Postgres, to stand for a database
across a network.

    wire = pg_wire.start(target_dsn, delay_ms=0)
    dsn = wire.dsn                     # the same DSN, through the proxy
    before = wire.counts()             # {"round_trips": n, "ping": n, "begin": n, ...}
    ...
    after = wire.counts()
    wire.stop()

`python tests/pg_wire.py <listen port> <target host> <target port> <delay ms> <control port>` is the
process itself; `start()` runs it.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, urlunsplit

KINDS = ("round_trips", "ping", "begin", "commit", "rollback", "statement")


def kind_of(sql: str) -> str:
    t = sql.strip().rstrip(";").strip().lower()
    if t in ("", "select 1"):
        return "ping"
    for k in ("begin", "commit", "rollback"):
        if t.startswith(k):
            return k
    return "statement"


# ── the proxy process ──────────────────────────────────────────────────────────────────────────

def _serve(listen: int, target: tuple, delay: float, control: int) -> None:
    counts: dict[str, int] = dict.fromkeys(KINDS, 0)
    lock = threading.Lock()

    def add(kinds: list[str]) -> None:
        with lock:
            counts["round_trips"] += len(kinds)
            for k in kinds:
                counts[k] += 1

    def pump_back(src, dst):
        try:
            while True:
                d = src.recv(65536)
                if not d:
                    break
                dst.sendall(d)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.close()
                except OSError:
                    pass

    def client(c):
        try:
            s = socket.create_connection(target)
        except OSError:
            c.close()
            return
        for x in (c, s):
            x.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=pump_back, args=(s, c), daemon=True).start()
        buf, startup, parsed = b"", True, ""
        try:
            while True:
                d = c.recv(65536)
                if not d:
                    break
                buf += d
                kinds: list[str] = []
                while True:
                    if startup:           # the startup and SSL request messages have no type byte
                        if len(buf) < 8:
                            break
                        n, code = struct.unpack("!II", buf[:8])
                        if len(buf) < n:
                            break
                        buf = buf[n:]
                        if code not in (80877103, 80877104):
                            startup = False
                        continue
                    if len(buf) < 5:
                        break
                    t = buf[:1]
                    n = struct.unpack("!I", buf[1:5])[0]
                    if len(buf) < 1 + n:
                        break
                    body, buf = buf[5:1 + n], buf[1 + n:]
                    if t == b"Q":
                        kinds.append(kind_of(body.split(b"\0", 1)[0].decode("utf-8", "replace")))
                    elif t == b"P":                  # Parse: statement name, then the text
                        rest = body.split(b"\0", 2)
                        parsed = rest[1].decode("utf-8", "replace") if len(rest) > 1 else ""
                    elif t == b"S":
                        kinds.append(kind_of(parsed))
                        parsed = ""
                if kinds:
                    add(kinds)
                    if delay:
                        time.sleep(delay * len(kinds))
                s.sendall(d)
        except OSError:
            pass
        finally:
            for x in (c, s):
                try:
                    x.close()
                except OSError:
                    pass

    def answer_counts():
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", control))
        srv.listen(16)
        while True:
            c, _ = srv.accept()
            with c:
                with lock:
                    c.sendall(json.dumps(counts).encode())

    threading.Thread(target=answer_counts, daemon=True).start()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", listen))
    srv.listen(256)
    print("ready", flush=True)
    while True:
        c, _ = srv.accept()
        threading.Thread(target=client, args=(c,), daemon=True).start()


# ── the test's side ────────────────────────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Wire:
    def __init__(self, proc, dsn: str, control: int, delay_ms: float):
        self.proc, self.dsn, self.control, self.delay_ms = proc, dsn, control, delay_ms

    def counts(self) -> dict:
        with socket.create_connection(("127.0.0.1", self.control)) as c:
            data = b""
            while True:
                d = c.recv(65536)
                if not d:
                    break
                data += d
        return json.loads(data)

    @staticmethod
    def since(before: dict, after: dict) -> dict:
        return {k: after[k] - before[k] for k in KINDS}

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def start(dsn: str, delay_ms: float = 0.0) -> Wire:
    """Start the proxy in front of the Postgres `dsn` names; the Wire's `dsn` reaches it through the
    proxy (same user, password, database and query string)."""
    u = urlsplit(dsn)
    listen, control = _free_port(), _free_port()
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), str(listen), u.hostname or "127.0.0.1",
                             str(u.port or 5432), str(delay_ms), str(control)],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if line.strip() != "ready":
        proc.kill()
        raise RuntimeError(f"the wire proxy did not start: {line!r}")
    auth = (u.username or "") + (f":{u.password}" if u.password else "")
    netloc = (auth + "@" if auth else "") + f"127.0.0.1:{listen}"
    return Wire(proc, urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment)), control, delay_ms)


if __name__ == "__main__":
    port, host, tport, delay, ctl = sys.argv[1:6]
    _serve(int(port), (host, int(tport)), float(delay) / 1000.0, int(ctl))
