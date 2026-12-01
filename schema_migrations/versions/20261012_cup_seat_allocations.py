"""Add empty-Cup seat allocations and audited seat sources.

Revision ID: 20261012_cup_seat_allocations
Revises: 20261006_tournament_code_length
"""

from alembic import op
import sqlalchemy as sa


revision = '20261012_cup_seat_allocations'
down_revision = '20261006_tournament_code_length'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tournament_columns = {column['name'] for column in inspector.get_columns('tournaments')}
    qualification_columns = {
        column['name']: column for column in inspector.get_columns('cup_qualifications')
    }
    # Fresh databases bootstrap from current model metadata. Existing databases
    # and interrupted MySQL migrations may have only some of these objects.
    for name in (
        'cup_qualifier_seats', 'cup_admin_invite_seats',
        'cup_sponsor_seats', 'cup_testing_seats',
    ):
        if name not in tournament_columns:
            op.add_column('tournaments', sa.Column(name, sa.Integer(), nullable=True))
    if 'cup_creation_mode' not in tournament_columns:
        op.add_column(
            'tournaments', sa.Column('cup_creation_mode', sa.String(30), nullable=True)
        )
    if not qualification_columns['source_tournament_id']['nullable']:
        op.alter_column(
            'cup_qualifications', 'source_tournament_id',
            existing_type=sa.Integer(), nullable=True,
        )
    for column in (
        sa.Column('target_cup_tournament_id', sa.Integer(), nullable=True),
        sa.Column(
            'seat_source', sa.String(30), nullable=False,
            server_default='bracket_winner',
        ),
        sa.Column('seat_source_reference', sa.String(120), nullable=True),
        sa.Column('seat_assigned_by', sa.Integer(), nullable=True),
    ):
        if column.name not in qualification_columns:
            op.add_column('cup_qualifications', column)

    inspector = sa.inspect(bind)
    foreign_keys = inspector.get_foreign_keys('cup_qualifications')
    for name, column, target_table in (
        ('fk_cup_qualifications_target_cup', 'target_cup_tournament_id', 'tournaments'),
        ('fk_cup_qualifications_seat_assigner', 'seat_assigned_by', 'users'),
    ):
        if not any(
            key['constrained_columns'] == [column]
            and key['referred_table'] == target_table
            and key['referred_columns'] == ['id']
            for key in foreign_keys
        ):
            op.create_foreign_key(name, 'cup_qualifications', target_table, [column], ['id'])

    indexes = inspector.get_indexes('cup_qualifications')
    if not any(index['name'] == 'idx_cup_qualifications_target_source' for index in indexes):
        op.create_index(
            'idx_cup_qualifications_target_source', 'cup_qualifications',
            ['target_cup_tournament_id', 'seat_source'],
        )


def downgrade():
    raise RuntimeError(
        'Destructive schema downgrade is disabled. Deploy a reviewed forward '
        'migration or restore a verified backup.'
    )
