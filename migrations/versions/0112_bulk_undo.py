"""Undo a bulk edit (whitespace task 4).

- `hd_bulk_batch`: one row per bulk edit that changed at least one ticket: the action, its
  value (as the audit entry has it), who ran it, and when it was undone. Undo is allowed
  for 24 hours; rows are kept 7 days (the worker prunes them).
- `hd_bulk_item`: per ticket the bulk edit changed, the values it touched before and after
  (`before`, `after`), or for tags the tags it really added or removed (`changed_tags`).

Revision ID: 0112
Revises: 0111
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0112"
down_revision: str | None = "0111"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_bulk_batch (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            action        text NOT NULL CHECK (length(action) BETWEEN 1 AND 40),
            value         jsonb,
            created_by    uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            undo_started_at timestamptz,
            undone_at     timestamptz,
            undone_by     uuid,
            UNIQUE (workspace_id, id),
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by),
            FOREIGN KEY (workspace_id, undone_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (undone_by)
        )
        """
    )
    op.execute("CREATE INDEX hd_bulk_batch_age ON hd_bulk_batch (workspace_id, created_at)")
    op.execute(
        """
        CREATE TABLE hd_bulk_item (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            batch_id      uuid NOT NULL,
            ticket_id     uuid NOT NULL,
            before        jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(before) = 'object'),
            after         jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(after) = 'object'),
            changed_tags  text[] NOT NULL DEFAULT '{}',
            undone_at     timestamptz,
            UNIQUE (batch_id, ticket_id),
            FOREIGN KEY (workspace_id, batch_id)
                REFERENCES hd_bulk_batch (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX hd_bulk_item_ticket ON hd_bulk_item (ticket_id)")
    for table in ("hd_bulk_batch", "hd_bulk_item"):
        for statement in tenant_rls_sql(table):
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_bulk_item")
    op.execute("DROP TABLE hd_bulk_batch")
