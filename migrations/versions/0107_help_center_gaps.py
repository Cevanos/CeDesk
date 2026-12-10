"""Help-center gaps (AI-native plan PR 15, Feature 9).

Without Cevanos (useful on its own):
- `hd_search_miss`: a public help-center search that found nothing: the words (at most
  200 characters), the page's language and the visitor's hashed id (as votes); never an
  IP address. Kept 90 days (decision D17).
- `hd_article_vote.reason`: why a visitor said "not helpful", when they said.

With Cevanos:
- `hd_ai_gap`: questions customers ask with no article, each with at least 3 examples
  (ticket ids and searches) and a draft. `state`: open, drafted (a person made the draft
  article: `article_id`), dismissed. The AI never publishes.
- `hd_ai_article_edit`: a suggested edit for an article with many "not helpful" votes,
  shown next to it, never applied.
- `hd_ai_settings.help_gaps_at`: when the nightly check last ran.

Revision ID: 0107
Revises: 0106
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0107"
down_revision: str | None = "0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("hd_search_miss", "hd_ai_gap", "hd_ai_article_edit")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_search_miss (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            query         text NOT NULL CHECK (length(query) BETWEEN 1 AND 200),
            locale        text CHECK (length(locale) <= 11),
            visitor_hash  bytea,
            at            timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX hd_search_miss_at ON hd_search_miss (workspace_id, at)")
    op.execute(
        "ALTER TABLE hd_article_vote ADD COLUMN reason text "
        "CHECK (length(reason) BETWEEN 1 AND 300), "
        "ADD CONSTRAINT hd_article_vote_reason_not_helpful CHECK (reason IS NULL OR NOT helpful)"
    )
    op.execute(
        """
        CREATE TABLE hd_ai_gap (
            id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id        uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            title               text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
            question_count      integer NOT NULL CHECK (question_count >= 3),
            example_ticket_ids  uuid[] NOT NULL DEFAULT '{}',
            example_searches    text[] NOT NULL DEFAULT '{}',
            draft_title         text CHECK (length(draft_title) BETWEEN 1 AND 200),
            draft_body          text CHECK (length(draft_body) <= 100000),
            article_id          uuid,
            state               text NOT NULL DEFAULT 'open'
                                    CHECK (state IN ('open', 'drafted', 'dismissed')),
            confidence          numeric(3, 2) CHECK (confidence BETWEEN 0 AND 1),
            ai_action_id        uuid,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            CHECK (cardinality(example_ticket_ids) + cardinality(example_searches) >= 3),
            CHECK (state <> 'drafted' OR article_id IS NOT NULL),
            FOREIGN KEY (workspace_id, article_id)
                REFERENCES hd_article (workspace_id, id) ON DELETE SET NULL (article_id)
        )
        """
    )
    op.execute("CREATE INDEX hd_ai_gap_state ON hd_ai_gap (workspace_id, state, created_at)")
    op.execute(
        """
        CREATE TABLE hd_ai_article_edit (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace (id) ON DELETE CASCADE,
            article_id    uuid NOT NULL,
            title         text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
            body          text NOT NULL CHECK (length(body) BETWEEN 1 AND 100000),
            reason        text CHECK (length(reason) <= 500),
            not_helpful   integer NOT NULL CHECK (not_helpful >= 0),
            ai_action_id  uuid,
            created_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, article_id),
            FOREIGN KEY (workspace_id, article_id)
                REFERENCES hd_article (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    for table in TABLES:
        for statement in tenant_rls_sql(table):
            op.execute(statement)
    op.execute("ALTER TABLE hd_ai_settings ADD COLUMN help_gaps_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE hd_ai_settings DROP COLUMN help_gaps_at")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
    op.execute(
        "ALTER TABLE hd_article_vote DROP CONSTRAINT hd_article_vote_reason_not_helpful, "
        "DROP COLUMN reason"
    )
