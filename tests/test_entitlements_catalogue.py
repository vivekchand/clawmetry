"""Tests for the entitlement catalogue + per-tier retention.

These pin the catalogue to what /pricing on clawmetry.com promises so any
drift between catalogue and pricing page is caught in CI. Companion to
tests/test_entitlements.py (which covers grace/enforce mechanics).
"""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def ent(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    import clawmetry.entitlements as e

    importlib.reload(e)
    e.invalidate()
    yield e
    e.invalidate()


# ── catalogue shape locks ─────────────────────────────────────────────────────


def test_starter_features_match_pricing(ent):
    """Starter card on /pricing promises these exact 9 keys. The last two
    have been on the card since 2026-05-29 and were enforced as Pro."""
    expected = frozenset({
        "multi_runtime",
        "fleet",
        "cloud_sync",
        "all_channels",
        "approval_queue",
        "budget_limits",
        "per_runtime_health_timeline",
        "anomaly_detection",
        "cost_optimizer",
    })
    assert ent.STARTER_FEATURES == expected


def test_pro_only_features_include_published_pro_set(ent):
    """Pro card on /pricing puts these features above Starter."""
    must_have = {
        "per_run_waste_flags",
        "per_run_compare",
        "error_triage",
        "self_evolve",
        "asset_registry",
        "eval_suite",
        "tool_policy",
        "otel_export",
        "custom_webhooks",
        "custom_runtime_ingest",
    }
    assert must_have.issubset(ent.PRO_ONLY_FEATURES)


def test_enterprise_features_match_pricing(ent):
    """Enterprise card on /pricing promises these 6 keys — all must be honoured.

    Asserted against the Enterprise tier's RESOLVED feature set, not the
    ``ENTERPRISE_FEATURES`` bucket. The promise a customer read on the card is
    "buy Enterprise and you get these", and that is a statement about the tier,
    not about which constant a key happens to live in.

    The distinction became load-bearing on 2026-08-25, when ``audit_logs`` and
    ``rbac`` moved down to ``PRO_ONLY_FEATURES``. Enterprise resolves to
    ``PAID_FEATURES | ENTERPRISE_FEATURES`` and ``PAID_FEATURES`` includes the
    Pro-only set, so no Enterprise customer lost anything — but a guard written
    against the bucket would have gone red and implied they had.

    Asserted as a subset, not equality, so the catalogue can grow without the
    guard going red. What the tier must never do is lose one of these.
    """
    promised = frozenset({
        "siem_export",
        "sso",
        "audit_logs",
        "rbac",
        "air_gapped_license",
        "custom_data_residency",
    })
    enterprise_resolved = ent.FREE_FEATURES | ent._TIER_FEATURES[ent.TIER_ENTERPRISE]
    assert promised.issubset(enterprise_resolved)
    # And the two that moved are genuinely reachable one tier down now.
    pro_resolved = ent.FREE_FEATURES | ent._TIER_FEATURES[ent.TIER_CLOUD_PRO]
    assert {"audit_logs", "rbac"}.issubset(pro_resolved)


def test_org_analytics_is_enterprise_only(ent):
    """Org-wide Claude coverage reads Anthropic's Enterprise Analytics API.

    That API is Enterprise-only upstream, so offering the feature on any lower
    tier would sell a key the customer's own plan cannot mint. Not yet listed
    on the /pricing Enterprise card.
    """
    assert "org_analytics" in ent.ENTERPRISE_FEATURES
    assert "org_analytics" not in ent.PAID_FEATURES


def test_compliance_pack_is_pro_and_enterprise(ent):
    """Compliance Pack ships in Pro AND Enterprise (decision 2026-07-31)."""
    assert "compliance_pack" in ent.PRO_ONLY_FEATURES
    assert "compliance_pack" not in ent.ENTERPRISE_FEATURES
    assert "compliance_pack" in ent.PAID_FEATURES


def test_paid_features_is_starter_plus_pro_only(ent):
    assert ent.PAID_FEATURES == ent.STARTER_FEATURES | ent.PRO_ONLY_FEATURES


def test_otel_export_is_pro_not_enterprise(ent):
    """otel_export was moved from Enterprise → Pro to match /pricing."""
    assert "otel_export" in ent.PRO_ONLY_FEATURES
    assert "otel_export" not in ent.ENTERPRISE_FEATURES


def test_siem_export_is_enterprise(ent):
    """siem_export is an Enterprise-only feature added 2026-05-29."""
    assert "siem_export" in ent.ENTERPRISE_FEATURES
    assert "siem_export" not in ent.PAID_FEATURES


def test_disjoint_tier_buckets(ent):
    """A feature key never appears in two tier buckets simultaneously."""
    assert ent.STARTER_FEATURES.isdisjoint(ent.PRO_ONLY_FEATURES)
    assert ent.PAID_FEATURES.isdisjoint(ent.ENTERPRISE_FEATURES)
    assert ent.FREE_FEATURES.isdisjoint(ent.PAID_FEATURES)
    assert ent.FREE_FEATURES.isdisjoint(ent.ENTERPRISE_FEATURES)


def test_all_features_is_union(ent):
    assert ent.ALL_FEATURES == ent.FREE_FEATURES | ent.PAID_FEATURES | ent.ENTERPRISE_FEATURES


# ── per-tier feature grants ────────────────────────────────────────────────────


def test_cloud_starter_grants_starter_only(ent, monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_starter"}))
    en = ent.get_entitlement(force=True)
    # Starter features pass.
    assert en.allows_feature("multi_runtime") is True
    assert en.allows_feature("budget_limits") is True
    # Pro-only features don't.
    assert en.allows_feature("self_evolve") is False
    assert en.allows_feature("otel_export") is False


def test_cloud_pro_grants_starter_plus_pro(ent, monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_pro"}))
    en = ent.get_entitlement(force=True)
    assert en.allows_feature("multi_runtime") is True       # starter
    assert en.allows_feature("self_evolve") is True         # pro
    assert en.allows_feature("otel_export") is True         # pro
    assert en.allows_feature("siem_export") is False        # enterprise-only


def test_enterprise_grants_everything_paid(ent, monkeypatch, tmp_path):
    import json

    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "enterprise"}))
    en = ent.get_entitlement(force=True)
    assert en.allows_feature("siem_export") is True
    assert en.allows_feature("sso") is True
    assert en.allows_feature("self_evolve") is True
    assert en.allows_feature("multi_runtime") is True


# ── per-tier retention ─────────────────────────────────────────────────────────


def test_retention_oss_is_seven_days(ent):
    en = ent.get_entitlement(force=True)
    assert en.event_retention_days() == 7


def test_retention_starter_is_thirty(ent, monkeypatch, tmp_path):
    import json

    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_starter"}))
    en = ent.get_entitlement(force=True)
    assert en.event_retention_days() == 30


def test_retention_pro_is_ninety(ent, monkeypatch, tmp_path):
    import json

    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_pro"}))
    en = ent.get_entitlement(force=True)
    assert en.event_retention_days() == 90


def test_retention_enterprise_is_unlimited(ent, monkeypatch, tmp_path):
    import json

    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "enterprise"}))
    en = ent.get_entitlement(force=True)
    assert en.event_retention_days() is None
