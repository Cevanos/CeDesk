"""The ticket list's "Longest waiting" sort (`sort=waiting`): its index.

Tickets the customer is waiting on (`waiting_since` set, migration 0091, and not resolved)
come first, the one waiting longest on top; every other ticket follows, most recently
updated first. Like every list sort, the query orders by exactly these expressions so
Postgres walks this index and stops after one page.

Revision ID: 0093
Revises: 0092
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0093"
down_revision: str | None = "0092"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EPOCH = "extract(epoch FROM ({} - TIMESTAMPTZ '1970-01-01 00:00:00+00'))"
WAITING = "waiting_since IS NOT NULL AND status <> 'resolved'"
# Must match repo.tickets._WAITING_KEYS exactly, or the index is not used.
WAITING_KEYS = (
    f"(CASE WHEN {WAITING} THEN 0 ELSE 1 END)",
    f"(CASE WHEN {WAITING} THEN " + EPOCH.format("waiting_since") + " "
    "ELSE -" + EPOCH.format("updated_at") + " END)",
    f"(CASE WHEN {WAITING} THEN number ELSE -number END)",
)


def upgrade() -> None:
    op.execute(
        "CREATE INDEX hd_ticket_sort_waiting ON hd_ticket (workspace_id, "
        + ", ".join(WAITING_KEYS)
        + ")"
    )


def downgrade() -> None:
    op.execute("DROP INDEX hd_ticket_sort_waiting")
