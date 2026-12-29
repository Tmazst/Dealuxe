"""Reconstruct withdrawable funds from the real-wallet audit trail."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, or_, select

from database import (
    GameRoom, Tournament, TournamentMatch, TournamentParticipant, Transaction,
    TX_ENTRY_FEE, TX_PRIZE_AWARD, TX_REFUND, TX_WALLET_TOPUP, TX_WITHDRAWAL,
    TX_WITHDRAWAL_RELEASE, db,
)


def wallet_cents(value):
    return int((Decimal(str(value or 0)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


@dataclass(eq=False)
class _WalletLot:
    cents: int
    deposit: bool = False
    eligible: bool = False


def _consume(lots, amount, eligible_only=False):
    spent = []
    for lot in lots:
        if eligible_only and not lot.eligible:
            continue
        cents = min(amount, lot.cents)
        if cents:
            lot.cents -= cents
            amount -= cents
            spent.append((lot, cents))
        if amount == 0:
            break
    return spent


def _completed_play_events(user_id, tournaments):
    if not tournaments:
        return []
    match, room, participant = TournamentMatch, GameRoom, TournamentParticipant
    return db.session.execute(
        select(match.completed_at, match.tournament_id)
        .join(Tournament, Tournament.id == match.tournament_id)
        .join(room, room.id == match.game_room_id)
        .join(participant, participant.tournament_id == match.tournament_id)
        .where(
            participant.user_id == user_id,
            participant.payment_method == 'wallet',
            participant.payment_status == 'completed',
            match.tournament_id.in_(tournaments),
            Tournament.status != 'cancelled',
            or_(match.player1_id == user_id, match.player2_id == user_id),
            match.status == 'completed',
            match.completed_at.is_not(None),
            match.win_type.not_in(('no_show', 'forfeit', 'walkover', 'timeout')),
            match.player1_forfeited.is_not(True),
            match.player2_forfeited.is_not(True),
            room.is_tournament_game.is_(True),
            room.tournament_id == match.tournament_id,
            room.status == 'completed',
            room.winner_id == match.winner_id,
        )
    ).all()


def withdrawal_limit(player):
    """Spend deposits oldest first. Completed paid play unlocks the deposits it used."""
    if not player or wallet_cents(player.real_balance) <= 0:
        return 0
    current = wallet_cents(player.real_balance)
    tx = Transaction
    posted_at = func.coalesce(tx.reconciled_at, tx.created_at)
    history = db.session.execute(
        select(tx, posted_at).where(
            tx.player_id == player.id,
            tx.balance_type == 'real',
            tx.currency == 'SZL',
            tx.balance_before != tx.balance_after,
            posted_at.is_not(None),
        )
    ).all()
    tournament_ids = {
        row.tournament_id for row, _ in history
        if row.tournament_id and row.transaction_type == TX_ENTRY_FEE
    }
    # Settle qualifying play in time order, before a later purchase or withdrawal
    # can use the newly eligible funds. At equal timestamps, post the wallet entry first.
    events = [(at, row.id, row, None) for row, at in history]
    events.extend(
        (at, float('inf'), None, tournament_id)
        for at, tournament_id in _completed_play_events(player.user_id, tournament_ids)
    )
    events.sort(key=lambda event: event[:2])

    lots = []
    entry_funding = {}
    balance = 0
    for _, _, row, tournament_id in events:
        if row is None:
            for lot, _ in entry_funding.get(tournament_id, ()):
                if lot.deposit:
                    lot.eligible = True
            continue

        before = max(0, wallet_cents(row.balance_before))
        after = max(0, wallet_cents(row.balance_after))
        if before != balance:
            # Missing or unlinked history cannot establish an opening balance's
            # origin. Restart from the next proven wallet change.
            lots = [_WalletLot(before)] if before else []
            entry_funding.clear()
        balance = after
        delta = after - before
        if delta < 0:
            parts = _consume(lots, -delta, eligible_only=row.transaction_type == TX_WITHDRAWAL)
            if sum(cents for _, cents in parts) != -delta:
                # A legacy adjustment or changed evidence makes the split unknown.
                lots = [_WalletLot(after)] if after else []
                entry_funding.clear()
            elif row.transaction_type == TX_ENTRY_FEE and row.status == 'completed':
                entry_funding[row.tournament_id] = parts
            lots = [lot for lot in lots if lot.cents]
        elif delta > 0:
            if row.transaction_type == TX_REFUND and row.status == 'completed':
                parts = entry_funding.pop(row.tournament_id, ())
                if sum(cents for _, cents in parts) == delta:
                    for lot, cents in parts:
                        if not lot.cents:
                            lots.append(lot)
                        lot.cents += cents
                    continue
            deposit = (
                row.transaction_type == TX_WALLET_TOPUP and row.status == 'completed'
                and row.payment_environment == 'LIVE' and row.gateway_transaction_id
                and not row.gateway_transaction_id.startswith('mock_')
            )
            reward = False
            if row.transaction_type == 'treasury_reward' and row.external_ref_id:
                from services.platform_treasury import Movement
                reward = Movement.query.filter_by(
                    ref=row.external_ref_id, destination=f'player:{player.id}', source='available',
                    cents=delta, status='completed', currency='SZL',
                ).first() is not None
            prize_or_release = (
                row.status == 'completed'
                and (reward or row.transaction_type == TX_WITHDRAWAL_RELEASE
                     or (row.transaction_type == TX_PRIZE_AWARD and row.tournament_id is not None))
            )
            lots.append(_WalletLot(delta, deposit=bool(deposit), eligible=prize_or_release))

    if balance != current:
        # A balance changed outside the audit trail after the last known event.
        return 0
    return min(current, sum(lot.cents for lot in lots if lot.eligible))
