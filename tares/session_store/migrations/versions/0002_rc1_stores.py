"""A store built by 2.0.0-rc.1 gets what rc.2 added to the baseline (TR-1876).

rc.2 added `pull_requests.in_review_since` (TR-1849) and the index `tickets_project_updated_at`
(TR-1850) by editing 0001_baseline in place. A store that rc.1 built is stamped 0001_baseline as
well, so 2.0.0 found it at head and gave it neither: every read of pull_requests failed on it (the
project page, its GitHub tab, Reviews, the merge queue). This revision adds whichever of the two is
missing, and fills the column the way scripts/migrate_to_2.py does: each pull request that names a
ticket gets that ticket's last move to review in ticket_history, NULL when it never moved with a
time. A store built from rc.2's baseline or later has both, and this revision changes nothing there.

0001_baseline is frozen from here on: a schema change is a new revision (tests/test_revisions_frozen.py).

Revision ID: 0002_rc1_stores
Revises: 0001_baseline
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_rc1_stores"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "in_review_since" not in {c["name"] for c in insp.get_columns("pull_requests")}:
        op.add_column("pull_requests", sa.Column("in_review_since", sa.DateTime(timezone=True), nullable=True))
        op.execute(
            "UPDATE pull_requests SET in_review_since = ("
            "SELECT max(h.changed_at) FROM ticket_history h"
            " WHERE h.ticket = pull_requests.ticket AND h.field = 'stage' AND h.value = 'review')"
            " WHERE ticket IS NOT NULL")
    if "tickets_project_updated_at" not in {i["name"] for i in insp.get_indexes("tickets")}:
        op.create_index("tickets_project_updated_at", "tickets", ["project", "updated_at"], unique=False)


def downgrade() -> None:
    # The column and the index belong to 0001_baseline since rc.2, so going back to it keeps them.
    pass
