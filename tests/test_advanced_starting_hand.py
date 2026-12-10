import pytest

from game.engine import CardGameEngine
from game.models import Card, Deck, Player
from game.starting_hand import deal_selected_ranks, validate_starting_ranks


def test_players_choose_ranks_with_suits_assigned_from_one_deck():
    first = validate_starting_ranks(['a', '3', '6', '7', '9', 'k', 'q', '4'], 8)
    second = validate_starting_ranks(['A', 'A', '3', '6', '6', 'K', 'K', '7'], 8)
    deck = Deck()
    players = [Player('First'), Player('Second')]
    deal_selected_ranks(deck, players[0], first)
    deal_selected_ranks(deck, players[1], second)
    assert [card.rank for card in players[0].hand] == first
    assert [card.rank for card in players[1].hand] == second
    cards = deck.cards + players[0].hand + players[1].hand
    assert len(cards) == 52
    assert len({(card.rank, card.suit) for card in cards}) == 52


@pytest.mark.parametrize('ranks', [
    ['A', '2', '3', 'A', '4', '5'],
    ['6', '6', '6', '4', '5', '7'],
    ['A', '2', '3', '4', '5'],
    ['A', '2', '3', '4', '5', 'Z'],
])
def test_invalid_starting_picks_are_rejected(ranks):
    with pytest.raises(ValueError):
        validate_starting_ranks(ranks, 6)


def advanced_engine():
    engine = CardGameEngine([Player('First'), Player('Second')], 6, game_level=2)
    assert engine.select_starting_ranks(0, ['A', '2', '4', '5', '6', '7'])['ok']
    assert engine.select_starting_ranks(1, ['A', '3', '4', '5', '8', '9'])['ok']
    assert engine.state.phase == 'ATTACK'
    return engine


def hand(*ranks):
    values = {'A': 1, 'J': 11, 'Q': 12, 'K': 13}
    return [Card(rank, ['♥', '♦', '♣', '♠'][index % 4], values.get(rank, int(rank) if rank.isdigit() else 0))
            for index, rank in enumerate(ranks)]


def test_setup_deadline_keeps_draft_and_fills_remaining_cards():
    engine = CardGameEngine([Player('First'), Player('Second')], 8, game_level=2)
    assert engine.set_starting_draft(0, ['A', '2', 'K'])['ok']
    assert engine.expire_starting_selection()['game_ready']
    assert [card.rank for card in engine.players[0].hand[:3]] == ['A', '2', 'K']
    assert all(len(player.hand) == 8 for player in engine.players)
    assert engine.state.phase == 'ATTACK'


def test_claimed_attack_wins_if_defender_draws_or_does_not_respond():
    for action in ('draw', 'timeout'):
        engine = advanced_engine()
        engine.players[0].hand = hand('Q', 'A', '2')
        engine.players[1].hand = hand('4', '8', '9')
        assert engine.attack(0, 0)['ok']
        assert engine.state.claim_eligible == 0
        assert engine.claim_win(0)['claim_submitted']
        result = engine.defender_draw(1) if action == 'draw' else engine.expire_turn()
        assert result['game_over'] and result['winner'] == 0


def test_attacking_with_five_and_leaving_four_does_not_trigger_a_penalty_without_claim():
    engine = advanced_engine()
    engine.players[0].hand = hand('5', '4')
    engine.players[1].hand = hand('2', '3', '7')
    assert engine.attack(0, 0)['ok']
    assert engine.state.claim_eligible is None
    assert len(engine.players[0].hand) == 1
    assert engine.defend(1, [0, 1])['success']
    assert engine.state.official_event is None
    assert not engine.state.game_over


def test_explicit_wrong_claim_after_five_attack_still_draws_a_penalty_card():
    engine = advanced_engine()
    engine.players[0].hand = hand('5', '4')
    engine.players[1].hand = hand('2', '3', '7')
    assert engine.attack(0, 0)['ok']
    assert engine.claim_win(0)['penalty'] == 'wrong_claim'
    assert len(engine.players[0].hand) == 2
    assert engine.state.official_event['offender'] == 0


def test_unclaimed_attack_is_forfeited_when_defender_draws():
    engine = advanced_engine()
    engine.players[0].hand = hand('Q', 'A', '2')
    engine.players[1].hand = hand('4', '8', '9')
    engine.attack(0, 0)
    result = engine.defender_draw(1)
    assert result['missed_claim']
    assert not engine.state.game_over
    assert engine.state.attacker == 1
    assert engine.state.official_event['code'] == 'missed_claim'


def test_unclaimed_attack_is_forfeited_when_response_time_expires():
    engine = advanced_engine()
    engine.players[0].hand = hand('Q', 'A', '2')
    engine.players[1].hand = hand('4', '8', '9')
    engine.attack(0, 0)
    result = engine.expire_turn()
    assert result['missed_claim']
    assert not engine.state.game_over
    assert engine.state.attacker == 1


def test_next_player_with_only_winning_cards_gets_their_own_claim_turn():
    engine = advanced_engine()
    engine.players[0].hand = hand('Q', 'A', '2')
    engine.players[1].hand = hand('A', '2')
    assert engine.attack(0, 0)['ok']
    assert engine.expire_turn()['missed_claim']
    assert engine.state.attacker == 1
    assert engine.state.phase == 'CLAIM'
    assert engine.state.claim_eligible == 1
    assert engine.claim_win(1)['winner'] == 1


def test_successful_defense_cancels_attacker_claim_and_escape_needs_claim():
    engine = advanced_engine()
    engine.players[0].hand = hand('Q', 'A', '2')
    engine.players[1].hand = hand('7', '5', 'A', '3')
    engine.attack(0, 0)
    engine.claim_win(0)
    result = engine.defend(1, [0, 1])
    assert result['claim_available']
    assert engine.state.phase == 'CLAIM'
    assert engine.state.claim_eligible == 1
    assert engine.claim_win(1)['winner'] == 1


def test_unclaimed_escape_passes_attack_to_opponent():
    engine = advanced_engine()
    engine.players[0].hand = hand('Q', 'A', '2')
    engine.players[1].hand = hand('7', '5', 'A', '3')
    engine.attack(0, 0)
    assert engine.defend(1, [0, 1])['claim_available']
    assert engine.expire_turn()['missed_claim']
    assert engine.state.attacker == 0
    assert not engine.state.game_over


def test_trail_win_needs_claim_after_defender_passes():
    engine = advanced_engine()
    engine.players[0].hand = hand('A', '2', '3', 'A')
    engine.players[1].hand = hand('4', '5', '6')
    engine.reconcile_rule_8()
    assert engine.state.phase == 'RULE_8'
    assert engine.rule_8_drop(0, 1)['dropped']
    assert engine.rule_8_crash(1, False)['claim_available']
    assert engine.state.phase == 'CLAIM'
    assert engine.claim_win(0)['winner'] == 0


def test_wrong_defense_draws_locked_card_and_keeps_response_turn():
    engine = advanced_engine()
    engine.players[0].hand = hand('K', 'A', '2')
    engine.players[1].hand = hand('9', '5', '4', '8')
    engine.attack(0, 0)
    before = len(engine.players[1].hand)
    result = engine.defend(1, [0, 1])
    assert result['penalty'] == 'wrong_defense'
    assert len(engine.players[1].hand) == before + 1
    assert engine.turn_actor == 1
    locked_index = len(engine.players[1].hand) - 1
    assert engine.defend(1, [0, locked_index])['error'] == 'A penalty card cannot defend this attack'


def test_wrong_claim_and_attack_draw_each_add_one_card_without_level_one_rules():
    engine = advanced_engine()
    engine.players[0].hand = hand('A', '5', 'K')
    before = len(engine.players[0].hand)
    assert engine.claim_win(0)['penalty'] == 'wrong_claim'
    assert len(engine.players[0].hand) == before + 1
    assert engine.state.attacker == 0
    assert engine.attacker_draw(0)['turn_forfeited']
    assert engine.state.attacker == 1


def test_wrong_trail_claim_keeps_turn_and_allows_attack_with_penalty_card():
    engine = advanced_engine()
    engine.players[0].hand = hand('A', '2', '3', 'A')
    engine.reconcile_rule_8()
    assert engine.state.phase == 'RULE_8'
    engine.deck.cards[-1] = Card('K', '\u2660', 13)
    assert engine.claim_win(0)['penalty'] == 'wrong_claim'
    assert engine.state.phase == 'ATTACK'
    assert engine.state.attacker == 0
    assert engine.attack(0, 4)['ok']
