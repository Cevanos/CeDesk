"""Learning from edits (AI-native plan PR 12, Feature 12).

- `hd_ai_settings.learning_enabled`: off by default; an Admin turns it on (decision D11).
- `hd_ai_edit_example`: an AI draft an agent edited before sending: the draft (`before`)
  and what was sent (`after`), card numbers removed, with the ticket's topic, language and
  type for picking examples. Kept 180 days; deleted with the ticket, by an Admin, or when
  the customer is erased. Sent only to this workspace's Cevanos, at most 12 per draft.

Revision ID: 0108
Revises: 0107
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0108"
down_revision: str | None = "0107"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_ai_settings ADD COLUMN learning_enabled boolean NOT NULL DEFAULT false"
    )
    op.execute(
        """
        CREATE TABLE hd_ai_edit_example (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            draft_id      uuid,
            ticket_id     uuid NOT NULL,
            topic         text,
            language      text,
            type_id       uuid,
            before        text NOT NULL CHECK (length(before) BETWEEN 1 AND 8000),
            after         text NOT NULL CHECK (length(after) BETWEEN 1 AND 8000),
            created_by    uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, draft_id),
            FOREIGN KEY (workspace_id, draft_id)
                REFERENCES hd_ai_draft (workspace_id, id) ON DELETE SET NULL (draft_id),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_edit_example_pick ON hd_ai_edit_example "
        "(workspace_id, topic, language, created_at DESC)"
    )
    for statement in tenant_rls_sql("hd_ai_edit_example"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ai_edit_example")
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN learning_enabled")
