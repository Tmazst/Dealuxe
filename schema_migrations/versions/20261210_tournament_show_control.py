"""Add event presentation and sequential fixture control.

Revision ID: 20261210_tournament_show_control
Revises: 20261210_claim_clock_rulings
"""
from alembic import op
import sqlalchemy as sa


revision = '20261210_tournament_show_control'
down_revision = '20261210_claim_clock_rulings'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table('tournament_show_controls'):
        op.create_table(
            'tournament_show_controls',
            sa.Column('tournament_id', sa.Integer(), sa.ForeignKey('tournaments.id'), primary_key=True),
            sa.Column('sequential_enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column('released_match_id', sa.Integer(), sa.ForeignKey('tournament_matches.id'), nullable=True),
            sa.Column('scene', sa.String(20), nullable=False, server_default='auto'),
            sa.Column('updated_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
