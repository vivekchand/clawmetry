"""The Starter card on /pricing sells anomaly detection and the cost
optimizer. Enforcement used to reserve both for Pro, so a paying Starter
account got a 402 on a feature its own plan listed.

Covers the enforced experience, not grace mode: grace allows everything and
is what hid this.
"""
from __future__ import annotations

import importlib
import json

import pytest
from flask import Flask

FEATURES = ("anomaly_detection", "cost_optimizer")


@pytest.fixture
def ent(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    for var in ("CLAWMETRY_LICENSE", "CLAWMETRY_LICENSE_KEY", "CLAWMETRY_TIER"):
        monkeypatch.delenv(var, raising=False)
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    yield e
    e.invalidate()


def _plan(tmp_path, plan):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": plan}))


def _gated_app():
    from clawmetry._gate import gate

    app = Flask(__name__)
    for feature in FEATURES:
        def view():
            return {"ok": True}
        view.__name__ = "view_" + feature
        app.add_url_rule("/" + feature, view_func=gate(feature)(view))
    return app


@pytest.mark.parametrize("feature", FEATURES)
def test_an_enforced_starter_account_is_allowed(ent, tmp_path, feature):
    _plan(tmp_path, "cloud_starter")
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_CLOUD_STARTER
    assert en.allows_feature(feature) is True
    with _gated_app().test_client() as client:
        response = client.get("/" + feature)
    assert response.status_code == 200, response.get_json()
    assert response.get_json() == {"ok": True}


@pytest.mark.parametrize("feature", FEATURES)
def test_an_enforced_free_install_is_refused_and_pointed_at_starter(ent, feature):
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_OSS
    assert en.allows_feature(feature) is False
    with _gated_app().test_client() as client:
        response = client.get("/" + feature)
    assert response.status_code == 402
    body = response.get_json()
    assert body["feature"] == feature
    assert body["required_tier"] == ent.TIER_CLOUD_STARTER
    assert body["tier"] == ent.TIER_OSS


@pytest.mark.parametrize("plan", ["cloud_pro", "enterprise"])
@pytest.mark.parametrize("feature", FEATURES)
def test_the_tiers_above_starter_keep_both(ent, tmp_path, plan, feature):
    _plan(tmp_path, plan)
    assert ent.get_entitlement(force=True).allows_feature(feature) is True


def test_starter_still_does_not_get_the_pro_alert_features(ent, tmp_path):
    """Only the two ids the card names moved. The alert pair stays Pro."""
    _plan(tmp_path, "cloud_starter")
    en = ent.get_entitlement(force=True)
    for feature in ("custom_alerts", "alert_webhooks", "tool_policy", "otel_export"):
        assert en.allows_feature(feature) is False, feature
        assert ent.min_tier_for_feature(feature) == ent.TIER_CLOUD_PRO, feature


@pytest.mark.parametrize("feature", FEATURES)
def test_the_catalogue_reports_starter_as_the_minimum_tier(ent, feature):
    assert ent.min_tier_for_feature(feature) == ent.TIER_CLOUD_STARTER
    row = ent.feature_spec(feature)
    assert row["tier"] == ent.TIER_CLOUD_STARTER
    assert row["tiers"][0] == ent.TIER_CLOUD_STARTER
    assert feature in ent.STARTER_FEATURES
    assert feature not in ent.PRO_ONLY_FEATURES


def test_grace_mode_is_unchanged(monkeypatch, tmp_path):
    """Fail open on entitlement: with enforcement off every feature passes."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    en = e.get_entitlement(force=True)
    for feature in FEATURES + ("custom_alerts",):
        assert en.allows_feature(feature) is True
    e.invalidate()
