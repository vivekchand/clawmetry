"""Tests for clawmetry/telemetry.py — first-run anonymous install ping.

These tests stub the network layer entirely so nothing actually leaves
the box. The telemetry module is intentionally fault-tolerant, so we
also test the failure paths (network down, can't write install_id,
opt-out) all stay silent.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def telemetry(monkeypatch, tmp_path):
    """Reload telemetry with CONFIG_DIR pointed at a tmp path so the
    test never touches the user's real ~/.clawmetry/."""
    from clawmetry import telemetry as t
    importlib.reload(t)
    monkeypatch.setattr(t, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(t, "INSTALL_ID_FILE", tmp_path / "install_id")
    monkeypatch.setattr(t, "OPTOUT_MARKER", tmp_path / "notelemetry")
    monkeypatch.setattr(t, "STATE_FILE", tmp_path / "telemetry_state.json")
    # Strip any CI env vars the test runner might have set so detection
    # tests aren't poisoned by GitHub Actions itself.
    for k in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "CIRCLECI", "TRAVIS",
              "BUILDKITE", "JENKINS_URL", "TEAMCITY_VERSION",
              "BITBUCKET_BUILD_NUMBER", "CODEBUILD_BUILD_ID", "DRONE",
              "AGENT_NAME", "CLAWMETRY_NO_TELEMETRY", "DO_NOT_TRACK"):
        monkeypatch.delenv(k, raising=False)
    return t


def test_optout_via_env(telemetry, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_NO_TELEMETRY", "1")
    assert telemetry._is_optout() is True
    assert telemetry.maybe_ping("0.0.0") is None


def test_optout_via_do_not_track(telemetry, monkeypatch):
    """W3C-style cross-tool opt-out should also disable us."""
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert telemetry._is_optout() is True


def test_optout_env_falsy_values_are_off(telemetry, monkeypatch):
    """Empty / 0 / false should NOT be treated as opt-out."""
    for val in ("", "0", "false", "False"):
        monkeypatch.setenv("CLAWMETRY_NO_TELEMETRY", val)
        assert telemetry._is_optout() is False, f"unexpected opt-out for {val!r}"


def test_optout_via_marker_file(telemetry):
    telemetry.OPTOUT_MARKER.touch()
    assert telemetry._is_optout() is True


def test_install_id_persisted_and_reused(telemetry):
    a = telemetry._ensure_install_id()
    b = telemetry._ensure_install_id()
    assert a == b, "second call must return the same id"
    assert telemetry.INSTALL_ID_FILE.exists()


def test_install_id_regenerated_if_corrupted(telemetry):
    """A garbage install_id file should be replaced, not crash."""
    telemetry.INSTALL_ID_FILE.write_text("not-a-uuid! has spaces and bangs\n")
    new = telemetry._ensure_install_id()
    assert new and len(new) > 16
    assert " " not in new


def test_ci_detection_priority(telemetry, monkeypatch):
    """When multiple CI vars are set, the more-specific one wins."""
    # Some providers leave CI=true set even when running in a different
    # provider's environment; the specific provider should be picked.
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    is_ci, name = telemetry._detect_ci()
    assert is_ci is True
    assert name == "github_actions"


def test_ci_detection_none(telemetry):
    is_ci, name = telemetry._detect_ci()
    assert is_ci is False
    assert name is None


def test_agent_detection_openclaw(telemetry, tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    (fake_home / ".openclaw").mkdir()
    monkeypatch.setattr(telemetry, "_AGENT_DIRS",
                        (("openclaw", fake_home / ".openclaw"),))
    assert telemetry._detect_agent() == "openclaw"


def test_agent_detection_none(telemetry, tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "_AGENT_DIRS",
                        (("openclaw", tmp_path / "nope"),))
    assert telemetry._detect_agent() == "none"


def test_payload_shape(telemetry):
    p = telemetry._build_payload("9.9.9")
    # Required fields
    assert set(p) == {"install_id", "event", "version", "os", "os_version",
                      "python", "agent", "is_ci", "ci_provider"}
    assert p["event"] == "install"
    assert p["version"] == "9.9.9"
    assert p["os"]  # platform.system() always returns something
    # PII NOT in payload
    payload_str = json.dumps(p).lower()
    import getpass, socket
    assert getpass.getuser().lower() not in payload_str
    assert socket.gethostname().lower() not in payload_str


def test_post_swallows_network_error(telemetry):
    """A 500 / DNS failure / timeout must NEVER raise."""
    def boom(*a, **kw):
        raise OSError("network down")
    with patch("urllib.request.urlopen", side_effect=boom):
        # Should not raise.
        telemetry._post({"install_id": "x", "version": "1.0.0"},
                        "http://example.invalid/api/install")


def test_pinged_marker_prevents_double_post(telemetry):
    """Once we've successfully pinged, subsequent _send_in_background
    calls must be no-ops to avoid hammering the cloud."""
    install_id = telemetry._ensure_install_id()
    assert telemetry._has_pinged_this_install(install_id) is False
    telemetry._mark_pinged(install_id)
    assert telemetry._has_pinged_this_install(install_id) is True


def test_maybe_ping_optout_returns_none(telemetry, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_NO_TELEMETRY", "1")
    with patch("urllib.request.urlopen") as urlopen:
        result = telemetry.maybe_ping("0.0.0")
        # No thread spawned, no network call.
        assert result is None
        urlopen.assert_not_called()


def test_maybe_ping_spawns_daemon_thread(telemetry):
    """Happy path: thread is started, daemon=True, won't block exit."""
    with patch("urllib.request.urlopen"):
        t = telemetry.maybe_ping("0.0.0")
        assert t is not None
        assert t.daemon is True
        t.join(timeout=5)


def test_payload_omits_ci_provider_when_not_ci(telemetry):
    """ci_provider should be None when is_ci is False — server filters
    these out of the 'CI installs' table."""
    p = telemetry._build_payload("0.0.0")
    if not p["is_ci"]:
        assert p["ci_provider"] is None


# ---------------------------------------------------------------------------
# Install-lifecycle state machine (install → silent → update)
# ---------------------------------------------------------------------------

def _run_send(telemetry, version):
    """Run the background worker synchronously, capturing posted payloads."""
    sent = []
    with patch.object(telemetry, "_post", side_effect=lambda p, u: sent.append(p)):
        telemetry._send_in_background(version)
    return sent


def test_fresh_install_sends_install_event(telemetry):
    sent = _run_send(telemetry, "1.0.0")
    assert [p["event"] for p in sent] == ["install"]
    state = telemetry._read_state()
    assert state["last_version"] == "1.0.0"
    assert state["first_version"] == "1.0.0"


def test_same_version_second_run_is_silent(telemetry):
    _run_send(telemetry, "1.0.0")
    sent = _run_send(telemetry, "1.0.0")
    assert sent == []


def test_version_change_sends_update(telemetry):
    _run_send(telemetry, "1.0.0")
    sent = _run_send(telemetry, "1.1.0")
    assert [p["event"] for p in sent] == ["update"]
    state = telemetry._read_state()
    assert state["last_version"] == "1.1.0"
    assert state["first_version"] == "1.0.0", "first_version must not move"


def test_legacy_pinged_install_reports_update_not_install(telemetry):
    """Pre-state installs (only the .pinged marker on disk) already have
    a first_run row in the cloud — their next report must be an update,
    never a second install."""
    install_id = telemetry._ensure_install_id()
    telemetry._mark_pinged(install_id)
    sent = _run_send(telemetry, "2.0.0")
    assert [p["event"] for p in sent] == ["update"]


def test_corrupt_state_file_does_not_crash(telemetry):
    telemetry.STATE_FILE.write_text("{not json!!", encoding="utf-8")
    sent = _run_send(telemetry, "1.0.0")
    assert [p["event"] for p in sent] == ["install"]


def test_state_write_also_writes_legacy_marker(telemetry):
    """Downgrade safety: an older clawmetry only knows the .pinged
    marker; it must stay silent after this version has reported."""
    _run_send(telemetry, "1.0.0")
    install_id = telemetry._ensure_install_id()
    assert telemetry._has_pinged_this_install(install_id) is True


def test_ping_event_onboarded_payload(telemetry):
    sent = []
    with patch.object(telemetry, "_post", side_effect=lambda p, u: sent.append(p)):
        telemetry._send_event_in_background(
            "onboarded", "1.0.0", {"onboarding_state": "selfhost_trial"})
    assert len(sent) == 1
    assert sent[0]["event"] == "onboarded"
    assert sent[0]["onboarding_state"] == "selfhost_trial"


def test_ping_event_respects_optout(telemetry, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_NO_TELEMETRY", "1")
    with patch("urllib.request.urlopen") as urlopen:
        assert telemetry.ping_event("onboarded", "1.0.0") is None
        urlopen.assert_not_called()


# ── ping_once: once-per-install events (REQ-OGV-001) ─────────────────────────

def test_ping_once_sends_first_time_then_never_again(telemetry):
    """AC-OGV-001.1 / AC-OGV-001.2: the first call posts, every later call
    for the same event is a no-op, even across a module reload (state is on
    disk, not in memory)."""
    sent = []
    with patch.object(telemetry, "ping_event",
                      side_effect=lambda e, v, x=None: sent.append(e) or object()):
        assert telemetry.ping_once("gate_shown", "1.0.0") is not None
        assert telemetry.ping_once("gate_shown", "1.0.0") is None
        assert telemetry.ping_once("gate_shown", "1.0.1") is None
    assert sent == ["gate_shown"]
    state = json.loads((telemetry.STATE_FILE).read_text())
    assert "gate_shown" in state["once_events"]


def test_ping_once_is_per_event(telemetry):
    sent = []
    with patch.object(telemetry, "ping_event",
                      side_effect=lambda e, v, x=None: sent.append(e) or object()):
        telemetry.ping_once("gate_shown", "1.0.0")
        telemetry.ping_once("something_else", "1.0.0")
    assert sent == ["gate_shown", "something_else"]


def test_ping_once_keeps_existing_lifecycle_state(telemetry):
    """The once-marker must not clobber the version bookkeeping
    ``_derive_event`` relies on, or the next startup would re-send
    ``install``."""
    telemetry._record_reported("abc", "1.0.0", "install")
    with patch.object(telemetry, "ping_event", return_value=object()):
        telemetry.ping_once("gate_shown", "1.0.0")
    state = telemetry._read_state()
    assert state["last_version"] == "1.0.0"
    assert state["install_id"] == "abc"
    assert telemetry._derive_event("abc", "1.0.0") is None


def test_ping_once_respects_optout(telemetry, monkeypatch):
    """AC-OGV-001.3: opted out means nothing is sent AND nothing is
    recorded (so opting back in later still reports the first sighting)."""
    monkeypatch.setenv("CLAWMETRY_NO_TELEMETRY", "1")
    with patch("urllib.request.urlopen") as urlopen:
        assert telemetry.ping_once("gate_shown", "1.0.0") is None
        urlopen.assert_not_called()
    assert "once_events" not in telemetry._read_state()


def test_optout_env_falsy_values_are_case_insensitive(telemetry, monkeypatch):
    for var in ("CLAWMETRY_NO_TELEMETRY", "DO_NOT_TRACK"):
        monkeypatch.delenv("CLAWMETRY_NO_TELEMETRY", raising=False)
        monkeypatch.delenv("DO_NOT_TRACK", raising=False)
        for val in ("FALSE", "No", "OFF", "  false  "):
            monkeypatch.setenv(var, val)
            assert telemetry._is_optout() is False, f"unexpected opt-out for {var}={val!r}"
        monkeypatch.setenv(var, "1")
        assert telemetry._is_optout() is True


def test_ci_detection_ignores_falsy_env_overrides(telemetry, monkeypatch):
    for val in ("0", "false", "FALSE", "no", "off"):
        monkeypatch.setenv("CI", val)
        assert telemetry._detect_ci() == (False, None), f"unexpected CI hit for CI={val!r}"

    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    monkeypatch.setenv("CI", "true")
    assert telemetry._detect_ci() == (True, "generic")


def test_resolve_telemetry_url_and_post_strip_whitespace(telemetry, monkeypatch):
    monkeypatch.setenv("SELF_HOSTED", "true")
    monkeypatch.setenv("CLAWMETRY_TELEMETRY_URL", "   ")
    assert telemetry._resolve_telemetry_url() == ""

    monkeypatch.setenv("CLAWMETRY_TELEMETRY_URL", "  https://collector.acme.internal/i  ")
    assert telemetry._resolve_telemetry_url() == "https://collector.acme.internal/i"

    captured = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b""

    def fake_urlopen(req, timeout=None, context=None):
        captured.append((req.full_url, dict(req.header_items()), context))
        return _Resp()

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        telemetry._post(
            {"version": "1.0.0"},
            "  https://collector.acme.internal/i  ",
            api_key="  cm_live_123  ",
        )

    assert len(captured) == 1
    url, headers, ctx = captured[0]
    assert url == "https://collector.acme.internal/i"
    assert ctx is not None
    assert headers.get("Authorization") == "Bearer cm_live_123"


def test_ensure_install_id_preserves_uppercase_uuid(telemetry):
    upper = "550E8400-E29B-41D4-A716-446655440000"
    telemetry.INSTALL_ID_FILE.write_text(upper + "\n", encoding="utf-8")
    assert telemetry._ensure_install_id() == upper.lower()


def test_ping_once_serializes_concurrent_calls_and_preserves_lifecycle_state(telemetry, monkeypatch):
    import threading
    import time

    orig_read = telemetry._read_state

    def slow_read():
        data = orig_read()
        time.sleep(0.05)
        return data

    monkeypatch.setattr(telemetry, "_read_state", slow_read)

    sent = []
    monkeypatch.setattr(
        telemetry,
        "ping_event",
        lambda e, v, x=None: sent.append(e) or object(),
    )

    barrier = threading.Barrier(2)
    results = []

    def worker():
        barrier.wait()
        results.append(telemetry.ping_once("gate_shown", "1.0.0"))

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5)

    assert sent == ["gate_shown"]
    assert sum(1 for r in results if r is not None) == 1

    # Concurrent _record_reported + ping_once must not clobber each other's keys.
    barrier2 = threading.Barrier(2)

    def rec_worker():
        barrier2.wait()
        telemetry._record_reported("id-1", "1.2.3", "install")

    def once_worker():
        barrier2.wait()
        telemetry.ping_once("second_event", "1.2.3")

    t1 = threading.Thread(target=rec_worker)
    t2 = threading.Thread(target=once_worker)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)

    final_state = orig_read()
    assert final_state.get("last_version") == "1.2.3"
    assert "second_event" in final_state.get("once_events", {})


def test_build_desktop_payload_clamps_negative_open_count_and_strips_fields(telemetry, monkeypatch, tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"api_key": "  cm_live_xyz  ", "node_id": "  node-42  "}),
        encoding="utf-8",
    )
    monkeypatch.setattr(telemetry, "CONFIG_JSON", cfg_path)
    monkeypatch.setattr(telemetry, "NOCLOUD_MARKER", tmp_path / "nocloud")
    monkeypatch.setattr(telemetry, "_monitored_runtimes", lambda: [])
    monkeypatch.setenv("CLAWMETRY_DESKTOP_OPEN_COUNT", "-5")
    monkeypatch.setenv("CLAWMETRY_DESKTOP_SESSION", "  sess-9  ")
    monkeypatch.setenv("CLAWMETRY_DESKTOP_VERSION", "  0.12.900  ")

    payload = telemetry._build_desktop_payload("0.12.900")
    assert payload["open_count"] == 0
    assert payload["first_open"] is False
    assert payload["session_id"] == "sess-9"
    assert payload["desktop_version"] == "0.12.900"
    assert payload["node_id"] == "node-42"
    assert payload["mode"] == "cloud"
