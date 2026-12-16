"""Remember that a player acknowledged Ref Mvelo's live-roll explanation."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = '20261216_roll_notice_acknowledgement'
down_revision = '20261216_active_game_roll'
branch_labels = None
depends_on = None


def upgrade():
    precise_time = sa.DateTime().with_variant(DATETIME(fsp=6), 'mysql')
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('users')}
    if 'roll_notice_acknowledged_at' not in existing:
        op.add_column('users', sa.Column('roll_notice_acknowledged_at', precise_time, nullable=True))


def downgrade():
    op.drop_column('users', 'roll_notice_acknowledged_at')
