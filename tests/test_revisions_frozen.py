"""A revision of the session store never changes once it is recorded (TR-1876).

    python tests/test_revisions_frozen.py

On start Alembic compares only the revision id a store is stamped with to the newest revision in the
code; it never looks at the tables. So a change written into an existing revision never reaches a
store already stamped with it. rc.2 edited 0001_baseline in place, and the stores that rc.1 had built
never got `pull_requests.in_review_since`: their project pages failed on 2.0.0. A schema change is a
new revision.

tests/revisions_frozen.json holds the SHA-256 of every file under
tares/session_store/migrations/versions/. This test fails when a recorded file's bytes differ from
its hash, and when a revision file is not recorded. A new revision adds its line in the same pull
request; a recorded hash is changed only when that revision never reached a release.
"""
import hashlib
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
VERSIONS = os.path.join(ROOT, "tares", "session_store", "migrations", "versions")
RECORD = os.path.join(ROOT, "tests", "revisions_frozen.json")
FAILS = []


def ck(name, ok, detail=""):
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAILS.append(name)


def sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def main() -> int:
    with open(RECORD) as f:
        recorded = json.load(f)
    files = sorted(n for n in os.listdir(VERSIONS) if n.endswith(".py") and not n.startswith("__"))
    print("== revisions_frozen ==")
    for name in files:
        if name not in recorded:
            ck(f"{name} is recorded in tests/revisions_frozen.json", False,
               f"add \"{name}\": \"{sha(os.path.join(VERSIONS, name))}\" in this pull request")
            continue
        ck(f"{name} is unchanged since it was recorded", sha(os.path.join(VERSIONS, name)) == recorded[name],
           "a recorded revision was edited: put the change in a new revision instead")
    for name in sorted(set(recorded) - set(files)):
        ck(f"{name} is still there", False, "a recorded revision was deleted")
    print(f"\n{len(files) - len(FAILS)} of {len(files)} revision files as recorded" if not FAILS else
          f"\n{len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
