"""The Claude plan is read per person, and the 7-day usage per crew, by index (TR-1857).

- `plan_readings`: one row per person, their newest status line report that carried the plan's limits:
  when it was sent (`at`), the limits as the report gave them (`rate_limits`, JSON) and the person of the
  credential that sent it (`person_id`, `local` for one that names nobody, as a crew does). Written as each
  such report arrives, so a page reads one row per person and never searches the session meters. It is
  filled here from each person's newest report in `session_meters` that carried the limits.
- `session_usage_hourly.crew_id` and `session_usage_hourly.counts_for`: the crew of the session (and so
  its person, through `crews`) and the project the bucket's replies count for, written when the replies
  are counted, so the Crew page sums a person's crews' week with no join to `session_stations` or
  `project_sessions`. `counts_for` follows the one rule of `_replies_by_project` (claude_usage_store.py):
  the project the replies were stamped with, else the station's project, else, for a session that is no
  crew member's (orchestrator, reviewer, releaser, comms), the lowest project the session is linked to
  that is no deleted private one; NULL when none. The existing buckets are filled here by that rule.
- `session_usage_hourly (crew_id, hour)`: the read of a person's crews over the last 7 days.

A downgrade drops the table, the index and the two columns.

Revision ID: 0006_plan_by_person
Revises: 0005_standup_sends
"""
import json

from alembic import op
import sqlalchemy as sa

revision = "0006_plan_by_person"
down_revision = "0005_standup_sends"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_CREW_ROLES = ("orchestrator", "reviewer", "releaser", "comms")
_DELETED_PRIVATE = "deleted_private_projects"   # the setting store.py keeps them in


def _deleted_private(bind) -> list:
    raw = bind.execute(sa.text("SELECT value FROM settings WHERE key = :k"), {"k": _DELETED_PRIVATE}).scalar()
    try:
        got = json.loads(raw) if raw else {}
    except ValueError:
        got = {}
    return sorted(got) if isinstance(got, dict) else []


def _fill_labels(bind) -> None:
    deleted = _deleted_private(bind)
    roles = ", ".join(f":r{i}" for i in range(len(_CREW_ROLES)))
    params = {f"r{i}": r for i, r in enumerate(_CREW_ROLES)}
    skip = ""
    if deleted:
        skip = " AND p.project NOT IN (" + ", ".join(f":d{i}" for i in range(len(deleted))) + ")"
        params.update({f"d{i}": d for i, d in enumerate(deleted)})
    station = "SELECT s.{} FROM session_stations s WHERE s.session = session_usage_hourly.session"
    bind.execute(sa.text(
        "UPDATE session_usage_hourly SET"
        f" crew_id = ({station.format('crew_id')}),"
        " counts_for = COALESCE(NULLIF(project, ''),"
        f" ({station.format('project')}),"
        f" CASE WHEN ({station.format('role')}) IN ({roles}) THEN NULL"
        " ELSE (SELECT min(p.project) FROM project_sessions p"
        f" WHERE p.session = session_usage_hourly.session{skip}) END)"), params)


def _fill_readings(bind) -> None:
    """Each person's newest status line report that carried the plan's limits."""
    newest: dict = {}
    rows = bind.execute(sa.text(
        "SELECT status_person, status_at, status FROM session_meters"
        " WHERE status LIKE '%\"rate_limits\"%' AND status_at IS NOT NULL")).fetchall()
    for person, at, status in rows:
        try:
            limits = (json.loads(status) or {}).get("rate_limits")
        except (ValueError, AttributeError):
            continue
        if not isinstance(limits, dict) or not limits:
            continue
        who = person or "local"
        if who not in newest or at > newest[who][0]:
            newest[who] = (at, limits)
    for who, (at, limits) in sorted(newest.items()):
        bind.execute(sa.text("INSERT INTO plan_readings (person_id, at, rate_limits) VALUES (:p, :a, :l)"),
                     {"p": who, "a": at, "l": json.dumps(limits)})


def upgrade() -> None:
    op.create_table("plan_readings",
        sa.Column("person_id", sa.Text(), nullable=False),
        sa.Column("at", _TS, nullable=True),
        sa.Column("rate_limits", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("person_id")
        )
    op.add_column("session_usage_hourly", sa.Column("crew_id", sa.Text(), nullable=True))
    op.add_column("session_usage_hourly", sa.Column("counts_for", sa.Text(), nullable=True))
    op.create_index("session_usage_hourly_crew_hour", "session_usage_hourly", ["crew_id", "hour"], unique=False)
    bind = op.get_bind()
    _fill_labels(bind)
    _fill_readings(bind)


def downgrade() -> None:
    op.drop_index("session_usage_hourly_crew_hour", table_name="session_usage_hourly")
    with op.batch_alter_table("session_usage_hourly") as b:
        b.drop_column("counts_for")
        b.drop_column("crew_id")
    op.drop_table("plan_readings")
