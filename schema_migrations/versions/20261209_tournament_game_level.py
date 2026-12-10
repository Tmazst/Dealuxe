"""Store the game difficulty selected by a tournament host.

Revision ID: 20261209_tournament_game_level
Revises: 20261203_live_broadcast
"""
from alembic import op
import sqlalchemy as sa


revision = '20261209_tournament_game_level'
down_revision = '20261203_live_broadcast'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {column['name'] for column in sa.inspect(bind).get_columns('tournaments')}
    if 'game_level' not in columns:
        op.add_column('tournaments', sa.Column(
            'game_level', sa.Integer(), nullable=False, server_default='1',
        ))


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
