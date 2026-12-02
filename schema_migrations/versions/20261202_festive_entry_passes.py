"""add root-funded festive E2 entry passes

Revision ID: 20261202_festive_entry_passes
Revises: 20261201_entry_balance
"""
from alembic import op
import sqlalchemy as sa


revision = '20261202_festive_entry_passes'
down_revision = '20261201_entry_balance'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    table_name = 'festive_entry_passes'
    index_name = 'idx_festive_entry_pass_status_expiry'

    # The baseline creates current model tables. Older deployments still need
    # this table, and MySQL may retain it if a previous index creation failed.
    if not sa.inspect(bind).has_table(table_name):
        op.create_table(
            table_name,
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('sponsor_player_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=True),
            sa.Column('amount', sa.Float(), nullable=False, server_default='2'),
            sa.Column('status', sa.String(length=20), nullable=False, server_default='available'),
            sa.Column('issued_at', sa.DateTime(), nullable=False),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('redeemed_at', sa.DateTime(), nullable=True),
            sa.Column('redeemed_tournament_id', sa.Integer(), sa.ForeignKey('tournaments.id'), nullable=True),
            sa.UniqueConstraint('user_id', name='uq_festive_entry_pass_user'),
        )

    indexes = sa.inspect(bind).get_indexes(table_name)
    if not any(index['name'] == index_name for index in indexes):
        op.create_index(index_name, table_name, ['status', 'expires_at'])


def downgrade():
    op.drop_index('idx_festive_entry_pass_status_expiry', table_name='festive_entry_passes')
    op.drop_table('festive_entry_passes')
