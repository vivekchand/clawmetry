"""A fresh durable store preserves the heartbeat endpoint's public contract."""

from flask import Flask


def test_empty_durable_heartbeat_keeps_nested_contract_without_raw_scans(monkeypatch):
    import dashboard
    from routes import heartbeat, local_query

    monkeypatch.setattr(heartbeat, "is_local_store_read_enabled", lambda: True)
    monkeypatch.setattr(
        local_query, "local_store_via_daemon", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(dashboard, "_heartbeat_interval_sec", 1800)

    def forbidden(*args):
        raise AssertionError("An empty durable store must not scan raw transcripts")

    monkeypatch.setattr(heartbeat, "_compute_heartbeat_data", forbidden)
    app = Flask(__name__)
    app.register_blueprint(heartbeat.bp_heartbeat)
    response = app.test_client().get("/api/heartbeat")
    assert response.status_code == 200
    body = response.get_json()
    assert body["_source"] == "local_store"
    assert body["status"] == "never"
    assert body["last_heartbeat_ts"] == 0
    assert body["last_heartbeat_age_seconds"] is None
    assert body["expected_interval_seconds"] == 1800
    assert body["cadence_24h"] == {
        "expected_beats": 48,
        "actual_beats": 0,
        "on_time_ratio": 0.0,
    }
    assert body["ok_vs_action_24h"] == {
        "heartbeat_ok_count": 0,
        "action_taken_count": 0,
        "ok_ratio": 1.0,
    }
    assert body["recent_beats"] == []
    # Existing aliases stay additive, so older consumers retain their shape.
    assert body["interval_seconds"] == body["expected_interval_seconds"]
    assert body["actual_beats"] == 0
