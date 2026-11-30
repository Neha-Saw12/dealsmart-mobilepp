"""driver app: repeatable pause / resume milestones, idempotent delivery exception reports

Revision ID: 0018_driver_app
Revises: 0017_customer_care
Create Date: 2026-10-13 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0018_driver_app'
down_revision: Union[str, Sequence[str], None] = '0017_customer_care'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD = "milestone <> 'delivery_exception'"
NEW = "milestone NOT IN ('delivery_exception', 'trip_paused', 'trip_resumed')"


def upgrade() -> None:
    op.drop_index('uq_trip_milestone_once', table_name='trip_milestones', postgresql_where=sa.text(OLD))
    op.create_index('uq_trip_milestone_once', 'trip_milestones', ['trip_id', 'milestone'], unique=True, postgresql_where=sa.text(NEW))
    op.add_column('delivery_exceptions', sa.Column('idempotency_key', sa.String(length=100), nullable=True))
    op.create_index('uq_delivery_exception_idem', 'delivery_exceptions', ['org_id', 'idempotency_key'], unique=True,
                    postgresql_where=sa.text('idempotency_key IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_delivery_exception_idem', table_name='delivery_exceptions', postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.drop_column('delivery_exceptions', 'idempotency_key')
    # repeated pause / resume rows would violate the old single-occurrence index: keep the first of each (a deliberate,
    # history-losing downgrade; the append-only trigger is suspended for this statement only)
    op.execute("ALTER TABLE trip_milestones DISABLE TRIGGER trip_milestones_append_only")
    op.execute("DELETE FROM trip_milestones m USING trip_milestones k WHERE m.milestone IN ('trip_paused', 'trip_resumed') "
               "AND k.trip_id = m.trip_id AND k.milestone = m.milestone AND k.id < m.id")
    op.execute("ALTER TABLE trip_milestones ENABLE TRIGGER trip_milestones_append_only")
    op.drop_index('uq_trip_milestone_once', table_name='trip_milestones', postgresql_where=sa.text(NEW))
    op.create_index('uq_trip_milestone_once', 'trip_milestones', ['trip_id', 'milestone'], unique=True, postgresql_where=sa.text(OLD))
