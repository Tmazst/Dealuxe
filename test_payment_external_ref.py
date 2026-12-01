"""
Tests for the strong external payment reference (Transaction.external_ref_id).

Verifies:
  - Wallet top-up initiation generates + persists a strong UUID reference
    and sends it to the gateway as `reference` / metadata.external_ref_id
    (never the small internal integer id).
  - The payment callback maps back to the transaction via external_ref_id.
  - Legacy callbacks carrying only an integer transaction id fail closed.
"""
import hmac
import json
import os
import unittest
import uuid
from unittest.mock import patch

os.environ['ENV'] = 'development'

from app import app
from database import (
    db,
    User,
    Player,
    Transaction,
    TX_ENTRY_FEE,
    create_tournament_record,
    add_tournament_participant,
    get_player_by_user_id,
)
from services.payment_service import payment_service
from controllers.tournament_controller import _charge_tournament_entry
from user.service import initiate_topup


class TestPaymentExternalRef(unittest.TestCase):
    def setUp(self):
        options = patch.dict(app.config, REAL_MONEY_ENABLED=True, PILOT_MODE=False)
        options.start()
        self.addCleanup(options.stop)
        app.config['TESTING'] = True
        app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
        app.config['MOJAPOS_MOCK_MODE'] = False  # boolean False (string 'false' is truthy)
        app.config['MOJAPOS_WEBHOOK_SECRET'] = 'test-secret'
        app.config['MOJAPOS_VERIFY_WEBHOOK_SIGNATURE'] = True  # exercise the full verification path
        app.config['MOJAPOS_EXPECTED_ENVIRONMENT'] = 'LIVE'
        app.config['MOJAPOS_EXPECTED_CURRENCY'] = 'SZL'
        app.config['MOJAPOS_WEBHOOK_RECONCILIATION_MODE'] = 'monitor'
        app.config['MOJAPOS_WEBHOOK_MAX_BYTES'] = 32768
        self.app_context = app.app_context()
        self.app_context.push()
        db.drop_all()
        db.create_all()

        self.user = User(username='payer', email='payer@test.com', phone='+26876000000')
        self.user.set_password('pw')
        db.session.add(self.user)
        db.session.flush()
        db.session.add(Player(user_id=self.user.id, real_balance=100.0))
        db.session.commit()

        self._orig_make_request = payment_service._make_request
        self.client = app.test_client()

    def tearDown(self):
        payment_service._make_request = self._orig_make_request
        db.session.remove()
        db.drop_all()
        self.app_context.pop()

    def _make_tournament(self):
        return create_tournament_record(
            creator_id=self.user.id,
            tournament_type='standard',
            tournament_name='Payment Cup',
            entry_fee=10.0,
            max_players=4,
            is_auto_lock=False,
        )

    # -------------------------
    # Initiation
    # -------------------------

    def test_charge_wallet_covers_fee_debits_locally_no_gateway(self):
        player = get_player_by_user_id(self.user.id)
        player.real_balance = 50.0
        db.session.commit()

        with patch.object(payment_service, '_make_request') as gateway:
            tournament = self._make_tournament()
            paid, charge_result = _charge_tournament_entry(self.user.id, tournament, 'real')

        self.assertTrue(paid)
        self.assertEqual(charge_result['payment_method'], 'wallet')
        gateway.assert_not_called()
        self.assertEqual(player.real_balance, 40.0)
        tx = Transaction.query.filter_by(tournament_id=tournament.id, transaction_type=TX_ENTRY_FEE).one()
        self.assertEqual((tx.balance_type, tx.status, tx.amount), ('real', 'completed', 10.0))
        self.assertIsNone(tx.gateway_transaction_id)

    def test_charge_insufficient_balance_leaves_wallet_and_gateway_untouched(self):
        player = get_player_by_user_id(self.user.id)
        player.real_balance = 5.0
        player.grant_promotional_credits(31)

        with patch.object(payment_service, '_make_request') as gateway:
            tournament = self._make_tournament()
            paid, charge_result = _charge_tournament_entry(self.user.id, tournament, 'real')

        self.assertFalse(paid)
        self.assertEqual(charge_result['code'], 'insufficient_real_wallet')
        gateway.assert_not_called()
        self.assertEqual((player.real_balance, player.promotional_credit_balance), (5.0, 31.0))
        self.assertEqual(Transaction.query.filter_by(tournament_id=tournament.id, transaction_type=TX_ENTRY_FEE).count(), 0)

    # -------------------------
    # Callback mapping
    # -------------------------

    def _post_callback(self, payload):
        raw_body = json.dumps(payload, indent=2).encode('utf-8') + b'\n'
        signature = hmac.digest(
            app.config['MOJAPOS_WEBHOOK_SECRET'].encode(), raw_body, 'sha256'
        ).hex()
        return self.client.post(
            '/api/payment/callback',
            data=raw_body,
            content_type='application/json',
            headers={'X-Platform-Signature': 'sha256=' + signature},
        )

    def _callback_payload(self, ref, gateway, amount, *, event='payment.success',
                          environment='LIVE', currency='SZL'):
        success = event == 'payment.success'
        return {
            'id': f'callback-{gateway}',
            'event': event,
            'environment': environment,
            'data': {
                'transactionId': gateway,
                'status': 'COMPLETED' if success else 'FAILED',
                'amount': f'{amount:.2f}',
                'currency': currency,
                'providerResponse': {
                    'externalId': ref,
                    'amount': f'{amount:.2f}',
                    'currency': currency,
                    'status': 'SUCCESSFUL' if success else 'FAILED',
                },
            },
        }

    def test_legacy_entry_callback_maps_by_external_ref_id_and_refunds_to_wallet(self):
        tournament = self._make_tournament()
        participant = add_tournament_participant(
            tournament.id, self.user.id, payment_status='pending', payment_method='wallet'
        )
        participant.status = 'pending'

        ref = uuid.uuid4().hex[:12]
        tx = Transaction(
            player_id=self.user.player.id,
            transaction_type=TX_ENTRY_FEE,
            amount=10.0,
            balance_type='real',
            balance_before=100.0,
            balance_after=100.0,
            tournament_id=tournament.id,
            external_ref_id=ref,
            gateway_transaction_id='mojapos_txn_abc',
            currency='SZL',
            payment_environment='LIVE',
            status='pending',
            description='Tournament entry #1 (pending)',
        )
        db.session.add(tx)
        db.session.commit()

        payload = self._callback_payload(ref, 'mojapos_txn_abc', 10.0)
        r = self._post_callback(payload)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['status'], 'received')

        db.session.refresh(participant)
        self.assertEqual(participant.status, 'withdrawn')
        self.assertEqual(participant.payment_status, 'refunded')
        self.assertEqual(participant.external_payment_id, ref)
        self.assertEqual(get_player_by_user_id(self.user.id).real_balance, 110.0)

        db.session.refresh(tx)
        self.assertEqual(tx.gateway_transaction_id, 'mojapos_txn_abc')
        self.assertEqual(tx.status, 'completed')
        self.assertEqual(tx.reconciliation_code, 'settled_refunded_to_wallet')

    def test_entry_callback_legacy_integer_id_fails_closed(self):
        """Unsigned legacy routing fields can no longer authorize a payment."""
        tournament = self._make_tournament()
        participant = add_tournament_participant(
            tournament.id, self.user.id, payment_status='pending', payment_method='wallet'
        )
        participant.status = 'pending'

        tx = Transaction(
            player_id=self.user.player.id,
            transaction_type=TX_ENTRY_FEE,
            amount=10.0,
            balance_type='real',
            balance_before=100.0,
            balance_after=100.0,
            tournament_id=tournament.id,
            description='Tournament entry #1 (pending)',
        )
        db.session.add(tx)
        db.session.commit()

        payload = {
            'transactionId': 'mojapos_txn_legacy',
            'status': 'COMPLETED',
            'amount': 10.0,
            'metadata': {
                'transaction_type': 'tournament_entry',
                'transaction_id': str(tx.id),
                'user_id': str(self.user.id),
                'tournament_code': tournament.tournament_code,
            },
        }
        r = self._post_callback(payload)
        self.assertEqual(r.status_code, 400)

        db.session.refresh(participant)
        self.assertEqual(participant.status, 'pending')
        self.assertEqual(participant.payment_status, 'pending')

    def test_callback_rejects_bad_signature(self):
        tournament = self._make_tournament()
        payload = self._callback_payload(
            uuid.uuid4().hex, 'mojapos_txn_x', 10.0
        )
        r = self.client.post(
            '/api/payment/callback',
            json=payload,
            headers={'X-Platform-Signature': 'sha256=' + '0' * 64},
        )
        self.assertEqual(r.status_code, 401)



    # -------------------------
    # Wallet topup (real gateway path)
    # -------------------------

    def test_wallet_topup_real_mode_creates_pending_txn_and_sends_ref(self):
        captured = {}

        def fake_make_request(endpoint, method='POST', data=None):
            captured['endpoint'] = endpoint
            captured['data'] = data
            return {
                'status': 'PENDING',
                'transactionId': 'mojapos_topup_txn',
                'providerReference': 'b0b88df5-1bdb-40c9-9e9d-89db811ba00a',
            }

        payment_service._make_request = fake_make_request

        result = initiate_topup(self.user, 25.0)

        self.assertTrue(result['success'])
        self.assertNotIn('external_transaction_id', result)
        self.assertIsNone(result['payment_url'])  # MTN MoMo USSD push - no hosted page
        ref = result['reference']
        tx = Transaction.query.filter_by(external_ref_id=ref).first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.transaction_type, 'wallet_topup')
        self.assertEqual(tx.amount, 25.0)
        self.assertEqual(tx.status, 'pending')

        payload = captured['data']
        self.assertEqual(captured['endpoint'], '/payments/pay')
        self.assertEqual(payload['metadata']['externalId'], ref)
        self.assertNotIn('reference', payload)
        self.assertNotIn('user_id', payload['metadata'])

        db.session.refresh(tx)
        self.assertEqual(tx.description, 'mojapos_topup_txn')
        self.assertEqual(tx.gateway_transaction_id, 'mojapos_topup_txn')

        duplicate_attempt = initiate_topup(self.user, 25.0)
        self.assertFalse(duplicate_attempt['success'])
        self.assertIn('awaits confirmation', duplicate_attempt['error'])

        # The wallet must NOT be credited until the gateway callback confirms.
        player = get_player_by_user_id(self.user.id)
        self.assertEqual(player.real_balance, 100.0)

    def test_wallet_topup_callback_credits_once_and_is_idempotent(self):
        ref = uuid.uuid4().hex[:12]
        tx = Transaction(
            player_id=self.user.player.id,
            transaction_type='wallet_topup',
            amount=25.0,
            balance_type='real',
            balance_before=100.0,
            balance_after=100.0,
            external_ref_id=ref,
            gateway_transaction_id='mojapos_topup_abc',
            currency='SZL',
            payment_environment='LIVE',
            status='pending',
            description='Wallet top-up (pending)',
        )
        db.session.add(tx)
        db.session.commit()

        # Real payload only echoes metadata.externalId -- no user_id.
        payload = self._callback_payload(ref, 'mojapos_topup_abc', 25.0)

        # First callback credits the wallet and completes the transaction.
        r1 = self._post_callback(payload)
        self.assertEqual(r1.status_code, 200)
        player = get_player_by_user_id(self.user.id)
        self.assertEqual(player.real_balance, 125.0)
        db.session.refresh(tx)
        self.assertEqual(tx.status, 'completed')

        # Duplicate callback must NOT credit again (top-level idempotency by
        # gateway transaction_id, then per-transaction status guard).
        r2 = self._post_callback(payload)
        self.assertEqual(r2.status_code, 200)
        player2 = get_player_by_user_id(self.user.id)
        self.assertEqual(player2.real_balance, 125.0)

    def test_real_mojapos_enveloped_callback_topup(self):
        """Replays the exact captured live MojaPOS webhook (enveloped, no metadata)."""
        ref = uuid.uuid4().hex[:12]
        tx = Transaction(
            player_id=self.user.player.id,
            transaction_type='wallet_topup',
            amount=1.0,
            balance_type='real',
            balance_before=100.0,
            balance_after=100.0,
            external_ref_id=ref,
            gateway_transaction_id='d744e19b-90b9-435b-a13e-cc7bfb360cd1',
            currency='SZL',
            payment_environment='LIVE',
            status='pending',
            description='Wallet top-up (pending)',
        )
        db.session.add(tx)
        db.session.commit()

        payload = {
            'id': '87b92361-5b8e-4342-9d31-169f68d2e3ba',
            'event': 'payment.success',
            'created_at': '2026-08-21T15:00:09.882Z',
            'environment': 'LIVE',
            'data': {
                'transactionId': 'd744e19b-90b9-435b-a13e-cc7bfb360cd1',
                'reference': None,
                'status': 'COMPLETED',
                'amount': '1.00',
                'currency': 'SZL',
                'providerReference': '7eb94442-806a-4c8d-a417-9232365ef2f1',
                'providerResponse': {
                    'externalId': ref,
                    'amount': '1',
                    'currency': 'SZL',
                    'payer': {'partyIdType': 'MSISDN', 'partyId': '26876412255'},
                    'payerMessage': 'Topup Wallet for User 1',
                    'payeeNote': 'Dealuxe Topup Payment',
                    'status': 'SUCCESSFUL',
                },
                'updatedVia': 'polling',
            },
        }
        r = self._post_callback(payload)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['status'], 'received')

        # Wallet credited exactly once (string amount coerced to float).
        player = get_player_by_user_id(self.user.id)
        self.assertEqual(player.real_balance, 101.0)

        db.session.refresh(tx)
        self.assertEqual(tx.status, 'completed')
        self.assertEqual(
            tx.gateway_transaction_id,
            'd744e19b-90b9-435b-a13e-cc7bfb360cd1',
        )

        # Duplicate replay (same transactionId) must NOT credit again.
        r2 = self._post_callback(payload)
        self.assertEqual(r2.status_code, 200)
        player2 = get_player_by_user_id(self.user.id)
        self.assertEqual(player2.real_balance, 101.0)

    def test_wallet_topup_callback_unknown_ref_does_not_credit(self):
        payload = self._callback_payload(
            uuid.uuid4().hex, 'mojapos_topup_unknown', 25.0
        )
        r = self._post_callback(payload)
        self.assertEqual(r.status_code, 200)
        player = get_player_by_user_id(self.user.id)
        self.assertEqual(player.real_balance, 100.0)


if __name__ == '__main__':
    unittest.main()

