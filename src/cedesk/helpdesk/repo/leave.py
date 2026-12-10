"""SQL for planned leave. Always run inside a `workspace_session`."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_LEAVE = (
    "SELECT l.id, l.member_id, m.name AS member_name, l.starts_at, l.ends_at, l.scope, "
    "l.cover_mode, l.cover_member_id, c.name AS cover_name, l.status, l.saved_status, "
    "(SELECT count(*) FROM hd_agent_leave_move v WHERE v.leave_id = l.id AND NOT v.failed "
    "AND v.to_member_id IS NOT NULL) AS moved_count, "
    "(SELECT count(*) FROM hd_agent_leave_move v WHERE v.leave_id = l.id AND NOT v.failed "
    "AND v.to_member_id IS NULL) AS unassigned_count, "
    "(SELECT count(*) FROM hd_agent_leave_move v WHERE v.leave_id = l.id AND v.failed) "
    "AS failed_count, l.created_by, "
    "b.name AS created_by_name "
    "FROM hd_agent_leave l JOIN member m ON m.id = l.member_id "
    "LEFT JOIN member c ON c.id = l.cover_member_id "
    "LEFT JOIN member b ON b.id = l.created_by "
)

# A ticket "needs attention" during a leave: its SLA is due before the leave ends (that
# includes one already overdue), or a snooze ends inside the leave.
_ATTENTION = "(t.sla_due_at < :ends OR (t.snoozed_until >= :starts AND t.snoozed_until < :ends))"


async def workspace_timezone(session: AsyncSession) -> str:
    """The business-hours calendar's time zone (what admins set in the SLA settings), else
    the workspace's own, else UTC."""
    result = await session.execute(
        text(
            "SELECT coalesce((SELECT timezone FROM hd_sla_calendar LIMIT 1), "
            "(SELECT time_zone FROM workspace "
            "WHERE id = CAST(current_setting('cedesk.workspace_id') AS uuid)), 'UTC')"
        )
    )
    return str(result.scalar_one())


async def lock_member(session: AsyncSession, member_id: UUID) -> None:
    """One leave change per member at a time (two schedules cannot both pass the overlap
    check)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('cedesk.leave'), hashtext(CAST(:m AS text)))"),
        {"m": str(member_id)},
    )


async def get(session: AsyncSession, leave_id: UUID) -> Row | None:
    result = await session.execute(text(_LEAVE + "WHERE l.id = :id"), {"id": leave_id})
    return result.mappings().first()


async def lock(session: AsyncSession, leave_id: UUID) -> Row | None:
    result = await session.execute(
        # NO KEY UPDATE: recording a move (a foreign key to this row) must not wait for us.
        text(_LEAVE + "WHERE l.id = :id FOR NO KEY UPDATE OF l"),
        {"id": leave_id},
    )
    return result.mappings().first()


async def insert(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    member_id: UUID,
    starts_at: datetime,
    ends_at: datetime,
    scope: str,
    cover_mode: str,
    cover_member_id: UUID | None,
    created_by: UUID,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_agent_leave (workspace_id, member_id, starts_at, ends_at, scope, "
            "cover_mode, cover_member_id, created_by) "
            "VALUES (:ws, :m, :starts, :ends, :scope, :mode, :cover, :by) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "m": member_id,
            "starts": starts_at,
            "ends": ends_at,
            "scope": scope,
            "mode": cover_mode,
            "cover": cover_member_id,
            "by": created_by,
        },
    )
    return UUID(str(result.scalar_one()))


async def overlaps(
    session: AsyncSession, member_id: UUID, starts_at: datetime, ends_at: datetime
) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_agent_leave WHERE member_id = :m "
            "AND status IN ('scheduled', 'activating', 'active') "
            "AND starts_at < :ends AND ends_at > :starts LIMIT 1"
        ),
        {"m": member_id, "starts": starts_at, "ends": ends_at},
    )
    return result.first() is not None


async def members_on_leave(
    session: AsyncSession, starts_at: datetime, ends_at: datetime
) -> set[UUID]:
    """Members with a leave that overlaps the window (not fit to cover for it)."""
    result = await session.execute(
        text(
            "SELECT DISTINCT member_id FROM hd_agent_leave "
            "WHERE status IN ('scheduled', 'activating', 'active') "
            "AND starts_at < :ends AND ends_at > :starts"
        ),
        {"starts": starts_at, "ends": ends_at},
    )
    return {UUID(str(r[0])) for r in result.all()}


async def list_for_member(session: AsyncSession, member_id: UUID) -> Sequence[Row]:
    """The member's leaves that are planned or going on, soonest first."""
    result = await session.execute(
        text(
            _LEAVE + "WHERE l.member_id = :m "
            "AND l.status IN ('scheduled', 'activating', 'active') ORDER BY l.starts_at"
        ),
        {"m": member_id},
    )
    return result.mappings().all()


async def running_for_member(session: AsyncSession, member_id: UUID) -> Row | None:
    """The leave this member is on right now (the hand-over may still be going)."""
    result = await session.execute(
        text(_LEAVE + "WHERE l.member_id = :m AND l.status IN ('activating', 'active') LIMIT 1"),
        {"m": member_id},
    )
    return result.mappings().first()


async def due_to_start(session: AsyncSession, now: datetime) -> Sequence[Row]:
    result = await session.execute(
        text(
            _LEAVE + "WHERE l.status = 'scheduled' AND l.starts_at <= :now AND l.ends_at > :now "
            "ORDER BY l.starts_at FOR UPDATE OF l SKIP LOCKED"
        ),
        {"now": now},
    )
    return result.mappings().all()


async def due_to_end(session: AsyncSession, now: datetime) -> Sequence[Row]:
    """Leaves whose last day is over: going on, or planned but never started (the worker
    was down for the whole leave)."""
    result = await session.execute(
        text(
            _LEAVE + "WHERE l.status IN ('scheduled', 'activating', 'active') "
            "AND l.ends_at <= :now ORDER BY l.ends_at FOR UPDATE OF l SKIP LOCKED"
        ),
        {"now": now},
    )
    return result.mappings().all()


async def activating(session: AsyncSession) -> Sequence[Row]:
    result = await session.execute(
        text(_LEAVE + "WHERE l.status = 'activating' ORDER BY l.starts_at")
    )
    return result.mappings().all()


async def set_status(
    session: AsyncSession, leave_id: UUID, status: str, *, saved_status: str | None = None
) -> None:
    await session.execute(
        text(
            "UPDATE hd_agent_leave SET status = :status, "
            "saved_status = coalesce(CAST(:saved AS text), saved_status) WHERE id = :id"
        ),
        {"id": leave_id, "status": status, "saved": saved_status},
    )


async def agent_status(session: AsyncSession, member_id: UUID) -> str:
    """The member's status; no state row means Offline."""
    result = await session.execute(
        text("SELECT status FROM hd_agent_state WHERE member_id = :m"), {"m": member_id}
    )
    value = result.scalar_one_or_none()
    return str(value) if value is not None else "offline"


async def teams_of(session: AsyncSession, member_id: UUID) -> Sequence[UUID]:
    result = await session.execute(
        text("SELECT team_id FROM hd_team_member WHERE member_id = :m ORDER BY position, team_id"),
        {"m": member_id},
    )
    return [UUID(str(r[0])) for r in result.all()]


async def tickets_to_move(
    session: AsyncSession,
    member_id: UUID,
    leave_id: UUID,
    *,
    everything: bool,
    starts_at: datetime,
    ends_at: datetime,
    limit: int,
) -> Sequence[Row]:
    """The member's unresolved tickets still to hand over, most urgent first."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.team_id, t.channel, t.type_id "  # noqa: S608
            "FROM hd_ticket t WHERE t.assignee_id = :m AND t.status <> 'resolved' "
            "AND t.merged_into_id IS NULL AND (:everything OR " + _ATTENTION + ") "
            # One this leave already tried (moved, left unassigned, or failed) is not again.
            "AND NOT EXISTS (SELECT 1 FROM hd_agent_leave_move v "
            "WHERE v.leave_id = :leave AND v.ticket_id = t.id) "
            "ORDER BY t.sla_due_at NULLS LAST, t.created_at, t.id LIMIT :limit"
        ),
        {
            "m": member_id,
            "leave": leave_id,
            "everything": everything,
            "starts": starts_at,
            "ends": ends_at,
            "limit": limit,
        },
    )
    return result.mappings().all()


async def ticket_counts(
    session: AsyncSession, member_id: UUID, starts_at: datetime, ends_at: datetime, now: datetime
) -> Row:
    """What a leave would hand over: the member's unresolved tickets (open and pending
    apart; a snoozed ticket is pending), how many already overdue, how many are due before
    the leave ends, and how many need attention (due before it ends or waking inside it)."""
    result = await session.execute(
        text(
            "SELECT count(*) FILTER (WHERE t.status = 'open') AS open_count, "
            "count(*) FILTER (WHERE t.status = 'pending') AS pending_count, "
            "count(*) AS total, "
            "count(*) FILTER (WHERE t.sla_due_at < :now) AS overdue, "
            "count(*) FILTER (WHERE t.sla_due_at >= :now AND t.sla_due_at < :ends) "
            "AS due_in_window, "
            "count(*) FILTER (WHERE " + _ATTENTION + ") AS needs_attention "
            "FROM hd_ticket t WHERE t.assignee_id = :m AND t.status <> 'resolved' "
            "AND t.merged_into_id IS NULL"
        ),
        {"m": member_id, "starts": starts_at, "ends": ends_at, "now": now},
    )
    row = result.mappings().first()
    assert row is not None
    return row


async def urgent_tickets(
    session: AsyncSession,
    member_id: UUID,
    *,
    everything: bool,
    starts_at: datetime,
    ends_at: datetime,
    limit: int,
) -> Sequence[Row]:
    """The first tickets the leave would hand over, for the preview, with their due time."""
    result = await session.execute(
        text(
            "SELECT t.id, t.number, t.subject, t.status, t.sla_due_at, t.snoozed_until "
            "FROM hd_ticket t WHERE t.assignee_id = :m AND t.status <> 'resolved' "
            "AND t.merged_into_id IS NULL AND (:everything OR " + _ATTENTION + ") "
            "ORDER BY t.sla_due_at NULLS LAST, t.created_at, t.id LIMIT :limit"
        ),
        {
            "m": member_id,
            "everything": everything,
            "starts": starts_at,
            "ends": ends_at,
            "limit": limit,
        },
    )
    return result.mappings().all()


async def record_move(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    leave_id: UUID,
    ticket_id: UUID,
    from_member_id: UUID,
    to_member_id: UUID | None,
    failed: bool = False,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_agent_leave_move (workspace_id, leave_id, ticket_id, "
            "from_member_id, to_member_id, failed) VALUES (:ws, :leave, :t, :f, :to, :failed) "
            "ON CONFLICT (leave_id, ticket_id) DO NOTHING"
        ),
        {
            "ws": workspace_id,
            "leave": leave_id,
            "t": ticket_id,
            "f": from_member_id,
            "to": to_member_id,
            "failed": failed,
        },
    )


async def handover_of(
    session: AsyncSession, ticket_id: UUID, since: datetime, until: datetime
) -> Row | None:
    """The leave hand-over of this ticket inside [since, until] (an SLA clock's run), the
    latest one, with names."""
    result = await session.execute(
        text(
            "SELECT v.moved_at, f.name AS from_name, o.name AS to_name "
            "FROM hd_agent_leave_move v LEFT JOIN member f ON f.id = v.from_member_id "
            "LEFT JOIN member o ON o.id = v.to_member_id "
            "WHERE v.ticket_id = :t AND NOT v.failed AND v.moved_at >= :since "
            "AND v.moved_at <= :until "
            "ORDER BY v.moved_at DESC LIMIT 1"
        ),
        {"t": ticket_id, "since": since, "until": until},
    )
    return result.mappings().first()


async def move_summary(session: AsyncSession, leave_id: UUID) -> Sequence[Row]:
    """Per receiver (null: left unassigned, or failed): how many tickets, and the first one
    (the notification links to it)."""
    result = await session.execute(
        text(
            "SELECT to_member_id, failed, count(*) AS n, "
            "(array_agg(ticket_id ORDER BY moved_at, ticket_id))[1] AS first_ticket_id "
            "FROM hd_agent_leave_move WHERE leave_id = :l GROUP BY to_member_id, failed"
        ),
        {"l": leave_id},
    )
    return result.mappings().all()


async def prune(session: AsyncSession, before: datetime) -> int:
    """Leaves that ended (or were cancelled) before `before`; their moves go with them."""
    result = await session.execute(
        text(
            "DELETE FROM hd_agent_leave WHERE status IN ('ended', 'cancelled') "
            "AND ends_at < :before"
        ),
        {"before": before},
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def covering(
    session: AsyncSession, member_id: UUID, starts_at: datetime, ends_at: datetime
) -> Row | None:
    """A leave in the window that names this member as its cover agent."""
    result = await session.execute(
        text(
            _LEAVE + "WHERE l.cover_member_id = :m "
            "AND l.status IN ('scheduled', 'activating', 'active') "
            "AND l.starts_at < :ends AND l.ends_at > :starts LIMIT 1"
        ),
        {"m": member_id, "starts": starts_at, "ends": ends_at},
    )
    return result.mappings().first()


async def owner_and_status(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(
        text("SELECT assignee_id, status FROM hd_ticket WHERE id = :t"), {"t": ticket_id}
    )
    return result.mappings().first()
