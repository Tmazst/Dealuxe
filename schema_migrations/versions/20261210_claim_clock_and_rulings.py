"""Persist independent claim clocks and Ref Mvelo match rulings.

Revision ID: 20261210_claim_clock_rulings
Revises: 20261209_tournament_game_level
"""
from alembic import op
import sqlalchemy as sa


revision = '20261210_claim_clock_rulings'
down_revision = '20261209_tournament_game_level'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    room_columns = {column['name'] for column in sa.inspect(bind).get_columns('game_rooms')}
    if 'claim_deadline' not in room_columns:
        op.add_column('game_rooms', sa.Column('claim_deadline', sa.DateTime(), nullable=True))
    if 'official_history' not in room_columns:
        op.add_column('game_rooms', sa.Column('official_history', sa.Text(), nullable=True))
    match_columns = {column['name'] for column in sa.inspect(bind).get_columns('tournament_matches')}
    if 'official_ruling' not in match_columns:
        op.add_column('tournament_matches', sa.Column('official_ruling', sa.Text(), nullable=True))


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
