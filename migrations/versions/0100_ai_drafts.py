"""Replies drafted in advance (AI-native plan PR 7, Feature 2).

- `hd_ai_draft`: the AI's reply draft for a ticket that waits on us, written after the
  customer's message `for_message_id`, with its `confidence` and `sources` (only articles
  CeDesk offered, D5). At most one `ready` draft per ticket; a new customer message makes
  it `stale`. A person sends it (`used`, or `edited` when more than 2 % changed), rejects
  it (`rejected` + reason), or it expires after 24 hours. `ai_action_id`: its reply in the
  AI action log. The ticket going away leaves the draft without one (SET NULL).

Revision ID: 0100
Revises: 0099
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0100"
down_revision: str | None = "0099"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_draft (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id     uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id        uuid,
            for_message_id   uuid,
            body             text NOT NULL CHECK (length(body) BETWEEN 1 AND 16000),
            confidence       numeric(4, 3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
            sources          jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(sources) = 'array'),
            state            text NOT NULL DEFAULT 'ready' CHECK (state IN
                                 ('ready', 'stale', 'used', 'edited', 'rejected', 'expired',
                                  'discarded')),
            reject_reason    text CHECK (reject_reason IN
                                 ('wrong_facts', 'tone', 'not_needed', 'other')),
            reject_note      text CHECK (length(reject_note) <= 300),
            ai_action_id     uuid,
            examples_used    integer NOT NULL DEFAULT 0 CHECK (examples_used >= 0),
            sent_message_id  uuid,
            edit_distance    numeric(4, 3) CHECK (edit_distance BETWEEN 0 AND 1),
            decided_by       uuid,
            decided_at       timestamptz,
            created_at       timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE SET NULL (ticket_id),
            FOREIGN KEY (workspace_id, for_message_id)
                REFERENCES hd_message (workspace_id, id) ON DELETE SET NULL (for_message_id),
            FOREIGN KEY (workspace_id, sent_message_id)
                REFERENCES hd_message (workspace_id, id) ON DELETE SET NULL (sent_message_id),
            FOREIGN KEY (workspace_id, ai_action_id)
                REFERENCES hd_ai_action (workspace_id, id) ON DELETE SET NULL (ai_action_id),
            FOREIGN KEY (workspace_id, decided_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (decided_by)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_ai_draft_ready ON hd_ai_draft (workspace_id, ticket_id) "
        "WHERE state = 'ready'"
    )
    op.execute(
        "CREATE INDEX hd_ai_draft_ticket ON hd_ai_draft (workspace_id, ticket_id, created_at)"
    )
    for statement in tenant_rls_sql("hd_ai_draft"):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE hd_ai_draft")
