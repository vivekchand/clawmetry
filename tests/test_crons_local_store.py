"""Tests for the Crons-tab local-store fast paths (epic #964 phase 4).

Mirrors the opt-in pattern used by ``test_sessions_local_fastpath.py`` and
``test_heartbeat_local_store.py``:

  CLAWMETRY_LOCAL_STORE_READ=1 + populated ``crons`` table → response is
  served from DuckDB and tagged ``_source: local_store``. Flag unset OR
  empty store → fast path returns None and the legacy gateway/file path
  runs (we patch the gateway out so we can assert on the response shape
  without standing up a real OpenClaw).

Routes covered:
  /api/crons
  /api/cron/<job_id>/runs
  /api/cron/health-summary
  /api/cron-health
"""

from __future__ import annotations

import importlib

import pytest
from flask import Flask


# ── fixtures ───────────────────────────────────────────────────────────────


def _build_app(tmp_path, monkeypatch, *, enable_fast_path: bool):
    """Build an isolated Flask app with bp_crons + a tmp DuckDB.

    Reload order matters: ``local_store`` first (so its module-level path
    constants pick up the env var), then ``routes.crons`` so its lazy
    imports resolve against the freshly-loaded store.
    """
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "5")
    # CLAWMETRY_ROLE=dashboard makes get_store() hand back a _ProxyStore
    # (clawmetry/local_store.py's non-writer-process branch) instead of
    # opening this test's own tmp DuckDB file directly. cli.py's main()
    # sets this via a bare os.environ[...] = ... (clawmetry/cli.py ~9138)
    # that outlives any one test, so a suite-order neighbour that calls
    # cli.main() (e.g. test_cli_unattended_update.py) leaks it into every
    # test that runs after — this fixture must not depend on running
    # before that neighbour in the file list.
    monkeypatch.delenv("CLAWMETRY_ROLE", raising=False)
    # CLAWMETRY_SAMPLE=1 makes get_store() ignore CLAWMETRY_LOCAL_STORE_PATH
    # entirely and redirect to ~/.clawmetry/sample/sample.duckdb instead
    # (clawmetry/local_store.py's sample-mode branch). sample_data.py's
    # enable_sample_mode() sets it via a bare os.environ[...] = ... with no
    # matching cleanup, so test_sample_data.py::test_enable_sample_mode_*
    # leaks it into every test that runs after it in the same suite-order
    # position — same class of leak as CLAWMETRY_ROLE above.
    monkeypatch.delenv("CLAWMETRY_SAMPLE", raising=False)
    if enable_fast_path:
        monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "1")
    else:
        monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_READ", "0")  # force legacy path

    import clawmetry.local_store as ls
    importlib.reload(ls)
    import routes.crons as cr
    importlib.reload(cr)

    app = Flask(__name__)
    # cron-health calls api_cron_health_summary() under
    # _d.app.test_request_context() — it doesn't need OUR app to be the one,
    # just Flask's app context. Register the blueprint and we're set.
    app.register_blueprint(cr.bp_crons)
    return app, ls, cr


@pytest.fixture
def fast_path_app(tmp_path, monkeypatch):
    app, ls, cr = _build_app(tmp_path, monkeypatch, enable_fast_path=True)
    yield app, ls, cr
    try:
        ls.get_store().stop(flush=True)
    except Exception:
        pass


@pytest.fixture
def no_flag_app(tmp_path, monkeypatch):
    """Same shape as fast_path_app but with CLAWMETRY_LOCAL_STORE_READ unset.
    Used by the negative test that asserts the env gate is honoured."""
    app, ls, cr = _build_app(tmp_path, monkeypatch, enable_fast_path=False)
    yield app, ls, cr
    try:
        ls.get_store().stop(flush=True)
    except Exception:
        pass


def _seed_two_crons(store):
    """Insert two cron jobs typical of an OpenClaw install. Timestamps are
    pinned to ~now so the silent-job detector (>2.5x interval) doesn't fire
    and shadow the per-status health classification we want to assert on."""
    import time
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()
    store.ingest_cron({
        "cron_id": "daily-backup",
        "name": "Daily Backup",
        "schedule": '{"kind":"cron","expr":"0 3 * * *"}',
        "enabled": True,
        "last_run_at": recent_iso,
        "last_status": "success",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 86400000,
        "lastDurationMs": 4500,
        "consecutiveFailures": 0,
    })
    store.ingest_cron({
        "cron_id": "metrics-poll",
        "name": "Metrics Poll",
        # Long enough interval that the recent_iso last_run_at stays inside
        # the 2.5x silent-job window.
        "schedule": '{"kind":"every","everyMs":3600000}',
        "enabled": True,
        "last_run_at": recent_iso,
        "last_status": "error",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 86400000,
        "lastDurationMs": 1200,
        "consecutiveFailures": 4,
        "lastError": "connection refused",
    })


def _seed_runs_for(store, cron_id, n=5, status="ok"):
    """Insert n cron_run events for cron_id via the events table."""
    import time
    for i in range(n):
        store.ingest({
            "id":          f"run-{cron_id}-{i}",
            "node_id":     "agent+test",
            "agent_id":    cron_id,
            "session_id":  f"sess-{cron_id}-{i}",
            "event_type":  "cron_run",
            "ts":          f"2026-05-1{i+1}T07:00:00Z",
            "data":        {"cron_id": cron_id, "status": status, "durationMs": 1000 + i * 100},
            "cost_usd":    0.012,
            "token_count": 200 + i,
        })
    # Block until ring buffer drains.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if store.health()["ring_depth"] == 0:
            return
        time.sleep(0.02)


# ── /api/crons ─────────────────────────────────────────────────────────────


def test_crons_fast_path_returns_local_store_data(fast_path_app):
    """Populated crons table → fast path serves from DuckDB and the response
    keeps the documented {jobs: [...]} contract."""
    app, ls, _cr = fast_path_app
    _seed_two_crons(ls.get_store())

    body = app.test_client().get("/api/crons").get_json()
    assert body.get("_source") == "local_store"
    assert "jobs" in body
    jobs = body["jobs"]
    assert len(jobs) == 2

    by_id = {j["id"]: j for j in jobs}
    assert "daily-backup" in by_id
    assert "metrics-poll" in by_id

    daily = by_id["daily-backup"]
    # Keys the dashboard JS reads.
    for k in ("id", "name", "schedule", "enabled", "state",
              "cost_usd", "cost_session_count", "cost_session_ids"):
        assert k in daily, f"job missing key {k}: {daily}"
    assert daily["enabled"] is True
    assert isinstance(daily["state"], dict)
    # JSON-encoded schedule string in the column should decode to a dict.
    assert isinstance(daily["schedule"], dict)
    assert daily["schedule"].get("kind") == "cron"
    # ISO timestamps must be reshaped into ms ints for the JS layer.
    assert isinstance(daily["state"]["lastRunAtMs"], int)
    assert daily["state"]["lastRunAtMs"] > 0
    assert isinstance(daily["state"]["nextRunAtMs"], int)
    assert daily["state"]["nextRunAtMs"] > 0
    # State extras stashed in the data blob round-trip.
    assert daily["state"]["lastStatus"] == "success"
    assert daily["state"]["lastDurationMs"] == 4500


def test_crons_fast_path_falls_through_when_store_empty(fast_path_app):
    """Empty crons table → fast path returns None and the legacy path runs.
    With no gateway in this test env the legacy path returns {jobs: []}."""
    app, _ls, _cr = fast_path_app
    body = app.test_client().get("/api/crons").get_json()
    # Fell through → no _source tag.
    assert body.get("_source") != "local_store"
    assert "jobs" in body


def test_crons_fast_path_disabled_without_env_flag(no_flag_app):
    """Negative test: CLAWMETRY_LOCAL_STORE_READ unset → DuckDB is never
    queried even with a populated store. The handler defers to the legacy
    gateway/file path."""
    app, ls, _cr = no_flag_app
    _seed_two_crons(ls.get_store())

    body = app.test_client().get("/api/crons").get_json()
    assert body.get("_source") != "local_store"
    assert "jobs" in body


# ── /api/cron/<job_id>/runs ────────────────────────────────────────────────


def test_cron_runs_fast_path_returns_runs(fast_path_app):
    """Populated events table with cron_run rows → fast path returns the
    enriched runs payload tagged with ``_source``."""
    app, ls, _cr = fast_path_app
    _seed_runs_for(ls.get_store(), "daily-backup", n=5)

    body = app.test_client().get("/api/cron/daily-backup/runs").get_json()
    assert body.get("_source") == "local_store"
    assert body.get("jobId") == "daily-backup"
    assert isinstance(body.get("runs"), list)
    assert len(body["runs"]) == 5

    # Most-recent first.
    timestamps = [r["timestamp"] for r in body["runs"]]
    assert timestamps == sorted(timestamps, reverse=True)

    # Every run must carry the contract keys.
    for r in body["runs"]:
        for k in ("sessionId", "timestamp", "status", "durationMs", "costUsd", "tokens"):
            assert k in r, f"run missing key {k}: {r}"

    # Stats block from _enrich_cron_runs.
    stats = body.get("stats", {})
    assert stats.get("totalRuns") == 5
    assert stats.get("successCount") == 5  # default status='ok' from seed


def test_cron_runs_fast_path_filters_by_job_id(fast_path_app):
    """Events for OTHER cron jobs must not leak into a single-job runs query."""
    app, ls, _cr = fast_path_app
    _seed_runs_for(ls.get_store(), "daily-backup", n=3)
    _seed_runs_for(ls.get_store(), "metrics-poll", n=2)

    body = app.test_client().get("/api/cron/daily-backup/runs").get_json()
    assert body.get("_source") == "local_store"
    assert len(body["runs"]) == 3
    # All session ids should reference the daily-backup job.
    assert all("daily-backup" in r["sessionId"] for r in body["runs"])


def test_cron_runs_fast_path_falls_through_when_no_events(fast_path_app):
    """No matching events → fast path returns None → legacy path runs."""
    app, _ls, _cr = fast_path_app
    body = app.test_client().get("/api/cron/daily-backup/runs").get_json()
    # Legacy path enriches an empty list — payload must NOT carry _source tag.
    assert body.get("_source") != "local_store"


# ── /api/cron/health-summary ───────────────────────────────────────────────


def test_health_summary_fast_path_returns_summary(fast_path_app):
    """Populated crons table → health-summary fast path runs and the response
    matches the documented contract."""
    app, ls, _cr = fast_path_app
    _seed_two_crons(ls.get_store())

    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") == "local_store"
    for k in ("jobs", "totals", "hasAnomalies", "hasErrors", "hasSilent"):
        assert k in body, f"health-summary missing key {k}"

    jobs = body["jobs"]
    assert len(jobs) == 2
    by_id = {j["id"]: j for j in jobs}

    # daily-backup: enabled, success, no consecutive failures → ok
    daily = by_id["daily-backup"]
    assert daily["enabled"] is True
    assert daily["health"] == "ok"
    assert daily["lastStatus"] == "success"
    assert daily["lastDurationMs"] == 4500

    # metrics-poll: enabled, error, 4 consecutive failures → error
    metrics = by_id["metrics-poll"]
    assert metrics["enabled"] is True
    assert metrics["health"] == "error"
    assert metrics["consecutiveFailures"] == 4
    assert metrics["lastError"] == "connection refused"

    totals = body["totals"]
    assert totals["total"] == 2
    assert totals["error"] >= 1
    assert body["hasErrors"] is True


def test_health_summary_fast_path_falls_through_when_empty(fast_path_app):
    """Empty crons table → fast path defers to the legacy gateway path
    (which itself has no gateway in test env, so returns an empty summary)."""
    app, _ls, _cr = fast_path_app
    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") != "local_store"
    assert "jobs" in body


def test_health_summary_disabled_without_env_flag(no_flag_app):
    """Env gate honoured: populated store + flag unset → legacy path."""
    app, ls, _cr = no_flag_app
    _seed_two_crons(ls.get_store())
    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") != "local_store"


# ── /api/cron-health (alias on top of health-summary) ──────────────────────


def test_cron_health_alias_inherits_fast_path(fast_path_app):
    """Since /api/cron-health delegates to /api/cron/health-summary, the
    fast-path tag should propagate up to the alias's response."""
    app, ls, _cr = fast_path_app
    _seed_two_crons(ls.get_store())

    body = app.test_client().get("/api/cron-health").get_json()
    assert body.get("_source") == "local_store"
    # Documented alias shape.
    for k in ("crons", "totals", "has_anomalies"):
        assert k in body, f"cron-health missing key {k}"
    crons = body["crons"]
    assert len(crons) == 2
    for c in crons:
        for k in ("id", "name", "enabled", "health", "stats", "recent_runs", "last_error"):
            assert k in c, f"cron-health row missing key {k}: {c}"
        for sk in ("success_rate", "total_runs", "avg_duration_ms", "total_cost_usd"):
            assert sk in c["stats"]


def test_cron_health_disabled_without_env_flag(no_flag_app):
    """Env gate also honoured by the alias: no flag → no fast path."""
    app, ls, _cr = no_flag_app
    _seed_two_crons(ls.get_store())
    body = app.test_client().get("/api/cron-health").get_json()
    assert body.get("_source") != "local_store"


# ── on-exit / detached-run metadata (issue #3501) ──────────────────────────


def _seed_on_exit_cron(store):
    """Insert an on-exit cron with trigger + detach metadata."""
    import time
    now_ms = int(time.time() * 1000)
    store.ingest_cron({
        "cron_id": "watch-build",
        "name": "Watch Build Exit",
        "schedule": '{"kind":"on-exit"}',
        "enabled": True,
        "last_run_at": "",
        "last_status": "success",
        "next_run_at": "",
        "createdAtMs": now_ms - 3600000,
        "lastDurationMs": 800,
        # on-exit trigger / detached-run fields
        "watchedCommand": "make build",
        "lastExitCode": 0,
        "targetSessionId": "sess-abc123",
        "detachedAt": now_ms - 60000,
    })


def test_on_exit_cron_metadata_in_jobs_response(fast_path_app):
    """on-exit trigger fields must round-trip through _row_to_cron_job into
    job.state (issue #3501 — Gap 1)."""
    app, ls, _cr = fast_path_app
    _seed_on_exit_cron(ls.get_store())

    body = app.test_client().get("/api/crons").get_json()
    assert body.get("_source") == "local_store"
    jobs = body.get("jobs", [])
    by_id = {j["id"]: j for j in jobs}
    assert "watch-build" in by_id, f"on-exit job missing from response: {list(by_id)}"

    job = by_id["watch-build"]
    state = job.get("state", {})
    assert state.get("watchedCommand") == "make build", f"watchedCommand missing from state: {state}"
    assert state.get("lastExitCode") == 0, f"lastExitCode missing from state: {state}"
    assert state.get("targetSessionId") == "sess-abc123", f"targetSessionId missing from state: {state}"
    assert state.get("detachedAt") is not None, f"detachedAt missing from state: {state}"
    # Must NOT also appear at the top level (carry-through excluded them)
    assert "watchedCommand" not in job, f"watchedCommand leaked to top-level: {job}"


def test_on_exit_cron_appears_in_agent_intentions(fast_path_app):
    """on-exit cron with no nextRunAtMs must still appear in /api/agent-intentions
    (issue #3501 — Gap 2). The job is surfaced at window_end so it's visible."""
    app, ls, _cr = fast_path_app
    _seed_on_exit_cron(ls.get_store())

    body = app.test_client().get("/api/agent-intentions").get_json()
    intentions = body.get("intentions", [])
    on_exit_entries = [i for i in intentions if i.get("jobId") == "watch-build"]
    assert on_exit_entries, (
        f"on-exit job 'watch-build' missing from intentions; got jobIds: "
        f"{[i.get('jobId') for i in intentions]}"
    )
    entry = on_exit_entries[0]
    assert entry.get("scheduleKind") == "on-exit"
    # Trigger metadata must be forwarded into the intention entry
    assert entry.get("watchedCommand") == "make build", f"watchedCommand missing from intention: {entry}"
    assert entry.get("lastExitCode") == 0, f"lastExitCode missing from intention: {entry}"


# ── cron-level model field (issue #3568) ───────────────────────────────────


def test_cron_model_field_surfaced_in_jobs_response(fast_path_app):
    """Cron jobs with a per-job model field must carry it through the DuckDB
    fast path so the dashboard can display the configured agent-turn model
    (OpenClaw Control UI Quick Create — harness gap #3568)."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id":     "model-cron",
        "name":        "Model-pinned job",
        "schedule":    '{"kind":"cron","expr":"0 9 * * 1-5"}',
        "enabled":     True,
        "last_run_at": recent_iso,
        "last_status": "success",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 3600000,
        "model":       "claude-haiku-4-5-20251001",
    })

    body = app.test_client().get("/api/crons").get_json()
    jobs = body.get("jobs", [])
    matched = [j for j in jobs if j.get("id") == "model-cron"]
    assert matched, f"model-cron not found in response; got ids: {[j.get('id') for j in jobs]}"
    assert matched[0].get("model") == "claude-haiku-4-5-20251001", (
        f"model field missing or wrong in cron job; job dict: {matched[0]}"
    )


def test_cron_without_model_field_unaffected(fast_path_app):
    """Crons ingested without a model field must not gain a spurious 'model' key
    (None values are filtered by setdefault in _row_to_cron_job)."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id":     "no-model-cron",
        "name":        "No-model job",
        "schedule":    '{"kind":"every","everyMs":3600000}',
        "enabled":     True,
        "last_run_at": recent_iso,
        "last_status": "success",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 3600000,
    })

    body = app.test_client().get("/api/crons").get_json()
    jobs = body.get("jobs", [])
    matched = [j for j in jobs if j.get("id") == "no-model-cron"]
    assert matched, f"no-model-cron not in response"
    # model key should be absent (None is not set via setdefault)
    assert "model" not in matched[0] or matched[0].get("model") is None, (
        f"unexpected model value in cron without model field: {matched[0]}"
    )


# ── cron-level model field in health-summary (issue #3673) ─────────────────


def test_health_summary_model_field_surfaced(fast_path_app):
    """Per-cron model must appear in /api/cron/health-summary job entries so
    the health view can display which model each job is pinned to (OpenClaw
    CHANGELOG #95341 — harness gap #3673)."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id":     "model-health-cron",
        "name":        "Model-pinned health job",
        "schedule":    '{"kind":"cron","expr":"0 9 * * 1-5"}',
        "enabled":     True,
        "last_run_at": recent_iso,
        "last_status": "success",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 3600000,
        "model":       "claude-haiku-4-5-20251001",
    })

    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") == "local_store"
    jobs = body.get("jobs", [])
    matched = [j for j in jobs if j.get("id") == "model-health-cron"]
    assert matched, f"model-health-cron not found in health-summary; got ids: {[j.get('id') for j in jobs]}"
    assert matched[0].get("model") == "claude-haiku-4-5-20251001", (
        f"model field missing or wrong in health-summary job; got: {matched[0]}"
    )


# ── run_ledger cross-check (issue #5866) ────────────────────────────────────


def _seed_run_ledger_cron_runs(store, job_id, statuses):
    """Insert ``run_ledger`` rows for ``job_id``, newest last in ``statuses``.

    Mirrors what ``sync_run_ledger`` mirrors from OpenClaw's own
    ``task_runs`` table: ``runtime='cron'``, ``source_id=job_id``."""
    import time
    base_ms = int(time.time() * 1000) - len(statuses) * 60000
    for i, status in enumerate(statuses):
        ts = base_ms + i * 60000
        store.ingest_run_ledger_row({
            "task_id": f"run-{job_id}-{i}",
            "runtime": "cron",
            "source_id": job_id,
            "status": status,
            "created_at": ts,
            "last_event_at": ts,
            "error": "heartbeat skipped: no-route" if status == "failed" else None,
        })


def test_health_summary_catches_failures_the_state_blob_missed(fast_path_app):
    """Issue #5866: a cron job whose own state blob has NO run history
    (``consecutiveFailures`` stuck at 0, as OpenClaw leaves it for a job
    that fires and skips every time) must still grade ``error`` once
    ``run_ledger`` shows its recent runs failing — not ``ok`` on no
    evidence."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id": "heartbeat-main",
        "name": "heartbeat-main",
        "schedule": '{"kind":"every","everyMs":3600000}',
        "enabled": True,
        "last_run_at": recent_iso,
        "last_status": "pending",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 86400000,
        # No consecutiveFailures/lastError in the state blob at all — this
        # is the "runs7d: null" case from the issue: OpenClaw's own
        # bookkeeping never saw a failure because the run "skipped"
        # rather than erroring.
    })
    # 5 consecutive failed runs on record in the ledger.
    _seed_run_ledger_cron_runs(
        ls.get_store(), "heartbeat-main",
        ["succeeded", "succeeded", "failed", "failed", "failed"],
    )

    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") == "local_store"
    jobs = {j["id"]: j for j in body["jobs"]}
    job = jobs["heartbeat-main"]

    assert job["consecutiveFailures"] == 3, job
    assert job["health"] == "error", job
    assert job["lastStatus"] == "failed", job
    assert job["lastError"], job
    assert body["totals"]["error"] >= 1
    assert body["hasErrors"] is True


def test_health_summary_ledger_does_not_override_a_worse_state_count(fast_path_app):
    """When the state blob already reports MORE consecutive failures than
    the (possibly truncated) ledger slice, keep the state's count rather
    than silently improving a job's grade."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id": "flaky-job",
        "name": "Flaky Job",
        "schedule": '{"kind":"every","everyMs":3600000}',
        "enabled": True,
        "last_run_at": recent_iso,
        "last_status": "error",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 86400000,
        "consecutiveFailures": 9,
        "lastError": "boom",
    })
    _seed_run_ledger_cron_runs(ls.get_store(), "flaky-job", ["failed"])

    body = app.test_client().get("/api/cron/health-summary").get_json()
    job = {j["id"]: j for j in body["jobs"]}["flaky-job"]
    assert job["consecutiveFailures"] == 9, job
    assert job["health"] == "error", job


def test_health_summary_cron_without_model_gets_empty_string(fast_path_app):
    """Crons without a model field must surface 'model': '' in health-summary
    (not a missing key) so the JS layer can use a uniform `job.model || ''`
    pattern."""
    import time
    from datetime import datetime, timezone, timedelta

    app, ls, _cr = fast_path_app
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(seconds=30)).isoformat()
    next_iso = (now + timedelta(minutes=5)).isoformat()

    ls.get_store().ingest_cron({
        "cron_id":     "no-model-health-cron",
        "name":        "No-model health job",
        "schedule":    '{"kind":"every","everyMs":3600000}',
        "enabled":     True,
        "last_run_at": recent_iso,
        "last_status": "success",
        "next_run_at": next_iso,
        "createdAtMs": int(time.time() * 1000) - 3600000,
    })

    body = app.test_client().get("/api/cron/health-summary").get_json()
    assert body.get("_source") == "local_store"
    jobs = body.get("jobs", [])
    matched = [j for j in jobs if j.get("id") == "no-model-health-cron"]
    assert matched, f"no-model-health-cron not found in health-summary"
    assert matched[0].get("model") == "", (
        f"expected empty string for model-less cron in health-summary; got: {matched[0].get('model')!r}"
    )


def test_parse_iso_to_ms_guards_bool_and_non_finite():
    """Bool and non-finite float timestamps must degrade to 0 instead of raising or coercing."""
    import routes.crons as crons_mod

    assert crons_mod._parse_iso_to_ms(True) == 0
    assert crons_mod._parse_iso_to_ms(False) == 0
    assert crons_mod._parse_iso_to_ms(float("nan")) == 0
    assert crons_mod._parse_iso_to_ms(float("inf")) == 0
    assert crons_mod._parse_iso_to_ms(float("-inf")) == 0
    assert crons_mod._parse_iso_to_ms(1700000000000) == 1700000000000


def test_row_to_cron_job_guards_malformed_created_at_ms():
    """Non-numeric, boolean, or non-finite createdAtMs in data blob must fall back to 0."""
    import routes.crons as crons_mod

    for bad in ("not-a-number", float("nan"), float("inf"), True, {"bad": 1}):
        job = crons_mod._row_to_cron_job({
            "cron_id": "job-bad-ts",
            "name": "Bad TS Job",
            "schedule": "0 * * * *",
            "enabled": True,
            "data": {"createdAtMs": bad},
        })
        assert job["createdAtMs"] == 0


def test_try_local_store_crons_skips_non_dict_rows(monkeypatch):
    """Non-dict rows returned by _ls_call must be skipped instead of raising."""
    import routes.crons as crons_mod

    rows = [
        None,
        "corrupt-row",
        123,
        {"cron_id": "valid-job", "name": "Valid", "schedule": "0 * * * *", "enabled": True, "data": {}},
    ]
    monkeypatch.setattr(crons_mod, "_ls_call", lambda method, **kw: rows)
    out = crons_mod._try_local_store_crons()
    assert out is not None and out["_source"] == "local_store"
    assert [j["id"] for j in out["jobs"]] == ["valid-job"]
