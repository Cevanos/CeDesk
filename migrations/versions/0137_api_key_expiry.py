"""API keys can expire. Additive only.

- `hd_api_key.expires_at`: when the key stops working. NULL (every key made before this):
  it works until an Admin revokes it.

Rotating a key replaces its hash in place and needs no column.

Downgrade: the column goes, so keys that had an end work until they are revoked.

(0136 is used by another change that is not merged yet. When it lands, `down_revision`
here becomes "0136".)

Revision ID: 0137
Revises: 0135
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0137"
down_revision: str | None = "0135"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE hd_api_key ADD COLUMN expires_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE hd_api_key DROP COLUMN expires_at")
