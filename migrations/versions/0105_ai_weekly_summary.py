"""Weekly report summary (AI-native plan PR 14, Feature 7).

- `hd_ai_summary`: one per workspace per week (`period_start` is the Monday). `numbers`
  are what CeDesk worked out and sent; `text` and `suggestion` are Cevanos's, checked.
  `state`: waiting (asked, no answer yet), ready, not_enough_data (no Cevanos call),
  failed (no answer within 24 hours).
- `hd_report_schedule.include_ai_summary`: a schedule opts in to the summary in its email.
- `hd_ai_settings.weekly_summary_day` (1 Monday .. 7 Sunday) and `weekly_summary_hour`
  (0-23, the workspace's time zone): when the summary of last week is made.

Revision ID: 0105
Revises: 0104
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0105"
down_revision: str | None = "0104"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_summary (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id    uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            period_start    date NOT NULL,
            period_end      date NOT NULL,
            state           text NOT NULL CHECK (state IN
                                ('waiting', 'ready', 'not_enough_data', 'failed')),
            numbers         jsonb NOT NULL CHECK (jsonb_typeof(numbers) = 'object'),
            text            text CHECK (length(text) BETWEEN 1 AND 2000),
            suggestion      text CHECK (length(suggestion) BETWEEN 1 AND 500),
            ai_action_id    uuid,
            error           text CHECK (length(error) <= 300),
            tried_at        timestamptz,
            regenerated_at  timestamptz,
            created_at      timestamptz NOT NULL DEFAULT now(),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, period_start),
            CHECK (period_end = period_start + 6),
            CHECK (state <> 'ready' OR text IS NOT NULL)
        )
        """
    )
    for statement in tenant_rls_sql("hd_ai_summary"):
        op.execute(statement)
    op.execute(
        "ALTER TABLE hd_report_schedule "
        "ADD COLUMN include_ai_summary boolean NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE hd_ai_settings "
        "ADD COLUMN weekly_summary_day smallint NOT NULL DEFAULT 1 "
        "CHECK (weekly_summary_day BETWEEN 1 AND 7), "
        "ADD COLUMN weekly_summary_hour smallint NOT NULL DEFAULT 7 "
        "CHECK (weekly_summary_hour BETWEEN 0 AND 23)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE hd_ai_settings DROP COLUMN weekly_summary_day, DROP COLUMN weekly_summary_hour"
    )
    op.execute("ALTER TABLE hd_report_schedule DROP COLUMN include_ai_summary")
    op.execute("DROP TABLE hd_ai_summary")
