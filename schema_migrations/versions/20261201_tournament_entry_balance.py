"""Persist the wallet type selected when creating a tournament."""
from alembic import op
import sqlalchemy as sa

revision = '20261201_entry_balance'
down_revision = '20261201_prize_schedules'
branch_labels = None
depends_on = None


def upgrade():
    columns = sa.inspect(op.get_bind()).get_columns('tournaments')
    if not any(column['name'] == 'entry_balance_type' for column in columns):
        op.add_column('tournaments', sa.Column('entry_balance_type', sa.String(20), nullable=True))


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
