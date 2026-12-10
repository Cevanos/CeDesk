"""Duplicates and merge across languages (AI-native plan PR 16, Feature 13).

- `hd_ai_duplicate_check`: Cevanos's answer for one pair of tickets (`ticket_a` <
  `ticket_b`, as a "not a duplicate" dismissal), for what was sent (`input_hash`): asked
  once, and again only when what would be sent changes (a new customer message).
  `state`: waiting (queued), done (`same_problem` set), failed (no usable answer).
- `hd_message_translation`: a message in another language, stored beside the original
  (never instead of it). Goes with the message: an unmerge removes the copies and so their
  translations.
- `hd_ai_settings.team_language`: the language the team reads (default `en`).

Revision ID: 0106
Revises: 0105
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0106"
down_revision: str | None = "0105"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LANGUAGE = r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_duplicate_check (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            ticket_a      uuid NOT NULL,
            ticket_b      uuid NOT NULL,
            input_hash    text NOT NULL CHECK (length(input_hash) = 64),
            body          jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
            state         text NOT NULL DEFAULT 'waiting'
                              CHECK (state IN ('waiting', 'done', 'failed')),
            same_problem  boolean,
            confidence    numeric(3, 2) CHECK (confidence BETWEEN 0 AND 1),
            reason        text CHECK (length(reason) <= 300),
            languages     text[] CHECK (cardinality(languages) <= 2),
            ai_action_id  uuid,
            error         text CHECK (length(error) <= 300),
            created_at    timestamptz NOT NULL DEFAULT now(),
            checked_at    timestamptz,
            CHECK (ticket_a < ticket_b),
            CHECK (state <> 'done' OR same_problem IS NOT NULL),
            UNIQUE (workspace_id, ticket_a, ticket_b, input_hash),
            FOREIGN KEY (workspace_id, ticket_a)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_b)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_duplicate_check_b ON hd_ai_duplicate_check (workspace_id, ticket_b)"
    )
    op.execute(
        f"""
        CREATE TABLE hd_message_translation (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            message_id    uuid NOT NULL,
            language      text NOT NULL CHECK (language ~ '{LANGUAGE}'),
            source_language text CHECK (length(source_language) <= 20),
            text          text NOT NULL CHECK (length(text) BETWEEN 1 AND 20000),
            ai_action_id  uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, message_id, language),
            FOREIGN KEY (workspace_id, message_id)
                REFERENCES hd_message (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    for table in ("hd_ai_duplicate_check", "hd_message_translation"):
        for statement in tenant_rls_sql(table):
            op.execute(statement)
    op.execute(
        "ALTER TABLE hd_ai_settings ADD COLUMN team_language text NOT NULL DEFAULT 'en' "
        f"CHECK (team_language ~ '{LANGUAGE}')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN team_language")
    op.execute("DROP TABLE hd_message_translation")
    op.execute("DROP TABLE hd_ai_duplicate_check")
