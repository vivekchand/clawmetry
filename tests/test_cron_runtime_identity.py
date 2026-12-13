"""Schedule mutations must not cross a native runtime boundary."""
import pytest
from flask import Flask

from clawmetry import sync
import routes.crons as crons


@pytest.mark.parametrize("path,body", [
    ("/api/cron/run", {"jobId": "same-id"}),
    ("/api/cron/toggle", {"jobId": "same-id"}),
    ("/api/cron/delete", {"jobId": "same-id"}),
    ("/api/cron/update", {"jobId": "same-id", "patch": {"name": "test"}}),
    ("/api/cron/same-id/kill", {}),
    ("/api/cron/kill-all", {}),
    ("/api/cron/create", {"name": "test", "schedule": {"kind": "every", "everyMs": 60000}}),
])
def test_foreign_runtime_never_reaches_openclaw(path, body, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "_budget_paused", False)
    calls = []
    monkeypatch.setattr(sync, "run_openclaw_cron", lambda *a, **k:
                        calls.append(a) or {"ok": True, "result": {"jobs": []}})
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post(path, json={**body, "runtime": "hermes"})
    assert calls == []
    assert response.status_code in (400, 409, 501)


def test_unqualified_identical_job_ids_are_ambiguous(monkeypatch):
    calls = []
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k: [
        {"cron_id": "same-id", "agent_type": "openclaw"},
        {"cron_id": "same-id", "agent_type": "hermes"},
    ])
    monkeypatch.setattr(sync, "run_openclaw_cron", lambda *a, **k:
                        calls.append(a) or {"ok": True})
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/delete", json={"jobId": "same-id"})
    assert response.status_code == 409
    assert calls == []


@pytest.mark.parametrize("runtime,rows,status,expected_calls", [
    ("openclaw", [{"cron_id": "same-id", "agent_type": "openclaw"}], 200, ["rm"]),
    (None, [{"cron_id": "same-id", "agent_type": "hermes"}], 409, []),
    (None, [], 404, ["list"]),
])
def test_native_schedule_positive_and_missing_authority(runtime, rows, status, expected_calls, monkeypatch):
    calls = []
    def lookup(method, **kwargs):
        assert method == "query_crons"
        assert kwargs["cron_id"] == "same-id"
        return rows
    monkeypatch.setattr(crons, "_ls_call", lookup)
    monkeypatch.setattr(sync, "run_openclaw_cron", lambda command, *a, **k:
                        calls.append(command) or {"ok": True, "result": {"jobs": []}})
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    body = {"jobId": "same-id"}
    if runtime:
        body["runtime"] = runtime
    response = app.test_client().post("/api/cron/delete", json=body)
    assert response.status_code == status
    assert calls == expected_calls


def test_exact_owner_query_and_proxy_include_identity_beyond_list_cap(tmp_path, monkeypatch):
    from clawmetry import local_store
    from routes import local_query
    monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "events.duckdb")
    store = local_store.LocalStore()
    try:
        for i in range(510):
            store.ingest_cron({"agent_type": "openclaw", "cron_id": f"new-{i}", "enabled": True})
        store.ingest_cron({"agent_type": "hermes", "cron_id": "same-id", "enabled": True})
        store.ingest_cron({"agent_type": "openclaw", "cron_id": "same-id", "enabled": True})
        store._conn.execute("UPDATE crons SET updated_at = 0 WHERE cron_id = 'same-id'")
        assert not any(row["cron_id"] == "same-id" for row in store.query_crons(limit=500))
        monkeypatch.setattr(local_query, "_store", lambda: store)
        app = Flask(__name__)
        app.register_blueprint(local_query.bp_local_query)
        response = app.test_client().post("/__local_query__/query_crons", json={"kwargs": {"cron_id": "same-id"}})
        assert response.status_code == 200
        rows = response.get_json()["result"]
        assert {row["agent_type"] for row in rows} == {"openclaw", "hermes"}
        assert {row["cron_id"] for row in rows} == {"same-id"}
    finally:
        store.stop(flush=False)


@pytest.mark.parametrize("runtime", [False, 0, None, [], {}])
def test_present_invalid_runtime_is_not_normalized_away(runtime, monkeypatch):
    calls = []
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k: [{"cron_id": "same-id", "agent_type": "openclaw"}])
    monkeypatch.setattr(sync, "run_openclaw_cron", lambda *a, **k: calls.append(a) or {"ok": True})
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/delete", json={"runtime": runtime, "jobId": "same-id"})
    assert response.status_code == 400
    assert calls == []


@pytest.mark.parametrize("rows", [{}, "broken", [None], [{"cron_id": "same-id"}], [{"cron_id": "other", "agent_type": "openclaw"}]])
def test_invalid_owner_response_refuses_unqualified_mutation(rows, monkeypatch):
    calls = []
    monkeypatch.setattr(crons, "_ls_call", lambda *a, **k: rows)
    monkeypatch.setattr(sync, "run_openclaw_cron", lambda *a, **k: calls.append(a) or {"ok": True})
    app = Flask(__name__)
    app.register_blueprint(crons.bp_crons)
    response = app.test_client().post("/api/cron/delete", json={"jobId": "same-id"})
    assert response.status_code == 503
    assert calls == []
