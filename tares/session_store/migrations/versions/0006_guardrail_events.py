"""The table `guardrail_events` (TR-1682).

One row per action a guardrail stopped, per action a grant let through and per review finding
someone waived (tables.py says what each column holds; guardrail_log.py writes and reads it). The
upgrade makes only what is missing, so it can run again over a store that already has it. The
downgrade drops the table with its rows.

Revision ID: 0006_guardrail_events
Revises: 0003_milestone_target
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_guardrail_events"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None

TABLE = "guardrail_events"
INDEXES = {
    "guardrail_events_project_at": ["project", "at"],
    "guardrail_events_station_action_key": ["station", "action_key"],
}


def upgrade() -> None:
    if TABLE not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(TABLE,
            sa.Column("id", sa.Text(), nullable=False),
            sa.Column("at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("project", sa.Text(), nullable=True),
            sa.Column("station", sa.Text(), nullable=True),
            sa.Column("session", sa.Text(), nullable=True),
            sa.Column("source", sa.Text(), nullable=True),
            sa.Column("kind", sa.Text(), nullable=True),
            sa.Column("rule", sa.Text(), nullable=True),
            sa.Column("action", sa.Text(), nullable=True),
            sa.Column("action_key", sa.Text(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("words", sa.Text(), nullable=True),
            sa.Column("warn_only", sa.Boolean(), server_default=sa.false(), nullable=True),
            sa.Column("waived_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("waived_by", sa.Text(), nullable=True),
            sa.Column("waived_reason", sa.Text(), nullable=True),
            sa.Column("waived_session", sa.Text(), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
    have = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    for name, columns in INDEXES.items():
        if name not in have:
            op.create_index(name, TABLE, columns, unique=False)


def downgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table(TABLE)
