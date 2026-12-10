"""The record of a ticket split (whitespace item 18).

- `hd_split`: one row for each ticket made by splitting another: which ticket it came
  from, which messages were moved (ids unchanged, so a customer's reply to a moved email
  lands on the new ticket) and who did it. It makes a split auditable, marks a ticket as
  made by a split (the plan's monthly ticket count leaves those out), and is what an undo
  will read later.
- Goes with the new ticket. When the source ticket goes (to the archive), only its id is
  cleared, so the new ticket stays marked as made by a split.

Revision ID: 0119
Revises: 0118
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0119"
down_revision: str | None = "0118"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_split (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id      uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            source_ticket_id  uuid,
            new_ticket_id     uuid NOT NULL UNIQUE,
            message_ids       uuid[] NOT NULL,
            created_by        uuid,
            created_at        timestamptz NOT NULL DEFAULT now(),
            CHECK (source_ticket_id IS NULL OR source_ticket_id <> new_ticket_id),
            CHECK (cardinality(message_ids) >= 1),
            FOREIGN KEY (workspace_id, source_ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE SET NULL (source_ticket_id),
            FOREIGN KEY (workspace_id, new_ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by)
        )
        """
    )
    op.execute("CREATE INDEX hd_split_source ON hd_split (workspace_id, source_ticket_id)")
    for statement in tenant_rls_sql("hd_split"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_split")
