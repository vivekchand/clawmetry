"""Local HTTP adapters for typed daemon Assistant jobs; no inference here."""
from __future__ import annotations

import threading
import time
import uuid

from flask import Response, jsonify

from clawmetry import assistant_stream
from clawmetry.assistant_stream import _frame

UNAVAILABLE = 'The local sync service is unavailable. Start it and retry.'
_HEARTBEAT = object()  # private sentinel; can never match a daemon event name string


def _status_code(val, default):
    if isinstance(val, bool) or not isinstance(val, int):
        return default
    return val if 100 <= val <= 599 else default


def rpc(method, **kwargs):
    from routes.local_query import local_store_via_daemon
    return local_store_via_daemon(method, **kwargs)


def invoke(operation, payload, *, stream=False):
    # A hosted container must never execute using its own credentials or data.
    # Through the shared probe, not a local spelling: this one read CLOUD_MODE
    # and dashboard.CLOUD_MODE but NOT CLAWMETRY_CLOUD, which is the spelling
    # the hosted image's Dockerfile actually sets -- so the guard leaned on
    # two signals that are incidental there while ignoring the deliberate one.
    from helpers.node_store import running_in_cloud
    if running_in_cloud():
        return jsonify(error='Connect the encrypted node transport to use Assistant.'), 503
    rid = uuid.uuid4().hex
    try:
        started = rpc('start_assistant_job', request_id=rid, operation=operation, payload=payload)
    except Exception:
        started = None
    if not isinstance(started, dict):
        return jsonify(error=UNAVAILABLE), 503
    if started.get('error'):
        return jsonify(error=started['error']), _status_code(started.get('http_status'), 503)

    _lock = threading.Lock()
    _cancel_done = [False]

    def cancel():
        with _lock:
            if _cancel_done[0]:
                return
            _cancel_done[0] = True
        try:
            rpc('cancel_assistant_job', request_id=rid)
        except Exception:
            pass

    def events():
        cursor = 0
        deadline = time.monotonic() + 180
        heartbeat = time.monotonic() + assistant_stream.HEARTBEAT_SECONDS
        done_seen = False
        try:
            while time.monotonic() < deadline:
                try:
                    data = rpc('read_assistant_job', request_id=rid, renew=True)
                except Exception:
                    data = None
                if not isinstance(data, dict) or data.get('error'):
                    yield 'error', {'error': UNAVAILABLE}, 503
                    return
                raw_events = data.get('events', [])
                if not isinstance(raw_events, list):
                    yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                    return
                status = _status_code(data.get('http_status'), 200)
                for item in raw_events:
                    if not isinstance(item, dict):
                        yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                        return
                    seq = item.get('seq')
                    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
                        yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                        return
                    if seq <= cursor:
                        continue
                    if seq != cursor + 1:
                        yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                        return
                    cursor = seq
                    event = item.get('event', '')
                    if not isinstance(event, str) or not event or '\r' in event or '\n' in event:
                        yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                        return
                    if 'data' not in item:
                        yield 'error', {'error': 'The live reply was interrupted. Please retry.'}, 502
                        return
                    yield event, item['data'], status
                    if event in ('done', 'error'):
                        done_seen = True
                        return
                if data.get('terminal'):
                    with _lock:
                        _cancel_done[0] = True
                    if not done_seen:
                        yield 'error', {'error': 'The assistant did not complete its response. Please retry.'}, 502
                    return
                if time.monotonic() >= heartbeat:
                    yield _HEARTBEAT, None, 200
                    heartbeat = time.monotonic() + assistant_stream.HEARTBEAT_SECONDS
                time.sleep(0.1)
            yield 'error', {'error': 'The assistant took too long. Try a narrower question.'}, 504
        finally:
            cancel()

    if stream:
        def generate():
            for event, data, _status in events():
                yield ': keepalive\n\n' if event is _HEARTBEAT else _frame(event, data)
        response = Response(generate(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-cache, no-store, no-transform', 'X-Accel-Buffering': 'no'})
        response.call_on_close(cancel)
        return response
    for event, data, status in events():
        if event in ('done', 'error'):
            return jsonify(data), status
    return jsonify(error='The assistant did not complete its response. Please retry.'), 502
