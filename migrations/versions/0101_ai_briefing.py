"""Today briefing (AI-native plan PR 8, Feature 1).

- `hd_ai_briefing`: one row per workspace, the AI's one-sentence summary of the last 24
  hours (`summary`, at most 600 characters) and the `numbers` it was written from, as of
  `built_at`. The "needs you" list is never stored: it is read from CeDesk data each time,
  so it still loads when Cevanos is down.

Revision ID: 0101
Revises: 0100
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0101"
down_revision: str | None = "0100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_briefing (
            workspace_id  uuid PRIMARY KEY REFERENCES workspace (id) ON DELETE CASCADE,
            built_at      timestamptz NOT NULL,
            numbers       jsonb NOT NULL DEFAULT '{}'::jsonb,
            summary       text CHECK (length(summary) <= 600),
            ai_action_id  uuid
        )
        """
    )
    for statement in tenant_rls_sql("hd_ai_briefing"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ai_briefing")
