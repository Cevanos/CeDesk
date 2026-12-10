"""SQL for companies. Run inside a workspace session."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncSession

from cedesk.helpdesk.domain import companies as rules

Row = RowMapping

_SELECT = """
SELECT co.id, co.name, lower(co.name) AS sort_key,
       count(c.id) FILTER (WHERE c.erased_at IS NULL) AS member_count,
       co.created_at, co.updated_at
FROM hd_company co
LEFT JOIN hd_contact c ON c.company_id = co.id
"""


async def list_companies(
    session: AsyncSession,
    *,
    q_like: str | None,
    after: tuple[str, UUID] | None,
    limit: int,
) -> Sequence[Row]:
    name, row_id = after if after else (None, None)
    result = await session.execute(
        text(
            _SELECT
            + "WHERE (CAST(:q AS text) IS NULL OR co.name ILIKE CAST(:q AS text) ESCAPE '!') "
            "GROUP BY co.id "
            "HAVING (CAST(:after AS text) IS NULL OR (lower(co.name), co.id) > "
            "(CAST(:after AS text), CAST(:row AS uuid))) "
            "ORDER BY lower(co.name), co.id LIMIT :limit"
        ),
        {"q": q_like, "after": name, "row": row_id, "limit": limit},
    )
    return result.mappings().all()


async def get(session: AsyncSession, company_id: UUID) -> Row | None:
    result = await session.execute(
        text(_SELECT + "WHERE co.id = :id GROUP BY co.id"), {"id": company_id}
    )
    return result.mappings().first()


async def count(session: AsyncSession) -> int:
    result = await session.execute(text("SELECT count(*) FROM hd_company"))
    return int(result.scalar_one())


async def insert(session: AsyncSession, workspace_id: UUID, name: str) -> UUID:
    result = await session.execute(
        text("INSERT INTO hd_company (workspace_id, name) VALUES (:ws, :name) RETURNING id"),
        {"ws": workspace_id, "name": name},
    )
    return UUID(str(result.scalar_one()))


# "The same company name" ignores case and collapses runs of spaces, tabs, line breaks and
# no-break spaces on both sides, so a name saved before names were tidied still matches.
_SPACES = r"[ \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"
_KEY = f"lower(btrim(regexp_replace(name, '{_SPACES}', ' ', 'g')))"
_FIND = text(
    f"SELECT id FROM hd_company WHERE {_KEY} = lower(:name) "  # noqa: S608
    "ORDER BY created_at, id LIMIT 1"
)


async def find_by_name(session: AsyncSession, name: str) -> UUID | None:
    found = (await session.execute(_FIND, {"name": rules.tidy(name)})).scalar_one_or_none()
    return UUID(str(found)) if found is not None else None


async def lock_names(session: AsyncSession, workspace_id: UUID) -> None:
    """Held to the end of the transaction: one writer at a time checks the limit and adds."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('hd_company:' || :ws))"),
        {"ws": str(workspace_id)},
    )


async def ensure(session: AsyncSession, workspace_id: UUID, name: str, *, cap: int) -> UUID | None:
    """The company of this name, made when new; None for a blank name or a full workspace."""
    name = rules.tidy(name)
    if not name:
        return None
    found = await find_by_name(session, name)
    if found is not None:
        return found
    await lock_names(session, workspace_id)
    found = await find_by_name(session, name)
    if found is None and await count(session) < cap:
        await session.execute(
            text(
                "INSERT INTO hd_company (workspace_id, name) VALUES (:ws, :name) "
                "ON CONFLICT (workspace_id, lower(name)) DO NOTHING"
            ),
            {"ws": workspace_id, "name": name},
        )
        found = await find_by_name(session, name)
    return found


async def rename(session: AsyncSession, company_id: UUID, name: str) -> None:
    await session.execute(
        text("UPDATE hd_company SET name = :name, updated_at = now() WHERE id = :id"),
        {"id": company_id, "name": name},
    )


async def delete(session: AsyncSession, company_id: UUID) -> int:
    result = await session.execute(
        text("UPDATE hd_contact SET company_id = NULL WHERE company_id = :id"), {"id": company_id}
    )
    members = int(getattr(result, "rowcount", 0) or 0)
    await session.execute(text("DELETE FROM hd_company WHERE id = :id"), {"id": company_id})
    return members


async def ticket_counts(
    session: AsyncSession, company_id: UUID, visible_team: UUID | None
) -> tuple[int, int]:
    result = await session.execute(
        text(
            "SELECT count(*) FILTER (WHERE t.status <> 'resolved'), count(*) "
            "FROM hd_ticket t JOIN hd_contact c ON c.id = t.contact_id "
            "WHERE c.company_id = :id "
            "AND (CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid))"
        ),
        {"id": company_id, "vt": visible_team},
    )
    row = result.one()
    return int(row[0]), int(row[1])


async def members(
    session: AsyncSession,
    company_id: UUID,
    *,
    after: UUID | None,
    limit: int,
    visible_team: UUID | None,
) -> Sequence[Row]:
    """The members, with ticket numbers counted only over tickets the caller may see."""
    vt = "(CAST(:vt AS uuid) IS NULL OR t.team_id = CAST(:vt AS uuid))"
    result = await session.execute(
        text(
            "SELECT c.id, c.name, c.email, c.phone, c.company_id, "  # noqa: S608
            "jsonb_build_object('id', co.id, 'name', co.name) AS company, c.vip, "
            "c.customer_since, c.created_at, c.attributes, "
            f"(SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id AND {vt}) "
            "AS ticket_count, "
            "(SELECT count(*) FROM hd_ticket t WHERE t.contact_id = c.id "
            f" AND t.status <> 'resolved' AND {vt}) AS open_ticket_count, "
            "greatest(c.created_at, (SELECT max(t.updated_at) FROM hd_ticket t "
            f" WHERE t.contact_id = c.id AND {vt})) AS last_activity_at, "
            "ARRAY(SELECT a.email FROM hd_contact_alias a WHERE a.contact_id = c.id "
            " ORDER BY a.email) AS other_emails "
            "FROM hd_contact c JOIN hd_company co ON co.id = c.company_id "
            "WHERE c.company_id = :id AND c.erased_at IS NULL "
            "AND (CAST(:after AS uuid) IS NULL OR c.id > CAST(:after AS uuid)) "
            "ORDER BY c.id LIMIT :limit"
        ),
        {"id": company_id, "after": after, "limit": limit, "vt": visible_team},
    )
    return result.mappings().all()


async def contacts_for_link(session: AsyncSession, contact_ids: Sequence[UUID]) -> Sequence[Row]:
    result = await session.execute(
        text("SELECT id, erased_at FROM hd_contact WHERE id = ANY(:ids) FOR UPDATE"),
        {"ids": list(contact_ids)},
    )
    return result.mappings().all()


async def link(session: AsyncSession, company_id: UUID, contact_ids: Sequence[UUID]) -> int:
    result = await session.execute(
        text(
            "UPDATE hd_contact SET company_id = :company, updated_at = now() WHERE id = ANY(:ids)"
        ),
        {"company": company_id, "ids": list(contact_ids)},
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def can_take_company(session: AsyncSession, contact_id: UUID) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM hd_contact WHERE id = :id AND company_id IS NULL AND erased_at IS NULL"
        ),
        {"id": contact_id},
    )
    return result.first() is not None


async def link_if_none(session: AsyncSession, company_id: UUID, contact_id: UUID) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_contact SET company_id = :company, updated_at = now() "
            "WHERE id = :id AND company_id IS NULL AND erased_at IS NULL RETURNING id"
        ),
        {"company": company_id, "id": contact_id},
    )
    return result.first() is not None


async def unlink(session: AsyncSession, company_id: UUID, contact_id: UUID) -> bool:
    result = await session.execute(
        text(
            "UPDATE hd_contact SET company_id = NULL, updated_at = now() "
            "WHERE id = :contact AND company_id = :company RETURNING id"
        ),
        {"company": company_id, "contact": contact_id},
    )
    return result.first() is not None
