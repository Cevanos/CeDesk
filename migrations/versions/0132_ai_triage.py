"""AI Triage, Phase 1 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md sections 11.1-11.5, 11.7).

- `hd_ai_triage`: one row per triage run: what Cevanos answered (only values CeDesk
  offered, checked before saving), each value's confidence, reason and evidence, the
  newest customer message it saw, its status and timings. The request text is never
  stored (only its sha256).
- `hd_triage_intent`: the workspace's own intents (what the customer wants), sent to
  Cevanos as a closed list. Used intents are never deleted, only made inactive.
- `hd_triage_feedback`: what a person did with a prediction (accepted, rejected,
  corrected).
- `hd_triage_settings` (0030) gains the AI Triage settings: mode (default `off`), the
  capabilities asked for, per-capability thresholds, channels, limits.
- `hd_ticket` gains the current AI values that filters and rules read (`ai_intent`,
  `ai_urgency`, `emotion`, `emotion_intensity`), `triage_state`, the latest applied run
  (`ai_triage_id`, `ai_triage_seq`), and `set_by`: who last set each field (person, rule,
  ai, routing, keywords), so a person's decision is never overwritten by AI or by an
  "AI Triage finished" rule. `assign_hold_until` is for the optional assignment hold.
- `hd_ai_job.payload`: what a job needs besides its target (the triage trigger and the
  message that caused it).
- `hd_rule.event` allows `ai_triaged` ("When AI Triage finishes").

Every new column on `hd_ticket` is nullable or has a constant default, so adding them does
not rewrite the table.

Revision ID: 0132
Revises: 0131
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0132"
down_revision: str | None = "0131"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_EVENTS = "'created', 'customer_replied', 'sla_breached', 'snooze_ended', 'time_passed'"
PRIORITIES = "'low', 'medium', 'high', 'urgent'"
TABLES = ("hd_ai_triage", "hd_triage_intent", "hd_triage_feedback")


def _event_check(events: str) -> None:
    op.execute("ALTER TABLE hd_rule DROP CONSTRAINT hd_rule_event_check")
    op.execute(
        f"ALTER TABLE hd_rule ADD CONSTRAINT hd_rule_event_check CHECK (event IN ({events}))"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_ai_triage (
            id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id       uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id          uuid NOT NULL,
            seq                bigint NOT NULL CHECK (seq >= 1),
            trigger            text NOT NULL CHECK (trigger IN
                                   ('created', 'reply', 'reopen', 'manual', 'backfill')),
            status             text NOT NULL CHECK (status IN
                                   ('applied', 'stored_only', 'stale', 'invalid', 'failed',
                                    'failed_apply', 'skipped_credits', 'skipped_cap',
                                    'skipped_gone')),
            mode               text NOT NULL CHECK (mode IN ('observe', 'suggest', 'automatic')),
            job_id             uuid,
            ai_action_id       uuid,
            input_message_id   uuid,
            input_hash         text CHECK (length(input_hash) <= 80),
            contract_version   text CHECK (length(contract_version) <= 20),
            intent             text CHECK (length(intent) <= 40),
            category           text CHECK (length(category) <= 80),
            urgency            text CHECK (urgency IN ("""
        + PRIORITIES
        + """)),
            impact             text CHECK (length(impact) <= 40),
            sentiment          text CHECK (sentiment IN ('positive', 'neutral', 'negative')),
            emotion            text CHECK (length(emotion) <= 40),
            emotion_intensity  numeric(3, 2) CHECK (emotion_intensity BETWEEN 0 AND 1),
            language           text CHECK (length(language) <= 20),
            type_id            uuid,
            suggested_team_id  uuid,
            tags               jsonb CHECK (tags IS NULL OR jsonb_typeof(tags) = 'array'),
            summary            text CHECK (length(summary) <= 300),
            entities           jsonb CHECK (entities IS NULL OR jsonb_typeof(entities) = 'array'),
            no_reply_needed    boolean,
            no_reply_kind      text CHECK (length(no_reply_kind) <= 40),
            history_signals    jsonb CHECK (history_signals IS NULL
                                            OR jsonb_typeof(history_signals) = 'object'),
            confidences        jsonb NOT NULL DEFAULT '{}'
                                   CHECK (jsonb_typeof(confidences) = 'object'),
            reasons            jsonb NOT NULL DEFAULT '{}'
                                   CHECK (jsonb_typeof(reasons) = 'object'),
            evidence           jsonb NOT NULL DEFAULT '{}'
                                   CHECK (jsonb_typeof(evidence) = 'object'),
            dropped            text[] NOT NULL DEFAULT '{}',
            changed            text[] NOT NULL DEFAULT '{}',
            applied            jsonb NOT NULL DEFAULT '{}'
                                   CHECK (jsonb_typeof(applied) = 'object'),
            previous_run_id    uuid,
            credits            numeric(12, 4) CHECK (credits >= 0),
            latency_ms         integer CHECK (latency_ms >= 0),
            error              text CHECK (length(error) <= 300),
            requested_by       uuid,
            created_at         timestamptz NOT NULL DEFAULT now(),
            applied_at         timestamptz,
            UNIQUE (workspace_id, id),
            UNIQUE (workspace_id, ticket_id, seq),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ai_action_id)
                REFERENCES hd_ai_action (workspace_id, id) ON DELETE SET NULL (ai_action_id),
            FOREIGN KEY (workspace_id, requested_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (requested_by)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_triage_ticket ON hd_ai_triage (workspace_id, ticket_id, seq DESC)"
    )
    op.execute("CREATE INDEX hd_ai_triage_recent ON hd_ai_triage (workspace_id, created_at DESC)")
    op.execute(
        "CREATE INDEX hd_ai_triage_intent ON hd_ai_triage (workspace_id, intent) "
        "WHERE status = 'applied'"
    )
    op.execute(
        """
        CREATE TABLE hd_triage_intent (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id   uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            key            text NOT NULL CHECK (key ~ '^[a-z0-9_]{2,40}$'),
            label          text NOT NULL CHECK (length(label) BETWEEN 1 AND 60),
            description    text NOT NULL DEFAULT '' CHECK (length(description) <= 300),
            category       text CHECK (length(category) BETWEEN 1 AND 80),
            team_id        uuid,
            active         boolean NOT NULL DEFAULT true,
            position       integer NOT NULL DEFAULT 0,
            created_by     uuid,
            updated_by     uuid,
            created_at     timestamptz NOT NULL DEFAULT now(),
            updated_at     timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, id),
            UNIQUE (workspace_id, key),
            FOREIGN KEY (workspace_id, team_id)
                REFERENCES hd_team (workspace_id, id) ON DELETE SET NULL (team_id),
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by),
            FOREIGN KEY (workspace_id, updated_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (updated_by)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE hd_triage_feedback (
            id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id   uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id      uuid NOT NULL,
            run_id         uuid,
            field          text NOT NULL CHECK (field ~ '^[a-z_]{1,40}$'),
            verdict        text NOT NULL CHECK (verdict IN
                               ('accepted', 'rejected', 'corrected', 'edited_after')),
            ai_value       text CHECK (length(ai_value) <= 200),
            correct_value  text CHECK (length(correct_value) <= 200),
            note           text CHECK (length(note) <= 300),
            member_id      uuid,
            created_at     timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, run_id)
                REFERENCES hd_ai_triage (workspace_id, id) ON DELETE SET NULL (run_id),
            FOREIGN KEY (workspace_id, member_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (member_id)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_triage_feedback_field ON hd_triage_feedback "
        "(workspace_id, field, created_at DESC)"
    )
    op.execute(
        "CREATE INDEX hd_triage_feedback_ticket ON hd_triage_feedback (workspace_id, ticket_id)"
    )
    for table in TABLES:
        for statement in tenant_rls_sql(table):
            op.execute(statement)

    op.execute(
        "ALTER TABLE hd_triage_settings "
        "ADD COLUMN mode text NOT NULL DEFAULT 'off' "
        "    CHECK (mode IN ('off', 'observe', 'suggest', 'automatic')), "
        "ADD COLUMN capabilities text[], "
        "ADD COLUMN thresholds jsonb NOT NULL DEFAULT '{}' "
        "    CHECK (jsonb_typeof(thresholds) = 'object'), "
        "ADD COLUMN channels text[], "
        "ADD COLUMN send_history boolean NOT NULL DEFAULT true, "
        "ADD COLUMN store_summary boolean NOT NULL DEFAULT true, "
        "ADD COLUMN retention_days integer NOT NULL DEFAULT 180 "
        "    CHECK (retention_days BETWEEN 30 AND 730), "
        "ADD COLUMN debounce_seconds integer NOT NULL DEFAULT 60 "
        "    CHECK (debounce_seconds BETWEEN 0 AND 600), "
        "ADD COLUMN max_runs_per_ticket_day integer NOT NULL DEFAULT 10 "
        "    CHECK (max_runs_per_ticket_day BETWEEN 1 AND 50), "
        "ADD COLUMN retriage_on_reply boolean NOT NULL DEFAULT true, "
        "ADD COLUMN rules_in_suggest boolean NOT NULL DEFAULT false, "
        "ADD COLUMN observe_visible_to_agents boolean NOT NULL DEFAULT false, "
        "ADD COLUMN triage_updated_at timestamptz"
    )
    op.execute(
        "ALTER TABLE hd_ticket "
        "ADD COLUMN ai_triage_id uuid, "
        "ADD COLUMN ai_triage_seq bigint NOT NULL DEFAULT 0, "
        "ADD COLUMN triage_state text NOT NULL DEFAULT 'none' "
        "    CHECK (triage_state IN ('none', 'pending', 'done', 'failed', 'held')), "
        "ADD COLUMN ai_intent text CHECK (length(ai_intent) <= 40), "
        f"ADD COLUMN ai_urgency text CHECK (ai_urgency IN ({PRIORITIES})), "
        "ADD COLUMN emotion text CHECK (length(emotion) <= 40), "
        "ADD COLUMN emotion_intensity numeric(3, 2) CHECK (emotion_intensity BETWEEN 0 AND 1), "
        "ADD COLUMN set_by jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(set_by) = 'object'), "
        "ADD COLUMN assign_hold_until timestamptz"
    )
    op.execute(
        "CREATE INDEX hd_ticket_ai_intent ON hd_ticket (workspace_id, ai_intent) "
        "WHERE ai_intent IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_ai_urgency ON hd_ticket (workspace_id, ai_urgency) "
        "WHERE ai_urgency IS NOT NULL"
    )
    op.execute("CREATE INDEX hd_ticket_language ON hd_ticket (workspace_id, language)")
    op.execute("CREATE INDEX hd_ticket_sentiment ON hd_ticket (workspace_id, sentiment)")
    op.execute(
        "CREATE INDEX hd_ticket_triage_state ON hd_ticket (workspace_id, triage_state) "
        "WHERE triage_state <> 'none'"
    )
    op.execute(
        "CREATE INDEX hd_ticket_assign_hold ON hd_ticket (assign_hold_until) "
        "WHERE assign_hold_until IS NOT NULL"
    )
    op.execute("ALTER TABLE hd_ai_job ADD COLUMN payload jsonb "
               "CHECK (payload IS NULL OR jsonb_typeof(payload) = 'object')")  # fmt: skip
    _event_check(f"{OLD_EVENTS}, 'ai_triaged'")


def downgrade() -> None:
    # "When AI Triage finishes" rules can't exist before this revision.
    op.execute("ALTER TABLE hd_rule NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_rule WHERE event = 'ai_triaged'")
    op.execute("ALTER TABLE hd_rule FORCE ROW LEVEL SECURITY")
    _event_check(OLD_EVENTS)
    op.execute("ALTER TABLE hd_ai_job DROP COLUMN payload")
    for name in (
        "hd_ticket_assign_hold", "hd_ticket_triage_state", "hd_ticket_sentiment",
        "hd_ticket_language", "hd_ticket_ai_urgency", "hd_ticket_ai_intent",
    ):  # fmt: skip
        op.execute(f"DROP INDEX {name}")
    op.execute(
        "ALTER TABLE hd_ticket DROP COLUMN ai_triage_id, DROP COLUMN ai_triage_seq, "
        "DROP COLUMN triage_state, DROP COLUMN ai_intent, DROP COLUMN ai_urgency, "
        "DROP COLUMN emotion, DROP COLUMN emotion_intensity, DROP COLUMN set_by, "
        "DROP COLUMN assign_hold_until"
    )
    op.execute(
        "ALTER TABLE hd_triage_settings DROP COLUMN mode, DROP COLUMN capabilities, "
        "DROP COLUMN thresholds, DROP COLUMN channels, DROP COLUMN send_history, "
        "DROP COLUMN store_summary, DROP COLUMN retention_days, DROP COLUMN debounce_seconds, "
        "DROP COLUMN max_runs_per_ticket_day, DROP COLUMN retriage_on_reply, "
        "DROP COLUMN rules_in_suggest, DROP COLUMN observe_visible_to_agents, "
        "DROP COLUMN triage_updated_at"
    )
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {table}")
