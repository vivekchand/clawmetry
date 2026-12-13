"""Committed event deletion stays visible through the existing query caches.

AC-OBS-RET-CACHE-001.1: successful deletion updates event-derived cached views.
AC-OBS-RET-CACHE-001.2: an earlier read cannot refill caches after a prune.
AC-OBS-RET-CACHE-001.3: rollback and empty deletion preserve usable caches.
AC-OBS-RET-CACHE-001.4: fresh results still cache without new database work.

Authored temporary stores test local contracts, not native or hosted workflows.
"""

from __future__ import annotations

import socket
import threading
from datetime import datetime, timedelta, timezone

import pytest

from clawmetry import local_store as ls


@pytest.fixture
def store(tmp_path, monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("network is not part of this store test")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setattr(socket, "getaddrinfo", reject_network)
    monkeypatch.setattr(ls, "DB_PATH", tmp_path / "owned.duckdb")
    monkeypatch.setattr(ls, "_AGG_CACHE_TTL", 20.0)
    monkeypatch.setattr(ls, "_SPEND_FLOW_CACHE_TTL", 60.0)
    with ls._AGG_CACHE_LOCK:
        ls._AGG_CACHE.clear()
        ls._READ_CACHE.clear()
        ls._SPEND_FLOW_CACHE.clear()
    instance = ls.LocalStore()
    now = datetime.now(timezone.utc)
    for index in range(5):
        keep = index == 4
        instance.ingest(
            {
                "id": "event-" + str(index),
                "node_id": "node",
                "agent_id": "agent",
                "agent_type": "claude_code" if keep else "openclaw",
                "session_id": "claude_code:keep" if keep else "remove-" + str(index),
                "event_type": "assistant" if keep else "message",
                "ts": (now - timedelta(seconds=10 - index)).isoformat(),
                "cost_usd": 0.04 if keep else 0.02,
                "token_count": 1100,
                "model": "claude-sonnet-4",
                "data": {
                    "role": "assistant",
                    "content": "inert reply",
                    "extra": {"inputTokens": 1000, "outputTokens": 100},
                },
            }
        )
    instance.flush()
    with instance._write_lock:
        instance._conn.execute(
            "UPDATE events SET created_at=1 WHERE event_type='message'"
        )
    yield instance
    instance.stop(flush=False)


def views(store):
    return (
        store.query_events(limit=100),
        store.query_aggregates(),
        store.query_spend_flow(days=7),
    )


def counts(values):
    events, aggregates, spend = values
    return (
        len(events),
        sum(row["event_count"] for row in aggregates),
        spend["totals"]["calls"],
    )


def raw_count(store):
    with store._write_lock:
        return store._conn.execute("SELECT count(*) FROM events").fetchone()[0]


def remove(store, kind, monkeypatch):
    if kind == "type":
        return store.delete_events_by_type("message")
    if kind == "age":
        return store.prune_events_by_age(7)
    monkeypatch.setattr(ls, "_on_disk_bytes", lambda: 100000)
    return store.vacuum(prune_to_bytes=100)


@pytest.mark.parametrize("kind", ["type", "age", "size"])
def test_committed_delete_invalidates_all_event_views(store, kind, monkeypatch):
    before = views(store)
    assert counts(before) == (5, 5, 5)
    assert before[2]["totals"]["cost_usd"] == pytest.approx(0.12)
    survivor = store.query_events(runtime="claude_code", limit=100)
    assert len(survivor) == 1
    assert remove(store, kind, monkeypatch)["deleted_rows"] == 4
    assert raw_count(store) == 1
    after = views(store)
    assert counts(after) == (1, 1, 1)
    assert sum(row["cost_usd"] for row in after[1]) == pytest.approx(0.04)
    assert after[2]["totals"]["cost_usd"] == pytest.approx(0.04)
    assert store.query_events(runtime="claude_code", limit=100) == survivor
    assert store.query_events(runtime="openclaw", limit=100) == []
    assert all(fresh is cached for fresh, cached in zip(after, views(store)))


@pytest.mark.parametrize("kind", ["type", "age", "size"])
def test_rollback_keeps_events_activity_and_warm_caches(store, kind, monkeypatch):
    before = views(store)
    with store._write_lock:
        activity = store._conn.execute(
            "SELECT epoch,head,floor FROM event_change_head"
        ).fetchall()
    original = store._invalidate_activity_locked
    observed = []

    def fail_inside_transaction():
        original()
        observed.append(
            store._conn.execute("SELECT count(*) FROM events").fetchone()[0]
        )
        raise RuntimeError("inert transaction failure")

    monkeypatch.setattr(store, "_invalidate_activity_locked", fail_inside_transaction)
    with pytest.raises(RuntimeError, match="inert transaction failure"):
        remove(store, kind, monkeypatch)
    assert observed == [1]
    assert raw_count(store) == 5
    with store._write_lock:
        assert (
            store._conn.execute(
                "SELECT epoch,head,floor FROM event_change_head"
            ).fetchall()
            == activity
        )
    assert all(old is current for old, current in zip(before, views(store)))


@pytest.mark.parametrize("kind", ["type", "age", "size"])
def test_empty_delete_preserves_warm_caches(store, kind, monkeypatch):
    with store._write_lock:
        store._conn.execute(
            "UPDATE events SET created_at=?",
            [int(datetime.now(timezone.utc).timestamp() * 1000)],
        )
    before = views(store)
    if kind == "type":
        result = store.delete_events_by_type("absent-type")
    elif kind == "age":
        result = store.prune_events_by_age(7)
    else:
        monkeypatch.setattr(ls, "_on_disk_bytes", lambda: 100000)
        result = store.vacuum(prune_to_bytes=200000)
    assert result["deleted_rows"] == 0
    assert raw_count(store) == 5
    assert all(old is current for old, current in zip(before, views(store)))


def cached_reader(store, path):
    if path == "events":
        return lambda: store.query_events(limit=71), len
    if path == "aggregate":
        return store.query_aggregates, lambda rows: sum(
            row["event_count"] for row in rows
        )
    return lambda: store.query_spend_flow(days=7), lambda value: value["totals"][
        "calls"
    ]


def run_paused_fill(store, path, monkeypatch, during):
    """Pause after real old rows were read, outside the store writer lock."""
    ready, release = threading.Event(), threading.Event()
    results, errors, executions = [], [], []
    read, measure = cached_reader(store, path)
    target = "_query_events_impl" if path == "events" else "_fetch"
    original = getattr(store, target)

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        executions.append(threading.current_thread().name)
        if threading.current_thread().name == "paused-cache-reader":
            ready.set()
            if not release.wait(10):
                raise RuntimeError("cache barrier timed out")
        return result

    def worker():
        try:
            results.append(read())
        except Exception as exc:  # noqa: BLE001 - assert worker failures on the calling thread
            errors.append(exc)

    monkeypatch.setattr(store, target, delayed)
    thread = threading.Thread(target=worker, name="paused-cache-reader")
    try:
        thread.start()
        assert ready.wait(10)
        during(read, measure)
        release.set()
        thread.join(10)
        assert not thread.is_alive()
        assert not errors
        assert (
            measure(results[0]) == 5
        )  # This earlier reader may finish its old snapshot.
        previous_executions = len(executions)
        final = measure(read())
        assert (
            len(executions) == previous_executions
        )  # Existing fresh cache remains useful.
        return final
    finally:
        release.set()
        thread.join(10)


@pytest.mark.parametrize("path", ["events", "aggregate", "spend"])
def test_earlier_fill_cannot_replace_fresh_postdelete_cache(store, path, monkeypatch):
    def during(read, measure):
        assert store.delete_events_by_type("message")["deleted_rows"] == 4
        assert raw_count(store) == 1
        assert measure(read()) == 1

    assert run_paused_fill(store, path, monkeypatch, during) == 1


@pytest.mark.parametrize("path", ["events", "aggregate", "spend"])
@pytest.mark.parametrize(
    "invalidator", ["invalidate_aggregate_cache", "invalidate_read_cache"]
)
def test_ordinary_invalidation_still_allows_existing_fills(
    store, path, invalidator, monkeypatch
):
    def during(read, measure):
        getattr(ls, invalidator)()

    assert run_paused_fill(store, path, monkeypatch, during) == 5


@pytest.mark.parametrize(
    "invalidator", ["invalidate_aggregate_cache", "invalidate_read_cache"]
)
def test_ordinary_invalidators_preserve_their_previous_scope(store, invalidator):
    before = views(store)
    getattr(ls, invalidator)()
    after = views(store)
    assert after[2] is before[2]  # Ordinary ingest/pricing does not clear spend flow.
    assert (after[1] is before[1]) == (invalidator == "invalidate_read_cache")
    assert after[0] is not before[0]


class CheckpointFailure:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, *args, **kwargs):
        if sql.strip().upper() == "CHECKPOINT":
            raise RuntimeError("inert checkpoint failure")
        return self.connection.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.connection, name)


@pytest.mark.parametrize("kind", ["age", "size"])
def test_checkpoint_failure_after_commit_does_not_keep_deleted_views(
    store, kind, monkeypatch
):
    assert counts(views(store)) == (5, 5, 5)
    monkeypatch.setattr(store, "_conn", CheckpointFailure(store._conn))
    assert remove(store, kind, monkeypatch)["deleted_rows"] == 4
    assert raw_count(store) == 1
    assert counts(views(store)) == (1, 1, 1)
