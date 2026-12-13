"""Device-pairing diagnostics cannot retain source secrets.

AC-PROM-017.1: failure paths withhold private source values from diagnostics.
"""
import importlib
import logging

import pytest


@pytest.fixture(autouse=True)
def capture_actual_sync_logger(monkeypatch):
    # Some supported environments configure sync's own stream handler with
    # propagation disabled. Include its real records in caplog as well.
    sync = importlib.import_module("clawmetry.sync")
    monkeypatch.setattr(sync.log, "propagate", True)


@pytest.mark.parametrize("branch", ["adapter", "store", "rpc"])
def test_pairing_setup_diagnostics_never_copy_source_exception(monkeypatch, caplog, branch):
    import builtins
    sync = importlib.import_module("clawmetry.sync")
    adapter = importlib.import_module("clawmetry.adapters.openclaw")
    store_module = importlib.import_module("clawmetry.local_store")
    inert_canary = "ghp_" + "A" * 40

    def fail(*args, **kwargs):
        raise ValueError(inert_canary)

    monkeypatch.setattr(store_module, "get_store", fail if branch == "store" else lambda: object())
    monkeypatch.setattr(adapter, "_gateway_trusted_proxy_devices", fail)
    if branch == "adapter":
        actual_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name == "clawmetry.adapters.openclaw":
                raise ImportError(inert_canary)
            return actual_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", guarded_import)
    with caplog.at_level(logging.DEBUG, logger=sync.log.name):
        assert sync.sync_device_pairing_events({"node_id": "owned-node"}) == 0
    assert inert_canary not in caplog.text
    assert any("sync_device_pairing_events" in record.message for record in caplog.records)


def test_failed_device_ingest_diagnostic_is_fixed_and_counts_remain_actual(monkeypatch, caplog):
    sync = importlib.import_module("clawmetry.sync")
    adapter = importlib.import_module("clawmetry.adapters.openclaw")
    store_module = importlib.import_module("clawmetry.local_store")
    inert_canary = "ghp_" + "A" * 40
    devices = [{"id": inert_canary}, {"id": "owned-success"}]
    monkeypatch.setattr(adapter, "_gateway_trusted_proxy_devices", lambda: {"gatewayTrustedProxyDevices": devices})
    monkeypatch.setattr(sync, "_SEEN_PAIRING_DEVICES", {})
    written, flushed = [], []

    class Store:
        def ingest_device_pairing_event(self, row):
            if row["device_id"] == inert_canary:
                raise ValueError(inert_canary)
            written.append(row)

        def flush(self):
            flushed.append(True)

    monkeypatch.setattr(store_module, "get_store", lambda: Store())
    with caplog.at_level(logging.DEBUG, logger=sync.log.name):
        count = sync.sync_device_pairing_events({"node_id": "owned-node"})
    assert count == 1 and len(written) == 1 and flushed == [True]
    assert inert_canary not in caplog.text
    assert any("ingest failed" in record.message for record in caplog.records)
