"""A milestone knows the day it is due (TR-1868).

Adds `milestones.target`, a date, empty for every milestone there is: a Tares milestone gets one
when somebody sets it, one in Linear or GitHub at the next sync of its project.

Revision ID: 0003_milestone_target
Revises: 0002_rc1_stores
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_milestone_target"
down_revision = "0002_rc1_stores"
branch_labels = None
depends_on = None


def _has_target() -> bool:
    return "target" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("milestones")}


def upgrade() -> None:
    if not _has_target():
        op.add_column("milestones", sa.Column("target", sa.Date(), nullable=True))


def downgrade() -> None:
    if _has_target():
        op.drop_column("milestones", "target")
