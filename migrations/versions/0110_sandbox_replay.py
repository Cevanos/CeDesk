"""Sandbox replay (whitespace task 2): the Sandbox's draft rules tried against the live
rules on real past tickets, both read-only.

- `hd_rule_replay.kind` also allows 'sandbox'. Its `draft` holds the snapshot of both
  sides taken at start: {"event": "created", "live": [...], "sandbox": [...]}.
- `hd_rule_replay.team_counts`: where the tickets end up, per side, for a sandbox replay:
  {"live": {team: n}, "draft": {team: n}}; empty for rule and flow replays.

Revision ID: 0110
Revises: 0109
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0110"
down_revision: str | None = "0109"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The kind CHECK was declared inline in 0079, so Postgres named it; look it up rather
# than trust the generated name.
DROP_KIND_CHECK = """
DO $$
DECLARE c text;
BEGIN
    FOR c IN
        SELECT con.conname FROM pg_constraint con
        WHERE con.conrelid = 'hd_rule_replay'::regclass AND con.contype = 'c'
          AND pg_get_constraintdef(con.oid) LIKE '%kind%'
    LOOP
        EXECUTE format('ALTER TABLE hd_rule_replay DROP CONSTRAINT %I', c);
    END LOOP;
END
$$
"""


def upgrade() -> None:
    op.execute(DROP_KIND_CHECK)
    op.execute(
        "ALTER TABLE hd_rule_replay ADD CONSTRAINT hd_rule_replay_kind_check "
        "CHECK (kind IN ('rule', 'flow', 'sandbox'))"
    )
    op.execute(
        "ALTER TABLE hd_rule_replay ADD COLUMN team_counts jsonb NOT NULL DEFAULT '{}' "
        "CONSTRAINT hd_rule_replay_team_counts_check "
        "CHECK (jsonb_typeof(team_counts) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE hd_rule_replay NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM hd_rule_replay WHERE kind = 'sandbox'")
    op.execute("ALTER TABLE hd_rule_replay FORCE ROW LEVEL SECURITY")
    op.execute(DROP_KIND_CHECK)
    op.execute(
        "ALTER TABLE hd_rule_replay ADD CONSTRAINT hd_rule_replay_kind_check "
        "CHECK (kind IN ('rule', 'flow'))"
    )
    op.execute("ALTER TABLE hd_rule_replay DROP COLUMN team_counts")
