"""Customers can attach files in the portal. `hd_portal_settings.customer_files` (on by
default): off, and the portal refuses files with a reply or a new ticket.

Revision ID: 0130
Revises: 0129
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0130"
down_revision: str | None = "0129"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_portal_settings ADD COLUMN customer_files boolean NOT NULL DEFAULT true"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_portal_settings DROP COLUMN customer_files")
