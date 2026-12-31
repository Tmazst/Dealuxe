from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import random
import re

from flask import Blueprint, abort, request, jsonify, session, current_app, send_from_directory
from flask_socketio import emit, join_room, leave_room
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from database import (
    db,
    Tournament,
    TournamentParticipant,
    TournamentBracket,
    TournamentMatch,
    TournamentShowControl,
    TournamentPrizePool,
    TournamentSchedule,
    CupQualification,
    MatchRoll,
    AdminAuditLog,
    Dispute,
    User,
    Player,
    create_tournament_record,
    add_tournament_participant,
    log_transaction,
    TX_ENTRY_FEE,
    TX_PRIZE_AWARD,
    TX_REFUND,
)
from services.promotional_credit_service import (
    debit_tournament_entry,
    reverse_tournament_entry,
    award_tournament_prize,
    tournament_entry_balance_type,
    tournament_has_funding_conflict,
    ENTRY_FUNDING_CONFLICT,
)
from services.cup_qualification_service import award_cup_qualification
from services.public_profile_image_service import tournament_profile_image_url as _tournament_profile_image_url
from services.cup_event_service import serialize_cup_event_details
from services.tournament_broadcast_service import (
    queue_tournament_created, queue_tournament_started, queue_tournament_results,
)
from services import platform_treasury as treasury
from services.tournament_prize_service import ENTRY_FEES, LEGACY_PLACE_PCTS, calculate_prizes, prize_preview, duel_prize_schedule
from services.tournament_show_service import fixture_start_error
from services.festive_entry_pass_service import (
    PAYMENT_METHOD as FESTIVE_PASS_PAYMENT_METHOD,
    available_pass,
    campaign_public_active,
    pass_status,
    redeem_signup_pass,
    refund_signup_pass,
)
from services.player_credit_rank_service import player_identities, public_credit_summary
from services.real_money_eligibility import cash_eligibility_issue


tournament_bp = Blueprint('tournament', __name__, url_prefix='/api/tournaments')

# Set by ``init_tournament_events`` during application startup.  Keeping the
# Socket.IO instance here lets the REST and callback-driven flows notify the
# same clients as the WebSocket handlers.
_socketio = None

def _get_current_user_id():
    return session.get('user_id')


def _tournament_room(tournament_id):
    return f'tournament_{tournament_id}'


def _locks_when_full(tournament):
    """Return whether a full open bracket should start automatically.

    The explicit auto-lock switch and the ``seats_filled`` start option both
    mean the same thing once the final seat is occupied.  Treating them as
    unrelated previously left full tournaments stuck in the waiting room when
    the creator selected "When seats are filled" but did not also tick the
    auto-lock checkbox.
    """
    schedule = tournament.schedule
    if schedule is not None and schedule.start_option == 'host_controlled':
        return False
    return bool(
        tournament.is_auto_lock
        or (schedule is not None and schedule.start_option == 'seats_filled')
    )


def _recover_full_waiting_tournament(tournament):
    """Lock a previously stuck full waiting-room tournament when it is seen."""
    if tournament.status != 'open' or not _locks_when_full(tournament):
        return False
    registered = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).count()
    if registered < tournament.max_players:
        return False
    ok, _error = _perform_tournament_lock(tournament)
    return ok


def _lock_consensus_info(tournament):
    """Vote status for manual-lock consensus (D3).

    Only non-creator registered participants vote. When every voter has voted,
    the tournament may be locked early at its current player count.
    """
    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).all()
    if tournament.prize_schedule and len(participants) < tournament.max_players:
        return {'mode': 'waiting_for_full', 'votes_needed': 0, 'votes_received': 0, 'consensus_reached': False}
    voters_needed = [p for p in participants if p.user_id != tournament.creator_id]
    votes_received = sum(1 for p in voters_needed if p.lock_voted)
    return {
        'mode': 'auto' if _locks_when_full(tournament) else 'manual',
        'votes_needed': len(voters_needed),
        'votes_received': votes_received,
        'consensus_reached': bool(voters_needed and votes_received >= len(voters_needed)),
    }


def _perform_tournament_lock(tournament, *, allow_host_controlled=False, target_capacity=None, actor_id=None):
    """Lock a tournament at its current player count and build its bracket.

    Shared by the creator/admin lock path and the manual-lock consensus path.
    Mirrors the existing lock behaviour (status -> locked, then the bracket
    builder transitions the tournament into 'in_progress' with scheduled matches).
    """
    tournament = Tournament.query.filter_by(id=tournament.id).populate_existing().with_for_update().one()
    if tournament.status != 'open':
        return False, 'Tournament already locked or completed'
    if tournament.schedule and tournament.schedule.start_option == 'host_controlled':
        if not allow_host_controlled:
            return False, 'Only the administrator can start this live tournament'
        registered = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, status='registered',
        ).count()
        if target_capacity is not None:
            if (
                target_capacity != 8
                or tournament.max_players != 16
                or tournament.tournament_type != 'deluxe'
                or tournament.entry_fee <= 0
                or not tournament.is_promotional
                or tournament.entry_balance_type != 'real'
                or tournament.prize_schedule is not None
            ):
                return False, 'This tournament cannot be reduced to eight players'

            if not _cash_prizes_enabled(tournament):
                return False, 'Cash payouts must be enabled before reducing a paid live tournament'

            paid_count = TournamentParticipant.query.filter_by(
                tournament_id=tournament.id,
                status='registered',
                payment_status='completed',
                payment_method='wallet',
                paid_amount=tournament.entry_fee,
            ).count()

            if registered != 8 or paid_count != 8:
                return False, 'Exactly eight fully paid players are required'

            if (
                tournament.current_player_count != 8
                or Decimal(str(tournament.prize_pool_amount)) != 8 * Decimal(str(tournament.entry_fee))
            ):
                return False, 'Participant or prize pool totals require review'

            if (
                TournamentBracket.query.filter_by(tournament_id=tournament.id).first()
                or TournamentMatch.query.filter_by(tournament_id=tournament.id).first()
            ):
                return False, 'Tournament fixtures already exist'

        elif registered != tournament.max_players:
            return False, f'All {tournament.max_players} seats must be filled'
    elif target_capacity is not None:
        return False, 'Capacity reduction requires a live host-controlled tournament'
    if tournament_has_funding_conflict(tournament):
        return False, ENTRY_FUNDING_CONFLICT
    if tournament.prize_schedule and not current_app.config.get('REAL_MONEY_ENABLED'):
        return False, 'Paid tournament starts are paused'
    if tournament.prize_schedule:
        entries = _cleared_prize_entries(tournament)
        if len(entries) != tournament.max_players:
            return False, 'All paid seats must be filled before starting this tournament'
        if treasury.hosted(tournament) and not treasury.live():
            return False, 'Treasury tournaments are paused'
        contribution = Decimal(tournament.prize_schedule.get('contribution', 0)) / 100
        tournament.prize_pool_amount = float(contribution + sum(Decimal(str(entry.paid_amount)) for entry in entries))
    participant_count = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).count()
    if participant_count < 2:
        return False, 'At least two paid players are required'

    if target_capacity == 8:
        tournament.max_players = 8
        tournament.tournament_type = 'premium'
        db.session.add(AdminAuditLog(
            admin_user_id=actor_id,
            action='tournament.reduce_capacity',
            entity_type='tournament',
            entity_id=tournament.id,
            summary='Live tournament reduced from 16 to 8 players',
            details='Existing registrations and payments preserved',
        ))

    tournament.current_player_count = participant_count
    tournament.status = 'locked'
    tournament.locked_at = datetime.utcnow()
    tournament.locked_player_count = participant_count
    _build_bracket(tournament)
    db.session.commit()

    _announce_tournament_locked(tournament)
    return True, None


def _announce_tournament_locked(tournament, countdown=3):
    """Notify every waiting-room client that the tournament is locked/starting.

    Emits ``tournament_locked`` (lock UI + countdown), ``tournament_starting``
    (auto-redirect to the bracket) and ``tournament_updated`` (public refresh).
    """
    if _socketio is None:
        return
    summary = _serialize_tournament(tournament)
    room = _tournament_room(tournament.id)
    _socketio.emit('tournament_locked', {'tournament': summary}, room=room)
    _socketio.emit('tournament_starting', {'countdown': countdown}, room=room)
    _socketio.emit('tournament_updated', summary, room=room)
    _socketio.emit('tournament_updated', summary, to=None)


def _parse_custom_time(custom_time_str, now):
    """Parse 'HH:MM' (or 'HHMM') into the next occurrence within 24h."""
    if not custom_time_str:
        raise ValueError('Custom start time is required (HH:MM, e.g. 13:30)')
    text = str(custom_time_str).strip().replace(':', '').replace('.', '')
    if not (text.isdigit() and len(text) == 4):
        raise ValueError('Custom start time must be HH:MM, e.g. 13:30')
    hours, minutes = int(text[:2]), int(text[2:])
    if hours > 23 or minutes > 59:
        raise ValueError('Custom start time must be a valid HH:MM time')
    candidate = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate, f'{hours:02d}:{minutes:02d}'


def _resolve_schedule_time(start_option, custom_time_str=None):
    """Validate a start option and return (scheduled_start_at, normalized_option, custom_time_str).

    Raises ValueError on invalid input. `scheduled_start_at` is None for 'seats_filled'.
    """
    if start_option not in START_OPTIONS:
        raise ValueError('Invalid start option')
    now = datetime.utcnow()
    if start_option == 'seats_filled':
        return None, 'seats_filled', None
    if start_option in COUNTDOWN_MINUTES:
        return now + timedelta(minutes=COUNTDOWN_MINUTES[start_option]), start_option, None
    if start_option == 'custom':
        scheduled_at, custom_str = _parse_custom_time(custom_time_str, now)
        if scheduled_at - now >= timedelta(hours=MAX_SCHEDULE_DELAY_HOURS):
            raise ValueError('Scheduled start must be within the next 24 hours')
        return scheduled_at, 'custom', custom_str
    raise ValueError('Invalid start option')


def _serialize_schedule(schedule):
    if schedule is None:
        return {
            'start_option': 'seats_filled',
            'scheduled_start_at': None,
            'custom_time_str': None,
            'fallback_option': 'seats_filled',
        }
    scheduled_at = schedule.scheduled_start_at.isoformat() if schedule.scheduled_start_at else None
    if scheduled_at and schedule.fallback_option == 'cancel_refund':
        scheduled_at += 'Z'  # The database stores UTC without an offset.
    return {
        'start_option': schedule.start_option,
        'scheduled_start_at': scheduled_at,
        'custom_time_str': schedule.custom_time_str,
        'fallback_option': schedule.fallback_option,
    }


def _schedule_message(tournament):
    """Human-readable scheduling message shown when players join a tournament."""
    schedule = tournament.schedule
    if schedule and schedule.start_option == 'host_controlled':
        advertised = schedule.scheduled_start_at + timedelta(hours=2) if schedule.scheduled_start_at else None
        time_label = advertised.strftime('%d %b at %H:%M SAST') if advertised else 'the advertised time'
        return (f'{tournament.tournament_name} is advertised for {time_label}. The administrator starts the '
                f'{tournament.max_players}-player bracket when the live broadcast is ready.')
    if tournament.prize_schedule and schedule and schedule.scheduled_start_at:
        if tournament.status == 'cancelled':
            return 'Tournament cancelled. Paid entries are returned to your uMshova wallet.'
        deadline = (schedule.scheduled_start_at + timedelta(hours=2)).strftime('%d %b at %H:%M SAST')
        return f'All seats must be paid by {deadline}. If the bracket does not fill, entries are refunded to your uMshova wallet.'
    if schedule is None or schedule.start_option == 'seats_filled':
        return 'This tournament will start as soon as all seats are filled.'
    if schedule.scheduled_start_at:
        start_time = schedule.scheduled_start_at + timedelta(hours=2) if tournament.is_promotional else schedule.scheduled_start_at
        start_local = start_time.strftime('%H:%M') + (' SAST' if tournament.is_promotional else '')
        return (
            f'This tournament is scheduled to start at {start_local} '
            f'({schedule.start_option.replace("in_", "in ").replace("_", " ")}). '
            'If seats are not filled by then, it will start as soon as they are.'
        )
    return 'This tournament will start as soon as all seats are filled.'


def _serialize_tournament(tournament, creator_identities=None):
    """Return the stable, UI-facing tournament contract."""
    if creator_identities is None:
        creator_identities = player_identities((tournament.creator_id,))
    creator = creator_identities.get(tournament.creator_id, {})
    current_players = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered'
    ).count()
    return {
        'id': tournament.id,
        'is_promotional': bool(tournament.is_promotional),
        'show_event': bool(tournament.schedule and tournament.schedule.start_option == 'host_controlled'),
        'wallet_payouts_enabled': not tournament.is_promotional or bool(tournament.promotional_wallet_payouts),
        'code': tournament.tournament_code,
        'name': tournament.tournament_name,
        'type': tournament.tournament_type,
        'max_players': tournament.max_players,
        'card_count': tournament.card_count,
        'game_level': tournament.game_level,
        'turn_duration_seconds': tournament.turn_duration_seconds,
        'current_players': current_players,
        'entry_fee': tournament.entry_fee,
        'prize_pool': tournament.prize_pool_amount,
        'prize_preview': prize_preview(tournament),
        'entry_balance_type': tournament_entry_balance_type(tournament, pilot_default=_is_pilot_economy_enabled()),
        'prize_funding': (tournament.prize_schedule or {}).get('funding') or (
            'points' if _is_promotional_tournament(tournament) else 'player' if _cash_prizes_enabled(tournament) else None),
        'cash_prizes_enabled': _cash_prizes_enabled(tournament),
        'creator': creator.get('username'),
        'creator_credit': creator.get('credit'),
        'creator_id': tournament.creator_id,
        'status': tournament.status,
        'is_auto_lock': tournament.is_auto_lock,
        'lock': _lock_consensus_info(tournament),
        'schedule': _serialize_schedule(tournament.schedule),
        'schedule_message': _schedule_message(tournament),
        'players_needed': max(tournament.max_players - current_players, 0),
        'created_at': tournament.created_at.isoformat() if tournament.created_at else None,
        'completed_at': tournament.completed_at.isoformat() if tournament.completed_at else None,
        'event': (
            serialize_cup_event_details(tournament)
            if tournament.tournament_type == 'cup' else None
        ),
        'cup_creation_mode': tournament.cup_creation_mode,
        'cup_allocations': ({
            'bracket_winner': int(tournament.cup_qualifier_seats or 0),
            'admin_invite': int(tournament.cup_admin_invite_seats or 0),
            'sponsor': int(tournament.cup_sponsor_seats or 0),
            'testing': int(tournament.cup_testing_seats or 0),
        } if tournament.tournament_type == 'cup' else None),
        # Final placement list (1st/2nd/3rd + prize amounts) once completed,
        # None otherwise — drives the results podium on the tournament cards.
        'podium': _serialize_podium(tournament),
    }


def _serialize_tournament_detail(tournament):
    """Add economy presentation metadata to the detailed tournament contract."""
    detail = tournament.to_dict()
    qualification = CupQualification.query.filter_by(
        source_tournament_id=tournament.id
    ).first()
    detail.update({
        'prize_preview': prize_preview(tournament),
        'lock': _lock_consensus_info(tournament),
        'schedule': _serialize_schedule(tournament.schedule),
        'schedule_message': _schedule_message(tournament),
        'entry_balance_type': tournament_entry_balance_type(tournament, pilot_default=_is_pilot_economy_enabled()),
        'cash_prizes_enabled': _cash_prizes_enabled(tournament),
        'cup_qualification': qualification.to_dict() if qualification else None,
    })
    return detail


def _emit_tournament_updated(tournament):
    """Broadcast a public tournament summary when the real-time layer exists."""
    if _socketio is not None:
        _socketio.emit('tournament_updated', _serialize_tournament(tournament),
                       room=_tournament_room(tournament.id))
        _socketio.emit('tournament_updated', _serialize_tournament(tournament), to=None)


def _emit_match_complete(tournament, match):
    if _socketio is not None:
        _socketio.emit('match_complete', _serialize_match(match),
                       room=_tournament_room(tournament.id))


def _can_manage_tournament(tournament, user_id):
    if not user_id:
        return False
    if tournament.creator_id == user_id:
        return True
    user = User.query.get(user_id)
    return bool(user and (user.is_admin or user.is_super_admin))


def _can_view_tournament_members(tournament, user_id):
    if _can_manage_tournament(tournament, user_id):
        return True
    return TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user_id, status='registered'
    ).first() is not None


# Official entry fee (scope mandates E10 per player, server-enforced).
ENTRY_FEE = 10.00

# Allowed tournament sizes per type (scope mandates these exact sizes).
MAX_PLAYERS_BY_TYPE = {'duel': 2, 'standard': 4, 'premium': 8, 'deluxe': 16}

# -----------------------------
# START-TIME SCHEDULING (user feature: schedule the tournament start)
# -----------------------------
START_OPTIONS = ('seats_filled', 'in_5min', 'in_10min', 'in_20min', 'custom')
COUNTDOWN_MINUTES = {'in_5min': 5, 'in_10min': 10, 'in_20min': 20}
MAX_SCHEDULE_DELAY_HOURS = 24
ROLL_COUNTDOWN_SECONDS = 600  # 10 minutes for the no-show roll game


def _is_pilot_economy_enabled():
    return bool(
        current_app.config.get('PILOT_MODE', False)
        and current_app.config.get('PILOT_CREDITS_ENABLED', False)
    )


def _is_promotional_tournament(tournament):
    """Identify tournaments that settle entirely in promotional credits."""
    return tournament_entry_balance_type(tournament) == 'promotional'


def _has_paid_entries(tournament_id):
    return _paid_entries(tournament_id).first() is not None


def _paid_entries(tournament_id):
    return TournamentParticipant.query.filter(
        TournamentParticipant.tournament_id == tournament_id,
        TournamentParticipant.payment_method.in_(('wallet', 'mojapos', FESTIVE_PASS_PAYMENT_METHOD)),
        TournamentParticipant.payment_status == 'completed',
        TournamentParticipant.paid_amount > 0,
    )


def _cleared_prize_entries(tournament):
    return TournamentParticipant.query.filter(
        TournamentParticipant.tournament_id == tournament.id,
        TournamentParticipant.status == 'registered',
        TournamentParticipant.payment_method.in_(('wallet', 'mojapos', FESTIVE_PASS_PAYMENT_METHOD)),
        TournamentParticipant.payment_status == 'completed',
        TournamentParticipant.paid_amount == tournament.entry_fee,
    ).order_by(TournamentParticipant.user_id).with_for_update().all()


def _cash_prizes_enabled(tournament):
    """Cup and promotional pilot tournaments never advertise cash prizes."""
    if not current_app.config.get('REAL_MONEY_ENABLED'):
        return False
    if tournament.is_promotional and not tournament.promotional_wallet_payouts:
        return False
    if tournament.tournament_type == 'cup':
        return bool(current_app.config.get('CUP_CASH_PAYOUTS_ENABLED', False))
    if _is_promotional_tournament(tournament):
        return False
    return True


def _local_debit_entry(player, amount, tournament_id):
    """Record a wallet debit as part of the caller's registration transaction."""
    balance_before = player.real_balance
    player.real_balance = round(balance_before - amount, 2)
    player.total_wagered += amount
    player.deduct_spending(amount)
    log_transaction(
        player_id=player.id,
        transaction_type=TX_ENTRY_FEE,
        amount=amount,
        balance_type='real',
        balance_before=balance_before,
        balance_after=player.real_balance,
        description=f'Tournament entry #{tournament_id}',
        tournament_id=tournament_id,
        commit=False,
        status='completed',
    )


def _charge_tournament_entry(user_id, tournament, entry_balance_type):
    """Debit the tournament's own wallet type in the registration transaction."""
    player = Player.query.filter_by(user_id=user_id).populate_existing().with_for_update().first()
    if player is None:
        return False, {'error': 'Player wallet not found'}

    amount = tournament.entry_fee
    tournament_id = tournament.id
    if entry_balance_type == 'promotional':
        try:
            result = debit_tournament_entry(player, amount, tournament_id)
        except ValueError as exc:
            return False, {'error': str(exc)}
        return True, {
            'payment_method': 'promotional_credit',
            'promotional_credit_balance': result['balance'],
            'debited': result['debited'],
        }

    if (entry_balance_type != 'real' or not current_app.config.get('REAL_MONEY_ENABLED')
            or _is_pilot_economy_enabled()):
        return False, {'error': 'Paid tournament entries are paused'}
    issue = cash_eligibility_issue(player.user)
    if issue:
        return False, {'error': issue.message, 'cash_issue': issue.as_dict()}

    if treasury.hosted(tournament):
        if not treasury.live():
            return False, {'error': 'Treasury tournaments are paused'}
        if amount == 0:
            return True, {'payment_method': 'wallet', 'debited': False}
    # An issued 24-hour pass remains redeemable after the campaign closes.
    # Its E2 is debited from the configured root wallet, never from the player.
    if tournament.tournament_type != 'duel' and available_pass(user_id, amount, lock=True):
        try:
            return True, redeem_signup_pass(user_id, tournament)
        except ValueError as exc:
            return False, {'code': 'festive_fund_unavailable', 'error': str(exc)}

    if current_app.config.get('MOJAPOS_MOCK_MODE'):
        return False, {'error': 'Paid tournament entries are paused'}

    balance = player.real_balance or 0.0
    if balance < amount:
        return False, {
            'code': 'insufficient_real_wallet',
            'error': f'This entry costs E{amount:.2f} and your real wallet has E{balance:.2f}. Top up your real wallet before entering.',
        }
    if not player.can_spend(amount):
        return False, {'error': 'Daily spending limit reached (E50/day)'}

    _local_debit_entry(player, amount, tournament_id)
    return True, {'payment_method': 'wallet'}


def _ensure_prize_pool(tournament):
    """Refresh placement amounts using the tournament's saved percentages."""
    amounts, platform = calculate_prizes(tournament.prize_pool_amount, tournament.prize_schedule)
    percentages = tournament.prize_schedule['placements'] if tournament.prize_schedule else LEGACY_PLACE_PCTS
    if tournament.prize_schedule and tournament.status == 'locked':
        tournament.prize_platform_amount = platform
    TournamentPrizePool.query.filter_by(tournament_id=tournament.id).delete()
    rows = []
    for placement, (pct, amount) in enumerate(zip(percentages, amounts), 1):
        row = TournamentPrizePool(
            tournament_id=tournament.id,
            placement=placement,
            prize_percentage=float(pct),
            prize_amount=float(amount),
            status='pending',
        )
        db.session.add(row)
        rows.append(row)
    db.session.flush()
    return rows


def _create_match_for_bracket(bracket, tournament, card_count=None):
    """Create a playable match row for a bracket whose two seats are filled."""
    if bracket.player1_id is not None and bracket.player2_id is not None:
        match = TournamentMatch(
            tournament_id=tournament.id,
            bracket_id=bracket.id,
            player1_id=bracket.player1_id,
            player2_id=bracket.player2_id,
            status='scheduled',
            card_count=tournament.card_count if card_count is None else card_count,
            bet_amount=tournament.entry_fee,
        )
        db.session.add(match)
        db.session.flush()
        bracket.match_id = match.id
        bracket.status = 'scheduled'
        return match
    return None


def _record_hybrid_matching_shadow(tournament, participant_user_ids, legacy_seed_order):
    """Observe a proposed seed order after the legacy bracket is safely committed."""
    if not (
        current_app.config.get('HYBRID_ENABLED', False)
        and current_app.config.get('HYBRID_PROFILE_ENABLED', False)
        and current_app.config.get('HYBRID_MATCHING_SHADOW_ENABLED', False)
    ):
        return None
    try:
        from hybrid.shadow import record_shadow_audit
        return record_shadow_audit(
            tournament,
            participant_user_ids,
            legacy_seed_order,
            current_app.config,
        )
    except Exception as exc:
        # The live legacy bracket is already committed and must never be
        # rolled back or delayed by an observational Hybrid failure.
        db.session.rollback()
        print(
            f'[HYBRID] Shadow audit skipped for tournament #{tournament.id}: '
            f'{type(exc).__name__}'
        )
        return None


def _prepare_hybrid_live_seed(tournament, participant_user_ids, legacy_seed_order):
    """Return an optional validated live proposal; any problem keeps legacy seeds."""
    if not (
        current_app.config.get('HYBRID_ENABLED', False)
        and current_app.config.get('HYBRID_PROFILE_ENABLED', False)
        and current_app.config.get('HYBRID_MATCHING_ENABLED', False)
        and tournament.tournament_type in {'standard', 'premium', 'deluxe'}
    ):
        return list(legacy_seed_order), None
    try:
        from hybrid.shadow import evaluate_matching
        result, duration_ms = evaluate_matching(
            tournament, participant_user_ids, current_app.config
        )
        proposed = list(result.seed_order)
        if (
            result.legacy_fallback_recommended
            or len(proposed) != len(participant_user_ids)
            or set(proposed) != set(participant_user_ids)
        ):
            return list(legacy_seed_order), (result, duration_ms)
        return proposed, (result, duration_ms)
    except Exception as exc:
        print(
            f'[HYBRID] Live matching fell back for tournament #{tournament.id}: '
            f'{type(exc).__name__}'
        )
        return list(legacy_seed_order), None


def _record_hybrid_live_audit(tournament, legacy_seed_order, decision):
    if decision is None:
        return None
    try:
        from hybrid.shadow import persist_match_audit
        result, duration_ms = decision
        return persist_match_audit(
            tournament, result, legacy_seed_order, 'live', duration_ms
        )
    except Exception as exc:
        db.session.rollback()
        print(
            f'[HYBRID] Live audit skipped for tournament #{tournament.id}: '
            f'{type(exc).__name__}'
        )
        return None
def _build_bracket(tournament):
    """Create bracket rows and match records for a tournament.

    Generates a single-elimination bracket tree (with byes for non-full locks),
    names the rounds correctly (Semi-Final / Final), shuffles the seeds, and
    adds a third-place playoff fed by the two semi-final losers.
    """
    existing_brackets = TournamentBracket.query.filter_by(tournament_id=tournament.id).all()
    if existing_brackets:
        return existing_brackets
    if tournament_has_funding_conflict(tournament):
        return []

    participants = (_cleared_prize_entries(tournament) if tournament.prize_schedule else
                    TournamentParticipant.query.filter_by(
                        tournament_id=tournament.id, status='registered'
                    ).order_by(TournamentParticipant.registered_at.asc()).all())

    if len(participants) < 2:
        return []

    participant_user_ids = [p.user_id for p in participants]
    legacy_seed_order = list(participant_user_ids)
    random.shuffle(legacy_seed_order)
    players, live_decision = _prepare_hybrid_live_seed(
        tournament, participant_user_ids, legacy_seed_order
    )

    # Normalise to a power-of-two bracket size, padding with None (byes).
    size = 2
    while size < len(players):
        size *= 2
    seeds = players + [None] * (size - len(players))

    total_rounds = size.bit_length() - 1  # 2 ->1, 4->2, 8->3, 16->4

    # Use names that stay meaningful as the bracket grows to 64 players.
    round_names = []
    for round_number in range(1, total_rounds + 1):
        players_remaining = size // (2 ** (round_number - 1))
        if players_remaining == 2:
            round_names.append('Final')
        elif players_remaining == 4:
            round_names.append('Semi-Final')
        elif players_remaining == 8:
            round_names.append('Quarter-Final')
        else:
            round_names.append(f'Round of {players_remaining}')

    bracket_rows = {}  # (round_number, match_number) -> TournamentBracket

    # Round 1 slots from the padded seeds.
    current_slots = [[seeds[i], seeds[i + 1]] for i in range(0, size, 2)]

    for r in range(1, total_rounds + 1):
        num_matches = len(current_slots)
        for m_idx in range(num_matches):
            p1, p2 = current_slots[m_idx]
            bracket = TournamentBracket(
                tournament_id=tournament.id,
                round_number=r,
                round_name=round_names[r - 1],
                match_number=m_idx + 1,
                player1_id=p1,
                player2_id=p2,
                status='pending',
            )
            db.session.add(bracket)
            db.session.flush()
            bracket_rows[(r, m_idx + 1)] = bracket

            if p1 is not None and p2 is not None:
                _create_match_for_bracket(bracket, tournament)
            elif p1 is not None or p2 is not None:
                # Bye: the lone player auto-advances.
                winner = p1 if p1 is not None else p2
                bracket.winner_id = winner
                bracket.status = 'completed'
                bracket.completed_at = datetime.utcnow()

        # Build the next round slots from this round's known winners (byes).
        if r < total_rounds:
            next_slots = [[None, None] for _ in range(num_matches // 2)]
            for g in range(0, num_matches, 2):
                b1 = bracket_rows.get((r, g + 1))
                b2 = bracket_rows.get((r, g + 2))
                w1 = b1.winner_id if b1 else None
                w2 = b2.winner_id if b2 else None
                next_slots[g // 2][0] = w1
                next_slots[g // 2][1] = w2
            current_slots = next_slots

    # Fill playable matches for rounds > 1 whose two players are already known
    # (auto-advanced byes), e.g. a direct into the Final.
    for key, bracket in list(bracket_rows.items()):
        if key[0] >= 2 and bracket.match_id is None \
           and bracket.player1_id is not None and bracket.player2_id is not None \
           and bracket.status != 'completed':
            _create_match_for_bracket(bracket, tournament)

    # A third-place game requires two real semi-final losers.  A tournament
    # locked with only three players has a bye, so creating this row would
    # leave it permanently unplayable and prevent finalization.
    needs_third_place = not tournament.prize_schedule or len(tournament.prize_schedule['placements']) >= 3
    if needs_third_place and total_rounds >= 2 and len(players) >= 4:
        third_bracket = TournamentBracket(
            tournament_id=tournament.id,
            round_number=total_rounds + 1,
            round_name='Third-Place',
            match_number=1,
            player1_id=None,
            player2_id=None,
            status='pending',
        )
        db.session.add(third_bracket)
        db.session.flush()

    # Authoritative prize recalculation at lock/start.
    _ensure_prize_pool(tournament)

    tournament.status = 'in_progress'
    tournament.started_at = datetime.utcnow()
    queue_tournament_started(tournament)
    db.session.commit()

    _record_hybrid_live_audit(tournament, legacy_seed_order, live_decision)

    _record_hybrid_matching_shadow(
        tournament,
        participant_user_ids,
        legacy_seed_order,
    )

    return TournamentBracket.query.filter_by(tournament_id=tournament.id).all()


def _get_username(user_id):
    if not user_id:
        return None
    user = User.query.get(user_id)
    return user.username if user else None


def _serialize_podium(tournament):
    """Return the final placement list (1st/2nd/3rd + prize amounts).

    Only meaningful once the tournament is completed. Returns None for
    open/locked/in-progress tournaments so list payloads stay lean.
    """
    if tournament.status != 'completed':
        return None

    rows = {
        row.placement: row
        for row in TournamentPrizePool.query.filter_by(
            tournament_id=tournament.id
        ).all()
    }
    qualification = CupQualification.query.filter_by(
        source_tournament_id=tournament.id
    ).first()
    placements = [(1, tournament.winner_id), (2, tournament.runner_up_id), (3, tournament.third_place_id)]
    if tournament.prize_schedule and 4 in rows:
        placements.append((4, rows[4].user_id))
    identities = player_identities(user_id for _, user_id in placements)
    return [
        {
            'placement': placement,
            'user_id': user_id,
            'username': identities.get(user_id, {}).get('username'),
            'credit': identities.get(user_id, {}).get('credit'),
            'amount': round(rows[placement].prize_amount, 2) if placement in rows else 0.0,
            'qualification_status': (
                qualification.status
                if placement == 1 and qualification is not None
                else None
            ),
            'cup_event_key': (
                qualification.event_key
                if placement == 1 and qualification is not None
                else None
            ),
        }
        for placement, user_id in placements if user_id or not tournament.prize_schedule
    ]


def _serialize_participant(participant):
    player = participant.user.player if participant.user else None
    return {
        'user_id': participant.user_id,
        'username': _get_username(participant.user_id),
        'is_creator': participant.user_id == participant.tournament.creator_id,
        'status': participant.status,
        'payment_status': participant.payment_status,
        'lock_voted': bool(participant.lock_voted),
        'paid_amount': participant.paid_amount,
        'registered_at': participant.registered_at.isoformat() if participant.registered_at else None,
        **public_credit_summary(player),
    }


def _withdraw_participant(tournament, participant, *, notify_player=False):
    """Release the seat and reserve the paid entry for admin review."""
    tournament = Tournament.query.filter_by(id=tournament.id).populate_existing().with_for_update().one()
    db.session.refresh(participant)
    if tournament.status != 'open':
        return False, 'Tournament has already been locked'
    if participant.status != 'registered':
        return False, 'You are not an active tournament participant'
    if participant.payment_status != 'completed':
        participant.status = 'withdrawn'
        participant.withdrew_at = datetime.utcnow()
        return True, None
    amount = participant.paid_amount if participant.paid_amount is not None else tournament.entry_fee
    participant.status = 'withdrawn'
    participant.withdrew_at = datetime.utcnow()
    tournament.current_player_count = max(0, tournament.current_player_count - 1)
    if amount > 0:
        participant.paid_amount = amount
        tournament.prize_pool_amount = max(0.0, round(tournament.prize_pool_amount - amount, 2))
        method = participant.payment_method or 'wallet'
        if method == FESTIVE_PASS_PAYMENT_METHOD:
            refund_signup_pass(participant)
            participant.payment_status = 'refunded'
            _ensure_prize_pool(tournament)
            return True, None
        participant.payment_status = 'refund_pending'
        reference = participant.transaction_id or participant.external_payment_id
        description = f'Automatic withdrawal refund for tournament #{tournament.id}: {amount:.2f} ({method}).'
        if reference:
            description += f' Payment reference: {reference}.'
        dispute = Dispute(
            user_id=participant.user_id,
            tournament_id=tournament.id,
            category='tournament_refund',
            description=description,
        )
        db.session.add(dispute)
        if notify_player:
            from services.wallet_notification_service import queue_tournament_withdrawal

            db.session.flush()
            queue_tournament_withdrawal(
                participant.user_id, dispute.id, tournament.tournament_name, amount, method,
            )
    _ensure_prize_pool(tournament)
    return True, None


def approve_withdrawal_refund(participant, *, refund_reference=None):
    """Return the approved entry fee to the player's Dealuxe wallet."""
    amount = participant.paid_amount
    if amount is None or amount <= 0:
        raise ValueError('The original paid amount is missing')
    player = Player.query.filter_by(user_id=participant.user_id).populate_existing().with_for_update().first()
    if player is None:
        raise ValueError('Player wallet not found')
    tournament_id = participant.tournament_id
    if participant.payment_method == FESTIVE_PASS_PAYMENT_METHOD:
        refund_signup_pass(participant)
    elif participant.payment_method == 'promotional_credit':
        if not reverse_tournament_entry(player, amount, tournament_id):
            raise ValueError('The original points entry could not be reversed')
    else:
        if not current_app.config.get('REAL_MONEY_ENABLED'):
            raise ValueError('Real-wallet refunds are paused')
        balance_before = player.real_balance
        player.real_balance += amount
        if participant.payment_method != 'mojapos':
            player.total_wagered = max(0.0, player.total_wagered - amount)
            player.daily_spending_amount = max(0.0, player.daily_spending_amount - amount)
        log_transaction(
            player_id=player.id,
            transaction_type=TX_REFUND,
            amount=amount,
            balance_type='real',
            balance_before=balance_before,
            balance_after=player.real_balance,
            description=f'Tournament entry refund #{tournament_id}',
            tournament_id=tournament_id,
            commit=False,
            status='completed',
            external_ref_id=refund_reference or (
                f'tournament-refund:{participant.id}:{participant.payment_completed_at:%Y%m%d%H%M%S%f}'
                if participant.payment_completed_at else f'tournament-refund:{participant.id}'
            ),
        )

    participant.payment_status = 'refunded'


def cancel_open_funded_tournament(tournament, *, when_underfilled=False, admin_id=None):
    """Cancel and return cleared entries atomically. Caller owns the commit."""
    tournament = Tournament.query.filter_by(id=tournament.id).populate_existing().with_for_update().one()
    if tournament.status == 'cancelled':
        return False
    if tournament.status != 'open':
        raise ValueError('This funded tournament has started and cannot be cancelled automatically')
    if tournament_has_funding_conflict(tournament):
        raise ValueError(ENTRY_FUNDING_CONFLICT)
    if when_underfilled and len(_cleared_prize_entries(tournament)) == tournament.max_players:
        return False
    credit_entry = tournament.entry_balance_type == 'promotional'
    payment_methods = ('promotional_credit',) if credit_entry else (
        'wallet', 'mojapos', FESTIVE_PASS_PAYMENT_METHOD,
    )
    entries = TournamentParticipant.query.filter(
        TournamentParticipant.tournament_id == tournament.id,
        TournamentParticipant.payment_method.in_(payment_methods),
        TournamentParticipant.payment_status == 'completed',
    ).order_by(TournamentParticipant.user_id).all()
    if treasury.hosted(tournament):
        treasury.close_reservation(tournament, cancel=True, admin=admin_id)
    for participant in entries:
        if tournament.entry_fee == 0 and treasury.hosted(tournament):
            participant.payment_status = 'refunded'
        else:
            approve_withdrawal_refund(participant)
        participant.status = 'withdrawn'
        participant.withdrew_at = datetime.utcnow()
    # Pending collections remain pending so a late signed success can be refunded.
    tournament.status = 'cancelled'
    tournament.completed_at = datetime.utcnow()
    tournament.current_player_count = 0
    tournament.prize_pool_amount = 0.0
    if tournament.prize_schedule:
        tournament.prize_platform_amount = Decimal('0.00')
    _ensure_prize_pool(tournament)
    return True


def _serialize_bracket(bracket, identities):
    player1_avatar_url = _tournament_profile_image_url(
        bracket.tournament_id, bracket.player1_id
    )
    player2_avatar_url = _tournament_profile_image_url(
        bracket.tournament_id, bracket.player2_id
    )
    return {
        'id': bracket.id,
        'round_number': bracket.round_number,
        'round_name': bracket.round_name,
        'match_number': bracket.match_number,
        'player1_id': bracket.player1_id,
        'player2_id': bracket.player2_id,
        'player1_name': identities.get(bracket.player1_id, {}).get('username'),
        'player2_name': identities.get(bracket.player2_id, {}).get('username'),
        'player1_credit': identities.get(bracket.player1_id, {}).get('credit'),
        'player2_credit': identities.get(bracket.player2_id, {}).get('credit'),
        'player1_avatar_url': player1_avatar_url,
        'player2_avatar_url': player2_avatar_url,
        'status': bracket.status,
        'winner_id': bracket.winner_id,
        'winner_name': identities.get(bracket.winner_id, {}).get('username'),
        'winner_credit': identities.get(bracket.winner_id, {}).get('credit'),
        'match_id': bracket.match_id,
        'started_at': bracket.started_at.isoformat() if bracket.started_at else None,
        'completed_at': bracket.completed_at.isoformat() if bracket.completed_at else None,
    }


def _serialize_match(match, identities=None):
    if identities is None:
        identities = player_identities((match.player1_id, match.player2_id, match.winner_id))
    room_code = None
    player1_connected = False
    player2_connected = False
    if match.game_room_id:
        from database import GameRoom
        room = GameRoom.query.get(match.game_room_id)
        if room:
            room_code = room.room_code
            player1_connected = bool(room.player1_connected)
            player2_connected = bool(room.player2_connected)

    roll = MatchRoll.query.filter_by(match_id=match.id, status='rolling').first()
    return {
        'id': match.id,
        'bracket_id': match.bracket_id,
        'game_room_id': match.game_room_id,
        'room_code': room_code,
        'watch_url': f'/watch/{room_code}' if room_code and match.status in {'in_progress', 'completed'} else None,
        'player1_id': match.player1_id,
        'player2_id': match.player2_id,
        'player1_name': identities.get(match.player1_id, {}).get('username'),
        'player2_name': identities.get(match.player2_id, {}).get('username'),
        'player1_credit': identities.get(match.player1_id, {}).get('credit'),
        'player2_credit': identities.get(match.player2_id, {}).get('credit'),
        'status': match.status,
        'winner_id': match.winner_id,
        'loser_id': match.loser_id,
        'winner_name': identities.get(match.winner_id, {}).get('username'),
        'winner_credit': identities.get(match.winner_id, {}).get('credit'),
        'bet_amount': match.bet_amount,
        'card_count': match.card_count,
        'scheduled_for': match.scheduled_for.isoformat() if match.scheduled_for else None,
        'started_at': match.started_at.isoformat() if match.started_at else None,
        'completed_at': match.completed_at.isoformat() if match.completed_at else None,
        'win_type': match.win_type,
        'has_official_ruling': bool(match.official_ruling),
        'player1_connected': player1_connected,
        'player2_connected': player2_connected,
        'roll': {
            'status': roll.status if roll else None,
            'requested_by': roll.requested_by if roll else None,
            'deadline': roll.deadline.isoformat() if roll and roll.deadline else None,
        },
    }


@tournament_bp.route('/<int:tournament_id>/matches/<int:match_id>/ruling', methods=['GET'])
def match_official_ruling(tournament_id, match_id):
    """Share the completed result; reveal final cards only to its players."""
    match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament_id).first_or_404()
    if match.status != 'completed' or not match.official_ruling:
        return jsonify({'error': 'No referee ruling is available for this match'}), 404
    try:
        ruling = json.loads(match.official_ruling)
    except (TypeError, ValueError):
        return jsonify({'error': 'The referee ruling is unavailable'}), 500
    if _get_current_user_id() not in {match.player1_id, match.player2_id}:
        ruling = {**ruling, 'message': f"{ruling.get('title', 'Ref Mvelo')} by {ruling.get('win_type', 'standard').replace('_', ' ')} win. {len(ruling.get('penalties', []))} penalties were recorded.", 'players': [
            {'name': player['name'], 'user_id': player['user_id']}
            for player in ruling.get('players', [])
        ]}
    return jsonify({'ruling': ruling})


def _build_rounds(tournament):
    brackets = TournamentBracket.query.filter_by(tournament_id=tournament.id).order_by(
        TournamentBracket.round_number, TournamentBracket.match_number
    ).all()
    identities = player_identities(
        user_id for bracket in brackets for user_id in (bracket.player1_id, bracket.player2_id, bracket.winner_id)
    )
    rounds = {}
    for bracket in brackets:
        entry = _serialize_bracket(bracket, identities)
        rounds.setdefault(bracket.round_number, {
            'round_number': bracket.round_number,
            'round_name': bracket.round_name,
            'matches': []
        })['matches'].append(entry)
    return [rounds[key] for key in sorted(rounds.keys())]


def _tournament_stats(tournament, matches, participants):
    completed = sum(1 for m in matches if m.status == 'completed')
    scheduled = sum(1 for m in matches if m.status in {'scheduled', 'pending'})
    return {
        'participant_count': len(participants),
        'total_matches': len(matches),
        'completed_matches': completed,
        'scheduled_matches': scheduled,
        'current_status': tournament.status,
        'prize_pool_amount': tournament.prize_pool_amount,
    }


def _known_tournament_placements(tournament):
    """Return the placements decided by the final and third-place match so far."""
    placements = {
        1: tournament.winner_id,
        2: tournament.runner_up_id,
        3: tournament.third_place_id,
    }
    if tournament.tournament_type == 'cup' or (
        tournament.third_place_id and tournament.prize_schedule
        and len(tournament.prize_schedule['placements']) == 4
    ):
        third_place_match = db.session.query(TournamentMatch).join(
            TournamentBracket,
            TournamentMatch.bracket_id == TournamentBracket.id,
        ).filter(
            TournamentMatch.tournament_id == tournament.id,
            TournamentBracket.round_name == 'Third-Place',
            TournamentMatch.status == 'completed',
        ).populate_existing().with_for_update().first()
        if third_place_match and third_place_match.loser_id:
            placements[4] = third_place_match.loser_id
    return {placement: user_id for placement, user_id in placements.items() if user_id}


def _award_tournament_placements(tournament, placements, *, cash_prizes=False,
                                 promotional_economy=False, finalizing=False, funding=None):
    """Settle known placements in the caller's tournament-locked transaction."""
    awarded = False
    # Keep wallet lock order consistent when players overlap across tournaments.
    for placement, user_id in sorted(placements.items(), key=lambda item: item[1]):
        row = TournamentPrizePool.query.filter_by(
            tournament_id=tournament.id, placement=placement
        ).populate_existing().with_for_update().first()
        amount = row.prize_amount if row else 0.0

        participant = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, user_id=user_id
        ).first()
        if participant:
            participant.final_placement = placement
            if finalizing:
                participant.status = 'active'

        if row and row.status == 'awarded':
            continue
        if row:
            row.user_id = user_id
        if not (cash_prizes or promotional_economy):
            continue

        # Pilot prizes mirror cash values as non-withdrawable credits.
        if amount > 0 and (not tournament.is_promotional or tournament.promotional_wallet_payouts):
            player = Player.query.filter_by(user_id=user_id).populate_existing().with_for_update().first()
            if player is None:
                # Keep the prize pending so the scheduler can retry the credit.
                if treasury.hosted(tournament):
                    raise ValueError('Missing prize wallet')
                if cash_prizes:
                    continue
            elif promotional_economy:
                award_tournament_prize(player, amount, tournament.id, placement)
            else:
                balance_before = player.real_balance
                player.real_balance = float(Decimal(str(balance_before)) + Decimal(str(amount)))
                player.total_winnings = round((player.total_winnings or 0) + amount, 2)
                log_transaction(
                    player_id=player.id,
                    transaction_type=TX_PRIZE_AWARD,
                    amount=amount,
                    balance_type='real',
                    balance_before=balance_before,
                    balance_after=player.real_balance,
                    description=f'Tournament #{tournament.id} prize (placement {placement})',
                    tournament_id=tournament.id,
                    commit=False,
                    status='completed',
                    external_ref_id=f'tournament-prize:{tournament.id}:{placement}',
                )
                if funding:
                    treasury.post(*funding, 'pool_prize', treasury.wallet_cents(amount),
                                  f'pool:{tournament.id}', f'player:{player.id}', 0, 0,
                                  ref=f'tournament-prize:{tournament.id}:{placement}')
        if participant:
            participant.prize_awarded = amount
        if row:
            row.status = 'awarded'
            row.award_date = datetime.utcnow()
            awarded = True
    return awarded


def _finalize_tournament(tournament):
    """Settle any remaining prizes and close the tournament after both games."""
    if tournament.status == 'completed' or tournament_has_funding_conflict(tournament):
        return

    promotional_economy = _is_promotional_tournament(tournament)
    cash_prizes = _cash_prizes_enabled(tournament) and _has_paid_entries(tournament.id)
    placements = _known_tournament_placements(tournament)
    funding = None
    if treasury.hosted(tournament):
        if (not treasury.live() or not current_app.config.get('CASH_PRIZES_ENABLED')
                or not tournament.promotional_wallet_payouts):
            return
        if not treasury.valid_pool(tournament, placements):
            current_app.logger.error('Blocked inconsistent funded pool %s', tournament.id)
            return
        funding = treasury.close_reservation(tournament)
        cash_prizes = True
    elif (_has_paid_entries(tournament.id) and not cash_prizes and not promotional_economy
          and tournament.tournament_type != 'cup'):
        current_app.logger.error('Blocked unpaid cash tournament %s', tournament.id)
        return
    _award_tournament_placements(tournament, placements, cash_prizes=cash_prizes,
                                 promotional_economy=promotional_economy, finalizing=True, funding=funding)
    if treasury.hosted(tournament) and TournamentPrizePool.query.filter(
            TournamentPrizePool.tournament_id == tournament.id,
            TournamentPrizePool.status != 'awarded').first():
        raise ValueError('Incomplete prize distribution')
    if cash_prizes and TournamentPrizePool.query.filter(
        TournamentPrizePool.tournament_id == tournament.id,
        TournamentPrizePool.placement.in_(tuple(placements)),
        TournamentPrizePool.prize_amount > 0,
        TournamentPrizePool.status == 'pending',
    ).with_for_update().first() is not None:
        return

    tournament.status = 'completed'
    tournament.completed_at = datetime.utcnow()

    if (
        current_app.config.get('CUP_QUALIFICATION_ENABLED', False)
        and tournament.tournament_type in {'standard', 'premium', 'deluxe'}
        and _is_promotional_tournament(tournament)
        and tournament.winner_id
    ):
        award_cup_qualification(
            tournament=tournament,
            user_id=tournament.winner_id,
            event_key=current_app.config['CUP_EVENT_KEY'],
            season=current_app.config['CUP_SEASON'],
            capacity=current_app.config.get('CUP_CAPACITY', 64),
        )

    # Legacy (non-pilot) referrals qualify after a first completed ordinary
    # tournament. Pilot referrals are instead settled at verified registration,
    # so this path must not later issue a second reward.
    if not current_app.config.get('PILOT_MODE') and not promotional_economy:
        from pricing.referrals import reward_referral_for_completed_tournament
        for participant in TournamentParticipant.query.filter_by(
            tournament_id=tournament.id
        ).all():
            reward_referral_for_completed_tournament(participant.user_id, tournament)

    queue_tournament_results(tournament)


def _maybe_finalize(tournament):
    """Pay completed cash games independently, and close once all results are in."""
    if tournament.status in ('completed', 'cancelled'):
        return False
    if not (tournament.winner_id or tournament.third_place_id):
        return False
    if tournament_has_funding_conflict(tournament):
        return False
    paid_entries = _has_paid_entries(tournament.id)
    if (tournament.prize_schedule or paid_entries) and not current_app.config.get('REAL_MONEY_ENABLED'):
        return False
    has_third_place = TournamentBracket.query.filter_by(
        tournament_id=tournament.id, round_name='Third-Place'
    ).first() is not None

    podium_ready = tournament.winner_id and tournament.runner_up_id
    if has_third_place:
        podium_ready = podium_ready and tournament.third_place_id

    if podium_ready:
        _finalize_tournament(tournament)
        return tournament.status == 'completed'
    if treasury.hosted(tournament):
        return False
    if tournament.status == 'in_progress' and paid_entries and _cash_prizes_enabled(tournament):
        return _award_tournament_placements(tournament, _known_tournament_placements(tournament), cash_prizes=True)
    return False


def init_tournament_events(socketio, app=None):
    """Register the authenticated real-time tournament UI events."""
    global _socketio
    _socketio = socketio

    def get_tournament_from_payload(data):
        code = (data or {}).get('tournament_code')
        if not code or not isinstance(code, str):
            emit('tournament_error', {'message': 'Tournament code is required'})
            return None
        tournament = Tournament.query.filter_by(tournament_code=code.strip()).first()
        if tournament is None:
            emit('tournament_error', {'message': 'Tournament not found'})
        return tournament

    @socketio.on('get_tournaments')
    def handle_get_tournaments(data=None):
        data = data or {}
        filter_name = data.get('filter', 'all')
        valid_filters = {'all', 'open', 'locked', 'in_progress', 'completed'}
        if filter_name not in valid_filters:
            emit('tournament_error', {'message': 'Invalid tournament filter'})
            return
        try:
            limit = max(1, min(int(data.get('limit', 50)), 100))
        except (TypeError, ValueError):
            limit = 50

        query = Tournament.query.filter(
            ~(
                (Tournament.tournament_type == 'cup')
                & (Tournament.status == 'cancelled')
            )
        ).order_by(Tournament.created_at.desc())
        if filter_name != 'all':
            query = query.filter_by(status=filter_name)
        tournaments = query.limit(limit).all()
        emit('tournaments_list', {
            'tournaments': [_serialize_tournament(t) for t in tournaments],
            'count': len(tournaments),
        })

    @socketio.on('join_tournament_room')
    def handle_join_tournament_room(data=None):
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return
        if not _can_view_tournament_members(tournament, user_id):
            emit('tournament_error', {'message': 'Join the tournament before entering its waiting room'})
            return

        join_room(_tournament_room(tournament.id))
        # Recovery path for brackets created before the seats-filled/auto-lock
        # rule was unified. Refreshing any participant's waiting room is enough
        # to build the bracket and broadcast the countdown.
        _recover_full_waiting_tournament(tournament)
        summary = _serialize_tournament(tournament)
        my_participation = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id,
            user_id=user_id,
            status='registered',
        ).first()
        emit('joined_tournament', {
            'tournament': summary,
            'is_creator': _can_manage_tournament(tournament, user_id),
            'my_payment': ({
                'payment_method': my_participation.payment_method,
                'paid_amount': my_participation.paid_amount,
            } if my_participation else None),
        })
        emit('tournament_updated', summary)
        emit('tournament_participants', {
            'participants': [_serialize_participant(p) for p in TournamentParticipant.query.filter_by(
                tournament_id=tournament.id, status='registered'
            ).order_by(TournamentParticipant.registered_at.asc()).all()]
        })

    @socketio.on('get_tournament_participants')
    def handle_get_tournament_participants(data=None):
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return
        if not _can_view_tournament_members(tournament, user_id):
            emit('tournament_error', {'message': 'You cannot view these participants'})
            return
        participants = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, status='registered'
        ).order_by(TournamentParticipant.registered_at.asc()).all()
        emit('tournament_participants', {
            'participants': [_serialize_participant(p) for p in participants]
        })

    @socketio.on('request_tournament_lock')
    def handle_request_tournament_lock(data=None):
        user_id = _get_current_user_id()
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return
        if not _can_manage_tournament(tournament, user_id):
            emit('tournament_error', {'message': 'Only the creator can lock this tournament'})
            return
        if tournament.status != 'open':
            emit('tournament_error', {'message': 'Tournament is already locked or completed'})
            return

        ok, error = _perform_tournament_lock(tournament, allow_host_controlled=True)
        if not ok:
            emit('tournament_error', {'message': error})

    @socketio.on('vote_tournament_lock')
    def handle_vote_tournament_lock(data=None):
        """Manual-lock consensus (D3): every registered non-creator player votes.

        When all voters have voted the tournament locks early at its current
        player count. Broadcasts `lock_votes_updated` with the vote totals.
        """
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return
        if tournament.schedule and tournament.schedule.start_option == 'host_controlled':
            emit('tournament_error', {'message': 'The administrator starts this live tournament'})
            return
        participant = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, user_id=user_id, status='registered'
        ).first()
        if participant is None:
            emit('tournament_error', {'message': 'You are not an active participant'})
            return
        if tournament.status != 'open':
            emit('tournament_error', {'message': 'Tournament is already locked or completed'})
            return
        if _locks_when_full(tournament):
            emit('tournament_error', {'message': 'This tournament is set to auto lock itself when players full'})
            return
        if _can_manage_tournament(tournament, user_id):
            emit('tournament_error', {'message': 'The creator or admin locks directly'})
            return

        if not participant.lock_voted:
            participant.lock_voted = True
            db.session.commit()

        lock_info = _lock_consensus_info(tournament)
        tournament_locked = False
        if lock_info['consensus_reached']:
            ok, error = _perform_tournament_lock(tournament)
            tournament_locked = ok

        socketio.emit('lock_votes_updated', {
            **lock_info,
            'tournament_locked': tournament_locked,
        }, room=_tournament_room(tournament.id))

    @socketio.on('leave_tournament')
    def handle_leave_tournament(data=None):
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return {'ok': False, 'error': 'Authentication required'}
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return {'ok': False, 'error': 'Tournament not found'}

        if tournament.status != 'open':
            error = 'Tournament is no longer open for withdrawals'
            emit('tournament_error', {'message': error})
            return {'ok': False, 'error': error}

        participant = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, user_id=user_id, status='registered'
        ).first()
        if participant is None:
            error = 'You are not an active tournament participant'
            emit('tournament_error', {'message': error})
            return {'ok': False, 'error': error}
        if tournament.creator_id == user_id:
            error = 'The tournament host cannot leave while the tournament is open'
            emit('tournament_error', {'message': error})
            return {'ok': False, 'error': error}

        ok, error = _withdraw_participant(tournament, participant, notify_player=True)
        if not ok:
            emit('tournament_error', {'message': error})
            return {'ok': False, 'error': error}
        db.session.add(AdminAuditLog(
            admin_user_id=user_id,
            action='tournament.participant_left',
            entity_type='tournament',
            entity_id=tournament.id,
            summary=f"{_get_username(user_id)} left '{tournament.tournament_name}'",
            details=(
                f'participant_user_id={user_id}; payment_status={participant.payment_status}; '
                f'payment_method={participant.payment_method}; paid_amount={participant.paid_amount}'
            ),
        ))
        db.session.commit()
        leave_room(_tournament_room(tournament.id))
        socketio.emit('participant_left', {
            'user_id': user_id,
            'username': _get_username(user_id),
            'current_players': _serialize_tournament(tournament)['current_players'],
        }, room=_tournament_room(tournament.id))
        _emit_tournament_updated(tournament)
        return {'ok': True}

    @socketio.on('remove_tournament_participant')
    def handle_remove_tournament_participant(data=None):
        user_id = _get_current_user_id()
        if not user_id:
            return {'ok': False, 'error': 'Authentication required'}
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return {'ok': False, 'error': 'Tournament not found'}
        if not _can_manage_tournament(tournament, user_id):
            return {'ok': False, 'error': 'Only the tournament host or an administrator can remove players'}
        if tournament.status != 'open':
            return {'ok': False, 'error': 'Players can only be removed while the tournament is open'}
        try:
            target_user_id = int((data or {}).get('user_id'))
        except (TypeError, ValueError):
            return {'ok': False, 'error': 'Choose a valid player'}
        if target_user_id == tournament.creator_id:
            return {'ok': False, 'error': 'The tournament host cannot be removed'}
        if target_user_id == user_id:
            return {'ok': False, 'error': 'Use the Leave tournament button to leave your own seat'}
        participant = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id,
            user_id=target_user_id,
            status='registered',
        ).first()
        if participant is None:
            return {'ok': False, 'error': 'That player is not an active participant'}
        ok, error = _withdraw_participant(tournament, participant)
        if not ok:
            return {'ok': False, 'error': error}
        db.session.add(AdminAuditLog(
            admin_user_id=user_id,
            action='tournament.participant_removed',
            entity_type='tournament',
            entity_id=tournament.id,
            summary=(
                f"{_get_username(target_user_id)} removed from "
                f"'{tournament.tournament_name}' by {_get_username(user_id)}"
            ),
            details=(
                f'actor_user_id={user_id}; participant_user_id={target_user_id}; '
                f'payment_status={participant.payment_status}; '
                f'payment_method={participant.payment_method}; paid_amount={participant.paid_amount}'
            ),
        ))
        db.session.commit()
        socketio.emit('participant_removed', {
            'user_id': target_user_id,
            'username': _get_username(target_user_id),
            'current_players': _serialize_tournament(tournament)['current_players'],
        }, room=_tournament_room(tournament.id))
        _emit_tournament_updated(tournament)
        return {'ok': True}

    @socketio.on('start_tournament_match')
    def handle_start_tournament_match(data=None):
        data = data or {}
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return
        tournament_id = data.get('tournament_id')
        match_id = data.get('match_id')
        if not tournament_id or not match_id:
            emit('tournament_error', {'message': 'tournament_id and match_id are required'})
            return
        match, response, code = start_tournament_match_helper(tournament_id, match_id, user_id=user_id)
        if code != 200:
            emit('tournament_error', response)
        else:
            emit('tournament_match_started_response', response)

    @socketio.on('roll_match')
    def handle_roll_match(data=None):
        """Start the 10-minute no-show roll for a tournament match."""
        user_id = _get_current_user_id()
        if not user_id:
            emit('tournament_error', {'message': 'Authentication required'})
            return
        tournament = get_tournament_from_payload(data)
        if tournament is None:
            return
        match_id = (data or {}).get('match_id')
        match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament.id).first()
        if match is None:
            emit('tournament_error', {'message': 'Match not found'})
            return
        if match.status in ('completed', 'cancelled'):
            emit('tournament_error', {'message': 'Match is already finished'})
            return
        if match.status != 'scheduled' or match.game_room_id:
            emit('tournament_error', {'message': 'This match has started; use the live-game roll when eligible'})
            return
        if user_id not in {match.player1_id, match.player2_id}:
            emit('tournament_error', {'message': 'Only match participants can roll the game'})
            return
        gate_error = fixture_start_error(tournament, match)
        if gate_error:
            emit('tournament_error', {'message': gate_error})
            return
        roll, payload = _start_roll(match, user_id)
        emit('match_roll_started_response', payload or {
            'match_id': match.id,
            'deadline': roll.deadline.isoformat(),
            'message': 'The roll is already active.',
        })

    @socketio.on('join_bracket_room')
    def handle_join_bracket_room(data=None):
        """Allow bracket viewers (players + spectators) to receive live updates."""
        code = (data or {}).get('tournament_code')
        if not code or not isinstance(code, str):
            return
        tournament = Tournament.query.filter_by(tournament_code=code.strip()).first()
        if tournament is None:
            return
        join_room(_tournament_room(tournament.id))

    return socketio


@tournament_bp.route('', methods=['GET'])
def list_tournaments():
    tournaments = Tournament.query.filter(
        ~(
            (Tournament.tournament_type == 'cup')
            & (Tournament.status == 'cancelled')
        )
    ).order_by(Tournament.created_at.desc()).all()
    identities = player_identities(t.creator_id for t in tournaments)
    return jsonify({'tournaments': [_serialize_tournament(t, identities) for t in tournaments]})


@tournament_bp.route('/me/active', methods=['GET'])
def my_active_tournaments():
    """Return tournaments the current user is still part of (open/locked/in_progress).

    Used by the tournament arena page to hide the "Create tournament" CTA while
    the player already has a tournament in progress.
    """
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    active = Tournament.query.filter(
        Tournament.status.in_(['open', 'locked', 'in_progress'])
    ).order_by(Tournament.created_at.desc()).all()

    mine = []
    for tournament in active:
        is_participant = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, user_id=user_id, status='registered'
        ).first() is not None
        if tournament.creator_id == user_id or is_participant:
            mine.append(_serialize_tournament(tournament))

    return jsonify({'tournaments': mine})


@tournament_bp.route('/me/next-match', methods=['GET'])
def my_next_match():
    """Return the current user's next scheduled or live tournament match.

    Powers the "Next Match" CTA on the tournament arena page. Prefers a live
    match (in_progress) over scheduled fixtures, and only considers matches in
    tournaments that are still running.
    """
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    candidates = TournamentMatch.query.filter(
        or_(
            TournamentMatch.player1_id == user_id,
            TournamentMatch.player2_id == user_id,
        ),
        TournamentMatch.status.in_(['scheduled', 'pending', 'in_progress']),
    ).all()

    # in_progress first, then by scheduled time / creation order
    candidates.sort(key=lambda m: (
        0 if m.status == 'in_progress' else 1,
        m.scheduled_for if m.scheduled_for else datetime.min,
        m.id,
    ))

    for match in candidates:
        tournament = Tournament.query.get(match.tournament_id)
        if tournament is None or tournament.status not in ('open', 'locked', 'in_progress'):
            continue

        room_code = None
        if match.game_room_id:
            from database import GameRoom
            room = GameRoom.query.get(match.game_room_id)
            if room is not None:
                room_code = room.room_code

        bracket = TournamentBracket.query.get(match.bracket_id) if match.bracket_id else None
        opponent_id = match.player2_id if match.player1_id == user_id else match.player1_id
        identities = player_identities((user_id, opponent_id))

        return jsonify({
            'has_match': True,
            'match': {
                'id': match.id,
                'tournament_id': tournament.id,
                'tournament_code': tournament.tournament_code,
                'tournament_name': tournament.tournament_name,
                'round_name': bracket.round_name if bracket else None,
                'status': match.status,
                'user_id': user_id,
                'self_name': _get_username(user_id),
                'self_credit': identities.get(user_id, {}).get('credit'),
                'opponent_id': opponent_id,
                'opponent_name': _get_username(opponent_id),
                'opponent_credit': identities.get(opponent_id, {}).get('credit'),
                'player1_name': _get_username(match.player1_id),
                'player2_name': _get_username(match.player2_id),
                'room_code': room_code,
                'started_at': match.started_at.isoformat() if match.started_at else None,
                'scheduled_for': match.scheduled_for.isoformat() if match.scheduled_for else None,
                'tournament_url': f'/tournaments/{tournament.id}',
                'bracket_url': f'/tournaments/{tournament.id}/bracket',
                'arena_url': f'/arena?tournament_id={tournament.id}',
                'game_url': f'/game/{room_code}' if room_code else None,
            },
        }), 200

    return jsonify({'has_match': False})


@tournament_bp.route('/festive-pass', methods=['GET'])
def festive_pass_status():
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({
            'authenticated': False,
            'campaign_active': campaign_public_active(),
            'eligible': False,
            'status': 'signup_required',
            'amount': float(current_app.config.get('FESTIVE_E2_PASS_AMOUNT', 2)),
            'expires_at': None,
        })
    return jsonify({'authenticated': True, **pass_status(user_id)})


@tournament_bp.route('/create', methods=['POST'])
def create_tournament():
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    # The unique tournament code lets a retry find the original creation
    # even if the request reached another worker or its response was lost.
    tournament_code = None
    attempt_key = request.headers.get('Idempotency-Key')
    if attempt_key is not None:
        if not re.fullmatch(r'[0-9a-f]{32}', attempt_key):
            return jsonify({'error': 'Invalid tournament creation key'}), 400
        digest = sha256(f'tournament-create:{user_id}:{attempt_key}'.encode()).hexdigest()
        tournament_code = f'TMT-{digest[:28].upper()}'
        existing = Tournament.query.filter_by(creator_id=user_id, tournament_code=tournament_code).first()
        if existing:
            return jsonify({'tournament': _serialize_tournament(existing), 'message': 'Tournament already created'})

    data = request.get_json(silent=True) or {}
    card_count = data.get('card_count', 8)
    game_level = data.get('game_level', 1)
    turn_duration_seconds = data.get('turn_duration_seconds', 60 if game_level == 2 else 300)
    if type(card_count) is not int or card_count not in (6, 7, 8):
        return jsonify({'error': 'Starting cards must be 6, 7, or 8'}), 400
    if type(game_level) is not int or game_level not in (1, 2):
        return jsonify({'error': 'Choose Level 1 or Level 2'}), 400
    if game_level == 2 and not current_app.config.get('ADVANCED_GAME_ENABLED'):
        return jsonify({'error': 'Level 2 games are not available yet'}), 403
    allowed_turn_durations = (60, 120, 180, 240, 300) if game_level == 2 else (120, 180, 240, 300)
    if type(turn_duration_seconds) is not int or turn_duration_seconds not in allowed_turn_durations:
        return jsonify({'error': 'Turn timeout must be 1, 2, 3, 4, or 5 minutes' if game_level == 2
                        else 'Turn timeout must be 2, 3, 4, or 5 minutes'}), 400
    promotional = data.get('is_promotional', False)
    if not isinstance(promotional, bool):
        return jsonify({'error': 'is_promotional must be a boolean'}), 400
    host = db.session.get(User, user_id)
    if promotional and not (host and (host.is_admin or host.is_super_admin)):
        return jsonify({'error': 'Only administrators can host promotional tournaments'}), 403
    tournament_type = data.get('tournament_type', 'standard')
    tournament_name = data.get('tournament_name') or f"{tournament_type.title()} Tournament"

    if tournament_type not in MAX_PLAYERS_BY_TYPE:
        return jsonify({'error': 'Invalid tournament type'}), 400

    show_event = data.get('show_event', False)
    if type(show_event) is not bool or (show_event and not (promotional and tournament_type == 'deluxe')):
        return jsonify({'error': 'Live show requires a 16-player promotional tournament'}), 400

    # Validate the start-time schedule BEFORE creating anything.
    try:
        if show_event:
            local_text = data.get('event_start_local', '')
            if not isinstance(local_text, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', local_text):
                raise ValueError('Enter the advertised date and time in South Africa time')
            local_start = datetime.fromisoformat(local_text)
            if local_start.tzinfo is not None:
                raise ValueError('Enter an unambiguous South Africa local date and time')
            scheduled_start_at = local_start - timedelta(hours=2)
            if not datetime.utcnow() < scheduled_start_at < datetime.utcnow() + timedelta(days=14):
                raise ValueError('Choose a live event time within the next 14 days')
            normalized_option = 'host_controlled'
            normalized_custom_time = local_start.strftime('%H:%M')
        else:
            scheduled_start_at, normalized_option, normalized_custom_time = _resolve_schedule_time(
                data.get('start_option', 'seats_filled'), data.get('custom_time_str')
            )
        if promotional and normalized_option == 'custom':
            # Promotional host times are explicitly South African local time.
            local_now = datetime.utcnow() + timedelta(hours=2)
            local_start, normalized_custom_time = _parse_custom_time(
                data.get('custom_time_str'), local_now
            )
            scheduled_start_at = local_start - timedelta(hours=2)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    pilot = _is_pilot_economy_enabled()
    entry_balance_type = data.get('entry_balance_type', 'promotional' if pilot else 'real')
    if entry_balance_type not in ('real', 'promotional'):
        return jsonify({'error': 'Choose a supported tournament entry option'}), 400
    if tournament_type == 'duel':
        if promotional or entry_balance_type != 'real':
            return jsonify({'error': 'Duel tournaments require a real-wallet cash entry'}), 400
        if not all(current_app.config.get(flag) for flag in (
            'REAL_MONEY_ENABLED', 'TOURNAMENT_PRIZE_SCHEDULES_ENABLED',
            'PAID_TOURNAMENT_ENTRY_ENABLED', 'CASH_PRIZES_ENABLED',
        )) or pilot:
            return jsonify({'error': 'Cash Duel tournaments are not available'}), 403
    if pilot and entry_balance_type == 'real':
        return jsonify({'error': 'Pilot tournaments use points'}), 400
    if entry_balance_type == 'promotional' and not (
        pilot or current_app.config.get('PROMOTIONAL_CREDIT_TOURNAMENTS_ENABLED')
    ):
        return jsonify({'error': 'Points tournaments are paused'}), 403
    if (promotional and entry_balance_type == 'real' and current_app.config.get('TREASURY_ENABLED')
            and not current_app.config.get('PROMOTIONAL_TOURNAMENT_WALLET_PAYOUTS_ENABLED')):
        return jsonify({'error': 'Use Treasury Management to specify the cash prize source'}), 400
    if promotional and 'entry_balance_type' in data:
        return jsonify({'error': 'Hosted promotional tournaments use their own entry settings'}), 400

    # The selected wallet and amount are fixed for the lifetime of the tournament.
    entry_fee = (
        float(current_app.config.get('PILOT_TOURNAMENT_ENTRY_COST', ENTRY_FEE))
        if entry_balance_type == 'promotional'
        else ENTRY_FEE
    )
    prize_schedule = None
    if (current_app.config.get('TOURNAMENT_PRIZE_SCHEDULES_ENABLED')
            and entry_balance_type == 'real' and not promotional):
        if not (current_app.config.get('PAID_TOURNAMENT_ENTRY_ENABLED')
                and current_app.config.get('CASH_PRIZES_ENABLED')):
            return jsonify({'error': 'Paid tournaments are paused'}), 403
        try:
            selected_fee = Decimal(str(data.get('entry_fee', ENTRY_FEE)))
            if not selected_fee.is_finite() or selected_fee not in ENTRY_FEES:
                raise ValueError
        except (InvalidOperation, ValueError):
            return jsonify({'error': 'Choose an E2, E5 or E10 entry fee'}), 400
        base_schedule = current_app.config['TOURNAMENT_PRIZE_SCHEDULES'][int(selected_fee)]
        prize_schedule = duel_prize_schedule(base_schedule) if tournament_type == 'duel' else base_schedule
        entry_fee = float(selected_fee)
        if scheduled_start_at is None:
            scheduled_start_at = datetime.utcnow() + timedelta(hours=current_app.config['TOURNAMENT_FILL_HOURS'])
    max_players = MAX_PLAYERS_BY_TYPE.get(tournament_type, 4)

    try:
        tournament = create_tournament_record(
            creator_id=user_id,
            tournament_type=tournament_type,
            tournament_name=tournament_name,
            entry_fee=entry_fee,
            max_players=max_players,
            is_auto_lock=data.get('is_auto_lock', False),
            locked_player_count=data.get('locked_player_count'),
            tournament_code=tournament_code,
        )
    except IntegrityError:
        # A concurrent request can win the insert after our initial lookup.
        # The unique constraint is checked before any wallet debit.
        db.session.rollback()
        if tournament_code:
            existing = Tournament.query.filter_by(creator_id=user_id, tournament_code=tournament_code).first()
            if existing:
                return jsonify({'tournament': _serialize_tournament(existing), 'message': 'Tournament already created'})
        raise
    tournament.card_count = card_count
    tournament.game_level = game_level
    tournament.entry_balance_type = entry_balance_type
    tournament.prize_schedule = prize_schedule
    if prize_schedule:
        tournament.current_player_count = 0
        tournament.prize_pool_amount = 0.0
    tournament.turn_duration_seconds = turn_duration_seconds
    if entry_balance_type == 'promotional':
        tournament.prize_pool_amount = 0.0
    schedule = TournamentSchedule(
        tournament_id=tournament.id,
        start_option=normalized_option,
        scheduled_start_at=scheduled_start_at,
        custom_time_str=normalized_custom_time,
        fallback_option='cancel_refund' if prize_schedule else 'seats_filled',
    )
    db.session.add(schedule)
    if promotional:
        tournament.is_promotional = True
        tournament.promotional_wallet_payouts = bool(current_app.config.get(
            'PROMOTIONAL_TOURNAMENT_WALLET_PAYOUTS_ENABLED', False
        ))
        tournament.current_player_count = 0
        tournament.prize_pool_amount = 0.0
        _ensure_prize_pool(tournament)
        if show_event:
            tournament.is_auto_lock = False
            db.session.add(TournamentShowControl(
                tournament_id=tournament.id, sequential_enabled=True, scene='auto',
                updated_by=user_id,
            ))
        queue_tournament_created(tournament, _get_username(user_id))
        db.session.commit()
        _emit_tournament_updated(tournament)
        return jsonify({'tournament': _serialize_tournament(tournament),
                        'message': 'Promotional tournament created; host is not a player'})
    participant = add_tournament_participant(
        tournament.id,
        user_id,
        payment_status='pending',
        payment_method='promotional_credit' if entry_balance_type == 'promotional' else 'wallet',
    )
    participant.status = 'pending'

    paid, charge_result = _charge_tournament_entry(user_id, tournament, entry_balance_type)
    if not paid:
        db.session.rollback()
        return jsonify(charge_result), 402

    try:
        participant.payment_status = 'completed'
        participant.status = 'registered'
        participant.payment_completed_at = datetime.utcnow()
        participant.paid_amount = entry_fee
        participant.payment_method = charge_result.get('payment_method', participant.payment_method)
        tournament.current_player_count = 1
        tournament.prize_pool_amount = entry_fee
        _ensure_prize_pool(tournament)
        db.session.commit()
    except Exception:
        # Promotional debit, participant, schedule and tournament are one unit:
        # rollback restores the credit if any downstream creation step fails.
        db.session.rollback()
        current_app.logger.exception('Tournament creation transaction failed')
        return jsonify({'error': 'Tournament could not be created; entry points were not charged'}), 500
    _emit_tournament_updated(tournament)

    try:
        queue_tournament_created(tournament, _get_username(user_id))
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Tournament broadcast outbox creation failed tournament_id=%s', tournament.id)

    return jsonify({'tournament': _serialize_tournament(tournament), 'message': 'Tournament created'})


def _participant_removed_by_host(tournament_id, user_id):
    last_exit = AdminAuditLog.query.filter_by(
        entity_type='tournament', entity_id=tournament_id,
    ).filter(
        AdminAuditLog.action.in_(['tournament.participant_left', 'tournament.participant_removed']),
        AdminAuditLog.details.like(f'%participant_user_id={user_id};%'),
    ).order_by(AdminAuditLog.id.desc()).first()
    return last_exit is not None and last_exit.action == 'tournament.participant_removed'


@tournament_bp.route('/<int:tournament_id>/join', methods=['POST'])
def join_tournament(tournament_id):
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    tournament = Tournament.query.filter_by(id=tournament_id).with_for_update().first_or_404()
    if tournament.status != 'open':
        return jsonify({'error': 'Tournament is not open'}), 400
    if (tournament.prize_schedule and tournament.schedule and tournament.schedule.scheduled_start_at
            and tournament.schedule.scheduled_start_at <= datetime.utcnow()):
        return jsonify({'error': 'The paid tournament entry deadline has passed'}), 400

    if (current_app.config.get('TREASURY_ENABLED') and tournament.is_promotional
            and not tournament.promotional_wallet_payouts and tournament.entry_fee > 0
            and tournament_entry_balance_type(tournament) == 'real'):
        return jsonify({'error': 'Paid entry requires a confirmed cash prize source'}), 409
    if tournament.is_promotional and tournament.creator_id == user_id:
        return jsonify({'error': 'The promotional tournament host cannot join as a player'}), 403

    # Lock pending refund requests before the participant, matching the admin
    # refund approval lock order. A rejoin and a refund cannot both succeed.
    pending_refunds = Dispute.query.filter_by(
        tournament_id=tournament.id, user_id=user_id, category='tournament_refund',
    ).filter(Dispute.status.in_(['pending', 'in_review'])).with_for_update().all()
    already_registered = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user_id,
    ).populate_existing().with_for_update().first()
    reuse_entry = False
    if already_registered:
        if already_registered.payment_status == 'pending':
            return jsonify({'error': 'An earlier entry payment is still pending. Once it resolves, you can retry from your wallet.'}), 409
        withdrawn = already_registered.status == 'withdrawn'
        if withdrawn:
            if _participant_removed_by_host(tournament.id, user_id):
                return jsonify({'error': 'The tournament host removed your entry. Contact the host to rejoin.'}), 403
        reuse_entry = withdrawn and (
            (already_registered.payment_status == 'refund_pending' and len(pending_refunds) == 1
             and already_registered.paid_amount == tournament.entry_fee)
            or (already_registered.payment_status == 'completed' and tournament.entry_fee == 0
                and not already_registered.paid_amount)
        )
        retryable = reuse_entry or (
            already_registered.status == 'pending' and already_registered.payment_status == 'failed'
        ) or (
            withdrawn and already_registered.payment_status in ('failed', 'refunded')
        )
        if not retryable:
            if withdrawn:
                return jsonify({'error': 'Your earlier tournament withdrawal needs review before you can rejoin.'}), 409
            return jsonify({'error': 'Already registered'}), 400

    if tournament.current_player_count >= tournament.max_players:
        return jsonify({'error': 'Tournament is full'}), 400

    entry_balance_type = tournament_entry_balance_type(tournament, pilot_default=_is_pilot_economy_enabled())
    if tournament_has_funding_conflict(tournament, entry_balance_type=entry_balance_type):
        return jsonify({'error': ENTRY_FUNDING_CONFLICT}), 409
    data = request.get_json(silent=True)
    if isinstance(data, dict) and 'entry_balance_type' in data and data['entry_balance_type'] != entry_balance_type:
        return jsonify({'error': 'The entry type does not match this tournament. Refresh the tournament list and try again.'}), 409
    participant = already_registered or add_tournament_participant(
        tournament.id, user_id, payment_status='pending',
        payment_method='promotional_credit' if entry_balance_type == 'promotional' else 'wallet',
    )
    if reuse_entry:
        if (participant.paid_amount or 0) > 0 and entry_balance_type == 'real':
            if participant.payment_method not in ('wallet', 'mojapos', FESTIVE_PASS_PAYMENT_METHOD):
                return jsonify({'error': ENTRY_FUNDING_CONFLICT}), 409
            if not current_app.config.get('REAL_MONEY_ENABLED') or _is_pilot_economy_enabled():
                return jsonify({'error': 'Paid tournament entries are paused'}), 402
            issue = cash_eligibility_issue(db.session.get(User, user_id))
            if issue:
                return jsonify({'error': issue.message, 'cash_issue': issue.as_dict()}), 402
        elif (participant.paid_amount or 0) > 0 and (
                entry_balance_type != 'promotional' or participant.payment_method != 'promotional_credit'):
            return jsonify({'error': ENTRY_FUNDING_CONFLICT}), 409
        paid, charge_result = True, {'payment_method': participant.payment_method}
    else:
        paid, charge_result = _charge_tournament_entry(user_id, tournament, entry_balance_type)
    if not paid:
        db.session.rollback()
        return jsonify(charge_result), 402

    try:
        if reuse_entry and participant.payment_status == 'refund_pending':
            dispute = pending_refunds[0]
            dispute.status = 'rejected'
            dispute.resolution = 'Refund cancelled because the player rejoined the tournament.'
            dispute.resolved_at = datetime.utcnow()
        participant.payment_status = 'completed'
        participant.status = 'registered'
        if not reuse_entry:
            participant.payment_completed_at = datetime.utcnow()
        participant.paid_amount = tournament.entry_fee
        participant.payment_method = charge_result['payment_method']
        if already_registered:
            if not reuse_entry:
                participant.transaction_id = None
                participant.external_payment_id = None
            participant.withdrew_at = None
            participant.registered_at = datetime.utcnow()
            participant.lock_voted = False
        tournament.current_player_count += 1
        tournament.prize_pool_amount += tournament.entry_fee
        _ensure_prize_pool(tournament)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Tournament join transaction failed')
        return jsonify({'error': 'Tournament could not be joined; entry points were not charged'}), 500

    # Notify waiting rooms so their participant list refreshes in real time.
    if _socketio is not None:
        _socketio.emit('participant_joined', {
            'user_id': user_id,
            'username': _get_username(user_id),
            'current_players': tournament.current_player_count,
        }, room=_tournament_room(tournament.id))

    if (
        tournament.current_player_count >= tournament.max_players
        and _locks_when_full(tournament)
    ):
        # Seats are full on an auto-lock bracket: lock it, build the bracket and
        # announce (tournament_locked + tournament_starting) so every waiting
        # room auto-redirects to the bracket page.
        _perform_tournament_lock(tournament)
    else:
        db.session.commit()
        _emit_tournament_updated(tournament)

    return jsonify({
        'message': 'Joined tournament',
        'tournament_message': _schedule_message(tournament),
        'schedule': _serialize_schedule(tournament.schedule),
        'participant': {'id': participant.id, 'user_id': user_id},
    })


@tournament_bp.route('/<int:tournament_id>/lock', methods=['POST'])
def lock_tournament(tournament_id):
    user_id = _get_current_user_id()
    tournament = Tournament.query.get_or_404(tournament_id)

    # Restrict manual locking to the creator (or an admin).
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401
    if not _can_manage_tournament(tournament, user_id):
        return jsonify({'error': 'Only the creator can lock this tournament'}), 403

    if tournament.status != 'open':
        return jsonify({'error': 'Tournament already locked or completed'}), 400

    payload = request.get_json(silent=True) if request.get_data() else {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'Invalid request'}), 400

    target_capacity = payload.get('target_capacity')

    if target_capacity is not None:
        user = db.session.get(User, user_id)
        if not user or not user.is_active or not (user.is_admin or user.is_super_admin):
            return jsonify({'error': 'Administrator required'}), 403
        if type(target_capacity) is not int or target_capacity != 8:
            return jsonify({'error': 'Invalid target capacity'}), 400

    ok, error = _perform_tournament_lock(
        tournament,
        allow_host_controlled=True,
        target_capacity=target_capacity,
        actor_id=user_id,
    )
    if not ok:
        db.session.rollback()
        return jsonify({'error': error}), 400

    return jsonify({'message': 'Tournament locked', 'tournament': _serialize_tournament(tournament)})


@tournament_bp.route('/<int:tournament_id>/vote-lock', methods=['POST'])
def vote_tournament_lock_rest(tournament_id):
    """Manual-lock consensus (D3): cast the caller's vote to lock the tournament."""
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.schedule and tournament.schedule.start_option == 'host_controlled':
        return jsonify({'error': 'The administrator starts this live tournament'}), 403
    participant = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user_id, status='registered'
    ).first()
    if participant is None:
        return jsonify({'error': 'You are not an active participant'}), 400
    if tournament.status != 'open':
        return jsonify({'error': 'Tournament is already locked or completed'}), 400
    if tournament.is_auto_lock:
        return jsonify({'error': 'This tournament uses auto-lock when full'}), 400
    if _can_manage_tournament(tournament, user_id):
        return jsonify({'error': 'The creator or admin locks directly'}), 400

    if not participant.lock_voted:
        participant.lock_voted = True
        db.session.commit()

    lock_info = _lock_consensus_info(tournament)
    tournament_locked = False
    if lock_info['consensus_reached']:
        ok, error = _perform_tournament_lock(tournament)
        tournament_locked = ok

    return jsonify({**lock_info, 'tournament_locked': tournament_locked})


@tournament_bp.route('/<int:tournament_id>/generate-bracket', methods=['POST'])
def generate_bracket(tournament_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.schedule and tournament.schedule.start_option == 'host_controlled':
        return lock_tournament(tournament_id)
    if tournament_has_funding_conflict(tournament):
        return jsonify({'error': ENTRY_FUNDING_CONFLICT}), 409
    if tournament.prize_schedule:
        return lock_tournament(tournament_id)
    if tournament.status not in {'locked', 'open'}:
        return jsonify({'error': 'Tournament must be open or locked'}), 400

    brackets = _build_bracket(tournament)
    return jsonify({'message': 'Bracket generated', 'bracket_count': len(brackets)})


@tournament_bp.route('/<int:tournament_id>/overview', methods=['GET'])
def tournament_overview(tournament_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    participants = TournamentParticipant.query.filter_by(tournament_id=tournament.id).all()
    matches = TournamentMatch.query.filter_by(tournament_id=tournament.id).order_by(TournamentMatch.id.asc()).all()

    next_matches = [m for m in matches if m.status in {'scheduled', 'pending'}]
    recent_results = [m for m in matches if m.status == 'completed']
    identities = player_identities(
        user_id for match in matches for user_id in (match.player1_id, match.player2_id, match.winner_id)
    )
    serialized = {match.id: _serialize_match(match, identities) for match in matches}

    return jsonify({
        'tournament': _serialize_tournament_detail(tournament),
        'participants': [_serialize_participant(p) for p in participants],
        'rounds': _build_rounds(tournament),
        'matches': list(serialized.values()),
        'next_matches': [serialized[m.id] for m in next_matches[:5]],
        'recent_results': [serialized[m.id] for m in reversed(recent_results[-5:])],
        'prizes': [
            {
                'placement': row.placement,
                'amount': row.prize_amount,
                'user_id': row.user_id,
                'status': row.status,
            }
            for row in TournamentPrizePool.query.filter_by(tournament_id=tournament.id).all()
        ],
        # Final placement list (1st/2nd/3rd + prize amounts + usernames) once
        # completed — populates the results podium on the bracket page.
        'podium': _serialize_podium(tournament),
        'stats': _tournament_stats(tournament, matches, participants),
    })


@tournament_bp.route(
    '/<int:tournament_id>/players/<int:user_id>/profile-image',
    methods=['GET'],
)
def tournament_player_profile_image(tournament_id, user_id):
    """Serve a visible player's dedicated public image for this bracket."""
    Tournament.query.get_or_404(tournament_id)
    seated = TournamentBracket.query.filter(
        TournamentBracket.tournament_id == tournament_id,
        or_(
            TournamentBracket.player1_id == user_id,
            TournamentBracket.player2_id == user_id,
        ),
    ).first()
    if seated is None:
        abort(404)
    if _tournament_profile_image_url(tournament_id, user_id) is None:
        abort(404)

    from user.service import upload_dir

    user = db.session.get(User, user_id)
    owner_id, separator, filename = user.profile_image_path.partition('/')
    if not separator or owner_id != str(user_id) or not filename:
        abort(404)
    response = send_from_directory(upload_dir(user_id), filename)
    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response


def record_tournament_match_result(match_id, winner_id, loser_id, win_type='normal', started_at=None, duration_seconds=None):
    """
    Server-authoritative recording of a tournament match result.
    Updates TournamentMatch, TournamentBracket, advances bracket seats, routes semi-final losers to 3rd place,
    triggers tournament finalization checks, and broadcasts real-time socket events.
    """
    match = TournamentMatch.query.get(match_id)
    if not match:
        return None, "Match not found"

    tournament = Tournament.query.filter_by(id=match.tournament_id).populate_existing().with_for_update().first()
    if not tournament:
        return None, "Tournament not found"

    db.session.refresh(match, with_for_update=True)
    if match.status == 'completed':
        return match, "Match already completed"

    now = datetime.utcnow()
    if match.started_at is None:
        match.started_at = started_at or now

    match.status = 'completed'
    match.winner_id = winner_id
    match.loser_id = loser_id
    match.win_type = win_type or 'normal'
    match.completed_at = now
    if duration_seconds is not None:
        match.duration_seconds = duration_seconds
    elif match.started_at:
        match.duration_seconds = int((now - match.started_at).total_seconds())

    bracket = TournamentBracket.query.get(match.bracket_id)
    if bracket is not None:
        bracket.status = 'completed'
        bracket.winner_id = winner_id
        bracket.completed_at = now

    winner_participant = TournamentParticipant.query.filter_by(tournament_id=tournament.id, user_id=winner_id).first()
    loser_participant = TournamentParticipant.query.filter_by(tournament_id=tournament.id, user_id=loser_id).first()
    if winner_participant is not None:
        winner_participant.status = 'active'
    if loser_participant is not None:
        loser_participant.status = 'eliminated'

    # ---- Finals completed ----
    if bracket is not None and bracket.round_name == 'Final':
        tournament.winner_id = winner_id
        tournament.runner_up_id = loser_id

    # ---- Third-place completed ----
    elif bracket is not None and bracket.round_name == 'Third-Place':
        tournament.third_place_id = winner_id

    # ---- Semi-final: route loser into the third-place bracket ----
    elif bracket is not None and bracket.round_name == 'Semi-Final':
        third_bracket = TournamentBracket.query.filter_by(
            tournament_id=tournament.id, round_name='Third-Place'
        ).first()
        if third_bracket is not None:
            if third_bracket.player1_id is None:
                third_bracket.player1_id = loser_id
            elif third_bracket.player2_id is None:
                third_bracket.player2_id = loser_id

            if third_bracket.player1_id is not None and third_bracket.player2_id is not None:
                third_match = TournamentMatch.query.filter_by(bracket_id=third_bracket.id).first()
                if third_match is None:
                    third_match = _create_match_for_bracket(third_bracket, tournament)
                tournament.third_place_match_id = third_bracket.match_id
                if third_match is not None:
                    third_match.status = 'scheduled'

    # ---- Route winner into the next round (non-final, non-third-place) ----
    if bracket is not None and bracket.round_name not in ('Final', 'Third-Place'):
        next_round = bracket.round_number + 1
        next_match_number = (bracket.match_number + 1) // 2
        next_bracket = TournamentBracket.query.filter_by(
            tournament_id=tournament.id,
            round_number=next_round,
            match_number=next_match_number,
        ).first()

        if next_bracket is not None and next_bracket.status != 'completed':
            if next_bracket.player1_id is None:
                next_bracket.player1_id = winner_id
            elif next_bracket.player2_id is None:
                next_bracket.player2_id = winner_id

            if next_bracket.player1_id is not None and next_bracket.player2_id is not None:
                next_match = TournamentMatch.query.filter_by(bracket_id=next_bracket.id).first()
                if next_match is None:
                    next_match = _create_match_for_bracket(next_bracket, tournament)
                if next_match is not None:
                    next_match.status = 'scheduled'

    _maybe_finalize(tournament)

    db.session.commit()
    _emit_match_complete(tournament, match)
    _emit_tournament_updated(tournament)

    return match, None


# -----------------------------
# ROLL GAME (no-show resolution)
# -----------------------------

def _start_roll(match, user_id):
    """Start (or resume) the 10-minute no-show roll for a tournament match.

    Notifies the tournament room and the opponent's user room. Returns
    (roll, payload) where payload is the broadcast payload (or None when an
    active roll already exists).
    """
    if match.status != 'scheduled' or match.game_room_id:
        raise ValueError('This match has started; use the live-game roll when eligible')
    existing = MatchRoll.query.filter_by(match_id=match.id, status='rolling').first()
    if existing:
        return existing, None

    roll = MatchRoll(
        match_id=match.id,
        requested_by=user_id,
        deadline=datetime.utcnow() + timedelta(seconds=ROLL_COUNTDOWN_SECONDS),
        status='rolling',
    )
    db.session.add(roll)
    db.session.commit()

    opponent_id = match.player2_id if match.player1_id == user_id else match.player1_id
    tournament = Tournament.query.get(match.tournament_id)
    payload = {
        'match_id': match.id,
        'tournament_id': match.tournament_id,
        'requested_by': user_id,
        'requested_by_name': _get_username(user_id),
        'opponent_id': opponent_id,
        'deadline': roll.deadline.isoformat(),
        'message': f'{_get_username(user_id)} is rolling the game. Join within 10 minutes or the match will be awarded by no-show.',
    }
    if _socketio is not None:
        if tournament is not None:
            _socketio.emit('match_roll_started', payload, room=_tournament_room(tournament.id))
        if opponent_id:
            _socketio.emit('match_roll_started', payload, room=f'user_{opponent_id}')
    return roll, payload


def _resolve_roll(roll):
    """Resolve an expired roll: the waiting player wins by no-show."""
    match = TournamentMatch.query.get(roll.match_id)
    if match is None or match.status != 'scheduled' or match.game_room_id:
        roll.status = 'cancelled'
        db.session.commit()
        return None

    winner_id = roll.requested_by
    loser_id = match.player2_id if match.player1_id == winner_id else match.player1_id
    if loser_id is None:
        roll.status = 'cancelled'
        db.session.commit()
        return None

    record_tournament_match_result(
        match_id=match.id,
        winner_id=winner_id,
        loser_id=loser_id,
        win_type='no_show',
        started_at=match.started_at,
        duration_seconds=ROLL_COUNTDOWN_SECONDS,
    )
    roll.status = 'resolved'
    roll.winner_id = winner_id
    roll.resolved_at = datetime.utcnow()
    db.session.commit()

    tournament = Tournament.query.get(match.tournament_id)
    resolved_payload = {
        'match_id': match.id,
        'tournament_id': match.tournament_id,
        'winner_id': winner_id,
        'winner_name': _get_username(winner_id),
        'message': f'No-show resolved — {_get_username(winner_id)} wins the match by roll.',
    }
    if _socketio is not None:
        if tournament is not None:
            room = _tournament_room(tournament.id)
            _socketio.emit('match_roll_resolved', resolved_payload, room=room)
        _socketio.emit('match_roll_resolved', resolved_payload, room=f'user_{winner_id}')
        _socketio.emit('match_roll_resolved', resolved_payload, room=f'user_{loser_id}')
    return resolved_payload


def process_scheduled_events():
    """Background worker: fire due tournament starts and resolve expired rolls.

    Called periodically from the app-level scheduler thread (see app.py).
    """
    now = datetime.utcnow()

    # 1) Due scheduled tournament starts (with seats-filled fallback)
    schedules = TournamentSchedule.query.filter(
        TournamentSchedule.scheduled_start_at.isnot(None),
        TournamentSchedule.scheduled_start_at <= now,
    ).all()
    for schedule in schedules:
        tournament = Tournament.query.get(schedule.tournament_id)
        if tournament is None or tournament.status != 'open':
            continue
        if schedule.start_option == 'host_controlled':
            continue
        if tournament.prize_schedule:
            if not current_app.config.get('REAL_MONEY_ENABLED'):
                continue
            if tournament_has_funding_conflict(tournament):
                continue
            try:
                if cancel_open_funded_tournament(tournament, when_underfilled=True):
                    db.session.commit()
                    _emit_tournament_updated(tournament)
                else:
                    locked, _error = _perform_tournament_lock(tournament)
                    if not locked:
                        db.session.rollback()
            except Exception:
                db.session.rollback()
                current_app.logger.exception('Paid tournament deadline processing failed')
            continue
        registered = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, status='registered'
        ).count()
        if registered >= tournament.max_players:
            _perform_tournament_lock(tournament)
        else:
            # Fallback to option 1: start as soon as seats are filled.
            schedule.start_option = 'seats_filled'
            schedule.scheduled_start_at = None
            db.session.commit()
            if _socketio is not None:
                _socketio.emit('tournament_schedule_fallback', {
                    'message': 'Scheduled start time passed — this tournament will start as soon as all seats are filled.',
                }, room=_tournament_room(tournament.id))
            _emit_tournament_updated(tournament)

    # Retry each payable match independently, including matches finished while cash was paused.
    if current_app.config.get('REAL_MONEY_ENABLED'):
        ready_ids = db.session.query(Tournament.id).join(
            TournamentPrizePool, TournamentPrizePool.tournament_id == Tournament.id,
        ).filter(
            Tournament.status == 'in_progress',
            TournamentPrizePool.status == 'pending', TournamentPrizePool.prize_amount > 0,
            or_(_paid_entries(Tournament.id).exists(),
                (Tournament.entry_fee == 0) & Tournament.prize_schedule.isnot(None)),
            or_(
                TournamentPrizePool.placement.in_((1, 2))
                & Tournament.winner_id.isnot(None) & Tournament.runner_up_id.isnot(None),
                TournamentPrizePool.placement.in_((3, 4)) & Tournament.third_place_id.isnot(None),
            ),
        ).distinct().all()
        for (tournament_id,) in ready_ids:
            tournament = Tournament.query.filter_by(id=tournament_id).populate_existing().with_for_update().one()
            changed = tournament.status == 'in_progress' and _maybe_finalize(tournament)
            db.session.commit()
            if changed:
                _emit_tournament_updated(tournament)

    # 2) Expired no-show roll deadlines
    rolls = MatchRoll.query.filter(
        MatchRoll.status == 'rolling',
        MatchRoll.deadline <= now,
    ).all()
    for roll in rolls:
        _resolve_roll(roll)



def start_tournament_match_helper(tournament_id, match_id, user_id=None):
    """
    Start a scheduled tournament match by creating or linking a real GameRoom,
    initializing the GameEngine, and setting room status.
    """
    from database import GameRoom
    from controllers.multiplayer_controller import generate_room_code

    tournament = Tournament.query.filter_by(id=tournament_id).with_for_update().first()
    if not tournament:
        return None, {'error': 'Tournament not found'}, 404
    if tournament_has_funding_conflict(tournament):
        return None, {'error': ENTRY_FUNDING_CONFLICT}, 409
    if not current_app.config.get('REAL_MONEY_ENABLED') and _has_paid_entries(tournament.id):
        return None, {'error': 'Paid tournament matches are paused'}, 503

    match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament.id).with_for_update().first()
    if not match:
        return None, {'error': 'Match not found'}, 404

    if user_id:
        is_participant = user_id in {match.player1_id, match.player2_id}
        is_creator_or_admin = _can_manage_tournament(tournament, user_id)
        if not (is_participant or is_creator_or_admin):
            return None, {'error': 'Not authorized to start this match'}, 403

    if match.status == 'completed':
        return None, {'error': 'Match is already completed'}, 400

    # If GameRoom already exists for this match
    if match.game_room_id:
        room = GameRoom.query.get(match.game_room_id)
        if room:
            return match, {
                'message': 'Match room ready',
                'match_id': match.id,
                'game_room_id': room.id,
                'room_code': room.room_code,
                'status': match.status,
            }, 200

    gate_error = fixture_start_error(tournament, match)
    if gate_error:
        return None, {'error': gate_error}, 409

    # Generate a unique room code
    room_code = generate_room_code()

    game_manager = current_app.extensions.get('game_manager')
    if game_manager is None:
        return None, {'error': 'Game service is unavailable'}, 503

    # Tournament entry has already been paid.  This creates a real game room
    # without creating a second wager or BetSession.
    game_id, _ = game_manager.create_game(
        mode='local', card_count=match.card_count, game_level=tournament.game_level,
    )

    # Create new GameRoom
    room = GameRoom(
        room_code=room_code,
        player1_id=match.player1_id,
        player2_id=match.player2_id,
        game_id=game_id,
        card_count=match.card_count,
        turn_duration_seconds=tournament.turn_duration_seconds,
        bet_amount=match.bet_amount,
        bet_type='tournament',
        tournament_id=tournament.id,
        match_id=match.id,
        is_tournament_game=True,
        status='in_progress',
        started_at=datetime.utcnow(),
        created_at=datetime.utcnow()
    )
    db.session.add(room)
    db.session.flush()

    match.game_room_id = room.id
    match.status = 'in_progress'
    if not match.started_at:
        match.started_at = datetime.utcnow()

    # Level 2 setup begins when both players have reached the match, so neither
    # player's selection window can expire before they see it.
    room.turn_deadline = (None if tournament.game_level == 2 else
                          datetime.utcnow() + timedelta(seconds=room.turn_duration_seconds))
    if tournament.game_level == 2:
        room.current_turn_player = None

    if tournament.status != 'in_progress':
        tournament.status = 'in_progress'

    from services.wallet_notification_service import queue_offline_match_start
    queue_offline_match_start(tournament, room, user_id, _socketio)

    db.session.commit()

    from services.spectator_service import publish_spectator_update
    if _socketio:
        publish_spectator_update(_socketio, room, action='started')

    # Emit socket events to notify players and update tournament UI
    if _socketio:
        match_started_payload = {
            'tournament_id': tournament.id,
            'match_id': match.id,
            'room_code': room_code,
            'player1_id': match.player1_id,
            'player2_id': match.player2_id,
        }
        # Only the two players should be redirected into a playable room.
        # The tournament room still receives a generic refresh below.
        _socketio.emit('tournament_match_started', match_started_payload,
                       room=f'user_{match.player1_id}')
        _socketio.emit('tournament_match_started', match_started_payload,
                       room=f'user_{match.player2_id}')

    _emit_tournament_updated(tournament)

    return match, {
        'message': 'Tournament match started successfully',
        'match_id': match.id,
        'game_room_id': room.id,
        'room_code': room_code,
        'status': match.status,
    }, 200


@tournament_bp.route('/<int:tournament_id>/matches/<int:match_id>/start', methods=['POST'])
def start_match_endpoint(tournament_id, match_id):
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401
    match, response, status_code = start_tournament_match_helper(tournament_id, match_id, user_id=user_id)
    return jsonify(response), status_code


@tournament_bp.route('/<int:tournament_id>/matches/<int:match_id>/roll', methods=['POST'])
def roll_match_endpoint(tournament_id, match_id):
    """Start the 10-minute no-show roll for a tournament match.

    If the opponent does not join before the deadline, the waiting player wins
    the match by no-show (the absent player loses their entry stake).
    """
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401

    tournament = Tournament.query.get_or_404(tournament_id)
    match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament.id).first()
    if match is None:
        return jsonify({'error': 'Match not found'}), 404
    if match.status in ('completed', 'cancelled'):
        return jsonify({'error': 'Match is already finished'}), 400
    if match.status != 'scheduled' or match.game_room_id:
        return jsonify({'error': 'This match has started; use the live-game roll when eligible'}), 409
    if user_id not in {match.player1_id, match.player2_id}:
        return jsonify({'error': 'Only match participants can roll the game'}), 403

    gate_error = fixture_start_error(tournament, match)
    if gate_error:
        return jsonify({'error': gate_error}), 409

    # Rolling is not allowed when the opponent is already connected.
    from database import GameRoom
    if match.game_room_id:
        room = GameRoom.query.get(match.game_room_id)
        if room is not None:
            opponent_connected = room.player2_connected if match.player1_id == user_id else room.player1_connected
            if opponent_connected:
                return jsonify({'error': 'Your opponent is online — start the match instead'}), 400

    roll, payload = _start_roll(match, user_id)
    if payload is None:
        payload = {
            'match_id': match.id,
            'deadline': roll.deadline.isoformat(),
            'message': 'The roll is already active.',
        }
    return jsonify({
        'message': 'Roll started — the match will be awarded in 10 minutes if your opponent does not join.',
        'roll': payload,
    })


@tournament_bp.route('/<int:tournament_id>/matches/<int:match_id>/complete', methods=['POST'])
def complete_match(tournament_id, match_id):
    user_id = _get_current_user_id()
    if not user_id:
        return jsonify({'error': 'Authentication required'}), 401
    user = User.query.get(user_id)
    if not (user and (user.is_admin or user.is_super_admin)):
        return jsonify({'error': 'Match results are server-authoritative'}), 403

    tournament = Tournament.query.get_or_404(tournament_id)
    match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament.id).first_or_404()
    if _has_paid_entries(tournament.id):
        return jsonify({'error': 'Paid matches require a server-recorded game result'}), 403
    data = request.get_json(silent=True) or {}
    winner_id = data.get('winner_id') or data.get('winner_user_id')
    loser_id = data.get('loser_id') or data.get('loser_user_id')
    win_type = data.get('win_type')

    if not winner_id or not loser_id:
        return jsonify({'error': 'winner_id and loser_id are required'}), 400

    if winner_id == loser_id or winner_id not in {match.player1_id, match.player2_id} or loser_id not in {match.player1_id, match.player2_id}:
        return jsonify({'error': 'Winner and loser must belong to this match'}), 400

    match, err = record_tournament_match_result(
        match_id=match.id,
        winner_id=winner_id,
        loser_id=loser_id,
        win_type=win_type,
    )
    if err == "Match already completed":
        return jsonify({'message': err, 'match': {'id': match.id, 'status': match.status}})
    elif err:
        return jsonify({'error': err}), 400

    return jsonify({'message': 'Match completed', 'match': {'id': match.id, 'status': match.status}})


@tournament_bp.route('/<int:tournament_id>', methods=['GET'])
def get_tournament(tournament_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type == 'cup' and tournament.status == 'cancelled':
        abort(404)
    participants = TournamentParticipant.query.filter_by(tournament_id=tournament.id).all()
    return jsonify({
        'tournament': _serialize_tournament_detail(tournament),
        'participants': [_serialize_participant(p) for p in participants],
    })
