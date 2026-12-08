"""The Codex login a station runs on (TR-1854): a ChatGPT sign-in saved in `auth.json`, and nothing else.

Codex 0.171.0 writes the kind of login in the file's `auth_mode` (`chatgpt` for `codex login`, `apikey` for
`codex login --with-api-key`, and so on). A file with no `auth_mode` (an older one, or a personal access token)
is read by its keys, as Codex reads it. Each case uses a fixture login file with fake values that look like
secrets, a throwaway crew home, a fake Tares whose runtime slot holds Codex and the fake `codex`
(tests/factory/fake_codex.py).

 a. the check (codex.login_problem, check_login): a ChatGPT sign-in passes, with or without `auth_mode`; an API
    key, an access token, an agent identity, an unknown mode, an `auth_mode` that is not a name, invalid JSON,
    a file that is not a JSON object and a file that cannot be read are refused, each with what was found (the
    mode's name only), that a station runs on a ChatGPT sign-in only, and `codex login`; no login at all says
    a keyring login or an API key in the environment is not used; no message holds a value of the file;
 b. a station's start (launch.launch, which spawn, revive and restart call): a ChatGPT sign-in starts; every
    refused login stops it before anything is written for the station (no record, no file, no app-server),
    `prepare_home` refuses it too, and so do `revive` and `restart` of a recorded station;
 c. `crew up`: a refused login stops it before any station starts; the no-login message says what the doctor
    says, that a keyring login or an API key is not used;
 d. `doctor`: a ChatGPT sign-in is ok; each refused login is a FIX with `codex login`, in the text and in --json;
 e. a login in the environment: Codex 0.171.0 signs in with CODEX_ACCESS_TOKEN (the app-server) or CODEX_API_KEY
    (`codex exec`, the reviewer's second look) ahead of the login file, so a station started with them set gets
    neither (and starts on the ChatGPT sign-in), and the doctor warns, naming the variables and not their values;
 f. no fixture's secret value is in any stdout or stderr the commands wrote, nor in any file under the crew
    homes, the Tares home or the station folders (the fixture files themselves aside).

Unix only: on Windows the test says so and passes.

Run: python tests/test_crew_codex_login.py
"""
import io
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if sys.platform == "win32":
    print("skipped on Windows: the fake codex here is a POSIX shell script (tests/test_crew_codex_port.py runs a "
          "Codex station there)\n\n0 passed, 0 failed")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

SCRATCH = Path(tempfile.mkdtemp(prefix="tcl-", dir="/tmp"))   # short: a socket's path holds about a hundred bytes
for _k in [k for k in os.environ if k.startswith(("TARES", "FACTORY", "FAKE_CLAUDE", "FAKE_CODEX", "CLAUDE", "CODEX"))]:
    del os.environ[_k]
os.environ.pop("TARESD_URL", None)
BIN = SCRATCH / "bin"
BIN.mkdir()
HOME = SCRATCH / "home"
os.environ.update(HOME=str(HOME), USERPROFILE=str(HOME), TARES_HOME=str(SCRATCH / "tares-home"),
                  PYTHON_KEYRING_BACKEND="keyring.backends.fail.Keyring", FACTORY_PAUSE="0", FACTORY_NO_WATCH="1",
                  FACTORY_DOCKER=str(SCRATCH / "no-docker"), TARES_FAKE_STRAYS_DIR=str(SCRATCH),
                  PATH=str(BIN))   # nothing on it but the fake codex and tares: no claude
LOGIN = HOME / ".codex" / "auth.json"
LOGIN.parent.mkdir(parents=True)
(BIN / "codex").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "factory" / "fake_codex.py"}" "$@"\n')
(BIN / "codex").chmod(0o755)
(BIN / "tares").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -c '
                           '"import sys; sys.argv[0] = \'tares\'; from tares.cli import main; main()" "$@"\n')
(BIN / "tares").chmod(0o755)   # the station's guard is `tares hook codex-guard`, found on its PATH
_crew_guard.install()   # an exec or spawn that would reach the real ~/factory fails the run (TR-1164)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE / "factory"))

import psutil  # noqa: E402

from tares.crew import codex as cx  # noqa: E402
from tares.crew import doctor, doctor_codex, launch, lifecycle, state, up  # noqa: E402
from tares.crew.client import TaresClient  # noqa: E402
from tares.crew.errors import CrewError  # noqa: E402
from tares.crew.paths import CrewPaths  # noqa: E402
import launch_support as LS  # noqa: E402

P = F = 0
FAKE_TOKEN = "tok-fake-codex-login-0123456789"
REV = "crew-reviewer"
KIT = LS.make_kit(SCRATCH)
_n = [0]
STARTED: list = []

# Every made-up value below holds this word, and nothing the product says does. The values are put together at run
# time, so the repository's secret scan (gitleaks) does not take this file for one that holds real keys.
SECRET = "SECRET"
TOKENS = {"id_token": f"fake-id-token-{SECRET}ID", "access_token": f"fake-access-{SECRET}ACCESS",
          "refresh_token": f"fake-refresh-{SECRET}REFRESH", "account_id": f"acct-{SECRET}ACCOUNT"}
# name: (the file's text, accepted, the mode's name a refusal says or "", the words of what was found)
FIXTURES = {
    "chatgpt": (json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": TOKENS,
                            "last_refresh": "2026-11-30T10:00:00Z"}), True, "", ""),
    "chatgpt with an exchanged key": (json.dumps({"auth_mode": "chatgpt", "OPENAI_API_KEY": f"sk-test-{SECRET}EXCHANGED",
                                                  "tokens": TOKENS}), True, "", ""),
    "chatgpt with no auth_mode": (json.dumps({"OPENAI_API_KEY": None, "tokens": TOKENS}), True, "", ""),
    "api key": (json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": f"sk-test-{SECRET}123"}), False, "apikey",
                "its auth_mode is apikey"),
    "api key with no auth_mode": (json.dumps({"OPENAI_API_KEY": f"sk-test-{SECRET}456"}), False, "apikey",
                                  "names no auth_mode, and Codex reads it as apikey"),
    "old sign-in with a key and no auth_mode": (json.dumps({"OPENAI_API_KEY": f"sk-test-{SECRET}OLD", "tokens": TOKENS}),
                                                False, "apikey", "Codex reads it as apikey"),
    "access token": (json.dumps({"OPENAI_API_KEY": None, "personal_access_token": f"at-test-{SECRET}PAT"}), False,
                     "personalAccessToken", "Codex reads it as personalAccessToken"),
    "agent identity": (json.dumps({"auth_mode": "agentIdentity", "OPENAI_API_KEY": None,
                                   "agent_identity": f"fake-agent-jwt-{SECRET}AGENT"}), False, "agentIdentity",
                       "its auth_mode is agentIdentity"),
    "unknown mode": (json.dumps({"auth_mode": "chatgptNext", "tokens": TOKENS}), False, "chatgptNext",
                     "which Codex 0.171.0 does not know"),
    "a mode in other letters": (json.dumps({"auth_mode": "ChatGPT", "tokens": TOKENS}), False, "ChatGPT",
                                "does not know"),
    "a value as the mode": (json.dumps({"auth_mode": f"sk-test-{SECRET}MODE"}), False, "", "is not a mode's name"),
    "a number as the mode": (json.dumps({"auth_mode": 7, "OPENAI_API_KEY": f"sk-test-{SECRET}NUMBER"}), False, "",
                             "is not a mode's name"),
    "invalid JSON": (json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": f"sk-test-{SECRET}BADJSON"})[:-1], False, "",
                     "is not valid JSON"),
    "not UTF-8": (b"\xff\xfe" + json.dumps({"OPENAI_API_KEY": f"sk-test-{SECRET}BYTES"}).encode(), False, "",
                  "is not valid JSON"),
    "not an object": (json.dumps([f"sk-test-{SECRET}ARRAY"]), False, "", "is not a JSON object"),
}
# every fake value of the fixtures: each holds the word SECRET
SECRETS = sorted({m for text, *_ in FIXTURES.values()
                  for m in re.findall(rf"[\w.-]*{SECRET}\w*", text.decode("utf-8", "replace") if isinstance(text, bytes) else text)})
assert len(SECRETS) >= 15, SECRETS   # each fixture's values are looked for below
ENV_TOKEN = f"at-test-{SECRET}ENV"   # a made-up CODEX_ACCESS_TOKEN, for e.
ENV_KEY = f"sk-test-{SECRET}ENVKEY"   # a made-up CODEX_API_KEY, for e.
SECRETS.extend([ENV_TOKEN, ENV_KEY])


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


def put_login(name):
    """Make the person's login file the fixture `name`."""
    if LOGIN.is_symlink() or LOGIN.exists():
        LOGIN.chmod(0o600)
        LOGIN.unlink()
    text = FIXTURES[name][0]
    if isinstance(text, bytes):
        LOGIN.write_bytes(text)
    else:
        LOGIN.write_text(text)
    LOGIN.chmod(0o600)


def no_secret(text):
    return not any(s in (text or "") for s in SECRETS)


def crew():
    """A fresh crew home with no station recorded and a fake Tares on the Codex runtime; returns (tares, paths)."""
    _n[0] += 1
    tmp = SCRATCH / f"t{_n[0]}"
    tmp.mkdir()
    LS.make_crew(tmp, {"token": FAKE_TOKEN})
    tares = LS.FakeTares({"runtime": "codex"})
    tares.__enter__()
    paths = CrewPaths.at(tmp / "crew")
    for k in [k for k in os.environ if k.startswith("FAKE_CODEX_")]:
        del os.environ[k]
    os.environ.update(FACTORY_CREW_HOME=str(paths.home), TARESD_URL=tares.url, TARES_PLUGIN_DIR=str(KIT),
                      TARES_FACTORY_MCP_URL=tares.url + "/mcp", FAKE_CODEX_DAEMON=str(SCRATCH / "d"),
                      FAKE_CODEX_RECORD=str(tmp / "codex-record.json"))
    return tares, paths


def client(paths):
    c = TaresClient(paths, env=dict(os.environ), say=lambda _m: None)
    c.prime()
    return c


def run(fn, argv):
    """(exit code, stdout, stderr) of a command called as the dispatcher calls it."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv, dict(os.environ))
    return code, out.getvalue(), err.getvalue()


def start(paths, station=REV, role="reviewer"):
    """(error text or None, what the start wrote on stderr) of launch.launch, as spawn, revive and restart call it."""
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            launch.launch(client(paths), station, role, "", "", "", str(paths.home), "gpt-5.6-luna", "low",
                          "Boot as the reviewer station.")
    except CrewError as e:
        return str(e), err.getvalue()
    finally:
        pid = (state.stations_load(paths).get(station) or {}).get("codex", {}).get("pid")
        if pid and pid not in STARTED:
            STARTED.append(pid)
    return None, err.getvalue()


def alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def end(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    for _ in range(100):
        try:
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            pass
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


def station_files(paths):
    return sorted(p.name for p in paths.stations_dir.iterdir()) if paths.stations_dir.is_dir() else []


def checks(paths):
    d = doctor.Doctor(dict(os.environ), paths, root=str(KIT))
    with redirect_stderr(io.StringIO()):
        rows = d.collect()
    return {c.id: c for c in rows}


SAID: list = []   # every stdout and stderr a command wrote, for e.


def refusal_ok(text, name):
    """A refusal of the fixture `name` says what was found, that only a ChatGPT sign-in is taken, and `codex login`."""
    _, _, mode, found = FIXTURES[name]
    return (text is not None and found in text and (not mode or mode in text) and "not a ChatGPT sign-in" in text
            and "ChatGPT sign-in only" in text and "codex login" in text and str(LOGIN.resolve()) in text)


def check():
    """(the login file, or None, and the refusal's text, or None) of codex.check_login."""
    try:
        return cx.check_login(dict(os.environ)), None
    except CrewError as e:
        return None, str(e)


# ---------------------------------------------------------------------------------------------
print("a. the check")
for name, (_text, accepted, mode, found) in FIXTURES.items():
    put_login(name)
    got, err = check()
    SAID.append(err or "")
    if accepted:
        ck(f"{name}: accepted", err is None and got == LOGIN.resolve(), err)
    else:
        ck(f"{name}: refused, with what was found and `codex login`", refusal_ok(err, name) and got is None
           and "Run `codex login` and sign in with ChatGPT" in err, err)
    ck(f"{name}: no value of the file is said", no_secret(err), err)
mode, said = cx.login_mode(LOGIN)
ck("the mode is told by itself too", (mode, said) == ("", "it is not a JSON object"), (mode, said))
put_login("chatgpt")
LOGIN.chmod(0)
if os.access(LOGIN, os.R_OK):   # root reads it anyway: nothing to check
    ck("a file that cannot be read (skipped: this user reads any file)", True)
else:
    got, err = check()
    ck("a file that cannot be read: refused, with why and `codex login`", err is not None
       and "cannot be read (Permission denied)" in err and "ChatGPT sign-in only" in err and "codex login" in err, err)
LOGIN.chmod(0o600)
LOGIN.unlink()
got, err = check()
ck("no login file: refused, and a keyring login or an API key in the environment is said not to be used",
   err is not None and f"no Codex login at {LOGIN.resolve()}" in err and "system keyring" in err
   and "API key in the environment" in err and "codex login" in err, err)
LOGIN.mkdir()
got, err = check()
LOGIN.rmdir()
ck("a folder where the file belongs is no login", err is not None and "no Codex login at" in err, err)
put_login("api key")
elsewhere = SCRATCH / "elsewhere-auth.json"
LOGIN.rename(elsewhere)
os.symlink(elsewhere, LOGIN)
got, err = check()
ck("a login file that is a link is read where it points", err is not None and str(elsewhere.resolve()) in err
   and "its auth_mode is apikey" in err, err)
LOGIN.unlink()
elsewhere.unlink()
try:
    cx.check_login({"CODEX_HOME": str(SCRATCH / "nowhere")})
    err = None
except CrewError as e:
    err = str(e)
ck("CODEX_HOME names the folder of the login", err is not None
   and err.startswith(f"no Codex login at {SCRATCH.resolve() / 'nowhere' / 'auth.json'}"), err)

# ---------------------------------------------------------------------------------------------
print("b. a station's start")
tares, paths = crew()
for name, (_text, accepted, _mode, _found) in FIXTURES.items():
    if accepted:
        continue
    put_login(name)
    err, said = start(paths)
    SAID.extend([err or "", said])
    ck(f"{name}: the start is refused and nothing is written or started", refusal_ok(err, name)
       and not state.stations_load(paths) and station_files(paths) == []
       and not Path(os.environ["FAKE_CODEX_RECORD"]).exists(), (err, station_files(paths)))
put_login("api key")
try:
    cx.prepare_home(paths, REV, dict(os.environ), str(paths.home))
    err = None
except CrewError as e:
    err = str(e)
ck("prepare_home refuses it too, and makes no folder", refusal_ok(err, "api key")
   and not cx.station_home(paths, REV).exists(), err)
put_login("chatgpt with no auth_mode")
err, said = start(paths)
SAID.extend([err or "", said])
pid = (state.stations_load(paths).get(REV) or {}).get("codex", {}).get("pid", 0)
ck("a ChatGPT sign-in starts the station", err is None and pid and alive(pid)
   and f"started {REV} on Codex" in said, (err, said[-300:]))
ck("its folder links the person's login", os.path.realpath(cx.station_home(paths, REV) / "auth.json") == str(LOGIN.resolve()))
end(pid)
before = state.stations_load(paths).get(REV)
for name in ("api key", "access token", "invalid JSON"):
    put_login(name)
    for command in ("revive", "restart"):
        fn = lifecycle.cmd_revive if command == "revive" else lifecycle.cmd_restart
        code, out, err = run(fn, [command, REV])
        SAID.extend([out, err])
        row = state.stations_load(paths).get(REV) or {}
        ck(f"{command} of a recorded station on {name}: refused, and its record is as it was",
           code == 1 and refusal_ok(err, name) and row.get("codex") == before.get("codex") and not alive(pid),
           (code, err[-400:]))
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("c. crew up")
for name in ("api key", "api key with no auth_mode", "access token", "agent identity", "unknown mode", "invalid JSON",
             "not an object"):
    tares, paths = crew()
    put_login(name)
    code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
    SAID.extend([out, err])
    ck(f"{name}: crew up says so and starts nothing", code == 1 and refusal_ok(err, name)
       and not state.stations_load(paths) and station_files(paths) == []
       and not Path(os.environ["FAKE_CODEX_RECORD"]).exists(), (code, err[-400:], station_files(paths)))
    tares.__exit__()
tares, paths = crew()
LOGIN.unlink()
code, out, err = run(up.cmd_crew_up, ["crew", "up", "--yes", "--no-watch"])
SAID.extend([out, err])
ck("no login: crew up says, as the doctor does, that a keyring login or an API key in the environment is not used",
   code == 1 and "no Codex login" in err and "system keyring" in err and "API key in the environment" in err
   and "codex login" in err and not state.stations_load(paths), err[-400:])
by = checks(paths)
ck("and the doctor's FIX says the same", by["codex_login"].level == "fix" and "system keyring" in by["codex_login"].message
   and "API key in the environment" in by["codex_login"].message, by["codex_login"])
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("d. doctor")
tares, paths = crew()
for name, (_text, accepted, _mode, found) in FIXTURES.items():
    put_login(name)
    rows, _ = doctor_codex.machine(dict(os.environ))
    row = next(r for r in rows if r[1] == "codex_login")
    SAID.append(row[2])
    if accepted:
        ck(f"{name}: ok", row[0] == "ok" and str(LOGIN.resolve()) in row[2] and "ChatGPT sign-in" in row[2], row)
    else:
        ck(f"{name}: a FIX with what was found, and `codex login`", row[0] == "fix" and found in row[2]
           and "ChatGPT sign-in only" in row[2] and row[3] == "codex login", row)
for name in ("api key", "access token", "not UTF-8"):
    put_login(name)
    code, out, err = run(doctor.cmd_doctor, ["doctor"])
    SAID.extend([out, err])
    line = next((x for x in out.splitlines() if "Codex login at" in x), "")
    ck(f"{name}: the doctor's text has the FIX", line.strip().startswith("FIX") and "not a ChatGPT sign-in" in line
       and FIXTURES[name][3] in line and "Run `codex login`" in line, out[-800:])
    code, out, err = run(doctor.cmd_doctor, ["doctor", "--json"])
    SAID.extend([out, err])
    doc = json.loads(out)
    check = next((c for c in doc["checks"] if c["id"] == "codex_login"), {})
    ck(f"{name}: and so has --json", check.get("level") == "fix" and FIXTURES[name][3] in check.get("message", "")
       and check.get("fix") == "codex login", check)
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("e. a login in the environment")
tares, paths = crew()
put_login("chatgpt")
os.environ.update(CODEX_ACCESS_TOKEN=ENV_TOKEN, CODEX_API_KEY=ENV_KEY)
err, said = start(paths)
SAID.extend([err or "", said])
pid = (state.stations_load(paths).get(REV) or {}).get("codex", {}).get("pid", 0)
record = json.loads(Path(os.environ["FAKE_CODEX_RECORD"]).read_text()) if Path(os.environ["FAKE_CODEX_RECORD"]).exists() else {}
ck("CODEX_ACCESS_TOKEN and CODEX_API_KEY set: the station starts, and its app-server gets neither", err is None and pid
   and alive(pid) and record.get("login_env") == [], (err, record))
end(pid)
rows, _ = doctor_codex.machine(dict(os.environ))
by_id = {r[1]: r for r in rows}
SAID.extend(r[2] for r in rows)
warn = by_id.get("codex_login_env", ())
ck("the doctor's login is ok, and it warns that both are set and not given to a station",
   by_id["codex_login"][0] == "ok" and warn[:2] == ("warn", "codex_login_env")
   and "CODEX_ACCESS_TOKEN and CODEX_API_KEY are set" in warn[2] and "a station does not get them" in warn[2]
   and warn[3] == "unset CODEX_ACCESS_TOKEN CODEX_API_KEY", rows)
code, out, err = run(doctor.cmd_doctor, ["doctor", "--json"])
SAID.extend([out, err])
check = next((c for c in json.loads(out)["checks"] if c["id"] == "codex_login_env"), {})
ck("and so does --json, as a warning", check.get("level") == "warn"
   and check.get("fix") == "unset CODEX_ACCESS_TOKEN CODEX_API_KEY", check)
del os.environ["CODEX_API_KEY"]
rows, _ = doctor_codex.machine(dict(os.environ))
warn = next((r for r in rows if r[1] == "codex_login_env"), ())
ck("one of them: the warning names it alone", warn and "CODEX_ACCESS_TOKEN is set" in warn[2]
   and "a station does not get it " in warn[2] and warn[3] == "unset CODEX_ACCESS_TOKEN", warn)
os.environ["CODEX_ACCESS_TOKEN"] = "  "
rows, _ = doctor_codex.machine(dict(os.environ))
ck("a blank CODEX_ACCESS_TOKEN, which Codex ignores, is no warning", all(r[1] != "codex_login_env" for r in rows), rows)
del os.environ["CODEX_ACCESS_TOKEN"]
rows, _ = doctor_codex.machine(dict(os.environ))
ck("unset: no warning", all(r[1] != "codex_login_env" for r in rows), rows)
tares.__exit__()

# ---------------------------------------------------------------------------------------------
print("f. no secret is said or written")
ck("nothing a command or the check said holds a value of a login file", all(no_secret(s) for s in SAID),
   next((s[:300] for s in SAID if not no_secret(s)), ""))
fixtures = {LOGIN.resolve()}
found = []
for top in [SCRATCH / f"t{i}" for i in range(1, _n[0] + 1)] + [SCRATCH / "tares-home", SCRATCH / "d"]:
    for folder, _dirs, files in os.walk(top):
        for f in files:
            p = Path(folder, f)
            if p.is_symlink() or p.resolve() in fixtures or not p.is_file():
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if any(s.encode() in data for s in SECRETS):
                found.append(str(p))
ck("no file under the crew homes, the Tares home or the station folders holds one", not found, found)

# ---------------------------------------------------------------------------------------------
for pid in STARTED:
    end(pid)
left = [pid for pid in STARTED if alive(pid)]
ck("no app-server of the test is left running", not left, left)
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
