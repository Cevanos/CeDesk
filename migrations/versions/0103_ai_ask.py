"""The "ask or tell" box (AI-native plan PR 10, Feature 6).

- `hd_ai_ask`: one row per sentence a person typed (`text`, at most 500 characters), the
  `intent` CeDesk made of Cevanos's answer (a ticket search, a report question or a
  change; never ticket or customer data), and what came of it (`outcome`). A change waits
  as a proposal with its `ticket_ids` (at most 200) until the same person confirms it
  (`result`: done and failed counts). Kept 30 days. Also the rate limit: 30 a minute per
  person.

Revision ID: 0103
Revises: 0102
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0103"
down_revision: str | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_ask (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            member_id     uuid,
            text          text NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
            type          text CHECK (type IN
                              ('search', 'question', 'change', 'unclear', 'refused')),
            intent        jsonb CHECK (jsonb_typeof(intent) = 'object'),
            outcome       text NOT NULL DEFAULT 'asked' CHECK (outcome IN
                              ('asked', 'answered', 'proposed', 'confirmed', 'failed')),
            ticket_ids    uuid[] NOT NULL DEFAULT '{}'
                              CHECK (cardinality(ticket_ids) <= 200),
            result        jsonb CHECK (jsonb_typeof(result) = 'object'),
            created_at    timestamptz NOT NULL DEFAULT now(),
            confirmed_at  timestamptz,
            CHECK ((outcome = 'confirmed') = (confirmed_at IS NOT NULL)),
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (member_id)
        )
        """
    )
    op.execute("CREATE INDEX hd_ai_ask_member ON hd_ai_ask (workspace_id, member_id, created_at)")
    op.execute("CREATE INDEX hd_ai_ask_recent ON hd_ai_ask (workspace_id, created_at)")
    for statement in tenant_rls_sql("hd_ai_ask"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ai_ask")
