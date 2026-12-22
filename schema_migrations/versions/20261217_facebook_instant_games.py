"""Add the disabled-by-default Facebook Instant Games foundation."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME


revision = '20261217_facebook_instant'
down_revision = '20261216_duel_tournament'
branch_labels = None
depends_on = None


def _precise_time():
    return sa.DateTime().with_variant(DATETIME(fsp=6), 'mysql')


def _make_credentials_nullable(inspector):
    columns = {column['name']: column for column in inspector.get_columns('users')}
    if not columns['email']['nullable']:
        op.alter_column(
            'users', 'email', existing_type=sa.String(120), nullable=True,
        )
    if not columns['password_hash']['nullable']:
        op.alter_column(
            'users', 'password_hash', existing_type=sa.String(255), nullable=True,
        )


def upgrade():
    inspector = sa.inspect(op.get_bind())
    _make_credentials_nullable(inspector)
    precise_time = _precise_time()

    if not inspector.has_table('external_identities'):
        op.create_table(
            'external_identities',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('provider', sa.String(40), nullable=False),
            sa.Column('provider_app_id', sa.String(80), nullable=False),
            sa.Column('provider_player_id_hash', sa.String(64), nullable=False),
            sa.Column('status', sa.String(24), nullable=False, server_default='linked'),
            sa.Column('consent_version', sa.String(40), nullable=True),
            sa.Column('consented_at', precise_time, nullable=True),
            sa.Column('linked_at', precise_time, nullable=False),
            sa.Column('last_authenticated_at', precise_time, nullable=True),
            sa.Column('revoked_at', precise_time, nullable=True),
            sa.Column('created_at', precise_time, nullable=False),
            sa.Column('updated_at', precise_time, nullable=False),
            sa.UniqueConstraint(
                'provider', 'provider_app_id', 'provider_player_id_hash',
                name='uq_external_identity_provider_player',
            ),
        )
        op.create_index(
            'idx_external_identities_user_id', 'external_identities', ['user_id'],
        )
        op.create_index(
            'idx_external_identities_provider_status', 'external_identities',
            ['provider', 'status'],
        )

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('account_deletion_requests'):
        op.create_table(
            'account_deletion_requests',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('confirmation_code', sa.String(48), nullable=False, unique=True),
            sa.Column('source_platform', sa.String(40), nullable=False, server_default='web'),
            sa.Column('status', sa.String(24), nullable=False, server_default='pending'),
            sa.Column('reason', sa.String(500), nullable=True),
            sa.Column('retention_note', sa.Text(), nullable=True),
            sa.Column('requested_at', precise_time, nullable=False),
            sa.Column('ownership_verified_at', precise_time, nullable=True),
            sa.Column('reviewed_by', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
            sa.Column('reviewed_at', precise_time, nullable=True),
            sa.Column('completed_at', precise_time, nullable=True),
            sa.Column('created_at', precise_time, nullable=False),
            sa.Column('updated_at', precise_time, nullable=False),
        )
        op.create_index(
            'idx_account_deletion_status_created', 'account_deletion_requests',
            ['status', 'created_at'],
        )
        op.create_index(
            'idx_account_deletion_user_id', 'account_deletion_requests', ['user_id'],
        )

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('external_auth_challenges'):
        op.create_table(
            'external_auth_challenges',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('provider', sa.String(40), nullable=False),
            sa.Column('nonce_hash', sa.String(64), nullable=False, unique=True),
            sa.Column('created_at', precise_time, nullable=False),
            sa.Column('expires_at', precise_time, nullable=False),
            sa.Column('used_at', precise_time, nullable=True),
        )
        op.create_index(
            'ix_external_auth_challenges_provider', 'external_auth_challenges', ['provider'],
        )
        op.create_index(
            'ix_external_auth_challenges_expires_at', 'external_auth_challenges', ['expires_at'],
        )

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('external_platform_sessions'):
        op.create_table(
            'external_platform_sessions',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
            sa.Column(
                'external_identity_id', sa.Integer(),
                sa.ForeignKey('external_identities.id'), nullable=False,
            ),
            sa.Column('provider', sa.String(40), nullable=False),
            sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
            sa.Column('scope', sa.String(120), nullable=False, server_default='free_play'),
            sa.Column('created_at', precise_time, nullable=False),
            sa.Column('last_seen_at', precise_time, nullable=True),
            sa.Column('expires_at', precise_time, nullable=False),
            sa.Column('revoked_at', precise_time, nullable=True),
        )
        op.create_index(
            'idx_external_platform_sessions_user', 'external_platform_sessions', ['user_id'],
        )
        op.create_index(
            'idx_external_platform_sessions_expiry', 'external_platform_sessions',
            ['provider', 'expires_at'],
        )


def downgrade():
    raise RuntimeError(
        'Destructive schema downgrade is disabled; restore the verified backup.'
    )
