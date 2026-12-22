"""Create one idempotent, non-funded Facebook test tournament on staging."""

from __future__ import annotations

import json

from app import app
from database import ExternalIdentity, Tournament, TournamentSchedule, db


TOURNAMENT_CODE = "FB-STAGING-FREE-1"


def main() -> int:
    with app.app_context():
        if app.config.get("APP_ENV") != "staging":
            raise SystemExit("Refusing to seed outside APP_ENV=staging")
        existing = Tournament.query.filter_by(tournament_code=TOURNAMENT_CODE).first()
        if existing is not None:
            existing.is_auto_lock = True
            if existing.schedule is not None:
                existing.schedule.start_option = "seats_filled"
                existing.schedule.fallback_option = "seats_filled"
            db.session.commit()
            print(json.dumps({"created": False, "id": existing.id, "code": existing.tournament_code}))
            return 0

        identity = ExternalIdentity.query.filter_by(
            provider="facebook", status="linked"
        ).order_by(ExternalIdentity.last_authenticated_at.desc()).first()
        if identity is None:
            raise SystemExit("No linked Facebook staging identity is available")

        tournament = Tournament(
            tournament_code=TOURNAMENT_CODE,
            tournament_name="Facebook Free Test Table",
            tournament_type="standard",
            creator_id=identity.user_id,
            entry_fee=0,
            prize_pool_amount=0,
            max_players=4,
            current_player_count=0,
            status="open",
            is_auto_lock=True,
            card_count=6,
            game_level=1,
            turn_duration_seconds=300,
        )
        db.session.add(tournament)
        db.session.flush()
        db.session.add(TournamentSchedule(
            tournament_id=tournament.id,
            start_option="seats_filled",
            fallback_option="seats_filled",
        ))
        db.session.commit()
        print(json.dumps({"created": True, "id": tournament.id, "code": tournament.tournament_code}))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
