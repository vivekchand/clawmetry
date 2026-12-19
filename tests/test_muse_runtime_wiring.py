"""Muse wiring guards: the OSS half of the runtime.

The adapter itself lives in clawmetry-pro (commercial product, Pro-only
tier); what is asserted here is everything OSS owns: the catalogue entry,
the loader spec pointing at the pro package, the session-prefix sets, the
UI maps, the declared record, and the entitlement rule that Starter does
not unlock Muse while trial and Pro do.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

RUNTIME = "muse"


def test_runtime_is_paid_and_pro_only():
    from clawmetry import entitlements as ent

    assert RUNTIME in ent.PAID_RUNTIMES
    assert RUNTIME in ent.PRO_ONLY_RUNTIMES
    assert RUNTIME not in ent.FREE_RUNTIMES
    assert ent.min_tier_for_runtime(RUNTIME) == ent.TIER_CLOUD_PRO
    assert ent.runtime_tier(RUNTIME) == "pro"


def test_starter_does_not_unlock_muse_trial_and_pro_do():
    from clawmetry import entitlements as ent

    for tier in (ent.TIER_OSS, ent.TIER_CLOUD_FREE, ent.TIER_CLOUD_STARTER):
        e = ent._build(tier, "test")
        object.__setattr__(e, "grace", False)
        assert e.allows_runtime(RUNTIME) is False, tier
    row = next(r for r in ent.runtime_catalog() if r["id"] == RUNTIME)
    assert row["tier"] == "pro"
    assert "cloud_starter" not in row["tiers"]
    starter = ent._build(ent.TIER_CLOUD_STARTER, "test")
    assert RUNTIME not in starter.runtimes
    assert starter.upgrade_diff(ent.TIER_CLOUD_PRO)["added_runtimes"] == ["muse"]
    for tier in (ent.TIER_TRIAL, ent.TIER_CLOUD_PRO, ent.TIER_PRO,
                 ent.TIER_ENTERPRISE):
        e = ent._build(tier, "test")
        object.__setattr__(e, "grace", False)
        assert e.allows_runtime(RUNTIME) is True, tier


def test_daemon_loads_the_adapter_from_clawmetry_pro():
    """The catalogue and the loader are independent lists and both are
    required. The spec must name the pro package: the adapter file does
    not ship in OSS."""
    text = (REPO / "clawmetry" / "sync.py").read_text(encoding="utf-8")
    assert '("clawmetry_pro.adapters.muse", "MuseAdapter")' in text
    assert '("clawmetry.adapters.muse", "MuseAdapter")' not in text
    assert not (REPO / "clawmetry" / "adapters" / "muse.py").exists()


def test_it_has_a_label_and_a_landing_path():
    from clawmetry.entitlements import RUNTIME_LABELS, RUNTIME_LANDING_PATHS

    assert RUNTIME_LABELS[RUNTIME] == "Muse"
    assert RUNTIME_LANDING_PATHS[RUNTIME] == "/runtimes/muse"


def _js_object_keys(text: str, var: str) -> set[str]:
    m = re.search(r"var %s = \{(.*?)\};" % re.escape(var), text, re.S)
    assert m, f"{var} not found in app.js"
    return set(re.findall(r"([a-z_]+):", m.group(1)))


def test_session_prefix_is_registered_everywhere_it_is_read():
    """A session id arrives as "muse:<id>". Every module that splits that
    prefix keeps its own copy of the runtime set, and a missing entry
    silently files Muse sessions under openclaw instead of erroring."""
    for rel in ("clawmetry/local_store.py", "routes/usage.py",
                "routes/attention.py", "routes/harness.py"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert f'"{RUNTIME}"' in text, f"{rel} does not know the muse prefix"
    import clawmetry.sync as sync

    assert RUNTIME in sync._RUNTIME_PREFIXES
    assert sync._runtime_of_session("muse:abc") == "muse"
    js = (REPO / "clawmetry" / "static" / "js" / "app.js").read_text(
        encoding="utf-8")
    assert RUNTIME in _js_object_keys(js, "_CM_RT_PREFIXES")
    assert js.count("muse: 'Muse'") == 2
    assert "muse:        ['SESSIONS','EVENTS','SUBAGENTS','CRONS']" in js


def test_control_is_unsupported_with_a_human_reason():
    from clawmetry.process_control import (
        SHARED_PROCESS_RUNTIMES,
        SUPPORTED_RUNTIMES,
        UNVERIFIED_RUNTIMES,
        runtime_control_support,
    )

    assert RUNTIME not in SUPPORTED_RUNTIMES
    assert RUNTIME not in UNVERIFIED_RUNTIMES
    assert RUNTIME in SHARED_PROCESS_RUNTIMES
    verdict = runtime_control_support(RUNTIME, "muse:abc")
    if verdict["state"] == "unsupported" and not verdict.get(
            "platform", {}).get("controllable", True):
        return
    assert verdict["controllable"] is False
    assert verdict["actions"] == []
    assert "Muse host" in verdict["reason"]


def test_there_is_a_reopen_hint_since_control_is_not_offered():
    from clawmetry.resume_hints import known_runtimes, resume_hint

    assert RUNTIME in known_runtimes()
    hint = resume_hint(RUNTIME, "muse:abc-123")
    assert hint["command"] == ""
    assert "Muse app" in hint["note"]


def test_cost_is_declared_unavailable_not_zero():
    from clawmetry.runtime_records import RUNTIME_RECORDS, UNAVAILABLE

    rec = RUNTIME_RECORDS[RUNTIME]
    assert rec["tokens"] == UNAVAILABLE
    assert rec["cost"] == UNAVAILABLE
    assert rec["model"] == UNAVAILABLE


def test_probe_looks_at_the_transcript_tree():
    from clawmetry.runtime_probe import RUNTIME_PROBES

    probe = next(p for p in RUNTIME_PROBES if p.id == RUNTIME)
    assert probe.env == "CLAWMETRY_MUSE_AGENTS_DIR"
    assert any("agent-*/sessions" in p for p in probe.paths)


def test_muse_ingests_every_detected_session_by_default(monkeypatch):
    """The most-recent-50 family cap left detected Muse sessions out of
    DuckDB for good (156 of 195). Muse defaults to the full-ingest
    ceiling; other runtimes keep the bounded default."""
    import clawmetry.sync as sync

    monkeypatch.delenv("CLAWMETRY_FAMILY_SESSION_LIMIT", raising=False)
    monkeypatch.delenv("CLAWMETRY_MUSE_SESSION_LIMIT", raising=False)
    sync._RUNTIME_BACKFILL_OVERRIDES.clear()
    assert sync._effective_family_limit("muse") == sync._RUNTIME_BACKFILL_MAX
    assert sync._effective_family_limit("muse") >= 195
    assert sync._effective_family_limit("claude_code") == 50
    monkeypatch.setenv("CLAWMETRY_MUSE_SESSION_LIMIT", "250")
    assert sync._effective_family_limit("muse") == 250
    monkeypatch.setenv("CLAWMETRY_MUSE_SESSION_LIMIT", "junk")
    assert sync._effective_family_limit("muse") == sync._RUNTIME_BACKFILL_MAX
