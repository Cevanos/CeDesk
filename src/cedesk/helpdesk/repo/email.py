"""SQL for support email addresses and the outgoing email queue. Always run inside a
`workspace_session`."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_ADDRESS = (
    "SELECT id, address, name, signature, is_default, created_at, updated_at, "
    "forwarding_verified_at, ownership_proved_at, verify_sent_at, dkim_selector, "
    "dns_checked_at, dns_result, "
    "(SELECT o.status FROM hd_email_out o WHERE o.id = a.verify_email_id) "
    "    AS verify_email_status, "
    "(SELECT o.last_error FROM hd_email_out o WHERE o.id = a.verify_email_id) "
    "    AS verify_email_error, "
    # NULL: not connected to Microsoft 365; else the connection's status.
    "(SELECT c.status FROM hd_email_connection c WHERE c.address_id = a.id) "
    "    AS microsoft_status, "
    "(SELECT c.status_detail FROM hd_email_connection c WHERE c.address_id = a.id) "
    "    AS microsoft_status_detail, "
    "(SELECT c.connected_since FROM hd_email_connection c WHERE c.address_id = a.id) "
    "    AS microsoft_connected_since, "
    "(SELECT c.last_received_at FROM hd_email_connection c WHERE c.address_id = a.id) "
    "    AS microsoft_last_received_at, "
    "(SELECT c.last_polled_at FROM hd_email_connection c WHERE c.address_id = a.id) "
    "    AS microsoft_last_polled_at, "
    # The email provider it sends through: its own, else the workspace's default (an
    # enabled one); NULL: the server's own sender, as before providers existed.
    "a.provider_id, "
    "coalesce(a.provider_id, (SELECT p.id FROM hd_email_provider p "
    "    WHERE p.is_default AND p.enabled)) AS effective_provider_id "
    "FROM hd_email_address a"
)


# Support addresses


async def list_addresses(session: AsyncSession) -> Sequence[Row]:
    result = await session.execute(text(_ADDRESS + " ORDER BY is_default DESC, address"))
    return result.mappings().all()


async def get_address(session: AsyncSession, address_id: UUID) -> Row | None:
    result = await session.execute(text(_ADDRESS + " WHERE id = :id"), {"id": address_id})
    return result.mappings().first()


async def count_addresses(session: AsyncSession) -> int:
    result = await session.execute(text("SELECT count(*) FROM hd_email_address"))
    return int(result.scalar_one())


async def lock_addresses(session: AsyncSession) -> None:
    """Locks the workspace's addresses, so two changes to the default take turns."""
    await session.execute(text("SELECT id FROM hd_email_address ORDER BY id FOR UPDATE"))


async def insert_address(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    address: str,
    name: str,
    signature: str,
    is_default: bool,
) -> UUID:
    result = await session.execute(
        text(
            "INSERT INTO hd_email_address (workspace_id, address, name, signature, is_default) "
            "VALUES (:ws, :address, :name, :signature, :is_default) RETURNING id"
        ),
        {
            "ws": workspace_id,
            "address": address,
            "name": name,
            "signature": signature,
            "is_default": is_default,
        },
    )
    return UUID(str(result.scalar_one()))


async def update_address(
    session: AsyncSession, address_id: UUID, *, name: str | None, signature: str | None
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_address SET name = coalesce(:name, name), "
            "signature = coalesce(:signature, signature), updated_at = now() WHERE id = :id"
        ),
        {"id": address_id, "name": name, "signature": signature},
    )


async def set_dkim_selector(session: AsyncSession, address_id: UUID, selector: str | None) -> None:
    await session.execute(
        text("UPDATE hd_email_address SET dkim_selector = :sel, updated_at = now() WHERE id = :id"),
        {"id": address_id, "sel": selector},
    )


async def set_verify_code(
    session: AsyncSession, address_id: UUID, code_hash: str, email_id: UUID
) -> None:
    """A new forwarding check: its code (and its queued email) replace the last one's."""
    await session.execute(
        text(
            "UPDATE hd_email_address SET verify_code_hash = :h, verify_sent_at = now(), "
            "verify_email_id = :email WHERE id = :id"
        ),
        {"id": address_id, "h": code_hash, "email": email_id},
    )


async def verify_by_code(session: AsyncSession, code_hash: str, since: datetime) -> Row | None:
    """Marks the address whose check carried this code (sent after `since`) as verified;
    the code is used up. A check the server itself sent also proves the workspace reads that
    mailbox; one sent through the workspace's own provider doesn't (it saw the code)."""
    result = await session.execute(
        text(
            "UPDATE hd_email_address a SET forwarding_verified_at = now(), "
            "verify_code_hash = NULL, ownership_proved_at = coalesce(ownership_proved_at, "
            "(SELECT now() FROM hd_email_out o WHERE o.id = a.verify_email_id "
            " AND o.via = 'smtp')) "
            "WHERE verify_code_hash = :h AND verify_sent_at > :since RETURNING id, address"
        ),
        {"h": code_hash, "since": since},
    )
    return result.mappings().first()


async def save_dns(session: AsyncSession, address_id: UUID, found: Mapping[str, Any]) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_address SET dns_checked_at = now(), "
            "dns_result = CAST(:found AS jsonb) WHERE id = :id"
        ),
        {"id": address_id, "found": json.dumps(found)},
    )


async def clear_default(session: AsyncSession) -> None:
    await session.execute(
        text("UPDATE hd_email_address SET is_default = false, updated_at = now() WHERE is_default")
    )


async def make_default(session: AsyncSession, address_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_email_address SET is_default = true, updated_at = now() WHERE id = :id"),
        {"id": address_id},
    )


async def oldest_address(session: AsyncSession) -> UUID | None:
    result = await session.execute(
        text("SELECT id FROM hd_email_address ORDER BY created_at, id LIMIT 1")
    )
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


async def delete_address(session: AsyncSession, address_id: UUID) -> bool:
    result = await session.execute(
        text("DELETE FROM hd_email_address WHERE id = :id RETURNING id"), {"id": address_id}
    )
    return result.first() is not None


# What a reply needs from the ticket's emails


async def customer_emails(session: AsyncSession, ticket_id: UUID) -> tuple[Any, Any, Any]:
    """The `email` of the customer's first message, of the first one with a CC, and of the
    latest one (each None when there is none). A CC marked `cc_unproved` (see `email_in`)
    is left out: nobody knows it is the customer who added it."""
    result = await session.execute(
        text(
            "SELECT "
            "(SELECT email FROM hd_message WHERE ticket_id = :t AND kind = 'customer' "
            " AND email IS NOT NULL ORDER BY created_at, id LIMIT 1), "
            "(SELECT email FROM hd_message WHERE ticket_id = :t AND kind = 'customer' "
            " AND jsonb_array_length(CASE jsonb_typeof(email->'cc') WHEN 'array' "
            " THEN email->'cc' ELSE '[]' END) > 0 AND NOT email ? 'cc_unproved' "
            " ORDER BY created_at, id LIMIT 1), "
            "(SELECT email FROM hd_message WHERE ticket_id = :t AND kind = 'customer' "
            " AND email IS NOT NULL ORDER BY created_at DESC, id DESC LIMIT 1)"
        ),
        {"t": ticket_id},
    )
    row = result.one()
    return row[0], row[1], row[2]


async def set_message_email(
    session: AsyncSession, message_id: UUID, email: Mapping[str, Any]
) -> None:
    await session.execute(
        text("UPDATE hd_message SET email = CAST(:email AS jsonb) WHERE id = :id"),
        {"id": message_id, "email": json.dumps(dict(email))},
    )


# The queue


async def enqueue(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    ticket_id: UUID | None,
    message_id: UUID | None,
    from_address: str,
    from_name: str,
    to: Sequence[str],
    cc: Sequence[str],
    subject: str,
    body: str,
    header_message_id: str | None,
    in_reply_to: str | None,
    references: Sequence[str],
    sensitive: bool = False,
    body_html: str | None = None,
    reply_to: str | None = None,
    via: str = "smtp",
    provider_id: UUID | None = None,
    automatic: bool = False,
) -> UUID:
    """`automatic`: no person wrote it (a rule, a workflow, auto-close): it is sent marked so.
    `body_html`: an HTML part as well (ticket replies, a campaign's test email); None for
    the rest.
    `reply_to`, `via` and `provider_id`: from `route_for` (md section 5); the defaults are
    what every email did before Microsoft 365 addresses and email providers existed."""
    result = await session.execute(
        text(
            "INSERT INTO hd_email_out (workspace_id, ticket_id, message_id, from_address, "
            "from_name, to_addresses, cc_addresses, subject, body_text, header_message_id, "
            "in_reply_to, references_ids, sensitive, body_html, reply_to, via, provider_id, "
            "automatic) "
            "VALUES (:ws, :ticket, :message, :from_address, :from_name, :to, :cc, :subject, "
            ":body, :mid, :in_reply_to, :refs, :sensitive, :html, :reply_to, :via, :provider, "
            ":automatic) "
            "RETURNING id"
        ),
        {
            "ws": workspace_id,
            "ticket": ticket_id,
            "message": message_id,
            "from_address": from_address,
            "from_name": from_name,
            "to": list(to),
            "cc": list(cc),
            "subject": subject,
            "body": body,
            "mid": header_message_id,
            "in_reply_to": in_reply_to,
            "refs": list(references),
            "sensitive": sensitive,
            "html": body_html,
            "reply_to": reply_to,
            "via": via,
            "provider": provider_id,
            "automatic": automatic,
        },
    )
    return UUID(str(result.scalar_one()))


async def claim_due(
    session: AsyncSession,
    limit: int,
    lease_seconds: int,
    *,
    microsoft: bool = True,
    provider: bool | None = None,
) -> Sequence[Row]:
    """Takes up to `limit` emails that are due, counts the attempt, and pushes their next
    try `lease_seconds` ahead, so another worker (or this one after a crash) only picks them
    up again if this attempt never reports back. `microsoft=False` leaves the emails that go
    through Microsoft unclaimed. `provider`: only the ones that go through a workspace's own
    email provider (True), only the others (False), or all (None)."""
    result = await session.execute(
        text(
            "UPDATE hd_email_out o SET attempts = attempts + 1, "
            "next_attempt_at = now() + make_interval(secs => :lease) "
            "FROM (SELECT id FROM hd_email_out WHERE status = 'pending' "
            "      AND next_attempt_at <= now() "
            "      AND (:microsoft OR via IS DISTINCT FROM 'microsoft') "
            "      AND (CAST(:provider AS boolean) IS NULL "
            "           OR (via = 'provider') = CAST(:provider AS boolean)) "
            "      ORDER BY next_attempt_at, id "
            "      LIMIT :limit FOR UPDATE SKIP LOCKED) due "
            "WHERE o.id = due.id RETURNING o.*"
        ),
        {
            "limit": limit,
            "lease": lease_seconds,
            "microsoft": microsoft,
            "provider": provider,
        },
    )
    return result.mappings().all()


async def mark_sent(
    session: AsyncSession,
    email_id: UUID,
    *,
    provider_message_id: str | None = None,
    delivered_message_ids: Sequence[str] = (),
) -> None:
    """`provider_message_id`, `delivered_message_ids`: from the provider's receipt. Cut to
    what the table takes (0123's checks): the email has already gone, so storing that must
    never fail, or the worker would send it again."""
    pmid = None if provider_message_id is None else provider_message_id[:250]
    ids = [i[:998] for i in delivered_message_ids][:4]
    await session.execute(
        text(
            # A sensitive email (a reset link) has its text wiped once it is sent.
            "UPDATE hd_email_out SET status = 'sent', sent_at = now(), last_error = NULL, "
            "error_code = NULL, provider_message_id = :pmid, delivered_message_ids = :ids, "
            "body_text = CASE WHEN sensitive THEN '(removed after sending)' ELSE body_text END, "
            "body_html = CASE WHEN sensitive THEN NULL ELSE body_html END "
            "WHERE id = :id"
        ),
        {"id": email_id, "pmid": pmid, "ids": ids},
    )


async def add_delivered_ids(session: AsyncSession, message_id: UUID, ids: Sequence[str]) -> None:
    """The Message-IDs the provider gave a reply's email: a customer's answer names one of
    them (In-Reply-To), so it must find the ticket like our own id does."""
    await session.execute(
        text(
            "UPDATE hd_message SET email = jsonb_set(email, '{delivered_ids}', "
            "CAST(:ids AS jsonb)) WHERE id = :id AND email IS NOT NULL"
        ),
        {"id": message_id, "ids": json.dumps(list(ids))},
    )


async def renew_send_claim(session: AsyncSession, row: Row, seconds: int) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_email_out SET next_attempt_at = now() + make_interval(secs => :seconds) "
            "WHERE id = :id AND status = 'pending' AND attempts = :attempts RETURNING id"
        ),
        {"id": row["id"], "attempts": row["attempts"], "seconds": seconds},
    )
    return result.first() is not None


async def release_claims(session: AsyncSession, rows: Sequence[Row | Mapping[str, Any]]) -> None:
    """Gives claimed emails back untried: due again at once, and the attempt they were claimed
    with is not counted (an attempt is only used up by a try). Only the ones nobody else
    claimed since (the attempt count still matches)."""
    if not rows:
        return
    await session.execute(
        text(
            "UPDATE hd_email_out o SET attempts = o.attempts - 1, next_attempt_at = now() "
            "FROM unnest(CAST(:ids AS uuid[]), CAST(:attempts AS int[])) AS d(id, attempts) "
            "WHERE o.id = d.id AND o.attempts = d.attempts AND o.status = 'pending'"
        ),
        {"ids": [r["id"] for r in rows], "attempts": [int(r["attempts"]) for r in rows]},
    )


async def count_due_microsoft(session: AsyncSession, limit: int) -> int:
    """How many Microsoft emails are due (at most `limit`)."""
    result = await session.execute(
        text(
            "SELECT count(*) FROM (SELECT 1 FROM hd_email_out WHERE status = 'pending' "
            "AND via = 'microsoft' AND next_attempt_at <= now() LIMIT :limit) due"
        ),
        {"limit": limit},
    )
    return int(result.scalar_one())


async def record_provider_message_id(session: AsyncSession, row: Row, message_id: str) -> None:
    if message_id == row["header_message_id"]:
        return
    await session.execute(
        text("UPDATE hd_email_out SET header_message_id = :mid WHERE id = :id"),
        {"id": row["id"], "mid": message_id},
    )
    if row["message_id"] is not None:
        await session.execute(
            text(
                "UPDATE hd_message SET email = jsonb_set(email, '{message_id}', "
                "to_jsonb(CAST(:mid AS text))) WHERE id = :id AND email IS NOT NULL"
            ),
            {"id": row["message_id"], "mid": message_id},
        )
    elif row["header_message_id"] is not None and len(message_id) <= 200:
        # Side conversation messages have their own table and no hd_message id.
        await session.execute(
            text(
                "UPDATE hd_side_message SET header_message_id = :mid "
                "WHERE direction = 'out' AND header_message_id = :old "
                "AND NOT EXISTS (SELECT 1 FROM hd_side_message WHERE header_message_id = :mid)"
            ),
            {"old": row["header_message_id"], "mid": message_id},
        )


async def mark_retry(
    session: AsyncSession,
    email_id: UUID,
    error: str,
    next_attempt_at: datetime,
    *,
    code: str | None = None,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_out SET last_error = :error, next_attempt_at = :at, "
            "error_code = :code WHERE id = :id"
        ),
        {"id": email_id, "error": error[:500], "at": next_attempt_at, "code": code},
    )


async def mark_failed(
    session: AsyncSession, email_id: UUID, error: str, *, code: str | None = None
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_out SET status = 'failed', last_error = :error, error_code = :code, "
            "body_text = CASE WHEN sensitive THEN '(removed after sending)' ELSE body_text END, "
            "body_html = CASE WHEN sensitive THEN NULL ELSE body_html END "
            "WHERE id = :id"
        ),
        {"id": email_id, "error": error[:500], "code": code},
    )


async def has_due(session: AsyncSession) -> bool:
    result = await session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM hd_email_out WHERE status = 'pending' "
            "AND next_attempt_at <= now())"
        )
    )
    return bool(result.scalar_one())


# Email in


async def workspace_for_addresses(
    session: AsyncSession,
    addresses: Sequence[str],
    *,
    only: UUID | None = None,
    proven_only: bool = False,
) -> tuple[UUID, str] | None:
    """The first of `addresses` that is a support address, and its workspace. Reads the
    global directory, so it works before any workspace is known.

    A workspace that proved it owns its address comes before one that only typed it, wherever
    the addresses stand in the email. `only`: no other workspace is looked at.
    `proven_only`: an address nobody proved receives nothing (servers with open sign-up)."""
    if not addresses:
        return None
    result = await session.execute(
        text(
            "SELECT workspace_id, address, proven FROM email_address_directory "
            "WHERE address = ANY(:addresses) "
            "AND (CAST(:only AS uuid) IS NULL OR workspace_id = CAST(:only AS uuid)) "
            "AND (proven OR NOT :proven_only) "
            "ORDER BY array_position(:addresses, address)"
        ),
        {"addresses": list(addresses), "only": only, "proven_only": proven_only},
    )
    rows = result.all()
    if not rows:
        return None
    workspace = next((r[0] for r in rows if r[2]), rows[0][0])
    address = next(r[1] for r in rows if r[0] == workspace)
    return UUID(str(workspace)), str(address)


async def is_support_address(session: AsyncSession, address: str, workspace_id: UUID) -> bool:
    """A support address of this workspace, or one another workspace proved it owns. One that
    another workspace only typed doesn't count: it could be anybody's."""
    result = await session.execute(
        text(
            "SELECT 1 FROM email_address_directory WHERE address = :a "
            "AND (proven OR workspace_id = :ws)"
        ),
        {"a": address, "ws": workspace_id},
    )
    return result.first() is not None


async def email_seen(session: AsyncSession, workspace_id: UUID, message_id: str) -> bool:
    """An email with this Message-ID is already on some ticket (in or out), live or
    archived (md O3)."""
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_message WHERE workspace_id = :ws AND email IS NOT NULL "
            "AND email->>'message_id' = :mid UNION ALL SELECT 1 FROM hd_message "
            "WHERE workspace_id = :ws AND email ? 'delivered_ids' "
            "AND email->'delivered_ids' ? CAST(:mid AS text) UNION ALL SELECT 1 "
            "FROM hd_ticket_archive "
            "WHERE workspace_id = :ws AND email_ids @> ARRAY[CAST(:mid AS text)] LIMIT 1"
        ),
        {"ws": workspace_id, "mid": message_id},
    )
    return result.first() is not None


async def ticket_for_email_ids(
    session: AsyncSession, workspace_id: UUID, ids: Sequence[str]
) -> UUID | None:
    """The ticket of the first message (in `ids` order) whose Message-ID is listed."""
    if not ids:
        return None
    result = await session.execute(
        text(
            "SELECT ticket_id FROM hd_message WHERE workspace_id = :ws AND email IS NOT NULL "
            "AND email->>'message_id' = ANY(:ids) "
            "ORDER BY array_position(:ids, email->>'message_id'), created_at LIMIT 1"
        ),
        {"ws": workspace_id, "ids": list(ids)},
    )
    value = result.scalar_one_or_none()
    if value is None:
        # A reply sent by a provider that replaced our Message-ID (Amazon SES): the answer
        # names the id the provider gave it.
        result = await session.execute(
            text(
                "SELECT ticket_id FROM hd_message WHERE workspace_id = :ws "
                "AND email ? 'delivered_ids' AND email->'delivered_ids' ?| CAST(:ids AS text[]) "
                "ORDER BY created_at LIMIT 1"
            ),
            {"ws": workspace_id, "ids": list(ids)},
        )
        value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


async def ticket_for_contact_number(
    session: AsyncSession, number: int, contact_email: str
) -> UUID | None:
    """Ticket T-<number>, only if <contact_email> is its customer (their own address or
    one merged into them, plan 2.4)."""
    result = await session.execute(
        text(
            "SELECT t.id FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.number = :n AND (c.email = :e OR EXISTS (SELECT 1 FROM hd_contact_alias a "
            "WHERE a.contact_id = c.id AND a.email = :e))"
        ),
        {"n": number, "e": contact_email},
    )
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


async def reply_origin(
    session: AsyncSession, ticket_id: UUID, sources: Sequence[str]
) -> Row | None:
    """The ticket itself, or the nearest one it was split from, that has one of `sources`:
    (source, erased: this ticket's customer was erased, customer_wrote: the found ticket
    has a message from the customer)."""
    result = await session.execute(
        text(
            "WITH RECURSIVE chain (id, source, depth) AS ("
            "SELECT id, source, 0 FROM hd_ticket WHERE id = :id "
            "UNION ALL "
            "SELECT t.id, t.source, c.depth + 1 FROM chain c "
            "JOIN hd_split sp ON sp.new_ticket_id = c.id "
            "JOIN hd_ticket t ON t.id = sp.source_ticket_id WHERE c.depth < 50) "
            "SELECT c.source, "
            "EXISTS (SELECT 1 FROM hd_ticket x JOIN hd_contact k ON k.id = x.contact_id "
            "        WHERE x.id = :id AND k.erased_at IS NOT NULL) AS erased, "
            "EXISTS (SELECT 1 FROM hd_message m WHERE m.ticket_id = c.id "
            "        AND m.kind = 'customer') AS customer_wrote "
            "FROM chain c WHERE c.source = ANY(:sources) ORDER BY c.depth LIMIT 1"
        ),
        {"id": ticket_id, "sources": list(sources)},
    )
    return result.mappings().first()


async def imported_tickets_of(
    session: AsyncSession, contact_email: str, sources: Sequence[str], *, limit: int = 200
) -> Sequence[Row]:
    """The tickets an importer brought for this customer (their own address or one merged
    into them), the most recently active first: (id, subject, source, source_id)."""
    result = await session.execute(
        text(
            "SELECT t.id, t.subject, t.source, t.source_id FROM hd_ticket t "
            "JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE t.source = ANY(:sources) AND (c.email = :e OR EXISTS (SELECT 1 FROM "
            "hd_contact_alias a WHERE a.contact_id = c.id AND a.email = :e)) "
            "ORDER BY t.updated_at DESC, t.id LIMIT :limit"
        ),
        {"sources": list(sources), "e": contact_email, "limit": limit},
    )
    return result.mappings().all()


async def merged_into(session: AsyncSession, ticket_id: UUID) -> UUID | None:
    result = await session.execute(
        text("SELECT merged_into_id FROM hd_ticket WHERE id = :id"), {"id": ticket_id}
    )
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


# Failed emails (Admins)


async def failed(
    session: AsyncSession, *, before: tuple[datetime, UUID] | None, limit: int
) -> Sequence[Row]:
    """Newest first. An account email (password reset) has no ticket, and its text was
    removed when it failed."""
    at, row_id = before if before else (None, None)
    result = await session.execute(
        text(
            "SELECT e.id, e.ticket_id, t.number AS ticket_number, e.message_id, "
            "e.to_addresses, e.subject, e.attempts, e.last_error, e.sensitive, e.created_at, "
            "e.via, e.provider_id, e.error_code "
            "FROM hd_email_out e LEFT JOIN hd_ticket t ON t.id = e.ticket_id "
            "WHERE e.status = 'failed' "
            "AND (CAST(:at AS timestamptz) IS NULL "
            "     OR (e.created_at, e.id) < (CAST(:at AS timestamptz), CAST(:row AS uuid))) "
            "ORDER BY e.created_at DESC, e.id DESC LIMIT :limit"
        ),
        {"at": at, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


async def retry_failed(session: AsyncSession, email_id: UUID) -> Row | None:
    """Back in the queue, due now, tries from zero. Not an email whose text was removed."""
    result = await session.execute(
        text(
            "UPDATE hd_email_out SET status = 'pending', attempts = 0, "
            "next_attempt_at = now(), last_error = NULL, error_code = NULL "
            "WHERE id = :id AND status = 'failed' AND NOT sensitive "
            "RETURNING id, ticket_id, subject"
        ),
        {"id": email_id},
    )
    return result.mappings().first()


RETRY_MANY_LIMIT = 500


async def retry_failed_by_provider(
    session: AsyncSession, provider_id: UUID, *, reroute: bool
) -> Sequence[Row]:
    """Every failed email of one provider back in the queue (at most `RETRY_MANY_LIMIT`,
    oldest first). `reroute`: each goes through the provider its From address uses now
    (its own, else the default); one whose address uses no provider now stays on this
    one (never moved to another kind of sender)."""
    result = await session.execute(
        text(
            "WITH chosen AS (SELECT e.id FROM hd_email_out e WHERE e.status = 'failed' "
            "    AND NOT e.sensitive AND e.via = 'provider' AND e.provider_id = :p "
            "    ORDER BY e.created_at, e.id LIMIT :limit FOR UPDATE), "
            "now_through AS (SELECT c.id, (SELECT coalesce(a.provider_id, "
            "    (SELECT d.id FROM hd_email_provider d WHERE d.is_default AND d.enabled)) "
            "    FROM hd_email_address a JOIN hd_email_out o ON lower(o.from_address) = "
            "    lower(a.address) WHERE o.id = c.id AND NOT EXISTS (SELECT 1 FROM "
            "    hd_email_connection m WHERE m.address_id = a.id)) AS target FROM chosen c) "
            "UPDATE hd_email_out e SET status = 'pending', attempts = 0, "
            "next_attempt_at = now(), last_error = NULL, error_code = NULL, "
            "provider_id = CASE WHEN :reroute THEN coalesce(n.target, e.provider_id) "
            "    ELSE e.provider_id END "
            "FROM now_through n WHERE e.id = n.id "
            "RETURNING e.id, e.ticket_id, e.provider_id"
        ),
        {"p": provider_id, "reroute": reroute, "limit": RETRY_MANY_LIMIT},
    )
    return result.mappings().all()
