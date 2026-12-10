"""SLA outcomes (whitespace task 5): "Why this SLA?" on a ticket.

- `hd_sla_outcome`: one row per ticket and clock (first reply, resolve), recorded when the
  result happened, so a later change to policies, targets or business hours never rewrites
  it: the outcome (met, breached, no_reply), the deadline and the stop, the policy and
  target used, the business time used and paused, the calendar (with the holidays in the
  window), the owner at the deadline or the stop, and the qualifying reply. Staff names
  only, never customer data. Deleted with the ticket.

Revision ID: 0113
Revises: 0112
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0113"
down_revision: str | None = "0112"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_sla_outcome (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id    uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id       uuid NOT NULL,
            clock           text NOT NULL CHECK (clock IN ('first_reply', 'resolve')),
            outcome         text NOT NULL CHECK (outcome IN ('met', 'breached', 'no_reply')),
            source          text NOT NULL CHECK (source IN ('breach', 'stop')),
            due_at          timestamptz NOT NULL,
            stopped_at      timestamptz,
            policy_name     text,
            target_minutes  integer NOT NULL CHECK (target_minutes > 0),
            used_minutes    double precision NOT NULL,
            paused_minutes  double precision NOT NULL,
            calendar        jsonb NOT NULL CHECK (jsonb_typeof(calendar) = 'object'),
            assignee_id     uuid,
            assignee_name   text,
            team_id         uuid,
            team_name       text,
            reply_kind      text,
            reply_author    text,
            reply_at        timestamptz,
            recorded_at     timestamptz NOT NULL DEFAULT now(),
            UNIQUE (ticket_id, clock),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    for statement in tenant_rls_sql("hd_sla_outcome"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_sla_outcome")
