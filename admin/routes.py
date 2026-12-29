from uuid import uuid4
import json
from functools import wraps

from flask import (
    Blueprint, current_app, flash, jsonify, make_response, redirect, render_template,
    request, session, url_for,
)
from flask_wtf.csrf import validate_csrf
from sqlalchemy.exc import IntegrityError
from wtforms.validators import ValidationError
from security.observability import audit_security_event, read_security_audit

from admin.service import (
    adjust_wallet,
    award_credits,
    renew_promotional_credits,
    cancel_tournament,
    complete_tournament,
    create_dispute,
    create_test_tournament,
    dashboard_summary,
    force_start,
    get_tournament_detail,
    list_audit_logs,
    list_disputes,
    pending_reversal_count,
    payment_activity,
    list_tournaments,
    list_users,
    lock_tournament,
    resolve_dispute,
    start_tournament,
    test_bots_enabled,
    update_user,
    user_activity,
    read_backend_logs,
    clear_backend_logs,
    create_cup_tournament,
    revoke_cup_tournament,
    get_cup_placements,
    assign_cup_positions_5_to_8,
    assign_cup_positions_9_to_10,
    assign_cup_shared_prize_recipients,
    list_cup_replacement_candidates,
    replace_absent_cup_player,
    check_in_cup_qualification,
    list_cup_qualifications,
    move_cup_qualification_to_reserve,
    replace_cup_qualification,
    revoke_cup_qualification,
    update_cup_event_details,
    assign_manual_cup_seat,
    assign_existing_qualifier_cup_seat,
    remove_open_cup_seat,
    sync_existing_qualifiers_to_cup,
    start_allocated_cup,
    update_cup_allocations,
)
from database import GatewayBalanceSnapshot, Tournament, User, db
from services.live_broadcast_service import (
    LIVE_CHANNEL, get_live_settings, list_live_options, settings_dict,
    update_live_settings,
)
from admin.service import log_admin_action
from services.tournament_show_service import show_control_payload, update_show_control
from services.treasury import (
    format_sast, format_szl, live_topup_summary, manual_snapshot, merchant_scope, merchant_snapshots,
    wallet_overview,
)
from services.wallet_withdrawals import (
    WITHDRAWAL_HOURS, WITHDRAWAL_LABELS, reserved_withdrawal_summary,
    review_withdrawal, withdrawal_queue,
)
from hybrid.match_chat_push import push_enabled, send_broadcast_push, send_user_push

admin_bp = Blueprint('admin', __name__, url_prefix='/api/admin', template_folder='templates')


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'error': 'Authentication required'}), 401

        user = User.query.get(user_id)
        if not user or not (user.is_admin or user.is_super_admin):
            return jsonify({'error': 'Admin privileges required'}), 403

        return f(*args, **kwargs)

    return decorated_function


def login_required_only(f):
    """Requires authentication but not admin rights (e.g. players filing a dispute)."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('user_id'):
            return jsonify({'error': 'Authentication required'}), 401
        return f(*args, **kwargs)

    return decorated_function


@admin_bp.route('/dashboard', methods=['GET'])
@admin_required
def admin_dashboard():
    return jsonify(dashboard_summary())


@admin_bp.route('/payments', methods=['GET'])
@admin_required
def get_payment_activity():
    status = request.args.get('status')
    if status not in (None, 'initiated', 'pending', 'processing', 'completed', 'failed', 'stale'):
        return jsonify({'error': 'Invalid payment status'}), 400
    limit = request.args.get('limit', 100, type=int)
    before_id = request.args.get('before_id', type=int)
    response = jsonify(payment_activity(status, max(1, min(limit, 200)), before_id))
    response.headers['Cache-Control'] = 'no-store'
    return response

@admin_bp.route('/admin', methods=['GET'])
@admin_required
def admin():
    from admin.treasury_management import warnings
    return render_template("admin.html", treasury_alerts=warnings())


@admin_bp.route('/treasury/manage', methods=['GET', 'POST'])
@admin_required
def manage_treasury():
    from admin.treasury_management import management
    return management()


@admin_bp.route('/treasury', methods=['GET', 'POST'])
@admin_required
def treasury():
    operator = db.session.get(User, session['user_id'])
    scope = merchant_scope()
    error, status = None, 200
    if request.method == 'POST':
        if not operator.is_super_admin:
            return jsonify({'error': 'Super admin privileges required'}), 403
        if scope is None:
            return jsonify({'error': 'Configure the MojaPOS Merchant ID and environment first'}), 409
        try:
            validate_csrf(
                request.form.get('csrf_token'),
                time_limit=current_app.config.get('CSRF_TOKEN_TIME_LIMIT_SECONDS', 3600),
            )
        except ValidationError:
            return jsonify({'error': 'Invalid or expired security token'}), 400
        try:
            snapshot = manual_snapshot(request.form, scope, operator.id)
        except ValueError as exc:
            error, status = str(exc), 400
        else:
            reference = snapshot.statement_reference
            db.session.add(snapshot)
            try:
                db.session.flush()
                log_admin_action(
                    operator.id, 'treasury.gateway_balance.record', entity_type='gateway_balance',
                    entity_id=snapshot.id, summary='Recorded a manual MojaPOS balance snapshot',
                )
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                if not GatewayBalanceSnapshot.query.filter_by(
                    **scope, statement_reference=reference,
                ).first():
                    raise
                error = 'This statement reference is already recorded for this merchant.'
                status = 409
            else:
                flash('MojaPOS balance snapshot recorded.', 'treasury')
                return redirect(url_for('admin.treasury'), code=303)

    reserved_cents, reserved_count = reserved_withdrawal_summary()
    response = make_response(render_template(
        'treasury.html', scope=scope, snapshots=merchant_snapshots(scope),
        wallets=wallet_overview(request.args.get('wallet_page', 1, type=int)),
        wallets_expanded='wallet_page' in request.args,
        topups=live_topup_summary(),
        reserved_cents=reserved_cents, reserved_count=reserved_count,
        can_record=operator.is_super_admin, fields=request.form, error=error,
        format_szl=format_szl, format_sast=format_sast,
    ), status)
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.get('/withdrawals')
@admin_required
def wallet_withdrawals():
    operator = db.session.get(User, session['user_id'])
    if not operator.is_active:
        return jsonify({'error': 'Admin privileges required'}), 403
    status = request.args.get('status', 'open')
    if status not in {*WITHDRAWAL_LABELS, 'open', ''}:
        return jsonify({'error': 'Invalid withdrawal status'}), 400
    response = make_response(render_template(
        'wallet_withdrawals.html',
        queue=withdrawal_queue(status, max(1, request.args.get('page', 1, type=int))),
        status_filter=status, labels=WITHDRAWAL_LABELS, processing_hours=WITHDRAWAL_HOURS,
        can_review=operator.is_super_admin, format_szl=format_szl, format_sast=format_sast,
    ))
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.post('/withdrawals/<int:withdrawal_id>/review')
@admin_required
def review_wallet_withdrawal(withdrawal_id):
    operator = db.session.get(User, session['user_id'])
    if not (operator.is_active and operator.is_super_admin):
        return jsonify({'error': 'Super admin privileges required'}), 403
    try:
        validate_csrf(
            request.form.get('csrf_token'),
            time_limit=current_app.config.get('CSRF_TOKEN_TIME_LIMIT_SECONDS', 3600),
        )
    except ValidationError:
        return jsonify({'error': 'Invalid or expired security token'}), 400
    decision = request.form.get('decision')
    try:
        review_withdrawal(withdrawal_id, operator.id, decision, request.form.get('reason', '').strip())
    except LookupError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 404
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), 'withdrawal-error')
    else:
        message = 'Request reviewed and awaiting payout.' if decision == 'review' else 'Request declined and funds returned to the wallet.'
        flash(message, 'withdrawal-success')
    return redirect(url_for('admin.wallet_withdrawals'), code=303)


@admin_bp.get('/live')
@admin_required
def get_live_console():
    response = jsonify({
        'settings': settings_dict(get_live_settings()),
        **list_live_options(),
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.patch('/live')
@admin_required
def update_live_console():
    data = request.get_json(silent=True)
    try:
        settings = update_live_settings(data, session['user_id'])
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    payload = settings_dict(settings)
    log_admin_action(
        session['user_id'], 'live_broadcast.update', entity_type='live_broadcast',
        entity_id=settings.id, summary='Updated uMshova Dealuxe Live controls',
        details=json.dumps({
            key: value for key, value in payload.items() if key != 'sponsor_logo_url'
        }, sort_keys=True),
    )
    db.session.commit()
    current_app.extensions['socketio'].emit(
        'live_refresh', {'settings_changed': True}, room=LIVE_CHANNEL,
    )
    return jsonify({'settings': payload})


@admin_bp.get('/live-tournament/<int:tournament_id>')
@admin_required
def get_tournament_show_console(tournament_id):
    tournament = db.session.get(Tournament, tournament_id)
    if tournament is None:
        return jsonify({'error': 'Tournament not found'}), 404
    response = jsonify({'control': show_control_payload(tournament_id)})
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.patch('/live-tournament/<int:tournament_id>')
@admin_required
def update_tournament_show_console(tournament_id):
    tournament = Tournament.query.filter_by(id=tournament_id).with_for_update().first()
    if tournament is None:
        return jsonify({'error': 'Tournament not found'}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Send a JSON object'}), 400
    try:
        control = update_show_control(
            tournament, user_id=session['user_id'],
            sequential_enabled=data.get('sequential_enabled'),
            released_match_id=data.get('released_match_id'),
            release_specified='released_match_id' in data,
            scene=data.get('scene'),
        )
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400
    log_admin_action(
        session['user_id'], 'live_tournament.update', entity_type='tournament',
        entity_id=tournament_id, summary='Updated live tournament presentation',
        details=json.dumps(control, sort_keys=True),
    )
    db.session.commit()
    socketio = current_app.extensions['socketio']
    socketio.emit('tournament_updated', {'id': tournament_id}, to=None)
    socketio.emit('live_refresh', {'tournament_id': tournament_id}, room=LIVE_CHANNEL)
    response = jsonify({'control': control})
    response.headers['Cache-Control'] = 'no-store'
    return response


@admin_bp.post('/notifications')
@admin_required
def send_notification():
    admin_user = db.session.get(User, session['user_id'])
    if not admin_user.is_active:
        return jsonify({'error': 'An active admin account is required.'}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Enter a username and a message.'}), 400
    audience = data.get('audience', 'user')
    if audience not in ('user', 'everyone'):
        return jsonify({'error': 'Choose a valid audience.'}), 400
    message = data.get('message')
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 280:
        return jsonify({'error': 'Enter a message between 1 and 280 characters.'}), 400
    if not push_enabled(current_app.config):
        return jsonify({'error': 'Push notifications are currently unavailable.'}), 503
    payload = {'type': 'announcement', 'body': message.strip(), 'url': '/', 'id': uuid4().hex}
    if audience == 'everyone':
        app = current_app._get_current_object()
        app.extensions['socketio'].start_background_task(
            _deliver_broadcast, app, admin_user.id, payload,
        )
        return jsonify({'queued': True, 'notification_id': payload['id']}), 202

    username = data.get('username')
    if not isinstance(username, str) or not 1 <= len(username.strip()) <= 80:
        return jsonify({'error': 'Enter a recipient username.'}), 400
    recipient = User.query.filter_by(username=username.strip(), is_active=True).first()
    if recipient is None:
        return jsonify({'error': 'No active user found with that username.'}), 404
    results = send_user_push(recipient.id, payload)
    audit_security_event(
        'admin_push_notification', category='admin',
        details={'admin_user_id': admin_user.id, 'recipient_user_id': recipient.id, **results},
    )
    return jsonify(results)


def _deliver_broadcast(app, admin_user_id, payload):
    with app.app_context():
        try:
            results = send_broadcast_push(payload)
        except Exception:
            app.logger.error('Push broadcast %s failed', payload['id'])
            return
        audit_security_event(
            'admin_push_broadcast', category='admin',
            details={'admin_user_id': admin_user_id, 'notification_id': payload['id'], **results},
        )
        app.logger.info('Push broadcast %s finished: %s', payload['id'], results)


@admin_bp.route('/users', methods=['GET'])
@admin_required
def get_users():
    search = request.args.get('search', '').strip()
    return jsonify({'users': list_users(search)})


@admin_bp.route('/users/<int:user_id>', methods=['PATCH'])
@admin_required
def patch_user(user_id):
    data = request.get_json(silent=True) or {}
    if 'is_admin' in data or 'is_super_admin' in data:
        return jsonify({
            'error': 'Admin roles are managed via the super admin CLI only '
                     '(python super_admin_cli.py assign/revoke).'
        }), 400
    try:
        user_payload = update_user(user_id, data, admin_user_id=session['user_id'])
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'User updated', 'user': user_payload})


@admin_bp.route('/users/<int:user_id>/activity', methods=['GET'])
@admin_required
def user_activity_route(user_id):
    """Full activity for one user: profile + financial ledger + audit trail."""
    try:
        return jsonify(user_activity(user_id))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 404


@admin_bp.route('/users/<int:user_id>/credits', methods=['POST'])
@admin_required
def award_user_credits(user_id):
    data = request.get_json(silent=True) or {}
    try:
        result = award_credits(
            session['user_id'], user_id,
            float(data.get('amount', 0)),
            data.get('balance_type', 'promotional'),
            data.get('reason', 'Points awarded'),
        )
    except (ValueError, TypeError) as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Points awarded', 'wallet': result})


@admin_bp.route('/users/<int:user_id>/credits/renew', methods=['POST'])
@admin_required
def renew_user_promotional_credits(user_id):
    data = request.get_json(silent=True) or {}
    try:
        result = renew_promotional_credits(
            session['user_id'], user_id, data.get('reason')
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Points renewed', 'wallet': result})


@admin_bp.route('/wallets/<int:user_id>/adjust', methods=['POST'])
@admin_required
def adjust_wallet_route(user_id):
    data = request.get_json(silent=True) or {}
    try:
        result = adjust_wallet(
            session['user_id'], user_id,
            data.get('balance_type', 'real'),
            data.get('delta', 0),
            data.get('reason'),
            notify_real_deposit=data.get('notify_real_deposit') is True,
        )
    except (ValueError, TypeError) as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Wallet adjusted', 'wallet': result})


@admin_bp.route('/tournaments', methods=['GET'])
@admin_required
def get_tournaments():
    return jsonify({'tournaments': list_tournaments()})


@admin_bp.route('/tournaments/<int:tournament_id>', methods=['GET'])
@admin_required
def tournament_detail_route(tournament_id):
    return jsonify(get_tournament_detail(tournament_id))


@admin_bp.route('/tournaments/<int:tournament_id>/lock', methods=['POST'])
@admin_required
def lock_tournament_route(tournament_id):
    try:
        return jsonify(lock_tournament(tournament_id, session['user_id']))
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/tournaments/<int:tournament_id>/start', methods=['POST'])
@admin_required
def start_tournament_route(tournament_id):
    try:
        return jsonify(start_tournament(tournament_id, session['user_id']))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/tournaments/<int:tournament_id>/force-start', methods=['POST'])
@admin_required
def force_start_route(tournament_id):
    try:
        return jsonify(force_start(tournament_id, session['user_id']))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/tournaments/<int:tournament_id>/complete', methods=['POST'])
@admin_required
def complete_tournament_route(tournament_id):
    try:
        return jsonify(complete_tournament(tournament_id, session['user_id']))
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/tournaments/<int:tournament_id>/cancel', methods=['POST'])
@admin_required
def cancel_tournament_route(tournament_id):
    from services.platform_treasury import authorized, hosted
    if hosted(Tournament.query.get_or_404(tournament_id)):
        if not authorized(db.session.get(User, session['user_id'])):
            return jsonify({'error': 'Treasury authorization required'}), 403
        try:
            validate_csrf(request.headers.get('X-CSRFToken') or request.form.get('csrf_token'))
        except ValidationError:
            return jsonify({'error': 'Invalid security token'}), 400
    try:
        return jsonify(cancel_tournament(tournament_id, session['user_id']))
    except ValueError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/logs', methods=['GET'])
@admin_required
def backend_logs():
    """Tail of the backend print log (optional ?tail=N and ?search=...)."""
    try:
        tail = int(request.args.get('tail', 200))
    except (TypeError, ValueError):
        tail = 200
    search = (request.args.get('search') or '').strip() or None
    return jsonify(read_backend_logs(tail=tail, search=search))


@admin_bp.route('/logs/clear', methods=['POST'])
@admin_required
def clear_backend_logs_route():
    """Truncate the backend print log file."""
    return jsonify(clear_backend_logs())


@admin_bp.route('/security-events', methods=['GET'])
@admin_required
def security_events():
    """Return a bounded view of already-redacted structured security records."""
    try:
        tail = max(1, min(int(request.args.get('tail', 200)), 1000))
    except (TypeError, ValueError):
        tail = 200
    records = read_security_audit(
        current_app.config['SECURITY_AUDIT_FILE'],
        tail=tail,
        request_id=(request.args.get('request_id') or '').strip() or None,
        event=(request.args.get('event') or '').strip() or None,
        category=(request.args.get('category') or '').strip() or None,
        backup_count=current_app.config.get('SECURITY_AUDIT_BACKUP_COUNT', 7),
    )
    return jsonify({
        'events': records,
        'total': len(records),
        'mode': current_app.config.get('SECURITY_AUDIT_MODE', 'off'),
    })


@admin_bp.route('/audit-logs', methods=['GET'])
@admin_required
def get_audit_logs():
    try:
        limit = min(int(request.args.get('limit', 100)), 500)
    except (TypeError, ValueError):
        limit = 100
    return jsonify({'logs': list_audit_logs(limit)})


@admin_bp.route('/cup-qualifications', methods=['GET'])
@admin_required
def cup_qualification_roster():
    try:
        return jsonify(list_cup_qualifications(
            event_key=request.args.get('event_key'),
            status=request.args.get('status', '').strip(),
            capacity=request.args.get('capacity'),
        ))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@admin_bp.route('/cup-tournaments', methods=['POST'])
@admin_required
def create_cup_tournament_route():
    data = request.get_json(silent=True) or {}
    try:
        cup = create_cup_tournament(
            session['user_id'],
            tournament_name=data.get('tournament_name'),
            event_key=data.get('event_key'),
            capacity=data.get('capacity'),
            event_details=data,
            creation_mode=data.get('creation_mode', 'roster'),
            seat_allocations=data.get('seat_allocations') or {},
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Cup tournament creation failed')
        return jsonify({
            'error': 'Cup creation failed safely; no tournament was started'
        }), 500
    return jsonify({
        'message': (
            f"{cup['capacity']}-player empty Cup created"
            if cup.get('status') == 'open'
            else f"{cup['players']}-player Cup created and started"
        ),
        'cup': cup,
    }), 201


@admin_bp.route('/cup-tournaments/<int:tournament_id>/revoke', methods=['POST'])
@admin_required
def revoke_cup_tournament_route(tournament_id):
    try:
        return jsonify(revoke_cup_tournament(tournament_id, session['user_id']))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Cup revocation failed')
        return jsonify({'error': 'Cup revocation failed safely'}), 500


@admin_bp.route('/cup-tournaments/<int:tournament_id>/seats', methods=['POST'])
@admin_required
def assign_manual_cup_seat_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        result = assign_manual_cup_seat(
            tournament_id=tournament_id,
            user_id=data.get('user_id'),
            source=data.get('source'),
            reason=data.get('reason'),
            reference=data.get('reference'),
            admin_user_id=session['user_id'],
        )
    except (TypeError, ValueError) as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup seat assigned', **result}), 201


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/qualifier-seats/<int:qualification_id>',
    methods=['POST'],
)
@admin_required
def assign_existing_qualifier_cup_seat_route(tournament_id, qualification_id):
    try:
        result = assign_existing_qualifier_cup_seat(
            tournament_id, qualification_id, session['user_id']
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Qualified player seated in Cup', **result})


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/seats/<int:qualification_id>',
    methods=['DELETE'],
)
@admin_required
def remove_open_cup_seat_route(tournament_id, qualification_id):
    data = request.get_json(silent=True) or {}
    try:
        result = remove_open_cup_seat(
            tournament_id, qualification_id, session['user_id'], data.get('reason')
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup seat removed', **result})


@admin_bp.route('/cup-tournaments/<int:tournament_id>/sync-qualifiers', methods=['POST'])
@admin_required
def sync_existing_qualifiers_to_cup_route(tournament_id):
    try:
        result = sync_existing_qualifiers_to_cup(tournament_id, session['user_id'])
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Existing qualifiers synchronised', **result})


@admin_bp.route('/cup-tournaments/<int:tournament_id>/start', methods=['POST'])
@admin_required
def start_allocated_cup_route(tournament_id):
    try:
        result = start_allocated_cup(tournament_id, session['user_id'])
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Allocated Cup start failed')
        return jsonify({'error': 'Cup start failed safely; no bracket was started'}), 500
    return jsonify({'message': 'Cup locked and started', 'cup': result})


@admin_bp.route('/cup-tournaments/<int:tournament_id>/allocations', methods=['PATCH'])
@admin_required
def update_cup_allocations_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        result = update_cup_allocations(
            tournament_id, data.get('seat_allocations') or {},
            session['user_id'], data.get('reason'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup allocations updated', **result})


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/event-details', methods=['PATCH']
)
@admin_required
def update_cup_event_details_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        result = update_cup_event_details(
            tournament_id, data, session['user_id']
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup event details updated', **result})


@admin_bp.route('/cup-replacement-candidates', methods=['GET'])
@admin_required
def cup_replacement_candidates_route():
    return jsonify(list_cup_replacement_candidates(
        event_key=request.args.get('event_key')
    ))


@admin_bp.route(
    '/cup-qualifications/<int:qualification_id>/replace-absent', methods=['POST']
)
@admin_required
def cup_replace_absent_route(qualification_id):
    data = request.get_json(silent=True) or {}
    try:
        result = replace_absent_cup_player(
            qualification_id=qualification_id,
            candidate_user_id=data.get('candidate_user_id'),
            source_type=data.get('source_type'),
            source_tournament_id=data.get('source_tournament_id'),
            admin_user_id=session['user_id'],
            reason=data.get('reason'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Absent Cup player replaced', **result})


@admin_bp.route('/cup-tournaments/<int:tournament_id>/placements', methods=['GET'])
@admin_required
def cup_placements_route(tournament_id):
    try:
        return jsonify(get_cup_placements(tournament_id))
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/placements/5-8', methods=['PATCH']
)
@admin_required
def cup_positions_5_to_8_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        placements = assign_cup_positions_5_to_8(
            tournament_id,
            data.get('ordered_user_ids'),
            session['user_id'],
            data.get('reason'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup positions 5-8 saved', **placements})


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/placements/9-10', methods=['PATCH']
)
@admin_required
def cup_positions_9_to_10_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        placements = assign_cup_positions_9_to_10(
            tournament_id,
            data.get('ordered_user_ids'),
            session['user_id'],
            data.get('reason'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup positions 9-10 saved', **placements})


@admin_bp.route(
    '/cup-tournaments/<int:tournament_id>/shared-prize-recipients',
    methods=['PATCH'],
)
@admin_required
def cup_shared_prize_recipients_route(tournament_id):
    data = request.get_json(silent=True) or {}
    try:
        placements = assign_cup_shared_prize_recipients(
            tournament_id, data.get('user_ids'), session['user_id'],
            data.get('reason'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Shared-prize recipients saved', **placements})


@admin_bp.route('/cup-qualifications/<int:qualification_id>/check-in', methods=['POST'])
@admin_required
def cup_qualification_check_in(qualification_id):
    try:
        qualification = check_in_cup_qualification(
            qualification_id, session['user_id']
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Qualifier checked in', 'qualification': qualification})


@admin_bp.route('/cup-qualifications/<int:qualification_id>/reserve', methods=['POST'])
@admin_required
def cup_qualification_reserve(qualification_id):
    data = request.get_json(silent=True) or {}
    try:
        qualification = move_cup_qualification_to_reserve(
            qualification_id, session['user_id'], data.get('reason')
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Qualifier moved to reserve', 'qualification': qualification})


@admin_bp.route('/cup-qualifications/<int:qualification_id>/revoke', methods=['POST'])
@admin_required
def cup_qualification_revoke(qualification_id):
    data = request.get_json(silent=True) or {}
    try:
        qualification = revoke_cup_qualification(
            qualification_id, session['user_id'], data.get('reason')
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Qualification revoked', 'qualification': qualification})


@admin_bp.route('/cup-qualifications/<int:qualification_id>/replace', methods=['POST'])
@admin_required
def cup_qualification_replace(qualification_id):
    data = request.get_json(silent=True) or {}
    try:
        result = replace_cup_qualification(
            qualification_id,
            int(data.get('replacement_qualification_id')),
            session['user_id'],
            data.get('reason'),
        )
    except (TypeError, ValueError) as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Cup seat replaced', **result})


@admin_bp.route('/disputes', methods=['GET'])
@admin_required
def get_disputes():
    status = request.args.get('status', '').strip()
    return jsonify({'disputes': list_disputes(status), 'pending_reversals': pending_reversal_count()})


@admin_bp.route('/disputes', methods=['POST'])
@login_required_only
def file_dispute():
    """Players file a dispute (login required, not admin-only)."""
    data = request.get_json(silent=True) or {}
    try:
        dispute = create_dispute(session['user_id'], data)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Dispute filed', 'dispute': dispute}), 201


@admin_bp.route('/disputes/<int:dispute_id>/resolve', methods=['POST'])
@admin_required
def resolve_dispute_route(dispute_id):
    data = request.get_json(silent=True) or {}
    try:
        dispute = resolve_dispute(
            dispute_id, session['user_id'],
            data.get('status', 'resolved'),
            data.get('resolution'),
        )
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Dispute updated', 'dispute': dispute})


@admin_bp.route('/test-tournament/status', methods=['GET'])
@admin_required
def test_tournament_status_route():
    """Whether the reserved tournament_bot_* accounts will auto-play."""
    enabled = test_bots_enabled()
    return jsonify({
        'bots_enabled': enabled,
        'message': (
            'Bots are enabled — tournament_bot_* accounts play their turns automatically.'
            if enabled
            else 'Bots are DISABLED. Restart the app with TOURNAMENT_TEST_BOTS_ENABLED=true '
                  'or matches will stall on the bot turn.'
        ),
    })


@admin_bp.route('/test-tournament', methods=['POST'])
@admin_required
def create_test_tournament_route():
    """Create a local test tournament: one manual player + three bots."""
    data = request.get_json(silent=True) or {}
    manual_username = (data.get('manual_username') or 'tournament_tester').strip()
    try:
        result = create_test_tournament(session['user_id'], manual_username)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    return jsonify({'message': 'Test tournament created', 'test': result}), 201
