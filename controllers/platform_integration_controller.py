"""External platform shell, authentication and capability boundary."""
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import hmac
import secrets
import time

from flask import (
    Blueprint, abort, current_app, jsonify, redirect, render_template, request, send_from_directory, session,
)
from sqlalchemy import case

from database import (
    AccountDeletionRequest, ExternalAuthChallenge, ExternalIdentity,
    GameRoom, Tournament, TournamentBracket, TournamentMatch,
    TournamentParticipant, User, db,
)
from security import csrf_exempt_endpoint, machine_client_endpoint
from security.rate_limit import rate_limit_category
from security.session_security import establish_authenticated_session
from services.account_deletion_service import request_account_deletion
from services.facebook_instant_service import (
    authenticate_or_register, facebook_capabilities, identity_for_player, identity_hash_key,
    issue_platform_session, issue_socket_ticket, link_existing_user,
    platform_session_for_token, socket_ticket_identity, verify_signed_request,
)


platform_integration_bp = Blueprint('platform_integration', __name__)
FACEBOOK_API_PREFIX = '/api/platform/facebook'
STAGING_TEST_APP_ID = 'umshova-staging-synthetic'
RESTRICTED_FACEBOOK_PATHS = (
    '/api/payment', '/api/wallet', '/account/wallet', '/account/topup',
    '/account/withdraw', '/api/pricing/purchase', '/api/tournaments/create',
)


def _facebook_enabled():
    return bool(current_app.config.get('FACEBOOK_INSTANT_GAMES_ENABLED'))


def _cors(response):
    origin = request.headers.get('Origin', '').rstrip('/')
    if origin and origin in current_app.config.get('FACEBOOK_ALLOWED_ORIGINS', ()):
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Access-Control-Allow-Headers'] = 'Authorization, Content-Type, X-CSRFToken'
        response.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        response.vary.add('Origin')
    return response


def _facebook_gameplay_enabled():
    return bool(
        current_app.config.get('FACEBOOK_CROSSPLAY_ENABLED')
        and current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED')
    )


def _platform_bearer_context():
    """Resolve a revocable Facebook platform session without trusting cookies."""
    authorization = str(request.headers.get('Authorization') or '').strip()
    scheme, separator, token = authorization.partition(' ')
    if not separator or scheme.lower() != 'bearer' or not token.strip():
        return None, None
    platform_session = platform_session_for_token(token.strip())
    if platform_session is None:
        return None, None
    identity = db.session.get(ExternalIdentity, platform_session.external_identity_id)
    user = db.session.get(User, platform_session.user_id)
    if (
        identity is None or identity.status != 'linked'
        or identity.user_id != platform_session.user_id
        or user is None or not user.is_active
    ):
        return None, None
    platform_session.last_seen_at = datetime.utcnow()
    db.session.commit()
    return user, platform_session


def _platform_bearer_user():
    return _platform_bearer_context()[0]


def _is_facebook_free_tournament(tournament, *, include_completed=False):
    """Keep the first cross-play slice strictly outside every funded path."""
    return bool(
        tournament
        and tournament.tournament_type == 'standard'
        and (tournament.status in {'open', 'locked', 'in_progress'}
             or (include_completed and tournament.status == 'completed'))
        and not tournament.is_promotional
        and float(tournament.entry_fee or 0) == 0
        and float(tournament.prize_pool_amount or 0) == 0
        and tournament.prize_schedule is None
    )


def _facebook_tournament_payload(tournament, user_id):
    registered = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).count()
    participant = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user_id, status='registered'
    ).first()
    return {
        'id': tournament.id,
        'name': tournament.tournament_name,
        'type': tournament.tournament_type,
        'status': tournament.status,
        'card_count': tournament.card_count,
        'game_level': tournament.game_level,
        'turn_duration_seconds': tournament.turn_duration_seconds,
        'current_players': registered,
        'max_players': tournament.max_players,
        'players_needed': max(tournament.max_players - registered, 0),
        'joined': participant is not None,
        'entry_fee': 0,
        'cash_prizes': False,
        'assignment': _facebook_match_assignment(tournament, user_id),
    }


def _facebook_match_assignment(tournament, user_id):
    match = TournamentMatch.query.filter(
        TournamentMatch.tournament_id == tournament.id,
        db.or_(
            TournamentMatch.player1_id == user_id,
            TournamentMatch.player2_id == user_id,
        ),
        TournamentMatch.status.in_(['scheduled', 'pending', 'in_progress']),
    ).order_by(
        case((TournamentMatch.status == 'in_progress', 0), else_=1),
        TournamentMatch.id,
    ).first()
    if match is None:
        return None
    opponent_id = match.player2_id if match.player1_id == user_id else match.player1_id
    opponent = db.session.get(User, opponent_id)
    bracket = db.session.get(TournamentBracket, match.bracket_id)
    room = db.session.get(GameRoom, match.game_room_id) if match.game_room_id else None
    return {
        'match_id': match.id,
        'status': match.status,
        'round_name': bracket.round_name if bracket else 'Tournament match',
        'opponent': opponent.username if opponent else 'Opponent',
        'room_ready': room is not None,
    }


@platform_integration_bp.before_app_request
def enforce_external_platform_session():
    if session.get('auth_platform') != 'facebook':
        return None
    if int(session.get('platform_expires_at') or 0) <= int(time.time()):
        session.clear()
        return jsonify({'error': 'Facebook session expired', 'code': 'platform_session_expired'}), 401
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and request.path.startswith(RESTRICTED_FACEBOOK_PATHS):
        return jsonify({
            'error': 'This operation is not available in Facebook Instant Games',
            'code': 'platform_capability_restricted',
        }), 403
    if (
        request.method not in ('GET', 'HEAD', 'OPTIONS')
        and request.path.startswith('/api/tournaments/')
        and not current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED')
    ):
        return jsonify({
            'error': 'Facebook tournament gameplay is not enabled yet',
            'code': 'platform_gameplay_disabled',
        }), 403
    return None


@platform_integration_bp.get('/instant-games/facebook')
def facebook_instant_shell_redirect():
    # Keep relative bundle assets working both at the website and when the
    # contents are uploaded at the root of a Meta Instant Games bundle.
    return redirect('/instant-games/facebook/', code=308)


@platform_integration_bp.get('/instant-games/facebook/')
def facebook_instant_shell():
    bundle = Path(current_app.root_path) / 'instant_games' / 'facebook'
    if not _facebook_enabled():
        return send_from_directory(bundle, 'disabled.html'), 503
    return send_from_directory(bundle, 'index.html')


@platform_integration_bp.get('/instant-games/facebook/<path:filename>')
def facebook_instant_asset(filename):
    return send_from_directory(Path(current_app.root_path) / 'instant_games' / 'facebook', filename)


@platform_integration_bp.route(FACEBOOK_API_PREFIX + '/challenge', methods=['GET', 'OPTIONS'])
def facebook_challenge():
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_enabled():
        return jsonify({'error': 'Facebook integration is disabled'}), 503
    secret = current_app.config.get('FACEBOOK_APP_SECRET')
    if not secret:
        return _cors(jsonify({'error': 'Facebook authentication is not configured'})), 503
    try:
        identity_hash_key()
    except RuntimeError as exc:
        return _cors(jsonify({'error': str(exc)})), 503
    nonce = secrets.token_urlsafe(24)
    issued_at = int(time.time())
    max_age = int(current_app.config.get('FACEBOOK_AUTH_MAX_AGE_SECONDS', 300))
    db.session.add(ExternalAuthChallenge(
        provider='facebook',
        nonce_hash=hashlib.sha256(nonce.encode('utf-8')).hexdigest(),
        expires_at=datetime.utcnow() + timedelta(seconds=max_age),
    ))
    db.session.commit()
    signed_value = f'{nonce}.{issued_at}'
    signature = hmac.new(
        secret.encode('utf-8'), f'facebook-challenge:{signed_value}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    response = jsonify({
        'nonce': nonce,
        'challenge_token': f'{signed_value}.{signature}',
        'app_id': current_app.config['FACEBOOK_APP_ID'],
    })
    response.headers['Cache-Control'] = 'no-store'
    return _cors(response)


def _verified_player():
    data = request.get_json(silent=True) or {}
    try:
        nonce, issued, supplied = str(data.get('challenge_token') or '').split('.', 2)
        signed_value = f'{nonce}.{int(issued)}'
    except (TypeError, ValueError):
        raise ValueError('Facebook authentication challenge has expired')
    secret = current_app.config.get('FACEBOOK_APP_SECRET') or ''
    expected = hmac.new(
        secret.encode('utf-8'), f'facebook-challenge:{signed_value}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    max_age = int(current_app.config.get('FACEBOOK_AUTH_MAX_AGE_SECONDS', 300))
    if (
        not nonce or not hmac.compare_digest(supplied, expected)
        or int(issued) > int(time.time()) + 60
        or int(time.time()) - int(issued) > max_age
    ):
        raise ValueError('Facebook authentication challenge has expired')
    consumed = ExternalAuthChallenge.query.filter(
        ExternalAuthChallenge.provider == 'facebook',
        ExternalAuthChallenge.nonce_hash == hashlib.sha256(nonce.encode('utf-8')).hexdigest(),
        ExternalAuthChallenge.used_at.is_(None),
        ExternalAuthChallenge.expires_at > datetime.utcnow(),
    ).update({ExternalAuthChallenge.used_at: datetime.utcnow()}, synchronize_session=False)
    db.session.commit()
    if consumed != 1:
        raise ValueError('Facebook authentication challenge has expired')
    _, player_id = verify_signed_request(data.get('signed_request'), expected_nonce=nonce)
    return data, player_id


@platform_integration_bp.route(FACEBOOK_API_PREFIX + '/authenticate', methods=['POST', 'OPTIONS'])
@machine_client_endpoint
@csrf_exempt_endpoint
@rate_limit_category('login')
def facebook_authenticate():
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_enabled():
        return jsonify({'error': 'Facebook integration is disabled'}), 503
    try:
        data, player_id = _verified_player()
        user, identity, created = authenticate_or_register(
            player_id, username=data.get('username'),
            accepted_terms=data.get('accepted_terms') is True,
        )
    except RuntimeError as exc:
        return _cors(jsonify({'error': str(exc)})), 503
    except PermissionError as exc:
        return _cors(jsonify({'error': str(exc)})), 403
    except ValueError as exc:
        return _cors(jsonify({'error': str(exc)})), 400
    if user is None:
        return _cors(jsonify({
            'error': 'Choose a gaming username to create your uMshova account',
            'code': 'registration_required',
        })), 409
    establish_authenticated_session(user)
    session['auth_platform'] = 'facebook'
    session['external_identity_id'] = identity.id
    # Use epoch arithmetic directly. Calling timestamp() on a naive UTC
    # datetime interprets it as local time on some hosts and can expire the
    # session immediately in non-UTC deployments.
    session['platform_expires_at'] = int(time.time()) + (
        int(current_app.config.get('FACEBOOK_SESSION_LIFETIME_MINUTES', 60)) * 60
    )
    platform_token, platform_session = issue_platform_session(user, identity)
    response = jsonify({
        'authenticated': True, 'created': created,
        'user': {'id': user.id, 'username': user.username},
        'session_token': platform_token,
        'session_expires_at': platform_session.expires_at.isoformat() + 'Z',
        'capabilities': facebook_capabilities(),
    })
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response)


@platform_integration_bp.post(FACEBOOK_API_PREFIX + '/staging-test-authenticate')
@machine_client_endpoint
@csrf_exempt_endpoint
@rate_limit_category('login')
def facebook_staging_test_authenticate():
    """Authenticate a pre-provisioned synthetic identity on isolated staging."""
    if not (
        current_app.config.get('APP_ENV') == 'staging'
        and current_app.config.get('FACEBOOK_STAGING_TEST_ENABLED')
        and _facebook_enabled() and _facebook_gameplay_enabled()
        and not current_app.config.get('REAL_MONEY_ENABLED')
    ):
        return jsonify({'error': 'Staging test access is unavailable'}), 404
    code = (request.get_json(silent=True) or {}).get('access_code')
    if not isinstance(code, str) or not 32 <= len(code) <= 128:
        return jsonify({'error': 'Invalid test access code'}), 401
    identity = ExternalIdentity.query.filter_by(
        provider='facebook', provider_app_id=STAGING_TEST_APP_ID,
        provider_player_id_hash=hashlib.sha256(code.encode()).hexdigest(), status='linked',
    ).first()
    user = identity.user if identity else None
    if not user or not user.is_active or user.is_admin or user.password_hash or user.email:
        return jsonify({'error': 'Invalid test access code'}), 401
    token, platform_session = issue_platform_session(user, identity)
    response = jsonify({'authenticated': True, 'user': {'id': user.id, 'username': user.username},
                        'session_token': token, 'capabilities': facebook_capabilities()})
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@platform_integration_bp.route(FACEBOOK_API_PREFIX + '/tournaments', methods=['GET', 'OPTIONS'])
@machine_client_endpoint
def facebook_tournaments():
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_gameplay_enabled():
        return _cors(jsonify({
            'error': 'Facebook free-play tournaments are not enabled',
            'code': 'facebook_gameplay_disabled',
        })), 503
    user = _platform_bearer_user()
    if user is None:
        return _cors(jsonify({
            'error': 'Facebook session expired',
            'code': 'platform_session_expired',
        })), 401
    candidates = Tournament.query.filter(
        Tournament.status.in_(['open', 'locked', 'in_progress']),
        Tournament.tournament_type == 'standard',
        Tournament.is_promotional.is_(False),
        Tournament.entry_fee == 0,
        Tournament.prize_pool_amount == 0,
        Tournament.prize_schedule.is_(None),
    ).order_by(Tournament.created_at.desc()).limit(50).all()
    response = jsonify({
        'tournaments': [
            _facebook_tournament_payload(tournament, user.id)
            for tournament in candidates if _is_facebook_free_tournament(tournament)
        ],
        'capabilities': facebook_capabilities(),
    })
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response)


@platform_integration_bp.route(
    FACEBOOK_API_PREFIX + '/tournaments/<int:tournament_id>/join',
    methods=['POST', 'OPTIONS'],
)
@machine_client_endpoint
@csrf_exempt_endpoint
def facebook_join_tournament(tournament_id):
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_gameplay_enabled():
        return _cors(jsonify({
            'error': 'Facebook free-play tournaments are not enabled',
            'code': 'facebook_gameplay_disabled',
        })), 503
    user = _platform_bearer_user()
    if user is None:
        return _cors(jsonify({
            'error': 'Facebook session expired',
            'code': 'platform_session_expired',
        })), 401

    tournament = Tournament.query.filter_by(id=tournament_id).with_for_update().first()
    if not _is_facebook_free_tournament(tournament):
        return _cors(jsonify({
            'error': 'This tournament is not eligible for Facebook free play',
            'code': 'tournament_not_eligible',
        })), 404
    existing = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user.id,
    ).with_for_update().first()
    if existing is not None and existing.status == 'registered':
        response = jsonify({
            'joined': True,
            'already_joined': True,
            'tournament': _facebook_tournament_payload(tournament, user.id),
        })
        response.headers['Cache-Control'] = 'private, no-store'
        return _cors(response)
    if tournament.status != 'open':
        return _cors(jsonify({
            'error': 'This tournament is no longer open for joining',
            'code': 'tournament_not_open',
        })), 409

    registered = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).count()
    if registered >= tournament.max_players:
        return _cors(jsonify({
            'error': 'This tournament is full',
            'code': 'tournament_full',
        })), 409
    if existing is not None:
        from controllers.tournament_controller import _participant_removed_by_host
        if (existing.status != 'withdrawn' or existing.paid_amount
                or existing.payment_status not in ('completed', 'refunded', 'failed')
                or _participant_removed_by_host(tournament.id, user.id)):
            return _cors(jsonify({'error': 'Your prior tournament entry requires review'})), 409
        participant = existing
        participant.withdrew_at = None
        participant.lock_voted = False
        participant.registered_at = datetime.utcnow()
    else:
        participant = TournamentParticipant(tournament_id=tournament.id, user_id=user.id)
        db.session.add(participant)
    participant.status = 'registered'
    participant.payment_status = 'completed'
    participant.paid_amount = 0
    participant.payment_method = 'facebook_free'
    participant.payment_completed_at = datetime.utcnow()
    tournament.current_player_count = registered + 1
    db.session.flush()
    if registered + 1 >= tournament.max_players:
        from controllers.tournament_controller import _perform_tournament_lock
        locked, lock_error = _perform_tournament_lock(tournament)
        if not locked:
            db.session.rollback()
            return _cors(jsonify({
                'error': lock_error or 'The tournament bracket could not be created',
                'code': 'bracket_creation_failed',
            })), 409
    else:
        db.session.commit()
    response = jsonify({
        'joined': True,
        'already_joined': False,
        'tournament': _facebook_tournament_payload(tournament, user.id),
    })
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response), 201


@platform_integration_bp.route(
    FACEBOOK_API_PREFIX + '/tournaments/<int:tournament_id>/assignment',
    methods=['GET', 'OPTIONS'],
)
@machine_client_endpoint
def facebook_tournament_assignment(tournament_id):
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    user = _platform_bearer_user()
    if user is None:
        return _cors(jsonify({
            'error': 'Facebook session expired',
            'code': 'platform_session_expired',
        })), 401
    tournament = db.session.get(Tournament, tournament_id)
    participant = TournamentParticipant.query.filter_by(
        tournament_id=tournament_id, user_id=user.id, status='registered',
    ).first()
    if not _is_facebook_free_tournament(tournament) or participant is None:
        return _cors(jsonify({
            'error': 'Tournament assignment not found',
            'code': 'assignment_not_found',
        })), 404
    response = jsonify({
        'tournament': _facebook_tournament_payload(tournament, user.id),
        'assignment': _facebook_match_assignment(tournament, user.id),
    })
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response)


@platform_integration_bp.route(
    FACEBOOK_API_PREFIX + '/matches/<int:match_id>/launch',
    methods=['POST', 'OPTIONS'],
)
@machine_client_endpoint
@csrf_exempt_endpoint
def facebook_launch_match(match_id):
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_gameplay_enabled():
        return _cors(jsonify({
            'error': 'Facebook tournament gameplay is not enabled',
            'code': 'facebook_gameplay_disabled',
        })), 503
    user, platform_session = _platform_bearer_context()
    if user is None:
        return _cors(jsonify({
            'error': 'Facebook session expired',
            'code': 'platform_session_expired',
        })), 401
    match = db.session.get(TournamentMatch, match_id)
    tournament = db.session.get(Tournament, match.tournament_id) if match else None
    if (
        match is None or user.id not in {match.player1_id, match.player2_id}
        or not _is_facebook_free_tournament(tournament)
    ):
        return _cors(jsonify({
            'error': 'This free-play match is not assigned to you',
            'code': 'match_not_assigned',
        })), 404
    from controllers.tournament_controller import start_tournament_match_helper
    _match, payload, status = start_tournament_match_helper(
        tournament.id, match.id, user_id=user.id,
    )
    if status != 200:
        return _cors(jsonify(payload)), status
    room = GameRoom.query.filter_by(room_code=payload['room_code']).first()
    if room is None or not room.is_player_in_room(user.id):
        return _cors(jsonify({
            'error': 'The game room is unavailable',
            'code': 'game_room_unavailable',
        })), 503
    ticket = issue_socket_ticket(platform_session, room.room_code)
    response = jsonify({
        'launched': True,
        'match_id': match.id,
        'room_code': room.room_code,
        'socket_ticket': ticket,
        'play_path': f'/instant-games/facebook/play/{room.room_code}',
        'arena_path': f'/instant-games/facebook/arena/{room.room_code}',
    })
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response)


@platform_integration_bp.get('/instant-games/facebook/arena/<room_code>')
def facebook_arena(room_code):
    if not _facebook_enabled() or not _facebook_gameplay_enabled():
        abort(404)
    room = GameRoom.query.filter_by(room_code=room_code).first()
    tournament = db.session.get(Tournament, room.tournament_id) if room else None
    if not room or not _is_facebook_free_tournament(tournament, include_completed=True):
        abort(404)
    response = current_app.make_response(render_template('live_broadcast.html', signed_in=True,
        broadcast_only=False, arena_tournament_id=tournament.id, platform_arena_room=room_code))
    response.headers['Cache-Control'] = 'no-store'
    return response


@platform_integration_bp.get(FACEBOOK_API_PREFIX + '/arena/<room_code>/state')
@machine_client_endpoint
def facebook_arena_state(room_code):
    if not _facebook_enabled() or not _facebook_gameplay_enabled():
        return jsonify({'error': 'Arena unavailable'}), 404
    scheme, _, ticket = request.headers.get('Authorization', '').partition(' ')
    verified = socket_ticket_identity(ticket) if scheme.lower() == 'bearer' else None
    if not verified or verified[1] != room_code:
        return jsonify({'error': 'Arena session expired'}), 401
    user, _ = verified
    room = GameRoom.query.filter_by(room_code=room_code).first()
    tournament = db.session.get(Tournament, room.tournament_id) if room else None
    if not room or not room.is_player_in_room(user.id) or not _is_facebook_free_tournament(tournament, include_completed=True):
        return jsonify({'error': 'Match unavailable'}), 404
    from services.live_broadcast_service import get_live_payload
    payload = get_live_payload(current_app.extensions['game_manager'], player_id=user.id,
                               tournament_id=tournament.id, room_code=room_code)
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


facebook_arena_state._rate_limit_category = 'socket_event'


@platform_integration_bp.route(FACEBOOK_API_PREFIX + '/matches/<int:match_id>/ticket', methods=['POST', 'OPTIONS'])
@machine_client_endpoint
@csrf_exempt_endpoint
def facebook_refresh_match_ticket(match_id):
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    if not _facebook_enabled() or not _facebook_gameplay_enabled():
        return _cors(jsonify({'error': 'Gameplay unavailable'})), 404
    user, platform_session = _platform_bearer_context()
    if user is None:
        return _cors(jsonify({'error': 'Platform session expired'})), 401
    match = db.session.get(TournamentMatch, match_id)
    tournament = db.session.get(Tournament, match.tournament_id) if match else None
    room = db.session.get(GameRoom, match.game_room_id) if match and match.game_room_id else None
    if (not room or not room.is_player_in_room(user.id) or user.id not in {match.player1_id, match.player2_id}
            or not _is_facebook_free_tournament(tournament, include_completed=True)):
        return _cors(jsonify({'error': 'Match unavailable'})), 404
    response = jsonify({'socket_ticket': issue_socket_ticket(platform_session, room.room_code),
                        'room_code': room.room_code})
    response.headers['Cache-Control'] = 'private, no-store'
    return _cors(response)


@platform_integration_bp.route(FACEBOOK_API_PREFIX + '/link', methods=['POST', 'OPTIONS'])
@machine_client_endpoint
@csrf_exempt_endpoint
@rate_limit_category('login')
def facebook_link():
    if request.method == 'OPTIONS':
        return _cors(current_app.make_response(('', 204)))
    user = db.session.get(User, session.get('user_id'))
    if not user or not user.is_active:
        return jsonify({'error': 'Sign in to link Facebook'}), 401
    try:
        data, player_id = _verified_player()
        identity, created = link_existing_user(
            user, player_id, accepted_terms=data.get('accepted_terms') is True,
        )
    except (ValueError, PermissionError, RuntimeError) as exc:
        return _cors(jsonify({'error': str(exc)})), 400
    return _cors(jsonify({'linked': True, 'created': created, 'identity_id': identity.id}))


@platform_integration_bp.post(FACEBOOK_API_PREFIX + '/data-deletion-callback')
@machine_client_endpoint
@csrf_exempt_endpoint
@rate_limit_category('login')
def facebook_data_deletion_callback():
    try:
        _, player_id = verify_signed_request(
            request.form.get('signed_request') or (request.get_json(silent=True) or {}).get('signed_request'),
            require_fresh=False,
        )
        identity = identity_for_player(player_id)
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 503
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    if identity is None:
        return jsonify({'error': 'Facebook identity not found'}), 404
    row, _ = request_account_deletion(identity.user_id, 'facebook', verified=True)
    db.session.commit()
    status_url = request.url_root.rstrip('/') + '/data-deletion/status?code=' + row.confirmation_code
    return jsonify({'url': status_url, 'confirmation_code': row.confirmation_code})
