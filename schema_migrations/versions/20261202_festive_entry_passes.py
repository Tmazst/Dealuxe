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
    op.create_table(
        'festive_entry_passes',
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
    op.create_index(
        'idx_festive_entry_pass_status_expiry', 'festive_entry_passes',
        ['status', 'expires_at'], unique=False,
    )


def downgrade():
    op.drop_index('idx_festive_entry_pass_status_expiry', table_name='festive_entry_passes')
    op.drop_table('festive_entry_passes')
