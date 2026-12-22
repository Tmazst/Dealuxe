"""Server-side verification and account linking for Facebook Instant Games."""
import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import re
import secrets
import time

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError

from database import ExternalIdentity, ExternalPlatformSession, Player, User, db


USERNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{2,79}$')
POLICY_VERSION = '2026-12-17-v1'


def _b64decode(value):
    value = value.encode('ascii') if isinstance(value, str) else value
    return base64.urlsafe_b64decode(value + b'=' * (-len(value) % 4))


def verify_signed_request(signed_request, expected_nonce=None, require_fresh=True):
    secret = current_app.config.get('FACEBOOK_APP_SECRET')
    if not secret:
        raise RuntimeError('Facebook authentication is not configured')
    try:
        encoded_signature, encoded_payload = str(signed_request).split('.', 1)
        supplied = _b64decode(encoded_signature)
        expected = hmac.new(
            secret.encode('utf-8'), encoded_payload.encode('ascii'), hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(supplied, expected):
            raise ValueError('Invalid Facebook signature')
        payload = json.loads(_b64decode(encoded_payload).decode('utf-8'))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        if isinstance(exc, ValueError) and str(exc) == 'Invalid Facebook signature':
            raise
        raise ValueError('Invalid Facebook signed request') from exc
    if str(payload.get('algorithm') or 'HMAC-SHA256').upper() != 'HMAC-SHA256':
        raise ValueError('Unsupported Facebook signature algorithm')
    issued_at = payload.get('issued_at')
    if require_fresh:
        if not isinstance(issued_at, (int, float)):
            raise ValueError('Facebook signed request has no issue time')
        max_age = current_app.config.get('FACEBOOK_AUTH_MAX_AGE_SECONDS', 300)
        if issued_at > time.time() + 60 or time.time() - issued_at > max_age:
            raise ValueError('Facebook signed request has expired')
    player_id = payload.get('player_id') or payload.get('user_id')
    if not isinstance(player_id, str) or not player_id.strip():
        raise ValueError('Facebook player identity is missing')
    if expected_nonce is not None:
        request_payload = payload.get('request_payload')
        try:
            request_payload = json.loads(request_payload) if isinstance(request_payload, str) else request_payload
        except json.JSONDecodeError as exc:
            raise ValueError('Facebook request payload is invalid') from exc
        if not isinstance(request_payload, dict) or not hmac.compare_digest(
            str(request_payload.get('nonce') or ''), str(expected_nonce),
        ):
            raise ValueError('Facebook authentication challenge does not match')
    return payload, player_id.strip()


def identity_hash_key():
    configured = current_app.config.get('FACEBOOK_IDENTITY_HASH_KEY') or ''
    if not re.fullmatch(r'[0-9a-fA-F]{64}', configured):
        raise RuntimeError('Facebook identity hashing is not configured')
    return bytes.fromhex(configured)


def provider_player_hash(player_id):
    app_id = current_app.config['FACEBOOK_APP_ID']
    return hmac.new(
        identity_hash_key(), f'facebook-player:v2:{app_id}:{player_id}'.encode('utf-8'), hashlib.sha256,
    ).hexdigest()


def identity_for_player(player_id):
    """Look up a verified ID and lazily upgrade its legacy hash in place."""
    current_hash = provider_player_hash(player_id)
    query = ExternalIdentity.query.filter_by(
        provider='facebook',
        provider_app_id=current_app.config['FACEBOOK_APP_ID'],
    )
    legacy_key = current_app.config.get('FACEBOOK_LEGACY_IDENTITY_HASH_KEY') or ''
    current_match = (ExternalIdentity.identity_hash_version == 2) & (
        ExternalIdentity.provider_player_id_hash == current_hash)
    if legacy_key:
        legacy_hash = hmac.new(legacy_key.encode('utf-8'),
                               f'facebook-player:{player_id}'.encode('utf-8'), hashlib.sha256).hexdigest()
        legacy_match = (ExternalIdentity.identity_hash_version == 1) & (
            ExternalIdentity.provider_player_id_hash == legacy_hash)
        matches = query.filter(current_match | legacy_match).with_for_update().all()
    else:
        matches = query.filter(current_match).with_for_update().all()
        if not matches and query.filter_by(identity_hash_version=1).first() is not None:
            raise RuntimeError('Facebook legacy identity migration must be configured')
    if len(matches) > 1:
        raise RuntimeError('Facebook identity needs migration review')
    if not matches:
        return None
    identity = matches[0]
    if identity.identity_hash_version == 1:
        identity.provider_player_id_hash = current_hash
        identity.identity_hash_version = 2
        try:
            db.session.flush()
        except IntegrityError:
            db.session.rollback()
            raise RuntimeError('Facebook identity needs migration review') from None
    return identity


def authenticate_or_register(player_id, username=None, accepted_terms=False):
    identity = identity_for_player(player_id)
    if identity:
        if identity.status != 'linked' or not identity.user or not identity.user.is_active:
            raise PermissionError('This Facebook identity is no longer active')
        identity.last_authenticated_at = datetime.utcnow()
        db.session.commit()
        return identity.user, identity, False
    if not current_app.config.get('FACEBOOK_REGISTRATION_ENABLED'):
        raise PermissionError('Facebook registration is not enabled')
    if not username:
        return None, None, False
    username = username.strip()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError('Choose 3–80 letters, numbers, dots, hyphens or underscores')
    if not accepted_terms:
        raise ValueError('Accept the Terms of Service and Privacy Policy to continue')
    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        raise ValueError('That gaming username is already in use')
    user = User(username=username, email=None, password_hash=None)
    db.session.add(user)
    db.session.flush()
    db.session.add(Player(user_id=user.id, promotional_credit_balance=0))
    identity = ExternalIdentity(
        user_id=user.id, provider='facebook',
        provider_app_id=current_app.config['FACEBOOK_APP_ID'],
        provider_player_id_hash=provider_player_hash(player_id),
        identity_hash_version=2,
        status='linked', consent_version=POLICY_VERSION,
        consented_at=datetime.utcnow(), last_authenticated_at=datetime.utcnow(),
    )
    db.session.add(identity)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError('That Facebook identity or username is already linked') from None
    return user, identity, True


def link_existing_user(user, player_id, accepted_terms=False):
    if not accepted_terms:
        raise ValueError('Confirm the account-linking terms to continue')
    existing = identity_for_player(player_id)
    if existing:
        if existing.user_id != user.id:
            raise PermissionError('This Facebook identity is linked to another account')
        if existing.status != 'linked':
            raise PermissionError('This Facebook identity is no longer active')
        db.session.commit()
        return existing, False
    identity = ExternalIdentity(
        user_id=user.id, provider='facebook',
        provider_app_id=current_app.config['FACEBOOK_APP_ID'],
        provider_player_id_hash=provider_player_hash(player_id),
        identity_hash_version=2,
        consent_version=POLICY_VERSION, consented_at=datetime.utcnow(),
        last_authenticated_at=datetime.utcnow(),
    )
    db.session.add(identity)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError('This Facebook identity is already linked') from None
    return identity, True


def facebook_capabilities():
    free_tournaments = bool(
        current_app.config.get('FACEBOOK_CROSSPLAY_ENABLED')
        and current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED')
    )
    return {
        'free_play': True,
        'free_public_tournaments': free_tournaments,
        'create_free_tournaments': bool(
            free_tournaments
            and current_app.config.get('FACEBOOK_TOURNAMENT_CREATION_ENABLED')
        ),
        'cash_deposits': False,
        'cash_withdrawals': False,
        'paid_entry': False,
        'cash_prizes': False,
        'wallet_transfers': False,
    }


def issue_platform_session(user, identity):
    """Create a revocable opaque token; only its SHA-256 digest is stored."""
    token = secrets.token_urlsafe(32)
    lifetime = int(current_app.config.get('FACEBOOK_SESSION_LIFETIME_MINUTES', 60))
    row = ExternalPlatformSession(
        user_id=user.id,
        external_identity_id=identity.id,
        provider='facebook',
        token_hash=hashlib.sha256(token.encode('utf-8')).hexdigest(),
        scope='free_play',
        expires_at=datetime.utcnow() + timedelta(minutes=lifetime),
    )
    db.session.add(row)
    db.session.commit()
    return token, row


def platform_session_for_token(token):
    if not isinstance(token, str) or len(token) < 32:
        return None
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    row = ExternalPlatformSession.query.filter_by(
        token_hash=digest, provider='facebook', revoked_at=None,
    ).first()
    if not row or row.expires_at <= datetime.utcnow():
        return None
    identity = db.session.get(ExternalIdentity, row.external_identity_id)
    if not identity or not platform_identity_allowed(identity):
        return None
    return row


def platform_identity_allowed(identity):
    if identity.provider_app_id != 'umshova-staging-synthetic':
        return True
    return bool(current_app.config.get('APP_ENV') == 'staging'
                and current_app.config.get('FACEBOOK_STAGING_TEST_ENABLED')
                and not current_app.config.get('REAL_MONEY_ENABLED'))


def _socket_ticket_serializer():
    return URLSafeTimedSerializer(
        current_app.secret_key,
        salt='facebook-instant-game-socket-v1',
    )


def issue_socket_ticket(platform_session, room_code):
    """Issue a short-lived room-scoped credential for the Socket.IO handshake."""
    if not platform_session or not isinstance(room_code, str) or not room_code:
        raise ValueError('A platform session and game room are required')
    return _socket_ticket_serializer().dumps({
        'platform_session_id': platform_session.id,
        'user_id': platform_session.user_id,
        'room_code': room_code,
    })


def socket_ticket_identity(ticket):
    """Validate a socket ticket and its underlying revocable platform session."""
    if not isinstance(ticket, str) or not ticket:
        return None
    try:
        payload = _socket_ticket_serializer().loads(
            ticket,
            max_age=int(current_app.config.get('FACEBOOK_SOCKET_TICKET_MAX_AGE_SECONDS', 120)),
        )
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    platform_session = db.session.get(
        ExternalPlatformSession, payload.get('platform_session_id')
    )
    if (
        platform_session is None
        or platform_session.provider != 'facebook'
        or platform_session.revoked_at is not None
        or platform_session.expires_at <= datetime.utcnow()
        or platform_session.user_id != payload.get('user_id')
    ):
        return None
    identity = db.session.get(ExternalIdentity, platform_session.external_identity_id)
    user = db.session.get(User, platform_session.user_id)
    if (
        identity is None or identity.status != 'linked'
        or not platform_identity_allowed(identity)
        or identity.user_id != platform_session.user_id
        or user is None or not user.is_active
    ):
        return None
    room_code = payload.get('room_code')
    if not isinstance(room_code, str) or not room_code:
        return None
    platform_session.last_seen_at = datetime.utcnow()
    db.session.commit()
    return user, room_code
