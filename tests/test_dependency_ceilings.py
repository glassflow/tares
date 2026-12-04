"""Every dependency Tares ships with has a ceiling, so a release published after a Tares version cannot
change what that version installs (2.1.5: opentelemetry-api 1.46.0 made a fresh install answer 500 on every
request). A dependency Tares uses itself also has a floor: the oldest version it runs on, which CI installs
in the `oldest` job, so a machine with no wheel of the newest release still finds an older one.

Covers the base dependencies and every extra in pyproject.toml; the dev group is not shipped and is left out.

Run: python tests/test_dependency_ceilings.py
"""
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


# held only for their ceiling: Tares does not import them, they sit under every request (pyproject.toml)
CEILING_ONLY = {"starlette", "anyio", "httpcore", "sse-starlette", "opentelemetry-api", "opentelemetry-sdk"}

project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
reqs = list(project["dependencies"])
for extra, items in project.get("optional-dependencies", {}).items():
    reqs += items

print("== every shipped dependency has a ceiling, and a floor unless it is held only for its ceiling ==")
for req in reqs:
    name = re.match(r"[A-Za-z0-9_.\-]+", req).group(0).lower()
    spec = req[len(name):].split(";")[0]
    spec = re.sub(r"^\[[^\]]*\]", "", spec)          # psycopg[binary]
    ck(f"{name} has a ceiling", re.search(r"<\s*[0-9]", spec) is not None, req)
    if name not in CEILING_ONLY:
        ck(f"{name} has a floor", re.search(r">=\s*[0-9]", spec) is not None, req)

print("== scripts/raise_ceilings.py: lift drops the ceilings, raise moves them up and never down ==")
sys.path.insert(0, str(ROOT / "scripts"))
import raise_ceilings as R  # noqa: E402

text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
lifted = R.lift(text)
ck("lift leaves no ceiling", not re.search(r'"[A-Za-z0-9_.\-]+(\[[^\]]*\])?[^"]*<\s*[0-9]', lifted.split("[project.entry-points")[0]))
ck("...and keeps the floors", '"fastapi>=0.123"' in lifted and '"psycopg[binary]>=3.3"' in lifted)
newer = {"fastapi": "9.0.1", "cryptography": "99.1.0"}


def version(name):
    if name in newer:
        return newer[name]
    raise R.md.PackageNotFoundError(name)


raised, changes = R.raise_(text, version)
ck("raise moves a two-number ceiling past the installed minor", '"fastapi>=0.123,<9.1"' in raised, changes)
ck("...and a one-number ceiling past the installed major", '"cryptography>=46,<100"' in raised, changes)
ck("...and changes nothing else", len(changes) == 2, changes)
low, none = R.raise_(text, lambda name: "0.0.1")
ck("raise never lowers a ceiling", low == text and none == [], none)

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
