"""Failed pairing audit writes must remain eligible for retry.

AC-OBS-PAIRING-RETRY-001: only a successful upsert establishes deduplication.
Authored gateway observations and owned DuckDB, without native pairing.
"""

import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def pairing(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_NO_CLOUD", "1")
    monkeypatch.setenv("CLAWMETRY_AUTO_COMPACT", "0")
    original_expanduser = os.path.expanduser

    def owned_expanduser(value):
        if type(value) is str:
            for prefix in ("~/.clawmetry", "~/.openclaw"):
                if value == prefix or value.startswith(prefix + "/"):
                    return str(tmp_path / prefix[2:]) + value[len(prefix):]
        return original_expanduser(value)

    with monkeypatch.context() as context:
        context.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        context.setattr(os.path, "expanduser", owned_expanduser)
        from clawmetry import local_store, sync
        from clawmetry.adapters import openclaw

        monkeypatch.setattr(local_store, "DB_PATH", tmp_path / "events.duckdb")
        store = local_store.LocalStore()

    seen = {}
    monkeypatch.setattr(sync, "_SEEN_PAIRING_DEVICES", seen)
    monkeypatch.setattr(sync.log, "propagate", True)
    devices = []
    attempts = []
    failures = set()
    after_failures = set()

    def ingest(row):
        attempts.append(row["device_id"])
        if row["device_id"] in failures:
            failures.remove(row["device_id"])
            raise RuntimeError("ghp_" + "Z" * 40)
        store.ingest_device_pairing_event(row)
        if row["device_id"] in after_failures:
            after_failures.remove(row["device_id"])
            raise RuntimeError("owned post-write failure")

    monkeypatch.setattr(
        openclaw, "_gateway_trusted_proxy_devices",
        lambda: {"gatewayTrustedProxyDevices": devices},
    )
    monkeypatch.setattr(
        local_store, "get_store",
        lambda: SimpleNamespace(ingest_device_pairing_event=ingest, flush=store.flush),
    )
    context = SimpleNamespace(
        run=lambda: sync.sync_device_pairing_events({"node_id": "owned-node"}),
        devices=devices, attempts=attempts, failures=failures,
        after_failures=after_failures,
        seen=seen, store=store, logger=sync.log.name,
    )
    try:
        yield context
    finally:
        store.stop(flush=False)


def test_failed_upsert_retries_then_deduplicates_after_success(pairing, caplog):
    pairing.devices.append({"id": "owned-retry"})
    pairing.failures.add("owned-retry")
    with caplog.at_level(logging.DEBUG, logger=pairing.logger):
        assert pairing.run() == 0
        assert "owned-retry:manual" not in pairing.seen
        assert pairing.store.query_device_pairing_events() == []
        assert pairing.run() == 1
        assert pairing.run() == 0
    assert pairing.attempts == ["owned-retry", "owned-retry"]
    rows = pairing.store.query_device_pairing_events()
    assert len(rows) == 1 and rows[0]["device_id"] == "owned-retry"
    assert "ghp_" + "Z" * 40 not in caplog.text


def test_one_failed_device_does_not_repeat_successful_siblings(pairing):
    pairing.devices.extend([{"id": "owned-retry"}, {"id": "owned-success"}])
    pairing.failures.add("owned-retry")
    assert pairing.run() == 1
    assert pairing.run() == 1
    assert pairing.run() == 0
    assert pairing.attempts == ["owned-retry", "owned-success", "owned-retry"]
    assert len(pairing.store.query_device_pairing_events()) == 2


def test_manual_to_auto_is_a_distinct_audit_observation(pairing):
    device = {"id": "owned-device", "autoApproved": False}
    pairing.devices.append(device)
    assert pairing.run() == 1
    device["autoApproved"] = True
    assert pairing.run() == 1
    assert pairing.run() == 0
    rows = pairing.store.query_device_pairing_events()
    assert len(rows) == 2
    assert {row["approval_method"] for row in rows} == {"manual", "auto"}


def test_repeated_observation_after_process_restart_keeps_one_row(pairing):
    pairing.devices.append({"id": "owned-device"})
    assert pairing.run() == 1
    pairing.seen.clear()
    assert pairing.run() == 1
    assert len(pairing.store.query_device_pairing_events()) == 1


def test_retry_after_a_write_then_exception_is_idempotent(pairing):
    pairing.devices.append({"id": "owned-device"})
    pairing.after_failures.add("owned-device")
    assert pairing.run() == 0
    assert "owned-device:manual" not in pairing.seen
    assert len(pairing.store.query_device_pairing_events()) == 1
    assert pairing.run() == 1
    assert len(pairing.store.query_device_pairing_events()) == 1
    assert pairing.run() == 0
