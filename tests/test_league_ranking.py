"""All-time leaderboard calculation, idempotency, ordering and rollout contracts."""

from datetime import datetime
from decimal import Decimal
import unittest

from app import app
from database import (
    db, GameRoom, LeagueCreditEvent, LeagueGameResult, LeaguePlayerStats, Player, User,
)
from services.league_service import (
    backfill_historical_games, ranked_players, rebuild_player_stats,
    record_completed_game, record_credit_award, reverse_credit_award,
)


class LeagueRankingTests(unittest.TestCase):
    def setUp(self):
        self.context = app.app_context()
        self.context.push()
        self.old_testing = app.config.get('TESTING')
        self.old_flag = app.config.get('COMPETITIVE_LEADERBOARD_ENABLED')
        app.config['TESTING'] = True
        app.config['COMPETITIVE_LEADERBOARD_ENABLED'] = True
        db.drop_all()
        db.create_all()
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        app.config['TESTING'] = self.old_testing
        app.config['COMPETITIVE_LEADERBOARD_ENABLED'] = self.old_flag
        self.context.pop()

    @staticmethod
    def _player(username, credits=50):
        user = User(
            username=username, email=f'{username.lower()}@league.test',
            password_hash='hash', is_active=True,
        )
        db.session.add(user)
        db.session.flush()
        player = Player(user_id=user.id, promotional_credit_balance=credits)
        db.session.add(player)
        db.session.flush()
        return user, player

    def _completed_room(self, first, second, winner, *, tournament=False, card_count=6):
        room = GameRoom(
            room_code=f'L{GameRoom.query.count():05d}', player1_id=first.id,
            player2_id=second.id, winner_id=winner.id, card_count=card_count,
            bet_amount=0, bet_type='tournament' if tournament else 'fake',
            is_tournament_game=tournament, status='completed',
            completed_at=datetime.utcnow(),
        )
        db.session.add(room)
        db.session.commit()
        return room

    def test_initial_hand_score_formula_and_duplicate_completion(self):
        first, first_player = self._player('First')
        second, second_player = self._player('Second')
        room = self._completed_room(first, second, first)
        state = {'hands': {0: [], 1: ['4H', '6D', '9C']}}

        result = record_completed_game(room, state)
        db.session.commit()
        duplicate = record_completed_game(room, state)
        db.session.commit()

        self.assertEqual(result.id, duplicate.id)
        self.assertEqual(LeagueGameResult.query.count(), 1)
        self.assertEqual(result.winner_final_score, Decimal('100.00'))
        self.assertEqual(result.loser_final_score, Decimal('50.00'))
        self.assertEqual(result.winner_game_points, Decimal('5.0000'))
        winner = db.session.get(LeaguePlayerStats, first_player.id)
        loser = db.session.get(LeaguePlayerStats, second_player.id)
        self.assertEqual((winner.games_played, winner.games_won, winner.games_lost), (1, 1, 0))
        self.assertEqual((loser.games_played, loser.games_won, loser.games_lost), (1, 0, 1))
        self.assertEqual(winner.game_points, Decimal('5.0000'))

    def test_each_tournament_room_is_an_independent_game(self):
        first, first_player = self._player('SemiFinalist')
        second, second_player = self._player('Opponent')
        third, third_player = self._player('Finalist')
        semifinal = self._completed_room(first, second, first, tournament=True)
        final = self._completed_room(first, third, third, tournament=True)

        record_completed_game(semifinal, {'hands': {0: [], 1: ['4H', '6D']}})
        record_completed_game(final, {'hands': {0: ['4H'], 1: []}})
        db.session.commit()

        stats = db.session.get(LeaguePlayerStats, first_player.id)
        self.assertEqual((stats.games_played, stats.games_won, stats.games_lost), (2, 1, 1))
        self.assertEqual(LeagueGameResult.query.filter_by(game_type='tournament').count(), 2)
        self.assertEqual(db.session.get(LeaguePlayerStats, second_player.id).games_lost, 1)
        self.assertEqual(db.session.get(LeaguePlayerStats, third_player.id).games_won, 1)

    def test_gp_uses_the_approved_signed_score_difference(self):
        first, _first_player = self._player('SpecialWinner')
        second, _second_player = self._player('ScoreLeader')
        room = self._completed_room(first, second, first)
        result = record_completed_game(
            room,
            {'hands': {0: ['A', '2', '3', '4', '5', '6'], 1: []}},
        )
        db.session.commit()
        self.assertEqual(result.winner_game_points, Decimal('-10.0000'))

    def test_current_wallet_balance_is_used_for_credit_points(self):
        user, player = self._player('NewPlayer', credits=50)
        record_credit_award('manual:1', player.id, Decimal('12.50'), 'manual_award')
        db.session.commit()

        row = ranked_players()[0]
        self.assertFalse(row['ranked'])
        self.assertIsNone(row['position'])
        self.assertEqual(row['credit_points'], Decimal('50.00'))
        self.assertEqual(LeagueCreditEvent.query.count(), 1)
        self.assertEqual(player.promotional_credit_balance, 50)

        reverse_credit_award('manual:1', 'manual-reversal:1', reason='Invalid award')
        db.session.commit()
        self.assertEqual(db.session.get(LeaguePlayerStats, player.id).credit_points, Decimal('0.00'))
        self.assertEqual(player.promotional_credit_balance, 50)
        self.assertEqual(ranked_players()[0]['credit_points'], Decimal('50.00'))

    def test_rank_order_uses_po_gp_wins_percentage_then_player_id(self):
        users_players = [self._player(name, credits=0) for name in ('Alpha', 'Bravo', 'Charlie')]
        for _user, player in users_players:
            db.session.add(LeaguePlayerStats(
                player_id=player.id, games_played=2, games_won=1, games_lost=1,
                game_points=Decimal('4.0000'), credit_points=Decimal('0.00'),
                updated_at=datetime.utcnow(),
            ))
        db.session.commit()

        rows = ranked_players()
        self.assertEqual([row['username'] for row in rows], ['Alpha', 'Bravo', 'Charlie'])
        self.assertEqual([row['position'] for row in rows], [1, 2, 3])

    def test_games_contribute_one_tenth_to_overall_points(self):
        _user, player = self._player('FrequentPlayer', credits=0)
        db.session.add(LeaguePlayerStats(
            player_id=player.id, games_played=241, games_won=121, games_lost=120,
            game_points=Decimal('0.0000'), credit_points=Decimal('0.00'),
            updated_at=datetime.utcnow(),
        ))
        db.session.commit()

        row = ranked_players()[0]
        self.assertEqual(row['points_overall'], Decimal('146.1'))

    def test_verified_referrals_contribute_privately_through_scaled_credits(self):
        user, player = self._player('ReferralLeader', credits=50)
        user.verified_referral_count = 3
        db.session.add(LeaguePlayerStats(
            player_id=player.id, games_played=10, games_won=6, games_lost=4,
            game_points=Decimal('2.0000'), credit_points=Decimal('0.00'),
            updated_at=datetime.utcnow(),
        ))
        db.session.commit()

        row = ranked_players()[0]
        self.assertEqual(row['credit_points'], Decimal('50.00'))
        self.assertEqual(row['points_overall'], Decimal('19.00'))
        self.assertNotIn('verified_referral_count', row)
        self.assertNotIn('referral_points', row)

        payload = self.client.get('/api/leaderboard').get_json()
        self.assertEqual(payload['players'][0]['credit_points'], '50.00')
        self.assertFalse(any('referral' in key for key in payload['players'][0]))

    def test_projection_can_be_rebuilt_from_authoritative_ledgers(self):
        first, first_player = self._player('RebuildWinner')
        second, _second_player = self._player('RebuildLoser')
        room = self._completed_room(first, second, first)
        record_completed_game(room, {'hands': {0: [], 1: ['4H', '6D', '9C']}})
        record_credit_award('rebuild-credit:1', first_player.id, 7, 'manual_award')
        db.session.commit()

        stats = db.session.get(LeaguePlayerStats, first_player.id)
        stats.games_played = 999
        stats.game_points = Decimal('999.0000')
        stats.credit_points = Decimal('999.00')
        db.session.commit()
        rebuild_player_stats(first_player.id)
        db.session.commit()

        rebuilt = db.session.get(LeaguePlayerStats, first_player.id)
        self.assertEqual((rebuilt.games_played, rebuilt.games_won), (1, 1))
        self.assertEqual(rebuilt.game_points, Decimal('5.0000'))
        self.assertEqual(rebuilt.credit_points, Decimal('7.00'))

    def test_historical_backfill_preserves_results_without_inventing_gp(self):
        first, first_player = self._player('HistoricalWinner')
        second, _second_player = self._player('HistoricalLoser')
        self._completed_room(first, second, first)

        dry_run = backfill_historical_games(apply=False)
        self.assertEqual(dry_run['without_final_state'], 1)
        self.assertEqual(LeagueGameResult.query.count(), 0)
        applied = backfill_historical_games(apply=True)
        db.session.commit()

        self.assertEqual(applied['applied'], 1)
        result = LeagueGameResult.query.one()
        self.assertEqual(result.winner_game_points, Decimal('0.0000'))
        self.assertEqual(result.exclusion_reason, 'historical_score_unavailable')
        self.assertEqual(db.session.get(LeaguePlayerStats, first_player.id).games_won, 1)

    def test_feature_flag_preserves_legacy_page_and_controls_new_api(self):
        app.config['COMPETITIVE_LEADERBOARD_ENABLED'] = False
        self.assertEqual(self.client.get('/api/leaderboard').status_code, 404)
        self.assertIn(b'Points leaderboard', self.client.get('/credits').data)

        app.config['COMPETITIVE_LEADERBOARD_ENABLED'] = True
        first, _first_player = self._player('VisiblePlayer')
        second, _second_player = self._player('Opponent')
        room = self._completed_room(first, second, first)
        record_completed_game(room, {'hands': {0: [], 1: ['4H']}})
        db.session.commit()
        response = self.client.get('/api/leaderboard')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['players'][0]['position'], 1)
        self.assertIn(b'Competitive Leaderboard', self.client.get('/credits').data)
        self.assertEqual(self.client.get('/api/league').status_code, 200)

    def test_competitive_api_returns_only_top_thirty_ranked_players(self):
        for index in range(35):
            _user, player = self._player(f'Player{index:02d}', credits=index)
            db.session.add(LeaguePlayerStats(
                player_id=player.id, games_played=1, games_won=1, games_lost=0,
                game_points=Decimal('0.0000'), credit_points=Decimal('999.00'),
                updated_at=datetime.utcnow(),
            ))
        db.session.commit()

        players = self.client.get('/api/leaderboard').get_json()['players']
        self.assertEqual(len(players), 30)
        self.assertTrue(all(player['ranked'] for player in players))
        self.assertEqual(players[0]['username'], 'Player34')
        self.assertEqual(players[-1]['position'], 30)


if __name__ == '__main__':
    unittest.main()
