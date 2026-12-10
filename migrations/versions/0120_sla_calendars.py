"""Several business-hours calendars (whitespace item 22).

The workspace's one calendar (`hd_sla_calendar`, with its holidays) stays the default
calendar, so nothing changes for a workspace that adds none.

- `hd_calendar`: an extra, named calendar: time zone, days, hours or 24/7. Names are unique
  per workspace without regard to case; "Default" is the built-in calendar's label.
- `hd_holiday.calendar_id`: the calendar a holiday belongs to; NULL is the default calendar.
  A day can be a holiday once per calendar (two partial unique indexes replace the old
  unique on workspace and day).
- `hd_sla_policy.calendar_id`: the calendar a policy's tickets use; NULL is the default.
  A calendar a policy still uses cannot be deleted (RESTRICT).

Revision ID: 0120
Revises: 0119
"""

from collections.abc import Sequence

from alembic import op

from cedesk.tenancy import tenant_rls_sql

revision: str = "0120"
down_revision: str | None = "0119"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE hd_calendar (
            id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            workspace_id  uuid NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
            timezone      text NOT NULL CHECK (length(timezone) BETWEEN 1 AND 64),
            days          integer[] NOT NULL
                          CHECK (cardinality(days) BETWEEN 1 AND 7 AND days <@ '{1,2,3,4,5,6,7}'),
            opens         time NOT NULL,
            closes        time NOT NULL,
            always_open   boolean NOT NULL DEFAULT false,
            created_at    timestamptz NOT NULL DEFAULT now(),
            updated_at    timestamptz NOT NULL DEFAULT now(),
            CHECK (opens < closes),
            UNIQUE (workspace_id, id)
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX hd_calendar_name ON hd_calendar (workspace_id, lower(name))")
    for statement in tenant_rls_sql("hd_calendar"):
        op.execute(statement)

    op.execute("ALTER TABLE hd_holiday ADD COLUMN calendar_id uuid")
    op.execute(
        "ALTER TABLE hd_holiday ADD FOREIGN KEY (workspace_id, calendar_id) "
        "REFERENCES hd_calendar (workspace_id, id) ON DELETE CASCADE"
    )
    op.execute("ALTER TABLE hd_holiday DROP CONSTRAINT hd_holiday_workspace_id_day_key")
    op.execute(
        "CREATE UNIQUE INDEX hd_holiday_default_day ON hd_holiday (workspace_id, day) "
        "WHERE calendar_id IS NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX hd_holiday_calendar_day ON hd_holiday (calendar_id, day) "
        "WHERE calendar_id IS NOT NULL"
    )

    op.execute("ALTER TABLE hd_sla_policy ADD COLUMN calendar_id uuid")
    op.execute(
        "ALTER TABLE hd_sla_policy ADD FOREIGN KEY (workspace_id, calendar_id) "
        "REFERENCES hd_calendar (workspace_id, id) ON DELETE RESTRICT"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_sla_policy DROP COLUMN calendar_id")
    op.execute("ALTER TABLE hd_holiday NO FORCE ROW LEVEL SECURITY")  # see every workspace
    op.execute("DELETE FROM hd_holiday WHERE calendar_id IS NOT NULL")
    op.execute("ALTER TABLE hd_holiday FORCE ROW LEVEL SECURITY")
    op.execute("DROP INDEX hd_holiday_calendar_day")
    op.execute("DROP INDEX hd_holiday_default_day")
    op.execute("ALTER TABLE hd_holiday DROP COLUMN calendar_id")
    op.execute(
        "ALTER TABLE hd_holiday ADD CONSTRAINT hd_holiday_workspace_id_day_key "
        "UNIQUE (workspace_id, day)"
    )
    op.execute("DROP TABLE hd_calendar")
