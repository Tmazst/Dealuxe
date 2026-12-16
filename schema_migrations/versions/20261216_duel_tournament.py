"""Allow exactly two players in cash Duel tournaments."""

from alembic import op
import sqlalchemy as sa


revision = '20261216_duel_tournament'
down_revision = '20261216_roll_notice_ack'
branch_labels = None
depends_on = None


CONSTRAINT = 'ck_tournaments_max_players_allowed'
RULE = (
    "(tournament_type = 'cup' AND max_players IN (16, 32, 64)) OR "
    "(tournament_type = 'duel' AND max_players = 2) OR "
    "(tournament_type NOT IN ('cup', 'duel') AND max_players IN (4, 8, 16))"
)


def upgrade():
    bind = op.get_bind()
    existing = next((row for row in sa.inspect(bind).get_check_constraints('tournaments')
                     if row.get('name') == CONSTRAINT), None)
    if existing and "'duel'" in str(existing.get('sqltext', '')).lower():
        return
    if bind.dialect.name == 'sqlite':
        with op.batch_alter_table('tournaments', recreate='always') as batch:
            if existing:
                batch.drop_constraint(CONSTRAINT, type_='check')
            batch.create_check_constraint(CONSTRAINT, RULE)
    else:
        if existing:
            op.drop_constraint(CONSTRAINT, 'tournaments', type_='check')
        op.create_check_constraint(CONSTRAINT, 'tournaments', RULE)


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
