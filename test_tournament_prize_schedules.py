from datetime import datetime, timedelta
from decimal import Decimal
from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import Flask, render_template
import pytest
import sqlalchemy as sa

from admin.service import get_tournament_detail
from config import build_pilot_economy_config
from controllers import tournament_controller as controller
from database import (
    Player, Tournament, TournamentBracket, TournamentMatch, TournamentParticipant,
    TournamentBroadcast, TournamentPrizePool, Transaction, TX_ENTRY_FEE, TX_PRIZE_AWARD, TX_REFUND,
    User, db,
)
from services.payment_reconciliation import PaymentConfirmation, reconcile_payment_callback
from services.tournament_prize_service import build_prize_schedules, calculate_prizes


@pytest.mark.parametrize('fee,seats,expected', [
    (2, 4, ('5', '2', '1')), (2, 8, ('10', '4', '2')), (2, 16, ('20', '8', '4')),
    (5, 4, ('10', '5.20', '1.20', '.60', '3')),
    (5, 8, ('20', '10.40', '2.40', '1.20', '6')),
    (5, 16, ('40', '20.80', '4.80', '2.40', '12')),
    (10, 4, ('20', '10.40', '2.40', '1.20', '6')),
    (10, 8, ('40', '20.80', '4.80', '2.40', '12')),
    (10, 16, ('80', '41.60', '9.60', '4.80', '24')),
])
def test_published_prize_examples(fee, seats, expected):
    prizes, platform = calculate_prizes(fee * seats, build_prize_schedules({})[fee])
    assert (*prizes, platform) == tuple(map(Decimal, expected))
    assert sum(prizes) + platform == fee * seats


def test_prize_configuration_and_rounding():
    config = build_prize_schedules({'TOURNAMENT_E2_PLACE_PCTS': '62.49,25.01'})
    prizes, platform = calculate_prizes('0.03', config[2])
    assert prizes == [Decimal('0.02'), Decimal('0.01')]
    assert platform == 0
    for value in ('NaN,25', '62.5,26', '62.5,25,0', '62.5,-25'):
        with pytest.raises(RuntimeError, match='prize percentages'):
            build_prize_schedules({'TOURNAMENT_E2_PLACE_PCTS': value})


@pytest.fixture
def paid_app(monkeypatch):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY='test-only', TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
        REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE', MOJAPOS_EXPECTED_CURRENCY='SZL',
        OPENWA_TOURNAMENT_BROADCASTS_ENABLED=True, OPENWA_BROADCAST_GROUP_ID='test-group',
        PUBLIC_APP_URL='https://example.test', SOCKET_TRANSPORTS=['polling'],
    )
    app.config.update(build_pilot_economy_config({
        'TOURNAMENT_PRIZE_SCHEDULES_ENABLED': 'true',
        'PAID_TOURNAMENT_ENTRY_ENABLED': 'true', 'CASH_PRIZES_ENABLED': 'true',
    }))
    db.init_app(app)
    app.register_blueprint(controller.tournament_bp)
    app.add_url_rule('/service-worker.js', 'pwa_service_worker', lambda: '')
    app.jinja_env.globals['csrf_token'] = lambda: 'test-token'
    app.jinja_env.globals['stylesheet_url'] = lambda name: f'/static/{name}'
    monkeypatch.setattr(controller, '_socketio', None)
    with app.app_context():
        db.create_all()
        for i in range(1, 6):
            user = User(username=f'p{i}', email=f'p{i}@example.test', phone=f'+2687600000{i}')
            user.set_password('test-only')
            db.session.add(user)
            db.session.flush()
            db.session.add(Player(user_id=user.id, real_balance=50))
        db.session.commit()
        yield app


def login(client, user_id):
    with client.session_transaction() as state:
        state['user_id'] = user_id


def create(client, fee, **options):
    login(client, 1)
    return client.post('/api/tournaments/create', json={'entry_fee': fee, **options})


@pytest.mark.parametrize('fee,places', [(2, [5, 2]), (5, [10, 5.2, 1.2, 0.6]), (10, [20, 10.4, 2.4, 1.2])])
def test_real_wallet_bracket_and_prizes_once(paid_app, fee, places):
    client = paid_app.test_client()
    assert create(client, 3).status_code == 400
    assert Transaction.query.count() == 0
    response = create(client, fee)
    assert response.status_code == 200, response.json
    data = response.json['tournament']
    tournament_id = data['id']
    assert [row['amount'] for row in data['prize_preview']['placements']] == places
    assert client.post(f'/api/tournaments/{tournament_id}/generate-bracket').status_code == 400
    # A config change after registration must not affect posted or awarded prizes.
    paid_app.config['TOURNAMENT_PRIZE_SCHEDULES'] = build_prize_schedules({
        'TOURNAMENT_E2_PLACE_PCTS': '60,27.5', 'TOURNAMENT_E5_E10_PLACE_PCTS': '45,31,6,3',
    })
    for user_id in (2, 3, 4):
        login(client, user_id)
        response = client.post(f'/api/tournaments/{tournament_id}/join')
        assert response.status_code == 200, response.json
    tournament = db.session.get(Tournament, tournament_id)
    assert tournament.status == 'in_progress'
    platform = {2: 1, 5: 3, 10: 6}[fee]
    assert tournament.prize_platform_amount == platform
    assert bool(TournamentBracket.query.filter_by(round_name='Third-Place').first()) == (fee != 2)

    def play(round_name):
        matches = TournamentMatch.query.join(TournamentBracket, TournamentMatch.bracket_id == TournamentBracket.id).filter(
            TournamentBracket.round_name == round_name,
        ).order_by(TournamentMatch.id).all()
        for match in matches:
            _, error = controller.record_tournament_match_result(match.id, match.player1_id, match.player2_id)
            assert error is None
        return matches

    play('Semi-Final')
    if fee == 2:
        paid_app.config['REAL_MONEY_ENABLED'] = False
    play('Final')
    if fee == 2:
        assert tournament.status == 'in_progress'
        assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 0
        paid_app.config['REAL_MONEY_ENABLED'] = True
        controller.process_scheduled_events()
    else:
        assert tournament.status == 'in_progress'
        third_match, = play('Third-Place')
        fourth, = TournamentPrizePool.query.filter_by(placement=4).all()
        assert fourth.user_id == third_match.loser_id
    assert tournament.status == 'completed'
    controller._finalize_tournament(tournament)
    db.session.commit()
    paid = Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).all()
    assert sorted(tx.amount for tx in paid) == sorted(places)
    overview = client.get(f'/api/tournaments/{tournament_id}/overview').json
    assert [p['amount'] for p in overview['podium']] == places
    assert get_tournament_detail(tournament_id)['prize_platform_amount'] == platform
    for row in overview['podium']:
        wallet = Player.query.filter_by(user_id=row['user_id']).one()
        assert wallet.real_balance == pytest.approx(50 - fee + row['amount'])
    message = TournamentBroadcast.query.filter_by(event_type='results').one().message_body
    assert ('4th:' in message) == (fee != 2)
    assert 'Platform' not in message


def test_paid_switches_and_legacy_tournaments(paid_app):
    client = paid_app.test_client()
    paid_app.config['CASH_PRIZES_ENABLED'] = False
    assert create(client, 2).status_code == 403
    assert Transaction.query.count() == 0
    paid_app.config['TOURNAMENT_PRIZE_SCHEDULES_ENABLED'] = False
    created = create(client, 2).json['tournament']
    assert created['entry_fee'] == 10
    assert [row['amount'] for row in created['prize_preview']['placements']] == [20, 5, 2.4]
    assert db.session.get(Tournament, created['id']).prize_schedule is None


def test_tournament_templates_render_paid_prize_controls(paid_app):
    with paid_app.test_request_context():
        page = render_template('tournaments.html', is_admin=True)
        waiting = render_template('tournament_waiting_room.html', tournament_code='test-code',
                                  tournament_id=1, is_admin=True, current_user_id=1)
        bracket = render_template('tournament_bracket.html', tournament_code='test-code',
                                  tournament_id=1, current_user_id=1)
    assert '<select id="paidEntryFee">' in page
    assert 'id="prize-4th"' in waiting
    assert 'id="fourth-place-medal"' in bracket


def test_underfilled_deadline_refunds_cleared_and_late_gateway_payments_once(paid_app):
    client = paid_app.test_client()
    tournament_id = create(client, 5).json['tournament']['id']
    tournament = db.session.get(Tournament, tournament_id)
    assert Player.query.filter_by(user_id=1).one().real_balance == 45
    player = Player.query.filter_by(user_id=2).one()
    pending = TournamentParticipant(tournament_id=tournament.id, user_id=2, status='pending',
                                    payment_status='pending', payment_method='wallet')
    tx = Transaction(player_id=player.id, tournament_id=tournament.id, amount=5, balance_type='real',
                     transaction_type=TX_ENTRY_FEE, status='pending', currency='SZL',
                     payment_environment='LIVE', external_ref_id='pending-prize-ref',
                     gateway_transaction_id='gateway-prize-ref')
    db.session.add_all([pending, tx])
    tournament.schedule.scheduled_start_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    controller.process_scheduled_events()
    controller.process_scheduled_events()
    assert tournament.status == 'cancelled'
    assert tournament.prize_pool_amount == 0
    assert Player.query.filter_by(user_id=1).one().real_balance == 50
    assert pending.payment_status == 'pending'

    callback = PaymentConfirmation(
        gateway_transaction_id='gateway-prize-ref', external_ref_id='pending-prize-ref',
        status='completed', amount=Decimal('5'), currency='SZL', environment='LIVE',
    )
    result = reconcile_payment_callback(callback)
    assert (result.outcome, result.reason) == ('accepted', 'settled_refunded_to_wallet')
    assert reconcile_payment_callback(callback).outcome == 'duplicate'
    assert pending.payment_status == 'refunded'
    assert player.real_balance == 55
    assert Transaction.query.filter_by(transaction_type=TX_REFUND).count() == 2


def test_migration_grandfathers_existing_rows_and_is_restart_safe():
    migration = import_module('schema_migrations.versions.20261201_tournament_prize_schedules')
    with sa.create_engine('sqlite://').begin() as connection:
        connection.execute(sa.text('CREATE TABLE tournaments (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text('INSERT INTO tournaments (id) VALUES (1)'))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        assert connection.execute(sa.text(
            'SELECT prize_schedule, prize_platform_amount FROM tournaments WHERE id = 1'
        )).one() == (None, None)
