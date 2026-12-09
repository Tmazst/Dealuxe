"""
Tests for the user account area: dedicated account page, profile editing,
KYC / ID photo uploads, protected file serving, and wallet top-up controls.
"""
import io
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ['ENV'] = 'development'

from app import app
from database import db, User, Player, Transaction, TX_PROMOTIONAL_CREDIT, TX_WALLET_TOPUP, get_player_by_user_id
from services.contact_validator import ContactValidationError, ContactValidator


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

        self.user = User(username='alice', email='alice@test.com', phone='+26876000000')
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
