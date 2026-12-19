"""SQL for bounced ticket replies (whitespace batch 3, PDF item 13). Always run inside a
`workspace_session`."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_REPLY = (
    "SELECT o.id, o.ticket_id, o.message_id, o.status, o.from_address, o.from_name, "
    "o.to_addresses, o.cc_addresses, o.subject, o.body_text, o.body_html, o.header_message_id, "
    "o.in_reply_to, o.references_ids, o.reply_to, o.via, o.provider_id, o.bounced_address "
    "FROM hd_email_out o "
)


async def reply_for_bounce(session: AsyncSession, message_ids: Sequence[str]) -> Row | None:
    """The ticket reply a bounce is about: its Message-ID (lower-cased, with brackets) is
    one of `message_ids`. Locked, so two copies of one bounce are handled once."""
    tail = (
        " AND o.ticket_id IS NOT NULL AND o.message_id IS NOT NULL "
        "ORDER BY o.created_at DESC LIMIT 1 FOR UPDATE"
    )
    result = await session.execute(
        text(_REPLY + "WHERE lower(o.header_message_id) = ANY(:ids)" + tail),
        {"ids": list(message_ids)},
    )
    found = result.mappings().first()
    if found is None:
        # Sent by a provider that gave it its own Message-ID (Amazon SES): the bounce names
        # that one. Stored lower-case; its own index (0125).
        result = await session.execute(
            text(
                _REPLY + "WHERE cardinality(o.delivered_message_ids) > 0 "
                "AND o.delivered_message_ids && CAST(:ids AS text[])" + tail
            ),
            {"ids": list(message_ids)},
        )
        found = result.mappings().first()
    return found


async def mark_bounced(
    session: AsyncSession, email_id: UUID, *, address: str, status: str, reason: str
) -> bool:
    """False when it was marked already (a second copy of the bounce)."""
    result = await session.execute(
        text(
            "UPDATE hd_email_out SET status = 'bounced', bounced_at = now(), "
            "bounced_address = :address, bounce_status = :status, bounce_reason = :reason "
            "WHERE id = :id AND status <> 'bounced' RETURNING id"
        ),
        {"id": email_id, "address": address, "status": status or None, "reason": reason or None},
    )
    return result.first() is not None


async def latest_for_message(session: AsyncSession, message_id: UUID) -> Row | None:
    """The newest email sent for one reply message (a resend adds a newer one)."""
    result = await session.execute(
        text(_REPLY + "WHERE o.message_id = :id ORDER BY o.created_at DESC LIMIT 1"),
        {"id": message_id},
    )
    return result.mappings().first()


async def point_message_at(
    session: AsyncSession, message_id: UUID, header_message_id: str, to: Sequence[str]
) -> None:
    """The reply's stored email headers now name the resent copy, so the customer's answer
    to it threads back to the ticket."""
    await session.execute(
        text(
            "UPDATE hd_message SET email = jsonb_set(jsonb_set(coalesce(email, '{}'), "
            "'{message_id}', to_jsonb(CAST(:mid AS text))), '{to}', to_jsonb(CAST(:to AS text[]))) "
            "WHERE id = :id"
        ),
        {"id": message_id, "mid": header_message_id, "to": list(to)},
    )


def copy_values(row: Row) -> dict[str, Any]:
    """The parts of a sent reply a resend repeats as they were."""
    return {
        "from_address": row["from_address"],
        "from_name": row["from_name"],
        "subject": row["subject"],
        "body": row["body_text"],
        "body_html": row["body_html"],
        "in_reply_to": row["in_reply_to"],
        "references": list(row["references_ids"] or []),
        "reply_to": row["reply_to"],
        "via": row["via"],
        "provider_id": row["provider_id"],
    }
