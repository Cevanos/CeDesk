"""The smart agent workspace (differentiator plan #2): "customer waiting on us".

- `hd_ticket.waiting_since`: since when the customer has waited for an answer: their first
  message after the last agent or AI reply; null when the last word was ours (or there is
  no customer message). A trigger on `hd_message` keeps it current for every way a message
  comes in or goes (email, portal, chat, imports, merges and their undo), so no code path
  can forget it. Notes and system lines don't count.
- Filled in for existing tickets; an index serves the "waiting" list filter.

Revision ID: 0091
Revises: 0090
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0091"
down_revision: str | None = "0090"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The customer's first message after the last agent or AI reply (null: none since).
FUNCTION = """
CREATE FUNCTION hd_ticket_waiting_since() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    tid uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.ticket_id ELSE NEW.ticket_id END;
BEGIN
    UPDATE hd_ticket SET waiting_since = (
        SELECT min(m.created_at) FROM hd_message m
        WHERE m.ticket_id = tid AND m.kind = 'customer'
          AND m.created_at > coalesce(
              (SELECT max(a.created_at) FROM hd_message a
               WHERE a.ticket_id = tid AND a.kind IN ('agent', 'ai')),
              '-infinity'::timestamptz))
    WHERE id = tid;
    RETURN NULL;
END
$$
"""

BACKFILL = """
UPDATE hd_ticket t SET waiting_since = (
    SELECT min(m.created_at) FROM hd_message m
    WHERE m.ticket_id = t.id AND m.kind = 'customer'
      AND m.created_at > coalesce(
          (SELECT max(a.created_at) FROM hd_message a
           WHERE a.ticket_id = t.id AND a.kind IN ('agent', 'ai')),
          '-infinity'::timestamptz))
WHERE t.status <> 'resolved'
"""


def upgrade() -> None:
    op.execute("ALTER TABLE hd_ticket ADD COLUMN waiting_since timestamptz")
    op.execute(FUNCTION)
    for when, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
        op.execute(
            f"CREATE TRIGGER hd_message_waiting_since_{when.lower()} AFTER {when} "
            f"ON hd_message FOR EACH ROW WHEN ({row}.kind IN ('customer', 'agent', 'ai')) "
            "EXECUTE FUNCTION hd_ticket_waiting_since()"
        )
    op.execute("ALTER TABLE hd_ticket NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_message NO FORCE ROW LEVEL SECURITY")
    op.execute(BACKFILL)
    op.execute("ALTER TABLE hd_message FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hd_ticket FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE INDEX hd_ticket_waiting ON hd_ticket (workspace_id, waiting_since) "
        "WHERE waiting_since IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER hd_message_waiting_since_insert ON hd_message")
    op.execute("DROP TRIGGER hd_message_waiting_since_delete ON hd_message")
    op.execute("DROP FUNCTION hd_ticket_waiting_since()")
    op.execute("ALTER TABLE hd_ticket DROP COLUMN waiting_since")
