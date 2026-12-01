"""Snapshot paid tournament prize schedules and retain their platform share."""
from alembic import op
import sqlalchemy as sa

revision = '20261201_prize_schedules'
down_revision = '20261112_match_chat_push'
branch_labels = None
depends_on = None


def upgrade():
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('tournaments')}
    for column in (
        sa.Column('prize_schedule', sa.JSON(none_as_null=True), nullable=True),
        sa.Column('prize_platform_amount', sa.Numeric(12, 2), nullable=True),
    ):
        if column.name not in existing:
            op.add_column('tournaments', column)


def downgrade():
    raise RuntimeError('Destructive schema downgrade is disabled; use a reviewed forward migration.')
