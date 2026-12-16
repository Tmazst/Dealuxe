"""Server-authored, replayable Ref Mvelo result explanations."""
import json

from database import Move, User


def build_win_ruling(room, state):
    winner = state.get('winner')
    if winner not in (0, 1):
        return None
    users = [User.query.get(room.player1_id), User.query.get(room.player2_id)]
    names = [user.username if user else f'Player {seat + 1}' for seat, user in enumerate(users)]
    hands = state.get('hands') or {}
    final_hands = [list(hands.get(seat, hands.get(str(seat), []))) for seat in (0, 1)]
    win_log = next((line for line in reversed(state.get('ui_log') or []) if 'wins by ' in line), '')
    win_type = win_log.split('wins by ', 1)[1].replace(' WIN', '').strip().lower() if win_log else state.get('win_type', 'normal')
    if win_type == 'normal':
        win_type = 'dealuxe' if state.get('game_level') == 2 else 'standard'
    penalties = []
    seen = set()
    try:
        official_events = json.loads(room.official_history or '[]')
    except (TypeError, ValueError):
        official_events = []
    if not official_events and room.bet_session_id:
        for move in Move.query.filter_by(bet_session_id=room.bet_session_id).order_by(Move.seq_num).all():
            try:
                event = (json.loads(move.result_snapshot or '{}').get('official_event') or {})
            except (TypeError, ValueError):
                continue
            official_events.append(event)
    for event in official_events:
        key = event.get('id')
        if key is None or key in seen or event.get('code') not in {'wrong_claim', 'wrong_defense', 'attack_draw', 'missed_claim'}:
            continue
        seen.add(key)
        offender = event.get('offender')
        penalties.append({
            'player': names[offender] if offender in (0, 1) else 'Player',
            'reason': event.get('message', ''),
            'ruling': event.get('penalty', ''),
        })
    rank_hands = [', '.join(card.split(' of ')[0] for card in hand) or 'no cards' for hand in final_hands]
    explanations = {
        'dealuxe': 'The attacker played an attack card, kept a winning hand made from A, 2 and 3, claimed the win, and the defender did not stop that claim.',
        'crazy escape': 'The attacker played their final card, claimed the empty-hand win, and the defender did not stop that claim.',
        'escape': 'The defender answered the attack with cards adding to its value, kept a winning hand, and claimed the escape win.',
        'trail': 'The final trail was resolved in the winner’s favour under Rule 8.',
        'turnover': 'The turn reached the winner with a qualifying hand, and they claimed it before their opportunity expired.',
        'standard': 'The winning hand met the Level 1 rules when the exchange ended.',
        'no show': 'The defender did not respond to the attack during the turn, and did not defend or draw during the three-minute roll period.',
    }
    reason = explanations.get(win_type.replace('_', ' '), 'The final hand met the winning condition for this match.')
    if state.get('game_level') != 2:
        reason = {
            'dealuxe': 'The attacker played an attack card and their remaining hand met the A, 2 and 3 winning rule.',
            'escape': 'The defender answered the attack with cards adding to its value and their remaining hand met the winning rule.',
            'crazy escape': 'The attacker played their final card and completed an empty-hand win.',
        }.get(win_type.replace('_', ' '), reason)
    message = (
        f'{names[winner]} wins by {win_type.replace("_", " ")} win. {reason} '
        f'At the decision, {names[0]} held {rank_hands[0]}; '
        f'{names[1]} held {rank_hands[1]}. '
        f'{len(penalties)} referee penalt{"y" if len(penalties) == 1 else "ies"} were recorded.'
    )
    return {
        'title': f'Ref Mvelo: {names[winner]} wins',
        'message': message,
        'win_type': win_type,
        'reason': reason,
        'winner_id': (room.player1_id, room.player2_id)[winner],
        'players': [
            {'name': names[seat], 'user_id': (room.player1_id, room.player2_id)[seat], 'cards': final_hands[seat]}
            for seat in (0, 1)
        ],
        'penalties': penalties,
    }
