"""Reported tool outcomes must belong to the invocation they grade.

AC-OBS-QUALITY-CORRELATION-001: parallel successes cannot inherit another
invocation's failure; missing or ambiguous identity is not proof of failure.
Authored event envelopes only, without adapters, stores or runtime profiles.
"""
import json

import pytest

from clawmetry.quality_signals import NormalizedEvent, assess_session, normalize_events


ABSENT = object()


def call(ts, name="Read", path="/owned/status", identity=ABSENT, session=""):
    item = {"name": name, "input": {"file_path": path}}
    if identity is not ABSENT:
        item["id"] = identity
    return {"event_type": "tool_call", "ts": ts, "session_id": session,
            "data": {"role": "assistant", "tool_calls": [item]}}


def result(ts, identity=ABSENT, error=True, name="Read", session=""):
    data = {"is_error": error, "tool_name": name}
    if identity is not ABSENT:
        data["tool_call_id"] = identity
    return {"event_type": "tool_result", "ts": ts, "session_id": session, "data": data}


def thrash(rows):
    assessment = assess_session(rows, runtime="claude_code", session_id="",
                                thresholds={"tool_error_pct": 100, "thrash_repeats": 4})
    return [v for v in assessment.verdicts if v.name == "tool_thrash"]


@pytest.mark.parametrize("same_name", [False, True])
@pytest.mark.parametrize("reverse_results", [False, True])
def test_parallel_success_cannot_inherit_another_result(same_name, reverse_results):
    rows = []
    for i in range(5):
        t = 1000 + i * 10
        first = call(t, "Read" if same_name else "Bash", "/owned/vary-" + str(i), "b" + str(i))
        second = call(t, identity="r" + str(i))
        first["data"]["tool_calls"].extend(second["data"]["tool_calls"])
        bad = result(t + (2 if reverse_results else 1), "b" + str(i), name="Read" if same_name else "Bash")
        good = result(t + (1 if reverse_results else 2), "r" + str(i), error=False)
        rows.extend([first, bad, good])
    assert not thrash(rows)


def test_parallel_failures_are_attributed_to_the_exact_repeated_call():
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        batch = call(t, identity="r" + str(i))
        batch["data"]["tool_calls"].extend(call(t, "Bash", str(i), "b" + str(i))["data"]["tool_calls"])
        rows.extend([batch, result(t + 1, "b" + str(i), False, "Bash"), result(t + 2, "r" + str(i))])
    verdict, = thrash(rows)
    assert verdict.observed["tool"] == "Read"
    assert verdict.observed["failed"] == 5
    assert all(e["errored"] for e in verdict.exhibits)


@pytest.mark.parametrize("case", ["mismatch", "missing-result-id", "missing-call-id", "name", "duplicate-call", "duplicate-result"])
def test_explicit_identity_never_falls_back_to_time(case):
    rows = []
    for i in range(5):
        identity = str(i)
        c = call(1000 + i * 10, identity=identity)
        r = result(1001 + i * 10, identity)
        if case == "mismatch":
            r["data"]["tool_call_id"] = "other" + identity
        elif case == "missing-result-id":
            r["data"].pop("tool_call_id")
        elif case == "missing-call-id":
            c["data"]["tool_calls"][0].pop("id")
        elif case == "name":
            r["data"]["tool_name"] = "Bash"
        rows.extend([c, r])
        if case == "duplicate-call":
            rows.append(dict(c))
        if case == "duplicate-result":
            rows.append(dict(r))
    assert not thrash(rows)


@pytest.mark.parametrize("identity", [None, "", 12, "x" * 257, "é" * 129])
def test_invalid_reported_identity_cannot_become_legacy(identity):
    rows = []
    for i in range(5):
        rows.extend([call(1000 + i * 10, identity=identity), result(1001 + i * 10)])
    assert not thrash(rows)


def test_same_native_id_is_scoped_to_its_session():
    rows = []
    for i in range(5):
        for session, error in [("a", False), ("b", True)]:
            rows.extend([call(1000 + 10 * i, identity=str(i), session=session),
                         result(1001 + 10 * i, str(i), error=error, session=session)])
    verdict, = thrash(rows)
    assert verdict.session_id == "b"
    assert verdict.observed["identical_calls"] == 5
    assert verdict.observed["failed"] == 5


def test_different_sessions_cannot_borrow_each_others_results():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + i * 10, identity=str(i), session="a"),
                     result(1001 + i * 10, str(i), session="b")])
    assert not thrash(rows)


def test_serial_legacy_failures_still_produce_evidence():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + i * 10), result(1001 + i * 10)])
    verdict, = thrash(rows)
    assert verdict.observed["failed"] == 5


def test_overlapping_legacy_calls_and_delayed_results_are_unknown():
    rows = []
    for i in range(5):
        t = 1000 + i * 10
        rows.extend([call(t), call(t + .1, "Bash", str(i)),
                     result(t + 1, name="Bash"), call(t + 2),
                     result(t + 3), result(t + 4, error=False)])
    assert not thrash(rows)


def test_legacy_missing_timestamps_cannot_attribute_errors():
    assert not thrash([e for _ in range(5) for e in (call(None), result(None))])


@pytest.mark.parametrize("shape", ["family", "openai", "anthropic", "flat"])
def test_native_call_identity_survives_each_existing_tool_shape(shape):
    if shape == "family":
        row = call(1000, identity="native-id")
    elif shape == "openai":
        row = {"event_type": "tool_call", "ts": 1000, "data": {"tool_calls": [
            {"id": "native-id", "function": {"name": "Read", "arguments": '{"path":"/owned"}'}}]}}
    elif shape == "anthropic":
        row = {"event_type": "message", "ts": 1000, "data": {"message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "native-id", "name": "Read", "input": {"path": "/owned"}}]}}}
    else:
        row = {"event_type": "tool.use", "ts": 1000, "data": {"id": "native-id", "name": "Read", "input": {"path": "/owned"}}}
    event, = normalize_events([row])
    assert event.tool_call_id == "native-id"
    assert event.tool_call_id_reported is True


@pytest.mark.parametrize("flag", [10 ** 1000, -(10 ** 1000), 0], ids=["large-positive", "large-negative", "zero"])
def test_large_integer_boolean_flags_in_stored_json_never_raise(flag):
    row = result(1000)
    row["data"] = json.dumps({"is_error": flag}).encode()
    event, = normalize_events([row])
    assert event.is_error is bool(flag)


def test_nested_anthropic_result_reference_and_outcome_are_preserved():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity=str(i)), {
            "event_type": "tool_result", "ts": 1001 + 10 * i,
            "data": {"message": {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": str(i), "is_error": True,
            }]}}}])
    verdict, = thrash(rows)
    assert verdict.observed["failed"] == 5


def test_conflicting_native_references_are_not_guessed():
    rows = []
    for i in range(5):
        c = call(1000 + 10 * i, identity=str(i))
        c["data"]["tool_calls"][0]["call_id"] = "contradiction"
        rows.extend([c, result(1001 + 10 * i, str(i))])
    assert not thrash(rows)


def test_combined_result_blocks_cannot_share_one_failure():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity=str(i)), {
            "event_type": "tool_result", "ts": 1001 + 10 * i,
            "data": {"is_error": True, "content": [
                {"type": "tool_result", "tool_use_id": str(i), "is_error": False},
                {"type": "tool_result", "tool_use_id": "other", "is_error": True},
            ]}}])
    assert not thrash(rows)


def test_an_explicit_failed_result_cannot_be_reused_by_a_later_legacy_call():
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        rows.extend([call(t, "Bash", str(i), str(i)), call(t + .1),
                     result(t + 1, str(i), name="Bash"), result(t + 2, error=False)])
    assert not thrash(rows)


def test_exact_matching_keeps_unknown_and_benign_outcomes_out_of_failed_counts():
    rows = []
    for i in range(5):
        r = result(1001 + 10 * i, str(i))
        if i < 3:
            r["data"].pop("is_error")
        else:
            r["data"]["benign_error"] = True
        rows.extend([call(1000 + 10 * i, identity=str(i)), r])
    assert not thrash(rows)


@pytest.mark.parametrize("key", ["toolCallId", "toolUseId", "tool_use_id"])
def test_adapter_extra_result_references_are_not_lost(key):
    rows = []
    for i in range(5):
        r = result(1001 + 10 * i)
        r["data"]["extra"] = {key: str(i)}
        rows.extend([call(1000 + 10 * i, identity=str(i)), r])
    verdict, = thrash(rows)
    assert verdict.observed["failed"] == 5


def test_nested_extra_contradiction_cannot_become_a_legacy_result():
    rows = []
    for i in range(5):
        r = result(1001 + 10 * i, str(i))
        r["data"]["extra"] = {"toolCallId": "different"}
        rows.extend([call(1000 + 10 * i, identity=str(i)), r])
    assert not thrash(rows)


def test_opaque_identity_boundary_and_unencodable_input_are_not_coerced():
    for identity, valid in [("é" * 128, True), ("\ud800", False)]:
        event, = normalize_events([call(1000, identity=identity)])
        assert event.tool_call_id_reported
        assert bool(event.tool_call_id) is valid


def test_unmatched_outcomes_are_not_exhibited_as_successes():
    rows = []
    for i in range(16):
        rows.append(call(1000 + 10 * i, identity=str(i)))
        if i >= 14:
            rows.append(result(1001 + 10 * i, str(i)))
    verdict, = thrash(rows)
    assert verdict.observed["identical_calls"] == 16
    assert verdict.observed["failed"] == 2
    assert len(verdict.exhibits) == 2
    assert all(e["errored"] is True for e in verdict.exhibits)


def test_capped_exhibits_prioritize_proven_late_failures_over_successes():
    rows = []
    for i in range(16):
        rows.extend([call(1000 + 10 * i, identity=str(i)),
                     result(1001 + 10 * i, str(i), error=i >= 14)])
    verdict, = thrash(rows)
    assert verdict.observed["identical_calls"] == 16
    assert verdict.observed["failed"] == 2
    assert len(verdict.exhibits) == 12
    assert sum(e["errored"] for e in verdict.exhibits) == 2
    assert verdict.exhibits[0]["errored"] is True


def test_legacy_overlap_cannot_be_falsely_drained_by_duplicate_receipts():
    rows = [call(1000), call(1000.1, "Bash", "/owned/other"),
            result(1001, name="Bash"), result(1002, name="Bash")]
    for i in range(5):
        rows.extend([call(1010 + i * 10), result(1011 + i * 10)])
    assert not thrash(rows)


def test_explicit_matches_remain_available_after_legacy_ambiguity():
    rows = [call(1000), call(1000), result(1001)]
    for i in range(5):
        rows.extend([call(1010 + i * 10, identity=str(i)), result(1011 + i * 10, str(i))])
    verdict, = thrash(rows)
    assert verdict.observed["failed"] == 5


def test_existing_positional_event_constructor_keeps_its_meaning():
    event = NormalizedEvent("tool_call", 1000, "assistant", "text", "Read", {},
                            None, False, "tool_call", "session")
    assert event.session_id == "session"
    assert event.tool_call_id == ""
    assert event.tool_call_id_reported is False


def test_unique_native_references_do_not_invent_or_require_a_timestamp():
    rows = [e for i in range(5) for e in
            (call(None, identity=str(i)), result(None, str(i)))]
    assert all(e.ts is None for e in normalize_events(rows))
    verdict, = thrash(rows)
    assert verdict.observed["failed"] == 5
    assert all(e["ts"] is None for e in verdict.exhibits)


@pytest.mark.parametrize("result_first", [False, True])
def test_same_timestamp_call_result_boundary_cannot_prove_legacy_ownership(result_first):
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        boundary = [result(t + 1, name=""), call(t + 1, "Bash", str(i))]
        if not result_first:
            boundary.reverse()
        rows.extend([call(t), *boundary, result(t + 2, error=False, name="")])
    assert not thrash(rows)


def test_later_exact_outcome_cannot_retroactively_prove_legacy_ownership():
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        rows.extend([call(t), call(t + .1, "Bash", str(i), str(i)),
                     result(t + 1, str(i), error=False, name="Bash"),
                     result(t + 2, name="")])
    assert not thrash(rows)


def test_exact_outcomes_remain_valid_at_same_timestamp_boundary():
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        rows.extend([call(t, identity="r" + str(i)),
                     result(t + 1, "r" + str(i)),
                     call(t + 1, "Bash", str(i), "b" + str(i)),
                     result(t + 2, "b" + str(i), error=False, name="Bash")])
    verdict, = thrash(rows)
    assert verdict.observed["tool"] == "Read"
    assert verdict.observed["failed"] == 5


def test_same_timestamp_exact_retirement_cannot_order_a_new_legacy_call():
    rows = []
    for i in range(5):
        t = 1000 + 10 * i
        rows.extend([call(t, "Bash", str(i), str(i)),
                     result(t + 1, str(i), error=False, name="Bash"),
                     call(t + 1), result(t + 2, name="")])
    assert not thrash(rows)


def test_unordered_legacy_receipt_cannot_clear_an_outstanding_call():
    rows = [call(1000), result(1000, name="")]
    for i in range(5):
        rows.extend([call(1010 + i * 10), result(1011 + i * 10, name="")])
    assert not thrash(rows)


def test_separate_one_call_sessions_cannot_form_a_repeat_group():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity=str(i), session="session-" + str(i)),
                     result(1001 + 10 * i, str(i), session="session-" + str(i))])
    assert not thrash(rows)


def test_repeated_failing_session_is_not_combined_with_unrelated_sessions():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity="a" + str(i), session="repeated"),
                     result(1001 + 10 * i, "a" + str(i), session="repeated"),
                     call(1002 + 10 * i, identity="b" + str(i), session="other-" + str(i)),
                     result(1003 + 10 * i, "b" + str(i), session="other-" + str(i))])
    verdict, = thrash(rows)
    assert verdict.session_id == "repeated"
    assert verdict.observed["identical_calls"] == 5
    assert verdict.observed["failed"] == 5
    assert len(verdict.exhibits) == 5


def test_ambiguous_anonymous_calls_cannot_inflate_a_proven_session_group():
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity=str(i), session="owned"),
                     result(1001 + 10 * i, str(i), session="owned")])
    for i in range(5):
        rows.extend([call(1100 + 10 * i), result(1101 + 10 * i)])
    verdict, = thrash(rows)
    assert verdict.session_id == "owned"
    assert verdict.observed["identical_calls"] == 5
    assert verdict.observed["failed"] == 5


def test_explicit_assessment_owner_is_the_shared_unambiguous_scope():
    rows = []
    for i in range(5):
        owner = "owned" if i % 2 else ""
        rows.extend([call(1000 + 10 * i, identity=str(i), session=owner),
                     result(1001 + 10 * i, str(i), session=owner)])
    assessment = assess_session(rows, runtime="claude_code", session_id="owned",
                                thresholds={"tool_error_pct": 100, "thrash_repeats": 4})
    verdict, = [v for v in assessment.verdicts if v.name == "tool_thrash"]
    assert verdict.session_id == "owned"
    assert verdict.observed["identical_calls"] == 5
    assert verdict.observed["failed"] == 5


@pytest.mark.parametrize("include_owner", [False, True])
def test_assessment_cannot_relabel_a_proven_repeat_group(include_owner):
    rows = []
    for i in range(5):
        rows.extend([call(1000 + 10 * i, identity=str(i), session="foreign"),
                     result(1001 + 10 * i, str(i), session="foreign")])
    if include_owner:
        rows.extend([call(1100, identity="one", session="owned"),
                     result(1101, "one", session="owned")])
    assessment = assess_session(rows, runtime="claude_code", session_id="owned",
                                thresholds={"tool_error_pct": 100, "thrash_repeats": 4})
    verdict, = [v for v in assessment.verdicts if v.name == "tool_thrash"]
    assert assessment.session_id == "owned"
    assert verdict.session_id == "foreign"
    assert verdict.observed["identical_calls"] == 5
    assert verdict.observed["failed"] == 5
