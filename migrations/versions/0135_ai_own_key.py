"""AI Triage with the business's own AI key: where the key is kept. Additive only.

- `hd_ai_provider`: one per workspace. The AI provider an Admin chose for AI Triage
  (`bedrock`, `openai`, `google`, `anthropic`), the model (the Admin picks it; there is no
  default), the AWS region for Bedrock, the credentials sealed with the server's secret
  key (`cedesk.crypto`, bound to the workspace; the API shows only the key's last 4
  characters), a daily run limit, and the result of the last "Test connection".
  When Cevanos is connected, AI Triage keeps using Cevanos.
- `hd_ai_provider_usage`: one row per workspace and day (UTC): the own-key triage calls
  made (and how many failed) and the tokens the provider reported, for the daily limit and
  the usage shown in Settings. Counts only: no ticket text.
- `hd_triage_backfill` gets `engine` (what the backfill was confirmed on: `cevanos` or
  `own_key`) and `estimate_tokens` (the token estimate shown on an own key; credits stay
  for Cevanos).

Downgrade: the tables and the two columns go (the saved keys with them).

Revision ID: 0135
Revises: 0134
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0135"
down_revision: str | None = "0134"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_provider (
            workspace_id        uuid PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
            provider            text NOT NULL
                                CHECK (provider IN ('bedrock', 'openai', 'google', 'anthropic')),
            model               text NOT NULL CHECK (length(model) BETWEEN 1 AND 100),
            region              text CHECK (length(region) <= 30),
            credentials_sealed  bytea NOT NULL,
            key_hint            text NOT NULL CHECK (length(key_hint) <= 8),
            daily_limit         integer NOT NULL DEFAULT 500
                                CHECK (daily_limit BETWEEN 1 AND 100000),
            tested_at           timestamptz,
            test_ok             boolean,
            test_message        text CHECK (length(test_message) <= 300),
            updated_by          uuid,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            CHECK ((provider = 'bedrock') = (region IS NOT NULL)),
            FOREIGN KEY (workspace_id, updated_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (updated_by)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE hd_ai_provider_usage (
            workspace_id   uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            day            date NOT NULL,
            calls          integer NOT NULL DEFAULT 0 CHECK (calls >= 0),
            failed         integer NOT NULL DEFAULT 0 CHECK (failed >= 0),
            input_tokens   bigint NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
            output_tokens  bigint NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
            PRIMARY KEY (workspace_id, day)
        )
        """
    )
    for table in ("hd_ai_provider", "hd_ai_provider_usage"):
        for statement in tenant_rls_sql(table):
            op.execute(statement)
    op.execute(
        "ALTER TABLE hd_triage_backfill "
        "ADD COLUMN engine text NOT NULL DEFAULT 'cevanos' "
        "CHECK (engine IN ('cevanos', 'own_key')), "
        "ADD COLUMN estimate_tokens bigint CHECK (estimate_tokens >= 0)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_triage_backfill DROP COLUMN estimate_tokens, DROP COLUMN engine")
    op.execute("DROP TABLE hd_ai_provider_usage")
    op.execute("DROP TABLE hd_ai_provider")
