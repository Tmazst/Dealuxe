"""Public promotional-credit leaderboard and rank page."""

from flask import Blueprint, abort, current_app, jsonify, render_template, send_from_directory, session, url_for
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
    if current_app.config.get('COMPETITIVE_LEADERBOARD_ENABLED', False):
        return render_template('competitive_leaderboard.html')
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


@player_credit_bp.get('/api/leaderboard')
@player_credit_bp.get('/api/league')
def competitive_leaderboard_api():
    if not current_app.config.get('COMPETITIVE_LEADERBOARD_ENABLED', False):
        return jsonify({'error': 'Competitive leaderboard is not enabled'}), 404

    from services.league_service import ranked_players, serialize_number

    current_user_id = session.get('user_id')
    players = []
    for row in ranked_players(limit=30, include_unranked=False):
        players.append({
            'position': row['position'],
            'username': row['username'],
            'avatar_url': (
                url_for('player_credit.credit_profile_image', user_id=row['user_id'])
                if row['profile_image_path'] else None
            ),
            'rank_badge': row['legacy_rank'],
            'games_played': row['games_played'],
            'games_won': row['games_won'],
            'games_lost': row['games_lost'],
            'game_points': serialize_number(row['game_points']),
            'credit_points': serialize_number(row['credit_points'], places=2),
            'points_overall': serialize_number(row['points_overall']),
            'win_percentage': serialize_number(row['win_percentage'], places=2),
            'ranked': row['ranked'],
            'is_current_user': row['user_id'] == current_user_id,
        })
    response = jsonify({
        'formula': 'Po = W + (G / 10) + (W - Lg) + ((Cp + verified referral points) / 10) + Gp',
        'players': players,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response
