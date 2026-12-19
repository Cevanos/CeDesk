"""An imported ticket has no SLA until its customer writes to CeDesk.
`hd_ticket.sla_started_at` is that moment; the clocks count from it instead of
`created_at`. Null on every other ticket. Due times worked out from the old help desk's
dates are cleared. An unresolved ticket whose customer already wrote to CeDesk starts at
their first such message (an email or portal reply: an import writes neither mark); the
worker works out its due time when it starts.

Revision ID: 0131
Revises: 0130
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0131"
down_revision: str | None = "0130"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCES = "'intercom', 'zendesk', 'freshdesk', 'gorgias', 'helpscout', 'hubspot', 'zoho', 'csv'"


def upgrade() -> None:
    op.execute("ALTER TABLE hd_ticket ADD COLUMN sla_started_at timestamptz")
    op.execute("ALTER TABLE hd_ticket NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE hd_ticket SET sla_due_at = NULL, sla_alerted_due = NULL "  # noqa: S608
        f"WHERE source IN ({SOURCES}) AND sla_due_at IS NOT NULL"
    )
    op.execute("ALTER TABLE hd_message NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE hd_ticket t SET sla_started_at = m.first FROM ("  # noqa: S608
        "SELECT ticket_id, min(created_at) AS first FROM hd_message WHERE kind = 'customer' "
        "AND (email IS NOT NULL OR author_contact_id IS NOT NULL) GROUP BY ticket_id) m "
        f"WHERE t.id = m.ticket_id AND t.source IN ({SOURCES}) AND t.status <> 'resolved' "
        "AND t.merged_into_id IS NULL"
    )
    op.execute("ALTER TABLE hd_message FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_ticket FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    # `cedesk sla-refresh` puts the old due times back.
    op.execute("ALTER TABLE hd_ticket DROP COLUMN sla_started_at")
