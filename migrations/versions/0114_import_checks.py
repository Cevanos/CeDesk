"""Imports: record checks and sign-off (PDF 04, "a migration you can sign off").

- `hd_import_check`: an imported ticket whose saved record doesn't match what the source
  said (`problems`: messages, attachments, tags, status, priority, fields, csat). Only
  tickets with a problem have a row; what the source said for every ticket is kept in
  `hd_import_seen.seen` (key `check`). `expected` and `saved` are the two sides, as counts,
  values and keys (never message text). `changed`: the problems a recheck found that weren't
  there at import, so something was changed in CeDesk since. `state` `open`, or `accepted`
  when an Admin signed the import off with its exceptions. A sync look or an import run
  again that rewrites the ticket replaces its row. Goes with the run and with the ticket.
- `hd_import_run`: who signed the import off, when, their note, and how many exceptions
  (open checks and open failures) they accepted. Signed off once.
- `hd_import_event` kind `signed_off`. The kind check is the full current list (0038, 0055,
  0058) plus the new kind.

Downgrade deletes the `signed_off` events (the audit log keeps its own entry), restores the
kind list, and drops the table and the sign-off columns. Nothing imported is touched.

Revision ID: 0114
Revises: 0113
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0114"
down_revision: str | None = "0113"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = (
    "'connected', 'started', 'finished', 'failed', 'sync_stopped', 'credentials_deleted', "
    "'resumed', 'credentials_updated'"
)
CHECK = "ALTER TABLE hd_import_event ADD CONSTRAINT hd_import_event_kind_check CHECK (kind IN ({}))"
PROBLEMS = "'messages', 'attachments', 'tags', 'status', 'priority', 'fields', 'csat'"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE hd_import_run
            ADD COLUMN signed_off_by        uuid,
            ADD COLUMN signed_off_at        timestamptz,
            ADD COLUMN sign_off_note        text CHECK (length(sign_off_note) <= 2000),
            ADD COLUMN accepted_exceptions  integer CHECK (accepted_exceptions >= 0),
            ADD CONSTRAINT hd_import_run_sign_off_check
                CHECK ((signed_off_at IS NULL) = (accepted_exceptions IS NULL)),
            ADD CONSTRAINT hd_import_run_signed_off_by_fkey
                FOREIGN KEY (workspace_id, signed_off_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (signed_off_by)
        """
    )
    op.execute(
        f"""
        CREATE TABLE hd_import_check (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            run_id        uuid NOT NULL,
            ticket_id     uuid NOT NULL,
            external_id   text NOT NULL CHECK (length(external_id) BETWEEN 1 AND 200),
            expected      jsonb NOT NULL CHECK (jsonb_typeof(expected) = 'object'),
            saved         jsonb NOT NULL CHECK (jsonb_typeof(saved) = 'object'),
            problems      text[] NOT NULL
                          CHECK (cardinality(problems) > 0 AND problems <@ ARRAY[{PROBLEMS}]),
            changed       text[] NOT NULL DEFAULT '{{}}' CHECK (changed <@ problems),
            state         text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'accepted')),
            checked_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, run_id, ticket_id),
            FOREIGN KEY (workspace_id, run_id)
                REFERENCES hd_import_run (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    # A run's checks, last checked first (the list an Admin reads).
    op.execute(
        "CREATE INDEX hd_import_check_run "
        "ON hd_import_check (workspace_id, run_id, checked_at DESC, id)"
    )
    # A ticket written again: its old row goes.
    op.execute("CREATE INDEX hd_import_check_ticket ON hd_import_check (workspace_id, ticket_id)")
    for statement in tenant_rls_sql("hd_import_check"):
        op.execute(statement)
    # A recheck reads the tickets a run last wrote, by what `hd_import_seen` recorded.
    op.execute(
        "CREATE INDEX hd_import_seen_check_run ON hd_import_seen "
        "(workspace_id, (seen -> 'check' ->> 'run'), ticket_id)"
    )
    op.execute("ALTER TABLE hd_import_event DROP CONSTRAINT hd_import_event_kind_check")
    op.execute(CHECK.format(KINDS + ", 'signed_off'"))


def downgrade() -> None:
    op.execute("ALTER TABLE hd_import_event NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_import_event WHERE kind = 'signed_off'")
    op.execute("ALTER TABLE hd_import_event FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_import_event DROP CONSTRAINT hd_import_event_kind_check")
    op.execute(CHECK.format(KINDS))
    op.execute("DROP INDEX hd_import_seen_check_run")
    op.execute("DROP TABLE hd_import_check")
    op.execute(
        "ALTER TABLE hd_import_run DROP CONSTRAINT hd_import_run_signed_off_by_fkey, "
        "DROP CONSTRAINT hd_import_run_sign_off_check, DROP COLUMN accepted_exceptions, "
        "DROP COLUMN sign_off_note, DROP COLUMN signed_off_at, DROP COLUMN signed_off_by"
    )
