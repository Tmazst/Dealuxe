"""Provision four new synthetic players and a free tournament on staging."""
import hashlib
import secrets

from app import app
from controllers.platform_integration_controller import STAGING_TEST_APP_ID
from database import ExternalIdentity, Player, Tournament, TournamentSchedule, User, db


def main():
    with app.app_context():
        if (app.config.get('APP_ENV') != 'staging'
                or not app.config.get('FACEBOOK_STAGING_TEST_ENABLED')
                or app.config.get('REAL_MONEY_ENABLED')):
            raise SystemExit('Requires isolated staging with test access enabled and cash disabled')
        run = secrets.token_hex(4)
        assignments = []
        for seat in range(1, 5):
            code = secrets.token_urlsafe(32)
            user = User(username=f'Staging-{run}-{seat}', email=None, password_hash=None)
            db.session.add(user)
            db.session.flush()
            db.session.add(Player(user_id=user.id, promotional_credit_balance=0))
            db.session.add(ExternalIdentity(
                user_id=user.id, provider='facebook', provider_app_id=STAGING_TEST_APP_ID,
                provider_player_id_hash=hashlib.sha256(code.encode()).hexdigest(), status='linked',
            ))
            assignments.append((user.id, user.username, code))
        tournament = Tournament(
            tournament_code=f'STAGE-{run}', tournament_name=f'Multiplayer Test {run}',
            tournament_type='standard', creator_id=assignments[0][0], entry_fee=0,
            prize_pool_amount=0, max_players=4, current_player_count=0,
            status='open', is_auto_lock=True, card_count=6, game_level=1,
            turn_duration_seconds=300,
        )
        db.session.add(tournament)
        db.session.flush()
        db.session.add(TournamentSchedule(tournament_id=tournament.id,
            start_option='seats_filled', fallback_option='seats_filled'))
        db.session.commit()
        print(f'Tournament: {tournament.tournament_name}')
        print('Share each access code privately with its assigned tester.')
        for _, name, code in assignments:
            print(f'{name}: {code}')


if __name__ == '__main__':
    main()
