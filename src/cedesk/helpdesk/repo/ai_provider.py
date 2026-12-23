"""SQL for the own AI key (own-key plan). Always inside a `workspace_session` (forced RLS)."""

from datetime import date
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

_ROW = (
    "SELECT p.workspace_id, p.provider, p.model, p.region, p.credentials_sealed, p.key_hint, "
    "p.daily_limit, p.tested_at, p.test_ok, p.test_message, p.updated_by, "
    "m.name AS updated_by_name, p.created_at, p.updated_at "
    "FROM hd_ai_provider p LEFT JOIN member m "
    "ON m.workspace_id = p.workspace_id AND m.id = p.updated_by"
)


async def provider(session: AsyncSession) -> RowMapping | None:
    result = await session.execute(text(_ROW))
    return result.mappings().first()


async def save(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    provider: str,
    model: str,
    region: str | None,
    credentials_sealed: bytes,
    key_hint: str,
    daily_limit: int,
    keep_test: bool,
    updated_by: UUID,
) -> None:
    """`keep_test`: nothing the test depends on changed, so its result still holds."""
    await session.execute(
        text(
            "INSERT INTO hd_ai_provider (workspace_id, provider, model, region, "
            "credentials_sealed, key_hint, daily_limit, updated_by) "
            "VALUES (:ws, :provider, :model, :region, :sealed, :hint, :limit, :by) "
            "ON CONFLICT (workspace_id) DO UPDATE SET provider = EXCLUDED.provider, "
            "model = EXCLUDED.model, region = EXCLUDED.region, "
            "credentials_sealed = EXCLUDED.credentials_sealed, key_hint = EXCLUDED.key_hint, "
            "daily_limit = EXCLUDED.daily_limit, updated_by = EXCLUDED.updated_by, "
            "updated_at = now(), "
            "tested_at = CASE WHEN :keep THEN hd_ai_provider.tested_at END, "
            "test_ok = CASE WHEN :keep THEN hd_ai_provider.test_ok END, "
            "test_message = CASE WHEN :keep THEN hd_ai_provider.test_message END"
        ),
        {
            "ws": workspace_id,
            "provider": provider,
            "model": model,
            "region": region,
            "sealed": credentials_sealed,
            "hint": key_hint,
            "limit": daily_limit,
            "by": updated_by,
            "keep": keep_test,
        },
    )


async def record_test(
    session: AsyncSession, *, sealed: bytes, model: str, region: str | None, ok: bool, message: str
) -> bool:
    """Keeps the result only if what was tested is still what is saved (same sealed key,
    model and region): a change made during the test isn't marked as tested."""
    result = await session.execute(
        text(
            "UPDATE hd_ai_provider SET tested_at = now(), test_ok = :ok, test_message = :msg "
            "WHERE credentials_sealed = :sealed AND model = :model "
            "AND region IS NOT DISTINCT FROM :region RETURNING 1"
        ),
        {"ok": ok, "msg": message[:300], "sealed": sealed, "model": model, "region": region},
    )
    return result.first() is not None


async def delete(session: AsyncSession) -> bool:
    result = await session.execute(text("DELETE FROM hd_ai_provider RETURNING 1"))
    return result.first() is not None


async def cevanos_connected(session: AsyncSession) -> bool:
    result = await session.execute(text("SELECT 1 FROM hd_cevanos_connection"))
    return result.first() is not None


# Usage (Phase 2): calls and tokens per UTC day


async def add_usage(
    session: AsyncSession,
    workspace_id: UUID,
    day: date,
    *,
    failed: bool,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO hd_ai_provider_usage (workspace_id, day, calls, failed, input_tokens, "
            "output_tokens) VALUES (:ws, :day, 1, :failed, :inp, :out) "
            "ON CONFLICT (workspace_id, day) DO UPDATE SET "
            "calls = hd_ai_provider_usage.calls + 1, "
            "failed = hd_ai_provider_usage.failed + EXCLUDED.failed, "
            "input_tokens = hd_ai_provider_usage.input_tokens + EXCLUDED.input_tokens, "
            "output_tokens = hd_ai_provider_usage.output_tokens + EXCLUDED.output_tokens"
        ),
        {
            "ws": workspace_id,
            "day": day,
            "failed": 1 if failed else 0,
            "inp": input_tokens or 0,
            "out": output_tokens or 0,
        },
    )


async def calls_on(session: AsyncSession, day: date) -> int:
    result = await session.execute(
        text("SELECT calls FROM hd_ai_provider_usage WHERE day = :day"), {"day": day}
    )
    found = result.scalar()
    return int(found or 0)


async def usage_since(session: AsyncSession, day: date) -> RowMapping:
    """Totals from `day` (inclusive) to today."""
    result = await session.execute(
        text(
            "SELECT coalesce(sum(calls), 0) AS calls, coalesce(sum(failed), 0) AS failed, "
            "coalesce(sum(input_tokens), 0) AS input_tokens, "
            "coalesce(sum(output_tokens), 0) AS output_tokens "
            "FROM hd_ai_provider_usage WHERE day >= :day"
        ),
        {"day": day},
    )
    return result.mappings().one()


async def exists(session: AsyncSession) -> bool:
    """An own key is saved (readable or not)."""
    result = await session.execute(text("SELECT 1 FROM hd_ai_provider"))
    return result.first() is not None
