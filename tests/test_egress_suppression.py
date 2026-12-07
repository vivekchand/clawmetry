"""Discretionary outbound calls must be off for self-hosted/air-gapped installs.

ClawMetry Enterprise self-hosted is sold on "your data never leaves your
network". A CISO validates that claim with tcpdump during a pilot, not by
reading the docs — so every discretionary destination needs a test, and the
gate needs to fail closed.

"Discretionary" excludes the deployment's own configured ingest endpoint: that
push is the product, and repointing it is exactly what self-hosting means.

Covers the three ways an operator declares this deployment private:
  * CLAWMETRY_ENDPOINT   — traffic repointed at a customer-run server
  * SELF_HOSTED          — this process *is* the customer's server
  * CLAWMETRY_OFFLINE    — air-gapped

The SELF_HOSTED case is the one that regressed: the server container does not
set CLAWMETRY_ENDPOINT (it *is* the endpoint), so a gate keyed only on
is_custom_endpoint() let the server itself phone home.
"""

import pytest

from clawmetry import endpoints


PRIVATE_ENVS = [
    pytest.param({"CLAWMETRY_ENDPOINT": "https://clawmetry.internal.acme.com"}, id="custom-endpoint"),
    pytest.param({"CLAWMETRY_INGEST_URL": "https://clawmetry.internal.acme.com"}, id="legacy-ingest-url"),
    pytest.param({"SELF_HOSTED": "true"}, id="self-hosted"),
    pytest.param({"CLAWMETRY_SELF_HOSTED": "1"}, id="self-hosted-alias"),
    pytest.param({"CLAWMETRY_OFFLINE": "1"}, id="offline"),
    pytest.param({"CLAWMETRY_OFFLINE": "yes"}, id="offline-yes"),
    pytest.param({"SELF_HOSTED": "on"}, id="self-hosted-on"),
]

ALL_KEYS = [
    "CLAWMETRY_ENDPOINT",
    "CLAWMETRY_INGEST_URL",
    "CLAWMETRY_APP_BASE",
    "SELF_HOSTED",
    "CLAWMETRY_SELF_HOSTED",
    "CLAWMETRY_OFFLINE",
    "CLAWMETRY_TELEMETRY_URL",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    """Start every test from a managed-cloud default, with no user config file."""
    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    # endpoints.py reads ~/.clawmetry/config.json and memoises on mtime; point
    # it somewhere empty so a developer's real config cannot flip a result.
    monkeypatch.setattr(endpoints, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(endpoints, "_cfg_cache", None)
    yield


def test_managed_cloud_default_is_not_suppressed():
    """The default install still phones home — otherwise the tests below prove nothing."""
    assert endpoints.egress_suppressed() is False


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_private_deployments_suppress_egress(monkeypatch, env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert endpoints.egress_suppressed() is True


@pytest.mark.parametrize("falsy", ["", "0", "false", "no", "off"])
def test_falsy_flags_do_not_suppress(monkeypatch, falsy):
    """A disabled flag must not accidentally read as "private"."""
    monkeypatch.setenv("SELF_HOSTED", falsy)
    monkeypatch.setenv("CLAWMETRY_OFFLINE", falsy)
    assert endpoints.egress_suppressed() is False


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_install_telemetry_url_empty_when_private(monkeypatch, env):
    """clawmetry.telemetry resolves to "" — no managed-cloud install ping."""
    from clawmetry import telemetry

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert telemetry._resolve_telemetry_url() == ""


def test_install_telemetry_url_set_on_managed_cloud():
    from clawmetry import telemetry

    assert telemetry._resolve_telemetry_url() == telemetry.TELEMETRY_URL_DEFAULT


def test_explicit_telemetry_url_still_wins(monkeypatch):
    """An operator pointing telemetry at their OWN collector is honoured."""
    from clawmetry import telemetry

    monkeypatch.setenv("SELF_HOSTED", "true")
    monkeypatch.setenv("CLAWMETRY_TELEMETRY_URL", "https://collector.acme.internal/i")
    assert telemetry._resolve_telemetry_url() == "https://collector.acme.internal/i"


def test_telemetry_fails_closed_when_the_gate_raises(monkeypatch):
    """A broken/older endpoints module must not produce a surprise phone-home.

    The pre-existing code swallowed the error and fell through to the default
    managed-cloud URL, so a partially-installed package meant a customer's
    self-hosted server pinged out. Now the except branch returns "".
    """
    from clawmetry import telemetry

    def _boom():
        raise ImportError("simulated partial install")

    monkeypatch.setattr(endpoints, "egress_suppressed", _boom)
    assert telemetry._resolve_telemetry_url() == ""


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_public_ip_lookup_skipped_when_private(monkeypatch, env):
    """api.ipify.org is a third party nobody in the deployment agreed to.

    Only feeds a cosmetic startup banner line, so suppressing it costs nothing.
    """
    import dashboard

    for key, value in env.items():
        monkeypatch.setenv(key, value)

    def _fail(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("get_public_ip() made a network call in a private deployment")

    monkeypatch.setattr("urllib.request.urlopen", _fail)
    assert dashboard.get_public_ip() is None


def test_public_ip_helper_fails_closed(monkeypatch):
    """If the suppression check itself raises, suppress rather than call out."""
    import dashboard

    monkeypatch.setattr(
        endpoints, "egress_suppressed", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert dashboard._egress_suppressed() is True


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_unattended_update_never_checks_pypi_when_private(monkeypatch, env):
    """An air-gapped node hitting pypi.org can only time out; a monitored one
    shows unexplained egress mid-review. Upgrades there are the operator's."""
    from clawmetry import cli

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # Explicitly re-arm the unrelated kill switch so this test proves the
    # egress gate is what stopped the call, not the CI/auto-update check.
    monkeypatch.setenv("CLAWMETRY_AUTO_UPDATE", "1")

    def _fail(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("unattended update reached pypi.org in a private deployment")

    monkeypatch.setattr("urllib.request.urlopen", _fail)
    target, reason = cli._unattended_update_target("0.0.1")
    assert target is None
    assert "self-hosted" in reason or "offline" in reason


# ── The path that actually runs (2026-08-24 review, finding 6) ───────────────
#
# `test_unattended_update_never_checks_pypi_when_private` above asserts on
# `cli._unattended_update_target`. That is not the code that polls PyPI on a
# running install — `routes/update_check.py::_check_for_update` is, on a thread
# started by the dashboard and the daemon. It contained no reference to
# `egress_suppressed`, `SELF_HOSTED` or `CLAWMETRY_OFFLINE`, so a self-hosted
# node beaconed pypi.org every 60s while this file reported the promise kept.
#
# A test asserting on the wrong path is worse than no test: it converts an open
# hole into a documented guarantee.


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_dashboard_update_thread_never_checks_pypi_when_private(monkeypatch, env):
    import routes.update_check as update_check

    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(endpoints, "_cfg_cache", None)
    monkeypatch.setattr(endpoints, "CONFIG_PATH", "/nonexistent/clawmetry/config.json")

    def _fail(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("the dashboard update thread reached pypi.org")

    monkeypatch.setattr("urllib.request.urlopen", _fail)
    assert update_check._check_for_update() is None


@pytest.fixture(autouse=True)
def _clean_narrator_coalesce(monkeypatch):
    """``_coalesce_last`` is a module-level dict, not reset by the env
    fixture above -- without this, a later narrator test/param sharing the
    same (event_type, rule_id) key falls inside the 60s coalesce window and
    silently short-circuits before ever reaching the outbound-call check,
    passing for the wrong reason."""
    from clawmetry import narrator

    monkeypatch.setattr(narrator, "_coalesce_last", {})
    yield


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_narrator_never_calls_out_when_private(monkeypatch, env):
    """The alert narrator is the one outbound call site the gate missed.

    It fires whenever an alert fires and ANTHROPIC_API_KEY is set -- unlike
    the evals/limit-probe paths, that condition is common, not opt-in -- so a
    self-hosted/air-gapped deployment with a key in its environment still
    posted the alert message and rule id to api.anthropic.com.
    """
    from clawmetry import narrator

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")

    # narrate() deliberately never raises (its docstring guarantees it), so an
    # AssertionError thrown from inside a monkeypatched urlopen would be
    # swallowed by its own broad except -- record the call instead of relying
    # on the exception to propagate.
    reached = []

    def _record(*a, **kw):  # pragma: no cover - must never run
        reached.append(a)
        raise RuntimeError("stop here — reaching the call is the assertion")

    monkeypatch.setattr("urllib.request.urlopen", _record)
    assert narrator.narrate("threshold", {"rule_id": "r1"}) is None
    assert not reached, "narrator reached api.anthropic.com in a private deployment"


def test_narrator_still_calls_out_on_a_managed_install(monkeypatch):
    """The gate must suppress private installs only -- not disable narration."""
    from clawmetry import narrator

    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    monkeypatch.setattr(endpoints, "_cfg_cache", None)
    monkeypatch.setattr(endpoints, "CONFIG_PATH", "/nonexistent/clawmetry/config.json")

    reached = []

    def _record(*a, **kw):
        reached.append(a)
        raise RuntimeError("stop here — reaching the call is the assertion")

    monkeypatch.setattr("urllib.request.urlopen", _record)
    narrator.narrate("threshold", {"rule_id": "r1"})
    assert reached, "a managed install must still be able to narrate alerts"


def test_narrator_fails_closed_when_the_gate_raises(monkeypatch):
    """If the suppression check itself raises, suppress rather than call out."""
    from clawmetry import narrator

    monkeypatch.setattr(
        endpoints, "egress_suppressed", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    assert narrator._egress_suppressed() is True


def test_dashboard_update_thread_still_checks_on_a_managed_install(monkeypatch):
    """The gate must suppress private installs only — not disable updates."""
    import routes.update_check as update_check

    for key in ALL_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(endpoints, "_cfg_cache", None)
    monkeypatch.setattr(endpoints, "CONFIG_PATH", "/nonexistent/clawmetry/config.json")

    reached = []

    def _record(*a, **kw):
        reached.append(a)
        raise RuntimeError("stop here — reaching the call is the assertion")

    monkeypatch.setattr("urllib.request.urlopen", _record)
    update_check._check_for_update()
    assert reached, "a managed install must still be told about new versions"


def _isolate_telemetry(monkeypatch, tmp_path):
    import json
    from clawmetry import telemetry

    cfg_dir = tmp_path / ".clawmetry"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(telemetry, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(telemetry, "INSTALL_ID_FILE", cfg_dir / "install_id")
    monkeypatch.setattr(telemetry, "OPTOUT_MARKER", cfg_dir / "notelemetry")
    monkeypatch.setattr(telemetry, "STATE_FILE", cfg_dir / "telemetry_state.json")
    monkeypatch.setattr(telemetry, "CONFIG_JSON", cfg_dir / "config.json")
    monkeypatch.setattr(telemetry, "NOCLOUD_MARKER", cfg_dir / "nocloud")
    monkeypatch.setattr(telemetry, "DESKTOP_PING_DELAY_SEC", 0.0)
    monkeypatch.setattr(telemetry, "_monitored_runtimes", lambda: [])
    (cfg_dir / "config.json").write_text(
        json.dumps({"api_key": "cm_live_secret", "node_id": "n1"}),
        encoding="utf-8",
    )
    for key in ("CLAWMETRY_NO_TELEMETRY", "DO_NOT_TRACK", "CLAWMETRY_DESKTOP_PING_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAWMETRY_LAUNCHER", "desktop")
    return telemetry


@pytest.mark.parametrize("env", PRIVATE_ENVS)
def test_desktop_ping_never_calls_out_when_private(monkeypatch, tmp_path, env):
    telemetry = _isolate_telemetry(monkeypatch, tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    posted = []
    monkeypatch.setattr(telemetry, "_post", lambda *a, **kw: posted.append((a, kw)))
    telemetry._send_desktop_ping("0.12.960")
    assert posted == [], f"desktop ping phoned home under {env}"


def test_desktop_ping_fails_closed_when_the_gate_raises(monkeypatch, tmp_path):
    telemetry = _isolate_telemetry(monkeypatch, tmp_path)

    def _boom():
        raise ImportError("simulated partial install")

    monkeypatch.setattr(endpoints, "egress_suppressed", _boom)
    posted = []
    monkeypatch.setattr(telemetry, "_post", lambda *a, **kw: posted.append((a, kw)))
    assert telemetry._resolve_desktop_ping_url() == ""
    telemetry._send_desktop_ping("0.12.960")
    assert posted == []


def test_desktop_ping_explicit_override_still_wins(monkeypatch, tmp_path):
    telemetry = _isolate_telemetry(monkeypatch, tmp_path)
    monkeypatch.setenv("SELF_HOSTED", "true")
    monkeypatch.setenv("CLAWMETRY_DESKTOP_PING_URL", "https://collector.acme.internal/open")
    assert telemetry._resolve_desktop_ping_url() == "https://collector.acme.internal/open"


def test_desktop_ping_still_fires_on_managed_cloud(monkeypatch, tmp_path):
    telemetry = _isolate_telemetry(monkeypatch, tmp_path)
    posted = []
    monkeypatch.setattr(
        telemetry, "_post",
        lambda payload, url, api_key="": posted.append((payload, url, api_key)),
    )
    telemetry._send_desktop_ping("0.12.960")
    assert len(posted) == 1
    assert posted[0][1] == "https://app.clawmetry.com/api/desktop/open"
    assert posted[0][2] == "cm_live_secret"


def test_field_report_fails_closed_when_the_gate_raises(monkeypatch):
    from clawmetry import field_report, telemetry

    monkeypatch.setattr(telemetry, "_is_optout", lambda: False)
    monkeypatch.setattr(
        endpoints, "egress_suppressed",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert field_report._suppressed() == "egress_unavailable"


def test_config_endpoint_cache_invalidates_on_path_delete_and_same_mtime(monkeypatch, tmp_path):
    import json
    import os

    cfg_a = tmp_path / "a.json"
    cfg_b = tmp_path / "b.json"
    cfg_a.write_text(json.dumps({"endpoint": "https://a.internal"}), encoding="utf-8")
    cfg_b.write_text(json.dumps({"endpoint": "https://b.internal"}), encoding="utf-8")
    os.utime(cfg_a, (1700000000, 1700000000))
    os.utime(cfg_b, (1700000000, 1700000000))

    monkeypatch.setattr(endpoints, "_cfg_cache", None)
    monkeypatch.setattr(endpoints, "CONFIG_PATH", str(cfg_a))
    assert endpoints._config_endpoint() == "https://a.internal"

    # Switching CONFIG_PATH to a distinct file with identical mtime must not hit stale cache.
    monkeypatch.setattr(endpoints, "CONFIG_PATH", str(cfg_b))
    assert endpoints._config_endpoint() == "https://b.internal"

    # Same path rewritten with different size inside the same mtime tick must refresh.
    cfg_b.write_text(json.dumps({"endpoint": "https://longer-b.internal"}), encoding="utf-8")
    os.utime(cfg_b, (1700000000, 1700000000))
    assert endpoints._config_endpoint() == "https://longer-b.internal"

    # Removing the config file must clear the cached entry.
    cfg_b.unlink()
    assert endpoints._config_endpoint() == ""
    assert endpoints._cfg_cache is None
