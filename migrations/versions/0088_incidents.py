"""Proactive issue detection (differentiator plan #6): incidents.

- `hd_incident`: many tickets about one problem, handled once. `INC-12` numbers per
  workspace (`hd_counter.next_incident_number`). `kind` and `value`: the triage topic or
  the tag it was found by (or given); new matching tickets join it while it is active.
  `customer_update`: the last update sent to the customers. `created_by` null: found by
  the worker.
- `hd_incident_ticket`: the incident's tickets. `active` is true while the incident is
  suggested or open, and a ticket is in at most one active incident (a partial unique
  index).
- `hd_triage_settings` gains `incident_threshold` (3-1000, default 10 tickets) and
  `incident_window_minutes` (10-1440, default 60).
- `hd_notification.kind` gains `incident` (a suggested incident, for Admins and
  Supervisors).
- `hd_webhook.events` may also list `incident.created`, `incident.updated` and
  `incident.resolved`, and `hd_outbox.event` may be one of them.

Revision ID: 0088
Revises: 0087
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0088"
down_revision: str | None = "0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("hd_incident", "hd_incident_ticket")
# 0061's list.
KINDS = (
    "'mention', 'assigned', 'customer_reply', 'sla_breach', 'approval', 'task', "
    "'task_overdue', 'child_resolved', 'side_reply', 'handover', 'snooze_ended', 'following'"
)
EVENTS = "'ticket.created', 'ticket.updated', 'ticket.resolved', 'message.created'"
NEW_EVENTS = "'incident.created', 'incident.updated', 'incident.resolved'"


# 0053's list.
OUTBOX_CHECK = (
    "ALTER TABLE hd_outbox ADD CONSTRAINT hd_outbox_event_check CHECK (event IN "
    "('ticket.created', 'ticket.updated', 'ticket.resolved', 'message.created', "
    "'assignment.changed', 'contact.updated', 'handover.accepted', 'security.alert', "
    "'approval.decided'{}))"
)


def _kinds(allowed: str) -> None:
    op.execute("ALTER TABLE hd_notification DROP CONSTRAINT hd_notification_kind_check")
    op.execute(
        "ALTER TABLE hd_notification ADD CONSTRAINT hd_notification_kind_check "
        f"CHECK (kind IN ({allowed}))"
    )


def _events(allowed: str) -> None:
    op.execute("ALTER TABLE hd_webhook DROP CONSTRAINT hd_webhook_events_check")
    op.execute(
        "ALTER TABLE hd_webhook ADD CONSTRAINT hd_webhook_events_check "
        f"CHECK (cardinality(events) >= 1 AND events <@ ARRAY[{allowed}])"
    )


def upgrade() -> None:
    op.execute("ALTER TABLE hd_counter ADD COLUMN next_incident_number integer NOT NULL DEFAULT 1")
    op.execute(
        "ALTER TABLE hd_triage_settings "
        "ADD COLUMN incident_threshold integer NOT NULL DEFAULT 10 "
        "CHECK (incident_threshold BETWEEN 3 AND 1000), "
        "ADD COLUMN incident_window_minutes integer NOT NULL DEFAULT 60 "
        "CHECK (incident_window_minutes BETWEEN 10 AND 1440)"
    )
    op.execute(
        """
        CREATE TABLE hd_incident (
            id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id     uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            number           integer NOT NULL CHECK (number >= 1),
            title            text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
            state            text NOT NULL DEFAULT 'open'
                             CHECK (state IN ('suggested', 'open', 'resolved', 'dismissed')),
            kind             text CHECK (kind IN ('topic', 'tag')),
            value            text CHECK (length(value) BETWEEN 1 AND 60),
            owner_id         uuid,
            team_id          uuid,
            customer_update  text CHECK (length(customer_update) <= 10000),
            updates_sent     integer NOT NULL DEFAULT 0,
            created_by       uuid,
            created_at       timestamptz NOT NULL DEFAULT now(),
            updated_at       timestamptz NOT NULL DEFAULT now(),
            resolved_at      timestamptz,
            UNIQUE (workspace_id, number),
            UNIQUE (workspace_id, id),
            CHECK ((kind IS NULL) = (value IS NULL)),
            FOREIGN KEY (workspace_id, owner_id)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (owner_id),
            FOREIGN KEY (workspace_id, team_id)
                REFERENCES hd_team (workspace_id, id) ON DELETE SET NULL (team_id),
            FOREIGN KEY (workspace_id, created_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (created_by)
        )
        """
    )
    op.execute("CREATE INDEX hd_incident_state ON hd_incident (workspace_id, state, created_at)")
    op.execute(
        """
        CREATE TABLE hd_incident_ticket (
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            incident_id   uuid NOT NULL,
            ticket_id     uuid NOT NULL,
            active        boolean NOT NULL DEFAULT true,
            added_by      uuid,
            added_at      timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (incident_id, ticket_id),
            FOREIGN KEY (workspace_id, incident_id)
                REFERENCES hd_incident (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, added_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (added_by)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_incident_ticket_one_active "
        "ON hd_incident_ticket (workspace_id, ticket_id) WHERE active"
    )
    for table in TABLES:
        for statement in tenant_rls_sql(table):
            op.execute(statement)
    _kinds(KINDS + ", 'incident'")
    _events(EVENTS + ", " + NEW_EVENTS)
    op.execute("ALTER TABLE hd_outbox DROP CONSTRAINT hd_outbox_event_check")
    op.execute(OUTBOX_CHECK.format(", " + NEW_EVENTS))


def downgrade() -> None:
    op.execute("ALTER TABLE hd_outbox NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_outbox WHERE event LIKE 'incident.%'")
    op.execute("ALTER TABLE hd_outbox FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_outbox DROP CONSTRAINT hd_outbox_event_check")
    op.execute(OUTBOX_CHECK.format(""))
    op.execute("ALTER TABLE hd_webhook NO FORCE ROW LEVEL SECURITY")
    # A webhook that listens to the new events only goes; the others lose them.
    op.execute(
        "DELETE FROM hd_webhook "
        "WHERE events <@ ARRAY['incident.created', 'incident.updated', 'incident.resolved']"
    )
    op.execute(
        "UPDATE hd_webhook SET events = array(SELECT e FROM unnest(events) e "
        "WHERE e NOT IN ('incident.created', 'incident.updated', 'incident.resolved'))"
    )
    op.execute("ALTER TABLE hd_webhook FORCE ROW LEVEL SECURITY")
    _events(EVENTS)
    op.execute("ALTER TABLE hd_notification NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_notification WHERE kind = 'incident'")
    op.execute("ALTER TABLE hd_notification FORCE ROW LEVEL SECURITY")
    _kinds(KINDS)
    op.execute("DROP TABLE hd_incident_ticket")
    op.execute("DROP TABLE hd_incident")
    op.execute(
        "ALTER TABLE hd_triage_settings DROP COLUMN incident_threshold, "
        "DROP COLUMN incident_window_minutes"
    )
    op.execute("ALTER TABLE hd_counter DROP COLUMN next_incident_number")
