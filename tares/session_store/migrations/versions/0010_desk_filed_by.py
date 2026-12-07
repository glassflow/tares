"""A desk item records who filed it (TR-1947).

Adds `desk_items.filed_by`, the role of the station that filed an item through the desk route
(`orchestrator` for the orchestrator's own `desk_add`), empty for an item Tares files itself. The
orchestrator's idle wake wakes it for a new item it did not file. Items already on the desk keep
an empty value, so each wakes the orchestrator once, as one filed by Tares would.

Revision ID: 0010_desk_filed_by
Revises: 0009_linear_on_slot
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_desk_filed_by"
down_revision = "0009_linear_on_slot"
branch_labels = None
depends_on = None


def _has_filed_by() -> bool:
    return "filed_by" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("desk_items")}


def upgrade() -> None:
    if not _has_filed_by():
        op.add_column("desk_items", sa.Column("filed_by", sa.Text(), nullable=True))


def downgrade() -> None:
    if _has_filed_by():
        op.drop_column("desk_items", "filed_by")
