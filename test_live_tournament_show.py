"""Ke-Dezemba host control and public show contracts."""
import unittest
from datetime import datetime, timedelta

from app import app
from database import (
    db, Player, Tournament, TournamentBracket, TournamentMatch,
    TournamentParticipant, TournamentShowControl, User,
)
from controllers.tournament_controller import process_scheduled_events


class LiveTournamentShowTest(unittest.TestCase):
    def setUp(self):
        self.ctx = app.app_context()
        self.ctx.push()
        self.old_testing = app.config.get('TESTING')
        app.config['TESTING'] = True
        db.drop_all()
        db.create_all()
        self.host = User(username='showhost', email='showhost@example.test',
                         password_hash='test-hash', is_admin=True)
        db.session.add(self.host)
        db.session.flush()
        db.session.add(Player(user_id=self.host.id, promotional_credit_balance=50))
        db.session.commit()
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session['user_id'] = self.host.id

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        app.config['TESTING'] = self.old_testing
        self.ctx.pop()

    def create_event(self):
        local = datetime.utcnow() + timedelta(days=2, hours=2)
        response = self.client.post('/api/tournaments/create', json={
            'tournament_name': 'Ke-Dezemba', 'tournament_type': 'deluxe',
            'is_promotional': True, 'show_event': True,
            'event_start_local': local.strftime('%Y-%m-%dT%H:%M'),
            'card_count': 8, 'game_level': 1, 'turn_duration_seconds': 300,
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        tournament = db.session.get(Tournament, response.get_json()['tournament']['id'])
        self.assertTrue(tournament.is_promotional)
        self.assertEqual(tournament.schedule.start_option, 'host_controlled')
        self.assertFalse(tournament.is_auto_lock)
        self.assertTrue(db.session.get(TournamentShowControl, tournament.id).sequential_enabled)
        state = self.client.get('/api/live_tournament').get_json()
        self.assertEqual(state['tournament_id'], tournament.id)
        self.assertTrue(state['control']['sequential_enabled'])
        return tournament

    def fill_event(self, tournament):
        for index in range(16):
            user = User(username=f'entrant{index}', email=f'entrant{index}@example.test',
                        password_hash='test-hash')
            db.session.add(user)
            db.session.flush()
            db.session.add(Player(user_id=user.id, promotional_credit_balance=50))
            db.session.add(TournamentParticipant(
                tournament_id=tournament.id, user_id=user.id, status='registered',
                payment_status='completed', payment_method='promotional_credit', paid_amount=10,
            ))
        tournament.current_player_count = 16
        db.session.commit()

    def paid_show(self):
        from unittest.mock import patch
        from controllers.tournament_controller import _local_debit_entry
        settings = patch.dict(app.config, REAL_MONEY_ENABLED=True, PILOT_MODE=False,
                              MOJAPOS_MOCK_MODE=False, PROMOTIONAL_TOURNAMENT_WALLET_PAYOUTS_ENABLED=True)
        settings.start()
        self.addCleanup(settings.stop)
        t = self.create_event()
        t.entry_fee = 5
        t.entry_balance_type = 'real'
        t.prize_pool_amount = 40
        t.current_player_count = 8
        for i in range(8):
            user = User(username=f'paid{i}', email=f'paid{i}@example.test', password_hash='test')
            db.session.add(user)
            db.session.flush()
            player = Player(user_id=user.id, real_balance=10)
            db.session.add(player)
            db.session.flush()
            _local_debit_entry(player, 5, t.id)
            db.session.add(TournamentParticipant(tournament_id=t.id, user_id=user.id,
                status='registered', payment_method='wallet', payment_status='completed', paid_amount=5))
        db.session.commit()
        return t

    def test_paid_show_reduction_preserves_entries_and_fixture_control(self):
        from database import AdminAuditLog, Transaction
        t = self.paid_show()
        path = f'/api/tournaments/{t.id}/lock'
        before = [(p.id, p.real_balance) for p in Player.query.order_by(Player.id)]
        self.assertEqual(self.client.post(path).status_code, 400)
        response = self.client.post(path, json={'target_capacity': 8})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual((t.max_players, t.tournament_type, t.locked_player_count), (8, 'premium', 8))
        self.assertEqual(t.prize_pool_amount, 40)
        self.assertEqual(before, [(p.id, p.real_balance) for p in Player.query.order_by(Player.id)])
        self.assertEqual(Transaction.query.filter_by(tournament_id=t.id).count(), 8)
        self.assertEqual(TournamentMatch.query.count(), 4)
        self.assertEqual(self.client.get('/api/live_tournament').json['tournament_id'], t.id)
        self.assertEqual(self.client.get(f'/live_tournament?tournament_id={t.id}').status_code, 200)
        released = self.client.patch(f'/api/admin/live-tournament/{t.id}',
                                     json={'released_match_id': TournamentMatch.query.first().id})
        self.assertEqual(released.status_code, 200, released.json)
        self.assertEqual(self.client.post(path, json={'target_capacity': 8}).status_code, 400)
        audit = AdminAuditLog.query.filter_by(action='tournament.reduce_capacity').one()
        self.assertEqual((audit.admin_user_id, audit.entity_id), (self.host.id, t.id))

    def test_invalid_reductions_leave_show_open(self):
        from database import AdminAuditLog
        t = self.paid_show()
        path = f'/api/tournaments/{t.id}/lock'
        for target in ('8', 4, True, 8.0):
            self.assertEqual(self.client.post(path, json={'target_capacity': target}).status_code, 400)
        for obj, attr, value, code in [
            (self.host, 'is_admin', False, 403),
            (t, 'prize_pool_amount', 39, 400),
            (t, 'promotional_wallet_payouts', False, 400),
            (t, 'prize_schedule', {'order': 'reserved'}, 400),
            (t.schedule, 'start_option', 'seats_filled', 400),
            (TournamentParticipant.query.first(), 'payment_status', 'pending', 400),
            (TournamentParticipant.query.first(), 'payment_method', 'promotional_credit', 400),
        ]:
            with self.subTest(field=attr):
                old = getattr(obj, attr)
                setattr(obj, attr, value)
                db.session.commit()
                response = self.client.post(path, json={'target_capacity': 8})
                self.assertEqual(response.status_code, code, response.json)
                setattr(obj, attr, old)
                db.session.commit()
        self.assertEqual((t.status, t.max_players), ('open', 16))
        self.assertEqual(TournamentBracket.query.count(), 0)
        self.assertEqual(AdminAuditLog.query.filter_by(action='tournament.reduce_capacity').count(), 0)

    def test_preview_renders_without_a_tournament(self):
        response = app.test_client().get('/live_tournament?preview=1')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Preview only', response.data)
        self.assertIn(b'data-preview="true"', response.data)
        self.assertIn(b'id="focus-card"', response.data)
        self.assertIn(b'id="latest-result-title"', response.data)
        self.assertIn(b'id="tournament-progress"', response.data)
        self.assertIn(b'id="featured-arena-fallback"', response.data)
        self.assertNotIn(b'Create 16-player event', response.data)

    def test_legacy_live_redirect_preserves_arena_context(self):
        response = self.client.get('/live?tournament_id=12')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith('/arena?tournament_id=12'))
        broadcast = self.client.get('/live?tournament_id=12&view=broadcast')
        self.assertEqual(broadcast.status_code, 302)
        self.assertIn('tournament_id=12', broadcast.location)
        self.assertIn('view=broadcast', broadcast.location)
        self.assertEqual(self.client.get('/live?tournament_id=invalid').status_code, 400)

    def test_arena_page_exposes_player_view_choices(self):
        response = self.client.get('/arena?tournament_id=12')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="assigned-start-arena"', response.data)
        self.assertIn(b'id="assigned-start-game"', response.data)
        self.assertIn(b'id="arena-standard-game-link"', response.data)

    def test_host_starts_after_advertised_time_and_public_page_hides_admin_controls(self):
        tournament = self.create_event()
        self.fill_event(tournament)
        tournament.schedule.scheduled_start_at = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        process_scheduled_events()
        self.assertEqual(tournament.status, 'open')
        self.assertIn(b'Broadcast control', self.client.get(
            f'/live_tournament?tournament_id={tournament.id}',
        ).data)
        guest = app.test_client().get(f'/live_tournament?tournament_id={tournament.id}')
        self.assertEqual(guest.status_code, 200)
        self.assertNotIn(b'Broadcast control', guest.data)
        self.assertEqual(self.client.post(f'/api/tournaments/{tournament.id}/lock').status_code, 200)
        self.assertEqual(tournament.status, 'in_progress')
        self.assertEqual(TournamentBracket.query.filter_by(tournament_id=tournament.id).count(), 16)

    def test_only_released_fixture_starts_and_playoff_precedes_final(self):
        tournament = self.create_event()
        self.fill_event(tournament)
        self.assertEqual(self.client.post(f'/api/tournaments/{tournament.id}/lock').status_code, 200)
        matches = TournamentMatch.query.filter_by(tournament_id=tournament.id).order_by(TournamentMatch.id).all()
        self.assertEqual(len(matches), 8)
        first, second = matches[:2]
        blocked = self.client.post(f'/api/tournaments/{tournament.id}/matches/{first.id}/start')
        self.assertEqual(blocked.status_code, 409)
        self.assertIn('wait', blocked.get_json()['error'].lower())
        released = self.client.patch(f'/api/admin/live-tournament/{tournament.id}',
                                     json={'released_match_id': first.id})
        self.assertEqual(released.status_code, 200, released.get_json())
        other = self.client.post(f'/api/tournaments/{tournament.id}/matches/{second.id}/start')
        self.assertEqual(other.status_code, 409)
        started = self.client.post(f'/api/tournaments/{tournament.id}/matches/{first.id}/start')
        self.assertEqual(started.status_code, 200, started.get_json())
        switch = self.client.patch(f'/api/admin/live-tournament/{tournament.id}',
                                   json={'released_match_id': second.id})
        self.assertEqual(switch.status_code, 400)

        first.status = 'completed'
        for bracket in TournamentBracket.query.filter_by(tournament_id=tournament.id).all():
            if bracket.round_name == 'Final':
                bracket.player1_id, bracket.player2_id = first.player1_id, second.player1_id
                final = TournamentMatch(tournament_id=tournament.id, bracket_id=bracket.id,
                                        player1_id=first.player1_id, player2_id=second.player1_id,
                                        status='scheduled', card_count=8)
                db.session.add(final)
                db.session.flush()
                bracket.match_id = final.id
            if bracket.round_name == 'Third-Place':
                playoff = bracket
        db.session.commit()
        denied = self.client.patch(f'/api/admin/live-tournament/{tournament.id}',
                                   json={'released_match_id': final.id})
        self.assertEqual(denied.status_code, 400)
        playoff.status = 'completed'
        db.session.commit()
        allowed = self.client.patch(f'/api/admin/live-tournament/{tournament.id}',
                                    json={'released_match_id': final.id})
        self.assertEqual(allowed.status_code, 200, allowed.get_json())


if __name__ == '__main__':
    unittest.main()
