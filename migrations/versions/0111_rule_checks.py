"""Rule checks (whitespace task 3): "why didn't this rule run?" on a ticket.

- `hd_rule_check`: one row each time the live rules run for an event on a ticket (when
  at least one rule was enabled for it), with every enabled rule's outcome there: ran,
  no_change, blocked (with the reason) or no_match (with the conditions that failed and
  the plain-words fact, as in test mode). Never message text. Kept 30 days.

Revision ID: 0111
Revises: 0110
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0111"
down_revision: str | None = "0110"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_rule_check (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id     uuid NOT NULL,
            event         text NOT NULL CHECK (length(event) BETWEEN 1 AND 40),
            checked_at    timestamptz NOT NULL DEFAULT now(),
            entries       jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(entries) = 'array'),
            UNIQUE (workspace_id, id),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    # The ticket view (newest first) and the worker's prune.
    op.execute("CREATE INDEX hd_rule_check_ticket ON hd_rule_check (ticket_id, checked_at DESC)")
    op.execute("CREATE INDEX hd_rule_check_age ON hd_rule_check (workspace_id, checked_at)")
    for statement in tenant_rls_sql("hd_rule_check"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_rule_check")
