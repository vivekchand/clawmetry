"""Tests for clawmetry/entitlements.py — open-core entitlement resolution.

Validates the grace-vs-enforce behaviour, the free/paid runtime split,
graceful fallback on bad input, and the /api/entitlement JSON shape.

The headline invariant: with no license + no cloud plan + no CLAWMETRY_ENFORCE,
the resolver returns OSS-free in GRACE mode where every allows_* check passes,
so wiring the gate in changes no behaviour.
"""
from __future__ import annotations

import importlib
import json
import time

import pytest


@pytest.fixture
def ent(monkeypatch, tmp_path):
    """Fresh entitlements module with HOME pointed at an empty tmp dir so no
    real ~/.clawmetry/license.key or cloud_plan.json leaks in. Enforcement off
    by default."""
    monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    import clawmetry.entitlements as e

    importlib.reload(e)  # re-expand ~ against the patched HOME
    e.invalidate()
    yield e
    e.invalidate()


# ── grace mode (default) ──────────────────────────────────────────────────────


def test_default_is_oss_free_in_grace(ent):
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_OSS
    assert en.source == "oss"
    assert en.grace is True
    assert en.is_paid is False
    assert en.expired is False


def test_grace_allows_everything(ent):
    en = ent.get_entitlement(force=True)
    # Paid runtimes + paid features all pass while in grace.
    assert en.allows_runtime("claude_code") is True
    assert en.allows_runtime("openclaw") is True
    assert en.allows_feature("otel_export") is True
    assert en.allows_feature("custom_alerts") is True


def test_available_runtimes_grace_shows_all(ent):
    assert set(ent.available_runtimes()) == set(ent.ALL_RUNTIMES)


# ── enforce mode ───────────────────────────────────────────────────────────────


def test_enforce_blocks_paid_runtime(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    en = ent.get_entitlement(force=True)
    assert en.grace is False
    assert en.tier == ent.TIER_OSS
    assert en.allows_runtime("openclaw") is True          # free stays free
    assert en.allows_runtime("claude_code") is False      # paid is blocked
    assert en.allows_feature("custom_alerts") is False
    # core features are always free even when enforced
    assert en.allows_feature("sessions") is True


def test_available_runtimes_enforced_oss_is_free_only(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    ent.invalidate()
    assert ent.available_runtimes() == sorted(ent.FREE_RUNTIMES)


def test_is_enforced_env_parsing(ent, monkeypatch):
    for v in ("1", "true", "YES", "On"):
        monkeypatch.setenv("CLAWMETRY_ENFORCE", v)
        assert ent.is_enforced() is True
    for v in ("0", "false", "", "no"):
        monkeypatch.setenv("CLAWMETRY_ENFORCE", v)
        assert ent.is_enforced() is False


# ── catalogue invariants ────────────────────────────────────────────────────────


def test_free_runtimes_is_openclaw_nemoclaw_goose_and_qwen_code(ent):
    # NVIDIA NemoClaw is a free-tier agent runtime alongside OpenClaw
    # (issue #2289). NeMo *governance* is a separate free feature.
    # Goose (block/goose) joined 2026-08-19 and Qwen Code (QwenLM/qwen-code)
    # 2026-09-20 under the open-source-runtime rule; the commercial vendor
    # products stay paid.
    assert ent.FREE_RUNTIMES == frozenset(
        {"openclaw", "nemoclaw", "goose", "qwen_code"}
    )
    assert "claude_code" in ent.PAID_RUNTIMES
    assert "nemoclaw" not in ent.PAID_RUNTIMES
    assert "goose" not in ent.PAID_RUNTIMES
    assert "qwen_code" not in ent.PAID_RUNTIMES
    assert ent.FREE_RUNTIMES.isdisjoint(ent.PAID_RUNTIMES)


def test_commercial_vendor_runtimes_stay_paid(ent):
    """The paid side of the open-source-runtime rule.

    Freeing the OSS runtimes is a distribution move, not a decision to stop
    charging. Whoever pays a vendor for the agent will pay to observe it, so
    these six must never drift into FREE_RUNTIMES without a deliberate
    pricing change.
    """
    for rt in ("claude_code", "codex", "copilot", "cursor", "antigravity", "grok"):
        assert rt in ent.PAID_RUNTIMES, rt
        assert rt not in ent.FREE_RUNTIMES, rt


def test_nemo_governance_is_a_free_feature(ent):
    assert "nemo_governance" in ent.FREE_FEATURES


# ── cloud plan cache (stub source) ───────────────────────────────────────────────


def test_cloud_plan_cache_grants_tier(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_pro", "node_limit": 10, "expiry": None}))
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_CLOUD_PRO
    assert en.source == "cloud"
    assert en.node_limit == 10
    assert en.is_paid is True


def test_expired_cloud_plan_blocks_when_enforced(ent, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": "cloud_pro", "node_limit": 5, "expiry": time.time() - 60}))
    en = ent.get_entitlement(force=True)
    assert en.expired is True
    assert en.allows_runtime("claude_code") is False  # expired => no paid runtime


# ── robustness ────────────────────────────────────────────────────────────────


def test_corrupt_cloud_plan_falls_back_to_oss(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("{not valid json")
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_OSS  # never raises, falls through


def test_get_entitlement_fails_open_on_resolver_exception(ent, monkeypatch):
    """Contract: an unexpected exception inside get_entitlement must return a
    fail-open verdict -- ``grace`` forced ``True`` so every ``allows_*`` check
    still passes even when :func:`is_enforced` is ``True``. Enforces the
    "fail open on entitlement, closed on policy" rule from ``CLAUDE.md``:
    a billing/resolver bug must never paywall a paying customer's agent."""
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")

    def boom(*_a, **_kw):
        raise RuntimeError("synthetic resolver failure")

    # Detonate the primary resolver path so the outer try/except takes over.
    monkeypatch.setattr(ent, "_read_local_license", boom)
    monkeypatch.setattr(ent, "_read_cloud_plan", boom)

    en = ent.get_entitlement(force=True)

    assert en.grace is True, "resolver failure must not flip an install into enforce mode"
    assert en.source == "resolver_error", "distinct source so telemetry can spot the fallback"
    assert en.tier == ent.TIER_OSS
    # The whole point: paid runtimes and paid features stay unlocked even when
    # CLAWMETRY_ENFORCE is on, because the resolver couldn't answer.
    assert en.allows_runtime("claude_code") is True
    assert en.allows_runtime("openclaw") is True
    assert en.allows_feature("custom_alerts") is True
    assert en.allows_feature("multi_node") is True
    assert en.allows_feature("otel_export") is True


def test_get_entitlement_fail_open_does_not_poison_cache(ent, monkeypatch):
    """A fail-open verdict must not be cached as if it were the real entitlement:
    once the resolver recovers, the next call must reflect reality."""
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")

    calls = {"n": 0}

    def flaky(*_a, **_kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return None  # recovered -- no license present

    monkeypatch.setattr(ent, "_read_local_license", flaky)

    first = ent.get_entitlement(force=True)
    assert first.source == "resolver_error"

    # A subsequent call must re-resolve rather than serve the fail-open verdict
    # from cache. Without force=True the cache-fresh check would short-circuit
    # to whatever is cached; verify the fail-open path did not populate it.
    second = ent.get_entitlement()
    assert second.source == "oss", "fail-open verdict must not be cached"
    assert second.grace is False, "real enforce-mode verdict returns after recovery"


def test_to_dict_shape(ent):
    d = ent.get_entitlement(force=True).to_dict()
    for key in ("tier", "source", "grace", "enforced", "retention_days",
                "runtimes", "features", "all_runtimes"):
        assert key in d
    assert d["enforced"] == (not d["grace"])
    assert isinstance(d["runtimes"], list)


def test_to_dict_retention_days_oss_is_seven(ent):
    """OSS-free surfaces the 7-day retention cap so the UI can render it."""
    d = ent.get_entitlement(force=True).to_dict()
    assert d["retention_days"] == 7


@pytest.mark.parametrize(
    "plan,expected",
    [
        ("cloud_free", 7),
        ("cloud_starter", 30),
        ("trial", 30),
        ("cloud_pro", 90),
        ("pro", 90),
        ("enterprise", None),
    ],
)
def test_to_dict_retention_days_matches_tier(ent, monkeypatch, tmp_path, plan, expected):
    """Every tier surfaces its retention cap through ``to_dict()`` — and
    Enterprise's "unlimited / custom" reads as ``None`` (JSON ``null``) so the
    UI can render the special-case copy instead of a number.

    Mirrors the per-tier values in ``_TIER_RETENTION_DAYS`` (see also
    ``tests/test_entitlements_catalogue.py``). Pinning this here means a
    silent retention-cap change in the table now breaks the API contract too,
    not just the method.
    """
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": plan, "node_limit": 1, "expiry": None}))
    d = ent.get_entitlement(force=True).to_dict()
    assert d["tier"] == plan
    assert d["retention_days"] == expected


# ── runtime_catalog (Phase 5: locked-but-visible foundation) ────────────────


def test_runtime_catalog_grace_locks_nothing(ent):
    cat = ent.runtime_catalog()
    # Every known runtime is present exactly once.
    ids = [r["id"] for r in cat]
    assert set(ids) == set(ent.ALL_RUNTIMES)
    assert len(ids) == len(set(ids))
    # Free runtimes first, paid runtimes after — stable ordering.
    free_count = len(ent.FREE_RUNTIMES)
    assert set(ids[:free_count]) == set(ent.FREE_RUNTIMES)
    assert set(ids[free_count:]) == set(ent.PAID_RUNTIMES)
    # Grace mode: nothing is locked, everything is allowed.
    for row in cat:
        assert row["allowed"] is True
        assert row["locked"] is False
        assert isinstance(row["label"], str) and row["label"]
        # `free` matches FREE_RUNTIMES membership.
        assert row["free"] == (row["id"] in ent.FREE_RUNTIMES)


def test_runtime_catalog_enforced_oss_locks_paid(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    ent.invalidate()
    cat = {r["id"]: r for r in ent.runtime_catalog()}
    # Free stays free + allowed.
    for rt in ent.FREE_RUNTIMES:
        assert cat[rt]["allowed"] is True
        assert cat[rt]["locked"] is False
    # Every paid runtime is locked when enforced + no entitlement.
    for rt in ent.PAID_RUNTIMES:
        assert cat[rt]["allowed"] is False, rt
        assert cat[rt]["locked"] is True, rt


def test_runtime_catalog_labels_match_paid_runtimes(ent):
    # Every paid runtime has a human-readable label (not just the id) so the
    # UI never has to guess. Catches "added a runtime but forgot the label".
    for rt in ent.PAID_RUNTIMES | ent.FREE_RUNTIMES:
        assert rt in ent.RUNTIME_LABELS, rt
        assert ent.RUNTIME_LABELS[rt], rt


def test_runtime_label_falls_back_to_id(ent):
    assert ent.runtime_label("openclaw") == "OpenClaw"
    # Unknown runtime → graceful fallback to the id so plugin runtimes still
    # render with *something* in the UI.
    assert ent.runtime_label("brand_new_plugin_runtime") == "brand_new_plugin_runtime"
    assert ent.runtime_label("") == ""
    assert ent.runtime_label(None) == ""


# ── paid-tier coverage (issue #2293) ─────────────────────────────────────────


def test_paid_runtimes_exact_membership(ent):
    # Asserts the exact PAID_RUNTIMES set so any accidental add/remove
    # breaks loudly instead of silently skipping gate coverage.
    expected = frozenset(
        {
            "claude_code",
            "codex",
            "cursor",
            "aider",
            "opencode",
            "hermes",
            "picoclaw",
            "nanoclaw",
            "pi",
            "deepagents",
            "n8n",
            "antigravity",
            "copilot",
            "grok",
            "qm",
            "deepseek_harness",
            "exo",
            "kimi",
            "devin",
            "gemini_cli",
            "cline",
            "openhands",
            "openworker",
            "muse_code",
            "openexecutive",
            "muse",
    "grok_bot",
            "lovable",
            "replit",
        }
    )
    assert ent.PAID_RUNTIMES == expected
    assert len(ent.PAID_RUNTIMES) == 29
    assert len(ent.ALL_RUNTIMES) == 33


def test_all_paid_runtimes_blocked_on_oss_enforced(ent, monkeypatch):
    """Every entry in PAID_RUNTIMES is denied for an OSS install once enforced."""
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    en = ent.get_entitlement(force=True)
    assert en.grace is False
    for rt in ent.PAID_RUNTIMES:
        assert en.allows_runtime(rt) is False, rt
    # Free runtimes are never blocked regardless of enforcement.
    for rt in ent.FREE_RUNTIMES:
        assert en.allows_runtime(rt) is True, rt


def test_paid_runtimes_allowed_on_paid_tiers_enforced(ent, monkeypatch, tmp_path):
    """Every paid runtime is allowed on trial / pro / cloud_pro even with
    CLAWMETRY_ENFORCE=1 — the gate must pass for legitimate subscribers."""
    monkeypatch.setenv("CLAWMETRY_ENFORCE", "1")
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    for tier in (ent.TIER_TRIAL, ent.TIER_PRO, ent.TIER_CLOUD_PRO):
        cache.write_text(json.dumps({"plan": tier, "node_limit": 1, "expiry": None}))
        en = ent.get_entitlement(force=True)
        assert en.tier == tier, tier
        assert en.grace is False, tier
        for rt in ent.PAID_RUNTIMES:
            assert en.allows_runtime(rt) is True, f"{tier}/{rt}"
        for rt in ent.FREE_RUNTIMES:
            assert en.allows_runtime(rt) is True, f"{tier}/{rt}"


# ── grace teaser (#1532: entitled is grace-INDEPENDENT) ─────────────────────


def test_entitled_runtime_is_grace_independent(ent):
    """REGRESSION GUARD for the dead conversion surface: in grace mode
    allows_runtime says True for everything, which the UI read as 'working'
    so the upgrade affordance never rendered (12 paywall views in 30 days
    fleet-wide). `entitled_runtime` must report the PLAN fact regardless of
    grace."""
    en = ent.get_entitlement(force=True)
    assert en.grace is True
    # Grace allows...
    assert en.allows_runtime("claude_code") is True
    # ...but the OSS-free plan does NOT entitle paid runtimes.
    for rt in ent.PAID_RUNTIMES:
        assert en.entitled_runtime(rt) is False, rt
    for rt in ent.FREE_RUNTIMES:
        assert en.entitled_runtime(rt) is True, rt


def test_runtime_catalog_carries_entitled_in_grace(ent):
    cat = {r["id"]: r for r in ent.runtime_catalog()}
    for rt in ent.PAID_RUNTIMES:
        assert cat[rt]["entitled"] is False, rt
        # Enforcement semantics unchanged: grace still does not LOCK.
        assert cat[rt]["locked"] is False, rt
        assert cat[rt]["allowed"] is True, rt
    for rt in ent.FREE_RUNTIMES:
        assert cat[rt]["entitled"] is True, rt


def test_entitled_tier_entitles_its_runtimes(ent):
    en = ent.Entitlement(tier="pro", runtimes=set(ent.ALL_RUNTIMES),
                         features=set(), grace=True, source="test")
    assert en.entitled_runtime("claude_code") is True
    assert en.entitled_runtime("cursor") is True


# ── canonical_runtime + RUNTIME_ALIASES ─────────────────────────────────────


def test_canonical_runtime_passthrough_for_known_ids(ent):
    for rt in ent.ALL_RUNTIMES:
        assert ent.canonical_runtime(rt) == rt


def test_canonical_runtime_resolves_aliases(ent):
    cases = {
        "claude-code": "claude_code",
        "claudecode": "claude_code",
        "qwen-code": "qwen_code",
        "qwencode": "qwen_code",
        "open-code": "opencode",
        "open_code": "opencode",
        "open-claw": "openclaw",
        "open_claw": "openclaw",
        "nemo-claw": "nemoclaw",
        "nemo_claw": "nemoclaw",
        "pico-claw": "picoclaw",
        "pico_claw": "picoclaw",
        "nano-claw": "nanoclaw",
        "nano_claw": "nanoclaw",
        "deep-agents": "deepagents",
        "deep_agents": "deepagents",
    }
    for alias, canonical in cases.items():
        assert ent.canonical_runtime(alias) == canonical, alias


def test_canonical_runtime_is_case_insensitive(ent):
    assert ent.canonical_runtime("CLAUDE-CODE") == "claude_code"
    assert ent.canonical_runtime("  Claude-Code  ") == "claude_code"
    assert ent.canonical_runtime("OpenClaw") == "openclaw"


def test_canonical_runtime_unknown_passes_through_lowercased(ent):
    assert ent.canonical_runtime("brand_new_plugin_runtime") == "brand_new_plugin_runtime"
    assert ent.canonical_runtime("BRAND_NEW") == "brand_new"


def test_canonical_runtime_empty_and_none_safe(ent):
    assert ent.canonical_runtime("") == ""
    assert ent.canonical_runtime(None) == ""
    assert ent.canonical_runtime("   ") == ""


def test_runtime_label_resolves_via_aliases(ent):
    # Aliases now hit the same label as the canonical id, so UI strings stay
    # consistent regardless of which form the caller passed in.
    assert ent.runtime_label("claude-code") == "Claude Code"
    assert ent.runtime_label("CLAUDECODE") == "Claude Code"
    assert ent.runtime_label("qwen-code") == "Qwen Code"
    assert ent.runtime_label("open-claw") == "OpenClaw"


def test_runtime_aliases_all_resolve_to_known_runtimes(ent):
    # Every alias value must be a canonical runtime — otherwise the alias is
    # mapping to nothing the gate or label lookup understands.
    for alias, canonical in ent.RUNTIME_ALIASES.items():
        assert canonical in ent.ALL_RUNTIMES, alias
        # The alias key itself must NOT already be a canonical id (an alias
        # for itself is dead weight).
        assert alias not in ent.ALL_RUNTIMES, alias


# ── tier_label() ─────────────────────────────────────────────────────────────


def test_tier_label_known_tiers(ent):
    assert ent.tier_label(ent.TIER_OSS) == "OSS"
    assert ent.tier_label(ent.TIER_CLOUD_FREE) == "Free"
    assert ent.tier_label(ent.TIER_TRIAL) == "Trial"
    assert ent.tier_label(ent.TIER_CLOUD_STARTER) == "Starter"
    assert ent.tier_label(ent.TIER_CLOUD_PRO) == "Pro"
    assert ent.tier_label(ent.TIER_PRO) == "Self-hosted Pro"
    assert ent.tier_label(ent.TIER_ENTERPRISE) == "Enterprise"


def test_tier_label_covers_every_known_tier_id(ent):
    known = {
        ent.TIER_OSS, ent.TIER_CLOUD_FREE, ent.TIER_TRIAL,
        ent.TIER_CLOUD_STARTER, ent.TIER_CLOUD_PRO, ent.TIER_PRO,
        ent.TIER_ENTERPRISE,
    }
    missing = known - set(ent.TIER_LABELS.keys())
    assert not missing, f"TIER_LABELS missing rows for: {sorted(missing)}"


def test_tier_label_unknown_titlecased(ent):
    assert ent.tier_label("cloud_team") == "Cloud Team"
    assert ent.tier_label("FOO_BAR") == "Foo Bar"


def test_tier_label_empty_and_none_safe(ent):
    assert ent.tier_label("") == "OSS"
    assert ent.tier_label("   ") == "OSS"
    assert ent.tier_label(None) == "OSS"  # type: ignore[arg-type]


def test_tier_label_normalises_case_and_whitespace(ent):
    assert ent.tier_label("  CLOUD_PRO  ") == "Pro"
    assert ent.tier_label("Enterprise") == "Enterprise"


def test_to_dict_surfaces_tier_label(ent):
    en = ent.get_entitlement(force=True)
    payload = en.to_dict()
    assert payload["tier"] == ent.TIER_OSS
    assert payload["tier_label"] == "OSS"


def test_to_dict_tier_label_for_paid_tier(ent):
    pro = ent._build(ent.TIER_CLOUD_PRO, "cloud", node_limit=2, expiry=None)
    payload = pro.to_dict()
    assert payload["tier"] == ent.TIER_CLOUD_PRO
    assert payload["tier_label"] == "Pro"


# ── upgrade_diff ────────────────────────────────────────────────────────────


def test_upgrade_diff_oss_to_starter_adds_starter_features_and_paid_runtimes(ent):
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_OSS
    diff = en.upgrade_diff(ent.TIER_CLOUD_STARTER)
    assert diff["target"] == ent.TIER_CLOUD_STARTER
    assert set(diff["added_features"]) == set(ent.STARTER_FEATURES)
    assert set(ent.FREE_FEATURES).isdisjoint(diff["added_features"])
    # Starter adds every paid runtime except the Pro-only ones (Muse).
    assert set(diff["added_runtimes"]) == set(
        ent.PAID_RUNTIMES - ent.PRO_ONLY_RUNTIMES)
    assert diff["added_features"] == sorted(diff["added_features"])
    assert diff["added_runtimes"] == sorted(diff["added_runtimes"])


def test_upgrade_diff_oss_to_pro_adds_all_paid_features(ent):
    en = ent.get_entitlement(force=True)
    diff = en.upgrade_diff(ent.TIER_CLOUD_PRO)
    assert set(diff["added_features"]) == set(ent.PAID_FEATURES)
    assert set(diff["added_runtimes"]) == set(ent.PAID_RUNTIMES)


def test_upgrade_diff_oss_to_enterprise_adds_enterprise_features(ent):
    en = ent.get_entitlement(force=True)
    diff = en.upgrade_diff(ent.TIER_ENTERPRISE)
    expected = set(ent.PAID_FEATURES) | set(ent.ENTERPRISE_FEATURES)
    assert set(diff["added_features"]) == expected
    assert set(diff["added_runtimes"]) == set(ent.PAID_RUNTIMES)


def test_upgrade_diff_starter_to_pro_adds_only_pro_only_features(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_STARTER, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_CLOUD_STARTER
    diff = en.upgrade_diff(ent.TIER_CLOUD_PRO)
    assert set(diff["added_features"]) == set(ent.PRO_ONLY_FEATURES)
    # Pro also adds the Pro-only runtimes (Muse) Starter never had.
    assert set(diff["added_runtimes"]) == set(ent.PRO_ONLY_RUNTIMES)


def test_upgrade_diff_pro_to_enterprise_adds_only_enterprise_features(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_CLOUD_PRO
    diff = en.upgrade_diff(ent.TIER_ENTERPRISE)
    assert set(diff["added_features"]) == set(ent.ENTERPRISE_FEATURES)
    assert diff["added_runtimes"] == []


def test_upgrade_diff_same_tier_is_empty(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.upgrade_diff(ent.TIER_CLOUD_PRO)
    assert diff["added_features"] == []
    assert diff["added_runtimes"] == []


def test_upgrade_diff_unknown_target_returns_empty(ent):
    en = ent.get_entitlement(force=True)
    diff = en.upgrade_diff("totally-made-up-tier")
    assert diff["added_features"] == []
    assert diff["added_runtimes"] == []
    assert diff["target"] == "totally-made-up-tier"


def test_upgrade_diff_empty_and_none_targets_are_safe(ent):
    en = ent.get_entitlement(force=True)
    for bad in ("", None, "   "):
        diff = en.upgrade_diff(bad)
        assert diff["added_features"] == []
        assert diff["added_runtimes"] == []


def test_upgrade_diff_module_helper_resolves_current(ent):
    direct = ent.get_entitlement(force=True).upgrade_diff(ent.TIER_CLOUD_PRO)
    via_module = ent.upgrade_diff(ent.TIER_CLOUD_PRO)
    assert direct == via_module


def test_upgrade_diff_case_insensitive_target(ent):
    en = ent.get_entitlement(force=True)
    a = en.upgrade_diff(ent.TIER_CLOUD_PRO)
    b = en.upgrade_diff(ent.TIER_CLOUD_PRO.upper())
    c = en.upgrade_diff("  " + ent.TIER_CLOUD_PRO + "  ")
    assert a["added_features"] == b["added_features"] == c["added_features"]
    assert a["added_runtimes"] == b["added_runtimes"] == c["added_runtimes"]


# ── downgrade_diff ──────────────────────────────────────────────────────────


def test_downgrade_diff_pro_to_starter_loses_only_pro_only_features(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_CLOUD_PRO
    diff = en.downgrade_diff(ent.TIER_CLOUD_STARTER)
    assert diff["target"] == ent.TIER_CLOUD_STARTER
    assert set(diff["lost_features"]) == set(ent.PRO_ONLY_FEATURES)
    # Starter keeps the other paid runtimes; only the Pro-only ones (Muse)
    # are lost on this hop.
    assert set(diff["lost_runtimes"]) == set(ent.PRO_ONLY_RUNTIMES)
    assert diff["lost_features"] == sorted(diff["lost_features"])
    assert diff["lost_runtimes"] == sorted(diff["lost_runtimes"])


def test_downgrade_diff_enterprise_to_pro_loses_only_enterprise_features(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_ENTERPRISE, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_ENTERPRISE
    diff = en.downgrade_diff(ent.TIER_CLOUD_PRO)
    assert set(diff["lost_features"]) == set(ent.ENTERPRISE_FEATURES)
    assert diff["lost_runtimes"] == []


def test_downgrade_diff_pro_to_oss_loses_all_paid(ent, tmp_path):
    """The enforce-flip preview: when grace ends, a Pro install dropping to
    OSS-free loses every paid feature and every paid runtime in one shot."""
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_OSS)
    assert set(diff["lost_features"]) == set(ent.PAID_FEATURES)
    assert set(diff["lost_runtimes"]) == set(ent.PAID_RUNTIMES)


def test_downgrade_diff_starter_to_oss_loses_starter_features_and_paid_runtimes(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_STARTER, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_OSS)
    assert set(diff["lost_features"]) == set(ent.STARTER_FEATURES)
    # PRO_ONLY features were never granted at Starter, so they must not appear
    # as "lost" -- the diff is the strict REMOVE list from current, not the
    # gap between target and the top tier.
    assert set(diff["lost_features"]).isdisjoint(ent.PRO_ONLY_FEATURES)
    assert set(diff["lost_runtimes"]) == set(
        ent.PAID_RUNTIMES - ent.PRO_ONLY_RUNTIMES)


def test_downgrade_diff_oss_to_anywhere_is_empty(ent):
    """An OSS-free install has nothing paid to lose; every target tier is a
    no-op for the downgrade preview."""
    en = ent.get_entitlement(force=True)
    assert en.tier == ent.TIER_OSS
    for target in (ent.TIER_OSS, ent.TIER_CLOUD_FREE, ent.TIER_CLOUD_STARTER,
                   ent.TIER_CLOUD_PRO, ent.TIER_ENTERPRISE):
        diff = en.downgrade_diff(target)
        assert diff["lost_features"] == [], target
        assert diff["lost_runtimes"] == [], target


def test_downgrade_diff_same_tier_is_empty(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_CLOUD_PRO)
    assert diff["lost_features"] == []
    assert diff["lost_runtimes"] == []


def test_downgrade_diff_higher_tier_target_is_empty(ent, tmp_path):
    """Asking what a *higher* tier would 'remove' is a no-op: the diff is the
    strict REMOVE list, so nothing should appear."""
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_STARTER, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_CLOUD_PRO)
    assert diff["lost_features"] == []
    assert diff["lost_runtimes"] == []


def test_downgrade_diff_lost_features_never_includes_free(ent, tmp_path):
    """Free features survive every downgrade (they are in every tier's grant);
    the REMOVE list must never claim a free feature is lost."""
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_OSS)
    assert set(diff["lost_features"]).isdisjoint(ent.FREE_FEATURES)


def test_downgrade_diff_lost_runtimes_never_includes_free(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff(ent.TIER_OSS)
    assert set(diff["lost_runtimes"]).isdisjoint(ent.FREE_RUNTIMES)


def test_downgrade_diff_unknown_target_returns_empty(ent):
    en = ent.get_entitlement(force=True)
    diff = en.downgrade_diff("totally-made-up-tier")
    assert diff["target"] == "totally-made-up-tier"
    assert diff["lost_features"] == []
    assert diff["lost_runtimes"] == []


def test_downgrade_diff_empty_and_none_targets_are_safe(ent):
    en = ent.get_entitlement(force=True)
    for bad in ("", None, "   "):
        diff = en.downgrade_diff(bad)
        assert diff["lost_features"] == []
        assert diff["lost_runtimes"] == []


def test_downgrade_diff_case_insensitive_target(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    en = ent.get_entitlement(force=True)
    a = en.downgrade_diff(ent.TIER_CLOUD_STARTER)
    b = en.downgrade_diff(ent.TIER_CLOUD_STARTER.upper())
    c = en.downgrade_diff("  " + ent.TIER_CLOUD_STARTER + "  ")
    assert a["lost_features"] == b["lost_features"] == c["lost_features"]
    assert a["lost_runtimes"] == b["lost_runtimes"] == c["lost_runtimes"]


def test_downgrade_diff_module_helper_resolves_current(ent, tmp_path):
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    ent.invalidate()
    direct = ent.get_entitlement(force=True).downgrade_diff(ent.TIER_OSS)
    via_module = ent.downgrade_diff(ent.TIER_OSS)
    assert direct == via_module


def test_downgrade_diff_module_helper_swallows_resolver_errors(monkeypatch, ent):
    """If get_entitlement raises, the helper must return the empty-list shape
    rather than crash a downgrade-warning render."""
    def boom(*_a, **_kw):
        raise RuntimeError("synthetic resolver failure")
    monkeypatch.setattr(ent, "get_entitlement", boom)
    out = ent.downgrade_diff(ent.TIER_OSS)
    assert out["target"] == ent.TIER_OSS
    assert out["lost_features"] == []
    assert out["lost_runtimes"] == []


def test_downgrade_diff_is_inverse_of_upgrade_diff_oss_pro(ent, tmp_path):
    """Round-trip invariant: the features added on the way up from OSS->Pro
    must equal the features removed on the way back down Pro->OSS (and same
    for runtimes). Pins the symmetry so a future shuffle of one half cannot
    silently diverge from the other."""
    cache = tmp_path / ".clawmetry" / "cloud_plan.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"plan": ent.TIER_CLOUD_PRO, "node_limit": 1,
                                 "expiry": None}))
    pro = ent.get_entitlement(force=True)
    down = pro.downgrade_diff(ent.TIER_OSS)
    oss = ent._oss_free()
    up = oss.upgrade_diff(ent.TIER_CLOUD_PRO)
    assert set(down["lost_features"]) == set(up["added_features"])
    assert set(down["lost_runtimes"]) == set(up["added_runtimes"])


# ── CLAWMETRY_ENFORCE_AT (grace countdown) ────────────────────────────────────


def test_enforce_at_unset_is_none(ent, monkeypatch):
    monkeypatch.delenv("CLAWMETRY_ENFORCE_AT", raising=False)
    assert ent.enforce_at_epoch() is None
    en = ent.get_entitlement(force=True)
    assert en.grace_remaining_days() is None
    d = en.to_dict()
    assert d["enforce_at"] is None
    assert d["enforce_at_iso"] is None
    assert d["days_until_enforce"] is None


def test_enforce_at_iso_date_future(ent, monkeypatch):
    future = time.time() + 30 * 86400
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(future, tz=timezone.utc).date().isoformat()
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", iso)
    at = ent.enforce_at_epoch()
    assert at is not None
    en = ent.get_entitlement(force=True)
    days = en.grace_remaining_days()
    assert days is not None and 25 <= days <= 31
    d = en.to_dict()
    assert d["enforce_at"] == pytest.approx(at)
    assert d["enforce_at_iso"] is not None and d["enforce_at_iso"].endswith("Z")
    assert d["days_until_enforce"] == days


def test_enforce_at_epoch_seconds_accepted(ent, monkeypatch):
    future = time.time() + 7 * 86400
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", str(int(future)))
    en = ent.get_entitlement(force=True)
    assert en.grace_remaining_days() in (6, 7)
    assert en.to_dict()["enforce_at"] == pytest.approx(float(int(future)))


def test_enforce_at_iso_datetime_z_suffix(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", "2099-01-01T00:00:00Z")
    en = ent.get_entitlement(force=True)
    d = en.to_dict()
    assert d["enforce_at"] is not None
    assert d["enforce_at_iso"] == "2099-01-01T00:00:00Z"
    assert d["days_until_enforce"] is not None and d["days_until_enforce"] > 0


def test_enforce_at_past_clamps_to_zero(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", "2000-01-01")
    en = ent.get_entitlement(force=True)
    assert en.grace_remaining_days() == 0
    d = en.to_dict()
    assert d["days_until_enforce"] == 0
    assert d["enforce_at"] is not None


def test_enforce_at_malformed_is_graceful(ent, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", "not-a-date")
    assert ent.enforce_at_epoch() is None
    en = ent.get_entitlement(force=True)
    d = en.to_dict()
    assert d["enforce_at"] is None
    assert d["enforce_at_iso"] is None
    assert d["days_until_enforce"] is None


def test_enforce_at_independent_of_enforce_flag(ent, monkeypatch):
    """Setting the countdown env var must NOT flip grace -> enforce."""
    monkeypatch.setenv("CLAWMETRY_ENFORCE_AT", "2099-01-01")
    monkeypatch.delenv("CLAWMETRY_ENFORCE", raising=False)
    en = ent.get_entitlement(force=True)
    assert en.grace is True
    assert en.allows_runtime("claude_code") is True


def test_appjs_teaser_wiring():
    """The catalog loader must use `entitled` (grace teaser) and must NOT
    early-return when enforcement is off, while guarding hosted paying/trial
    accounts via CLOUD_PLAN/_account. Mirrors the two-renderer-mirror rule:
    server flag + JS consumer must move together."""
    import os
    appjs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "clawmetry", "static", "js", "app.js")
    src = open(appjs).read()
    i = src.find("async function _cmLoadRuntimeCatalog")
    assert i != -1
    block = src[i:i + 2500]
    assert "entitled === false" in block, "loader must consume the entitled flag"
    assert "!cat.enforced" not in block, "loader must not bail out in grace mode"
    assert "CLOUD_PLAN" in block and "_account" in block, (
        "hosted paying/trial guard missing"
    )
