"""A project can have a monthly budget (TR-1684).

Three nullable columns on `projects`: `budget_usd`, the budget in dollars at API list prices for a
calendar month in UTC (NULL for none), and `budget_asked_month` ("YYYY-MM") and `budget_desk_item`,
the month the desk question about a spent budget was raised for and that question's id. This
revision adds whichever of them is missing and fills nothing: no project has a budget yet.

The numbers 0004 to 0006 belong to other branches. Downgrade drops the three columns, and the
budgets in them are gone.

Revision ID: 0007_project_budget
Revises: 0003_milestone_target
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_project_budget"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None

COLUMNS = (("budget_usd", sa.Double), ("budget_asked_month", sa.Text), ("budget_desk_item", sa.Text))


def _have() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("projects")}


def upgrade() -> None:
    have = _have()
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column("projects", sa.Column(name, kind(), nullable=True))


def downgrade() -> None:
    have = _have()
    for name, _ in reversed(COLUMNS):
        if name in have:
            op.drop_column("projects", name)
