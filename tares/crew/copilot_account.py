"""Whether a Copilot station is signed in, and what it may ask (TR-1883).

A station on GitHub Copilot CLI is one `copilot --headless` server with a home and a Copilot folder of its own
(TR-1880), so the sign-in a person sees in their own terminal says nothing certain of a station's: only the
server, started as a station's is, can say. Two things ask it, with the same two calls, neither of which asks a
model (`copilot_sdk.Link.about`, `.models`):

  * `probe`, before a crew starts and for the doctor of a crew that runs no station yet. It starts a server of
    its own in a folder that is removed again, with the environment a station's server gets, asks, and stops
    it. Nothing of the crew's is written, and nothing of the person's own Copilot folder is read or changed.
    It takes about three seconds, nearly all of it the server's start;
  * a station's controller, when it attaches and every few minutes after (`read`, kept as the station's
    `copilot.account` by `write`): what the status and the doctor say of a running station is that station's
    own server's word, never another one's.

What was measured on Copilot CLI 1.0.119 with nobody signed in: `auth.getStatus` answers
`{"isAuthenticated": false, "statusMessage": "Not authenticated"}` and `models.list` fails with "Not
authenticated. Please authenticate first.". A server that runs offline on a provider of its own
(COPILOT_OFFLINE, as the live test's stand-in model does) answers the same and needs no sign-in, so `offline`
is asked of the environment first. A signed-in answer was not measured (TR-1887 runs a station on a real
account): `login`, `host` and `auth_type` are shown as Copilot gives them.

The verdict (`verdict`) is one of:

    ok        signed in, or offline on a provider of its own
    signed-out   Copilot says nobody is signed in: no model answers a station
    unknown   Copilot could not be asked (the reason is kept): nothing is concluded from it

`model_problem` says what is wrong with a model a station is set to, from the models the account may ask:
not among them, or switched off by the account's organisation (`policy` "disabled").

Standard library and the crew modules.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time

from . import state
from .errors import CrewError
from .paths import ME, CrewPaths

FILE = "copilot.account"       # a station's own file: what its server last said of the sign-in
OFFLINE_ENV = "COPILOT_OFFLINE"
TOKEN_ENVS = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")   # where Copilot looks for a token first
ASK_WAIT = 20.0      # seconds one question may take
EVERY = 300.0        # seconds between two reads by a station's controller
MAX_AGE = 900.0      # a reading older than this is said with its age
OK, SIGNED_OUT, UNKNOWN = "ok", "signed-out", "unknown"

SIGN_IN_FIX = ("give the crew a GitHub token Copilot may use in the environment the crew is started from "
               f"({TOKEN_ENVS[0]}), or sign in (copilot login); then {ME} doctor says whether a station finds it")
SIGNED_OUT_WHY = ("a station runs with a home and a Copilot folder of its own, so a sign-in kept in your own "
                  "Copilot folder may not reach it")


def offline(env=None) -> bool:
    """Does a server started from this environment run offline, on a provider of its own? It needs no sign-in."""
    env = os.environ if env is None else env
    return str(env.get(OFFLINE_ENV) or "").strip().lower() not in ("", "0", "false", "no", "off")


# ---------- asking a server ----------


async def read(link, session=None, env=None) -> dict:
    """Ask the server behind `link` for its version and sign-in, the models the account may ask, and (with
    `session`) the model that session asks now. Never raises: what could not be asked is kept as its reason
    (`error` for the sign-in, `models_error` for the models)."""
    doc = {"at": round(time.time(), 3), "offline": offline(env)}
    try:
        doc.update(await asyncio.wait_for(link.about(), ASK_WAIT))
    except Exception as e:  # noqa: BLE001 - whatever the SDK raises: the reason is the answer
        doc["error"] = f"{type(e).__name__}: {e}"[:300]
        return doc
    try:
        doc["models"] = await asyncio.wait_for(link.models(), ASK_WAIT)
    except Exception as e:  # noqa: BLE001 - signed out, off by policy, no network: Copilot's own words
        doc["models_error"] = _words(e)
    if session is not None:
        try:
            doc["model"] = await asyncio.wait_for(session.model(), ASK_WAIT)
        except Exception:  # noqa: BLE001 - a session that does not say is shown with the model it was set to
            pass
    return doc


def _words(e: Exception) -> str:
    """What Copilot said, without the wire's own wrapping ("JSON-RPC Error -32603: Request x failed with
    message: ...")."""
    text = str(e).strip() or type(e).__name__
    mark = "failed with message:"
    return (text.split(mark, 1)[1].strip() if mark in text else text)[:300]


def verdict(doc: dict | None) -> str:
    """OK, SIGNED_OUT or UNKNOWN for what a server said (`read`'s answer)."""
    if not isinstance(doc, dict) or not doc:
        return UNKNOWN
    if doc.get("offline"):
        return OK
    if doc.get("error"):
        return UNKNOWN
    return OK if doc.get("authenticated") is True else SIGNED_OUT


def who(doc: dict) -> str:
    """One phrase for a sign-in that is there: "signed in as <login> on <host>", with what Copilot names."""
    if doc.get("offline"):
        return f"offline on a provider of its own ({OFFLINE_ENV}), which needs no sign-in"
    said = "signed in"
    if doc.get("login"):
        said += f" as {doc['login']}"
    host = str(doc.get("host") or "").replace("https://", "").rstrip("/")
    if host and host != "github.com":
        said += f" on {host}"
    if doc.get("auth_type"):
        said += f" ({doc['auth_type']})"
    return said


def signed_out_text(doc: dict, whom: str = "a station") -> str:
    """The sentence for a server nobody is signed in to."""
    said = str(doc.get("message") or "Not authenticated").strip().rstrip(".")
    return (f"GitHub Copilot CLI finds no sign-in as {whom} runs it (it says: {said}), so no model would answer: "
            f"{SIGNED_OUT_WHY}")


def model_problem(doc: dict | None, model: str) -> str:
    """Why a station set to `model` would get no answer from it, "" when nothing says so: the account's own
    list does not have it, or the account's organisation switched it off. A list that could not be read
    says nothing."""
    from .copilot import claude_code_name
    if not model or not isinstance(doc, dict) or doc.get("offline") or not isinstance(doc.get("models"), list):
        return ""
    if claude_code_name(model):   # not handed to Copilot: the station runs on the account's default
        return ""
    known = {str(m.get("id")): m for m in doc["models"] if isinstance(m, dict)}
    if model not in known:
        some = ", ".join(sorted(known)[:8]) + (", ..." if len(known) > 8 else "")
        return f"{model} is not a model Copilot gives this account ({some or 'it lists none'})"
    if known[model].get("policy") == "disabled":
        return (f"{model} is switched off for this account by its organisation's Copilot policy; an "
                "administrator of the organisation enables it in its Copilot settings")
    return ""


# ---------- a station's reading ----------


def _file(paths: CrewPaths, station: str):
    return paths.station_file(station, FILE)


def write(paths: CrewPaths, station: str, doc: dict) -> dict:
    """Keep what the station's server said (0600: it names the account)."""
    state.write_json(_file(paths, station), doc, mode=0o600)
    return doc


def keep(paths: CrewPaths, station: str, doc: dict) -> dict:
    """Keep a reading a station's controller just took, and give back what is kept. A read that failed (the
    server did not answer in time, the connection went: `error`) says nothing of the sign-in, so it does not
    take the place of an answer Copilot gave: that answer stays, with the failed read next to it (`unread`:
    {at, error}), and the status and the doctor go on saying what Copilot last said, with its age. With no
    answer kept yet, the failed read is what there is."""
    if verdict(doc) == UNKNOWN:
        last = load(paths, station)
        if verdict(last) != UNKNOWN:
            return write(paths, station, {**{k: v for k, v in last.items() if k != "unread"},
                                          "unread": {"at": doc.get("at"), "error": str(doc.get("error") or "")}})
    return write(paths, station, doc)


def load(paths: CrewPaths, station: str) -> dict:
    """What the station's server last said of the sign-in, {} when it never did."""
    doc = state.read_json(_file(paths, station), None)
    return doc if isinstance(doc, dict) else {}


def forget(paths: CrewPaths, station: str) -> None:
    try:
        _file(paths, station).unlink()
    except OSError:
        pass


def age(doc: dict, now: float | None = None) -> float | None:
    try:
        return max(0.0, (time.time() if now is None else now) - float(doc.get("at")))
    except (TypeError, ValueError):
        return None


# ---------- asking before a crew starts ----------


def probe(binary: str, env=None, sleep=time.sleep) -> dict:
    """Start a server as a station's is started, in a folder of its own that is removed again, and ask it
    (`read`). Never raises: a server that does not start, or an SDK that is not there, is the reading's
    `error`. Nothing of the crew's is written."""
    from . import copilot as cp
    from . import copilot_sdk
    from . import copilot_station as cs
    env = dict(os.environ if env is None else env)
    base = tempfile.mkdtemp(prefix="tares-copilot-ask-")
    doc = {"at": round(time.time(), 3), "offline": offline(env)}
    pid = None
    try:
        from pathlib import Path
        root = Path(base)
        for d in ("home", "copilot-home"):
            (root / d).mkdir()
        plan = {"args": list(cp.SERVER_ARGS),
                "env": {"HOME": str(root / "home"), "COPILOT_HOME": str(root / "copilot-home"),
                        "COPILOT_DISABLE_LOGIN_SHELL_ENV": "1", "COPILOT_AUTO_UPDATE": "false"}}
        try:
            # started from what a station's server is started from: the person's own key for Tares is kept
            # from it, as from every process the crew starts
            from .launch import KEPT_FROM_CHILDREN
            pid, _born, port = cp._start_server(binary, plan, base, root, KEPT_FROM_CHILDREN, sleep, env=env,
                                                quiet=True)
        except CrewError as e:
            doc["error"] = e.message
            return doc
        token = (root / "token").read_text(encoding="utf-8").strip()

        async def ask() -> dict:
            link = await asyncio.wait_for(copilot_sdk.load(env).connect("127.0.0.1", port, token), ASK_WAIT)
            try:
                return await read(link, env=env)
            finally:
                await link.close()

        try:
            with copilot_sdk.quiet():   # a request that fails is the answer here, not a traceback on the screen
                doc = asyncio.run(ask())
        except Exception as e:  # noqa: BLE001 - no SDK, a token refused, a server that went: the reason is kept
            doc["error"] = e.message if isinstance(e, CrewError) else f"{type(e).__name__}: {e}"[:300]
        return doc
    finally:
        if pid is not None:
            cs._end(pid, cs.STOP_GRACE, sleep)
        shutil.rmtree(base, ignore_errors=True)
