"""Create a fresh free Arena test table for the four existing staging testers."""
from app import app
from controllers.platform_integration_controller import STAGING_TEST_APP_ID
from database import ExternalIdentity, Tournament, TournamentSchedule, User, db


def main():
    with app.app_context():
        if (app.config.get('APP_ENV') != 'staging'
                or not app.config.get('FACEBOOK_STAGING_TEST_ENABLED')
                or app.config.get('REAL_MONEY_ENABLED')):
            raise SystemExit('Requires isolated staging with test access enabled and cash disabled')
        usernames = [f'Staging-44b3f380-{seat}' for seat in range(1, 5)]
        users = User.query.filter(User.username.in_(usernames)).all()
        valid = [user for user in users if user.is_active and not user.is_admin
                 and not user.password_hash and not user.email
                 and ExternalIdentity.query.filter_by(user_id=user.id, provider='facebook',
                     provider_app_id=STAGING_TEST_APP_ID, status='linked').first()]
        if len(valid) != 4:
            raise SystemExit('The four previous synthetic staging accounts could not be verified')
        code = 'STAGE-ARENA-CARDS-44b3f380'
        existing = Tournament.query.filter_by(tournament_code=code).first()
        if existing:
            print(f'Tournament: {existing.tournament_name} (existing, {existing.status})')
            return
        tournament = Tournament(tournament_code=code, tournament_name='Arena & Bracket Test',
            tournament_type='standard', creator_id=valid[0].id, entry_fee=0,
            prize_pool_amount=0, max_players=4, current_player_count=0,
            status='open', is_auto_lock=True, card_count=6, game_level=1,
            turn_duration_seconds=300)
        db.session.add(tournament)
        db.session.flush()
        db.session.add(TournamentSchedule(tournament_id=tournament.id,
            start_option='seats_filled', fallback_option='seats_filled'))
        db.session.commit()
        print(f'Tournament: {tournament.tournament_name} (4 empty seats)')


if __name__ == '__main__':
    main()
