"""A pull request keeps its merge commit and its files (TR-1679).

Adds `pull_requests.merge_commit`, `facts_at`, `facts_error` and `files_complete`, all empty for
every row there is, and the table `pull_request_files`. The facts pass (pr_facts.py) fills them:
each pull request there is gets one read after this revision.

Revision ID: 0004_pr_facts
Revises: 0003_milestone_target
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_pr_facts"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None

_COLUMNS = (("merge_commit", sa.Text()), ("facts_at", sa.DateTime(timezone=True)),
            ("facts_error", sa.Text()), ("files_complete", sa.Boolean()))


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    have = {c["name"] for c in insp.get_columns("pull_requests")}
    for name, kind in _COLUMNS:
        if name not in have:
            op.add_column("pull_requests", sa.Column(name, kind, nullable=True))
    if not insp.has_table("pull_request_files"):
        op.create_table(
            "pull_request_files",
            sa.Column("repo", sa.Text(), nullable=False),
            sa.Column("number", sa.BigInteger(), nullable=False),
            sa.Column("path", sa.Text(), nullable=False),
            sa.Column("additions", sa.BigInteger(), nullable=True),
            sa.Column("deletions", sa.BigInteger(), nullable=True),
            sa.Column("change", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("repo", "number", "path"),
        )


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("pull_request_files"):
        op.drop_table("pull_request_files")
    have = {c["name"] for c in insp.get_columns("pull_requests")}
    for name, _ in reversed(_COLUMNS):
        if name in have:
            op.drop_column("pull_requests", name)
