"""Public promotional-credit ranks shared by account and tournament views."""

from math import isfinite


RANK_BAND_SIZE = 50

_RANKS = (
    {
        'name': 'Bronze',
        'slug': 'bronze',
        'minimum': 0,
        'maximum': 49.99,
        'color': '#cd7f32',
    },
    {
        'name': 'Silver',
        'slug': 'silver',
        'minimum': 50,
        'maximum': 99.99,
        'color': '#c0c7d1',
    },
    {
        'name': 'Gold',
        'slug': 'gold',
        'minimum': 100,
        'maximum': None,
        'color': '#f5c542',
    },
)


def normalize_credit_points(value):
    """Return a safe, non-negative public points value."""
    try:
        points = float(value or 0)
    except (TypeError, ValueError):
        points = 0.0
    if not isfinite(points) or points < 0:
        points = 0.0
    return round(points, 2)


def credit_rank(points):
    """Describe the Bronze/Silver/Gold band for a promotional-credit total."""
    points = normalize_credit_points(points)
    if points >= 100:
        rank_index = 2
    elif points >= 50:
        rank_index = 1
    else:
        rank_index = 0

    rank = dict(_RANKS[rank_index])
    next_rank = _RANKS[rank_index + 1] if rank_index < len(_RANKS) - 1 else None
    band_start = rank['minimum']
    if next_rank:
        next_threshold = next_rank['minimum']
        points_to_next = round(max(0, next_threshold - points), 2)
        progress = max(0.0, min(100.0, ((points - band_start) / RANK_BAND_SIZE) * 100))
    else:
        next_threshold = None
        points_to_next = 0.0
        progress = 100.0

    rank.update({
        'next_rank': next_rank['name'] if next_rank else None,
        'next_threshold': next_threshold,
        'points_to_next': points_to_next,
        'progress_percent': round(progress, 1),
    })
    return rank


def public_credit_summary(player):
    """Return only credit data that is safe to expose publicly."""
    points = normalize_credit_points(
        player.promotional_credit_balance if player is not None else 0
    )
    return {
        'credit_points': points,
        'credit_rank': credit_rank(points),
    }


def rank_definitions():
    """Return display metadata for the three public rank bands."""
    return [dict(rank) for rank in _RANKS]
