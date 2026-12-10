"""Test autonomy before switching it on (AI-native plan PR 9, Feature W2).

- `hd_ai_simulation`: an Admin's "test on last week": proposed autonomy `settings`, run in
  `history` mode over the AI actions already stored between `period_start` and
  `period_end` (no Cevanos call, no credits). `counters` and up to 200 `samples` are saved
  after each page of 500 actions, so progress shows. At most one queued or running test
  per workspace. Kept 30 days.

Revision ID: 0102
Revises: 0101
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0102"
down_revision: str | None = "0101"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_simulation (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            settings      jsonb NOT NULL CHECK (jsonb_typeof(settings) = 'object'),
            period_start  timestamptz NOT NULL,
            period_end    timestamptz NOT NULL,
            mode          text NOT NULL DEFAULT 'history' CHECK (mode IN ('history')),
            state         text NOT NULL DEFAULT 'queued' CHECK (state IN
                              ('queued', 'running', 'done', 'failed', 'cancelled')),
            counters      jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(counters) = 'object'),
            samples       jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(samples) = 'array'),
            cursor_at     timestamptz,
            cursor_id     uuid,
            lease_until   timestamptz,
            error         text CHECK (length(error) <= 300),
            created_by    uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            started_at    timestamptz,
            finished_at   timestamptz,
            CHECK (period_start < period_end),
            CHECK ((state IN ('queued', 'running')) = (finished_at IS NULL)),
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_ai_simulation_one_active ON hd_ai_simulation (workspace_id) "
        "WHERE state IN ('queued', 'running')"
    )
    op.execute(
        "CREATE INDEX hd_ai_simulation_recent ON hd_ai_simulation (workspace_id, created_at DESC)"
    )
    # The history pages: a workspace's AI actions in time order.
    op.execute(
        "CREATE INDEX hd_ai_action_by_time ON hd_ai_action (workspace_id, created_at, id) "
        "WHERE autonomy IS NOT NULL"
    )
    for statement in tenant_rls_sql("hd_ai_simulation"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX hd_ai_action_by_time")
    op.execute("DROP TABLE hd_ai_simulation")
