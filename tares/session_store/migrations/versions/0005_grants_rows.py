"""Grants live only in the grants table (TR-1860).

Until now each team or project grant in effect was also copied as a line into a grants document (a
`docs` row of kind `grants`): the cell's shared one, named by the setting `global_grants`, and one
per project. The documents are what was kept before the table (TR-630). From this revision on the
table is the only place grants are kept.

- `grants (kind, project, holder_person_id, state)`: the reads of the grants that apply to a caller,
  a project or the same words, by index, never through every grant ever given.
- `desk_items (number)`: the question a grant answered when its words are only a desk label
  ("D79 A"), read for the grants on one page of the Crew page's Grants tab.
- Each line of a grants document that has no row in the table becomes an active row, the way the
  first move did (`legacy_lines` in factory_api): the shared document's lines are team grants, the
  lines of any other grants document are project grants of each project that includes it and still
  exists (a link to a deleted project makes no row). A line whose kind, project and words already
  have a row, in any state (revoked too), is left out, so a grant that was revoked does not come
  back. The day on the line is the day it was given; a line with no day is given now.
- Then the grants documents go, with their links to projects, and the settings `global_grants`
  and `grants_migrated`.

A downgrade drops the two indexes only: the documents are not made again.

Revision ID: 0005_grants_rows
Revises: 0004_crew_holders
"""
import json
import re
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = "0005_grants_rows"
down_revision = "0004_crew_holders"
branch_labels = None
depends_on = None

_LINE = re.compile(r'^- "(.*)" \((\d{4}-\d{2}-\d{2})\)(?: \(added by .+\))?$')

_grants = sa.table(
    "grants", sa.column("id", sa.Text), sa.column("kind", sa.Text), sa.column("project", sa.Text),
    sa.column("holder_person_id", sa.Text), sa.column("words", sa.Text), sa.column("given_by", sa.Text),
    sa.column("given_at", sa.DateTime(timezone=True)), sa.column("areas", sa.Text),
    sa.column("consents", sa.Text), sa.column("state", sa.Text), sa.column("needs_lead", sa.Boolean))


def lines(body):
    """(words, day or None) of each line of a grants document, as legacy_lines read them."""
    for raw in (body or "").splitlines():
        if not raw.startswith("- "):
            continue
        m = _LINE.match(raw.strip())
        if m:
            yield m.group(1), m.group(2)
        elif raw[2:].strip():
            yield raw[2:].strip(), None


def _given_at(day, now):
    if not day:
        return now
    try:
        return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    except ValueError:
        return now


def upgrade() -> None:
    op.create_index("grants_kind_project_holder_state", "grants",
                    ["kind", "project", "holder_person_id", "state"], unique=False)
    op.create_index("desk_items_number", "desk_items", ["number"], unique=False)
    bind = op.get_bind()
    shared = bind.execute(sa.text("SELECT value FROM settings WHERE key = 'global_grants'")).scalar()
    docs = bind.execute(sa.text("SELECT id, body FROM docs WHERE kind = 'grants' ORDER BY created_at, id")).fetchall()
    links: dict = {}
    for doc, project in bind.execute(sa.text(
            "SELECT pd.doc, pd.project FROM project_docs pd JOIN docs d ON d.id = pd.doc"
            " JOIN projects p ON p.id = pd.project"   # a link to a deleted project holds no grant
            " WHERE d.kind = 'grants' ORDER BY pd.project")).fetchall():
        links.setdefault(doc, []).append(project)
    have = {(k, p, w) for k, p, w in bind.execute(sa.text("SELECT kind, project, words FROM grants")).fetchall()}
    top = 0
    for (gid,) in bind.execute(sa.text("SELECT id FROM grants")).fetchall():
        if gid and gid[1:].isdigit():
            top = max(top, int(gid[1:]))
    now = datetime.now(timezone.utc)
    for doc, body in docs:
        where = [("team", None)] if doc == shared else [("project", p) for p in links.get(doc, [])]
        for kind, project in where:
            for words, day in lines(body):
                if (kind, project, words) in have:
                    continue
                have.add((kind, project, words))
                top += 1
                bind.execute(sa.insert(_grants).values(
                    id=f"G{top}", kind=kind, project=project, holder_person_id=None, words=words,
                    given_by=None, given_at=_given_at(day, now), areas=json.dumps([]),
                    consents=json.dumps([]), state="active", needs_lead=False))
    ids = [d[0] for d in docs]
    if ids:
        bind.execute(sa.text("DELETE FROM project_docs WHERE doc IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)), {"ids": ids})
        bind.execute(sa.text("DELETE FROM docs WHERE id IN :ids").bindparams(
            sa.bindparam("ids", expanding=True)), {"ids": ids})
    bind.execute(sa.text("DELETE FROM settings WHERE key IN ('global_grants', 'grants_migrated')"))


def downgrade() -> None:
    op.drop_index("desk_items_number", table_name="desk_items")
    op.drop_index("grants_kind_project_holder_state", table_name="grants")
