"""Phase 2: Family accounts, household shopping, and product subscriptions

Revision ID: 0022_family_product_subscriptions
Revises: 0021_store_pos
Create Date: 2026-10-16 10:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0022_family_subscriptions'
down_revision: Union[str, Sequence[str], None] = '0021_store_pos'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Households
    op.create_table(
        'households',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('owner_id', sa.Integer(), nullable=False),
        sa.Column('max_members', sa.Integer(), server_default='10', nullable=False),
        sa.Column('monthly_spending_limit', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('require_approval_for_members', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('max_members >= 2 AND max_members <= 100', name='ck_household_max_members'),
        sa.CheckConstraint('monthly_spending_limit IS NULL OR monthly_spending_limit >= 0', name='ck_hh_spending_limit_nonneg'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_id'], ['customers.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_households_org_id'), 'households', ['org_id'], unique=False)
    op.create_index(op.f('ix_households_owner_id'), 'households', ['owner_id'], unique=False)
    op.create_index('ix_households_org_owner', 'households', ['org_id', 'owner_id'], unique=False)

    # 2. Household Members
    op.create_table(
        'household_members',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('household_id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('role', sa.Enum('owner', 'adult', 'member', 'teen', native_enum=False, length=20), nullable=False),
        sa.Column('nickname', sa.String(length=60), nullable=True),
        sa.Column('spending_limit', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('can_checkout', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('can_manage_members', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('can_view_all_orders', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('status', sa.Enum('active', 'suspended', native_enum=False, length=20), nullable=False),
        sa.Column('joined_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('spending_limit IS NULL OR spending_limit >= 0', name='ck_member_spending_limit_nonneg'),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('household_id', 'customer_id', name='uq_household_member_customer'),
    )
    op.create_index(op.f('ix_household_members_household_id'), 'household_members', ['household_id'], unique=False)
    op.create_index('ix_hh_members_customer', 'household_members', ['customer_id'], unique=False)

    # 3. Household Invitations
    op.create_table(
        'household_invitations',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('household_id', sa.Integer(), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('role', sa.Enum('owner', 'adult', 'member', 'teen', native_enum=False, length=20), nullable=False),
        sa.Column('invite_code', sa.String(length=64), nullable=False),
        sa.Column('invited_by_id', sa.Integer(), nullable=False),
        sa.Column('status', sa.Enum('pending', 'accepted', 'rejected', 'revoked', 'expired', native_enum=False, length=20), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['invited_by_id'], ['customers.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('invite_code', name='uq_hh_invitation_code'),
    )
    op.create_index(op.f('ix_household_invitations_household_id'), 'household_invitations', ['household_id'], unique=False)
    op.create_index('ix_hh_invitations_email', 'household_invitations', ['email'], unique=False)

    # 4. Household Cart Items
    op.create_table(
        'household_cart_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('household_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=False),
        sa.Column('added_by_customer_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('item_notes', sa.String(length=200), nullable=True),
        sa.Column('status', sa.Enum('approved', 'pending_approval', 'rejected', native_enum=False, length=25), nullable=False),
        sa.Column('approved_by_id', sa.Integer(), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('quantity > 0 AND quantity <= 1000', name='ck_hh_cart_item_qty'),
        sa.ForeignKeyConstraint(['added_by_customer_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['approved_by_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('household_id', 'sku_id', 'added_by_customer_id', name='uq_hh_cart_item_member_sku'),
    )
    op.create_index('ix_hh_cart_items_hh_status', 'household_cart_items', ['household_id', 'status'], unique=False)
    op.create_index(op.f('ix_household_cart_items_added_by_customer_id'), 'household_cart_items', ['added_by_customer_id'], unique=False)
    op.create_index(op.f('ix_household_cart_items_household_id'), 'household_cart_items', ['household_id'], unique=False)

    # 5. Household Shopping Lists
    op.create_table(
        'household_shopping_lists',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('household_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('created_by_id', sa.Integer(), nullable=False),
        sa.Column('is_default', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['created_by_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_household_shopping_lists_household_id'), 'household_shopping_lists', ['household_id'], unique=False)

    # 6. Household Shopping List Items
    op.create_table(
        'household_shopping_list_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('list_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=True),
        sa.Column('item_name', sa.String(length=200), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('added_by_id', sa.Integer(), nullable=False),
        sa.Column('assigned_to_id', sa.Integer(), nullable=True),
        sa.Column('is_checked', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('checked_by_id', sa.Integer(), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('quantity > 0 AND quantity <= 1000', name='ck_hh_list_item_qty'),
        sa.ForeignKeyConstraint(['added_by_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['assigned_to_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['checked_by_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['list_id'], ['household_shopping_lists.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_household_shopping_list_items_list_id'), 'household_shopping_list_items', ['list_id'], unique=False)

    # 7. Product Subscriptions
    op.create_table(
        'product_subscriptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('household_id', sa.Integer(), nullable=True),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('delivery_address_id', sa.Integer(), nullable=True),
        sa.Column('delivery_address_snapshot', sa.JSON(), nullable=True),
        sa.Column('status', sa.Enum('active', 'paused', 'cancelled', native_enum=False, length=20), nullable=False),
        sa.Column('frequency', sa.Enum('daily', 'weekly', 'fortnightly', 'monthly', native_enum=False, length=20), nullable=False),
        sa.Column('delivery_day_of_week', sa.Integer(), nullable=True),
        sa.Column('delivery_day_of_month', sa.Integer(), nullable=True),
        sa.Column('preferred_time_window', sa.String(length=40), server_default='07:00-09:00', nullable=False),
        sa.Column('payment_method', sa.String(length=30), server_default='cash_on_delivery', nullable=False),
        sa.Column('payment_mandate_id', sa.String(length=100), nullable=True),
        sa.Column('allow_substitutions', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('notes', sa.String(length=500), nullable=True),
        sa.Column('next_delivery_date', sa.Date(), nullable=True),
        sa.Column('paused_until', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('delivery_day_of_week IS NULL OR (delivery_day_of_week >= 0 AND delivery_day_of_week <= 6)', name='ck_sub_delivery_day_of_week'),
        sa.CheckConstraint('delivery_day_of_month IS NULL OR (delivery_day_of_month >= 1 AND delivery_day_of_month <= 28)', name='ck_sub_delivery_day_of_month'),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['delivery_address_id'], ['customer_addresses.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['household_id'], ['households.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['location_id'], ['locations.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_product_subscriptions_customer_id'), 'product_subscriptions', ['customer_id'], unique=False)
    op.create_index(op.f('ix_product_subscriptions_household_id'), 'product_subscriptions', ['household_id'], unique=False)
    op.create_index(op.f('ix_product_subscriptions_location_id'), 'product_subscriptions', ['location_id'], unique=False)
    op.create_index(op.f('ix_product_subscriptions_next_delivery_date'), 'product_subscriptions', ['next_delivery_date'], unique=False)
    op.create_index(op.f('ix_product_subscriptions_org_id'), 'product_subscriptions', ['org_id'], unique=False)

    # 8. Product Subscription Items
    op.create_table(
        'product_subscription_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('subscription_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('estimated_unit_price', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('estimated_unit_price >= 0', name='ck_product_sub_item_price'),
        sa.CheckConstraint('quantity > 0 AND quantity <= 100', name='ck_product_sub_item_qty'),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.ForeignKeyConstraint(['subscription_id'], ['product_subscriptions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('subscription_id', 'sku_id', name='uq_product_sub_item_sku'),
    )
    op.create_index(op.f('ix_product_subscription_items_subscription_id'), 'product_subscription_items', ['subscription_id'], unique=False)

    # 9. Product Subscription Deliveries
    op.create_table(
        'product_subscription_deliveries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('subscription_id', sa.Integer(), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('status', sa.Enum('scheduled', 'skipped', 'order_created', 'failed', 'cancelled', native_enum=False, length=30), nullable=False),
        sa.Column('skip_reason', sa.String(length=200), nullable=True),
        sa.Column('order_id', sa.Integer(), nullable=True),
        sa.Column('failure_reason', sa.String(length=300), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['subscription_id'], ['product_subscriptions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('subscription_id', 'scheduled_date', name='uq_product_sub_delivery_date'),
    )
    op.create_index('ix_product_sub_deliveries_date_status', 'product_subscription_deliveries', ['scheduled_date', 'status'], unique=False)
    op.create_index(op.f('ix_product_subscription_deliveries_order_id'), 'product_subscription_deliveries', ['order_id'], unique=False)
    op.create_index(op.f('ix_product_subscription_deliveries_subscription_id'), 'product_subscription_deliveries', ['subscription_id'], unique=False)

    # 10. Columns added to orders & order_items
    op.add_column('orders', sa.Column('household_id', sa.Integer(), nullable=True))
    op.add_column('orders', sa.Column('subscription_id', sa.Integer(), nullable=True))
    op.create_foreign_key('fk_orders_household', 'orders', 'households', ['household_id'], ['id'], ondelete='SET NULL')
    op.create_foreign_key('fk_orders_subscription', 'orders', 'product_subscriptions', ['subscription_id'], ['id'], ondelete='SET NULL')
    op.create_index(op.f('ix_orders_household_id'), 'orders', ['household_id'], unique=False)
    op.create_index(op.f('ix_orders_subscription_id'), 'orders', ['subscription_id'], unique=False)

    op.add_column('order_items', sa.Column('attributed_customer_id', sa.Integer(), nullable=True))
    op.add_column('order_items', sa.Column('item_notes', sa.String(length=200), nullable=True))
    op.create_foreign_key('fk_order_items_attributed_customer', 'order_items', 'customers', ['attributed_customer_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint('fk_order_items_attributed_customer', 'order_items', type_='foreignkey')
    op.drop_column('order_items', 'item_notes')
    op.drop_column('order_items', 'attributed_customer_id')

    op.drop_index(op.f('ix_orders_subscription_id'), table_name='orders')
    op.drop_index(op.f('ix_orders_household_id'), table_name='orders')
    op.drop_constraint('fk_orders_subscription', 'orders', type_='foreignkey')
    op.drop_constraint('fk_orders_household', 'orders', type_='foreignkey')
    op.drop_column('orders', 'subscription_id')
    op.drop_column('orders', 'household_id')

    op.drop_table('product_subscription_deliveries')
    op.drop_table('product_subscription_items')
    op.drop_table('product_subscriptions')
    op.drop_table('household_shopping_list_items')
    op.drop_table('household_shopping_lists')
    op.drop_table('household_cart_items')
    op.drop_table('household_invitations')
    op.drop_table('household_members')
    op.drop_table('households')
