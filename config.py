"""
Game Configuration
Centralized settings for the Dealuxe card game
"""
import os
import random
import secrets
from datetime import datetime, timedelta, timezone


TRUE_VALUES = {'1', 'true', 'yes', 'on'}
LOCAL_ENVIRONMENTS = {'development', 'dev', 'local', 'test', 'testing'}


def _env_bool(environ, key, default=False):
    """Read a boolean environment setting without truthy-string mistakes."""
    raw_value = environ.get(key)
    if raw_value is None:
        return default
    return str(raw_value).strip().lower() in TRUE_VALUES


def build_facebook_integration_config(environ=None):
    """Disabled-by-default Facebook Instant Games integration settings."""
    environ = os.environ if environ is None else environ
    allowed_origins = tuple(
        value.strip().rstrip('/')
        for value in str(environ.get('FACEBOOK_ALLOWED_ORIGINS') or '').split(',')
        if value.strip()
    )
    if any(value == '*' or not value.startswith('https://') for value in allowed_origins):
        raise RuntimeError('FACEBOOK_ALLOWED_ORIGINS must contain exact HTTPS origins')
    frame_ancestors = tuple(
        value.strip().rstrip('/')
        for value in str(environ.get('FACEBOOK_FRAME_ANCESTORS') or '').split(',')
        if value.strip()
    )
    if any(value == '*' or not value.startswith('https://') for value in frame_ancestors):
        raise RuntimeError('FACEBOOK_FRAME_ANCESTORS must contain exact HTTPS origins')
    return {
        'FACEBOOK_INSTANT_GAMES_ENABLED': _env_bool(
            environ, 'FACEBOOK_INSTANT_GAMES_ENABLED', default=False,
        ),
        'FACEBOOK_REGISTRATION_ENABLED': _env_bool(
            environ, 'FACEBOOK_REGISTRATION_ENABLED', default=False,
        ),
        'FACEBOOK_CROSSPLAY_ENABLED': _env_bool(
            environ, 'FACEBOOK_CROSSPLAY_ENABLED', default=False,
        ),
        'FACEBOOK_TOURNAMENT_CREATION_ENABLED': _env_bool(
            environ, 'FACEBOOK_TOURNAMENT_CREATION_ENABLED', default=False,
        ),
        # Phase 3 gate. Authentication can be validated while gameplay and
        # Socket.IO access remain disabled at the server boundary.
        'FACEBOOK_GAMEPLAY_ENABLED': _env_bool(
            environ, 'FACEBOOK_GAMEPLAY_ENABLED', default=False,
        ),
        'FACEBOOK_STAGING_TEST_ENABLED': _env_bool(
            environ, 'FACEBOOK_STAGING_TEST_ENABLED', default=False,
        ),
        'FACEBOOK_OPENWA_ANNOUNCEMENTS_ENABLED': _env_bool(
            environ, 'FACEBOOK_OPENWA_ANNOUNCEMENTS_ENABLED', default=False,
        ),
        'FACEBOOK_APP_ID': str(environ.get('FACEBOOK_APP_ID') or '1761906885717197').strip(),
        'FACEBOOK_APP_SECRET': str(environ.get('FACEBOOK_APP_SECRET') or '').strip(),
        'FACEBOOK_IDENTITY_HASH_KEY': str(environ.get('FACEBOOK_IDENTITY_HASH_KEY') or '').strip(),
        'FACEBOOK_LEGACY_IDENTITY_HASH_KEY': str(environ.get('FACEBOOK_LEGACY_IDENTITY_HASH_KEY') or '').strip(),
        'FACEBOOK_ALLOWED_ORIGINS': allowed_origins,
        'FACEBOOK_FRAME_ANCESTORS': frame_ancestors,
        'FACEBOOK_AUTH_MAX_AGE_SECONDS': int(
            environ.get('FACEBOOK_AUTH_MAX_AGE_SECONDS') or 300
        ),
        'FACEBOOK_SESSION_LIFETIME_MINUTES': int(
            environ.get('FACEBOOK_SESSION_LIFETIME_MINUTES') or 60
        ),
        'FACEBOOK_SOCKET_TICKET_MAX_AGE_SECONDS': int(
            environ.get('FACEBOOK_SOCKET_TICKET_MAX_AGE_SECONDS') or 120
        ),
    }


def build_pilot_economy_config(environ=None):
    """Build the Version 3 pilot flags and reject unsafe combinations."""
    environ = os.environ if environ is None else environ
    pilot_mode = _env_bool(environ, 'PILOT_MODE', default=False)
    from services.tournament_prize_service import build_prize_schedules
    paid_entry = _env_bool(environ, 'PAID_TOURNAMENT_ENTRY_ENABLED', default=False)
    cash_prizes = _env_bool(environ, 'CASH_PRIZES_ENABLED', default=False)
    prize_schedules = _env_bool(environ, 'TOURNAMENT_PRIZE_SCHEDULES_ENABLED')
    festive_campaign = _env_bool(environ, 'FESTIVE_E2_CAMPAIGN_ENABLED', default=False)
    # Keep the offer and its automatic promotional popup independently
    # switchable.  The popup is intentionally paused by default.
    festive_popup = _env_bool(environ, 'FESTIVE_E2_POPUP_ENABLED', default=False)
    cash_withdrawals_verified = _env_bool(
        environ, 'CASH_WITHDRAWALS_VERIFIED', default=False
    )
    festive_start_at = _env_datetime(
        environ, 'FESTIVE_E2_CAMPAIGN_START_AT', '2026-12-01T00:00:00+02:00'
    )
    festive_end_at = _env_datetime(
        environ, 'FESTIVE_E2_CAMPAIGN_END_AT', '2027-01-03T23:59:59+02:00'
    )
    pilot_credits = _env_bool(environ, 'PILOT_CREDITS_ENABLED', default=pilot_mode)
    pilot_referral_credits = _env_bool(
        environ, 'PILOT_REFERRAL_CREDITS_ENABLED', default=pilot_credits
    )
    try:
        pilot_referral_credit_amount = float(
            environ.get('PILOT_REFERRAL_CREDIT_AMOUNT', '10')
        )
    except (TypeError, ValueError) as exc:
        raise RuntimeError('PILOT_REFERRAL_CREDIT_AMOUNT must be a positive number') from exc
    cup_enabled = _env_bool(environ, 'CUP_ENABLED', default=False)
    cup_qualification = _env_bool(
        environ, 'CUP_QUALIFICATION_ENABLED', default=pilot_mode
    )
    cup_cash_payouts = _env_bool(environ, 'CUP_CASH_PAYOUTS_ENABLED', default=False)
    cup_require_check_in = _env_bool(
        environ, 'CUP_REQUIRE_CHECK_IN_TO_START', default=True
    )
    try:
        cup_allowed_capacities = tuple(sorted({
            int(value.strip())
            for value in str(environ.get(
                'CUP_ALLOWED_CAPACITIES', '16,32,64'
            )).split(',') if value.strip()
        }))
        cup_default_capacity = int(environ.get('CUP_DEFAULT_CAPACITY', '64'))
    except (TypeError, ValueError):
        raise RuntimeError('Cup capacities must be comma-separated integers')
    if not cup_allowed_capacities or any(
        capacity not in {16, 32, 64} for capacity in cup_allowed_capacities
    ):
        raise RuntimeError('CUP_ALLOWED_CAPACITIES may contain only 16, 32 and 64')
    if cup_default_capacity not in cup_allowed_capacities:
        raise RuntimeError('CUP_DEFAULT_CAPACITY must be in CUP_ALLOWED_CAPACITIES')

    if pilot_mode and paid_entry:
        raise RuntimeError('Paid tournament entry cannot be enabled in PILOT_MODE')
    if pilot_mode and cash_prizes:
        raise RuntimeError('Cash prizes cannot be enabled in PILOT_MODE')
    if pilot_mode and not pilot_credits:
        raise RuntimeError('PILOT_CREDITS_ENABLED is required in PILOT_MODE')
    if pilot_referral_credit_amount <= 0:
        raise RuntimeError('PILOT_REFERRAL_CREDIT_AMOUNT must be a positive number')
    if cup_cash_payouts:
        raise RuntimeError('CUP_CASH_PAYOUTS_ENABLED is not available in Version 3')
    if festive_end_at <= festive_start_at:
        raise RuntimeError('FESTIVE_E2_CAMPAIGN_END_AT must be after its start')

    return {
        'TOURNAMENT_PRIZE_SCHEDULES_ENABLED': prize_schedules,
        'TOURNAMENT_PRIZE_SCHEDULES': build_prize_schedules(environ),
        'TOURNAMENT_FILL_HOURS': _env_positive_number(environ, 'TOURNAMENT_FILL_HOURS', 24, integer=True),
        'PROMOTIONAL_CREDIT_TOURNAMENTS_ENABLED': _env_bool(environ, 'PROMOTIONAL_CREDIT_TOURNAMENTS_ENABLED', default=True),
        'PROMOTIONAL_TOURNAMENT_WALLET_PAYOUTS_ENABLED': _env_bool(environ, 'PROMOTIONAL_TOURNAMENT_WALLET_PAYOUTS_ENABLED', default=False),
        'PILOT_MODE': pilot_mode,
        'PAID_TOURNAMENT_ENTRY_ENABLED': paid_entry,
        'CASH_PRIZES_ENABLED': cash_prizes,
        'PILOT_CREDITS_ENABLED': pilot_credits,
        'PILOT_REFERRAL_CREDITS_ENABLED': pilot_referral_credits,
        'PILOT_REFERRAL_CREDIT_AMOUNT': pilot_referral_credit_amount,
        'PILOT_TOURNAMENT_ENTRY_COST': 10.0,
        'CUP_ENABLED': cup_enabled,
        'CUP_QUALIFICATION_ENABLED': cup_qualification,
        'CUP_CASH_PAYOUTS_ENABLED': cup_cash_payouts,
        'CUP_REQUIRE_CHECK_IN_TO_START': cup_require_check_in,
        'CUP_EVENT_KEY': str(environ.get('CUP_EVENT_KEY') or 'umshova-cup-pilot').strip(),
        'CUP_SEASON': str(environ.get('CUP_SEASON') or '2026').strip(),
        'CUP_ALLOWED_CAPACITIES': cup_allowed_capacities,
        'CUP_DEFAULT_CAPACITY': cup_default_capacity,
        # Backward-compatible alias used by the current qualification service.
        'CUP_CAPACITY': cup_default_capacity,
        # The free-entry offer and cash-prize wording are controlled separately.
        'FESTIVE_E2_CAMPAIGN_ENABLED': festive_campaign,
        'FESTIVE_E2_POPUP_ENABLED': festive_popup,
        'FESTIVE_E2_CAMPAIGN_START_AT': festive_start_at,
        'FESTIVE_E2_CAMPAIGN_END_AT': festive_end_at,
        'FESTIVE_E2_PASS_HOURS': _env_positive_number(
            environ, 'FESTIVE_E2_PASS_HOURS', 24, integer=True
        ),
        'FESTIVE_E2_PASS_AMOUNT': 2.0,
        'FESTIVE_E2_FUNDER_USERNAME': str(
            environ.get('FESTIVE_E2_FUNDER_USERNAME') or 'root'
        ).strip(),
        'CASH_WITHDRAWALS_VERIFIED': cash_withdrawals_verified,
    }


def build_hybrid_config(environ=None):
    """Build the disabled-by-default Hybrid MVP feature configuration."""
    environ = os.environ if environ is None else environ
    master = _env_bool(environ, 'HYBRID_ENABLED', default=False)
    profile = _env_bool(environ, 'HYBRID_PROFILE_ENABLED', default=False)
    matching = _env_bool(environ, 'HYBRID_MATCHING_ENABLED', default=False)
    matching_shadow = _env_bool(
        environ, 'HYBRID_MATCHING_SHADOW_ENABLED', default=False
    )
    chat = _env_bool(environ, 'HYBRID_CHAT_ENABLED', default=False)
    bracket_discovery = _env_bool(
        environ, 'HYBRID_BRACKET_DISCOVERY_ENABLED', default=False
    )
    payments = _env_bool(environ, 'HYBRID_PAYMENTS_ENABLED', default=False)
    relationship = _env_bool(
        environ, 'HYBRID_RELATIONSHIP_ENABLED', default=False
    )
    children = {
        'HYBRID_PROFILE_ENABLED': profile,
        'HYBRID_MATCHING_ENABLED': matching,
        'HYBRID_MATCHING_SHADOW_ENABLED': matching_shadow,
        'HYBRID_CHAT_ENABLED': chat,
        'HYBRID_BRACKET_DISCOVERY_ENABLED': bracket_discovery,
        'HYBRID_PAYMENTS_ENABLED': payments,
        'HYBRID_RELATIONSHIP_ENABLED': relationship,
    }
    enabled_children = [name for name, enabled in children.items() if enabled]
    if enabled_children and not master:
        raise RuntimeError(
            'HYBRID_ENABLED is required when enabling: '
            + ', '.join(enabled_children)
        )
    if relationship:
        raise RuntimeError('HYBRID_RELATIONSHIP_ENABLED is unavailable in the MVP')
    if payments:
        raise RuntimeError('HYBRID_PAYMENTS_ENABLED requires post-pilot approval')
    if matching_shadow and not profile:
        raise RuntimeError(
            'HYBRID_PROFILE_ENABLED is required for Hybrid matching shadow mode'
        )
    if matching and not profile:
        raise RuntimeError(
            'HYBRID_PROFILE_ENABLED is required for live Hybrid matching'
        )
    if chat and not profile:
        raise RuntimeError(
            'HYBRID_PROFILE_ENABLED is required for Q-messànger chat'
        )
    if bracket_discovery and not profile:
        raise RuntimeError(
            'HYBRID_PROFILE_ENABLED is required for open-bracket discovery'
        )
    if matching and matching_shadow:
        raise RuntimeError(
            'Choose either HYBRID_MATCHING_ENABLED or '
            'HYBRID_MATCHING_SHADOW_ENABLED, not both'
        )
    return {
        'HYBRID_ENABLED': master,
        'HYBRID_MATCHING_TIMEOUT_MS': 250,
        **children,
    }


def build_openwa_scaffold_config(environ=None):
    """Describe the future openWA boundary without activating an integration.

    V3-0908 is documentation and scaffolding only.  Keeping this validation in
    startup configuration prevents an environment variable from accidentally
    turning the placeholder into a live WhatsApp channel.
    """
    environ = os.environ if environ is None else environ
    # Each enabled channel is independently opt-in. This prevents an unrelated
    # WhatsApp feature from becoming live merely because verification is on.
    registration_codes = _env_bool(
        environ, 'OPENWA_REGISTRATION_CODES_ENABLED', default=False
    )
    tournament_broadcasts = _env_bool(
        environ, 'OPENWA_TOURNAMENT_BROADCASTS_ENABLED', default=False
    )
    wallet_notifications = _env_bool(
        environ, 'OPENWA_WALLET_NOTIFICATIONS_ENABLED', default=False
    )
    master = _env_bool(environ, 'OPENWA_ENABLED', default=False)
    children = {
        'OPENWA_SUPPORT_ENABLED': _env_bool(
            environ, 'OPENWA_SUPPORT_ENABLED', default=False
        ),
        'OPENWA_ALERTS_ENABLED': _env_bool(
            environ, 'OPENWA_ALERTS_ENABLED', default=False
        ),
        'OPENWA_FEEDBACK_ENABLED': _env_bool(
            environ, 'OPENWA_FEEDBACK_ENABLED', default=False
        ),
        'OPENWA_MESSAGING_ENABLED': _env_bool(
            environ, 'OPENWA_MESSAGING_ENABLED', default=False
        ),
    }
    enabled_children = [name for name, enabled in children.items() if enabled]
    if enabled_children and not master:
        raise RuntimeError(
            'OPENWA_ENABLED is required when enabling: '
            + ', '.join(enabled_children)
        )
    if master:
        raise RuntimeError(
            'OPENWA_ENABLED controls other OpenWA functions and must remain false; '
            'registration codes use OPENWA_REGISTRATION_CODES_ENABLED'
        )
    return {
        'OPENWA_ENABLED': False,
        'OPENWA_IMPLEMENTATION_STATUS': 'registration_codes_only' if registration_codes else 'scaffold_only',
        'OPENWA_REGISTRATION_CODES_ENABLED': registration_codes,
        'OPENWA_TOURNAMENT_BROADCASTS_ENABLED': tournament_broadcasts,
        'OPENWA_LIVE_STATUS_ENABLED': _env_bool(environ, 'OPENWA_LIVE_STATUS_ENABLED', default=False),
        'OPENWA_LIVE_STATUS_RECIPIENTS': environ.get('OPENWA_LIVE_STATUS_RECIPIENTS', ''),
        'OPENWA_WALLET_NOTIFICATIONS_ENABLED': wallet_notifications,
        'OPENWA_BROADCAST_GROUP_ID': environ.get('OPENWA_BROADCAST_GROUP_ID', ''),
        'PUBLIC_APP_URL': environ.get('PUBLIC_APP_URL', '').rstrip('/'),
        'TIKTOK_LIVE_URL': environ.get('TIKTOK_LIVE_URL', '').strip(),
        'UMSHOVA_MEMBERSHIP_FORM_URL': str(environ.get(
            'UMSHOVA_MEMBERSHIP_FORM_URL',
            'https://forms.gle/yuxQBCETYpkawwUKA',
        )).strip(),
        'UMSHOVA_WHATSAPP_GROUP_INVITE_URL': str(environ.get(
            'UMSHOVA_WHATSAPP_GROUP_INVITE_URL',
            'https://chat.whatsapp.com/KoRECiiWoSk2ERhTerg8fl',
        )).strip(),
        'OPENWA_API_URL': environ.get('OPENWA_API_URL', ''),
        'OPENWA_API_KEY': environ.get('OPENWA_API_KEY', ''),
        'OPENWA_API_MODE': environ.get('OPENWA_API_MODE', 'multi_session'),
        'OPENWA_SESSION_ID': environ.get('OPENWA_SESSION_ID', ''),
        'OPENWA_API_VERSION': environ.get('OPENWA_API_VERSION', 'v5'),
        'OPENWA_TIMEOUT': environ.get('OPENWA_TIMEOUT', '10'),
        'SMTP_HOST': environ.get('SMTP_HOST', ''),
        'SMTP_PORT': environ.get('SMTP_PORT', '587'),
        'SMTP_USERNAME': environ.get('SMTP_USERNAME', ''),
        'SMTP_PASSWORD': environ.get('SMTP_PASSWORD', ''),
        'SMTP_FROM': environ.get('SMTP_FROM', ''),
        'SMTP_USE_TLS': environ.get('SMTP_USE_TLS', 'true'),
        'SMTP_USE_SSL': environ.get('SMTP_USE_SSL', 'false'),
        'SMTP_TIMEOUT': environ.get('SMTP_TIMEOUT', '10'),
        **children,
    }


def _env_positive_number(environ, key, default, *, integer=False):
    raw = environ.get(key, default)
    try:
        value = int(raw) if integer else float(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f'{key} must be a positive number') from exc
    if value <= 0:
        raise RuntimeError(f'{key} must be a positive number')
    return value


def _env_datetime(environ, key, default):
    """Parse an ISO-8601 campaign timestamp and store it as naive UTC."""
    raw = str(environ.get(key) or default).strip()
    try:
        parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError as exc:
        raise RuntimeError(f'{key} must be an ISO-8601 date and time') from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def build_pricing_config(environ=None):
    """Build the configurable, default-off paid-plan purchase settings."""
    environ = os.environ if environ is None else environ
    master = _env_bool(environ, 'PRICING_ENABLED', default=False)
    children = {
        'PRICING_HYBRID_ENABLED': _env_bool(
            environ, 'PRICING_HYBRID_ENABLED', default=False
        ),
        'PRICING_HYBRID_PLUS_ENABLED': _env_bool(
            environ, 'PRICING_HYBRID_PLUS_ENABLED', default=False
        ),
        'PRICING_PREMIUM_ENABLED': _env_bool(
            environ, 'PRICING_PREMIUM_ENABLED', default=False
        ),
    }
    enabled_children = [name for name, enabled in children.items() if enabled]
    if enabled_children and not master:
        raise RuntimeError(
            'PRICING_ENABLED is required when enabling: '
            + ', '.join(enabled_children)
        )
    if children['PRICING_PREMIUM_ENABLED']:
        raise RuntimeError(
            'PRICING_PREMIUM_ENABLED requires the approved live openWA adapter'
        )
    return {
        'PRICING_ENABLED': master,
        **children,
        'PRICING_HYBRID_PRICE': _env_positive_number(
            environ, 'PRICING_HYBRID_PRICE', 20
        ),
        'PRICING_HYBRID_PLUS_PRICE': _env_positive_number(
            environ, 'PRICING_HYBRID_PLUS_PRICE', 40
        ),
        'PRICING_PREMIUM_PRICE': _env_positive_number(
            environ, 'PRICING_PREMIUM_PRICE', 60
        ),
        'PRICING_HYBRID_DURATION_DAYS': _env_positive_number(
            environ, 'PRICING_HYBRID_DURATION_DAYS', 7, integer=True
        ),
        'PRICING_HYBRID_PLUS_DURATION_DAYS': _env_positive_number(
            environ, 'PRICING_HYBRID_PLUS_DURATION_DAYS', 7, integer=True
        ),
        'PRICING_PREMIUM_DURATION_DAYS': _env_positive_number(
            environ, 'PRICING_PREMIUM_DURATION_DAYS', 7, integer=True
        ),
    }


def _split_origins(raw_value):
    """Return a normalized, de-duplicated Socket.IO origin allowlist."""
    origins = []
    for value in str(raw_value or '').split(','):
        origin = value.strip().rstrip('/')
        if origin and origin not in origins:
            origins.append(origin)
    return origins


def _split_env_list(raw_value):
    """Return a normalized, de-duplicated comma-separated setting."""
    values = []
    for value in str(raw_value or '').split(','):
        normalized = value.strip()
        if normalized and normalized not in values:
            values.append(normalized)
    return values


def build_runtime_security_config(environ=None):
    """Build and validate security-sensitive runtime configuration.

    Local development receives a process-local session secret when one is not
    supplied. Non-local environments fail closed instead of silently using a
    committed/default secret, wildcard origins, an implicit Redis endpoint, or
    an unverified live payment callback.
    """
    environ = os.environ if environ is None else environ
    environment = str(
        environ.get('APP_ENV')
        or environ.get('FLASK_ENV')
        or environ.get('ENV')
        or 'development'
    ).strip().lower()
    is_local = environment in LOCAL_ENVIRONMENTS

    try:
        app_port = int(str(environ.get('APP_PORT') or '5010').strip())
    except (TypeError, ValueError):
        raise RuntimeError('APP_PORT must be an integer between 1 and 65535')
    if not 1 <= app_port <= 65535:
        raise RuntimeError('APP_PORT must be an integer between 1 and 65535')

    secret_key = str(environ.get('FLASK_SECRET_KEY') or '').strip()
    generated_secret = False
    if not secret_key:
        if not is_local:
            raise RuntimeError('FLASK_SECRET_KEY is required outside local development')
        secret_key = secrets.token_urlsafe(48)
        generated_secret = True

    default_origins = (
        'http://127.0.0.1:{0},http://localhost:{0}'.format(app_port)
        if is_local else ''
    )
    socketio_origins = _split_origins(
        environ.get('SOCKETIO_ALLOWED_ORIGINS', default_origins)
    )
    if not socketio_origins:
        raise RuntimeError('SOCKETIO_ALLOWED_ORIGINS must contain at least one origin')
    if '*' in socketio_origins:
        raise RuntimeError('Wildcard Socket.IO origins are not allowed')

    request_security_mode = str(
        environ.get('REQUEST_SECURITY_MODE') or 'monitor'
    ).strip().lower()
    if request_security_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'REQUEST_SECURITY_MODE must be one of: off, monitor, enforce'
        )
    request_security_origins = _split_origins(
        environ.get('REQUEST_SECURITY_TRUSTED_ORIGINS', ','.join(socketio_origins))
    )
    if '*' in request_security_origins:
        raise RuntimeError('Wildcard request-security origins are not allowed')
    if request_security_mode != 'off' and not request_security_origins:
        raise RuntimeError(
            'REQUEST_SECURITY_TRUSTED_ORIGINS must contain at least one origin '
            'when request security is enabled'
        )
    additional_machine_endpoints = _split_env_list(
        environ.get('REQUEST_SECURITY_ADDITIONAL_MACHINE_ENDPOINTS', '')
    )
    if any('*' in endpoint for endpoint in additional_machine_endpoints):
        raise RuntimeError(
            'REQUEST_SECURITY_ADDITIONAL_MACHINE_ENDPOINTS does not allow wildcards'
        )

    cookie_security_mode = str(
        environ.get('SESSION_COOKIE_SECURITY_MODE') or 'pilot'
    ).strip().lower()
    if cookie_security_mode not in {'off', 'pilot', 'enforce'}:
        raise RuntimeError(
            'SESSION_COOKIE_SECURITY_MODE must be one of: off, pilot, enforce'
        )
    cookie_samesite = str(
        environ.get('SESSION_COOKIE_SAMESITE') or 'Lax'
    ).strip().title()
    try:
        session_lifetime_days = int(str(environ.get('AUTH_SESSION_LIFETIME_DAYS', '30')).strip())
    except (TypeError, ValueError):
        raise RuntimeError('AUTH_SESSION_LIFETIME_DAYS must be an integer between 1 and 365')
    if not 1 <= session_lifetime_days <= 365:
        raise RuntimeError('AUTH_SESSION_LIFETIME_DAYS must be between 1 and 365')
    if cookie_samesite not in {'Lax', 'Strict'}:
        raise RuntimeError('SESSION_COOKIE_SAMESITE must be Lax or Strict')
    if cookie_security_mode == 'off':
        cookie_secure = False
        effective_samesite = None
    elif cookie_security_mode == 'enforce':
        cookie_secure = True
        effective_samesite = cookie_samesite
    else:
        cookie_secure = _env_bool(
            environ, 'SESSION_COOKIE_SECURE', default=not is_local
        )
        effective_samesite = cookie_samesite

    csrf_security_mode = str(
        environ.get('CSRF_SECURITY_MODE') or 'monitor'
    ).strip().lower()
    if csrf_security_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError('CSRF_SECURITY_MODE must be one of: off, monitor, enforce')
    csrf_exempt_endpoints = _split_env_list(
        environ.get('CSRF_ADDITIONAL_EXEMPT_ENDPOINTS', '')
    )
    if any('*' in endpoint for endpoint in csrf_exempt_endpoints):
        raise RuntimeError('CSRF_ADDITIONAL_EXEMPT_ENDPOINTS does not allow wildcards')
    csrf_time_limit_seconds = _env_positive_number(
        environ, 'CSRF_TOKEN_TIME_LIMIT_SECONDS', 3600, integer=True
    )

    session_rotation_mode = str(
        environ.get('SESSION_ROTATION_MODE') or 'monitor'
    ).strip().lower()
    if session_rotation_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'SESSION_ROTATION_MODE must be one of: off, monitor, enforce'
        )

    rate_limit_mode = str(
        environ.get('RATE_LIMIT_MODE') or 'monitor'
    ).strip().lower()
    if rate_limit_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError('RATE_LIMIT_MODE must be one of: off, monitor, enforce')
    rate_limit_storage = str(
        environ.get('RATE_LIMIT_STORAGE') or ('memory' if is_local else 'redis')
    ).strip().lower()
    if rate_limit_storage not in {'memory', 'redis'}:
        raise RuntimeError('RATE_LIMIT_STORAGE must be one of: memory, redis')
    if not is_local and rate_limit_mode != 'off' and rate_limit_storage != 'redis':
        raise RuntimeError(
            'RATE_LIMIT_STORAGE=redis is required outside local development '
            'when rate limiting is enabled'
        )

    rate_limit_defaults = {
        'LOGIN_IP': (20, 300),
        'LOGIN_ACCOUNT': (8, 300),
        'PAYMENT': (30, 60),
        'PAYMENT_CALLBACK': (120, 60),
        'PAYMENT_CALLBACK': (120, 60),
        'ADMIN': (240, 60),
        'UPLOAD': (12, 300),
        'CSP_REPORT': (120, 60),
        'SOCKET_CONNECT': (120, 60),
        'SOCKET_EVENT': (240, 60),
    }
    rate_limit_policies = {}
    for policy_name, (default_attempts, default_window) in rate_limit_defaults.items():
        rate_limit_policies[policy_name.lower()] = {
            'attempts': _env_positive_number(
                environ,
                f'RATE_LIMIT_{policy_name}_ATTEMPTS',
                default_attempts,
                integer=True,
            ),
            'window_seconds': _env_positive_number(
                environ,
                f'RATE_LIMIT_{policy_name}_WINDOW_SECONDS',
                default_window,
                integer=True,
            ),
        }

    security_audit_mode = str(
        environ.get('SECURITY_AUDIT_MODE') or 'monitor'
    ).strip().lower()
    if security_audit_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'SECURITY_AUDIT_MODE must be one of: off, monitor, enforce'
        )
    security_audit_file = str(
        environ.get('SECURITY_AUDIT_FILE')
        or os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            'logs',
            'security_audit.jsonl',
        )
    ).strip()
    if not security_audit_file:
        raise RuntimeError('SECURITY_AUDIT_FILE must not be empty')
    if not os.path.isabs(security_audit_file):
        security_audit_file = os.path.abspath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), security_audit_file
        ))
    security_audit_max_bytes = _env_positive_number(
        environ, 'SECURITY_AUDIT_MAX_BYTES', 5 * 1024 * 1024, integer=True
    )
    security_audit_backup_count = _env_positive_number(
        environ, 'SECURITY_AUDIT_BACKUP_COUNT', 7, integer=True
    )
    security_audit_retention_days = _env_positive_number(
        environ, 'SECURITY_AUDIT_RETENTION_DAYS', 30, integer=True
    )

    browser_headers_mode = str(
        environ.get('BROWSER_SECURITY_HEADERS_MODE') or 'pilot'
    ).strip().lower()
    if browser_headers_mode not in {'off', 'pilot', 'enforce'}:
        raise RuntimeError(
            'BROWSER_SECURITY_HEADERS_MODE must be one of: off, pilot, enforce'
        )
    csp_security_mode = str(
        environ.get('CSP_SECURITY_MODE') or 'monitor'
    ).strip().lower()
    if csp_security_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'CSP_SECURITY_MODE must be one of: off, monitor, enforce'
        )
    browser_hsts_max_age_seconds = _env_positive_number(
        environ, 'BROWSER_HSTS_MAX_AGE_SECONDS', 31536000, integer=True
    )
    csp_max_report_bytes = _env_positive_number(
        environ, 'CSP_MAX_REPORT_BYTES', 16384, integer=True
    )

    redis_game_state_security_mode = str(
        environ.get('REDIS_GAME_STATE_SECURITY_MODE') or 'monitor'
    ).strip().lower()
    if redis_game_state_security_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'REDIS_GAME_STATE_SECURITY_MODE must be one of: off, monitor, enforce'
        )
    redis_game_state_ttl_seconds = _env_positive_number(
        environ, 'REDIS_GAME_STATE_TTL_SECONDS', 86400, integer=True
    )
    redis_game_state_max_bytes = _env_positive_number(
        environ, 'REDIS_GAME_STATE_MAX_BYTES', 262144, integer=True
    )

    redis_url = str(environ.get('REDIS_URL') or '').strip()
    if not redis_url:
        if not is_local:
            raise RuntimeError('REDIS_URL is required outside local development')
        redis_url = 'redis://127.0.0.1:6379/0'

    payment_mock_mode = _env_bool(environ, 'MOJAPOS_MOCK_MODE', default=False)
    real_money_enabled = _env_bool(environ, 'REAL_MONEY_ENABLED', default=False)
    verify_webhooks = _env_bool(
        environ, 'MOJAPOS_VERIFY_WEBHOOK_SIGNATURE', default=False
    )
    webhook_secret = str(environ.get('MOJAPOS_WEBHOOK_SECRET') or '').strip()
    payment_reconciliation_mode = str(
        environ.get('MOJAPOS_WEBHOOK_RECONCILIATION_MODE') or 'monitor'
    ).strip().lower()
    if payment_reconciliation_mode not in {'off', 'monitor', 'enforce'}:
        raise RuntimeError(
            'MOJAPOS_WEBHOOK_RECONCILIATION_MODE must be one of: '
            'off, monitor, enforce'
        )
    expected_payment_environment = str(
        environ.get('MOJAPOS_EXPECTED_ENVIRONMENT')
        or ('SANDBOX' if is_local else 'LIVE')
    ).strip().upper()
    if expected_payment_environment not in {'SANDBOX', 'LIVE'}:
        raise RuntimeError(
            'MOJAPOS_EXPECTED_ENVIRONMENT must be SANDBOX or LIVE'
        )
    expected_payment_currency = str(
        environ.get('MOJAPOS_EXPECTED_CURRENCY') or 'SZL'
    ).strip().upper()
    if expected_payment_currency != 'SZL':
        raise RuntimeError('MOJAPOS_EXPECTED_CURRENCY must be SZL in Version 3')
    payment_webhook_max_bytes = _env_positive_number(
        environ, 'MOJAPOS_WEBHOOK_MAX_BYTES', 32768, integer=True
    )
    if real_money_enabled:
        if is_local or payment_mock_mode or expected_payment_environment != 'LIVE':
            raise RuntimeError('Real money requires non-local LIVE MojaPOS with mock mode off')
        if any(_env_bool(environ, key, default=False) for key in (
            'PILOT_MODE', 'PILOT_CREDITS_ENABLED', 'TOURNAMENT_TEST_BOTS_ENABLED',
        )):
            raise RuntimeError('Real money requires pilot credits and test bots to be disabled')
        if csrf_security_mode != 'enforce' or rate_limit_mode != 'enforce' or not cookie_secure:
            raise RuntimeError('Real money requires enforced CSRF, rate limits and secure cookies')
        if not str(environ.get('MOJAPOS_API_KEY') or '').strip():
            raise RuntimeError('Real money requires a MojaPOS API key')
    if real_money_enabled or (not is_local and (not payment_mock_mode)):
        if not verify_webhooks:
            raise RuntimeError(
                'MOJAPOS_VERIFY_WEBHOOK_SIGNATURE must be enabled for live payments'
            )
        if not webhook_secret:
            raise RuntimeError(
                'MOJAPOS_WEBHOOK_SECRET is required when live webhook verification is enabled'
            )

    return {
        'APP_ENV': environment,
        'APP_PORT': app_port,
        'IS_LOCAL_ENVIRONMENT': is_local,
        'SECRET_KEY': secret_key,
        'SESSION_SECRET_GENERATED': generated_secret,
        'SOCKETIO_ALLOWED_ORIGINS': socketio_origins,
        'REDIS_URL': redis_url,
        'REDIS_GAME_STATE_SECURITY_MODE': redis_game_state_security_mode,
        'REDIS_GAME_STATE_TTL_SECONDS': redis_game_state_ttl_seconds,
        'REDIS_GAME_STATE_MAX_BYTES': redis_game_state_max_bytes,
        'MOJAPOS_WEBHOOK_RECONCILIATION_MODE': payment_reconciliation_mode,
        'TREASURY_ENABLED': _env_bool(environ, 'TREASURY_ENABLED', default=False),
        'TREASURY_FUNDING_PHONE': environ.get('TREASURY_FUNDING_PHONE', ''),
        'TREASURY_ADMIN_IDS': environ.get('TREASURY_ADMIN_IDS', ''),
        'REAL_MONEY_ENABLED': real_money_enabled,
        'WALLET_TOPUP_DAILY_LIMIT': _env_positive_number(
            environ, 'WALLET_TOPUP_DAILY_LIMIT', 50, integer=True,
        ),
        'WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT': _env_positive_number(
            environ, 'WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT', 25, integer=True,
        ),
        'MOJAPOS_EXPECTED_ENVIRONMENT': expected_payment_environment,
        'MOJAPOS_EXPECTED_CURRENCY': expected_payment_currency,
        'MOJAPOS_WEBHOOK_MAX_BYTES': payment_webhook_max_bytes,
        'REQUEST_SECURITY_MODE': request_security_mode,
        'REQUEST_SECURITY_TRUSTED_ORIGINS': request_security_origins,
        'REQUEST_SECURITY_CHECK_FETCH_METADATA': _env_bool(
            environ, 'REQUEST_SECURITY_CHECK_FETCH_METADATA', default=True
        ),
        'REQUEST_SECURITY_CHECK_ORIGIN': _env_bool(
            environ, 'REQUEST_SECURITY_CHECK_ORIGIN', default=True
        ),
        'REQUEST_SECURITY_DETECT_CLI_CLIENTS': _env_bool(
            environ, 'REQUEST_SECURITY_DETECT_CLI_CLIENTS', default=True
        ),
        'REQUEST_SECURITY_ALLOW_SAME_SITE': _env_bool(
            environ, 'REQUEST_SECURITY_ALLOW_SAME_SITE', default=False
        ),
        'REQUEST_SECURITY_ADDITIONAL_MACHINE_ENDPOINTS': additional_machine_endpoints,
        'SESSION_COOKIE_SECURITY_MODE': cookie_security_mode,
        'SESSION_COOKIE_HTTPONLY': True,
        'SESSION_COOKIE_SECURE': cookie_secure,
        'SESSION_COOKIE_SAMESITE': effective_samesite,
        'SESSION_COOKIE_DOMAIN': None,
        'AUTH_SESSION_LIFETIME_DAYS': session_lifetime_days,
        'PERMANENT_SESSION_LIFETIME': timedelta(days=session_lifetime_days),
        'SESSION_REFRESH_EACH_REQUEST': True,
        'CSRF_SECURITY_MODE': csrf_security_mode,
        'CSRF_TOKEN_TIME_LIMIT_SECONDS': csrf_time_limit_seconds,
        'CSRF_ADDITIONAL_EXEMPT_ENDPOINTS': csrf_exempt_endpoints,
        # FlaskForm must not enforce independently while this layer is in
        # monitor mode. The security package performs the mode-aware check.
        'WTF_CSRF_ENABLED': csrf_security_mode == 'enforce',
        'WTF_CSRF_CHECK_DEFAULT': False,
        'WTF_CSRF_TIME_LIMIT': csrf_time_limit_seconds,
        'SESSION_ROTATION_MODE': session_rotation_mode,
        'RATE_LIMIT_MODE': rate_limit_mode,
        'RATE_LIMIT_STORAGE': rate_limit_storage,
        'RATE_LIMIT_POLICIES': rate_limit_policies,
        'SECURITY_AUDIT_MODE': security_audit_mode,
        'SECURITY_AUDIT_FILE': security_audit_file,
        'SECURITY_AUDIT_MAX_BYTES': security_audit_max_bytes,
        'SECURITY_AUDIT_BACKUP_COUNT': security_audit_backup_count,
        'SECURITY_AUDIT_RETENTION_DAYS': security_audit_retention_days,
        'BROWSER_SECURITY_HEADERS_MODE': browser_headers_mode,
        'BROWSER_X_FRAME_OPTIONS_ENABLED': _env_bool(
            environ, 'BROWSER_X_FRAME_OPTIONS_ENABLED', default=True
        ),
        'BROWSER_X_CONTENT_TYPE_OPTIONS_ENABLED': _env_bool(
            environ, 'BROWSER_X_CONTENT_TYPE_OPTIONS_ENABLED', default=True
        ),
        'BROWSER_REFERRER_POLICY_ENABLED': _env_bool(
            environ, 'BROWSER_REFERRER_POLICY_ENABLED', default=True
        ),
        'BROWSER_PERMISSIONS_POLICY_ENABLED': _env_bool(
            environ, 'BROWSER_PERMISSIONS_POLICY_ENABLED', default=True
        ),
        'BROWSER_HSTS_ENABLED': _env_bool(
            environ, 'BROWSER_HSTS_ENABLED', default=True
        ),
        'BROWSER_HSTS_MAX_AGE_SECONDS': browser_hsts_max_age_seconds,
        'BROWSER_HSTS_INCLUDE_SUBDOMAINS': _env_bool(
            environ, 'BROWSER_HSTS_INCLUDE_SUBDOMAINS', default=False
        ),
        'CSP_SECURITY_MODE': csp_security_mode,
        'CSP_REPORTING_ENABLED': _env_bool(
            environ, 'CSP_REPORTING_ENABLED', default=True
        ),
        'CSP_MAX_REPORT_BYTES': csp_max_report_bytes,
        # The current MVP templates contain reviewed inline scripts/styles.
        # These switches make their later nonce/style extraction independently
        # testable without weakening the rest of the policy.
        'CSP_ALLOW_INLINE_SCRIPTS': _env_bool(
            environ, 'CSP_ALLOW_INLINE_SCRIPTS', default=True
        ),
        'CSP_ALLOW_INLINE_STYLES': _env_bool(
            environ, 'CSP_ALLOW_INLINE_STYLES', default=True
        ),
    }

class GameConfig:
    """Core game configuration"""
    
    # User account / KYC uploads
    UPLOAD_FOLDER = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'instance', 'uploads'
    )
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB max upload
    ALLOWED_UPLOAD_EXTENSIONS = {'png', 'jpg', 'jpeg', 'pdf'}
    
    # Registered-user promotional credits (Version 3 pilot wallet).
    PROMOTIONAL_CREDIT_REGISTRATION_AMOUNT = 50.0
    PROMOTIONAL_CREDIT_ACCOUNT_CLAIM_AMOUNT = 50.0
    PROMOTIONAL_CREDIT_DURATION_DAYS = 30

    # Guest/in-memory practice settings. These remain separate from the
    # registered user's promotional-credit wallet.
    FREE_CASH_MIN = 1000
    FREE_CASH_MAX = 2000
    FREE_CASH_DURATION_HOURS = 24
    FREE_CASH_TARGET_MIN = 8000
    FREE_CASH_TARGET_MAX = 12000
    
    # Game settings
    DEFAULT_CARD_COUNT = 6
    ALLOWED_CARD_COUNTS = [6, 8, 10]
    
    # Opponent types
    OPPONENT_AI = 'ai'
    OPPONENT_HUMAN = 'human'
    
    # Bet types
    BET_TYPE_REAL = 'real'
    BET_TYPE_FAKE = 'fake'
    
    # Session status
    SESSION_ACTIVE = 'active'
    SESSION_COMPLETED = 'completed'
    SESSION_CANCELLED = 'cancelled'
    
    @staticmethod
    def get_random_free_cash():
        """Generate random free cash amount within configured range"""
        return random.randint(GameConfig.FREE_CASH_MIN, GameConfig.FREE_CASH_MAX)
    
    @staticmethod
    def get_random_free_target():
        """Generate random target amount for free cash challenge"""
        return random.randint(GameConfig.FREE_CASH_TARGET_MIN, GameConfig.FREE_CASH_TARGET_MAX)
    
    @staticmethod
    def get_free_cash_expiry():
        """Get expiry duration for free cash"""
        return timedelta(hours=GameConfig.FREE_CASH_DURATION_HOURS)

    @staticmethod
    def get_registration_promotional_credit():
        """Return the fixed Version 3 registration-credit grant."""
        return float(GameConfig.PROMOTIONAL_CREDIT_REGISTRATION_AMOUNT)

    @staticmethod
    def get_promotional_credit_expiry():
        """Return the approved 30-day promotional-credit lifetime."""
        return timedelta(days=GameConfig.PROMOTIONAL_CREDIT_DURATION_DAYS)


class DatabaseConfig:
    """Database configuration"""
    DATABASE_PATH = 'dealuxe_game.db'
    ECHO_SQL = False  # Set to True for debugging


class PaymentConfig:
    """MojaPOS payment gateway configuration.

    Values may come from class defaults or environment variables. The
    downstream `MojaPOSService` reads these through Flask's app config, so
    `app.config.from_object(PaymentConfig)` (or an equivalent mapping) is
    expected at startup.
    """

    # MojaPOS API base URL. Use the sandbox endpoint in development.
    MOJAPOS_API_URL = os.environ.get(
        'MOJAPOS_API_URL',
        'https://sandbox.mojapos.com/v1'
    )

    # MojaPOS credentials (keep out of source control in production).
    MOJAPOS_API_KEY = os.environ.get('MOJAPOS_API_KEY', '')
    MOJAPOS_MERCHANT_ID = os.environ.get('MOJAPOS_MERCHANT_ID', '')
    MOJAPOS_SECRET_KEY = os.environ.get('MOJAPOS_SECRET_KEY', '')

    # Publicly reachable callback URL (must be HTTPS in production).
    MOJAPOS_CALLBACK_URL = os.environ.get(
        'MOJAPOS_CALLBACK_URL',
        'https://dealuxe.games/api/payment/callback'
    )

    # Shared secret used to verify inbound MojaPOS callback signatures.
    MOJAPOS_WEBHOOK_SECRET = os.environ.get('MOJAPOS_WEBHOOK_SECRET', '')

    # Verify X-Platform-Signature over the raw body using MOJAPOS_WEBHOOK_SECRET.
    # Required when running live payments.
    MOJAPOS_VERIFY_WEBHOOK_SIGNATURE = os.environ.get(
        'MOJAPOS_VERIFY_WEBHOOK_SIGNATURE', 'false'
    ).lower() in ('1', 'true', 'yes', 'on')

    # Local-debit mock path toggle. REAL by default: mock mode only runs when
    # this is EXPLICITLY set to true (e.g. MOJAPOS_MOCK_MODE=true). Any unset /
    # false value (or a VPS that cannot read .env) goes straight to the gateway.
    MOJAPOS_MOCK_MODE = os.environ.get('MOJAPOS_MOCK_MODE', 'false').lower() in (
        '1', 'true', 'yes', 'on'
    )


class LogConfig:
    """Backend print-log capture settings (viewable in the admin dashboard)."""
    LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
    PRINT_LOG_FILE = os.path.join(LOG_DIR, 'print_logs.txt')
    PRINT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB cap; file is truncated when exceeded
