"""One customer, one issue (differentiator plan #1): duplicate suggestions and undoing a
merge.

- `hd_triage_settings.duplicate_window_days`: how far back (1-30 days, default 7) to look
  for a customer's other open tickets about the same thing.
- `hd_duplicate_dismissal`: an agent said "not a duplicate" for two tickets, so they are
  never suggested together again. Stored once per pair, the smaller id first, as
  `hd_link`. Ids only.
- `hd_merge`: one row per merge (X1), so it can be undone. The source's messages and the
  copies the merge made of them (same order, so `copied_message_ids[i]` is the copy of
  `source_message_ids[i]`), the loose files, tasks and approvals that moved, and the
  source's status before it. Ids only. Merges made before this migration have no row,
  and can't be undone.

Revision ID: 0087
Revises: 0086
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0087"
down_revision: str | None = "0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("hd_duplicate_dismissal", "hd_merge")


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_triage_settings ADD COLUMN duplicate_window_days integer NOT NULL "
        "DEFAULT 7 CHECK (duplicate_window_days BETWEEN 1 AND 30)"
    )
    op.execute(
        """
        CREATE TABLE hd_duplicate_dismissal (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_a      uuid NOT NULL,
            ticket_b      uuid NOT NULL,
            dismissed_by  uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            CHECK (ticket_a < ticket_b),
            UNIQUE (workspace_id, ticket_a, ticket_b),
            FOREIGN KEY (workspace_id, ticket_a)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_b)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, dismissed_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (dismissed_by)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_duplicate_dismissal_b ON hd_duplicate_dismissal (workspace_id, ticket_b)"
    )
    op.execute(
        """
        CREATE TABLE hd_merge (
            id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id         uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            source_id            uuid NOT NULL,
            target_id            uuid NOT NULL,
            source_message_ids   uuid[] NOT NULL DEFAULT '{}',
            copied_message_ids   uuid[] NOT NULL DEFAULT '{}',
            moved_file_ids       uuid[] NOT NULL DEFAULT '{}',
            moved_task_ids       uuid[] NOT NULL DEFAULT '{}',
            moved_approval_ids   uuid[] NOT NULL DEFAULT '{}',
            source_status        text NOT NULL CHECK (source_status IN
                                     ('open', 'pending', 'resolved')),
            source_resolved_at   timestamptz,
            merged_by            uuid,
            merged_at            timestamptz NOT NULL DEFAULT now(),
            undone_by            uuid,
            undone_at            timestamptz,
            CHECK (source_id <> target_id),
            CHECK (cardinality(source_message_ids) = cardinality(copied_message_ids)),
            FOREIGN KEY (workspace_id, source_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, target_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, merged_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (merged_by),
            FOREIGN KEY (workspace_id, undone_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (undone_by)
        )
        """
    )
    # The merge still in force for a source: at most one.
    op.execute(
        "CREATE UNIQUE INDEX hd_merge_source_active ON hd_merge (workspace_id, source_id) "
        "WHERE undone_at IS NULL"
    )
    op.execute("CREATE INDEX hd_merge_target ON hd_merge (workspace_id, target_id)")
    for table in TABLES:
        for statement in tenant_rls_sql(table):
            op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_merge")
    op.execute("DROP TABLE hd_duplicate_dismissal")
    op.execute("ALTER TABLE hd_triage_settings DROP COLUMN duplicate_window_days")
