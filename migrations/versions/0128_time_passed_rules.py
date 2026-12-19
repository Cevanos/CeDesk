"""Time-passed rules (generic timers in the rule engine).

- `hd_rule.timer`: for `event = 'time_passed'` only, what the time counts from and how
  long: `{"since": "our_reply" | "customer_message" | "created", "minutes": N,
  "unit": "minutes" | "hours" | "days"}` (`unit` is only how it is shown).
  `hd_rule.active_since`: when the rule was last switched on (or its timer changed while
  on). A timer rule only counts from moments on or after it, so switching one on never
  sends anything about older tickets.
- `hd_message.automatic`: a public reply an automation wrote (a rule or workflow email,
  the auto-close notice). It never starts or restarts a timer.
- `hd_ticket.awaiting_customer_since`: our last public reply (a person's or the AI's,
  not an automatic one), while the customer has not written since; else null.
  `hd_ticket.last_reply_id`: that reply. `hd_ticket.unanswered_since`: the customer's
  first message after that reply; null when there is none. A trigger on `hd_message`
  keeps all three current for every way a message comes in or goes, like
  `waiting_since` (0091), which stays as it is; what moves messages by UPDATE (a split)
  calls `hd_ticket_refresh_reply_anchors(ticket)`.
- `hd_automation_run.anchor_at`: the moment a timer rule's run counted from. One run per
  rule, ticket and moment (a blocked run, which may be tried again, doesn't count).

Revision ID: 0128
Revises: 0127
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0128"
down_revision: str | None = "0127"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_EVENTS = "'created', 'customer_replied', 'sla_breached', 'snooze_ended'"

# Our last public reply that is not automatic, and the customer's first message after it.
# One function for the trigger and for what moves messages by UPDATE (a split).
REFRESH = """
CREATE FUNCTION hd_ticket_refresh_reply_anchors(tid uuid) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    ours_at timestamptz;
    ours_id uuid;
    customer_at timestamptz;
BEGIN
    SELECT a.created_at, a.id INTO ours_at, ours_id FROM hd_message a
    WHERE a.ticket_id = tid AND a.kind IN ('agent', 'ai') AND NOT a.automatic
    ORDER BY a.created_at DESC, a.id DESC LIMIT 1;
    SELECT min(m.created_at) INTO customer_at FROM hd_message m
    WHERE m.ticket_id = tid AND m.kind = 'customer'
      AND m.created_at > coalesce(ours_at, '-infinity'::timestamptz);
    UPDATE hd_ticket SET
        awaiting_customer_since = CASE WHEN customer_at IS NULL THEN ours_at END,
        last_reply_id = ours_id,
        unanswered_since = customer_at
    WHERE id = tid;
END
$$
"""

FUNCTION = """
CREATE FUNCTION hd_ticket_reply_anchors() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM hd_ticket_refresh_reply_anchors(
        CASE WHEN TG_OP = 'DELETE' THEN OLD.ticket_id ELSE NEW.ticket_id END);
    RETURN NULL;
END
$$
"""

BACKFILL = """
UPDATE hd_ticket t SET
    last_reply_id = o.id,
    unanswered_since = c.at,
    awaiting_customer_since = CASE WHEN c.at IS NULL THEN o.created_at END
FROM hd_ticket x
LEFT JOIN LATERAL (
    SELECT a.id, a.created_at FROM hd_message a
    WHERE a.ticket_id = x.id AND a.kind IN ('agent', 'ai') AND NOT a.automatic
    ORDER BY a.created_at DESC, a.id DESC LIMIT 1
) o ON true
LEFT JOIN LATERAL (
    SELECT min(m.created_at) AS at FROM hd_message m
    WHERE m.ticket_id = x.id AND m.kind = 'customer'
      AND m.created_at > coalesce(o.created_at, '-infinity'::timestamptz)
) c ON true
WHERE t.id = x.id AND x.status <> 'resolved'
"""

_TABLES = ("hd_ticket", "hd_message")


def _event_check(events: str) -> None:
    op.execute("ALTER TABLE hd_rule DROP CONSTRAINT hd_rule_event_check")
    op.execute(
        f"ALTER TABLE hd_rule ADD CONSTRAINT hd_rule_event_check CHECK (event IN ({events}))"
    )


def upgrade() -> None:
    _event_check(f"{OLD_EVENTS}, 'time_passed'")
    op.execute(
        "ALTER TABLE hd_rule "
        "ADD COLUMN timer jsonb CHECK (timer IS NULL OR jsonb_typeof(timer) = 'object'), "
        "ADD COLUMN active_since timestamptz, "
        "ADD CONSTRAINT hd_rule_timer_event_check "
        "CHECK ((event = 'time_passed') = (timer IS NOT NULL))"
    )
    op.execute("ALTER TABLE hd_message ADD COLUMN automatic boolean NOT NULL DEFAULT false")
    op.execute(
        "ALTER TABLE hd_ticket "
        "ADD COLUMN awaiting_customer_since timestamptz, "
        "ADD COLUMN last_reply_id uuid, "
        "ADD COLUMN unanswered_since timestamptz"
    )
    op.execute(REFRESH)
    op.execute(FUNCTION)
    for when, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        op.execute(
            f"CREATE TRIGGER hd_message_reply_anchors_{when.lower()} AFTER {when} "
            f"ON hd_message FOR EACH ROW WHEN ({row}.kind IN ('customer', 'agent', 'ai')) "
            "EXECUTE FUNCTION hd_ticket_reply_anchors()"
        )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(BACKFILL)
    for table in reversed(_TABLES):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    # The timer worker's candidates: oldest first, open tickets only.
    op.execute(
        "CREATE INDEX hd_ticket_awaiting_customer ON hd_ticket "
        "(workspace_id, awaiting_customer_since, id) WHERE awaiting_customer_since IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_unanswered ON hd_ticket "
        "(workspace_id, unanswered_since, id) WHERE unanswered_since IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX hd_ticket_open_created ON hd_ticket (workspace_id, created_at, id) "
        "WHERE status <> 'resolved'"
    )
    op.execute("ALTER TABLE hd_automation_run ADD COLUMN anchor_at timestamptz")
    # One run per timer occurrence; a blocked run may be tried again, so it is left out.
    op.execute(
        "CREATE UNIQUE INDEX hd_automation_run_occurrence ON hd_automation_run "
        "(rule_id, ticket_id, anchor_at) WHERE anchor_at IS NOT NULL AND state <> 'blocked'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX hd_automation_run_occurrence")
    op.execute("ALTER TABLE hd_automation_run DROP COLUMN anchor_at")
    for name in ("hd_ticket_open_created", "hd_ticket_unanswered", "hd_ticket_awaiting_customer"):
        op.execute(f"DROP INDEX {name}")
    op.execute("DROP TRIGGER hd_message_reply_anchors_insert ON hd_message")
    op.execute("DROP TRIGGER hd_message_reply_anchors_delete ON hd_message")
    op.execute("DROP FUNCTION hd_ticket_reply_anchors()")
    op.execute("DROP FUNCTION hd_ticket_refresh_reply_anchors(uuid)")
    op.execute(
        "ALTER TABLE hd_ticket DROP COLUMN awaiting_customer_since, DROP COLUMN last_reply_id, "
        "DROP COLUMN unanswered_since"
    )
    op.execute("ALTER TABLE hd_message DROP COLUMN automatic")
    # Timer rules can't exist before this revision.
    op.execute("ALTER TABLE hd_rule NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_rule WHERE event = 'time_passed'")
    op.execute("ALTER TABLE hd_rule FORCE ROW LEVEL SECURITY")
    op.execute(
        "ALTER TABLE hd_rule DROP CONSTRAINT hd_rule_timer_event_check, DROP COLUMN timer, "
        "DROP COLUMN active_since"
    )
    _event_check(OLD_EVENTS)
