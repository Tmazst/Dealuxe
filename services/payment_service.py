"""
MojaPOS Payment Gateway Service

Integrates the uMshova Deluxe platform with the MojaPOS payment gateway
(mojapos.com). Provides:
  - Tournament entry fee initiation
  - Prize payout initiation
  - Wallet topup initiation
  - HMAC-SHA256 signature generation/verification
  - Callback verification (idempotent)

Configuration values are read from the Flask app config (see
`config.PaymentConfig`). In mock mode (`MOJAPOS_MOCK_MODE=true`) the service
returns a synthetic success without calling the real gateway, so the rest of
the system can be developed/tested locally against a sandbox path. Live
credentials and customer payloads must never appear in source code or logs.

"""
import hmac
import hashlib
import re

import requests

from flask import current_app


# MojaPOS resource path appended to `MOJAPOS_API_URL` to initiate a payment.
# Full URL used at runtime: `{MOJAPOS_API_URL}{PAYMENT_INITIATE_ENDPOINT}`.
# Per the MojaPOS docs curl this should resolve to the documented initiate URL.
PAYMENT_INITIATE_ENDPOINT = '/payments/pay' #Please do not change this endpoint without approval. the api is always ; https://mojapos.com/api/payments/pay for initiating payment


class MojaPOSError(Exception):
    """Raised when the MojaPOS gateway returns an error we cannot handle."""


class MojaPOSService:
    """Integration with the MojaPOS payment gateway."""

    def __init__(self, app=None):
        if app is not None:
            self.init_app(app)

    def init_app(self, app):
        """Allow the service to be initialised with a Flask app context."""
        app.extensions = getattr(app, 'extensions', {})
        app.extensions['mojapos_service'] = self

    # -----------------------------
    # CONFIG HELPERS
    # -----------------------------

    @property
    def _mock_mode(self):
        # REAL by default -- mock only when explicitly enabled. This ensures a
        # server that cannot read .env never silently falls back to mock.
        return bool(current_app.config.get('MOJAPOS_MOCK_MODE', False))

    def _config(self, key, default=None):
        return current_app.config.get(key, default)

    # -----------------------------
    # SIGNATURE HELPERS
    # -----------------------------

    def verify_callback_signature(self, raw_body, provided_signature):
        """Verify the platform signature over exactly the received body bytes."""
        secret = self._config('MOJAPOS_WEBHOOK_SECRET') or ''
        match = re.fullmatch(r'sha256=([0-9a-fA-F]{64})', provided_signature or '')
        if not secret.strip() or match is None:
            return False
        expected = hmac.digest(secret.encode('utf-8'), raw_body, hashlib.sha256)
        return hmac.compare_digest(expected, bytes.fromhex(match.group(1)))

    # -----------------------------
    # LOW-LEVEL HTTP
    # -----------------------------

    def _make_request(self, endpoint, method='POST', data=None):
        """Perform an authenticated request without logging secrets or PII."""
        api_url = self._config('MOJAPOS_API_URL', 'https://sandbox.mojapos.com/v1')
        api_key = self._config('MOJAPOS_API_KEY', '')
        url = f"{api_url}{endpoint}"
        headers = {
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {api_key}',
            # 'X-Merchant-ID': merchant_id,
            # 'User-Agent': 'Dealuxe/2.0',
        }

        print(f"[PAYMENT] MojaPOS request method={method} endpoint={endpoint}")

        try:
            if method == 'POST':
                response = requests.post(url, json=data, headers=headers, timeout=10)
            elif method == 'GET':
                response = requests.get(url, headers=headers, timeout=10, allow_redirects=False)
                if 300 <= response.status_code < 400:
                    return None
            else:
                return None

            response.raise_for_status()
            return response.json()
        except requests.exceptions.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 'unknown'
            print(f"[PAYMENT] MojaPOS API error: HTTP {status}")
            return None
        except requests.exceptions.RequestException as exc:
            print(f"[PAYMENT] MojaPOS API error: {type(exc).__name__}")
            return None

    # -----------------------------
    # ENTRY FEE PAYMENT
    # -----------------------------

    def initiate_tournament_entry_payment(self, external_ref_id, user_id,
                                          amount, phone_number, tournament_code, txn=None):
        """
        Initiate a payment for a tournament entry fee.

        ``external_ref_id`` is the strong per-transaction reference generated
        by the caller (``Transaction.external_ref_id``). It is sent as
        ``metadata.externalId`` and echoed back in the callback so the server can
        map the result back to the correct transaction. ``txn`` is the optional
        pending Transaction row whose status is advanced when the gateway accepts
        the payment.

        Returns a dict with ``success`` plus the gateway transaction id
        (``transactionId``) or an error message on failure.
        """
        if self._mock_mode:
            return {
                'success': True,
                'external_transaction_id': f"mock_entry_{external_ref_id}",
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'amount': float(amount),
                'mock': True,
            }

        payload = {
            "provider": "MTN_MOMO", 
            'amount': float(amount),
            'currency': 'SZL',
            "phoneNumber": phone_number,
            'metadata': {
                "externalId": external_ref_id,
                "payerMessage": f"Tournament Entry Fee Payment for Tournament {tournament_code}",
                "payeeNote": "Dealuxe Payment" 
            },
        }

        response = self._make_request(PAYMENT_INITIATE_ENDPOINT, data=payload)
        # A successful initiate returns HTTP 2xx with a `transactionId` and
        # status "PENDING" (MTN MoMo USSD push -- there is NO hosted payment_url).
        if response and response.get('transactionId'):
            if txn is not None and txn.status != 'completed':
                txn.status = 'pending'
            return {
                'success': True,
                'external_transaction_id': response.get('transactionId'),
                'provider_reference': response.get('providerReference'),
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'amount': float(amount),
                'status': response.get('status'),
            }
        return {
            'success': False,
            'error': (response or {}).get('message', 'API call failed'),
        }

    # -----------------------------
    # PRIZE WITHDRAWAL
    # -----------------------------

    def initiate_prize_withdrawal(self, withdrawal_request_id, user_id,
                                  amount, mobile_number, tournament_id):
        """Hold cash-outs until there is a verified disbursement integration."""
        return {'success': False, 'error': 'Cash withdrawals are paused'}

    # -----------------------------
    # WALLET TOPUP
    # -----------------------------

    def initiate_wallet_topup(self, external_ref_id, user_id, amount, phone_number, txn=None):
        """Initiate a player loading funds into their wallet.

        ``external_ref_id`` is the strong per-transaction reference generated by
        the caller (``Transaction.external_ref_id``). It is sent as
        ``metadata.externalId`` and echoed back in the callback so the server can
        map the result back to the correct transaction idempotently. ``txn`` is
        the optional pending Transaction row whose status is advanced when the
        gateway accepts the payment.
        """
        if self._mock_mode:
            return {
                'success': True,
                'external_transaction_id': f"mock_topup_{external_ref_id}",
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'mock': True,
            }

        payload = {
            "provider": "MTN_MOMO",
            'amount': float(amount),
            'currency': 'SZL',
            "phoneNumber": phone_number,
            'metadata': {
                "externalId": external_ref_id,
                "payerMessage": f"Topup Wallet for User {user_id}",
                "payeeNote": "Dealuxe Topup Payment"
            },
        }

        response = self._make_request(PAYMENT_INITIATE_ENDPOINT, data=payload)
        if response and response.get('transactionId'):
            if txn is not None and txn.status != 'completed':
                txn.status = 'pending'
            return {
                'success': True,
                'external_transaction_id': response.get('transactionId'),
                'provider_reference': response.get('providerReference'),
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'status': response.get('status'),
            }
        return {
            'success': False,
            'error': (response or {}).get('message', 'Failed to initiate topup'),
        }

    # -----------------------------
    # VERSION 3 PLAN PASSES
    # -----------------------------

    def initiate_plan_purchase(self, external_ref_id, user_id, amount,
                               phone_number, plan_code, txn=None):
        """Initiate a non-renewing pricing-plan payment."""
        if self._mock_mode:
            return {
                'success': True,
                'external_transaction_id': f'mock_plan_{external_ref_id}',
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'mock': True,
            }
        payload = {
            'provider': 'MTN_MOMO',
            'amount': float(amount),
            'currency': 'SZL',
            'phoneNumber': phone_number,
            'metadata': {
                'externalId': external_ref_id,
                'payerMessage': f'uMshova {plan_code} plan pass',
                'payeeNote': 'uMshova plan payment',
            },
        }
        response = self._make_request(PAYMENT_INITIATE_ENDPOINT, data=payload)
        if response and response.get('transactionId'):
            if txn is not None and txn.status != 'completed':
                txn.status = 'pending'
            return {
                'success': True,
                'external_transaction_id': response.get('transactionId'),
                'provider_reference': response.get('providerReference'),
                'external_payment_id': external_ref_id,
                'payment_url': None,
                'status': response.get('status'),
            }
        return {
            'success': False,
            'error': (response or {}).get('message', 'Plan payment initiation failed'),
        }

    # -----------------------------
    # STATUS LOOKUP
    # -----------------------------

    def get_transaction_status(self, external_transaction_id):
        """Return the provider's status record without discarding matching fields."""
        if self._mock_mode or not self._config('MOJAPOS_API_KEY'):
            return None
        if not (self._config('MOJAPOS_API_URL') or '').startswith('https://'):
            return None
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,255}', external_transaction_id):
            return None
        return self._make_request(
            f'/payments/status/{external_transaction_id}',
            method='GET',
        )


# Singleton instance (initialised lazily against the app config).
payment_service = MojaPOSService()
