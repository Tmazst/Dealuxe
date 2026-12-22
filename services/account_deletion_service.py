"""Verified account deletion requests and privacy-safe completion."""
from datetime import datetime
from pathlib import Path
import secrets

from flask import current_app

from database import (
    AccountDeletionRequest, Dispute, ExternalIdentity, ExternalPlatformSession, MatchChatPushSubscription,
    Player, User, WalletNotification, WalletWithdrawal, WithdrawalRequest, db,
)


OPEN_REQUEST_STATUSES = ('pending', 'in_review')


def request_account_deletion(user_id, source_platform='web', reason=None, verified=True):
    existing = AccountDeletionRequest.query.filter(
        AccountDeletionRequest.user_id == user_id,
        AccountDeletionRequest.status.in_(OPEN_REQUEST_STATUSES),
    ).order_by(AccountDeletionRequest.id.desc()).first()
    if existing:
        return existing, False
    row = AccountDeletionRequest(
        user_id=user_id,
        confirmation_code=secrets.token_urlsafe(18),
        source_platform=(source_platform or 'web')[:40],
        reason=(reason or '').strip()[:500] or None,
        ownership_verified_at=datetime.utcnow() if verified else None,
    )
    db.session.add(row)
    db.session.commit()
    return row, True


def serialize_deletion_request(row, include_private=False):
    payload = {
        'confirmation_code': row.confirmation_code,
        'status': row.status,
        'source_platform': row.source_platform,
        'requested_at': row.requested_at.isoformat() if row.requested_at else None,
        'completed_at': row.completed_at.isoformat() if row.completed_at else None,
    }
    if include_private:
        payload.update({
            'id': row.id,
            'user_id': row.user_id,
            'username': row.user.username if row.user else None,
            'reason': row.reason,
            'retention_note': row.retention_note,
        })
    return payload


def deletion_blockers(user_id):
    player = Player.query.filter_by(user_id=user_id).first()
    blockers = []
    if player and abs(float(player.real_balance or 0)) >= 0.005:
        blockers.append('The real-money wallet balance must be settled first.')
    if player and WalletWithdrawal.query.filter(
        WalletWithdrawal.player_id == player.id,
        WalletWithdrawal.status.in_(('pending_review', 'reviewed', 'processing')),
    ).first():
        blockers.append('A wallet withdrawal is still open.')
    if WithdrawalRequest.query.filter(
        WithdrawalRequest.user_id == user_id,
        WithdrawalRequest.status.in_(('pending', 'approved', 'processing')),
    ).first():
        blockers.append('A prize withdrawal is still open.')
    if Dispute.query.filter(
        Dispute.user_id == user_id,
        Dispute.status.in_(('pending', 'in_review')),
    ).first():
        blockers.append('A dispute is still open.')
    return blockers


def _delete_private_uploads(user):
    upload_root = Path(
        current_app.config.get('UPLOAD_FOLDER') or Path(current_app.instance_path) / 'uploads'
    ).resolve()
    for attribute in ('kyc_document_path', 'id_photo_path', 'id_photo_back_path', 'profile_image_path'):
        relative = getattr(user, attribute, None)
        if relative:
            candidate = (upload_root / relative).resolve()
            if candidate != upload_root and upload_root in candidate.parents:
                candidate.unlink(missing_ok=True)
        setattr(user, attribute, None)


def complete_account_deletion(request_id, admin_user_id, retention_note=None):
    row = AccountDeletionRequest.query.filter_by(id=request_id).with_for_update().first()
    if row is None:
        raise LookupError('Deletion request not found')
    if row.status == 'completed':
        return row
    blockers = deletion_blockers(row.user_id)
    if blockers:
        row.status = 'in_review'
        row.retention_note = ' '.join(blockers)
        row.reviewed_by = admin_user_id
        row.reviewed_at = datetime.utcnow()
        db.session.commit()
        raise ValueError(' '.join(blockers))

    user = db.session.get(User, row.user_id)
    if user is None:
        raise LookupError('Account no longer exists')
    _delete_private_uploads(user)
    MatchChatPushSubscription.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    WalletNotification.query.filter(
        WalletNotification.user_id == user.id,
        WalletNotification.status.in_(('pending', 'retry')),
    ).update({
        WalletNotification.status: 'cancelled',
        WalletNotification.last_error: 'Account deletion completed',
        WalletNotification.next_attempt_at: None,
    }, synchronize_session=False)
    now = datetime.utcnow()
    ExternalIdentity.query.filter_by(user_id=user.id).update({
        ExternalIdentity.status: 'deleted',
        ExternalIdentity.revoked_at: now,
    }, synchronize_session=False)
    ExternalPlatformSession.query.filter_by(user_id=user.id, revoked_at=None).update({
        ExternalPlatformSession.revoked_at: now,
    }, synchronize_session=False)

    user.username = f'deleted-player-{user.id}-{secrets.token_hex(4)}'
    user.email = None
    user.phone = None
    user.mobile_money_number = None
    user.password_hash = None
    user.full_name = None
    user.country = None
    user.address = None
    user.date_of_birth = None
    user.id_number = None
    user.match_chat_enabled = False
    user.is_active = False
    user.kyc_status = 'deleted'
    user.kyc_submitted_at = None

    row.status = 'completed'
    row.retention_note = (retention_note or '').strip() or (
        'Financial, tournament, security and dispute records may remain in minimised form '
        'where required for audit and legal obligations.'
    )
    row.reviewed_by = admin_user_id
    row.reviewed_at = now
    row.completed_at = now
    db.session.commit()
    return row
