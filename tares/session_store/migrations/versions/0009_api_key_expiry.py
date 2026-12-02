"""A cell API key can expire (TR-1759).

One nullable column on `api_keys`: `expires_at`, the moment the key stops working (NULL for never).
Every existing key keeps working as it does today. This revision adds the column if it is missing
and fills nothing. Downgrade drops it, and the expiry times in it are gone.

Revision ID: 0009_api_key_expiry
Revises: 0008_plan_by_person
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_api_key_expiry"
down_revision = "0008_plan_by_person"
branch_labels = None
depends_on = None


def _has() -> bool:
    return "expires_at" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("api_keys")}


def upgrade() -> None:
    if not _has():
        op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    if _has():
        with op.batch_alter_table("api_keys") as b:
            b.drop_column("expires_at")
