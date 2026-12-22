"""Version Facebook identity hashes independently of the Meta App Secret."""

from alembic import op
import sqlalchemy as sa


revision = '20261222_facebook_identity_hash'
down_revision = '20261217_facebook_instant'
branch_labels = None
depends_on = None


def upgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('external_identities')}
    if 'identity_hash_version' not in columns:
        op.add_column('external_identities', sa.Column(
            'identity_hash_version', sa.Integer(), nullable=False, server_default='1',
        ))


def downgrade():
    raise RuntimeError('Identity hash version downgrade requires restoring the verified backup.')
