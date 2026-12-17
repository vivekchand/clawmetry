"""Stable evidence and positive recovery across moving detector windows."""
from __future__ import annotations

import pytest

from clawmetry import detectors


@pytest.fixture(scope="session", autouse=True)
def server():
    yield None


def event(i, kind="tool_call", **data):
    return {"id": f"event-{i}", "node_id": "node-a", "agent_type": "codex",
            "session_id": "codex:session", "event_type": kind,
            "ts": f"2026-10-02T10:00:{i:02d}Z", "data": data}


def detect(chronological):
    return detectors.run_all(list(reversed(chronological)), "codex:session", "codex")


def test_stable_references_resolve_original_events_after_window_moves():
    events = [event(i, tool="Read", args={"path": "same"}, call_id=f"c{i}")
              for i in range(1, 4)]
    incident = next(i for i in detect(events) if i["kind"] == "stuck_loop")
    assert [r["event_id"] for r in incident["evidence_refs"]] == ["event-1", "event-2", "event-3"]
    assert incident["evidence_refs"][0]["tool_call_id"] == "c1"
    shifted = next(i for i in detect([event(0, "user", content="hello")] + events)
                   if i["kind"] == "stuck_loop")
    assert shifted["evidence_refs"] == incident["evidence_refs"]


def test_parallel_results_follow_native_call_ids_not_last_tool():
    events = []
    for i in range(3):
        base = i * 4
        events += [event(base, tool="Bash", args={"cmd": "test"}, call_id=f"b{i}"),
                   event(base + 1, tool="Read", args={"path": "x"}, call_id=f"r{i}"),
                   event(base + 2, "tool_result", tool_call_id=f"b{i}", is_error=True),
                   event(base + 3, "tool_result", tool_call_id=f"r{i}", is_error=False)]
    failure = next(i for i in detect(events) if i["kind"] == "repeated_tool_failure")
    assert failure["evidence"]["tool"] == "Bash"
    assert [r["event_id"] for r in failure["evidence_refs"]] == ["event-2", "event-6", "event-10"]


def test_success_resets_only_its_own_tool_failure_streak():
    events = [event(i, "tool_result", tool="Bash", is_error=True) for i in range(3)]
    assert any(i["kind"] == "repeated_tool_failure" for i in detect(events))
    assert any(i["kind"] == "repeated_tool_failure" for i in detect(
        events + [event(4, "tool_result", tool="Read", is_error=False)]))
    assert not any(i["kind"] == "repeated_tool_failure" for i in detect(
        events + [event(4, "tool_result", tool="Bash", is_error=False)]))


def test_family_native_extra_identity_pairs_results_and_resets_failure_streak():
    events = []
    for i in range(4):
        cid = f"native-{i}"
        events.extend([
            event(i * 2, tool_name="exec", tool_calls=[{"id": cid, "name": "exec", "arguments": None}],
                  extra={"callId": cid}),
            event(i * 2 + 1, "tool_result", role="tool", content="",
                  extra={"callId": cid, "isError": i < 3}),
        ])
    steps = detectors.normalize_events(list(reversed(events)))
    assert len(steps) == 8
    results = [step for step in steps if step["kind"] == "tool_result"]
    assert all(step["relationship"] == "native" and step["tool"] == "exec" for step in results)
    assert [step["is_error"] for step in results] == [True, True, True, False]
    assert all(step["outcome_known"] for step in results)
    assert any(row["kind"] == "repeated_tool_failure" for row in detect(events[:6]))
    assert not any(row["kind"] == "repeated_tool_failure" for row in detect(events))


def test_unknown_parallel_result_is_not_assigned_to_most_recent_call():
    steps = detectors.normalize_events(list(reversed([
        event(1, tool="Bash", call_id="b"), event(2, tool="Read", call_id="r"),
        event(3, "tool_result", tool_call_id="not-seen", is_error=True)])))
    assert steps[-1]["tool"] == ""
    assert steps[-1]["relationship"] == "unavailable"


def test_search_cycles_with_different_arguments_are_not_loops():
    events = []
    for i in range(3):
        events += [event(i * 2, tool="Search", args={"q": f"topic-{i}"}),
                   event(i * 2 + 1, tool="Read", args={"path": f"result-{i}"})]
    assert detectors.stuck_loop(list(reversed(events)), "codex:session") is None


def test_missing_arguments_cannot_prove_identical_call_loop():
    unknown = [event(i, tool="exec", call_id=f"c{i}") for i in range(3)]
    assert detectors.stuck_loop(list(reversed(unknown)), "codex:session") is None
    explicit_empty = [event(i, tool="List", args={}, call_id=f"c{i}") for i in range(3)]
    assert detectors.stuck_loop(list(reversed(explicit_empty)), "codex:session") is not None


def test_successful_edit_test_cycles_are_progress():
    events = []
    for i in range(3):
        events += [event(i * 4, tool="Edit", args={"path": "f"}, call_id=f"e{i}"),
                   event(i * 4 + 1, "tool_result", call_id=f"e{i}", is_error=False),
                   event(i * 4 + 2, tool="Bash", args={"cmd": "test"}, call_id=f"t{i}"),
                   event(i * 4 + 3, "tool_result", call_id=f"t{i}", is_error=False)]
    assert detectors.stuck_loop(list(reversed(events)), "codex:session") is None


def test_narration_after_failed_retries_does_not_hide_or_recover_a_loop():
    from clawmetry.incident_evidence import positive_recovery
    events = []
    for i in range(3):
        events += [event(i * 3, tool="Bash", args={"cmd": "test"}, call_id=f"retry-{i}"),
                   event(i * 3 + 1, "tool_result", call_id=f"retry-{i}", is_error=True),
                   event(i * 3 + 2, "assistant", content="Trying the same command again.")]
    assert any(row["kind"] == "stuck_loop" for row in detect(events))
    steps = detectors.normalize_events(list(reversed(events)))
    episode = {"kind": "stuck_loop", "last_evidence_at": steps[-3]["ts"],
               "evidence": {"call_signatures": [["Bash", steps[-3]["args_hash"]]]}}
    assert positive_recovery(episode, steps) is None
    events += [event(9, tool="Edit", args={"path": "test"}, call_id="fix"),
               event(10, "tool_result", call_id="fix", is_error=False)]
    proof = positive_recovery(episode, detectors.normalize_events(list(reversed(events))))
    assert proof["event_id"] == "event-10"


def test_missing_result_does_not_prove_loop_recovered():
    from clawmetry.incident_evidence import positive_recovery
    episode = {"kind": "stuck_loop", "last_evidence_at": 1790935202000,
               "evidence": {"call_signatures": [["Read", "same"]]}}
    steps = detectors.normalize_events([event(4, tool="Edit", call_id="pending")])
    assert positive_recovery(episode, steps) is None


def test_narration_without_prior_failure_context_cannot_recover_a_loop():
    from clawmetry.incident_evidence import positive_recovery
    episode = {"kind": "stuck_loop", "last_evidence_at": 1790935202000,
               "evidence": {"call_signatures": [["Bash", "same"]]}}
    narration = event(10, "assistant", content="Trying the same command again.")
    # The failed result has fallen outside the bounded moving window.
    assert positive_recovery(episode, detectors.normalize_events([narration])) is None
    # A new user turn establishes context for subsequent text, even if the
    # old failed calls are no longer retained in this window.
    steps = detectors.normalize_events([narration, event(9, "user", content="Move on to the next task")])
    assert positive_recovery(episode, steps)['event_id'] == 'event-10'


def test_failed_detector_pass_and_empty_window_cannot_recover():
    from clawmetry.incident_evidence import reconcile_session
    class Store:
        def query_incidents(self, **kwargs):
            raise AssertionError("incomplete passes must not reconcile")
    assert reconcile_session(Store(), [], [], [], session_id="s", runtime="r",
                             node_id="n", completed=False) == {}
    assert reconcile_session(Store(), [], [], [], session_id="s", runtime="r",
                             node_id="n", completed=True) == {}


def test_runner_distinguishes_failed_check_from_successful_empty_check(monkeypatch):
    def repeated_tool_failure(*args, **kwargs):
        raise RuntimeError("unreadable result")
    monkeypatch.setattr(detectors, "_ALL_DETECTORS", (repeated_tool_failure, detectors.stuck_loop))
    completed = {}
    assert detectors.run_all([], "codex:session", inspection=completed) == []
    assert completed == {"repeated_tool_failure": False, "stuck_loop": True}


def test_disabled_check_cannot_recover_from_a_later_success():
    from clawmetry.incident_evidence import reconcile_session
    class Store:
        def query_incident_heads(self, **kwargs):
            return [{"incident_id": "inc_a", "kind": "repeated_tool_failure", "state": "active",
                     "last_evidence_at": 1790935200000, "evidence": {"tool": "Bash"}}]
        def recover_incident(self, **kwargs):
            raise AssertionError("disabled checks must not establish recovery")
    es = [event(10, "tool_result", tool="Bash", is_error=False)]
    assert reconcile_session(Store(), [], es, detectors.normalize_events(es),
                             session_id="codex:session", runtime="codex", node_id="node-a",
                             disabled={"repeated_tool_failure"}) == {}


def test_internal_detector_exception_is_not_reported_as_a_clean_pass():
    thresholds = detectors.resolve_thresholds('codex')
    thresholds['identical_k'] = 'invalid'
    completed = {}
    detectors.run_all([event(5, 'tool_result', tool='Bash', is_error=False)],
                      'codex:session', thresholds=thresholds, inspection=completed)
    assert completed['stuck_loop'] is False


def test_multiple_envelopes_of_one_native_call_are_not_a_loop_or_failure_streak():
    es = [event(i, tool='Read', args={'path': 'x'}, call_id='one-call') for i in range(3)]
    es += [event(i, 'tool_result', tool='Read', call_id='one-call', is_error=True) for i in range(3, 6)]
    assert not any(i['kind'] in ('stuck_loop', 'repeated_tool_failure') for i in detect(es))
    steps = detectors.normalize_events(list(reversed(es)))
    assert len([s for s in steps if s['kind'] == 'tool_call']) == 1
    assert len([s for s in steps if s['kind'] == 'tool_result']) == 1


def test_epoch_ms_handles_lowercase_z_whitespace_and_huge_ints():
    from clawmetry.incident_store import epoch_ms

    expected = epoch_ms("2026-12-17T01:02:03Z")
    assert expected is not None
    assert epoch_ms("  2026-12-17T01:02:03z  ") == expected
    assert epoch_ms("  2026-12-17T01:02:03Z\n") == expected
    assert epoch_ms(10 ** 400) is None
    assert epoch_ms(float("nan")) is None


def test_incident_store_row_and_limit_bounds_guard_corrupt_json_bool_and_inf():
    from clawmetry.incident_store import IncidentStoreMixin, _row

    corrupt = (
        "inc_1", "n1", "codex", "s1", "stuck_loop", "active",
        1000, 2000, 2000, 2000, None, None,
        "{not-json", "[]", "[]",
    )
    parsed = _row(corrupt)
    assert parsed["incident_id"] == "inc_1"
    assert parsed["evidence_refs"] is None
    assert parsed["recovery_ref"] is None
    assert parsed["title"] is None

    class _StubStore(IncidentStoreMixin):
        def __init__(self):
            self.limits = []

        def _fetch(self, sql, params):
            self.limits.append(params[-1])
            return []

    stub = _StubStore()
    stub.query_incidents(limit=float("inf"))
    stub.query_incidents(limit=True)
    stub.query_incident_heads(limit=float("inf"))
    stub.query_incident_heads(limit=True)
    stub.query_incident_window(session_id="s1", node_id="n1", runtime="codex", limit=float("inf"))
    stub.query_incident_window(session_id="s1", node_id="n1", runtime="codex", limit=True)
    assert stub.limits == [100, 100, 600, 600, 200, 200]


def test_call_id_and_enrich_steps_guard_blank_ids_and_binary_blobs():
    from clawmetry.incident_evidence import call_id, enrich_steps

    assert call_id({"tool_call_id": "   ", "call_id": "real-1"}) == "real-1"
    assert call_id({"tool_call_id": "   "}) == ""

    raw_call = {
        "id": "ev-1", "event_type": "tool_call", "ts": 1790935201000,
        "data": memoryview(b'{"span_id": "sp-1", "trace_id": "tr-1", "tool_call_id": "cid-1"}'),
    }
    raw_res = {
        "id": "ev-2", "event_type": "tool_result", "ts": 1790935202000,
        "data": b'{"span_id": "sp-2", "trace_id": "tr-1", "tool_call_id": "cid-1"}',
    }
    steps = [
        {"i": 0, "kind": "tool_call", "tool": "Read", "args_hash": "h1", "tool_call_id": "cid-1"},
        {"i": 1, "kind": "tool_result", "tool": "", "is_error": False, "outcome_known": True},
    ]
    enriched = enrich_steps(steps, [raw_call, raw_res])
    assert enriched[0]["span_id"] == "sp-1"
    assert enriched[0]["trace_id"] == "tr-1"
    assert enriched[1]["span_id"] == "sp-2"
    assert enriched[1]["tool_call_id"] == "cid-1"
    assert enriched[1]["relationship"] == "native"
    assert enriched[1]["tool"] == "Read"


def test_attach_evidence_rejects_bool_step_and_handles_missing_evidence_dict():
    from clawmetry.incident_evidence import attach_evidence

    steps = detectors.normalize_events([
        event(0, tool="Read", args={"path": "a"}, call_id="c1"),
        event(1, tool="Read", args={"path": "a"}, call_id="c2"),
    ])
    bool_inc = {"kind": "stuck_loop", "first_bad_step": True, "evidence": {}}
    attach_evidence(bool_inc, steps)
    assert "evidence_refs" not in bool_inc

    no_ev_inc = {"kind": "stuck_loop", "first_bad_step": 0}
    attach_evidence(no_ev_inc, steps)
    assert isinstance(no_ev_inc.get("evidence"), dict)
    assert no_ev_inc["evidence"]["call_signatures"]
    assert no_ev_inc["evidence_refs"]


def test_positive_recovery_and_reconcile_guard_bool_timestamps_and_malformed_signatures():
    from clawmetry.incident_evidence import positive_recovery, reconcile_ended_sessions

    steps = detectors.normalize_events([
        event(10, "tool_result", tool="Bash", is_error=False),
    ])
    bool_ep = {"kind": "repeated_tool_failure", "last_evidence_at": True, "evidence": {"tool": "Bash"}}
    assert positive_recovery(bool_ep, steps) is None

    bad_sig_ep = {
        "kind": "stuck_loop",
        "last_evidence_at": 1790935200000,
        "evidence": {"call_signatures": [["Bash", {"unhashable": 1}]]},
    }
    assert positive_recovery(bad_sig_ep, steps) is None

    bad_ev_ep = {"kind": "stuck_loop", "last_evidence_at": 1790935200000, "evidence": "not-a-dict"}
    assert positive_recovery(bad_ev_ep, steps, before_index=True) is None

    class _StubHeadsStore:
        def query_incident_heads(self):
            return [{
                "incident_id": "inc_x",
                "kind": "repeated_tool_failure",
                "session_id": "s1",
                "runtime": "codex",
                "node_id": "n1",
                "last_evidence_at": 1790935200000,
                "evidence": {"tool": "Bash"},
            }]

        def query_incident_window(self, **kwargs):
            return []

        def recover_incident(self, **kwargs):
            raise AssertionError("should not recover on empty window")

    reconcile_ended_sessions(_StubHeadsStore(), None)
