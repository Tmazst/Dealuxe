"""Transactional promotional-credit operations for the Version 3 pilot."""

from database import (
    Transaction,
    Tournament,
    TournamentParticipant,
    Player,
    TX_ENTRY_FEE,
    TX_PROMOTIONAL_ENTRY,
    TX_PROMOTIONAL_ENTRY_REVERSAL,
    TX_PROMOTIONAL_CREDIT,
    db,
)


ENTRY_FUNDING_CONFLICT = 'The entry funding for this tournament needs review. No new entry or payout can be processed yet.'


def tournament_entry_balance_type(tournament, *, pilot_default=False):
    """Use the saved funding type, or infer it for pre-migration tournaments."""
    if tournament.tournament_type == 'cup':
        return 'qualification'
    if tournament.prize_schedule:
        return 'real'
    if tournament.entry_balance_type is not None:
        return tournament.entry_balance_type
    methods = {
        method for (method,) in db.session.query(TournamentParticipant.payment_method).filter(
            TournamentParticipant.tournament_id == tournament.id,
            TournamentParticipant.payment_method.in_(('promotional_credit', 'wallet', 'mojapos')),
        ).distinct()
    } if tournament.id is not None else set()
    if methods.intersection(('wallet', 'mojapos')):
        return 'real'
    if 'promotional_credit' in methods or (not methods and pilot_default):
        return 'promotional'
    return 'real'


def tournament_has_funding_conflict(tournament, *, entry_balance_type=None):
    if tournament.tournament_type == 'cup':
        return False
    if tournament.prize_schedule and tournament.entry_balance_type == 'promotional':
        return True
    funding = entry_balance_type or tournament_entry_balance_type(tournament)
    conflicting_methods = ('wallet', 'mojapos') if funding == 'promotional' else ('promotional_credit',)
    participant_conflict = TournamentParticipant.query.filter(
        TournamentParticipant.tournament_id == tournament.id,
        TournamentParticipant.payment_status == 'completed',
        TournamentParticipant.payment_method.in_(conflicting_methods),
    ).first() is not None
    if participant_conflict:
        return True
    return db.session.query(Transaction.id).join(Player, Player.id == Transaction.player_id).join(
        TournamentParticipant, TournamentParticipant.user_id == Player.user_id,
    ).filter(
        Transaction.tournament_id == tournament.id,
        TournamentParticipant.tournament_id == tournament.id,
        TournamentParticipant.payment_status == 'completed',
        Transaction.status == 'completed',
        Transaction.transaction_type.in_((TX_ENTRY_FEE, TX_PROMOTIONAL_ENTRY)),
        Transaction.balance_type == ('real' if funding == 'promotional' else 'promotional'),
    ).first() is not None


def _entry_reference(player_id, tournament_id):
    return f'pilot-entry:{tournament_id}:{player_id}'


def debit_tournament_entry(player, amount, tournament_id):
    """Debit one pilot entry without committing the surrounding transaction."""
    tournament = db.session.get(Tournament, tournament_id)
    if tournament is None or tournament_entry_balance_type(tournament) != 'promotional':
        raise ValueError('This tournament does not accept points')
    amount = round(float(amount), 2)
    reference = _entry_reference(player.id, tournament_id)
    existing = Transaction.query.filter_by(
        player_id=player.id, tournament_id=tournament_id,
        transaction_type=TX_PROMOTIONAL_ENTRY,
        status='completed',
    ).order_by(Transaction.id.desc()).first()
    if existing is not None:
        reversal = _entry_reversal(player, tournament_id, existing)
        if reversal is None:
            return {
                'debited': False,
                'transaction': existing,
                'balance': float(player.promotional_credit_balance or 0.0),
            }
        reference = f'{reference}:{reversal.id}'

    if amount <= 0:
        raise ValueError('Pilot tournament entry cost must be greater than zero')
    if not player.has_active_promotional_credits():
        raise ValueError('Your points have expired')

    balance_before = round(float(player.promotional_credit_balance or 0.0), 2)
    if balance_before < amount:
        raise ValueError('Insufficient points')

    player.promotional_credit_balance = round(balance_before - amount, 2)
    transaction = Transaction(
        player_id=player.id,
        external_ref_id=reference,
        status='completed',
        transaction_type=TX_PROMOTIONAL_ENTRY,
        amount=amount,
        balance_type='promotional',
        balance_before=balance_before,
        balance_after=player.promotional_credit_balance,
        tournament_id=tournament_id,
        description=f'Pilot tournament entry #{tournament_id}',
    )
    db.session.add(transaction)
    db.session.flush()
    return {
        'debited': True,
        'transaction': transaction,
        'balance': player.promotional_credit_balance,
    }


def _entry_reversal(player, tournament_id, entry):
    base = f'pilot-reversal:{tournament_id}:{player.id}'
    reference = base if entry.external_ref_id == _entry_reference(player.id, tournament_id) else f'{base}:{entry.id}'
    return Transaction.query.filter_by(external_ref_id=reference,
                                       transaction_type=TX_PROMOTIONAL_ENTRY_REVERSAL,
                                       status='completed').first()


def reverse_tournament_entry(player, amount, tournament_id):
    """Reverse a promotional entry once, without changing its original expiry."""
    amount = round(float(amount), 2)
    reversal_reference = f'pilot-reversal:{tournament_id}:{player.id}'
    original = Transaction.query.filter_by(
        player_id=player.id, tournament_id=tournament_id,
        transaction_type=TX_PROMOTIONAL_ENTRY,
        status='completed',
    ).order_by(Transaction.id.desc()).first()
    if original is None or _entry_reversal(player, tournament_id, original) is not None:
        return False
    if original.external_ref_id != _entry_reference(player.id, tournament_id):
        reversal_reference = f'{reversal_reference}:{original.id}'

    balance_before = round(float(player.promotional_credit_balance or 0.0), 2)
    player.promotional_credit_balance = round(balance_before + amount, 2)
    db.session.add(Transaction(
        player_id=player.id,
        external_ref_id=reversal_reference,
        status='completed',
        transaction_type=TX_PROMOTIONAL_ENTRY_REVERSAL,
        amount=amount,
        balance_type='promotional',
        balance_before=balance_before,
        balance_after=player.promotional_credit_balance,
        tournament_id=tournament_id,
        description=f'Pilot tournament entry reversal #{tournament_id}',
    ))
    db.session.flush()
    return True


def award_tournament_prize(player, amount, tournament_id, placement):
    """Award an idempotent pilot tournament prize as non-cash credits."""
    amount = round(float(amount), 2)
    reference = f'pilot-prize:{tournament_id}:{placement}:{player.id}'
    if Transaction.query.filter_by(external_ref_id=reference).first() is not None:
        return False
    balance_before = float(player.promotional_credit_balance or 0.0)
    player.grant_promotional_credits(amount, commit=False)
    transaction = Transaction(
        player_id=player.id, external_ref_id=reference, status='completed',
        transaction_type=TX_PROMOTIONAL_CREDIT, amount=amount,
        balance_type='promotional', balance_before=balance_before,
        balance_after=player.promotional_credit_balance, tournament_id=tournament_id,
        description=f'Pilot tournament #{tournament_id} prize (placement {placement})',
    )
    db.session.add(transaction)
    from services.league_service import record_credit_award
    record_credit_award(
        f'transaction:{reference}', player.id, amount, 'tournament_promotional_prize',
        source_id=reference, reason=transaction.description,
    )
    return True
