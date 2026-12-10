"""Planned leave with ticket cover (whitespace item 23).

- `hd_agent_leave`: one planned absence of a member. At `starts_at` the member's status
  becomes Offline (their earlier status is kept in `saved_status`) and tickets are handed
  over: `scope` says which (`due`: the ones that need attention before the leave ends,
  `all`: every unresolved one), `cover_mode` to whom (`agent`: a named cover agent, `team`:
  routed one by one across their team by skill and capacity, `none`: nobody, the status
  only). At `ends_at` the status comes back.
- Statuses: `scheduled`, `activating` (the hand-over is still going, a batch per worker
  pass), `active`, `ended` (also an early end), `cancelled` (before it started).
- `hd_agent_leave_move`: every ticket a leave moved, from whom, to whom (null: left
  unassigned) and when. It is the exact list behind the counts, and what the SLA
  explanation reads to say a ticket was handed over for leave cover.
- Both go with the member (and, for a move, with its ticket and leave). A member leaving
  only clears their name from a row.
- A move row with `failed` set is a ticket the hand-over could not move: it stays with the
  leaver and is not tried again. The counts of moved, unassigned and failed tickets are
  worked out from these rows when a leave is read, so they always match them and nothing in
  the reply path has to update the leave row.

Revision ID: 0118
Revises: 0117
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0118"
down_revision: str | None = "0117"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_agent_leave (
            id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id      uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            member_id         uuid NOT NULL,
            starts_at         timestamptz NOT NULL,
            ends_at           timestamptz NOT NULL,
            scope             text NOT NULL CHECK (scope IN ('due', 'all')),
            cover_mode        text NOT NULL CHECK (cover_mode IN ('agent', 'team', 'none')),
            cover_member_id   uuid,
            status            text NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'activating', 'active', 'ended', 'cancelled')),
            saved_status      text,
            created_by        uuid,
            CHECK (ends_at > starts_at),
            UNIQUE (workspace_id, id),
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, cover_member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (cover_member_id),
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_agent_leave_member ON hd_agent_leave (workspace_id, member_id, starts_at)"
    )
    op.execute(
        "CREATE INDEX hd_agent_leave_running ON hd_agent_leave (workspace_id, status, starts_at) "
        "WHERE status IN ('scheduled', 'activating', 'active')"
    )
    for statement in tenant_rls_sql("hd_agent_leave"):
        op.execute(statement)
    op.execute(
        """
        CREATE TABLE hd_agent_leave_move (
            workspace_id    uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            leave_id        uuid NOT NULL,
            ticket_id       uuid NOT NULL,
            from_member_id  uuid,
            to_member_id    uuid,
            failed          boolean NOT NULL DEFAULT false,
            moved_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (leave_id, ticket_id),
            FOREIGN KEY (workspace_id, leave_id)
                REFERENCES hd_agent_leave (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, from_member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (from_member_id),
            FOREIGN KEY (workspace_id, to_member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (to_member_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_agent_leave_move_ticket "
        "ON hd_agent_leave_move (workspace_id, ticket_id, moved_at)"
    )
    for statement in tenant_rls_sql("hd_agent_leave_move"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_agent_leave_move")
    op.execute("DROP TABLE hd_agent_leave")
