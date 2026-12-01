"""One structural source decision, distinct from authentication or app naming."""
from dataclasses import replace

import pytest

from clawmetry import otel_profiles as profiles


@pytest.fixture(autouse=True)
def isolated_profiles():
    previous = profiles.all_profiles()
    profiles._reset_for_tests()
    yield
    profiles._reset_for_tests()
    for profile in previous:
        profiles.register(profile)


def _matcher(evidence):
    attrs = evidence["span_attributes"]
    return (evidence["span_name"] == "acme_cli.request"
            and attrs.get("span.type") == evidence["span_name"]
            and isinstance(attrs.get("session.id"), str)
            and bool(attrs["session.id"]))


def _profile(**kwargs):
    return profiles.OtelRuntimeProfile(runtime="acme_cli", service_names=("acme-cli",),
        span_matcher=_matcher, span_matcher_version="acme-spans/1", **kwargs)


def _evidence():
    return {"original_resource": {"service.name": "acme-cli"},
            "effective_resource": {"service.name": "routed-name"},
            "span_name": "acme_cli.request", "span_kind": "INTERNAL",
            "span_attributes": {"span.type": "acme_cli.request", "session.id": "one"},
            "scope": {}, "invalid_identity_keys": ()}


def test_genuine_structural_profile_does_not_require_scope_or_usage():
    profile = _profile()
    profiles.register(profile)
    result = profiles.classify_span(_evidence())
    assert result.source_kind == "native_profile" and result.profile is profile
    assert not result.custom_accounting_supported


@pytest.mark.parametrize("attrs,name", [
    ({"agent.type": "acme_cli"}, "chat"),
    ({"span.type": "wrong", "session.id": "one"}, "acme_cli.request"),
    ({"span.type": "acme_cli.request"}, "acme_cli.request"),
])
def test_native_like_service_and_agent_type_are_custom_without_structure(attrs, name):
    profiles.register(_profile())
    evidence = _evidence();evidence.update(span_attributes=attrs, span_name=name)
    result = profiles.classify_span(evidence)
    assert result.source_kind == "custom" and result.custom_accounting_supported
    assert result.profile is None


def test_routing_header_cannot_activate_a_native_profile():
    profiles.register(_profile())
    evidence = _evidence()
    evidence["original_resource"] = {"service.name": "a-custom-app"}
    evidence["effective_resource"] = {"service.name": "acme-cli"}
    assert profiles.classify_span(evidence).custom_accounting_supported


def test_routing_name_can_identify_a_custom_app_without_native_source_evidence():
    profiles.register(_profile())
    evidence = _evidence()
    evidence["original_resource"] = {}
    evidence["effective_resource"] = {"service.name": "acme-cli"}
    result = profiles.classify_span(evidence)
    assert result.custom_accounting_supported and result.profile is None


def test_old_service_only_profile_is_explicitly_unsupported_not_native():
    profiles.register(profiles.OtelRuntimeProfile(runtime="acme_cli", service_names=("acme-cli",)))
    result = profiles.classify_span(_evidence())
    assert result.reason == "profile_upgrade_required" and result.profile is None
    assert not result.custom_accounting_supported


def test_ambiguous_matcher_exception_and_nonboolean_result_do_not_guess():
    profile = _profile();profiles.register(profile)
    profiles.register(replace(profile, runtime="other"))
    assert profiles.classify_span(_evidence()).reason == "ambiguous_profile"
    profiles.unregister("other")

    def broken(_):
        raise RuntimeError("source-provided private text must not escape")

    profiles.register(replace(profile, span_matcher=broken))
    assert profiles.classify_span(_evidence()).reason == "profile_match_failed"
    profiles.register(replace(profile, span_matcher=lambda _: "yes"))
    assert profiles.classify_span(_evidence()).reason == "invalid_profile_result"
    profiles.register(replace(profile, span_matcher_version=""))
    assert profiles.classify_span(_evidence()).reason == "unversioned_profile"


def test_duplicate_or_invalid_identity_cannot_activate_a_profile():
    profiles.register(_profile())
    evidence = _evidence();evidence["invalid_identity_keys"] = ("service.name",)
    result = profiles.classify_span(evidence)
    assert result.state == "unsupported" and result.profile is None


def test_scope_structural_profile_can_support_a_configurable_original_service_name():
    profile = replace(_profile(), service_names=(), span_matcher=lambda evidence:
        evidence.get("scope", {}).get("name") == "acme-native"
        and evidence["span_name"] == "acme_cli.request"
        and evidence["span_attributes"].get("span.type") == "acme_cli.request")
    profiles.register(profile)
    evidence = _evidence()
    evidence["original_resource"] = {"service.name": "production-assistant"}
    assert profiles.classify_span(evidence).custom_accounting_supported
    evidence["scope"] = {"name": "acme-native"}
    assert profiles.classify_span(evidence).profile is profile


def test_malformed_registered_profile_does_not_crash_ingest_classification():
    profiles.register(replace(_profile(), service_names=(True,)))
    assert profiles.classify_span(_evidence()).reason == "profile_match_failed"


@pytest.mark.parametrize("evidence", [None, {}, {"original_resource": {}},
                                         {"original_resource": {"service.name": True}}])
def test_bad_identity_evidence_never_raises_or_invents_a_native_source(evidence):
    result = profiles.classify_span(evidence)
    assert result.state == "unsupported" and result.profile is None
