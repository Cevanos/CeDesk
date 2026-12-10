"""The universal AI agent interface (differentiator plan #8).

- `hd_api_key.access` may be `ai_agent`: a key for any AI agent, limited to the agent routes
  (domain/agent.py). `team_ids`: the teams whose tickets it may read (empty: every team).
- `hd_ai_proposal`: what an agent proposes on a ticket (a reply, a note, a field change),
  and the person's decision. Expires after 24 hours undecided. Holds customer text (a
  reply), so it is in the privacy export and erase; a deleted ticket takes it along.
- `hd_approval.ai_key_id`: an approval an agent asked for (a refund...). Like a Cevanos
  hold it names no requester or approver: anyone who may approve decides.
- `hd_outbox.event` and `hd_webhook.events` gain `proposal.decided`; webhooks may also
  listen to `approval.decided`.

Revision ID: 0089
Revises: 0088
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0089"
down_revision: str | None = "0088"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0088's lists.
OUTBOX_CHECK = (
    "ALTER TABLE hd_outbox ADD CONSTRAINT hd_outbox_event_check CHECK (event IN "
    "('ticket.created', 'ticket.updated', 'ticket.resolved', 'message.created', "
    "'assignment.changed', 'contact.updated', 'handover.accepted', 'security.alert', "
    "'approval.decided', 'incident.created', 'incident.updated', 'incident.resolved'{}))"
)
WEBHOOK_CHECK = (
    "ALTER TABLE hd_webhook ADD CONSTRAINT hd_webhook_events_check "
    "CHECK (cardinality(events) >= 1 AND events <@ ARRAY['ticket.created', "
    "'ticket.updated', 'ticket.resolved', 'message.created', 'incident.created', "
    "'incident.updated', 'incident.resolved'{}])"
)


def upgrade() -> None:
    op.execute("ALTER TABLE hd_api_key DROP CONSTRAINT hd_api_key_access_check")
    op.execute(
        "ALTER TABLE hd_api_key ADD CONSTRAINT hd_api_key_access_check "
        "CHECK (access IN ('read', 'read_write', 'admin', 'ai_agent')), "
        "ADD COLUMN team_ids uuid[] NOT NULL DEFAULT '{}' "
        "CHECK (cardinality(team_ids) <= 50), "
        "ADD CONSTRAINT hd_api_key_teams_for_agents "
        "CHECK (access = 'ai_agent' OR cardinality(team_ids) = 0)"
    )
    op.execute(
        """
        CREATE TABLE hd_ai_proposal (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            ticket_id     uuid NOT NULL,
            key_id        uuid,
            kind          text NOT NULL CHECK (kind IN ('reply', 'note', 'field_change')),
            body          jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
            state         text NOT NULL DEFAULT 'proposed' CHECK (state IN
                              ('proposed', 'approved', 'edited_and_sent', 'rejected',
                               'expired')),
            reason        text CHECK (length(reason) <= 300),
            decided_by    uuid,
            decided_at    timestamptz,
            created_at    timestamptz NOT NULL DEFAULT now(),
            CHECK ((state = 'proposed') = (decided_at IS NULL)),
            FOREIGN KEY (workspace_id, ticket_id)
                REFERENCES hd_ticket (workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (workspace_id, decided_by)
                REFERENCES member (workspace_id, id) ON DELETE SET NULL (decided_by)
        )
        """
    )
    op.execute(
        "CREATE INDEX hd_ai_proposal_ticket ON hd_ai_proposal (workspace_id, ticket_id, created_at)"
    )
    op.execute(
        "CREATE INDEX hd_ai_proposal_open ON hd_ai_proposal (workspace_id, created_at) "
        "WHERE state = 'proposed'"
    )
    for statement in tenant_rls_sql("hd_ai_proposal"):
        op.execute(statement)
    op.execute(
        "ALTER TABLE hd_approval ADD COLUMN ai_key_id uuid, "
        "DROP CONSTRAINT hd_approval_who, ADD CONSTRAINT hd_approval_who CHECK ("
        "cevanos_hold_id IS NOT NULL OR ai_key_id IS NOT NULL "
        "OR (requester_id IS NOT NULL AND approver_id IS NOT NULL))"
    )
    op.execute("ALTER TABLE hd_outbox DROP CONSTRAINT hd_outbox_event_check")
    op.execute(OUTBOX_CHECK.format(", 'proposal.decided'"))
    op.execute("ALTER TABLE hd_webhook DROP CONSTRAINT hd_webhook_events_check")
    op.execute(WEBHOOK_CHECK.format(", 'proposal.decided', 'approval.decided'"))


def downgrade() -> None:
    op.execute("ALTER TABLE hd_webhook NO FORCE ROW LEVEL SECURITY")
    # A webhook that listens to the new events only goes; the others lose them.
    op.execute(
        "DELETE FROM hd_webhook WHERE events <@ ARRAY['proposal.decided', 'approval.decided']"
    )
    op.execute(
        "UPDATE hd_webhook SET events = array(SELECT e FROM unnest(events) e "
        "WHERE e NOT IN ('proposal.decided', 'approval.decided'))"
    )
    op.execute("ALTER TABLE hd_webhook FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_webhook DROP CONSTRAINT hd_webhook_events_check")
    op.execute(WEBHOOK_CHECK.format(""))
    op.execute("ALTER TABLE hd_outbox NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_outbox WHERE event = 'proposal.decided'")
    op.execute("ALTER TABLE hd_outbox FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_outbox DROP CONSTRAINT hd_outbox_event_check")
    op.execute(OUTBOX_CHECK.format(""))
    op.execute("ALTER TABLE hd_approval NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_approval WHERE ai_key_id IS NOT NULL")
    op.execute("ALTER TABLE hd_approval FORCE ROW LEVEL SECURITY")
    op.execute(
        "ALTER TABLE hd_approval DROP CONSTRAINT hd_approval_who, "
        "ADD CONSTRAINT hd_approval_who CHECK (cevanos_hold_id IS NOT NULL "
        "OR (requester_id IS NOT NULL AND approver_id IS NOT NULL)), DROP COLUMN ai_key_id"
    )
    op.execute("DROP TABLE hd_ai_proposal")
    op.execute("ALTER TABLE hd_api_key NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_api_key WHERE access = 'ai_agent'")
    op.execute("ALTER TABLE hd_api_key FORCE ROW LEVEL SECURITY")
    op.execute(
        "ALTER TABLE hd_api_key DROP CONSTRAINT hd_api_key_teams_for_agents, "
        "DROP COLUMN team_ids, DROP CONSTRAINT hd_api_key_access_check, "
        "ADD CONSTRAINT hd_api_key_access_check "
        "CHECK (access IN ('read', 'read_write', 'admin'))"
    )
