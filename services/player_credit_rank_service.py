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


def _credit_summary(balance):
    points = normalize_credit_points(balance)
    return {
        'credit_points': points,
        'credit_rank': credit_rank(points),
    }


def public_credit_summary(player):
    """Return only credit data that is safe to expose publicly."""
    return _credit_summary(player.promotional_credit_balance if player is not None else 0)


def player_identities(user_ids):
    """Fetch display names and public credit data for a group of known players."""
    from database import Player, User, db

    ids = {user_id for user_id in user_ids if user_id is not None}
    if not ids:
        return {}
    rows = db.session.query(
        User.id, User.username, User.is_active, Player.id, Player.promotional_credit_balance,
    ).outerjoin(Player, Player.user_id == User.id).filter(User.id.in_(ids))
    identities = {}
    for user_id, username, active, player_id, balance in rows:
        credit = _credit_summary(balance) if active and player_id is not None else None
        identities[user_id] = {'username': username, 'credit': credit}
    return identities


def rank_definitions():
    """Return display metadata for the three public rank bands."""
    return [dict(rank) for rank in _RANKS]


def public_ranked_players():
    """One ranking order and tie policy for the full leaderboard and homepage."""
    from database import Player, User, db

    rows = db.session.query(User.id, User.username, User.profile_image_path,
                            Player.promotional_credit_balance).join(
        Player, Player.user_id == User.id,
    ).filter(User.is_active.is_(True)).all()
    ranked = [dict(user_id=user_id, username=username, profile_image_path=profile_path,
                   **_credit_summary(balance))
              for user_id, username, profile_path, balance in rows]
    ranked.sort(key=lambda row: (-row['credit_points'], row['username'].casefold(), row['user_id']))
    previous = None
    position = 0
    for index, row in enumerate(ranked, start=1):
        if row['credit_points'] != previous:
            previous = row['credit_points']
            position = index
        row['position'] = position
    return ranked
