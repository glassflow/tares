"""A review round says which outside review tool gave it, and when the tool took it back (TR-1971).

Four nullable columns on `reviews`: `gate`, the outside tool that gave the round (NULL: the crew's
reviewer, a person or the merge queue); `source_id` and `source_url`, the tool's own review; and
`withdrawn_at`, when the tool took the verdict back. Two on `pull_requests`, the same for the
ticket's standing round: `review_round_gate` and `review_round_withdrawn`. Every existing round is
read as the crew's, as it is today. This revision adds the columns that are missing and fills nothing.

An outside tool's approval is stored with the verdict `approved`, never the reviewer's `pass`. A
version from before this revision opens a newer store as it is, and knows only `pass`: it never takes
such a round for a pass of its own reviewer. So a downgrade only drops the columns.

Revision ID: 0012_outside_reviews
Revises: 0011_api_key_expiry
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_outside_reviews"
down_revision = "0011_api_key_expiry"
branch_labels = None
depends_on = None

NEW = {"reviews": (("gate", sa.Text()), ("source_id", sa.Text()), ("source_url", sa.Text()),
                   ("withdrawn_at", sa.DateTime(timezone=True))),
       "pull_requests": (("review_round_gate", sa.Text()),
                         ("review_round_withdrawn", sa.DateTime(timezone=True)))}


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    for table, columns in NEW.items():
        have = _columns(table)
        for name, kind in columns:
            if name not in have:
                op.add_column(table, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for table, columns in NEW.items():
        have = _columns(table)
        with op.batch_alter_table(table) as b:
            for name, _ in columns:
                if name in have:
                    b.drop_column(name)
