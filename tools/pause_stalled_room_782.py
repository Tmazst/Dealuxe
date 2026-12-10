"""Inspect, pause, or resume the 2026-12-10 mayib / Do More incident.

Run the pause action on the VPS BEFORE restarting the web service with the
turnover-claim codec fix. Resume only after both players reconnect and agree to
continue; that gives Do More a fresh 60-second attack turn.
"""

import argparse
from copy import deepcopy
import os
from pathlib import Path
import sys
from datetime import datetime, timedelta
import time


ROOM_CODE = 'OCPRO7'
ROOM_ID = 782
MATCH_ID = 777
PLAYER_IDS = (63, 26)  # mayib, Do More


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--pause', action='store_true', help='Pause the verified live room')
    action.add_argument('--resume', action='store_true', help='Resume with a fresh turn deadline')
    parser.add_argument('--both-ready', action='store_true', help='Confirm both players agreed to resume')
    args = parser.parse_args()
    if args.both_ready and not args.resume:
        parser.error('--both-ready is only valid with --resume')

    # This maintenance process must not launch its own timeout scheduler.
    os.environ['DEALUXE_BROADCAST_WORKER'] = '1'
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app import app, socketio
    from database import db, GameRoom, TournamentMatch
    from game.state_codec import encode_session, GameStateCodecError
    from services.spectator_service import publish_spectator_update

    with app.app_context():
        room = GameRoom.query.filter_by(id=ROOM_ID, room_code=ROOM_CODE).with_for_update().first()
        match = db.session.get(TournamentMatch, MATCH_ID)
        if (room is None or match is None or match.game_room_id != ROOM_ID
                or room.match_id != MATCH_ID or (room.player1_id, room.player2_id) != PLAYER_IDS):
            parser.error('Room, match, or participant identity changed; no action taken')
        manager = app.extensions['game_manager']
        engine = manager.get_game(room.game_id)
        state = engine.get_state()
        counts = tuple(len(state['hands'][seat]) for seat in (0, 1))
        print(f'Room {room.id} {room.room_code}; match {match.id} status={match.status}; '
              f'room_status={room.status}; bet_type={room.bet_type}; phase={state["phase"]}; '
              f'attacker={state["attacker"]}; cards={counts}; '
              f'current_turn_player={room.current_turn_player}; '
              f'turn_seconds={room.turn_duration_seconds}; '
              f'connected=({bool(room.player1_connected)}, {bool(room.player2_connected)}); '
              f'turn_deadline={room.turn_deadline}')
        if not (args.pause or args.resume):
            print('Inspection only. Use --pause before deployment; use --resume --both-ready afterward.')
            return
        if (match.status != 'in_progress' or room.bet_type != 'tournament' or state['game_level'] != 2
                or state['phase'] != 'ATTACK' or state['attacker'] != 1
                or state['defender'] != 0 or state['winner'] is not None
                or state['claim_eligible'] is not None or counts != (0, 3)
                or room.current_turn_player != PLAYER_IDS[1]
                or room.turn_duration_seconds != 60
                or room.claim_deadline is not None):
            parser.error('The incident state has changed; no action taken')
        if args.pause:
            if (room.status != 'in_progress' or room.turn_deadline is None
                    or room.turn_deadline >= datetime.utcnow()):
                parser.error('Room is not in the expected expired live state; no action taken')
            room.status = 'paused'
            room.paused_at = datetime.utcnow()
            db.session.commit()
            publish_spectator_update(socketio, room, state, action='paused')
            socketio.emit('game_paused', {'paused_at': room.paused_at.isoformat()}, room=room.room_code)
            print('Paused room 782. Cards, roles, match result, and entry balances are unchanged.')
            return
        if not args.both_ready:
            parser.error('Resume requires --both-ready after both players agree')
        if room.status != 'paused' or not (room.player1_connected and room.player2_connected):
            parser.error('Room must be paused and both players must be connected; no action taken')
        probe = deepcopy(engine)
        probe.state.phase = 'CLAIM'
        probe.state.attacker = 0
        probe.state.defender = 1
        probe.state.claim_eligible = 0
        probe.state.claim_kind = 'turnover'
        probe.state.claim_submitted = False
        try:
            encode_session({
                'engine': probe, 'players': probe.players, 'mode': 'local',
                'status': 'active', 'card_count': room.card_count,
                'created_at': time.time(),
            })
        except GameStateCodecError as exc:
            parser.error(f'Turnover codec probe rejected ({exc.code}); room remains paused')
        room.status = 'in_progress'
        room.pause_requested_by = None
        room.pause_approved_by = None
        room.paused_at = None
        room.turn_deadline = datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds)
        db.session.commit()
        publish_spectator_update(socketio, room, state, action='resumed')
        socketio.emit('game_resumed', {'turn_deadline': room.turn_deadline.isoformat()}, room=room.room_code)
        print(f'Resumed room 782. Do More has {room.turn_duration_seconds} seconds to attack.')


if __name__ == '__main__':
    main()
