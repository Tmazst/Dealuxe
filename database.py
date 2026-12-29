"""
Database Configuration and Models
SQLAlchemy setup for Dealuxe Card Game
"""
from flask import current_app
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime
import os
from pathlib import Path
import uuid
from sqlalchemy import DateTime as SQLAlchemyDateTime, inspect, text
from sqlalchemy.dialects.mysql import DATETIME as MySQLDateTime
from sqlalchemy.engine import make_url
from sqlalchemy.orm import synonym
from werkzeug.security import generate_password_hash, check_password_hash


db = SQLAlchemy()

# SQLite already retains microseconds. MySQL requires DATETIME(6) explicitly;
# without it, a migration silently truncates ordering/audit timestamps.
PRECISE_DATETIME = SQLAlchemyDateTime().with_variant(
    MySQLDateTime(fsp=6), 'mysql'
)

_sqlalchemy_drop_all = db.drop_all


_TEST_ENVIRONMENT_NAMES = {'test', 'testing'}


def _is_test_environment(app):
    environment = str(
        os.environ.get('APP_ENV')
        or os.environ.get('FLASK_ENV')
        or os.environ.get('ENV')
        or ''
    ).strip().lower()
    return bool(app.config.get('TESTING')) or environment in _TEST_ENVIRONMENT_NAMES


def _is_protected_sqlite_url(url, instance_path):
    if url.get_backend_name() != 'sqlite' or not url.database:
        return False
    if url.database == ':memory:':
        return False
    active_path = Path(url.database)
    if not active_path.is_absolute():
        active_path = Path(instance_path) / active_path
    active_path = active_path.resolve()
    protected_path = (Path(instance_path) / 'dealuxe_game.db').resolve()
    return active_path == protected_path


def _mysql_test_database_is_explicitly_disposable(url):
    database_name = str(url.database or '').strip().lower()
    return (
        url.get_backend_name() == 'mysql'
        and database_name.endswith(('_test', '_testing'))
        and str(os.environ.get(
            'DEALUXE_ALLOW_TEST_DATABASE_DROP', 'false'
        )).strip().lower() in {'1', 'true', 'yes', 'on'}
    )


def _validate_test_database_target(app):
    """Refuse test startup when it points at a live/local application DB."""
    if not _is_test_environment(app):
        return
    url = make_url(app.config['SQLALCHEMY_DATABASE_URI'])
    backend = url.get_backend_name()
    if backend == 'sqlite':
        if _is_protected_sqlite_url(url, app.instance_path):
            raise RuntimeError(
                'Refusing test startup against instance/dealuxe_game.db. '
                'Set DEALUXE_DATABASE_URI to an explicit disposable database '
                'before importing app.'
            )
        return
    if backend == 'mysql' and not _mysql_test_database_is_explicitly_disposable(url):
        raise RuntimeError(
            'Refusing test startup against MySQL unless the database name ends '
            'in _test or _testing and DEALUXE_ALLOW_TEST_DATABASE_DROP=true.'
        )
    if backend != 'mysql':
        raise RuntimeError('Unsupported database backend selected for tests')


def _guarded_drop_all(*args, **kwargs):
    """Fail closed before destructive cleanup can reach a persistent database."""
    url = db.engine.url
    backend = url.get_backend_name()
    if _is_protected_sqlite_url(url, current_app.instance_path):
        raise RuntimeError(
            'Refusing db.drop_all() against instance/dealuxe_game.db. Select an '
            'explicit disposable database.'
        )
    if backend == 'mysql' and not (
        _is_test_environment(current_app)
        and _mysql_test_database_is_explicitly_disposable(url)
    ):
        raise RuntimeError(
            'Refusing db.drop_all() against MySQL. Destructive cleanup is allowed '
            'only for an explicitly opted-in _test or _testing database.'
        )
    if backend not in {'sqlite', 'mysql'}:
        raise RuntimeError('Refusing db.drop_all() for an unapproved database backend')
    return _sqlalchemy_drop_all(*args, **kwargs)


db.drop_all = _guarded_drop_all


def _table_has_column(table_name, column_name):
    """Check whether an SQLite table already includes a column."""
    if db.engine is None:
        return False
    if db.engine.name != 'sqlite':
        return True

    with db.engine.connect() as connection:
        rows = connection.execute(text(f'PRAGMA table_info({table_name})')).fetchall()
    return any(row[1] == column_name for row in rows)


def ensure_tournament_schema():
    """Add missing columns to existing tables when the database already exists.

    SQLAlchemy's ``db.create_all()`` never alters existing tables, so every
    new column added to the models after a database was first created must be
    listed here or legacy databases (e.g. a pre-existing VPS install) will fail
    with ``no such column``.
    """
    if db.engine is None:
        return

    if db.engine.name != 'sqlite':
        return

    for name, sql_type in (
        ('prize_schedule', 'JSON'), ('prize_platform_amount', 'NUMERIC(12, 2)'),
        ('entry_balance_type', 'VARCHAR(20)'),
        ('game_level', 'INTEGER NOT NULL DEFAULT 1'),
    ):
        if not _table_has_column('tournaments', name):
            db.session.execute(text(f'ALTER TABLE tournaments ADD COLUMN {name} {sql_type}'))
    db.session.commit()

    # with db.session.begin():
    #     for table_name, column_definition in [
    #         ('users', 'is_super_admin BOOLEAN DEFAULT 0'),
    #         ('bet_sessions', 'tournament_id INTEGER'),
    #         ('game_rooms', 'tournament_id INTEGER'),
    #         ('game_rooms', 'match_id INTEGER'),
    #         ('game_rooms', 'is_tournament_game BOOLEAN DEFAULT 0'),
    #         ('transactions', 'tournament_id INTEGER'),
    #         ('tournament_participants', 'lock_voted BOOLEAN DEFAULT 0'),
    #     ]:
    #         column_name = column_definition.split()[0]
    #         if not _table_has_column(table_name, column_name):
    #             db.session.execute(text(f'ALTER TABLE {table_name} ADD COLUMN {column_definition}'))

    #     for index_sql in [
    #         'CREATE INDEX IF NOT EXISTS idx_bet_sessions_tournament_id ON bet_sessions (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_game_rooms_tournament_id ON game_rooms (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_game_rooms_match_id ON game_rooms (match_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_transactions_tournament_id ON transactions (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournaments_status ON tournaments (status)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournaments_tournament_type ON tournaments (tournament_type)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_participants_tournament_id ON tournament_participants (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_participants_user_id ON tournament_participants (user_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_participants_status ON tournament_participants (status)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_brackets_tournament_id ON tournament_brackets (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_matches_tournament_id ON tournament_matches (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_matches_status ON tournament_matches (status)',
    #         'CREATE INDEX IF NOT EXISTS idx_tournament_prize_pools_tournament_id ON tournament_prize_pools (tournament_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_withdrawal_requests_user_id ON withdrawal_requests (user_id)',
    #         'CREATE INDEX IF NOT EXISTS idx_withdrawal_requests_status ON withdrawal_requests (status)',
    #     ]:
    #         db.session.execute(text(index_sql))


def ensure_user_account_schema():
    """Add user-account / KYC columns to an existing ``users`` table.

    ``db.create_all()`` never alters existing tables, so databases created
    before these columns existed need ALTER TABLE (SQLite path shown; the
    users table is small so this runs at startup inside init_db).
    """
    if db.engine is None:
        return
    if db.engine.name != 'sqlite':
        return

    user_columns = [
        ('match_chat_enabled', 'BOOLEAN NOT NULL DEFAULT 1'),
        ('mobile_money_number', 'VARCHAR(20)'),
        ('country', 'VARCHAR(50)'),
        ('address', 'VARCHAR(200)'),
        ('date_of_birth', 'DATE'),
        ('id_number', 'VARCHAR(50)'),
        ('kyc_document_path', 'VARCHAR(255)'),
        ('id_photo_path', 'VARCHAR(255)'),
        ('id_photo_back_path', 'VARCHAR(255)'),
        ('profile_image_path', 'VARCHAR(255)'),
        ('kyc_status', "VARCHAR(20) DEFAULT 'not_submitted'"),
        ('kyc_submitted_at', 'DATETIME'),
        ('verified_referral_count', 'INTEGER DEFAULT 0'),
    ]
    with db.session.begin():
        for column_name, column_definition in user_columns:
            if not _table_has_column('users', column_name):
                db.session.execute(text(f'ALTER TABLE users ADD COLUMN {column_name} {column_definition}'))
        if not _table_has_column('external_identities', 'identity_hash_version'):
            db.session.execute(text('ALTER TABLE external_identities ADD COLUMN identity_hash_version INTEGER NOT NULL DEFAULT 1'))


def ensure_payment_schema():
    """Add payment-related columns to existing tables (SQLite path).

    Legacy databases created before ``external_ref_id`` existed need the column
    added via ALTER TABLE; the index is created with IF NOT EXISTS so startup
    stays idempotent.
    """
    if db.engine is None:
        return
    if db.engine.name != 'sqlite':
        return
    with db.session.begin():
        if not _table_has_column('transactions', 'external_ref_id'):
            db.session.execute(text('ALTER TABLE transactions ADD COLUMN external_ref_id VARCHAR(64)'))
        if not _table_has_column('transactions', 'status'):
            db.session.execute(text("ALTER TABLE transactions ADD COLUMN status VARCHAR(20) DEFAULT 'pending'"))
        if not _table_has_column('transactions', 'gateway_transaction_id'):
            db.session.execute(text(
                'ALTER TABLE transactions ADD COLUMN gateway_transaction_id VARCHAR(255)'
            ))
        if not _table_has_column('transactions', 'currency'):
            db.session.execute(text(
                "ALTER TABLE transactions ADD COLUMN currency VARCHAR(3) DEFAULT 'SZL'"
            ))
        if not _table_has_column('transactions', 'payment_environment'):
            db.session.execute(text(
                'ALTER TABLE transactions ADD COLUMN payment_environment VARCHAR(20)'
            ))
        if not _table_has_column('transactions', 'reconciled_at'):
            db.session.execute(text(
                'ALTER TABLE transactions ADD COLUMN reconciled_at DATETIME'
            ))
        if not _table_has_column('transactions', 'reconciliation_code'):
            db.session.execute(text(
                'ALTER TABLE transactions ADD COLUMN reconciliation_code VARCHAR(40)'
            ))
        db.session.execute(text(
            'CREATE INDEX IF NOT EXISTS idx_transactions_external_ref_id '
            'ON transactions (external_ref_id)'
        ))
        db.session.execute(text(
            'CREATE UNIQUE INDEX IF NOT EXISTS uq_transactions_external_ref_id '
            'ON transactions (external_ref_id) WHERE external_ref_id IS NOT NULL'
        ))
        db.session.execute(text(
            'CREATE UNIQUE INDEX IF NOT EXISTS uq_transactions_gateway_transaction_id '
            'ON transactions (gateway_transaction_id) '
            'WHERE gateway_transaction_id IS NOT NULL'
        ))


def ensure_cup_qualification_schema():
    """Add roster-workflow fields to an existing Cup qualification table."""
    if db.engine is None or db.engine.name != 'sqlite':
        return
    if not inspect(db.engine).has_table('cup_qualifications'):
        return
    columns = [
        ('status_updated_at', 'DATETIME'),
        ('status_updated_by', 'INTEGER'),
        ('replacement_for_id', 'INTEGER'),
        ('original_user_id', 'INTEGER'),
        ('replacement_source_type', 'VARCHAR(30)'),
        ('replacement_source_reference', 'VARCHAR(120)'),
        ('target_cup_tournament_id', 'INTEGER'),
        ("seat_source", "VARCHAR(30) DEFAULT 'bracket_winner'"),
        ('seat_source_reference', 'VARCHAR(120)'),
        ('seat_assigned_by', 'INTEGER'),
    ]
    with db.session.begin():
        for column_name, column_definition in columns:
            if not _table_has_column('cup_qualifications', column_name):
                db.session.execute(text(
                    f'ALTER TABLE cup_qualifications ADD COLUMN {column_name} {column_definition}'
                ))


def ensure_hybrid_shadow_audit_schema():
    """Add observational matcher timing to databases created before migration 009."""
    if db.engine is None or db.engine.name != 'sqlite':
        return
    if not inspect(db.engine).has_table('discovery_match_audits'):
        return
    with db.session.begin():
        if not _table_has_column('discovery_match_audits', 'matching_duration_ms'):
            db.session.execute(text(
                'ALTER TABLE discovery_match_audits '
                'ADD COLUMN matching_duration_ms FLOAT'
            ))


def ensure_hybrid_game_preferences_schema():
    """Default-on per-game profile sharing for existing multiplayer rooms."""
    if db.engine is None or db.engine.name != 'sqlite':
        return
    if not inspect(db.engine).has_table('game_rooms'):
        return
    with db.session.begin():
        for column_name in (
            'player1_profile_visible',
            'player2_profile_visible',
        ):
            if not _table_has_column('game_rooms', column_name):
                db.session.execute(text(
                    f'ALTER TABLE game_rooms ADD COLUMN {column_name} '
                    'BOOLEAN NOT NULL DEFAULT 1'
                ))


def ensure_cup_event_details_schema():
    """Add public Cup event fields to an existing legacy SQLite database."""
    if db.engine is None or db.engine.name != 'sqlite':
        return
    if not inspect(db.engine).has_table('tournaments'):
        return
    columns = [
        ('card_count', 'INTEGER NOT NULL DEFAULT 8'),
        ('turn_duration_seconds', 'INTEGER NOT NULL DEFAULT 300'),
        ('is_promotional', 'BOOLEAN NOT NULL DEFAULT 0'),
        ('promotional_wallet_payouts', 'BOOLEAN NOT NULL DEFAULT 0'),
        ('event_start_at', 'DATETIME'),
        ('event_check_in_at', 'DATETIME'),
        ('event_venue_name', 'VARCHAR(160)'),
        ('event_venue_address', 'VARCHAR(255)'),
        ('event_public_notes', 'TEXT'),
        ('event_prize_description', 'VARCHAR(160)'),
        ('cup_creation_mode', 'VARCHAR(30)'),
        ('cup_qualifier_seats', 'INTEGER'),
        ('cup_admin_invite_seats', 'INTEGER'),
        ('cup_sponsor_seats', 'INTEGER'),
        ('cup_testing_seats', 'INTEGER'),
    ]
    with db.session.begin():
        for column_name, column_definition in columns:
            if not _table_has_column('tournaments', column_name):
                db.session.execute(text(
                    'ALTER TABLE tournaments ADD COLUMN {0} {1}'.format(
                        column_name, column_definition
                    )
                ))


def init_db(app):
    """Initialize database with Flask app"""
    environment_database_uri = os.environ.get('DEALUXE_DATABASE_URI')
    if _is_test_environment(app):
        environment_database_uri = (
            os.environ.get('DEALUXE_TEST_DATABASE_URI')
            or environment_database_uri
        )
    app.config['SQLALCHEMY_DATABASE_URI'] = (
        app.config.get('SQLALCHEMY_DATABASE_URI')
        or environment_database_uri
        or 'sqlite:///dealuxe_game.db'
    )
    if (
        app.config.get('REAL_MONEY_ENABLED')
        and make_url(app.config['SQLALCHEMY_DATABASE_URI']).get_backend_name() != 'mysql'
    ):
        raise RuntimeError('Real-money wallet controls require MySQL row locks')
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SQLALCHEMY_ECHO'] = False  # Set to True for SQL debugging

    _validate_test_database_target(app)
    
    db.init_app(app)
    
    with app.app_context():
        backend = db.engine.url.get_backend_name()
        schema_mode = str(os.environ.get(
            'DATABASE_SCHEMA_MODE', 'auto'
        )).strip().lower()
        if schema_mode not in {'auto', 'create', 'verify'}:
            raise RuntimeError(
                'DATABASE_SCHEMA_MODE must be auto, create or verify'
            )

        should_create = schema_mode == 'create' or (
            schema_mode == 'auto' and backend == 'sqlite'
        )
        if should_create:
            if backend != 'sqlite':
                raise RuntimeError(
                    'Application-start schema creation is disabled for MySQL. '
                    'Run the reviewed Alembic/bootstrap migration first.'
                )
            db.create_all()
            ensure_tournament_schema()
            ensure_user_account_schema()
            ensure_payment_schema()
            ensure_cup_qualification_schema()
            ensure_hybrid_shadow_audit_schema()
            ensure_hybrid_game_preferences_schema()
            ensure_cup_event_details_schema()
        else:
            database_inspector = inspect(db.engine)
            existing_tables = set(database_inspector.get_table_names())
            model_tables = set(db.metadata.tables)
            if not app.config.get('TREASURY_ENABLED'):
                model_tables -= {'platform_treasury', 'treasury_orders', 'treasury_movements'}
            missing_tables = sorted(model_tables - existing_tables)
            stale_columns = []
            for table_name in sorted(model_tables & existing_tables):
                existing_columns = {
                    column['name']
                    for column in database_inspector.get_columns(table_name)
                }
                missing_columns = sorted(
                    set(db.metadata.tables[table_name].columns.keys())
                    - existing_columns
                )
                if missing_columns:
                    stale_columns.append(
                        '{0}({1})'.format(table_name, ','.join(missing_columns))
                    )
            if missing_tables or stale_columns:
                details = []
                if missing_tables:
                    details.append('missing tables: ' + ', '.join(missing_tables))
                if stale_columns:
                    details.append('missing columns: ' + '; '.join(stale_columns))
                raise RuntimeError(
                    'Database schema is not ready; run the reviewed migration. '
                    + ' | '.join(details)
                )
        print("[DATABASE] Database initialized successfully")


# ========================================
# USER MODEL
# ========================================

class MatchChatPushSubscription(db.Model):
    __tablename__ = 'match_chat_push_subscriptions'

    browser_id = db.Column(db.String(32), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    endpoint_hash = db.Column(db.String(64), nullable=False, unique=True)
    subscription = db.Column(db.JSON, nullable=False)


class User(db.Model):
    """User authentication and profile"""
    __tablename__ = 'users'
    
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    # External-platform accounts may not expose email or password. Website
    # registration still requires both through its forms and controllers.
    email = db.Column(db.String(120), unique=True, nullable=True, index=True)
    phone = db.Column(db.String(20), unique=True, nullable=True)
    mobile_money_number = db.Column(db.String(20), nullable=True)
    match_chat_enabled = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    roll_notice_acknowledged_at = db.Column(PRECISE_DATETIME, nullable=True)
    password_hash = db.Column(db.String(255), nullable=True)
    
    # Profile
    full_name = db.Column(db.String(100))
    country = db.Column(db.String(50))
    address = db.Column(db.String(200))
    date_of_birth = db.Column(db.Date)
    id_number = db.Column(db.String(50))

    # KYC / identity verification
    kyc_document_path = db.Column(db.String(255))       # proof of address / KYC doc
    id_photo_path = db.Column(db.String(255))           # ID / passport photo (front)
    id_photo_back_path = db.Column(db.String(255))      # ID / passport photo (back)
    # Dedicated public-facing avatar. Never substitute private KYC/ID images.
    profile_image_path = db.Column(db.String(255))
    kyc_status = db.Column(db.String(20), default='not_submitted')  # not_submitted/pending_review/verified/rejected
    kyc_submitted_at = db.Column(PRECISE_DATETIME)
    is_active = db.Column(db.Boolean, default=True)
    is_admin = db.Column(db.Boolean, default=False)
    is_super_admin = db.Column(db.Boolean, default=False)  # CLI-bootstrap-only role (promotes/demotes admins)
    # Denormalized count of rewarded referrals for roster/admin reporting.
    verified_referral_count = db.Column(db.Integer, nullable=False, default=0)
    
    # Timestamps
    created_at = db.Column(PRECISE_DATETIME, default=datetime.now)
    last_login = db.Column(PRECISE_DATETIME)
    
    # Relationships
    player = db.relationship('Player', backref='user', uselist=False, cascade='all, delete-orphan')
    
    def set_password(self, password):
        """Hash and set password"""
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        """Verify password"""
        return bool(self.password_hash and check_password_hash(self.password_hash, password))
    
    def update_last_login(self):
        """Update last login timestamp"""
        self.last_login = datetime.now()
        db.session.commit()
    
    def __repr__(self):
        return f'<User {self.username}>'


class ExternalIdentity(db.Model):
    """A privacy-minimised identity link to an external gaming platform."""
    __tablename__ = 'external_identities'
    __table_args__ = (
        db.UniqueConstraint(
            'provider', 'provider_app_id', 'provider_player_id_hash',
            name='uq_external_identity_provider_player',
        ),
        db.Index('idx_external_identities_user_id', 'user_id'),
        db.Index('idx_external_identities_provider_status', 'provider', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    provider = db.Column(db.String(40), nullable=False)
    provider_app_id = db.Column(db.String(80), nullable=False)
    # Provider player IDs are HMAC-hashed before storage; the raw ID is never
    # required by the central game engine.
    provider_player_id_hash = db.Column(db.String(64), nullable=False)
    identity_hash_version = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    status = db.Column(db.String(24), nullable=False, default='linked')
    consent_version = db.Column(db.String(40), nullable=True)
    consented_at = db.Column(PRECISE_DATETIME, nullable=True)
    linked_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    last_authenticated_at = db.Column(PRECISE_DATETIME, nullable=True)
    revoked_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    user = db.relationship('User', backref='external_identities')


class ExternalPlatformSession(db.Model):
    """Revocable, short-lived bearer session for an external game client."""
    __tablename__ = 'external_platform_sessions'
    __table_args__ = (
        db.Index('idx_external_platform_sessions_user', 'user_id'),
        db.Index('idx_external_platform_sessions_expiry', 'provider', 'expires_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    external_identity_id = db.Column(
        db.Integer, db.ForeignKey('external_identities.id'), nullable=False,
    )
    provider = db.Column(db.String(40), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    scope = db.Column(db.String(120), nullable=False, default='free_play')
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    last_seen_at = db.Column(PRECISE_DATETIME, nullable=True)
    expires_at = db.Column(PRECISE_DATETIME, nullable=False)
    revoked_at = db.Column(PRECISE_DATETIME, nullable=True)


class ExternalAuthChallenge(db.Model):
    """One-time server record preventing external authentication replay."""
    __tablename__ = 'external_auth_challenges'

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(40), nullable=False, index=True)
    nonce_hash = db.Column(db.String(64), nullable=False, unique=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    expires_at = db.Column(PRECISE_DATETIME, nullable=False, index=True)
    used_at = db.Column(PRECISE_DATETIME, nullable=True)


class RegistrationVerification(db.Model):
    """Short-lived registration challenge; designed for additional purposes later."""
    __tablename__ = 'registration_verifications'

    id = db.Column(db.Integer, primary_key=True)
    challenge_token_hash = db.Column(db.String(64), nullable=False, unique=True)
    purpose = db.Column(db.String(30), nullable=False, default='registration')
    channel = db.Column(db.String(10), nullable=False)
    recipient = db.Column(db.String(160), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    pending_data = db.Column(db.Text, nullable=False)
    expires_at = db.Column(PRECISE_DATETIME, nullable=False)
    resend_after = db.Column(PRECISE_DATETIME, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    resends = db.Column(db.Integer, nullable=False, default=0)
    consumed_at = db.Column(PRECISE_DATETIME)
    created_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.now)


# ========================================
# PLAYER MODEL (Wallet & Stats)
# ========================================

class Player(db.Model):
    """Player wallet and game statistics"""
    __tablename__ = 'players'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True)
    
    # Wallet balances. Version 3 reuses the existing fake-wallet columns for
    # non-withdrawable promotional credits. The physical column names remain
    # unchanged during the compatibility period so existing databases migrate
    # without a destructive rename.
    real_balance = db.Column(db.Float, default=0.0)
    promotional_credit_balance = db.Column('fake_balance', db.Float, default=0.0)
    promotional_credit_expires_at = db.Column('fake_balance_expires_at', PRECISE_DATETIME)
    promotional_credit_target = db.Column('fake_cash_target', db.Float, default=0.0)

    # Backward-compatible Python/API aliases. New Version 3 code must use the
    # promotional-credit names; remove these only after all clients migrate.
    fake_balance = synonym('promotional_credit_balance')
    fake_balance_expires_at = synonym('promotional_credit_expires_at')
    fake_cash_target = synonym('promotional_credit_target')
    
    # Statistics
    total_games = db.Column(db.Integer, default=0)
    wins = db.Column(db.Integer, default=0)
    losses = db.Column(db.Integer, default=0)
    total_wagered = db.Column(db.Float, default=0.0)
    total_winnings = db.Column(db.Float, default=0.0)

    # Daily spending limit (E50 / 24h) — regulatory requirement
    daily_spending_limit = db.Column(db.Float, default=50.0)
    daily_spending_amount = db.Column(db.Float, default=0.0)
    last_spending_reset = db.Column(PRECISE_DATETIME, nullable=True)

    # Timestamps
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    updated_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships - specify foreign_keys to avoid ambiguity
    bet_sessions = db.relationship('BetSession', 
                                   foreign_keys='BetSession.player_id',
                                   backref='player',
                                   lazy='dynamic')
    
    # Multiplayer rooms as player 1
    rooms_as_player1 = db.relationship('GameRoom',
                                       primaryjoin='Player.user_id==GameRoom.player1_id',
                                       foreign_keys='GameRoom.player1_id',
                                       backref='player1_user',
                                       lazy='dynamic')
    
# Multiplayer rooms as player 2
    rooms_as_player2 = db.relationship('GameRoom',
                                       primaryjoin='Player.user_id==GameRoom.player2_id',
                                       foreign_keys='GameRoom.player2_id',
                                       backref='player2_user',
                                       lazy='dynamic')
    
    def has_sufficient_balance(self, amount, bet_type):
        """Check if player has enough balance for a bet"""
        from config import GameConfig
        if bet_type == GameConfig.BET_TYPE_REAL:
            return self.real_balance >= amount
        elif bet_type == GameConfig.BET_TYPE_FAKE:
            if not self.has_active_promotional_credits():
                return False
            return self.promotional_credit_balance >= amount
        return False

    def has_active_promotional_credits(self):
        """Return whether the registered user's promotional credits are active."""
        if self.promotional_credit_expires_at is None:
            return False
        return datetime.utcnow() < self.promotional_credit_expires_at

    def is_fake_cash_valid(self):
        """Deprecated compatibility alias for legacy game clients."""
        return self.has_active_promotional_credits()

    def grant_promotional_credits(self, amount, *, replace=False, commit=True):
        """Grant non-transferable, nonwithdrawable credits for 30 days."""
        from config import GameConfig

        amount = round(float(amount), 2)
        if amount <= 0:
            raise ValueError('Promotional credit amount must be positive')

        now = datetime.utcnow()
        current = float(self.promotional_credit_balance or 0.0)
        if self.promotional_credit_expires_at is None or self.promotional_credit_expires_at <= now:
            current = 0.0

        self.promotional_credit_balance = amount if replace else round(current + amount, 2)
        self.promotional_credit_expires_at = now + GameConfig.get_promotional_credit_expiry()
        self.promotional_credit_target = 0.0
        if commit:
            db.session.commit()
        return self.promotional_credit_balance

    def grant_registration_promotional_credits(self, *, commit=True):
        """Apply the one-time registration promotional-credit grant."""
        from config import GameConfig
        return self.grant_promotional_credits(
            GameConfig.get_registration_promotional_credit(),
            replace=True,
            commit=commit,
        )

    def award_free_cash(self):
        """Deprecated registered-wallet alias; grants promotional credits."""
        return self.grant_registration_promotional_credits()

    def _rollover_daily_spending(self):
        """Reset the daily spending accumulator if the 24-hour window has elapsed."""
        if self.last_spending_reset:
            time_since_reset = datetime.utcnow() - self.last_spending_reset
            if time_since_reset.total_seconds() > 86400:  # 24 hours
                self.daily_spending_amount = 0.0
                self.last_spending_reset = datetime.utcnow()

    def can_spend(self, amount):
        """Check whether the player may spend `amount` within the E50/24h daily limit."""
        self._rollover_daily_spending()
        return (self.daily_spending_amount + amount) <= self.daily_spending_limit

    def deduct_spending(self, amount):
        """Record spending against the daily limit (call after the charge succeeds)."""
        self._rollover_daily_spending()
        self.daily_spending_amount += amount
        self.last_spending_reset = self.last_spending_reset or datetime.utcnow()

    def deduct_bet(self, amount, bet_type):
        """Deduct bet amount from appropriate balance"""
        from config import GameConfig
        if not self.has_sufficient_balance(amount, bet_type):
            return False
        
        if bet_type == GameConfig.BET_TYPE_REAL:
            self.real_balance -= amount
        elif bet_type == GameConfig.BET_TYPE_FAKE:
            self.promotional_credit_balance -= amount
        
        self.total_wagered += amount
        db.session.commit()
        return True
    
    def award_winnings(self, amount, bet_type):
        """Award winnings to player's balance"""
        from config import GameConfig
        if bet_type == GameConfig.BET_TYPE_REAL:
            self.real_balance += amount
        elif bet_type == GameConfig.BET_TYPE_FAKE:
            self.promotional_credit_balance += amount
        
        self.total_winnings += amount
        db.session.commit()
    
    def record_game_result(self, won):
        """Update player statistics after a game"""
        self.total_games += 1
        if won:
            self.wins += 1
        else:
            self.losses += 1
        db.session.commit()
    
    def get_win_rate(self):
        """Calculate player's win rate percentage"""
        if self.total_games == 0:
            return 0.0
        return (self.wins / self.total_games) * 100
    
    def to_dict(self):
        """Convert to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'user_id': self.user_id,
            'username': self.user.username if self.user else None,
            'real_balance': self.real_balance,
            'promotional_credit_balance': self.promotional_credit_balance,
            'promotional_credit_expires_at': self.promotional_credit_expires_at.isoformat() if self.promotional_credit_expires_at else None,
            'has_active_promotional_credits': self.has_active_promotional_credits(),
            # Legacy response aliases for existing game clients.
            'fake_balance': self.promotional_credit_balance,
            'fake_balance_expires_at': self.promotional_credit_expires_at.isoformat() if self.promotional_credit_expires_at else None,
            'fake_cash_target': self.promotional_credit_target,
            'is_fake_cash_valid': self.has_active_promotional_credits(),
            'total_games': self.total_games,
            'wins': self.wins,
            'losses': self.losses,
            'win_rate': self.get_win_rate(),
            'total_wagered': self.total_wagered,
            'total_winnings': self.total_winnings
        }
    
    def __repr__(self):
        return f'<Player {self.id} - User: {self.user_id}>'
    
    def username(self):
        return self.user.username if self.user else None


# ========================================
# BET SESSION MODEL
# ========================================

class BetSession(db.Model):
    """Tracks betting context for each game session"""
    __tablename__ = 'bet_sessions'
    
    id = db.Column(db.Integer, primary_key=True)
    game_id = db.Column(db.String(50), nullable=False, index=True)
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    opponent_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=True)
    
    # Game settings
    opponent_type = db.Column(db.String(20), nullable=False)  # 'ai' or 'human'
    bet_type = db.Column(db.String(20), nullable=False)  # 'real' or 'fake'
    bet_amount = db.Column(db.Float, nullable=False)
    prize_pool = db.Column(db.Float, nullable=False)
    card_count = db.Column(db.Integer, default=6)
    
    # Session outcome
    winner_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=True)
    win_type = db.Column(db.String(50))  # 'dealuxe', 'escape', 'crazy', 'trail'
    status = db.Column(db.String(20), default='active')  # 'active', 'completed', 'cancelled'

    # Tournament linkage
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    
    # Timestamps
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    completed_at = db.Column(PRECISE_DATETIME)
    
    def complete_session(self, winner_id, win_type=None):
        """Mark session as completed with winner"""
        self.winner_id = winner_id
        self.win_type = win_type
        self.status = 'completed'
        self.completed_at = datetime.utcnow()
        db.session.commit()
    
    def cancel_session(self):
        """Mark session as cancelled"""
        self.status = 'cancelled'
        self.completed_at = datetime.utcnow()
        db.session.commit()
    
    def is_active(self):
        """Check if session is still active"""
        return self.status == 'active'
    
    def get_duration_seconds(self):
        """Get session duration in seconds"""
        if self.completed_at is None:
            return None
        duration = self.completed_at - self.created_at
        return duration.total_seconds()
    
    def to_dict(self):
        """Convert to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'game_id': self.game_id,
            'player_id': self.player_id,
            'opponent_id': self.opponent_id,
            'opponent_type': self.opponent_type,
            'bet_type': self.bet_type,
            'bet_amount': self.bet_amount,
            'prize_pool': self.prize_pool,
            'card_count': self.card_count,
            'winner_id': self.winner_id,
            'win_type': self.win_type,
            'status': self.status,
            'tournament_id': self.tournament_id,
            'created_at': self.created_at.isoformat(),
            'completed_at': self.completed_at.isoformat() if self.completed_at else None,
            'duration_seconds': self.get_duration_seconds(),
            'created_by_username': self.player.user.username if self.player and self.player.user else None
        }
    
    def __repr__(self):
        return f'<BetSession {self.id} - Game: {self.game_id}>'


# ========================================
# GAME HISTORY MODEL
# ========================================

class GameHistory(db.Model):
    """Detailed game history for analytics and replay"""
    __tablename__ = 'game_history'
    
    id = db.Column(db.Integer, primary_key=True)
    game_id = db.Column(db.String(50), nullable=False, index=True)
    session_id = db.Column(db.Integer, db.ForeignKey('bet_sessions.id'), nullable=True)
    
    # Game details
    player1_id = db.Column(db.Integer, db.ForeignKey('players.id'))
    player2_id = db.Column(db.Integer, db.ForeignKey('players.id'))
    mode = db.Column(db.String(50))  # 'human_vs_ai', 'human_vs_human'
    
    # Game state snapshot (JSON)
    initial_state = db.Column(db.Text)  # JSON of starting hands
    final_state = db.Column(db.Text)    # JSON of ending state
    move_history = db.Column(db.Text)   # JSON array of all moves
    
    # Outcome
    winner_id = db.Column(db.Integer, db.ForeignKey('players.id'))
    win_condition = db.Column(db.String(50))
    total_turns = db.Column(db.Integer, default=0)
    
    # Timestamps
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    completed_at = db.Column(PRECISE_DATETIME)
    
    def __repr__(self):
        return f'<GameHistory {self.game_id}>'


# ========================================
# LEADERBOARD VIEW (for queries)
# ========================================

class Leaderboard(db.Model):
    """Virtual table/view for leaderboard queries"""
    __tablename__ = 'leaderboard'
    __table_args__ = {'info': {'is_view': True}}
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'))
    username = db.Column(db.String(80))
    total_games = db.Column(db.Integer)
    wins = db.Column(db.Integer)
    win_rate = db.Column(db.Float)
    total_winnings = db.Column(db.Float)
    
    @staticmethod
    def get_top_players(limit=10):
        """Get top players by win rate"""
        return db.session.query(
            Player.id,
            User.username,
            Player.total_games,
            Player.wins,
            Player.total_winnings,
            (Player.wins * 100.0 / db.func.nullif(Player.total_games, 0)).label('win_rate')
        ).join(User).filter(
            Player.total_games >= 5  # Minimum games to qualify
        ).order_by(
            db.desc('win_rate')
        ).limit(limit).all()


# ========================================
# TRANSACTION TYPE CONSTANTS
# Aligned with TOURNAMENT_DATABASE_SCHEMA.md `transaction_log.transaction_type` enum.
# ========================================
TX_ENTRY_FEE = 'entry_fee'        # Player paid to join a tournament (debit)
TX_PRIZE_AWARD = 'prize_award'    # Tournament prize credited to the wallet
TX_REFUND = 'refund'              # Tournament entry refunded
TX_WITHDRAWAL = 'withdrawal'      # Wallet withdrawal / payout
TX_WITHDRAWAL_RELEASE = 'withdrawal_release'
TX_WALLET_TOPUP = 'wallet_topup'  # Player loaded funds into the wallet
TX_BET = 'bet'                    # Versus stake (v1 practice)
TX_WIN = 'win'                    # Versus winnings (v1 practice)
TX_PROMOTIONAL_CREDIT = 'promotional_credit'
TX_PROMOTIONAL_ENTRY = 'promotional_entry'
TX_PROMOTIONAL_ENTRY_REVERSAL = 'promotional_entry_reversal'
TX_REFERRAL_REWARD = 'referral_reward'
TX_PLAN_PURCHASE = 'plan_purchase'
TX_SPONSORED_ENTRY = 'sponsored_entry'
TX_SPONSORED_ENTRY_REFUND = 'sponsored_entry_refund'
TX_FREE_CASH = TX_PROMOTIONAL_CREDIT  # Deprecated compatibility name


# ========================================
# TRANSACTION LOG (for audit trail)
# ========================================

class Transaction(db.Model):
    """Log all wallet transactions for audit"""
    __tablename__ = 'transactions'
    
    id = db.Column(db.Integer, primary_key=True)
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    external_ref_id = db.Column(
        db.String(64), nullable=True, unique=True, index=True
    )  # strong UUID ref sent to the gateway
    gateway_transaction_id = db.Column(
        db.String(255), nullable=True, unique=True, index=True
    )
    status = db.Column(db.String(20), default='initiated')  # pending/completed/failed
    currency = db.Column(db.String(3), nullable=True, default='SZL')
    payment_environment = db.Column(db.String(20), nullable=True)
    reconciled_at = db.Column(PRECISE_DATETIME, nullable=True)
    reconciliation_code = db.Column(db.String(40), nullable=True)
    
    transaction_type = db.Column(db.String(50), nullable=False)  # see TX_* constants above
    amount = db.Column(db.Float, nullable=False)
    balance_type = db.Column(db.String(20), nullable=False)  # 'real' or 'fake'
    
    # Balance before and after
    balance_before = db.Column(db.Float)
    balance_after = db.Column(db.Float)
    
    # Related game/session
    session_id = db.Column(db.Integer, db.ForeignKey('bet_sessions.id'))
    game_id = db.Column(db.String(50))
    
    description = db.Column(db.String(255))
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    
    def __repr__(self):
        return f'<Transaction {self.id} - {self.transaction_type}: {self.amount}>'


class ReferralCode(db.Model):
    """One reusable referral code available to every active user."""
    __tablename__ = 'referral_codes'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True)
    code = db.Column(db.String(20), nullable=False, unique=True, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)

    user = db.relationship('User', foreign_keys=[user_id])


class FestiveEntryPass(db.Model):
    """One root-funded E2 tournament seat issued after verified signup."""
    __tablename__ = 'festive_entry_passes'
    __table_args__ = (
        db.UniqueConstraint('user_id', name='uq_festive_entry_pass_user'),
        db.Index('idx_festive_entry_pass_status_expiry', 'status', 'expires_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    sponsor_player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=True)
    amount = db.Column(db.Float, nullable=False, default=2.0)
    status = db.Column(db.String(20), nullable=False, default='available')
    issued_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(PRECISE_DATETIME, nullable=False)
    redeemed_at = db.Column(PRECISE_DATETIME, nullable=True)
    redeemed_tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])
    sponsor_player = db.relationship('Player', foreign_keys=[sponsor_player_id])


class Referral(db.Model):
    """Immutable attribution plus idempotent qualification/reward state."""
    __tablename__ = 'referrals'
    __table_args__ = (
        db.CheckConstraint('referrer_id != referred_user_id', name='ck_referrals_not_self'),
        db.Index('idx_referrals_referrer', 'referrer_id'),
        db.Index('idx_referrals_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    referral_code_id = db.Column(
        db.Integer, db.ForeignKey('referral_codes.id'), nullable=False
    )
    referrer_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    referred_user_id = db.Column(
        db.Integer, db.ForeignKey('users.id'), nullable=False, unique=True
    )
    status = db.Column(db.String(20), nullable=False, default='pending')
    reward_amount = db.Column(db.Float, nullable=False, default=10.0)
    first_valid_tournament_id = db.Column(
        db.Integer, db.ForeignKey('tournaments.id'), nullable=True
    )
    reward_transaction_id = db.Column(
        db.Integer, db.ForeignKey('transactions.id'), nullable=True, unique=True
    )
    qualified_at = db.Column(PRECISE_DATETIME, nullable=True)
    rewarded_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)

    referral_code = db.relationship('ReferralCode')
    referrer = db.relationship('User', foreign_keys=[referrer_id])
    referred_user = db.relationship('User', foreign_keys=[referred_user_id])
    first_valid_tournament = db.relationship('Tournament')
    reward_transaction = db.relationship('Transaction')


class PricingFeatureSetting(db.Model):
    """Persistent administrator override for paid-plan availability."""
    __tablename__ = 'pricing_feature_settings'

    id = db.Column(db.Integer, primary_key=True)
    setting_key = db.Column(db.String(80), unique=True, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )


class PlanPurchase(db.Model):
    """One idempotent request to purchase a non-renewing plan pass."""
    __tablename__ = 'plan_purchases'
    __table_args__ = (
        db.Index('idx_plan_purchases_user', 'user_id'),
        db.Index('idx_plan_purchases_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    plan_code = db.Column(db.String(30), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    duration_days = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='initiated')
    external_ref_id = db.Column(db.String(64), nullable=False, unique=True)
    gateway_transaction_id = db.Column(db.String(255), nullable=True, unique=True)
    transaction_id = db.Column(
        db.Integer, db.ForeignKey('transactions.id'), nullable=True, unique=True
    )
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)

    user = db.relationship('User', foreign_keys=[user_id])
    transaction = db.relationship('Transaction')


class PlanEntitlement(db.Model):
    """Historical and current access granted by a completed plan purchase."""
    __tablename__ = 'plan_entitlements'
    __table_args__ = (
        db.Index('idx_plan_entitlements_user_status', 'user_id', 'status'),
        db.Index('idx_plan_entitlements_expiry', 'expires_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    plan_code = db.Column(db.String(30), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='active')
    purchase_id = db.Column(
        db.Integer, db.ForeignKey('plan_purchases.id'), nullable=False, unique=True
    )
    starts_at = db.Column(PRECISE_DATETIME, nullable=False)
    expires_at = db.Column(PRECISE_DATETIME, nullable=False)
    revoked_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)

    user = db.relationship('User', foreign_keys=[user_id])
    purchase = db.relationship('PlanPurchase')


class Tournament(db.Model):
    """Represents a tournament instance for the upgraded platform."""
    __tablename__ = 'tournaments'
    __table_args__ = (
        db.CheckConstraint('entry_fee >= 0', name='ck_tournaments_entry_fee_nonnegative'),
        db.CheckConstraint(
            "(tournament_type = 'cup' AND max_players IN (16, 32, 64)) OR "
            "(tournament_type = 'duel' AND max_players = 2) OR "
            "(tournament_type NOT IN ('cup', 'duel') AND max_players IN (4, 8, 16))",
            name='ck_tournaments_max_players_allowed',
        ),
        db.Index('idx_tournaments_status', 'status'),
        db.Index('idx_tournaments_tournament_type', 'tournament_type'),
        db.Index('idx_tournaments_creator_id', 'creator_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    # Historical timestamp-based codes are 22 characters long. Keep room for
    # both those values and the current 20-character UUID-based format.
    tournament_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    tournament_name = db.Column(db.String(255), nullable=False)
    tournament_type = db.Column(db.String(20), nullable=False)  # duel, standard, premium, deluxe, cup
    creator_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    is_promotional = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    promotional_wallet_payouts = db.Column(db.Boolean, nullable=False, default=False, server_default='0')
    card_count = db.Column(db.Integer, nullable=False, default=8, server_default='8')
    game_level = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    turn_duration_seconds = db.Column(db.Integer, nullable=False, default=300, server_default='300')
    entry_fee = db.Column(db.Float, nullable=False, default=10.0)
    entry_balance_type = db.Column(db.String(20), nullable=True)
    prize_pool_amount = db.Column(db.Float, nullable=False, default=0.0)
    prize_schedule = db.Column(db.JSON(none_as_null=True), nullable=True)
    prize_platform_amount = db.Column(db.Numeric(12, 2), nullable=True)
    max_players = db.Column(db.Integer, nullable=False)
    current_player_count = db.Column(db.Integer, nullable=False, default=1)
    status = db.Column(db.String(20), nullable=False, default='open')
    is_auto_lock = db.Column(db.Boolean, default=False)
    locked_player_count = db.Column(db.Integer, nullable=True)
    locked_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    started_at = db.Column(PRECISE_DATETIME, nullable=True)
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    finals_match_id = db.Column(db.Integer, nullable=True)
    third_place_match_id = db.Column(db.Integer, nullable=True)
    winner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    runner_up_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    third_place_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    # Public event information is used primarily by Cup tournaments. Keeping it
    # on the tournament preserves the current MVP while a fuller Cup Event
    # lifecycle remains a later Version 3.1 increment.
    event_start_at = db.Column(PRECISE_DATETIME, nullable=True)
    event_check_in_at = db.Column(PRECISE_DATETIME, nullable=True)
    event_venue_name = db.Column(db.String(160), nullable=True)
    event_venue_address = db.Column(db.String(255), nullable=True)
    event_public_notes = db.Column(db.Text, nullable=True)
    # A public, display-only description of the Cup prize. It deliberately
    # does not drive the payout ledger or pilot-credit calculations.
    event_prize_description = db.Column(db.String(160), nullable=True)
    cup_creation_mode = db.Column(db.String(30), nullable=True)
    cup_qualifier_seats = db.Column(db.Integer, nullable=True)
    cup_admin_invite_seats = db.Column(db.Integer, nullable=True)
    cup_sponsor_seats = db.Column(db.Integer, nullable=True)
    cup_testing_seats = db.Column(db.Integer, nullable=True)

    creator = db.relationship('User', foreign_keys='Tournament.creator_id', backref='created_tournaments')
    bet_sessions = db.relationship('BetSession', foreign_keys='BetSession.tournament_id', backref='tournament', lazy='dynamic')
    game_rooms = db.relationship('GameRoom', foreign_keys='GameRoom.tournament_id', backref='tournament', lazy='dynamic')
    transactions = db.relationship('Transaction', foreign_keys='Transaction.tournament_id', backref='tournament', lazy='dynamic')
    schedule = db.relationship('TournamentSchedule', backref='tournament', uselist=False, cascade='all, delete-orphan')

    def to_dict(self):
        return {
            'id': self.id,
            'is_promotional': bool(self.is_promotional),
            'wallet_payouts_enabled': not self.is_promotional or bool(self.promotional_wallet_payouts),
            'tournament_code': self.tournament_code,
            'tournament_name': self.tournament_name,
            'tournament_type': self.tournament_type,
            'game_level': self.game_level,
            'creator_id': self.creator_id,
            'entry_fee': self.entry_fee,
            'prize_pool_amount': self.prize_pool_amount,
            'max_players': self.max_players,
            'current_player_count': self.current_player_count,
            'status': self.status,
            'is_auto_lock': self.is_auto_lock,
            'locked_player_count': self.locked_player_count,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'started_at': self.started_at.isoformat() if self.started_at else None,
            'completed_at': self.completed_at.isoformat() if self.completed_at else None,
            'event_start_at': self.event_start_at.isoformat() if self.event_start_at else None,
            'event_check_in_at': self.event_check_in_at.isoformat() if self.event_check_in_at else None,
            'event_venue_name': self.event_venue_name,
            'event_venue_address': self.event_venue_address,
            'event_public_notes': self.event_public_notes,
            'event_prize_description': self.event_prize_description,
            'cup_creation_mode': self.cup_creation_mode,
            'cup_qualifier_seats': self.cup_qualifier_seats,
            'cup_admin_invite_seats': self.cup_admin_invite_seats,
            'cup_sponsor_seats': self.cup_sponsor_seats,
            'cup_testing_seats': self.cup_testing_seats,
        }


class TournamentParticipant(db.Model):
    """Tracks a user's participation in a tournament."""
    __tablename__ = 'tournament_participants'
    __table_args__ = (
        db.UniqueConstraint('tournament_id', 'user_id', name='uq_tournament_participant_tournament_user'),
        db.Index('idx_tournament_participants_tournament_id', 'tournament_id'),
        db.Index('idx_tournament_participants_user_id', 'user_id'),
        db.Index('idx_tournament_participants_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='registered')
    payment_status = db.Column(db.String(20), nullable=False, default='pending')
    transaction_id = db.Column(db.String(255), nullable=True)
    external_payment_id = db.Column(db.String(255), nullable=True)
    paid_amount = db.Column(db.Float, nullable=True)
    payment_method = db.Column(db.String(100), nullable=True)
    final_placement = db.Column(db.Integer, nullable=True)
    prize_awarded = db.Column(db.Float, nullable=False, default=0.0)
    registered_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    payment_completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    lock_voted = db.Column(db.Boolean, default=False)  # manual-lock consensus vote (D3)
    withdrew_at = db.Column(PRECISE_DATETIME, nullable=True)
    notes = db.Column(db.Text, nullable=True)

    tournament = db.relationship('Tournament', backref='participants')
    user = db.relationship('User', backref='tournament_participations')


class CupQualification(db.Model):
    """Records every qualifying win while allowing one active seat per event."""
    __tablename__ = 'cup_qualifications'
    __table_args__ = (
        db.UniqueConstraint('source_tournament_id', name='uq_cup_qualification_source'),
        db.Index('idx_cup_qualifications_user_event', 'user_id', 'event_key'),
        db.Index('idx_cup_qualifications_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    source_tournament_id = db.Column(
        db.Integer, db.ForeignKey('tournaments.id'), nullable=True
    )
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    season = db.Column(db.String(40), nullable=False)
    event_key = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(30), nullable=False, default='qualified')
    # Only an active qualification receives a seat key. Its unique constraint
    # prevents a user from holding two active seats in the same Cup event while
    # still allowing later wins to be recorded as duplicate_win rows.
    seat_key = db.Column(db.String(160), nullable=True, unique=True)
    qualified_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    checked_in_at = db.Column(PRECISE_DATETIME, nullable=True)
    status_updated_at = db.Column(PRECISE_DATETIME, nullable=True)
    status_updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    replacement_for_id = db.Column(
        db.Integer, db.ForeignKey('cup_qualifications.id'), nullable=True
    )
    original_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    replacement_source_type = db.Column(db.String(30), nullable=True)
    replacement_source_reference = db.Column(db.String(120), nullable=True)
    target_cup_tournament_id = db.Column(
        db.Integer, db.ForeignKey('tournaments.id'), nullable=True
    )
    seat_source = db.Column(
        db.String(30), nullable=False, default='bracket_winner'
    )
    seat_source_reference = db.Column(db.String(120), nullable=True)
    seat_assigned_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    notes = db.Column(db.Text, nullable=True)

    source_tournament = db.relationship(
        'Tournament', foreign_keys=[source_tournament_id],
        backref='cup_qualifications',
    )
    user = db.relationship(
        'User', foreign_keys=[user_id], backref='cup_qualifications'
    )
    status_admin = db.relationship('User', foreign_keys=[status_updated_by])
    original_user = db.relationship('User', foreign_keys=[original_user_id])
    target_cup = db.relationship(
        'Tournament', foreign_keys=[target_cup_tournament_id],
        backref='targeted_qualifications',
    )
    seat_assigner = db.relationship('User', foreign_keys=[seat_assigned_by])

    def to_dict(self):
        return {
            'id': self.id,
            'source_tournament_id': self.source_tournament_id,
            'user_id': self.user_id,
            'season': self.season,
            'event_key': self.event_key,
            'status': self.status,
            'has_active_seat': bool(self.seat_key),
            'qualified_at': self.qualified_at.isoformat() if self.qualified_at else None,
            'checked_in_at': self.checked_in_at.isoformat() if self.checked_in_at else None,
            'status_updated_at': self.status_updated_at.isoformat() if self.status_updated_at else None,
            'status_updated_by': self.status_updated_by,
            'replacement_for_id': self.replacement_for_id,
            'original_user_id': self.original_user_id,
            'replacement_source_type': self.replacement_source_type,
            'replacement_source_reference': self.replacement_source_reference,
            'target_cup_tournament_id': self.target_cup_tournament_id,
            'seat_source': self.seat_source,
            'seat_source_reference': self.seat_source_reference,
            'seat_assigned_by': self.seat_assigned_by,
        }


class DiscoveryProfile(db.Model):
    """Private, owner-controlled Hybrid discovery profile foundation."""
    __tablename__ = 'discovery_profiles'
    __table_args__ = (
        db.UniqueConstraint('user_id', name='uq_discovery_profiles_user_id'),
        db.Index('idx_discovery_profiles_visibility', 'is_visible'),
        db.Index('idx_discovery_profiles_moderation', 'moderation_status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    is_enabled = db.Column(db.Boolean, nullable=False, default=False)
    intent = db.Column(db.String(30), nullable=True)
    category = db.Column(db.String(50), nullable=True)
    subcategory = db.Column(db.String(80), nullable=True)
    location = db.Column(db.String(120), nullable=True)
    predefined_caption = db.Column(db.String(80), nullable=True)
    custom_caption = db.Column(db.String(280), nullable=True)
    moderation_status = db.Column(
        db.String(30), nullable=False, default='not_required'
    )
    moderation_note = db.Column(db.String(500), nullable=True)
    moderated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    moderated_at = db.Column(PRECISE_DATETIME, nullable=True)
    is_visible = db.Column(db.Boolean, nullable=False, default=True)
    chat_preference_enabled = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    user = db.relationship('User', backref=db.backref(
        'discovery_profile', uselist=False, cascade='all, delete-orphan'
    ), foreign_keys=[user_id])


class UserBlock(db.Model):
    """A persistent, mutual hard exclusion for future Hybrid features."""
    __tablename__ = 'user_blocks'
    __table_args__ = (
        db.UniqueConstraint('blocker_id', 'blocked_id', name='uq_user_blocks_pair'),
        db.Index('idx_user_blocks_blocker_active', 'blocker_id', 'is_active'),
        db.Index('idx_user_blocks_blocked_active', 'blocked_id', 'is_active'),
    )

    id = db.Column(db.Integer, primary_key=True)
    blocker_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    blocked_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    blocker = db.relationship('User', foreign_keys=[blocker_id])
    blocked = db.relationship('User', foreign_keys=[blocked_id])


class DiscoveryReport(db.Model):
    """Private safety report about another user's Hybrid profile or conduct."""
    __tablename__ = 'discovery_reports'
    __table_args__ = (
        db.Index('idx_discovery_reports_reporter', 'reporter_id'),
        db.Index('idx_discovery_reports_reported', 'reported_user_id'),
        db.Index('idx_discovery_reports_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    reported_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    profile_id = db.Column(
        db.Integer, db.ForeignKey('discovery_profiles.id'), nullable=True
    )
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    match_id = db.Column(db.Integer, nullable=True)
    reason_code = db.Column(db.String(40), nullable=False)
    details = db.Column(db.String(1000), nullable=True)
    status = db.Column(db.String(30), nullable=False, default='pending')
    resolution = db.Column(db.String(1000), nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    reporter = db.relationship('User', foreign_keys=[reporter_id])
    reported_user = db.relationship('User', foreign_keys=[reported_user_id])
    profile = db.relationship('DiscoveryProfile')


class DiscoveryMatchAudit(db.Model):
    """Privacy-safe record of a Hybrid matcher shadow-mode decision."""
    __tablename__ = 'discovery_match_audits'
    __table_args__ = (
        db.UniqueConstraint(
            'tournament_id', 'mode', 'algorithm_version',
            name='uq_discovery_match_audits_run',
        ),
        db.Index('idx_discovery_match_audits_tournament', 'tournament_id'),
        db.Index('idx_discovery_match_audits_created', 'created_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(
        db.Integer, db.ForeignKey('tournaments.id'), nullable=False
    )
    mode = db.Column(db.String(20), nullable=False, default='shadow')
    algorithm_version = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(40), nullable=False)
    participant_count = db.Column(db.Integer, nullable=False)
    total_score = db.Column(db.Integer, nullable=False, default=0)
    hybrid_pair_count = db.Column(db.Integer, nullable=False, default=0)
    matching_duration_ms = db.Column(db.Float, nullable=True)
    legacy_fallback_recommended = db.Column(db.Boolean, nullable=False, default=False)
    proposed_seed_order_json = db.Column(db.Text, nullable=False, default='[]')
    legacy_seed_order_json = db.Column(db.Text, nullable=False, default='[]')
    pairs_json = db.Column(db.Text, nullable=False, default='[]')
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    tournament = db.relationship('Tournament')


class HybridFeatureSetting(db.Model):
    """Persistent administrator override for an approved Hybrid MVP flag."""
    __tablename__ = 'hybrid_feature_settings'
    __table_args__ = (
        db.Index('idx_hybrid_feature_settings_updated', 'updated_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    setting_key = db.Column(db.String(80), unique=True, nullable=False)
    enabled = db.Column(db.Boolean, nullable=False, default=False)
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    administrator = db.relationship('User', foreign_keys=[updated_by])


class HybridPilotMetric(db.Model):
    """Aggregate pilot counters only; never stores captions or message bodies."""
    __tablename__ = 'hybrid_pilot_metrics'

    id = db.Column(db.Integer, primary_key=True)
    metric_key = db.Column(db.String(80), unique=True, nullable=False)
    total_count = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )


class DiscoveryCaptionTemplate(db.Model):
    """Administrator-managed structured caption offered to discovery profiles."""
    __tablename__ = 'discovery_caption_templates'
    __table_args__ = (
        db.Index('idx_discovery_caption_templates_active', 'is_active'),
        db.Index('idx_discovery_caption_templates_intent_category', 'intent', 'category'),
    )

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(80), unique=True, nullable=False)
    display_name = db.Column(db.String(120), nullable=False)
    intent = db.Column(db.String(30), nullable=False)
    category = db.Column(db.String(50), nullable=True)
    template_text = db.Column(db.String(280), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=100)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    creator = db.relationship('User', foreign_keys=[created_by])
    administrator = db.relationship('User', foreign_keys=[updated_by])


class TournamentBracket(db.Model):
    """Represents a bracket slot in a tournament."""
    __tablename__ = 'tournament_brackets'
    __table_args__ = (
        db.UniqueConstraint('tournament_id', 'round_number', 'match_number', name='uq_tournament_bracket_position'),
        db.Index('idx_tournament_brackets_tournament_id', 'tournament_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    round_number = db.Column(db.Integer, nullable=False)
    round_name = db.Column(db.String(50), nullable=False)
    match_number = db.Column(db.Integer, nullable=False)
    player1_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    player2_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    match_id = db.Column(db.Integer, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='pending')
    winner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    started_at = db.Column(PRECISE_DATETIME, nullable=True)
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)


class TournamentMatch(db.Model):
    """Represents an individual tournament match bound to a real game room."""
    __tablename__ = 'tournament_matches'
    __table_args__ = (
        db.CheckConstraint('card_count > 0', name='ck_tournament_matches_card_count_positive'),
        db.Index('idx_tournament_matches_tournament_id', 'tournament_id'),
        db.Index('idx_tournament_matches_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    bracket_id = db.Column(db.Integer, nullable=False)
    game_room_id = db.Column(db.Integer, nullable=True)
    player1_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    player2_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='scheduled')
    winner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    loser_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    card_count = db.Column(db.Integer, nullable=False, default=6)
    bet_amount = db.Column(db.Float, nullable=False, default=0.0)
    scheduled_for = db.Column(PRECISE_DATETIME, nullable=True)
    started_at = db.Column(PRECISE_DATETIME, nullable=True)
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    win_type = db.Column(db.String(50), nullable=True)
    official_ruling = db.Column(db.Text, nullable=True)
    duration_seconds = db.Column(db.Integer, nullable=True)
    player1_timeout = db.Column(db.Boolean, default=False)
    player2_timeout = db.Column(db.Boolean, default=False)
    player1_forfeited = db.Column(db.Boolean, default=False)
    player2_forfeited = db.Column(db.Boolean, default=False)
    notes = db.Column(db.Text, nullable=True)


class TournamentPrizePool(db.Model):
    """Tracks prize distribution for a tournament (one row per placement)."""
    __tablename__ = 'tournament_prize_pools'
    __table_args__ = (
        db.UniqueConstraint('tournament_id', 'placement', name='uq_tournament_prize_pool_tournament_placement'),
        db.Index('idx_tournament_prize_pools_tournament_id', 'tournament_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    placement = db.Column(db.Integer, nullable=False)  # 1 = 1st, 2 = 2nd, 3 = 3rd
    prize_percentage = db.Column(db.Float, nullable=False, default=0.0)  # 50.00 / 12.50 / 6.00
    prize_amount = db.Column(db.Float, nullable=False, default=0.0)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    status = db.Column(db.String(20), nullable=False, default='pending')  # pending/awarded/withdrawn/failed

    award_date = db.Column(PRECISE_DATETIME, nullable=True)
    withdrawal_date = db.Column(PRECISE_DATETIME, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)


class TournamentBroadcast(db.Model):
    """Durable outbox for WhatsApp group announcements and tournament Status posts."""
    __tablename__ = 'tournament_broadcasts'
    __table_args__ = (
        db.UniqueConstraint('event_key', name='uq_tournament_broadcast_event_key'),
        db.Index('idx_tournament_broadcasts_status_next', 'status', 'next_attempt_at'),
        db.Index('idx_tournament_broadcasts_tournament_id', 'tournament_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    event_type = db.Column(db.String(40), nullable=False)
    event_key = db.Column(db.String(160), nullable=False)
    message_body = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')
    attempt_count = db.Column(db.Integer, nullable=False, default=0)
    next_attempt_at = db.Column(PRECISE_DATETIME, nullable=True)
    openwa_message_id = db.Column(db.String(255), nullable=True)
    last_error = db.Column(db.String(255), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    sent_at = db.Column(PRECISE_DATETIME, nullable=True)

    tournament = db.relationship('Tournament', backref='broadcasts')


class LiveBroadcastSettings(db.Model):
    """Singleton control plane for the public esports broadcast output."""
    __tablename__ = 'live_broadcast_settings'

    id = db.Column(db.Integer, primary_key=True, default=1)
    mode = db.Column(db.String(12), nullable=False, default='automatic')
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    match_id = db.Column(db.Integer, db.ForeignKey('tournament_matches.id'), nullable=True)
    match_locked = db.Column(db.Boolean, nullable=False, default=False)
    prioritize_playoffs = db.Column(db.Boolean, nullable=False, default=True)
    prioritize_final = db.Column(db.Boolean, nullable=False, default=True)
    show_hands = db.Column(db.Boolean, nullable=False, default=False)
    delay_seconds = db.Column(db.Integer, nullable=False, default=90)
    animations_enabled = db.Column(db.Boolean, nullable=False, default=True)
    sound_enabled = db.Column(db.Boolean, nullable=False, default=False)
    auto_transition = db.Column(db.Boolean, nullable=False, default=True)
    sponsor_name = db.Column(db.String(80), nullable=False, default='')
    sponsor_logo_url = db.Column(db.String(500), nullable=False, default='')
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    updated_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
                           nullable=False)


class TournamentShowControl(db.Model):
    """Admin presentation and one-at-a-time fixture gate for a featured event."""
    __tablename__ = 'tournament_show_controls'

    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), primary_key=True)
    sequential_enabled = db.Column(db.Boolean, nullable=False, default=False)
    released_match_id = db.Column(db.Integer, db.ForeignKey('tournament_matches.id'), nullable=True)
    scene = db.Column(db.String(20), nullable=False, default='auto')
    updated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    updated_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
                           nullable=False)


class WalletNotification(db.Model):
    """Durable direct WhatsApp notifications for wallet activity."""
    __tablename__ = 'wallet_notifications'
    __table_args__ = (
        db.UniqueConstraint('event_key', name='uq_wallet_notification_event_key'),
        db.Index('idx_wallet_notifications_status_next', 'status', 'next_attempt_at'),
        db.Index('idx_wallet_notifications_user_id', 'user_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    wallet_adjustment_id = db.Column(
        db.Integer, db.ForeignKey('wallet_adjustments.id'), nullable=True, unique=True
    )
    transaction_id = db.Column(
        db.Integer, db.ForeignKey('transactions.id'), nullable=True, unique=True
    )
    event_type = db.Column(db.String(40), nullable=False)
    event_key = db.Column(db.String(160), nullable=False)
    recipient_chat_id = db.Column(db.String(64), nullable=False)
    message_body = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')
    attempt_count = db.Column(db.Integer, nullable=False, default=0)
    next_attempt_at = db.Column(PRECISE_DATETIME, nullable=True)
    openwa_message_id = db.Column(db.String(255), nullable=True)
    last_error = db.Column(db.String(255), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    sent_at = db.Column(PRECISE_DATETIME, nullable=True)

    user = db.relationship('User', foreign_keys=[user_id])
    wallet_adjustment = db.relationship('WalletAdjustment')
    transaction = db.relationship('Transaction')


class WithdrawalRequest(db.Model):
    """Tracks withdrawal requests for tournament prizes."""
    __tablename__ = 'withdrawal_requests'
    __table_args__ = (
        db.Index('idx_withdrawal_requests_user_id', 'user_id'),
        db.Index('idx_withdrawal_requests_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    amount = db.Column(db.Float, nullable=False, default=0.0)
    status = db.Column(db.String(20), nullable=False, default='pending')
    mobile_number = db.Column(db.String(30), nullable=True)
    transaction_id = db.Column(db.String(255), nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)


# ========================================
# ADMIN PLATFORM MODELS
# (audit logs, disputes, wallet adjustments — ADMIN_FEATURE_PLAN.md)
# ========================================


class GatewayBalanceSnapshot(db.Model):
    """A dated statement of the balance attributed to one MojaPOS merchant."""
    __tablename__ = 'gateway_balance_snapshots'
    __table_args__ = (
        db.UniqueConstraint(
            'environment', 'merchant_id', 'statement_reference',
            name='uq_gateway_balance_statement',
        ),
        db.Index('ix_gateway_balance_as_of', 'environment', 'merchant_id', 'as_of', 'id'),
        db.CheckConstraint(
            'available_cents IS NULL OR available_cents >= 0',
            name='ck_gateway_balance_available',
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    environment = db.Column(db.String(10), nullable=False)
    merchant_id = db.Column(db.String(120), nullable=False)
    statement_reference = db.Column(db.String(120), nullable=False)
    balance_cents = db.Column(db.BigInteger, nullable=False)
    available_cents = db.Column(db.BigInteger, nullable=True)
    source = db.Column(db.String(20), nullable=False)
    as_of = db.Column(db.DateTime, nullable=False)  # UTC statement time
    recorded_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    recorded_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'))

    recorder = db.relationship('User')


class WalletWithdrawal(db.Model):
    """A reserved real-wallet cash-out awaiting an external payout."""
    __tablename__ = 'wallet_withdrawals'
    __table_args__ = (
        db.Index('ix_wallet_withdrawal_status', 'status', 'id'),
        db.Index('ix_wallet_withdrawal_player', 'player_id', 'id'),
        db.CheckConstraint('amount_cents > 0', name='ck_wallet_withdrawal_amount'),
    )

    id = db.Column(db.Integer, primary_key=True)
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    transaction_id = db.Column(db.Integer, db.ForeignKey('transactions.id'), nullable=False, unique=True)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    mobile_number = db.Column(db.String(20), nullable=True)
    status = db.Column(db.String(24), nullable=False, default='pending_review')
    created_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.utcnow)
    reviewed_at = db.Column(PRECISE_DATETIME, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'))
    review_note = db.Column(db.String(255), nullable=True)

    player = db.relationship('Player')
    transaction = db.relationship('Transaction')


class AdminAuditLog(db.Model):
    """Immutable audit trail for every admin action."""
    __tablename__ = 'admin_audit_logs'
    __table_args__ = (
        db.Index('idx_admin_audit_logs_admin_user_id', 'admin_user_id'),
        db.Index('idx_admin_audit_logs_entity', 'entity_type', 'entity_id'),
        db.Index('idx_admin_audit_logs_created_at', 'created_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    admin_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    action = db.Column(db.String(100), nullable=False)
    entity_type = db.Column(db.String(50), nullable=True)
    entity_id = db.Column(db.Integer, nullable=True)
    summary = db.Column(db.String(255), nullable=True)
    details = db.Column(db.Text, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<AdminAuditLog {self.action} by admin {self.admin_user_id}>'


class Dispute(db.Model):
    """Player dispute filed for payment, result, account or other issues."""
    __tablename__ = 'disputes'
    __table_args__ = (
        db.Index('idx_disputes_user_id', 'user_id'),
        db.Index('idx_disputes_status', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    match_id = db.Column(db.Integer, nullable=True)
    category = db.Column(db.String(50), nullable=False)  # payment, result, account, other
    description = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending/in_review/resolved/rejected
    resolution = db.Column(db.Text, nullable=True)
    resolved_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<Dispute {self.id} - {self.status}>'


class AccountDeletionRequest(db.Model):
    """Audited account/data deletion request from any supported platform."""
    __tablename__ = 'account_deletion_requests'
    __table_args__ = (
        db.Index('idx_account_deletion_status_created', 'status', 'created_at'),
        db.Index('idx_account_deletion_user_id', 'user_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    confirmation_code = db.Column(db.String(48), nullable=False, unique=True)
    source_platform = db.Column(db.String(40), nullable=False, default='web')
    status = db.Column(db.String(24), nullable=False, default='pending')
    reason = db.Column(db.String(500), nullable=True)
    retention_note = db.Column(db.Text, nullable=True)
    requested_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    ownership_verified_at = db.Column(PRECISE_DATETIME, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(PRECISE_DATETIME, nullable=True)
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(
        PRECISE_DATETIME, default=datetime.utcnow, onupdate=datetime.utcnow,
        nullable=False,
    )

    user = db.relationship('User', foreign_keys=[user_id])


class WalletAdjustment(db.Model):
    """Admin-triggered wallet balance change (with reason + acting admin)."""
    __tablename__ = 'wallet_adjustments'
    __table_args__ = (
        db.Index('idx_wallet_adjustments_user_id', 'user_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    balance_type = db.Column(db.String(20), nullable=False)  # real, fake
    delta = db.Column(db.Float, nullable=False)
    reason = db.Column(db.String(255), nullable=False)
    admin_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<WalletAdjustment {self.delta:+.2f} {self.balance_type} for user {self.user_id}>'


class TournamentSchedule(db.Model):
    """When a tournament should start (seats filled / in 5-10-20 min / custom time).

    One row per tournament (1:1). `fallback_option` is what happens if the
    scheduled time passes before all seats are filled — default 'seats_filled'.
    """
    __tablename__ = 'tournament_schedules'
    __table_args__ = (
        db.UniqueConstraint('tournament_id', name='uq_tournament_schedules_tournament_id'),
        db.Index('idx_tournament_schedules_scheduled_start_at', 'scheduled_start_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=False)
    # seats_filled | in_5min | in_10min | in_20min | custom
    start_option = db.Column(db.String(30), nullable=False, default='seats_filled')
    scheduled_start_at = db.Column(PRECISE_DATETIME, nullable=True)
    custom_time_str = db.Column(db.String(5), nullable=True)  # 'HH:MM' for display
    fallback_option = db.Column(db.String(30), nullable=False, default='seats_filled')
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<TournamentSchedule {self.tournament_id} - {self.start_option}>'


class MatchRoll(db.Model):
    """No-show 'roll game' resolution for a tournament match (10-minute countdown).

    A waiting player rolls the match; if the opponent does not join before the
    deadline, the waiting player wins by no-show and the absent player loses
    their entry stake.
    """
    __tablename__ = 'match_rolls'
    __table_args__ = (
        db.UniqueConstraint('match_id', name='uq_match_rolls_match_id'),
        db.Index('idx_match_rolls_status_deadline', 'status', 'deadline'),
    )

    id = db.Column(db.Integer, primary_key=True)
    match_id = db.Column(db.Integer, db.ForeignKey('tournament_matches.id'), nullable=False)
    requested_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    requested_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    deadline = db.Column(PRECISE_DATETIME, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='rolling')  # rolling/resolved/cancelled
    winner_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    resolved_at = db.Column(PRECISE_DATETIME, nullable=True)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<MatchRoll {self.match_id} - {self.status}>'


# ========================================
# HELPER FUNCTIONS
# ========================================

def create_user(
    username, email, password, phone=None, full_name=None, country=None,
    *, commit=True, password_hash=None,
):
    """Create a new user and associated player"""
    user = User(
        username=username,
        email=email,
        phone=phone,
        full_name=full_name,
        country=country,
    )
    user.password_hash = password_hash if password_hash else generate_password_hash(password)
    
    db.session.add(user)
    db.session.flush()  # Get user.id before creating player
    
    player = Player(user_id=user.id)
    db.session.add(player)
    
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return user, player


def get_user_by_username(username):
    """Get user by username"""
    return User.query.filter_by(username=username).first()


def get_user_by_email(email):
    """Get user by email"""
    return User.query.filter_by(email=email).first()


def get_player_by_user_id(user_id):
    """Get player profile by user ID"""
    return Player.query.filter_by(user_id=user_id).first()


def create_bet_session(game_id, player_id, opponent_type, bet_type, bet_amount, card_count=6, opponent_id=None, tournament_id=None):
    """Create a new bet session"""
    session = BetSession(
        game_id=game_id,
        player_id=player_id,
        opponent_id=opponent_id,
        opponent_type=opponent_type,
        bet_type=bet_type,
        bet_amount=bet_amount,
        prize_pool=bet_amount * 2,
        card_count=card_count,
        tournament_id=tournament_id,
    )
    db.session.add(session)
    db.session.commit()
    return session


def log_transaction(player_id, transaction_type, amount, balance_type, balance_before, balance_after,
                    session_id=None, game_id=None, description=None, tournament_id=None,
                    *, commit=True, external_ref_id=None, status=None):
    """Log a wallet transaction"""
    transaction = Transaction(
        player_id=player_id,
        transaction_type=transaction_type,
        amount=amount,
        balance_type=balance_type,
        balance_before=balance_before,
        balance_after=balance_after,
        session_id=session_id,
        game_id=game_id,
        description=description,
        tournament_id=tournament_id,
        external_ref_id=external_ref_id,
        status=status,
    )
    db.session.add(transaction)
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return transaction


def create_tournament_record(creator_id, tournament_type, tournament_name=None, entry_fee=10.0, max_players=None, is_auto_lock=False, locked_player_count=None, *, tournament_code=None):
    """Create a basic tournament record and return it."""
    if max_players is None:
        max_players = {
            'duel': 2, 'standard': 4, 'premium': 8, 'deluxe': 16, 'cup': 64,
        }.get(tournament_type, 4)

    # API retries can supply a stable code. Other callers get a random code.
    code = tournament_code or f"TMT-{uuid.uuid4().hex[:16].upper()}"
    tournament = Tournament(
        tournament_code=code,
        tournament_name=tournament_name or f"{tournament_type.title()} Tournament",
        tournament_type=tournament_type,
        creator_id=creator_id,
        entry_fee=entry_fee,
        prize_pool_amount=entry_fee,
        max_players=max_players,
        current_player_count=1,
        status='open',
        is_auto_lock=is_auto_lock,
        locked_player_count=locked_player_count,
    )
    db.session.add(tournament)
    db.session.flush()
    return tournament


def add_tournament_participant(tournament_id, user_id, payment_status='pending', paid_amount=None, payment_method=None):
    """Register a user into a tournament."""
    participant = TournamentParticipant(
        tournament_id=tournament_id,
        user_id=user_id,
        payment_status=payment_status,
        paid_amount=paid_amount,
        payment_method=payment_method,
    )
    db.session.add(participant)
    db.session.flush()
    return participant


# ========================================
# GAME ROOM MODEL (Multiplayer)
# ========================================

class GameRoom(db.Model):
    """Multiplayer game room for live player vs player games"""
    __tablename__ = 'game_rooms'
    
    id = db.Column(db.Integer, primary_key=True)
    room_code = db.Column(db.String(10), unique=True, nullable=False, index=True)
    
    # Players
    player1_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    player2_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    
    # Game settings
    game_id = db.Column(db.String(100), unique=True, nullable=True)  # UUID from GameManager
    bet_session_id = db.Column(db.Integer, db.ForeignKey('bet_sessions.id'), nullable=True)
    card_count = db.Column(db.Integer, default=6)
    bet_amount = db.Column(db.Float, default=0.0)
    bet_type = db.Column(db.String(10), default='fake')  # 'real' or 'fake'
    
    # Room state
    status = db.Column(db.String(20), default='waiting')  # waiting, in_progress, paused, completed, abandoned
    current_turn_player = db.Column(db.Integer, nullable=True)  # user_id whose turn it is
    turn_deadline = db.Column(PRECISE_DATETIME, nullable=True)  # when current turn expires
    claim_deadline = db.Column(PRECISE_DATETIME, nullable=True)  # independent Level 2 attack claim window
    active_roll_status = db.Column(db.String(12), nullable=True)  # offered or rolling
    active_roll_requested_by = db.Column(db.Integer, nullable=True)
    active_roll_deadline = db.Column(PRECISE_DATETIME, nullable=True)
    official_history = db.Column(db.Text, nullable=True)  # durable referee events for the final ruling
    turn_duration_seconds = db.Column(db.Integer, default=300)  # time limit per turn (5 minutes)
    
    # Pause/Resume
    pause_requested_by = db.Column(db.Integer, nullable=True)  # user_id who requested pause
    pause_approved_by = db.Column(db.Integer, nullable=True)  # user_id who approved pause
    paused_at = db.Column(PRECISE_DATETIME, nullable=True)
    
    # Reconnection tracking
    player1_connected = db.Column(db.Boolean, default=False)
    player2_connected = db.Column(db.Boolean, default=False)
    player1_last_seen = db.Column(PRECISE_DATETIME, nullable=True)
    player2_last_seen = db.Column(PRECISE_DATETIME, nullable=True)

    # Discovery profiles are shared in a game by default. Either participant
    # can opt out for that room without changing their global marketer profile.
    player1_profile_visible = db.Column(db.Boolean, nullable=False, default=True)
    player2_profile_visible = db.Column(db.Boolean, nullable=False, default=True)
    
    # Results
    winner_id = db.Column(db.Integer, nullable=True)

    # Tournament linkage
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), nullable=True)
    match_id = db.Column(db.Integer, db.ForeignKey('tournament_matches.id'), nullable=True)
    is_tournament_game = db.Column(db.Boolean, default=False)  # schema doc marker (G1)
    
    # Timestamps
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    started_at = db.Column(PRECISE_DATETIME, nullable=True)
    completed_at = db.Column(PRECISE_DATETIME, nullable=True)
    
    # Relationships
    bet_session = db.relationship('BetSession', backref='game_room', uselist=False)
    
    def to_dict(self):
        """Convert room to dictionary"""
        from datetime import timedelta
        player1_username = User.query.get(self.player1_id).username if self.player1_id else None
        
        # Check if creator is online (connected in last 2 minutes)
        creator_online = False
        if self.player1_last_seen:
            time_since_seen = datetime.utcnow() - self.player1_last_seen
            creator_online = time_since_seen.total_seconds() < 120  # 2 minutes
        
        # Calculate room age and if it's expired (5 hours)
        room_age_hours = (datetime.utcnow() - self.created_at).total_seconds() / 3600
        is_expired = room_age_hours > 5.0
        
        return {
            'id': self.id,
            'room_code': self.room_code,
            'player1_id': self.player1_id,
            'player2_id': self.player2_id,
            'player1_username': player1_username,
            'player2_username': User.query.get(self.player2_id).username if self.player2_id else None,
            'player1_profile_visible': bool(self.player1_profile_visible),
            'player2_profile_visible': bool(self.player2_profile_visible),
            'created_by_username': player1_username,  # player1 is always the creator
            'creator_online': creator_online,
            'status': self.status,
            'card_count': self.card_count,
            'bet_amount': self.bet_amount,
            'bet_type': self.bet_type,
            'current_turn_player': self.current_turn_player,
            'turn_deadline': self.turn_deadline.isoformat() if self.turn_deadline else None,
            'turn_duration_seconds': self.turn_duration_seconds,
            'tournament_id': self.tournament_id,
            'match_id': self.match_id,
            'is_tournament_game': self.is_tournament_game,
            'is_paused': self.status == 'paused',
            'pause_requested_by': self.pause_requested_by,
            'created_at': self.created_at.isoformat(),
            'started_at': self.started_at.isoformat() if self.started_at else None,
            'room_age_hours': round(room_age_hours, 1),
            'is_expired': is_expired,
        }
    
    def can_join(self, user_id):
        """Check if user can join this room"""
        if self.status != 'waiting':
            return False
        if self.player2_id is not None:
            return False
        if self.player1_id == user_id:
            return False
        return True
    
    def is_player_in_room(self, user_id):
        """Check if user is a player in this room"""
        return user_id in [self.player1_id, self.player2_id]
    
    def get_opponent_id(self, user_id):
        """Get opponent's user ID"""
        if user_id == self.player1_id:
            return self.player2_id
        elif user_id == self.player2_id:
            return self.player1_id
        return None
    
    def __repr__(self):
        return f'<GameRoom {self.room_code} - {self.status}>'


# ========================================
# ALL-TIME COMPETITIVE LEADERBOARD (additive, rebuildable)
# ========================================

class LeaguePlayerStats(db.Model):
    """Transactional projection of the auditable leaderboard event tables."""
    __tablename__ = 'league_player_stats'

    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), primary_key=True)
    games_played = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    games_won = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    games_lost = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    game_points = db.Column(db.Numeric(14, 4), nullable=False, default=0, server_default='0')
    credit_points = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    rules_version = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    updated_at = db.Column(
        PRECISE_DATETIME, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow,
    )


class LeagueGameResult(db.Model):
    """One server-authoritative, idempotent result for a played game room."""
    __tablename__ = 'league_game_results'
    __table_args__ = (
        db.UniqueConstraint('game_room_id', name='uq_league_game_results_room'),
        db.Index('idx_league_game_results_completed', 'completed_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    game_room_id = db.Column(db.Integer, db.ForeignKey('game_rooms.id'), nullable=False)
    tournament_match_id = db.Column(
        db.Integer, db.ForeignKey('tournament_matches.id'), nullable=True,
    )
    game_type = db.Column(db.String(20), nullable=False)
    player1_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    player2_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    winner_player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    loser_player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    winner_final_score = db.Column(db.Numeric(7, 2), nullable=False)
    loser_final_score = db.Column(db.Numeric(7, 2), nullable=False)
    winner_game_points = db.Column(db.Numeric(14, 4), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='valid', server_default='valid')
    exclusion_reason = db.Column(db.String(120), nullable=True)
    rules_version = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    source_hash = db.Column(db.String(64), nullable=False)
    completed_at = db.Column(PRECISE_DATETIME, nullable=False)
    created_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.utcnow)


class LeagueCreditEvent(db.Model):
    """Lifetime eligible promotional award, independent of wallet balance."""
    __tablename__ = 'league_credit_events'
    __table_args__ = (
        db.UniqueConstraint('event_key', name='uq_league_credit_events_key'),
        db.Index('idx_league_credit_events_player', 'player_id', 'status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    event_key = db.Column(db.String(160), nullable=False)
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=False)
    source_type = db.Column(db.String(40), nullable=False)
    source_id = db.Column(db.String(80), nullable=True)
    amount = db.Column(db.Numeric(14, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='eligible', server_default='eligible')
    reversed_event_id = db.Column(
        db.Integer, db.ForeignKey('league_credit_events.id'), nullable=True,
    )
    admin_user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reason = db.Column(db.String(255), nullable=True)
    occurred_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.utcnow)
    created_at = db.Column(PRECISE_DATETIME, nullable=False, default=datetime.utcnow)


# ========================================
# GAME SESSION, MOVES, SNAPSHOTS (Migration additions)
# ========================================


class GameSession(db.Model):
    """Optional consolidated session record for match persistence and reconnection"""
    __tablename__ = 'game_sessions'

    id = db.Column(db.Integer, primary_key=True)
    session_uuid = db.Column(db.String(100), unique=True, nullable=False, index=True)
    game_id = db.Column(db.String(100), nullable=True, index=True)
    game_version = db.Column(db.String(50), nullable=True)

    # JSON/text fields to store players metadata, result and stats
    players = db.Column(db.Text)  # JSON: [{player_id, seat_id, reconnect_token, joined_at, connected}]
    result = db.Column(db.Text)   # JSON: {winner_id, scores}
    stats = db.Column(db.Text)    # JSON: aggregates

    # State tracking
    turn_index = db.Column(db.Integer, default=0)
    phase = db.Column(db.String(50))
    current_turn_player = db.Column(db.Integer, nullable=True)

    status = db.Column(db.String(20), default='waiting')  # waiting, in_progress, completed, abandoned

    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)
    started_at = db.Column(PRECISE_DATETIME, nullable=True)
    ended_at = db.Column(PRECISE_DATETIME, nullable=True)
    last_active_at = db.Column(PRECISE_DATETIME, nullable=True)
    expires_at = db.Column(PRECISE_DATETIME, nullable=True)

    def __repr__(self):
        return f'<GameSession {self.session_uuid} - {self.status}>'


class Move(db.Model):
    """Persistent move log for every action taken during a match"""
    __tablename__ = 'moves'

    id = db.Column(db.Integer, primary_key=True)
    # Link to either BetSession (existing) or GameSession (new)
    bet_session_id = db.Column(db.Integer, db.ForeignKey('bet_sessions.id'), nullable=True, index=True)
    game_session_id = db.Column(db.Integer, db.ForeignKey('game_sessions.id'), nullable=True, index=True)

    seq_num = db.Column(db.Integer, nullable=False, index=True)
    player_id = db.Column(db.Integer, db.ForeignKey('players.id'), nullable=True)

    action_type = db.Column(db.String(50), nullable=False)
    action_payload = db.Column(db.Text)   # JSON payload
    result_snapshot = db.Column(db.Text)  # Optional JSON snapshot after move

    idempotency_key = db.Column(db.String(100), index=True)

    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<Move {self.id} - seq:{self.seq_num} type:{self.action_type}>'


class Snapshot(db.Model):
    """Periodic snapshots of the game engine state to speed up restore"""
    __tablename__ = 'snapshots'

    id = db.Column(db.Integer, primary_key=True)
    game_session_id = db.Column(db.Integer, db.ForeignKey('game_sessions.id'), nullable=False, index=True)
    seq_num = db.Column(db.Integer, nullable=False, index=True)
    snapshot_blob = db.Column(db.Text, nullable=False)
    created_at = db.Column(PRECISE_DATETIME, default=datetime.utcnow)

    def __repr__(self):
        return f'<Snapshot {self.id} - seq:{self.seq_num}>'
