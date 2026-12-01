"""The cell-level Linear connection goes (TR-1878).

Linear's credential is the tickets slot's own now: a key saved in its form, or the Tares Cloud
sign-in the control plane hands to it. The cell-level `linear_connection` setting is no longer read,
so it is deleted. Nothing is moved: a cell that used it connects Linear once on the Tickets step.

Revision ID: 0004_linear_on_slot
Revises: 0003_milestone_target
"""
from alembic import op

revision = "0004_linear_on_slot"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DELETE FROM settings WHERE key = 'linear_connection'")


def downgrade() -> None:
    # the setting is not read by any version from here on; nothing to bring back
    pass
