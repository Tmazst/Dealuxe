"""Selection and privacy boundary for uMshova Dealuxe Live."""
import json
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Lock

from flask import current_app, url_for
from sqlalchemy import and_, case, or_

from database import (
    db, GameRoom, LiveBroadcastSettings, Tournament, TournamentBracket,
    TournamentMatch, TournamentParticipant, User,
)
from services.spectator_service import get_public_snapshot
from services.player_credit_rank_service import player_identities
from services.public_profile_image_service import tournament_profile_image_url

LIVE_CHANNEL = 'broadcast:live'
PRIVATE_FRAME_TTL = 3600
_private_frames = defaultdict(lambda: deque(maxlen=256))
_frame_lock = Lock()


def get_live_settings(create=True):
    settings = db.session.get(LiveBroadcastSettings, 1)
    if settings is None and create:
        settings = LiveBroadcastSettings(id=1)
        db.session.add(settings)
        db.session.commit()
    return settings


def settings_dict(settings=None):
    settings = settings or get_live_settings()
    return {
        'mode': settings.mode,
        'tournament_id': settings.tournament_id,
        'match_id': settings.match_id,
        'match_locked': bool(settings.match_locked),
        'prioritize_playoffs': bool(settings.prioritize_playoffs),
        'prioritize_final': bool(settings.prioritize_final),
        'show_hands': bool(settings.show_hands),
        'delay_seconds': int(settings.delay_seconds),
        'animations_enabled': bool(settings.animations_enabled),
        'sound_enabled': bool(settings.sound_enabled),
        'auto_transition': bool(settings.auto_transition),
        'sponsor_name': settings.sponsor_name or '',
        'sponsor_logo_url': settings.sponsor_logo_url or '',
        'updated_at': settings.updated_at.isoformat() + 'Z' if settings.updated_at else None,
    }


def _bracket(match):
    return db.session.get(TournamentBracket, match.bracket_id) if match and match.bracket_id else None


def _room(match):
    return db.session.get(GameRoom, match.game_room_id) if match and match.game_room_id else None


def _eligible(match, include_recent_completed=False):
    if not match or not match.player1_id or not match.player2_id:
        return False
    room = _room(match)
    if not room or not room.is_tournament_game or room.tournament_id != match.tournament_id:
        return False
    tournament = db.session.get(Tournament, match.tournament_id)
    if not tournament or tournament.status == 'cancelled':
        return False
    if match.status in {'in_progress', 'paused'} and room.status in {'in_progress', 'paused'}:
        return True
    if include_recent_completed and match.status == 'completed' and room.status == 'completed':
        return True
    return False


def _round_priority(match, settings):
    name = (_bracket(match).round_name if _bracket(match) else '').lower()
    if settings.prioritize_final and name == 'final':
        return 0
    if settings.prioritize_playoffs and name in {'semi-final', 'semifinal', 'third-place', 'third place'}:
        return 1
    return 2


def select_live_match(settings=None):
    """Keep the unfinished selection stable, then rank eligible active matches."""
    settings = settings or get_live_settings()
    selected = db.session.get(TournamentMatch, settings.match_id) if settings.match_id else None
    if selected and settings.tournament_id and selected.tournament_id != settings.tournament_id:
        selected = None
    if selected and _eligible(selected):
        return selected
    if selected and _eligible(selected, include_recent_completed=True):
        completed_at = selected.completed_at or _room(selected).completed_at
        if settings.match_locked or not settings.auto_transition:
            return selected
        if completed_at and (datetime.utcnow() - completed_at).total_seconds() < 10:
            return selected
    if settings.mode == 'manual' or settings.match_locked:
        return selected if _eligible(selected, include_recent_completed=True) else None

    query = TournamentMatch.query.filter(TournamentMatch.status.in_(('in_progress', 'paused')))
    if settings.tournament_id:
        query = query.filter_by(tournament_id=settings.tournament_id)
    candidates = [match for match in query.all() if _eligible(match)]
    if not candidates:
        return None
    candidates.sort(key=lambda match: (
        _round_priority(match, settings),
        match.started_at or datetime.max,
        match.id,
    ))
    chosen = candidates[0]
    if settings.match_id != chosen.id:
        settings.match_id = chosen.id
        db.session.commit()
    return chosen


def select_tournament_live_match(tournament_id, settings):
    """Select an active match for one arena link without changing broadcast settings."""
    selected = db.session.get(TournamentMatch, settings.match_id) if settings.match_id else None
    if selected and selected.tournament_id == tournament_id and _eligible(selected):
        return selected
    query = TournamentMatch.query.filter_by(tournament_id=tournament_id).filter(
        TournamentMatch.status.in_(('in_progress', 'paused'))
    )
    candidates = [match for match in query.all() if _eligible(match)]
    if not candidates:
        recent = TournamentMatch.query.filter_by(tournament_id=tournament_id, status='completed').order_by(
            TournamentMatch.completed_at.desc(), TournamentMatch.id.desc(),
        ).limit(3).all()
        for match in recent:
            if (match.completed_at and (datetime.utcnow() - match.completed_at).total_seconds() <= 15
                    and _eligible(match, include_recent_completed=True)):
                return match
        return None
    candidates.sort(key=lambda match: (
        _round_priority(match, settings),
        match.started_at or datetime.max,
        match.id,
    ))
    return candidates[0]


def _upcoming_tournament(settings, tournament_id=None):
    registered = db.session.query(
        TournamentParticipant.tournament_id,
        db.func.count().label('total'),
    ).filter_by(status='registered').group_by(TournamentParticipant.tournament_id).subquery()
    joined = db.func.coalesce(registered.c.total, 0)
    seats_left = Tournament.max_players - joined
    query = db.session.query(Tournament, joined.label('joined')).outerjoin(
        registered, registered.c.tournament_id == Tournament.id,
    )
    if tournament_id is not None or settings.tournament_id:
        query = query.filter(Tournament.id == (tournament_id if tournament_id is not None else settings.tournament_id))

    row = query.filter(Tournament.status == 'open').order_by(
        seats_left, Tournament.created_at, Tournament.id,
    ).first()
    if row is None:
        # A filled bracket can be waiting for its players to start the match.
        has_scheduled_match = TournamentMatch.query.filter(
            TournamentMatch.tournament_id == Tournament.id,
            TournamentMatch.status == 'scheduled',
        ).exists()
        row = query.filter(Tournament.status == 'in_progress', has_scheduled_match).order_by(
            Tournament.started_at, Tournament.id,
        ).first()
    if row is None and tournament_id is not None:
        # A scoped watch link should keep showing its tournament between matches.
        row = query.filter(Tournament.status == 'in_progress').first()
    if row is None:
        return None

    tournament, player_count = row
    host = player_identities((tournament.creator_id,)).get(tournament.creator_id, {})
    return {
        'name': tournament.tournament_name,
        'host': host.get('username', 'uMshova Dealuxe'),
        'host_credit': host.get('credit'),
        'joined': player_count,
        'capacity': tournament.max_players,
        'seats_left': max(0, tournament.max_players - player_count),
        'started': tournament.status == 'in_progress',
    }


def list_live_options():
    tournaments = Tournament.query.filter(
        Tournament.status.in_(('open', 'in_progress', 'completed'))
    ).order_by(Tournament.started_at.desc(), Tournament.id.desc()).all()
    matches = TournamentMatch.query.filter(
        TournamentMatch.status.in_(('scheduled', 'in_progress', 'paused', 'completed'))
    ).join(Tournament, Tournament.id == TournamentMatch.tournament_id).filter(
        Tournament.status != 'cancelled',
    ).order_by(TournamentMatch.id.desc()).limit(250).all()
    return {
        'tournaments': [
            {'id': row.id, 'name': row.tournament_name, 'status': row.status,
             'type': row.tournament_type}
            for row in tournaments
        ],
        'matches': [match_summary(row) for row in matches if row.player1_id and row.player2_id],
    }


def match_summary(match):
    bracket = _bracket(match)
    room = _room(match)
    users = [db.session.get(User, match.player1_id), db.session.get(User, match.player2_id)]
    return {
        'id': match.id,
        'tournament_id': match.tournament_id,
        'round_name': bracket.round_name if bracket else 'Tournament match',
        'match_number': bracket.match_number if bracket else match.id,
        'status': match.status,
        'room_code': room.room_code if room else None,
        'eligible': _eligible(match, include_recent_completed=True),
        'players': [user.username if user else 'Player' for user in users],
    }


def _frame_key(room):
    return f'umshova:live:private:v1:{room.id}:{room.game_id}'


def record_private_frame(room, state):
    """Retain private cards only while an admin has explicitly enabled delayed hands."""
    settings = get_live_settings()
    if not settings.show_hands or not state:
        return
    hands = state.get('hands', {})
    frame = {
        'captured_at': time.time(),
        'hands': [
            [str(card) for card in hands.get(index, hands.get(str(index), []))]
            for index in range(2)
        ],
    }
    manager = current_app.extensions.get('game_manager')
    client = manager.redis_client if manager and manager.use_redis else None
    if client is not None:
        key = _frame_key(room)
        client.rpush(key, json.dumps(frame))
        client.ltrim(key, -256, -1)
        client.expire(key, PRIVATE_FRAME_TTL)
        return
    with _frame_lock:
        _private_frames[_frame_key(room)].append(frame)


def _delayed_frame(room, delay_seconds):
    cutoff = time.time() - delay_seconds
    manager = current_app.extensions.get('game_manager')
    client = manager.redis_client if manager and manager.use_redis else None
    if client is not None:
        frames = [json.loads(raw) for raw in client.lrange(_frame_key(room), 0, -1)]
    else:
        with _frame_lock:
            frames = list(_private_frames.get(_frame_key(room), ()))
    return next((frame for frame in reversed(frames) if frame['captured_at'] <= cutoff), None)


def clear_private_frames(match_id=None):
    """Start a fresh delay window whenever hand visibility changes."""
    with _frame_lock:
        _private_frames.clear()
    match = db.session.get(TournamentMatch, match_id) if match_id else None
    room = _room(match)
    manager = current_app.extensions.get('game_manager')
    client = manager.redis_client if manager and manager.use_redis else None
    if client is not None and room is not None:
        client.delete(_frame_key(room))


def _scene(match, room, tournament):
    if match.status == 'completed' or room.status == 'completed':
        bracket = _bracket(match)
        if tournament.status == 'completed' or (bracket and bracket.round_name.lower() == 'final'):
            return 'championship'
        return 'winner'
    started = match.started_at or room.started_at
    if started and (datetime.utcnow() - started).total_seconds() < 6:
        return 'intro'
    return 'gameplay'


def _assigned_matches(user_id):
    return TournamentMatch.query.join(Tournament, Tournament.id == TournamentMatch.tournament_id).filter(
        or_(TournamentMatch.player1_id == user_id, TournamentMatch.player2_id == user_id),
        TournamentMatch.player1_id.isnot(None), TournamentMatch.player2_id.isnot(None),
        Tournament.status != 'cancelled',
    )


def _select_player_match(user_id, *, include_result=False, tournament_id=None):
    if user_id is None:
        return None
    active = and_(TournamentMatch.status.in_(('in_progress', 'paused')),
                  GameRoom.status.in_(('in_progress', 'paused')))
    eligible = active
    if include_result:
        eligible = or_(active, and_(
            TournamentMatch.status == 'completed', GameRoom.status == 'completed',
            GameRoom.completed_at >= datetime.utcnow() - timedelta(seconds=10),
        ))
    query = _assigned_matches(user_id)
    if tournament_id is not None:
        query = query.filter(TournamentMatch.tournament_id == tournament_id)
    return query.join(GameRoom, GameRoom.id == TournamentMatch.game_room_id).filter(
        eligible, GameRoom.is_tournament_game.is_(True), GameRoom.game_id.isnot(None),
        GameRoom.tournament_id == TournamentMatch.tournament_id,
        GameRoom.player1_id == TournamentMatch.player1_id, GameRoom.player2_id == TournamentMatch.player2_id,
    ).order_by(
        case((and_(TournamentMatch.status == 'in_progress', GameRoom.status == 'in_progress'), 0),
             (active, 1), else_=2),
        TournamentMatch.id,
    ).first()


def assigned_arena_player_seat(room, user_id):
    """Authorize arena actions against the player's match, independent of the broadcast."""
    match = _select_player_match(user_id, tournament_id=room.tournament_id)
    if not match or match.game_room_id != room.id:
        return None
    return 0 if match.player1_id == user_id else 1


def _scheduled_assignment(user_id, tournament_id=None):
    query = _assigned_matches(user_id)
    if tournament_id is not None:
        query = query.filter(TournamentMatch.tournament_id == tournament_id)
    match = query.filter(
        TournamentMatch.status == 'scheduled',
        Tournament.status.in_(('locked', 'in_progress')),
    ).order_by(TournamentMatch.scheduled_for, TournamentMatch.id).first()
    if match is None:
        return None
    tournament = db.session.get(Tournament, match.tournament_id)
    opponent_id = match.player2_id if match.player1_id == user_id else match.player1_id
    opponent = player_identities((opponent_id,)).get(opponent_id, {})
    return {
        'name': tournament.tournament_name,
        'tournament_id': tournament.id,
        'match_id': match.id,
        'opponent': opponent.get('username', 'Opponent'),
        'opponent_credit': opponent.get('credit'),
        'arena_url': f'/arena?tournament_id={tournament.id}',
        'bracket_url': f'/tournaments/{tournament.id}/bracket',
    }


def arena_hand(state, seat):
    hands = state['hands']
    return hands.get(seat, hands.get(str(seat), []))


def live_turn_token(room, state, seat):
    """Reject card positions selected against a previous turn or hand."""
    revision = [room.game_id, str(room.turn_deadline), seat, state['phase'],
                state['turn_actor'], state['trail_value'], state['attack_card'],
                arena_hand(state, seat)]
    return sha256(json.dumps(revision).encode()).hexdigest()


def get_live_payload(manager, *, player_id=None, tournament_id=None, room_code=None):
    settings = get_live_settings()
    base = {
        'feature': 'uMshova Dealuxe Live',
        'scene': 'standby',
        'settings': settings_dict(settings),
        'generated_at': datetime.utcnow().isoformat() + 'Z',
    }
    if room_code is not None:
        scoped_room = GameRoom.query.filter_by(room_code=room_code, tournament_id=tournament_id).first()
        personal_match = (TournamentMatch.query.filter_by(game_room_id=scoped_room.id).first()
                          if scoped_room and scoped_room.is_player_in_room(player_id) else None)
        if personal_match is None:
            return base
    else:
        personal_match = _select_player_match(player_id, include_result=True, tournament_id=tournament_id)
    if personal_match is None and player_id is not None:
        assignment = _scheduled_assignment(player_id, tournament_id=tournament_id)
        if assignment:
            return {**base, 'scene': 'assigned', 'assignment': assignment}
    match = personal_match or (select_tournament_live_match(tournament_id, settings)
                               if tournament_id is not None else select_live_match(settings))
    if match is None:
        upcoming = _upcoming_tournament(settings, tournament_id=tournament_id)
        if upcoming:
            base.update(scene='upcoming', upcoming_tournament=upcoming)
        return base
    room = _room(match)
    tournament = db.session.get(Tournament, match.tournament_id)
    if (room is None or tournament is None or tournament.status == 'cancelled'
            or match.status == 'cancelled' or room.status == 'cancelled'):
        return base
    viewer_seat = None if personal_match is None else (0 if match.player1_id == player_id else 1)
    player_state = None
    if viewer_seat is not None:
        try:
            player_state = manager.get_game(room.game_id).get_state()
        except KeyError:
            pass
    payload = get_public_snapshot(room, manager, player_state)
    payload.update(base)
    payload['scene'] = _scene(match, room, tournament)
    payload['match_id'] = match.id
    payload['tournament_id'] = tournament.id
    payload['tournament_type'] = tournament.tournament_type
    payload['is_championship'] = payload['scene'] == 'championship'
    for seat, player in enumerate(payload['players']):
        count, peak = player['hand_count'], player['peak_hand_count']
        player['score'] = None if count is None else ((peak - count) * 100 + peak // 2) // peak
        player['seat'] = seat
        player['avatar_url'] = tournament_profile_image_url(
            tournament.id, room.player1_id if seat == 0 else room.player2_id
        )

    payload['hands_visible'] = False
    payload['hands'] = [[], []]
    if viewer_seat is not None:
        # Players use the room image route; spectators receive tournament URLs.
        for seat, player in enumerate(payload['players']):
            owner = db.session.get(User, room.player1_id if seat == 0 else room.player2_id)
            if owner and owner.profile_image_path:
                player['avatar_url'] = url_for(
                    'game_player_profile_image', room_code=room.room_code,
                    user_id=owner.id, v=owner.profile_image_path.rsplit('/', 1)[-1],
                )
        payload['player_seat'] = viewer_seat
        if room.status in {'in_progress', 'paused'} and player_state and not player_state['game_over']:
            can_play = (room.status == match.status == 'in_progress'
                        and player_state['turn_actor'] == viewer_seat)
            can_claim = (
                player_state.get('game_level') == 2
                and room.status == match.status == 'in_progress'
                and (
                    can_play or (
                        player_state['phase'] == 'DEFENSE'
                        and player_state.get('attacker') == viewer_seat
                        and room.claim_deadline is not None
                        and room.claim_deadline > datetime.utcnow()
                        and not player_state.get('claim_submitted')
                    )
                )
            )
            viewer_user = db.session.get(User, player_id)
            payload['player'] = {
                'seat': viewer_seat,
                'roll_notice_acknowledged': bool(viewer_user and viewer_user.roll_notice_acknowledged_at),
                'hand': arena_hand(player_state, viewer_seat),
                'turn_token': live_turn_token(room, player_state, viewer_seat) if can_play else None,
                'claim_token': live_turn_token(room, player_state, viewer_seat) if can_claim else None,
                'can_claim': can_claim,
                'starting_draft': list(player_state.get('starting_drafts', [[], []])[viewer_seat]),
                'starting_selected': bool(player_state.get('starting_selected', [False, False])[viewer_seat]),
                'penalty_locked_indices': [
                    index for index, card in enumerate(arena_hand(player_state, viewer_seat))
                    if card in player_state.get('penalty_locked_cards', [[], []])[viewer_seat]
                ],
                'can_draw': can_play and (
                    player_state['phase'] == 'DEFENSE' or player_state['can_draw_to_attack']
                    or (player_state.get('game_level') == 2 and player_state['phase'] == 'ATTACK')
                ),
            }
    if room.status == 'completed':
        if viewer_seat is not None and match.official_ruling:
            try:
                payload['official_ruling'] = json.loads(match.official_ruling)
            except (TypeError, ValueError):
                pass
        winner = payload['winner_index']
        if winner in (0, 1):
            try:
                state = player_state or manager.get_game(room.game_id).get_state()
            except KeyError:
                state = None
            if state and state.get('game_over') and state.get('winner') == winner:
                hands = state['hands']
                payload['winner_hand'] = hands.get(winner, hands.get(str(winner), []))
    elif viewer_seat is None and settings.show_hands:
        try:
            state = manager.get_game(room.game_id).get_state()
            record_private_frame(room, state)
        except KeyError:
            pass
        frame = _delayed_frame(room, settings.delay_seconds)
        if frame:
            payload['hands_visible'] = True
            payload['hands'] = frame['hands']
    return payload


def update_live_settings(data, admin_user_id):
    settings = get_live_settings()
    allowed = {
        'mode', 'tournament_id', 'match_id', 'match_locked', 'prioritize_playoffs',
        'prioritize_final', 'show_hands', 'delay_seconds', 'animations_enabled',
        'sound_enabled', 'auto_transition', 'sponsor_name', 'sponsor_logo_url',
    }
    if not isinstance(data, dict) or set(data) - allowed:
        raise ValueError('Unsupported broadcast setting')
    boolean_fields = {
        'match_locked', 'prioritize_playoffs', 'prioritize_final', 'show_hands',
        'animations_enabled', 'sound_enabled', 'auto_transition',
    }
    if any(key in data and not isinstance(data[key], bool) for key in boolean_fields):
        raise ValueError('Broadcast switches must be true or false')
    for key, limit in (('sponsor_name', 80), ('sponsor_logo_url', 500)):
        if key in data and (not isinstance(data[key], str) or len(data[key]) > limit):
            raise ValueError(f'{key.replace("_", " ").title()} is invalid')
    logo_url = data.get('sponsor_logo_url', settings.sponsor_logo_url or '')
    if logo_url and not (logo_url.startswith('https://') or logo_url.startswith('/static/')):
        raise ValueError('Sponsor logo must use HTTPS or a local /static/ path')
    mode = data.get('mode', settings.mode)
    if mode not in {'automatic', 'manual'}:
        raise ValueError('Mode must be automatic or manual')
    delay = data.get('delay_seconds', settings.delay_seconds)
    if isinstance(delay, bool) or not isinstance(delay, int) or not 30 <= delay <= 900:
        raise ValueError('Broadcast delay must be between 30 and 900 seconds')
    tournament_id = data.get('tournament_id', settings.tournament_id)
    match_id = data.get('match_id', settings.match_id)
    for label, value in (('Tournament', tournament_id), ('Match', match_id)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise ValueError(f'{label} selection is invalid')
    if tournament_id is not None and db.session.get(Tournament, tournament_id) is None:
        raise ValueError('Tournament not found')
    match = db.session.get(TournamentMatch, match_id) if match_id is not None else None
    if match_id is not None and match is None:
        raise ValueError('Match not found')
    if match and tournament_id is not None and match.tournament_id != tournament_id:
        raise ValueError('The selected match does not belong to that tournament')
    visibility_changed = 'show_hands' in data and data['show_hands'] != bool(settings.show_hands)
    if visibility_changed:
        clear_private_frames(match_id or settings.match_id)
    for key in allowed:
        if key in data:
            setattr(settings, key, data[key])
    settings.mode = mode
    settings.delay_seconds = delay
    settings.updated_by = admin_user_id
    settings.updated_at = datetime.utcnow()
    db.session.commit()
    return settings
