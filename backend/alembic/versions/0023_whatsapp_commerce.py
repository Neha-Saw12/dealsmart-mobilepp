"""Phase 4: WhatsApp Business Platform commerce integration

Revision ID: 0023_whatsapp_commerce
Revises: 0022_family_subscriptions
Create Date: 2026-10-16 11:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0023_whatsapp_commerce'
down_revision: Union[str, Sequence[str], None] = '0022_family_subscriptions'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. WhatsApp Consents
    op.create_table(
        'whatsapp_consents',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('phone_number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=True),
        sa.Column('opt_in', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('opt_in_source', sa.String(length=50), server_default='whatsapp_inbound', nullable=False),
        sa.Column('opt_in_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('opt_out_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.Enum('opted_in', 'opted_out', 'blocked', native_enum=False, length=20), server_default='opted_in', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'phone_number', name='uq_whatsapp_consent_org_phone'),
    )
    op.create_index(op.f('ix_whatsapp_consents_org_id'), 'whatsapp_consents', ['org_id'], unique=False)
    op.create_index('ix_whatsapp_consents_phone', 'whatsapp_consents', ['phone_number'], unique=False)
    op.create_index(op.f('ix_whatsapp_consents_customer_id'), 'whatsapp_consents', ['customer_id'], unique=False)

    # 2. WhatsApp Sessions
    op.create_table(
        'whatsapp_sessions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('phone_number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=True),
        sa.Column('household_id', sa.Integer(), nullable=True),
        sa.Column('state', sa.Enum('idle', 'browsing', 'searching', 'viewing_product', 'cart', 'address_selection', 'checkout', 'order_tracking', 'family_contribution', 'support', native_enum=False, length=30), server_default='idle', nullable=False),
        sa.Column('context_data', sa.JSON(), nullable=False),
        sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('window_expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_whatsapp_sessions_org_id'), 'whatsapp_sessions', ['org_id'], unique=False)
    op.create_index(op.f('ix_whatsapp_sessions_phone_number'), 'whatsapp_sessions', ['phone_number'], unique=False)
    op.create_index(op.f('ix_whatsapp_sessions_customer_id'), 'whatsapp_sessions', ['customer_id'], unique=False)
    op.create_index(op.f('ix_whatsapp_sessions_household_id'), 'whatsapp_sessions', ['household_id'], unique=False)
    op.create_index('ix_whatsapp_sessions_org_phone', 'whatsapp_sessions', ['org_id', 'phone_number'], unique=False)

    # 3. WhatsApp Events
    op.create_table(
        'whatsapp_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.String(length=100), nullable=False),
        sa.Column('phone_number', sa.String(length=30), nullable=False),
        sa.Column('direction', sa.Enum('inbound', 'outbound', native_enum=False, length=15), nullable=False),
        sa.Column('message_type', sa.String(length=30), nullable=False),
        sa.Column('content', sa.String(length=1000), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('status', sa.Enum('received', 'processed', 'sent', 'delivered', 'read', 'failed', native_enum=False, length=20), server_default='received', nullable=False),
        sa.Column('error_message', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_id', name='uq_whatsapp_event_id'),
    )
    op.create_index(op.f('ix_whatsapp_events_org_id'), 'whatsapp_events', ['org_id'], unique=False)
    op.create_index('ix_whatsapp_events_phone', 'whatsapp_events', ['phone_number'], unique=False)
    op.create_index('ix_whatsapp_events_created', 'whatsapp_events', ['created_at'], unique=False)

    # 4. WhatsApp Account Links
    op.create_table(
        'whatsapp_account_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('phone_number', sa.String(length=30), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('verification_code', sa.String(length=10), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('is_verified', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('org_id', 'phone_number', 'customer_id', name='uq_whatsapp_account_link'),
    )
    op.create_index(op.f('ix_whatsapp_account_links_org_id'), 'whatsapp_account_links', ['org_id'], unique=False)
    op.create_index('ix_whatsapp_links_phone', 'whatsapp_account_links', ['phone_number'], unique=False)
    op.create_index(op.f('ix_whatsapp_account_links_customer_id'), 'whatsapp_account_links', ['customer_id'], unique=False)

    # 5. WhatsApp Outbox
    op.create_table(
        'whatsapp_outbox',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('phone_number', sa.String(length=30), nullable=False),
        sa.Column('template_name', sa.String(length=100), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=20), server_default='pending', nullable=False),
        sa.Column('retry_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('max_retries', sa.Integer(), server_default='3', nullable=False),
        sa.Column('next_retry_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_error', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_whatsapp_outbox_org_id'), 'whatsapp_outbox', ['org_id'], unique=False)
    op.create_index('ix_whatsapp_outbox_status_next_retry', 'whatsapp_outbox', ['status', 'next_retry_at'], unique=False)


def downgrade() -> None:
    op.drop_table('whatsapp_outbox')
    op.drop_table('whatsapp_account_links')
    op.drop_table('whatsapp_events')
    op.drop_table('whatsapp_sessions')
    op.drop_table('whatsapp_consents')
