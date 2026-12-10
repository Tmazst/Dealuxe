"""Validate Level 2 rank picks and deal their suits from the shared deck."""

from collections import Counter


RANKS = ('A', '2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K')
WINNING_RANKS = frozenset(('A', '2', '3'))


def validate_starting_ranks(ranks, count):
    """Return normalized picks or raise ValueError before altering a deck."""
    if not isinstance(ranks, list) or len(ranks) != count:
        raise ValueError(f'Select exactly {count} starting cards')
    if any(not isinstance(rank, str) or rank.upper() not in RANKS for rank in ranks):
        raise ValueError('Choose ranks from A through K')
    selected = [rank.upper() for rank in ranks]
    if any(quantity > 2 for quantity in Counter(selected).values()):
        raise ValueError('Choose no more than two cards of the same rank')
    if sum(rank in WINNING_RANKS for rank in selected) > 3:
        raise ValueError('Choose no more than three A, 2, or 3 cards combined')
    return selected


def random_starting_ranks(deck, count, picks=()):
    """Finish a valid partial hand from ranks still present in the deck."""
    selected = validate_starting_ranks(list(picks), len(picks))
    if len(selected) > count:
        raise ValueError(f'Select at most {count} starting cards')
    chosen = Counter(selected)
    available = Counter(card.rank for card in deck.cards)
    if any(available[rank] < quantity for rank, quantity in chosen.items()):
        raise ValueError('The chosen cards are unavailable')
    low_count = sum(rank in WINNING_RANKS for rank in selected)
    for card in deck.cards:
        if len(selected) == count:
            break
        rank = card.rank
        if chosen[rank] >= 2 or chosen[rank] >= available[rank]:
            continue
        if rank in WINNING_RANKS and low_count >= 3:
            continue
        selected.append(rank)
        chosen[rank] += 1
        low_count += rank in WINNING_RANKS
    if len(selected) != count:
        raise ValueError('The deck cannot complete this starting hand')
    return selected


def deal_selected_ranks(deck, player, ranks):
    """Move one shuffled suit per chosen rank from the shared deck to a hand."""
    remaining = Counter(card.rank for card in deck.cards)
    selected = Counter(ranks)
    if any(remaining[rank] < quantity for rank, quantity in selected.items()):
        raise ValueError('The chosen cards are unavailable')
    for rank in ranks:
        index = next(index for index, card in enumerate(deck.cards) if card.rank == rank)
        player.hand.append(deck.cards.pop(index))
