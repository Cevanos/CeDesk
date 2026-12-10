"""Share a portal ticket with colleagues (whitespace item 21).

- `hd_ticket_share`: a customer (the requester) lets another person open one of their
  tickets in the portal, to read it or to read and reply. The person signs in with the
  usual emailed code, so the mailbox proves who they are. A row is the only way in: nothing
  is granted by email domain or by being copied on an email. Revoking sets `revoked_at`
  and takes effect on the next request; the row stays as the record.
- One active grant per ticket and person (partial unique index); a person who is invited
  again keeps the one row and gets the new role.
- Erasing a customer anonymises the contact instead of deleting it, so the erase code
  revokes their grants itself; deleting a contact (a merge) removes the rows.

Revision ID: 0121
Revises: 0120
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0121"
down_revision: str | None = "0120"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ticket_share (
            id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id          uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id             uuid NOT NULL,
            contact_id            uuid NOT NULL,
            role                  text NOT NULL CHECK (role IN ('view', 'reply')),
            invited_by_contact_id uuid,
            created_at            timestamptz NOT NULL DEFAULT now(),
            revoked_at            timestamptz,
            revoked_by            text CHECK (revoked_by IN
                                  ('requester', 'collaborator', 'agent', 'erased')),
            CHECK ((revoked_at IS NULL) = (revoked_by IS NULL)),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, contact_id)
                REFERENCES hd_contact (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, invited_by_contact_id)
                REFERENCES hd_contact (workspace_id, id) ON DELETE SET NULL (invited_by_contact_id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_ticket_share_active ON hd_ticket_share (ticket_id, contact_id) "
        "WHERE revoked_at IS NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_share_contact ON hd_ticket_share (contact_id) "
        "WHERE revoked_at IS NULL"
    )
    for statement in tenant_rls_sql("hd_ticket_share"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ticket_share")
