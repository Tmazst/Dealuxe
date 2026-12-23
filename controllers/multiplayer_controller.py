"""
Multiplayer Game Controller using Flask-SocketIO
Handles real-time 2-player games, room management, and turn-based gameplay
"""
from flask import current_app, session, request, url_for
from flask_socketio import emit, join_room, leave_room, rooms
from security.session_security import authenticated_session_is_valid
from datetime import datetime, timedelta
from database import db, GameRoom, User, BetSession, Player, get_player_by_user_id, Move
import json
# NOTE: no `from game.manager import GameManager` here -- that import was
# unused (this file always receives its live GameManager instance, built
# from game.manager_redis, as the `game_manager` parameter). See the
# deprecation banner at the top of game/manager.py for details.
from controllers.flask_controller import FlaskGameController
import random
import string
from services.spectator_service import (
    masked_player_state, public_action_result, player_action_result, action_result_data,
    public_played_cards, publish_spectator_update,
)
from services.live_broadcast_service import LIVE_CHANNEL, assigned_arena_player_seat, live_turn_token
from services.player_credit_rank_service import player_identities
from game.rules import is_winner


# In-memory room cache for fast access
active_rooms = {}  # room_code -> {game_manager_ref, player_sockets, etc.}
_missing_game_last_log = {}  # room id -> last warning; orphaned DB rows need separate review
ACTIVE_ROLL_OFFER_SECONDS = 30
ACTIVE_ROLL_GRACE_SECONDS = 180


def live_player_state(state, player_index, room=None):
    payload = masked_player_state(state, player_index)
    if room is not None:
        payload['claim_deadline'] = room.claim_deadline.isoformat() + 'Z' if room.claim_deadline else None
        payload['active_roll'] = active_roll_payload(room)
        player_id = (room.player1_id, room.player2_id)[player_index]
        player = db.session.get(User, player_id) if player_id else None
        payload['roll_notice_acknowledged'] = bool(player and player.roll_notice_acknowledged_at)
    payload['ui_log'] = state.get('ui_log', [])
    payload['attack_pile'] = [state['attack_card']] if state.get('attack_card') else []
    return payload


def active_roll_payload(room):
    if not room.active_roll_status:
        return None
    return {
        'status': room.active_roll_status,
        'requester_seat': 0 if room.active_roll_requested_by == room.player1_id else 1,
        'deadline': room.active_roll_deadline.isoformat() + 'Z' if room.active_roll_deadline else None,
    }


def clear_active_roll(room):
    room.active_roll_status = None
    room.active_roll_requested_by = None
    room.active_roll_deadline = None


def broadcast_active_roll(socketio, room, state, action):
    publish_spectator_update(socketio, room, state, action=action)
    for seat, pid in enumerate((room.player1_id, room.player2_id)):
        socketio.emit('game_update', {
            'game_state': live_player_state(state, seat, room), 'player_index': seat,
            'is_my_turn': state['turn_actor'] == seat, 'action': action,
            'result': {'ok': True},
            'turn_deadline': room.turn_deadline.isoformat() if room.turn_deadline else None,
            'bet_total': (room.bet_amount or 0) * 2,
        }, room=f'user_{pid}')


def generate_room_code():
    """Generate unique 6-character room code"""
    while True:
        code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
        if not GameRoom.query.filter_by(room_code=code).first():
            return code


def _record_official_event(room, state):
    event = state.get('official_event')
    if not event or event.get('id') is None:
        return
    try:
        history = json.loads(room.official_history or '[]')
    except (TypeError, ValueError):
        history = []
    if history and history[-1].get('id') == event['id']:
        return
    history.append(dict(event))
    room.official_history = json.dumps(history)


def handle_game_over(room, state, socketio):
    """Handle game completion: finalize session, award DB balances, and notify clients"""
    if room.bet_type == 'real':
        return
    winner_index = state.get('winner')
    from services.win_ruling import build_win_ruling
    ruling = build_win_ruling(room, state)
    winner_id = room.player1_id if winner_index == 0 else room.player2_id
    loser_id = room.player2_id if winner_index == 0 else room.player1_id

    room.status = 'completed'
    room.winner_id = winner_id
    room.completed_at = datetime.utcnow()

    # The competitive leaderboard ledger is isolated behind its feature flag and
    # shares the room-completion transaction. A savepoint keeps a ranking issue
    # from interfering with gameplay, tournament progression or wallets.
    if current_app.config.get('COMPETITIVE_LEADERBOARD_ENABLED', False):
        try:
            from services.league_service import record_completed_game
            with db.session.begin_nested():
                record_completed_game(room, state)
        except Exception as exc:
            current_app.logger.exception(
                'Leaderboard result skipped for room %s: %s', room.id, type(exc).__name__,
            )

    winnings_awarded = 0.0
    new_balances = {}

    # Update bet session and award winnings using DB-backed Player
    if room.bet_session_id:
        bet_session = BetSession.query.get(room.bet_session_id)
        if bet_session:
            from database import get_player_by_user_id
            # Award prize pool to winner
            winner_player_db = get_player_by_user_id(winner_id)
            loser_player_db = get_player_by_user_id(loser_id)
            if winner_player_db:
                winnings_awarded = float(bet_session.prize_pool or 0)
                winner_player_db.award_winnings(winnings_awarded, bet_session.bet_type)
                winner_player_db.record_game_result(won=True)
                new_balances[winner_id] = {
                    'real': winner_player_db.real_balance,
                    'fake': winner_player_db.fake_balance,
                    'fake_expires_at': winner_player_db.fake_balance_expires_at.isoformat() if winner_player_db.fake_balance_expires_at else None
                }
            if loser_player_db:
                loser_player_db.record_game_result(won=False)
                new_balances[loser_id] = {
                    'real': loser_player_db.real_balance,
                    'fake': loser_player_db.fake_balance,
                    'fake_expires_at': loser_player_db.fake_balance_expires_at.isoformat() if loser_player_db.fake_balance_expires_at else None
                }

            bet_session.status = 'completed'
            # Same FK mismatch as above: bet_session.winner_id -> players.id,
            # so it must be winner_player_db.id, not the raw user_id.
            bet_session.winner_id = winner_player_db.id if winner_player_db else None
            bet_session.completed_at = datetime.utcnow()

    db.session.commit()

    # Check if this room is associated with a tournament match
    tournament_info = None
    from database import TournamentMatch, TournamentBracket
    tournament_match = TournamentMatch.query.filter_by(game_room_id=room.id).first()
    if tournament_match:
        if ruling:
            tournament_match.official_ruling = json.dumps(ruling)
            db.session.commit()
        from controllers.tournament_controller import record_tournament_match_result
        match, err = record_tournament_match_result(
            match_id=tournament_match.id,
            winner_id=winner_id,
            loser_id=loser_id,
            win_type=state.get('win_type', 'normal'),
            started_at=tournament_match.started_at,
        )
        if match:
            bracket_url = f"/tournaments/{match.tournament_id}/bracket"
            round_name = None
            next_round_name = None
            third_place_url = None

            bracket = TournamentBracket.query.get(match.bracket_id) if match.bracket_id else None
            if bracket:
                round_name = bracket.round_name

                # For semi-final losers: find the third-place bracket
                if bracket.round_name == 'Semi-Final':
                    third_bracket = TournamentBracket.query.filter_by(
                        tournament_id=match.tournament_id, round_name='Third-Place'
                    ).first()
                    if third_bracket:
                        third_place_url = f"/tournaments/{match.tournament_id}/bracket"

                # For winners advancing: find the next bracket slot
                if bracket.round_name not in ('Final', 'Third-Place'):
                    next_round_num = bracket.round_number + 1
                    next_match_num = (bracket.match_number + 1) // 2
                    next_bracket = TournamentBracket.query.filter_by(
                        tournament_id=match.tournament_id,
                        round_number=next_round_num,
                        match_number=next_match_num,
                    ).first()
                    if next_bracket:
                        next_round_name = next_bracket.round_name

            tournament_info = {
                'is_tournament': True,
                'tournament_id': match.tournament_id,
                'match_id': match.id,
                'bracket_url': bracket_url,
                'status': match.status,
                'round_name': round_name,
                'next_round_name': next_round_name,
                'third_place_url': third_place_url,
                'tournaments_url': '/tournaments',
            }

    # Remove from active rooms
    if room.room_code in active_rooms:
        del active_rooms[room.room_code]

    print(f"[MULTIPLAYER] Game completed in room {room.room_code}, winner: {winner_id}")

    # Broadcast general game_over info to room
    room_players = (room.player1_id, room.player2_id)
    identities = player_identities(room_players)
    game_over_payload = {
        'winner_id': winner_id,
        'winner_index': winner_index,
        'state': masked_player_state(state),
        'player_credits': [identities.get(pid, {}).get('credit') for pid in room_players],
        'prize_pool': room.bet_amount * 2 if room.bet_session_id else 0,
    }
    if tournament_info:
        game_over_payload['tournament_info'] = tournament_info

    if ruling:
        for pid in (room.player1_id, room.player2_id):
            socketio.emit('official_ruling', ruling, room=f'user_{pid}')
    socketio.emit('game_over', game_over_payload, room=room.room_code)
    publish_spectator_update(socketio, room, state, action='completed')

    # Send personal balance updates to each user privately
    try:
        if winner_id in new_balances:
            socketio.emit('game_over_personal', {
                'your_user_id': winner_id,
                'your_new_balance': new_balances[winner_id],
                'winnings_awarded': winnings_awarded
            }, room=f"user_{winner_id}")
        if loser_id in new_balances:
            socketio.emit('game_over_personal', {
                'your_user_id': loser_id,
                'your_new_balance': new_balances[loser_id],
                'winnings_awarded': 0
            }, room=f"user_{loser_id}")
    except Exception as e:
        print(f"[MULTIPLAYER] Failed to emit personal balances: {e}")


def init_multiplayer_events(socketio, game_manager, app=None):
    """Initialize all SocketIO event handlers"""

    def mark_player_disconnected(room, user_id):
        manager = socketio.server.manager
        user_sockets = {sid for sid, _ in manager.get_participants('/', f'user_{user_id}')}
        if any(sid != request.sid and sid in user_sockets
               for sid, _ in manager.get_participants('/', room.room_code)):
            return
        if room.player1_id == user_id:
            room.player1_connected = False
            room.player1_last_seen = datetime.utcnow()
        else:
            room.player2_connected = False
            room.player2_last_seen = datetime.utcnow()
        db.session.commit()
        opponent_id = room.get_opponent_id(user_id)
        if opponent_id:
            socketio.emit('opponent_disconnected', {
                'room_code': room.room_code,
                'reconnection_window': 120,
            }, room=f'user_{opponent_id}')

    def run_tournament_test_bot_if_needed(room, engine):
        """Let reserved local-test bot accounts take their turn.

        This is deliberately opt-in (``TOURNAMENT_TEST_BOTS_ENABLED``) and
        only recognises accounts created by the local demo seed tool. Normal
        multiplayer and production tournament players never enter this path.
        """
        if not app or not app.config.get('TOURNAMENT_TEST_BOTS_ENABLED'):
            return False

        from controllers.ai_controller import SimpleAIController
        for _ in range(4):
            state = engine.get_state()
            if state.get('game_over'):
                break
            actor_index = engine.turn_actor
            actor_user_id = room.player1_id if actor_index == 0 else room.player2_id
            actor = User.query.get(actor_user_id)
            if not actor or not actor.username.startswith('tournament_bot_'):
                break
            SimpleAIController(engine, player_id=actor_index, think_delay=0, jitter=0).play_if_needed()

        game_manager.update_game(room.game_id, engine)
        return engine.get_state().get('game_over', False)
    
    @socketio.on('connect')
    def handle_connect(auth=None):
        """Handle client connection - allow both authenticated and guest users"""
        socket_ticket = auth.get('facebook_ticket') if isinstance(auth, dict) else None
        if socket_ticket:
            from services.facebook_instant_service import socket_ticket_identity
            verified = socket_ticket_identity(socket_ticket)
            if verified is None or not current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED'):
                return False
            platform_user, room_code = verified
            session['user_id'] = platform_user.id
            session['username'] = platform_user.username
            session['auth_platform'] = 'facebook'
            session['platform_room_code'] = room_code
        if (
            session.get('auth_platform') == 'facebook'
            and not current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED')
        ):
            return False
        user_id = session.get('user_id')
        if user_id and not authenticated_session_is_valid(db.session.get(User, user_id)):
            session.clear()
            user_id = None
        if user_id:
            print(f"[MULTIPLAYER] User {user_id} connected - SID: {request.sid}")
            join_room(f"user_{user_id}")
            emit('connected', {'user_id': user_id, 'authenticated': True})
        else:
            print(f"[MULTIPLAYER] Guest user connected - SID: {request.sid}")
            emit('connected', {'authenticated': False})
        
        # Allow connection for both authenticated and guest users
        return True
    
    
    @socketio.on('disconnect')
    def handle_disconnect():
        """Handle client disconnection"""
        user_id = session.get('user_id')
        if not user_id:
            return
        
        print(f"[MULTIPLAYER] User {user_id} disconnected - SID: {request.sid}")
        
        # Update last seen for all rooms user is in
        rooms_to_check = GameRoom.query.filter(
            db.or_(
                GameRoom.player1_id == user_id,
                GameRoom.player2_id == user_id
            ),
            GameRoom.status.in_(['in_progress', 'paused'])
        ).all()
        
        joined_rooms = set(rooms())
        for room in rooms_to_check:
            if room.room_code not in joined_rooms:
                continue  # A spectator tab must not change a player's presence.
            mark_player_disconnected(room, user_id)

    @socketio.on('leave_live_player')
    def leave_live_player(data=None):
        user_id = session.get('user_id')
        code = data.get('room_code') if isinstance(data, dict) else None
        if not user_id or not isinstance(code, str) or code not in rooms():
            return
        room = GameRoom.query.filter_by(room_code=code).first()
        if not room or not room.is_player_in_room(user_id):
            return
        leave_room(code)
        if room.status in {'in_progress', 'paused'}:
            mark_player_disconnected(room, user_id)
    
    
    @socketio.on('get_lobby')
    def handle_get_lobby():
        """Get list of available rooms - public access allowed"""
        from datetime import timedelta
        user_id = session.get('user_id')
        
        # Get waiting rooms created in last 5 hours (available to everyone)
        five_hours_ago = datetime.utcnow() - timedelta(hours=5)
        waiting_rooms = GameRoom.query.filter(
            GameRoom.status == 'waiting',
            GameRoom.created_at >= five_hours_ago
        ).order_by(GameRoom.created_at.desc()).limit(20).all()
        
        # Clean up expired rooms (older than 5 hours)
        expired_rooms = GameRoom.query.filter(
            GameRoom.status == 'waiting',
            GameRoom.created_at < five_hours_ago
        ).all()
        for room in expired_rooms:
            room.status = 'abandoned'
        if expired_rooms:
            db.session.commit()
        
        # Get user's active rooms (only if logged in)
        my_active_rooms = []
        if user_id:
            my_active_rooms = GameRoom.query.filter(
                db.or_(
                    GameRoom.player1_id == user_id,
                    GameRoom.player2_id == user_id
                ),
                GameRoom.status.in_(['in_progress', 'paused'])
            ).all()
        
        hosts = player_identities(room.player1_id for room in waiting_rooms)
        emit('lobby_data', {
            'available_rooms': [
                {**room.to_dict(), 'creator_credit': hosts.get(room.player1_id, {}).get('credit')}
                for room in waiting_rooms
            ],
            'my_active_rooms': [r.to_dict() for r in my_active_rooms]
        })
    
    
    @socketio.on('create_room')
    def handle_create_room(data):
        """Create a new game room"""
        print("Create a new game room")
        user_id = session.get('user_id')
        if not user_id:
            emit('error', {'message': 'Not authenticated'})
            return
        
        card_count = data.get('card_count', 6)
        bet_amount = data.get('bet_amount', 0)
        bet_type = data.get('bet_type', 'fake')
        if bet_type == 'real':
            emit('error', {'message': 'Real-stake multiplayer is paused'})
            return
        
        # Get or create player profile
        player = get_player_by_user_id(user_id)
        if not player:
            emit('error', {'message': 'Player profile not found'})
            return
        
        if not player.has_sufficient_balance(bet_amount, bet_type):
            balance_label = 'points' if bet_type == 'fake' else bet_type
            emit('error', {'message': f'Insufficient {balance_label} balance. You have {player.promotional_credit_balance if bet_type == "fake" else player.real_balance}'})
            return
        
        # Create room
        room_code = generate_room_code()
        new_room = GameRoom(
            room_code=room_code,
            player1_id=user_id,
            card_count=card_count,
            bet_amount=bet_amount,
            bet_type=bet_type,
            status='waiting',
            player1_connected=True,
            player1_last_seen=datetime.utcnow()
        )
        
        db.session.add(new_room)
        db.session.commit()
        
        # Join SocketIO room
        join_room(room_code)
        join_room(f"user_{user_id}")
        
        print(f"[MULTIPLAYER] Room {room_code} created by user {user_id}")
        
        emit('room_created', {
            'room': new_room.to_dict(),
            'message': 'Waiting for opponent...'
        })
        
        # Broadcast to lobby (use to=None instead of broadcast=True)
        socketio.emit('lobby_updated', {}, to=None)
    

    @socketio.on('join_room')
    def handle_join_room(data):
        """Join an existing room"""
        user_id = session.get('user_id')
        if not user_id:
            emit('error', {'message': 'Not authenticated'})
            return
        
        room_code = data.get('room_code')
        if not room_code:
            emit('error', {'message': 'Room code required'})
            return
        
        room = GameRoom.query.filter_by(room_code=room_code).first()
        if not room:
            emit('error', {'message': 'Room not found'})
            return
        
        if not room.can_join(user_id):
            emit('error', {'message': 'Cannot join this room'})
            return
        
        # Get or create player profile
        player = get_player_by_user_id(user_id)
        if not player:
            emit('error', {'message': 'Player profile not found'})
            return
        
        if room.bet_type == 'real':
            emit('error', {'message': 'Real-stake multiplayer is paused'})
            return
        if not player.has_sufficient_balance(room.bet_amount, room.bet_type):
            balance_label = 'points' if room.bet_type == 'fake' else room.bet_type
            emit('error', {'message': f'Insufficient {balance_label} balance. You have {player.promotional_credit_balance if room.bet_type == "fake" else player.real_balance}'})
            return
        
        # Update room
        room.player2_id = user_id
        room.player2_connected = True
        room.player2_last_seen = datetime.utcnow()
        db.session.commit()

        # If this is a tournament match room, cancel any active no-show roll
        # (the opponent has now joined).
        if room.match_id:
            from database import MatchRoll
            active_roll = MatchRoll.query.filter_by(match_id=room.match_id, status='rolling').first()
            if active_roll is not None:
                active_roll.status = 'cancelled'
                active_roll.resolved_at = datetime.utcnow()
                db.session.commit()
                from controllers.tournament_controller import _tournament_room
                socketio.emit('match_roll_cancelled', {
                    'match_id': room.match_id,
                    'message': 'Your opponent joined — the roll was cancelled.',
                }, room=_tournament_room(room.tournament_id) if room.tournament_id else None)
        
        # Join SocketIO room
        join_room(room_code)
        join_room(f"user_{user_id}")
        
        print(f"[MULTIPLAYER] User {user_id} joined room {room_code}")
        
        # Notify player 1
        player1_user = User.query.get(room.player1_id)
        player2_user = User.query.get(room.player2_id)
        identities = player_identities((room.player1_id, room.player2_id))
        
        socketio.emit('opponent_joined', {
            'room_code': room_code,
            'opponent_username': player2_user.username,
            'opponent_credit': identities.get(room.player2_id, {}).get('credit'),
            'opponent_avatar_url': (
                url_for('game_player_profile_image', room_code=room_code,
                        user_id=player2_user.id,
                        v=player2_user.profile_image_path.rsplit('/', 1)[-1])
                if player2_user.profile_image_path else None
            ),
        }, room=f"user_{room.player1_id}")
        
        emit('room_joined', {
            'room': room.to_dict(),
            'opponent_username': player1_user.username
        })
        
        # Start game
        socketio.emit('game_starting', {'countdown': 3}, room=room_code)
        socketio.start_background_task(start_game_countdown, room_code, socketio, game_manager, app)
    
    
    def start_game_countdown(room_code, socketio, game_manager, app):
        """Start game after countdown"""
        import time
        time.sleep(3)
        
        # Need application context for database access in background thread
        with app.app_context():
            room = GameRoom.query.filter_by(room_code=room_code).first()
            if not room or room.status != 'waiting' or room.bet_type == 'real':
                return
            
            # Deduct bets from both players
            player1 = get_player_by_user_id(room.player1_id)
            player2 = get_player_by_user_id(room.player2_id)
            
            if player1:
                player1.deduct_bet(room.bet_amount, room.bet_type)
            if player2:
                player2.deduct_bet(room.bet_amount, room.bet_type)
            
            # Create game via GameManager
            game_id, game_details = game_manager.create_game(mode="local", card_count=room.card_count)
            
            # Create bet session
            # NOTE: BetSession.player_id / opponent_id are ForeignKey('players.id') --
            # the wallet Player table's PK -- NOT the same as GameRoom.player1_id /
            # player2_id, which store users.id. Must pass player1.id / player2.id here,
            # not room.player1_id / room.player2_id, or these FKs point at the wrong
            # (or a nonexistent) player row.
            bet_session = BetSession(
                game_id=game_id,
                player_id=player1.id if player1 else None,
                opponent_id=player2.id if player2 else None,
                opponent_type='human',
                bet_type=room.bet_type,
                bet_amount=room.bet_amount,
                prize_pool=room.bet_amount * 2,
                card_count=room.card_count
            )
            db.session.add(bet_session)
            db.session.flush()
            
            # Update room
            room.game_id = game_id
            room.bet_session_id = bet_session.id
            room.status = 'in_progress'
            room.started_at = datetime.utcnow()
            room.current_turn_player = room.player1_id
            room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
            
            db.session.commit()
            
            # Store in memory
            active_rooms[room_code] = {
                'game_id': game_id,
                'manager': game_manager
            }
            
            print(f"[MULTIPLAYER] Game {game_id} started for room {room_code}")
            
            # Send game state to both players
            engine = game_manager.get_game(game_id)
            state = engine.get_state()
            
            # Get user IDs before leaving context
            player1_id = room.player1_id
            player2_id = room.player2_id
            player1_username = db.session.get(User, player1_id).username
            player2_username = db.session.get(User, player2_id).username
            identities = player_identities((player1_id, player2_id))
            player1_credit = identities.get(player1_id, {}).get('credit')
            player2_credit = identities.get(player2_id, {}).get('credit')
            turn_deadline_iso = room.turn_deadline.isoformat()
            
            socketio.emit('game_started', {
                'game_id': game_id,
                'room_code': room_code,
                'your_player_index': 0,
                'your_username': player1_username,
                'opponent_username': player2_username,
                'your_credit': player1_credit,
                'opponent_credit': player2_credit,
                'your_turn': state['turn_actor'] == 0,
                'state': live_player_state(state, 0, room),
                'bet_total': (room.bet_amount or 0) * 2,
                'turn_deadline': turn_deadline_iso
            }, room=f"user_{player1_id}")

            socketio.emit('game_started', {
                'game_id': game_id,
                'room_code': room_code,
                'your_player_index': 1,
                'your_username': player2_username,
                'opponent_username': player1_username,
                'your_credit': player2_credit,
                'opponent_credit': player1_credit,
                'your_turn': state['turn_actor'] == 1,
                'state': live_player_state(state, 1, room),
                'bet_total': (room.bet_amount or 0) * 2,
                'turn_deadline': turn_deadline_iso
            }, room=f"user_{player2_id}")
            
            publish_spectator_update(socketio, room, state, action='started')

            # Update lobby
            socketio.emit('lobby_updated', {}, to=None)
    
    
    @socketio.on('game_action')
    def handle_game_action(data):
        """Handle game action from player"""
        user_id = session.get('user_id')
        if not user_id:
            emit('error', {'message': 'Not authenticated'})
            return {'error': 'Not authenticated'}
        if not isinstance(data, dict) or not isinstance(data.get('data', {}), dict):
            return {'error': 'Invalid game action'}
        
        room_code = data.get('room_code')
        if (
            session.get('auth_platform') == 'facebook'
            and session.get('platform_room_code') != room_code
        ):
            return {'error': 'This socket is not authorized for that game room'}
        action_type = data.get('action')
        action_data = data.get('data', {})
        
        room = GameRoom.query.filter_by(room_code=room_code).populate_existing().with_for_update().first()
        if not room:
            emit('error', {'message': 'Room not found'})
            return {'error': 'Room not found'}
        
        if room.bet_type == 'real':
            emit('error', {'message': 'Real-stake multiplayer is paused'})
            return {'error': 'Real-stake multiplayer is paused'}
        if room.status == 'paused':
            emit('error', {'message': 'Game is paused'})
            return {'error': 'Game is paused'}
        
        if room.status != 'in_progress':
            emit('error', {'message': 'Game is not in progress'})
            return {'error': 'Game is not in progress'}
        
        if not room.is_player_in_room(user_id):
            emit('error', {'message': 'You are not in this room'})
            return {'error': 'You are not in this room'}

        if 'live_turn_token' in data and (
                room_code not in rooms()
                or not authenticated_session_is_valid(db.session.get(User, user_id))
                or assigned_arena_player_seat(room, user_id) is None):
            return {'error': 'This match is no longer assigned to you in the arena.'}
        
        # Get game state to validate turn
        game_id = room.game_id
        try:
            engine = game_manager.get_game(game_id)
        except KeyError:
            return {'error': 'Game state is temporarily unavailable'}
        state = engine.get_state()
        public_before_state = {key: state.get(key) for key in ('attack_card', 'attack_card_value', 'attacker', 'defender')}
        player_index = 0 if user_id == room.player1_id else 1
        if (room.claim_deadline and datetime.utcnow() >= room.claim_deadline
                and state.get('phase') == 'DEFENSE' and not state.get('claim_submitted')):
            if state.get('claim_eligible') == state.get('attacker'):
                _auto_play_expired_room(socketio, game_manager, room, datetime.utcnow())
                return {'error': 'The claim window has ended. Refresh your move.'}
            if action_type == 'claim':
                return {'error': 'The claim window has ended. Refresh your move.'}
            room.claim_deadline = None
        if (action_type == 'claim' and state.get('game_level') == 2
                and state.get('phase') == 'DEFENSE' and
                (room.claim_deadline is None or room.claim_deadline <= datetime.utcnow())):
            return {'error': 'The claim window has ended. Refresh your move.'}
        if 'live_turn_token' in data and data['live_turn_token'] != live_turn_token(room, state, player_index):
            return {'error': 'The turn changed. Choose your cards again.'}

        # Idempotency: if client provided an idempotency_key, ensure we don't re-apply the same action
        idempotency_key = data.get('idempotency_key')
        if idempotency_key and room.bet_session_id:
            existing = Move.query.filter_by(idempotency_key=idempotency_key, bet_session_id=room.bet_session_id).first()
            if existing:
                print(f"[MULTIPLAYER] Duplicate action ignored for idempotency_key={idempotency_key}")
                emit('game_update', {
                    'game_state': live_player_state(state, player_index, room),
                    'player_index': player_index,
                    'your_username': db.session.get(User, user_id).username,
                    'opponent_username': db.session.get(
                        User, room.get_opponent_id(user_id)
                    ).username,
                    'is_my_turn': state['turn_actor'] == player_index,
                    'action': action_type,
                    'result': None,
                    'turn_deadline': room.turn_deadline.isoformat() if room.turn_deadline else None
                })
                return
        
        setup_action = action_type in {'draft_starting', 'select_starting', 'skip_starting'}
        claim_during_defense = (
            action_type == 'claim' and state.get('game_level') == 2
            and state['phase'] == 'DEFENSE' and state['attacker'] == player_index
        )
        if setup_action and (state.get('game_level') != 2 or state['phase'] != 'SETUP'):
            return {'error': 'Starting card selection is closed'}
        if not setup_action and not claim_during_defense and state['turn_actor'] != player_index:
            emit('error', {'message': 'Not your turn'})
            return {'error': 'Not your turn'}
        
        # The background checker resolves expired turns.
        if room.turn_deadline and datetime.utcnow() >= room.turn_deadline:
            emit('error', {'message': 'Time is up. Waiting for the next turn.'})
            return {'error': 'Time is up. Waiting for the next turn.'}

        # For multiplayer we must NOT run the local AI; pass run_ai=False so the
        # FlaskGameController does not invoke the SimpleAIController.
        controller = FlaskGameController(engine, run_ai=False)
        
        # Execute action
        actor_index = player_index  # Track which player performed the action for client-side animations
        result = None
        try:
            if action_type == 'attack':
                result = controller.attack(action_data.get('index'))
            elif action_type == 'defend':
                card_indices = action_data.get('card_indices')
                if not card_indices:
                    i1 = action_data.get('i1')
                    i2 = action_data.get('i2')
                    i3 = action_data.get('i3')
                    card_indices = [i1, i2]
                    if i3 is not None:
                        card_indices.append(i3)
                result = controller.defend(card_indices)
            elif action_type == 'draw':
                result = controller.draw()
            elif action_type == 'rule8_drop':
                result = controller.rule_8_drop(action_data.get('value'))
            elif action_type == 'rule8_crash':
                result = controller.rule_8_crash(action_data.get('crash'))
            elif action_type == 'draft_starting':
                result = engine.set_starting_draft(player_index, action_data.get('ranks'))
            elif action_type == 'select_starting':
                result = engine.select_starting_ranks(player_index, action_data.get('ranks'))
            elif action_type == 'skip_starting':
                result = engine.select_starting_ranks(player_index)
            elif action_type == 'claim':
                result = engine.claim_win(player_index)
            else:
                emit('error', {'message': 'Invalid action'})
                return
        except Exception as exc:
            from security import audit_security_event, current_request_id
            print(f"[MULTIPLAYER] Error executing action: {type(exc).__name__}")
            audit_security_event(
                'game_action_failure', channel='socket', category='gameplay',
                outcome='failed',
                details={'exception_type': type(exc).__name__},
            )
            emit('error', {
                'message': 'Game action could not be completed',
                'code': 'game_action_failed',
                'request_id': current_request_id(),
            })
            return {'error': 'Game action could not be completed'}

        # Persist updated engine state back to manager (important for Redis-backed storage)
        try:
            game_manager.update_game(game_id, engine)
        except Exception as e:
            print(f"[MULTIPLAYER] Warning: failed to persist game state: {e}")

        # In the optional local tournament demo, an automated opponent responds
        # after the human's move through the same engine used by real rooms.
        run_tournament_test_bot_if_needed(room, engine)

        # Get updated state
        state = engine.get_state()
        
        
        # Persist move to DB (seq_num, idempotency, payload, snapshot)
        try:
            # Determine player record (players table) for logging
            player_record = get_player_by_user_id(user_id)
            last_seq = db.session.query(db.func.max(Move.seq_num)).filter_by(bet_session_id=room.bet_session_id).scalar() or 0
            seq_num = int(last_seq) + 1
            move = Move(
                bet_session_id=room.bet_session_id,
                game_session_id=room.game_id if isinstance(room.game_id, int) else None,
                seq_num=seq_num,
                player_id=player_record.id if player_record else None,
                action_type=action_type,
                action_payload=json.dumps(action_data) if action_data is not None else None,
                result_snapshot=json.dumps(state),
                idempotency_key=idempotency_key
            )
            with db.session.begin_nested():
                db.session.add(move)
        except Exception as e:
            print(f"[MULTIPLAYER] Failed to persist move: {e}")

        result_data = action_result_data(result)
        if (room.active_roll_status and not result_data.get('error')
                and not result_data.get('penalty') and action_type in {'defend', 'draw'}):
            clear_active_roll(room)
        # Rejected moves keep the current turn's original deadline.
        next_actor = state['turn_actor']
        _record_official_event(room, state)
        room.current_turn_player = (room.player1_id, room.player2_id)[next_actor] if next_actor is not None else None
        if not result_data.get('error') and state.get('game_level') == 2:
            if action_type == 'attack' and not result_data.get('penalty'):
                room.claim_deadline = datetime.utcnow() + timedelta(seconds=7)
            elif action_type in {'defend', 'draw', 'claim'} and not result_data.get('penalty'):
                room.claim_deadline = None
        if not result_data.get('error') and (
            result_data.get('claim_submitted') or result_data.get('claim_available')
            or (state.get('game_level') == 2 and state.get('phase') == 'CLAIM')
        ):
            room.turn_deadline = datetime.utcnow() + timedelta(seconds=7)
        elif not result_data.get('error') and result_data.get('game_ready'):
            room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
        elif not result_data.get('error') and action_type not in {
            'draft_starting', 'select_starting', 'skip_starting', 'claim'
        } and not result_data.get('penalty'):
            room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
        db.session.commit()
        
        if (isinstance(result_data, dict) and not result_data.get('error')
                and action_type != 'draft_starting'):
            publish_spectator_update(
                socketio, room, state,
                action=result_data.get('penalty') or ('attack_draw' if result_data.get('turn_forfeited') else action_type),
                actor_index=actor_index,
                played_cards=public_played_cards(result, action_type),
                before_state=public_before_state, trail_crashed=result_data.get('crashed'),
                drew_card=bool(result_data.get('drawn')) if action_type == 'draw' else None,
            )

        # Check if game over
        if state.get('game_over'):
            handle_game_over(room, state, socketio)
            return {'ok': True}
        
        for player_index, pid in enumerate((room.player1_id, room.player2_id)):
            if not pid:
                continue
            is_my_turn = room.current_turn_player == pid
            print(f"[MULTIPLAYER] Broadcasting game_update to user_{pid} (player_index={player_index})")
            socketio.emit('game_update', {
                'game_state': live_player_state(state, player_index, room),
                'player_index': player_index,
                'actor_index': actor_index,
                'is_my_turn': is_my_turn,
                'action': action_type,
                'result': player_action_result(result, pid == user_id),
                'turn_deadline': room.turn_deadline.isoformat() if room.turn_deadline else None,
                'bet_total': (room.bet_amount or 0) * 2
            }, room=f"user_{pid}")
            print(f"[MULTIPLAYER] Emitted game_update to user_{pid}")
        return {'error': result_data['error']} if result_data.get('error') else {'ok': True}
    
    
    
    @socketio.on('request_pause')
    def handle_request_pause(data):
        """Request to pause the game"""
        user_id = session.get('user_id')
        room_code = data.get('room_code')
        
        room = GameRoom.query.filter_by(room_code=room_code).first()
        if not room or room.status != 'in_progress':
            emit('error', {'message': 'Cannot pause game'})
            return
        
        if not room.is_player_in_room(user_id):
            emit('error', {'message': 'You are not in this room'})
            return
        
        room.pause_requested_by = user_id
        db.session.commit()
        
        opponent_id = room.get_opponent_id(user_id)
        
        # Ask opponent for approval
        socketio.emit('pause_requested', {
            'requester_id': user_id,
            'room_code': room_code
        }, room=f"user_{opponent_id}")
        
        emit('pause_request_sent', {'message': 'Waiting for opponent approval...'})

    @socketio.on('active_roll_decision')
    def handle_active_roll_decision(data=None):
        if not isinstance(data, dict):
            return {'error': 'Invalid roll decision'}
        user_id = session.get('user_id')
        room_code = (data or {}).get('room_code')
        room = GameRoom.query.filter_by(room_code=room_code).populate_existing().with_for_update().first()
        if (not room or room.status != 'in_progress' or room.bet_type == 'real'
                or room.active_roll_status != 'offered' or room.active_roll_requested_by != user_id
                or not room.active_roll_deadline or datetime.utcnow() >= room.active_roll_deadline):
            return {'error': 'This roll offer is no longer available'}
        try:
            engine = game_manager.get_game(room.game_id)
        except KeyError:
            return {'error': 'Game state is temporarily unavailable'}
        state = engine.get_state()
        seat = 0 if user_id == room.player1_id else 1
        if state.get('phase') != 'DEFENSE' or state.get('attacker') != seat or not state.get('attack_card'):
            return {'error': 'The attack is no longer awaiting a response'}
        if (data or {}).get('accept') is True:
            room.active_roll_status = 'rolling'
            room.active_roll_deadline = datetime.utcnow() + timedelta(seconds=ACTIVE_ROLL_GRACE_SECONDS)
            room.turn_deadline = room.active_roll_deadline
            action = 'active_roll_started'
        else:
            clear_active_roll(room)
            room.turn_deadline = datetime.utcnow()
            action = 'active_roll_declined'
        db.session.commit()
        broadcast_active_roll(socketio, room, state, action)
        return {'ok': True}

    @socketio.on('acknowledge_roll_notice')
    def handle_acknowledge_roll_notice(data=None):
        user_id = session.get('user_id')
        user = db.session.get(User, user_id) if user_id else None
        if not user or not authenticated_session_is_valid(user):
            return {'error': 'Authentication required'}
        if not user.roll_notice_acknowledged_at:
            user.roll_notice_acknowledged_at = datetime.utcnow()
            db.session.commit()
        return {'ok': True}
    
    
    @socketio.on('approve_pause')
    def handle_approve_pause(data):
        """Approve pause request"""
        user_id = session.get('user_id')
        room_code = data.get('room_code')
        approved = data.get('approved', False)
        
        room = GameRoom.query.filter_by(room_code=room_code).first()
        if not room or room.status != 'in_progress':
            return
        
        if not room.is_player_in_room(user_id):
            return
        
        if not approved:
            # Pause rejected
            room.pause_requested_by = None
            db.session.commit()
            
            socketio.emit('pause_rejected', {}, room=room_code)
            return
        
        # Pause approved
        room.status = 'paused'
        room.pause_approved_by = user_id
        room.paused_at = datetime.utcnow()
        db.session.commit()
        
        publish_spectator_update(socketio, room, action='paused')
        socketio.emit('game_paused', {
            'paused_at': room.paused_at.isoformat()
        }, room=room_code)
    
    
    @socketio.on('resume_game')
    def handle_resume_game(data):
        """Resume paused game"""
        user_id = session.get('user_id')
        room_code = data.get('room_code')
        
        room = GameRoom.query.filter_by(room_code=room_code).first()
        if not room or room.status != 'paused':
            emit('error', {'message': 'Game is not paused'})
            return
        
        if not room.is_player_in_room(user_id):
            return
        
        # Both players must be connected to resume
        if not (room.player1_connected and room.player2_connected):
            emit('error', {'message': 'Both players must be online to resume'})
            return
        
        room.status = 'in_progress'
        room.pause_requested_by = None
        room.pause_approved_by = None
        room.paused_at = None
        # Reset turn deadline
        room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
        db.session.commit()
        
        publish_spectator_update(socketio, room, action='resumed')
        socketio.emit('game_resumed', {
            'turn_deadline': room.turn_deadline.isoformat()
        }, room=room_code)
    
    
    @socketio.on('reconnect_to_room')
    def handle_reconnect(data):
        """Reconnect to an active game"""
        try:
            user_id = session.get('user_id')
            room_code = data.get('room_code')
            if (
                session.get('auth_platform') == 'facebook'
                and session.get('platform_room_code') != room_code
            ):
                emit('error', {'message': 'This socket is not authorized for that game room'})
                return
            
            print(f"[MULTIPLAYER] Reconnect attempt - User: {user_id}, Room: {room_code}")
            
            if not user_id:
                emit('error', {'message': 'Not authenticated'})
                return
            
            room = GameRoom.query.filter_by(room_code=room_code).first()
            if not room:
                print(f"[MULTIPLAYER] Room {room_code} not found")
                emit('error', {'message': 'Room not found'})
                return
            
            if not room.is_player_in_room(user_id):
                print(f"[MULTIPLAYER] User {user_id} not in room {room_code}")
                emit('error', {'message': 'You are not in this room'})
                return

            live_arena = data.get('live_arena') is True
            if live_arena and (
                    not authenticated_session_is_valid(db.session.get(User, user_id))
                    or assigned_arena_player_seat(room, user_id) is None):
                return {'error': 'This match is no longer assigned to you in the arena.'}
            
            # Update connection status
            if room.player1_id == user_id:
                room.player1_connected = True
                room.player1_last_seen = datetime.utcnow()
                player_index = 0
            elif room.player2_id == user_id:
                room.player2_connected = True
                room.player2_last_seen = datetime.utcnow()
                player_index = 1
            else:
                emit('error', {'message': 'Invalid player'})
                return
            
            setup_clock_started = False
            if (room.is_tournament_game and room.status == 'in_progress'
                    and room.turn_deadline is None and room.game_id):
                try:
                    setup_engine = game_manager.get_game(room.game_id)
                    if (setup_engine.state.game_level == 2 and setup_engine.state.phase == 'SETUP'):
                        room.turn_deadline = datetime.utcnow() + timedelta(seconds=30)
                        setup_clock_started = True
                except KeyError:
                    pass
            db.session.commit()
            
            # Rejoin rooms
            join_room(room_code)
            join_room(f"user_{user_id}")
            if setup_clock_started:
                setup_state = setup_engine.get_state()
                for setup_seat, setup_user_id in enumerate((room.player1_id, room.player2_id)):
                    socketio.emit('game_update', {
                        'game_state': live_player_state(setup_state, setup_seat, room),
                        'player_index': setup_seat,
                        'actor_index': None,
                        'is_my_turn': False,
                        'turn_deadline': room.turn_deadline.isoformat(),
                        'room_code': room_code,
                        'game_id': room.game_id,
                    }, room=f'user_{setup_user_id}')
                socketio.emit('live_refresh', {'room_code': room_code}, room=LIVE_CHANNEL)

            if live_arena:
                # The arena fetches its own scoped snapshot. Joining for
                # presence must never recreate or advance the engine.
                opponent_id = room.get_opponent_id(user_id)
                if opponent_id:
                    socketio.emit('opponent_reconnected', {
                        'room_code': room_code,
                    }, room=f'user_{opponent_id}')
                return {'ok': True}
            
            print(f"[MULTIPLAYER] User {user_id} reconnected to room {room_code}, Game ID: {room.game_id}")
            
            # Send current game state
            if room.game_id:
                try:
                    engine = game_manager.get_game(room.game_id)
                except KeyError:
                    # Game not found in manager - recreate it
                    print(f"[MULTIPLAYER] Game {room.game_id} not in manager, recreating...")
                    if room.is_tournament_game and room.tournament_id:
                        from database import Tournament
                        tournament = db.session.get(Tournament, room.tournament_id)
                        if tournament and tournament.game_level == 2:
                            emit('error', {'message': 'Advanced match state is temporarily unavailable. Please contact support.'})
                            return
                    try:
                        # Recreate the game with the same settings
                        game_id, game_details = game_manager.create_game(mode="local", card_count=room.card_count)
                        # Update room with new game ID
                        room.game_id = game_id
                        db.session.commit()
                        engine = game_manager.get_game(game_id)
                        print(f"[MULTIPLAYER] Game recreated with new ID: {game_id}")
                    except Exception as e:
                        print(f"[MULTIPLAYER] ERROR recreating game: {e}")
                        emit('error', {'message': 'Failed to recreate game'})
                        return
                
                run_tournament_test_bot_if_needed(room, engine)
                state = engine.get_state()

                if state.get('game_over') and room.status != 'completed':
                    handle_game_over(room, state, socketio)

                is_my_turn = state['turn_actor'] == player_index
                
                print(f"[MULTIPLAYER] Sending game state to user {user_id}, player index {player_index}")
                opponent_id = room.get_opponent_id(user_id)
                identities = player_identities((user_id, opponent_id))
                
                emit('game_update', {
                    'game_state': live_player_state(state, player_index, room),
                    'player_index': player_index,
                    'actor_index': None,  # reconnect update has no immediate actor
                    'your_credit': identities.get(user_id, {}).get('credit'),
                    'opponent_credit': identities.get(opponent_id, {}).get('credit'),
                    'is_my_turn': is_my_turn,
                    'turn_deadline': room.turn_deadline.isoformat() if room.turn_deadline else None,
                    'room_code': room_code,
                    'game_id': room.game_id,
                    'bet_total': (room.bet_amount or 0) * 2
                })
                
                # Notify opponent
                opponent_id = room.get_opponent_id(user_id)
                if opponent_id:
                    socketio.emit('opponent_reconnected', {
                        'room_code': room_code
                    }, room=f"user_{opponent_id}")
            else:
                print(f"[MULTIPLAYER] ERROR: Room {room_code} has no game_id")
                emit('error', {'message': 'Game not started yet'})
                
        except Exception as exc:
            from security import audit_security_event, current_request_id
            print(f"[MULTIPLAYER] Reconnect error: {type(exc).__name__}")
            audit_security_event(
                'game_reconnect_failure', channel='socket', category='gameplay',
                outcome='failed',
                details={'exception_type': type(exc).__name__},
            )
            emit('error', {
                'message': 'Could not reconnect to the game',
                'code': 'game_reconnect_failed',
                'request_id': current_request_id(),
            })
        else:
            emit('reconnected', {'room': room.to_dict()})
    
    
    return socketio


# ---------------------------------------------------------------------------
# BACKGROUND TURN SWEEP
# Resolve expired opportunities without playing or drawing any player's cards.
# ---------------------------------------------------------------------------


def _auto_play_expired_room(socketio, game_manager, room, now):
    """Resolve one expired turn without playing cards for either player."""
    claim_expired = bool(room.claim_deadline and room.claim_deadline <= now)
    turn_expired = bool(room.turn_deadline and room.turn_deadline <= now)
    if (room.bet_type == 'real' or room.status != 'in_progress' or not room.game_id or
            not (claim_expired or turn_expired)):
        return

    engine = game_manager.get_game(room.game_id)
    state = engine.get_state()
    public_before_state = {key: state.get(key) for key in ('attack_card', 'attack_card_value', 'attacker', 'defender')}
    if not state or state.get('game_over'):
        return

    if claim_expired and state.get('game_level') == 2 and state['phase'] == 'DEFENSE' and not state.get('claim_submitted'):
        room.claim_deadline = None
        if state.get('claim_eligible') == state.get('attacker'):
            expired_attacker = state['attacker']
            result = engine._miss_claim(expired_attacker)
            game_manager.update_game(room.game_id, engine)
            state = engine.get_state()
            _record_official_event(room, state)
            room.current_turn_player = (room.player1_id, room.player2_id)[state['turn_actor']]
            room.turn_deadline = now + timedelta(seconds=7 if state['phase'] == 'CLAIM' else room.turn_duration_seconds)
            db.session.commit()
            publish_spectator_update(socketio, room, state, action='missed_claim', actor_index=expired_attacker)
            for seat, pid in enumerate((room.player1_id, room.player2_id)):
                socketio.emit('game_update', {
                    'game_state': live_player_state(state, seat, room), 'player_index': seat,
                    'actor_index': expired_attacker, 'is_my_turn': state['turn_actor'] == seat,
                    'action': 'missed_claim', 'result': public_action_result(result),
                    'turn_deadline': room.turn_deadline.isoformat(),
                    'bet_total': (room.bet_amount or 0) * 2,
                }, room=f'user_{pid}')
        else:
            db.session.commit()
            for seat, pid in enumerate((room.player1_id, room.player2_id)):
                socketio.emit('game_update', {
                    'game_state': live_player_state(state, seat, room), 'player_index': seat,
                    'actor_index': None, 'is_my_turn': state['turn_actor'] == seat,
                    'action': 'claim_window_expired', 'result': {'ok': True},
                    'turn_deadline': room.turn_deadline.isoformat(),
                    'bet_total': (room.bet_amount or 0) * 2,
                }, room=f'user_{pid}')
        return

    if state['phase'] == 'SETUP' and state.get('game_level') == 2:
        result = engine.expire_starting_selection()
        if result.get('error'):
            return
        game_manager.update_game(room.game_id, engine)
        state = engine.get_state()
        room.current_turn_player = room.player1_id
        room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
        db.session.commit()
        publish_spectator_update(socketio, room, state, action='starting_selection_expired')
        for seat, pid in enumerate((room.player1_id, room.player2_id)):
            socketio.emit('game_update', {
                'game_state': live_player_state(state, seat, room),
                'player_index': seat,
                'actor_index': None,
                'is_my_turn': seat == 0,
                'action': 'starting_selection_expired',
                'result': {'ok': True},
                'turn_deadline': room.turn_deadline.isoformat(),
                'bet_total': (room.bet_amount or 0) * 2,
            }, room=f'user_{pid}')
        return

    if room.active_roll_status == 'rolling' and turn_expired:
        seat = 0 if room.active_roll_requested_by == room.player1_id else 1
        if state.get('phase') != 'DEFENSE' or state.get('attacker') != seat or not state.get('attack_card'):
            clear_active_roll(room)
            db.session.commit()
            return
        engine.state.game_over = True
        engine.state.winner = seat
        engine.state.phase = 'GAME_OVER'
        engine._log(f'[ENGINE] Player {seat} wins by NO SHOW WIN')
        game_manager.update_game(room.game_id, engine)
        state = engine.get_state()
        state['win_type'] = 'no_show'
        clear_active_roll(room)
        room.turn_deadline = None
        room.claim_deadline = None
        db.session.commit()
        handle_game_over(room, state, socketio)
        return

    offer_expired = room.active_roll_status == 'offered' and turn_expired
    if offer_expired:
        clear_active_roll(room)
        # The offer expired. The ordinary timeout below resolves the attack.

    if (turn_expired and not offer_expired and not room.active_roll_status and state['phase'] == 'DEFENSE'
            and state.get('attack_card') and not state.get('claim_submitted')
            and state.get('claim_eligible') != state.get('attacker')
            and not (state.get('game_level') == 1 and is_winner(engine.players[state['attacker']]))
            and (room.player1_connected if state['attacker'] == 0 else room.player2_connected)
            and not (room.player2_connected if state['defender'] == 1 else room.player1_connected)
            and room.active_roll_requested_by is None):
        room.active_roll_status = 'offered'
        room.active_roll_requested_by = (room.player1_id, room.player2_id)[state['attacker']]
        room.active_roll_deadline = now + timedelta(seconds=ACTIVE_ROLL_OFFER_SECONDS)
        room.turn_deadline = room.active_roll_deadline
        db.session.commit()
        broadcast_active_roll(socketio, room, state, 'active_roll_offered')
        return

    player_index = state['turn_actor']
    if player_index not in (0, 1):
        return
    user_id = room.player1_id if player_index == 0 else room.player2_id
    action_type = 'turn_expired'
    action_data = {'expired_player_index': player_index}
    result = engine.expire_turn()
    if result.get('error'):
        return
    game_manager.update_game(room.game_id, engine)
    print(f"[MULTIPLAYER] Turn passed without card play for user {user_id} (room {room.room_code})")

    state = engine.get_state()
    _record_official_event(room, state)

    # Persist move to DB for history/idempotency
    try:
        player_record = get_player_by_user_id(user_id)
        last_seq = db.session.query(db.func.max(Move.seq_num)).filter_by(bet_session_id=room.bet_session_id).scalar() or 0
        seq_num = int(last_seq) + 1
        move = Move(
            bet_session_id=room.bet_session_id,
            game_session_id=room.game_id if isinstance(room.game_id, int) else None,
            seq_num=seq_num,
            player_id=player_record.id if player_record else None,
            action_type=action_type,
            action_payload=json.dumps(action_data),
            result_snapshot=json.dumps(state),
            idempotency_key=None
        )
        with db.session.begin_nested():
            db.session.add(move)
    except Exception as exc:
        print(f"[MULTIPLAYER] Failed to persist auto-play move: {exc}")

    # Advance the turn + refresh the deadline
    next_actor = state['turn_actor']
    room.current_turn_player = (room.player1_id, room.player2_id)[next_actor] if next_actor is not None else None
    room.turn_deadline = datetime.utcnow() + timedelta(
        seconds=7 if state.get('game_level') == 2 and state.get('phase') == 'CLAIM'
        else room.turn_duration_seconds
    )
    room.claim_deadline = None
    db.session.commit()

    # Notify clients that the opportunity passed; no card was auto-played.
    auto_played_card = None
    try:
        socketio.emit('turn_timeout', {
            'message': f'Player {player_index + 1} ran out of time - turn passed',
            'player_index': player_index,
            'accepted': False,
            'action': action_type,
            'auto_played_card': auto_played_card
        }, room=room.room_code)
    except Exception as exc:
        print(f"[MULTIPLAYER] Failed to emit turn_timeout: {exc}")

    result_data = action_result_data(result)
    if not result_data.get('error'):
        publish_spectator_update(
            socketio, room, state, action=action_type, actor_index=player_index,
            played_cards=public_played_cards(result, action_type),
            before_state=public_before_state, trail_crashed=result_data.get('crashed'),
        )

    if state.get('game_over'):
        handle_game_over(room, state, socketio)
        return

    for pidx, pid in enumerate((room.player1_id, room.player2_id)):
        if not pid:
            continue
        is_my_turn = room.current_turn_player == pid
        print(f"[MULTIPLAYER] Broadcasting auto-play game_update to user_{pid} (player_index={pidx})")
        socketio.emit('game_update', {
            'game_state': live_player_state(state, pidx, room),
            'player_index': pidx,
            'actor_index': player_index,
            'is_my_turn': is_my_turn,
            'action': action_type,
            'result': public_action_result(result),
            'turn_deadline': room.turn_deadline.isoformat(),
            'bet_total': (room.bet_amount or 0) * 2
        }, room=f"user_{pid}")

def process_expired_room_turns(socketio, game_manager, grace_seconds=0):
    """Pass expired turns without playing or drawing cards for players."""
    if socketio is None or game_manager is None:
        return
    now = datetime.utcnow()
    cutoff = now - timedelta(seconds=grace_seconds)
    try:
        room_ids = db.session.query(GameRoom.id).filter(
            GameRoom.status == 'in_progress',
            db.or_(GameRoom.turn_deadline <= cutoff, GameRoom.claim_deadline <= cutoff),
        ).all()
    finally:
        # The scheduler has a long-lived app context. End the read transaction
        # even when no rooms are due, so MySQL's next sweep sees fresh deadlines.
        db.session.rollback()

    for (room_id,) in room_ids:
        try:
            room = GameRoom.query.filter_by(id=room_id).populate_existing().with_for_update().first()
            if room is not None:
                _auto_play_expired_room(socketio, game_manager, room, cutoff)
        except KeyError as exc:
            if exc.args == ('Game not found',):
                last_log = _missing_game_last_log.get(room_id)
                if last_log is None or cutoff - last_log >= timedelta(hours=1):
                    print(f"[MULTIPLAYER] Missing game state for expired room id {room_id}; "
                          "room left unchanged for review")
                    _missing_game_last_log[room_id] = cutoff
            else:
                print(f"[MULTIPLAYER] Auto-play sweep error for room id {room_id}: {exc}")
        except Exception as exc:
            print(f"[MULTIPLAYER] Auto-play sweep error for room id {room_id}: {exc}")
        finally:
            db.session.rollback()
