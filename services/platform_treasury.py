"""One SZL account. Callers own the transaction, including all wallet writes."""
from datetime import datetime, timedelta
from decimal import Decimal
import json
import re
from uuid import uuid4

from flask import current_app
from sqlalchemy import event

from database import (db, User, Player, Transaction, TournamentSchedule,
                      create_tournament_record, log_transaction)
from services.tournament_prize_service import calculate_prizes
from services.withdrawal_eligibility import wallet_cents

CATEGORIES = ('Promotional reward', 'Tournament prize', 'Sponsorship reward',
              'Ambassador payment', 'Community Builder Award', 'Special recognition',
              'Other approved reward')
# Remove only after merchant approval and validation of signed payer/merchant fields.
COLLECTIONS_VERIFIED = False


class Treasury(db.Model):
    __tablename__ = 'platform_treasury'
    id = db.Column(db.Integer, primary_key=True, autoincrement=False)
    status = db.Column(db.String(16), nullable=False, default='active')
    available = db.Column(db.BigInteger, nullable=False, default=0)
    reserved = db.Column(db.BigInteger, nullable=False, default=0)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {'version_id_col': version}
    __table_args__ = (db.CheckConstraint('id = 1 AND available >= 0 AND reserved >= 0'),)


class Order(db.Model):
    __tablename__ = 'treasury_orders'
    ref = db.Column(db.String(40), primary_key=True)
    kind = db.Column(db.String(20), nullable=False)
    maker = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    checker = db.Column(db.Integer, db.ForeignKey('users.id'))
    status = db.Column(db.String(20), nullable=False, default='pending')
    cents = db.Column(db.BigInteger, nullable=False)
    reason = db.Column(db.String(180), nullable=False)
    details = db.Column(db.JSON, nullable=False)
    gateway = db.Column(db.String(255), unique=True)
    tournament_id = db.Column(db.Integer, db.ForeignKey('tournaments.id'), unique=True)
    created = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    version = db.Column(db.Integer, nullable=False)
    __mapper_args__ = {'version_id_col': version}


class Movement(db.Model):
    __tablename__ = 'treasury_movements'
    id = db.Column(db.Integer, primary_key=True)
    ref = db.Column(db.String(64), unique=True, nullable=False)
    order_ref = db.Column(db.String(40), db.ForeignKey('treasury_orders.ref'), nullable=False)
    source = db.Column(db.String(64), nullable=False)
    destination = db.Column(db.String(64), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    cents = db.Column(db.BigInteger, nullable=False)
    currency = db.Column(db.String(3), nullable=False, default='SZL')
    status = db.Column(db.String(16), nullable=False, default='completed')
    admin_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    gateway = db.Column(db.String(255), unique=True)
    available_before = db.Column(db.BigInteger, nullable=False)
    available_after = db.Column(db.BigInteger, nullable=False)
    reserved_before = db.Column(db.BigInteger, nullable=False)
    reserved_after = db.Column(db.BigInteger, nullable=False)
    reason = db.Column(db.String(180), nullable=False)
    created = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (db.CheckConstraint('cents > 0'),)


@event.listens_for(Movement, 'before_update')
@event.listens_for(Movement, 'before_delete')
def immutable(*args):
    raise ValueError('Post a compensating entry instead')


def authorized(user):
    return bool(current_app.config.get('TREASURY_ENABLED') and user and user.is_active
                and user.is_super_admin and str(user.id) in
                [item.strip() for item in current_app.config.get('TREASURY_ADMIN_IDS', '').split(',')])


def money(value):
    if not re.fullmatch(r'[0-9]{1,8}(?:[.][0-9]{1,2})?', str(value)) or Decimal(str(value)) <= 0:
        raise ValueError('Enter a positive SZL amount with at most two decimal places')
    return int(Decimal(str(value)) * 100)


def szl(cents):
    return f'E{Decimal(cents) / 100:,.2f}'


def live():
    c = current_app.config
    return (c.get('TREASURY_ENABLED') and c.get('REAL_MONEY_ENABLED') and not c.get('PILOT_MODE')
            and c.get('MOJAPOS_MOCK_MODE') is False and c.get('MOJAPOS_EXPECTED_ENVIRONMENT') == 'LIVE'
            and c.get('MOJAPOS_EXPECTED_CURRENCY') == 'SZL')


def account():
    a = Treasury.query.filter_by(id=1).populate_existing().with_for_update().one_or_none()
    if not live() or not a or a.status != 'active':
        raise ValueError('Treasury cash operations are paused')
    latest = Movement.query.order_by(Movement.id.desc()).populate_existing().with_for_update().first()
    expected = (latest.available_after, latest.reserved_after) if latest else (0, 0)
    if (a.available, a.reserved) != expected:
        raise ValueError('Treasury balance differs from posted history')
    return a


def post(a, order, category, cents, source, destination, available, reserved, ref=None, admin=None):
    pool_posting = category in ('entry_pool', 'pool_prize', 'platform_fee') and order.kind == 'tournament'
    if (available, reserved) == (cents, 0) and (category != 'deposit' or not order.gateway):
        raise ValueError('Only a confirmed gateway collection can add cash')
    if pool_posting:
        if available or reserved:
            raise ValueError('Pool entries cannot change the treasury balance')
    elif (available, reserved) not in ((cents, 0), (-cents, 0), (-cents, cents), (cents, -cents), (0, -cents)):
        raise ValueError('Unbalanced treasury posting')
    if cents <= 0 or min(a.available + available, a.reserved + reserved) < 0:
        raise ValueError('Insufficient treasury funds')
    m = Movement(ref=ref or uuid4().hex, order_ref=order.ref, source=source,
                 destination=destination, category=category, cents=cents,
                 admin_id=admin or order.checker or order.maker, gateway=order.gateway,
                 available_before=a.available, reserved_before=a.reserved, reason=order.reason)
    a.available = m.available_after = a.available + available
    a.reserved = m.reserved_after = a.reserved + reserved
    db.session.add(m)
    db.session.flush()
    return m


def propose(user, form):
    if not authorized(user):
        raise ValueError('Unauthorized operator')
    kind, ref = form.get('kind'), form.get('ref', '')
    reason = form.get('reason', '').strip()
    if not re.fullmatch('[a-f0-9]{32}', ref) or not 1 <= len(reason) <= 180:
        raise ValueError('Check request reference and description')
    if db.session.get(Order, ref):
        raise ValueError('Already submitted')
    if kind == 'transfer':
        ids = sorted(set(map(int, form.getlist('recipient'))))
        category = form.get('category')
        if not 1 <= len(ids) <= 100 or category not in CATEGORIES:
            raise ValueError('Select recipients and a category')
        each = money(form.get('amount'))
        total = each * len(ids)
        details = dict(users=ids, each=each, category=category)
    elif kind == 'tournament':
        source = form.get('source')
        fee = int(form.get('fee', '0')) if source != 'treasury' else 0
        size = int(form.get('size', '0'))
        if source not in ('player', 'hybrid', 'treasury') or size not in (4, 8, 16):
            raise ValueError('Invalid funding or bracket')
        if fee not in (5, 10) and not (source == 'treasury' or (source == 'player' and fee == 2 and size == 4)):
            raise ValueError('E2 requires four players and no subsidy')
        total = money(form.get('amount')) if source != 'player' else 0
        schedule = current_app.config['TOURNAMENT_PRIZE_SCHEDULES'][fee or 5]
        prizes, platform = calculate_prizes(Decimal(total) / 100 + fee * size, schedule)
        if min(prizes) <= 0:
            raise ValueError('Contribution too small for all placements')
        details = dict(source=source, fee=fee, size=size, schedule=schedule,
                       preview=[str(p) for p in prizes], platform=str(platform))
    elif kind == 'deposit':
        if not collections_ready():
            raise ValueError('Treasury collections awaiting MojaPOS verification')
        total = money(form.get('amount'))
        details = dict(phone=current_app.config['TREASURY_FUNDING_PHONE'],
                       merchant=current_app.config['MOJAPOS_MERCHANT_ID'])
        ref = 'tr-' + ref
    else:
        raise ValueError('Invalid request')
    if account().available < total and kind != 'deposit':
        raise ValueError('Insufficient treasury funds')
    order = Order(ref=ref, maker=user.id, kind=kind, reason=reason, cents=total, details=details)
    db.session.add(order)
    db.session.flush()
    return order


def approve(user, ref, reject=False):
    o = Order.query.filter_by(ref=ref).populate_existing().with_for_update().one_or_none()
    if not authorized(user) or not o or o.maker == user.id or o.status != 'pending' or o.kind == 'deposit':
        raise ValueError('Requires a different approver and a pending request')
    if reject:
        o.checker = user.id
        o.status = 'rejected'
        return []
    if not authorized(db.session.get(User, o.maker)):
        raise ValueError('Request creator no longer authorized')
    a = account()
    if a.available < o.cents:
        raise ValueError('Insufficient treasury funds')
    o.checker = user.id
    data = o.details
    alerts = []
    if o.kind == 'transfer':
        each = data['each']
        if each * len(data['users']) != o.cents:
            raise ValueError('Request total has changed')
        for uid in data['users']:
            p = Player.query.filter_by(user_id=uid).populate_existing().with_for_update().one_or_none()
            if not p or not p.user.is_active:
                raise ValueError('Recipient unavailable')
            before = wallet_cents(p.real_balance)
            m = post(a, o, data['category'], each, 'available', f'player:{p.id}', -each, 0,
                     ref=f'{ref}:{uid}')
            p.real_balance = float(Decimal(before + each) / 100)
            log_transaction(p.id, 'treasury_reward', float(Decimal(each) / 100), 'real',
                            float(Decimal(before) / 100), p.real_balance, description=o.reason,
                            external_ref_id=m.ref, status='completed', commit=False)
            alerts.append((uid, m.ref, f"Your cash wallet received {szl(each)} for {data['category']}."))
        o.status = 'completed'
    elif o.kind == 'tournament':
        create_hosted(o, a)
    else:
        raise ValueError('Unsupported request')
    db.session.flush()
    return alerts


def create_hosted(o, a):
    from controllers.tournament_controller import _ensure_prize_pool
    c = current_app.config
    if not all(c.get(k) for k in ('TOURNAMENT_PRIZE_SCHEDULES_ENABLED', 'CASH_PRIZES_ENABLED',
                                   'PAID_TOURNAMENT_ENTRY_ENABLED')):
        raise ValueError('Cash tournaments are paused')
    d = o.details
    t = create_tournament_record(o.maker, {4:'standard', 8:'premium', 16:'deluxe'}[d['size']],
                                 o.reason, d['fee'], d['size'], is_auto_lock=True)
    t.current_player_count = 0
    t.entry_balance_type = 'real'
    t.is_promotional = t.promotional_wallet_payouts = True
    t.prize_schedule = dict(d['schedule'], funding=d['source'], contribution=o.cents, order=o.ref)
    t.prize_pool_amount = float(Decimal(o.cents) / 100)
    db.session.add(TournamentSchedule(tournament_id=t.id, start_option='seats_filled',
                   scheduled_start_at=datetime.utcnow() + timedelta(hours=c['TOURNAMENT_FILL_HOURS']),
                   fallback_option='cancel_refund'))
    o.tournament_id = t.id
    o.status = 'reserved'
    if o.cents:
        post(a, o, 'reserve', o.cents, 'available', f'reserve:{t.id}', -o.cents, o.cents)
    _ensure_prize_pool(t)


def hosted(t):
    return (t.prize_schedule or {}).get('order')


def close_reservation(t, cancel=False, admin=None):
    o = Order.query.filter_by(ref=hosted(t), tournament_id=t.id).populate_existing().with_for_update().one()
    if (o.kind != 'tournament' or o.status != 'reserved' or o.cents != t.prize_schedule['contribution']
            or o.details['fee'] != t.entry_fee or o.details['size'] != t.max_players
            or t.prize_schedule != dict(o.details['schedule'], order=o.ref,
                                         funding=o.details['source'], contribution=o.cents)):
        raise ValueError('Reservation requires review')
    a = account()
    if o.cents:
        post(a, o, 'release' if cancel else 'distribution', o.cents, f'reserve:{t.id}',
             'available' if cancel else f'pool:{t.id}', o.cents if cancel else 0, -o.cents, admin=admin)
    o.status = 'cancelled' if cancel else 'completed'
    if not cancel:
        pool = f'pool:{t.id}'
        entries = wallet_cents(t.entry_fee) * t.max_players
        if entries:
            post(a, o, 'entry_pool', entries, f'entries:{t.id}', pool, 0, 0)
        fee = wallet_cents(t.prize_platform_amount)
        if fee:
            post(a, o, 'platform_fee', fee, pool, 'platform', 0, 0)
    return a, o


def collections_ready():
    c = current_app.config
    url = c.get('MOJAPOS_API_URL', '').lower()
    return bool(COLLECTIONS_VERIFIED and url.startswith('https://') and 'sandbox' not in url
                and live() and c.get('MOJAPOS_MERCHANT_ID')
                and c.get('MOJAPOS_VERIFY_WEBHOOK_SIGNATURE') and c.get('MOJAPOS_WEBHOOK_SECRET')
                and c.get('MOJAPOS_API_KEY') and c.get('MOJAPOS_WEBHOOK_RECONCILIATION_MODE') == 'enforce'
                and re.fullmatch(r'\+268\d{8}', c.get('TREASURY_FUNDING_PHONE', '')))


def initiate(o):
    """Pending order must be committed before network I/O. Never retry ambiguous requests."""
    from services.payment_service import payment_service
    if not collections_ready() or o.kind != 'deposit' or o.status != 'pending' or o.gateway:
        raise ValueError('Collection disabled')
    result = payment_service.initiate_wallet_topup(o.ref, o.maker, Decimal(o.cents)/100, o.details['phone'])
    gateway = result.get('external_transaction_id')
    if result.get('success') and gateway and not result.get('mock') and not gateway.lower().startswith('mock'):
        o.gateway = gateway
    else:
        o.status = 'review'


def confirm(cb):
    """Only invoked after raw-body signature verification and contract parsing."""
    if not collections_ready():
        raise ValueError('Collections disabled')
    o = Order.query.filter_by(ref=cb.external_ref_id, kind='deposit').populate_existing().with_for_update().one_or_none()
    if (not o or not o.gateway or o.gateway != cb.gateway_transaction_id or o.gateway.lower().startswith('mock')
            or cb.currency != 'SZL' or cb.environment != 'LIVE' or cb.amount != Decimal(o.cents)/100
            or o.details['merchant'] != current_app.config['MOJAPOS_MERCHANT_ID']
            or o.details['phone'] != current_app.config['TREASURY_FUNDING_PHONE']
            or Transaction.query.filter_by(gateway_transaction_id=o.gateway).first()):
        raise ValueError('Unverified deposit')
    if o.status == cb.status:
        return
    if o.status != 'pending' or cb.status not in ('completed', 'failed'):
        raise ValueError('Conflicting deposit state')
    if cb.status == 'completed':
        post(account(), o, 'deposit', o.cents, 'MojaPOS', 'available', o.cents, 0, ref=o.ref)
    o.status = cb.status


def net_entries(tid, *, lock=True):
    from database import TX_ENTRY_FEE, TX_REFUND, TX_SPONSORED_ENTRY, TX_SPONSORED_ENTRY_REFUND
    debits = (TX_ENTRY_FEE, TX_SPONSORED_ENTRY)
    refunds = (TX_REFUND, TX_SPONSORED_ENTRY_REFUND)
    total = 0
    entries = Transaction.query.filter_by(tournament_id=tid, balance_type='real',
                                          status='completed', currency='SZL')
    if lock:
        entries = entries.populate_existing().with_for_update()
    for row in entries:
        if row.transaction_type not in debits + refunds:
            continue
        change = wallet_cents(row.balance_before) - wallet_cents(row.balance_after)
        expected = wallet_cents(row.amount) * (1 if row.transaction_type in debits else -1)
        if change != expected or row.payment_environment not in (None, 'LIVE') or (
                row.gateway_transaction_id and row.gateway_transaction_id.lower().startswith('mock')):
            raise ValueError('Entry evidence requires manual review')
        total += change
    return total


def valid_pool(t, placements):
    from database import TournamentPrizePool, TournamentParticipant
    from database import TX_PRIZE_AWARD
    if Transaction.query.filter_by(tournament_id=t.id, transaction_type=TX_PRIZE_AWARD).first():
        return False
    gross = net_entries(t.id) + t.prize_schedule['contribution']
    if gross != wallet_cents(t.prize_pool_amount) or gross != (
            wallet_cents(t.entry_fee) * t.max_players + t.prize_schedule['contribution']):
        return False
    amounts, platform = calculate_prizes(Decimal(gross) / 100, t.prize_schedule)
    rows = TournamentPrizePool.query.filter_by(tournament_id=t.id).order_by(
        TournamentPrizePool.placement).with_for_update().all()
    winners = [placements.get(i) for i in range(1, len(amounts)+1)]
    entrants = {p.user_id for p in TournamentParticipant.query.filter_by(
        tournament_id=t.id, payment_status='completed') if p.status != 'withdrawn'}
    return (sum(amounts) + platform == Decimal(gross) / 100 and min(amounts) > 0
            and len(entrants) == t.max_players and set(winners) <= entrants
            and len(set(winners)) == len(amounts) and platform == t.prize_platform_amount
            and len(rows) == len(amounts) and all(
                r.placement == i and r.status == 'pending' and wallet_cents(r.prize_amount) == wallet_cents(amounts[i-1])
                for i, r in enumerate(rows, 1)))


def prize_audit(tid, *, lock=False):
    """Read-only proposal. Preserve the recorded cents even for legacy schedules."""
    from database import Tournament, TournamentPrizePool, WalletAdjustment, TX_PRIZE_AWARD
    t = db.session.get(Tournament, tid)
    from services.promotional_credit_service import tournament_entry_balance_type, tournament_has_funding_conflict
    if (not t or t.status != 'completed' or tournament_entry_balance_type(t) != 'real'
            or tournament_has_funding_conflict(t) or hosted(t)):
        raise ValueError('Only completed original cash pools qualify')
    query = TournamentPrizePool.query.filter_by(tournament_id=tid).order_by(TournamentPrizePool.placement)
    if lock:
        query = query.populate_existing().with_for_update()
    rows = query.all()
    awards = Transaction.query.filter_by(tournament_id=tid, transaction_type=TX_PRIZE_AWARD).all()
    adjustments = WalletAdjustment.query.filter(WalletAdjustment.user_id.in_([r.user_id for r in rows]),
                                                WalletAdjustment.balance_type == 'real',
                                                WalletAdjustment.created_at >= t.created_at).all()
    return dict(tournament=tid, net=net_entries(tid, lock=lock),
                allocations=[(r.placement, r.user_id, wallet_cents(r.prize_amount), r.status) for r in rows],
                prize_transactions=[r.id for r in awards], manual_adjustments=[r.id for r in adjustments])


def reconcile_original(tid, approved_report, maker, checker, evidence):
    """Offline only. Caller commits once after independent approval and external payment review."""
    from controllers.tournament_controller import _known_tournament_placements
    from database import Tournament, TournamentPrizePool, TournamentParticipant, TX_PRIZE_AWARD
    from admin.service import log_admin_action
    if not (live() and authorized(maker) and authorized(checker) and maker.id != checker.id
            and evidence.strip()):
        raise ValueError('Two approvals and external payment clearance required')
    t = Tournament.query.filter_by(id=tid).populate_existing().with_for_update().one()
    report = prize_audit(tid, lock=True)
    if (json.loads(json.dumps(report)) != json.loads(json.dumps(approved_report))
            or report['prize_transactions'] or report['manual_adjustments']):
        raise ValueError('Changed or ambiguous payment history')
    placements = _known_tournament_placements(t)
    items = report['allocations']
    if (not items or sum(i[2] for i in items) > report['net']
            or len(set(i[1] for i in items)) != len(items)
            or any(not uid or placements.get(pos) != uid or cents <= 0 or status != 'pending'
                   for pos, uid, cents, status in items)):
        raise ValueError('Pool or placements require review')
    for pos, uid, cents, _ in sorted(items, key=lambda x:x[1]):
        p = Player.query.filter_by(user_id=uid).populate_existing().with_for_update().one()
        participant = TournamentParticipant.query.filter_by(tournament_id=tid, user_id=uid,
                                                            payment_status='completed').one()
        row = TournamentPrizePool.query.filter_by(tournament_id=tid, placement=pos).with_for_update().one()
        before = p.real_balance
        p.real_balance = float(Decimal(wallet_cents(before) + cents)/100)
        p.total_winnings = float(Decimal(wallet_cents(p.total_winnings) + cents)/100)
        log_transaction(p.id, TX_PRIZE_AWARD, row.prize_amount, 'real', before, p.real_balance,
                        tournament_id=tid, description=f'Approved reconciliation #{tid}, place {pos}',
                        external_ref_id=f'tournament-prize:{tid}:{pos}', commit=False, status='completed')
        row.status, row.award_date = 'awarded', datetime.utcnow()
        participant.prize_awarded = row.prize_amount
    log_admin_action(checker.id, 'prize.reconcile', 'tournament', tid,
                     details=json.dumps(dict(maker=maker.id, clearance=evidence, approved=report)))

