"""AI Triage, Phase 2 (CEDESK_AI_TRIAGE_IMPLEMENTATION_PLAN.md C14-C25). Additive only.

- `hd_ai_triage`: the contract v1.1 answer blocks of a run: `fields` (C14), `escalation`
  (C15), `spam` (C16), `missing_info` (C17), `complexity` and `required_skills` (C19),
  `sensitive` (C24: kinds and message ids only, never the value), `examples_used` (C25).
- `hd_ticket`: what filters, rules and the list read without a join:
  `escalated_at`, `escalation_reasons`, `escalation_notified` (reason -> when supervisors
  were last told, the once-a-day cap), `spam_state` (none | suspected | confirmed |
  cleared; D18: a column, not a status) with `spam_kind` and `spam_previous` (the status
  and team to put back on "Not spam"), `complexity`, `sla_risk` + `sla_risk_at` +
  `sla_risk_factors` (C20, written by the worker; no AI).
- `hd_triage_intent.required_info` (C17): the items an intent needs (`order_id`, ...).
- `hd_triage_settings`: `retriage_on_reopen`, `escalation_notify`, `escalation_keywords`,
  `language_skills` (BE-18: the language-to-skill map, NULL = the built-in default),
  `auto_translate` (C23, off), `learn_from_corrections` (C25).
- `hd_incident.kind` gains `intent` (C22); `hd_notification.kind` gains `escalation` (C15).

Downgrade: the columns go; incidents found by intent keep their tickets but lose their
key (kind and value NULL, as a hand-made incident); escalation notifications are deleted.

Revision ID: 0133
Revises: 0132
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0133"
down_revision: str | None = "0132"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0117's list plus the kind it added.
NOTIFICATION_KINDS = (
    "'mention', 'assigned', 'customer_reply', 'sla_breach', 'approval', 'task', "
    "'task_overdue', 'child_resolved', 'side_reply', 'handover', 'snooze_ended', 'following', "
    "'incident', 'ai_low_credits', 'ai_paused', 'reply_bounced', 'scheduled_reply'"
)


def _notification_kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_notification DROP CONSTRAINT hd_notification_kind_check")
    op.execute(
        "ALTER TABLE hd_notification ADD CONSTRAINT hd_notification_kind_check "
        f"CHECK (kind IN ({allowed}))"
    )


def _incident_kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_incident DROP CONSTRAINT hd_incident_kind_check")
    op.execute(
        f"ALTER TABLE hd_incident ADD CONSTRAINT hd_incident_kind_check CHECK (kind IN ({allowed}))"
    )


def _object(column: str) -> str:
    return f"CHECK ({column} IS NULL OR jsonb_typeof({column}) = 'object')"


def _array(column: str) -> str:
    return f"CHECK ({column} IS NULL OR jsonb_typeof({column}) = 'array')"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE hd_ai_triage "
        f"ADD COLUMN fields jsonb {_object('fields')}, "
        f"ADD COLUMN escalation jsonb {_object('escalation')}, "
        f"ADD COLUMN spam jsonb {_object('spam')}, "
        f"ADD COLUMN missing_info jsonb {_array('missing_info')}, "
        "ADD COLUMN complexity text CHECK (complexity IN ('simple', 'standard', 'complex')), "
        f"ADD COLUMN required_skills jsonb {_array('required_skills')}, "
        f"ADD COLUMN sensitive jsonb {_array('sensitive')}, "
        "ADD COLUMN examples_used integer NOT NULL DEFAULT 0 CHECK (examples_used >= 0)"
    )
    op.execute(
        "ALTER TABLE hd_ticket "
        "ADD COLUMN escalated_at timestamptz, "
        "ADD COLUMN escalation_reasons text[] NOT NULL DEFAULT '{}', "
        "ADD COLUMN escalation_notified jsonb NOT NULL DEFAULT '{}' "
        "    CHECK (jsonb_typeof(escalation_notified) = 'object'), "
        "ADD COLUMN spam_state text NOT NULL DEFAULT 'none' "
        "    CHECK (spam_state IN ('none', 'suspected', 'confirmed', 'cleared')), "
        "ADD COLUMN spam_kind text CHECK (length(spam_kind) <= 40), "
        f"ADD COLUMN spam_previous jsonb {_object('spam_previous')}, "
        "ADD COLUMN complexity text CHECK (complexity IN ('simple', 'standard', 'complex')), "
        "ADD COLUMN sla_risk text CHECK (sla_risk IN ('low', 'medium', 'high')), "
        "ADD COLUMN sla_risk_at timestamptz, "
        f"ADD COLUMN sla_risk_factors jsonb {_object('sla_risk_factors')}"
    )
    op.execute(
        "CREATE INDEX hd_ticket_escalated ON hd_ticket (workspace_id, escalated_at DESC) "
        "WHERE escalated_at IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_spam_state ON hd_ticket (workspace_id, spam_state) "
        "WHERE spam_state <> 'none'"
    )
    op.execute(
        "CREATE INDEX hd_ticket_sla_risk ON hd_ticket (workspace_id, sla_risk) "
        "WHERE sla_risk IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_complexity ON hd_ticket (workspace_id, complexity) "
        "WHERE complexity IS NOT NULL"
    )
    op.execute(
        "ALTER TABLE hd_triage_intent ADD COLUMN required_info text[] NOT NULL DEFAULT '{}' "
        "CHECK (cardinality(required_info) <= 10)"
    )
    op.execute(
        "ALTER TABLE hd_triage_settings "
        "ADD COLUMN retriage_on_reopen boolean NOT NULL DEFAULT true, "
        "ADD COLUMN escalation_notify boolean NOT NULL DEFAULT true, "
        f"ADD COLUMN escalation_keywords jsonb {_object('escalation_keywords')}, "
        f"ADD COLUMN language_skills jsonb {_object('language_skills')}, "
        "ADD COLUMN auto_translate boolean NOT NULL DEFAULT false, "
        "ADD COLUMN learn_from_corrections boolean NOT NULL DEFAULT true"
    )
    _incident_kinds("'topic', 'tag', 'intent'")
    _notification_kinds(f"{NOTIFICATION_KINDS}, 'escalation'")


def downgrade() -> None:
    for table in ("hd_notification", "hd_incident"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_notification WHERE kind = 'escalation'")
    op.execute("UPDATE hd_incident SET kind = NULL, value = NULL WHERE kind = 'intent'")
    for table in ("hd_notification", "hd_incident"):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    _notification_kinds(NOTIFICATION_KINDS)
    _incident_kinds("'topic', 'tag'")
    op.execute(
        "ALTER TABLE hd_triage_settings DROP COLUMN retriage_on_reopen, "
        "DROP COLUMN escalation_notify, DROP COLUMN escalation_keywords, "
        "DROP COLUMN language_skills, DROP COLUMN auto_translate, "
        "DROP COLUMN learn_from_corrections"
    )
    op.execute("ALTER TABLE hd_triage_intent DROP COLUMN required_info")
    for name in (
        "hd_ticket_complexity", "hd_ticket_sla_risk", "hd_ticket_spam_state",
        "hd_ticket_escalated",
    ):  # fmt: skip
        op.execute(f"DROP INDEX {name}")
    op.execute(
        "ALTER TABLE hd_ticket DROP COLUMN escalated_at, DROP COLUMN escalation_reasons, "
        "DROP COLUMN escalation_notified, DROP COLUMN spam_state, DROP COLUMN spam_kind, "
        "DROP COLUMN spam_previous, DROP COLUMN complexity, DROP COLUMN sla_risk, "
        "DROP COLUMN sla_risk_at, DROP COLUMN sla_risk_factors"
    )
    op.execute(
        "ALTER TABLE hd_ai_triage DROP COLUMN fields, DROP COLUMN escalation, "
        "DROP COLUMN spam, DROP COLUMN missing_info, DROP COLUMN complexity, "
        "DROP COLUMN required_skills, DROP COLUMN sensitive, DROP COLUMN examples_used"
    )
