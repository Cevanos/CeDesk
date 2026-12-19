"""Company metadata and company fields (import plan Phase 5).

- `hd_company.domains` (lower-case web domains), `description`, and `attributes` (custom
  values keyed by field key, checked by the service against `hd_company_field`).
- `hd_company_field`: the workspace's company fields, the same shape, limits and RLS policy
  as `hd_contact_field` (0066): key and kind never change; label, options, position may.

Downgrade drops the columns and the table: the data in them is lost (back up first).

Revision ID: 0129
Revises: 0128
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0129"
down_revision: str | None = "0128"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_company "
        "ADD COLUMN domains text[] NOT NULL DEFAULT '{}' "
        "CHECK (cardinality(domains) <= 100), "
        "ADD COLUMN description text CHECK (char_length(description) <= 5000), "
        "ADD COLUMN attributes jsonb NOT NULL DEFAULT '{}' "
        "CHECK (jsonb_typeof(attributes) = 'object')"
    )
    op.execute(
        """
        CREATE TABLE hd_company_field (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            key           text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{0,39}$'),
            label         text NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
            kind          text NOT NULL
                          CHECK (kind IN ('text', 'number', 'date', 'select', 'checkbox')),
            options       jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(options) = 'array'),
            position      integer NOT NULL DEFAULT 0,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, key),
            UNIQUE (workspace_id, id)
        )
        """
    )
    for statement in tenant_rls_sql("hd_company_field"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_company_field")
    op.execute(
        "ALTER TABLE hd_company DROP COLUMN attributes, DROP COLUMN description, "
        "DROP COLUMN domains"
    )
