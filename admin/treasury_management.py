"""Treasury review and two-person release on the existing admin blueprint."""
import csv
import json
from io import StringIO
from uuid import uuid4

from flask import current_app, request, session, render_template, redirect, url_for, flash, Response
from flask_wtf.csrf import validate_csrf
from sqlalchemy import or_, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from wtforms.validators import ValidationError

from database import User, Tournament, TournamentPrizePool, Transaction, Player, db
from admin.service import log_admin_action
from services.platform_treasury import (Order, Movement, Treasury, authorized, propose, approve,
                                        initiate, collections_ready, szl, CATEGORIES, prize_audit)


def warnings():
    if not current_app.config.get('TREASURY_ENABLED'):
        return []
    alerts = []
    pool = TournamentPrizePool
    for tid, status in db.session.query(pool.tournament_id, pool.status).join(
            Tournament, Tournament.id == pool.tournament_id).filter(
                pool.prize_amount > 0, or_(pool.status == 'failed',
                (Tournament.status == 'completed') & (pool.status == 'pending'))).distinct():
        alerts.append(f'Tournament #{tid} has unpaid prizes ({status}).')
    total = func.round(func.coalesce(func.sum(pool.prize_amount), 0), 2)
    gross = func.round(Tournament.prize_pool_amount, 2)
    inconsistent = db.session.query(Tournament.id).outerjoin(pool).filter(
        Tournament.status == 'completed').group_by(
        Tournament.id, Tournament.prize_pool_amount, Tournament.prize_platform_amount).having(
        or_(total > gross, total + Tournament.prize_platform_amount != gross,
            (gross > 0) & (total == 0)))
    for tid, in inconsistent:
        alerts.append(f'Inconsistent prize allocations for #{tid}.')
    a = db.session.get(Treasury, 1)
    if not a or a.available <= 0 or Order.query.filter(
            Order.status == 'pending', Order.kind != 'deposit', Order.cents > a.available).first():
        alerts.append('Insufficient treasury funds for new or pending requests.')
    if a:
        expected = db.session.query(func.sum(Order.cents)).filter(Order.status == 'reserved').scalar() or 0
        last = Movement.query.order_by(Movement.id.desc()).first()
        if (expected != a.reserved or (a.available, a.reserved) !=
                ((last.available_after, last.reserved_after) if last else (0, 0))):
            alerts.append('Unreconciled treasury balances. Check the ledger and active reservations.')
    stuck = db.session.query(Tournament.id).join(pool).filter(
        Tournament.status == 'in_progress', Tournament.winner_id.isnot(None),
        Tournament.runner_up_id.isnot(None), pool.status == 'pending', pool.prize_amount > 0,
        or_(Tournament.third_place_id.isnot(None), Tournament.max_players == 2)).distinct()
    for tid, in stuck:
        alerts.append(f'Tournament #{tid} has an incomplete payout. Check funding and placements.')
    if Order.query.filter_by(kind='deposit', status='pending').first():
        alerts.append('Treasury deposits awaiting confirmation.')
    if Order.query.filter(Order.status.in_(('review','failed'))).first():
        alerts.append('Failed or unreconciled treasury transactions require review.')
    if Transaction.query.filter(Transaction.status.in_(('initiated','pending','processing','failed')),
                                Transaction.gateway_transaction_id.isnot(None)).first():
        alerts.append('Check MojaPOS payments for pending confirmations or failed transactions.')
    return alerts


def export():
    stream = StringIO()
    writer = csv.writer(stream)
    columns = Movement.__table__.columns.keys()
    writer.writerow(columns)
    for row in Movement.query.order_by(Movement.id).yield_per(500):
        values = [getattr(row, field) for field in columns]
        writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(('=', '+', '-', '@'))
                         else v for v in values])
    return Response(stream.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition':'attachment; filename=treasury-SZL-cents.csv',
                             'Cache-Control':'no-store'})


def management():
    user = db.session.get(User, session['user_id'])
    if not authorized(user):
        return 'Treasury authorization required', 403
    if request.method == 'POST':
        try:
            validate_csrf(request.form.get('csrf_token'),
                          time_limit=current_app.config.get('CSRF_TOKEN_TIME_LIMIT_SECONDS', 3600))
        except ValidationError:
            return 'Invalid or expired security token', 400
        action = request.form.get('action')
        alerts = []
        try:
            ref = request.form.get('ref')
            if action == 'propose':
                order = propose(user, request.form)
                ref = order.ref
            elif action in ('approve', 'reject'):
                alerts = approve(user, ref, action == 'reject')
            else:
                return 'Invalid action', 400
            log_admin_action(user.id, 'treasury.' + action, 'treasury', summary=ref)
            db.session.commit()
            if action == 'propose' and order.kind == 'deposit':
                initiate(order)
                db.session.commit()
        except (ValueError, IntegrityError, StaleDataError) as exc:
            db.session.rollback()
            return (str(exc) if isinstance(exc, ValueError) else 'Concurrent or duplicate operation'), 409
        from hybrid.match_chat_push import send_user_push, push_enabled
        for uid, key, body in alerts:
            try:
                if push_enabled(current_app.config):
                    send_user_push(uid, dict(type='treasury', body=body, url='/account', id=key))
            except Exception:
                db.session.rollback()
                current_app.logger.exception('Push failed for %s', key)
        flash('Request recorded.', 'treasury')
        return redirect(url_for('admin.manage_treasury'), 303)
    if 'audit' in request.args:
        tid = request.args.get('audit', type=int)
        if not tid or tid < 1:
            return 'Enter a tournament ID', 400
        try:
            report = prize_audit(tid)
        except ValueError as exc:
            return str(exc), 409
        return Response(json.dumps(report, indent=2), mimetype='application/json',
                        headers={'Content-Disposition': f'attachment; filename=prizes-{tid}.json',
                                 'Cache-Control': 'no-store'})
    if 'csv' in request.args:
        return export()
    q = request.args.get('q', '').strip()[:80]
    users = User.query.join(Player, Player.user_id == User.id).filter(
        User.is_active.is_(True), or_(User.username.contains(q, autoescape=True),
        User.phone == q, User.id == (int(q) if q.isascii() and q.isdigit() and len(q)<11 else -1))
    ).order_by(User.username).limit(100).all()
    totals = dict(db.session.query(Movement.category, func.sum(Movement.cents)).group_by(Movement.category).all())
    pending = Order.query.filter(Order.status.in_(('pending','failed','review','reserved'))).order_by(Order.created.desc()).all()
    page = max(1, request.args.get('page', 1, type=int))
    movements = Movement.query.order_by(Movement.id.desc()).offset((page-1)*25).limit(26).all()
    return render_template('treasury_management.html', account=db.session.get(Treasury, 1),
        totals=totals, distributions=sum(totals.get(k, 0) for k in (*CATEGORIES, 'distribution')),
        pending=sum(o.cents for o in pending if o.kind == 'deposit' and o.status == 'pending'),
        operator=user, orders=pending, movements=movements, page=page, users=users, q=q,
        categories=CATEGORIES, szl=szl, new_ref=lambda:uuid4().hex, ready=collections_ready(),
        alerts=warnings()), 200, {'Cache-Control':'no-store'}

