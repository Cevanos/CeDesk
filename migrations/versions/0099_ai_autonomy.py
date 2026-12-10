"""AI autonomy and draft outcomes (AI-native plan PR 6, Feature 4, G6).

- `hd_ai_autonomy`: per workspace and kind of action (reply, note, tag, ...), how far the
  AI may go: `off`, `suggest`, `ask_first`, `automatic`, and its limits. No row: `suggest`
  (D3). `refund` and `merge` never above `ask_first` (the database checks it too).
- `hd_ai_action.outcome`: what became of an AI draft or proposal: `used` (sent as written,
  at most 2 % changed), `edited`, `rejected` (with `outcome_reason`), `expired` (nobody
  used it within 24 hours). The autonomy page's track record and `GET /ai/outcomes` count
  these.

Revision ID: 0099
Revises: 0098
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0099"
down_revision: str | None = "0098"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = (
    "('reply', 'note', 'tag', 'priority', 'type', 'fields', 'route', 'assign', 'pending', "
    "'close', 'merge', 'refund')"
)


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE hd_ai_autonomy (
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            kind          text NOT NULL CHECK (kind IN {KINDS}),
            level         text NOT NULL CHECK (level IN
                              ('off', 'suggest', 'ask_first', 'automatic')),
            limits        jsonb NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(limits) = 'object'),
            updated_by    uuid,
            updated_at    timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (workspace_id, kind),
            CHECK (kind NOT IN ('refund', 'merge') OR level <> 'automatic'),
            FOREIGN KEY (workspace_id, updated_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (updated_by)
        )
        """
    )
    for statement in tenant_rls_sql("hd_ai_autonomy"):
        op.execute(statement)
    op.execute(
        """
        ALTER TABLE hd_ai_action
            ADD COLUMN outcome        text CHECK (outcome IN
                                          ('used', 'edited', 'rejected', 'expired')),
            ADD COLUMN outcome_reason text CHECK (length(outcome_reason) <= 300),
            ADD COLUMN outcome_at     timestamptz,
            ADD CONSTRAINT hd_ai_action_outcome CHECK ((outcome IS NULL) = (outcome_at IS NULL))
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_action_outcomes ON hd_ai_action (workspace_id, kind, created_at) "
        "WHERE outcome IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX hd_ai_action_outcomes")
    op.execute(
        "ALTER TABLE hd_ai_action DROP CONSTRAINT hd_ai_action_outcome, DROP COLUMN outcome, "
        "DROP COLUMN outcome_reason, DROP COLUMN outcome_at"
    )
    op.execute("DROP TABLE hd_ai_autonomy")
