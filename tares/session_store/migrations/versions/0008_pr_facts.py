"""A pull request keeps its merge commit and its files (TR-1679).

Adds `pull_requests.merge_commit`, `facts_at`, `facts_error` and `files_complete`, all empty for
every row there is, the table `pull_request_files`, and the table `pull_request_reads` (per project and
repository, when the pass last read and when GitHub last refused it, which the Report reads instead of
the pull request table). The facts pass (pr_facts.py) fills them: each pull request there is gets one
read after this revision. Two indexes let the pass read only the review rounds and merge queue rows
written since its last one, and three on `pull_requests` let the Report read the pull requests of a
range and the pass order what is due.

Revision ID: 0008_pr_facts
Revises: 0007_project_budget
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_pr_facts"
down_revision = "0007_project_budget"
branch_labels = None
depends_on = None

_COLUMNS = (("merge_commit", sa.Text()), ("facts_at", sa.DateTime(timezone=True)),
            ("facts_error", sa.Text()), ("files_complete", sa.Boolean()))
_INDEXES = (("reviews_reviewed_at", "reviews", ["reviewed_at"]),
            ("merge_queue_updated_at", "merge_queue", ["updated_at"]),
            ("pull_requests_project_merged", "pull_requests", ["project", "merged_at"]),
            ("pull_requests_project_created", "pull_requests", ["project", "created_at"]),
            ("pull_requests_facts_at", "pull_requests", ["facts_at"]))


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
    if not insp.has_table("pull_request_reads"):
        op.create_table(
            "pull_request_reads",
            sa.Column("project", sa.Text(), nullable=False),
            sa.Column("repo", sa.Text(), nullable=False),
            sa.Column("repo_name", sa.Text(), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("refused_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("project", "repo"),
        )
    for name, table, columns in _INDEXES:
        if name not in {i["name"] for i in insp.get_indexes(table)}:
            op.create_index(name, table, columns, unique=False)


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for name, table, _ in reversed(_INDEXES):
        if name in {i["name"] for i in insp.get_indexes(table)}:
            op.drop_index(name, table_name=table)
    for table in ("pull_request_reads", "pull_request_files"):
        if insp.has_table(table):
            op.drop_table(table)
    have = {c["name"] for c in insp.get_columns("pull_requests")}
    for name, _ in reversed(_COLUMNS):
        if name in have:
            op.drop_column("pull_requests", name)
