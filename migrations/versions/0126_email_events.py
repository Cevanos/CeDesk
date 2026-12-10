"""Email provider delivery events (email provider plan, phase 2): what a provider reports
about an email it sent (delivered, bounced, complained, delayed, rejected).

One row per event, unique per provider and the provider's own event id, so an event the
provider posts twice is recorded once. The recipient is kept only as a hash (the event is
for counting and matching; the address itself is already on the email). A bounce or
complaint is also handed to the existing bounce handling (the reply's ticket, campaign
suppression), exactly as a bounce email is.

Revision ID: 0126
Revises: 0125
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0126"
down_revision: str | None = "0125"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_email_event (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            provider_id        uuid NOT NULL,
            provider_event_id  text NOT NULL CHECK (length(provider_event_id) BETWEEN 1 AND 250),
            email_out_id       uuid,
            kind               text NOT NULL CHECK (kind IN ('delivered', 'bounced',
                               'soft_bounced', 'complained', 'delayed', 'rejected')),
            recipient_hash     text CHECK (length(recipient_hash) = 64),
            occurred_at        timestamptz NOT NULL,
            received_at        timestamptz NOT NULL DEFAULT now(),
            UNIQUE (provider_id, provider_event_id),
            FOREIGN KEY (workspace_id, provider_id)
                REFERENCES hd_email_provider (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, email_out_id)
                REFERENCES hd_email_out (workspace_id, id) ON DELETE SET NULL (email_out_id)
        )
        """
    )
    op.execute("CREATE INDEX hd_email_event_email ON hd_email_event (email_out_id)")
    op.execute("CREATE INDEX hd_email_event_received ON hd_email_event (received_at)")
    for statement in tenant_rls_sql("hd_email_event"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_email_event")
