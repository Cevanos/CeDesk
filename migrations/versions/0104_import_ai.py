"""AI import mapping (AI-native plan PR 11, Feature 8).

- `hd_import_connection.ai_suggestions`: the AI's last suggestion for the source's groups,
  tags and custom fields (`{made_at, groups, tags, fields}`), shown in discover. Never
  applied by itself: the Admin sends the mapping they want with the run's options
  (`team_map`, `tag_map`, `field_map`).

Revision ID: 0104
Revises: 0103
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0104"
down_revision: str | None = "0103"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_import_connection ADD COLUMN ai_suggestions jsonb "
        "CHECK (jsonb_typeof(ai_suggestions) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_import_connection DROP COLUMN ai_suggestions")
