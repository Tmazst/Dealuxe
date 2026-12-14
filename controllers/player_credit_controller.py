"""Public promotional-credit leaderboard and rank page."""

from flask import Blueprint, jsonify, render_template

from database import Player, User, db
from services.player_credit_rank_service import (
    RANK_BAND_SIZE,
    public_credit_summary,
    rank_definitions,
)


player_credit_bp = Blueprint('player_credit', __name__)


def _public_players():
    players = (
        db.session.query(Player, User.username)
        .join(User, Player.user_id == User.id)
        .filter(User.is_active.is_(True))
        .all()
    )
    rows = []
    for player, username in players:
        summary = public_credit_summary(player)
        rows.append({
            'username': username,
            **summary,
        })
    rows.sort(key=lambda row: (-row['credit_points'], row['username'].casefold()))

    position = 0
    previous_points = None
    for index, row in enumerate(rows, start=1):
        if previous_points is None or row['credit_points'] != previous_points:
            position = index
            previous_points = row['credit_points']
        row['position'] = position
    return rows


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
