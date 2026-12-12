"""Per-event model evidence takes precedence over a mutable session label.

AC-PROM-011.1: SQL preserves per-turn models, including explicit unknowns.
This fake adapter exercises the shared daemon boundary, not a native runtime.
"""
from types import SimpleNamespace

from clawmetry.adapters.base import Event, Session


def test_family_ingest_retains_turn_model_and_explicit_unknown(tmp_path, monkeypatch):
    from clawmetry import entitlements, local_store as ls, sync
    monkeypatch.setattr(ls, 'DB_PATH', tmp_path / 'event-models.duckdb')
    store = ls.LocalStore()
    session = Session(agent='cursor', id='mixed', model='current-picker', started_at=1797069600,
                      ended_at=1797069602)
    events = [Event(agent='cursor', session_id='mixed', id=str(i), type='message',
                    ts=1797069600+i, role='assistant', content='Synthetic response', extra=extra)
              for i, extra in enumerate([{'model':'native-model-a'}, {'model':None}, {}])]
    adapter = SimpleNamespace(name='cursor', detect=lambda: SimpleNamespace(detected=True),
        list_sessions=lambda limit: [session], list_events=lambda sid, limit: events)
    monkeypatch.setattr(ls, 'get_store', lambda *a, **kw: store)
    monkeypatch.setattr(sync, '_family_adapter_classes', lambda: [lambda: adapter])
    monkeypatch.setattr(sync, '_sync_allowed', lambda: True)
    monkeypatch.setattr(sync, '_ingest_keepalive_heartbeat', lambda *a: None)
    monkeypatch.setattr(sync, '_openclaw_spawned_claude_ids', lambda: set())
    monkeypatch.setattr(entitlements, 'get_entitlement', lambda: SimpleNamespace(allows_runtime=lambda r: True))
    try:
        sync.sync_family_runtimes({'node_id':'test-node'}, {}, {})
        store.flush()
        rows = store._fetch('SELECT model FROM events WHERE session_id=? ORDER BY ts', ['cursor:mixed'])
        assert [row[0] for row in rows] == ['native-model-a', None, 'current-picker']
    finally:
        store.stop(flush=True)
        ls.invalidate_aggregate_cache()
