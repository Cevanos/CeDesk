"""The AI foundation (AI-native plan, PR 2): the tables every AI feature builds on.

- `hd_ai_settings` (one row per workspace, made when first needed): the emergency switch
  (`off`, why, who, when) and the daily cap of AI calls (default 200, decision D14; 0: no
  AI calls). The switch and the cap are set by routes in later PRs.
- `hd_ai_state` (one row per workspace): Cevanos's health for it, as CeDesk saw it.
  `down` after 3 failed calls within 5 minutes; a probe of `/v1/me` brings it back.
  `credits_exhausted` after a 402. The last credit balance Cevanos reported.
- `hd_ai_action`: one row per AI call or AI action: which feature, who asked, on which
  ticket, how it ended, the credits it used and Cevanos's request id. **No customer text**
  (ids, states and short error lines only), so it needs nothing in the privacy export; a
  deleted ticket takes its rows along.
- `hd_ai_job`: AI work done in the background, never while a person waits. At most one
  waiting or running job per dedupe key. Retried at 1, 5 and 15 minutes.
- `hd_ai_usage`: AI calls per workspace, day (UTC) and feature: calls, failed, credits.

Revision ID: 0095
Revises: 0094
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0095"
down_revision: str | None = "0094"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("hd_ai_settings", "hd_ai_state", "hd_ai_action", "hd_ai_job", "hd_ai_usage")


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_settings (
            workspace_id  uuid PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
            off           boolean NOT NULL DEFAULT false,
            off_reason    text CHECK (length(off_reason) <= 300),
            off_by        uuid,
            off_at        timestamptz,
            daily_cap     integer NOT NULL DEFAULT 200 CHECK (daily_cap BETWEEN 0 AND 1000000),
            updated_by    uuid,
            updated_at    timestamptz NOT NULL DEFAULT now(),
            CHECK (off = (off_at IS NOT NULL)),
            FOREIGN KEY (workspace_id, off_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (off_by),
            FOREIGN KEY (workspace_id, updated_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (updated_by)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE hd_ai_state (
            workspace_id          uuid PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE,
            health                text NOT NULL DEFAULT 'ok'
                                      CHECK (health IN ('ok', 'down', 'credits_exhausted')),
            since                 timestamptz NOT NULL DEFAULT now(),
            failures              integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
            first_failure_at      timestamptz,
            next_probe_at         timestamptz,
            reason                text CHECK (length(reason) <= 300),
            credits_remaining     numeric(14, 2),
            credits_checked_at    timestamptz,
            updated_at            timestamptz NOT NULL DEFAULT now(),
            CHECK (health = 'ok' OR next_probe_at IS NOT NULL)
        )
        """
    )
    op.execute("CREATE INDEX hd_ai_state_probe ON hd_ai_state (next_probe_at) WHERE health <> 'ok'")
    op.execute(
        """
        CREATE TABLE hd_ai_action (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            feature       text NOT NULL CHECK (feature ~ '^[a-z_]{1,40}$'),
            kind          text NOT NULL CHECK (kind ~ '^[a-z_]{1,40}$'),
            state         text NOT NULL DEFAULT 'requested' CHECK (state IN
                              ('requested', 'done', 'failed', 'blocked', 'undone')),
            member_id     uuid,
            ticket_id     uuid,
            credits       numeric(14, 2) CHECK (credits >= 0),
            request_id    text CHECK (length(request_id) <= 100),
            error         text CHECK (length(error) <= 300),
            created_at    timestamptz NOT NULL DEFAULT now(),
            finished_at   timestamptz,
            UNIQUE (workspace_id, id),
            CHECK ((state = 'requested') = (finished_at IS NULL)),
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (member_id),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX hd_ai_action_recent ON hd_ai_action (workspace_id, created_at DESC)")
    op.execute(
        "CREATE INDEX hd_ai_action_ticket ON hd_ai_action (workspace_id, ticket_id, created_at) "
        "WHERE ticket_id IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE hd_ai_job (
            id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id    uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            feature         text NOT NULL CHECK (feature ~ '^[a-z_]{1,40}$'),
            kind            text NOT NULL CHECK (kind ~ '^[a-z_]{1,40}$'),
            target_id       uuid,
            dedupe_key      text NOT NULL CHECK (length(dedupe_key) BETWEEN 1 AND 200),
            state           text NOT NULL DEFAULT 'queued' CHECK (state IN
                                ('queued', 'running', 'done', 'failed', 'skipped',
                                 'cancelled')),
            run_after       timestamptz NOT NULL DEFAULT now(),
            attempts        integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 10),
            claimed_until   timestamptz,
            last_error      text CHECK (length(last_error) <= 300),
            ai_action_id    uuid,
            created_at      timestamptz NOT NULL DEFAULT now(),
            finished_at     timestamptz,
            CHECK ((state IN ('queued', 'running')) = (finished_at IS NULL)),
            CHECK ((state = 'running') = (claimed_until IS NOT NULL)),
            FOREIGN KEY (workspace_id, ai_action_id)
                REFERENCES hd_ai_action (workspace_id, id) ON DELETE SET NULL (ai_action_id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_ai_job_once ON hd_ai_job (workspace_id, dedupe_key) "
        "WHERE state IN ('queued', 'running')"
    )
    op.execute(
        "CREATE INDEX hd_ai_job_due ON hd_ai_job (workspace_id, run_after) WHERE state = 'queued'"
    )
    op.execute(
        "CREATE INDEX hd_ai_job_running ON hd_ai_job (workspace_id, claimed_until) "
        "WHERE state = 'running'"
    )
    op.execute(
        "CREATE INDEX hd_ai_job_finished ON hd_ai_job (workspace_id, finished_at) "
        "WHERE finished_at IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE hd_ai_usage (
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            day           date NOT NULL,
            feature       text NOT NULL CHECK (feature ~ '^[a-z_]{1,40}$'),
            calls         integer NOT NULL DEFAULT 0 CHECK (calls >= 0),
            failed        integer NOT NULL DEFAULT 0 CHECK (failed >= 0),
            credits       numeric(14, 2) NOT NULL DEFAULT 0 CHECK (credits >= 0),
            PRIMARY KEY (workspace_id, day, feature)
        )
        """
    )
    for table in TABLES:
        for statement in tenant_rls_sql(table):
            op.execute(statement)


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
