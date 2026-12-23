"""AI Triage, Phase 3 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C26-C33). Additive only.

- `hd_ai_triage`: the contract v1.2 answer blocks of a run: `next_action` (C28),
  `macro_suggestions` (C30), `article_suggestions` (C31), `ai_resolvable` (C29, with the
  `eligible` CeDesk worked out), and `backfill_id` (C33: the backfill a run belongs to).
- `hd_ticket.indexed_at` (C26): when the ticket's summary was last sent to Cevanos's
  similar-ticket index (NULL: not in it).
- `hd_macro_use` (C30): one row each time a person runs a macro on a ticket, with the
  ticket's AI intent then. "The macros agents use for this intent" is counted from it.
- `hd_rule_suggestion` (C32): rules mined from what people did after triage. Never a rule
  until an Admin accepts it.
- `hd_triage_backfill` (C33): one Admin-confirmed backfill: the range, the estimate, how
  far it got. At most one running per workspace.
- `hd_triage_settings`: `similar_index` (C26, off: summaries leave CeDesk only when an
  Admin turns it on), `agent_suggestions` (C27, off), and when the weekly rule mining and
  the nightly index check last ran.

Downgrade: the tables and columns go (backfill runs stay as runs, without their link).

Revision ID: 0134
Revises: 0133
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0134"
down_revision: str | None = "0133"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _object(column: str) -> str:
    return f"CHECK ({column} IS NULL OR jsonb_typeof({column}) = 'object')"


def _array(column: str) -> str:
    return f"CHECK ({column} IS NULL OR jsonb_typeof({column}) = 'array')"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_ai_triage "
        f"ADD COLUMN next_action jsonb {_object('next_action')}, "
        f"ADD COLUMN macro_suggestions jsonb {_array('macro_suggestions')}, "
        f"ADD COLUMN article_suggestions jsonb {_array('article_suggestions')}, "
        f"ADD COLUMN ai_resolvable jsonb {_object('ai_resolvable')}, "
        "ADD COLUMN backfill_id uuid"
    )
    op.execute(
        "CREATE INDEX hd_ai_triage_backfill ON hd_ai_triage (workspace_id, backfill_id) "
        "WHERE backfill_id IS NOT NULL"
    )
    op.execute("ALTER TABLE hd_ticket ADD COLUMN indexed_at timestamptz")
    op.execute(
        """
        CREATE TABLE hd_macro_use (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            macro_id      uuid NOT NULL,
            ticket_id     uuid NOT NULL,
            member_id     uuid,
            intent        text CHECK (length(intent) <= 40),
            used_at       timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (workspace_id, macro_id)
                REFERENCES hd_macro (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (member_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_macro_use_intent ON hd_macro_use (workspace_id, intent, used_at DESC) "
        "WHERE intent IS NOT NULL"
    )
    op.execute("CREATE INDEX hd_macro_use_ticket ON hd_macro_use (workspace_id, ticket_id)")
    op.execute(
        """
        CREATE TABLE hd_rule_suggestion (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            intent        text NOT NULL CHECK (length(intent) BETWEEN 1 AND 40),
            field         text NOT NULL CHECK (field IN ('team', 'priority', 'tag', 'type')),
            value         text NOT NULL CHECK (length(value) BETWEEN 1 AND 80),
            share         numeric(5, 4) NOT NULL CHECK (share BETWEEN 0 AND 1),
            tickets       integer NOT NULL CHECK (tickets >= 0),
            state         text NOT NULL DEFAULT 'open'
                              CHECK (state IN ('open', 'accepted', 'dismissed')),
            rule_id       uuid,
            decided_by    uuid,
            decided_at    timestamptz,
            mined_at      timestamptz NOT NULL DEFAULT now(),
            created_at    timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id),
            UNIQUE (workspace_id, intent, field, value),
            FOREIGN KEY (workspace_id, decided_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (decided_by)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE hd_triage_backfill (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id     uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            state            text NOT NULL DEFAULT 'running'
                                 CHECK (state IN ('running', 'stopped', 'done')),
            range_start      timestamptz NOT NULL,
            range_end        timestamptz NOT NULL,
            include_imported boolean NOT NULL DEFAULT false,
            total            integer NOT NULL CHECK (total >= 0),
            queued           integer NOT NULL DEFAULT 0 CHECK (queued >= 0),
            estimate_credits numeric(12, 2),
            estimate_basis   integer NOT NULL DEFAULT 0 CHECK (estimate_basis >= 0),
            after_created    timestamptz,
            after_id         uuid,
            confirmed_by     uuid,
            stopped_by       uuid,
            created_at       timestamptz NOT NULL DEFAULT now(),
            finished_at      timestamptz,
            CHECK (range_start < range_end),
            CHECK ((state = 'running') = (finished_at IS NULL)),
            UNIQUE (workspace_id, id),
            FOREIGN KEY (workspace_id, confirmed_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (confirmed_by),
            FOREIGN KEY (workspace_id, stopped_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (stopped_by)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_triage_backfill_one ON hd_triage_backfill (workspace_id) "
        "WHERE state = 'running'"
    )
    for table in ("hd_macro_use", "hd_rule_suggestion", "hd_triage_backfill"):
        for statement in tenant_rls_sql(table):
            op.execute(statement)
    op.execute(
        "ALTER TABLE hd_triage_settings "
        "ADD COLUMN similar_index boolean NOT NULL DEFAULT false, "
        "ADD COLUMN agent_suggestions boolean NOT NULL DEFAULT false, "
        "ADD COLUMN rules_mined_at timestamptz, "
        "ADD COLUMN index_checked_at timestamptz"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE hd_triage_settings DROP COLUMN similar_index, "
        "DROP COLUMN agent_suggestions, DROP COLUMN rules_mined_at, "
        "DROP COLUMN index_checked_at"
    )
    op.execute("DROP TABLE hd_triage_backfill")
    op.execute("DROP TABLE hd_rule_suggestion")
    op.execute("DROP TABLE hd_macro_use")
    op.execute("ALTER TABLE hd_ticket DROP COLUMN indexed_at")
    op.execute("DROP INDEX hd_ai_triage_backfill")
    op.execute(
        "ALTER TABLE hd_ai_triage DROP COLUMN next_action, DROP COLUMN macro_suggestions, "
        "DROP COLUMN article_suggestions, DROP COLUMN ai_resolvable, DROP COLUMN backfill_id"
    )
