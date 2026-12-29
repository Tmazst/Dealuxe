from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from werkzeug.datastructures import MultiDict

from admin.routes import admin_bp
from controllers import tournament_controller as controller
from database import (db, User, Player, Tournament, Transaction, TournamentMatch,
                      TournamentBracket, TournamentPrizePool, TX_PRIZE_AWARD)
from services import platform_treasury as tr
from services.payment_reconciliation import PaymentConfirmation
from services.withdrawal_eligibility import withdrawal_limit
from test_tournament_prize_schedules import paid_app, login


@pytest.fixture
def cash(paid_app):
    paid_app.register_blueprint(admin_bp)
    paid_app.config.update(TREASURY_ENABLED=True, TREASURY_ADMIN_IDS='1,2',
                           TREASURY_FUNDING_PHONE='+26876000000')
    for uid in (1, 2):
        db.session.get(User, uid).is_super_admin = True
    db.session.add(tr.Treasury(id=1))
    opening = tr.Order(ref='fixture', kind='deposit', maker=1, status='completed',
                       cents=10000, reason='Test fixture', details={}, gateway='fixture-only')
    db.session.add(opening)
    db.session.flush()
    tr.post(tr.account(), opening, 'deposit', 10000, 'MojaPOS', 'available', 10000, 0)
    db.session.commit()
    return paid_app


def order(kind='transfer', **kw):
    data = dict(kind=kind, ref=uuid4().hex, reason='Community', amount='10.25',
                category=tr.CATEGORIES[0], recipient=['3','4'])
    data.update(kw)
    return tr.propose(db.session.get(User, 1), MultiDict(data))


def approve(o):
    result = tr.approve(db.session.get(User, 2), o.ref)
    db.session.commit()
    return result


def test_access_and_csrf(cash):
    c = cash.test_client()
    path = '/api/admin/treasury/manage'
    assert c.get(path).status_code == 401
    login(c, 3)
    assert c.get(path).status_code == 403
    login(c, 1)
    assert c.get(path).status_code == 200
    assert c.post(path).status_code == 400
    cash.config['TREASURY_ENABLED'] = False
    assert c.get(path).status_code == 403


def test_rewards(cash):
    o = order()
    with pytest.raises(ValueError):
        tr.approve(db.session.get(User, 1), o.ref)
    assert len(approve(o)) == 2
    assert tr.account().available == 7950
    assert withdrawal_limit(db.session.get(Player, 3)) == 1025
    assert Transaction.query.count() == tr.Movement.query.filter_by(source='available').count() == 2
    with pytest.raises(ValueError):
        approve(o)
    with pytest.raises(ValueError):
        order(amount='50')
    for bad in ['0','NaN','1.001','-1','1e2']:
        with pytest.raises(ValueError):
            order(amount=bad)


def test_atomic_rollback(cash):
    o = order(recipient=['3','999'])
    db.session.commit()
    with pytest.raises(ValueError):
        approve(o)
    db.session.rollback()
    assert tr.account().available == 10000 and Transaction.query.count() == 0
    assert tr.Movement.query.count() == 1 and o.status == 'pending'


def test_stale_concurrent_spend(cash):
    with Session(db.engine, expire_on_commit=False) as other:
        stale = other.get(tr.Treasury, 1)
        other.commit()
        approve(order(amount='45'))
        stale.available -= 9000
        with pytest.raises(StaleDataError):
            other.commit()
        other.rollback()
    assert tr.account().available == 1000


@pytest.mark.parametrize('status', ['completed','failed'])
def test_deposit_contract(cash, monkeypatch, status):
    from services.payment_service import payment_service
    cash.config.update(MOJAPOS_MERCHANT_ID='merchant', MOJAPOS_WEBHOOK_SECRET='test',
        MOJAPOS_API_KEY='test', MOJAPOS_API_URL='https://gateway.invalid', MOJAPOS_VERIFY_WEBHOOK_SIGNATURE=True,
        MOJAPOS_WEBHOOK_RECONCILIATION_MODE='enforce')
    assert not tr.collections_ready()
    monkeypatch.setattr(tr, 'COLLECTIONS_VERIFIED', True)
    monkeypatch.setattr(payment_service, 'initiate_wallet_topup', lambda *args:
                        dict(success=True, external_transaction_id='live-test-1234'))
    o = order('deposit')
    db.session.commit()
    tr.initiate(o)
    db.session.commit()
    args = dict(gateway_transaction_id=o.gateway, external_ref_id=o.ref, status=status,
                amount=Decimal('10.25'), currency='SZL', environment='LIVE')
    for change in (dict(environment='SANDBOX'), dict(currency='ZAR'), dict(amount=Decimal('11')),
                   dict(gateway_transaction_id='mock_123'), dict(external_ref_id='wrong')):
        with pytest.raises(ValueError):
            tr.confirm(PaymentConfirmation(**(args | change)))
    cash.config['MOJAPOS_MOCK_MODE'] = True
    with pytest.raises(ValueError):
        tr.confirm(PaymentConfirmation(**args))
    cash.config['MOJAPOS_MOCK_MODE'] = False
    for _ in range(2):
        tr.confirm(PaymentConfirmation(**args))
        db.session.commit()
    assert tr.account().available == (11025 if status == 'completed' else 10000)


@pytest.mark.parametrize('source', ['treasury','hybrid','player'])
def test_hosted_settlement(cash, source):
    o = order('tournament', size='4', fee='5', source=source, amount='20')
    approve(o)
    assert tr.account().reserved == o.cents
    t = db.session.get(Tournament, o.tournament_id)
    c = cash.test_client()
    for uid in range(2, 6):
        login(c, uid)
        r = c.post(f'/api/tournaments/{t.id}/join')
        assert r.status_code == 200, r.json
    assert t.status == 'in_progress'
    for name in ('Semi-Final','Final','Third-Place'):
        for m in TournamentMatch.query.join(TournamentBracket, TournamentMatch.bracket_id == TournamentBracket.id).filter(
                TournamentBracket.round_name == name).all():
            _, error = controller.record_tournament_match_result(m.id, m.player1_id, m.player2_id)
            assert not error
    assert t.status == 'completed'
    controller._finalize_tournament(t)
    assert tr.account().reserved == 0 and o.status == 'completed'
    assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 4
    assert tr.Movement.query.filter_by(category='pool_prize').count() == 4
    assert tr.Movement.query.filter_by(category='platform_fee').one().cents == (600 if source=='hybrid' else 300)
    assert sum(r.prize_amount for r in TournamentPrizePool.query.all()) == pytest.approx(
        34 if source == 'hybrid' else 17)


def test_cancel(cash):
    o = order('tournament', size='4', source='treasury')
    approve(o)
    t = db.session.get(Tournament, o.tournament_id)
    assert controller.cancel_open_funded_tournament(t)
    db.session.commit()
    assert not controller.cancel_open_funded_tournament(t)
    assert tr.account().available == 10000 and tr.account().reserved == 0


def test_unpaid_alert(cash):
    from admin.treasury_management import warnings
    from database import create_tournament_record
    t = create_tournament_record(1, 'premium')
    t.status = 'completed'
    db.session.add(TournamentPrizePool(tournament_id=t.id, placement=1, prize_amount=20))
    assert any('unpaid' in s for s in warnings())



def test_legacy_reconciliation_is_separate_and_replay_safe(cash):
    from database import create_tournament_record, add_tournament_participant
    t = create_tournament_record(1, 'standard', entry_fee=10)
    t.entry_balance_type = 'real'
    t.is_promotional = True
    t.prize_pool_amount = 40
    t.winner_id, t.runner_up_id, t.third_place_id = 2, 3, 4
    for uid in range(2, 6):
        controller._local_debit_entry(db.session.get(Player, uid), 10, t.id)
        add_tournament_participant(t.id, uid, payment_status='completed', paid_amount=10, payment_method='wallet')
    for pos, amount in enumerate((20, 5, 2.4), 1):
        db.session.add(TournamentPrizePool(tournament_id=t.id, placement=pos,
                                          prize_amount=amount, user_id=pos+1))
    t.status = 'in_progress'
    controller._finalize_tournament(t)
    assert t.status == 'in_progress'
    t.status = 'completed'
    db.session.commit()
    client = cash.test_client()
    login(client, 1)
    report = client.get(f'/api/admin/treasury/manage?audit={t.id}').get_json()
    assert report['net'] == 4000 and not report['prize_transactions']
    params = (t.id, report, db.session.get(User, 1), db.session.get(User, 2))
    with pytest.raises(ValueError):
        tr.reconcile_original(*params, '')
    tr.reconcile_original(*params, 'Offline review fixture')
    db.session.commit()
    with pytest.raises(ValueError):
        tr.reconcile_original(*params, 'Offline review fixture')
    assert tr.account().available == 10000 and tr.Movement.query.count() == 1
    assert sum(r.amount for r in Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD)) == 27.4


def test_confirm_then_push_and_export(cash, monkeypatch):
    from flask_wtf.csrf import generate_csrf
    from hybrid import match_chat_push
    from re import search
    cash.jinja_env.globals['csrf_token'] = generate_csrf
    c = cash.test_client()
    path = '/api/admin/treasury/manage'
    def token(uid):
        login(c, uid)
        return search('name="csrf_token" value="([^"]+)"', c.get(path).get_data(as_text=True))[1]
    ref = uuid4().hex
    sent = []
    monkeypatch.setattr(match_chat_push, 'push_enabled', lambda _: True)
    def deliver(uid, message):
        with Session(db.engine) as s:
            assert s.get(tr.Order, ref).status == 'completed'
        sent.append(uid)
    monkeypatch.setattr(match_chat_push, 'send_user_push', deliver)
    data = dict(ref=ref, action='propose', kind='transfer', amount='1.20', recipient='4',
                reason='Campaign', category=tr.CATEGORIES[0], csrf_token=token(1))
    assert c.post(path, data=data).status_code == 303
    assert not sent
    assert c.post(path, data=dict(ref=ref, action='approve', csrf_token=token(2))).status_code == 303
    assert sent == [4]
    assert ref in c.get(path+'?csv=1').get_data(as_text=True)


def test_append_only(cash):
    approve(order())
    row = tr.Movement.query.filter_by(source='available').first()
    row.cents = 1
    with pytest.raises(ValueError):
        db.session.commit()
    db.session.rollback()
    assert row.cents == 1025



def test_balance_drift_blocks_spend(cash):
    db.session.get(tr.Treasury, 1).available += 100
    db.session.commit()
    with pytest.raises(ValueError, match='posted history'):
        order()


def test_conflicting_reservations(cash):
    first = order('tournament', size='4', source='treasury', amount='90')
    second = order('tournament', size='4', source='treasury', amount='90')
    db.session.commit()
    approve(first)
    with pytest.raises(ValueError, match='Insufficient'):
        approve(second)
    db.session.rollback()
    assert tr.account().reserved == 9000 and Tournament.query.count() == 1


def test_overlapping_approvals_use_same_account_version(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from flask import Flask
    from sqlalchemy.exc import OperationalError
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///' + (tmp_path/'race.db').as_posix(),
        REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False, MOJAPOS_EXPECTED_ENVIRONMENT='LIVE',
        MOJAPOS_EXPECTED_CURRENCY='SZL')
    db.init_app(app)
    with app.app_context():
        db.create_all()
        for uid in range(1,5):
            db.session.add(User(id=uid, username=f'user{uid}', email=f'u{uid}@example.test'))
            db.session.add(Player(id=uid, user_id=uid, real_balance=0))
        db.session.commit()
        cash.__wrapped__(app)
        refs = [order(amount='90', recipient=[str(uid)]).ref for uid in (3,4)]
        db.session.commit()
    barrier = Barrier(2)
    original = tr.account
    def overlap():
        row = original()
        barrier.wait(timeout=10)
        return row
    monkeypatch.setattr(tr, 'account', overlap)
    def spend(ref):
        with app.app_context():
            try:
                tr.approve(db.session.get(User, 2), ref)
                db.session.commit()
                return True
            except (StaleDataError, OperationalError):
                db.session.rollback()
                return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(spend, refs)) == 1
    with app.app_context():
        assert original().available == 1000
        assert Transaction.query.count() == 1
        assert sum(p.real_balance for p in Player.query.all()) == 90
        db.session.remove()
        db.engine.dispose()



def test_signed_webhook_only(cash, monkeypatch):
    import hmac
    import json
    import app as application
    monkeypatch.setattr(application, 'app', cash)
    monkeypatch.setattr(tr, 'COLLECTIONS_VERIFIED', True)
    cash.config.update(MOJAPOS_MERCHANT_ID='merchant', MOJAPOS_WEBHOOK_SECRET='test',
        MOJAPOS_API_KEY='test', MOJAPOS_API_URL='https://gateway.invalid',
        MOJAPOS_VERIFY_WEBHOOK_SIGNATURE=True, MOJAPOS_WEBHOOK_RECONCILIATION_MODE='enforce')
    o = order('deposit')
    o.gateway = 'gateway-test-1234'
    db.session.commit()
    raw = json.dumps(dict(id='evt-1234', event='payment.success', environment='LIVE',
        data=dict(transactionId=o.gateway, amount='10.25', currency='SZL', status='SUCCESS',
                  providerResponse=dict(externalId=o.ref)))).encode()
    signed = 'sha256=' + hmac.digest(b'test', raw, 'sha256').hex()
    for signature, status in [('sha256='+'0'*64, 401), (signed, 200), (signed, 200)]:
        with cash.test_request_context('/api/payment/callback', method='POST', data=raw,
                                       headers={'X-Platform-Signature':signature}):
            assert application.payment_callback()[1] == status
            assert tr.account().available == (10000 if status == 401 else 11025)

