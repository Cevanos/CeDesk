"""Microsoft 365 email connect, groundwork: the connection table and how an email is sent.

`hd_email_connection`: one row per support address that CeDesk reads and sends through
Microsoft 365 instead of IMAP/SMTP. No Microsoft token is stored (the app asks Microsoft for
a short-lived one each time). Nothing writes to it yet; with no rows every email goes the
way it always did.

`hd_email_out.via`: how the email is sent, decided when it is queued, never guessed at send
time ('smtp' is what every existing row did). `hd_email_out.reply_to`: where a customer's
answer should go when the email is sent from a system address on behalf of a support address.

Revision ID: 0092
Revises: 0091
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0092"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_email_connection (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id     uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            address_id       uuid NOT NULL,
            provider         text NOT NULL CHECK (provider IN ('microsoft')),
            tenant_id        text NOT NULL CHECK (length(tenant_id) BETWEEN 1 AND 100),
            mailbox          text NOT NULL CHECK (mailbox = lower(mailbox)),
            status           text NOT NULL
                             CHECK (status IN ('connected', 'needs_reconnect', 'error')),
            status_detail    text CHECK (length(status_detail) <= 300),
            delta_link       text,
            connected_since  timestamptz NOT NULL,
            last_polled_at   timestamptz,
            last_received_at timestamptz,
            next_poll_at     timestamptz NOT NULL DEFAULT now(),
            claimed_until    timestamptz,
            poll_failures    integer NOT NULL DEFAULT 0,
            connected_by     uuid,
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz NOT NULL DEFAULT now(),
            UNIQUE (address_id),
            UNIQUE (mailbox),
            FOREIGN KEY (workspace_id, address_id)
                REFERENCES hd_email_address (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_email_connection_due ON hd_email_connection (next_poll_at) "
        "WHERE status = 'connected'"
    )
    for statement in tenant_rls_sql("hd_email_connection"):
        op.execute(statement)

    op.execute("ALTER TABLE hd_email_out ADD COLUMN reply_to text CHECK (length(reply_to) <= 254)")
    op.execute(
        "ALTER TABLE hd_email_out ADD COLUMN via text NOT NULL DEFAULT 'smtp' "
        "CHECK (via IN ('smtp', 'microsoft'))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_email_out DROP COLUMN via")
    op.execute("ALTER TABLE hd_email_out DROP COLUMN reply_to")
    op.execute("DROP TABLE hd_email_connection")
