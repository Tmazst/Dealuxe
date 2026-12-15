"""Store dated MojaPOS merchant balance snapshots."""

from alembic import op
import sqlalchemy as sa


revision = '20261215_treasury_snapshots'
down_revision = '20261210_tournament_show_control'
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table('gateway_balance_snapshots'):
        return
    op.create_table(
        'gateway_balance_snapshots',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('environment', sa.String(10), nullable=False),
        sa.Column('merchant_id', sa.String(120), nullable=False),
        sa.Column('statement_reference', sa.String(120), nullable=False),
        sa.Column('balance_cents', sa.BigInteger(), nullable=False),
        sa.Column('available_cents', sa.BigInteger(), nullable=True),
        sa.Column('source', sa.String(20), nullable=False),
        sa.Column('as_of', sa.DateTime(), nullable=False),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
        sa.Column('recorded_by', sa.Integer(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.UniqueConstraint(
            'environment', 'merchant_id', 'statement_reference',
            name='uq_gateway_balance_statement',
        ),
        sa.CheckConstraint(
            'available_cents IS NULL OR available_cents >= 0',
            name='ck_gateway_balance_available',
        ),
    )
    op.create_index(
        'ix_gateway_balance_as_of', 'gateway_balance_snapshots',
        ['environment', 'merchant_id', 'as_of', 'id'],
    )


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
