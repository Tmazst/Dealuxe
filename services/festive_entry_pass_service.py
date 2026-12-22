from datetime import datetime, timedelta

from flask import current_app

from database import (
    db,
    FestiveEntryPass,
    Player,
    User,
    Transaction,
    TX_SPONSORED_ENTRY,
    TX_SPONSORED_ENTRY_REFUND,
    log_transaction,
)


PAYMENT_METHOD = 'root_funded_entry_pass'


def campaign_public_active(now=None):
    now = now or datetime.utcnow()
    config = current_app.config
    return bool(
        config.get('FESTIVE_E2_CAMPAIGN_ENABLED')
        and not config.get('PILOT_MODE')
        and config.get('REAL_MONEY_ENABLED')
        and config.get('PAID_TOURNAMENT_ENTRY_ENABLED')
        and config.get('CASH_PRIZES_ENABLED')
        and config.get('TOURNAMENT_PRIZE_SCHEDULES_ENABLED')
        and config['FESTIVE_E2_CAMPAIGN_START_AT'] <= now
        and now <= config['FESTIVE_E2_CAMPAIGN_END_AT']
    )


def issue_signup_pass(user_id, now=None):
    """Issue once at verified signup; an issued pass outlives campaign close."""
    now = now or datetime.utcnow()
    if not campaign_public_active(now):
        return None
    existing = FestiveEntryPass.query.filter_by(user_id=user_id).first()
    if existing:
        return existing
    entry_pass = FestiveEntryPass(
        user_id=user_id,
        amount=float(current_app.config['FESTIVE_E2_PASS_AMOUNT']),
        issued_at=now,
        expires_at=now + timedelta(hours=current_app.config['FESTIVE_E2_PASS_HOURS']),
    )
    db.session.add(entry_pass)
    db.session.flush()
    return entry_pass


def available_pass(user_id, amount, now=None, *, lock=False):
    now = now or datetime.utcnow()
    query = FestiveEntryPass.query.filter_by(user_id=user_id, status='available')
    if lock:
        query = query.populate_existing().with_for_update()
    entry_pass = query.first()
    if not entry_pass:
        return None
    if entry_pass.expires_at <= now:
        entry_pass.status = 'expired'
        return None
    if round(float(entry_pass.amount), 2) != round(float(amount), 2):
        return None
    return entry_pass


def redeem_signup_pass(user_id, tournament, now=None):
    """Move E2 from the configured root wallet into this player's prize entry."""
    entry_pass = available_pass(user_id, tournament.entry_fee, now, lock=True)
    if not entry_pass:
        return None

    funder_username = current_app.config.get('FESTIVE_E2_FUNDER_USERNAME')
    funder = User.query.filter_by(username=funder_username).first()
    sponsor = (
        Player.query.filter_by(user_id=funder.id).populate_existing().with_for_update().first()
        if funder else None
    )
    if sponsor is None:
        raise ValueError('The festive entry fund is temporarily unavailable')
    amount = float(entry_pass.amount)
    balance_before = float(sponsor.real_balance or 0)
    if balance_before < amount:
        raise ValueError('The festive entry fund is temporarily unavailable')

    sponsor.real_balance = round(balance_before - amount, 2)
    entry_pass.sponsor_player_id = sponsor.id
    entry_pass.status = 'redeemed'
    entry_pass.redeemed_at = now or datetime.utcnow()
    entry_pass.redeemed_tournament_id = tournament.id
    reference = f'festive-entry-pass:{entry_pass.id}:{tournament.id}'
    if Transaction.query.filter_by(external_ref_id=reference).first():
        reference += f':{entry_pass.redeemed_at:%Y%m%d%H%M%S%f}'
    log_transaction(
        player_id=sponsor.id,
        transaction_type=TX_SPONSORED_ENTRY,
        amount=amount,
        balance_type='real',
        balance_before=balance_before,
        balance_after=sponsor.real_balance,
        description=f'Festive E2 entry pass for user #{user_id}',
        tournament_id=tournament.id,
        commit=False,
        status='completed',
        external_ref_id=reference,
    )
    return {'payment_method': PAYMENT_METHOD, 'festive_entry_pass': True}


def refund_signup_pass(participant):
    entry_pass = FestiveEntryPass.query.filter_by(
        user_id=participant.user_id,
        redeemed_tournament_id=participant.tournament_id,
        status='redeemed',
    ).populate_existing().with_for_update().first()
    if not entry_pass or not entry_pass.sponsor_player_id:
        raise ValueError('The sponsored entry record could not be found')
    sponsor = Player.query.filter_by(id=entry_pass.sponsor_player_id).populate_existing().with_for_update().first()
    if sponsor is None:
        raise ValueError('The festive entry fund wallet could not be found')
    amount = float(participant.paid_amount or entry_pass.amount)
    balance_before = float(sponsor.real_balance or 0)
    reference = f'festive-entry-refund:{participant.id}'
    if Transaction.query.filter_by(external_ref_id=reference).first():
        reference += f':{entry_pass.redeemed_at:%Y%m%d%H%M%S%f}'
    sponsor.real_balance = round(balance_before + amount, 2)
    entry_pass.status = 'available' if entry_pass.expires_at > datetime.utcnow() else 'expired'
    entry_pass.redeemed_at = None
    entry_pass.redeemed_tournament_id = None
    log_transaction(
        player_id=sponsor.id,
        transaction_type=TX_SPONSORED_ENTRY_REFUND,
        amount=amount,
        balance_type='real',
        balance_before=balance_before,
        balance_after=sponsor.real_balance,
        description=f'Festive entry refund for participant #{participant.id}',
        tournament_id=participant.tournament_id,
        commit=False,
        status='completed',
        external_ref_id=reference,
    )


def pass_status(user_id, now=None):
    now = now or datetime.utcnow()
    entry_pass = FestiveEntryPass.query.filter_by(user_id=user_id).first()
    if entry_pass and entry_pass.status == 'available' and entry_pass.expires_at <= now:
        entry_pass.status = 'expired'
        db.session.commit()
    return {
        'campaign_active': campaign_public_active(now),
        'eligible': bool(entry_pass and entry_pass.status == 'available'),
        'status': entry_pass.status if entry_pass else 'not_issued',
        'amount': float(entry_pass.amount) if entry_pass else float(current_app.config['FESTIVE_E2_PASS_AMOUNT']),
        'expires_at': entry_pass.expires_at.isoformat() + 'Z' if entry_pass else None,
    }
