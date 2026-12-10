"""SQL for duplicates and merge across languages (AI-native plan Feature 13). Always run
inside a `workspace_session`."""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain.duplicates import Check

Row = RowMapping


# Duplicate checks ------------------------------------------------------------------------


async def checks(
    session: AsyncSession, keys: Sequence[tuple[UUID, UUID, str]]
) -> dict[tuple[UUID, UUID], Row]:
    """The stored check for each (ticket_a, ticket_b, input_hash), by pair."""
    if not keys:
        return {}
    result = await session.execute(
        text(
            "SELECT c.id, c.ticket_a, c.ticket_b, c.state, c.same_problem, c.confidence, "
            "c.reason, c.languages, c.checked_at FROM hd_ai_duplicate_check c "
            "JOIN unnest(CAST(:a AS uuid[]), CAST(:b AS uuid[]), CAST(:h AS text[])) "
            "AS k(a, b, h) ON c.ticket_a = k.a AND c.ticket_b = k.b AND c.input_hash = k.h"
        ),
        {"a": [k[0] for k in keys], "b": [k[1] for k in keys], "h": [k[2] for k in keys]},
    )
    return {(r["ticket_a"], r["ticket_b"]): r for r in result.mappings().all()}


async def add_check(
    session: AsyncSession,
    workspace_id: UUID,
    a: UUID,
    b: UUID,
    input_hash: str,
    body: Mapping[str, Any],
    *,
    again: bool = False,
) -> UUID | None:
    """A waiting check for the pair; None when one with this hash exists (and `again` is
    False). `again` asks a stored one again ("ask again now")."""
    result = await session.execute(
        text(
            "INSERT INTO hd_ai_duplicate_check (workspace_id, ticket_a, ticket_b, input_hash, "
            "body) VALUES (:ws, :a, :b, :h, CAST(:body AS jsonb)) "
            "ON CONFLICT (workspace_id, ticket_a, ticket_b, input_hash) DO UPDATE SET "
            "state = 'waiting', body = EXCLUDED.body, same_problem = NULL, confidence = NULL, "
            "reason = NULL, languages = NULL, error = NULL, checked_at = NULL "
            "WHERE CAST(:again AS boolean) AND hd_ai_duplicate_check.state <> 'waiting' "
            "RETURNING id"
        ),
        {
            "ws": workspace_id,
            "a": a,
            "b": b,
            "h": input_hash,
            "body": json.dumps(body),
            "again": again,
        },
    )
    found = result.scalar_one_or_none()
    return UUID(str(found)) if found is not None else None


async def check_by_id(session: AsyncSession, check_id: UUID) -> Row | None:
    result = await session.execute(
        text("SELECT * FROM hd_ai_duplicate_check WHERE id = :id"), {"id": check_id}
    )
    return result.mappings().first()


async def save_check(
    session: AsyncSession, check_id: UUID, check: Check, *, action_id: UUID, now: datetime
) -> None:
    """The answer; what was sent is dropped (the hash stays, so it isn't asked again)."""
    await session.execute(
        text(
            "UPDATE hd_ai_duplicate_check SET state = 'done', same_problem = :same, "
            "confidence = :conf, reason = :reason, languages = CAST(:langs AS text[]), "
            "ai_action_id = :action, error = NULL, body = '{}', checked_at = :now WHERE id = :id"
        ),
        {
            "id": check_id,
            "same": check.same_problem,
            "conf": check.confidence,
            "reason": check.reason,
            "langs": list(check.languages),
            "action": action_id,
            "now": now,
        },
    )


async def fail_check(session: AsyncSession, check_id: UUID, error: str, now: datetime) -> None:
    await session.execute(
        text(
            "UPDATE hd_ai_duplicate_check SET state = 'failed', error = :error, body = '{}', "
            "checked_at = :now WHERE id = :id"
        ),
        {"id": check_id, "error": error[:300], "now": now},
    )


async def dismissed(session: AsyncSession, a: UUID, b: UUID) -> bool:
    result = await session.execute(
        text("SELECT 1 FROM hd_duplicate_dismissal WHERE ticket_a = :a AND ticket_b = :b"),
        {"a": a, "b": b},
    )
    return result.first() is not None


async def customer_texts(session: AsyncSession, ticket_ids: Sequence[UUID]) -> dict[UUID, Row]:
    """Each ticket's first and newest customer message (one row when it has only one)."""
    result = await session.execute(
        text(
            "SELECT t.id, t.subject, t.language, t.status, t.merged_into_id, "
            "c.erased_at AS contact_erased_at, "
            "(SELECT m.body FROM hd_message m WHERE m.ticket_id = t.id AND m.kind = 'customer' "
            " ORDER BY m.created_at, m.id LIMIT 1) AS first_text, "
            "(SELECT m.id FROM hd_message m WHERE m.ticket_id = t.id AND m.kind = 'customer' "
            " ORDER BY m.created_at, m.id LIMIT 1) AS first_id, "
            "(SELECT m.body FROM hd_message m WHERE m.ticket_id = t.id AND m.kind = 'customer' "
            " ORDER BY m.created_at DESC, m.id DESC LIMIT 1) AS last_text, "
            "(SELECT m.id FROM hd_message m WHERE m.ticket_id = t.id AND m.kind = 'customer' "
            " ORDER BY m.created_at DESC, m.id DESC LIMIT 1) AS last_id "
            "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id WHERE t.id = ANY(:ids)"
        ),
        {"ids": list(ticket_ids)},
    )
    return {r["id"]: r for r in result.mappings().all()}


async def other_language_tickets(session: AsyncSession, ticket_id: UUID, days: int) -> bool:
    """Whether the customer has another open ticket in another (or an unknown) language,
    not merged, not dismissed with this one: worth a background check."""
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_ticket t JOIN hd_ticket me ON me.id = :id "
            "JOIN hd_contact c ON c.id = me.contact_id AND c.erased_at IS NULL "
            "WHERE t.contact_id = me.contact_id AND t.id <> me.id "
            "AND t.status IN ('open', 'pending') AND t.merged_into_id IS NULL "
            "AND t.created_at >= now() - make_interval(days => :days) "
            "AND (t.language IS NULL OR me.language IS NULL "
            "     OR split_part(t.language, '-', 1) <> split_part(me.language, '-', 1)) "
            "LIMIT 1"
        ),
        {"id": ticket_id, "days": days},
    )
    return result.first() is not None


# Translations ----------------------------------------------------------------------------


async def team_language(session: AsyncSession) -> str:
    result = await session.execute(text("SELECT team_language FROM hd_ai_settings"))
    found = result.scalar_one_or_none()
    return str(found) if found else "en"


async def save_team_language(
    session: AsyncSession, workspace_id: UUID, language: str, by: UUID | None
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_settings (workspace_id, team_language, updated_by) "
            "VALUES (:ws, :lang, :by) ON CONFLICT (workspace_id) DO UPDATE SET "
            "team_language = EXCLUDED.team_language, updated_by = EXCLUDED.updated_by, "
            "updated_at = now()"
        ),
        {"ws": workspace_id, "lang": language, "by": by},
    )


async def message(session: AsyncSession, message_id: UUID) -> Row | None:
    result = await session.execute(
        text("SELECT id, ticket_id, kind, body FROM hd_message WHERE id = :id"),
        {"id": message_id},
    )
    return result.mappings().first()


async def translation(session: AsyncSession, message_id: UUID, language: str) -> Row | None:
    result = await session.execute(
        text(
            "SELECT language, text, source_language FROM hd_message_translation "
            "WHERE message_id = :id AND language = :lang"
        ),
        {"id": message_id, "lang": language},
    )
    return result.mappings().first()


async def save_translation(
    session: AsyncSession,
    workspace_id: UUID,
    message_id: UUID,
    *,
    language: str,
    text_: str,
    source: str | None,
    action_id: UUID | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_message_translation (workspace_id, message_id, language, text, "
            "source_language, ai_action_id) VALUES (:ws, :id, :lang, :text, :src, :action) "
            "ON CONFLICT (workspace_id, message_id, language) DO UPDATE SET "
            "text = EXCLUDED.text, source_language = EXCLUDED.source_language, "
            "ai_action_id = EXCLUDED.ai_action_id, created_at = now()"
        ),
        {
            "ws": workspace_id,
            "id": message_id,
            "lang": language,
            "text": text_[:20000],
            "src": source,
            "action": action_id,
        },
    )


async def merge_by_id(session: AsyncSession, merge_id: UUID) -> Row | None:
    result = await session.execute(
        text(
            "SELECT id, source_id, target_id, copied_message_ids, undone_at FROM hd_merge "
            "WHERE id = :id"
        ),
        {"id": merge_id},
    )
    return result.mappings().first()


async def untranslated_customer_copies(
    session: AsyncSession, message_ids: Sequence[UUID], language: str, limit: int
) -> Sequence[Row]:
    """The customer messages among a merge's copies with no translation into `language`
    yet, oldest first."""
    result = await session.execute(
        text(
            "SELECT m.id, m.body FROM hd_message m WHERE m.id = ANY(:ids) "
            "AND m.kind = 'customer' AND NOT EXISTS (SELECT 1 FROM hd_message_translation tr "
            "WHERE tr.message_id = m.id AND tr.language = :lang) "
            "ORDER BY m.created_at, m.id LIMIT :limit"
        ),
        {"ids": list(message_ids), "lang": language, "limit": limit},
    )
    return result.mappings().all()


async def ticket_languages(
    session: AsyncSession, a: UUID, b: UUID
) -> tuple[str | None, str | None]:
    result = await session.execute(
        text("SELECT id, language FROM hd_ticket WHERE id = ANY(:ids)"), {"ids": [a, b]}
    )
    found = {r["id"]: r["language"] for r in result.mappings().all()}
    return found.get(a), found.get(b)


async def set_ticket_language(session: AsyncSession, ticket_id: UUID, language: str) -> None:
    await session.execute(
        text("UPDATE hd_ticket SET language = :lang, updated_at = now() WHERE id = :id"),
        {"id": ticket_id, "lang": language},
    )


async def fill_unknown_language(session: AsyncSession, ticket_id: UUID, language: str) -> None:
    """Rule 10: Cevanos's language fills a ticket's unknown one, never replaces it."""
    await session.execute(
        text("UPDATE hd_ticket SET language = :lang WHERE id = :id AND language IS NULL"),
        {"id": ticket_id, "lang": language},
    )
