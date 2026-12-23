"""Public community milestones and verified tournament results."""

from flask import current_app, url_for
from sqlalchemy import or_

from database import (
    Player, Tournament, TournamentParticipant, TournamentBracket, Transaction,
    User, WalletAdjustment, TX_PROMOTIONAL_CREDIT, TX_REFERRAL_REWARD, db,
)
from services.league_service import ranked_players


def _public_tournaments():
    # Local test arenas use a dedicated payment method and must not inflate
    # public achievements or appear among the recent champions.
    test_entries = db.session.query(TournamentParticipant.id).filter(
        TournamentParticipant.tournament_id == Tournament.id,
        TournamentParticipant.payment_method == 'local-test',
    ).exists()
    return Tournament.query.filter(~test_entries)


def community_stats(player_count=None):
    if player_count is None:
        player_count = db.session.query(Player.id).join(User, Player.user_id == User.id).filter(
            User.is_active.is_(True),
        ).count()
    awarded = db.session.query(db.func.coalesce(db.func.sum(Transaction.amount), 0)).filter(
        Transaction.transaction_type.in_((TX_PROMOTIONAL_CREDIT, TX_REFERRAL_REWARD)),
        Transaction.balance_type.in_(('promotional', 'fake')),
        Transaction.amount > 0,
        or_(Transaction.status == 'completed',
            (Transaction.status.in_(('initiated', 'pending')) | Transaction.status.is_(None))
            & (Transaction.balance_after > Transaction.balance_before)),
    ).scalar()
    # Promotional admin grants live in the adjustments ledger; refunds and
    # entry reversals are deliberately excluded from lifetime points awarded.
    admin_awards = db.session.query(db.func.coalesce(db.func.sum(WalletAdjustment.delta), 0)).filter(
        WalletAdjustment.balance_type.in_(('promotional', 'fake')),
        WalletAdjustment.delta > 0,
    ).scalar()
    points = f'{float(awarded + admin_awards):,.2f}'.rstrip('0').rstrip('.')
    return [
        {'value': f'{player_count:,}', 'label': 'Registered players', 'icon': 'fa-users'},
        {'value': f'{_public_tournaments().count():,}', 'label': 'Tournaments created', 'icon': 'fa-trophy'},
        {'value': points, 'label': 'Points awarded', 'icon': 'fa-ranking-star'},
        {'value': str(current_app.config['COMMUNITY_PHYSICAL_TOURNAMENTS']), 'label': 'Physical tournaments', 'icon': 'fa-people-group'},
        {'value': str(current_app.config['COMMUNITY_ONLINE_LIVE_TOURNAMENTS']), 'label': 'Online live tournaments', 'icon': 'fa-tower-broadcast'},
    ]


def homepage_community():
    ranked = ranked_players(limit=8, include_unranked=False)
    leaders = []
    for row in ranked:
        leader = {key: row[key] for key in ('username', 'points_overall', 'position')}
        leader['credit_points'] = row['credit_points']
        leader['credit_rank'] = row['legacy_rank']
        leader['avatar_url'] = url_for('player_credit.credit_profile_image', user_id=row['user_id']) if row['profile_image_path'] else None
        leaders.append(leader)
    return {'stats': community_stats(), 'leaders': leaders}


def recent_champions(limit=8):
    completed_bracket = db.session.query(TournamentBracket.id).filter(
        TournamentBracket.tournament_id == Tournament.id,
    ).exists()
    rows = (_public_tournaments().join(User, Tournament.winner_id == User.id)
            .filter(Tournament.status == 'completed', User.is_active.is_(True), completed_bracket)
            .with_entities(Tournament.id, Tournament.tournament_name, Tournament.completed_at, User.username)
            .order_by(Tournament.completed_at.desc(), Tournament.id.desc()).limit(limit).all())
    return [{'tournament_id': row.id, 'name': row.tournament_name,
             'completed_at': row.completed_at, 'username': row.username} for row in rows]
