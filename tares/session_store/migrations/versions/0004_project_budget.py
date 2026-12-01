"""A project can have a monthly budget (TR-1684).

Three nullable columns on `projects`: `budget_usd`, the budget in dollars at API list prices for a
calendar month in UTC (NULL for none), and `budget_asked_month` ("YYYY-MM") and `budget_desk_item`,
the month the desk question about a spent budget was raised for and that question's id. This
revision adds whichever of them is missing and fills nothing: no project has a budget yet.

It also adds the index `session_usage_hourly_project_hour` on (project, hour), if it is missing: the
spend of a budgeted project is read from its own rows of the month, not from every project's.

Downgrade drops the index and the three columns, and the budgets in them are gone.

Revision ID: 0004_project_budget
Revises: 0003_milestone_target
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_project_budget"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None

COLUMNS = (("budget_usd", sa.Double), ("budget_asked_month", sa.Text), ("budget_desk_item", sa.Text))
INDEX, INDEXED = "session_usage_hourly_project_hour", "session_usage_hourly"


def _have() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("projects")}


def _has_index() -> bool:
    return INDEX in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(INDEXED)}


def upgrade() -> None:
    have = _have()
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column("projects", sa.Column(name, kind(), nullable=True))
    if not _has_index():
        op.create_index(INDEX, INDEXED, ["project", "hour"], unique=False)


def downgrade() -> None:
    if _has_index():
        op.drop_index(INDEX, table_name=INDEXED)
    have = _have()
    for name, _ in reversed(COLUMNS):
        if name in have:
            op.drop_column("projects", name)
