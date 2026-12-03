"""The crew's machine interface (TR-1067): `--json` on status, roster and desk, one error shape, and `events`.

What this checks, against the real commands in a throwaway crew (tests/_crew_fake.py: the fake Claude Code,
a stub Tares on a local port):

  - every document `status --json`, `roster --json`, `desk --json` and `events --json` prints validates
    against its schema in tares/crew/schemas/ (JSON Schema draft 2020-12, checked with jsonschema, a
    test-only dependency), carries schema_version 1 and is the only thing on stdout;
  - a failure with --json is the error shape (schemas/error.json) on stdout with exit 1, whichever command
    fails and whatever the cause; without --json it is the text line on stderr, as before;
  - `events`: three events written, a read with --since after the second gives only the third; the file
    truncated, then rotated, is followed on; a half-written line waits for its end; a cursor of another file
    or past the end starts at 0; and one run of the real command over a pipe, reconnected with its cursor;
  - the samples under tests/fixtures/crew_contract/ are what the commands print (ids and ports aside) and
    validate too. TARES_UPDATE_FIXTURES=1 rewrites them.

The text of status, roster and desk is not compared here: tests/test_crew_views.py and the parity harness do.
Untested on real Windows (TR-946): the file id of a rotated events file is what os.stat reports there.

Run: python tests/test_crew_contract.py
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "factory"))

import _crew_guard  # noqa: E402  (read before HOME changes: it remembers the real home)

_crew_guard.scratch_home()   # the probes below inherit this process's HOME: not the real one (TR-1164)
import fake_claude  # noqa: E402
from fake_launch import CAPABILITY as LAUNCH_CAPABILITY, launch_answer  # noqa: E402
from fake_rules import RULES_PATH, rules_answer  # noqa: E402
from _crew_fake import fake_crew_env  # noqa: E402

from tares.crew import contract, dispatch, events  # noqa: E402

try:
    from jsonschema import Draft202012Validator, FormatChecker  # noqa: E402
except ImportError:
    print("FAIL  jsonschema is not installed (a test-only dependency: pip install jsonschema)")
    print("\n0 passed, 1 failed")
    sys.exit(1)

SCHEMAS = ROOT / "tares" / "crew" / "schemas"
FIXTURES = ROOT / "tests" / "fixtures" / "crew_contract"
UPDATE = os.environ.get("TARES_UPDATE_FIXTURES") == "1"
NO_FAKE_CLAUDE = os.name == "nt" or not Path("/bin/bash").exists()  # the fake claude is a bash script
P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail!s}"[:600]))


# ---------- schemas ----------

VALIDATORS = {}
for _f in sorted(SCHEMAS.glob("*.json")):
    if _f.name == "schema_version.json":
        continue
    _schema = json.loads(_f.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(_schema)
    VALIDATORS[_f.stem] = Draft202012Validator(_schema, format_checker=FormatChecker())


def problems(name, doc):
    """What is wrong with doc against schemas/<name>.json; [] when it validates."""
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in VALIDATORS[name].iter_errors(doc)]


# ---------- a stub Tares ----------

WORLD = {"desk": [], "projects": [], "settings": {"autonomy": "L4-ship"},
         "setup": {}, "setup_progress": {}, "setup_repos": {}, "setup_http": 200, "setup_seen": []}


def _field(name, label, kind="text", required=False, help="", placeholder="", options=(), rows=(), value="",
           saved=False, picker=""):
    """A field of a setup form with the keys the cell sends for one (tares/screens/factory_setup.py field_of):
    a secret has no `value`, only `saved`; a bool has a boolean; a mapping has `rows` (its keys are `rows[].key`, its
    `options` are [] and its `value` is null); a select has `options`."""
    out = {"name": name, "label": label, "kind": kind, "required": required,
           "requirement": "Required" if required else "Optional", "placeholder": placeholder, "help": help,
           "error": "" if kind == "bool" else f"Enter {label.lower()}.", "options": list(options),
           "rows": list(rows), "value": value, "saved": saved, "saved_note": "A key is saved. Leave this blank to keep it." if saved else "",
           "picker": picker, "picker_help": "", "picker_placeholder": "", "picker_loading": "", "picker_more": ""}
    if kind == "secret":
        del out["value"]
    if kind == "mapping":
        out["options"], out["value"] = [], None
    return out


def _form(mode, title, fields):
    return {"mode": mode, "title": title, "lead": f"{title}. It becomes the default.",
            "save_label": "Save and connect" if mode == "connect" else "Save", "save_as_default": mode == "connect",
            "test_hint": f"Test connection checks the settings above with {title}. Nothing is saved by it.", "fields": fields}


def _integration(id, title, form=None, **more):
    return {"id": id, "title": title, "description": f"{title} is a sample.", **more, "form": form}


def sample_setup():
    """The document GET /api/factory/setup gives, cut to three steps, with invented names. Every kind of field is
    in it: text, secret (saved and not), bool, select and mapping. The cell's own integrations carry no select or
    bool field in a factory form today; they are here so the sample shows every kind a form can hold."""
    mapping = [{"key": k, "label": lab, "aria_label": f"Orders status for {lab}", "value": v} for k, lab, v in
               (("todo", "To do", "Open"), ("in_progress", "In progress", "Doing"), ("in_review", "In review", ""), ("done", "Done", "Closed"))]
    tickets = {
        "slot": "tickets", "number": 1, "name": "Tickets", "why": "Where the crew's tickets live and where their status is kept.",
        "state": "set", "set": True, "line": "Tares and 1 more", "note": None, "banner": None,
        "connected_heading": "Connected (2)",
        "connected": [
            _integration("tares", "Tares", tags=[{"key": "default", "text": "Default"}, {"key": "built_in", "text": "Built in"}],
                         default=True, built_in=True, via=None, who="", picked_by=[], follows=1, use="Projects use it unless they pick another.",
                         actions=[], blocked=None, confirm=None, last_test=None),
            _integration("linear", "Linear", tags=[{"key": "key", "text": "API key"}], default=False, built_in=False, via="key", who="",
                         picked_by=[{"uid": "p1", "name": "shop"}], follows=0, use="Used by shop.",
                         actions=[{"key": "edit", "label": "Edit settings"}, {"key": "make_default", "label": "Make default"},
                                  {"key": "remove", "label": "Remove"}],
                         blocked=None, confirm={"title": "Remove Linear", "text": "1 project picks Linear: shop. They move to the default, Tares.",
                                                "yes": "Remove it", "no": "Keep it", "moves_projects": True},
                         form=_form("edit", "Edit Linear", [_field("api_key", "API key", "secret", saved=True, placeholder="Saved. Leave blank to keep it.",
                                                                  help="A Linear personal API key.")]),
                         last_test=None)],
        "available_heading": "Connect another",
        "available": [
            {"id": "github", "title": "GitHub Issues", "description": "Tickets are issues in one repository.", "enterprise": False,
             "allowed": True, "button": "Connect GitHub", "reason": None,
             "app": {"url": "https://connect.example.test/github", "service": "GitHub", "app_name": "GlassFlow GitHub App",
                     "button": "Connect GitHub", "repo_step": True, "steps": ["GitHub opens in this window."],
                     "note": "Tares reads and writes issues through the app.", "use_key_label": "Use a GitHub credential instead",
                     "use_app_label": "Connect with the GitHub App instead", "stage": "start", "done": None},
             "form": _form("connect", "Connect GitHub Issues", [
                 _field("repo", "Repository", required=True, placeholder="owner/name", picker="github_repo",
                        help="The repository that holds the issues, as owner/name."),
                 _field("credential", "GitHub credential", help="The name of a GitHub credential stored on this workspace."),
                 _field("issue_label", "Issue label")])},
            {"id": "jira", "title": "Jira", "description": "Tickets live in a Jira project.", "enterprise": True, "allowed": False,
             "button": "Connect", "reason": "This workspace has no licence. Without it, Jira cannot be connected.", "app": None, "form": None}],
        "footer": {"hint": "", "next": "Next: Review"}}
    review = {
        "slot": "review", "number": 2, "name": "Review", "why": "Who reviews each pull request before it can merge.",
        "state": "not_set", "set": False, "line": "Tares (not set yet)", "note": None, "banner": None,
        "connected_heading": "Connected (1)",
        "connected": [_integration("tares", "Tares", tags=[{"key": "default", "text": "Default"}], default=True, built_in=True, via=None,
                                   who="", picked_by=[], follows=0, use="Every project uses it.",
                                   actions=[{"key": "keep", "label": "Use Tares"}], blocked=None, confirm=None, last_test=None)],
        "available_heading": "Connect another",
        "available": [{"id": "northreview", "title": "Northreview", "description": "Northreview reviews each pull request.",
                       "enterprise": False, "allowed": True, "button": "Connect", "reason": None, "app": None,
                       "form": _form("connect", "Connect Northreview", [
                           _field("key", "API key", "secret", required=True, help="A Northreview API key."),
                           _field("strict", "Block on every comment", "bool", value=False),
                           _field("mode", "Review depth", "select", options=["quick", "thorough"], value="quick")])}],
        "footer": {"hint": "", "next": "Next: CI"}}
    ci = {
        "slot": "ci", "number": 3, "name": "CI", "why": "Where Tares looks to see whether a pull request's checks pass.",
        "state": "set", "set": True, "line": "GitHub Actions for GitHub repos, local checks otherwise", "note": None, "banner": None,
        "connected_heading": "Connected (1)",
        "connected": [_integration("local", "Automatic", tags=[{"key": "default", "text": "Default"}], default=True, built_in=True,
                                   via=None, who="", picked_by=[], follows=0, use="", actions=[], blocked=None, confirm=None, last_test=None)],
        "available_heading": "Connect another",
        "available": [{"id": "ordersboard", "title": "Orders board", "description": "Reads statuses from a board.", "enterprise": False,
                       "allowed": True, "button": "Connect", "reason": None, "app": None,
                       "form": _form("connect", "Connect Orders board", [
                           _field("site", "Site address", required=True, placeholder="https://orders.example.test"),
                           _field("status", "Status mapping", "mapping", rows=mapping,
                                  help="Match each Tares stage to the status that means it.")])}],
        "footer": {"hint": "", "next": "Finish setup"}}
    return {"title": "Set up your factory", "exit_label": "Exit setup",
            "edition": {"key": "self_hosted", "name": "Self-hosted", "cloud": False},
            "licence": {"state": "none", "ended_on": None, "text": "This workspace has no licence."},
            "progress": {"set": 3, "total": 6, "text": "3 of 6 done"},
            "onboarding": {"choices": {"chosen": False}, "github": {"connected": False}},
            "terminal": [{"id": "install", "where": "terminal", "done": True}],
            "tools": {"github": {"connected": False, "detail": ""}, "slack": {"connected": False, "detail": ""}},
            "steps": [tickets, review, ci]}


WORLD["setup"] = sample_setup()
WORLD["setup_progress"] = {"set": 3, "total": 6, "text": "3 of 6 done", "projects": 1}
WORLD["setup_repos"] = {"repos": ["northwind/orders-api", "northwind/web-shop"], "error": "", "note": ""}
SETUP_ROUTES = {"/api/factory/setup": "setup", "/api/factory/setup/progress": "setup_progress",
                "/api/factory/setup/github/repos": "setup_repos"}


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
        if path in SETUP_ROUTES:   # the setup screen's routes (tares/screens/factory_setup.py); setup_http is the status they answer with
            WORLD["setup_seen"].append(self.path)
            status = WORLD["setup_http"]
            raw = json.dumps(WORLD[SETUP_ROUTES[path]] if status == 200 else {"detail": "stub says no"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path.startswith("/api/factory/stations/") and path.endswith("/launch"):   # the launch `settings` starts from (TR-870)
            hit = launch_answer(self.path, self.headers, WORLD["projects"], lambda name, role: rules_answer("", role, name, "", ""),
                                WORLD["settings"]["autonomy"], UP)
            raw = json.dumps(hit[1]).encode()
            self.send_response(hit[0])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        body = {"/health": {"status": "ok", "version": "9.9.9", "capabilities": ["guardrail_rules", LAUNCH_CAPABILITY]},
                RULES_PATH: rules_answer(q.get("station", ""), q.get("role", "builder"), "", "", ""),
                "/api/crew/settings": {"settings": WORLD["settings"]},
                "/api/crew/projects": {"projects": WORLD["projects"]},
                "/api/desk": {"desk": WORLD["desk"]}}.get(path)
        raw = json.dumps(body if body is not None else {}).encode()
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_GET  # noqa: N815

    def do_PUT(self):  # noqa: N802
        """The writes `setup apply` sends: applied, but no connection to make the default in ci."""
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        slot = ([*self.path.split("/"), "", "", "", ""])[4]
        status, body = ((422, {"detail": "github is not connected for ci"}) if self.path.endswith("/ci/default")
                        else (200, {"slot": slot}))
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


SRV = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
PORT = SRV.server_address[1]
threading.Thread(target=SRV.serve_forever, daemon=True).start()
UP = f"http://127.0.0.1:{PORT}"
DOWN = "http://127.0.0.1:9"

# ---------- a crew, and a run in it ----------

TOP = Path(tempfile.mkdtemp(prefix="tares crew contract "))
N = [0]
OID, RID, BID, SID = "aaaa0001", "bbbb0002", "cccc0003", "dddd0004"


def station(role, sid, project="", status="active"):
    return {"role": role, "status": status, "project": project, "repo": "", "cwd": "", "model": "opus",
            "effort": "high", "id": sid}


def world(stations, agents, url=UP):
    N[0] += 1
    tmp = TOP / f"w{N[0]}"
    tmp.mkdir()
    env = fake_crew_env(tmp)
    env["TARESD_URL"] = url
    crew = Path(env["FACTORY_CREW_HOME"])
    if stations is None:
        (crew / "stations.json").unlink()
    else:
        (crew / "stations.json").write_text(json.dumps(stations, indent=2) + "\n", encoding="utf-8")
    fake_claude.write_agents(Path(env["FAKE_CLAUDE_STATE"]), agents)
    (Path(env["FAKE_CLAUDE_STATE"]) / "version").write_text("2.1.310\n", encoding="utf-8")
    return env, tmp


def crew_of():
    return {"crew-orchestrator": station("orchestrator", OID), "crew-reviewer": station("reviewer", RID),
            "shop-build-m1": station("builder", BID, project="shop"),
            "shop-build-m2": station("builder", SID, project="shop"),
            "old-station": station("helper", "eeee0005", status="stopped")}


def sessions():
    return [fake_claude.agent_row("working", OID, "crew-orchestrator", "/x", version="2.1.310"),
            fake_claude.agent_row("idle", RID, "crew-reviewer", "/x", version="2.1.310"),
            fake_claude.agent_row("waiting", BID, "shop-build-m1", "/x", version="2.1.100")]  # m2: gone


def tares(env, argv, extra=None, stdin=None):
    """(exit code, stdout, stderr) of `python -m tares.crew <argv>` with the Python engine."""
    e = dict(env, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8", **(extra or {}))
    e.setdefault("TARES_FAKE_STRAYS_DIR", str(FIXTURES))   # no ps-table.json there: an empty process table, never the machine's
    e.pop("PYTHONSTARTUP", None)
    p = subprocess.run([sys.executable, "-m", "tares.crew"] + argv, env=e, cwd=str(ROOT), capture_output=True,
                       input=stdin, text=True, encoding="utf-8", errors="replace", timeout=120)
    return p.returncode, p.stdout, p.stderr


def one_document(label, code, out, err, name, want_code=0):
    """Check exit code, one line on stdout, valid JSON that validates against schemas/<name>.json, nothing on
    stderr; return the document."""
    ck(f"{label}: exit {want_code}", code == want_code, f"{code} {err[-200:]}")
    lines = out.splitlines()
    ck(f"{label}: one line on stdout, LF ended", len(lines) == 1 and out.endswith("\n") and "\r" not in out, repr(out[:200]))
    try:
        doc = json.loads(out)
    except ValueError as e:
        ck(f"{label}: stdout is JSON", False, f"{e}: {out[:200]!r}")
        return {}
    bad = problems(name, doc)
    ck(f"{label}: validates against {name}.json", not bad, bad)
    ck(f"{label}: schema_version 1 first", doc.get("schema_version") == 1 and next(iter(doc)) == "schema_version")
    ck(f"{label}: nothing on stderr", err == "", err[:200])
    return doc


def fixture(name, text):
    """Compare text (ids, paths and the port made stable) with the committed sample; rewrite it on request."""
    path = FIXTURES / name
    if UPDATE:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    have = path.read_text(encoding="utf-8") if path.is_file() else None
    ck(f"sample {name} is what the command prints", have == text, f"differs; run with TARES_UPDATE_FIXTURES=1\n{text}")


def stable(text, tmp):
    text = text.replace(str(ROOT), "<ROOT>").replace(str(ROOT.resolve()), "<ROOT>").replace(str(tmp), "<T>").replace(str(tmp.resolve()), "<T>").replace(f":{PORT}", ":<PORT>")
    return re.sub(r"/private<T>", "<T>", text)


def pretty(doc):
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


# ---------- schemas themselves ----------

print("== the schemas")
ck("a schema for every --json output and for the error shape",
   {"status", "roster", "desk", "events", "settings", "doctor", "projects", "setup", "setup_questions", "setup_answers", "setup_apply", "result", "error", "login", "logout",
    "capabilities"} <= set(VALIDATORS), sorted(VALIDATORS))
version = json.loads((SCHEMAS / "schema_version.json").read_text(encoding="utf-8"))["schema_version"]
ck("every schema pins schema_version to the number in schema_version.json",
   all(v.schema["properties"]["schema_version"] == {"const": version} for n, v in VALIDATORS.items() if n != "settings"))
readme = (SCHEMAS / "README.md").read_text(encoding="utf-8") if (SCHEMAS / "README.md").is_file() else ""
ck("the README documents the exit codes", all(re.search(rf"^\|\s*{c}\s*\|", readme, re.M) for c in "012"), readme[:200])
_GOOD_QUESTION = {"id": "q", "text": "t", "kind": "text", "choices": [], "default": "", "recommendation": "",
                  "why": "w", "pattern": "", "when": None}
ck("error.json takes notes beside error, a list of strings only, and no other new key",
   problems("error", {"schema_version": 1, "error": {"code": "error", "message": "m"}, "notes": ["a"]}) == []
   and problems("error", {"schema_version": 1, "error": {"code": "error", "message": "m"}, "notes": "a"}) != []
   and problems("error", {"schema_version": 1, "error": {"code": "error", "message": "m"}, "other": 1}) != [])
ck("a document that is not the shape fails",
   problems("roster", {"schema_version": 1, "crew": "x", "orchestrator": "y"}) != []
   and problems("error", {"schema_version": 1, "error": {"code": "Bad Code", "message": "m"}}) != []
   and problems("events", {"schema_version": 1, "cursor": "abc", "event": {}}) != []
   and problems("doctor", {"schema_version": 1, "ok": True, "checks": [{"id": "x", "ok": True, "level": "bad", "message": "m", "fix": ""}]}) != []
   and problems("doctor", [{"id": "x", "ok": True, "message": "m", "fix": "", "level": "ok"}]) != []
   and problems("projects", {"schema_version": 1, "projects": [{"id": "p", "name": "n"}]}) != []
   and problems("setup_questions", {"schema_version": 1, "questions": [{"id": "q", "kind": "number"}]}) != []
   and problems("setup_questions", {"schema_version": 1}) != []
   and problems("setup_questions", {"schema_version": 1, "questions": [dict(_GOOD_QUESTION, why=None)]}) != []
   and all(problems("setup_questions", {"schema_version": 1, "questions": [{k: v for k, v in _GOOD_QUESTION.items() if k != drop}]}) != []
           for drop in _GOOD_QUESTION)
   and problems("setup_questions", {"schema_version": 1, "questions": [_GOOD_QUESTION]}) == []
   and problems("projects", {"schema_version": 1, "projects": [{"name": "n"}]}) != []
   and problems("projects", {"schema_version": 1, "projects": [{"name": "n", "builders": 0, "tickets_done": 1, "extra": True}]}) == []
   and problems("setup_answers", {"schema_version": 1, "saved": "crew_name", "grants": 1}) != [])
_CAP = {"schema_version": 1, "engine": "1.0.0", "commands": ["factory.status", "login"],
        "cell": {"url": "https://x.example.com", "version": "1.0.0", "capabilities": ["recall"]}}
ck("capabilities.json takes the shape, a cell of nulls, a cell key it does not know, and refuses the rest",
   problems("capabilities", _CAP) == []
   and problems("capabilities", dict(_CAP, cell={"url": None, "version": None, "capabilities": []})) == []
   and problems("capabilities", dict(_CAP, cell=dict(_CAP["cell"], later="x"))) == []
   and problems("capabilities", dict(_CAP, commands=[])) == []
   and all(problems("capabilities", {k: v for k, v in _CAP.items() if k != drop}) != [] for drop in _CAP)
   and all(problems("capabilities", dict(_CAP, cell={k: v for k, v in _CAP["cell"].items() if k != drop})) != [] for drop in _CAP["cell"])
   and problems("capabilities", dict(_CAP, commands=["login", "login"])) != []
   and problems("capabilities", dict(_CAP, commands=["login", 3])) != []
   and problems("capabilities", dict(_CAP, commands="login")) != []
   and problems("capabilities", dict(_CAP, commands=["Factory Status"])) != []
   and problems("capabilities", dict(_CAP, engine=None)) != []
   and problems("capabilities", dict(_CAP, cell=None)) != []
   and problems("capabilities", dict(_CAP, cell=dict(_CAP["cell"], url=5))) != []
   and problems("capabilities", dict(_CAP, cell=dict(_CAP["cell"], version=1))) != []
   and problems("capabilities", dict(_CAP, cell=dict(_CAP["cell"], capabilities="recall"))) != []
   and problems("capabilities", dict(_CAP, cell=dict(_CAP["cell"], capabilities=[1]))) != []
   and problems("capabilities", dict(_CAP, schema_version=2)) != []
   and problems("capabilities", dict(_CAP, extra=1)) != [])

# ---------- capabilities --json (TR-1415): no fake Claude Code needed, so it runs on Windows too ----------

print("== capabilities --json")


class Odd(BaseHTTPRequestHandler):
    """A cell whose /health is an error (500) that still carries a version, JSON whose fields are the wrong types
    (/odd), or a page that is not JSON (every other path)."""
    protocol_version = "HTTP/1.0"

    def do_GET(self):  # noqa: N802
        err, odd = self.path.startswith("/err"), self.path.startswith("/odd")
        raw = (b'{"version": "8.8.8", "capabilities": ["from_an_error"]}' if err
               else b'{"version": 5, "capabilities": ["recall", 1, null, "launch"]}' if odd else b"<html>not a tares</html>")
        self.send_response(500 if err else 200)
        self.send_header("Content-Type", "application/json" if err or odd else "text/html")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


ODD = ThreadingHTTPServer(("127.0.0.1", 0), Odd)
threading.Thread(target=ODD.serve_forever, daemon=True).start()
ODD_URL = f"http://127.0.0.1:{ODD.server_address[1]}"
CAP_HOME = TOP / "cap-home"
CAP_HOME.mkdir()
THE_KEY = "nvf_" + "k9_topsecret_key"   # built here so the file holds no key-shaped literal (gitleaks)


def cap(url="", argv=("capabilities", "--json"), home=CAP_HOME, saved=None):
    """(exit code, stdout, stderr) of `tares capabilities --json`, the real entry point, with every TARES_ variable
    gone but the data home; `url` is TARESD_URL, `saved` a login.json to put in the home."""
    e = {k: v for k, v in os.environ.items() if not k.startswith(("TARES_", "FACTORY_")) and k not in ("TARESD_URL", "PYTHONSTARTUP")}
    e.update(TARES_HOME=str(home), TARES_KEYRING="off", PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    if url:
        e["TARESD_URL"] = url
    lf = Path(home) / "login.json"
    lf.unlink(missing_ok=True)
    if saved is not None:
        lf.write_bytes(json.dumps(saved).encode("utf-8"))
    p = subprocess.run([sys.executable, "-c", "import sys; from tares.cli import main; main()", *argv], env=e, cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return p.returncode, p.stdout, p.stderr


code, out, err = cap(UP)
doc = one_document("capabilities, a cell that answers", code, out, err, "capabilities")
ck("capabilities: the cell is what /health says", doc.get("cell") == {"url": UP, "version": "9.9.9", "capabilities": ["guardrail_rules", LAUNCH_CAPABILITY]}, doc.get("cell"))
ck("capabilities: commands are the fixed list, with the machine commands named in the README",
   doc.get("commands") == list(__import__("tares.crew.capabilities", fromlist=["COMMANDS"]).COMMANDS)
   and {"factory.status", "factory.crew.up", "factory.restart", "login", "logout", "capabilities"} <= set(doc.get("commands", [])), doc.get("commands"))
vcode, vout, _ = cap(argv=("--version",))
ck("capabilities: engine is what tares --version shows", vcode == 0 and vout.strip() == f"tares {doc.get('engine')}", (vout, doc.get("engine")))
fixture("capabilities.json", stable(out, TOP).replace(json.dumps(doc.get("engine")), '"<ENGINE>"'))

code, out, err = cap(saved={"cell_url": UP + "/", "cell": "factory", "key": THE_KEY, "machine": "m"})
doc = one_document("capabilities, the saved login", code, out, err, "capabilities")
ck("capabilities: the saved login's address is used, and its key is in no output",
   doc.get("cell", {}).get("url") == UP and doc.get("cell", {}).get("version") == "9.9.9" and THE_KEY not in out + err, out)
code, out, err = cap(UP, saved={"cell_url": ODD_URL})
ck("capabilities: TARESD_URL beats the saved login", json.loads(out).get("cell", {}).get("url") == UP, out)

code, out, err = cap()
doc = one_document("capabilities, not signed in", code, out, err, "capabilities")
ck("capabilities: not signed in is nulls and no capabilities, not a failure",
   doc.get("cell") == {"url": None, "version": None, "capabilities": []} and bool(doc.get("commands")), doc)

for label, url in (("a cell that is not there", DOWN), ("a /health that answers an error", ODD_URL + "/err"),
                   ("a /health that is not JSON", ODD_URL)):
    code, out, err = cap(url)
    doc = one_document(f"capabilities, {label}", code, out, err, "capabilities")
    ck(f"capabilities, {label}: the address, no version, no capabilities, exit 0",
       doc.get("cell") == {"url": url, "version": None, "capabilities": []}, doc.get("cell"))

code, out, err = cap(ODD_URL + "/odd")
doc = one_document("capabilities, a /health with the wrong types", code, out, err, "capabilities")
ck("capabilities: a version that is not a string is none, and only the string capabilities are kept",
   doc.get("cell") == {"url": ODD_URL + "/odd", "version": None, "capabilities": ["recall", "launch"]}, doc.get("cell"))

# a bug inside the command: with --json still the one error document, exit 1; without it the traceback stands
from tares.crew import capabilities as _cap  # noqa: E402


def _boom():
    raise RuntimeError("boom")


_real_collect = _cap.collect
_cap.collect = _boom
try:
    _buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(_buf):
            _code = _cap.cmd_capabilities(json_out=True)
    except Exception as _e:  # the command let the bug out instead of printing the error document
        _code = f"raised {type(_e).__name__}"
    _doc = json.loads(_buf.getvalue()) if _buf.getvalue().strip() else {}
    ck("capabilities --json, a crash: the error document, exit 1", _code == 1 and _doc.get("error", {}).get("code") == "error"
       and "boom" in _doc.get("error", {}).get("message", "") and problems("error", _doc) == [], (_code, _buf.getvalue()))
    try:
        _cap.cmd_capabilities(json_out=False)
        _raised = False
    except RuntimeError:
        _raised = True
    ck("capabilities without --json, a crash: it is not hidden", _raised)
finally:
    _cap.collect = _real_collect

code, out, err = cap(argv=("capabilities",))
ck("capabilities without --json prints text for a person", code == 0 and out.startswith("tares ") and "not signed in" in out and not out.lstrip().startswith("{"), (code, out, err))


if NO_FAKE_CLAUDE:
    print("skip: the commands below run a fake Claude Code, a bash script, and bash is not here")
else:
    # ---------- roster ----------

    print("== roster --json")
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["roster", "--json"], {"TARESD_URL": DOWN})
    doc = one_document("roster", code, out, err, "roster")
    rows = {r["station"]: r for r in doc.get("stations", [])}
    ck("roster: the crew and its orchestrator", doc.get("crew") == "crew" and doc.get("orchestrator") == "crew-orchestrator")
    ck("roster: the active stations, not the stopped one", sorted(rows) == ["crew-orchestrator", "crew-reviewer", "shop-build-m1", "shop-build-m2"], sorted(rows))
    ck("roster: a working orchestrator", rows.get("crew-orchestrator") == {
        "station": "crew-orchestrator", "role": "orchestrator", "project": "", "turn": "working", "claude_code": "2.1.310"}, rows)
    ck("roster: a station without a session is gone", rows.get("shop-build-m2", {}).get("turn") == "gone", rows)
    ck("roster: an older Claude Code is flagged", rows.get("shop-build-m1", {}).get("claude_code") == "2.1.100 (older than 2.1.310)", rows)
    fixture("roster.json", stable(out, tmp))
    c2, o2, e2 = tares(env, ["roster"], {"TARESD_URL": DOWN})
    ck("roster without --json is still the text", c2 == 0 and o2.startswith("crew: crew (orchestrator: crew-orchestrator)\n"), o2[:80])
    env, tmp = world({}, [])
    doc = one_document("roster, no stations", *tares(env, ["roster", "--json"]), "roster")
    ck("roster, no stations: an empty list", doc.get("stations") == [], doc)
    env, tmp = world({"odd-station": {"status": "active", "id": "ffff0009"}}, [])
    doc = one_document("roster, a station with no role", *tares(env, ["roster", "--json"]), "roster")
    ck("roster, a station with no role: role is null", [r.get("role", "x") for r in doc.get("stations", [])] == [None], doc)
    env, tmp = world(None, [])
    doc = one_document("roster, no stations file", *tares(env, ["roster", "--json"]), "roster")
    ck("roster, no stations file: an empty list", doc.get("stations") == [], doc)
    env, tmp = world(crew_of(), sessions())
    c3, o3, e3 = tares(env, ["roster", "--json"], {"FACTORY_CREW_NAME": "ops"})
    ck("roster, a named crew: the warning for a person stays on stderr", "Orchestrator session title is crew-orchestrator" in e3, e3)
    doc = one_document("roster, a named crew", c3, o3, e3.split("\n", 1)[1] if e3 else e3, "roster")
    ck("roster, a named crew: ops", doc.get("crew") == "ops" and doc.get("orchestrator") == "ops-orchestrator", doc)

    # ---------- status ----------

    print("== status --json")
    WORLD["desk"] = [{"id": "d1", "label": "D1", "question": "ship it?", "options": ["yes", "no"], "recommendation": "yes",
                      "why": "tests pass", "blocking": True, "project_name": "shop"}]
    WORLD["projects"] = [{"id": "p1", "name": "shop", "tickets_total": 4, "tickets_done": 1,
                          "milestone": {"name": "M1", "done": 1, "total": 3}},
                         {"id": "p2", "name": "docs", "tickets_total": 2, "tickets_done": 2},
                         {"id": "p3", "name": "new", "tickets_total": 0, "tickets_done": 0}]
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["status", "--json"])
    doc = one_document("status", code, out, err, "status")
    st = {r["station"]: r for r in doc.get("stations", [])}
    ck("status: the running stations", doc.get("running") == 4 and len(st) == 4, doc.get("running"))
    ck("status: a working orchestrator", st.get("crew-orchestrator", {}).get("state") == "working", st)
    ck("status: a gone builder", st.get("shop-build-m2", {}).get("state") == "gone", st)
    ck("status: model and effort apart", (st.get("shop-build-m1", {}).get("model"), st.get("shop-build-m1", {}).get("effort")) == ("opus", "high"), st)
    ck("status: claude code behind", doc.get("claude_code") == {"target": "2.1.310", "older": 1, "retrying": 0}, doc.get("claude_code"))
    ck("status: not halted, not frozen", doc.get("halted") is None and doc.get("frozen") is None, doc)
    ck("status: watch not running", doc.get("watch") == {"running": False, "pid": None}, doc.get("watch"))
    ck("status: one question waiting, in full", doc.get("desk", {}).get("waiting") == 1
       and doc["desk"]["next"]["question"] == "ship it?", doc.get("desk"))
    ck("status: projects with and without a milestone",
       [(p["name"], p["milestone"] is not None) for p in doc.get("projects", [])] == [("shop", True), ("docs", False), ("new", False)],
       doc.get("projects"))
    ck("status: the crew page", doc.get("crew_page") == f"{UP}/crew", doc.get("crew_page"))
    fixture("status.json", stable(out, tmp))
    c2, o2, e2 = tares(env, ["crew", "status", "--json"])
    ck("crew status --json is status --json", c2 == 0 and o2 == out, o2[:100])
    c2, o2, e2 = tares(env, ["status"])
    ck("status without --json is still the text", c2 == 0 and o2.startswith("STATION") and not o2.lstrip().startswith("{"), o2[:80])

    two = sessions() + [fake_claude.agent_row("working", "ffff0006", "shop-build-m1", "/y", version="2.1.310")]
    env, tmp = world(crew_of(), two)
    doc = one_document("status, two sessions", *tares(env, ["status", "--json"]), "status")
    ck("status, two sessions: named", [t["name"] for t in doc.get("two_sessions", [])] == ["shop-build-m1"], doc.get("two_sessions"))
    env, tmp = world(crew_of(), sessions())
    (Path(env["FACTORY_CREW_HOME"]) / "HALT").write_text('{"at":"2026-11-09T10:00:00Z","reason":"maintenance"}\n', encoding="utf-8")
    doc = one_document("status, halted", *tares(env, ["status", "--json"]), "status")
    ck("status, halted: the reason", doc.get("halted") == "maintenance", doc.get("halted"))
    env, tmp = world({}, [])
    doc = one_document("status, no stations running", *tares(env, ["status", "--json"]), "status")
    ck("status, no stations running: an empty list", doc.get("stations") == [] and doc.get("running") == 0, doc)
    env, tmp = world(None, [])
    code, out, err = tares(env, ["status", "--json"])
    doc = one_document("status, no stations file", code, out, err.replace("tares factory: no stations yet; run tares factory crew up\n", ""), "status")
    ck("status, no stations file: the note stays on stderr", "no stations yet" in err, err)

    # a detail longer than the 70 columns of the text: the document carries all of it
    env, tmp = world(crew_of(), sessions())
    jd = tmp / "home" / ".claude" / "jobs" / BID
    jd.mkdir(parents=True)
    (jd / "state.json").write_text(json.dumps({"tempo": "fast", "detail": "d" * 100}), encoding="utf-8")
    doc = one_document("status, a long detail", *tares(env, ["status", "--json"]), "status")
    long_row = {r["station"]: r for r in doc.get("stations", [])}.get("shop-build-m1", {})
    ck("status, a long detail: whole in the document", long_row.get("detail") == "d" * 100 and long_row.get("tempo") == "fast", long_row)
    c2, o2, e2 = tares(env, ["status"])
    ck("status, a long detail: cut at 70 in the text", "d" * 70 in o2 and "d" * 71 not in o2, o2)
    # the background watch: a live process whose command line says `crew watch`
    watcher = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "crew", "watch"])
    try:
        (Path(env["FACTORY_CREW_HOME"]) / "watch.pid").write_text(f"{watcher.pid}\n", encoding="utf-8")
        time.sleep(0.3)
        doc = one_document("status, a running watch", *tares(env, ["status", "--json"]), "status")
        ck("status, a running watch: its pid as a number", doc.get("watch") == {"running": True, "pid": watcher.pid}, doc.get("watch"))
    finally:
        watcher.kill()
        watcher.wait(10)

    # ---------- desk ----------

    print("== desk --json")
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["desk", "--json"])
    doc = one_document("desk", code, out, err, "desk")
    ck("desk: the item as Tares gives it", [i["label"] for i in doc.get("items", [])] == ["D1"], doc)
    fixture("desk.json", stable(out, tmp))
    WORLD["desk"] = [{"id": "d1", "label": "D1", "question": "ship it?", "options": ["yes", "no"], "blocking": True},
                     {"id": "d2", "label": "D2", "question": "which port?", "options": [], "blocking": False}]
    doc = one_document("desk, two items", *tares(env, ["desk", "--json"]), "desk")
    ck("desk, two items: in order", [i["label"] for i in doc.get("items", [])] == ["D1", "D2"], doc)
    WORLD["desk"] = []
    doc = one_document("desk, nothing waiting", *tares(env, ["desk", "--json"]), "desk")
    ck("desk, nothing waiting: an empty list", doc.get("items") == [], doc)
    WORLD["projects"] = []

    # ---------- settings ----------

    print("== settings")
    WORLD["projects"] = [{"id": "shop", "name": "shop"}]   # the cell knows the project a builder works on (TR-870)
    env, tmp = world(crew_of(), sessions())
    for who, role in (("crew-orchestrator", "orchestrator"), ("shop-build-m1", "builder"), ("crew-reviewer", "reviewer")):
        p = subprocess.run([sys.executable, "-m", "tares.crew", "settings", who], cwd=str(ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120,
                           env=dict(env, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8"))
        try:
            doc = json.loads(p.stdout)
        except ValueError as e:
            ck(f"settings {who}: stdout is JSON", False, f"{e}: {p.stdout[:200]!r} {p.stderr[-200:]}")
            continue
        bad = problems("settings", doc)
        ck(f"settings {who}: validates against settings.json", p.returncode == 0 and not bad, (p.returncode, bad, p.stderr[-200:]))
        ck(f"settings {who}: the station and role are its own",
           doc.get("env", {}).get("FACTORY_STATION") == who and doc.get("env", {}).get("FACTORY_ROLE") == role, doc.get("env"))
        ck(f"settings {who}: no schema_version key (Claude Code reads this file)", "schema_version" not in doc)
        if role == "builder":
            ck("settings builder: its project is set", doc["env"].get("TARES_PROJECT_NAME") == "shop", doc["env"])
            # FACTORY_TARES is the path of the `tares` on this machine's PATH (TR-1069): not part of the sample
            bin_ = doc["env"].pop("FACTORY_TARES", None)
            ck("settings builder: FACTORY_TARES, when set, is an absolute path", bin_ is None or os.path.isabs(bin_), bin_)
            # FACTORY_MACHINE is this machine's name, as the recorder stamps it (TR-1856): not part of the sample
            from tares.crew import codex_record
            machine = doc["env"].pop("FACTORY_MACHINE", None)
            ck("settings builder: FACTORY_MACHINE is the machine the recorder names", machine == codex_record.machine(env), machine)
            fixture("settings.json", stable(pretty(doc), tmp))
    ck("settings: a settings file without its env fails the schema", problems("settings", {"permissions": {"allow": []}}) != [])
    ck("settings: a token in TARES_AUTH_TOKEN fails the schema", problems("settings", dict(doc, env=dict(doc["env"], TARES_AUTH_TOKEN="secret"))) != [])
    WORLD["projects"] = []

    # ---------- projects ----------

    print("== projects --json")
    WORLD["projects"] = [{"id": "p1", "name": "shop", "tickets_total": 4, "tickets_done": 1,
                          "milestone": {"name": "M1", "done": 1, "total": 3}, "repos": [{"name": "acme/shop", "path": "/w/shop"}]},
                         {"id": "p2", "name": "docs", "tickets_total": 2, "tickets_done": 2, "milestone": None,
                          "repos": [{"path": "/w/docs"}]}]
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["projects", "--json"])
    doc = one_document("projects", code, out, err, "projects")
    rows = {r["name"]: r for r in doc.get("projects", [])}
    ck("projects: every project, with its active builders", sorted(rows) == ["docs", "shop"]
       and (rows["shop"]["builders"], rows["docs"]["builders"]) == (2, 0), rows)
    ck("projects: Tares's own fields are kept", rows["shop"]["milestone"]["name"] == "M1" and rows["shop"]["repos"][0]["path"] == "/w/shop", rows)
    fixture("projects.json", stable(out, tmp))
    WORLD["projects"] = []
    doc = one_document("projects, none handed to the crew", *tares(env, ["projects", "--json"]), "projects")
    ck("projects, none: an empty list", doc.get("projects") == [], doc)
    env, tmp = world(crew_of(), sessions(), url=DOWN)
    doc = one_document("projects, no Tares", *tares(env, ["projects", "--json"]), "error", want_code=1)

    # ---------- doctor ----------

    print("== doctor --json")
    env, tmp = world(crew_of(), sessions(), url=DOWN)
    code, out, err = tares(env, ["doctor", "--json"], {"PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring"})
    ck("doctor: one line on stdout, LF ended", len(out.splitlines()) == 1 and out.endswith("\n") and "\r" not in out, repr(out[:200]))
    try:
        doc = json.loads(out)
    except ValueError as e:
        doc = {}
        ck("doctor: stdout is JSON", False, f"{e}: {out[:200]!r} {err[-200:]}")
    bad = problems("doctor", doc)
    ck("doctor: validates against doctor.json", not bad, bad)
    ck("doctor: schema_version 1 first", doc.get("schema_version") == 1 and next(iter(doc), "") == "schema_version")
    ck("doctor: no Tares answers, so a FIX and exit 1, the document still on stdout",
       code == 1 and doc.get("ok") is False and any(c.get("id") == "tares" and c.get("level") == "fix" for c in doc.get("checks", [])),
       (code, [c for c in doc.get("checks", []) if c.get("level") == "fix"]))
    ck("doctor: ok is false exactly when a check is FIX", doc.get("ok") == (not any(c.get("level") == "fix" for c in doc.get("checks", []))))
    doc = one_document("doctor, an unknown argument", *tares(env, ["doctor", "--json", "--nope"]), "error", want_code=2)
    ck("doctor, an unknown argument: usage", doc.get("error", {}).get("code") == "usage", doc)
    code, out, err = tares(env, ["doctor", "--nope"])
    ck("doctor without --json: a usage line on stderr, exit 2", code == 2 and out == "" and "usage: tares factory doctor" in err, (code, out, err))

    # ---------- watch --restart ----------

    print("== watch --restart")
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["crew", "watch", "--restart", "--if-running", "--json"])
    doc = one_document("watch --restart --if-running, none running", code, out, err, "watch")
    ck("watch --restart --if-running: none_running, no pid", doc.get("watch") == {"action": "none_running"}, doc)
    fixture("watch.json", stable(out, tmp))
    for sample in ({"action": "restarted", "pid": 4242}, {"action": "started", "pid": 7},
                   {"action": "other_install", "executable": "C:/x/tares.exe"}):
        ck(f"watch: a {sample['action']} document follows the schema", not problems("watch", {"schema_version": 1, "watch": sample}), sample)
    ck("watch: a pid below 1 fails the schema", problems("watch", {"schema_version": 1, "watch": {"action": "started", "pid": 0}}) != [])
    ck("watch: an unknown action fails the schema", problems("watch", {"schema_version": 1, "watch": {"action": "gone"}}) != [])
    doc = one_document("watch --json without --restart", *tares(env, ["crew", "watch", "--json", "--if-running"]), "error", want_code=2)
    ck("watch --json without --restart: usage", doc.get("error", {}).get("code") == "usage", doc)
    code, out, err = tares(env, ["crew", "watch", "--restart", "--only-under"])
    ck("watch --restart --only-under without a folder: a usage line on stderr, exit 2", code == 2 and out == "" and "usage: tares factory crew watch --restart" in err, (code, out, err))

    # ---------- the error shape ----------

    print("== the error shape")
    env, tmp = world(crew_of(), sessions(), url=DOWN)
    code, out, err = tares(env, ["status", "--json"])
    doc = one_document("status, no Tares", code, out, err, "error", want_code=1)
    ck("status, no Tares: the message", "no Tares answers at http://127.0.0.1:9" in doc.get("error", {}).get("message", ""), doc)
    fixture("error.json", stable(out, tmp))
    c2, o2, e2 = tares(env, ["status"])
    ck("...and without --json it is the text line on stderr, exit 1",
       c2 == 1 and o2 == "" and e2.startswith("tares factory: no Tares answers at"), (c2, o2, e2))
    for argv, why in ((["desk", "--json"], "desk"), (["crew", "desk", "--json"], "crew desk")):
        code, out, err = tares(env, argv)
        doc = one_document(f"{why}, no Tares", code, out, err, "error", want_code=1)
    env, tmp = world(crew_of(), sessions())
    code, out, err = tares(env, ["roster", "--json"], {"FAKE_CLAUDE_AGENTS_FAIL": "1"})
    doc = one_document("roster, sessions unreadable", code, out, err, "error", want_code=1)
    ck("roster, sessions unreadable: its code", doc.get("error", {}).get("code") == "sessions_unreadable", doc)
    code, out, err = tares(env, ["roster", "--json"], {"CLAUDE_BIN": str(TOP / "no such claude")})
    doc = one_document("roster, no claude", code, out, err, "error", want_code=1)
    ck("roster, no claude: some failure code", re.match(r"^[a-z][a-z0-9_]*$", doc.get("error", {}).get("code", "")) is not None, doc)
    code, out, err = tares(env, ["tidy", "--json", str(TOP)])
    doc = one_document("tidy, a refusal", code, out, err, "error", want_code=1)
    ck("tidy, a refusal: outside the crew", "outside the crew" in doc.get("error", {}).get("message", ""), doc)
    c2, o2, e2 = tares(env, ["tidy", str(TOP)])
    ck("...and without --json it is the text line on stderr", c2 == 1 and o2 == "" and "outside the crew" in e2, (c2, o2, e2))
    code, out, err = tares(env, ["events", "--json", "--since", "not-a-cursor"])
    doc = one_document("events, a bad cursor", code, out, err, "error", want_code=2)
    ck("events, a bad cursor: its code", doc.get("error", {}).get("code") == "bad_cursor", doc)
    code, out, err = tares(env, ["events"])
    ck("events without --json: a usage line on stderr, exit 2", code == 2 and out == "" and "usage: tares factory events" in err, (code, out, err))
    code, out, err = tares(env, ["events", "--json", "--nope"])
    doc = one_document("events, an unknown argument", code, out, err, "error", want_code=2)
    ck("events, an unknown argument: usage", doc.get("error", {}).get("code") == "usage", doc)
try:
    contract.fail("custom_code", "it broke", 7)
    ck("fail() leaves the process", False)
except SystemExit as e:
    ck("fail() raises SystemExit with the code it was given", e.code == 7, e.code)

# ---------- events ----------

print("== events, in process")
EV = TOP / "events.jsonl"


def ev(n, station="shop-build-m1"):
    return {"at": f"2026-11-09T10:00:0{n}Z", "station": station, "event": f"step{n}", "detail": f"detail {n}"}


def append(path, *objs, raw=None):
    with open(path, "ab") as f:
        for o in objs:
            f.write((json.dumps(o, separators=(",", ":")) + "\n").encode("utf-8"))
        if raw is not None:
            f.write(raw)


GUARD_DENY = {"at": "2026-11-09T10:00:09Z", "station": "shop-build-m1", "event": "guard-deny",
              "tool": "Bash", "reason": "git push is held"}  # what claude-plugin/hooks/guard.py writes


def names(items):
    return [e["event"] for _c, e in items]


append(EV, ev(1), ev(2), ev(3))
got = list(events.follow(EV, tail=False))
ck("three events written, three read", names(got) == ["step1", "step2", "step3"], got)
ck("every cursor is <file id>:<offset>", all(re.fullmatch(r"\d+:\d+", c) for c, _e in got), got)
ck("the last cursor is the end of the file", got[-1][0].split(":")[1] == str(EV.stat().st_size) and got[-1][0].split(":")[0] == str(EV.stat().st_ino), got[-1])
after_second = list(events.follow(EV, got[1][0], tail=False))
ck("--since after the 2nd gives only the 3rd", names(after_second) == ["step3"], after_second)
ck("--since the last cursor gives nothing", list(events.follow(EV, got[2][0], tail=False)) == [])
ck("a cursor is not interpreted: the same one twice gives the same", list(events.follow(EV, got[1][0], tail=False)) == after_second)
ck("a cursor of another file starts at 0", names(events.follow(EV, f"{EV.stat().st_ino + 12345}:{got[1][0].split(':')[1]}", tail=False)) == ["step1", "step2", "step3"])
ck("a cursor past the end starts at 0", names(events.follow(EV, f"{EV.stat().st_ino}:99999", tail=False)) == ["step1", "step2", "step3"])
for bad in ("abc", "1:", ":2", "1:2:3", "1:-2"):
    try:
        list(events.follow(EV, bad, tail=False))
        ck(f"a malformed cursor {bad!r} is refused", False)
    except events.BadCursorError:
        ck(f"a malformed cursor {bad!r} is refused", True)
ck("a missing file is no events", list(events.follow(TOP / "none.jsonl", tail=False)) == [])
garbage = TOP / "garbage.jsonl"
append(garbage, ev(1), raw=b"not json\n[1,2]\n\n\xff\xfe\n")
append(garbage, ev(2))
ck("lines that are not an event object are skipped", names(events.follow(garbage, tail=False)) == ["step1", "step2"])


class Script:
    """Drives follow() without waiting: at each poll the next step runs, then follow() looks at the file."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.done = False

    def sleep(self, _s):
        if self.steps:
            self.steps.pop(0)()
        else:
            self.done = True

    def stop(self):
        return self.done


def run_script(path, steps, since=None, keep_open=None):
    s = Script(steps)
    return list(events.follow(path, since, poll=0, stop=s.stop, sleep=s.sleep, keep_open=keep_open))


# truncation: the file is emptied and written again; the reader starts over, sends the new lines once
fol = TOP / "follow.jsonl"
append(fol, ev(1), ev(2), ev(3))


def truncate_and_write():
    with open(fol, "wb") as f:  # same file id, size 0
        f.write(b"")
    append(fol, ev(4))


got = run_script(fol, [truncate_and_write, lambda: append(fol, ev(5))])
ck("truncated: what was there, then the new lines", names(got) == ["step1", "step2", "step3", "step4", "step5"], names(got))
ck("truncated: the file id did not change", len({c.split(":")[0] for c, _e in got}) == 1)

# rotation: the file is renamed and a new one starts at its place; the new file is read from 0
rot = TOP / "rotate.jsonl"
append(rot, ev(1), ev(2))


def rotate():
    os.replace(rot, TOP / "rotate.jsonl.1")
    append(rot, ev(3))


got = run_script(rot, [rotate, lambda: append(rot, ev(4))])
ck("rotated: the new file is followed from its start", names(got) == ["step1", "step2", "step3", "step4"], names(got))
ck("rotated: the file id changed", len({c.split(":")[0] for c, _e in got}) == 2, [c for c, _e in got])
ck("rotated: nothing from the old file is sent twice", len(names(got)) == len(set(names(got))))
# a reader that was behind the rotation (its cursor names the old file) gets the new one from 0
old_cursor = got[1][0]
got2 = list(events.follow(rot, old_cursor, tail=False))
ck("reconnecting with a cursor of the rotated-away file reads the new file from 0", names(got2) == ["step3", "step4"], names(got2))

# a missing file, then it appears; a file removed and made again
late = TOP / "late.jsonl"
got = run_script(late, [lambda: None, lambda: append(late, ev(1)), lambda: None])
ck("a file that appears later is read", names(got) == ["step1"], names(got))
gone = TOP / "gone.jsonl"
# the first file is longer than the new one: a file system may hand the new file the old file id, and only
# the size then tells the two apart (same id and same size is the case schemas/README.md says is not seen)
append(gone, dict(ev(1), detail="a longer detail so the first file is the larger one"))


def remove_and_recreate():
    os.remove(gone)
    append(gone, ev(2))


got = run_script(gone, [remove_and_recreate, lambda: append(gone, ev(3))])
ck("a file removed and made again is read from its start", names(got) == ["step1", "step2", "step3"], names(got))

# a line still being written is waited for, and sent once
half = TOP / "half.jsonl"
line = (json.dumps(ev(2), separators=(",", ":")) + "\n").encode("utf-8")
append(half, ev(1), raw=line[:20])
gen_steps = [lambda: append(half, raw=b""), lambda: append(half, raw=line[20:])]
got = run_script(half, gen_steps)
ck("a half-written line is sent whole, after its end, once", names(got) == ["step1", "step2"], names(got))
ck("...and its cursor is the end of the line", got[-1][0].endswith(f":{half.stat().st_size}"), got[-1])

# a reconnect in the middle of a follow loses nothing and repeats nothing
mid = TOP / "mid.jsonl"
append(mid, ev(1), ev(2))
first = run_script(mid, [])
second = run_script(mid, [lambda: append(mid, ev(3))], since=first[-1][0])
ck("follow, reconnect with the last cursor: only what is new", names(first) == ["step1", "step2"] and names(second) == ["step3"], (names(first), names(second)))

# a line written just before the rename is not lost when the old file is held open; where it is not held
# (Windows), it is the documented miss
tail = TOP / "tail.jsonl"
append(tail, ev(1))


def tail_then_rotate():
    append(tail, ev(2))
    os.replace(tail, TOP / "tail.jsonl.1")
    append(tail, ev(3))


if os.name != "nt":  # Windows cannot rename a file that is held open, which is why it does not hold it
    got = run_script(tail, [tail_then_rotate], keep_open=True)
    ck("rotated, file held: the old file's last line is sent, then the new file", names(got) == ["step1", "step2", "step3"], names(got))
tail2 = TOP / "tail2.jsonl"
append(tail2, ev(1))


def tail_then_rotate2():
    append(tail2, ev(2))
    os.replace(tail2, TOP / "tail2.jsonl.1")
    append(tail2, ev(3))


got = run_script(tail2, [tail_then_rotate2], keep_open=False)
ck("rotated, file not held: the new file is read from its start", names(got)[-1] == "step3" and names(got)[0] == "step1", names(got))

# cursors
for bad in ("\u00b2:1", "1:2:3", "-1:2", " 1:2", "1:", ":1", "a:b", "", "1:" + "9" * 21):
    try:
        events.parse_cursor(bad)
        ck(f"parse_cursor({bad!r}) is refused", False)
    except events.BadCursorError:
        ck(f"parse_cursor({bad!r}) is refused", True)
    except Exception as e:  # noqa: BLE001
        ck(f"parse_cursor({bad!r}) is refused as BadCursorError", False, repr(e))
ck("parse_cursor reads a cursor", events.parse_cursor("12:345") == (12, 345))

# a reader that goes away: EPIPE and EINVAL (what a closed pipe says on Windows) end the command quietly
import errno  # noqa: E402

real_emit = events.contract.emit


def emit_raising(exc):
    def _emit(_obj, _schema=""):
        raise exc
    return _emit


for label, exc, gone in (("BrokenPipeError", BrokenPipeError(), True), ("EPIPE", OSError(errno.EPIPE, "pipe"), True),
                         ("EINVAL", OSError(errno.EINVAL, "invalid"), True), ("ENOSPC", OSError(errno.ENOSPC, "full"), False)):
    events.contract.emit = emit_raising(exc)
    try:
        events._send("1:1", {"at": "x", "station": "s", "event": "e"})
        ck(f"_send, {label}: raised nothing", False)
    except events._ReaderGone:
        ck(f"_send, {label}: the reader is gone", gone)
    except OSError:
        ck(f"_send, {label}: another error is not swallowed", not gone)
    finally:
        events.contract.emit = real_emit
inproc = TOP / "inproc-crew"
inproc.mkdir()
append(inproc / "events.jsonl", ev(1))
old_env, old_quiet = os.environ.get("FACTORY_CREW_HOME"), events._quiet_stdout
os.environ["FACTORY_CREW_HOME"] = str(inproc)
events._quiet_stdout = lambda: None  # it would point this process's stdout at /dev/null
events.contract.emit = emit_raising(OSError(errno.EINVAL, "invalid"))
try:
    rc = events.cmd_events(["events", "--json"], dict(os.environ))
    ck("events: a reader gone (EINVAL) is exit 0", rc == 0, rc)
finally:
    events.contract.emit = real_emit
    events._quiet_stdout = old_quiet
    if old_env is None:
        os.environ.pop("FACTORY_CREW_HOME", None)
    else:
        os.environ["FACTORY_CREW_HOME"] = old_env

# the dispatcher: a bug with --json is the error shape, without --json it is left alone
def boom(_argv, _env):
    raise ValueError("it broke")


buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = dispatch._call(boom, ["status", "--json"], {})
bug = json.loads(buf.getvalue()) if buf.getvalue() else {}
ck("a bug with --json: exit 1 and the error shape", rc == 1 and not problems("error", bug) and "ValueError" in bug.get("error", {}).get("message", ""), (rc, buf.getvalue()))
try:
    dispatch._call(boom, ["status"], {})
    ck("a bug without --json is not caught", False)
except ValueError:
    ck("a bug without --json is not caught", True)

# ---------- the real command, over a pipe ----------

print("== events --follow --json, the real command")
env, tmp = world(crew_of(), sessions())
chk = subprocess.run([sys.executable, "-c",
                      "from tares.crew.paths import CrewPaths; print(CrewPaths.from_env().events)"],
                     env=dict(env, PYTHONPATH=str(ROOT)), capture_output=True, text=True, cwd=str(ROOT))
crew_events = Path(chk.stdout.strip())
ck("the events file is in the crew home", crew_events.parent.is_dir(), chk.stdout + chk.stderr)
append(crew_events, ev(1), ev(2))


def spawn(extra):
    e = dict(env, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    e.pop("PYTHONSTARTUP", None)
    return subprocess.Popen([sys.executable, "-m", "tares.crew", "events", "--follow", "--json"] + extra, env=e,
                            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def read_lines(proc, n, timeout=20):
    """n lines from the process, or what arrived by the timeout."""
    lines = []

    def reader():
        while len(lines) < n:
            raw = proc.stdout.readline()
            if not raw:
                return
            lines.append(raw.decode("utf-8"))

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(timeout)
    return lines


def stop(proc):
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(10)
    for s in (proc.stdout, proc.stderr):
        s.close()


p1 = spawn([])
try:
    first = read_lines(p1, 2)
    docs = [json.loads(x) for x in first]
    ck("the stream: two lines for the two events", [d["event"]["event"] for d in docs] == ["step1", "step2"], first)
    ck("the stream: every line validates against events.json", all(not problems("events", d) for d in docs), [problems("events", d) for d in docs])
    append(crew_events, ev(3), GUARD_DENY)
    third = read_lines(p1, 2)
    ck("the stream: an event written later arrives", third and json.loads(third[0])["event"]["event"] == "step3", third)
    ck("the stream: a guard-deny line (tool and reason, no detail) arrives and validates",
       len(third) == 2 and json.loads(third[1])["event"]["event"] == "guard-deny" and not problems("events", json.loads(third[1])), third)
    fixture("events.jsonl", stable("".join(
        json.dumps(dict(json.loads(x), cursor=re.sub(r"^\d+", "1", json.loads(x)["cursor"])), separators=(",", ":"),
                   ensure_ascii=False) + "\n" for x in first + third), tmp))
    last_cursor = json.loads(third[-1])["cursor"] if third else ""
finally:
    stop(p1)
append(crew_events, ev(4), ev(5))
p2 = spawn(["--since", last_cursor])
try:
    again = read_lines(p2, 2)
    ck("a reconnect with --since replays nothing older", [json.loads(x)["event"]["event"] for x in again] == ["step4", "step5"], again)
    # rotate the file under the running command
    os.replace(crew_events, crew_events.with_name("events.jsonl.1"))
    append(crew_events, ev(6))
    rotated = read_lines(p2, 1)
    ck("the running command follows a rotated file", rotated and json.loads(rotated[0])["event"]["event"] == "step6", rotated)
    with open(crew_events, "wb"):
        pass  # truncate
    time.sleep(1.0)  # a poll sees the empty file; a truncation and a write inside one poll are not seen
    append(crew_events, ev(7))
    truncated = read_lines(p2, 1)
    ck("...and a truncated one", truncated and json.loads(truncated[0])["event"]["event"] == "step7", truncated)
finally:
    stop(p2)
p3 = spawn([])
try:
    p3.stdout.close()  # the reader goes away: the command must leave quietly, not with a traceback
    code = p3.wait(20)
    err = p3.stderr.read().decode("utf-8", errors="replace")
    ck("a reader that goes away is not a crash", "Traceback" not in err, err[-300:])
except subprocess.TimeoutExpired:
    # nothing was written after the close, so the command has no reason to notice yet: that is fine, stop it
    ck("a command that has nothing to write waits for its reader", True)
finally:
    try:
        p3.kill()
    except OSError:
        pass
    p3.wait(10)

# ---------- setup ----------
# `setup` needs no Claude Code, so it runs here on every platform, the fake Claude's bash script or not.

print("== setup --json")
SETUP_SEEN = WORLD["setup_seen"]
env, tmp = world({}, [])
code, out, err = tares(env, ["setup", "--json"])
doc = one_document("setup", code, out, err, "setup")
ck("setup: the cell's document as it came, under `setup`, and nothing else", set(doc) == {"schema_version", "setup"}
   and doc.get("setup") == WORLD["setup"], list(doc))
ck("setup: it asked GET /api/factory/setup", SETUP_SEEN[-1:] == ["/api/factory/setup"], SETUP_SEEN)
steps = doc.get("setup", {}).get("steps", [])
every = [i for st in steps for i in st["connected"] + st["available"]]
fields = [f for i in every if i.get("form") for f in i["form"]["fields"]]
ck("setup: a step with a connected integration that has a form", any(i.get("form") for st in steps for i in st["connected"]))
ck("setup: an integration with an app block", any(i.get("app") for i in every))
ck("setup: every kind of field is in the sample", {f["kind"] for f in fields} == {"text", "secret", "bool", "select", "mapping"}, {f["kind"] for f in fields})
ck("setup: a saved secret has `saved` and no `value`", any(f["kind"] == "secret" and f["saved"] and "value" not in f for f in fields))
fixture("setup.json", pretty(doc))
progress_doc = one_document("setup --progress", *tares(env, ["setup", "--progress", "--json"]), "setup")
ck("setup --progress: the cell's progress under `progress`, and nothing else", set(progress_doc) == {"schema_version", "progress"}
   and progress_doc.get("progress") == WORLD["setup_progress"], progress_doc)
ck("setup --progress: it asked GET /api/factory/setup/progress", SETUP_SEEN[-1:] == ["/api/factory/setup/progress"], SETUP_SEEN)
fixture("setup_progress.json", pretty(progress_doc))
repos_doc = one_document("setup --repos", *tares(env, ["setup", "--repos", "--credential", "acme&app#1", "--via", "app", "--json"]), "setup")
ck("setup --repos: the `repos` list only", set(repos_doc) == {"schema_version", "repos"}
   and repos_doc.get("repos") == ["northwind/orders-api", "northwind/web-shop"], repos_doc)
ck("setup --repos: the credential and via go in the query, encoded", SETUP_SEEN[-1:] == ["/api/factory/setup/github/repos?credential=acme%26app%231&via=app"], SETUP_SEEN)
fixture("setup_repos.json", pretty(repos_doc))
one_document("setup --repos, = form", *tares(env, ["setup", "--repos", "--credential=main", "--json"]), "setup")
ck("setup --repos --credential=<name>: the same query without via", SETUP_SEEN[-1:] == ["/api/factory/setup/github/repos?credential=main"], SETUP_SEEN)
one_document("setup --repos, no credential", *tares(env, ["setup", "--repos", "--json"]), "setup")
ck("setup --repos, no credential: no query", SETUP_SEEN[-1:] == ["/api/factory/setup/github/repos"], SETUP_SEEN)

saved = WORLD["setup"]
WORLD["setup"] = dict(saved, brand_new_key={"a": 1}, steps=[dict(saved["steps"][0], new_step_key=True)] + saved["steps"][1:])
doc = one_document("setup, keys the schema does not know", *tares(env, ["setup", "--json"]), "setup")
ck("setup, keys the schema does not know: passed on, and valid", doc.get("setup", {}).get("brand_new_key") == {"a": 1}
   and doc["setup"]["steps"][0].get("new_step_key") is True, doc)
WORLD["setup"] = saved
WORLD["setup_repos"] = {"repos": [], "error": "", "note": "GitHub is still listing your repositories. Type the repository as owner/name."}
doc = one_document("setup --repos, still listing", *tares(env, ["setup", "--repos", "--json"]), "setup")
ck("setup --repos, still listing: an empty list, not an error", doc.get("repos") == [], doc)
WORLD["setup_repos"] = {"repos": [], "error": "Bad credentials.", "note": "GitHub did not list the repositories: Bad credentials. Type the repository as owner/name."}
doc = one_document("setup --repos, GitHub refused", *tares(env, ["setup", "--repos", "--json"]), "error", want_code=1)
ck("setup --repos, GitHub refused: tares_error, and GitHub's reason", doc.get("error", {}).get("code") == "tares_error"
   and "Bad credentials" in doc["error"]["message"], doc)
WORLD["setup_repos"] = {"repos": ["northwind/orders-api", "northwind/web-shop"], "error": "", "note": ""}

for status, want in ((404, "cell_too_old"), (403, "forbidden"), (401, "key_refused"), (500, "tares_error")):
    WORLD["setup_http"] = status
    for argv in (["setup", "--json"], ["setup", "--progress", "--json"], ["setup", "--repos", "--json"]):
        doc = one_document(f"{' '.join(argv[:-1])}, the cell answers {status}", *tares(env, argv), "error", want_code=1)
        ck(f"{' '.join(argv[:-1])}, {status}: code {want}", doc.get("error", {}).get("code") == want, doc)
WORLD["setup_http"] = 403
doc = one_document("setup, 403 keeps the cell's reason", *tares(env, ["setup", "--json"]), "error", want_code=1)
ck("setup, 403: the cell's detail is in the message", "stub says no" in doc.get("error", {}).get("message", ""), doc)
WORLD["setup_http"] = 200

code, out, err = tares(env, ["setup", "--json"], {"TARESD_URL": DOWN, "TARES_FACTORY_SOURCE": "local default", "TARES_HOME": str(tmp / "no-login")})
doc = one_document("setup, nothing configured", code, out, err, "error", want_code=1)
ck("setup, nothing configured: not_signed_in", doc.get("error", {}).get("code") == "not_signed_in", doc)
doc = one_document("setup, a Tares that is named but down", *tares(env, ["setup", "--json"], {"TARESD_URL": DOWN, "TARES_HOME": str(tmp / "no-login")}), "error", want_code=1)
ck("setup, a named Tares that is down: error, not not_signed_in", doc.get("error", {}).get("code") == "error", doc)

before = len(SETUP_SEEN)
code, out, err = tares(env, ["setup"])
ck("setup without --json: a usage line on stderr, exit 2", code == 2 and out == "" and "usage: tares factory setup" in err, (code, out, err))
for argv, why in ((["setup", "--progress", "--repos", "--json"], "--progress with --repos"),
                  (["setup", "--credential", "x", "--json"], "--credential without --repos"),
                  (["setup", "--progress", "--via", "app", "--json"], "--via with --progress"),
                  (["setup", "--repos", "--credential", "--json"], "--credential with no name"),
                  (["setup", "--repos", "--via=", "--json"], "--via= with no value"),
                  (["setup", "--nope", "--json"], "an unknown argument"), (["setup", "extra", "--json"], "a stray word")):
    doc = one_document(f"setup, {why}", *tares(env, argv), "error", want_code=2)
    ck(f"setup, {why}: usage", doc.get("error", {}).get("code") == "usage", doc)
ck("setup: a usage error asks the cell nothing", len(SETUP_SEEN) == before, SETUP_SEEN[before:])

print("== setup apply -")
APPLY = json.dumps({"ops": [{"op": "save", "slot": "tickets", "name": "linear", "settings": {}},
                            {"op": "keep", "slot": "review", "name": "tares"},
                            {"op": "default", "slot": "ci", "name": "github"}]}) + "\n"
apply_doc = one_document("setup apply", *tares(env, ["setup", "apply", "-", "--json"], stdin=APPLY), "setup_apply", want_code=1)
ck("setup apply: a row for each operation, the last one not applied",
   [(r["op"], r["ok"], r["code"]) for r in apply_doc.get("results", [])]
   == [("save", True, None), ("keep", True, None), ("default", False, "tares_error")], apply_doc)
fixture("setup_apply.json", pretty(apply_doc))
_ROW = {"index": 0, "op": "save", "slot": "s", "name": "n", "ok": True, "status": 200, "code": None, "detail": None}
ck("setup_apply.json: a document that is not the shape fails",
   problems("setup_apply", {"schema_version": 1, "ok": True, "results": [_ROW]}) == []
   and problems("setup_apply", {"schema_version": 1, "results": []}) != []
   and problems("setup_apply", {"schema_version": 1, "ok": True, "results": [], "extra": 1}) != []
   and problems("setup_apply", {"schema_version": 1, "ok": True, "results": [dict(_ROW, settings={})]}) != []
   and problems("setup_apply", {"schema_version": 1, "ok": True, "results": [dict(_ROW, op="remove")]}) != []
   and problems("setup_apply", {"schema_version": 1, "ok": True, "results": [{k: v for k, v in _ROW.items() if k != "code"}]}) != []
   and problems("setup_apply", {"schema_version": 2, "ok": True, "results": []}) != [])

_SETUP_OK = {"schema_version": 1, "setup": {"title": "t", "progress": {"set": 0, "total": 1}, "steps": []}}
ck("setup.json: one of setup, progress or repos, and no more",
   problems("setup", _SETUP_OK) == []
   and problems("setup", {"schema_version": 1}) != []
   and problems("setup", {"schema_version": 1, "setup": _SETUP_OK["setup"], "repos": []}) != []
   and problems("setup", {"schema_version": 1, "progress": {"set": 0, "total": 1}, "repos": []}) != []
   and problems("setup", {"schema_version": 1, "progress": {"set": 0, "total": 1}}) == []
   and problems("setup", {"schema_version": 1, "repos": ["a/b"]}) == [])
ck("setup.json: a document that is not the shape fails",
   problems("setup", {"schema_version": 1, "repos": "a/b"}) != []
   and problems("setup", {"schema_version": 1, "repos": [{"full_name": "a/b"}]}) != []
   and problems("setup", {"schema_version": 1, "progress": {"set": 0}}) != []
   and problems("setup", {"schema_version": 1, "setup": {"title": "t", "progress": {"set": 0, "total": 1}}}) != []
   and problems("setup", {"schema_version": 1, "setup": dict(_SETUP_OK["setup"], steps=[{"slot": "tickets"}])}) != []
   and problems("setup", {"schema_version": 1, "repos": [], "extra": 1}) != []
   and problems("setup", {"schema_version": 2, "repos": []}) != [])
ck("setup.json: a key it does not know passes at every level",
   problems("setup", {"schema_version": 1, "setup": dict(
       _SETUP_OK["setup"], extra=1, progress={"set": 0, "total": 1, "extra": 1},
       steps=[{"slot": "s", "name": "n", "state": "set", "extra": 1, "connected": [
           {"id": "i", "title": "t", "extra": 1, "form": {"extra": 1, "fields": [{"name": "f", "kind": "text", "extra": 1}]}}],
           "available": [{"id": "i", "title": "t", "app": {"extra": 1}, "form": None}]}])}) == [])

# ---------- the samples ----------

print("== the samples")
for name in ("status.json", "roster.json", "desk.json", "settings.json", "doctor.json", "projects.json",
             "setup_questions.json", "setup_answers.json", "setup_apply.json", "result.json", "error.json", "watch.json",
             "capabilities.json"):
    path = FIXTURES / name
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        ck(f"sample {name} is JSON", False, e)
        continue
    bad = problems(path.stem, doc)
    ck(f"sample {name} validates against {path.stem}.json", not bad, bad)
for name in ("setup.json", "setup_progress.json", "setup_repos.json"):
    try:
        doc = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        ck(f"sample {name} is JSON", False, e)
        continue
    bad = problems("setup", doc)
    ck(f"sample {name} validates against setup.json", not bad, bad)
sample_lines = (FIXTURES / "events.jsonl").read_text(encoding="utf-8").splitlines() if (FIXTURES / "events.jsonl").is_file() else []
ck("sample events.jsonl validates line by line against events.json",
   len(sample_lines) == 4 and all(not problems("events", json.loads(x)) for x in sample_lines), sample_lines)

for name, schema in (("login-open", "login"), ("login-done", "login"), ("login-show", "login"), ("logout", "logout")):
    try:
        doc = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        ck(f"sample {name}.json is JSON", False, e)
        continue
    bad = problems(schema, doc)
    ck(f"sample {name}.json validates against {schema}.json", not bad, bad)
ck("login documents that are not the shape fail",
   problems("login", {"schema_version": 1, "login": {"step": "done", "cell": "c"}}) != []
   and problems("login", {"schema_version": 1, "login": {"signed_in": True}}) != []
   and problems("login", {"schema_version": 1, "login": {"signed_in": False}}) == []
   and problems("login", {"schema_version": 1, "login": {"signed_in": False, "key": "x"}}) != []
   and problems("logout", {"schema_version": 1, "logout": {"was_signed_in": True}}) != [])

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
