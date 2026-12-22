from game.models import Deck, GameState
from game.rules import is_winner, has_attack_card, is_low_only
from game.starting_hand import deal_selected_ranks, random_starting_ranks, validate_starting_ranks

# Helper to safely print messages with potential unicode characters
def safe_print(msg):
    """Print message safely, handling unicode encoding errors"""
    try:
        print(msg)
    except UnicodeEncodeError:
        # Fallback: replace unicode chars with ? for ASCII-only environments
        safe_msg = msg.encode('ascii', errors='replace').decode('ascii')
        print(safe_msg)

'''
**Disclaimer**
Making update in the engine is a very sensitive task, please be careful when making changes to the engine.
If a crucial change is made to the engine, it may break the game and make it unplayable. Please test the changes thoroughly(Conduct a game play test to confirm if your changes are been implemented correclty) before deploying to production.
'''

'''
[**UPDATE 27 December 2025**]
[**THE 4 CONDITIONS OF WINNING THE DEALUXE GAME**]
Note: The DEALUXE WIN, ECSAPE WIN, TRAIL WIN conditions are are under the normal and main; HAND <= 3 rule

1. DEALUXE WIN:
An attacker should always win after a failed defense from the opponent.
e.g. If an attacker's hand has [2,3,8]. When they attack with the [8] they dont automatically
win, the defender has to fail and draw a card first then the attacker wins. The drawing of the
card tells us that the defender did not have defending cards before they draw or they mistakely
draw when they were not supposed to. Drawing of the cards triggers a win for attacker. its a DEALUXE WIN.

2. ESCAPE WIN:
A win for defender should take place immediately when the successfully defended their position.
e.g. attacker played [J], defender's hand[3,8,A]. If defender defends succefully with [3,8] that 
automatically triggers a win (without any drawing of card). its an ESCAPE WIN.

3. CRAZY ESCAPE WIN:
If defender draws a card (failed to defend) while attacker has count=0 (Left with no card after an attack).
It means the attacker was left with an attacking card(4-13) e.g. a [Q],before the latest attack.
But if the defender defended well e.g. with [7,5] the game would proceed normally.

4. TRAIL WIN (RULE #8 WIN):
When the attacker is left with winning cards i.e. any of [A,2,3] but they are more 3 lets with 5 cards [A,2,2,3,A].
The attacker must drop each card until they reach 3. But during trail they attacker should pray that 
defender must not have any of the cards they at a time, if the defender have the card dropped in their HAND, 
they are allowed to crash the trail. The defender takes the next attack after a successful crash.

Note: TRAIL WIN is resolved when the defender passes the final Trail card.
'''


class CardGameEngine:
    def __init__(self, players, cards_per_player=6, game_level=1):
        self.deck = Deck()
        self.players = players
        self.state = GameState()
        self.state.game_level = game_level
        self.state.starting_card_count = cards_per_player
        self.ui_log = []

        if game_level == 2:
            self.state.phase = 'SETUP'
        else:
            # Preserve the original Level 1 deal and turn flow.
            for _ in range(cards_per_player):
                for p in self.players:
                    p.draw_card(self.deck)

        safe_print("[ENGINE] Game initialized")

    # ---------------------
    # STATE HELPERS-
    # ---------------------
    def get_state(self):
        return {
            "phase": self.state.phase,
            "attacker": self.state.attacker,
            "defender": self.state.defender,
            "turn_actor": self.turn_actor,
            "trail_value": self.state.trail_value,
            "trail_card": self.state.trail_card,
            "can_draw_to_attack": self.can_draw_to_attack,
            "attack_card": str(self.state.attack_card) if self.state.attack_card else None,
            "attack_card_value": self.state.attack_card.value if self.state.attack_card else None,
            "hands": {i: [str(c) for c in p.hand] for i, p in enumerate(self.players)},
            "game_over": self.state.game_over,
            "winner": self.state.winner,
            "win_type": "trail" if self.state.game_over and any(
                message.endswith("wins by TRAIL WIN") for message in self.ui_log
            ) else "normal",
            "ui_log": list(self.ui_log),
            "game_level": self.state.game_level,
            "starting_card_count": self.state.starting_card_count,
            "starting_drafts": [list(picks) for picks in self.state.starting_drafts],
            "starting_selected": list(self.state.starting_selected),
            "claim_eligible": self.state.claim_eligible,
            "claim_kind": self.state.claim_kind,
            "claim_submitted": self.state.claim_submitted,
            "penalty_locked_cards": [list(cards) for cards in self.state.penalty_locked_cards],
            "official_event": dict(self.state.official_event) if self.state.official_event else None,
        }

    def set_starting_draft(self, player_id, ranks):
        if self.state.game_level != 2 or self.state.phase != 'SETUP':
            return {'error': 'Starting card selection is closed'}
        if player_id not in (0, 1) or self.state.starting_selected[player_id]:
            return {'error': 'Starting cards already selected'}
        if not isinstance(ranks, list) or len(ranks) > self.state.starting_card_count:
            return {'error': 'Too many starting cards'}
        try:
            self.state.starting_drafts[player_id] = validate_starting_ranks(ranks, len(ranks))
        except ValueError as exc:
            return {'error': str(exc)}
        return {'ok': True, 'selected_count': len(ranks)}

    def select_starting_ranks(self, player_id, ranks=None):
        if self.state.game_level != 2 or self.state.phase != 'SETUP':
            return {'error': 'Starting card selection is closed'}
        if player_id not in (0, 1) or self.state.starting_selected[player_id]:
            return {'error': 'Starting cards already selected'}
        try:
            selected = (random_starting_ranks(self.deck, self.state.starting_card_count)
                        if ranks is None else validate_starting_ranks(ranks, self.state.starting_card_count))
            deal_selected_ranks(self.deck, self.players[player_id], selected)
        except ValueError as exc:
            return {'error': str(exc)}
        self.state.starting_drafts[player_id] = selected
        self.state.starting_selected[player_id] = True
        if all(self.state.starting_selected):
            self.state.phase = 'ATTACK'
            self.start_turn()
        return {'ok': True, 'starting_selected': True, 'game_ready': self.state.phase != 'SETUP'}

    def expire_starting_selection(self):
        if self.state.game_level != 2 or self.state.phase != 'SETUP':
            return {'error': 'Starting card selection is closed'}
        for player_id in (0, 1):
            if self.state.starting_selected[player_id]:
                continue
            picks = random_starting_ranks(
                self.deck, self.state.starting_card_count, self.state.starting_drafts[player_id]
            )
            result = self.select_starting_ranks(player_id, picks)
            if result.get('error'):
                return result
        return {'ok': True, 'game_ready': True}


    def _log(self, msg):
        # print to console and append to ui log for frontend consumption
        # Use safe printing to avoid unicode encoding errors on VPS
        try:
            print(msg)
        except UnicodeEncodeError:
            # Fallback: print ASCII-safe version
            safe_msg = msg.encode('ascii', errors='replace').decode('ascii')
            print(safe_msg)
        self.ui_log.append(msg)

    def _official(self, code, offender, message, penalty=''):
        self.state.official_sequence += 1
        self.state.official_event = {
            'id': self.state.official_sequence,
            'code': code,
            'offender': offender,
            'message': message,
            'penalty': penalty,
        }

    def _clear_claim(self):
        self.state.claim_eligible = None
        self.state.claim_kind = None
        self.state.claim_submitted = False

    def _award_claimed_win(self, player_id):
        kind = self.state.claim_kind or 'dealuxe'
        self.state.game_over = True
        self.state.winner = player_id
        self.state.phase = 'GAME_OVER'
        self._clear_claim()
        self._log(f'[ENGINE] Player {player_id} wins by {kind.upper().replace("_", " ")} WIN')
        return {'ok': True, 'game_over': True, 'winner': player_id, 'win_type': kind}

    def _claim_opportunity(self, player_id, kind, phase):
        self.state.claim_eligible = player_id
        self.state.claim_kind = kind
        self.state.claim_submitted = False
        self.state.phase = phase

    def _miss_claim(self, player_id, reason='deadline'):
        message = ('The defender drew before you claimed the winning hand.'
                   if reason == 'defender_draw' else 'A winning hand was not claimed in time.')
        self._official('missed_claim', player_id, message,
                       'The win is forfeited. Your opponent takes the next turn.')
        self._clear_claim()
        self.state.attack_card = None
        self.state.trail_value = None
        self.state.trail_card = None
        self.state.penalty_locked_cards = [[], []]
        self.state.attacker = 1 - player_id
        self.state.defender = player_id
        self.state.phase = 'ATTACK'
        self.reconcile_rule_8()
        return {'ok': True, 'missed_claim': True}

    def claim_win(self, player_id):
        if self.state.game_level != 2 or self.state.game_over or self.state.phase == 'SETUP':
            return {'error': 'Win claims are unavailable'}
        if self.state.claim_eligible == player_id:
            if self.state.phase == 'DEFENSE':
                if self.state.claim_submitted:
                    return {'error': 'Your claim is already awaiting defense'}
                self.state.claim_submitted = True
                return {'ok': True, 'claim_submitted': True, 'response_seconds': 7}
            if self.state.phase == 'CLAIM':
                return self._award_claimed_win(player_id)
        if player_id != self.turn_actor and not (
            self.state.phase == 'DEFENSE' and player_id == self.state.attacker
        ):
            return {'error': 'You cannot claim during this turn'}
        card = self.players[player_id].draw_card(self.deck)
        if (self.state.phase == 'RULE_8' and self.state.trail_value is None
                and not is_low_only(self.players[player_id])):
            self.state.phase = 'ATTACK'
            self.state.trail_card = None
        self._official('wrong_claim', player_id, 'That hand does not meet a winning condition.',
                       'One card added to your hand. The current turn continues.' if card
                       else 'The pile is empty. The current turn continues.')
        return {'ok': True, 'penalty': 'wrong_claim', 'drawn': str(card) if card else None}

    def _check_winner(self):
        for i, p in enumerate(self.players):
            if is_winner(p):
                self.state.game_over = True
                self.state.winner = i
                self.state.phase = "GAME_OVER"
                safe_print(f"[ENGINE] Player {i} wins")

    # ---------------------
    # TURN CONTROL
    # ---------------------

    @property
    def turn_actor(self):
        if self.state.game_over:
            return None
        if self.state.phase == 'SETUP':
            return None
        if self.state.phase == 'CLAIM':
            return self.state.claim_eligible
        if self.state.phase == "DEFENSE" or (
            self.state.phase == "RULE_8" and self.state.trail_value is not None
        ):
            return self.state.defender
        return self.state.attacker

    @property
    def can_draw_to_attack(self):
        if self.state.phase != "ATTACK" or self.state.game_over:
            return False
        hand_owner = self.players[self.state.attacker]
        return len(hand_owner.hand) <= 3 and is_low_only(hand_owner)

    def reconcile_rule_8(self):
        """Enter Rule #8 whenever an attacker has an eligible trail hand.

        This is intentionally server-side and only applies between rounds:
        the engine must be in ATTACK with no unresolved attack card.  It is
        safe to call after a state restore as well as after a normal turn
        transition, which repairs legacy stuck games without altering cards.
        """
        if (
            self.state.game_over
            or self.state.phase != "ATTACK"
            or self.state.attack_card is not None
        ):
            return False
        attacker = self.players[self.state.attacker]
        if self.state.game_level == 2 and is_winner(attacker):
            self._claim_opportunity(self.state.attacker, 'turnover', 'CLAIM')
            return True
        if not has_attack_card(attacker) and is_low_only(attacker) and len(attacker.hand) > 3:
            self.state.phase = "RULE_8"
            self.state.trail_value = None
            self.state.trail_card = None
            safe_print("[ENGINE] Rule 8 triggered automatically")
            self._log("[ENGINE] Rule 8 trail begins")
            return True
        return False

    def expire_turn(self):
        """Resolve a missed human turn without choosing or moving any cards."""
        if self.state.game_over:
            return {"error": "Game is already over"}
        if self.state.game_level == 2 and self.state.phase == 'CLAIM':
            return {'timeout': True, **self._miss_claim(self.state.claim_eligible)}
        if self.state.game_level == 2 and self.state.phase == 'DEFENSE' and self.state.claim_submitted:
            return {'timeout': True, **self._award_claimed_win(self.state.claim_eligible)}
        if (self.state.game_level == 2 and self.state.phase == 'DEFENSE'
                and self.state.claim_eligible == self.state.attacker):
            return {'timeout': True, **self._miss_claim(self.state.attacker)}
        phase = self.state.phase
        if phase not in ('ATTACK', 'DEFENSE', 'RULE_8'):
            return {"error": "No active turn"}
        if phase == "RULE_8" and self.state.trail_value is not None:
            self._log('[ENGINE] Trail response expired; no cards played or drawn')
            return {"timeout": True, **self.rule_8_crash(self.state.defender, False)}
        # An unanswered normal attack is a failed response. Its played cards
        # stay out of the hand; no penalty card is drawn on anyone's behalf.
        response = phase == 'DEFENSE'
        candidate = self.state.attacker
        if response and self.state.game_level == 1 and is_winner(self.players[candidate]):
            self.state.game_over = True
            self.state.winner = candidate
            self.state.phase = 'GAME_OVER'
        else:
            if not response:
                self.state.attacker, self.state.defender = self.state.defender, self.state.attacker
            self.state.attack_card = None
            self.state.trail_value = None
            self.state.trail_card = None
            self.state.defence_cards = None
            self.state.defender_drawn_card = None
            self.state.phase = 'ATTACK'
            if self.state.game_level == 2:
                self._clear_claim()
                self.state.penalty_locked_cards = [[], []]
            self.reconcile_rule_8()
        self._log('[ENGINE] Turn expired; no cards played or drawn')
        return {"timeout": True, "game_over": self.state.game_over, "winner": self.state.winner}

    def start_turn(self):
        self._log(f"[ENGINE] Player {self.state.attacker}'s turn begins")
        self.reconcile_rule_8()

        # self._check_winner()

    # ---------------------
    # ATTACK PHASE
    # ---------------------

    def attack(self, player_id, card_index):
        safe_print(f"[ENGINE] attack called - player_id: {player_id}, card_index: {card_index}, phase: {self.state.phase}")
        
        if self.state.game_over:
            safe_print("[ENGINE] GAME WAS OVER - attack")
            return {"error": "Game is already over"}
        
        # Better error handling instead of assert
        if self.state.phase != "ATTACK":
            error_msg = f"Cannot attack during {self.state.phase} phase. Expected ATTACK phase."
            safe_print(f"[ENGINE] {error_msg}")
            return {"error": error_msg, "current_phase": self.state.phase}

        attacker = self.players[player_id]
        safe_print(f"[ENGINE] Attacker has {len(attacker.hand)} cards: {[c.value for c in attacker.hand]}")
        
        # Validate index to avoid IndexError when callers pass stale indices
        if card_index < 0 or card_index >= len(attacker.hand):
            safe_print(f"[ENGINE] Invalid card index: {card_index}")
            return {"error": "Invalid index"}

        card = attacker.hand[card_index]

        if not (4 <= card.value <= 13):
            safe_print(f"[ENGINE] Invalid attack card value: {card.value}")
            return {"error": "Invalid attack card"}

        attacker.hand.remove(card)
        self.state.attack_card = card
        self.state.phase = "DEFENSE"
        if self.state.game_level == 2 and is_winner(attacker):
            kind = 'crazy_escape' if not attacker.hand else 'dealuxe'
            self._claim_opportunity(player_id, kind, 'DEFENSE')
        safe_print(f"[ENGINE] Phase transition: ATTACK -> DEFENSE")
        safe_print(f"[ENGINE] Attacker now has {len(attacker.hand)} cards left")

        self._log(f"[ENGINE] Player {player_id} attacks with card value {card.value}")

        return {"ok": True}

    # ---------------------
    # DEFENSE PHASE
    # ---------------------

    def defend(self, player_id, card_indices):
        if self.state.game_over:
            safe_print("[ENGINE] GAME WAS OVER - defend")
            return {"error": "Game is already over"}

        if self.state.phase != "DEFENSE":
            error_msg = f"Cannot defend during {self.state.phase} phase. Expected DEFENSE phase."
            safe_print(f"[ENGINE] {error_msg}")
            return {"error": error_msg, "current_phase": self.state.phase}

        defender = self.players[player_id]

        if not isinstance(card_indices, list):
            return {"error": "card_indices must be a list"}

        if len(card_indices) not in [2, 3]:
            return {
                "error": f"Defense requires 2 or 3 cards, got {len(card_indices)}",
                "expected_range": [2, 3],
                "received": len(card_indices)
            }

        if len(card_indices) != len(set(card_indices)):
            return {"error": "Cannot use the same card twice"}

        for idx in card_indices:
            if idx < 0 or idx >= len(defender.hand):
                safe_print(f"[ENGINE] Invalid card index: {idx} (hand size: {len(defender.hand)})")
                return {"error": f"Invalid card index: {idx}"}

        cards_to_play = [defender.hand[idx] for idx in card_indices]
        if self.state.game_level == 2 and any(
            str(card) in self.state.penalty_locked_cards[player_id] for card in cards_to_play
        ):
            return {'error': 'A penalty card cannot defend this attack'}
        total_value = sum(card.value for card in cards_to_play)
        attack_value = self.state.attack_card.value

        if total_value != attack_value:
            if self.state.game_level == 2:
                penalty_card = defender.draw_card(self.deck)
                if penalty_card:
                    self.state.penalty_locked_cards[player_id].append(str(penalty_card))
                self._official('wrong_defense', player_id, 'Those cards do not add up to the attack card.',
                               'One card added. It cannot be used for this defense. Try again.' if penalty_card
                               else 'The pile is empty. Try this defense again.')
                return {'ok': True, 'penalty': 'wrong_defense',
                        'drawn': str(penalty_card) if penalty_card else None}
            safe_print(f"[ENGINE] Invalid sum: {total_value} != {attack_value}")
            return {
                "error": f"Cards sum to {total_value}, need {attack_value}",
                "cards_played": [str(card) for card in cards_to_play],
                "sum": total_value,
                "required": attack_value
            }

        for idx in sorted(card_indices, reverse=True):
            defender.hand.pop(idx)

        self._log(f"[ENGINE] Defense successful: {' + '.join(str(card.value) for card in cards_to_play)} = {attack_value}")

        if self.state.game_level == 2:
            self._clear_claim()
            self.state.penalty_locked_cards = [[], []]
            self.state.attack_card = None
            if is_winner(defender):
                self.state.defence_cards = [str(card) for card in cards_to_play]
                self._claim_opportunity(player_id, 'escape', 'CLAIM')
                return {'ok': True, 'success': True, 'used_cards': [str(card) for card in cards_to_play],
                        'used_count': len(cards_to_play), 'claim_available': True}

        if self.state.game_level == 1 and is_winner(defender):
            self.state.game_over = True
            self.state.winner = player_id
            self.state.phase = "GAME_OVER"
            safe_print(f"[ENGINE] Player {player_id} wins by ESCAPE WIN")
            self._log(f"[ENGINE] Player {player_id} wins by ESCAPE WIN")
            self.state.defence_cards = [str(card) for card in cards_to_play]
            return {
                "ok": True,
                "success": True,
                "used_cards": [str(card) for card in cards_to_play],
                "used_count": len(cards_to_play),
                "phase": self.state.phase,
                "attacker": self.state.attacker,
                "used_indices": card_indices,
                "game_over": True,
                "winner": player_id
            }

        self.state.attacker, self.state.defender = (
            self.state.defender,
            self.state.attacker,
        )
        self.state.attack_card = None
        self.state.phase = "ATTACK"
        safe_print(f"[ENGINE] Phase transition: DEFENSE -> ATTACK (roles swapped, new attacker: {self.state.attacker})")
        self.state.defence_cards = [str(card) for card in cards_to_play]
        self.reconcile_rule_8()

        return {
            "ok": True,
            "success": True,
            "used_cards": [str(card) for card in cards_to_play],
            "used_count": len(cards_to_play),
            "phase": self.state.phase,
            "attacker": self.state.attacker,
            "used_indices": card_indices
        }


    def defender_draw(self, player_id):
        safe_print(f"[ENGINE] defender_draw called - player_id: {player_id}, phase: {self.state.phase}, game_over: {self.state.game_over}")
        
        if self.state.game_over:
            safe_print("[ENGINE] GAME WAS OVER - draw")
            return {"error": "Game is already over"}
        if self.state.phase != "DEFENSE" or player_id != self.state.defender:
            return {"error": "Only the active defender can draw during defense"}
         
        defender = self.players[player_id]
        safe_print(f"[ENGINE] Defender {player_id} has {len(defender.hand)} cards before draw")
        
        card = defender.draw_card(self.deck)
        safe_print(f"[ENGINE] Defender drew card, now has {len(defender.hand)} cards")

        if self.state.game_level == 2:
            claimant = self.state.claim_eligible
            submitted = self.state.claim_submitted
            self.state.penalty_locked_cards = [[], []]
            self.state.defender_drawn_card = str(card) if card else None
            if claimant == self.state.attacker and submitted:
                result = self._award_claimed_win(claimant)
                result['drawn'] = str(card) if card else None
                return result
            if claimant == self.state.attacker:
                result = self._miss_claim(claimant, reason='defender_draw')
                result['drawn'] = str(card) if card else None
                return result
            self.state.attack_card = None
            self.state.phase = 'ATTACK'
            self._clear_claim()
            self.reconcile_rule_8()
            return {'drawn': str(card) if card else None, 'next_phase': self.state.phase,
                    'attacker': self.state.attacker}

        # Check win conditions after defender draws (failed defense)
        attacker = self.players[self.state.attacker]
        safe_print(f"[ENGINE] Attacker {self.state.attacker} has {len(attacker.hand)} cards: {[c.value for c in attacker.hand]}")

        # Check if attacker Win after this card draw? 
        if len(attacker.hand) == 0 and self.state.attack_card and 4 <= self.state.attack_card.value <= 13: 
            '''
            CRAZY ESCAPE WIN 
            '''
            safe_print(f"[ENGINE] CRAZY ESCAPE WIN triggered - attacker has 0 cards")
            self.state.game_over = True
            self.state.winner = self.state.attacker
            self.state.phase = "GAME_OVER"
            safe_print(f"[ENGINE] Player {self.state.attacker} wins by ZERO COUNT - CRAZY ESCAPE WIN")
            self._log(f"[ENGINE] Player {self.state.attacker} wins by CRAZY ESCAPE WIN")
            return {
                "drawn": str(card) if card else None,
                "next_phase": self.state.phase,
                "attacker": self.state.attacker,
                "game_over": True,
                "winner": self.state.attacker
            }
        
        # Check for DEALUXE WIN - Attacker wins when defender fails to defend
        safe_print(f"[ENGINE] Checking DEALUXE WIN - is_winner(attacker): {is_winner(attacker)}")
        if is_winner(attacker):
            '''
            DEALUXE WIN
            '''
            safe_print(f"[ENGINE] DEALUXE WIN triggered")
            self.state.game_over = True
            self.state.winner = self.state.attacker
            self.state.phase = "GAME_OVER"
            safe_print(f"[ENGINE] Player {self.state.attacker} wins by DEALUXE WIN")
            self._log(f"[ENGINE] Player {self.state.attacker} wins by DEALUXE WIN")
            return {
                "drawn": str(card) if card else None,
                "next_phase": self.state.phase,
                "attacker": self.state.attacker,
                "game_over": True,
                "winner": self.state.attacker
            }

        # Do not reveal drawn card identities in UI log
        self._log(f"[ENGINE] Defender failed to defend and draws a card")

        # Defense failed -> attacker keeps the turn
        self.state.attack_card = None
        self.state.phase = "ATTACK"
        safe_print(f"[ENGINE] Phase transition: DEFENSE -> ATTACK (defense failed, attacker {self.state.attacker} keeps turn)")

        self.state.defender_drawn_card = str(card) if card else None
        self.reconcile_rule_8()

        self._log("[ENGINE] ❌Defense failed. Attacker gets another turn.")
        
        safe_print(f"[ENGINE] defender_draw completed successfully - returning to phase: {self.state.phase}")

        return {
            "drawn": str(card) if card else None,
            "next_phase": self.state.phase,
            "attacker": self.state.attacker
        }


    # ---------------------
    # RULE 8 AND RETURN TO ATTACK
    # ---------------------

    def attacker_draw(self, player_id):
        """Give an attacker with no legal attack card a way to continue."""
        if self.state.game_level == 2 and self.state.phase == 'ATTACK' and not self.state.game_over:
            if player_id != self.state.attacker:
                return {'error': 'Only the active attacker can draw'}
            card = self.players[player_id].draw_card(self.deck)
            self.state.attacker, self.state.defender = self.state.defender, self.state.attacker
            self._clear_claim()
            self._official('attack_draw', player_id, 'You tapped the draw pile while attacking.',
                           'One card added. Your attack turn passes to your opponent.' if card
                           else 'The pile is empty. Your attack turn still passes to your opponent.')
            self.reconcile_rule_8()
            return {'ok': True, 'drawn': str(card) if card else None, 'turn_forfeited': True}
        if player_id != self.state.attacker or not self.can_draw_to_attack:
            return {"error": "You can only draw to attack when you have no attack cards"}
        card = self.players[player_id].draw_card(self.deck)
        if card:
            self._log("[ENGINE] Attacker draws to continue their turn")
        else:
            self._log("[ENGINE] Deck empty; attack passes to the other player")
            self.state.attacker, self.state.defender = self.state.defender, self.state.attacker
        self.reconcile_rule_8()
        return {"drawn": str(card) if card else None, "drew_to_attack": True}

    def rule_8_drop(self, player_id, value):
        if self.state.phase != "RULE_8" or self.state.game_over or player_id != self.state.attacker:
            return {"error": "Only the active attacker can drop a Trail card"}
        if self.state.trail_value is not None:
            return {"error": "Wait for the defender to answer the Trail card"}
        if type(value) is not int or value not in (1, 2, 3):
            return {"error": "Drop an Ace, 2 or 3"}

        attacker = self.players[player_id]

        cards = [c for c in attacker.hand if c.value == value]
        if not cards:
            return {"error": "No such card to drop"}

        dropped = cards[0]
        attacker.hand.remove(dropped)

        self._log(f"[ENGINE] Rule 8 drop: value {dropped.value}")

        self.state.trail_value = value
        self.state.trail_card = str(dropped)

        return {"dropped": str(dropped)}

    def rule_8_crash(self, defender_id, crash):
        if self.state.phase != "RULE_8" or self.state.game_over or defender_id != self.state.defender:
            return {"error": "Only the active defender can answer a Trail card"}
        if self.state.trail_value is None:
            return {"error": "Wait for the attacker to drop a Trail card"}
        if type(crash) is not bool:
            return {"error": "Choose whether to crash or pass"}

        defender = self.players[defender_id]
        attacker = self.players[self.state.attacker]

        if crash and not any(c.value == self.state.trail_value for c in defender.hand):
            return {"error": "You need a matching card to crash the Trail"}
        self.state.trail_value = None

        if crash:
            self._log("[ENGINE] Trail crashed")
            self.state.trail_card = None
            attacker.draw_card(self.deck)
            self.state.attacker, self.state.defender = self.state.defender, self.state.attacker
            self.state.phase = "ATTACK"
            self.reconcile_rule_8()
            return {"crashed": True}

        # Defender didn't crash - check for TRAIL WIN
        if self.state.game_level == 2 and is_winner(attacker):
            self._claim_opportunity(self.state.attacker, 'trail', 'CLAIM')
            return {'crashed': False, 'claim_available': True}
        if is_winner(attacker):
            '''
            TRAIL WIN - Attacker reached ≤3 low cards and defender failed to crash
            '''
            self.state.game_over = True
            self.state.winner = self.state.attacker
            self.state.phase = "GAME_OVER"
            safe_print(f"[ENGINE] Player {self.state.attacker} wins by TRAIL WIN")
            self._log(f"[ENGINE] Player {self.state.attacker} wins by TRAIL WIN")
            return {"crashed": False, "game_over": True, "winner": self.state.attacker}

        self._log("[ENGINE] Trail continues")
        return {"crashed": False}

    def consume_ui_state(self):
        data = {
            "defence_cards": self.state.defence_cards,
            "defender_drawn_card": self.state.defender_drawn_card,
            "attack_card": str(self.state.attack_card) if self.state.attack_card else None,
            "phase": self.state.phase,
            "attacker": self.state.attacker,
            "defender": self.state.defender,
            "turn_actor": self.turn_actor,
            "trail_value": self.state.trail_value,
            "trail_card": self.state.trail_card,
            "can_draw_to_attack": self.can_draw_to_attack,
            "game_over": self.state.game_over,
            "winner": self.state.winner,
            "hands": {
                i: [str(c) for c in p.hand]
                for i, p in enumerate(self.players)
            }
        }

        # include ui log and then clear transient fields
        data["ui_log"] = list(self.ui_log)
        
        # Don't clear ui_log if game is over - preserve win message for modal
        if not self.state.game_over:
            self.ui_log.clear()

        # clear transient fields
        self.state.defence_cards = None
        self.state.defender_drawn_card = None
        return data
