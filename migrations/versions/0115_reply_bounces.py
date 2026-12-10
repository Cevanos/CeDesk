"""Bounced ticket replies (whitespace batch 3, PDF item 13).

- `hd_email_out`: a reply can be `bounced` (the mail server said it can't be delivered),
  with when, the status code (5.1.1), the server's reason and the address that bounced.
  Matched by the reply's Message-ID, so an index on it (lower-cased, as matched).
- Notification kind `reply_bounced`: the assignee hears that the customer never got it.

Revision ID: 0115
Revises: 0114
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0115"
down_revision: str | None = "0114"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0096's list (the last change to the kinds).
KINDS = (
    "'mention', 'assigned', 'customer_reply', 'sla_breach', 'approval', 'task', "
    "'task_overdue', 'child_resolved', 'side_reply', 'handover', 'snooze_ended', 'following', "
    "'incident', 'ai_low_credits', 'ai_paused'"
)


def _kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_notification DROP CONSTRAINT hd_notification_kind_check")
    op.execute(
        "ALTER TABLE hd_notification ADD CONSTRAINT hd_notification_kind_check "
        f"CHECK (kind IN ({allowed}))"
    )


def _statuses(allowed: str) -> None:
    op.execute("ALTER TABLE hd_email_out DROP CONSTRAINT hd_email_out_status_check")
    op.execute(
        "ALTER TABLE hd_email_out ADD CONSTRAINT hd_email_out_status_check "
        f"CHECK (status IN ({allowed}))"
    )


def upgrade() -> None:
    _statuses("'pending', 'sent', 'failed', 'bounced'")
    op.execute(
        "ALTER TABLE hd_email_out "
        "ADD COLUMN bounced_at timestamptz, "
        "ADD COLUMN bounce_status text CHECK (length(bounce_status) <= 20), "
        "ADD COLUMN bounce_reason text CHECK (length(bounce_reason) <= 300), "
        "ADD COLUMN bounced_address text CHECK (length(bounced_address) <= 254)"
    )
    op.execute(
        "CREATE INDEX hd_email_out_header_id "
        "ON hd_email_out (workspace_id, lower(header_message_id)) "
        "WHERE header_message_id IS NOT NULL"
    )
    _kinds(f"{KINDS}, 'reply_bounced'")


def downgrade() -> None:
    # Row changes across every workspace: the owner lifts forced RLS for them.
    op.execute("ALTER TABLE hd_notification NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_notification WHERE kind = 'reply_bounced'")
    op.execute("ALTER TABLE hd_notification FORCE ROW LEVEL SECURITY")
    _kinds(KINDS)
    op.execute("DROP INDEX hd_email_out_header_id")
    op.execute("ALTER TABLE hd_email_out NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE hd_email_out SET status = 'failed' WHERE status = 'bounced'")
    op.execute("ALTER TABLE hd_email_out FORCE ROW LEVEL SECURITY")
    op.execute(
        "ALTER TABLE hd_email_out DROP COLUMN bounced_at, DROP COLUMN bounce_status, "
        "DROP COLUMN bounce_reason, DROP COLUMN bounced_address"
    )
    _statuses("'pending', 'sent', 'failed'")
