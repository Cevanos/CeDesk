"""The self-hosting control center (differentiator plan #10).

- `worker_heartbeat`: one row, the time the worker last finished a pass, so the control
  center can tell a stopped worker. Server-wide, not workspace data: no workspace id and
  no RLS (listed in tests/db/test_tenancy.py GLOBAL_TABLES).

Revision ID: 0090
Revises: 0089
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0090"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE worker_heartbeat (
            id  smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
            at  timestamptz NOT NULL
        )
        """
    )
    op.execute("REVOKE DELETE, TRUNCATE ON worker_heartbeat FROM cedesk_app")


def downgrade() -> None:
    op.execute("DROP TABLE worker_heartbeat")
