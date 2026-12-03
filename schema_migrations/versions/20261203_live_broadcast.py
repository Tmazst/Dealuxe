"""Add the uMshova Dealuxe Live control plane.

Revision ID: 20261203_live_broadcast
Revises: 20261202_festive_entry_passes
"""
from alembic import op
import sqlalchemy as sa

revision = '20261203_live_broadcast'
down_revision = '20261202_festive_entry_passes'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table('live_broadcast_settings'):
        op.create_table(
            'live_broadcast_settings',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('mode', sa.String(12), nullable=False, server_default='automatic'),
            sa.Column('tournament_id', sa.Integer(), sa.ForeignKey('tournaments.id'), nullable=True),
            sa.Column('match_id', sa.Integer(), sa.ForeignKey('tournament_matches.id'), nullable=True),
            sa.Column('match_locked', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('prioritize_playoffs', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('prioritize_final', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('show_hands', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('delay_seconds', sa.Integer(), nullable=False, server_default='90'),
            sa.Column('animations_enabled', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('sound_enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('auto_transition', sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column('sponsor_name', sa.String(80), nullable=False, server_default=''),
            sa.Column('sponsor_logo_url', sa.String(500), nullable=False, server_default=''),
            sa.Column('updated_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
