"""The commits on a repository's default branch (TR-1681).

Adds the table `main_commits`, one row per commit of the default branch's first-parent line with
how it got there, and `main_reads`, one row per repository saying from when and up to when that
list is whole.
The pass that reads them (main_commits.py) fills both; nothing there is changes.

Revision ID: 0005_main_commits
Revises: 0004_pr_facts
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_main_commits"
down_revision = "0004_pr_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if not insp.has_table("main_commits"):
        op.create_table(
            "main_commits",
            sa.Column("repo", sa.Text(), nullable=False),
            sa.Column("sha", sa.Text(), nullable=False),
            sa.Column("at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("author", sa.Text(), nullable=True),
            sa.Column("subject", sa.Text(), nullable=True),
            sa.Column("pr", sa.BigInteger(), nullable=True),
            sa.Column("kind", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("repo", "sha"),
        )
        op.create_index("main_commits_repo_at", "main_commits", ["repo", "at"])
    if not insp.has_table("main_reads"):
        op.create_table(
            "main_reads",
            sa.Column("repo", sa.Text(), nullable=False),
            sa.Column("repo_name", sa.Text(), nullable=True),
            sa.Column("read_from", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_to", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("repo"),
        )


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if insp.has_table("main_reads"):
        op.drop_table("main_reads")
    if insp.has_table("main_commits"):
        op.drop_table("main_commits")
