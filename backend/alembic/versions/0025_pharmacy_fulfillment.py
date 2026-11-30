"""Phase 6: Licensed pharmacy marketplace, medicine catalog, prescription review and cold-chain fulfillment

Revision ID: 0025_pharmacy_fulfillment
Revises: 0024_mobile_retail
Create Date: 2026-10-16 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0025_pharmacy_fulfillment'
down_revision: Union[str, Sequence[str], None] = '0024_mobile_retail'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Medicine Metadata
    op.create_table(
        'medicine_metadata',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('product_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=True),
        sa.Column('drug_code', sa.String(length=50), nullable=True),
        sa.Column('generic_name', sa.String(length=300), nullable=False),
        sa.Column('brand_name', sa.String(length=300), nullable=False),
        sa.Column('manufacturer', sa.String(length=200), nullable=False),
        sa.Column('dosage_form', sa.Enum('tablet', 'capsule', 'syrup', 'injection', 'ointment', 'drops', 'inhaler', 'powder', 'other', native_enum=False, length=50), nullable=False),
        sa.Column('strength', sa.String(length=100), nullable=False),
        sa.Column('pack_size', sa.String(length=100), nullable=False),
        sa.Column('units_per_pack', sa.Integer(), server_default='1', nullable=False),
        sa.Column('drug_schedule', sa.Enum('otc', 'schedule_h', 'schedule_h1', 'schedule_x_prohibited', 'controlled_substance_prohibited', 'restricted', native_enum=False, length=50), server_default='schedule_h', nullable=False),
        sa.Column('rx_required', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('storage_temperature', sa.Enum('ambient_15_25c', 'cool_8_15c', 'cold_chain_2_8c', 'deep_freeze_minus_20c', native_enum=False, length=50), server_default='ambient_15_25c', nullable=False),
        sa.Column('requires_cold_chain', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('is_restricted', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('restriction_reason', sa.String(length=500), nullable=True),
        sa.Column('max_order_quantity', sa.Integer(), server_default='5', nullable=False),
        sa.Column('is_recalled', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('recall_reason', sa.String(length=500), nullable=True),
        sa.Column('recall_initiated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('units_per_pack > 0', name='ck_medicine_units_pack_pos'),
        sa.CheckConstraint('max_order_quantity > 0', name='ck_medicine_max_order_pos'),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['product_id'], ['products.id']),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('product_id', name='uq_medicine_product'),
    )
    op.create_index(op.f('ix_medicine_metadata_org_id'), 'medicine_metadata', ['org_id'], unique=False)
    op.create_index(op.f('ix_medicine_metadata_product_id'), 'medicine_metadata', ['product_id'], unique=True)
    op.create_index(op.f('ix_medicine_metadata_sku_id'), 'medicine_metadata', ['sku_id'], unique=False)
    op.create_index('ix_medicine_metadata_drug_code', 'medicine_metadata', ['drug_code'], unique=False)
    op.create_index('ix_medicine_metadata_generic_name', 'medicine_metadata', ['generic_name'], unique=False)
    op.create_index('ix_medicine_metadata_brand_name', 'medicine_metadata', ['brand_name'], unique=False)
    op.create_index('ix_medicine_schedule', 'medicine_metadata', ['drug_schedule'], unique=False)
    op.create_index('ix_medicine_storage', 'medicine_metadata', ['storage_temperature'], unique=False)

    # 2. Pharmacy Store Licenses
    op.create_table(
        'pharmacy_store_licenses',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('license_number_20', sa.String(length=100), nullable=False),
        sa.Column('license_number_21', sa.String(length=100), nullable=False),
        sa.Column('license_valid_from', sa.DateTime(timezone=True), nullable=False),
        sa.Column('license_valid_to', sa.DateTime(timezone=True), nullable=False),
        sa.Column('registered_pharmacist_id', sa.Integer(), nullable=True),
        sa.Column('registered_pharmacist_name', sa.String(length=200), nullable=False),
        sa.Column('pharmacist_reg_number', sa.String(length=100), nullable=False),
        sa.Column('has_cold_chain_storage', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verified_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['location_id'], ['locations.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['registered_pharmacist_id'], ['users.id']),
        sa.ForeignKeyConstraint(['verified_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('location_id', name='uq_pharmacy_license_location'),
    )
    op.create_index(op.f('ix_pharmacy_store_licenses_org_id'), 'pharmacy_store_licenses', ['org_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_store_licenses_location_id'), 'pharmacy_store_licenses', ['location_id'], unique=True)

    # 3. Pharmacy Batches
    op.create_table(
        'pharmacy_batches',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('location_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=False),
        sa.Column('batch_number', sa.String(length=100), nullable=False),
        sa.Column('manufacturing_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expiry_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('mrp', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('received_quantity', sa.Integer(), server_default='0', nullable=False),
        sa.Column('available_quantity', sa.Integer(), server_default='0', nullable=False),
        sa.Column('reserved_quantity', sa.Integer(), server_default='0', nullable=False),
        sa.Column('dispensed_quantity', sa.Integer(), server_default='0', nullable=False),
        sa.Column('is_quarantined', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('quarantine_reason', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('available_quantity >= 0', name='ck_batch_avail_nonneg'),
        sa.CheckConstraint('reserved_quantity >= 0', name='ck_batch_reserved_nonneg'),
        sa.CheckConstraint('dispensed_quantity >= 0', name='ck_batch_dispensed_nonneg'),
        sa.CheckConstraint('mrp >= 0', name='ck_batch_mrp_nonneg'),
        sa.ForeignKeyConstraint(['location_id'], ['locations.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('location_id', 'sku_id', 'batch_number', name='uq_pharmacy_batch_location_sku'),
    )
    op.create_index(op.f('ix_pharmacy_batches_org_id'), 'pharmacy_batches', ['org_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_batches_location_id'), 'pharmacy_batches', ['location_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_batches_sku_id'), 'pharmacy_batches', ['sku_id'], unique=False)
    op.create_index('ix_pharmacy_batches_batch_number', 'pharmacy_batches', ['batch_number'], unique=False)
    op.create_index('ix_pharmacy_batch_expiry', 'pharmacy_batches', ['expiry_date'], unique=False)

    # 4. Prescriptions
    op.create_table(
        'prescriptions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('reference', sa.String(length=40), nullable=False),
        sa.Column('patient_name', sa.String(length=200), nullable=False),
        sa.Column('patient_age', sa.Integer(), nullable=True),
        sa.Column('patient_gender', sa.String(length=20), nullable=True),
        sa.Column('doctor_name', sa.String(length=200), nullable=False),
        sa.Column('doctor_reg_number', sa.String(length=100), nullable=False),
        sa.Column('clinic_hospital_name', sa.String(length=300), nullable=True),
        sa.Column('prescription_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('valid_until', sa.DateTime(timezone=True), nullable=False),
        sa.Column('document_storage_key', sa.String(length=255), nullable=False),
        sa.Column('document_filename', sa.String(length=255), nullable=False),
        sa.Column('document_hash', sa.String(length=64), nullable=False),
        sa.Column('document_mime_type', sa.String(length=100), nullable=False),
        sa.Column('status', sa.Enum('submitted', 'under_review', 'clarification_requested', 'approved', 'rejected', 'expired', 'cancelled', native_enum=False, length=40), server_default='submitted', nullable=False),
        sa.Column('rejection_reason', sa.Enum('expired_prescription', 'illegible_details', 'missing_doctor_reg_number', 'missing_doctor_signature', 'schedule_x_narcotic_forbidden', 'tampering_suspected', 'patient_name_mismatch', 'quantity_exceeds_regulatory_limit', 'doctor_specialization_mismatch', 'other', native_enum=False, length=50), nullable=True),
        sa.Column('rejection_notes', sa.Text(), nullable=True),
        sa.Column('clarification_requested_notes', sa.Text(), nullable=True),
        sa.Column('customer_clarification_response', sa.Text(), nullable=True),
        sa.Column('reviewed_by_pharmacist_id', sa.Integer(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('pharmacist_notes', sa.Text(), nullable=True),
        sa.Column('ai_extracted_text', sa.Text(), nullable=True),
        sa.Column('ai_confidence_score', sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column('data_retention_until', sa.DateTime(timezone=True), nullable=False),
        sa.Column('is_anonymized', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['reviewed_by_pharmacist_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('reference', name='uq_prescription_reference'),
    )
    op.create_index(op.f('ix_prescriptions_org_id'), 'prescriptions', ['org_id'], unique=False)
    op.create_index('ix_prescriptions_customer', 'prescriptions', ['customer_id'], unique=False)
    op.create_index('ix_prescriptions_status', 'prescriptions', ['status'], unique=False)
    op.create_index('ix_prescriptions_valid_until', 'prescriptions', ['valid_until'], unique=False)

    # 5. Prescription Audit Logs
    op.create_table(
        'prescription_audit_logs',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('prescription_id', sa.Integer(), nullable=False),
        sa.Column('actor_type', sa.String(length=30), nullable=False),
        sa.Column('actor_id', sa.Integer(), nullable=True),
        sa.Column('actor_name', sa.String(length=200), nullable=True),
        sa.Column('action', sa.String(length=50), nullable=False),
        sa.Column('from_status', sa.String(length=40), nullable=True),
        sa.Column('to_status', sa.String(length=40), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['prescription_id'], ['prescriptions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_prescription_audit_logs_presc', 'prescription_audit_logs', ['prescription_id'], unique=False)

    # 6. Pharmacy Orders
    op.create_table(
        'pharmacy_orders',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=False),
        sa.Column('prescription_id', sa.Integer(), nullable=True),
        sa.Column('dispensing_pharmacist_id', sa.Integer(), nullable=True),
        sa.Column('dispensed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tamper_seal_number', sa.String(length=100), nullable=True),
        sa.Column('packaging_type', sa.Enum('standard_tamper_evident', 'insulated_cold_box', 'light_resistant_amber', native_enum=False, length=40), server_default='standard_tamper_evident', nullable=False),
        sa.Column('requires_cold_chain', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('cold_chain_pack_temp_c', sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column('cold_chain_logger_id', sa.String(length=100), nullable=True),
        sa.Column('requires_adult_handover', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('handover_otp', sa.String(length=10), nullable=True),
        sa.Column('handover_recipient_name', sa.String(length=200), nullable=True),
        sa.Column('handover_recipient_age', sa.Integer(), nullable=True),
        sa.Column('handover_verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('handover_verified_by_driver_id', sa.Integer(), nullable=True),
        sa.Column('failed_delivery_reason', sa.String(length=500), nullable=True),
        sa.Column('returned_to_pharmacy_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.Enum('pending_prescription_approval', 'approved_for_dispensing', 'dispensed_and_packed', 'out_for_delivery', 'delivered', 'delivery_failed_returned_to_pharmacy', 'quarantined_or_cancelled', native_enum=False, length=50), server_default='pending_prescription_approval', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['dispensing_pharmacist_id'], ['users.id']),
        sa.ForeignKeyConstraint(['handover_verified_by_driver_id'], ['users.id']),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['prescription_id'], ['prescriptions.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id', name='uq_pharmacy_order_order_id'),
    )
    op.create_index(op.f('ix_pharmacy_orders_org_id'), 'pharmacy_orders', ['org_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_orders_order_id'), 'pharmacy_orders', ['order_id'], unique=True)
    op.create_index(op.f('ix_pharmacy_orders_prescription_id'), 'pharmacy_orders', ['prescription_id'], unique=False)
    op.create_index('ix_pharmacy_orders_status', 'pharmacy_orders', ['status'], unique=False)

    # 7. Pharmacy Order Item Batches
    op.create_table(
        'pharmacy_order_item_batches',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('pharmacy_order_id', sa.Integer(), nullable=False),
        sa.Column('order_item_id', sa.Integer(), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=False),
        sa.Column('sku_id', sa.Integer(), nullable=False),
        sa.Column('batch_number', sa.String(length=100), nullable=False),
        sa.Column('manufacturing_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expiry_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('quantity > 0', name='ck_dispense_batch_qty_pos'),
        sa.ForeignKeyConstraint(['batch_id'], ['pharmacy_batches.id']),
        sa.ForeignKeyConstraint(['order_item_id'], ['order_items.id']),
        sa.ForeignKeyConstraint(['pharmacy_order_id'], ['pharmacy_orders.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_pharmacy_order_item_batches_order', 'pharmacy_order_item_batches', ['pharmacy_order_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_order_item_batches_order_item_id'), 'pharmacy_order_item_batches', ['order_item_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_order_item_batches_batch_id'), 'pharmacy_order_item_batches', ['batch_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_order_item_batches_sku_id'), 'pharmacy_order_item_batches', ['sku_id'], unique=False)

    # 8. Pharmacy Product Recalls
    op.create_table(
        'pharmacy_product_recalls',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('org_id', sa.Integer(), nullable=False),
        sa.Column('recall_reference', sa.String(length=50), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=True),
        sa.Column('sku_id', sa.Integer(), nullable=False),
        sa.Column('product_id', sa.Integer(), nullable=False),
        sa.Column('initiated_by', sa.String(length=200), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('action_type', sa.String(length=50), nullable=False),
        sa.Column('affected_orders_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('quarantined_units', sa.Integer(), server_default='0', nullable=False),
        sa.Column('status', sa.String(length=40), server_default='initiated', nullable=False),
        sa.Column('created_by_user_id', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['batch_id'], ['pharmacy_batches.id']),
        sa.ForeignKeyConstraint(['created_by_user_id'], ['users.id']),
        sa.ForeignKeyConstraint(['org_id'], ['organizations.id']),
        sa.ForeignKeyConstraint(['product_id'], ['products.id']),
        sa.ForeignKeyConstraint(['sku_id'], ['skus.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('recall_reference', name='uq_pharmacy_recall_ref'),
    )
    op.create_index(op.f('ix_pharmacy_product_recalls_org_id'), 'pharmacy_product_recalls', ['org_id'], unique=False)
    op.create_index('ix_pharmacy_recalls_batch', 'pharmacy_product_recalls', ['batch_id'], unique=False)
    op.create_index('ix_pharmacy_recalls_sku', 'pharmacy_product_recalls', ['sku_id'], unique=False)
    op.create_index(op.f('ix_pharmacy_product_recalls_product_id'), 'pharmacy_product_recalls', ['product_id'], unique=False)


def downgrade() -> None:
    op.drop_table('pharmacy_product_recalls')
    op.drop_table('pharmacy_order_item_batches')
    op.drop_table('pharmacy_orders')
    op.drop_table('prescription_audit_logs')
    op.drop_table('prescriptions')
    op.drop_table('pharmacy_batches')
    op.drop_table('pharmacy_store_licenses')
    op.drop_table('medicine_metadata')
