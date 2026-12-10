"""SQL for a workspace's email providers (email provider plan). Always run inside a
`workspace_session`, except `workspace_of` (the global directory, for webhooks) and the
worker's IMAP claim, which goes workspace by workspace."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

Row = RowMapping

_PROVIDER = (
    "SELECT p.*, "
    "(SELECT count(*) FROM hd_email_address a WHERE a.provider_id = p.id) AS address_count "
    "FROM hd_email_provider p"
)


async def list_providers(session: AsyncSession) -> Sequence[Row]:
    result = await session.execute(text(_PROVIDER + " ORDER BY p.is_default DESC, p.name, p.id"))
    return result.mappings().all()


async def get_provider(
    session: AsyncSession, provider_id: UUID, *, lock: bool = False
) -> Row | None:
    result = await session.execute(
        text(_PROVIDER + " WHERE p.id = :id" + (" FOR UPDATE OF p" if lock else "")),
        {"id": provider_id},
    )
    return result.mappings().first()


async def count_providers(session: AsyncSession) -> int:
    result = await session.execute(text("SELECT count(*) FROM hd_email_provider"))
    return int(result.scalar_one())


async def insert_provider(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    provider_id: UUID,
    kind: str,
    name: str,
    config: Mapping[str, Any],
    secret_sealed: bytes | None,
    secret_hint: str | None,
    inbound_mode: str,
    inbound_config: Mapping[str, Any],
    inbound_secret_sealed: bytes | None,
    inbound_secret_hint: str | None,
    inbound_token_hash: str | None,
    created_by: UUID | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_email_provider (id, workspace_id, kind, name, config, secret_sealed, "
            "secret_hint, inbound_mode, inbound_config, inbound_secret_sealed, "
            "inbound_secret_hint, inbound_token_hash, created_by) VALUES (:id, :ws, :kind, "
            ":name, CAST(:config AS jsonb), :secret, :hint, :mode, CAST(:inbound AS jsonb), "
            ":in_secret, :in_hint, :token, :by)"
        ),
        {
            "id": provider_id, "ws": workspace_id, "kind": kind, "name": name,
            "config": json.dumps(dict(config)), "secret": secret_sealed, "hint": secret_hint,
            "mode": inbound_mode, "inbound": json.dumps(dict(inbound_config)),
            "in_secret": inbound_secret_sealed, "in_hint": inbound_secret_hint,
            "token": inbound_token_hash, "by": created_by,
        },
    )  # fmt: skip


_COLUMNS = frozenset({
    "name", "enabled", "config", "secret_sealed", "secret_hint", "inbound_mode",
    "inbound_config", "inbound_secret_sealed", "inbound_secret_hint", "inbound_token_hash",
    "status", "status_code", "status_detail", "capabilities", "imap_uidvalidity",
    "imap_last_uid",
})  # fmt: skip
_JSON = frozenset({"config", "inbound_config", "capabilities"})


async def update_provider(
    session: AsyncSession, provider_id: UUID, values: Mapping[str, Any]
) -> None:
    """Sets the given columns (names from a fixed list) and `updated_at`."""
    unknown = set(values) - _COLUMNS
    if unknown:
        raise ValueError(f"not a provider column: {sorted(unknown)}")
    if not values:
        return
    sets = ", ".join(f"{k} = CAST(:{k} AS jsonb)" if k in _JSON else f"{k} = :{k}" for k in values)
    params = {k: json.dumps(v) if k in _JSON else v for k, v in values.items()}
    await session.execute(
        text(f"UPDATE hd_email_provider SET {sets}, updated_at = now() WHERE id = :id"),  # noqa: S608
        {**params, "id": provider_id},
    )


async def set_status(
    session: AsyncSession,
    provider_id: UUID,
    status: str,
    *,
    code: str | None,
    detail: str | None,
    tested: bool = False,
    sent: bool = False,
    capabilities: Mapping[str, Any] | None = None,
) -> None:
    """The provider's health; doesn't touch `updated_at` (that marks a change by a person,
    which the worker's sender cache watches)."""
    await session.execute(
        text(
            "UPDATE hd_email_provider SET status = :status, status_code = :code, "
            "status_detail = :detail, "
            "last_tested_at = CASE WHEN :tested THEN now() ELSE last_tested_at END, "
            "last_sent_at = CASE WHEN :sent THEN now() ELSE last_sent_at END, "
            "last_error_at = CASE WHEN :status = 'error' THEN now() ELSE last_error_at END, "
            "capabilities = coalesce(CAST(:caps AS jsonb), capabilities) WHERE id = :id"
        ),
        {
            "id": provider_id, "status": status, "code": code,
            "detail": None if detail is None else detail[:300], "tested": tested,
            "sent": sent, "caps": None if capabilities is None else json.dumps(dict(capabilities)),
        },
    )  # fmt: skip


async def mark_sent_ok(session: AsyncSession, provider_id: UUID) -> None:
    """A send worked: the provider works (an `error` from a past failure clears)."""
    await session.execute(
        text(
            "UPDATE hd_email_provider SET last_sent_at = now(), "
            "status = CASE WHEN status = 'error' THEN 'active' ELSE status END, "
            "status_code = CASE WHEN status = 'error' THEN NULL ELSE status_code END, "
            "status_detail = CASE WHEN status = 'error' THEN NULL ELSE status_detail END "
            "WHERE id = :id"
        ),
        {"id": provider_id},
    )


async def on_default(session: AsyncSession) -> int:
    """Support addresses that send through the default provider (no provider of their own,
    not Microsoft 365): without a default they would go back to the server's own sender."""
    result = await session.execute(
        text(
            "SELECT count(*) FROM hd_email_address a WHERE a.provider_id IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM hd_email_connection c WHERE c.address_id = a.id)"
        )
    )
    return int(result.scalar_one())


async def clear_default(session: AsyncSession) -> None:
    await session.execute(text("UPDATE hd_email_provider SET is_default = false WHERE is_default"))


async def make_default(session: AsyncSession, provider_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_email_provider SET is_default = true WHERE id = :id"), {"id": provider_id}
    )


async def waiting_emails(session: AsyncSession, provider_id: UUID) -> int:
    """Emails queued for the provider. (A failed one keeps its row; once the provider is
    deleted, sending it again fails at once: "the email provider was deleted".)"""
    result = await session.execute(
        text("SELECT count(*) FROM hd_email_out WHERE provider_id = :id AND status = 'pending'"),
        {"id": provider_id},
    )
    return int(result.scalar_one())


async def delete_provider(session: AsyncSession, provider_id: UUID) -> bool:
    result = await session.execute(
        text("DELETE FROM hd_email_provider WHERE id = :id RETURNING id"), {"id": provider_id}
    )
    return result.first() is not None


async def set_address_provider(
    session: AsyncSession, address_id: UUID, provider_id: UUID | None
) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_email_address SET provider_id = :p, updated_at = now() "
            "WHERE id = :id RETURNING id"
        ),
        {"id": address_id, "p": provider_id},
    )
    return result.first() is not None


async def sender_addresses(session: AsyncSession, provider_id: UUID, is_default: bool) -> list[str]:
    """The support addresses that send through the provider (its own; every address without
    one when it is the default; never a Microsoft 365 one)."""
    result = await session.execute(
        text(
            "SELECT a.address FROM hd_email_address a "
            "WHERE (a.provider_id = :id OR (:default AND a.provider_id IS NULL)) "
            "AND NOT EXISTS (SELECT 1 FROM hd_email_connection c WHERE c.address_id = a.id) "
            "ORDER BY 1"
        ),
        {"id": provider_id, "default": is_default},
    )
    return [str(r[0]) for r in result.all()]


# Webhooks (no sign-in: the directory says which workspace)


async def workspace_of(session: AsyncSession, provider_id: UUID) -> UUID | None:
    result = await session.execute(
        text("SELECT workspace_id FROM email_provider_directory WHERE provider_id = :id"),
        {"id": provider_id},
    )
    value = result.scalar_one_or_none()
    return None if value is None else UUID(str(value))


async def mark_received(session: AsyncSession, provider_id: UUID) -> None:
    await session.execute(
        text("UPDATE hd_email_provider SET last_received_at = now() WHERE id = :id"),
        {"id": provider_id},
    )


async def email_for_provider_id(
    session: AsyncSession, provider_id: UUID, provider_message_id: str
) -> Row | None:
    result = await session.execute(
        text(
            "SELECT id, header_message_id, delivered_message_ids FROM hd_email_out "
            "WHERE provider_id = :p AND provider_message_id = :m LIMIT 1"
        ),
        {"p": provider_id, "m": provider_message_id},
    )
    return result.mappings().first()


async def email_for_message_ids(
    session: AsyncSession, provider_id: UUID, message_ids: Sequence[str]
) -> Row | None:
    """A provider's email by the Message-ID its event names (ours, or the one it gave)."""
    ids = [i.lower() for i in message_ids if i]
    if not ids:
        return None
    result = await session.execute(
        text(
            "SELECT id, header_message_id, delivered_message_ids FROM hd_email_out "
            "WHERE provider_id = :p AND (lower(header_message_id) = ANY(:ids) "
            "OR (cardinality(delivered_message_ids) > 0 "
            "    AND delivered_message_ids && CAST(:ids AS text[]))) "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"p": provider_id, "ids": ids},
    )
    return result.mappings().first()


async def email_for_any_provider_id(session: AsyncSession, provider_message_id: str) -> Row | None:
    """Like `email_for_provider_id`, for a sent email whose provider row has gone."""
    result = await session.execute(
        text(
            "SELECT id, header_message_id, delivered_message_ids FROM hd_email_out "
            "WHERE provider_message_id = :m ORDER BY created_at DESC LIMIT 1"
        ),
        {"m": provider_message_id},
    )
    return result.mappings().first()


async def add_event(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    provider_id: UUID,
    provider_event_id: str,
    email_out_id: UUID | None,
    kind: str,
    recipient_hash: str | None,
    occurred_at: datetime,
) -> bool:
    """False when the provider sent this event before."""
    result = await session.execute(
        text(
            "INSERT INTO hd_email_event (workspace_id, provider_id, provider_event_id, "
            "email_out_id, kind, recipient_hash, occurred_at) VALUES (:ws, :p, :e, :o, :k, "
            ":r, :at) ON CONFLICT (provider_id, provider_event_id) DO NOTHING RETURNING id"
        ),
        {
            "ws": workspace_id, "p": provider_id, "e": provider_event_id[:250],
            "o": email_out_id, "k": kind, "r": recipient_hash, "at": occurred_at,
        },
    )  # fmt: skip
    return result.first() is not None


# The IMAP poller


async def claim_imap(session: AsyncSession, lease_seconds: int) -> Sequence[Row]:
    """This workspace's IMAP providers that are due, leased so only one worker reads each."""
    result = await session.execute(
        text(
            "UPDATE hd_email_provider p SET claimed_until = now() + make_interval(secs => :lease) "
            "FROM (SELECT id FROM hd_email_provider WHERE inbound_mode = 'imap' AND enabled "
            "      AND next_poll_at <= now() "
            "      AND (claimed_until IS NULL OR claimed_until < now()) "
            "      FOR UPDATE SKIP LOCKED) due WHERE p.id = due.id RETURNING p.*"
        ),
        {"lease": lease_seconds},
    )
    return result.mappings().all()


async def imap_done(
    session: AsyncSession,
    provider_id: UUID,
    *,
    uidvalidity: int | None,
    last_uid: int | None,
    next_seconds: int,
    failed: bool,
    received: bool,
) -> None:
    await session.execute(
        text(
            "UPDATE hd_email_provider SET claimed_until = NULL, "
            "next_poll_at = now() + make_interval(secs => :next), "
            "poll_failures = CASE WHEN :failed THEN poll_failures + 1 ELSE 0 END, "
            "imap_uidvalidity = coalesce(:v, imap_uidvalidity), "
            "imap_last_uid = coalesce(:u, imap_last_uid), "
            "last_received_at = CASE WHEN :received THEN now() ELSE last_received_at END "
            "WHERE id = :id"
        ),
        {
            "id": provider_id,
            "v": uidvalidity,
            "u": last_uid,
            "next": next_seconds,
            "failed": failed,
            "received": received,
        },
    )


async def prune_events(session: AsyncSession, before: datetime) -> int:
    """Delivery events received before then (their effect, a bounce on a ticket, stays)."""
    result = await session.execute(
        text("DELETE FROM hd_email_event WHERE received_at < :before"), {"before": before}
    )
    return int(getattr(result, "rowcount", 0) or 0)
