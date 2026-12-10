"""Email providers, groundwork (email provider plan, phase 1): a workspace's own mail
service (Amazon SES, any SMTP/IMAP server, later Zoho, SendGrid, Mailgun, Postmark).

`hd_email_provider`: one row per provider a workspace set up. Its secrets (password, API
key, IMAP password, inbound token) are sealed with `CEDESK_SECRET_KEY`, bound to the row;
`config` and `inbound_config` hold only what is not secret. One provider may be the
workspace's default.

`email_provider_directory`: global, like `email_address_directory` (0017): provider id ->
workspace, so a provider's webhook (no sign-in) finds its workspace. Only ids and the
kind; the app can only read it; triggers keep it in step.

`hd_email_address.provider_id`: the provider an address sends through (NULL: the
workspace's default provider, else the server's own sender, as before).

`hd_email_out`: `via = 'provider'` with `provider_id`, decided when the email is queued
(as 0092 decided `via`), never at send time. `provider_message_id` and
`delivered_message_ids`: what the provider says it sent, for matching its delivery events
and the customer's answer (Amazon SES replaces the Message-ID we set).

`hd_message_delivered_ids`: a customer's answer names the delivered Message-ID in
In-Reply-To; replies carry it in `email->'delivered_ids'`.

Revision ID: 0125
Revises: 0124
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0125"
down_revision: str | None = "0124"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "('smtp', 'ses', 'zoho', 'sendgrid', 'mailgun', 'postmark')"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE TABLE hd_email_provider (
            id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id          uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            kind                  text NOT NULL CHECK (kind IN {KINDS}),
            name                  text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
            is_default            boolean NOT NULL DEFAULT false,
            enabled               boolean NOT NULL DEFAULT true,
            config                jsonb NOT NULL DEFAULT '{{}}',
            secret_sealed         bytea,
            secret_hint           text CHECK (length(secret_hint) <= 8),
            inbound_mode          text NOT NULL DEFAULT 'forward'
                                  CHECK (inbound_mode IN ('forward', 'imap', 'webhook', 'none')),
            inbound_config        jsonb NOT NULL DEFAULT '{{}}',
            inbound_secret_sealed bytea,
            inbound_secret_hint   text CHECK (length(inbound_secret_hint) <= 8),
            inbound_token_hash    text,
            status                text NOT NULL DEFAULT 'unverified'
                                  CHECK (status IN ('unverified', 'active', 'error')),
            status_code           text CHECK (length(status_code) <= 40),
            status_detail         text CHECK (length(status_detail) <= 300),
            capabilities          jsonb NOT NULL DEFAULT '{{}}',
            last_tested_at        timestamptz,
            last_sent_at          timestamptz,
            last_received_at      timestamptz,
            last_error_at         timestamptz,
            next_poll_at          timestamptz NOT NULL DEFAULT now(),
            claimed_until         timestamptz,
            poll_failures         integer NOT NULL DEFAULT 0,
            imap_uidvalidity      bigint,
            imap_last_uid         bigint,
            created_by            uuid,
            created_at            timestamptz NOT NULL DEFAULT now(),
            updated_at            timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_email_provider_one_default ON hd_email_provider (workspace_id) "
        "WHERE is_default"
    )
    op.execute(
        "CREATE INDEX hd_email_provider_imap_due ON hd_email_provider (next_poll_at) "
        "WHERE inbound_mode = 'imap' AND enabled"
    )
    for statement in tenant_rls_sql("hd_email_provider"):
        op.execute(statement)

    op.execute(
        f"""
        CREATE TABLE email_provider_directory (
            provider_id   uuid PRIMARY KEY,
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            kind          text NOT NULL CHECK (kind IN {KINDS})
        )
        """
    )
    op.execute(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON email_provider_directory FROM cedesk_app"
    )
    op.execute("GRANT SELECT ON email_provider_directory TO cedesk_app")
    op.execute(
        """
        CREATE FUNCTION hd_email_provider_to_directory() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                INSERT INTO email_provider_directory (provider_id, workspace_id, kind)
                VALUES (NEW.id, NEW.workspace_id, NEW.kind);
                RETURN NEW;
            END IF;
            DELETE FROM email_provider_directory WHERE provider_id = OLD.id;
            RETURN OLD;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION hd_email_provider_to_directory() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER hd_email_provider_directory AFTER INSERT OR DELETE ON hd_email_provider "
        "FOR EACH ROW EXECUTE FUNCTION hd_email_provider_to_directory()"
    )
    # The kind never changes (the API has no way to); this makes sure nothing else does.
    op.execute(
        """
        CREATE FUNCTION hd_email_provider_kind_fixed() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.kind <> OLD.kind OR NEW.workspace_id <> OLD.workspace_id THEN
                RAISE EXCEPTION 'an email provider''s kind and workspace never change';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER hd_email_provider_kind_fixed BEFORE UPDATE ON hd_email_provider "
        "FOR EACH ROW EXECUTE FUNCTION hd_email_provider_kind_fixed()"
    )

    op.execute(
        "ALTER TABLE hd_email_address ADD COLUMN provider_id uuid, "
        "ADD CONSTRAINT hd_email_address_provider FOREIGN KEY (workspace_id, provider_id) "
        "REFERENCES hd_email_provider (workspace_id, id) ON DELETE RESTRICT"
    )

    op.execute("ALTER TABLE hd_email_out DROP CONSTRAINT hd_email_out_via_check")
    op.execute(
        "ALTER TABLE hd_email_out "
        "ADD CONSTRAINT hd_email_out_via_check CHECK (via IN ('smtp', 'microsoft', 'provider')), "
        "ADD COLUMN provider_id uuid, "
        "ADD COLUMN provider_message_id text CHECK (length(provider_message_id) <= 250), "
        "ADD COLUMN delivered_message_ids text[] NOT NULL DEFAULT '{}' "
        "    CHECK (cardinality(delivered_message_ids) <= 4), "
        "ADD COLUMN error_code text CHECK (length(error_code) <= 40), "
        # A provider email names its provider while it waits or failed; once the provider is
        # deleted (only possible with none waiting or failed) sent rows keep `via` alone.
        "ADD CONSTRAINT hd_email_out_provider CHECK (provider_id IS NULL OR via = 'provider'), "
        "ADD CONSTRAINT hd_email_out_provider_fk FOREIGN KEY (workspace_id, provider_id) "
        "REFERENCES hd_email_provider (workspace_id, id) ON DELETE SET NULL (provider_id)"
    )
    op.execute(
        "CREATE INDEX hd_email_out_provider_message ON hd_email_out "
        "(provider_id, provider_message_id) WHERE provider_message_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_email_out_provider_waiting ON hd_email_out (provider_id) "
        "WHERE provider_id IS NOT NULL AND status IN ('pending', 'failed')"
    )
    op.execute(
        "CREATE INDEX hd_email_out_delivered ON hd_email_out USING gin (delivered_message_ids) "
        "WHERE cardinality(delivered_message_ids) > 0"
    )
    op.execute(
        "CREATE INDEX hd_message_delivered_ids ON hd_message USING gin ((email->'delivered_ids')) "
        "WHERE email ? 'delivered_ids'"
    )


def downgrade() -> None:
    # Emails for a provider would otherwise be sent by the server's own sender: the waiting
    # ones fail (visibly, in Failed emails and on their ticket's email status), and no
    # failed one can be retried (marked like an account email). Every workspace's rows:
    # RLS off for the owner while this runs (as 0017 does).
    op.execute("ALTER TABLE hd_email_out NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE hd_email_out SET status = 'failed', "
        "last_error = 'Not sent: email providers were removed from this server.' "
        "WHERE via = 'provider' AND status = 'pending'"
    )
    op.execute("DROP INDEX hd_message_delivered_ids")
    op.execute("DROP INDEX hd_email_out_delivered")
    op.execute("DROP INDEX hd_email_out_provider_waiting")
    op.execute("DROP INDEX hd_email_out_provider_message")
    op.execute(
        "ALTER TABLE hd_email_out DROP CONSTRAINT hd_email_out_provider_fk, "
        "DROP CONSTRAINT hd_email_out_provider, DROP COLUMN error_code, "
        "DROP COLUMN delivered_message_ids, DROP COLUMN provider_message_id, "
        "DROP COLUMN provider_id, DROP CONSTRAINT hd_email_out_via_check"
    )
    op.execute(
        "UPDATE hd_email_out SET sensitive = true WHERE via = 'provider' AND status = 'failed'"
    )
    op.execute("UPDATE hd_email_out SET via = 'smtp' WHERE via = 'provider'")
    op.execute(
        "ALTER TABLE hd_email_out ADD CONSTRAINT hd_email_out_via_check "
        "CHECK (via IN ('smtp', 'microsoft'))"
    )
    op.execute("ALTER TABLE hd_email_out FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_email_address DROP CONSTRAINT hd_email_address_provider")
    op.execute("ALTER TABLE hd_email_address DROP COLUMN provider_id")
    op.execute("DROP TABLE email_provider_directory")
    op.execute("DROP TABLE hd_email_provider")
    op.execute("DROP FUNCTION hd_email_provider_to_directory()")
    op.execute("DROP FUNCTION hd_email_provider_kind_fixed()")
