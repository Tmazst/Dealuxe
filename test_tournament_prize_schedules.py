from datetime import date, datetime, timedelta
from decimal import Decimal
from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import Flask, render_template
import pytest
import sqlalchemy as sa

from admin.service import cancel_tournament, get_tournament_detail
from config import build_pilot_economy_config
from controllers.auth_controller import _complete_registration
from controllers import tournament_controller as controller
from database import (
    FestiveEntryPass, Player, Tournament, TournamentBracket, TournamentMatch, TournamentParticipant,
    TournamentBroadcast, TournamentPrizePool, Transaction, TX_ENTRY_FEE, TX_PRIZE_AWARD,
    TX_PROMOTIONAL_CREDIT, TX_PROMOTIONAL_ENTRY, TX_PROMOTIONAL_ENTRY_REVERSAL, TX_REFUND,
    TX_SPONSORED_ENTRY, TX_WALLET_TOPUP, User, db,
)
from services.festive_entry_pass_service import PAYMENT_METHOD, issue_signup_pass
from services.payment_reconciliation import PaymentConfirmation, reconcile_payment_callback
from services.payment_service import payment_service
from services.tournament_prize_service import build_prize_schedules, calculate_prizes, duel_prize_schedule
from user.service import initiate_topup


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


@pytest.mark.parametrize('fee,winner,platform', [(2, 3.5, 0.5), (5, 8.5, 1.5), (10, 17, 3)])
def test_duel_cash_final_pays_only_winner(paid_app, fee, winner, platform):
    client = paid_app.test_client()
    response = create(client, fee, tournament_type='duel', entry_balance_type='real')
    assert response.status_code == 200, response.json
    tournament_id = response.json['tournament']['id']
    tournament = db.session.get(Tournament, tournament_id)
    assert tournament.max_players == 2
    assert tournament.prize_schedule == duel_prize_schedule(paid_app.config['TOURNAMENT_PRIZE_SCHEDULES'][fee])
    assert response.json['tournament']['prize_preview']['placements'] == [{'placement': 1, 'amount': winner}]
    assert db.session.get(Player, 1).real_balance == 50 - fee
    announcement = TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='created').one().message_body
    assert '2-player bracket' in announcement and '2nd place:' not in announcement

    # Each Duel keeps the fee and platform share advertised at creation.
    paid_app.config['TOURNAMENT_PRIZE_SCHEDULES'] = build_prize_schedules({
        'TOURNAMENT_E2_PLACE_PCTS': '65,25', 'TOURNAMENT_E2_PLATFORM_PCT': '10',
        'TOURNAMENT_E5_E10_PLACE_PCTS': '45,26,6,3', 'TOURNAMENT_E5_E10_PLATFORM_PCT': '20',
    })

    login(client, 2)
    joined = client.post(f'/api/tournaments/{tournament_id}/join')
    assert joined.status_code == 200, joined.json
    assert tournament.status == 'in_progress'
    assert tournament.prize_pool_amount == fee * 2
    assert float(tournament.prize_platform_amount) == platform
    finals = TournamentBracket.query.filter_by(tournament_id=tournament_id, round_name='Final').all()
    assert len(finals) == 1
    assert TournamentBracket.query.filter_by(tournament_id=tournament_id, round_name='Third-Place').count() == 0
    match = TournamentMatch.query.filter_by(bracket_id=finals[0].id).one()
    _, error = controller.record_tournament_match_result(match.id, match.player1_id, match.player2_id)
    assert error is None
    assert tournament.status == 'completed'
    assert tournament.winner_id == match.player1_id and tournament.runner_up_id == match.player2_id
    assert db.session.get(Player, match.player1_id).real_balance == pytest.approx(50 - fee + winner)
    assert db.session.get(Player, match.player2_id).real_balance == pytest.approx(50 - fee)
    prizes = Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_PRIZE_AWARD).all()
    assert len(prizes) == 1 and prizes[0].amount == winner
    result_message = TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='results').one().message_body
    assert 'Runner-up' in result_message and 'E0.00' not in result_message
    _, repeat_error = controller.record_tournament_match_result(match.id, match.player1_id, match.player2_id)
    assert repeat_error == 'Match already completed'
    assert Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_PRIZE_AWARD).count() == 1


def test_duel_rejects_credit_and_paused_cash_and_refunds_unfilled(paid_app):
    client = paid_app.test_client()
    refused = create(client, 2, tournament_type='duel', entry_balance_type='promotional')
    assert refused.status_code == 400 and Tournament.query.count() == 0
    paid_app.config['CASH_PRIZES_ENABLED'] = False
    refused = create(client, 2, tournament_type='duel', entry_balance_type='real')
    assert refused.status_code == 403 and Tournament.query.count() == 0
    paid_app.config['CASH_PRIZES_ENABLED'] = True
    created = create(client, 5, tournament_type='duel', entry_balance_type='real')
    assert created.status_code == 200, created.json
    tournament_id = created.json['tournament']['id']
    tournament = db.session.get(Tournament, tournament_id)
    tournament.schedule.scheduled_start_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    controller.process_scheduled_events()
    assert tournament.status == 'cancelled'
    assert db.session.get(Player, 1).real_balance == 50


def test_duel_never_redeems_a_free_e2_pass(paid_app, monkeypatch):
    monkeypatch.setattr(controller, 'available_pass', lambda *_args, **_kwargs: pytest.fail('A Duel reached the free-pass path'))
    client = paid_app.test_client()
    response = create(client, 2, tournament_type='duel', entry_balance_type='real')
    assert response.status_code == 200, response.json
    assert db.session.get(Player, 1).real_balance == 48


def test_duel_size_migration_keeps_old_rows_and_is_restart_safe():
    migration = import_module('schema_migrations.versions.20261216_duel_tournament')
    with sa.create_engine('sqlite://').begin() as connection:
        connection.execute(sa.text("""CREATE TABLE tournaments (
            id INTEGER PRIMARY KEY, tournament_type VARCHAR(20) NOT NULL,
            max_players INTEGER NOT NULL,
            CONSTRAINT ck_tournaments_max_players_allowed CHECK (
                (tournament_type = 'cup' AND max_players IN (16, 32, 64)) OR
                (tournament_type != 'cup' AND max_players IN (4, 8, 16))
            ))"""))
        connection.execute(sa.text("INSERT INTO tournaments VALUES (1, 'standard', 4)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
        connection.execute(sa.text("INSERT INTO tournaments VALUES (2, 'duel', 2)"))
        with pytest.raises(sa.exc.IntegrityError):
            connection.execute(sa.text("INSERT INTO tournaments VALUES (3, 'standard', 2)"))
        assert connection.execute(sa.text('SELECT COUNT(*) FROM tournaments')).scalar() == 2


@pytest.fixture
def paid_app(monkeypatch):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY='test-only', TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
        REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE', MOJAPOS_EXPECTED_CURRENCY='SZL',
        WALLET_TOPUP_DAILY_LIMIT=50, WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT=25,
        OPENWA_TOURNAMENT_BROADCASTS_ENABLED=True, OPENWA_BROADCAST_GROUP_ID='test-group',
        PUBLIC_APP_URL='https://example.test', SOCKET_TRANSPORTS=['polling'],
    )
    app.config.update(build_pilot_economy_config({
        'TOURNAMENT_PRIZE_SCHEDULES_ENABLED': 'true',
        'PAID_TOURNAMENT_ENTRY_ENABLED': 'true', 'CASH_PRIZES_ENABLED': 'true',
        'CASH_WITHDRAWALS_VERIFIED': 'true',
    }))
    db.init_app(app)
    app.register_blueprint(controller.tournament_bp)
    app.add_url_rule('/service-worker.js', 'pwa_service_worker', lambda: '')
    app.add_url_rule('/live', 'spectator.live_broadcast', lambda: '')
    app.jinja_env.globals['csrf_token'] = lambda: 'test-token'
    app.jinja_env.globals['stylesheet_url'] = lambda name: f'/static/{name}'
    app.jinja_env.globals['static_asset_url'] = app.jinja_env.globals['stylesheet_url']
    monkeypatch.setattr(controller, '_socketio', None)
    with app.app_context():
        db.create_all()
        for i in range(1, 6):
            user = User(username=f'p{i}', email=f'p{i}@example.test', phone=f'+2687600000{i}',
                        date_of_birth=date(1990, 1, 1), id_number=f'TEST-ID-{i}')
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


def test_paid_create_and_join_require_cash_eligibility(paid_app):
    client = paid_app.test_client()
    host = db.session.get(User, 1)
    host.id_number = None
    db.session.commit()
    blocked_create = create(client, 5)
    assert blocked_create.json['cash_issue']['code'] == 'identity_required'
    assert Tournament.query.count() == 0
    assert host.player.real_balance == 50

    host.id_number = 'TEST-ID-1'
    db.session.commit()
    tournament_id = create(client, 5).json['tournament']['id']
    player = db.session.get(User, 2)
    player.date_of_birth = date(2020, 1, 1)
    db.session.commit()
    login(client, player.id)
    blocked_join = client.post(f'/api/tournaments/{tournament_id}/join', json={'entry_balance_type': 'real'})
    assert blocked_join.json['cash_issue']['code'] == 'underage'
    assert player.player.real_balance == 50
    assert TournamentParticipant.query.filter_by(tournament_id=tournament_id).count() == 1


def test_tournament_creation_retry_returns_original_and_charges_once(paid_app):
    headers = {'Idempotency-Key': 'a' * 32}
    payload = {'entry_fee': 5, 'tournament_name': 'Friday match'}
    client = paid_app.test_client()
    retry_client = paid_app.test_client()
    login(client, 1)
    login(retry_client, 1)

    original = client.post('/api/tournaments/create', json=payload, headers=headers)
    retry = retry_client.post('/api/tournaments/create', json=payload, headers=headers)
    assert original.status_code == retry.status_code == 200
    tournament_id = original.json['tournament']['id']
    assert retry.json['tournament']['id'] == tournament_id
    assert Tournament.query.count() == 1
    assert TournamentParticipant.query.filter_by(tournament_id=tournament_id).count() == 1
    assert Transaction.query.filter_by(transaction_type=TX_ENTRY_FEE).count() == 1
    assert TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='created').count() == 1
    assert db.session.get(Player, 1).real_balance == 45

    # A key belongs to the account that submitted it.
    login(retry_client, 2)
    other_player = retry_client.post('/api/tournaments/create', json=payload, headers=headers)
    assert other_player.status_code == 200
    assert other_player.json['tournament']['id'] != tournament_id
    assert db.session.get(Player, 2).real_balance == 45


def test_festive_popup_is_paused_by_default_and_can_be_reenabled():
    paused = build_pilot_economy_config({'FESTIVE_E2_CAMPAIGN_ENABLED': 'true'})
    enabled = build_pilot_economy_config({
        'FESTIVE_E2_CAMPAIGN_ENABLED': 'true',
        'FESTIVE_E2_POPUP_ENABLED': 'true',
    })

    assert paused['FESTIVE_E2_CAMPAIGN_ENABLED'] is True
    assert paused['FESTIVE_E2_POPUP_ENABLED'] is False
    assert enabled['FESTIVE_E2_POPUP_ENABLED'] is True


def test_guest_sees_festive_offer_on_both_arena_urls_before_withdrawals_are_verified(monkeypatch):
    from app import app

    now = datetime.utcnow()
    flags = build_pilot_economy_config({
        'FESTIVE_E2_CAMPAIGN_ENABLED': 'true',
        'FESTIVE_E2_CAMPAIGN_START_AT': (now - timedelta(days=1)).isoformat(),
        'FESTIVE_E2_CAMPAIGN_END_AT': (now + timedelta(days=1)).isoformat(),
        'PAID_TOURNAMENT_ENTRY_ENABLED': 'true',
        'CASH_PRIZES_ENABLED': 'true',
        'TOURNAMENT_PRIZE_SCHEDULES_ENABLED': 'true',
    })
    for name, value in {**flags, 'REAL_MONEY_ENABLED': True}.items():
        monkeypatch.setitem(app.config, name, value)

    client = app.test_client()
    for path in ('/', '/tournaments'):
        page = client.get(path).get_data(as_text=True)
        assert 'id="festiveOfferCard"' in page
        assert 'id="festiveOfferCta">Claim my free E2 entry</button>' in page
        assert 'id="festiveCampaignDialog"' in page
        assert 'const festivePopupEnabled = false;' in page
        assert 'Win real cash prizes for your uMshova wallet.' not in page

    monkeypatch.setitem(app.config, 'CASH_WITHDRAWALS_VERIFIED', True)
    assert 'Win real cash prizes for your uMshova wallet.' in client.get('/').get_data(as_text=True)
    monkeypatch.setitem(app.config, 'REAL_MONEY_ENABLED', False)
    assert 'id="festiveCampaignDialog"' not in client.get('/').get_data(as_text=True)


def test_verified_signup_keeps_registration_credits_after_claiming_festive_e2_pass(paid_app):
    now = datetime.utcnow()
    paid_app.config.update(
        FESTIVE_E2_CAMPAIGN_ENABLED=True,
        FESTIVE_E2_CAMPAIGN_START_AT=now - timedelta(days=1),
        FESTIVE_E2_CAMPAIGN_END_AT=now + timedelta(days=1),
        FESTIVE_E2_PASS_HOURS=24,
        FESTIVE_E2_PASS_AMOUNT=2.0,
        FESTIVE_E2_FUNDER_USERNAME='p1',
    )

    user, player = _complete_registration(
        username='festive-new-player',
        email='festive-new-player@example.test',
        password='Test-only1!',
    )

    assert player.promotional_credit_balance == 50.0
    credit = Transaction.query.filter_by(
        player_id=player.id,
        transaction_type=TX_PROMOTIONAL_CREDIT,
    ).one()
    assert credit.amount == 50.0
    entry_pass = FestiveEntryPass.query.filter_by(user_id=user.id).one()
    assert entry_pass.amount == 2.0
    assert entry_pass.status == 'available'

    client = paid_app.test_client()
    login(client, user.id)
    response = client.post('/api/tournaments/create', json={'entry_fee': 2})
    assert response.status_code == 402
    assert response.json['cash_issue']['code'] == 'identity_required'
    assert entry_pass.status == 'available'
    user.id_number = 'TEST-ID-NEW'
    user.date_of_birth = date(1990, 1, 1)
    db.session.commit()
    response = client.post('/api/tournaments/create', json={'entry_fee': 2})
    assert response.status_code == 200, response.json
    db.session.refresh(player)
    db.session.refresh(entry_pass)
    assert player.promotional_credit_balance == 50.0
    assert entry_pass.status == 'redeemed'
    participant = TournamentParticipant.query.filter_by(
        tournament_id=response.json['tournament']['id'],
        user_id=user.id,
    ).one()
    assert participant.payment_method == PAYMENT_METHOD


def test_festive_pass_funds_e2_after_campaign_close_and_refunds_root(paid_app):
    paid_app.config.update(
        FESTIVE_E2_CAMPAIGN_ENABLED=True,
        FESTIVE_E2_CAMPAIGN_START_AT=datetime.utcnow() - timedelta(days=1),
        FESTIVE_E2_CAMPAIGN_END_AT=datetime.utcnow() + timedelta(days=1),
        FESTIVE_E2_PASS_HOURS=24,
        FESTIVE_E2_PASS_AMOUNT=2.0,
        FESTIVE_E2_FUNDER_USERNAME='p1',
    )
    issued_at = datetime.utcnow()
    entry_pass = issue_signup_pass(2, now=issued_at)
    assert entry_pass.expires_at == issued_at + timedelta(hours=24)
    db.session.commit()
    paid_app.config['FESTIVE_E2_CAMPAIGN_ENABLED'] = False

    client = paid_app.test_client()
    login(client, 2)
    response = client.post('/api/tournaments/create', json={'entry_fee': 2})
    assert response.status_code == 200, response.json
    tournament_id = response.json['tournament']['id']
    participant = TournamentParticipant.query.filter_by(
        tournament_id=tournament_id, user_id=2,
    ).one()
    assert participant.payment_method == PAYMENT_METHOD
    assert db.session.get(Player, 1).real_balance == 48
    assert db.session.get(Player, 2).real_balance == 50
    assert Transaction.query.filter_by(
        transaction_type=TX_SPONSORED_ENTRY, tournament_id=tournament_id,
    ).one().player_id == 1

    assert controller.cancel_open_funded_tournament(
        db.session.get(Tournament, tournament_id), when_underfilled=True,
    )
    db.session.commit()
    assert db.session.get(Player, 1).real_balance == 50
    assert db.session.get(Player, 2).real_balance == 50
    assert FestiveEntryPass.query.filter_by(user_id=2).one().status == 'available'


def test_cash_and_sponsored_entries_can_rejoin_after_withdrawal(paid_app):
    from database import Dispute, TX_SPONSORED_ENTRY_REFUND
    from admin.service import resolve_dispute

    client = paid_app.test_client()
    tournament_id = create(client, 2).json['tournament']['id']
    tournament = db.session.get(Tournament, tournament_id)
    login(client, 2)
    url = f'/api/tournaments/{tournament_id}/join'
    assert client.post(url).status_code == 200
    participant = TournamentParticipant.query.filter_by(tournament_id=tournament_id, user_id=2).one()
    player = db.session.get(Player, 2)
    assert player.real_balance == 48
    assert controller._withdraw_participant(tournament, participant)[0]
    db.session.commit()
    assert client.post(url).status_code == 200
    assert player.real_balance == 48
    assert controller._withdraw_participant(tournament, participant)[0]
    db.session.commit()
    dispute = Dispute.query.filter_by(user_id=2, status='pending').one()
    resolve_dispute(dispute.id, 1, 'resolved', 'Approved refund')
    assert player.real_balance == 50

    paid_app.config.update(
        FESTIVE_E2_CAMPAIGN_ENABLED=True,
        FESTIVE_E2_CAMPAIGN_START_AT=datetime.utcnow() - timedelta(days=1),
        FESTIVE_E2_CAMPAIGN_END_AT=datetime.utcnow() + timedelta(days=1),
        FESTIVE_E2_PASS_HOURS=24, FESTIVE_E2_PASS_AMOUNT=2.0, FESTIVE_E2_FUNDER_USERNAME='p1',
    )
    assert issue_signup_pass(2)
    db.session.commit()
    for _ in range(2):
        response = client.post(url)
        assert response.status_code == 200, response.json
        assert participant.payment_method == PAYMENT_METHOD
        assert player.real_balance == 50
        assert controller._withdraw_participant(tournament, participant)[0]
        db.session.commit()
    assert Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_SPONSORED_ENTRY).count() == 2
    assert Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_SPONSORED_ENTRY_REFUND).count() == 2


@pytest.mark.parametrize('fee,places,first_round,paused', [
    (2, [5, 2], 'Final', True),
    (5, [10, 5.2, 1.2, 0.6], 'Final', False),
    (5, [10, 5.2, 1.2, 0.6], 'Third-Place', False),
    (10, [20, 10.4, 2.4, 1.2], 'Third-Place', True),
])
def test_real_wallet_bracket_and_prizes_once(paid_app, fee, places, first_round, paused):
    client = paid_app.test_client()
    assert create(client, 3).status_code == 400
    assert Transaction.query.count() == 0
    response = create(client, fee)
    assert response.status_code == 200, response.json
    data = response.json['tournament']
    tournament_id = data['id']
    assert [row['amount'] for row in data['prize_preview']['placements']] == places
    announcement = TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='created').one().message_body
    assert f'Entry: E{fee:.2f} per player' in announcement
    assert 'Prizes when all 4 seats fill:' in announcement
    for label, amount in zip(('1st', '2nd', '3rd', '4th'), places):
        assert f'{label} place: E{amount:.2f}' in announcement
    assert ('4th place:' in announcement) == (fee != 2)
    assert '%' not in announcement and 'Platform' not in announcement
    assert 'https://example.test/tournaments#tournaments' in announcement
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
    assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 0
    if paused:
        paid_app.config['REAL_MONEY_ENABLED'] = False
    first_match, = play(first_round)
    if paused:
        assert tournament.status == 'in_progress'
        assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 0
        paid_app.config['REAL_MONEY_ENABLED'] = True
        controller.process_scheduled_events()

    first_places = (1, 2) if first_round == 'Final' else (3, 4)
    early_rows = TournamentPrizePool.query.filter_by(tournament_id=tournament_id, status='awarded').all()
    assert {row.placement for row in early_rows} == set(first_places)
    for row in early_rows:
        assert Player.query.filter_by(user_id=row.user_id).one().real_balance == pytest.approx(
            50 - fee + places[row.placement - 1]
        )
    assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 2
    _, duplicate = controller.record_tournament_match_result(
        first_match.id, first_match.winner_id, first_match.loser_id,
    )
    assert duplicate == 'Match already completed'
    controller.process_scheduled_events()
    assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 2

    if fee != 2:
        assert tournament.status == 'in_progress'
        assert TournamentBroadcast.query.filter_by(event_type='results').count() == 0
        second_match, = play('Third-Place' if first_round == 'Final' else 'Final')
        third_match = second_match if first_round == 'Final' else first_match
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
    assert 'data-type="duel"' in page
    assert page.index('data-type="duel"') < page.index('data-type="standard"')
    assert '<span class="type-new-badge">New</span>' in page
    assert 'Swipe sideways to see all tournament formats.' in page
    assert '<option value="promotional">10 promotional credits</option>' in page
    assert 'id="prize-4th"' in waiting
    assert 'id="entry-fee-value"' in waiting
    assert 'id="fourth-place-medal"' in bracket
    paid_app.config['CASH_PRIZES_ENABLED'] = False
    with paid_app.test_request_context():
        paused_page = render_template('tournaments.html', is_admin=True)
    assert 'data-type="duel"' not in paused_page


def test_credit_tournament_uses_pilot_ledger_with_live_cash_enabled(paid_app, monkeypatch):
    def unexpected_gateway(*args, **kwargs):
        pytest.fail('A credit-only entry reached the payment gateway')

    monkeypatch.setattr(payment_service, '_make_request', unexpected_gateway)
    for player in Player.query.all():
        player.real_balance = 0 if player.user_id == 2 else 50
        player.grant_promotional_credits(30, commit=False)
    db.session.get(User, 2).date_of_birth = date(2020, 1, 1)
    db.session.commit()
    client = paid_app.test_client()
    assert paid_app.config['REAL_MONEY_ENABLED'] and not paid_app.config['PILOT_MODE']
    response = create(client, 2, entry_balance_type='promotional')
    assert response.status_code == 200, response.json
    data = response.json['tournament']
    tournament_id = data['id']
    assert data['entry_fee'] == 10
    assert data['entry_balance_type'] == 'promotional'
    assert data['cash_prizes_enabled'] is False
    assert db.session.get(Tournament, tournament_id).prize_schedule is None
    announcement = TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='created').one().message_body
    assert 'Entry: 10 credits per player' in announcement
    assert '1st place: 20 credits' in announcement
    assert '2nd place: 5 credits' in announcement
    assert '3rd place: 2.4 credits' in announcement
    assert '4th place:' not in announcement and 'E20' not in announcement
    assert Player.query.filter_by(user_id=1).one().promotional_credit_balance == 20
    # Turning off creation does not change how an established tournament settles.
    paid_app.config['PROMOTIONAL_CREDIT_TOURNAMENTS_ENABLED'] = False
    assert create(client, 10, entry_balance_type='promotional').status_code == 403
    for user_id in (2, 3, 4):
        login(client, user_id)
        response = client.post(f'/api/tournaments/{tournament_id}/join', json={'entry_balance_type': 'real'})
        assert response.status_code == 409, response.json
        response = client.post(f'/api/tournaments/{tournament_id}/join', json={'entry_balance_type': 'promotional'})
        assert response.status_code == 200, response.json

    for round_name in ('Semi-Final', 'Final', 'Third-Place'):
        matches = TournamentMatch.query.join(TournamentBracket, TournamentMatch.bracket_id == TournamentBracket.id).filter(
            TournamentMatch.tournament_id == tournament_id, TournamentBracket.round_name == round_name,
        ).all()
        assert matches
        for match in matches:
            controller.record_tournament_match_result(match.id, match.player1_id, match.player2_id)
    tournament = db.session.get(Tournament, tournament_id)
    assert tournament.status == 'completed'
    controller._finalize_tournament(tournament)
    db.session.commit()
    ledger = Transaction.query.filter_by(tournament_id=tournament_id).all()
    assert {tx.balance_type for tx in ledger} == {'promotional'}
    assert sum(tx.transaction_type == TX_PROMOTIONAL_ENTRY for tx in ledger) == 4
    assert sorted(tx.amount for tx in ledger if tx.transaction_type == TX_PROMOTIONAL_CREDIT) == [2.4, 5, 20]
    assert [player.real_balance for player in Player.query.order_by(Player.user_id)] == [50, 0, 50, 50, 50]
    message = TournamentBroadcast.query.filter_by(tournament_id=tournament_id, event_type='results').one().message_body
    assert '20 credits' in message and 'E20' not in message


def test_cash_create_and_join_require_a_funded_real_wallet(paid_app, monkeypatch):
    client = paid_app.test_client()
    host = Player.query.filter_by(user_id=1).one()
    host.real_balance = 0
    host.grant_promotional_credits(31)
    gateway_calls = []

    def request_momo(endpoint, **kwargs):
        gateway_calls.append((endpoint, kwargs['data']))
        return {'status': 'PENDING', 'transactionId': 'wallet-topup-only'}

    monkeypatch.setattr(payment_service, '_make_request', request_momo)
    blocked = create(client, 5)
    assert blocked.status_code == 402 and blocked.json['code'] == 'insufficient_real_wallet'
    assert Tournament.query.count() == TournamentParticipant.query.count() == Transaction.query.count() == 0
    assert not gateway_calls
    assert (host.real_balance, host.promotional_credit_balance) == (0, 31)

    host.real_balance = 5
    db.session.commit()
    tournament_id = create(client, 5).json['tournament']['id']
    assert (host.real_balance, host.promotional_credit_balance) == (0, 31)
    player = Player.query.filter_by(user_id=2).one()
    player.real_balance = 0
    player.grant_promotional_credits(31)
    login(client, 2)
    url = f'/api/tournaments/{tournament_id}/join'
    assert client.post(url, json={'entry_balance_type': 'promotional'}).status_code == 409
    response = client.post(url, json={'entry_balance_type': 'real'})
    assert response.status_code == 402 and response.json['code'] == 'insufficient_real_wallet'
    assert not gateway_calls
    assert (player.real_balance, player.promotional_credit_balance) == (0, 31)
    tournament = db.session.get(Tournament, tournament_id)
    assert tournament.current_player_count == 1 and tournament.prize_pool_amount == 5
    assert TournamentParticipant.query.filter_by(tournament_id=tournament_id, user_id=2).first() is None
    assert Transaction.query.filter_by(player_id=player.id, tournament_id=tournament_id).count() == 0

    topup = initiate_topup(db.session.get(User, 2), 5)
    assert topup['success'] and len(gateway_calls) == 1
    assert gateway_calls[0][1]['metadata']['externalId'] == topup['reference']
    assert Transaction.query.filter_by(external_ref_id=topup['reference']).one().transaction_type == TX_WALLET_TOPUP
    assert client.post(url, json={'entry_balance_type': 'real'}).status_code == 402

    result = reconcile_payment_callback(PaymentConfirmation(
        gateway_transaction_id='wallet-topup-only', external_ref_id=topup['reference'],
        status='completed', amount=Decimal('5'), currency='SZL', environment='LIVE',
    ))
    assert result.outcome == 'accepted'
    assert tournament.current_player_count == 1 and player.real_balance == 5
    assert client.post(url, json={'entry_balance_type': 'real'}).status_code == 200
    assert len(gateway_calls) == 1
    participant = TournamentParticipant.query.filter_by(tournament_id=tournament_id, user_id=2).one()
    assert participant.status == 'registered' and participant.payment_method == 'wallet'
    assert tournament.current_player_count == 2
    assert player.real_balance == 0 and player.promotional_credit_balance == 31


@pytest.mark.parametrize('stored_type,method,ledger', [
    ('legacy', 'promotional_credit', 'promotional'),
    ('real', 'wallet', 'promotional'),
    ('promotional', 'promotional_credit', 'promotional'),
])
def test_conflicting_cash_bracket_is_held_for_review(paid_app, stored_type, method, ledger):
    client = paid_app.test_client()
    tournament_id = create(client, 5).json['tournament']['id']
    tournament = db.session.get(Tournament, tournament_id)
    if stored_type == 'legacy':
        tournament.entry_balance_type = None
        tournament.prize_schedule = None
    else:
        tournament.entry_balance_type = stored_type
    other = Player.query.filter_by(user_id=2).one()
    db.session.add(TournamentParticipant(
        tournament_id=tournament_id, user_id=2, status='registered', payment_status='completed',
        payment_method=method, paid_amount=5,
    ))
    db.session.add(Transaction(
        player_id=other.id, tournament_id=tournament_id, transaction_type=TX_PROMOTIONAL_ENTRY,
        balance_type=ledger, amount=5, status='completed',
    ))
    db.session.commit()
    detail = get_tournament_detail(tournament_id)
    assert detail['entry_balance_type'] == 'real'
    assert detail['entry_funding_conflict'] is True
    assert {row['balance_type'] for row in detail['entry_transactions']} == {'real', 'promotional'}
    assert client.post(f'/api/tournaments/{tournament_id}/generate-bracket').status_code == 409
    login(client, 3)
    response = client.post(f'/api/tournaments/{tournament_id}/join')
    assert response.status_code == 409
    assert 'needs review' in response.json['error']
    assert controller.start_tournament_match_helper(tournament_id, 123, user_id=2)[2] == 409
    tournament.status = 'in_progress'
    tournament.winner_id = 1
    tournament.runner_up_id = 2
    assert controller._maybe_finalize(tournament) is False
    assert Transaction.query.filter_by(transaction_type=TX_PRIZE_AWARD).count() == 0


def test_legacy_momo_entry_returns_to_wallet_before_a_separate_join(paid_app):
    client = paid_app.test_client()
    tournament_id = create(client, 5).json['tournament']['id']
    player = Player.query.filter_by(user_id=2).one()
    player.real_balance = 0
    participant = TournamentParticipant(tournament_id=tournament_id, user_id=2, status='pending',
                                        payment_status='pending', payment_method='wallet')
    entry = Transaction(player_id=player.id, tournament_id=tournament_id, amount=5, balance_type='real',
                        transaction_type=TX_ENTRY_FEE, status='pending', currency='SZL',
                        payment_environment='LIVE', external_ref_id='legacy-momo-entry',
                        gateway_transaction_id='legacy-momo-gateway')
    db.session.add_all([participant, entry])
    db.session.commit()
    login(client, 2)
    url = f'/api/tournaments/{tournament_id}/join'
    assert client.post(url).status_code == 409
    confirmation = PaymentConfirmation(
        gateway_transaction_id='legacy-momo-gateway', external_ref_id=entry.external_ref_id,
        status='completed', amount=Decimal('5'), currency='SZL', environment='LIVE',
    )
    assert reconcile_payment_callback(confirmation).reason == 'settled_refunded_to_wallet'
    assert reconcile_payment_callback(confirmation).outcome == 'duplicate'
    tournament = db.session.get(Tournament, tournament_id)
    assert tournament.current_player_count == 1 and tournament.prize_pool_amount == 5
    assert participant.status == 'withdrawn' and participant.payment_status == 'refunded'
    assert player.real_balance == 5
    assert Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_REFUND).count() == 1
    assert client.post(url).status_code == 200
    assert participant.status == 'registered' and participant.payment_method == 'wallet'
    assert player.real_balance == 0 and tournament.current_player_count == 2
    assert controller._withdraw_participant(tournament, participant)[0]
    controller.approve_withdrawal_refund(participant)
    db.session.commit()
    assert player.real_balance == 5
    assert Transaction.query.filter_by(tournament_id=tournament_id, transaction_type=TX_REFUND).count() == 2


def test_credit_tournament_refund_and_cash_callback_guard(paid_app):
    client = paid_app.test_client()
    assert create(client, 10, entry_balance_type='promotional').status_code == 402
    assert Tournament.query.count() == 0
    assert Transaction.query.count() == 0
    player = Player.query.filter_by(user_id=1).one()
    player.grant_promotional_credits(10)
    tournament_id = create(client, 10, entry_balance_type='promotional').json['tournament']['id']
    assert player.promotional_credit_balance == 0
    pending = Transaction(player_id=player.id, tournament_id=tournament_id, amount=10, balance_type='real',
                          transaction_type=TX_ENTRY_FEE, status='pending', currency='SZL',
                          payment_environment='LIVE', external_ref_id='cash-on-credit-ref',
                          gateway_transaction_id='cash-on-credit-gateway')
    db.session.add(pending)
    db.session.commit()
    result = reconcile_payment_callback(PaymentConfirmation(
        gateway_transaction_id='cash-on-credit-gateway', external_ref_id='cash-on-credit-ref',
        status='completed', amount=Decimal('10'), currency='SZL', environment='LIVE',
    ))
    assert (result.outcome, result.reason) == ('rejected', 'cash_entry_not_allowed')
    cancel_tournament(tournament_id)
    cancel_tournament(tournament_id)
    assert player.promotional_credit_balance == 10
    assert player.real_balance == 50
    assert Transaction.query.filter_by(transaction_type=TX_PROMOTIONAL_ENTRY_REVERSAL).count() == 1
    assert Transaction.query.filter_by(transaction_type=TX_REFUND).count() == 0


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
    funding_migration = import_module('schema_migrations.versions.20261201_tournament_entry_balance')
    with sa.create_engine('sqlite://').begin() as connection:
        connection.execute(sa.text('CREATE TABLE tournaments (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text('INSERT INTO tournaments (id) VALUES (1)'))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            funding_migration.upgrade()
            funding_migration.upgrade()
        assert connection.execute(sa.text(
            'SELECT prize_schedule, prize_platform_amount, entry_balance_type FROM tournaments WHERE id = 1'
        )).one() == (None, None, None)
