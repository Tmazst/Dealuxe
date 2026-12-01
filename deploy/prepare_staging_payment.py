"""Collect staging-only payment credentials and bootstrap a staging login."""

from getpass import getpass
from pathlib import Path
import re
import sys

from dotenv import dotenv_values, load_dotenv, set_key
from sqlalchemy.engine import make_url


def main():
    if not sys.stdin.isatty():
        raise SystemExit('Run this interactively in your VPS terminal.')

    env_path = Path('.env')
    settings = dotenv_values(env_path)
    url = make_url(settings.get('DEALUXE_DATABASE_URI') or '')
    if (
        settings.get('APP_ENV') != 'staging'
        or settings.get('REAL_MONEY_ENABLED') != 'false'
        or (url.get_backend_name(), url.host, url.database, url.username)
        != ('mysql', '127.0.0.1', 'dealuxestaging', 'dealuxe_staging')
    ):
        raise SystemExit('Expected the isolated MySQL staging database with cash paused.')

    print('Use credentials from the MojaPOS project configured for the staging callback.')
    api_key = getpass('Staging project LIVE API key: ').strip()
    signing_secret = getpass('Staging project webhook Signing Secret: ').strip()
    if not api_key or not signing_secret or any('${' in value for value in (api_key, signing_secret)):
        raise SystemExit('Both secrets are required and cannot contain dotenv interpolation.')

    load_dotenv(env_path, override=True)
    from database import User
    from super_admin_cli import _make_app, create_super_admin

    app = _make_app()
    with app.app_context():
        has_super_admin = User.query.filter_by(is_super_admin=True).first() is not None
    if not has_super_admin:
        phone = input('Your MTN MoMo number in +268XXXXXXXX format: ').strip()
        if not re.fullmatch(r'\+268\d{8}', phone):
            raise SystemExit('Enter your own Eswatini mobile number in +268XXXXXXXX format.')
        password = getpass('New staging app password for staging-admin: ')
        confirm = getpass('Confirm staging app password: ')
        if password != confirm or len(password) < 12:
            raise SystemExit('Use matching app passwords of at least 12 characters.')
        create_super_admin(
            app, 'staging-admin', 'staging-admin@example.invalid', password, phone=phone,
        )
        print('App login staging-admin created. The staging wallet starts at zero.')

    for key, value in {
        'MOJAPOS_API_URL': 'https://mojapos.com/api',
        'MOJAPOS_API_KEY': api_key,
        'MOJAPOS_WEBHOOK_SECRET': signing_secret,
        'MOJAPOS_EXPECTED_ENVIRONMENT': 'LIVE',
        'MOJAPOS_VERIFY_WEBHOOK_SIGNATURE': 'true',
        'MOJAPOS_MOCK_MODE': 'false',
        'MOJAPOS_CALLBACK_URL': 'https://staging.eswtn.com/api/payment/callback',
    }.items():
        set_key(str(env_path), key, value, quote_mode='always')
    env_path.chmod(0o600)
    print('Staging credentials saved. Real-money mode is still paused.')


if __name__ == '__main__':
    main()
