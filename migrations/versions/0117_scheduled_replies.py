"""Replies scheduled to be sent later (whitespace item 19).

They stay separate from `hd_message` until their due time, so customers cannot see them
and none of a reply's side effects happen early. Notification kind `scheduled_reply`
tells an author when a scheduled reply is returned or fails.

Revision ID: 0117
Revises: 0116
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0117"
down_revision: str | None = "0116"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0115's list, including the kind it added.
KINDS = (
    "'mention', 'assigned', 'customer_reply', 'sla_breach', 'approval', 'task', "
    "'task_overdue', 'child_resolved', 'side_reply', 'handover', 'snooze_ended', 'following', "
    "'incident', 'ai_low_credits', 'ai_paused', 'reply_bounced'"
)


def _kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_notification DROP CONSTRAINT hd_notification_kind_check")
    op.execute(
        "ALTER TABLE hd_notification ADD CONSTRAINT hd_notification_kind_check "
        f"CHECK (kind IN ({allowed}))"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_scheduled_reply (
            id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id             uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id                uuid NOT NULL,
            member_id                uuid,
            body                     text NOT NULL,
            attachment_ids           uuid[] NOT NULL DEFAULT '{}',
            send_at                  timestamptz NOT NULL,
            hold_if_replied          boolean NOT NULL DEFAULT false,
            resolved_when_scheduled  boolean NOT NULL DEFAULT false,
            status                   text NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'sent', 'cancelled', 'failed', 'returned')),
            reason                   text,
            armed_at                 timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_scheduled_reply_due ON hd_scheduled_reply (workspace_id, send_at) "
        "WHERE status = 'scheduled'"
    )
    op.execute(
        "CREATE INDEX hd_scheduled_reply_ticket ON hd_scheduled_reply (workspace_id, ticket_id)"
    )
    op.execute(
        "CREATE INDEX hd_scheduled_reply_author ON hd_scheduled_reply (workspace_id, member_id) "
        "WHERE status IN ('scheduled', 'returned')"
    )
    for statement in tenant_rls_sql("hd_scheduled_reply"):
        op.execute(statement)
    _kinds(f"{KINDS}, 'scheduled_reply'")


def downgrade() -> None:
    # Row changes across every workspace: the owner lifts forced RLS for them.
    op.execute("ALTER TABLE hd_notification NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_notification WHERE kind = 'scheduled_reply'")
    op.execute("ALTER TABLE hd_notification FORCE ROW LEVEL SECURITY")
    _kinds(KINDS)
    op.execute("DROP TABLE hd_scheduled_reply")
