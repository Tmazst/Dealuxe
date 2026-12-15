"""Add auditable real-wallet withdrawal requests."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME


revision = '20261215_wallet_withdrawals'
down_revision = '20261215_treasury_snapshots'
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table('wallet_withdrawals'):
        return
    precise_time = sa.DateTime().with_variant(DATETIME(fsp=6), 'mysql')
    op.create_table(
        'wallet_withdrawals',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('player_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('transaction_id', sa.Integer(), sa.ForeignKey('transactions.id'), nullable=False, unique=True),
        sa.Column('amount_cents', sa.BigInteger(), nullable=False),
        sa.Column('mobile_number', sa.String(20), nullable=True),
        sa.Column('status', sa.String(24), nullable=False),
        sa.Column('created_at', precise_time, nullable=False),
        sa.Column('reviewed_at', precise_time, nullable=True),
        sa.Column('reviewed_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('review_note', sa.String(255), nullable=True),
        sa.CheckConstraint('amount_cents > 0', name='ck_wallet_withdrawal_amount'),
    )
    op.create_index('ix_wallet_withdrawal_status', 'wallet_withdrawals', ['status', 'id'])
    op.create_index('ix_wallet_withdrawal_player', 'wallet_withdrawals', ['player_id', 'id'])


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
