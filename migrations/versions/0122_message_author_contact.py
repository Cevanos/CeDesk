"""Who wrote a customer message, by contact id (review of item 21).

A colleague with access to a shared ticket writes customer messages on the requester's
ticket, saved with only a name. Erasing that person had to find their messages by name,
which could rename someone else with the same name and missed messages after a contact
merge. `author_contact_id` records the person; erasure and merge use it.

Revision ID: 0122
Revises: 0121
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0122"
down_revision: str | None = "0121"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE hd_message ADD COLUMN author_contact_id uuid")
    op.execute(
        "ALTER TABLE hd_message ADD CONSTRAINT hd_message_author_contact_fk "
        "FOREIGN KEY (workspace_id, author_contact_id) REFERENCES hd_contact (workspace_id, id) "
        "ON DELETE SET NULL (author_contact_id)"
    )
    op.execute(
        "CREATE INDEX hd_message_author_contact ON hd_message (author_contact_id) "
        "WHERE author_contact_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX hd_message_author_contact")
    op.execute("ALTER TABLE hd_message DROP CONSTRAINT hd_message_author_contact_fk")
    op.execute("ALTER TABLE hd_message DROP COLUMN author_contact_id")
