"""Read-only wallet totals and dated balances reported by MojaPOS."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from flask import current_app
from sqlalchemy import and_, case, cast, func, or_, select
from sqlalchemy.orm import joinedload

from database import GatewayBalanceSnapshot, Player, Transaction, TX_WALLET_TOPUP, User, db
from user.service import PENDING_TOPUP_STATUSES


SAST = timezone(timedelta(hours=2))
WALLETS_PER_PAGE = 25


def merchant_scope():
    merchant_id = (current_app.config.get('MOJAPOS_MERCHANT_ID') or '').strip()
    environment = current_app.config.get('MOJAPOS_EXPECTED_ENVIRONMENT')
    if 0 < len(merchant_id) <= 120 and environment in {'LIVE', 'SANDBOX'}:
        return {'merchant_id': merchant_id, 'environment': environment}
    return None


def wallet_overview(requested_page):
    """Return one page of positive real-wallet balances and the total across all pages."""
    # The legacy wallets use floats. Round each wallet to cents before summing,
    # and keep negative records from offsetting positive player balances.
    cents = cast(func.round(Player.real_balance * 100), db.BigInteger)
    total, wallet_count, negative_count = db.session.execute(select(
        func.coalesce(func.sum(case((cents > 0, cents), else_=0)), 0),
        func.count(case((cents > 0, 1))),
        func.count(case((cents < 0, 1))),
    )).one()
    page_count = max(1, (wallet_count + WALLETS_PER_PAGE - 1) // WALLETS_PER_PAGE)
    page = max(1, min(requested_page, page_count))
    wallets = db.session.execute(
        select(User.username, Player.id.label('wallet_id'), cents.label('balance_cents'))
        .select_from(Player)
        .outerjoin(User, User.id == Player.user_id)
        .where(cents > 0)
        .order_by(func.lower(User.username), Player.id)
        .offset((page - 1) * WALLETS_PER_PAGE)
        .limit(WALLETS_PER_PAGE)
    ).all()
    return {
        'total_cents': int(total),
        'wallet_count': wallet_count,
        'negative_count': negative_count,
        'rows': wallets,
        'page': page,
        'page_count': page_count,
    }


def live_topup_summary():
    """Report gross top-ups from Dealuxe's existing live transaction records."""
    completed = and_(
        Transaction.status == 'completed',
        Transaction.gateway_transaction_id.is_not(None),
        Transaction.gateway_transaction_id != '',
    )
    pending = Transaction.status.in_(PENDING_TOPUP_STATUSES)
    cents = cast(func.round(Transaction.amount * 100), db.BigInteger)
    completed_cents, completed_count, pending_cents, pending_count = db.session.execute(
        select(
            func.coalesce(func.sum(case((completed, cents), else_=0)), 0),
            func.count(case((completed, 1))),
            func.coalesce(func.sum(case((pending, cents), else_=0)), 0),
            func.count(case((pending, 1))),
        ).where(
            Transaction.transaction_type == TX_WALLET_TOPUP,
            Transaction.balance_type == 'real',
            Transaction.payment_environment == 'LIVE',
            Transaction.currency == 'SZL',
            Transaction.amount > 0,
            or_(completed, pending),
        )
    ).one()
    return {
        'completed_cents': int(completed_cents),
        'completed_count': completed_count,
        'pending_cents': int(pending_cents),
        'pending_count': pending_count,
    }


def merchant_snapshots(scope):
    if scope is None:
        return []
    return (
        GatewayBalanceSnapshot.query.filter_by(**scope)
        .options(joinedload(GatewayBalanceSnapshot.recorder))
        .order_by(GatewayBalanceSnapshot.as_of.desc(), GatewayBalanceSnapshot.id.desc())
        .limit(20).all()
    )


def _parse_cents(value, label, *, optional=False, allow_negative=False):
    value = value.strip()
    if optional and not value:
        return None
    sign = '-?' if allow_negative else ''
    if not re.fullmatch(sign + r'[0-9]{1,12}(?:\.[0-9]{1,2})?', value):
        raise ValueError(f'Enter a valid SZL amount for {label}, with up to two decimal places.')
    return int(Decimal(value) * 100)


def manual_snapshot(fields, scope, operator_id):
    """Normalize a statement entry to the same fields a future feed will provide."""
    reference = fields.get('statement_reference', '').strip()
    if not reference or len(reference) > 120:
        raise ValueError('Enter a statement reference of 1 to 120 characters.')
    try:
        as_of = datetime.strptime(fields.get('as_of', ''), '%Y-%m-%dT%H:%M')
        as_of = as_of.replace(tzinfo=SAST).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError) as exc:
        raise ValueError('Enter the statement date and time in SAST.') from exc
    if as_of > datetime.utcnow():
        raise ValueError('The statement time cannot be in the future.')

    return GatewayBalanceSnapshot(
        **scope,
        statement_reference=reference,
        balance_cents=_parse_cents(fields.get('balance', ''), 'reported balance', allow_negative=True),
        available_cents=_parse_cents(fields.get('available', ''), 'available for payouts', optional=True),
        source='manual',
        as_of=as_of,
        recorded_by=operator_id,
    )


def format_szl(cents):
    return f'E{Decimal(cents) / 100:,.2f}'


def format_sast(value):
    return value.replace(tzinfo=timezone.utc).astimezone(SAST).strftime('%d %b %Y, %H:%M SAST')
