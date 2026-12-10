"""AI usage and Admin rights (AI-native plan PR 3, G2 + G3).

- `hd_role.ai`: the custom-role right to manage AI (`Action.manage_ai`: limits,
  autonomy, guardrails, switching AI back on). Admins always have it.
- `hd_ai_settings.feature_caps`: per-feature daily caps, `{"draft": 50, ...}` (on top of
  the workspace's `daily_cap`).
- `hd_ai_state.credits_high`, `low_credits_at`: the highest credit balance Cevanos
  reported since the last low-credit notice, and when that notice went out. Admins get one
  bell notice when the balance falls under 10 % of `credits_high`; it can come again only
  after the balance goes back over that line.
- `hd_notification.kind` gains `ai_low_credits` and `ai_paused` (AI paused: Cevanos down
  or out of credits, PR 4). Both have no ticket.

Revision ID: 0096
Revises: 0095
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0096"
down_revision: str | None = "0095"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0088's list.
KINDS = (
    "'mention', 'assigned', 'customer_reply', 'sla_breach', 'approval', 'task', "
    "'task_overdue', 'child_resolved', 'side_reply', 'handover', 'snooze_ended', 'following', "
    "'incident'"
)
NEW_KINDS = "'ai_low_credits', 'ai_paused'"


def _kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_notification DROP CONSTRAINT hd_notification_kind_check")
    op.execute(
        "ALTER TABLE hd_notification ADD CONSTRAINT hd_notification_kind_check "
        f"CHECK (kind IN ({allowed}))"
    )


def upgrade() -> None:
    op.execute("ALTER TABLE hd_role ADD COLUMN ai boolean NOT NULL DEFAULT false")
    op.execute(
        "ALTER TABLE hd_ai_settings ADD COLUMN feature_caps jsonb NOT NULL DEFAULT '{}' "
        "CHECK (jsonb_typeof(feature_caps) = 'object')"
    )
    op.execute(
        "ALTER TABLE hd_ai_state ADD COLUMN credits_high numeric(14, 2), "
        "ADD COLUMN low_credits_at timestamptz"
    )
    _kinds(KINDS + ", " + NEW_KINDS)


def downgrade() -> None:
    op.execute("ALTER TABLE hd_notification NO FORCE ROW LEVEL SECURITY")
    op.execute(f"DELETE FROM hd_notification WHERE kind IN ({NEW_KINDS})")  # noqa: S608 (constants)
    op.execute("ALTER TABLE hd_notification FORCE ROW LEVEL SECURITY")
    _kinds(KINDS)
    op.execute("ALTER TABLE hd_ai_state DROP COLUMN credits_high, DROP COLUMN low_credits_at")
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN feature_caps")
    op.execute("ALTER TABLE hd_role DROP COLUMN ai")
