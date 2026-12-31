"""Tournament arena and public spectating routes."""
from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, session, url_for
from flask_socketio import emit, join_room, leave_room, rooms
from database import GameRoom, Tournament, TournamentSchedule, User, db
from security.session_security import authenticated_session_is_valid
from services.spectator_service import get_public_snapshot, public_match, spectator_channel
from services.live_broadcast_service import LIVE_CHANNEL, get_live_payload
from services.tournament_show_service import show_control_payload

spectator_bp = Blueprint('spectator', __name__)


def _show_tournament():
    value = request.args.get('tournament_id')
    if value is not None:
        if not value.isdecimal() or int(value) <= 0:
            abort(400)
        tournament = db.session.get(Tournament, int(value))
        if (tournament is None or tournament.status == 'cancelled'
                or not tournament.is_promotional or tournament.max_players not in (8, 16)
                or not tournament.schedule or tournament.schedule.start_option != 'host_controlled'):
            abort(404)
        return tournament
    return Tournament.query.join(
        TournamentSchedule, TournamentSchedule.tournament_id == Tournament.id,
    ).filter(
        Tournament.is_promotional.is_(True), Tournament.max_players.in_((8, 16)),
        TournamentSchedule.start_option == 'host_controlled', Tournament.status != 'cancelled',
    ).order_by(Tournament.created_at.desc(), Tournament.id.desc()).first()


@spectator_bp.get('/live_tournament')
def live_tournament():
    preview = request.args.get('preview') == '1'
    tournament = None if preview else _show_tournament()
    user = db.session.get(User, session['user_id']) if not preview and session.get('user_id') else None
    is_admin = bool(user and authenticated_session_is_valid(user)
                    and (user.is_admin or user.is_super_admin))
    response = current_app.make_response(render_template(
        'live_tournament.html', tournament_id=tournament.id if tournament else None,
        is_admin=is_admin, preview=preview,
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@spectator_bp.get('/api/live_tournament')
def live_tournament_state():
    tournament = _show_tournament()
    response = jsonify({
        'tournament_id': tournament.id if tournament else None,
        'control': show_control_payload(tournament.id) if tournament else None,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


def _arena_tournament_id():
    value = request.args.get('tournament_id')
    if value is None:
        return None
    if not value.isdecimal() or int(value) <= 0:
        abort(400)
    return int(value)


@spectator_bp.get('/live')
def legacy_live_broadcast():
    target = {}
    tournament_id = _arena_tournament_id()
    if tournament_id is not None:
        target['tournament_id'] = tournament_id
    if request.args.get('view') == 'broadcast':
        target['view'] = 'broadcast'
    return redirect(url_for('spectator.live_broadcast', **target))


@spectator_bp.get('/arena')
def live_broadcast():
    broadcast_only = request.args.get('view') == 'broadcast'
    tournament_id = _arena_tournament_id()
    response = current_app.make_response(render_template(
        'live_broadcast.html', signed_in=bool(session.get('user_id')) and not broadcast_only,
        broadcast_only=broadcast_only, arena_tournament_id=tournament_id,
    ))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


@spectator_bp.get('/api/live')
@spectator_bp.get('/api/arena')
def live_broadcast_state():
    return _live_response()


@spectator_bp.get('/api/live/player')
@spectator_bp.get('/api/arena/player')
def live_player_state():
    user_id = session.get('user_id')
    if not user_id or not authenticated_session_is_valid(db.session.get(User, user_id)):
        response = jsonify({'error': 'Sign in to play'})
        response.status_code = 401
    else:
        response = _live_response(player_id=user_id)
    response.headers['Cache-Control'] = 'private, no-store'
    response.vary.add('Cookie')
    return response


def _live_response(player_id=None):
    tournament_id = _arena_tournament_id()
    try:
        payload = get_live_payload(current_app.extensions['game_manager'], player_id=player_id,
                                   tournament_id=tournament_id)
    except Exception:
        current_app.logger.exception('Live broadcast state unavailable')
        return jsonify({'error': 'Live broadcast is temporarily unavailable'}), 503
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'no-store'
    return response


@spectator_bp.get('/live/advert')
def legacy_live_advert():
    return redirect(url_for('spectator.live_advert'))


@spectator_bp.get('/arena/advert')
def live_advert():
    public_url = current_app.config.get('PUBLIC_APP_URL') or request.url_root
    address = public_url.removeprefix('https://').removeprefix('http://').rstrip('/')
    response = current_app.make_response(render_template('live_advert.html', address=address))
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


live_broadcast_state._rate_limit_category = 'socket_event'
live_player_state._rate_limit_category = 'socket_event'


def _find_public_room(code):
    if not isinstance(code, str) or not code or len(code) > 16:
        return None
    room = GameRoom.query.filter_by(room_code=code).first()
    if not room or room.status not in {'in_progress', 'paused', 'completed'} or public_match(room) is None:
        return None
    return room


@spectator_bp.get('/watch/<room_code>')
def watch_game(room_code):
    room = _find_public_room(room_code)
    if room is None:
        abort(404)
    response = current_app.make_response(render_template(
        'watch_game.html', room_code=room.room_code,
        bracket_url=f'/tournaments/{room.tournament_id}/bracket',
        is_guest=not session.get('user_id'),
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@spectator_bp.get('/api/watch/<room_code>')
def watch_state(room_code):
    room = _find_public_room(room_code)
    if room is None:
        return jsonify({'error': 'This game is not available to watch'}), 404
    try:
        payload = get_public_snapshot(room, current_app.extensions['game_manager'])
    except Exception:
        current_app.logger.exception('Spectator state unavailable room_id=%s', room.id)
        return jsonify({'error': 'Live updates are temporarily unavailable'}), 503
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'no-store'
    return response


# Reuse the existing configurable event budget for these read-only snapshots.
watch_state._rate_limit_category = 'socket_event'


def init_spectator_events(socketio, manager):
    @socketio.on('watch_live')
    def watch_live(data=None):
        join_room(LIVE_CHANNEL)
        emit('live_refresh', {'ready': True})
        return {'ok': True}

    @socketio.on('leave_live')
    def leave_live(data=None):
        leave_room(LIVE_CHANNEL)
        return {'ok': True}

    @socketio.on('live_card_selection')
    def live_card_selection(data=None):
        """Publish only validated hand positions from an authenticated player."""
        user_id = session.get('user_id')
        if not user_id or not isinstance(data, dict):
            return {'ok': False}
        code = data.get('room_code')
        room = _find_public_room(code)
        if room is None or user_id not in (room.player1_id, room.player2_id):
            return {'ok': False}
        positions = data.get('positions', [])
        if (not isinstance(positions, list) or len(positions) > 3
                or any(isinstance(value, bool) or not isinstance(value, int)
                       or value < 0 or value > 63 for value in positions)):
            return {'ok': False}
        # De-duplicate and sort so this opaque UI signal carries no card value
        # or click-order side channel.
        positions = sorted(set(positions))
        socketio.emit('live_selection', {
            'room_code': room.room_code,
            'seat': 0 if user_id == room.player1_id else 1,
            'positions': positions,
            'count': len(positions),
        }, room=LIVE_CHANNEL)
        return {'ok': True}

    @socketio.on('watch_game')
    def watch(data=None):
        code = data.get('room_code') if isinstance(data, dict) else None
        room = _find_public_room(code)
        if room is None:
            emit('spectator_error', {'message': 'This game is not available to watch'})
            return {'ok': False}
        # Each socket can watch one match, without joining any player room.
        for name in list(rooms()):
            if name.startswith('spectator:'):
                leave_room(name)
        channel = spectator_channel(room.room_code)
        join_room(channel)
        try:
            emit('spectator_update', get_public_snapshot(room, manager))
        except Exception:
            leave_room(channel)
            emit('spectator_error', {'message': 'Live updates are temporarily unavailable'})
            return {'ok': False}
        return {'ok': True}

    @socketio.on('leave_watch_game')
    def leave_watch(data=None):
        for name in list(rooms()):
            if name.startswith('spectator:'):
                leave_room(name)
        return {'ok': True}
