"""AI action log and Undo, and the "sent by AI" label (AI-native plan PR 5, Feature A, G7).

- `hd_ai_action` keeps what the AI did or proposed: `target`, `autonomy`, `reason`,
  `confidence`, `sources`, `proposed`, `before`, `after`, `reversible`, who decided and
  when, `verified_at` (CeDesk read the ticket back and saw the change), who undid it and
  when, and `undo_of`. New states for the life of a proposal (`suggested`,
  `awaiting_approval`, `approved`, `rejected`, `expired`, `executing`, `discarded`).
  The row now outlives its ticket (no foreign key: an archived or deleted ticket keeps its
  AI history, plan rule A6); a privacy erase blanks its text.
- `hd_message.sent_by_ai`, `ai_action_id`: a message the AI sent, or an AI draft a person
  sent unchanged. Shown in the thread, the portal and the email (can't be hidden, D6).
- `hd_ai_settings.label_text` (default "Sent by AI") and `undo_days` (default 7, D8).

Revision ID: 0098
Revises: 0097
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0098"
down_revision: str | None = "0097"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATES = "('requested', 'done', 'failed', 'blocked', 'undone')"
STATES = (
    "('requested', 'blocked', 'suggested', 'awaiting_approval', 'approved', 'rejected', "
    "'expired', 'executing', 'done', 'failed', 'undone', 'discarded')"
)
OPEN = "('requested', 'suggested', 'awaiting_approval', 'approved', 'executing')"


def upgrade() -> None:
    op.execute("ALTER TABLE hd_ai_action DROP CONSTRAINT hd_ai_action_workspace_id_ticket_id_fkey")
    op.execute("ALTER TABLE hd_ai_action DROP CONSTRAINT hd_ai_action_state_check")
    op.execute("ALTER TABLE hd_ai_action DROP CONSTRAINT hd_ai_action_check")
    op.execute(
        f"""
        ALTER TABLE hd_ai_action
            ADD CONSTRAINT hd_ai_action_state_check CHECK (state IN {STATES}),
            ADD CONSTRAINT hd_ai_action_check CHECK ((state IN {OPEN}) = (finished_at IS NULL)),
            ADD COLUMN target      jsonb CHECK (jsonb_typeof(target) = 'object'),
            ADD COLUMN autonomy    text CHECK (autonomy IN
                                       ('off', 'suggest', 'ask_first', 'automatic')),
            ADD COLUMN reason      text CHECK (length(reason) <= 1000),
            ADD COLUMN confidence  numeric(4, 3) CHECK (confidence BETWEEN 0 AND 1),
            ADD COLUMN sources     jsonb NOT NULL DEFAULT '[]'
                                       CHECK (jsonb_typeof(sources) = 'array'),
            ADD COLUMN proposed    jsonb CHECK (jsonb_typeof(proposed) = 'object'),
            ADD COLUMN before      jsonb CHECK (jsonb_typeof(before) = 'object'),
            ADD COLUMN after       jsonb CHECK (jsonb_typeof(after) = 'object'),
            ADD COLUMN reversible  boolean NOT NULL DEFAULT false,
            ADD COLUMN decided_by  uuid,
            ADD COLUMN decided_at  timestamptz,
            ADD COLUMN verified_at timestamptz,
            ADD COLUMN undone_by   uuid,
            ADD COLUMN undone_at   timestamptz,
            ADD COLUMN undo_of     uuid,
            ADD CONSTRAINT hd_ai_action_undone CHECK ((state = 'undone') = (undone_at IS NOT NULL)),
            ADD FOREIGN KEY (workspace_id, decided_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (decided_by),
            ADD FOREIGN KEY (workspace_id, undone_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (undone_by),
            ADD FOREIGN KEY (workspace_id, undo_of)
                REFERENCES hd_ai_action (workspace_id, id) ON DELETE SET NULL (undo_of)
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_action_waiting ON hd_ai_action (workspace_id, created_at) "
        "WHERE state IN ('suggested', 'awaiting_approval')"
    )
    op.execute(
        """
        ALTER TABLE hd_message
            ADD COLUMN sent_by_ai   boolean NOT NULL DEFAULT false,
            ADD COLUMN ai_action_id uuid,
            ADD FOREIGN KEY (workspace_id, ai_action_id)
                REFERENCES hd_ai_action (workspace_id, id) ON DELETE SET NULL (ai_action_id)
        """
    )
    op.execute(
        """
        ALTER TABLE hd_ai_settings
            ADD COLUMN label_text text CHECK (length(label_text) BETWEEN 1 AND 60),
            ADD COLUMN undo_days  integer NOT NULL DEFAULT 7 CHECK (undo_days BETWEEN 1 AND 30)
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN label_text, DROP COLUMN undo_days")
    op.execute("ALTER TABLE hd_message DROP COLUMN ai_action_id, DROP COLUMN sent_by_ai")
    op.execute("DROP INDEX hd_ai_action_waiting")
    # Rows of tickets that are gone can't keep a ticket key: they go with the downgrade.
    op.execute("ALTER TABLE hd_ai_action NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM hd_ai_action a WHERE a.ticket_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM hd_ticket t WHERE t.workspace_id = a.workspace_id AND t.id = a.ticket_id)"
    )
    op.execute(
        f"UPDATE hd_ai_action SET state = CASE WHEN state IN {OPEN} THEN 'requested' "  # noqa: S608
        "WHEN state IN ('rejected', 'expired', 'discarded') THEN 'blocked' ELSE state END, "
        f"finished_at = CASE WHEN state IN {OPEN} THEN NULL ELSE finished_at END"
    )
    op.execute("ALTER TABLE hd_ai_action FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        ALTER TABLE hd_ai_action
            DROP CONSTRAINT hd_ai_action_undone,
            DROP COLUMN target, DROP COLUMN autonomy, DROP COLUMN reason,
            DROP COLUMN confidence, DROP COLUMN sources, DROP COLUMN proposed,
            DROP COLUMN before, DROP COLUMN after, DROP COLUMN reversible,
            DROP COLUMN decided_by, DROP COLUMN decided_at, DROP COLUMN verified_at,
            DROP COLUMN undone_by, DROP COLUMN undone_at, DROP COLUMN undo_of,
            DROP CONSTRAINT hd_ai_action_state_check,
            DROP CONSTRAINT hd_ai_action_check
        """
    )
    op.execute(
        f"""
        ALTER TABLE hd_ai_action
            ADD CONSTRAINT hd_ai_action_state_check CHECK (state IN {OLD_STATES}),
            ADD CONSTRAINT hd_ai_action_check CHECK ((state = 'requested') = (finished_at IS NULL)),
            ADD CONSTRAINT hd_ai_action_workspace_id_ticket_id_fkey
                FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        """
    )
