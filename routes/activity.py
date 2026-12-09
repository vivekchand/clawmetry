"""Persisted activity transports; source logs are only read by the daemon."""
import json
import logging
import threading
import time

from flask import Blueprint, Response, jsonify, request, stream_with_context

from routes.local_query import _dispatch

bp_activity = Blueprint('activity', __name__)
log = logging.getLogger('clawmetry.activity')


@bp_activity.get('/api/activity')
def activity():
    try:
        page = _dispatch('activity', request.args.to_dict())
        if not isinstance(page, dict):
            log.warning('Activity dispatch returned non-dict: %r', type(page))
            return jsonify(available=False, coverage={'node_reachable': False},
                           reason='Unexpected response from activity store.'), 503
        return jsonify(dict(page, available=True))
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
    args = {k: request.args[k] for k in ('node_id', 'runtime', 'session_id') if request.args.get(k)}
    cursor = request.headers.get('Last-Event-ID') or request.args.get('cursor')

    # call_on_close fires before the generator's finally on some WSGI servers,
    # and a Response constructor exception bypasses the generator entirely —
    # use a once-only release to avoid either a double-release or a slot leak.
    _released = threading.Event()

    def _release_once():
        if not _released.is_set():
            _released.set()
            dashboard._release_stream_slot('brain')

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
                    yield 'event: unavailable\ndata: {"available":false}\n\n'
                    return
                if not isinstance(page, dict):
                    log.warning('Activity dispatch returned non-dict: %r', type(page))
                    yield 'event: unavailable\ndata: {"available":false}\n\n'
                    return
                if page.get('resync_required'):
                    if cursor is None:
                        # Already reset once and still resyncing — give up rather than spin.
                        yield 'event: unavailable\ndata: {"resync_required":true}\n\n'
                        return
                    cursor = None
                    yield 'id:\nevent: resync\ndata: {"resync_required":true}\n\n'
                    continue
                if not connected:
                    connected = True
                    yield 'event: connected\ndata: {"source":"persisted"}\n\n'
                brain_events = page.get('brain_events', [])
                if not isinstance(brain_events, list):
                    brain_events = []
                for event in brain_events:
                    yield 'data: ' + json.dumps(event) + '\n\n'
                raw_cursor = page.get('cursor') or ''
                # Strip CR/LF to prevent newline injection in the SSE id: frame.
                safe_cursor = str(raw_cursor).replace('\r', '').replace('\n', '')
                cursor = safe_cursor
                if safe_cursor:
                    yield 'id: ' + safe_cursor + '\nevent: checkpoint\ndata: {}\n\n'
                else:
                    yield 'event: checkpoint\ndata: {}\n\n'
                if not page.get('has_more'):
                    remaining = dashboard.SSE_MAX_SECONDS - (time.monotonic() - started)
                    time.sleep(min(2, max(0.0, remaining)))
        finally:
            _release_once()

    try:
        resp = Response(generate(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
        resp.call_on_close(_release_once)
        return resp
    except Exception:
        _release_once()
        raise
