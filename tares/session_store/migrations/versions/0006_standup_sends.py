"""Every standup that went out is kept (TR-1858).

- `standup_sends`: one row per morning status send, by the timer or by "Send one now". When it went
  (`sent_at`), how it was started (`trigger` is `timer` or `now`, and `person_id` who pressed Send one
  now), the range it covers (`since`, `until`), where it went (`slack_channel`, and `email_to`, a JSON
  list of {person_id, email} as sent), what failed (`failures`, a JSON list of {to, error}, `to` being
  `slack` or `email`) and the markdown that went out (`text`). A report that could not be put together
  is kept too, with no text and the reason (`reason`). No row is ever deleted.
- `standup_sends (sent_at)`: the Crew page's Standup tab reads the newest sends a page at a time.

A downgrade drops the table.

Revision ID: 0006_standup_sends
Revises: 0005_grants_rows
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_standup_sends"
down_revision = "0005_grants_rows"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table("standup_sends",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("sent_at", _TS, nullable=False),
        sa.Column("trigger", sa.Text(), nullable=True),
        sa.Column("person_id", sa.Text(), nullable=True),
        sa.Column("since", _TS, nullable=True),
        sa.Column("until", _TS, nullable=True),
        sa.Column("slack_channel", sa.Text(), nullable=True),
        sa.Column("email_to", sa.Text(), nullable=True),
        sa.Column("failures", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id")
        )
    op.create_index("standup_sends_sent_at", "standup_sends", ["sent_at"], unique=False)


def downgrade() -> None:
    op.drop_index("standup_sends_sent_at", table_name="standup_sends")
    op.drop_table("standup_sends")
