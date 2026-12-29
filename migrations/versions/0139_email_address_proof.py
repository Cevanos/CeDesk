"""Support addresses: who proved they own one, and automatic emails. Additive only.

- `hd_email_address.ownership_proved_at`: a forwarding check that the server itself sent to
  the address came back, so the workspace reads that mailbox. Adding an address proves
  nothing: anyone could type another company's address and get its mail.
- `email_address_directory.proven`: the same, for email in, which looks an address up before
  any workspace is known (kept in step by a trigger).
- `hd_email_out.automatic`: a rule, a workflow or auto-close wrote it. It is sent marked as
  automatic (RFC 3834), so two help desks never answer each other forever.

Addresses that exist when this runs count as proven: they already receive email, and that
must not stop.

Downgrade: the three columns and the trigger go.

Revision ID: 0139
Revises: 0138
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0139"
down_revision: str | None = "0138"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE hd_email_address ADD COLUMN ownership_proved_at timestamptz")
    op.execute(
        "ALTER TABLE email_address_directory ADD COLUMN proven boolean NOT NULL DEFAULT false"
    )
    op.execute("ALTER TABLE hd_email_out ADD COLUMN automatic boolean NOT NULL DEFAULT false")
    # Row level security lifted for this one update only, as in 0017.
    op.execute("ALTER TABLE hd_email_address NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE hd_email_address SET ownership_proved_at = now()")
    op.execute("ALTER TABLE hd_email_address FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE email_address_directory SET proven = true")
    op.execute(
        """
        CREATE FUNCTION hd_email_address_proven() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            UPDATE email_address_directory SET proven = NEW.ownership_proved_at IS NOT NULL
            WHERE address = NEW.address AND workspace_id = NEW.workspace_id;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION hd_email_address_proven() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER hd_email_address_proven AFTER UPDATE OF ownership_proved_at "
        "ON hd_email_address FOR EACH ROW EXECUTE FUNCTION hd_email_address_proven()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER hd_email_address_proven ON hd_email_address")
    op.execute("DROP FUNCTION hd_email_address_proven()")
    op.execute("ALTER TABLE hd_email_out DROP COLUMN automatic")
    op.execute("ALTER TABLE email_address_directory DROP COLUMN proven")
    op.execute("ALTER TABLE hd_email_address DROP COLUMN ownership_proved_at")
