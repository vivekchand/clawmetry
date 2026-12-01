"""Exact app identity and deterministic scoped edges under reused wire IDs."""
import pytest

from clawmetry.custom_operations import (
    application_key, compatibility_session_key, storage_span_key,
)

TRACE = "0123456789abcdef0123456789abcdef"
SPAN = "1234567890abcdef"


def test_slug_collisions_case_and_unicode_do_not_merge_apps():
    names = ("my-app", "my app", "my_app", "My-app", " my-app", "my-app ",
             "café", "cafe\u0301", "__proto__", "openclaw", "claude-code")
    keys = [application_key(name) for name in names]
    assert len(set(keys)) == len(names)
    assert all(len(key) == 68 and key.startswith("app_") for key in keys)


def test_namespace_is_exact_and_framed_not_concatenated():
    assert application_key("app") == application_key("app", "")
    assert application_key("ab", "c") != application_key("a", "bc")
    assert application_key("app", "prod") != application_key("app", "Prod")
    assert application_key("app", "prod") != application_key("app", "prod ")
    assert application_key("app", "") != application_key("app", " ")


@pytest.mark.parametrize("name,namespace", [
    (None, None), (True, None), ("", None), (" ", None),
    ("x" * 4097, None), ("x", "é" * 2049), ("\ud800", None), ("x", False),
])
def test_invalid_identity_is_not_silently_truncated_or_given_a_valid_key(name, namespace):
    with pytest.raises(ValueError):
        application_key(name, namespace)


def test_span_and_parent_mapping_is_stable_across_arrival_and_trace_scope():
    app = application_key("chatbot", "production")
    # A child references this deterministic key before the parent is present.
    unresolved_parent = storage_span_key(app, TRACE, SPAN)
    observed_parent = storage_span_key(app, TRACE, SPAN)
    assert unresolved_parent == observed_parent
    assert storage_span_key(app, TRACE.upper(), SPAN.upper()) == observed_parent
    assert storage_span_key(app, "f" * 32, SPAN) != observed_parent
    assert storage_span_key(application_key("chatbot", "staging"), TRACE, SPAN) != observed_parent


def test_explicit_conversation_cannot_collide_with_trace_fallback_or_other_app():
    app = application_key("chatbot")
    fallback = compatibility_session_key(app, TRACE)
    assert fallback != compatibility_session_key(app, TRACE, "trace:" + TRACE)
    session = compatibility_session_key(app, TRACE, "customer-conversation")
    assert session == compatibility_session_key(app, "a" * 32, "customer-conversation")
    assert session != compatibility_session_key(application_key("other"), TRACE, "customer-conversation")


@pytest.mark.parametrize("trace,span", [("0" * 32, SPAN), (TRACE, "0" * 16),
                                       ("not-a-trace", SPAN), (TRACE, "")])
def test_invalid_wire_ids_do_not_get_synthetic_valid_storage_identity(trace, span):
    with pytest.raises(ValueError):
        storage_span_key(application_key("app"), trace, span)


def test_conversation_preserves_existing_history_unicode_identity_boundary():
    app = application_key("app")
    assert compatibility_session_key(app, TRACE, "😀" * 1024)
    with pytest.raises(ValueError):
        compatibility_session_key(app, TRACE, "😀" * 1025)
