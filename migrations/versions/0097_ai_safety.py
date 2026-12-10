"""AI safety (AI-native plan PR 4, G4 + G5).

- `hd_ai_settings.guardrails`: the workspace's safety settings (`GET/PUT /ai/guardrails`):
  allowed link hosts, block words, who the AI never handles alone (VIP, negative mood,
  first contact, reopened too often) and the largest amount it may propose. `{}`: the
  defaults (domain/guardrails.py). One JSON object per workspace, beside the off switch.

Revision ID: 0097
Revises: 0096
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0097"
down_revision: str | None = "0096"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_ai_settings ADD COLUMN guardrails jsonb NOT NULL DEFAULT '{}' "
        "CHECK (jsonb_typeof(guardrails) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN guardrails")
