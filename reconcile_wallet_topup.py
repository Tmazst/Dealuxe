"""Check or settle a single wallet top-up from the application server."""

import argparse
from pathlib import Path
import sys

from dotenv import load_dotenv
from flask import Flask


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('transaction_id', help='MojaPOS transaction ID')
    parser.add_argument('--environment', required=True, choices=('staging', 'production'))
    parser.add_argument('--apply', action='store_true', help='Credit a verified pending top-up')
    args = parser.parse_args()

    load_dotenv(Path(__file__).with_name('.env'))
    from config import PaymentConfig, build_runtime_security_config
    from database import init_db
    from security import audit_security_event, init_security_scaffold
    from services.payment_reconciliation import reconcile_wallet_topup_by_status

    app = Flask(__name__)
    app.config.update(build_runtime_security_config())
    app.config.from_object(PaymentConfig)
    if app.config['APP_ENV'] != args.environment:
        parser.error('the configured APP_ENV does not match --environment')
    if not app.config['REAL_MONEY_ENABLED'] or app.config['MOJAPOS_MOCK_MODE']:
        parser.error('real payment settlement is unavailable')

    init_db(app)
    init_security_scaffold(app)
    with app.app_context():
        result = reconcile_wallet_topup_by_status(args.transaction_id, apply=args.apply)
        audit_security_event(
            'payment_status_lookup_reconciliation', channel='cli', category='payments',
            endpoint='reconcile_wallet_topup',
            outcome=result.outcome, details={'reason': result.reason, 'apply': args.apply},
        )
    print(f'{result.outcome}: {result.reason}')
    if result.outcome not in {'accepted', 'duplicate', 'verified'}:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
