"""Public legal pages and the verified account-deletion workflow."""
from datetime import datetime
from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from controllers.auth_controller import admin_required
from database import AccountDeletionRequest, ExternalIdentity, ExternalPlatformSession, User, db
from services.account_deletion_service import (
    complete_account_deletion, request_account_deletion, serialize_deletion_request,
)


legal_bp = Blueprint('legal', __name__)


@legal_bp.get('/privacy-policy')
def privacy_policy():
    return render_template('legal/privacy_policy.html')


@legal_bp.get('/terms-of-service')
def terms_of_service():
    return render_template('legal/terms_of_service.html')


@legal_bp.get('/data-deletion')
def data_deletion():
    current = None
    if session.get('user_id'):
        current = AccountDeletionRequest.query.filter_by(user_id=session['user_id']).order_by(
            AccountDeletionRequest.id.desc()
        ).first()
    return render_template('legal/data_deletion.html', deletion_request=current)


@legal_bp.get('/data-deletion/status')
def data_deletion_status():
    code = (request.args.get('code') or '').strip()
    row = AccountDeletionRequest.query.filter_by(confirmation_code=code).first_or_404()
    return render_template('legal/deletion_status.html', deletion_request=row)


@legal_bp.post('/account/deletion-request')
def create_account_deletion_request():
    user = db.session.get(User, session.get('user_id'))
    if not user or not user.is_active:
        return redirect(url_for('auth.login', next=url_for('legal.data_deletion')))
    row, created = request_account_deletion(
        user.id, session.get('auth_platform') or 'web', request.form.get('reason'), verified=True,
    )
    flash(
        'Your deletion request was received.' if created else 'Your deletion request is already open.',
        'success',
    )
    return redirect(url_for('legal.data_deletion_status', code=row.confirmation_code), code=303)


@legal_bp.get('/api/account/deletion-request')
def own_account_deletion_request():
    if not session.get('user_id'):
        return jsonify({'error': 'Authentication required'}), 401
    row = AccountDeletionRequest.query.filter_by(user_id=session['user_id']).order_by(
        AccountDeletionRequest.id.desc()
    ).first()
    return jsonify({'request': serialize_deletion_request(row) if row else None})


@legal_bp.get('/api/admin/account-deletion-requests')
@admin_required
def admin_account_deletion_requests():
    status = (request.args.get('status') or '').strip()
    query = AccountDeletionRequest.query.order_by(AccountDeletionRequest.created_at.asc())
    if status:
        query = query.filter_by(status=status)
    return jsonify({'requests': [
        serialize_deletion_request(row, include_private=True) for row in query.limit(250).all()
    ]})


@legal_bp.post('/api/admin/account-deletion-requests/<int:request_id>/complete')
@admin_required
def admin_complete_account_deletion(request_id):
    try:
        row = complete_account_deletion(
            request_id, session['user_id'], (request.get_json(silent=True) or {}).get('retention_note'),
        )
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except ValueError as exc:
        return jsonify({'error': str(exc), 'status': 'in_review'}), 409
    return jsonify({'request': serialize_deletion_request(row, include_private=True)})


@legal_bp.get('/api/admin/platform-integrations/facebook')
@admin_required
def admin_facebook_integration_status():
    flags = {
        'integration': bool(current_app.config.get('FACEBOOK_INSTANT_GAMES_ENABLED')),
        'registration': bool(current_app.config.get('FACEBOOK_REGISTRATION_ENABLED')),
        'crossplay': bool(current_app.config.get('FACEBOOK_CROSSPLAY_ENABLED')),
        'tournament_creation': bool(current_app.config.get('FACEBOOK_TOURNAMENT_CREATION_ENABLED')),
        'gameplay': bool(current_app.config.get('FACEBOOK_GAMEPLAY_ENABLED')),
        'openwa_announcements': bool(current_app.config.get('FACEBOOK_OPENWA_ANNOUNCEMENTS_ENABLED')),
    }
    return jsonify({
        'app_id': current_app.config.get('FACEBOOK_APP_ID'),
        'flags': flags,
        'linked_identities': ExternalIdentity.query.filter_by(
            provider='facebook', status='linked',
        ).count(),
        'active_sessions': ExternalPlatformSession.query.filter(
            ExternalPlatformSession.provider == 'facebook',
            ExternalPlatformSession.revoked_at.is_(None),
            ExternalPlatformSession.expires_at > datetime.utcnow(),
        ).count(),
        'open_deletion_requests': AccountDeletionRequest.query.filter(
            AccountDeletionRequest.status.in_(('pending', 'in_review')),
        ).count(),
        'emergency_disable': 'Set FACEBOOK_INSTANT_GAMES_ENABLED=false and restart the service.',
    })
