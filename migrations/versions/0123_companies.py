"""Companies and their contact memberships.

Revision ID: 0123
Revises: 0122
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0123"
down_revision: str | None = "0122"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_company (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            name          text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX hd_company_name ON hd_company (workspace_id, lower(name))")
    for statement in tenant_rls_sql("hd_company"):
        op.execute(statement)
    op.execute("ALTER TABLE hd_contact ADD COLUMN company_id uuid")
    op.execute(
        "ALTER TABLE hd_contact ADD CONSTRAINT hd_contact_company_fk "
        "FOREIGN KEY (workspace_id, company_id) REFERENCES hd_company (workspace_id, id) "
        "ON DELETE SET NULL (company_id)"
    )
    op.execute(
        "CREATE INDEX hd_contact_company ON hd_contact (company_id) WHERE company_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX hd_contact_company")
    op.execute("ALTER TABLE hd_contact DROP CONSTRAINT hd_contact_company_fk")
    op.execute("ALTER TABLE hd_contact DROP COLUMN company_id")
    op.execute("DROP TABLE hd_company")
