"""
Tests for the user account area: dedicated account page, profile editing,
KYC / ID photo uploads, protected file serving, and wallet top-up controls.
"""
import io
import os
import re
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

os.environ['ENV'] = 'development'

from app import app
from database import db, User, Player, Transaction, TX_PROMOTIONAL_CREDIT, TX_WALLET_TOPUP, get_player_by_user_id
from database import GameRoom, Tournament, TournamentMatch, TournamentParticipant, WalletWithdrawal
from services.contact_validator import ContactValidationError, ContactValidator
from services.real_money_eligibility import cash_eligibility_issue


class TestUserAccount(unittest.TestCase):
    def setUp(self):
        options = patch.dict(app.config, REAL_MONEY_ENABLED=False, MOJAPOS_MOCK_MODE=True)
        options.start()
        self.addCleanup(options.stop)
        app.config['TESTING'] = True
        app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
        app.config['WTF_CSRF_ENABLED'] = False  # form POST tests don't carry CSRF tokens
        self._tmp_uploads = tempfile.mkdtemp()
        app.config['UPLOAD_FOLDER'] = self._tmp_uploads
        self.app_context = app.app_context()
        self.app_context.push()
        db.drop_all()
        db.create_all()

        self.user = User(username='alice', email='alice@test.com', phone='+26876000000',
                         date_of_birth=date(1990, 1, 1), id_number='TEST-ID-ALICE')
        self.user.set_password('pw')
        db.session.add(self.user)
        db.session.flush()
        db.session.add(Player(user_id=self.user.id, real_balance=50.0, fake_balance=10.0))

        self.other = User(username='bob', email='bob@test.com', phone='+26877000000')
        self.other.set_password('pw')
        db.session.add(self.other)
        db.session.flush()
        db.session.add(Player(user_id=self.other.id, real_balance=0.0))
        db.session.commit()

        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.app_context.pop()
        shutil.rmtree(self._tmp_uploads, ignore_errors=True)

    def _login(self, user):
        self.client.post('/api/auth/logout')
        return self.client.post('/api/auth/login', json={'username': user.username, 'password': 'pw'})

    def test_admin_real_wallet_deposit_queues_private_whatsapp(self):
        from unittest.mock import patch
        from database import WalletAdjustment, WalletNotification

        self.user.is_super_admin = True
        self.other.country = 'Eswatini'
        db.session.commit()
        self._login(self.user)
        with patch.dict(app.config, OPENWA_WALLET_NOTIFICATIONS_ENABLED=True, REAL_MONEY_ENABLED=True):
            response = self.client.post(f'/api/admin/wallets/{self.other.id}/adjust', json={
                'balance_type': 'real', 'delta': 25.50,
                'reason': 'Promotional challenge prize', 'notify_real_deposit': True,
            })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertTrue(response.get_json()['wallet']['wallet_notification_queued'])
        self.assertEqual(get_player_by_user_id(self.other.id).real_balance, 25.50)
        notification = WalletNotification.query.one()
        self.assertEqual(notification.wallet_adjustment_id, WalletAdjustment.query.one().id)
        self.assertEqual(notification.recipient_chat_id, '26877000000@c.us')
        self.assertIn('E25.50', notification.message_body)
        self.assertIn('real wallet', notification.message_body)
        self.assertEqual(notification.status, 'pending')

    @staticmethod
    def _png_file(name='id.png'):
        return (io.BytesIO(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00'
            b'\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
        ), name)

    # -------------------------
    # Account page
    # -------------------------

    def test_account_page_requires_login(self):
        r = self.client.get('/account')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/login', r.headers.get('Location', ''))

    def test_account_page_renders_for_logged_in_user(self):
        self._login(self.user)
        r = self.client.get('/account')
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'My Account', r.data)
        self.assertIn(b'+26876000000', r.data)
        self.assertNotIn(b'id="topup-identity-warning"', r.data)
        self.assertNotIn(b'id="withdrawal-identity-warning"', r.data)

    def test_age_eligibility_starts_on_the_eighteenth_birthday(self):
        self.user.date_of_birth = date(2008, 12, 16)
        self.assertEqual(cash_eligibility_issue(self.user, today=date(2026, 12, 15)).code, 'underage')
        self.assertIsNone(cash_eligibility_issue(self.user, today=date(2026, 12, 16)))
        self.user.date_of_birth = None
        issue = cash_eligibility_issue(self.user, today=date(2026, 12, 16))
        self.assertEqual((issue.code, issue.profile_field), ('identity_required', 'date_of_birth'))

    def test_cash_wizard_warnings_and_server_restrictions(self):
        self._login(self.user)
        with patch.dict(app.config, REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
                        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE',
                        WALLET_TOPUP_DAILY_LIMIT=50, WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT=25), patch(
                            'services.payment_service.payment_service._make_request',
                        ) as gateway:
            for id_number, born, code, message in (
                ('   ', date(1990, 1, 1), 'identity_required', 'Update your ID or passport number'),
                ('TEST-ID-ALICE', None, 'identity_required', 'Update your date of birth'),
                ('TEST-ID-ALICE', date(2020, 1, 1), 'underage', 'You must be 18 or older'),
            ):
                with self.subTest(message=message):
                    self.user.id_number = id_number
                    self.user.date_of_birth = born
                    db.session.commit()
                    page = self.client.get('/account')
                    self.assertLess(page.data.index(b'id="topup-identity-warning"'),
                                    page.data.index(b'id="walletTopupForm"'))
                    self.assertLess(page.data.index(b'id="withdrawal-identity-warning"'),
                                    page.data.index(b'id="openWithdrawalDialog"'))
                    self.assertIn(b'Daily top-ups are limited to E50 per 24 hours.', page.data)
                    self.assertIn(b'A lower E25 limit applies', page.data)
                    self.assertIn(message.encode(), page.data)

                    topup = self.client.post('/account/topup', json={'amount': 10})
                    self.assertEqual(topup.status_code, 400)
                    self.assertEqual(topup.json['cash_issue']['code'], code)
                    legacy = self.client.post('/player/deposit', json={'amount': 10})
                    self.assertEqual(legacy.status_code, 400)
                    self.assertIn(message, legacy.json['error'])

                    status = self.client.get('/account/withdraw/status').json
                    self.assertEqual(status['cash_issue']['code'], code)
                    self.assertEqual(status['real_balance'], 'E50.00')
                    self.assertEqual(status['withdrawable_cents'], 0)
                    withdrawal = self.client.post('/account/withdraw', data={
                        'amount': '10', 'csrf_token': self._csrf_token(page), 'request_token': 'f' * 32,
                    }, follow_redirects=True)
                    self.assertIn(message.encode(), withdrawal.data)

            gateway.assert_not_called()
        self.assertEqual(WalletWithdrawal.query.count(), 0)
        self.assertEqual(Transaction.query.filter_by(transaction_type=TX_WALLET_TOPUP).count(), 0)
        self.assertEqual(self.user.player.real_balance, 50)

    def test_direct_withdrawal_link_opens_the_modal_without_submitting(self):
        response = self.client.get('/account/withdraw')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/login?next=/account/withdraw')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')

        self._login(self.user)
        response = self.client.get('/account/withdraw')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/account?withdraw=open#wallet-withdrawal')
        self.assertIn(b'id="withdrawalDialog"', self.client.get('/account').data)
        self.assertNotIn(b'data-auto-open="true"', self.client.get('/account').data)
        direct = self.client.get('/account/withdraw', follow_redirects=True)
        self.assertEqual(direct.status_code, 200)
        self.assertIn(b'data-auto-open="true"', direct.data)
        self.assertEqual(WalletWithdrawal.query.count(), 0)

    def _seed_paid_wallet_match(self):
        player = self.user.player
        now = datetime.utcnow()
        tournament = Tournament(
            creator_id=self.other.id, tournament_code='PAID-TEST', tournament_name='Paid fixture', tournament_type='standard',
            status='in_progress', max_players=4, entry_fee=20,
        )
        db.session.add(tournament)
        db.session.flush()
        started = now - timedelta(minutes=10)
        room = GameRoom(
            room_code='WDR-TEST', game_id='test-withdrawal-game',
            player1_id=self.user.id, player2_id=self.other.id,
            tournament_id=tournament.id, is_tournament_game=True, status='in_progress',
            started_at=started,
        )
        db.session.add(room)
        db.session.flush()
        match = TournamentMatch(
            tournament_id=tournament.id, bracket_id=1, game_room_id=room.id,
            player1_id=self.user.id, player2_id=self.other.id, status='in_progress',
            started_at=started,
        )
        db.session.add_all([
            match,
            TournamentParticipant(
                tournament_id=tournament.id, user_id=self.user.id, paid_amount=20,
                payment_method='wallet', payment_status='completed',
            ),
            Transaction(
                player_id=player.id, transaction_type=TX_WALLET_TOPUP, amount=100, status='completed',
                gateway_transaction_id='live-test-100', payment_environment='LIVE',
                balance_type='real', balance_before=0, balance_after=100,
                created_at=now - timedelta(minutes=30), reconciled_at=now - timedelta(minutes=29),
            ),
            Transaction(
                player_id=player.id, transaction_type='entry_fee', amount=20, status='completed',
                tournament_id=tournament.id, balance_type='real', balance_before=100,
                balance_after=80, created_at=now - timedelta(minutes=20),
            ),
        ])
        player.real_balance = 80
        db.session.commit()
        return match, room

    @staticmethod
    def _csrf_token(response):
        return re.search(rb'name="csrf_token" value="([^"]+)"', response.data).group(1).decode()

    def test_withdrawal_uses_played_deposits_and_keeps_new_topups_locked(self):
        match, room = self._seed_paid_wallet_match()
        self._login(self.user)
        response = self.client.get('/account')
        self.assertIn(b'Request a withdrawal', response.data)
        self.assertIn('08:00–17:00 SAST'.encode(), response.data)
        self.assertEqual(self.client.get('/account/withdraw/status').json['withdrawable_cents'], 0)
        forfeit_time = datetime.utcnow() - timedelta(minutes=4)
        match.completed_at = room.completed_at = forfeit_time
        match.status = room.status = 'completed'
        match.win_type = 'no_show'
        match.winner_id = room.winner_id = self.other.id
        match.loser_id = self.user.id
        db.session.commit()
        self.assertEqual(self.client.get('/account/withdraw/status').json['withdrawable_cents'], 0)
        match.win_type = 'normal'
        db.session.commit()
        self.assertEqual(self.client.get('/account/withdraw/status').json['withdrawable_cents'], 8000)

        with app.app_context():
            player = get_player_by_user_id(self.user.id)
            player.real_balance = 140
            db.session.add_all([
                Transaction(
                    player_id=player.id, transaction_type='prize_award', amount=50, status='completed',
                    tournament_id=match.tournament_id, balance_type='real', balance_before=80,
                    balance_after=130, created_at=datetime.utcnow() - timedelta(minutes=2),
                ),
                Transaction(
                    player_id=player.id, transaction_type=TX_WALLET_TOPUP, amount=10, status='completed',
                    gateway_transaction_id='live-new-10', payment_environment='LIVE',
                    balance_type='real', balance_before=130, balance_after=140,
                    created_at=datetime.utcnow() - timedelta(minutes=1),
                ),
            ])
            db.session.commit()
        balance = self.client.get('/account/withdraw/status')
        self.assertEqual(balance.json['real_balance'], 'E140.00')
        self.assertEqual(balance.json['withdrawable_cents'], 13000)
        self.assertEqual(balance.headers['Cache-Control'], 'no-store')

    def test_refunded_entry_does_not_unlock_a_deposit(self):
        match, room = self._seed_paid_wallet_match()
        participant = TournamentParticipant.query.filter_by(
            user_id=self.user.id, tournament_id=match.tournament_id,
        ).one()
        participant.payment_status = 'refunded'
        player = self.user.player
        player.real_balance = 100
        db.session.add(Transaction(
            player_id=player.id, transaction_type='refund', amount=20, status='completed',
            tournament_id=match.tournament_id, balance_type='real',
            balance_before=80, balance_after=100,
        ))
        db.session.commit()
        self._login(self.user)
        balance = self.client.get('/account/withdraw/status').json
        self.assertEqual(balance['real_balance'], 'E100.00')
        self.assertEqual(balance['withdrawable_cents'], 0)

    def test_withdrawal_request_is_reserved_once_reviewed_and_declined(self):
        match, room = self._seed_paid_wallet_match()
        match.completed_at = room.completed_at = datetime.utcnow() - timedelta(minutes=1)
        match.status = room.status = 'completed'
        match.win_type = 'normal'
        match.winner_id = room.winner_id = self.other.id
        match.loser_id = self.user.id
        self.other.is_super_admin = True
        db.session.commit()
        self.assertEqual(self.client.post('/account/withdraw').status_code, 302)
        self._login(self.user)
        self.assertEqual(self.client.post('/account/withdraw', data={}).status_code, 400)
        page = self.client.get('/account')
        csrf = self._csrf_token(page)
        token = re.search(rb'name="request_token" value="([a-f0-9]+)"', page.data).group(1).decode()
        form = {'amount': '30.25', 'request_token': token, 'csrf_token': csrf}
        with patch('services.payment_service.MojaPOSService._make_request', side_effect=AssertionError('No live payout')):
            overdraw = self.client.post('/account/withdraw', data={**form, 'amount': '80.01'}, follow_redirects=True)
            self.assertIn(b'exceeds your balance eligible', overdraw.data)
            for _ in range(2):
                result = self.client.post('/account/withdraw', data=form, follow_redirects=True)
                self.assertIn(b'Withdrawal #1 recorded', result.data)

        withdrawal = WalletWithdrawal.query.one()
        self.assertEqual(withdrawal.amount_cents, 3025)
        self.assertEqual(withdrawal.transaction.amount, -30.25)
        self.assertEqual(withdrawal.mobile_number, '26876000000')
        self.assertEqual(self.client.get('/account/withdraw/status').json['withdrawable_cents'], 4975)
        self.assertEqual(self.client.get('/api/admin/withdrawals').status_code, 403)
        action_url = f'/api/admin/withdrawals/{withdrawal.id}/review'
        self._login(self.other)
        # A real request gets a fresh app context. This fixture keeps one open
        # across requests, so avoid reusing the previous user's cached token.
        with app.app_context():
            queue = self.client.get('/api/admin/withdrawals')
        self.assertIn(b'E30.25', queue.data)
        self.assertIn(b'alice', queue.data)
        self.assertNotIn(b'26876000000', queue.data)
        admin_form = {'csrf_token': self._csrf_token(queue)}
        self.assertEqual(self.client.post(action_url, data={**admin_form, 'decision': 'review'}).status_code, 303)
        self.assertEqual(db.session.get(WalletWithdrawal, withdrawal.id).status, 'awaiting_payout')
        for _ in range(2):
            self.assertEqual(self.client.post(action_url, data={
                **admin_form, 'decision': 'reject', 'reason': 'Destination could not be verified',
            }).status_code, 303)
        self.assertEqual(Transaction.query.filter_by(transaction_type='withdrawal_release').count(), 1)
        self.assertEqual(self.user.player.real_balance, 80)
        self._login(self.user)
        self.assertEqual(self.client.get('/account/withdraw/status').json['withdrawable_cents'], 8000)
        history = self.client.get('/account')
        self.assertIn(b'Declined', history.data)
        self.assertIn(b'Destination could not be verified', history.data)

    def test_existing_player_claims_50_credits_once_for_30_days(self):
        self._login(self.user)
        self.assertIn(b'Claim 50 credits', self.client.get('/account').data)
        response = self.client.post('/account/claim-credits', follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'50 credits added', response.data)
        player = get_player_by_user_id(self.user.id)
        self.assertEqual(player.promotional_credit_balance, 50.0)
        self.assertGreater(player.promotional_credit_expires_at - datetime.utcnow(), timedelta(days=29))
        self.assertLessEqual(player.promotional_credit_expires_at - datetime.utcnow(), timedelta(days=30))
        claim = Transaction.query.filter_by(external_ref_id=f'account-promo-50:user:{self.user.id}').one()
        self.assertEqual(claim.amount, 50.0)
        self.assertEqual(claim.balance_before, 0.0)
        self.assertEqual(claim.balance_after, 50.0)
        self.assertNotIn(b'Claim 50 credits</button>', response.data)

        again = self.client.post('/account/claim-credits', follow_redirects=True)
        self.assertIn(b'already claimed', again.data)
        self.assertEqual(player.promotional_credit_balance, 50.0)
        self.assertEqual(Transaction.query.filter_by(external_ref_id=claim.external_ref_id).count(), 1)

    def test_new_signup_award_blocks_account_claim_even_when_spent(self):
        player = get_player_by_user_id(self.other.id)
        db.session.add(Transaction(
            player_id=player.id, transaction_type=TX_PROMOTIONAL_CREDIT,
            amount=50.0, balance_type='promotional', balance_before=0.0,
            balance_after=50.0, description='Version 3 registration promotional credit',
        ))
        db.session.commit()
        self._login(self.other)
        self.assertNotIn(b'Claim 50 credits</button>', self.client.get('/account').data)
        response = self.client.post('/account/claim-credits', follow_redirects=True)
        self.assertIn(b'already received the 50-credit signup award', response.data)
        self.assertEqual(player.promotional_credit_balance, 0.0)

    def test_account_claim_adds_to_unexpired_legacy_credits(self):
        player = get_player_by_user_id(self.user.id)
        player.promotional_credit_expires_at = datetime.utcnow() + timedelta(days=5)
        db.session.commit()
        self._login(self.user)

        self.client.post('/account/claim-credits')

        self.assertEqual(player.promotional_credit_balance, 60.0)
        claim = Transaction.query.filter_by(external_ref_id=f'account-promo-50:user:{self.user.id}').one()
        self.assertEqual(claim.balance_before, 10.0)
        self.assertEqual(claim.balance_after, 60.0)
        self.assertGreater(player.promotional_credit_expires_at - datetime.utcnow(), timedelta(days=29))

    def test_credit_claim_requires_login(self):
        response = self.client.post('/account/claim-credits')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login', response.headers['Location'])

    def test_account_page_populates_hybrid_profile_choices_when_enabled(self):
        original = {
            key: app.config.get(key)
            for key in ('HYBRID_ENABLED', 'HYBRID_PROFILE_ENABLED')
        }
        try:
            app.config.update(
                HYBRID_ENABLED=True,
                HYBRID_PROFILE_ENABLED=True,
            )
            self._login(self.user)
            response = self.client.get('/account')
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'Hybrid Discovery', response.data)
            self.assertIn(b'Selling products', response.data)
            self.assertIn(b'Looking to buy', response.data)
            self.assertIn(b'data-intent="selling"', response.data)
            self.assertIn(b'id="hybridCaptionPreview"', response.data)
        finally:
            app.config.update(original)

    def test_account_api_returns_profile_and_kyc(self):
        self._login(self.user)
        r = self.client.get('/account/api')
        self.assertEqual(r.status_code, 200)
        account = r.get_json()['account']
        self.assertEqual(account['username'], 'alice')
        self.assertEqual(account['kyc_status'], 'not_submitted')
        self.assertEqual(account['player']['real_balance'], 50.0)

    # -------------------------
    # Profile editing
    # -------------------------

    def test_profile_update(self):
        self._login(self.user)
        r = self.client.post('/account/profile', data={
            'full_name': 'Alice Mamba',
            'phone': '+26876123456',
            'mobile_money_number': '+268 78-123-456',
            'match_chat': 'off',
            'country': 'Eswatini',
            'address': 'Mbabane, Eswatini',
            'date_of_birth': '1990-01-01',
            'id_number': 'ESW123456',
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        db.session.refresh(self.user)
        self.assertEqual(self.user.full_name, 'Alice Mamba')
        self.assertEqual(self.user.phone, '+26876123456')
        self.assertEqual(self.user.mobile_money_number, '+26878123456')
        self.assertFalse(self.user.match_chat_enabled)
        self.assertEqual(self.user.country, 'Eswatini')
        self.assertEqual(self.user.address, 'Mbabane, Eswatini')
        self.assertEqual(self.user.id_number, 'ESW123456')
        self.assertIsNotNone(self.user.date_of_birth)

    def test_mobile_money_number_can_be_cleared_and_rejects_invalid_input(self):
        self.user.mobile_money_number = '+26878123456'
        db.session.commit()
        self._login(self.user)
        self.client.post('/account/profile', data={'mobile_money_number': 'invalid'})
        db.session.refresh(self.user)
        self.assertEqual(self.user.mobile_money_number, '+26878123456')
        self.client.post('/account/profile', data={'mobile_money_number': ''})
        db.session.refresh(self.user)
        self.assertIsNone(self.user.mobile_money_number)
        self.assertEqual(self.user.id_number, 'TEST-ID-ALICE')
        self.assertEqual(self.user.date_of_birth, date(1990, 1, 1))

    def test_profile_update_rejects_phone_already_in_use(self):
        self._login(self.user)
        r = self.client.post('/account/profile', data={
            'full_name': 'Alice',
            'phone': '+26877000000',  # belongs to bob
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        db.session.refresh(self.user)
        self.assertEqual(self.user.phone, '+26876000000')  # unchanged

    # -------------------------
    # KYC / ID uploads
    # -------------------------

    def test_kyc_and_id_upload_sets_pending_review(self):
        self._login(self.user)
        r = self.client.post('/account/kyc', data={
            'kyc_document': self._png_file('bill.png'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        db.session.refresh(self.user)
        self.assertIsNotNone(self.user.kyc_document_path)

        r = self.client.post('/account/id-photo', data={
            'id_photo': self._png_file('front.png'),
            'id_photo_back': self._png_file('back.png'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        db.session.refresh(self.user)
        self.assertIsNotNone(self.user.id_photo_path)
        self.assertIsNotNone(self.user.id_photo_back_path)
        self.assertEqual(self.user.kyc_status, 'pending_review')

    def test_upload_rejects_disallowed_extension(self):
        self._login(self.user)
        r = self.client.post('/account/id-photo', data={
            'id_photo': (io.BytesIO(b'not an image'), 'evil.txt'),
            'id_photo_back': self._png_file('back.png'),
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        db.session.refresh(self.user)
        self.assertIsNone(self.user.id_photo_path)
        self.assertIsNone(self.user.id_photo_back_path)

    def test_uploads_route_is_owner_only(self):
        self._login(self.user)
        self.client.post('/account/kyc', data={
            'kyc_document': self._png_file('bill.png'),
        }, content_type='multipart/form-data')
        db.session.refresh(self.user)
        path = self.user.kyc_document_path
        self.assertIsNotNone(path)

        # owner can fetch the file
        r = self.client.get('/account/uploads/' + path)
        self.assertEqual(r.status_code, 200)

        # another logged-in user is forbidden
        self._login(self.other)
        r = self.client.get('/account/uploads/' + path)
        self.assertEqual(r.status_code, 403)

        # anonymous is redirected to login
        self.client.post('/api/auth/logout')
        r = self.client.get('/account/uploads/' + path)
        self.assertEqual(r.status_code, 302)

    # -------------------------
    # Wallet topup (mock mode)
    # -------------------------

    def test_wallet_topup_status_tracks_settlement_for_owner_only(self):
        player = get_player_by_user_id(self.user.id)
        ref = 'topup-status-test-reference'
        payment = Transaction(
            player_id=player.id, transaction_type=TX_WALLET_TOPUP,
            external_ref_id=ref, status='processing', amount=1.0,
            balance_type='real', payment_environment='LIVE',
        )
        db.session.add(payment)
        db.session.commit()
        url = f'/account/topup/status?reference={ref}'
        self.assertEqual(self.client.get(url).status_code, 401)
        self._login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertIsNone(self.client.get('/account/topup/status').json['payment'])

        self._login(self.user)
        with patch.dict(app.config, REAL_MONEY_ENABLED=True):
            self.assertIn(f'data-pending-reference="{ref}"', self.client.get('/account').text)
        pending = self.client.get('/account/topup/status')
        self.assertEqual(pending.headers['Cache-Control'], 'no-store')
        self.assertEqual(pending.json['payment']['status'], 'pending')
        self.assertEqual(pending.json['payment']['balance'], '50.00')

        payment.status = 'completed'
        player.real_balance = 51.0
        db.session.commit()
        completed = self.client.get(url).json['payment']
        self.assertEqual((completed['status'], completed['balance']), ('completed', '51.00'))
        self.assertIsNone(self.client.get('/account/topup/status').json['payment'])

    def test_mtn_momo_number_normalizes_common_eswatini_formats(self):
        normalize = ContactValidator.normalize_eswatini_mtn_momo_phone
        for value in ('76123456', '076123456', '26876123456', '00268 76-123-456', '+268 (76) 123 456'):
            with self.subTest(value=value):
                self.assertEqual(normalize(value), '26876123456')
        self.assertEqual(normalize('78 123 456'), '26878123456')
        for value in ('+27761234567', '+2687612345', '761234567', '7612abc6', '79123456'):
            with self.subTest(value=value), self.assertRaises(ContactValidationError):
                normalize(value)

    def test_wallet_topup_rejects_bad_saved_number_then_sends_normalized_number(self):
        self.user.mobile_money_number = '+27761234567'
        db.session.commit()
        self._login(self.user)
        with patch.dict(app.config, REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
                        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE'), patch(
                            'services.payment_service.payment_service._make_request',
                            return_value={'transactionId': 'gateway-topup-test', 'status': 'PENDING'},
                        ) as gateway:
            response = self.client.post('/account/topup', json={'amount': 1})
            self.assertEqual(response.status_code, 400)
            self.assertIn('Eswatini MTN MoMo number', response.json['error'])
            gateway.assert_not_called()
            self.assertEqual(Transaction.query.filter_by(transaction_type=TX_WALLET_TOPUP).count(), 0)

            self.user.mobile_money_number = '00268 (78) 123-456'
            db.session.commit()
            response = self.client.post('/account/topup', json={'amount': 1})
            self.assertEqual(response.status_code, 200, response.json)
            gateway.assert_called_once()
            self.assertEqual(gateway.call_args.kwargs['data']['phoneNumber'], '26878123456')

    def test_wallet_topup_cannot_credit_real_balance_in_mock_mode(self):
        self._login(self.user)
        before = get_player_by_user_id(self.user.id).real_balance
        with patch.dict(app.config, REAL_MONEY_ENABLED=True):
            for route in ('/account/topup', '/player/deposit'):
                response = self.client.post(route, json={'amount': 25})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(get_player_by_user_id(self.user.id).real_balance, before)

    def test_wallet_topup_rejects_invalid_amount(self):
        self._login(self.user)
        with patch.dict(app.config, REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
                        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE'):
            for amount in (-5, 'NaN', 'Infinity', '2.001', True):
                r = self.client.post('/account/topup', json={'amount': amount})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.get_json()['error'], 'Invalid amount')

    def test_topup_cap_is_enforced_before_gateway_initiation(self):
        player = get_player_by_user_id(self.user.id)
        player.real_balance = 1.0
        now = datetime.utcnow()
        for amount, status, reconciled_at in (
            (24, 'completed', now - timedelta(hours=2)),
            (20, 'completed', now - timedelta(hours=25)),
            (10, 'failed', now - timedelta(hours=1)),
        ):
            db.session.add(Transaction(
                player_id=player.id, transaction_type=TX_WALLET_TOPUP,
                balance_type='real', amount=amount, status=status,
                payment_environment='LIVE', reconciled_at=reconciled_at,
            ))
        db.session.commit()
        self._login(self.user)
        with patch.dict(app.config, REAL_MONEY_ENABLED=True, MOJAPOS_MOCK_MODE=False,
                        MOJAPOS_EXPECTED_ENVIRONMENT='LIVE',
                        WALLET_TOPUP_DAILY_LIMIT=50, WALLET_TOPUP_UNVERIFIED_DAILY_LIMIT=25), patch(
                            'services.payment_service.payment_service._make_request',
                        ) as gateway:
            for status, limit, remaining in (
                ('not_submitted', 25, 1), ('rejected', 25, 1),
                ('pending_review', 50, 26), ('verified', 50, 26),
            ):
                with self.subTest(status=status):
                    self.user.kyc_status = status
                    db.session.commit()
                    response = self.client.post('/account/topup', json={'amount': remaining + .01})
                    self.assertEqual(response.status_code, 400)
                    message = response.json['error']
                    self.assertIn(f'your E{limit} limit over 24 hours', message)
                    self.assertIn('E25 without a current KYC submission and E50', message)
                    self.assertIn('topped up E24.00 in the last 24 hours', message)
                    self.assertIn(f'remaining top-up allowance is E{remaining:.2f}', message)
            gateway.assert_not_called()
            self.assertEqual(Transaction.query.filter_by(transaction_type=TX_WALLET_TOPUP).count(), 3)

            self.user.kyc_status = 'pending_review'
            db.session.commit()
            gateway.return_value = {'transactionId': 'gateway-exact-cap', 'status': 'PENDING'}
            response = self.client.post('/account/topup', json={'amount': 26})
            self.assertEqual(response.status_code, 200, response.json)
            gateway.assert_called_once()
            self.assertEqual(player.real_balance, 1.0)

    def test_payment_callback_is_unavailable_during_pause(self):
        response = self.client.post('/api/payment/callback', json={})
        self.assertEqual(response.status_code, 503)

    def test_me_endpoint_exposes_new_fields(self):
        self._login(self.user)
        r = self.client.get('/api/auth/me')
        self.assertEqual(r.status_code, 200)
        user = r.get_json()['user']
        self.assertEqual(user['kyc_status'], 'not_submitted')
        self.assertIn('country', user)
        self.assertIn('id_number', user)


if __name__ == '__main__':
    unittest.main()
