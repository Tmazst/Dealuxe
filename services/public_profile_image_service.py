"""Public tournament avatar URLs, separate from private identity uploads."""

from database import User, db


def tournament_profile_image_url(tournament_id, user_id):
    """Expose a tournament player's uploaded profile image by default."""
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if not user or not user.profile_image_path:
        return None
    version = user.profile_image_path.rsplit('/', 1)[-1]
    return '/api/tournaments/{0}/players/{1}/profile-image?v={2}'.format(
        tournament_id, user_id, version
    )
