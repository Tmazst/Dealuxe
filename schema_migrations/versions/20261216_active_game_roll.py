"""Track an unanswered live attack through its roll offer and grace period."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = '20261216_active_game_roll'
down_revision = '20261215_wallet_withdrawals'
branch_labels = None
depends_on = None


def upgrade():
    precise_time = sa.DateTime().with_variant(DATETIME(fsp=6), 'mysql')
    op.add_column('game_rooms', sa.Column('active_roll_status', sa.String(12), nullable=True))
    op.add_column('game_rooms', sa.Column('active_roll_requested_by', sa.Integer(), nullable=True))
    op.add_column('game_rooms', sa.Column('active_roll_deadline', precise_time, nullable=True))


def downgrade():
    op.drop_column('game_rooms', 'active_roll_deadline')
    op.drop_column('game_rooms', 'active_roll_requested_by')
    op.drop_column('game_rooms', 'active_roll_status')
