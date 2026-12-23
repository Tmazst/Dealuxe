"""Server-authoritative competitive leaderboard ledger and ranking."""

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json

from flask import current_app

from database import (
    db, GameRoom, LeagueCreditEvent, LeagueGameResult, LeaguePlayerStats,
    Move, Player, Transaction, User, WalletAdjustment,
    TX_PROMOTIONAL_CREDIT, TX_REFERRAL_REWARD,
)
from services.player_credit_rank_service import credit_rank


RULES_VERSION = 1
ZERO = Decimal('0')
SCORE_QUANTUM = Decimal('0.01')
GP_QUANTUM = Decimal('0.0001')
CP_QUANTUM = Decimal('0.01')


def enabled():
    return bool(current_app.config.get(
        'COMPETITIVE_LEADERBOARD_ENABLED',
        current_app.config.get('LEAGUE_RANKING_ENABLED', False),
    ))


def _decimal(value):
    return Decimal(str(value or 0))


def _stats_rows(player_ids):
    """Lock projection rows in stable order to reduce cross-game deadlocks."""
    rows = {}
    for player_id in sorted({int(value) for value in player_ids}):
        row = LeaguePlayerStats.query.filter_by(player_id=player_id).with_for_update().one_or_none()
        if row is None:
            values = {
                'player_id': player_id, 'games_played': 0, 'games_won': 0,
                'games_lost': 0, 'game_points': ZERO, 'credit_points': ZERO,
                'rules_version': RULES_VERSION, 'updated_at': datetime.utcnow(),
            }
            if db.engine.dialect.name == 'mysql':
                from sqlalchemy.dialects.mysql import insert
                db.session.execute(insert(LeaguePlayerStats).values(**values).prefix_with('IGNORE'))
            elif db.engine.dialect.name == 'sqlite':
                from sqlalchemy.dialects.sqlite import insert
                db.session.execute(
                    insert(LeaguePlayerStats).values(**values).on_conflict_do_nothing(
                        index_elements=['player_id'],
                    )
                )
            else:
                db.session.add(LeaguePlayerStats(**values))
                db.session.flush()
            row = LeaguePlayerStats.query.filter_by(
                player_id=player_id,
            ).with_for_update().one()
        rows[player_id] = row
    return rows


def _hand_count(state, seat):
    hands = (state or {}).get('hands') or {}
    hand = hands.get(seat, hands.get(str(seat)))
    if not isinstance(hand, (list, tuple)):
        raise ValueError('Final server hand state is unavailable')
    return len(hand)


def _percentage(initial_count, remaining):
    initial = max(1, int(initial_count or 0))
    cleared = max(0, min(initial, initial - int(remaining)))
    return ((Decimal(cleared) * Decimal('100')) / Decimal(initial)).quantize(
        SCORE_QUANTUM, rounding=ROUND_HALF_UP,
    )


def record_completed_game(room, state):
    """Record one played room and update both projections in this transaction."""
    if not enabled():
        return None
    if room is None or room.id is None:
        raise ValueError('A persisted game room is required')

    locked_room = GameRoom.query.filter_by(id=room.id).with_for_update().one()
    existing = LeagueGameResult.query.filter_by(game_room_id=locked_room.id).first()
    if existing is not None:
        return existing
    if (
        locked_room.status != 'completed'
        or locked_room.completed_at is None
        or locked_room.player1_id is None
        or locked_room.player2_id is None
        or locked_room.winner_id not in (locked_room.player1_id, locked_room.player2_id)
    ):
        raise ValueError('Only a valid completed two-player room can enter the leaderboard')

    players = Player.query.filter(Player.user_id.in_((
        locked_room.player1_id, locked_room.player2_id,
    ))).all()
    by_user = {player.user_id: player for player in players}
    if len(by_user) != 2:
        raise ValueError('Both leaderboard participants require player profiles')

    winner_user_id = locked_room.winner_id
    loser_user_id = (
        locked_room.player2_id
        if winner_user_id == locked_room.player1_id else locked_room.player1_id
    )
    winner_seat = 0 if winner_user_id == locked_room.player1_id else 1
    loser_seat = 1 - winner_seat
    winner_remaining = _hand_count(state, winner_seat)
    loser_remaining = _hand_count(state, loser_seat)
    winner_score = _percentage(locked_room.card_count, winner_remaining)
    loser_score = _percentage(locked_room.card_count, loser_remaining)
    game_points = ((winner_score - loser_score) / Decimal('10')).quantize(
        GP_QUANTUM, rounding=ROUND_HALF_UP,
    )

    source = {
        'room_id': locked_room.id,
        'winner_user_id': winner_user_id,
        'card_count': int(locked_room.card_count or 0),
        'final_hands': [winner_remaining, loser_remaining],
        'completed_at': locked_room.completed_at.isoformat(),
        'rules_version': RULES_VERSION,
    }
    result = LeagueGameResult(
        game_room_id=locked_room.id,
        tournament_match_id=locked_room.match_id,
        game_type=(
            'tournament' if locked_room.is_tournament_game
            else 'friendly' if _decimal(locked_room.bet_amount) > ZERO
            else 'practice'
        ),
        player1_id=by_user[locked_room.player1_id].id,
        player2_id=by_user[locked_room.player2_id].id,
        winner_player_id=by_user[winner_user_id].id,
        loser_player_id=by_user[loser_user_id].id,
        winner_final_score=winner_score,
        loser_final_score=loser_score,
        winner_game_points=game_points,
        status='valid',
        rules_version=RULES_VERSION,
        source_hash=sha256(json.dumps(source, sort_keys=True).encode('utf-8')).hexdigest(),
        completed_at=locked_room.completed_at,
    )
    db.session.add(result)

    winner = by_user[winner_user_id]
    loser = by_user[loser_user_id]
    stats = _stats_rows((winner.id, loser.id))
    stats[winner.id].games_played += 1
    stats[winner.id].games_won += 1
    stats[winner.id].game_points = _decimal(stats[winner.id].game_points) + game_points
    stats[winner.id].updated_at = datetime.utcnow()
    stats[loser.id].games_played += 1
    stats[loser.id].games_lost += 1
    stats[loser.id].updated_at = datetime.utcnow()
    db.session.flush()
    return result


def record_historical_game_without_score(room):
    """Backfill G/W/L fairly when no authoritative historical score survived."""
    count = max(1, int(room.card_count or 0))
    result = record_completed_game(room, {'hands': {0: [None] * count, 1: [None] * count}})
    if result is not None:
        result.exclusion_reason = 'historical_score_unavailable'
    return result


def backfill_historical_games(*, apply=False):
    """Audit or import completed rooms; never invent unavailable historical Gp."""
    report = {
        'candidates': 0, 'already_recorded': 0, 'with_final_state': 0,
        'without_final_state': 0, 'invalid': 0, 'applied': 0,
    }
    rooms = GameRoom.query.filter_by(status='completed').order_by(GameRoom.id).all()
    for room in rooms:
        if (
            room.completed_at is None or room.player1_id is None or room.player2_id is None
            or room.winner_id not in (room.player1_id, room.player2_id)
        ):
            report['invalid'] += 1
            continue
        report['candidates'] += 1
        if LeagueGameResult.query.filter_by(game_room_id=room.id).first() is not None:
            report['already_recorded'] += 1
            continue

        state = None
        if room.bet_session_id:
            move = Move.query.filter_by(bet_session_id=room.bet_session_id).filter(
                Move.result_snapshot.isnot(None),
            ).order_by(Move.seq_num.desc(), Move.id.desc()).first()
            if move is not None:
                try:
                    candidate = json.loads(move.result_snapshot)
                    if candidate.get('game_over') and candidate.get('winner') in (0, 1):
                        _hand_count(candidate, 0)
                        _hand_count(candidate, 1)
                        state = candidate
                except (TypeError, ValueError, json.JSONDecodeError):
                    state = None
        bucket = 'with_final_state' if state is not None else 'without_final_state'
        report[bucket] += 1
        if apply:
            if state is not None:
                record_completed_game(room, state)
            else:
                record_historical_game_without_score(room)
            report['applied'] += 1
    return report


def backfill_historical_credits(*, apply=False):
    """Classify lifetime awards conservatively; ambiguous reversals stay for review."""
    report = {
        'eligible_transactions': 0, 'eligible_manual_awards': 0,
        'excluded_welcome': 0, 'ambiguous_transactions': 0,
        'ambiguous_reversals': 0, 'already_recorded': 0, 'applied': 0,
    }
    transactions = Transaction.query.filter(
        Transaction.amount > 0,
        Transaction.balance_type.in_(('promotional', 'fake')),
        Transaction.status == 'completed',
        Transaction.transaction_type.in_((TX_PROMOTIONAL_CREDIT, TX_REFERRAL_REWARD)),
    ).order_by(Transaction.id).all()
    for transaction in transactions:
        description = (transaction.description or '').strip()
        reference = transaction.external_ref_id or transaction.id
        key = f'transaction:{reference}'
        if LeagueCreditEvent.query.filter_by(event_key=key).first() is not None:
            report['already_recorded'] += 1
            continue
        if description in {
            'Version 3 registration promotional credit',
            'One-time account promotional credit claim',
        } or str(transaction.external_ref_id or '').startswith('account-promo-50:'):
            report['excluded_welcome'] += 1
            continue
        eligible = (
            transaction.transaction_type == TX_REFERRAL_REWARD
            or str(transaction.external_ref_id or '').startswith('pilot-prize:')
        )
        if not eligible:
            report['ambiguous_transactions'] += 1
            continue
        report['eligible_transactions'] += 1
        if apply:
            record_credit_award(
                key, transaction.player_id, transaction.amount,
                'referral_reward' if transaction.transaction_type == TX_REFERRAL_REWARD
                else 'tournament_promotional_prize',
                source_id=reference, reason=description,
                occurred_at=transaction.created_at,
            )
            report['applied'] += 1

    adjustments = WalletAdjustment.query.filter(
        WalletAdjustment.balance_type.in_(('promotional', 'fake')),
    ).order_by(WalletAdjustment.id).all()
    for adjustment in adjustments:
        if adjustment.delta < 0:
            report['ambiguous_reversals'] += 1
            continue
        if adjustment.delta <= 0:
            continue
        key = f'wallet-adjustment:{adjustment.id}'
        if LeagueCreditEvent.query.filter_by(event_key=key).first() is not None:
            report['already_recorded'] += 1
            continue
        report['eligible_manual_awards'] += 1
        if apply:
            player = Player.query.filter_by(user_id=adjustment.user_id).one_or_none()
            if player is None:
                report['ambiguous_transactions'] += 1
                continue
            record_credit_award(
                key, player.id, adjustment.delta, 'manual_award',
                source_id=adjustment.id, admin_user_id=adjustment.admin_user_id,
                reason=adjustment.reason, occurred_at=adjustment.created_at,
            )
            report['applied'] += 1
    return report


def record_credit_award(
    event_key, player_id, amount, source_type, *, source_id=None,
    admin_user_id=None, reason=None, occurred_at=None,
):
    """Record one eligible lifetime promotional award without changing its wallet."""
    if not enabled():
        return None
    amount = _decimal(amount).quantize(CP_QUANTUM, rounding=ROUND_HALF_UP)
    if amount <= ZERO:
        raise ValueError('Eligible leaderboard credit must be positive')
    existing = LeagueCreditEvent.query.filter_by(event_key=str(event_key)).first()
    if existing is not None:
        return existing

    player_id = int(player_id)
    event = LeagueCreditEvent(
        event_key=str(event_key), player_id=player_id, source_type=str(source_type),
        source_id=str(source_id) if source_id is not None else None,
        amount=amount, status='eligible', admin_user_id=admin_user_id,
        reason=reason, occurred_at=occurred_at or datetime.utcnow(),
    )
    db.session.add(event)
    stats = _stats_rows((player_id,))[player_id]
    stats.credit_points = _decimal(stats.credit_points) + amount
    stats.updated_at = datetime.utcnow()
    db.session.flush()
    return event


def reverse_credit_award(original_event_key, reversal_event_key, *, reason=None, occurred_at=None):
    """Reverse one eligible award exactly once, without touching wallet balances."""
    if not enabled():
        return None
    existing = LeagueCreditEvent.query.filter_by(event_key=str(reversal_event_key)).first()
    if existing is not None:
        return existing
    original = LeagueCreditEvent.query.filter_by(
        event_key=str(original_event_key), status='eligible',
    ).with_for_update().one_or_none()
    if original is None:
        raise ValueError('Eligible original leaderboard credit event not found')

    original.status = 'reversed'
    reversal = LeagueCreditEvent(
        event_key=str(reversal_event_key), player_id=original.player_id,
        source_type='reversal', source_id=original.event_key,
        amount=-_decimal(original.amount), status='reversal',
        reversed_event_id=original.id, reason=reason,
        occurred_at=occurred_at or datetime.utcnow(),
    )
    db.session.add(reversal)
    stats = _stats_rows((original.player_id,))[original.player_id]
    stats.credit_points = max(ZERO, _decimal(stats.credit_points) - _decimal(original.amount))
    stats.updated_at = datetime.utcnow()
    db.session.flush()
    return reversal


def ranked_players(*, limit=None, include_unranked=True):
    """Return players ranked by game results, credits and verified referrals."""
    rows = db.session.query(User, Player, LeaguePlayerStats).join(
        Player, Player.user_id == User.id,
    ).outerjoin(
        LeaguePlayerStats, LeaguePlayerStats.player_id == Player.id,
    ).filter(User.is_active.is_(True)).all()

    output = []
    for user, player, stats in rows:
        games = int(stats.games_played or 0) if stats else 0
        wins = int(stats.games_won or 0) if stats else 0
        losses = int(stats.games_lost or 0) if stats else 0
        gp = _decimal(stats.game_points if stats else 0)
        # Displayed Cp remains the current spendable promotional-credit balance.
        # Verified referral points contribute privately to Po and are never
        # returned as a leaderboard field.
        cp = max(ZERO, _decimal(player.promotional_credit_balance)).quantize(
            CP_QUANTUM, rounding=ROUND_HALF_UP,
        )
        referral_points = Decimal(max(0, int(user.verified_referral_count or 0))) * Decimal('10')
        credit_contribution = (cp + referral_points) / Decimal('10')
        overall = (
            Decimal(wins)
            + (Decimal(games) / Decimal('10'))
            + Decimal(wins - losses)
            + credit_contribution
            + gp
        )
        output.append({
            'user_id': user.id,
            'player_id': player.id,
            'username': user.username,
            'profile_image_path': user.profile_image_path,
            'legacy_rank': credit_rank(player.promotional_credit_balance),
            'games_played': games,
            'games_won': wins,
            'games_lost': losses,
            'game_points': gp,
            'credit_points': cp,
            'points_overall': overall,
            'win_percentage': (
                (Decimal(wins) * Decimal('100') / Decimal(games)).quantize(SCORE_QUANTUM)
                if games else ZERO
            ),
            'ranked': games > 0,
        })

    ranked = [row for row in output if row['ranked']]
    ranked.sort(key=lambda row: (
        -row['points_overall'], -row['game_points'], -row['games_won'],
        -row['win_percentage'], row['player_id'],
    ))
    for position, row in enumerate(ranked, 1):
        row['position'] = position
    if limit is not None:
        ranked = ranked[:max(0, int(limit))]
    if not include_unranked:
        return ranked
    unranked = [row for row in output if not row['ranked']]
    unranked.sort(key=lambda row: (row['username'].casefold(), row['player_id']))
    for row in unranked:
        row['position'] = None
    return ranked + unranked


def rebuild_player_stats(player_id):
    """Recalculate one projection solely from authoritative leaderboard ledgers."""
    player_id = int(player_id)
    if db.session.get(Player, player_id) is None:
        raise LookupError('Player not found')
    stats = _stats_rows((player_id,))[player_id]
    won = LeagueGameResult.query.filter_by(
        winner_player_id=player_id, status='valid',
    ).all()
    lost = LeagueGameResult.query.filter_by(
        loser_player_id=player_id, status='valid',
    ).all()
    credits = LeagueCreditEvent.query.filter_by(
        player_id=player_id, status='eligible',
    ).all()
    stats.games_won = len(won)
    stats.games_lost = len(lost)
    stats.games_played = len(won) + len(lost)
    stats.game_points = sum((_decimal(row.winner_game_points) for row in won), ZERO)
    stats.credit_points = sum((_decimal(row.amount) for row in credits), ZERO)
    stats.rules_version = RULES_VERSION
    stats.updated_at = datetime.utcnow()
    db.session.flush()
    return stats


def rebuild_all_stats():
    """Rebuild every existing player projection without changing ledger rows."""
    rebuilt = 0
    for (player_id,) in db.session.query(Player.id).order_by(Player.id).all():
        rebuild_player_stats(player_id)
        rebuilt += 1
    return rebuilt


def serialize_number(value, places=4):
    """JSON-safe decimal without binary floating-point calculation drift."""
    decimal_value = _decimal(value)
    return format(decimal_value.quantize(Decimal(1).scaleb(-places)), 'f')
