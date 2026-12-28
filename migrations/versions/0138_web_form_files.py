"""Files on the public web form. `hd_portal_settings.web_form_files` (off by default): an
Admin must turn it on before anyone who isn't signed in can attach a file.

Revision ID: 0138
Revises: 0137
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0138"
down_revision: str | None = "0137"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_portal_settings ADD COLUMN web_form_files boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_portal_settings DROP COLUMN web_form_files")
