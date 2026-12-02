"""The Crew page reads each crew's newest sessions by index, and a ticket records which crew holds it (TR-1856).

- `session_stations (crew_id, station, seen_at)`: the Crew page finds a crew's stations, and each one's
  newest session, by walking this index from station to station, never through the crew's sessions.
- `tickets.holder_crew_id` and `tickets.holder_session`, and the same two on `ticket_history`: the crew
  (`crews.id`) whose station holds the ticket, and that station's session. Station names repeat across
  crews, so the holder's name alone cannot say whose builder works a ticket. The index on
  `tickets (holder_crew_id, holder_session)` serves the page's read of what a crew's builders work on.
- `rule_proposals (state, created_at)`: the open proposals, without a scan of every decided one.
- `crews.ended_at`: when every station of the crew had ended its newest session, NULL while one runs.
  The Crew page puts a crew away under its ended crews by this column alone. It is filled here for the
  crews whose stations all ended already, with the time the last of them ended, else the crew's
  last_seen, else the time of the upgrade.

An open ticket assigned before this revision gets the holder crew when its `holder` is the name of a station
of exactly one crew, and that crew's station's newest session as its holder session, so a builder shows
the ticket it works on. When crews share the name, both stay empty: nothing says which crew's station took
it, and the next assign or session fills them.

Revision ID: 0004_crew_holders
Revises: 0003_milestone_target (both began as the third revision; main took 0003_milestone_target first, so
this one follows it and keeps its id, which the revisions after it name)
"""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = "0004_crew_holders"
down_revision = "0003_milestone_target"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)
_ENDED = ("ended", "replaced")


def _ended_crews(bind) -> list:
    """(crew id, when its last station ended) of each crew whose stations' newest sessions all ended: the
    latest of their state times, else the crew's last_seen, else now, when no time is known."""
    out = []
    for crew, last_seen in bind.execute(sa.text("SELECT id, last_seen FROM crews")).fetchall():
        stations = [r[0] for r in bind.execute(sa.text(
            "SELECT DISTINCT station FROM session_stations WHERE crew_id = :c AND station IS NOT NULL"),
            {"c": crew}).fetchall()]
        if not stations:
            continue
        last, ended = None, True
        for station in stations:
            row = bind.execute(sa.text(
                "SELECT st.state, st.state_at FROM session_stations ss"
                " LEFT JOIN session_states st ON st.session = ss.session"
                " WHERE ss.crew_id = :c AND ss.station = :s AND ss.seen_at IS NOT NULL"
                " ORDER BY ss.seen_at DESC, ss.session DESC LIMIT 1"), {"c": crew, "s": station}).first()
            if row is None:
                continue
            if row[0] not in _ENDED:
                ended = False
                break
            if row[1] is not None and (last is None or row[1] > last):
                last = row[1]
        if ended:
            out.append((crew, last or last_seen or datetime.now(timezone.utc)))
    return out


def _held_tickets(bind) -> list:
    """(ticket id, crew id, session) of each open ticket whose holder names a station of exactly one crew,
    with that crew's station's newest session (NULL when it has none with a time)."""
    out = []
    for tid, holder in bind.execute(sa.text(
            "SELECT id, holder FROM tickets WHERE holder IS NOT NULL AND holder <> ''"
            " AND (status IS NULL OR status NOT IN ('done', 'canceled'))"
            " AND (stage IS NULL OR stage NOT IN ('merged', 'shipped'))")).fetchall():
        crews = [r[0] for r in bind.execute(sa.text(
            "SELECT DISTINCT crew_id FROM session_stations WHERE station = :h AND crew_id IS NOT NULL"),
            {"h": holder}).fetchall()]
        if len(crews) != 1:
            continue
        session = bind.execute(sa.text(
            "SELECT session FROM session_stations WHERE crew_id = :c AND station = :h AND seen_at IS NOT NULL"
            " ORDER BY seen_at DESC LIMIT 1"), {"c": crews[0], "h": holder}).scalar()
        out.append((tid, crews[0], session))
    return out


def upgrade() -> None:
    op.create_index("session_stations_crew_station_seen_at", "session_stations",
                    ["crew_id", "station", "seen_at"], unique=False)
    for table in ("tickets", "ticket_history"):
        op.add_column(table, sa.Column("holder_crew_id", sa.Text(), nullable=True))
        op.add_column(table, sa.Column("holder_session", sa.Text(), nullable=True))
    op.create_index("tickets_holder_crew_session", "tickets", ["holder_crew_id", "holder_session"], unique=False)
    op.create_index("rule_proposals_state_created_at", "rule_proposals", ["state", "created_at"], unique=False)
    op.add_column("crews", sa.Column("ended_at", _TS, nullable=True))
    bind = op.get_bind()
    for crew, at in _ended_crews(bind):
        bind.execute(sa.text("UPDATE crews SET ended_at = :at WHERE id = :c"), {"at": at, "c": crew})
    for tid, crew, session in _held_tickets(bind):
        bind.execute(sa.text("UPDATE tickets SET holder_crew_id = :c, holder_session = :s WHERE id = :t"),
                     {"c": crew, "s": session, "t": tid})


def downgrade() -> None:
    with op.batch_alter_table("crews") as b:
        b.drop_column("ended_at")
    op.drop_index("rule_proposals_state_created_at", table_name="rule_proposals")
    op.drop_index("tickets_holder_crew_session", table_name="tickets")
    for table in ("ticket_history", "tickets"):
        with op.batch_alter_table(table) as b:
            b.drop_column("holder_session")
            b.drop_column("holder_crew_id")
    op.drop_index("session_stations_crew_station_seen_at", table_name="session_stations")
