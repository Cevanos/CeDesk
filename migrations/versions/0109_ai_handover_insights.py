"""Every handover teaches Cevanos (AI-native plan PR 13, Feature W1).

- `hd_ai_handover_insight`: one group of last week's resolved Cevanos handovers (same
  reason and topic), with at most 5 example tickets and Cevanos's suggestion. `sent` keeps
  the id Cevanos gave the suggestion; CeDesk never changes Cevanos itself.
- `hd_ai_settings.handover_insights_week`: the last week grouped, so it runs once a week.

Revision ID: 0109
Revises: 0108
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0109"
down_revision: str | None = "0108"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE hd_ai_settings ADD COLUMN handover_insights_week date")
    op.execute(
        """
        CREATE TABLE hd_ai_handover_insight (
            id                     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id           uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            week                   date NOT NULL CHECK (extract(isodow FROM week) = 1),
            reason                 text NOT NULL CHECK (length(reason) BETWEEN 1 AND 100),
            topic                  text NOT NULL CHECK (length(topic) BETWEEN 1 AND 100),
            count                  integer NOT NULL CHECK (count >= 1),
            example_ticket_ids     uuid[] NOT NULL DEFAULT '{}'
                                       CHECK (cardinality(example_ticket_ids) <= 5),
            suggestion             jsonb CHECK (jsonb_typeof(suggestion) = 'object'),
            state                  text NOT NULL DEFAULT 'new'
                                       CHECK (state IN ('new', 'sent', 'dismissed')),
            cevanos_suggestion_id  text CHECK (length(cevanos_suggestion_id) <= 200),
            sent_by                uuid,
            sent_at                timestamptz,
            ai_action_id           uuid,
            created_at             timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id),
            UNIQUE (workspace_id, week, reason, topic),
            CHECK (state <> 'sent' OR cevanos_suggestion_id IS NOT NULL),
            FOREIGN KEY (workspace_id, sent_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (sent_by)
        )
        """
    )
    for statement in tenant_rls_sql("hd_ai_handover_insight"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ai_handover_insight")
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN handover_insights_week")
