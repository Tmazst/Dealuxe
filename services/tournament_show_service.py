"""One-match-at-a-time controls for a featured promotional tournament."""
from datetime import datetime

from database import (
    db, MatchRoll, Tournament, TournamentBracket, TournamentMatch,
    TournamentShowControl,
)


SHOW_SCENES = {'auto', 'roster', 'fixtures', 'results', 'playoffs', 'champion'}


def show_control(tournament_id):
    return db.session.get(TournamentShowControl, tournament_id)


def show_control_payload(tournament_id):
    control = show_control(tournament_id)
    return {
        'sequential_enabled': bool(control and control.sequential_enabled),
        'released_match_id': control.released_match_id if control else None,
        'scene': control.scene if control else 'auto',
    }


def _playoff_pending(tournament_id):
    playoff = TournamentBracket.query.filter_by(
        tournament_id=tournament_id, round_name='Third-Place',
    ).first()
    return playoff is not None and playoff.status != 'completed'


def fixture_start_error(tournament, match):
    """Return a public reason when the admin has not released this fixture."""
    control = show_control(tournament.id)
    if control is None or not control.sequential_enabled:
        return None
    if control.released_match_id != match.id:
        return 'Please wait until the tournament host calls this fixture.'
    other_live = TournamentMatch.query.filter(
        TournamentMatch.tournament_id == tournament.id,
        TournamentMatch.id != match.id,
        TournamentMatch.status.in_(('in_progress', 'paused')),
    ).first()
    if other_live is not None:
        return 'Another tournament game is still in progress.'
    other_roll = db.session.query(MatchRoll.id).join(
        TournamentMatch, TournamentMatch.id == MatchRoll.match_id,
    ).filter(
        TournamentMatch.tournament_id == tournament.id,
        TournamentMatch.id != match.id,
        MatchRoll.status == 'rolling',
    ).first()
    if other_roll is not None:
        return 'Another fixture is awaiting its no-show result.'
    bracket = db.session.get(TournamentBracket, match.bracket_id)
    if bracket and bracket.round_name == 'Final' and _playoff_pending(tournament.id):
        return 'The third-place playoff must finish before the final.'
    return None


def update_show_control(tournament, *, user_id, sequential_enabled=None,
                        released_match_id=None, release_specified=False, scene=None):
    reduced_show = (tournament.max_players == 8 and tournament.schedule
                    and tournament.schedule.start_option == 'host_controlled')
    if not tournament.is_promotional or not (tournament.max_players == 16 or reduced_show):
        raise ValueError('Show controls require a live promotional tournament')
    control = TournamentShowControl.query.filter_by(tournament_id=tournament.id).with_for_update().first()
    if control is None:
        control = TournamentShowControl(tournament_id=tournament.id)
        db.session.add(control)
        db.session.flush()
    if sequential_enabled is not None:
        if not isinstance(sequential_enabled, bool):
            raise ValueError('sequential_enabled must be true or false')
        control.sequential_enabled = sequential_enabled
    if scene is not None:
        if scene not in SHOW_SCENES:
            raise ValueError('Choose a valid broadcast scene')
        control.scene = scene
    if release_specified:
        active_roll = db.session.query(MatchRoll.id).join(
            TournamentMatch, TournamentMatch.id == MatchRoll.match_id,
        ).filter(
            TournamentMatch.tournament_id == tournament.id,
            MatchRoll.status == 'rolling',
        ).first()
        if active_roll is not None:
            raise ValueError('Resolve the active no-show roll before changing fixtures')
        if released_match_id is None:
            active = TournamentMatch.query.filter(
                TournamentMatch.tournament_id == tournament.id,
                TournamentMatch.status.in_(('in_progress', 'paused')),
            ).first()
            if active is not None:
                raise ValueError('Finish the current game before holding fixtures')
            control.released_match_id = None
        else:
            if isinstance(released_match_id, bool):
                raise ValueError('Choose a valid fixture')
            try:
                match_id = int(released_match_id)
            except (TypeError, ValueError):
                raise ValueError('Choose a valid fixture') from None
            match = TournamentMatch.query.filter_by(id=match_id, tournament_id=tournament.id).first()
            if match is None or match.status not in {'scheduled', 'in_progress', 'paused'}:
                raise ValueError('Only a scheduled or active fixture can be released')
            if match.status == 'scheduled' and (not match.player1_id or not match.player2_id):
                raise ValueError('Both players must be known before releasing a fixture')
            active = TournamentMatch.query.filter(
                TournamentMatch.tournament_id == tournament.id,
                TournamentMatch.id != match.id,
                TournamentMatch.status.in_(('in_progress', 'paused')),
            ).first()
            if active is not None:
                raise ValueError('Finish the current game before releasing another')
            bracket = db.session.get(TournamentBracket, match.bracket_id)
            if bracket and bracket.round_name == 'Final' and _playoff_pending(tournament.id):
                raise ValueError('The third-place playoff must finish before the final')
            control.released_match_id = match.id
    control.updated_by = user_id
    control.updated_at = datetime.utcnow()
    db.session.flush()
    return show_control_payload(tournament.id)
