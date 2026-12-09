"""Persisted activity transports; source logs are only read by the daemon."""
import json
import logging
import threading
import time

from flask import Blueprint, Response, jsonify, request, stream_with_context

from routes.local_query import _dispatch

bp_activity = Blueprint('activity', __name__)
log = logging.getLogger('clawmetry.activity')
_UNAVAILABLE_FRAME = 'event: unavailable\ndata: {"available":false}\n\n'


def _valid_cursor(value):
    return isinstance(value, str) and '\r' not in value and '\n' not in value


@bp_activity.get('/api/activity')
def activity():
    try:
        body = _dispatch('activity', request.args.to_dict())
        if not isinstance(body, dict):
            raise RuntimeError('activity payload unavailable')
        return jsonify(dict(body, available=True))
    except ValueError:
        return jsonify(available=False, reason='Choose a valid activity scope.'), 400
    except Exception:
        log.warning('Persisted activity is unavailable', exc_info=True)
        return jsonify(available=False, coverage={'node_reachable': False},
                       reason='Reconnect to this node to resume activity.'), 503


def brain_stream():
    """Legacy SSE clients get bounded pages and Last-Event-ID replay support.

    Cursor IDs are emitted AFTER every event in the batch, so a disconnected
    partial batch replays safely. New UI consumers share /api/activity reads.
    """
    import dashboard
    if not dashboard._acquire_stream_slot('brain'):
        return jsonify(error='Too many active activity streams'), 429

    release_lock = threading.Lock()
    released = False

    def release():
        nonlocal released
        with release_lock:
            if released:
                return
            released = True
        dashboard._release_stream_slot('brain')

    args = {k: request.args[k] for k in ('node_id', 'runtime', 'session_id') if request.args.get(k)}
    cursor = request.headers.get('Last-Event-ID') or request.args.get('cursor')

    @stream_with_context
    def generate():
        nonlocal cursor
        started = time.monotonic()
        connected = False
        try:
            while time.monotonic() - started < dashboard.SSE_MAX_SECONDS:
                try:
                    page = _dispatch('activity', dict(args, cursor=cursor, limit=100))
                except Exception:
                    log.warning('Activity stream read unavailable', exc_info=True)
                    yield _UNAVAILABLE_FRAME
                    return
                if not isinstance(page, dict):
                    log.warning('Activity stream returned non-dict page')
                    yield _UNAVAILABLE_FRAME
                    return
                if page.get('resync_required'):
                    if cursor is None:
                        yield _UNAVAILABLE_FRAME
                        return
                    cursor = None
                    yield 'id:\nevent: resync\ndata: {"resync_required":true}\n\n'
                    continue
                events = page.get('brain_events', [])
                next_cursor = page.get('cursor')
                if not isinstance(events, list) or not _valid_cursor(next_cursor):
                    log.warning('Activity stream returned malformed page')
                    yield _UNAVAILABLE_FRAME
                    return
                if not connected:
                    connected = True
                    yield 'event: connected\ndata: {"source":"persisted"}\n\n'
                for event in events:
                    yield 'data: ' + json.dumps(event) + '\n\n'
                cursor = next_cursor
                yield 'id: ' + cursor + '\nevent: checkpoint\ndata: {}\n\n'
                if not page.get('has_more'):
                    remaining = dashboard.SSE_MAX_SECONDS - (time.monotonic() - started)
                    if remaining <= 0:
                        return
                    time.sleep(min(2, remaining))
        finally:
            release()

    try:
        response = Response(generate(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
        response.call_on_close(release)
        return response
    except BaseException:
        release()
        raise
