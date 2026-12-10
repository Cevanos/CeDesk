"""A customer's employer is their company; the free organisation text moves into companies.

Before the column goes, every contact with no company but with organisation text is linked to
the company of that name, made when missing. "The same name" ignores case and collapses runs
of spaces, tabs, line breaks and no-break spaces, as `repo.companies.ensure` does. Companies
made here are not held to the workspace's company limit: keeping the data wins.

Revision ID: 0124
Revises: 0123
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0124"
down_revision: str | None = "0123"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SPACES = r"[ \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"


def _clean(column: str) -> str:
    return f"btrim(left(btrim(regexp_replace({column}, '{_SPACES}', ' ', 'g')), 200))"


_UNLINKED = (
    "c.company_id IS NULL AND c.erased_at IS NULL AND c.organization IS NOT NULL "
    f"AND {_clean('c.organization')} <> ''"
)

_LINK = (
    "UPDATE hd_contact c SET company_id = co.id, updated_at = now() FROM hd_company co "  # noqa: S608
    f"WHERE {_UNLINKED} AND co.workspace_id = c.workspace_id "
    f"AND lower({_clean('co.name')}) = lower({_clean('c.organization')})"
)

_MAKE = (
    "INSERT INTO hd_company (workspace_id, name) "  # noqa: S608
    f"SELECT DISTINCT ON (c.workspace_id, lower({_clean('c.organization')})) "
    f"c.workspace_id, {_clean('c.organization')} FROM hd_contact c WHERE {_UNLINKED} "
    f"ORDER BY c.workspace_id, lower({_clean('c.organization')}), c.created_at, c.id "
    "ON CONFLICT (workspace_id, lower(name)) DO NOTHING"
)


def upgrade() -> None:
    op.execute("ALTER TABLE hd_contact NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_company NO FORCE ROW LEVEL SECURITY")
    op.execute(_LINK)  # first to the companies that exist, even when spelled with other spaces
    op.execute(_MAKE)
    op.execute(_LINK)
    op.execute("ALTER TABLE hd_company FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_contact FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_contact DROP COLUMN organization")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE hd_contact ADD COLUMN organization text CHECK (length(organization) <= 200)"
    )
    op.execute("ALTER TABLE hd_contact NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_company NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE hd_contact c SET organization = co.name FROM hd_company co "
        "WHERE co.id = c.company_id AND co.workspace_id = c.workspace_id"
    )
    op.execute("ALTER TABLE hd_company FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_contact FORCE ROW LEVEL SECURITY")
