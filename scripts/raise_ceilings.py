"""The dependency ceilings in pyproject.toml (tests/test_dependency_ceilings.py).

    python scripts/raise_ceilings.py lift    # drop every ceiling, keep the floors: the `newest` job installs this
    python scripts/raise_ceilings.py raise   # move each ceiling just above the version installed here

`raise` is run in an environment where the newest versions passed (the `newest` job's, or a local one made
after `lift`), then the pyproject.toml change goes in a PR. A ceiling keeps its form: `<52` (one number)
moves to just above the installed major, `<2.15` (two numbers) to just above the installed minor. A ceiling
is never lowered. It edits pyproject.toml in place and prints each change.
"""
import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
# a requirement in the dependencies or an extra: "name[extra]>=1,<2" with an optional comment after it
REQ = re.compile(r'"(?P<name>[A-Za-z0-9_.\-]+)(?P<extra>\[[^\]]*\])?(?P<spec>[^";]*)"')
CEIL = re.compile(r",?\s*<\s*(?P<ver>[0-9][0-9.]*)")


def _sections(text: str):
    """The (start, end) spans of `dependencies = [...]` and of `[project.optional-dependencies]`."""
    a = text.index("dependencies = [\n")
    yield a, text.index("\n]\n", a)
    b = text.index("[project.optional-dependencies]")
    yield b, text.index("\n[", b + 1)


def _edit(text: str, fn) -> str:
    out, pos = [], 0
    for start, end in _sections(text):
        out.append(text[pos:start])
        out.append(REQ.sub(lambda m: fn(m) or m.group(0), text[start:end]))
        pos = end
    out.append(text[pos:])
    return "".join(out)


def lift(text: str) -> str:
    def drop(m):
        spec = CEIL.sub("", m.group("spec")).strip(", ")
        return f'"{m.group("name")}{m.group("extra") or ""}{spec}"'
    return _edit(text, drop)


def _above(installed: str, parts: int) -> str:
    nums = [int(x) for x in re.findall(r"\d+", installed)[:parts]]
    nums += [0] * (parts - len(nums))
    nums[-1] += 1
    return ".".join(str(n) for n in nums)


def raise_(text: str, version=md.version) -> tuple[str, list[str]]:
    changes: list[str] = []

    def bump(m):
        c = CEIL.search(m.group("spec"))
        if not c:
            return None
        name = m.group("name")
        try:
            have = version(name)
        except md.PackageNotFoundError:
            return None
        old = c.group("ver")
        new = _above(have, len(old.split(".")))
        if [int(x) for x in new.split(".")] <= [int(x) for x in old.split(".")]:
            return None   # never lowered
        changes.append(f"{name}: <{old} -> <{new} (installed {have})")
        spec = m.group("spec")[:c.start("ver")] + new + m.group("spec")[c.end("ver"):]
        return f'"{name}{m.group("extra") or ""}{spec}"'
    return _edit(text, bump), changes


def main(argv) -> int:
    if argv[1:] not in (["lift"], ["raise"]):
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2
    text = PYPROJECT.read_text(encoding="utf-8")
    if argv[1] == "lift":
        PYPROJECT.write_text(lift(text), encoding="utf-8")
        print("ceilings lifted in pyproject.toml (floors kept)")
        return 0
    new, changes = raise_(text)
    PYPROJECT.write_text(new, encoding="utf-8")
    print("\n".join(changes) or "every ceiling already sits above what is installed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
