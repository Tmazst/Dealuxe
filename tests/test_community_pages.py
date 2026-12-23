"""Homepage community data, public avatars and trust page contracts."""

from datetime import datetime

from app import app
from database import (
    db, LeaguePlayerStats, Player, User, Tournament, TournamentParticipant, TournamentBracket,
    Transaction, WalletAdjustment, TX_PROMOTIONAL_CREDIT, TX_PROMOTIONAL_ENTRY_REVERSAL,
)
from services.community_service import homepage_community, recent_champions


def test_community_pages_use_real_public_records(tmp_path):
    previous_upload = app.config.get('UPLOAD_FOLDER')
    app.config['UPLOAD_FOLDER'] = str(tmp_path)
    with app.app_context():
        db.drop_all()
        db.create_all()
        try:
            users = []
            for index in range(10):
                user = User(username=f'Player{index}', email=f'player{index}@example.test',
                            password_hash='test-hash', is_active=index != 9)
                db.session.add(user)
                db.session.flush()
                db.session.add(Player(user_id=user.id, promotional_credit_balance=index * 30,
                                      real_balance=987654.32))
                db.session.flush()
                if user.is_active:
                    db.session.add(LeaguePlayerStats(
                        player_id=user.player.id, games_played=index + 1,
                        games_won=index + 1, games_lost=0, game_points=0,
                        credit_points=999, updated_at=datetime.utcnow(),
                    ))
                users.append(user)
            leader = users[8]
            avatar = 'profile_123456abcdef.png'
            (tmp_path / str(leader.id)).mkdir()
            # A small PNG fixture, never a private upload.
            from PIL import Image
            Image.new('RGB', (12, 12), '#7048aa').save(tmp_path / str(leader.id) / avatar)
            leader.profile_image_path = f'{leader.id}/{avatar}'
            db.session.flush()
            player_id = leader.player.id
            db.session.add_all([
                Transaction(player_id=player_id, transaction_type=TX_PROMOTIONAL_CREDIT,
                            amount=125, status='completed', balance_type='promotional'),
                Transaction(player_id=player_id, transaction_type=TX_PROMOTIONAL_ENTRY_REVERSAL,
                            amount=90, status='completed', balance_type='promotional'),
                WalletAdjustment(user_id=leader.id, admin_user_id=users[0].id,
                                 balance_type='promotional', delta=25, reason='Test award'),
            ])
            completed = Tournament(tournament_code='COM-01', tournament_name='Verified Final',
                                   tournament_type='standard', creator_id=users[0].id, max_players=4,
                                   status='completed', winner_id=leader.id, completed_at=datetime.utcnow())
            test = Tournament(tournament_code='COM-TEST', tournament_name='Test Arena',
                              tournament_type='standard', creator_id=users[0].id, max_players=4,
                              status='completed', winner_id=leader.id, completed_at=datetime.utcnow())
            db.session.add_all([completed, test])
            db.session.flush()
            db.session.add(TournamentParticipant(tournament_id=test.id, user_id=leader.id, payment_method='local-test'))
            for tournament in (completed, test):
                db.session.add(TournamentBracket(tournament_id=tournament.id, round_number=1,
                              round_name='Final', match_number=1, winner_id=leader.id, status='completed'))
            db.session.commit()

            with app.test_request_context('/'):
                community = homepage_community()
                assert [stat['value'] for stat in community['stats'][:3]] == ['9', '1', '150']
                assert [row['username'] for row in community['leaders']] == [f'Player{i}' for i in range(8, 0, -1)]
                assert float(community['leaders'][0]['points_overall']) == 249.9
                assert community['leaders'][0]['credit_rank']['name'] == 'Gold'
                assert [row['name'] for row in recent_champions()] == ['Verified Final']
            client = app.test_client()
            page = client.get('/')
            assert page.status_code == 200
            for text in (b'Switch your mind', b'Refresh', b'Compete', b'Points awarded', b'About &amp; Trust', b'Player8'):
                assert text in page.data
            assert b'player-credit-medal--gold' in page.data
            assert b'987654.32' not in page.data
            assert b'player8@example.test' not in page.data
            about = client.get('/about')
            assert about.status_code == 200
            assert b'Verified Final' in about.data and b'Test Arena' not in about.data
            assert f'/tournaments/{completed.id}/bracket'.encode() in about.data
            avatar_response = client.get(f'/api/player-credits/{leader.id}/profile-image')
            assert avatar_response.status_code == 200
            # Even a corrupted profile pointer must never expose an ID upload.
            leader.profile_image_path = f'{leader.id}/id_front_123456abcdef.png'
            db.session.commit()
            assert client.get(f'/api/player-credits/{leader.id}/profile-image').status_code == 404
            assert client.get(f'/api/player-credits/{users[9].id}/profile-image').status_code == 404
            assert b'OpenWA' not in client.get('/privacy-policy').data
            assert b'OpenWA' not in client.get('/terms-of-service').data
        finally:
            db.session.remove()
            db.drop_all()
            app.config['UPLOAD_FOLDER'] = previous_upload
