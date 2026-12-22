import unittest

from game.engine import CardGameEngine
from game.models import Card, Player
from controllers.ai_controller import SimpleAIController


def card(value, suit):
    ranks = {1: 'A', 2: '2', 3: '3', 4: '4', 8: '8'}
    return Card(ranks[value], suit, value)


class RuleEightTransitionTests(unittest.TestCase):
    def make_engine(self):
        return CardGameEngine([Player('attacker'), Player('defender')], cards_per_player=0)

    def trail_game(self, defender_values=(4, 8)):
        engine = self.make_engine()
        engine.players[0].hand = [card(value, '♠') for value in (1, 2, 2, 3, 1)]
        engine.players[1].hand = [card(value, '♥') for value in defender_values]
        engine.deck.cards = [card(8, '♦')]
        self.assertTrue(engine.reconcile_rule_8())
        return engine

    def test_trail_requires_one_response_per_drop_and_resolves_final_pass(self):
        engine = self.trail_game()
        self.assertIn('error', engine.rule_8_crash(1, False))
        self.assertIn('error', engine.rule_8_drop(1, 1))
        self.assertIn('error', engine.rule_8_drop(0, True))
        self.assertIn('error', engine.rule_8_drop(0, 4))
        self.assertEqual(engine.rule_8_drop(0, 1)['dropped'], 'A♠')
        self.assertEqual(engine.turn_actor, 1)
        self.assertIn('error', engine.rule_8_drop(0, 2))
        self.assertIn('error', engine.defender_draw(1))
        self.assertIn('error', engine.rule_8_crash(1, True))
        self.assertFalse(engine.rule_8_crash(1, False)['crashed'])
        self.assertIsNone(engine.state.trail_value)
        self.assertEqual(engine.turn_actor, 0)
        engine.rule_8_drop(0, 2)
        self.assertFalse(engine.state.game_over)
        self.assertTrue(engine.rule_8_crash(1, False)['game_over'])
        self.assertEqual(engine.state.winner, 0)
        self.assertEqual(engine.get_state()['win_type'], 'trail')

    def test_final_card_can_be_crashed_and_defender_takes_next_attack(self):
        engine = self.trail_game((2, 8))
        engine.rule_8_drop(0, 1)
        engine.rule_8_crash(1, False)
        engine.rule_8_drop(0, 2)
        self.assertTrue(engine.rule_8_crash(1, True)['crashed'])
        self.assertFalse(engine.state.game_over)
        self.assertIsNone(engine.state.trail_value)
        self.assertEqual(engine.turn_actor, 1)
        self.assertEqual([c.value for c in engine.players[0].hand], [2, 3, 1, 8])
        self.assertTrue(engine.attack(1, 1)['ok'])

    def test_new_attacker_can_draw_when_their_hand_has_no_attack_card(self):
        engine = self.trail_game((1, 2))
        engine.deck.cards.append(card(4, '♦'))
        engine.rule_8_drop(0, 1)
        engine.rule_8_crash(1, True)
        self.assertTrue(engine.can_draw_to_attack)
        self.assertEqual(engine.attacker_draw(1)['drawn'], '8♦')
        self.assertTrue(engine.attack(1, 2)['ok'])

    def test_trail_response_timeout_is_a_pass_without_any_draw(self):
        engine = self.trail_game()
        engine.rule_8_drop(0, 1)
        self.assertTrue(engine.expire_turn()['timeout'])
        self.assertEqual(engine.turn_actor, 0)
        self.assertIsNone(engine.state.trail_value)
        engine.rule_8_drop(0, 2)
        self.assertTrue(engine.expire_turn()['game_over'])
        self.assertEqual(engine.get_state()['win_type'], 'trail')
        self.assertEqual(len(engine.deck.cards), 1)

    def test_practice_ai_plays_one_drop_then_waits_and_crashes_as_defender(self):
        engine = self.trail_game((3, 8))
        SimpleAIController(engine, 0, think_delay=0, jitter=0).play_if_needed()
        self.assertEqual(len(engine.players[0].hand), 4)
        self.assertEqual(engine.state.trail_value, 3)
        SimpleAIController(engine, 1, think_delay=0, jitter=0).play_if_needed()
        self.assertEqual(engine.state.attacker, 1)
        self.assertEqual(engine.state.phase, 'DEFENSE')
        self.assertEqual(engine.state.attack_card.value, 8)

    def test_failed_defense_enters_trail_when_attacker_has_four_low_cards(self):
        engine = self.make_engine()
        attacker, defender = engine.players
        attacker.hand = [
            card(2, '♥'), card(1, '♦'), card(1, '♣'), card(1, '♠'), card(8, '♥'),
        ]
        defender.hand = [card(4, '♦')]

        self.assertTrue(engine.attack(0, 4)['ok'])
        result = engine.defender_draw(1)

        self.assertEqual([item.value for item in attacker.hand], [2, 1, 1, 1])
        self.assertEqual(result['next_phase'], 'RULE_8')
        self.assertEqual(engine.state.phase, 'RULE_8')
        self.assertFalse(engine.state.game_over)

    def test_successful_defense_enters_trail_for_the_new_attacker(self):
        engine = self.make_engine()
        attacker, defender = engine.players
        attacker.hand = [card(4, '♥'), card(8, '♣')]
        defender.hand = [
            card(2, '♥'), card(2, '♦'), card(1, '♥'),
            card(1, '♦'), card(1, '♣'), card(2, '♣'),
        ]

        self.assertTrue(engine.attack(0, 0)['ok'])
        result = engine.defend(1, [0, 1])

        self.assertTrue(result['ok'])
        self.assertEqual(engine.state.attacker, 1)
        self.assertEqual([item.value for item in defender.hand], [1, 1, 1, 2])
        self.assertEqual(engine.state.phase, 'RULE_8')

    def test_reconcile_does_not_change_cards_outside_the_exact_trail_state(self):
        engine = self.make_engine()
        attacker = engine.players[0]
        attacker.hand = [card(2, '♥'), card(1, '♦'), card(1, '♣'), card(1, '♠')]
        engine.state.phase = 'DEFENSE'
        engine.state.attack_card = card(8, '♦')

        self.assertFalse(engine.reconcile_rule_8())
        self.assertEqual(engine.state.phase, 'DEFENSE')
        self.assertEqual([item.value for item in attacker.hand], [2, 1, 1, 1])


def test_trail_card_is_public_and_survives_pass_until_rule_8_ends():
    engine = CardGameEngine([Player('attacker'), Player('defender')], cards_per_player=0)
    engine.players[0].hand = [card(value, '♠') for value in (1, 2, 2, 3, 1)]
    engine.players[1].hand = [card(value, '♥') for value in (2, 8)]
    assert engine.reconcile_rule_8()

    dropped = engine.rule_8_drop(0, 1)['dropped']
    assert engine.get_state()['trail_card'] == dropped
    assert engine.rule_8_crash(1, False)['crashed'] is False
    assert engine.get_state()['trail_card'] == dropped

    engine.rule_8_drop(0, 2)
    assert engine.rule_8_crash(1, True)['crashed'] is True
    assert engine.get_state()['trail_card'] is None


def test_trail_card_survives_redis_round_trip_and_old_schema_reads():
    import json
    from game.state_codec import encode_session, decode_session

    engine = CardGameEngine([Player('attacker'), Player('defender')], cards_per_player=0)
    engine.state.starting_card_count = 6
    for value in (1, 2, 3, 1):
        selected = next(item for item in engine.deck.cards if item.value == value)
        engine.deck.cards.remove(selected)
        engine.players[0].hand.append(selected)
    assert engine.reconcile_rule_8()
    dropped = engine.rule_8_drop(0, 1)['dropped']
    data = dict(engine=engine, mode='local', created_at=1, status='active',
                players=engine.players, card_count=6)
    payload = encode_session(data)
    assert decode_session(payload)['engine'].get_state()['trail_card'] == dropped
    legacy = json.loads(payload)
    legacy['version'] = 2
    legacy['session']['engine']['state'].pop('trail_card')
    restored = decode_session(json.dumps(legacy))['engine']
    assert restored.get_state()['trail_value'] == 1
    assert restored.get_state()['trail_card'] is None


if __name__ == '__main__':
    unittest.main()
