"""
User account blueprint: dedicated account page, profile editing, KYC / ID photo
uploads, and gateway-aware wallet topup.

Mirrors the `admin/` package layout (routes.py + service.py + templates/).
"""
import os
from functools import wraps
from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
    send_from_directory,
)
from flask_wtf.csrf import validate_csrf
from wtforms.validators import ValidationError

from controllers.auth_controller import login_required
from database import Player, User, db, get_player_by_user_id
from user.forms import ProfileForm, KYCDocumentForm, IDPhotoForm, ProfileImageForm
from user.service import (
    account_credit_claim_status,
    claim_account_credits,
    get_account_json,
    initiate_topup,
    recent_transactions,
    store_id_photos,
    store_profile_image,
    store_kyc_document,
    update_profile_fields,
    upload_dir,
    wallet_topup_status as get_wallet_topup_status,
    wallet_topup_limits,
)
from hybrid.service import (
    get_profile_payload,
    hybrid_profile_enabled,
    list_blocks,
    list_own_reports,
    profile_options,
)
from pricing.referrals import referral_summary
from pricing.catalog import serialize_catalog
from pricing.service import entitlement_payload
from services.player_credit_rank_service import public_credit_summary
from services.real_money_eligibility import cash_eligibility_issue
from services.treasury import format_sast, format_szl
from services.wallet_withdrawals import (
    WITHDRAWAL_HOURS, WITHDRAWAL_LABELS, player_withdrawals, submit_withdrawal,
)
from services.withdrawal_eligibility import wallet_cents, withdrawal_limit

user_bp = Blueprint('user', __name__, url_prefix='/account', template_folder='templates')


def _page_login_required(f):
    """Page-level login guard (redirects to the login page instead of 401 JSON)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get('user_id'):
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return wrapper


def _current_user():
    user = User.query.get(session.get('user_id'))
    if not user:
        abort(401)
    return user


@user_bp.route('')
@_page_login_required
def account_page():
    """The user's dedicated account main page."""
    user = _current_user()
    player = get_player_by_user_id(user.id)
    profile_form = ProfileForm(
        full_name=user.full_name,
        phone=user.phone,
        mobile_money_number=user.mobile_money_number,
        match_chat='on' if user.match_chat_enabled else 'off',
        country=user.country,
        address=user.address,
        date_of_birth=user.date_of_birth,
        id_number=user.id_number,
    )
    hybrid_available = hybrid_profile_enabled(current_app.config)
    cash_issue = cash_eligibility_issue(user)
    topup_daily_limit, topup_unsubmitted_limit = wallet_topup_limits()
    response = make_response(render_template(
        'account.html',
        user=user,
        player=player,
        public_credit=public_credit_summary(player),
        account_credit_claim_status=account_credit_claim_status(player) if user.is_active else 'unavailable',
        account=get_account_json(user),
        profile_form=profile_form,
        kyc_form=KYCDocumentForm(),
        id_form=IDPhotoForm(),
        profile_image_form=ProfileImageForm(),
        transactions=recent_transactions(user),
        pending_topup=get_wallet_topup_status(user.id),
        cash_issue=cash_issue,
        topup_daily_limit=topup_daily_limit,
        topup_unsubmitted_limit=topup_unsubmitted_limit,
        withdrawable_cents=withdrawal_limit(player) if user.is_active and not cash_issue else 0,
        withdrawal_history=player_withdrawals(player),
        withdrawal_token=uuid4().hex,
        open_withdrawal=request.args.get('withdraw') == 'open',
        withdrawal_hours=WITHDRAWAL_HOURS,
        withdrawal_labels=WITHDRAWAL_LABELS,
        format_szl=format_szl,
        format_sast=format_sast,
        hybrid_available=hybrid_available,
        hybrid_profile=get_profile_payload(user) if hybrid_available else None,
        hybrid_options=profile_options() if hybrid_available else None,
        hybrid_blocks=list_blocks(user.id) if hybrid_available else (),
        hybrid_reports=list_own_reports(user.id) if hybrid_available else (),
        referral=referral_summary(user.id),
        pricing_catalog=serialize_catalog(current_app.config),
        pricing_entitlement=entitlement_payload(user.id),
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@user_bp.route('/claim-credits', methods=['POST'])
@_page_login_required
def claim_credits():
    """Claim the one-time promotional offer for existing players."""
    user = _current_user()
    status = claim_account_credits(user.id) if user.is_active else 'unavailable'
    if status == 'granted':
        flash('50 credits added to your wallet. Use them within 30 days.', 'success')
    elif status == 'claimed':
        flash('You have already claimed these 50 credits.', 'error')
    elif status == 'signup_awarded':
        flash('Your account already received the 50-credit signup award.', 'error')
    else:
        flash('This credit offer is unavailable for your account.', 'error')
    return redirect(url_for('user.account_page'))


@user_bp.route('/profile', methods=['POST'])
@_page_login_required
def profile_update():
    """Update editable profile fields (phone, full name, country, etc.)."""
    user = _current_user()
    form = ProfileForm(request.form)
    if not form.validate():
        for field_errors in form.errors.values():
            for error in field_errors:
                flash(error, 'error')
        return redirect(url_for('user.account_page'))

    if form.phone.data:
        existing = User.query.filter(
            User.phone == form.phone.data,
            User.id != user.id,
        ).first()
        if existing:
            flash('That phone number is already linked to another account', 'error')
            return redirect(url_for('user.account_page'))

    update_profile_fields(user, form)
    flash('Profile updated successfully', 'success')
    return redirect(url_for('user.account_page'))


@user_bp.route('/kyc', methods=['POST'])
@_page_login_required
def kyc_upload():
    """Upload a KYC document (proof of address / utility bill)."""
    user = _current_user()
    form = KYCDocumentForm()
    if not form.validate() or not form.kyc_document.data:
        flash('Please choose a valid KYC document (png/jpg/pdf)', 'error')
        return redirect(url_for('user.account_page'))

    store_kyc_document(user, form.kyc_document.data)
    flash('KYC document uploaded', 'success')
    return redirect(url_for('user.account_page'))


@user_bp.route('/id-photo', methods=['POST'])
@_page_login_required
def id_photo_upload():
    """Upload ID / passport photos (front and back)."""
    user = _current_user()
    form = IDPhotoForm()
    if not form.validate():
        flash('Please choose valid ID photo images (png/jpg)', 'error')
        return redirect(url_for('user.account_page'))
    if not form.id_photo.data or not form.id_photo_back.data:
        flash('Please provide both the front and back of your ID', 'error')
        return redirect(url_for('user.account_page'))

    store_id_photos(user, form.id_photo.data, form.id_photo_back.data)
    flash('ID photos uploaded', 'success')
    return redirect(url_for('user.account_page'))


@user_bp.route('/profile-image', methods=['POST'])
@_page_login_required
def profile_image_upload():
    """Upload the public Q-messànger avatar; KYC images remain private."""
    user = _current_user()
    form = ProfileImageForm()
    if not form.validate() or not form.profile_image.data:
        flash('Please choose a valid profile image (png/jpg)', 'error')
        return redirect(url_for('user.account_page'))
    store_profile_image(user, form.profile_image.data)
    flash('Public profile image updated', 'success')
    return redirect(url_for('user.account_page'))


@user_bp.route('/api', methods=['GET'])
@login_required
def account_api():
    """Full account JSON (used by account-page scripts)."""
    user = _current_user()
    return jsonify({'account': get_account_json(user)})


@user_bp.route('/topup', methods=['POST'])
@login_required
def wallet_topup():
    """Initiate a wallet top-up through MojaPOS when cash is enabled."""
    user = _current_user()
    if request.is_json:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'error': 'Invalid top-up request'}), 400
        amount = data.get('amount')
    else:
        amount = request.form.get('amount')
    result = initiate_topup(user, amount)
    return jsonify(result), 200 if result.get('success') else 400


@user_bp.get('/topup/status')
@login_required
def wallet_topup_status():
    """Read an account's own top-up without contacting the payment gateway."""
    reference = request.args.get('reference')
    if reference is not None and not 1 <= len(reference) <= 64:
        return jsonify({'error': 'Invalid top-up reference'}), 400
    payment = get_wallet_topup_status(_current_user().id, reference)
    response = jsonify({'payment': payment})
    response.headers['Cache-Control'] = 'no-store'
    if reference is not None and payment is None:
        response.status_code = 404
    return response


@user_bp.get('/withdraw')
def wallet_withdraw_page():
    """Open the account's withdrawal dialog from a direct link."""
    if session.get('user_id'):
        destination = url_for('user.account_page', withdraw='open', _anchor='wallet-withdrawal')
    else:
        destination = url_for('auth.login', next=url_for('user.wallet_withdraw_page'))
    response = redirect(destination)
    response.headers['Cache-Control'] = 'no-store'
    return response


@user_bp.post('/withdraw')
@_page_login_required
def wallet_withdraw():
    """Submit an authenticated real-wallet request for admin review."""
    try:
        validate_csrf(
            request.form.get('csrf_token'),
            time_limit=current_app.config.get('CSRF_TOKEN_TIME_LIMIT_SECONDS', 3600),
        )
    except ValidationError:
        abort(400, description='Your withdrawal form expired. Reload your account and try again.')
    try:
        withdrawal = submit_withdrawal(
            session['user_id'], request.form.get('amount'), request.form.get('request_token'),
        )
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'error')
    else:
        flash(f'Withdrawal #{withdrawal.id} recorded. Check its status below.', 'success')
    return redirect(url_for('user.account_page', _anchor='wallet-withdrawal'), code=303)


@user_bp.get('/withdraw/status')
@login_required
def wallet_withdraw_status():
    user = _current_user()
    player = Player.query.filter_by(user_id=user.id).first()
    issue = cash_eligibility_issue(user)
    eligible = withdrawal_limit(player) if user.is_active and not issue else 0
    response = jsonify({
        'real_balance': format_szl(wallet_cents(player.real_balance) if player else 0),
        'withdrawable_balance': format_szl(eligible),
        'withdrawable_cents': eligible,
        'cash_issue': issue.as_dict() if issue else None,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@user_bp.route('/uploads/<path:filename>')
@_page_login_required
def uploaded_file(filename):
    """Serve a user's own KYC/ID file (owner or admin only)."""
    user = _current_user()
    owner_id, _, fname = filename.partition('/')
    if not owner_id.isdigit():
        abort(404)
    if int(owner_id) != user.id and not (user.is_admin or user.is_super_admin):
        abort(403)
    directory = upload_dir(int(owner_id))
    return send_from_directory(directory, fname)
