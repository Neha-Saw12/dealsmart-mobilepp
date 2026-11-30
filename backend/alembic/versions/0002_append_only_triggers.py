"""append-only triggers for inventory_movements and audit_events

Revision ID: 0002_append_only
Revises: 047498c64521
"""
from alembic import op

from app.models.append_only import APPEND_ONLY_TABLES, FUNCTION_SQL, trigger_sql

revision = "0002_append_only"
down_revision = "047498c64521"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(FUNCTION_SQL)
    for table in APPEND_ONLY_TABLES:
        op.execute(trigger_sql(table))


def downgrade() -> None:
    for table in APPEND_ONLY_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS forbid_mutation()")
