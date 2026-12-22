"""Spectator privacy and live transport regression tests (isolated test DB)."""
import json
import os
from pathlib import Path
import tempfile
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import call, patch
from urllib.error import HTTPError

from app import app, socketio, manager
from database import db, DiscoveryProfile, User, Player, Tournament, TournamentBracket, TournamentMatch, GameRoom, LiveBroadcastSettings
from database import TournamentBroadcast, TournamentParticipant, MatchRoll
from game.models import Card
from controllers.multiplayer_controller import (
    handle_game_over, _auto_play_expired_room, process_expired_room_turns,
    _missing_game_last_log, live_player_state,
)
from services.spectator_service import (
    _cache, get_public_snapshot, masked_player_state, publish_spectator_update, player_action_result,
)
from services.live_broadcast_service import _private_frames, record_private_frame, list_live_options, get_live_payload
from services.tournament_broadcast_service import process_tournament_broadcasts
from services.tournament_live_status import process_tournament_live_status
from controllers.tournament_controller import _start_roll, _resolve_roll


class SpectatorGamesTest(unittest.TestCase):
    def setUp(self):
        self.ctx = app.app_context(); self.ctx.push()
        self.old_testing = app.config.get('TESTING')
        app.config['TESTING'] = True
        db.drop_all(); db.create_all(); _cache.clear()
        self.clients = []
        self.users = [User(username=name, email=f'{name}@example.test', password_hash='unused-test-password') for name in ('Lwazi', 'Sibusiso', 'Visitor')]
        db.session.add_all(self.users); db.session.flush()
        db.session.add_all([Player(user_id=user.id) for user in self.users])
        self.tournament = Tournament(tournament_code='SPEC-TEST', tournament_name='Public tournament', tournament_type='standard', creator_id=self.users[0].id, entry_fee=10, max_players=4, current_player_count=2, status='in_progress')
        db.session.add(self.tournament); db.session.flush()
        self.bracket = TournamentBracket(tournament_id=self.tournament.id, round_number=1, round_name='Final', match_number=1, player1_id=self.users[0].id, player2_id=self.users[1].id, status='in_progress')
        db.session.add(self.bracket); db.session.flush()
        self.match = TournamentMatch(tournament_id=self.tournament.id, bracket_id=self.bracket.id, player1_id=self.users[0].id, player2_id=self.users[1].id, status='in_progress')
        db.session.add(self.match); db.session.flush()
        self.game_id, _ = manager.create_game('local')
        self.engine = manager.get_game(self.game_id)
        self.engine.players[0].hand = [Card('7', '♥', 7), Card('K', '♥', 13), Card('Q', '♥', 12)]
        self.engine.players[1].hand = [Card('2', '♣', 2), Card('3', '♣', 3), Card('J', '♠', 11)]
        self.engine.state.phase = 'ATTACK'; self.engine.state.attacker = 0; self.engine.state.defender = 1
        self.engine.state.attack_card = None
        manager.update_game(self.game_id, self.engine)
        self.room = GameRoom(room_code='WATCH1', player1_id=self.users[0].id, player2_id=self.users[1].id, game_id=self.game_id, status='in_progress', tournament_id=self.tournament.id, match_id=self.match.id, is_tournament_game=True, current_turn_player=self.users[0].id, turn_deadline=datetime.utcnow()+timedelta(seconds=60), player1_connected=True, player2_connected=True)
        db.session.add(self.room); db.session.flush()
        self.match.game_room_id = self.room.id; self.bracket.match_id = self.match.id
        db.session.commit()
        self.guest = app.test_client()

    def tearDown(self):
        for client in self.clients:
            if client.is_connected(): client.disconnect()
        manager.delete_game(self.game_id)
        _cache.clear(); _private_frames.clear(); db.session.remove(); db.drop_all()
        app.config['TESTING'] = self.old_testing; self.ctx.pop()

    def client(self, user=None):
        client = app.test_client()
        if user:
            with client.session_transaction() as state: state['user_id'] = user.id
        return client

    def socket(self, user=None):
        client = socketio.test_client(app, flask_test_client=self.client(user))
        self.clients.append(client); client.get_received()
        return client

    def public_packet(self, client):
        return [packet['args'][0] for packet in client.get_received() if packet['name'] == 'spectator_update'][-1]

    def assert_private(self, value):
        text = json.dumps(value, ensure_ascii=False)
        for card in ('K♥', 'Q♥', '2♣', '3♣', 'J♠'):
            self.assertNotIn(card, text)
        self.assertNotIn('"hands"', text)
        self.assertNotIn('"hand"', text)
        self.assertNotIn('defender_drawn_card', text)

    def test_advanced_starting_selection_is_private_and_starts_only_after_both_choose(self):
        manager.delete_game(self.game_id)
        self.game_id, _ = manager.create_game('local', card_count=6, game_level=2)
        self.room.game_id = self.game_id
        self.room.current_turn_player = None
        self.room.turn_deadline = datetime.utcnow() + timedelta(seconds=30)
        self.tournament.game_level = 2
        db.session.commit()
        first, second = self.socket(self.users[0]), self.socket(self.users[1])
        for client in (first, second):
            client.emit('reconnect_to_room', {'room_code': 'WATCH1'})
            client.get_received()

        draft = first.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'draft_starting',
            'data': {'ranks': ['A', '2', 'Q']},
        }, callback=True)
        self.assertTrue(draft['ok'])
        first_update = [packet['args'][0] for packet in first.get_received() if packet['name'] == 'game_update'][-1]
        second_update = [packet['args'][0] for packet in second.get_received() if packet['name'] == 'game_update'][-1]
        self.assertEqual(first_update['game_state']['starting_draft'], ['A', '2', 'Q'])
        self.assertEqual(second_update['game_state']['starting_draft'], [])
        public = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertNotIn('starting_draft', json.dumps(public))

        skipped = second.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'skip_starting', 'data': {},
        }, callback=True)
        self.assertTrue(skipped['ok'])
        self.assertEqual(manager.get_game(self.game_id).state.phase, 'SETUP')
        chosen = first.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'select_starting',
            'data': {'ranks': ['A', '2', 'Q', '4', '5', '6']},
        }, callback=True)
        self.assertTrue(chosen['ok'])
        self.assertEqual(manager.get_game(self.game_id).state.phase, 'ATTACK')
        self.assertEqual(self.room.current_turn_player, self.users[0].id)
        self.assertEqual([len(player.hand) for player in manager.get_game(self.game_id).players], [6, 6])
        self.assertEqual([card.rank for card in manager.get_game(self.game_id).players[0].hand],
                         ['A', '2', 'Q', '4', '5', '6'])

    def test_first_arrival_starts_setup_clock_and_offline_opponent_is_auto_selected(self):
        manager.delete_game(self.game_id)
        self.game_id, _ = manager.create_game('local', card_count=8, game_level=2)
        self.room.game_id = self.game_id
        self.room.current_turn_player = None
        self.room.turn_deadline = None
        self.room.player1_connected = self.room.player2_connected = False
        self.tournament.game_level = 2
        db.session.commit()

        first = self.socket(self.users[0])
        first.emit('reconnect_to_room', {'room_code': 'WATCH1'})
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), 30, delta=2)
        chosen = ['A', '2', 'Q', '4', '5', '6', '7', '8']
        self.assertTrue(first.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'select_starting', 'data': {'ranks': chosen},
        }, callback=True)['ok'])
        self.assertEqual(manager.get_game(self.game_id).state.phase, 'SETUP')
        self.assertFalse(self.room.player2_connected)
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        engine = manager.get_game(self.game_id)
        self.assertEqual([card.rank for card in engine.players[0].hand], chosen)
        self.assertEqual(len(engine.players[1].hand), 8)
        self.assertEqual(engine.state.phase, 'ATTACK')
        self.assertEqual(self.room.current_turn_player, self.users[0].id)
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(),
                               self.room.turn_duration_seconds, delta=2)

    def test_existing_offline_setup_clock_can_start_without_redealing_selected_cards(self):
        import tools.start_setup_clock_729PM8 as recovery

        manager.delete_game(self.game_id)
        self.game_id, _ = manager.create_game('local', card_count=8, game_level=2)
        self.room.game_id = self.game_id
        self.room.card_count = 8
        self.room.bet_type = 'tournament'
        self.room.turn_deadline = None
        self.room.current_turn_player = None
        self.room.player1_connected = True
        self.room.player2_connected = False
        self.tournament.game_level = 2
        chosen = ['A', '2', 'Q', '4', '5', '6', '7', '8']
        engine = manager.get_game(self.game_id)
        self.assertTrue(engine.select_starting_ranks(0, chosen)['ok'])
        manager.update_game(self.game_id, engine)
        db.session.commit()

        with patch.object(recovery, 'ROOM_CODE', self.room.room_code), \
             patch.object(sys, 'argv', ['start_setup_clock_729PM8.py', '--start-clock']):
            recovery.main()
        db.session.refresh(self.room)
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), 30, delta=2)
        after = manager.get_game(self.game_id)
        self.assertEqual(after.state.phase, 'SETUP')
        self.assertEqual(after.state.starting_selected, [True, False])
        self.assertEqual([card.rank for card in after.players[0].hand], chosen)

    def test_advanced_claim_has_seven_second_response_and_wrong_defense_penalty(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('Q', '♥', 12), Card('A', '♦', 1), Card('2', '♣', 2)]
        self.engine.players[1].hand = [Card('9', '♦', 9), Card('5', '♠', 5), Card('3', '♣', 3)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker, defender = self.socket(self.users[0]), self.socket(self.users[1])
        self.assertTrue(attacker.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0},
        }, callback=True)['ok'])
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(),
                               self.room.turn_duration_seconds, delta=2)
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertIsNone(manager.get_game(self.game_id).state.official_event)
        arena_attacker = self.client(self.users[0]).get('/api/arena/player').get_json()
        self.assertTrue(arena_attacker['player']['can_claim'])
        self.assertIsNone(arena_attacker['player']['turn_token'])
        self.assertTrue(arena_attacker['player']['claim_token'])
        self.assertNotIn('hand', arena_attacker['players'][1])
        self.assertTrue(attacker.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'claim', 'data': {},
        }, callback=True)['ok'])
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), 7, delta=2)
        deadline = self.room.turn_deadline
        self.assertTrue(defender.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'defend', 'data': {'card_indices': [0, 1]},
        }, callback=True)['ok'])
        state = manager.get_game(self.game_id).get_state()
        self.assertEqual(state['official_event']['code'], 'wrong_defense')
        self.assertEqual(len(state['hands'][1]), 4)
        arena_defender = self.client(self.users[1]).get('/api/arena/player').get_json()
        self.assertEqual(arena_defender['player']['penalty_locked_indices'], [3])
        self.assertEqual(self.room.turn_deadline, deadline)
        self.assertTrue(defender.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'draw', 'data': {},
        }, callback=True)['ok'])
        self.assertEqual(manager.get_game(self.game_id).state.winner, 0)
        db.session.refresh(self.match)
        self.assertTrue(self.match.official_ruling)
        player_ruling = self.client(self.users[0]).get(
            f'/api/tournaments/{self.tournament.id}/matches/{self.match.id}/ruling'
        ).get_json()['ruling']
        self.assertEqual(player_ruling['winner_id'], self.users[0].id)
        self.assertEqual(len(player_ruling['players']), 2)
        self.assertIn('cards', player_ruling['players'][0])
        self.assertEqual(len(player_ruling['penalties']), 1)
        self.assertEqual(player_ruling['penalties'][0]['player'], self.users[1].username)
        guest_ruling = self.guest.get(
            f'/api/tournaments/{self.tournament.id}/matches/{self.match.id}/ruling'
        ).get_json()['ruling']
        self.assertNotIn('cards', guest_ruling['players'][0])
        self.assertNotIn('A♦', guest_ruling['message'])

    def test_advanced_attack_claim_clock_is_separate_and_private(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('5', '♥', 5), Card('4', '♦', 4)]
        self.engine.players[1].hand = [Card('2', '♣', 2), Card('3', '♠', 3), Card('7', '♥', 7)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker, defender = self.socket(self.users[0]), self.socket(self.users[1])
        self.assertTrue(attacker.emit('game_action', {'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0}}, callback=True)['ok'])
        self.assertAlmostEqual((self.room.claim_deadline - datetime.utcnow()).total_seconds(), 7, delta=2)
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), self.room.turn_duration_seconds, delta=2)
        bracket_attacker = live_player_state(manager.get_game(self.game_id).get_state(), 0, self.room)
        self.assertIsNone(bracket_attacker['claim_eligible'])
        self.assertIsNotNone(bracket_attacker['claim_deadline'])
        arena_attacker = self.client(self.users[0]).get('/api/arena/player').get_json()
        self.assertTrue(arena_attacker['player']['can_claim'])
        self.assertIsNotNone(arena_attacker['claim_deadline'])
        self.assertIsNone(self.client(self.users[1]).get('/api/arena/player').get_json()['claim_eligible'])
        self.room.claim_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertEqual(manager.get_game(self.game_id).state.phase, 'DEFENSE')
        self.assertIsNone(self.room.claim_deadline)
        late_claim = attacker.emit('game_action', {'room_code': 'WATCH1', 'action': 'claim', 'data': {}}, callback=True)
        self.assertIn('claim window has ended', late_claim['error'].lower())
        self.assertIsNone(manager.get_game(self.game_id).state.official_event)
        self.assertTrue(defender.emit('game_action', {'room_code': 'WATCH1', 'action': 'defend', 'data': {'card_indices': [0, 1]}}, callback=True)['ok'])
        self.assertIsNone(manager.get_game(self.game_id).state.official_event)

    def test_winning_attack_early_defense_cancels_claim_without_card(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('5', '♥', 5), Card('A', '♦', 1), Card('2', '♣', 2)]
        self.engine.players[1].hand = [Card('2', '♣', 2), Card('3', '♠', 3), Card('7', '♥', 7)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker, defender = self.socket(self.users[0]), self.socket(self.users[1])
        self.assertTrue(attacker.emit('game_action', {'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0}}, callback=True)['ok'])
        private = masked_player_state(manager.get_game(self.game_id).get_state(), 1)
        self.assertIsNone(private['claim_eligible'])
        self.assertIsNone(private['claim_kind'])
        self.assertTrue(defender.emit('game_action', {'room_code': 'WATCH1', 'action': 'defend', 'data': {'card_indices': [0, 1]}}, callback=True)['ok'])
        state = manager.get_game(self.game_id).get_state()
        self.assertEqual(state['phase'], 'ATTACK')
        self.assertEqual(state['turn_actor'], 1)
        self.assertEqual(len(state['hands'][0]), 2)
        self.assertIsNone(self.room.claim_deadline)
        self.assertIsNone(state['official_event'])

    def test_winning_claim_clock_expires_before_defender_turn_clock(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('5', '♥', 5), Card('A', '♦', 1), Card('2', '♣', 2)]
        self.engine.players[1].hand = [Card('4', '♠', 4), Card('7', '♥', 7)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker = self.socket(self.users[0])
        self.assertTrue(attacker.emit('game_action', {'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0}}, callback=True)['ok'])
        self.assertEqual(self.room.turn_deadline > self.room.claim_deadline, True)
        self.room.claim_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        state = manager.get_game(self.game_id).get_state()
        self.assertEqual(state['official_event']['code'], 'missed_claim')
        self.assertEqual(state['turn_actor'], 1)
        self.assertEqual(len(state['hands'][0]), 2)
        self.assertIsNone(self.room.claim_deadline)

    def test_four_left_after_five_attack_has_no_automatic_penalty(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('5', '♥', 5), Card('4', '♦', 4)]
        self.engine.players[1].hand = [Card('2', '♣', 2), Card('3', '♠', 3), Card('7', '♥', 7)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker, defender = self.socket(self.users[0]), self.socket(self.users[1])
        self.assertTrue(attacker.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0},
        }, callback=True)['ok'])
        state = manager.get_game(self.game_id).get_state()
        self.assertIsNone(state['claim_eligible'])
        self.assertIsNone(state['official_event'])
        self.assertEqual(len(manager.get_game(self.game_id).players[0].hand), 1)
        self.assertTrue(defender.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'defend', 'data': {'card_indices': [0, 1]},
        }, callback=True)['ok'])
        self.assertIsNone(manager.get_game(self.game_id).state.official_event)

    def test_advanced_selection_deadline_keeps_partial_picks_and_starts_match(self):
        manager.delete_game(self.game_id)
        self.game_id, _ = manager.create_game('local', card_count=6, game_level=2)
        engine = manager.get_game(self.game_id)
        self.assertTrue(engine.set_starting_draft(0, ['A', '2', 'Q'])['ok'])
        manager.update_game(self.game_id, engine)
        self.room.game_id = self.game_id
        self.room.current_turn_player = None
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        self.tournament.game_level = 2
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        state = manager.get_game(self.game_id).get_state()
        self.assertEqual(state['phase'], 'ATTACK')
        self.assertEqual([card[0] for card in state['hands'][0][:3]], ['A', '2', 'Q'])
        self.assertEqual([len(state['hands'][seat]) for seat in (0, 1)], [6, 6])
        self.assertEqual(self.room.current_turn_player, self.users[0].id)

    def test_missed_claim_gives_low_only_defender_seven_seconds_to_claim(self):
        self.tournament.game_level = 2
        self.engine.state.game_level = 2
        self.engine.players[0].hand = [Card('Q', '♥', 12), Card('A', '♦', 1), Card('2', '♣', 2)]
        self.engine.players[1].hand = [Card('A', '♠', 1), Card('2', '♥', 2)]
        manager.update_game(self.game_id, self.engine)
        db.session.commit()
        attacker = self.socket(self.users[0])
        self.assertTrue(attacker.emit('game_action', {
            'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0},
        }, callback=True)['ok'])
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        state = manager.get_game(self.game_id).get_state()
        self.assertEqual((state['phase'], state['attacker'], state['claim_eligible']), ('CLAIM', 1, 1))
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), 7, delta=2)

    def test_guest_page_and_snapshot_have_only_public_state(self):
        response = self.guest.get('/watch/WATCH1')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Both players', response.data)
        self.assertIn(b'Watch other games', response.data)
        self.assertIn(f'href="/tournaments/{self.tournament.id}/bracket"'.encode(), response.data)
        self.assertIn(b'href="/tournaments?create=1"', response.data)
        self.assertIn(b'id="match-completed"', response.data)
        response = self.guest.get('/api/watch/WATCH1')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        payload = response.get_json(); self.assert_private(payload)
        self.assertEqual([p['hand_count'] for p in payload['players']], [3, 3])

    def test_credit_medals_follow_players_into_game_bracket_and_arena(self):
        first, second = (user.player for user in self.users[:2])
        first.promotional_credit_balance = 123.45
        second.promotional_credit_balance = 50
        first.real_balance = 937.16
        db.session.commit()

        page = self.client(self.users[0]).get('/game/WATCH1')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Gold rank, 123.45 credits', page.data)
        self.assertIn(b'Silver rank, 50 credits', page.data)
        self.assertNotIn(b'937.16', page.data)

        watch = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertEqual(watch['players'][0]['credit']['credit_points'], 123.45)
        self.assertEqual(watch['players'][1]['credit']['credit_rank']['slug'], 'silver')
        self.assert_private(watch)
        self.assertNotIn('937.16', json.dumps(watch))

        overview = self.guest.get(f'/api/tournaments/{self.tournament.id}/overview').get_json()
        self.assertEqual(overview['rounds'][0]['matches'][0]['player1_credit']['credit_rank']['slug'], 'gold')
        self.assertEqual(overview['matches'][0]['player2_credit']['credit_points'], 50)

        client = self.socket(self.users[1])
        client.emit('reconnect_to_room', {'room_code': 'WATCH1'})
        update = [message['args'][0] for message in client.get_received() if message['name'] == 'game_update'][-1]
        self.assertEqual(update['your_credit']['credit_points'], 50)
        self.assertEqual(update['opponent_credit']['credit_points'], 123.45)

    def test_guests_and_logged_in_outsiders_cannot_read_or_mutate_player_api(self):
        for client in (self.guest, self.client(self.users[2])):
            for suffix in ('state', 'player_details', 'leaderboard'):
                self.assertEqual(client.get(f'/api/game/{self.game_id}/{suffix}').status_code, 403)
            for suffix in ('start', 'attack', 'defend', 'draw', 'rule8/drop', 'rule8/crash'):
                self.assertEqual(client.post(f'/api/game/{self.game_id}/{suffix}', json={}).status_code, 403)
        self.assertEqual(self.client(self.users[0]).post(f'/api/game/{self.game_id}/attack', json={'index':0}).status_code, 409)
        self.assertEqual(manager.get_game(self.game_id).get_state()['phase'], 'ATTACK')

    def test_players_only_receive_their_own_hand_via_http(self):
        for index, user in enumerate(self.users[:2]):
            client = self.client(user)
            payload = client.get(f'/api/game/{self.game_id}/state').get_json()
            self.assertEqual(set(payload['hands']), {str(index)})
            self.assertNotIn('hand', payload['players'][1-index])
            payload = client.get(f'/api/game/{self.game_id}/leaderboard').get_json()
            self.assertNotIn('"hand"', json.dumps(payload))

    def test_completed_player_state_reveals_only_winners_cards(self):
        state = self.engine.get_state()
        state.update(game_over=True, phase='GAME_OVER', winner=1)
        payload = masked_player_state(state)

        self.assertEqual(payload['winner_hand'], state['hands'][1])
        self.assertEqual(payload['hands'], {})
        self.assertNotIn('hand', payload['players'][0])
        self.assertNotIn('hand', payload['players'][1])

    def test_private_games_and_cancelled_events_are_not_watchable(self):
        self.assertIn(b'id="watchLiveGameBtn" href="/live" hidden', self.guest.get('/tournaments').data)
        self.room.is_tournament_game = False; db.session.commit()
        self.assertEqual(self.guest.get('/watch/WATCH1').status_code, 404)
        self.assertEqual(self.guest.get('/api/watch/WATCH1').status_code, 404)
        client = self.socket(); self.assertFalse(client.emit('watch_game', {'room_code':'WATCH1'}, callback=True)['ok'])
        self.room.is_tournament_game = True; self.tournament.status = 'cancelled'; db.session.commit()
        self.assertEqual(self.guest.get('/api/watch/WATCH1').status_code, 404)
        live = self.guest.get('/api/live').get_json()
        self.assertEqual(live['scene'], 'standby')
        self.assertNotIn('match_id', live)
        self.assertNotIn(self.match.id, [match['id'] for match in list_live_options()['matches']])
        self.tournament.status = 'in_progress'; self.match.status = 'cancelled'; db.session.commit()
        self.assertEqual(self.guest.get('/api/live').get_json()['scene'], 'standby')
        self.match.status = 'in_progress'; self.room.status = 'cancelled'; db.session.commit()
        self.assertEqual(self.guest.get('/api/live').get_json()['scene'], 'standby')

    def test_live_attack_is_public_and_socket_results_do_not_reveal_hands(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'})
        initial = self.public_packet(viewer)
        actor = self.socket(self.users[0])
        actor.emit('game_action', {'room_code':'WATCH1', 'action':'attack', 'data':{'index':0}})
        payload = self.public_packet(viewer); self.assert_private(payload)
        self.assertEqual(payload['attack_card'], '7♥')
        self.assertEqual(payload['players'][0]['hand_count'], 2)
        self.assertGreater(payload['version'], initial['version'])
        self.assertIn('attacked with 7♥', payload['events'][-1]['text'])
        packets = actor.get_received()
        self.assertNotIn('2♣', json.dumps(packets, ensure_ascii=False))
        self.assertNotIn('3♣', json.dumps(packets, ensure_ascii=False))
        viewer.emit('leave_watch_game')
        publish_spectator_update(socketio, self.room, self.engine.get_state(), action='resumed')
        self.assertFalse(any(p['name']=='spectator_update' for p in viewer.get_received()))

    def test_spectators_cannot_play_pause_resume_or_reconnect_as_players(self):
        for user in (None, self.users[2]):
            viewer = self.socket(user); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
            for event, data in (
                ('game_action', {'action':'attack','data':{'index':0}}),
                ('request_pause', {}), ('approve_pause', {'approved':True}),
                ('resume_game', {}), ('reconnect_to_room', {}),
            ):
                viewer.emit(event, dict(room_code='WATCH1', **data))
            self.assertEqual(manager.get_game(self.game_id).get_state()['phase'], 'ATTACK')
            db.session.refresh(self.room); self.assertEqual(self.room.status, 'in_progress')

    def test_watch_disconnect_does_not_mark_player_offline(self):
        viewer = self.socket(self.users[0]); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.disconnect()
        db.session.refresh(self.room); self.assertTrue(self.room.player1_connected)

    def test_pause_resume_and_resubscribe_send_fresh_public_snapshots(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        player = self.socket(self.users[1]); player.emit('approve_pause', {'room_code':'WATCH1','approved':True})
        self.assertEqual(self.public_packet(viewer)['status'], 'paused')
        player.emit('resume_game', {'room_code':'WATCH1'})
        self.assertEqual(self.public_packet(viewer)['status'], 'in_progress')
        viewer.emit('watch_game', {'room_code':'WATCH1'})
        self.assert_private(self.public_packet(viewer))

    def test_finished_match_never_reveals_hands_and_survives_engine_expiry(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        state = self.engine.get_state(); state['winner'] = 0; state['game_over'] = True
        with patch('controllers.tournament_controller.record_tournament_match_result', return_value=(None,None)):
            handle_game_over(self.room, state, socketio)
        payload = self.public_packet(viewer); self.assert_private(payload)
        self.assertEqual(payload['status'], 'completed'); self.assertEqual(payload['winner_index'], 0)
        manager.delete_game(self.game_id)
        payload = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertEqual(payload['status'], 'completed'); self.assert_private(payload)

    def test_expired_engine_is_reported_without_fabricating_hands(self):
        manager.delete_game(self.game_id)
        payload = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertFalse(payload['available'])
        self.assertEqual([p['hand_count'] for p in payload['players']], [None,None])

    def test_expired_room_without_engine_is_left_for_review_and_logged_once(self):
        manager.delete_game(self.game_id)
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=120)
        db.session.commit()
        _missing_game_last_log.clear()
        with patch('builtins.print') as output:
            process_expired_room_turns(socketio, manager)
            process_expired_room_turns(socketio, manager)
        missing = [call for call in output.call_args_list if 'Missing game state' in str(call)]
        self.assertEqual(len(missing), 1)
        db.session.refresh(self.room)
        self.assertEqual(self.room.status, 'in_progress')

    def test_empty_turn_sweep_releases_read_transaction(self):
        self.room.turn_deadline = datetime.utcnow() + timedelta(minutes=5)
        db.session.commit()
        process_expired_room_turns(socketio, manager)
        self.assertFalse(db.session().in_transaction())

    def test_incident_recovery_pauses_then_resumes_same_cards_with_fresh_turn(self):
        import tools.pause_stalled_room_782 as recovery

        engine = manager.get_game(self.game_id)
        engine.players[0].hand = []
        engine.state.phase = 'ATTACK'
        engine.state.game_level = 2
        engine.state.attacker = 1
        engine.state.defender = 0
        held = {(card.rank, card.suit) for card in engine.players[1].hand}
        engine.deck.cards = [card for card in engine.deck.cards
                             if (card.rank, card.suit) not in held]
        manager.update_game(self.game_id, engine)
        before = engine.get_state()['hands']
        self.room.bet_type = 'tournament'
        self.room.turn_duration_seconds = 60
        self.room.current_turn_player = self.users[1].id
        # A reconnect may refresh the turn deadline while the game remains
        # stuck in exactly the same state; the operator can still pause it.
        self.room.turn_deadline = datetime.utcnow() + timedelta(seconds=60)
        db.session.commit()

        with patch.object(recovery, 'ROOM_ID', self.room.id), \
             patch.object(recovery, 'MATCH_ID', self.match.id), \
             patch.object(recovery, 'ROOM_CODE', self.room.room_code), \
             patch.object(recovery, 'PLAYER_IDS', (self.users[0].id, self.users[1].id)), \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(sys, 'argv', ['pause_stalled_room_782.py', '--pause']):
            recovery.main()
        db.session.refresh(self.room)
        self.assertEqual(self.room.status, 'paused')
        self.assertEqual(manager.get_game(self.game_id).get_state()['hands'], before)

        with patch.object(recovery, 'ROOM_ID', self.room.id), \
             patch.object(recovery, 'MATCH_ID', self.match.id), \
             patch.object(recovery, 'ROOM_CODE', self.room.room_code), \
             patch.object(recovery, 'PLAYER_IDS', (self.users[0].id, self.users[1].id)), \
             patch.dict(os.environ, {}, clear=False), \
             patch.object(sys, 'argv', ['pause_stalled_room_782.py', '--resume', '--both-ready']):
            recovery.main()
        db.session.refresh(self.room)
        self.assertEqual(self.room.status, 'in_progress')
        self.assertEqual(manager.get_game(self.game_id).get_state()['hands'], before)
        self.assertEqual(self.room.current_turn_player, self.users[1].id)
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(),
                               self.room.turn_duration_seconds, delta=3)

    def test_failed_defense_and_draw_results_cannot_leak_private_cards(self):
        failed = {'error':'Wrong sum','cards_played':['2♣','3♣'],'hands':{0:['K♥'],1:['J♠']}}
        self.assertEqual(player_action_result(failed, False), None)
        self.assertEqual(player_action_result(failed, True), {'error':'Wrong sum'})
        wrapped = {'results':{'ok':True}, 'ui_state':{'hands':{0:['K♥'],1:['J♠']}}}
        self.assertEqual(player_action_result(wrapped, True), {'ok':True})

    def test_expired_turn_reaches_spectators_without_playing_a_card(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        self.room.turn_deadline = datetime.utcnow()-timedelta(seconds=120); db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        payload = self.public_packet(viewer); self.assert_private(payload)
        self.assertIsNone(payload['attack_card'])
        self.assertEqual(self.room.current_turn_player, self.users[1].id)

    def test_timeout_ignores_turn_with_a_refreshed_deadline(self):
        cutoff = datetime.utcnow()
        self.room.turn_deadline = cutoff + timedelta(seconds=120)
        db.session.commit()
        before = manager.get_game(self.game_id).get_state()

        _auto_play_expired_room(socketio, manager, self.room, cutoff)

        self.assertEqual(manager.get_game(self.game_id).get_state(), before)
        self.assertEqual(self.room.turn_deadline, cutoff + timedelta(seconds=120))

    def _offer_live_roll(self):
        engine = manager.get_game(self.game_id)
        self.assertNotIn('error', engine.attack(0, 1))
        manager.update_game(self.game_id, engine)
        self.room.current_turn_player = self.users[1].id
        self.room.player2_connected = False
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertEqual(self.room.active_roll_status, 'offered')
        self.assertIsNotNone(manager.get_game(self.game_id).state.attack_card)

    def test_offline_defense_roll_preserves_attack_then_awards_no_show(self):
        self._offer_live_roll()
        attacker = self.socket(self.users[0])
        self.assertEqual(attacker.emit('active_roll_decision', {
            'room_code': 'WATCH1', 'accept': True,
        }, callback=True), {'ok': True})
        self.assertEqual(self.room.active_roll_status, 'rolling')
        self.assertAlmostEqual((self.room.turn_deadline - datetime.utcnow()).total_seconds(), 180, delta=3)
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        with patch('controllers.tournament_controller.record_tournament_match_result', return_value=(None, None)) as record:
            _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertEqual(self.room.status, 'completed')
        self.assertEqual(self.room.winner_id, self.users[0].id)
        self.assertEqual(record.call_args.kwargs['win_type'], 'no_show')
        self.assertIn('three-minute roll period', json.loads(self.match.official_ruling)['reason'])
        self.assertIsNone(self.room.active_roll_status)

    def test_defender_draw_cancels_roll_even_after_reconnect(self):
        self._offer_live_roll()
        attacker = self.socket(self.users[0])
        attacker.emit('active_roll_decision', {'room_code': 'WATCH1', 'accept': True}, callback=True)
        defender = self.socket(self.users[1])
        defender.emit('reconnect_to_room', {'room_code': 'WATCH1'})
        self.assertEqual(self.room.active_roll_status, 'rolling')
        result = defender.emit('game_action', {'room_code': 'WATCH1', 'action': 'draw', 'data': {}}, callback=True)
        self.assertEqual(result, {'ok': True})
        self.assertIsNone(self.room.active_roll_status)
        self.assertNotEqual(self.room.status, 'completed')

    def test_valid_defense_cancels_roll(self):
        engine = manager.get_game(self.game_id)
        engine.players[1].hand.append(Card('Q', 'S', 12))
        manager.update_game(self.game_id, engine)
        self._offer_live_roll()
        attacker = self.socket(self.users[0])
        attacker.emit('active_roll_decision', {'room_code': 'WATCH1', 'accept': True}, callback=True)
        defender = self.socket(self.users[1])
        result = defender.emit('game_action', {'room_code': 'WATCH1', 'action': 'defend',
                                               'data': {'card_indices': [0, 2]}}, callback=True)
        self.assertEqual(result, {'ok': True})
        self.assertIsNone(self.room.active_roll_status)
        self.assertEqual(manager.get_game(self.game_id).state.phase, 'ATTACK')

    def test_roll_offer_expires_into_ordinary_defense_timeout(self):
        self._offer_live_roll()
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertIsNone(self.room.active_roll_status)
        self.assertIsNone(manager.get_game(self.game_id).state.attack_card)

    def test_roll_is_not_offered_while_defender_connected(self):
        engine = manager.get_game(self.game_id)
        engine.attack(0, 1)
        manager.update_game(self.game_id, engine)
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertIsNone(self.room.active_roll_status)
        self.assertIsNone(manager.get_game(self.game_id).state.attack_card)

    def test_level_one_due_win_precedes_roll_offer(self):
        engine = manager.get_game(self.game_id)
        engine.players[0].hand = [Card('A', 'S', 1), Card('2', 'S', 2), Card('K', 'S', 13)]
        engine.attack(0, 2)
        manager.update_game(self.game_id, engine)
        self.room.player2_connected = False
        self.room.turn_deadline = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
        with patch('controllers.tournament_controller.record_tournament_match_result', return_value=(None, None)):
            _auto_play_expired_room(socketio, manager, self.room, datetime.utcnow())
        self.assertIsNone(self.room.active_roll_status)
        self.assertEqual(self.room.status, 'completed')

    def test_prestart_roll_cannot_resolve_an_active_match(self):
        with self.assertRaisesRegex(ValueError, 'started'):
            _start_roll(self.match, self.users[0].id)
        stale = MatchRoll(match_id=self.match.id, requested_by=self.users[0].id,
                          deadline=datetime.utcnow() - timedelta(seconds=1), status='rolling')
        db.session.add(stale)
        db.session.commit()
        self.assertIsNone(_resolve_roll(stale))
        self.assertEqual(stale.status, 'cancelled')
        self.assertEqual(self.match.status, 'in_progress')

    def test_referee_roll_notice_confirmation_persists_per_player(self):
        first = self.socket(self.users[0])
        second = self.socket(self.users[1])
        state = manager.get_game(self.game_id).get_state()
        self.assertFalse(live_player_state(state, 0, self.room)['roll_notice_acknowledged'])
        arena_before = get_live_payload(manager, player_id=self.users[0].id, tournament_id=self.tournament.id)
        self.assertFalse(arena_before['player']['roll_notice_acknowledged'])
        self.assertEqual(first.emit('acknowledge_roll_notice', {}, callback=True), {'ok': True})
        db.session.refresh(self.users[0])
        self.assertIsNotNone(self.users[0].roll_notice_acknowledged_at)
        confirmed_at = self.users[0].roll_notice_acknowledged_at
        self.assertEqual(first.emit('acknowledge_roll_notice', {}, callback=True), {'ok': True})
        db.session.refresh(self.users[0])
        self.assertEqual(self.users[0].roll_notice_acknowledged_at, confirmed_at)
        self.assertTrue(live_player_state(state, 0, self.room)['roll_notice_acknowledged'])
        arena_after = get_live_payload(manager, player_id=self.users[0].id, tournament_id=self.tournament.id)
        self.assertTrue(arena_after['player']['roll_notice_acknowledged'])
        self.assertFalse(live_player_state(state, 1, self.room)['roll_notice_acknowledged'])
        self.assertEqual(second.emit('acknowledge_roll_notice', {}, callback=True), {'ok': True})
        self.assertTrue(live_player_state(state, 1, self.room)['roll_notice_acknowledged'])

    def test_live_match_metadata_has_watch_links(self):
        payload = self.guest.get(f'/api/tournaments/{self.tournament.id}/overview').get_json()
        self.assertEqual(payload['matches'][0]['watch_url'], '/watch/WATCH1')
        html = self.guest.get(f'/spectators/tournaments/{self.tournament.id}').get_data(as_text=True)
        self.assertIn('live-fixtures', html)

    def test_tournament_trail_keeps_the_correct_turn_after_reconnect_pass_and_crash(self):
        engine = manager.get_game(self.game_id)
        engine.players[0].hand = [
            Card('A', '♠', 1), Card('2', '♠', 2), Card('2', '♦', 2),
            Card('3', '♥', 3), Card('A', '♦', 1),
        ]
        engine.players[1].hand = [Card('2', '♥', 2), Card('8', '♣', 8)]
        engine.deck.cards.append(Card('K', '♦', 13))
        manager.update_game(self.game_id, engine)
        attacker = self.socket(self.users[0])
        defender = self.socket(self.users[1])

        def move(client, action, **data):
            return client.emit('game_action', {
                'room_code': 'WATCH1', 'action': action, 'data': data,
            }, callback=True)

        self.assertTrue(move(attacker, 'rule8_drop', value=1)['ok'])
        self.assertEqual(move(attacker, 'rule8_drop', value=2)['error'], 'Not your turn')
        for seat, client in enumerate((attacker, defender)):
            client.get_received()
            client.emit('reconnect_to_room', {'room_code': 'WATCH1'})
            update = [p['args'][0] for p in client.get_received() if p['name'] == 'game_update'][-1]
            self.assertEqual(update['is_my_turn'], seat == 1)
            self.assertEqual(update['game_state']['trail_value'], 1)
            self.assertNotIn('hand', update['game_state']['players'][1 - seat])

        self.assertTrue(move(defender, 'rule8_crash', crash=False)['ok'])
        db.session.refresh(self.room)
        self.assertEqual(self.room.current_turn_player, self.users[0].id)
        self.assertIsNone(manager.get_game(self.game_id).state.trail_value)
        self.assertTrue(move(attacker, 'rule8_drop', value=2)['ok'])
        self.assertTrue(move(defender, 'rule8_crash', crash=True)['ok'])
        db.session.refresh(self.room)
        self.assertEqual(self.room.current_turn_player, self.users[1].id)
        self.assertTrue(move(defender, 'attack', index=1)['ok'])

    def test_final_trail_response_timeout_records_a_trail_win(self):
        engine = manager.get_game(self.game_id)
        engine.players[0].hand = [Card('A', '♠', 1), Card('2', '♠', 2), Card('2', '♦', 2), Card('3', '♥', 3)]
        self.assertTrue(engine.reconcile_rule_8())
        engine.rule_8_drop(0, 1)
        manager.update_game(self.game_id, engine)
        defender = self.socket(self.users[1])
        defender.emit('reconnect_to_room', {'room_code': 'WATCH1'})
        defender.get_received()
        cutoff = datetime.utcnow()
        self.room.turn_deadline = cutoff - timedelta(seconds=1)
        db.session.commit()

        with patch('controllers.tournament_controller.record_tournament_match_result', return_value=(None, None)) as record:
            _auto_play_expired_room(socketio, manager, self.room, cutoff)
        self.assertEqual(record.call_args.kwargs['win_type'], 'trail')
        packets = defender.get_received()
        timeout = next(p['args'][0] for p in packets if p['name'] == 'turn_timeout')
        game_over = next(p['args'][0] for p in packets if p['name'] == 'game_over')
        self.assertEqual(timeout['player_index'], 1)
        self.assertEqual(game_over['winner_index'], 0)
        self.assertEqual(game_over['state']['win_type'], 'trail')

    def test_drawn_card_is_private_and_public_history_is_bounded(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        attacker = self.socket(self.users[0])
        attacker.emit('game_action', {'room_code':'WATCH1','action':'attack','data':{'index':0}})
        viewer.get_received(); attacker.get_received()
        engine = manager.get_game(self.game_id)
        engine.deck.cards.append(Card('A', '♦', 1)); manager.update_game(self.game_id, engine)
        defender = self.socket(self.users[1])
        defender.emit('game_action', {'room_code':'WATCH1','action':'draw','data':{}})
        payload = self.public_packet(viewer); self.assert_private(payload)
        self.assertNotIn('A♦', json.dumps(payload, ensure_ascii=False))
        self.assertNotIn('A♦', json.dumps(attacker.get_received(), ensure_ascii=False))
        self.assertEqual(payload['players'][1]['hand_count'], 4)
        for _ in range(14): publish_spectator_update(socketio, self.room, action='resumed')
        self.assertEqual(len(get_public_snapshot(self.room, manager)['events']), 12)

    def test_failed_defense_does_not_publish_unplayed_cards(self):
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        attacker = self.socket(self.users[0])
        attacker.emit('game_action', {'room_code':'WATCH1','action':'attack','data':{'index':0}})
        viewer.get_received(); attacker.get_received()
        defender = self.socket(self.users[1])
        deadline = datetime.utcnow() + timedelta(seconds=20)
        self.room.turn_deadline = deadline
        db.session.commit()
        defender.emit('game_action', {'room_code':'WATCH1','action':'defend','data':{'card_indices':[0,1]}})
        db.session.refresh(self.room)
        self.assertEqual(self.room.turn_deadline, deadline)
        updates = [packet['args'][0] for packet in defender.get_received() if packet['name'] == 'game_update']
        self.assertTrue(updates)
        self.assertEqual(updates[-1]['turn_deadline'], deadline.isoformat())
        self.assertFalse(any(p['name']=='spectator_update' for p in viewer.get_received()))
        text = json.dumps(attacker.get_received(), ensure_ascii=False)
        self.assertNotIn('2♣', text); self.assertNotIn('3♣', text)

    def test_spectator_storage_outage_does_not_interrupt_player_move(self):
        actor = self.socket(self.users[0])
        with patch('services.spectator_service._save', side_effect=RuntimeError('test outage')):
            actor.emit('game_action', {'room_code':'WATCH1','action':'attack','data':{'index':0}})
        self.assertEqual(manager.get_game(self.game_id).get_state()['attack_card'], '7♥')
        self.assertTrue(any(p['name']=='game_update' for p in actor.get_received()))

    def prepare_eight_exchange(self):
        engine = manager.get_game(self.game_id)
        engine.players[0].hand[0] = Card('8', '♥', 8)
        engine.players[1].hand[1] = Card('6', '♦', 6)
        manager.update_game(self.game_id, engine)
        viewer = self.socket(); viewer.emit('watch_game', {'room_code':'WATCH1'}); viewer.get_received()
        attacker = self.socket(self.users[0]); defender = self.socket(self.users[1])
        attacker.emit('game_action', {'room_code':'WATCH1','action':'attack','data':{'index':0}})
        attack = self.public_packet(viewer)
        return viewer, attacker, defender, attack

    def test_eight_attack_and_two_six_defense_stay_together_until_next_attack(self):
        viewer, attacker, defender, attack = self.prepare_eight_exchange()
        self.room.turn_deadline = datetime.utcnow() + timedelta(seconds=20)
        db.session.commit()
        self.assertEqual(attack['exchange']['attack_card'], '8♥')
        self.assertEqual(attack['exchange']['outcome'], 'pending')
        defender.emit('game_action', {'room_code':'WATCH1','action':'defend','data':{'card_indices':[0,1]}})
        db.session.refresh(self.room)
        self.assertAlmostEqual(
            (self.room.turn_deadline - datetime.utcnow()).total_seconds(),
            self.room.turn_duration_seconds, delta=5,
        )
        defended = self.public_packet(viewer)
        exchange = defended['exchange']
        self.assertEqual(exchange['attack_card'], '8♥')
        self.assertEqual(exchange['defense_cards'], ['2♣','6♦'])
        self.assertEqual(exchange['target_value'], 8)
        self.assertEqual(exchange['id'], attack['exchange']['id'])
        self.assertEqual((exchange['attacker_index'], exchange['defender_index']), (0,1))
        self.assertEqual(exchange['outcome'], 'defended')
        self.assertIn('2 + 6 = 8', defended['events'][-1]['text'])
        reconnected = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertEqual(reconnected['exchange'], exchange)
        for private in ('K♥','Q♥','J♠','"hands"','"hand"'):
            self.assertNotIn(private, json.dumps(reconnected, ensure_ascii=False))
        defender.emit('game_action', {'room_code':'WATCH1','action':'attack','data':{'index':0}})
        next_attack = self.public_packet(viewer)
        self.assertEqual(next_attack['exchange']['attack_card'], 'J♠')
        self.assertEqual(next_attack['exchange']['defense_cards'], [])
        self.assertNotEqual(next_attack['exchange']['id'], exchange['id'])
        self.assertTrue(any('2 + 6 = 8' in event['text'] for event in next_attack['events']))

    def test_first_update_can_reconstruct_defense_in_an_already_running_match(self):
        engine = manager.get_game(self.game_id)
        engine.players[0].hand[0] = Card('8', '♥', 8)
        engine.players[1].hand[1] = Card('6', '♦', 6)
        engine.attack(0, 0); manager.update_game(self.game_id, engine)
        _cache.clear()
        defender = self.socket(self.users[1])
        defender.emit('game_action', {'room_code':'WATCH1','action':'defend','data':{'card_indices':[0,1]}})
        payload = self.guest.get('/api/watch/WATCH1').get_json()
        self.assertEqual(payload['exchange']['attack_card'], '8♥')
        self.assertEqual(payload['exchange']['defense_cards'], ['2♣','6♦'])

    def test_draw_keeps_attack_visible_without_exposing_drawn_card(self):
        viewer, attacker, defender, attack = self.prepare_eight_exchange()
        engine = manager.get_game(self.game_id)
        engine.deck.cards.append(Card('A','♦',1)); manager.update_game(self.game_id, engine)
        defender.emit('game_action', {'room_code':'WATCH1','action':'draw','data':{}})
        payload = self.public_packet(viewer)
        self.assertEqual(payload['exchange']['attack_card'], '8♥')
        self.assertEqual(payload['exchange']['outcome'], 'drew')
        self.assertEqual(payload['exchange']['defense_cards'], [])
        self.assertNotIn('A♦', json.dumps(payload, ensure_ascii=False))
        self.assertIn('drew a hidden card', payload['events'][-1]['text'])

    def test_winning_defense_retains_the_complete_public_exchange(self):
        viewer, attacker, defender, attack = self.prepare_eight_exchange()
        engine = manager.get_game(self.game_id)
        engine.players[1].hand[2] = Card('A','♠',1); manager.update_game(self.game_id, engine)
        with patch('controllers.tournament_controller.record_tournament_match_result', return_value=(None,None)):
            defender.emit('game_action', {'room_code':'WATCH1','action':'defend','data':{'card_indices':[0,1]}})
        payload = self.public_packet(viewer)
        self.assertEqual(payload['status'], 'completed')
        self.assertEqual(payload['exchange']['outcome'], 'defended')
        self.assertEqual(payload['exchange']['defense_cards'], ['2♣','6♦'])
        self.assertEqual(payload['exchange']['attack_card'], '8♥')
        self.assertNotIn('A♠', json.dumps(payload, ensure_ascii=False))

    def test_defense_uses_actual_attack_if_previous_broadcast_was_missed(self):
        from services.spectator_service import _update_exchange, _exchange_event
        payload = {'version':2, 'players':[{'name':'Lwazi'},{'name':'Sibusiso'}],
                   'exchange':{'attack_card':'7♥','outcome':'pending'}}
        before = {'attack_card':'8♥','attack_card_value':8,'attacker':0,'defender':1}
        _update_exchange(payload, 'defend', 1, ['2♣','6♦'], before, None)
        self.assertEqual(payload['exchange']['attack_card'], '8♥')
        self.assertIn('2 + 6 = 8', _exchange_event(payload, 'defend', 1, ''))
        before = {'attack_card':'J♥','attack_card_value':11,'attacker':0,'defender':1}
        _update_exchange(payload, 'defend', 1, ['A♣','10♦'], before, None)
        self.assertIn('1 + 10 = 11', _exchange_event(payload, 'defend', 1, ''))

    def test_live_output_defaults_to_masked_hands_and_portrait_page(self):
        self.assertEqual(self.guest.get('/live').location, '/arena')
        self.assertEqual(self.guest.get('/live?view=broadcast').location, '/arena?view=broadcast')
        response = self.guest.get('/arena')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'uMshova Dealuxe Live', response.data)
        scoped_page = self.guest.get(f'/arena?tournament_id={self.tournament.id}')
        self.assertIn(f'data-tournament-id="{self.tournament.id}"'.encode(), scoped_page.data)
        self.assertEqual(self.guest.get('/api/arena?tournament_id=invalid').status_code, 400)
        payload = self.guest.get('/api/arena').get_json()
        self.assertEqual(payload['scene'], 'gameplay')
        self.assertFalse(payload['hands_visible'])
        self.assertEqual(payload['hands'], [[], []])
        self.assertNotIn('winner_hand', payload)
        for card in ('K♥', 'Q♥', '2♣', '3♣', 'J♠'):
            self.assertNotIn(card, json.dumps(payload, ensure_ascii=False))

    def test_arena_shows_uploaded_profile_images_without_discovery(self):
        user = self.users[0]
        user.profile_image_path = f'{user.id}/profile_arena.jpg'
        db.session.commit()
        with tempfile.TemporaryDirectory(prefix='arena-avatar-') as upload_folder:
            folder = Path(upload_folder) / str(user.id)
            folder.mkdir()
            (folder / 'profile_arena.jpg').write_bytes(b'arena-avatar')
            with patch.dict(app.config, UPLOAD_FOLDER=upload_folder):
                page = self.guest.get('/arena').get_data(as_text=True)
                self.assertIn('id="avatar-image-0"', page)
                public = self.guest.get('/api/arena').get_json()
                image_url = public['players'][0]['avatar_url']
                self.assertIn(f'/players/{user.id}/profile-image?v=profile_arena.jpg', image_url)
                self.assertIsNone(public['players'][1]['avatar_url'])
                self.assertEqual(self.guest.get(image_url).data, b'arena-avatar')

                profile = DiscoveryProfile(user_id=user.id, is_enabled=False, is_visible=False)
                db.session.add(profile)
                db.session.commit()
                hidden = self.guest.get('/api/arena').get_json()
                self.assertEqual(hidden['players'][0]['avatar_url'], image_url)
                self.assertEqual(self.guest.get(image_url).data, b'arena-avatar')
                player_client = self.client(user)
                private = player_client.get('/api/arena/player').get_json()
                private_url = private['players'][0]['avatar_url']
                self.assertIn(f'/api/game/rooms/WATCH1/players/{user.id}/profile-image', private_url)
                self.assertEqual(player_client.get(private_url).data, b'arena-avatar')

    def test_arena_player_view_is_private_and_bound_to_the_assigned_seat(self):
        private_url = '/api/arena/player'
        self.assertEqual(self.guest.get(private_url).status_code, 401)
        self.assertNotIn('player', self.client(self.users[2]).get(private_url).get_json())
        guest_page = self.guest.get('/arena').data
        self.assertNotIn(b'id="live-player-controls"', guest_page)
        self.assertNotIn(b'id="live-draw-tap"', guest_page)
        hands = self.engine.get_state()['hands']
        for seat, user in enumerate(self.users[:2]):
            client = self.client(user)
            page = client.get('/arena').data
            self.assertIn(b'id="live-player-controls"', page)
            self.assertIn(b'id="live-draw-tap" aria-label="Draw a card" hidden disabled', page)
            self.assertNotIn(b'id="live-player-controls"', client.get('/arena?view=broadcast').data)
            self.assertNotIn('player', client.get('/api/live').get_json())
            response = client.get(private_url)
            self.assertEqual(response.headers['Cache-Control'], 'private, no-store')
            self.assertIn('Cookie', response.vary)
            payload = response.get_json()
            self.assertEqual(payload['player']['seat'], seat)
            self.assertEqual(payload['player_seat'], seat)
            self.assertEqual(payload['player']['hand'], hands[seat])
            self.assertEqual(bool(payload['player']['turn_token']), seat == 0)
            self.assertEqual(payload['hands'], [[], []])
            for card in hands[1 - seat]:
                self.assertNotIn(card, json.dumps(payload, ensure_ascii=False))

        self.room.status = self.match.status = 'paused'
        db.session.commit()
        paused = self.client(self.users[0]).get(private_url).get_json()
        self.assertIsNone(paused['player']['turn_token'])
        self.assertEqual(paused['player']['hand'], hands[0])

        self.match.status = 'scheduled'
        db.session.commit()
        scheduled = self.client(self.users[0]).get(private_url).get_json()
        self.assertNotIn('player', scheduled)
        self.assertEqual(scheduled['scene'], 'assigned')
        self.assertEqual(scheduled['assignment']['bracket_url'], f'/tournaments/{self.tournament.id}/bracket')

    def test_arena_follows_the_players_match_while_the_broadcast_stays_locked(self):
        featured = Tournament(tournament_code='FEATURED', tournament_name='Featured tournament',
                              tournament_type='standard', creator_id=self.users[2].id,
                              max_players=4, status='in_progress')
        fourth = User(username='Fourth', email='fourth@example.test', password_hash='unused')
        db.session.add_all([featured, fourth]); db.session.flush()
        bracket = TournamentBracket(tournament_id=featured.id, round_number=1, round_name='Final',
                                    match_number=1, player1_id=self.users[2].id, player2_id=fourth.id)
        db.session.add(bracket); db.session.flush()
        game_id, _ = manager.create_game('local')
        self.addCleanup(manager.delete_game, game_id)
        room = GameRoom(room_code='FEATURED', tournament_id=featured.id, is_tournament_game=True,
                        status='in_progress', game_id=game_id, player1_id=self.users[2].id,
                        player2_id=fourth.id)
        db.session.add(room); db.session.flush()
        match = TournamentMatch(tournament_id=featured.id, bracket_id=bracket.id, game_room_id=room.id,
                                player1_id=room.player1_id, player2_id=room.player2_id, status='in_progress')
        db.session.add(match); db.session.flush()
        settings = LiveBroadcastSettings(id=1, mode='manual', tournament_id=featured.id,
                                         match_id=match.id, match_locked=True)
        db.session.add(settings)
        self.match.status, self.room.status = 'scheduled', 'waiting'
        db.session.commit()

        client = self.client(self.users[0])
        self.assertEqual(client.get('/api/arena/player').get_json()['scene'], 'assigned')
        self.assertEqual(self.guest.get('/api/arena').get_json()['room_code'], 'FEATURED')
        waiting = self.guest.get(f'/api/arena?tournament_id={self.tournament.id}').get_json()
        self.assertEqual(waiting['scene'], 'upcoming')
        self.assertEqual(waiting['upcoming_tournament']['name'], self.tournament.tournament_name)
        self.match.status = self.room.status = 'in_progress'
        db.session.commit()

        payload = client.get('/api/arena/player').get_json()
        self.assertEqual(payload['room_code'], self.room.room_code)
        self.assertEqual(payload['player']['hand'], self.engine.get_state()['hands'][0])
        self.assertEqual(payload['hands'], [[], []])
        player = self.socket(self.users[0])
        self.assertTrue(player.emit('reconnect_to_room', {
            'room_code': self.room.room_code, 'live_arena': True,
        }, callback=True)['ok'])
        self.assertTrue(player.emit('game_action', {
            'room_code': self.room.room_code, 'live_turn_token': payload['player']['turn_token'],
            'action': 'attack', 'data': {'index': 0},
        }, callback=True)['ok'])
        self.assertEqual(client.get('/api/arena/player').get_json()['attack_card'], '7♥')
        self.assertEqual(client.get('/api/arena').get_json()['room_code'], 'FEATURED')
        scoped = self.guest.get(f'/api/arena?tournament_id={self.tournament.id}').get_json()
        self.assertEqual(scoped['room_code'], self.room.room_code)
        other_event = client.get(f'/api/arena/player?tournament_id={featured.id}').get_json()
        self.assertEqual(other_event['room_code'], 'FEATURED')
        self.assertNotIn('player', other_event)
        self.assertEqual(db.session.get(LiveBroadcastSettings, 1).match_id, match.id)

    def test_live_controls_play_through_the_existing_socket_and_reject_stale_moves(self):
        self.engine.players[1].hand = [Card('2', '♣', 2), Card('5', '♣', 5), Card('J', '♠', 11)]
        manager.update_game(self.game_id, self.engine)
        clients = [self.client(user) for user in self.users[:2]]
        actor, defender = [self.socket(user) for user in self.users[:2]]
        viewer = self.socket()
        viewer.emit('watch_live')
        viewer.get_received()

        def move(client, token, action, data):
            return client.emit('game_action', {
                'room_code': self.room.room_code, 'live_turn_token': token,
                'action': action, 'data': data,
            }, callback=True)

        def replay_state(seat):
            return clients[seat].get('/api/live/player').get_json()['player']

        token = replay_state(0)['turn_token']
        join = {'room_code': self.room.room_code, 'live_arena': True}
        self.assertIn('error', move(actor, token, 'attack', {'index': 0}))
        self.assertFalse(viewer.emit('reconnect_to_room', join, callback=True))
        for socket in (actor, defender):
            self.assertTrue(socket.emit('reconnect_to_room', join, callback=True)['ok'])

        self.assertIn('error', move(viewer, token, 'attack', {'index': 0}))
        self.assertIn('error', move(defender, token, 'attack', {'index': 0}))
        self.assertEqual(move(actor, token, 'attack', {'index': 0}), {'ok': True})
        self.assertIn('error', move(actor, token, 'attack', {'index': 0}))
        after_attack = replay_state(1)
        self.assertTrue(after_attack['can_draw'])
        self.assertEqual(move(defender, after_attack['turn_token'], 'defend', {'card_indices': [0, 1]}), {'ok': True})
        public = self.guest.get('/api/live').get_json()
        self.assertEqual(public['exchange']['defense_cards'], ['2♣', '5♣'])
        self.assertNotIn('player', public)
        packets = viewer.get_received()
        self.assertTrue(any(packet['name'] == 'live_refresh' for packet in packets))
        self.assertTrue(all(packet['name'] in {'live_refresh', 'error'} for packet in packets))

    def test_live_presence_is_kept_when_another_tab_is_still_in_the_match(self):
        self.client(self.users[0]).get('/api/live/player')
        tabs = [self.socket(self.users[0]) for _ in range(2)]
        join = {'room_code': self.room.room_code, 'live_arena': True}
        for tab in tabs:
            self.assertTrue(tab.emit('reconnect_to_room', join, callback=True)['ok'])
        tabs[0].emit('leave_live_player', {'room_code': self.room.room_code})
        db.session.refresh(self.room)
        self.assertTrue(self.room.player1_connected)
        tabs[1].disconnect()
        db.session.refresh(self.room)
        self.assertFalse(self.room.player1_connected)

    def test_live_result_shows_winner_hand_without_revealing_loser_hand(self):
        self.guest.get('/api/live')  # Select this match while it is active.
        engine = manager.get_game(self.game_id)
        engine.players[1].hand = [Card('A', '\u2660', 1), Card('2', '\u2665', 2)]
        engine.state.phase = 'GAME_OVER'
        engine.state.game_over = True
        engine.state.winner = 1
        manager.update_game(self.game_id, engine)
        self.assertNotIn('winner_hand', self.guest.get('/api/live').get_json())

        self.room.status = self.match.status = 'completed'
        self.room.completed_at = self.match.completed_at = datetime.utcnow()
        self.room.winner_id = self.users[1].id
        db.session.commit()
        payload = self.guest.get('/api/live').get_json()
        self.assertEqual(payload['scene'], 'championship')
        self.assertEqual(payload['winner_index'], 1)
        self.assertEqual(payload['winner_hand'], ['A\u2660', '2\u2665'])
        self.assertEqual(payload['hands'], [[], []])
        self.assertNotIn('winner_hand', self.guest.get('/api/watch/WATCH1').get_json())
        personal_result = self.client(self.users[0]).get('/api/arena/player').get_json()
        self.assertEqual(personal_result['scene'], 'championship')
        self.assertEqual(personal_result['player_seat'], 0)
        self.assertNotIn('player', personal_result)

        self.bracket.round_name = 'Semi-Final'
        db.session.commit()
        payload = self.guest.get('/api/live').get_json()
        self.assertEqual(payload['scene'], 'winner')
        self.assertEqual(payload['winner_hand'], ['A\u2660', '2\u2665'])

    def test_live_progress_and_card_motion_metadata_follow_the_table(self):
        self.room.card_count = 3
        db.session.commit()
        self.assertEqual([p['score'] for p in self.guest.get('/api/live').get_json()['players']], [0, 0])

        actor = self.socket(self.users[0])
        actor.emit('game_action', {'room_code': 'WATCH1', 'action': 'attack', 'data': {'index': 0}})
        attack = self.guest.get('/api/live').get_json()
        self.assertEqual([p['score'] for p in attack['players']], [33, 0])
        self.assertEqual(attack['table_move']['action'], 'attack')
        self.assertEqual(attack['table_move']['seat'], 0)
        self.assertEqual(self.guest.get('/api/live').get_json()['table_move'], attack['table_move'])

        defender = self.socket(self.users[1])
        defender.emit('game_action', {'room_code': 'WATCH1', 'action': 'draw', 'data': {}})
        draw = self.guest.get('/api/live').get_json()
        self.assertEqual(draw['players'][1]['peak_hand_count'], 4)
        self.assertEqual(draw['players'][1]['score'], 0)
        self.assertEqual(draw['table_move']['action'], 'draw')
        self.assertEqual(draw['table_move']['seat'], 1)
        self.assertEqual(set(draw['table_move']), {'id', 'action', 'seat', 'drew_card'})
        self.assertTrue(draw['table_move']['drew_card'])
        self.assertEqual(draw['hands'], [[], []])
        self.assertNotEqual(draw['table_move']['id'], attack['table_move']['id'])

        engine = manager.get_game(self.game_id)
        engine.players[1].hand.pop()
        manager.update_game(self.game_id, engine)
        publish_spectator_update(socketio, self.room, engine.get_state(), action='resumed')
        later = self.guest.get('/api/live').get_json()
        self.assertEqual(later['players'][1]['score'], 25)
        self.assertEqual(later['table_move'], draw['table_move'])

    def live_status_config(self, **extra):
        return patch.dict(app.config, {
            'OPENWA_LIVE_STATUS_ENABLED': True, 'OPENWA_LIVE_STATUS_RECIPIENTS': '12345@c.us, 67890@lid',
            'OPENWA_API_URL': 'https://openwa.example.test', 'OPENWA_SESSION_ID': 'test',
            'OPENWA_API_KEY': 'test-key', 'PUBLIC_APP_URL': 'https://games.example.test',
            **extra,
        })

    def test_whatsapp_status_posts_only_when_match_goes_live_and_removes_on_finish(self):
        self.match.status = 'scheduled'
        self.room.status = 'waiting'
        db.session.commit()
        with self.live_status_config(), patch('services.tournament_live_status._status_request') as request:
            request.side_effect = [{'valid': True, 'engineType': 'baileys'}, {'statusId': 'false_status@broadcast_123'}, None]
            self.assertEqual(process_tournament_live_status(), (0, 0))
            request.assert_not_called()

            self.match.status = self.room.status = 'in_progress'
            db.session.commit()
            self.assertEqual(process_tournament_live_status(), (1, 0))
            self.assertEqual(process_tournament_live_status(), (0, 0))
            request.assert_has_calls([
                call('POST', '/api/auth/validate'),
                call('POST', '/api/sessions/test/status/send-text', {
                    'text': f'🔴 {self.tournament.tournament_name} is live!\nWatch uMshova Dealuxe Live: https://games.example.test/arena',
                    'recipients': ['12345@c.us', '67890@lid'], 'backgroundColor': '#1a0836',
                }),
            ])
            self.assertEqual(request.call_count, 2)

            self.match.status = self.room.status = 'completed'
            db.session.commit()
            self.assertEqual(process_tournament_live_status(), (0, 0))
            self.tournament.status = 'completed'
            db.session.commit()
            self.assertEqual(process_tournament_live_status(), (0, 1))
            request.assert_called_with('DELETE', '/api/sessions/test/status/false_status%40broadcast_123')
            self.assertEqual(TournamentBroadcast.query.one().status, 'removed')
            self.assertEqual(process_tournament_live_status(), (0, 0))
            self.assertEqual(request.call_count, 3)

    def test_whatsapp_status_does_not_publish_to_an_unverified_audience(self):
        with self.live_status_config(), patch('services.tournament_live_status._status_request') as request:
            request.return_value = {'valid': True, 'engineType': 'whatsapp-web.js'}
            self.assertEqual(process_tournament_live_status(), (0, 0))
            request.assert_called_once_with('POST', '/api/auth/validate')
            self.assertEqual(TournamentBroadcast.query.one().status, 'post_failed')

    def test_whatsapp_status_failed_delete_on_cancel_is_recorded_without_reposting(self):
        with self.live_status_config(), patch('services.tournament_live_status._status_request') as request:
            request.side_effect = [
                {'valid': True, 'engineType': 'baileys'}, {'statusId': 'false_status@broadcast_123'},
                HTTPError('https://openwa.example.test', 403, 'Unknown audience', None, None),
            ]
            self.assertEqual(process_tournament_live_status(), (1, 0))
            self.tournament.status = 'cancelled'
            db.session.commit()
            self.assertEqual(process_tournament_live_status(), (0, 0))
            row = TournamentBroadcast.query.one()
            self.assertEqual((row.status, row.last_error), ('delete_failed', 'HTTP 403'))

            row.status = 'status_retry'
            db.session.commit()
            with patch.dict(app.config, {'OPENWA_TOURNAMENT_BROADCASTS_ENABLED': True, 'OPENWA_BROADCAST_GROUP_ID': 'group'}):
                self.assertEqual(process_tournament_broadcasts(), 0)
            self.assertEqual(request.call_count, 3)

    def test_whatsapp_status_defaults_off_and_does_not_repeat_an_ambiguous_post(self):
        with self.live_status_config(OPENWA_LIVE_STATUS_ENABLED=False), patch('services.tournament_live_status._status_request') as request:
            request.side_effect = [{'valid': True, 'engineType': 'baileys'}, TimeoutError()]
            self.assertEqual(process_tournament_live_status(), (0, 0))
            request.assert_not_called()
            app.config['OPENWA_LIVE_STATUS_ENABLED'] = True
            self.assertEqual(process_tournament_live_status(), (0, 0))
            self.assertEqual(TournamentBroadcast.query.one().status, 'delivery_unknown')
            self.assertEqual(process_tournament_live_status(), (0, 0))
            self.assertEqual(request.call_count, 2)

    def test_live_advert_links_to_existing_tournament_flows(self):
        self.assertEqual(self.guest.get('/live/advert').location, '/arena/advert')
        with patch.dict(app.config, {'PUBLIC_APP_URL': 'https://games.example.test'}):
            response = self.guest.get('/arena/advert')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/tournaments#tournaments"', response.data)
        self.assertIn(b'href="/tournaments?create=1"', response.data)
        self.assertIn(b'games.example.test/tournaments', response.data)

    def test_upcoming_tournament_updates_seats_then_switches_to_gameplay(self):
        self.tournament.status = 'open'
        self.match.status = 'scheduled'
        self.room.status = 'waiting'
        participants = [
            TournamentParticipant(tournament_id=self.tournament.id, user_id=user.id,
                                  status='registered' if index == 0 else 'pending')
            for index, user in enumerate(self.users)
        ]
        fourth = User(username='Fourth', email='fourth@example.test', password_hash='unused')
        db.session.add(fourth)
        db.session.flush()
        participants.append(TournamentParticipant(
            tournament_id=self.tournament.id, user_id=fourth.id, status='pending',
        ))
        db.session.add_all(participants)
        db.session.commit()

        payload = self.guest.get('/api/live').get_json()
        self.assertEqual(payload['scene'], 'upcoming')
        upcoming = payload['upcoming_tournament']
        self.assertEqual(upcoming['host_credit']['credit_rank']['slug'], 'bronze')
        self.assertEqual({key: value for key, value in upcoming.items() if key != 'host_credit'}, {
            'name': self.tournament.tournament_name, 'host': self.users[0].username,
            'joined': 1, 'capacity': 4, 'seats_left': 3, 'started': False,
        })

        for participant in participants:
            participant.status = 'registered'
        db.session.commit()
        payload = self.guest.get('/api/live').get_json()
        self.assertEqual(payload['scene'], 'upcoming')
        self.assertEqual(payload['upcoming_tournament']['seats_left'], 0)

        self.tournament.status = 'in_progress'
        db.session.commit()
        payload = self.guest.get('/api/live').get_json()
        self.assertTrue(payload['upcoming_tournament']['started'])

        self.match.status = self.room.status = 'in_progress'
        db.session.commit()
        payload = self.guest.get('/api/live').get_json()
        self.assertEqual(payload['scene'], 'gameplay')
        self.assertEqual(payload['match_id'], self.match.id)
        self.assertIsNone(payload['settings']['tournament_id'])

    def test_live_selection_accepts_only_safe_positions_from_a_player(self):
        live = self.socket(); live.emit('watch_live'); live.get_received()
        outsider = self.socket(self.users[2])
        self.assertFalse(outsider.emit('live_card_selection', {
            'room_code': 'WATCH1', 'positions': [0],
        }, callback=True)['ok'])
        player = self.socket(self.users[0])
        self.assertTrue(player.emit('live_card_selection', {
            'room_code': 'WATCH1', 'positions': [2, 0, 2],
        }, callback=True)['ok'])
        packet = next(item['args'][0] for item in live.get_received() if item['name'] == 'live_selection')
        self.assertEqual(packet, {'room_code': 'WATCH1', 'seat': 0, 'positions': [0, 2], 'count': 2})
        self.assertNotIn('card', json.dumps(packet).lower())

    def test_hand_visibility_uses_only_frames_older_than_secure_delay(self):
        settings = LiveBroadcastSettings(id=1, show_hands=True, delay_seconds=30)
        db.session.add(settings); db.session.commit()
        with patch('services.live_broadcast_service.time.time', return_value=100):
            record_private_frame(self.room, self.engine.get_state())
        with patch('services.live_broadcast_service.time.time', return_value=129):
            early = self.guest.get('/api/live').get_json()
        self.assertFalse(early['hands_visible'])
        self.assertNotIn('Kâ™¥', json.dumps(early, ensure_ascii=False))
        with patch('services.live_broadcast_service.time.time', return_value=131):
            delayed = self.guest.get('/api/live').get_json()
        self.assertTrue(delayed['hands_visible'])
        self.assertEqual(delayed['hands'][0], self.engine.get_state()['hands'][0])

    def test_live_admin_controls_require_admin_and_push_validated_settings(self):
        self.assertEqual(self.guest.get('/api/admin/live').status_code, 401)
        admin = self.users[2]; admin.is_admin = True; db.session.commit()
        client = self.client(admin)
        response = client.patch('/api/admin/live', json={
            'mode': 'manual', 'tournament_id': self.tournament.id, 'match_id': self.match.id,
            'match_locked': True, 'show_hands': False, 'delay_seconds': 45,
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['settings']['match_locked'])
        bad = client.patch('/api/admin/live', json={'show_hands': True, 'delay_seconds': 0})
        self.assertEqual(bad.status_code, 400)
