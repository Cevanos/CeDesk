"""A running timer on the time log (whitespace item 24).

- `hd_time_timer`: the one timer an agent has running, on one ticket. Stopping it writes
  an ordinary `hd_time_log` entry (0033) and removes this row, so reports, the archive and
  the privacy erase keep reading only the log. One row per member.
- Goes with the ticket (also when it moves to the archive: a running timer is a working
  state, not history) and with the member.

Revision ID: 0116
Revises: 0115
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0116"
down_revision: str | None = "0115"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_time_timer (
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            member_id     uuid NOT NULL,
            ticket_id     uuid NOT NULL,
            started_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (workspace_id, member_id),
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX hd_time_timer_ticket ON hd_time_timer (workspace_id, ticket_id)")
    for statement in tenant_rls_sql("hd_time_timer"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_time_timer")
