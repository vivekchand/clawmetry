"""AC-PROM-017.1: page mode belongs to the same historical read snapshot."""
import json
import tracemalloc

import pytest

from tests.test_replay_privacy_pages import event


@pytest.fixture
def store(tmp_path, monkeypatch):
    from clawmetry import local_store
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path / "owned-home"))
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "replay.duckdb")
    instance = local_store.LocalStore()
    try:
        yield instance
    finally:
        instance.stop(flush=False)


def seed(instance):
    instance.ingest_replay_events([
        event("a", ts=10, kind="mode.changed", mode={"permission": "default"}),
        event("b", ts=20),
        event("c", ts=30, kind="mode.changed", mode={"permission": "plan"}),
        event("d", ts=40),
    ])


def page(instance, ts, span):
    return instance.query_replay_page(session_id="owned-session", limit=1,
                                      after_ts=ts, after_span_id=span)


def test_direct_forward_and_backward_pages_have_their_own_mode(store):
    from clawmetry.replay_store import build_replay_page_tree
    seed(store)
    assert page(store, 10, "a")["mode_before"] == {"permission": "default"}
    assert page(store, 30, "c")["mode_before"] == {"permission": "plan"}
    earlier = page(store, 10, "a")
    assert build_replay_page_tree("owned-session", earlier)["mode"] == {"permission": "default"}
    changed = page(store, 20, "b")
    assert build_replay_page_tree("owned-session", changed)["mode"] == {"permission": "plan"}


def test_same_timestamp_context_uses_exact_span_tie_order(store):
    store.ingest_replay_events([
        event("0", ts=10, kind="mode.changed", mode={"permission": "default"}),
        event("1", ts=10),
        event("2", ts=10, kind="mode.changed", mode={"permission": "plan"}),
        event("3", ts=10),
    ])
    assert page(store, 10, "0")["mode_before"] == {"permission": "default"}
    assert page(store, 10, "2")["mode_before"] == {"permission": "plan"}


@pytest.mark.parametrize("raw", [None, b"null", b"bad-json", b"x" * (1024 * 1024 + 1),
                                  json.dumps({"permission": "x" * 65}).encode()],
                         ids=["missing", "json-null", "malformed", "oversized", "long-chip"])
def test_latest_unavailable_prior_mode_never_falls_back_to_older_known(store, raw):
    from clawmetry.replay_store import MARKER, build_replay_page_tree
    seed(store)
    store._conn.execute("UPDATE replay_events SET mode=? WHERE span_id='c'", [raw])
    result = page(store, 30, "c")
    assert MARKER in result["mode_before"]
    assert result["coverage"]["mode_context_complete"] is False
    assert build_replay_page_tree("owned-session", result)["mode"].get("permission") is None


def test_context_and_page_share_one_read_snapshot(store, monkeypatch):
    seed(store)
    connection = store._conn
    changed = []

    class Cursor:
        def __init__(self):
            self.inner = connection.cursor()

        def execute(self, sql, *args):
            if "kind='mode.changed'" in sql and not changed:
                changed.append(True)
                connection.execute("UPDATE replay_events SET mode=? WHERE span_id='a'",
                                   [b'{"permission":"plan"}'])
            self.inner.execute(sql, *args)
            return self

        def fetchone(self):
            return self.inner.fetchone()

        def close(self):
            self.inner.close()

    class Connection:
        def cursor(self):
            return Cursor()

    monkeypatch.setattr(store, "_conn", Connection())
    try:
        result = page(store, 10, "a")
    finally:
        monkeypatch.setattr(store, "_conn", connection)
    assert changed
    assert result["mode_before"] == {"permission": "default"}
    assert page(store, 10, "a")["mode_before"] == {"permission": "plan"}


def test_deep_wide_authored_payload_does_not_allocate_a_sibling_stack(store):
    body = {}
    for _ in range(34):
        body = {**{str(i): None for i in range(2000)}, "nested": body}
    assert len(json.dumps(body).encode()) < 1024 * 1024
    tracemalloc.start()
    try:
        store.ingest_replay_events([event(payload=body)])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024


def test_invalid_cursor_error_never_echoes_input(store):
    with pytest.raises(ValueError) as error:
        page(store, "private-invalid-cursor", "a")
    assert "private-invalid-cursor" not in str(error.value)
