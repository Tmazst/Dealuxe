from datetime import datetime, timedelta
import json
import math
import os

from flask import current_app

from database import (
    db,
    Tournament,
    TournamentMatch,
    TournamentParticipant,
    TournamentBracket,
    User,
    Player,
    AdminAuditLog,
    Dispute,
    WalletAdjustment,
    Transaction,
    TX_ENTRY_FEE,
    TX_PLAN_PURCHASE,
    TX_PROMOTIONAL_ENTRY,
    TX_WALLET_TOPUP,
    CupQualification,
    add_tournament_participant,
    create_tournament_record,
    get_player_by_user_id,
    log_transaction,
)
from sqlalchemy import or_
from services.cup_qualification_service import ACTIVE_QUALIFICATION_STATUSES
from services.cup_event_service import (
    apply_cup_event_details,
    serialize_cup_event_details,
)
from services.tournament_prize_service import prize_preview
from services.promotional_credit_service import (
    ENTRY_FUNDING_CONFLICT, tournament_entry_balance_type, tournament_has_funding_conflict,
)


def log_admin_action(admin_user_id, action, entity_type=None, entity_id=None, summary=None, details=None):
    """Persist an immutable audit entry for an admin action."""
    db.session.add(AdminAuditLog(
        admin_user_id=admin_user_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=summary,
        details=details,
    ))


def _username(user_id):
    if not user_id:
        return None
    user = User.query.get(user_id)
    return user.username if user else None


def _serialize_user(user):
    player = get_player_by_user_id(user.id)
    return {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'phone': user.phone,
        'full_name': user.full_name,
        'country': user.country,
        'kyc_status': user.kyc_status or 'not_submitted',
        'kyc_document_path': user.kyc_document_path,
        'id_photo_path': user.id_photo_path,
        'id_photo_back_path': user.id_photo_back_path,
        'is_active': user.is_active,
        'is_admin': user.is_admin,
        'is_super_admin': user.is_super_admin,
        'verified_referral_count': int(user.verified_referral_count or 0),
        'created_at': user.created_at.isoformat() if user.created_at else None,
        'last_login': user.last_login.isoformat() if user.last_login else None,
        'real_balance': player.real_balance if player else None,
        'promotional_credit_balance': player.promotional_credit_balance if player else None,
        'promotional_credit_expires_at': (
            player.promotional_credit_expires_at.isoformat()
            if player and player.promotional_credit_expires_at else None
        ),
        'fake_balance': player.fake_balance if player else None,
    }


def _coerce_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def list_users(search=''):
    query = User.query.order_by(User.created_at.desc())
    if search:
        search_term = f"%{search}%"
        query = query.filter(
            or_(
                User.username.ilike(search_term),
                User.email.ilike(search_term),
            )
        )
    return [_serialize_user(user) for user in query.all()]


def update_user(user_id, data, admin_user_id=None):
    target_user = User.query.get_or_404(user_id)
    player = get_player_by_user_id(target_user.id)

    # NOTE: `is_admin` / `is_super_admin` are intentionally NOT settable here.
    # Admin roles are managed exclusively via the super admin CLI
    # (`python super_admin_cli.py assign/revoke`).

    changes = []
    if 'is_active' in data:
        target_user.is_active = _coerce_bool(data['is_active'])
        changes.append(f"is_active={target_user.is_active}")

    if 'verified_referral_count' in data:
        try:
            referral_count = int(data['verified_referral_count'])
        except (TypeError, ValueError) as exc:
            raise ValueError('Invalid verified referral count') from exc
        if referral_count < 0:
            raise ValueError('Verified referral count cannot be negative')
        target_user.verified_referral_count = referral_count
        changes.append(f'verified_referral_count={referral_count}')

    if player is None and any(field in data for field in (
        'real_balance', 'promotional_credit_balance', 'fake_balance'
    )):
        raise ValueError('Associated player profile not found')

    for field in ('real_balance', 'promotional_credit_balance', 'fake_balance'):
        if field in data:
            target_field = (
                'promotional_credit_balance'
                if field in ('promotional_credit_balance', 'fake_balance')
                else field
            )
            try:
                setattr(player, target_field, float(data[field]))
            except (TypeError, ValueError) as exc:
                raise ValueError(f'Invalid value for {field}') from exc
            changes.append(f"{target_field}={data[field]}")

    if (
        player
        and any(field in data for field in (
            'promotional_credit_balance', 'fake_balance'
        ))
        and float(player.promotional_credit_balance or 0.0) > 0
    ):
        from config import GameConfig
        player.promotional_credit_expires_at = (
            datetime.utcnow() + GameConfig.get_promotional_credit_expiry()
        )

    if admin_user_id:
        log_admin_action(
            admin_user_id, 'user.update',
            entity_type='user', entity_id=user_id,
            summary='; '.join(changes) if changes else 'no fields changed',
        )

    db.session.commit()
    return _serialize_user(target_user)


def list_tournaments():
    tournaments = Tournament.query.order_by(Tournament.created_at.desc()).all()
    return [
        {
            'id': tournament.id,
            'tournament_code': tournament.tournament_code,
            'tournament_name': tournament.tournament_name,
            'tournament_type': tournament.tournament_type,
            'status': tournament.status,
            'entry_fee': tournament.entry_fee,
            'prize_pool_amount': tournament.prize_pool_amount,
            'prize_preview': prize_preview(tournament) if tournament.prize_schedule else None,
            'prize_platform_amount': (float(tournament.prize_platform_amount)
                                      if tournament.prize_platform_amount is not None else None),
            'current_player_count': tournament.current_player_count,
            'max_players': tournament.max_players,
            'creator_id': tournament.creator_id,
            'locked_at': tournament.locked_at.isoformat() if tournament.locked_at else None,
            'started_at': tournament.started_at.isoformat() if tournament.started_at else None,
            'completed_at': tournament.completed_at.isoformat() if tournament.completed_at else None,
            'event': (
                serialize_cup_event_details(tournament)
                if tournament.tournament_type == 'cup' else None
            ),
        }
        for tournament in tournaments
    ]


def cancel_tournament(tournament_id, admin_user_id=None):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.prize_schedule or (tournament.entry_balance_type == 'promotional' and not tournament.is_promotional):
        from controllers.tournament_controller import cancel_open_funded_tournament

        if cancel_open_funded_tournament(tournament, admin_id=admin_user_id) and admin_user_id:
            log_admin_action(admin_user_id, 'tournament.cancel', entity_type='tournament',
                             entity_id=tournament.id, summary='Cancelled tournament and returned entries to their original balance type')
        db.session.commit()
        return {'tournament_id': tournament.id, 'status': tournament.status}
    tournament.status = 'cancelled'
    tournament.completed_at = tournament.completed_at or datetime.utcnow()

    participants = TournamentParticipant.query.filter_by(tournament_id=tournament.id).all()
    for participant in participants:
        participant.status = 'eliminated'

    matches = TournamentMatch.query.filter_by(tournament_id=tournament.id).all()
    for match in matches:
        if match.status != 'completed':
            match.status = 'cancelled'

    if admin_user_id:
        log_admin_action(
            admin_user_id, 'tournament.cancel',
            entity_type='tournament', entity_id=tournament.id,
            summary=f"Cancelled tournament '{tournament.tournament_name}'",
        )

    db.session.commit()
    return {'tournament_id': tournament.id, 'status': tournament.status}


def revoke_cup_tournament(tournament_id, admin_user_id):
    """Revoke a Cup while retaining its records referenced by foreign keys."""
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup':
        raise ValueError('Only Cup tournaments can be revoked here')
    if tournament.status == 'completed':
        raise ValueError('A completed Cup cannot be revoked')
    if tournament.status == 'cancelled':
        raise ValueError('This Cup has already been revoked')

    now = datetime.utcnow()
    tournament.status = 'cancelled'
    tournament.completed_at = tournament.completed_at or now
    for participant in TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).all():
        participant.status = 'eliminated'
    for match in TournamentMatch.query.filter_by(
        tournament_id=tournament.id
    ).all():
        if match.status != 'completed':
            match.status = 'cancelled'

    # Seats assigned directly to this allocated Cup are revoked with it. The
    # qualification history and all FK references remain available for audit.
    qualifications = CupQualification.query.filter_by(
        target_cup_tournament_id=tournament.id
    ).filter(CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES)).all()
    for qualification in qualifications:
        qualification.status = 'revoked'
        qualification.seat_key = None
        qualification.status_updated_at = now
        qualification.status_updated_by = admin_user_id
        qualification.notes = (qualification.notes or '') + '\nCup revoked by administrator.'

    log_admin_action(
        admin_user_id, 'cup_tournament.revoke',
        entity_type='tournament', entity_id=tournament.id,
        summary=f"Revoked Cup '{tournament.tournament_name}'",
        details=json.dumps({'revoked_seats': len(qualifications)}),
    )
    db.session.commit()
    return {
        'tournament_id': tournament.id,
        'status': tournament.status,
        'revoked_seats': len(qualifications),
    }


def lock_tournament(tournament_id, admin_user_id=None):
    tournament = Tournament.query.get_or_404(tournament_id)
    if (tournament.prize_schedule or {}).get('order'):
        raise ValueError('Hosted cash tournaments lock through fully funded registration')
    tournament.status = 'locked'
    tournament.locked_at = tournament.locked_at or datetime.utcnow()

    if admin_user_id:
        log_admin_action(
            admin_user_id, 'tournament.lock',
            entity_type='tournament', entity_id=tournament.id,
            summary=f"Locked tournament '{tournament.tournament_name}'",
        )

    db.session.commit()
    return {'tournament_id': tournament.id, 'status': tournament.status}


def start_tournament(tournament_id, admin_user_id=None):
    return _start_admin_tournament(tournament_id, admin_user_id, 'tournament.start')


def force_start(tournament_id, admin_user_id=None):
    """Force a locked/open tournament into in_progress and build its bracket if missing."""
    return _start_admin_tournament(tournament_id, admin_user_id, 'tournament.force_start')


def _start_admin_tournament(tournament_id, admin_user_id, action):
    """Start through the ordinary bracket flow, including legacy empty-live recovery."""
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.status in ('completed', 'cancelled'):
        raise ValueError('Tournament is already completed or cancelled')
    if tournament_has_funding_conflict(tournament):
        raise ValueError(ENTRY_FUNDING_CONFLICT)

    brackets_exist = TournamentBracket.query.filter_by(tournament_id=tournament.id).first()
    matches_exist = TournamentMatch.query.filter_by(tournament_id=tournament.id).first()
    if not brackets_exist:
        if matches_exist:
            raise ValueError('Matches already exist without a bracket; inspect the tournament before starting')
        from controllers.tournament_controller import _perform_tournament_lock
        ok, error = _perform_tournament_lock(tournament)
        if not ok:
            raise ValueError(error)
    elif not matches_exist:
        raise ValueError('The existing bracket has no matches; inspect it before starting')

    tournament.status = 'in_progress'
    tournament.started_at = tournament.started_at or datetime.utcnow()

    if admin_user_id:
        log_admin_action(
            admin_user_id, action,
            entity_type='tournament', entity_id=tournament.id,
            summary=f"Started tournament '{tournament.tournament_name}'",
        )

    db.session.commit()
    return {'tournament_id': tournament.id, 'status': tournament.status}


def reopen_empty_tournament(tournament_id, admin_user_id):
    """Reopen an unplayed tournament and wait for its configured capacity."""
    from database import GameRoom, TournamentSchedule
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.status not in ('locked', 'in_progress'):
        raise ValueError('Only a locked or live tournament can be reopened')
    if (TournamentBracket.query.filter_by(tournament_id=tournament.id).first()
            or TournamentMatch.query.filter_by(tournament_id=tournament.id).first()
            or GameRoom.query.filter_by(tournament_id=tournament.id).first()):
        raise ValueError('Cannot reopen a tournament with existing bracket slots, matches or game rooms')
    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, status='registered').all()
    if len(participants) >= tournament.max_players:
        raise ValueError('This tournament already has all its seats filled')
    tournament.status = 'open'
    tournament.current_player_count = len(participants)
    tournament.locked_player_count = None
    tournament.locked_at = None
    tournament.started_at = None
    for participant in participants:
        participant.lock_voted = False
    schedule = TournamentSchedule.query.filter_by(tournament_id=tournament.id).first()
    if schedule is None:
        schedule = TournamentSchedule(tournament_id=tournament.id)
        db.session.add(schedule)
    schedule.start_option = 'seats_filled'
    schedule.fallback_option = 'seats_filled'
    schedule.scheduled_start_at = None
    schedule.custom_time_str = None
    log_admin_action(
        admin_user_id, 'tournament.reopen', entity_type='tournament',
        entity_id=tournament.id,
        summary=f'Reopened unplayed tournament #{tournament.id}; waiting for all seats',
    )
    db.session.commit()
    from controllers.tournament_controller import _emit_tournament_updated
    _emit_tournament_updated(tournament)
    return {'tournament_id': tournament.id, 'status': tournament.status,
            'registered_players': len(participants), 'max_players': tournament.max_players}


def complete_tournament(tournament_id, admin_user_id=None):
    """Admin force-completes a tournament (no prize auto-award)."""
    from controllers.tournament_controller import _has_paid_entries
    if _has_paid_entries(tournament_id):
        raise ValueError('Paid entries require prize reconciliation')
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.prize_schedule or (tournament.entry_balance_type == 'promotional' and not tournament.is_promotional):
        raise ValueError('This funded tournament must complete through its match results')
    tournament.status = 'completed'
    tournament.completed_at = tournament.completed_at or datetime.utcnow()

    matches = TournamentMatch.query.filter_by(tournament_id=tournament.id).all()
    for match in matches:
        if match.status not in ('completed', 'cancelled'):
            match.status = 'cancelled'

    if admin_user_id:
        log_admin_action(
            admin_user_id, 'tournament.complete',
            entity_type='tournament', entity_id=tournament.id,
            summary=f"Force-completed tournament '{tournament.tournament_name}'",
        )

    db.session.commit()
    return {'tournament_id': tournament.id, 'status': tournament.status}


def dashboard_summary():
    from database import AdminAuditLog, Dispute, WalletWithdrawal
    return {
        'total_users': User.query.count(),
        'active_users': User.query.filter_by(is_active=True).count(),
        'total_tournaments': Tournament.query.count(),
        'open_tournaments': Tournament.query.filter_by(status='open').count(),
        'in_progress_tournaments': Tournament.query.filter_by(status='in_progress').count(),
        'pending_disputes': Dispute.query.filter_by(status='pending').count(),
        'pending_wallet_withdrawals': WalletWithdrawal.query.filter_by(status='pending_review').count(),
        'total_credits_awarded': round(
            db.session.query(db.func.coalesce(db.func.sum(WalletAdjustment.delta), 0))
            .filter(
                WalletAdjustment.delta > 0,
                WalletAdjustment.balance_type.in_(('promotional', 'fake')),
            ).scalar() or 0, 2
        ),
        'recent_audit_actions': AdminAuditLog.query.count(),
    }


def get_tournament_detail(tournament_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    matches = TournamentMatch.query.filter_by(tournament_id=tournament.id).order_by(TournamentMatch.id).all()
    participants = TournamentParticipant.query.filter_by(tournament_id=tournament.id).all()
    entries = db.session.query(Transaction, Player.user_id).join(
        Player, Player.id == Transaction.player_id,
    ).filter(
        Transaction.tournament_id == tournament.id,
        Transaction.transaction_type.in_((TX_ENTRY_FEE, TX_PROMOTIONAL_ENTRY)),
    ).order_by(Transaction.id).all()

    fixtures = []
    for match in matches:
        bracket = TournamentBracket.query.get(match.bracket_id) if match.bracket_id else None
        fixtures.append({
            'id': match.id,
            'round_name': bracket.round_name if bracket else None,
            'player1_id': match.player1_id,
            'player1_name': _username(match.player1_id),
            'player2_id': match.player2_id,
            'player2_name': _username(match.player2_id),
            'status': match.status,
            'winner_id': match.winner_id,
            'game_room_id': match.game_room_id,
        })

    return {
        'id': tournament.id,
        'tournament_code': tournament.tournament_code,
        'tournament_name': tournament.tournament_name,
        'tournament_type': tournament.tournament_type,
        'status': tournament.status,
        'entry_fee': tournament.entry_fee,
        'entry_balance_type': tournament_entry_balance_type(tournament),
        'stored_entry_balance_type': tournament.entry_balance_type,
        'entry_funding_conflict': tournament_has_funding_conflict(tournament),
        'entry_transactions': [
            {'user_id': user_id, 'balance_type': tx.balance_type, 'status': tx.status, 'amount': tx.amount}
            for tx, user_id in entries
        ],
        'prize_pool_amount': tournament.prize_pool_amount,
        'prize_preview': prize_preview(tournament),
        'prize_platform_amount': (float(tournament.prize_platform_amount)
                                  if tournament.prize_platform_amount is not None else None),
        'current_player_count': tournament.current_player_count,
        'max_players': tournament.max_players,
        'creator_id': tournament.creator_id,
        'creator_name': _username(tournament.creator_id),
        'locked_at': tournament.locked_at.isoformat() if tournament.locked_at else None,
        'started_at': tournament.started_at.isoformat() if tournament.started_at else None,
        'completed_at': tournament.completed_at.isoformat() if tournament.completed_at else None,
        'event': (
            serialize_cup_event_details(tournament)
            if tournament.tournament_type == 'cup' else None
        ),
        'participants': [
            {
                'user_id': p.user_id,
                'username': _username(p.user_id),
                'status': p.status,
                'payment_status': p.payment_status,
                'payment_method': p.payment_method,
                'paid_amount': p.paid_amount,
            }
            for p in participants
        ],
        'fixtures': fixtures,
    }


def _serialize_audit_log(log):
    return {
        'id': log.id,
        'admin_user_id': log.admin_user_id,
        'admin_username': _username(log.admin_user_id),
        'action': log.action,
        'entity_type': log.entity_type,
        'entity_id': log.entity_id,
        'summary': log.summary,
        'details': log.details,
        'created_at': log.created_at.isoformat() if log.created_at else None,
    }


def list_audit_logs(limit=100):
    logs = AdminAuditLog.query.order_by(AdminAuditLog.created_at.desc()).limit(limit).all()
    return [_serialize_audit_log(log) for log in logs]


# -----------------------------
# USER ACTIVITY (financial ledger + audit trail for ONE user)
# -----------------------------

def _serialize_transaction(tx):
    return {
        'id': tx.id,
        'transaction_type': tx.transaction_type,
        'amount': tx.amount,
        'balance_type': tx.balance_type,
        'balance_before': tx.balance_before,
        'balance_after': tx.balance_after,
        'description': tx.description,
        'status': getattr(tx, 'status', None),
        'external_ref_id': tx.external_ref_id,
        'gateway_transaction_id': tx.gateway_transaction_id,
        'currency': tx.currency,
        'payment_environment': tx.payment_environment,
        'reconciled_at': tx.reconciled_at.isoformat() if tx.reconciled_at else None,
        'reconciliation_code': tx.reconciliation_code,
        'tournament_id': tx.tournament_id,
        'created_at': tx.created_at.isoformat() if tx.created_at else None,
    }


def payment_activity(status=None, limit=100, before_id=None):
    """Read-only activity for gateway payment intents, including stale ones."""
    query = Transaction.query.filter(
        Transaction.transaction_type.in_((TX_WALLET_TOPUP, TX_ENTRY_FEE, TX_PLAN_PURCHASE)),
        Transaction.payment_environment.is_not(None),
    )
    stale_before = datetime.utcnow() - timedelta(hours=1)
    if status == 'stale':
        query = query.filter(
            Transaction.status.in_(('initiated', 'pending', 'processing')),
            Transaction.created_at < stale_before,
        )
    elif status:
        query = query.filter(Transaction.status == status)
    if before_id is not None:
        query = query.filter(Transaction.id < before_id)
    rows = query.order_by(Transaction.id.desc()).limit(limit + 1).all()
    return {
        'payments': [
            {**_serialize_transaction(tx), 'player_id': tx.player_id}
            for tx in rows[:limit]
        ],
        'next_before_id': rows[limit - 1].id if len(rows) > limit else None,
        'real_money_enabled': current_app.config.get('REAL_MONEY_ENABLED', False),
    }


def list_user_transactions(user_id, limit=200):
    """All wallet transactions for a user (via their player row)."""
    player = get_player_by_user_id(user_id)
    if player is None:
        return []
    txs = Transaction.query.filter_by(player_id=player.id)\
        .order_by(Transaction.id.desc()).limit(limit).all()
    return [_serialize_transaction(tx) for tx in txs]


def list_user_audit_logs(user_id, limit=200):
    """Admin audit entries that directly affected a user (user updates, wallet adjusts)."""
    logs = AdminAuditLog.query.filter(
        or_(
            (AdminAuditLog.entity_type == 'user') & (AdminAuditLog.entity_id == user_id),
            (AdminAuditLog.entity_type == 'wallet') & (AdminAuditLog.entity_id == user_id),
        )
    ).order_by(AdminAuditLog.created_at.desc()).limit(limit).all()
    return [_serialize_audit_log(log) for log in logs]


def user_activity(user_id):
    """Full admin activity view for one user: profile + financial ledger + audit trail."""
    user = User.query.get(user_id)
    if user is None:
        raise ValueError('User not found')
    return {
        'user': _serialize_user(user),
        'transactions': list_user_transactions(user_id),
        'audit_logs': list_user_audit_logs(user_id),
    }


# -----------------------------
# BACKEND PRINT LOG VIEWER
# -----------------------------

def _print_log_path():
    configured = current_app.config.get('PRINT_LOG_FILE')
    if configured:
        return configured
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'logs', 'print_logs.txt',
    )


def read_backend_logs(tail=200, search=None):
    """Return the last `tail` lines of the backend print log (optionally filtered)."""
    path = _print_log_path()
    if not os.path.exists(path):
        return {'log_file': path, 'lines': [], 'total': 0}

    lines = []
    try:
        # Read the last ~1 MB so the tail stays cheap even for large files.
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start = max(0, size - (1024 * 1024))
            f.seek(start)
            data = f.read()
        lines = data.splitlines()
        if start > 0 and lines:
            lines = lines[1:]  # drop the partial line when we seeked mid-line
        if search:
            needle = search.lower()
            lines = [ln for ln in lines if needle in ln.lower()]
    except Exception as exc:
        return {'log_file': path, 'lines': [], 'total': 0, 'error': str(exc)}

    lines = lines[-int(tail):]
    return {'log_file': path, 'lines': lines, 'total': len(lines)}


def clear_backend_logs():
    """Truncate the backend print log file."""
    path = _print_log_path()
    try:
        open(path, 'w').close()
        return {'cleared': True, 'log_file': path}
    except Exception as exc:
        return {'cleared': False, 'log_file': path, 'error': str(exc)}


# -----------------------------
# WALLET CONTROLS
# -----------------------------

def adjust_wallet(
    admin_user_id, user_id, balance_type, delta, reason,
    *, notify_credit_award=False, notify_real_deposit=False,
):
    """Adjust real money or promotional credits with an audit reason."""
    if balance_type == 'fake':
        balance_type = 'promotional'
    if balance_type not in ('real', 'promotional'):
        raise ValueError('balance_type must be "real" or "promotional"')
    if balance_type == 'real':
        if not current_app.config.get('REAL_MONEY_ENABLED'):
            raise ValueError('Real wallet adjustments are paused')
        operator = db.session.get(User, admin_user_id)
        if not operator or not operator.is_super_admin:
            raise ValueError('Real wallet adjustments require a super-admin')
    delta = float(delta)
    if not math.isfinite(delta):
        raise ValueError('Enter a valid amount')
    if notify_real_deposit and (balance_type != 'real' or round(delta, 2) <= 0):
        raise ValueError('A real wallet deposit must be at least E0.01')
    if delta == 0:
        raise ValueError('delta must be non-zero')
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A reason is required for wallet adjustments')

    player = Player.query.filter_by(user_id=user_id).with_for_update().first()
    if player is None:
        raise ValueError('Player profile not found')

    current = (
        player.real_balance
        if balance_type == 'real'
        else player.promotional_credit_balance
    )
    new_balance = round(current + delta, 2)
    if new_balance < 0:
        raise ValueError(f'Adjustment would make the balance negative ({new_balance:.2f})')

    if balance_type == 'real':
        player.real_balance = new_balance
    else:
        player.promotional_credit_balance = new_balance
        if delta > 0 and new_balance > 0:
            from config import GameConfig
            player.promotional_credit_expires_at = (
                datetime.utcnow() + GameConfig.get_promotional_credit_expiry()
            )

    adjustment = WalletAdjustment(
        user_id=user_id,
        balance_type=balance_type,
        delta=round(delta, 2),
        reason=reason,
        admin_user_id=admin_user_id,
    )
    db.session.add(adjustment)
    db.session.flush()
    if balance_type == 'promotional' and delta > 0:
        from services.league_service import record_credit_award
        record_credit_award(
            f'wallet-adjustment:{adjustment.id}', player.id, delta, 'manual_award',
            source_id=adjustment.id, admin_user_id=admin_user_id,
            reason=reason, occurred_at=adjustment.created_at,
        )
    if balance_type == 'real':
        log_transaction(
            player_id=player.id,
            transaction_type='admin_wallet_adjustment',
            amount=round(delta, 2),
            balance_type='real',
            balance_before=current,
            balance_after=new_balance,
            description=f'Wallet adjustment #{adjustment.id}',
            commit=False,
            status='completed',
        )
    notification = None
    if notify_real_deposit:
        from services.wallet_notification_service import queue_admin_real_wallet_deposit
        notification = queue_admin_real_wallet_deposit(user_id, adjustment.id, adjustment.delta)
    if notify_credit_award and balance_type == 'promotional' and delta > 0:
        # The outbox row is part of this same transaction. The dedicated worker
        # sends later, so OpenWA latency cannot freeze the admin dashboard.
        from services.wallet_notification_service import queue_admin_credit_award
        notification = queue_admin_credit_award(user_id, adjustment.id, delta)
    log_admin_action(
        admin_user_id, 'wallet.adjust',
        entity_type='wallet', entity_id=user_id,
        summary=f'{balance_type} balance adjusted by {delta:+.2f} (new: {new_balance:.2f})',
        details=reason,
    )
    db.session.commit()
    return {
        'user_id': user_id,
        'balance_type': balance_type,
        'new_balance': new_balance,
        'wallet_notification_queued': bool(notification),
    }


def award_credits(admin_user_id, user_id, amount, balance_type='promotional', reason='Points awarded'):
    """Award nonwithdrawable promotional credits to a player's wallet."""
    if float(amount) <= 0:
        raise ValueError('amount must be positive')
    return adjust_wallet(
        admin_user_id, user_id, balance_type, float(amount),
        reason or 'Points awarded',
        notify_credit_award=True,
    )


def renew_promotional_credits(admin_user_id, user_id, reason):
    """Extend a positive promotional balance by its configured lifetime."""
    player = get_player_by_user_id(user_id)
    if player is None:
        raise ValueError('Player profile not found')
    balance = round(float(player.promotional_credit_balance or 0.0), 2)
    if balance <= 0:
        raise ValueError('There is no points balance to renew')
    reason = str(reason or '').strip()
    if not reason:
        raise ValueError('A reason is required to renew points')

    from config import GameConfig
    expires_at = datetime.utcnow() + GameConfig.get_promotional_credit_expiry()
    player.promotional_credit_expires_at = expires_at
    log_admin_action(
        admin_user_id, 'wallet.promotional_credits.renew',
        entity_type='wallet', entity_id=user_id,
        summary=f'Renewed points for user #{user_id}',
        details=json.dumps({'balance': balance, 'reason': reason}),
    )
    db.session.commit()
    return {
        'user_id': user_id,
        'balance': balance,
        'expires_at': expires_at.isoformat(),
    }


# -----------------------------
# CUP QUALIFICATION ROSTER
# -----------------------------

CUP_ROSTER_STATUSES = {
    'qualified', 'checked_in', 'reserve', 'duplicate_win',
    'revoked', 'replaced',
}
CUP_SEAT_SOURCES = {'bracket_winner', 'admin_invite', 'sponsor', 'testing'}
MANUAL_CUP_SEAT_SOURCES = CUP_SEAT_SOURCES - {'bracket_winner'}


def _cup_allocations(tournament):
    return {
        'bracket_winner': int(tournament.cup_qualifier_seats or 0),
        'admin_invite': int(tournament.cup_admin_invite_seats or 0),
        'sponsor': int(tournament.cup_sponsor_seats or 0),
        'testing': int(tournament.cup_testing_seats or 0),
    }


def _allocation_counts(tournament):
    return {
        source: CupQualification.query.filter(
            CupQualification.target_cup_tournament_id == tournament.id,
            CupQualification.seat_source == source,
            CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
        ).count()
        for source in CUP_SEAT_SOURCES
    }


def _cup_event_key(tournament):
    """Read the stable event key stored with a Cup without trusting free text."""
    try:
        event = json.loads(tournament.notes or '{}')
    except (TypeError, ValueError):
        event = {}
    return str(event.get('event_key') or '').strip()


def _sync_existing_qualifiers_to_cup(tournament):
    """Attach already-earned winner seats to a newly created open Cup.

    Qualifications can be earned before an administrator creates the Cup.  New
    qualifications are attached by ``award_cup_qualification``; this backfill
    closes the historical gap without changing their qualification status.
    Checked-in players are intentionally prioritised, then the original
    qualification order is preserved.  No more than the configured
    bracket-winner allocation can be attached.
    """
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        return []

    event_key = _cup_event_key(tournament)
    if not event_key:
        return []
    allocation = int(tournament.cup_qualifier_seats or 0)
    occupied = _allocation_counts(tournament)['bracket_winner']
    available = max(allocation - occupied, 0)
    if not available:
        return []

    candidates = CupQualification.query.filter(
        CupQualification.event_key == event_key,
        CupQualification.seat_source == 'bracket_winner',
        CupQualification.target_cup_tournament_id.is_(None),
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
        CupQualification.seat_key.isnot(None),
    ).all()
    candidates.sort(key=lambda item: (
        item.status != 'checked_in', item.qualified_at, item.id,
    ))

    seated = []
    for qualification in candidates[:available]:
        qualification.target_cup_tournament_id = tournament.id
        existing = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id, user_id=qualification.user_id
        ).first()
        if existing is None:
            participant = add_tournament_participant(
                tournament.id,
                qualification.user_id,
                payment_status='completed',
                paid_amount=0.0,
                payment_method='cup_qualification',
            )
            participant.payment_completed_at = datetime.utcnow()
            participant.notes = f'Cup qualification #{qualification.id}'
        seated.append(qualification)

    if seated:
        tournament.current_player_count = TournamentParticipant.query.filter_by(
            tournament_id=tournament.id
        ).count()
    return seated


def _remove_open_cup_seat(qualification, tournament, admin_user_id, reason):
    """Safely return a pre-start Cup player to reserve and free their slot."""
    if tournament.status != 'open':
        raise ValueError('Cup seats are locked after bracket generation')
    if qualification.target_cup_tournament_id != tournament.id:
        raise ValueError('This qualification is not seated in the selected Cup')
    if qualification.status not in ACTIVE_QUALIFICATION_STATUSES:
        raise ValueError('Only an active Cup seat can be removed')

    participant = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=qualification.user_id
    ).first()
    if participant is not None:
        db.session.delete(participant)
        db.session.flush()

    qualification.status = 'reserve'
    qualification.seat_key = None
    qualification.checked_in_at = None
    qualification.status_updated_at = datetime.utcnow()
    qualification.status_updated_by = admin_user_id
    qualification.notes = reason
    tournament.current_player_count = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).count()


def _set_cup_allocations(tournament, capacity, values):
    reserved = {}
    for source in ('admin_invite', 'sponsor', 'testing'):
        try:
            count = int(values.get(source, 0) or 0)
        except (TypeError, ValueError):
            raise ValueError('Cup seat allocations must be whole numbers')
        if count < 0:
            raise ValueError('Cup seat allocations cannot be negative')
        reserved[source] = count
    reserved_total = sum(reserved.values())
    if 'bracket_winner' in values:
        try:
            bracket_winners = int(values.get('bracket_winner') or 0)
        except (TypeError, ValueError):
            raise ValueError('Bracket-winner seats must be a whole number')
        if bracket_winners < 0:
            raise ValueError('Bracket-winner seats cannot be negative')
        if bracket_winners + reserved_total != capacity:
            raise ValueError(
                f'Bracket-winner and manual allocations must total {capacity} seats'
            )
    else:
        if reserved_total > capacity:
            raise ValueError('Reserved Cup seats cannot exceed Cup capacity')
        # Preserve the old API behavior for callers that only submit manual
        # allocations: ordinary tournament winners receive all remaining seats.
        bracket_winners = capacity - reserved_total
    tournament.cup_qualifier_seats = bracket_winners
    tournament.cup_admin_invite_seats = reserved['admin_invite']
    tournament.cup_sponsor_seats = reserved['sponsor']
    tournament.cup_testing_seats = reserved['testing']
    return _cup_allocations(tournament)


def _serialize_cup_qualification(qualification, seat_number=None):
    payload = qualification.to_dict()
    payload.update({
        'username': _username(qualification.user_id),
        'source_tournament_name': (
            qualification.source_tournament.tournament_name
            if qualification.source_tournament else None
        ),
        'source_tournament_code': (
            qualification.source_tournament.tournament_code
            if qualification.source_tournament else None
        ),
        'seat_number': seat_number,
        'notes': qualification.notes,
        'original_username': _username(qualification.original_user_id),
        'seat_source_label': (qualification.seat_source or 'bracket_winner').replace('_', ' '),
        'is_seated_in_target_cup': bool(
            qualification.target_cup_tournament_id
            and qualification.status in ACTIVE_QUALIFICATION_STATUSES
        ),
    })
    return payload


def list_cup_qualifications(event_key=None, status='', capacity=None):
    event_key = (event_key or current_app.config.get('CUP_EVENT_KEY') or '').strip()
    target_cup = None
    for candidate in Tournament.query.filter(
        Tournament.tournament_type == 'cup',
        Tournament.status.notin_(('cancelled', 'completed')),
    ).order_by(Tournament.id.desc()).all():
        try:
            candidate_event = json.loads(candidate.notes or '{}').get('event_key')
        except (TypeError, ValueError):
            candidate_event = None
        if candidate_event == event_key:
            target_cup = candidate
            break
    query = CupQualification.query.filter_by(event_key=event_key)
    if status:
        if status not in CUP_ROSTER_STATUSES:
            raise ValueError('Invalid Cup qualification status')
        query = query.filter_by(status=status)
    records = query.order_by(
        CupQualification.qualified_at.asc(), CupQualification.id.asc()
    ).all()

    all_event_records = CupQualification.query.filter_by(event_key=event_key).all()
    active_records = [
        record for record in all_event_records
        if record.status in ACTIVE_QUALIFICATION_STATUSES
    ]
    active_ids = {
        record.id: seat_number
        for seat_number, record in enumerate(
            sorted(active_records, key=lambda item: (item.qualified_at, item.id)),
            start=1,
        )
    }
    allowed_capacities = tuple(current_app.config.get(
        'CUP_ALLOWED_CAPACITIES', (16, 32, 64)
    ))
    try:
        capacity = int(
            capacity if capacity is not None
            else current_app.config.get('CUP_DEFAULT_CAPACITY', 64)
        )
    except (TypeError, ValueError):
        raise ValueError('Cup capacity must be 16, 32 or 64')
    if capacity not in allowed_capacities:
        raise ValueError('Cup capacity is not enabled')
    checked_in_seats = sum(
        record.status == 'checked_in' for record in active_records
    )
    unchecked_seats = len(active_records) - checked_in_seats
    check_in_required = bool(
        current_app.config.get('CUP_REQUIRE_CHECK_IN_TO_START', True)
    )
    roster_full = len(active_records) == capacity
    counts = {
        roster_status: sum(record.status == roster_status for record in all_event_records)
        for roster_status in sorted(CUP_ROSTER_STATUSES)
    }
    return {
        'event_key': event_key,
        'season': current_app.config.get('CUP_SEASON'),
        'cup_enabled': bool(current_app.config.get('CUP_ENABLED', False)),
        'qualification_enabled': bool(
            current_app.config.get('CUP_QUALIFICATION_ENABLED', False)
        ),
        'capacity': capacity,
        'allowed_capacities': list(allowed_capacities),
        'active_seats': len(active_records),
        'checked_in_seats': checked_in_seats,
        'unchecked_seats': unchecked_seats,
        'remaining_seats': max(capacity - len(active_records), 0),
        'roster_full': roster_full,
        'check_in_required': check_in_required,
        'ready_to_lock': roster_full,
        'ready_to_start': roster_full and (
            not check_in_required or checked_in_seats == capacity
        ),
        'counts': counts,
        'qualifications': [
            _serialize_cup_qualification(
                record,
                active_ids.get(record.id),
            )
            for record in records
        ],
        'target_cup': ({
            'id': target_cup.id,
            'name': target_cup.tournament_name,
            'status': target_cup.status,
            'creation_mode': target_cup.cup_creation_mode,
            'players': target_cup.current_player_count,
            'capacity': target_cup.max_players,
            'allocations': _cup_allocations(target_cup),
            'allocation_counts': _allocation_counts(target_cup),
            'unseated_bracket_winners': sum(
                record.status in ACTIVE_QUALIFICATION_STATUSES
                and record.seat_source == 'bracket_winner'
                and record.target_cup_tournament_id is None
                for record in active_records
            ),
        } if target_cup else None),
    }


def create_cup_tournament(
    admin_user_id, tournament_name=None, event_key=None, capacity=None,
    event_details=None, creation_mode='roster', seat_allocations=None,
):
    """Lock the approved roster into one balanced payout-free Cup bracket."""
    if not current_app.config.get('CUP_ENABLED', False):
        raise ValueError('Cup tournament creation is disabled by CUP_ENABLED')
    if current_app.config.get('CUP_CASH_PAYOUTS_ENABLED', False):
        raise ValueError('Cup cash payouts are not available in Version 3')

    configured_event = (current_app.config.get('CUP_EVENT_KEY') or '').strip()
    event_key = (event_key or configured_event).strip()
    if not event_key or event_key != configured_event:
        raise ValueError('Cup creation is limited to the configured pilot event')

    allowed_capacities = tuple(current_app.config.get(
        'CUP_ALLOWED_CAPACITIES', (16, 32, 64)
    ))
    try:
        capacity = int(
            capacity if capacity is not None
            else current_app.config.get('CUP_DEFAULT_CAPACITY', 64)
        )
    except (TypeError, ValueError):
        raise ValueError('Cup capacity must be 16, 32 or 64')
    if capacity not in allowed_capacities:
        raise ValueError(
            'Cup capacity must be one of: '
            + ', '.join(str(value) for value in allowed_capacities)
        )
    existing = Tournament.query.filter(
        Tournament.tournament_type == 'cup',
        Tournament.status.notin_(('cancelled', 'completed')),
    ).first()
    if existing is not None:
        raise ValueError('A Cup tournament has already been created for this pilot')

    creation_mode = str(creation_mode or 'roster').strip().lower()
    if creation_mode not in {'roster', 'empty'}:
        raise ValueError('Cup creation mode must be roster or empty')

    if creation_mode == 'empty':
        tournament = create_tournament_record(
            creator_id=admin_user_id,
            tournament_type='cup',
            tournament_name=(tournament_name or '').strip() or 'uMshova Cup',
            entry_fee=0.0,
            max_players=capacity,
            is_auto_lock=True,
            locked_player_count=capacity,
        )
        tournament.prize_pool_amount = 0.0
        tournament.current_player_count = 0
        tournament.status = 'open'
        tournament.cup_creation_mode = 'empty'
        allocations = _set_cup_allocations(
            tournament, capacity, seat_allocations or {}
        )
        tournament.notes = json.dumps({
            'event_key': event_key,
            'season': current_app.config.get('CUP_SEASON'),
            'creation_mode': 'empty',
            'cash_payouts_enabled': False,
        })
        apply_cup_event_details(tournament, event_details or {})
        db.session.flush()
        automatically_seated = _sync_existing_qualifiers_to_cup(tournament)
        log_admin_action(
            admin_user_id, 'cup_tournament.create_empty',
            entity_type='tournament', entity_id=tournament.id,
            summary=f'Created empty {capacity}-player Cup for {event_key}',
            details=json.dumps({
                'allocations': allocations,
                'automatically_seated_qualification_ids': [
                    qualification.id for qualification in automatically_seated
                ],
            }),
        )
        db.session.commit()
        return {
            'tournament_id': tournament.id,
            'tournament_code': tournament.tournament_code,
            'event_key': event_key,
            'status': tournament.status,
            'players': tournament.current_player_count,
            'capacity': capacity,
            'bracket_slots': 0,
            'allocations': allocations,
            'allocation_counts': _allocation_counts(tournament),
            'automatically_seated_qualifiers': len(automatically_seated),
            'cash_prizes_enabled': False,
            'event': serialize_cup_event_details(tournament),
        }

    roster = CupQualification.query.filter(
        CupQualification.event_key == event_key,
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
    ).order_by(CupQualification.qualified_at.asc(), CupQualification.id.asc()).all()
    if len(roster) != capacity:
        raise ValueError(
            f'Cup requires exactly {capacity} approved active qualifiers; '
            f'{len(roster)} are currently available'
        )
    if len({qualification.user_id for qualification in roster}) != capacity:
        raise ValueError('Cup roster contains a duplicate active player')
    if any(not qualification.seat_key for qualification in roster):
        raise ValueError('Every approved Cup qualifier must hold an active seat')
    if (
        current_app.config.get('CUP_REQUIRE_CHECK_IN_TO_START', True)
        and any(qualification.status != 'checked_in' for qualification in roster)
    ):
        checked_in = sum(
            qualification.status == 'checked_in' for qualification in roster
        )
        raise ValueError(
            f'Cup check-in is incomplete: {checked_in} of {capacity} players '
            'are checked in'
        )

    tournament = create_tournament_record(
        creator_id=admin_user_id,
        tournament_type='cup',
        tournament_name=(tournament_name or '').strip() or 'uMshova Cup',
        entry_fee=0.0,
        max_players=capacity,
        is_auto_lock=True,
        locked_player_count=capacity,
    )
    tournament.prize_pool_amount = 0.0
    tournament.current_player_count = capacity
    tournament.status = 'locked'
    tournament.cup_creation_mode = 'roster'
    tournament.cup_qualifier_seats = capacity
    tournament.cup_admin_invite_seats = 0
    tournament.cup_sponsor_seats = 0
    tournament.cup_testing_seats = 0
    tournament.locked_at = datetime.utcnow()
    tournament.notes = json.dumps({
        'event_key': event_key,
        'season': current_app.config.get('CUP_SEASON'),
        'qualification_ids': [qualification.id for qualification in roster],
        'cash_payouts_enabled': False,
    })
    apply_cup_event_details(tournament, event_details or {})

    for qualification in roster:
        participant = add_tournament_participant(
            tournament.id,
            qualification.user_id,
            payment_status='completed',
            paid_amount=0.0,
            payment_method='cup_qualification',
        )
        participant.payment_completed_at = datetime.utcnow()
        participant.notes = f'Cup qualification #{qualification.id}'

    log_admin_action(
        admin_user_id,
        'cup_tournament.create',
        entity_type='tournament',
        entity_id=tournament.id,
        summary=f'Created {capacity}-player Cup for {event_key}',
        details=json.dumps({'qualification_ids': [item.id for item in roster]}),
    )

    # Bracket construction is shared with ordinary tournaments and commits the
    # complete Cup, participant roster, audit entry and bracket.
    from controllers.tournament_controller import _build_bracket
    brackets = _build_bracket(tournament)
    return {
        'tournament_id': tournament.id,
        'tournament_code': tournament.tournament_code,
        'event_key': event_key,
        'status': tournament.status,
        'players': capacity,
        'capacity': capacity,
        'allocations': _cup_allocations(tournament),
        'allocation_counts': _allocation_counts(tournament),
        'bracket_slots': len(brackets),
        'cash_prizes_enabled': False,
        'event': serialize_cup_event_details(tournament),
    }


def assign_manual_cup_seat(
    tournament_id, user_id, source, reason, admin_user_id, reference=None,
):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('Manual seats require an empty-allocation Cup')
    if tournament.status != 'open':
        raise ValueError('Cup seats are locked after bracket generation')
    source = str(source or '').strip().lower()
    if source not in MANUAL_CUP_SEAT_SOURCES:
        raise ValueError('Seat source must be admin_invite, sponsor or testing')
    reason = str(reason or '').strip()
    reference = str(reference or '').strip() or None
    if not reason:
        raise ValueError('A manual seat reason is required')
    user = db.session.get(User, int(user_id))
    if user is None or not user.is_active:
        raise ValueError('Select an active registered user')
    if TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=user.id
    ).first() is not None:
        raise ValueError('This player already holds a seat in the Cup')
    allocations = _cup_allocations(tournament)
    counts = _allocation_counts(tournament)
    if counts[source] >= allocations[source]:
        raise ValueError(f'The {source.replace("_", " ")} allocation is full')
    try:
        event = json.loads(tournament.notes or '{}')
    except (TypeError, ValueError):
        event = {}
    event_key = str(event.get('event_key') or '').strip()
    existing = CupQualification.query.filter(
        CupQualification.user_id == user.id,
        CupQualification.event_key == event_key,
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
    ).first()
    if existing is not None:
        raise ValueError('This player already holds an active seat for the Cup event')
    qualification = CupQualification(
        source_tournament_id=None,
        user_id=user.id,
        season=str(event.get('season') or current_app.config.get('CUP_SEASON')),
        event_key=event_key,
        status='qualified',
        seat_key=f'{event_key}:{user.id}',
        target_cup_tournament_id=tournament.id,
        seat_source=source,
        seat_source_reference=reference,
        seat_assigned_by=admin_user_id,
        status_updated_at=datetime.utcnow(),
        status_updated_by=admin_user_id,
        notes=reason,
    )
    db.session.add(qualification)
    db.session.flush()
    participant = add_tournament_participant(
        tournament.id, user.id, payment_status='completed',
        paid_amount=0.0, payment_method=f'cup_{source}',
    )
    participant.payment_completed_at = datetime.utcnow()
    participant.notes = f'Cup {source.replace("_", " ")} seat #{qualification.id}'
    tournament.current_player_count = int(tournament.current_player_count or 0) + 1
    log_admin_action(
        admin_user_id, 'cup_seat.assign_manual',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Assigned {_username(user.id)} to Cup #{tournament.id}',
        details=json.dumps({
            'source': source, 'reference': reference, 'reason': reason,
        }),
    )
    db.session.commit()
    return {
        'qualification': _serialize_cup_qualification(qualification),
        'allocations': allocations,
        'allocation_counts': _allocation_counts(tournament),
        'players': tournament.current_player_count,
        'capacity': tournament.max_players,
    }


def assign_existing_qualifier_cup_seat(
    tournament_id, qualification_id, admin_user_id,
):
    """Seat an already-qualified winner in an open allocated Cup."""
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('Qualifier seating requires an empty-allocation Cup')
    if tournament.status != 'open':
        raise ValueError('Cup seats are locked after bracket generation')
    qualification = CupQualification.query.get_or_404(qualification_id)
    if qualification.status not in ACTIVE_QUALIFICATION_STATUSES or not qualification.seat_key:
        raise ValueError('Only an active qualified player can be seated')
    if qualification.seat_source != 'bracket_winner':
        raise ValueError('Only ordinary-tournament winners use qualifier seats')
    if qualification.event_key != _cup_event_key(tournament):
        raise ValueError('The qualification belongs to a different Cup event')
    if qualification.target_cup_tournament_id == tournament.id:
        return {
            'qualification': _serialize_cup_qualification(qualification),
            'already_seated': True,
            'allocations': _cup_allocations(tournament),
            'allocation_counts': _allocation_counts(tournament),
        }
    if qualification.target_cup_tournament_id is not None:
        raise ValueError('This player is already seated in another Cup')
    allocations = _cup_allocations(tournament)
    counts = _allocation_counts(tournament)
    if counts['bracket_winner'] >= allocations['bracket_winner']:
        raise ValueError('The ordinary-tournament winner allocation is full')
    if TournamentParticipant.query.filter_by(
        tournament_id=tournament.id, user_id=qualification.user_id
    ).first() is not None:
        raise ValueError('This player already holds a seat in the Cup')

    qualification.target_cup_tournament_id = tournament.id
    participant = add_tournament_participant(
        tournament.id,
        qualification.user_id,
        payment_status='completed',
        paid_amount=0.0,
        payment_method='cup_qualification',
    )
    participant.payment_completed_at = datetime.utcnow()
    participant.notes = f'Cup qualification #{qualification.id}'
    tournament.current_player_count = int(tournament.current_player_count or 0) + 1
    log_admin_action(
        admin_user_id, 'cup_seat.assign_qualifier',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Seated {_username(qualification.user_id)} in Cup #{tournament.id}',
    )
    db.session.commit()
    return {
        'qualification': _serialize_cup_qualification(qualification),
        'allocations': allocations,
        'allocation_counts': _allocation_counts(tournament),
        'players': tournament.current_player_count,
        'capacity': tournament.max_players,
    }


def remove_open_cup_seat(tournament_id, qualification_id, admin_user_id, reason):
    """Remove a player only before the Cup is locked, retaining an audit trail."""
    reason = str(reason or '').strip()
    if not reason:
        raise ValueError('A reason is required to remove a Cup seat')
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('Seat removal requires an empty-allocation Cup')
    qualification = CupQualification.query.get_or_404(qualification_id)
    user_id = qualification.user_id
    _remove_open_cup_seat(qualification, tournament, admin_user_id, reason)
    log_admin_action(
        admin_user_id, 'cup_seat.remove',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Removed {_username(user_id)} from Cup #{tournament.id}',
        details=reason,
    )
    db.session.commit()
    return {
        'qualification': _serialize_cup_qualification(qualification),
        'allocations': _cup_allocations(tournament),
        'allocation_counts': _allocation_counts(tournament),
        'players': tournament.current_player_count,
        'capacity': tournament.max_players,
    }


def sync_existing_qualifiers_to_cup(tournament_id, admin_user_id):
    """Backfill the winner allocation of an existing, still-open Cup."""
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('Qualifier syncing requires an empty-allocation Cup')
    if tournament.status != 'open':
        raise ValueError('Cup seats are locked after bracket generation')
    seated = _sync_existing_qualifiers_to_cup(tournament)
    log_admin_action(
        admin_user_id, 'cup_seat.sync_qualifiers',
        entity_type='tournament', entity_id=tournament.id,
        summary=f'Synchronised {len(seated)} existing qualifiers into Cup #{tournament.id}',
        details=json.dumps({
            'qualification_ids': [qualification.id for qualification in seated],
        }),
    )
    db.session.commit()
    return {
        'seated_qualifiers': len(seated),
        'allocations': _cup_allocations(tournament),
        'allocation_counts': _allocation_counts(tournament),
        'players': tournament.current_player_count,
        'capacity': tournament.max_players,
    }


def start_allocated_cup(tournament_id, admin_user_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('This Cup does not use the empty-allocation workflow')
    if tournament.status != 'open':
        raise ValueError('This Cup has already been locked or started')
    allocations = _cup_allocations(tournament)
    counts = _allocation_counts(tournament)
    if counts != allocations:
        missing = [
            f'{source.replace("_", " ")}: {counts[source]}/{allocations[source]}'
            for source in sorted(allocations) if counts[source] != allocations[source]
        ]
        raise ValueError('Cup allocations are incomplete: ' + ', '.join(missing))
    qualifications = CupQualification.query.filter(
        CupQualification.target_cup_tournament_id == tournament.id,
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
    ).all()
    if current_app.config.get('CUP_REQUIRE_CHECK_IN_TO_START', True):
        unchecked = sum(item.status != 'checked_in' for item in qualifications)
        if unchecked:
            raise ValueError(f'Cup check-in is incomplete: {unchecked} player(s) remain')
    if TournamentParticipant.query.filter_by(tournament_id=tournament.id).count() != tournament.max_players:
        raise ValueError('Cup participant count does not match its configured capacity')
    tournament.status = 'locked'
    tournament.locked_at = datetime.utcnow()
    log_admin_action(
        admin_user_id, 'cup_tournament.start_allocated',
        entity_type='tournament', entity_id=tournament.id,
        summary=f'Locked and started allocated Cup #{tournament.id}',
        details=json.dumps({'allocations': allocations}),
    )
    from controllers.tournament_controller import _build_bracket
    brackets = _build_bracket(tournament)
    return {
        'tournament_id': tournament.id,
        'status': tournament.status,
        'players': tournament.current_player_count,
        'capacity': tournament.max_players,
        'bracket_slots': len(brackets),
        'allocations': allocations,
        'allocation_counts': counts,
    }


def update_cup_allocations(tournament_id, values, admin_user_id, reason):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup' or tournament.cup_creation_mode != 'empty':
        raise ValueError('This Cup does not use configurable allocations')
    if tournament.status != 'open':
        raise ValueError('Cup allocations are locked after bracket generation')
    reason = str(reason or '').strip()
    if not reason:
        raise ValueError('An allocation-change reason is required')
    previous = _cup_allocations(tournament)
    proposed = _set_cup_allocations(tournament, tournament.max_players, values)
    counts = _allocation_counts(tournament)
    overfilled = [source for source in proposed if counts[source] > proposed[source]]
    if overfilled:
        db.session.rollback()
        raise ValueError('Cannot reduce an allocation below its occupied seats')
    log_admin_action(
        admin_user_id, 'cup_seat.reallocate',
        entity_type='tournament', entity_id=tournament.id,
        summary=f'Updated Cup #{tournament.id} seat allocations',
        details=json.dumps({'previous': previous, 'new': proposed, 'reason': reason}),
    )
    db.session.commit()
    return {'allocations': proposed, 'allocation_counts': counts}


def update_cup_event_details(tournament_id, data, admin_user_id):
    """Update public Cup date/time/venue information with an audit record."""
    tournament = Tournament.query.get_or_404(tournament_id)
    if 'tournament_name' in data:
        tournament_name = str(data.get('tournament_name') or '').strip()
        if not tournament_name:
            raise ValueError('Cup name is required')
        if len(tournament_name) > 255:
            raise ValueError('Cup name must be 255 characters or fewer')
        tournament.tournament_name = tournament_name
    event = apply_cup_event_details(tournament, data)
    log_admin_action(
        admin_user_id,
        'cup_tournament.update_event_details',
        entity_type='tournament',
        entity_id=tournament.id,
        summary='Updated public Cup event date, time and venue details',
        details=json.dumps({
            'details_complete': event['details_complete'],
            'has_start_at': bool(event['start_at']),
            'has_check_in_at': bool(event['check_in_at']),
            'has_venue': bool(event['venue_name']),
            'has_address': bool(event['venue_address']),
            'has_public_notes': bool(event['public_notes']),
            'has_prize': bool(event['prize_description']),
        }, sort_keys=True),
    )
    db.session.commit()
    return {
        'tournament_id': tournament.id,
        'tournament_name': tournament.tournament_name,
        'event': event,
    }


def _require_cup_tournament(tournament_id):
    tournament = Tournament.query.get_or_404(tournament_id)
    if tournament.tournament_type != 'cup':
        raise ValueError('Placement administration is available only for the Cup')
    return tournament


def _cup_quarter_final_context(tournament):
    brackets = TournamentBracket.query.filter_by(
        tournament_id=tournament.id, round_name='Quarter-Final'
    ).order_by(TournamentBracket.match_number.asc()).all()
    matches = []
    for bracket in brackets:
        match = TournamentMatch.query.filter_by(bracket_id=bracket.id).first()
        if match is not None:
            matches.append(match)
    ready = (
        len(brackets) == 4
        and len(matches) == 4
        and all(match.status == 'completed' and match.loser_id for match in matches)
    )
    quarter_finalists = {
        user_id
        for bracket in brackets
        for user_id in (bracket.player1_id, bracket.player2_id)
        if user_id is not None
    }
    losers = [match.loser_id for match in matches] if ready else []
    return ready, quarter_finalists, losers


def _cup_placement_player(participant):
    return {
        'user_id': participant.user_id,
        'username': _username(participant.user_id),
        'status': participant.status,
        'placement': participant.final_placement,
    }


def get_cup_placements(tournament_id):
    tournament = _require_cup_tournament(tournament_id)
    ready, quarter_finalists, quarter_final_losers = _cup_quarter_final_context(
        tournament
    )
    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).order_by(TournamentParticipant.user_id.asc()).all()
    by_user = {participant.user_id: participant for participant in participants}
    assignments = {
        participant.final_placement: _cup_placement_player(participant)
        for participant in participants
        if participant.final_placement is not None
        and 1 <= participant.final_placement <= 10
    }
    eligible_9_10 = [
        _cup_placement_player(participant)
        for participant in participants
        if participant.status == 'eliminated'
        and participant.user_id not in quarter_finalists
        and (participant.final_placement is None or participant.final_placement in {9, 10})
    ]
    return {
        'tournament_id': tournament.id,
        'tournament_name': tournament.tournament_name,
        'status': tournament.status,
        'quarter_finals_complete': ready,
        'eligible_5_8': [
            _cup_placement_player(by_user[user_id])
            for user_id in quarter_final_losers
            if user_id in by_user
        ],
        'eligible_9_10': eligible_9_10,
        'assignments': {
            str(placement): player
            for placement, player in sorted(assignments.items())
        },
        'shared_prize_recipients': [
            _cup_placement_player(participant)
            for participant in participants
            if participant.final_placement in {5, 6, 7, 8, 9, 10}
        ],
        'eligible_shared_prize_recipients': [
            _cup_placement_player(participant)
            for participant in participants
            if participant.status == 'eliminated'
            and participant.final_placement not in {1, 2, 3, 4}
        ],
    }


def assign_cup_shared_prize_recipients(
    tournament_id, user_ids, admin_user_id, reason
):
    """Select six equal-prize recipients without publishing an internal rank."""
    tournament = _require_cup_tournament(tournament_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A shared-prize selection reason is required')
    try:
        user_ids = [int(user_id) for user_id in user_ids]
    except (TypeError, ValueError):
        raise ValueError('Select six valid shared-prize recipients')
    if len(user_ids) != 6 or len(set(user_ids)) != 6:
        raise ValueError('Select six distinct shared-prize recipients')

    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).all()
    by_user = {participant.user_id: participant for participant in participants}
    if any(user_id not in by_user for user_id in user_ids):
        raise ValueError('Every shared-prize recipient must belong to this Cup')
    if any(
        by_user[user_id].status != 'eliminated'
        or by_user[user_id].final_placement in {1, 2, 3, 4}
        for user_id in user_ids
    ):
        raise ValueError('Shared-prize recipients must be eliminated players outside the top four')

    previous = sorted(
        participant.user_id for participant in participants
        if participant.final_placement in {5, 6, 7, 8, 9, 10}
    )
    for participant in participants:
        if participant.final_placement in {5, 6, 7, 8, 9, 10}:
            participant.final_placement = None
    # Numeric slots remain only for backward-compatible storage. Public/admin
    # responses treat these six people as one unordered equal-prize group.
    for placement, user_id in enumerate(sorted(user_ids), start=5):
        by_user[user_id].final_placement = placement
    log_admin_action(
        admin_user_id,
        'cup_placement.select_shared_prize_group',
        entity_type='tournament', entity_id=tournament.id,
        summary=f'Selected shared-prize recipients for {tournament.tournament_name}',
        details=json.dumps({
            'previous_user_ids': previous,
            'selected_user_ids': sorted(user_ids),
            'reason': reason,
        }),
    )
    db.session.commit()
    return get_cup_placements(tournament.id)


def assign_cup_positions_5_to_8(
    tournament_id, ordered_user_ids, admin_user_id, reason
):
    tournament = _require_cup_tournament(tournament_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A placement-order reason is required')
    try:
        ordered_user_ids = [int(user_id) for user_id in ordered_user_ids]
    except (TypeError, ValueError):
        raise ValueError('Positions 5-8 require four valid player IDs')
    if len(ordered_user_ids) != 4 or len(set(ordered_user_ids)) != 4:
        raise ValueError('Positions 5-8 require four distinct players')

    ready, _, quarter_final_losers = _cup_quarter_final_context(tournament)
    if not ready:
        raise ValueError('All four Cup quarter-finals must be completed first')
    if set(ordered_user_ids) != set(quarter_final_losers):
        raise ValueError('Positions 5-8 must contain exactly the four quarter-final losers')

    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).all()
    by_user = {participant.user_id: participant for participant in participants}
    previous = {
        str(participant.final_placement): participant.user_id
        for participant in participants
        if participant.final_placement in {5, 6, 7, 8}
    }
    for participant in participants:
        if participant.final_placement in {5, 6, 7, 8}:
            participant.final_placement = None
    for placement, user_id in enumerate(ordered_user_ids, start=5):
        by_user[user_id].final_placement = placement

    details = {
        'previous': previous,
        'ordered_user_ids': ordered_user_ids,
        'reason': reason,
    }
    log_admin_action(
        admin_user_id,
        'cup_placement.order_5_8',
        entity_type='tournament',
        entity_id=tournament.id,
        summary=f'Ordered Cup positions 5-8 for {tournament.tournament_name}',
        details=json.dumps(details),
    )
    db.session.commit()
    return get_cup_placements(tournament.id)


def assign_cup_positions_9_to_10(
    tournament_id, ordered_user_ids, admin_user_id, reason
):
    tournament = _require_cup_tournament(tournament_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A manual-selection reason is required')
    try:
        ordered_user_ids = [int(user_id) for user_id in ordered_user_ids]
    except (TypeError, ValueError):
        raise ValueError('Positions 9-10 require two valid player IDs')
    if len(ordered_user_ids) != 2 or len(set(ordered_user_ids)) != 2:
        raise ValueError('Positions 9-10 require two distinct players')

    ready, quarter_finalists, _ = _cup_quarter_final_context(tournament)
    if not ready:
        raise ValueError('All four Cup quarter-finals must be completed first')
    selected = TournamentParticipant.query.filter(
        TournamentParticipant.tournament_id == tournament.id,
        TournamentParticipant.user_id.in_(ordered_user_ids),
    ).all()
    if len(selected) != 2:
        raise ValueError('Both selected players must belong to this Cup')
    if any(
        participant.status != 'eliminated'
        or participant.user_id in quarter_finalists
        or participant.final_placement in {1, 2, 3, 4, 5, 6, 7, 8}
        for participant in selected
    ):
        raise ValueError(
            'Positions 9-10 must be selected from eliminated non-quarter-finalists'
        )

    participants = TournamentParticipant.query.filter_by(
        tournament_id=tournament.id
    ).all()
    by_user = {participant.user_id: participant for participant in participants}
    previous = {
        str(participant.final_placement): participant.user_id
        for participant in participants
        if participant.final_placement in {9, 10}
    }
    for participant in participants:
        if participant.final_placement in {9, 10}:
            participant.final_placement = None
    for placement, user_id in enumerate(ordered_user_ids, start=9):
        by_user[user_id].final_placement = placement

    details = {
        'previous': previous,
        'ordered_user_ids': ordered_user_ids,
        'reason': reason,
    }
    log_admin_action(
        admin_user_id,
        'cup_placement.select_9_10',
        entity_type='tournament',
        entity_id=tournament.id,
        summary=f'Selected Cup positions 9-10 for {tournament.tournament_name}',
        details=json.dumps(details),
    )
    db.session.commit()
    return get_cup_placements(tournament.id)


def _active_cup_participant_for_user(user_id):
    return db.session.query(TournamentParticipant).join(
        Tournament, TournamentParticipant.tournament_id == Tournament.id
    ).filter(
        Tournament.tournament_type == 'cup',
        Tournament.status.in_(('locked', 'in_progress')),
        TournamentParticipant.user_id == user_id,
    ).first()


def list_cup_replacement_candidates(event_key=None):
    """Return data-backed runner-up and admin-verified referral candidates."""
    event_key = (event_key or current_app.config.get('CUP_EVENT_KEY') or '').strip()
    active_user_ids = {
        row.user_id for row in CupQualification.query.filter(
            CupQualification.event_key == event_key,
            CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
        ).all()
    }
    cup_user_ids = {
        row.user_id for row in db.session.query(TournamentParticipant).join(
            Tournament, TournamentParticipant.tournament_id == Tournament.id
        ).filter(Tournament.tournament_type == 'cup').all()
    }
    excluded = active_user_ids | cup_user_ids

    runner_up_rows = Tournament.query.filter(
        Tournament.tournament_type.in_(('standard', 'premium', 'deluxe')),
        Tournament.max_players.in_((4, 8, 16)),
        Tournament.status == 'completed',
        Tournament.runner_up_id.isnot(None),
    ).order_by(Tournament.completed_at.desc(), Tournament.id.desc()).all()
    runner_up_summary = {}
    for tournament in runner_up_rows:
        if tournament.runner_up_id in excluded:
            continue
        user = User.query.get(tournament.runner_up_id)
        if user is None or not user.is_active:
            continue
        summary = runner_up_summary.setdefault(user.id, {
            'user_id': user.id,
            'username': user.username,
            'source_type': 'runner_up',
            'source_tournament_id': tournament.id,
            'source_tournament_name': tournament.tournament_name,
            'source_tournament_size': tournament.max_players,
            'runner_up_count': 0,
            'verified_referral_count': int(user.verified_referral_count or 0),
        })
        summary['runner_up_count'] += 1

    referral_users = User.query.filter(
        User.is_active.is_(True),
        User.verified_referral_count > 0,
    ).order_by(User.verified_referral_count.desc(), User.username.asc()).all()
    referral_leaders = [
        {
            'user_id': user.id,
            'username': user.username,
            'source_type': 'referral_leader',
            'source_tournament_id': None,
            'source_tournament_name': None,
            'source_tournament_size': None,
            'runner_up_count': runner_up_summary.get(user.id, {}).get(
                'runner_up_count', 0
            ),
            'verified_referral_count': int(user.verified_referral_count or 0),
        }
        for user in referral_users
        if user.id not in excluded
    ]
    return {
        'event_key': event_key,
        'runner_ups': list(runner_up_summary.values())[:50],
        'referral_leaders': referral_leaders[:25],
    }


def replace_absent_cup_player(
    qualification_id,
    candidate_user_id,
    source_type,
    admin_user_id,
    reason,
    source_tournament_id=None,
):
    """Replace an absent qualifier before their first Cup match begins."""
    qualification = CupQualification.query.get_or_404(qualification_id)
    reason = (reason or '').strip()
    source_type = (source_type or '').strip()
    if not reason:
        raise ValueError('An absence and replacement reason is required')
    if qualification.status not in ACTIVE_QUALIFICATION_STATUSES or not qualification.seat_key:
        raise ValueError('Only an active Cup seat can be replaced')
    try:
        candidate_user_id = int(candidate_user_id)
    except (TypeError, ValueError) as exc:
        raise ValueError('A valid replacement player is required') from exc
    if candidate_user_id == qualification.user_id:
        raise ValueError('Replacement player must be different from the absent player')
    candidate = User.query.get(candidate_user_id)
    if candidate is None or not candidate.is_active:
        raise ValueError('Replacement player must have an active account')
    other_active = CupQualification.query.filter(
        CupQualification.user_id == candidate.id,
        CupQualification.event_key == qualification.event_key,
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
    ).first()
    if other_active is not None:
        raise ValueError('Replacement player already holds an active Cup seat')
    if _active_cup_participant_for_user(candidate.id) is not None:
        raise ValueError('Replacement player is already registered in an active Cup')

    source_reference = None
    if source_type == 'runner_up':
        try:
            source_tournament_id = int(source_tournament_id)
        except (TypeError, ValueError) as exc:
            raise ValueError('A valid runner-up tournament is required') from exc
        source_tournament = Tournament.query.get(source_tournament_id)
        if (
            source_tournament is None
            or source_tournament.tournament_type not in {'standard', 'premium', 'deluxe'}
            or source_tournament.max_players not in {4, 8, 16}
            or source_tournament.status != 'completed'
            or source_tournament.runner_up_id != candidate.id
        ):
            raise ValueError('Player is not the recorded runner-up for that ordinary tournament')
        source_reference = f'tournament:{source_tournament.id}'
    elif source_type == 'referral_leader':
        if int(candidate.verified_referral_count or 0) < 1:
            raise ValueError('Player has no administrator-verified referrals')
        source_reference = f'verified_referrals:{candidate.verified_referral_count}'
    else:
        raise ValueError('Replacement source must be runner_up or referral_leader')

    absent_user_id = qualification.user_id
    cup_participant = _active_cup_participant_for_user(absent_user_id)
    bracket = None
    match = None
    if cup_participant is not None:
        cup = Tournament.query.get(cup_participant.tournament_id)
        bracket = TournamentBracket.query.filter(
            TournamentBracket.tournament_id == cup.id,
            TournamentBracket.round_number == 1,
            or_(
                TournamentBracket.player1_id == absent_user_id,
                TournamentBracket.player2_id == absent_user_id,
            ),
        ).first()
        if bracket is None:
            raise ValueError('Absent player no longer has a replaceable Round 1 Cup seat')
        match = TournamentMatch.query.filter_by(bracket_id=bracket.id).first()
        if (
            bracket.status == 'completed'
            or match is None
            or match.status != 'scheduled'
            or match.started_at is not None
        ):
            raise ValueError('Cup replacement is locked once the player’s first match begins')

    qualification.original_user_id = qualification.original_user_id or absent_user_id
    qualification.user_id = candidate.id
    qualification.status = 'qualified'
    qualification.seat_key = f'{qualification.event_key}:{candidate.id}'
    qualification.checked_in_at = None
    qualification.status_updated_at = datetime.utcnow()
    qualification.status_updated_by = admin_user_id
    qualification.replacement_source_type = source_type
    qualification.replacement_source_reference = source_reference
    qualification.notes = f'Absent-player replacement: {reason}'

    if cup_participant is not None:
        cup_participant.user_id = candidate.id
        cup_participant.status = 'registered'
        cup_participant.notes = (
            f'Replaced absent user #{absent_user_id}; {source_reference}; {reason}'
        )
        if bracket.player1_id == absent_user_id:
            bracket.player1_id = candidate.id
        if bracket.player2_id == absent_user_id:
            bracket.player2_id = candidate.id
        if match.player1_id == absent_user_id:
            match.player1_id = candidate.id
        if match.player2_id == absent_user_id:
            match.player2_id = candidate.id

    log_admin_action(
        admin_user_id,
        'cup_roster.replace_absent',
        entity_type='cup_qualification',
        entity_id=qualification.id,
        summary=(
            f'Replaced absent {_username(absent_user_id)} with {candidate.username}'
        ),
        details=json.dumps({
            'absent_user_id': absent_user_id,
            'replacement_user_id': candidate.id,
            'source_type': source_type,
            'source_reference': source_reference,
            'cup_tournament_id': cup_participant.tournament_id if cup_participant else None,
            'reason': reason,
        }),
    )
    db.session.commit()
    return {
        'qualification': _serialize_cup_qualification(qualification),
        'absent_user_id': absent_user_id,
        'replacement_user_id': candidate.id,
        'replacement_username': candidate.username,
        'source_type': source_type,
        'source_reference': source_reference,
        'cup_tournament_id': cup_participant.tournament_id if cup_participant else None,
    }


def check_in_cup_qualification(qualification_id, admin_user_id):
    qualification = CupQualification.query.get_or_404(qualification_id)
    if qualification.status == 'checked_in':
        return _serialize_cup_qualification(qualification)
    if qualification.status != 'qualified' or not qualification.seat_key:
        raise ValueError('Only an active qualified seat can be checked in')
    qualification.status = 'checked_in'
    qualification.checked_in_at = datetime.utcnow()
    qualification.status_updated_at = datetime.utcnow()
    qualification.status_updated_by = admin_user_id
    log_admin_action(
        admin_user_id, 'cup_qualification.check_in',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Checked in {_username(qualification.user_id)} for {qualification.event_key}',
    )
    db.session.commit()
    return _serialize_cup_qualification(qualification)


def move_cup_qualification_to_reserve(qualification_id, admin_user_id, reason):
    qualification = CupQualification.query.get_or_404(qualification_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A reserve reason is required')
    if qualification.status not in ACTIVE_QUALIFICATION_STATUSES:
        raise ValueError('Only an active Cup seat can be moved to reserve')
    if _active_cup_participant_for_user(qualification.user_id) is not None:
        raise ValueError('Use the live Cup absent-player replacement control')
    target_cup = (
        Tournament.query.get(qualification.target_cup_tournament_id)
        if qualification.target_cup_tournament_id else None
    )
    if target_cup is not None and target_cup.status == 'open':
        _remove_open_cup_seat(qualification, target_cup, admin_user_id, reason)
        log_admin_action(
            admin_user_id, 'cup_qualification.reserve',
            entity_type='cup_qualification', entity_id=qualification.id,
            summary=f'Moved {_username(qualification.user_id)} to Cup reserve',
            details=reason,
        )
        db.session.commit()
        return _serialize_cup_qualification(qualification)
    qualification.status = 'reserve'
    qualification.seat_key = None
    qualification.checked_in_at = None
    qualification.status_updated_at = datetime.utcnow()
    qualification.status_updated_by = admin_user_id
    qualification.notes = reason
    log_admin_action(
        admin_user_id, 'cup_qualification.reserve',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Moved {_username(qualification.user_id)} to Cup reserve',
        details=reason,
    )
    db.session.commit()
    return _serialize_cup_qualification(qualification)


def revoke_cup_qualification(qualification_id, admin_user_id, reason):
    qualification = CupQualification.query.get_or_404(qualification_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A revocation reason is required')
    if qualification.status in {'revoked', 'replaced'}:
        raise ValueError('This qualification is no longer active')
    if _active_cup_participant_for_user(qualification.user_id) is not None:
        raise ValueError('Use the live Cup absent-player replacement control')
    target_cup = (
        Tournament.query.get(qualification.target_cup_tournament_id)
        if qualification.target_cup_tournament_id else None
    )
    if target_cup is not None and target_cup.status == 'open':
        _remove_open_cup_seat(qualification, target_cup, admin_user_id, reason)
        qualification.status = 'revoked'
        log_admin_action(
            admin_user_id, 'cup_qualification.revoke',
            entity_type='cup_qualification', entity_id=qualification.id,
            summary=f'Revoked Cup qualification for {_username(qualification.user_id)}',
            details=reason,
        )
        db.session.commit()
        return _serialize_cup_qualification(qualification)
    qualification.status = 'revoked'
    qualification.seat_key = None
    qualification.checked_in_at = None
    qualification.status_updated_at = datetime.utcnow()
    qualification.status_updated_by = admin_user_id
    qualification.notes = reason
    log_admin_action(
        admin_user_id, 'cup_qualification.revoke',
        entity_type='cup_qualification', entity_id=qualification.id,
        summary=f'Revoked Cup qualification for {_username(qualification.user_id)}',
        details=reason,
    )
    db.session.commit()
    return _serialize_cup_qualification(qualification)


def replace_cup_qualification(qualification_id, replacement_id, admin_user_id, reason):
    source = CupQualification.query.get_or_404(qualification_id)
    replacement = CupQualification.query.get_or_404(replacement_id)
    reason = (reason or '').strip()
    if not reason:
        raise ValueError('A replacement reason is required')
    if source.id == replacement.id:
        raise ValueError('Replacement qualification must be different')
    if source.status not in ACTIVE_QUALIFICATION_STATUSES or not source.seat_key:
        raise ValueError('Only an active Cup seat can be replaced')
    if _active_cup_participant_for_user(source.user_id) is not None:
        raise ValueError('Use the live Cup absent-player replacement control')
    if replacement.status != 'reserve' or replacement.seat_key:
        raise ValueError('Replacement must be on the reserve list')
    if source.event_key != replacement.event_key:
        raise ValueError('Replacement must belong to the same Cup event')
    other_active = CupQualification.query.filter(
        CupQualification.user_id == replacement.user_id,
        CupQualification.event_key == replacement.event_key,
        CupQualification.status.in_(ACTIVE_QUALIFICATION_STATUSES),
    ).first()
    if other_active is not None:
        raise ValueError('Replacement player already holds an active Cup seat')

    source.status = 'replaced'
    source.seat_key = None
    source.checked_in_at = None
    source.status_updated_at = datetime.utcnow()
    source.status_updated_by = admin_user_id
    source.notes = reason

    replacement.status = 'qualified'
    replacement.seat_key = f'{replacement.event_key}:{replacement.user_id}'
    replacement.replacement_for_id = source.id
    replacement.status_updated_at = datetime.utcnow()
    replacement.status_updated_by = admin_user_id
    replacement.notes = reason

    log_admin_action(
        admin_user_id, 'cup_qualification.replace',
        entity_type='cup_qualification', entity_id=source.id,
        summary=(
            f'Replaced {_username(source.user_id)} with '
            f'{_username(replacement.user_id)} for {source.event_key}'
        ),
        details=json.dumps({
            'replacement_qualification_id': replacement.id,
            'reason': reason,
        }),
    )
    db.session.commit()
    return {
        'replaced': _serialize_cup_qualification(source),
        'replacement': _serialize_cup_qualification(replacement),
    }


# -----------------------------
# DISPUTES
# -----------------------------

DISPUTE_CATEGORIES = ('payment', 'result', 'account', 'other')


def _serialize_dispute(dispute):
    return {
        'id': dispute.id,
        'user_id': dispute.user_id,
        'username': _username(dispute.user_id),
        'tournament_id': dispute.tournament_id,
        'match_id': dispute.match_id,
        'category': dispute.category,
        'description': dispute.description,
        'status': dispute.status,
        'resolution': dispute.resolution,
        'resolved_by': dispute.resolved_by,
        'resolved_by_username': _username(dispute.resolved_by),
        'resolved_at': dispute.resolved_at.isoformat() if dispute.resolved_at else None,
        'created_at': dispute.created_at.isoformat() if dispute.created_at else None,
    }


def create_dispute(user_id, data):
    category = (data.get('category') or 'other').strip().lower()
    if category not in DISPUTE_CATEGORIES:
        raise ValueError('Invalid dispute category')
    description = (data.get('description') or '').strip()
    if not description:
        raise ValueError('A description is required')

    dispute = Dispute(
        user_id=user_id,
        tournament_id=data.get('tournament_id'),
        match_id=data.get('match_id'),
        category=category,
        description=description,
    )
    db.session.add(dispute)
    db.session.commit()
    return _serialize_dispute(dispute)


def pending_reversal_count():
    return Dispute.query.filter(
        Dispute.category == 'tournament_refund',
        Dispute.status.in_(('pending', 'in_review')),
    ).count()


def list_disputes(status=''):
    query = Dispute.query.order_by(Dispute.created_at.desc())
    if status:
        query = query.filter_by(status=status)
    return [_serialize_dispute(dispute) for dispute in query.all()]


def resolve_dispute(dispute_id, admin_user_id, status='resolved', resolution=None):
    if status not in ('resolved', 'rejected', 'in_review'):
        raise ValueError('status must be resolved, rejected, or in_review')
    resolution = (resolution or '').strip()
    if status != 'in_review' and not resolution:
        raise ValueError('A resolution note is required')

    dispute = Dispute.query.filter_by(id=dispute_id).populate_existing().with_for_update().first_or_404()
    refund_alert = None
    if dispute.category == 'tournament_refund':
        if dispute.status in ('resolved', 'rejected'):
            raise ValueError('This refund request already has a final decision')
        participant = TournamentParticipant.query.filter_by(
            tournament_id=dispute.tournament_id, user_id=dispute.user_id,
            status='withdrawn', payment_status='refund_pending',
        ).with_for_update().first()
        if participant is None:
            raise ValueError('No pending withdrawal refund was found')
        if status == 'resolved':
            from controllers.tournament_controller import approve_withdrawal_refund
            approve_withdrawal_refund(participant, refund_reference=f'tournament-refund-dispute:{dispute.id}')
            tournament = db.session.get(Tournament, participant.tournament_id)
            amount = participant.paid_amount
            amount_label = (
                f'{amount:.2f}'.rstrip('0').rstrip('.') + ' points'
                if participant.payment_method == 'promotional_credit' else f'E{amount:.2f}'
            )
            refund_alert = (dispute.user_id, dispute.id, tournament.tournament_name, amount_label)
        elif status == 'rejected':
            participant.payment_status = 'refund_rejected'
    dispute.status = status
    if status == 'in_review':
        dispute.resolution = dispute.resolution or resolution or None
    else:
        dispute.resolution = resolution
        dispute.resolved_by = admin_user_id
        dispute.resolved_at = datetime.utcnow()

    log_admin_action(
        admin_user_id, f'dispute.{status}',
        entity_type='dispute', entity_id=dispute.id,
        summary=f'Dispute {dispute.id} marked {status}',
        details=resolution,
    )
    db.session.commit()
    if refund_alert:
        from hybrid.match_chat_push import schedule_refund_push

        schedule_refund_push(*refund_alert)
    return _serialize_dispute(dispute)


# -----------------------------
# TEST ARENA (admin-only test tournament: 1 manual player + 3 bots)
# -----------------------------

TEST_BOT_NAMES = ('tournament_bot_1', 'tournament_bot_2', 'tournament_bot_3')
TEST_BOT_PASSWORD = 'TournamentTest!2026'


def _get_or_create_test_player(username, email):
    """Get or create a local-test player account with a funded wallet."""
    from database import get_user_by_username
    user = get_user_by_username(username)
    created = user is None
    if created:
        user = User(username=username, email=email)
        user.set_password(TEST_BOT_PASSWORD)
        db.session.add(user)
        db.session.flush()
    if Player.query.filter_by(user_id=user.id).first() is None:
        db.session.add(Player(user_id=user.id))
    return user, created


def create_test_tournament(admin_user_id=None, manual_username='tournament_tester'):
    """Create a local test tournament: one manual player + three bots.

    Shares a single code path with ``tools/seed_manual_bot_tournament.py`` so
    the admin UI and the CLI behave identically. Uses local-test participants
    (no external payments) and mirrors ``test_tournament_match_flow.py``: lock
    → build bracket → pre-settle the bot-vs-bot semi-final → the manual player
    immediately has a real scheduled match against a bot.
    """
    if not current_app.config.get('IS_LOCAL_ENVIRONMENT') or current_app.config.get('REAL_MONEY_ENABLED'):
        raise ValueError('Test tournaments require an isolated local environment')
    from controllers.tournament_controller import (
        _build_bracket,
        _ensure_prize_pool,
        record_tournament_match_result,
    )

    manual_username = (manual_username or 'tournament_tester').strip()
    if len(manual_username) < 3:
        raise ValueError('A valid manual username is required (min 3 characters)')

    manual, manual_created = _get_or_create_test_player(manual_username, f'{manual_username}@local.test')
    bots = []
    for name in TEST_BOT_NAMES:
        bot, _ = _get_or_create_test_player(name, f'{name}@local.test')
        bots.append(bot)
    db.session.commit()

    tournament = create_tournament_record(
        creator_id=manual.id,
        tournament_type='standard',
        tournament_name=f'Test Arena {datetime.utcnow():%d %b %H:%M}',
        entry_fee=10.0,
        max_players=4,
        is_auto_lock=False,
    )
    for user in [manual, *bots]:
        participant = add_tournament_participant(
            tournament.id, user.id,
            payment_status='completed',
            paid_amount=tournament.entry_fee,
            payment_method='local-test',
        )
        participant.status = 'registered'
        participant.payment_completed_at = datetime.utcnow()

    tournament.current_player_count = 4
    tournament.prize_pool_amount = 40.0
    tournament.status = 'locked'
    tournament.locked_at = datetime.utcnow()
    tournament.locked_player_count = 4
    _ensure_prize_pool(tournament)
    _build_bracket(tournament)
    db.session.commit()

    # Pre-settle the bot-vs-bot semi-final so the manual player has a real match.
    scheduled = TournamentMatch.query.filter_by(
        tournament_id=tournament.id, status='scheduled'
    ).all()
    for match in scheduled:
        if manual.id not in {match.player1_id, match.player2_id}:
            record_tournament_match_result(
                match.id, match.player1_id, match.player2_id,
                win_type='test_bot_simulation', duration_seconds=1,
            )

    next_match = TournamentMatch.query.filter_by(
        tournament_id=tournament.id, status='scheduled'
    ).filter(
        or_(
            TournamentMatch.player1_id == manual.id,
            TournamentMatch.player2_id == manual.id,
        )
    ).first()

    if admin_user_id:
        log_admin_action(
            admin_user_id, 'test_tournament.create',
            entity_type='tournament', entity_id=tournament.id,
            summary=f"Created test arena '{tournament.tournament_name}' (manual: {manual_username})",
        )
    db.session.commit()

    return {
        'tournament_id': tournament.id,
        'tournament_name': tournament.tournament_name,
        'tournament_code': tournament.tournament_code,
        'bracket_url': f'/tournaments/{tournament.id}/bracket',
        'manual_username': manual_username,
        'manual_created': manual_created,
        'manual_password': TEST_BOT_PASSWORD if manual_created else None,
        'bots_enabled': bool(current_app.config.get('TOURNAMENT_TEST_BOTS_ENABLED')),
        'next_match_id': next_match.id if next_match else None,
    }


def test_bots_enabled():
    """Whether the reserved tournament_bot_* accounts auto-play their turns."""
    return bool(current_app.config.get('TOURNAMENT_TEST_BOTS_ENABLED'))
