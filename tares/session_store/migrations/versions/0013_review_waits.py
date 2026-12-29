"""How long a pull request has waited for an outside review tool (TR-1973).

One new table, `review_waits`, with one row per ticket whose pull request waits or waited for a tool such
as CodeRabbit. It starts empty: a pull request that waits already is counted from the first read after
the upgrade. A version from before this revision does not read it.

Revision ID: 0013_review_waits
Revises: 0012_outside_reviews
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_review_waits"
down_revision = "0012_outside_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("review_waits"):
        return
    at = sa.DateTime(timezone=True)
    op.create_table(
        "review_waits",
        sa.Column("ticket", sa.Text(), primary_key=True),
        sa.Column("project_uid", sa.Text()),
        sa.Column("repo", sa.Text()),
        sa.Column("pr", sa.Integer()),
        sa.Column("head", sa.Text()),
        sa.Column("gate", sa.Text()),
        sa.Column("kind", sa.Text()),
        sa.Column("said", sa.Text()),
        sa.Column("started_at", at),
        sa.Column("read_at", at),
        sa.Column("asked_at", at),
        sa.Column("ended_at", at),
        sa.Column("desk_item", sa.Text()))
    op.create_index("review_waits_project_uid", "review_waits", ["project_uid"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("review_waits"):
        op.drop_table("review_waits")
