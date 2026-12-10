"""Microsoft 365 email connect: one company (tenant) belongs to one workspace.

`hd_email_connection` can only be read inside its own workspace (RLS), so it cannot answer
"is this Microsoft company already connected to another workspace?". `microsoft_tenant_
directory` can: it is kept in step by a trigger on `hd_email_connection` (run by the table
owner, like the help-center domain directory in 0085), and the app may only read it.

The same trigger refuses a second workspace for a tenant that already has one, so two
workspaces connecting the same company at the same moment cannot both win.

Revision ID: 0094
Revises: 0093
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0094"
down_revision: str | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE microsoft_tenant_directory (
            address_id    uuid PRIMARY KEY,
            tenant_id     text NOT NULL CHECK (length(tenant_id) BETWEEN 1 AND 100),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX microsoft_tenant_directory_tenant ON microsoft_tenant_directory (tenant_id)"
    )
    op.execute(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON microsoft_tenant_directory FROM cedesk_app"
    )
    op.execute("GRANT SELECT ON microsoft_tenant_directory TO cedesk_app")
    op.execute(
        """
        CREATE FUNCTION hd_email_connection_to_directory() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                DELETE FROM microsoft_tenant_directory WHERE address_id = OLD.address_id;
                RETURN OLD;
            END IF;
            PERFORM pg_advisory_xact_lock(hashtext('microsoft-tenant:' || NEW.tenant_id));
            IF EXISTS (SELECT 1 FROM microsoft_tenant_directory
                       WHERE tenant_id = NEW.tenant_id AND workspace_id <> NEW.workspace_id) THEN
                RAISE EXCEPTION 'microsoft tenant already connected to another workspace'
                    USING ERRCODE = 'unique_violation';
            END IF;
            INSERT INTO microsoft_tenant_directory (address_id, tenant_id, workspace_id)
            VALUES (NEW.address_id, NEW.tenant_id, NEW.workspace_id)
            ON CONFLICT (address_id) DO UPDATE
                SET tenant_id = EXCLUDED.tenant_id, workspace_id = EXCLUDED.workspace_id;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION hd_email_connection_to_directory() FROM PUBLIC")
    op.execute(
        # Not on every status change or poll: only when the company or workspace can change.
        "CREATE TRIGGER hd_email_connection_directory AFTER INSERT OR DELETE "
        "OR UPDATE OF tenant_id, workspace_id, address_id ON hd_email_connection "
        "FOR EACH ROW EXECUTE FUNCTION hd_email_connection_to_directory()"
    )
    op.execute(
        "INSERT INTO microsoft_tenant_directory (address_id, tenant_id, workspace_id) "
        "SELECT address_id, tenant_id, workspace_id FROM hd_email_connection"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER hd_email_connection_directory ON hd_email_connection")
    op.execute("DROP FUNCTION hd_email_connection_to_directory()")
    op.execute("DROP TABLE microsoft_tenant_directory")
