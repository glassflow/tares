"""Every GraphQL document the cell sends to GitHub is valid against the schema of the oldest GitHub
Enterprise Server the cell supports (`github_hosts.GHES_MINIMUM`), so a query cannot start using a field
that server lacks. The schema is GitHub's own, vendored as tests/fixtures/ghes-<version>.graphql from
https://docs.github.com/public/ghes-<version>/schema.docs-enterprise.graphql (docs.github.com publishes
3.19 and newer; github.com's schema keeps every field the documents use). Lowering GHES_MINIMUM means
vendoring that version's schema here first.

Run: python tests/test_github_graphql_schema.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from graphql import build_schema, parse, validate

from tares import github_hosts, github_tickets
from tares.integrations.builtin import tickets_github

P = F = 0


def ck(label, cond, detail=""):
    global P, F
    P += 1 if cond else 0
    F += 0 if cond else 1
    print(("  ok   " if cond else "  FAIL ") + label + ("" if cond else f"  {detail}"))


DOCUMENTS = {"issue sync": github_tickets._QUERY, "blocked-by read": tickets_github._BLOCKED_BY,
             "blocked-by write": tickets_github._BLOCK}


def problems(schema, doc):
    return [e.message for e in validate(schema, parse(doc))]


fixture = ROOT / "tests" / "fixtures" / f"ghes-{github_hosts.GHES_MINIMUM}.graphql"
ck("the floor's schema is vendored", fixture.is_file(), str(fixture))
ck("GHES_MINIMUM is a plain major.minor", re.fullmatch(r"3\.\d+", github_hosts.GHES_MINIMUM) is not None)
# GitHub's own SDL breaks graphql-core's deprecation rule on interface fields, so it is not self-checked
schema = build_schema(fixture.read_text(), assume_valid=True)
for name, doc in DOCUMENTS.items():
    ck(f"{name} is valid on Enterprise Server {github_hosts.GHES_MINIMUM}", problems(schema, doc) == [],
       problems(schema, doc))
ck("a field the schema lacks is caught",
   problems(schema, "query { viewer { noSuchField } }") != [])
ck("the argument the sync leans on exists",
   "enableDuplicate" in github_tickets._QUERY and problems(schema, github_tickets._QUERY) == [])

print(f"\n{P} passed, {F} failed")
sys.exit(1 if F else 0)
