"""Add the disabled-by-default all-time leaderboard ledger and projection."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME


revision = '20261223_league_ranking'
down_revision = '20261222_facebook_identity_hash'
branch_labels = None
depends_on = None


def upgrade():
    precise_time = sa.DateTime().with_variant(DATETIME(fsp=6), 'mysql')
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if 'league_player_stats' not in existing:
        op.create_table(
        'league_player_stats',
        sa.Column('player_id', sa.Integer(), sa.ForeignKey('players.id'), primary_key=True),
        sa.Column('games_played', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('games_won', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('games_lost', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('game_points', sa.Numeric(14, 4), nullable=False, server_default='0'),
        sa.Column('credit_points', sa.Numeric(14, 2), nullable=False, server_default='0'),
        sa.Column('rules_version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('updated_at', precise_time, nullable=False),
        )
    if 'league_game_results' not in existing:
        op.create_table(
        'league_game_results',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('game_room_id', sa.Integer(), sa.ForeignKey('game_rooms.id'), nullable=False),
        sa.Column('tournament_match_id', sa.Integer(), sa.ForeignKey('tournament_matches.id')),
        sa.Column('game_type', sa.String(20), nullable=False),
        sa.Column('player1_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('player2_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('winner_player_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('loser_player_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('winner_final_score', sa.Numeric(7, 2), nullable=False),
        sa.Column('loser_final_score', sa.Numeric(7, 2), nullable=False),
        sa.Column('winner_game_points', sa.Numeric(14, 4), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='valid'),
        sa.Column('exclusion_reason', sa.String(120)),
        sa.Column('rules_version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('source_hash', sa.String(64), nullable=False),
        sa.Column('completed_at', precise_time, nullable=False),
        sa.Column('created_at', precise_time, nullable=False),
        sa.UniqueConstraint('game_room_id', name='uq_league_game_results_room'),
        )
        op.create_index('idx_league_game_results_completed', 'league_game_results', ['completed_at'])
    if 'league_credit_events' not in existing:
        op.create_table(
        'league_credit_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_key', sa.String(160), nullable=False),
        sa.Column('player_id', sa.Integer(), sa.ForeignKey('players.id'), nullable=False),
        sa.Column('source_type', sa.String(40), nullable=False),
        sa.Column('source_id', sa.String(80)),
        sa.Column('amount', sa.Numeric(14, 2), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='eligible'),
        sa.Column('reversed_event_id', sa.Integer(), sa.ForeignKey('league_credit_events.id')),
        sa.Column('admin_user_id', sa.Integer(), sa.ForeignKey('users.id')),
        sa.Column('reason', sa.String(255)),
        sa.Column('occurred_at', precise_time, nullable=False),
        sa.Column('created_at', precise_time, nullable=False),
        sa.UniqueConstraint('event_key', name='uq_league_credit_events_key'),
        )
        op.create_index(
            'idx_league_credit_events_player', 'league_credit_events', ['player_id', 'status'],
        )


def downgrade():
    raise RuntimeError('Leaderboard ledger downgrade requires restoring the verified backup.')
