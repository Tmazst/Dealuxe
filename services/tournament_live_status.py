"""Publish and revoke a single WhatsApp Status for each televised tournament."""
import json
import re
from datetime import datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from flask import current_app
from sqlalchemy.exc import IntegrityError

from database import GameRoom, Tournament, TournamentBroadcast, db
from services.live_broadcast_service import select_live_match
from services.tournament_broadcast_service import LIVE_STATUS_EVENT, MAX_ATTEMPTS, openwa_connection


def _status_request(method, path, body=None):
    base, _, key = openwa_connection()
    request = Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type': 'application/json', 'X-API-Key': key},
        method=method,
    )
    with urlopen(request, timeout=float(current_app.config.get('OPENWA_TIMEOUT', 10))) as response:
        if method == 'DELETE':
            return None
        return json.load(response)


def _audience():
    configured = str(current_app.config.get('OPENWA_LIVE_STATUS_RECIPIENTS') or '')
    recipients = list(dict.fromkeys(item.strip() for item in configured.split(',') if item.strip()))
    if not 1 <= len(recipients) <= 256 or any(
        not re.fullmatch(r'[0-9]+@(?:c\.us|lid)', item) for item in recipients
    ):
        raise ValueError('Configure 1 to 256 OpenWA Status recipient IDs')
    return recipients


def _status_path():
    _, session, _ = openwa_connection()
    return f'/api/sessions/{session}/status'


def _record_failure(row, exc, status, retry_status=None):
    row.status = status
    row.last_error = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else type(exc).__name__
    row.next_attempt_at = None
    if retry_status and row.attempt_count < MAX_ATTEMPTS:
        row.status = retry_status
        row.next_attempt_at = datetime.utcnow() + timedelta(minutes=2 ** row.attempt_count)
    current_app.logger.warning(
        'OpenWA live Status event=%s state=%s error=%s', row.event_key, row.status, row.last_error,
    )
    db.session.commit()


def _remove_finished_statuses(now):
    removed = 0
    for _ in range(5):
        row = TournamentBroadcast.query.join(Tournament).filter(
            TournamentBroadcast.event_type == LIVE_STATUS_EVENT,
            TournamentBroadcast.status == 'published',
            Tournament.status.in_(('completed', 'cancelled')),
            db.or_(TournamentBroadcast.next_attempt_at.is_(None), TournamentBroadcast.next_attempt_at <= now),
        ).order_by(TournamentBroadcast.id).with_for_update(skip_locked=True).first()
        if row is None:
            break
        # Repeating the same targeted delete is safe after a worker interruption.
        row.next_attempt_at = now + timedelta(minutes=5)
        row.attempt_count += 1
        db.session.commit()
        try:
            status_id = quote(row.openwa_message_id, safe='')
            _status_request('DELETE', f'{_status_path()}/{status_id}')
        except (URLError, OSError, ValueError, RuntimeError) as exc:
            # Baileys can permanently forget the audience after a restart.
            forbidden = isinstance(exc, HTTPError) and exc.code == 403
            _record_failure(row, exc, 'delete_failed', None if forbidden else 'published')
            continue
        row.status = 'removed'
        row.next_attempt_at = None
        row.last_error = None
        db.session.commit()
        removed += 1
    return removed


def _claim_status(tournament, now):
    event_key = f'tournament:{tournament.id}:live_status'
    row = TournamentBroadcast.query.filter_by(event_key=event_key).with_for_update().first()
    if row is None:
        base_url = str(current_app.config.get('PUBLIC_APP_URL') or '').strip().rstrip('/')
        parsed = urlsplit(base_url)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
            return None
        body = f'🔴 {tournament.tournament_name} is live!\nWatch uMshova Dealuxe Live: {base_url}/arena'
        row = TournamentBroadcast(
            tournament_id=tournament.id, event_key=event_key, event_type=LIVE_STATUS_EVENT,
            message_body=body, attempt_count=0,
        )
        db.session.add(row)
    elif row.status != 'status_retry' or (row.next_attempt_at and row.next_attempt_at > now):
        return None
    row.status = 'posting'
    row.attempt_count += 1
    row.next_attempt_at = None
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return None
    return row


def _publish(row):
    try:
        recipients = _audience()
        path = _status_path()
        auth = _status_request('POST', '/api/auth/validate')
        # whatsapp-web.js ignores the supplied recipient list.
        if not isinstance(auth, dict) or auth.get('valid') is not True or auth.get('engineType') != 'baileys':
            _record_failure(row, RuntimeError(), 'post_failed')
            return 0
    except (URLError, OSError, ValueError, RuntimeError) as exc:
        _record_failure(row, exc, 'post_failed', 'status_retry')
        return 0

    tournament = db.session.get(Tournament, row.tournament_id, populate_existing=True)
    if tournament is None or tournament.status != 'in_progress':
        row.status = 'skipped'
        db.session.commit()
        return 0
    try:
        response = _status_request('POST', f'{path}/send-text', {
            'text': row.message_body, 'recipients': recipients, 'backgroundColor': '#1a0836',
        })
        status_id = response.get('statusId') if isinstance(response, dict) else None
        if not isinstance(status_id, str) or not 1 <= len(status_id) <= 255:
            raise ValueError('OpenWA did not return a usable Status ID')
    except (URLError, OSError, ValueError, RuntimeError) as exc:
        # Do not repeat a POST that may have reached WhatsApp without returning an ID.
        refused = isinstance(exc, HTTPError) and exc.code in {400, 401, 403, 404, 422, 501}
        _record_failure(row, exc, 'post_failed' if refused else 'delivery_unknown')
        return 0
    row.openwa_message_id = status_id
    row.status = 'published'
    row.attempt_count = 0
    row.last_error = None
    row.sent_at = datetime.utcnow()
    db.session.commit()
    return 1


def process_tournament_live_status():
    """Reconcile Status posts from the worker even if no browser is watching."""
    now = datetime.utcnow()
    removed = _remove_finished_statuses(now)
    if not current_app.config.get('OPENWA_LIVE_STATUS_ENABLED'):
        return 0, removed
    match = select_live_match()
    if not match or match.status != 'in_progress':
        return 0, removed
    room = db.session.get(GameRoom, match.game_room_id)
    tournament = db.session.get(Tournament, match.tournament_id)
    if not room or room.status != 'in_progress' or not room.game_id:
        return 0, removed
    if not tournament or tournament.status != 'in_progress':
        return 0, removed
    row = _claim_status(tournament, now)
    return (_publish(row) if row else 0), removed
