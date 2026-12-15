"""
Service layer for the user account area: profile updates, secure KYC/ID file
uploads, account JSON and wallet topup (gateway-aware).
"""
import os
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from flask import current_app
from werkzeug.utils import secure_filename
from sqlalchemy.exc import IntegrityError

from config import GameConfig
from database import (
    db,
    Transaction,
    Player,
    TX_WALLET_TOPUP,
    TX_PROMOTIONAL_CREDIT,
    get_player_by_user_id,
)
from services.cup_qualification_service import qualification_summary
from services.contact_validator import ContactValidationError, ContactValidator
from services.real_money_eligibility import cash_eligibility_issue


KYC_NOT_SUBMITTED = 'not_submitted'
KYC_PENDING = 'pending_review'
KYC_VERIFIED = 'verified'
KYC_REJECTED = 'rejected'
PENDING_TOPUP_STATUSES = ('initiated', 'pending', 'processing')
ACCOUNT_CREDIT_CLAIM_DESCRIPTION = 'One-time account promotional credit claim'
REGISTRATION_CREDIT_DESCRIPTION = 'Version 3 registration promotional credit'


def account_credit_claim_status(player):
    """Only accounts without the new signup award may claim once."""
    if player is None:
        return 'unavailable'
    reference = f'account-promo-50:user:{player.user_id}'
    if Transaction.query.filter_by(external_ref_id=reference).first() is not None:
        return 'claimed'
    signup_award = Transaction.query.filter_by(
        player_id=player.id,
        transaction_type=TX_PROMOTIONAL_CREDIT,
        description=REGISTRATION_CREDIT_DESCRIPTION,
    ).filter(Transaction.amount >= GameConfig.PROMOTIONAL_CREDIT_ACCOUNT_CLAIM_AMOUNT).first()
    if signup_award is not None:
        return 'signup_awarded'
    return 'available'


def claim_account_credits(user_id):
    """Atomically grant the one-time 50-credit account offer."""
    player = Player.query.filter_by(user_id=user_id).with_for_update().one_or_none()
    status = account_credit_claim_status(player)
    if status != 'available':
        return status
    reference = f'account-promo-50:user:{user_id}'
    amount = GameConfig.PROMOTIONAL_CREDIT_ACCOUNT_CLAIM_AMOUNT
    balance_before = round(float(player.promotional_credit_balance or 0.0), 2)
    if not player.has_active_promotional_credits():
        balance_before = 0.0
    player.grant_promotional_credits(amount, commit=False)
    db.session.add(Transaction(
        player_id=player.id,
        external_ref_id=reference,
        status='completed',
        transaction_type=TX_PROMOTIONAL_CREDIT,
        amount=amount,
        balance_type='promotional',
        balance_before=balance_before,
        balance_after=player.promotional_credit_balance,
        description=ACCOUNT_CREDIT_CLAIM_DESCRIPTION,
    ))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if Transaction.query.filter_by(external_ref_id=reference).first() is not None:
            return 'claimed'
        raise
    return 'granted'


def upload_dir(user_id):
    """Absolute per-user upload directory (created on demand)."""
    base = current_app.config.get('UPLOAD_FOLDER')
    if not base:
        base = os.path.join(current_app.instance_path, 'uploads')
    directory = os.path.join(base, str(user_id))
    os.makedirs(directory, exist_ok=True)
    return directory


def _save_file(file_storage, user_id, prefix):
    """Save an uploaded file with a UUID name; return a relative path.

    The relative path is ``<user_id>/<uuid>.<ext>`` and is served through the
    protected /account/uploads route (never through the public static folder).
    """
    if file_storage is None or not file_storage.filename:
        return None
    original = secure_filename(file_storage.filename or 'file')
    ext = original.rsplit('.', 1)[-1].lower() if '.' in original else 'bin'
    fname = f"{prefix}_{uuid.uuid4().hex[:12]}.{ext}"
    file_storage.save(os.path.join(upload_dir(user_id), fname))
    return os.path.join(str(user_id), fname).replace('\\', '/')


def get_account_json(user):
    """Full JSON view of a user's account (for the widget and account page)."""
    player = get_player_by_user_id(user.id)
    cup_event_key = current_app.config.get('CUP_EVENT_KEY')
    player_payload = player.to_dict() if player else None
    if player_payload is not None:
        from services.player_credit_rank_service import public_credit_summary
        player_payload.update(public_credit_summary(player))
    payload = {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'phone': user.phone,
        'mobile_money_number': user.mobile_money_number,
        'full_name': user.full_name,
        'country': user.country,
        'address': user.address,
        'date_of_birth': user.date_of_birth.isoformat() if user.date_of_birth else None,
        'id_number': user.id_number,
        'kyc_status': user.kyc_status or KYC_NOT_SUBMITTED,
        'kyc_submitted_at': user.kyc_submitted_at.isoformat() if user.kyc_submitted_at else None,
        'kyc_document_path': user.kyc_document_path,
        'id_photo_path': user.id_photo_path,
        'id_photo_back_path': user.id_photo_back_path,
        'profile_image_path': user.profile_image_path,
        'is_admin': user.is_admin,
        'is_super_admin': user.is_super_admin,
        'created_at': user.created_at.isoformat() if user.created_at else None,
        'last_login': user.last_login.isoformat() if user.last_login else None,
        'player': player_payload,
        'cup_qualification': qualification_summary(user.id, cup_event_key),
    }
    from hybrid.service import get_profile_payload, hybrid_profile_enabled
    if hybrid_profile_enabled(current_app.config):
        payload['discovery_profile'] = get_profile_payload(user)
    return payload


def update_profile_fields(user, form):
    """Apply editable profile fields from a validated ProfileForm."""
    user.full_name = form.full_name.data
    if form.phone.data:
        user.phone = form.phone.data
    if form.mobile_money_number.raw_data:
        user.mobile_money_number = form.mobile_money_number.data.strip() or None
    if form.match_chat.data in ('on', 'off'):
        user.match_chat_enabled = form.match_chat.data == 'on'
    user.country = form.country.data
    user.address = form.address.data
    if form.date_of_birth.raw_data:
        user.date_of_birth = form.date_of_birth.data
    if form.id_number.raw_data:
        user.id_number = (form.id_number.data or '').strip() or None
    db.session.commit()


def _refresh_kyc_status(user):
    """Auto-set KYC status based on which documents are present."""
    if user.kyc_document_path and user.id_photo_path and user.id_photo_back_path:
        if user.kyc_status not in (KYC_VERIFIED, KYC_PENDING):
            user.kyc_status = KYC_PENDING
            user.kyc_submitted_at = datetime.utcnow()
    else:
        user.kyc_status = KYC_NOT_SUBMITTED
        user.kyc_submitted_at = None
    db.session.commit()


def store_kyc_document(user, file_storage):
    """Store the KYC document and refresh status."""
    user.kyc_document_path = _save_file(file_storage, user.id, 'kyc_document')
    _refresh_kyc_status(user)


def store_id_photos(user, front, back):
    """Store ID photo front + back and refresh status."""
    if front and front.filename:
        user.id_photo_path = _save_file(front, user.id, 'id_front')
    if back and back.filename:
        user.id_photo_back_path = _save_file(back, user.id, 'id_back')
    _refresh_kyc_status(user)


def store_profile_image(user, image):
    """Store a dedicated public profile image without touching KYC images."""
    user.profile_image_path = _save_file(image, user.id, 'profile')
    db.session.commit()
    return user.profile_image_path

def recent_transactions(user, limit=10):
    """Most recent wallet transactions for the account page."""
    player = get_player_by_user_id(user.id)
    if not player:
        return []
    return Transaction.query.filter_by(player_id=player.id)\
        .order_by(Transaction.id.desc()).limit(limit).all()


def wallet_topup_status(user_id, reference=None):
    """Return a wallet top-up and balance from the same database snapshot."""
    query = db.session.query(Transaction, Player.real_balance).join(
        Player, Transaction.player_id == Player.id,
    ).filter(
        Player.user_id == user_id,
        Transaction.transaction_type == TX_WALLET_TOPUP,
        Transaction.balance_type == 'real',
        Transaction.payment_environment == 'LIVE',
    )
    if reference is None:
        query = query.filter(
            Transaction.status.in_(PENDING_TOPUP_STATUSES),
            Transaction.external_ref_id.isnot(None),
        ).order_by(Transaction.id.desc())
    else:
        query = query.filter(Transaction.external_ref_id == reference)
    row = query.populate_existing().first()
    if row is None:
        return None
    tx, balance = row
    return {
        'reference': tx.external_ref_id,
        'status': 'pending' if tx.status in PENDING_TOPUP_STATUSES else tx.status,
        'amount': f'{tx.amount:.2f}',
        'balance': f'{(balance or 0):.2f}',
        'created_at': tx.created_at.strftime('%d %b %Y %H:%M'),
    }


def wallet_topup_limits():
    """Return the rolling 24-hour caps with and without a KYC submission."""
    submitted = current_app.config['WALLET_TOPUP_DAILY_LIMIT']
    return submitted, min(submitted, current_app.config['WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT'])


def initiate_topup(user, amount):
    """Open a LIVE payment intent. Only reconciliation credits the wallet."""
    if (
        not current_app.config.get('REAL_MONEY_ENABLED')
        or current_app.config.get('MOJAPOS_MOCK_MODE')
        or current_app.config.get('MOJAPOS_EXPECTED_ENVIRONMENT') != 'LIVE'
    ):
        return {'success': False, 'error': 'Real wallet top-ups are paused'}
    issue = cash_eligibility_issue(user)
    if issue:
        return {'success': False, 'error': issue.message, 'cash_issue': issue.as_dict()}
    saved_phone = (user.mobile_money_number or '').strip() or (user.phone or '').strip()
    if not saved_phone:
        return {'success': False, 'error': 'Add a mobile money number before topping up'}
    try:
        phone_number = ContactValidator.normalize_eswatini_mtn_momo_phone(saved_phone)
    except ContactValidationError as exc:
        return {'success': False, 'error': str(exc)}
    try:
        amount = Decimal(str(amount))
        if (
            not amount.is_finite()
            or not Decimal('1.00') <= amount <= Decimal('9999999.99')
            or amount != amount.quantize(Decimal('0.01'))
        ):
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError):
        return {'success': False, 'error': 'Invalid amount'}
    player = Player.query.filter_by(user_id=user.id).with_for_update().first()
    if not player:
        return {'success': False, 'error': 'Player profile not found'}

    topups = Transaction.query.filter_by(
        player_id=player.id, transaction_type=TX_WALLET_TOPUP, payment_environment='LIVE',
    )
    active_topup = topups.filter(Transaction.status.in_(PENDING_TOPUP_STATUSES)).first()
    if active_topup:
        return {
            'success': False,
            'error': 'A top-up already awaits confirmation.',
            'reference': active_topup.external_ref_id,
        }

    since = datetime.utcnow() - timedelta(hours=24)
    settled_amounts = topups.filter(
        Transaction.status == 'completed',
        db.func.coalesce(Transaction.reconciled_at, Transaction.created_at) >= since,
    ).with_entities(Transaction.amount)
    used = sum((Decimal(str(row.amount)) for row in settled_amounts), Decimal('0.00'))
    submitted_limit, unsubmitted_limit = wallet_topup_limits()
    daily_limit = submitted_limit if user.kyc_status in (KYC_PENDING, KYC_VERIFIED) else unsubmitted_limit
    if used + amount > daily_limit:
        remaining = max(Decimal('0.00'), daily_limit - used)
        return {
            'success': False,
            'error': (
                f'This top-up would exceed your E{daily_limit} limit over 24 hours. '
                f'The limit is E{unsubmitted_limit} without a current KYC submission and E{submitted_limit} '
                'while KYC is under review or verified. '
                f'You’ve topped up E{used:.2f} in the last 24 hours. '
                f'Your remaining top-up allowance is E{remaining:.2f}.'
            ),
        }
    amount = float(amount)

    from services.payment_service import payment_service

    # Create a pending transaction so the gateway callback can be mapped back
    # idempotently via external_ref_id (same pattern as tournament entry).
    external_ref_id = uuid.uuid4().hex
    pending = Transaction(
        player_id=player.id,
        transaction_type=TX_WALLET_TOPUP,
        amount=amount,
        balance_type='real',
        balance_before=player.real_balance,
        balance_after=player.real_balance,
        external_ref_id=external_ref_id,
        currency=str(
            current_app.config.get('MOJAPOS_EXPECTED_CURRENCY') or 'SZL'
        ).upper(),
        payment_environment=str(
            current_app.config.get('MOJAPOS_EXPECTED_ENVIRONMENT') or 'SANDBOX'
        ).upper(),
        description='Wallet top-up (pending)',
    )
    db.session.add(pending)
    db.session.commit()

    result = payment_service.initiate_wallet_topup(
        external_ref_id=external_ref_id,
        user_id=user.id,
        amount=amount,
        phone_number=phone_number,
    )
    gateway_id = result.get('external_transaction_id')
    if not result.get('success') or result.get('mock') or not gateway_id:
        # An uncertain response is reconciled by support before retrying.
        return {
            'success': False,
            'error': f'Payment could not be confirmed. Contact support with reference {external_ref_id}',
            'reference': external_ref_id,
        }

    pending.status = 'pending'
    pending.gateway_transaction_id = gateway_id
    pending.description = gateway_id
    db.session.commit()
    return {
        'success': True,
        'payment_url': result.get('payment_url'),
        'reference': external_ref_id,
    }
