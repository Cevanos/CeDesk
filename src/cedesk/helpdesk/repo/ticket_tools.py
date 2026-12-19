"""SQL for the ticket tools: merge, links, child tickets, approvals, tasks, time log.
Always run inside a `workspace_session`."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_BRIEF = (
    "SELECT t.id, t.number, t.subject, t.status, t.channel, t.assignee_id, "
    "a.name AS assignee_name, t.team_id, t.type_id, t.fields, t.contact_id, "
    "c.name AS contact_name, c.email AS contact_email, t.parent_id, t.merged_into_id, t.source, "
    "t.accepted, t.created_at, t.resolved_at, t.sla_started_at, t.first_reply_at, "
    "c.erased_at AS contact_erased_at "
    "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
    "LEFT JOIN member a ON a.id = t.assignee_id "
)


async def brief(session: AsyncSession, ticket_id: UUID) -> Row | None:
    result = await session.execute(text(_BRIEF + "WHERE t.id = :id"), {"id": ticket_id})
    return result.mappings().first()


async def lock(session: AsyncSession, ticket_ids: Sequence[UUID]) -> dict[UUID, Row]:
    """Locks the tickets in id order (so two merges of the same pair can't deadlock)."""
    found: dict[UUID, Row] = {}
    for ticket_id in sorted(set(ticket_ids)):
        result = await session.execute(
            text(_BRIEF + "WHERE t.id = :id FOR UPDATE OF t"), {"id": ticket_id}
        )
        row = result.mappings().first()
        if row is not None:
            found[ticket_id] = row
    return found


async def open_children(session: AsyncSession, parent_id: UUID) -> list[int]:
    result = await session.execute(
        text(
            "SELECT number FROM hd_ticket WHERE parent_id = :id AND status <> 'resolved' "
            "AND merged_into_id IS NULL ORDER BY number"
        ),
        {"id": parent_id},
    )
    return [int(n) for n in result.scalars().all()]


# --- Merge (X1) ---


@dataclass(frozen=True)
class Copied:
    """What a merge copied: `copies[i]` is the copy of `originals[i]`; `files` are the
    loose files (never sent on a message) that moved."""

    originals: list[UUID]
    copies: list[UUID]
    files: list[UUID]


async def copy_messages(session: AsyncSession, source_id: UUID, target_id: UUID) -> Copied:
    """Copies the source's customer, agent, AI and note messages into the target with
    their original times, so they sort in among the target's. Their files move with
    them. System lines stay on the source."""
    result = await session.execute(
        text(
            "SELECT id FROM hd_message WHERE ticket_id = :src AND kind <> 'system' "
            "ORDER BY created_at, id"
        ),
        {"src": source_id},
    )
    originals: list[UUID] = []
    copies: list[UUID] = []
    for old_id in result.scalars().all():
        new_id = (
            await session.execute(
                text(
                    "INSERT INTO hd_message (workspace_id, ticket_id, kind, body, "
                    "author_member_id, author_name, email, created_at, automatic) "
                    "SELECT workspace_id, :dst, kind, body, author_member_id, author_name, "
                    "email, created_at, automatic FROM hd_message WHERE id = :old RETURNING id"
                ),
                {"dst": target_id, "old": old_id},
            )
        ).scalar_one()
        await session.execute(
            text(
                "UPDATE hd_attachment SET ticket_id = :dst, message_id = :new, "
                "updated_at = now() WHERE message_id = :old"
            ),
            {"dst": target_id, "new": new_id, "old": old_id},
        )
        await session.execute(
            text(
                "INSERT INTO hd_mention (workspace_id, message_id, member_id, created_at) "
                "SELECT workspace_id, :new, member_id, created_at FROM hd_mention "
                "WHERE message_id = :old"
            ),
            {"new": new_id, "old": old_id},
        )
        originals.append(old_id)
        copies.append(new_id)
    # Files uploaded to the ticket but never sent on a message move too.
    files = await session.execute(
        text(
            "UPDATE hd_attachment SET ticket_id = :dst, updated_at = now() "
            "WHERE ticket_id = :src AND message_id IS NULL RETURNING id"
        ),
        {"src": source_id, "dst": target_id},
    )
    return Copied(originals, copies, [r[0] for r in files.all()])


async def mark_merged(session: AsyncSession, source_id: UUID, target_id: UUID) -> None:
    await session.execute(
        text(
            "UPDATE hd_ticket SET merged_into_id = :dst, status = 'resolved', "
            "resolved_at = coalesce(resolved_at, now()), updated_at = now() WHERE id = :src"
        ),
        {"src": source_id, "dst": target_id},
    )


# --- Undoing a merge (differentiator plan #1) ---


async def record_merge(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    source: Row,
    target_id: UUID,
    copied: Copied,
    task_ids: Sequence[UUID],
    approval_ids: Sequence[UUID],
    by: UUID | None,
) -> UUID:
    """What the merge did, ids only, so it can be undone. `source` is the source as it
    was before the merge (its status comes back on an undo). Its id."""
    result = await session.execute(
        text(
            "INSERT INTO hd_merge (workspace_id, source_id, target_id, source_message_ids, "
            "copied_message_ids, moved_file_ids, moved_task_ids, moved_approval_ids, "
            "source_status, source_resolved_at, merged_by) VALUES (:ws, :src, :dst, "
            "CAST(:originals AS uuid[]), CAST(:copies AS uuid[]), CAST(:files AS uuid[]), "
            "CAST(:tasks AS uuid[]), CAST(:approvals AS uuid[]), :status, :resolved_at, :by) "
            "RETURNING id"
        ),
        {
            "ws": workspace_id,
            "src": source["id"],
            "dst": target_id,
            "originals": copied.originals,
            "copies": copied.copies,
            "files": copied.files,
            "tasks": list(task_ids),
            "approvals": list(approval_ids),
            "status": source["status"],
            "resolved_at": source["resolved_at"],
            "by": by,
        },
    )
    return UUID(str(result.scalar_one()))


async def active_merge(session: AsyncSession, source_id: UUID) -> Row | None:
    """The merge of this ticket still in force, locked."""
    result = await session.execute(
        text(
            "SELECT id, target_id, source_message_ids, copied_message_ids, moved_file_ids, "
            "moved_task_ids, moved_approval_ids, source_status, source_resolved_at, "
            "merged_at FROM hd_merge WHERE source_id = :src AND undone_at IS NULL FOR UPDATE"
        ),
        {"src": source_id},
    )
    return result.mappings().first()


async def undo_merge(session: AsyncSession, merge: Row, source_id: UUID, by: UUID) -> int:
    """Takes the merge back: the copies' files go back to the original messages, the
    copies are deleted from the target (the originals never left the source), the loose
    files, tasks and approvals that moved go back (those still on the target), and the
    source gets its status back. Returns how many copies were removed."""
    target_id = merge["target_id"]
    await session.execute(
        text(
            "UPDATE hd_attachment a SET ticket_id = :src, message_id = p.original, "
            "updated_at = now() "
            "FROM unnest(CAST(:originals AS uuid[]), CAST(:copies AS uuid[])) "
            "AS p(original, copy) "
            "WHERE a.message_id = p.copy "
            "AND EXISTS (SELECT 1 FROM hd_message m WHERE m.id = p.original)"
        ),
        {
            "src": source_id,
            "originals": list(merge["source_message_ids"]),
            "copies": list(merge["copied_message_ids"]),
        },
    )
    removed = await session.execute(
        text("DELETE FROM hd_message WHERE id = ANY(:copies) AND ticket_id = :dst RETURNING id"),
        {"copies": list(merge["copied_message_ids"]), "dst": target_id},
    )
    await session.execute(
        text(
            "UPDATE hd_attachment SET ticket_id = :src, updated_at = now() "
            "WHERE id = ANY(:ids) AND ticket_id = :dst AND message_id IS NULL"
        ),
        {"ids": list(merge["moved_file_ids"]), "src": source_id, "dst": target_id},
    )
    await session.execute(
        text("UPDATE hd_task SET ticket_id = :src WHERE id = ANY(:ids) AND ticket_id = :dst"),
        {"ids": list(merge["moved_task_ids"]), "src": source_id, "dst": target_id},
    )
    await session.execute(
        text("UPDATE hd_approval SET ticket_id = :src WHERE id = ANY(:ids) AND ticket_id = :dst"),
        {"ids": list(merge["moved_approval_ids"]), "src": source_id, "dst": target_id},
    )
    await session.execute(
        text(
            "UPDATE hd_ticket SET merged_into_id = NULL, status = :status, "
            "resolved_at = :resolved_at, updated_at = now() WHERE id = :src"
        ),
        {
            "src": source_id,
            "status": merge["source_status"],
            "resolved_at": merge["source_resolved_at"],
        },
    )
    await session.execute(
        text("UPDATE hd_merge SET undone_at = now(), undone_by = :by WHERE id = :id"),
        {"id": merge["id"], "by": by},
    )
    return len(removed.all())


async def touch(session: AsyncSession, ticket_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_ticket SET updated_at = now() WHERE id = :id"), {"id": ticket_id}
    )


# --- Links (X2) and the Related card ---


async def add_link(
    session: AsyncSession, workspace_id: UUID, a: UUID, b: UUID, by: UUID | None
) -> bool:
    """False when the two were already linked."""
    result = await session.execute(
        text(
            "INSERT INTO hd_link (workspace_id, ticket_a, ticket_b, created_by) "
            "VALUES (:ws, :a, :b, :by) ON CONFLICT (workspace_id, ticket_a, ticket_b, kind) "
            "DO NOTHING RETURNING id"
        ),
        {"ws": workspace_id, "a": a, "b": b, "by": by},
    )
    return result.first() is not None


async def remove_link(session: AsyncSession, a: UUID, b: UUID) -> bool:
    result = await session.execute(
        text("DELETE FROM hd_link WHERE ticket_a = :a AND ticket_b = :b RETURNING id"),
        {"a": a, "b": b},
    )
    return result.first() is not None


# A `team_only` role sees only its team's tickets (`:vt`); NULL means every ticket.
_VISIBLE = "(CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid))"

_RELATED_COLUMNS = (
    "SELECT t.id, t.number, t.subject, t.status, a.name AS assignee_name, "
    "tm.name AS team_name "
    "FROM hd_ticket t LEFT JOIN member a ON a.id = t.assignee_id "
    "LEFT JOIN hd_team tm ON tm.id = t.team_id "
)


async def related(
    session: AsyncSession, ticket_id: UUID, limit: int, visible_team: UUID | None = None
) -> dict[str, list[Row]]:
    """Each list is newest first and at most `limit` long; with `visible_team`, only that
    team's tickets (a `team_only` role)."""
    queries = {
        "links": "WHERE t.id IN (SELECT CASE WHEN ticket_a = :id THEN ticket_b ELSE ticket_a "
        "END FROM hd_link WHERE ticket_a = :id OR ticket_b = :id)",
        "children": "WHERE t.parent_id = :id",
        "merged_from": "WHERE t.merged_into_id = :id",
    }
    out: dict[str, list[Row]] = {}
    for key, where in queries.items():
        result = await session.execute(
            text(
                _RELATED_COLUMNS
                + where
                + " AND "
                + _VISIBLE
                + " ORDER BY t.number DESC LIMIT :limit"
            ),
            {"id": ticket_id, "limit": limit, "vt": visible_team},
        )
        out[key] = list(result.mappings().all())
    return out


async def related_one(
    session: AsyncSession, ticket_id: UUID | None, visible_team: UUID | None = None
) -> Row | None:
    if ticket_id is None:
        return None
    result = await session.execute(
        text(
            _RELATED_COLUMNS
            + "WHERE t.id = :id AND (CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid))"
        ),
        {"id": ticket_id, "vt": visible_team},
    )
    return result.mappings().first()


# --- Approvals (X6) ---

_APPROVAL = (
    "SELECT p.id, p.ticket_id, t.number AS ticket_number, p.what, p.amount, p.currency, "
    "p.state, p.decision_note, p.requester_id, r.name AS requester_name, p.approver_id, "
    "a.name AS approver_name, p.decided_by, d.name AS decided_by_name, p.decided_at, "
    "p.created_at, p.cevanos_hold_id, p.ai_key_id "
    "FROM hd_approval p JOIN hd_ticket t ON t.id = p.ticket_id "
    # A Governance hold (X7) has no requester or approver: anyone who approves decides.
    "LEFT JOIN member r ON r.id = p.requester_id LEFT JOIN member a ON a.id = p.approver_id "
    "LEFT JOIN member d ON d.id = p.decided_by "
)


async def insert_approval(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    requester_id: UUID,
    approver_id: UUID,
    what: str,
    amount: Decimal | None,
    currency: str | None,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_approval (workspace_id, ticket_id, requester_id, approver_id, "
            "what, amount, currency) VALUES (:ws, :t, :r, :a, :what, :amount, :currency) "
            "RETURNING id"
        ),
        {
            "ws": workspace_id,
            "t": ticket_id,
            "r": requester_id,
            "a": approver_id,
            "what": what,
            "amount": amount,
            "currency": currency,
        },
    )
    return UUID(str(result.scalar_one()))


async def insert_hold(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    hold_id: str,
    what: str,
    amount: Decimal | None,
    currency: str | None,
) -> UUID | None:
    """A Cevanos Governance hold as an approval request (X7); None when it is already one
    (the same handover delivered again)."""
    result = await session.execute(
        text(
            "INSERT INTO hd_approval (workspace_id, ticket_id, cevanos_hold_id, what, amount, "
            "currency) VALUES (:ws, :t, :hold, :what, :amount, :currency) "
            "ON CONFLICT (workspace_id, cevanos_hold_id) WHERE cevanos_hold_id IS NOT NULL "
            "DO NOTHING RETURNING id"
        ),
        {
            "ws": workspace_id,
            "t": ticket_id,
            "hold": hold_id,
            "what": what,
            "amount": amount,
            "currency": currency,
        },
    )
    found = result.scalar()
    return UUID(str(found)) if found is not None else None


async def get_approval(
    session: AsyncSession, approval_id: UUID, *, lock: bool = False
) -> Row | None:
    sql = _APPROVAL + "WHERE p.id = :id" + (" FOR UPDATE OF p" if lock else "")
    result = await session.execute(text(sql), {"id": approval_id})
    return result.mappings().first()


async def ticket_approvals(session: AsyncSession, ticket_id: UUID) -> Sequence[Row]:
    result = await session.execute(
        text(_APPROVAL + "WHERE p.ticket_id = :id ORDER BY p.created_at DESC, p.id DESC"),
        {"id": ticket_id},
    )
    return result.mappings().all()


async def waiting_for(
    session: AsyncSession,
    approver_id: UUID,
    limit: int,
    *,
    holds: bool = False,
    team: UUID | None = None,
) -> Sequence[Row]:
    """Asked of this member; with `holds`, also the Governance holds nobody decided yet
    (only that team's tickets, for a team-only role)."""
    result = await session.execute(
        text(
            _APPROVAL + "WHERE p.state = 'pending' AND (p.approver_id = :m "
            "OR (CAST(:holds AS boolean) "
            "    AND (p.cevanos_hold_id IS NOT NULL OR p.ai_key_id IS NOT NULL) "
            "    AND (CAST(:team AS uuid) IS NULL OR t.team_id = CAST(:team AS uuid)))) "
            "ORDER BY p.created_at, p.id LIMIT :limit"
        ),
        {"m": approver_id, "limit": limit, "holds": holds, "team": team},
    )
    return result.mappings().all()


async def decide(
    session: AsyncSession, approval_id: UUID, *, state: str, note: str | None, by: UUID
) -> None:
    await session.execute(
        text(
            "UPDATE hd_approval SET state = :state, decision_note = :note, decided_by = :by, "
            "decided_at = now() WHERE id = :id"
        ),
        {"id": approval_id, "state": state, "note": note, "by": by},
    )


# --- Tasks (X8) ---

_TASK = (
    "SELECT k.id, k.ticket_id, t.number AS ticket_number, k.text, k.owner_id, "
    "o.name AS owner_name, k.due_at, k.done_at, k.done_by, d.name AS done_by_name, "
    "k.created_by, k.created_at "
    "FROM hd_task k JOIN hd_ticket t ON t.id = k.ticket_id "
    "JOIN member o ON o.id = k.owner_id LEFT JOIN member d ON d.id = k.done_by "
)


async def insert_task(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    owner_id: UUID,
    text_: str,
    due_at: datetime | None,
    by: UUID,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_task (workspace_id, ticket_id, owner_id, text, due_at, created_by, "
            "alerted_due) VALUES (:ws, :t, :o, :text, CAST(:due AS timestamptz), :by, "
            "CASE WHEN CAST(:due AS timestamptz) <= now() THEN CAST(:due AS timestamptz) END) "
            "RETURNING id"
        ),
        {"ws": workspace_id, "t": ticket_id, "o": owner_id, "text": text_, "due": due_at, "by": by},
    )
    return UUID(str(result.scalar_one()))


async def get_task(session: AsyncSession, task_id: UUID, *, lock: bool = False) -> Row | None:
    sql = _TASK + "WHERE k.id = :id" + (" FOR UPDATE OF k" if lock else "")
    result = await session.execute(text(sql), {"id": task_id})
    return result.mappings().first()


async def ticket_tasks(session: AsyncSession, ticket_id: UUID) -> Sequence[Row]:
    result = await session.execute(
        text(_TASK + "WHERE k.ticket_id = :id ORDER BY k.done_at NULLS FIRST, k.created_at, k.id"),
        {"id": ticket_id},
    )
    return result.mappings().all()


async def open_tasks_of(session: AsyncSession, owner_id: UUID, limit: int) -> Sequence[Row]:
    """The owner's open tasks, the ones due soonest first (no due time last)."""
    result = await session.execute(
        text(
            _TASK + "WHERE k.owner_id = :m AND k.done_at IS NULL "
            "ORDER BY k.due_at NULLS LAST, k.created_at, k.id LIMIT :limit"
        ),
        {"m": owner_id, "limit": limit},
    )
    return result.mappings().all()


async def update_task(
    session: AsyncSession,
    task_id: UUID,
    *,
    text_: str,
    owner_id: UUID,
    due_at: datetime | None,
    done_at: datetime | None,
    done_by: UUID | None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_task SET text = :text, owner_id = :o, "
            "alerted_due = CASE WHEN due_at IS NOT DISTINCT FROM CAST(:due AS timestamptz) "
            "THEN alerted_due WHEN CAST(:due AS timestamptz) <= now() "
            "THEN CAST(:due AS timestamptz) END, "
            "due_at = CAST(:due AS timestamptz), done_at = :done_at, done_by = :done_by "
            "WHERE id = :id"
        ),
        {
            "id": task_id,
            "text": text_,
            "o": owner_id,
            "due": due_at,
            "done_at": done_at,
            "done_by": done_by,
        },
    )


async def overdue_tasks(session: AsyncSession, now: datetime, limit: int) -> Sequence[Row]:
    """Open tasks past their due time whose owner hasn't been told about that due time.
    Locked (SKIP LOCKED), so two workers never alert the same task."""
    result = await session.execute(
        text(
            "SELECT k.id, k.ticket_id, t.number AS ticket_number, k.text, k.owner_id, "
            "o.is_active AS owner_active FROM hd_task k JOIN hd_ticket t ON t.id = k.ticket_id "
            "JOIN member o ON o.id = k.owner_id "
            "WHERE k.done_at IS NULL AND k.due_at <= :now "
            "AND k.alerted_due IS DISTINCT FROM k.due_at "
            "ORDER BY k.due_at LIMIT :limit FOR UPDATE OF k SKIP LOCKED"
        ),
        {"now": now, "limit": limit},
    )
    return result.mappings().all()


async def mark_tasks_alerted(session: AsyncSession, task_ids: Sequence[UUID]) -> None:
    await session.execute(
        text("UPDATE hd_task SET alerted_due = due_at WHERE id = ANY(:ids)"),
        {"ids": list(task_ids)},
    )


async def move_open_work(
    session: AsyncSession, source_id: UUID, target_id: UUID
) -> tuple[list[UUID], list[UUID]]:
    """On a merge: the source's open tasks and waiting approvals go to the target.
    Done tasks and decided approvals stay as history. Returns their ids (tasks,
    approvals)."""
    tasks = await session.execute(
        text(
            "UPDATE hd_task SET ticket_id = :dst WHERE ticket_id = :src AND done_at IS NULL "
            "RETURNING id"
        ),
        {"src": source_id, "dst": target_id},
    )
    approvals = await session.execute(
        text(
            "UPDATE hd_approval SET ticket_id = :dst WHERE ticket_id = :src "
            "AND state = 'pending' RETURNING id"
        ),
        {"src": source_id, "dst": target_id},
    )
    return [r[0] for r in tasks.all()], [r[0] for r in approvals.all()]


# --- Time log (X9) ---

_TIME = (
    "SELECT l.id, l.ticket_id, l.member_id, m.name AS member_name, l.minutes, l.note, "
    "l.billable, l.logged_at FROM hd_time_log l LEFT JOIN member m ON m.id = l.member_id "
)


async def insert_time(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID,
    member_id: UUID,
    minutes: int,
    note: str | None,
    billable: bool,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_time_log (workspace_id, ticket_id, member_id, minutes, note, "
            "billable) VALUES (:ws, :t, :m, :min, :note, :billable) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "t": ticket_id,
            "m": member_id,
            "min": minutes,
            "note": note,
            "billable": billable,
        },
    )
    return UUID(str(result.scalar_one()))


async def get_time(session: AsyncSession, entry_id: UUID) -> Row | None:
    result = await session.execute(text(_TIME + "WHERE l.id = :id"), {"id": entry_id})
    return result.mappings().first()


async def ticket_time(session: AsyncSession, ticket_id: UUID) -> Sequence[Row]:
    result = await session.execute(
        text(_TIME + "WHERE l.ticket_id = :id ORDER BY l.logged_at DESC, l.id DESC"),
        {"id": ticket_id},
    )
    return result.mappings().all()


async def time_totals(session: AsyncSession, ticket_id: UUID) -> tuple[int, int]:
    result = await session.execute(
        text(
            "SELECT coalesce(sum(minutes), 0), "
            "coalesce(sum(minutes) FILTER (WHERE billable), 0) "
            "FROM hd_time_log WHERE ticket_id = :id"
        ),
        {"id": ticket_id},
    )
    total, billable = result.one()
    return int(total), int(billable)


async def delete_time(session: AsyncSession, entry_id: UUID) -> None:
    await session.execute(text("DELETE FROM hd_time_log WHERE id = :id"), {"id": entry_id})


async def update_time(
    session: AsyncSession, entry_id: UUID, *, minutes: int, note: str | None, billable: bool
) -> None:
    await session.execute(
        text(
            "UPDATE hd_time_log SET minutes = :min, note = :note, billable = :billable "
            "WHERE id = :id"
        ),
        {"id": entry_id, "min": minutes, "note": note, "billable": billable},
    )


# --- The running timer (item 24) ---

_TIMER = (
    "SELECT k.ticket_id, t.number AS ticket_number, t.subject AS ticket_subject, k.started_at, "
    "CAST(extract(epoch FROM clock_timestamp() - k.started_at) AS integer) AS elapsed_seconds "
    "FROM hd_time_timer k JOIN hd_ticket t ON t.id = k.ticket_id "
)


async def lock_timer(session: AsyncSession, member_id: UUID) -> None:
    """One start or stop per member at a time (two tabs can't both think they came first)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('cedesk.timer'), hashtext(CAST(:m AS text)))"),
        {"m": str(member_id)},
    )


async def get_timer(session: AsyncSession, member_id: UUID) -> Row | None:
    result = await session.execute(text(_TIMER + "WHERE k.member_id = :m"), {"m": member_id})
    return result.mappings().first()


async def put_timer(
    session: AsyncSession, workspace_id: UUID, *, member_id: UUID, ticket_id: UUID
) -> Row:
    await session.execute(
        text(
            "INSERT INTO hd_time_timer (workspace_id, member_id, ticket_id) "
            "VALUES (:ws, :m, :t) ON CONFLICT (workspace_id, member_id) "
            "DO UPDATE SET ticket_id = EXCLUDED.ticket_id, started_at = clock_timestamp()"
        ),
        {"ws": workspace_id, "m": member_id, "t": ticket_id},
    )
    row = await get_timer(session, member_id)
    assert row is not None
    return row


async def delete_timer(session: AsyncSession, member_id: UUID) -> None:
    await session.execute(text("DELETE FROM hd_time_timer WHERE member_id = :m"), {"m": member_id})
