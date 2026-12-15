"""Queue and review wallet withdrawals without executing a payout."""

from datetime import datetime
import re

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from database import (
    AdminAuditLog, Player, Transaction, TX_WITHDRAWAL, TX_WITHDRAWAL_RELEASE,
    User, WalletWithdrawal, db,
)
from services.contact_validator import ContactValidationError, ContactValidator
from services.real_money_eligibility import cash_eligibility_issue
from services.withdrawal_eligibility import wallet_cents, withdrawal_limit


WITHDRAWAL_HOURS = '08:00–17:00 SAST'
OPEN_WITHDRAWAL_STATUSES = ('pending_review', 'awaiting_payout')
WITHDRAWAL_LABELS = {
    'pending_review': 'Awaiting review',
    'awaiting_payout': 'Awaiting payout',
    'rejected': 'Declined',
    'paid': 'Paid',
}


def _amount_cents(value):
    value = (value or '').strip()
    if not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,2})?', value):
        raise ValueError('Enter an SZL amount with up to two decimal places.')
    whole, _, fraction = value.partition('.')
    cents = int(whole) * 100 + int(fraction.ljust(2, '0'))
    if cents <= 0:
        raise ValueError('Enter a withdrawal amount greater than zero.')
    return cents


def _saved_destination(user):
    try:
        return ContactValidator.normalize_eswatini_mtn_momo_phone(user.mobile_money_number or user.phone)
    except ContactValidationError:
        # A request can still be reviewed. The destination must be verified
        # before any future payout is sent.
        return None


def _locked_player(user_id):
    return Player.query.filter_by(user_id=user_id).populate_existing().with_for_update().first()


def _existing_request(reference):
    return WalletWithdrawal.query.join(Transaction).filter(Transaction.external_ref_id == reference).first()


def _update_wallet_balance(player, new_cents):
    changed = Player.query.filter(
        Player.id == player.id,
        func.round(func.coalesce(Player.real_balance, 0) * 100) == wallet_cents(player.real_balance),
    ).update({Player.real_balance: new_cents / 100}, synchronize_session=False)
    if changed != 1:
        raise ValueError('The wallet balance changed. Refresh and try again.')
    db.session.refresh(player, ['real_balance'])
    if wallet_cents(player.real_balance) != new_cents:
        raise ValueError('This balance change could not be recorded exactly. Contact support.')


def submit_withdrawal(user_id, amount, request_token):
    """Reserve the wallet funds and record the request in the same commit."""
    cents = _amount_cents(amount)
    if not re.fullmatch(r'[0-9a-f]{32}', request_token or ''):
        raise ValueError('Open the withdrawal form again and retry.')
    reference = f'wallet-withdrawal:{request_token}'

    # Begin with the wallet lock so a concurrent payout request or tournament
    # debit cannot make the subsequent history read stale on MySQL.
    player = _locked_player(user_id)
    user = db.session.get(User, user_id)
    if not user or not user.is_active or not player:
        raise ValueError('Withdrawals are unavailable for this account.')

    existing = _existing_request(reference)
    if existing is not None:
        if existing.player_id == player.id and existing.amount_cents == cents:
            return existing
        raise ValueError('Open a new withdrawal form to submit a different request.')
    issue = cash_eligibility_issue(user)
    if issue:
        raise ValueError(issue.message)
    if cents > withdrawal_limit(player):
        raise ValueError('The amount exceeds your balance eligible for withdrawal.')

    before = wallet_cents(player.real_balance)
    after = before - cents
    _update_wallet_balance(player, after)
    withdrawal = WalletWithdrawal(
        player=player, amount_cents=cents, mobile_number=_saved_destination(user),
        status='pending_review',
        transaction=Transaction(
            player_id=player.id, transaction_type=TX_WITHDRAWAL, external_ref_id=reference,
            status='pending', currency='SZL', balance_type='real', amount=-cents / 100,
            balance_before=before / 100, balance_after=after / 100,
            description='Funds reserved for wallet withdrawal',
        ),
    )
    db.session.add(withdrawal)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = _existing_request(reference)
        if existing is not None and existing.player_id == player.id and existing.amount_cents == cents:
            return existing
        if existing is not None:
            raise ValueError('Open a new withdrawal form to submit a different request.') from None
        raise
    return withdrawal


def player_withdrawals(player):
    if not player:
        return []
    return WalletWithdrawal.query.filter_by(player_id=player.id).order_by(
        WalletWithdrawal.id.desc(),
    ).limit(20).all()


def withdrawal_queue(status, page):
    query = WalletWithdrawal.query.options(joinedload(WalletWithdrawal.player).joinedload(Player.user))
    order = WalletWithdrawal.id.desc()
    if status == 'open':
        query = query.filter(WalletWithdrawal.status.in_(OPEN_WITHDRAWAL_STATUSES))
        order = WalletWithdrawal.id.asc()
    elif status:
        query = query.filter_by(status=status)
    return query.order_by(order).paginate(page=page, per_page=25, error_out=False)


def reserved_withdrawal_summary():
    cents, count = db.session.query(
        func.coalesce(func.sum(WalletWithdrawal.amount_cents), 0),
        func.count(WalletWithdrawal.id),
    ).filter(WalletWithdrawal.status.in_(OPEN_WITHDRAWAL_STATUSES)).one()
    return int(cents), count


def review_withdrawal(withdrawal_id, operator_id, decision, reason):
    """Mark a request reviewed, or decline and release the original reservation."""
    if decision not in {'review', 'reject'}:
        raise ValueError('Choose a valid withdrawal action.')
    if len(reason) > 255 or (decision == 'reject' and not reason):
        raise ValueError('Enter a reason of 1 to 255 characters to decline a request.')
    request_player = db.session.query(WalletWithdrawal.player_id).filter_by(id=withdrawal_id).scalar()
    if request_player is None:
        raise LookupError('Withdrawal request not found.')
    player = Player.query.filter_by(id=request_player).populate_existing().with_for_update().one()
    withdrawal = WalletWithdrawal.query.filter_by(id=withdrawal_id).populate_existing().with_for_update().one()
    if decision == 'review':
        if withdrawal.status != 'pending_review':
            raise ValueError('This request has already been reviewed.')
    elif withdrawal.status not in OPEN_WITHDRAWAL_STATUSES:
        raise ValueError('This request is already closed.')

    next_status = 'awaiting_payout' if decision == 'review' else 'rejected'
    changed = WalletWithdrawal.query.filter_by(id=withdrawal_id, status=withdrawal.status).update({
        WalletWithdrawal.status: next_status,
        WalletWithdrawal.reviewed_by: operator_id,
        WalletWithdrawal.reviewed_at: datetime.utcnow(),
        WalletWithdrawal.review_note: reason or None,
    }, synchronize_session=False)
    if changed != 1:
        raise ValueError('This request changed. Refresh and try again.')
    if decision == 'reject':
        before = wallet_cents(player.real_balance)
        after = before + withdrawal.amount_cents
        _update_wallet_balance(player, after)
        withdrawal.transaction.status = 'failed'
        db.session.add(Transaction(
            player_id=player.id, transaction_type=TX_WITHDRAWAL_RELEASE,
            external_ref_id=f'wallet-withdrawal-release:{withdrawal.id}',
            status='completed', currency='SZL', balance_type='real', amount=withdrawal.amount_cents / 100,
            balance_before=before / 100, balance_after=after / 100,
            description=f'Withdrawal #{withdrawal.id} declined; funds released',
        ))
    db.session.add(AdminAuditLog(
        admin_user_id=operator_id, action=f'wallet_withdrawal.{decision}',
        entity_type='wallet_withdrawal', entity_id=withdrawal.id, summary=reason or 'Reviewed for payout',
    ))
    db.session.commit()
