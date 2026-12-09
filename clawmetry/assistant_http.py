"""Local HTTP adapters for typed daemon Assistant jobs; no inference here."""
from __future__ import annotations

import threading
import time
import uuid

from flask import Response, jsonify

from clawmetry import assistant_stream
from clawmetry.assistant_stream import _frame

UNAVAILABLE = 'The local sync service is unavailable. Start it and retry.'
INTERRUPTED = 'The live reply was interrupted. Please retry.'
INCOMPLETE = 'The assistant did not complete its response. Please retry.'
_HEARTBEAT = object()


def _status_code(value, default):
    if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
        return value
    return default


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

    cancel_lock = threading.Lock()
    cancelled = False
    terminal_seen = False

    def mark_terminal():
        nonlocal terminal_seen
        with cancel_lock:
            terminal_seen = True

    def cancel():
        nonlocal cancelled
        with cancel_lock:
            if cancelled or terminal_seen:
                return
            cancelled = True
        try:
            rpc('cancel_assistant_job', request_id=rid)
        except Exception:
            pass

    def events():
        cursor = 0
        deadline = time.monotonic()+180
        heartbeat = time.monotonic()+assistant_stream.HEARTBEAT_SECONDS
        try:
            while time.monotonic() < deadline:
                try:
                    data = rpc('read_assistant_job', request_id=rid, renew=True)
                except Exception:
                    data = None
                if not isinstance(data, dict) or data.get('error'):
                    yield 'error', {'error': UNAVAILABLE}, 503
                    return
                batch = data.get('events', [])
                if not isinstance(batch, list):
                    yield 'error', {'error': INTERRUPTED}, 502
                    return
                is_terminal = data.get('terminal') is True
                for item in batch:
                    if not isinstance(item, dict):
                        yield 'error', {'error': INTERRUPTED}, 502
                        return
                    seq = item.get('seq')
                    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                        yield 'error', {'error': INTERRUPTED}, 502
                        return
                    if seq <= cursor:
                        continue
                    if seq != cursor+1:
                        yield 'error', {'error': INTERRUPTED}, 502
                        return
                    event = item.get('event')
                    if (not isinstance(event, str) or not event or
                            '\r' in event or '\n' in event or 'data' not in item):
                        yield 'error', {'error': INTERRUPTED}, 502
                        return
                    cursor = seq
                    if is_terminal and event in ('done', 'error'):
                        mark_terminal()
                    default_status = 502 if event == 'error' else 200
                    yield event, item['data'], _status_code(data.get('http_status'), default_status)
                if is_terminal:
                    mark_terminal()
                    return
                if time.monotonic() >= heartbeat:
                    yield _HEARTBEAT, None, 200
                    heartbeat = time.monotonic()+assistant_stream.HEARTBEAT_SECONDS
                time.sleep(0.1)
            yield 'error', {'error': 'The assistant took too long. Try a narrower question.'}, 504
        finally:
            cancel()

    if stream:
        def generate():
            completed = False
            for event, data, _status in events():
                if event is _HEARTBEAT:
                    yield ': keepalive\n\n'
                    continue
                if event in ('done', 'error'):
                    completed = True
                yield _frame(event, data)
            if not completed:
                yield _frame('error', {'error': INCOMPLETE})
        response = Response(generate(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-cache, no-store, no-transform', 'X-Accel-Buffering': 'no'})
        response.call_on_close(cancel)
        return response
    for event, data, status in events():
        if event in ('done', 'error'):
            return jsonify(data), status
    return jsonify(error=INCOMPLETE), 502
