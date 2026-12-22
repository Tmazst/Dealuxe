"""Public promotional-credit leaderboard and rank page."""

from flask import Blueprint, abort, current_app, jsonify, render_template, send_from_directory
from pathlib import Path
import re

from database import Player, User, db
from services.player_credit_rank_service import (
    RANK_BAND_SIZE,
    rank_definitions,
    public_ranked_players,
)


player_credit_bp = Blueprint('player_credit', __name__)


def _public_players():
    return [{key: row[key] for key in ('username', 'credit_points', 'credit_rank', 'position')}
            for row in public_ranked_players()]


@player_credit_bp.get('/api/player-credits/<int:user_id>/profile-image')
def credit_profile_image(user_id):
    """Serve only the active player's dedicated public avatar, never identity uploads."""
    player = Player.query.filter_by(user_id=user_id).first()
    user = db.session.get(User, user_id)
    if not player or not user or not user.is_active:
        abort(404)
    match = re.fullmatch(rf'{user_id}/(profile_[0-9a-f]{{12}}\.(?:png|jpe?g))',
                         user.profile_image_path or '', flags=re.IGNORECASE)
    if not match:
        abort(404)
    root = Path(current_app.config.get('UPLOAD_FOLDER') or Path(current_app.instance_path) / 'uploads')
    response = send_from_directory(root / str(user_id), match.group(1))
    response.headers['Cache-Control'] = 'public, max-age=300'
    return response


@player_credit_bp.get('/credits')
def credit_rankings_page():
    return render_template(
        'credit_rankings.html',
        ranks=rank_definitions(),
        rank_band_size=RANK_BAND_SIZE,
    )


@player_credit_bp.get('/api/player-credits')
def credit_rankings_api():
    response = jsonify({
        'rank_band_size': RANK_BAND_SIZE,
        'ranks': rank_definitions(),
        'players': _public_players(),
    })
    response.headers['Cache-Control'] = 'no-store'
    return response
