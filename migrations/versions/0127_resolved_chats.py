"""What happens to a Cevanos widget chat after its ticket is resolved.

Revision ID: 0127
Revises: 0126
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0127"
down_revision: str | None = "0126"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_resolved_chat (
            workspace_id    uuid PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
            end_after_days  integer DEFAULT 1 CHECK (end_after_days BETWEEN 0 AND 28),
            message_on      boolean NOT NULL DEFAULT false,
            message         text CHECK (char_length(message) <= 1000),
            updated_by      uuid REFERENCES member(id) ON DELETE SET NULL,
            updated_at      timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    for statement in tenant_rls_sql("hd_resolved_chat"):
        op.execute(statement)
    # False for every chat that exists now: only chats handed over from here on are ended.
    op.execute(
        "ALTER TABLE hd_cevanos_chat "
        "ADD COLUMN auto_end boolean NOT NULL DEFAULT false, "
        "ADD COLUMN reply_checks integer NOT NULL DEFAULT 0, "
        "ADD COLUMN reply_checks_for timestamptz"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE hd_cevanos_chat "
        "DROP COLUMN auto_end, DROP COLUMN reply_checks, DROP COLUMN reply_checks_for"
    )
    op.execute("DROP TABLE hd_resolved_chat")
