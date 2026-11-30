"""Staff two-factor authentication: encrypted TOTP secret, replay guard, pending enrollment; hashed recovery codes

Revision ID: 0016_staff_mfa
Revises: 0015_ops_security
Create Date: 2026-10-12 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0016_staff_mfa'
down_revision: Union[str, Sequence[str], None] = '0015_ops_security'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('users', sa.Column('mfa_secret_enc', sa.Text(), nullable=True))
    op.add_column('users', sa.Column('mfa_enabled_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('mfa_last_step', sa.BigInteger(), nullable=True))
    op.add_column('users', sa.Column('mfa_pending_secret_enc', sa.Text(), nullable=True))
    op.add_column('users', sa.Column('mfa_pending_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('user_recovery_codes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('code_hash', sa.String(length=100), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_user_recovery_codes_user_id'), 'user_recovery_codes', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_user_recovery_codes_user_id'), table_name='user_recovery_codes')
    op.drop_table('user_recovery_codes')
    for c in ('mfa_pending_at', 'mfa_pending_secret_enc', 'mfa_last_step', 'mfa_enabled_at', 'mfa_secret_enc'):
        op.drop_column('users', c)
