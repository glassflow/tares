"""The fresh review Tares asks an outside review tool for, once per commit (TR-1977).

One new table, `review_requests`, with one row per commit of a pull request Tares asked, or tried to ask, a
tool such as CodeRabbit to review again. It starts empty. A version from before this revision does not read it.

Revision ID: 0014_review_requests
Revises: 0013_review_waits
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_review_requests"
down_revision = "0013_review_waits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("review_requests"):
        return
    at = sa.DateTime(timezone=True)
    op.create_table(
        "review_requests",
        sa.Column("gate", sa.Text(), primary_key=True),
        sa.Column("repo", sa.Text(), primary_key=True),
        sa.Column("pr", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("head", sa.Text(), primary_key=True),
        sa.Column("tries", sa.Integer()),
        sa.Column("tried_at", at),
        sa.Column("asked_at", at),
        sa.Column("url", sa.Text()),
        sa.Column("said", sa.Text()),
        sa.Column("code", sa.Text()))


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("review_requests"):
        op.drop_table("review_requests")
