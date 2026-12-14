"""Unit tests for the Harness Engineering bench engine (pure math).

Covers the honesty contracts of the Blueprint "Harness Benchmarks &
Comparison": $/done derivation, the minimum-sample floor, blindness never
ranking, stamp rules, mark coverage states, workload recommendations always
listing options, published pairs carrying dated provenance, and flow traces
drawing only observed stations.
"""

import time

from clawmetry.flow_trace import build_flow_trace
from clawmetry.harness_bench import (
    BENCH_MIN_SESSIONS,
    STAMP_BURNING,
    STAMP_CANT_SEE,
    STAMP_COASTING,
    STAMP_EARNING,
    build_bench,
    build_context_curves,
    build_runtime_scope,
)
from clawmetry.published_benchmarks import published_pairs
from clawmetry.workload_profiles import (
    build_recommendations,
    classify_session,
    profile_spend,
)


def _session(cost, outcome="success", measurable=True, rough=False, **extra):
    verdicts = [{"severity": "rough", "verdict": "tool_thrash",
                 "evidence": {"exhibits": ["x"]}}] if rough else []
    row = {
        "session_id": extra.pop("session_id", "claude_code:s1"),
        "cost_usd": cost,
        "total_tokens": extra.pop("tokens", 1000),
        "outcome": outcome,
        "metadata": {"quality": {"measurable": measurable, "verdicts": verdicts}},
    }
    row.update(extra)
    return row


def _cohort(n_success, n_failed, cost=1.0, unmeasured=0):
    rows = [_session(cost) for _ in range(n_success)]
    rows += [_session(cost * 4, outcome="failed") for _ in range(n_failed)]
    rows += [_session(cost, measurable=False) for _ in range(unmeasured)]
    return rows


class TestDollarsPerDone:
    def test_failed_spend_lands_in_the_numerator(self):
        # 10 successes at $1 + 4 failures at $4: $/done = 26/10, not 10/10.
        scope = build_runtime_scope(_cohort(10, 4), runtime="claude_code")
        assert scope["dollars_per_done"]["value"] == 2.6

    def test_unmeasurable_sessions_are_excluded_from_both_sides(self):
        with_blind = build_runtime_scope(_cohort(10, 4, unmeasured=20),
                                         runtime="claude_code")
        without = build_runtime_scope(_cohort(10, 4), runtime="claude_code")
        assert (with_blind["dollars_per_done"]["value"]
                == without["dollars_per_done"]["value"])
        assert with_blind["coverage"]["unmeasured_sessions"] == 20

    def test_below_minimum_sample_prints_no_number(self):
        scope = build_runtime_scope(_cohort(BENCH_MIN_SESSIONS - 2, 0),
                                    runtime="codex")
        assert scope["dollars_per_done"]["value"] is None
        assert scope["dollars_per_done"]["n_measurable"] == BENCH_MIN_SESSIONS - 2

    def test_band_is_deterministic(self):
        a = build_runtime_scope(_cohort(15, 5), runtime="codex")
        b = build_runtime_scope(_cohort(15, 5), runtime="codex")
        assert a["dollars_per_done"]["band"] == b["dollars_per_done"]["band"]
        assert a["dollars_per_done"]["band"] is not None


class TestStampsAndRanking:
    def test_blind_harness_is_cant_see_and_never_ranked(self):
        bench = build_bench({
            "cursor": [_session(2.0, measurable=False,
                                session_id="cursor:s%d" % i) for i in range(30)],
            "openclaw": _cohort(20, 2),
        })
        assert bench["byRuntime"]["cursor"]["stamp"] == STAMP_CANT_SEE
        assert "cursor" in bench["unranked"]
        assert "cursor" not in bench["ranked"]

    def test_high_failed_spend_share_stamps_burning(self):
        bench = build_bench({"codex": _cohort(12, 10)})
        assert bench["byRuntime"]["codex"]["stamp"] == STAMP_BURNING

    def test_small_sample_stamps_coasting_not_a_fake_price(self):
        bench = build_bench({"goose": _cohort(5, 1)})
        scope = bench["byRuntime"]["goose"]
        assert scope["stamp"] == STAMP_COASTING
        assert scope["dollars_per_done"]["value"] is None

    def test_healthy_harness_earns_and_ranked_sorts_by_price(self):
        bench = build_bench({
            "openclaw": _cohort(20, 1, cost=1.0),
            "claude_code": _cohort(20, 1, cost=1.5),
        })
        assert bench["byRuntime"]["openclaw"]["stamp"] == STAMP_EARNING
        assert bench["ranked"] == ["openclaw", "claude_code"]

    def test_engine_never_raises_on_garbage(self):
        bench = build_bench({"weird": [None, {}, {"metadata": "x"}, 42]})
        assert bench["byRuntime"]["weird"]["stamp"] == STAMP_CANT_SEE


class TestMarks:
    def test_marks_carry_state_and_source(self):
        scope = build_runtime_scope(_cohort(15, 2), runtime="claude_code")
        for mark in scope["marks"].values():
            assert mark["state"] in ("observed", "supported_none_seen",
                                     "unsupported")
            assert mark["source"]

    def test_no_subagent_records_reads_unsupported_not_zero(self):
        scope = build_runtime_scope(_cohort(15, 2), runtime="grok_bot",
                                    subagent_stats=None)
        assert scope["marks"]["subagents"]["verdict"] == "unseen"
        assert scope["marks"]["subagents"]["state"] == "unsupported"

    def test_observed_subagents_score(self):
        stats = {"spawned": 10, "completed": 9, "failed": 1, "orphaned": 0,
                 "deferred": 3}
        scope = build_runtime_scope(_cohort(15, 2), runtime="openclaw",
                                    subagent_stats=stats)
        assert scope["marks"]["subagents"]["verdict"] == "strong"
        assert scope["marks"]["delegation"]["state"] == "observed"


class TestContextCurves:
    def test_groups_points_and_attaches_compactions(self):
        econ = {
            "utilization": [
                {"session_id": "a", "ts": 1, "pct": 10},
                {"session_id": "a", "ts": 2, "pct": 50},
                {"session_id": "b", "ts": 1, "pct": 90},
            ],
            "compactions": [{"session_id": "a", "ts": 2, "trigger": "proactive",
                             "reclaimed": 38000}],
            "overflow_sessions": ["b"],
        }
        out = build_context_curves(econ)
        by_sid = {c["session_id"]: c for c in out["curves"]}
        assert by_sid["a"]["compactions"][0]["trigger"] == "proactive"
        assert by_sid["b"]["overflowed"] is True
        assert by_sid["a"]["peak_pct"] == 50

    def test_empty_input_is_an_empty_answer_not_an_error(self):
        assert build_context_curves(None) == {"curves": [], "session_count": 0}


class TestWorkloadProfiles:
    def test_channel_sessions_are_chat(self):
        assert classify_session({"metadata": {"channel": "telegram"}}) == "chat_automation"

    def test_repo_sessions_are_coding(self):
        assert classify_session({"git_branch": "main", "metadata": {}}) == "coding"

    def test_recommendations_list_options_and_never_one_winner(self):
        grouped = {
            "openclaw": [_session(2.0, session_id="openclaw:a",
                                  **{"metadata": {"channel": "telegram",
                                                  "quality": {"measurable": True}}})],
        }
        spend = profile_spend(grouped)
        cards = build_recommendations(spend, {}, published_pairs())
        assert cards, "a profile with spend must yield a card"
        for card in cards:
            assert len(card["candidates"]) >= 2
            assert card["qualities"]

    def test_insufficient_evidence_is_unranked(self):
        grouped = {"openclaw": [_session(1.0, session_id="openclaw:a")]}
        cards = build_recommendations(profile_spend(grouped), {}, [])
        assert all(c["ranked"] is False for c in cards)


class TestPublishedPairs:
    def test_every_pair_carries_dated_provenance(self):
        for p in published_pairs():
            assert p["source_url"].startswith("https://")
            assert p["result_date"]
            assert p["runner"] in ("third_party", "vendor")
            assert "historical" in p

    def test_old_results_are_marked_historical(self):
        pairs = published_pairs(now=time.time() + 10 * 365 * 86400)
        assert pairs and all(p["historical"] for p in pairs)

    def test_model_filter_scopes(self):
        pairs = published_pairs(models=["gpt-5.2"])
        assert pairs and all(p["model"] == "gpt-5.2" for p in pairs)


class TestFlowTrace:
    def _events(self):
        return [
            {"session_id": "openclaw:x", "event_type": "message", "ts": 1000,
             "data": {"role": "user", "content": "do the thing"}},
            {"session_id": "openclaw:x", "event_type": "model.completed",
             "ts": 1010, "model": "claude-opus-4-5", "cost_usd": 0.2,
             "token_count": 5000, "data": {}},
            {"session_id": "openclaw:x", "event_type": "tool.result", "ts": 1020,
             "data": {"tool_name": "Bash", "is_error": False}},
            {"session_id": "openclaw:x", "event_type": "message", "ts": 1030,
             "data": {"role": "assistant", "content": "done"}},
        ]

    def test_stations_come_only_from_recorded_events(self):
        trace = build_flow_trace({"session_id": "openclaw:x"}, self._events(),
                                 [], runtime="openclaw", now=2000)
        types = {s["type"] for s in trace["stations"]}
        assert "origin" in types and "model" in types and "reply" in types
        # No subagent rows were provided: no subagent station may be drawn,
        # and the gap is reported in coverage instead.
        assert "subagent" not in types
        assert any(u["type"] == "subagent" for u in trace["unobserved"])

    def test_every_hop_carries_a_receipt(self):
        trace = build_flow_trace({}, self._events(), [], runtime="openclaw")
        assert trace["hops"]
        assert all("receipt" in h for h in trace["hops"])

    def test_recent_activity_reads_live(self):
        trace = build_flow_trace({"session_id": "openclaw:x",
                                  "last_active_at": 1990},
                                 self._events(), [], runtime="openclaw",
                                 now=2000)
        assert trace["live"] is True

    def test_empty_input_never_raises(self):
        trace = build_flow_trace(None, None, None, runtime="")
        assert trace["stations"] and trace["hops"] == []


class TestOutcomeAvailability:
    """Regression: query_quality_sessions rows without an outcome column
    (a daemon wheel predating outcome reporting) must read as "outcomes
    unavailable", never as "nothing ever finished" or "too few runs"."""

    def test_missing_outcomes_have_their_own_basis(self):
        rows = [_session(1.0) for _ in range(20)]
        for r in rows:
            del r["outcome"]
        bench = build_bench({"claude_code": rows})
        scope = bench["byRuntime"]["claude_code"]
        assert scope["dollars_per_done"]["basis"] == "outcomes_unavailable"
        assert "daemon" in scope["stamp_reason"]

    def test_real_failures_are_not_conflated_with_missing_outcomes(self):
        rows = [_session(1.0, outcome="failed") for _ in range(20)]
        bench = build_bench({"codex": rows})
        scope = bench["byRuntime"]["codex"]
        assert scope["dollars_per_done"]["basis"] == "no_success_outcomes"
        assert scope["stamp_reason"] == "no completed jobs recorded in the window"


class TestFlowTraceOrdering:
    """Regression: the store returns events newest-first; a reversed input
    once produced a reply station with negative end-to-end latency."""

    def test_reversed_events_still_yield_positive_latency(self):
        events = [
            {"session_id": "s", "event_type": "message", "ts": 1030,
             "data": {"role": "assistant", "content": "done"}},
            {"session_id": "s", "event_type": "model.completed", "ts": 1010,
             "model": "claude-opus-4-5", "data": {}},
            {"session_id": "s", "event_type": "message", "ts": 1000,
             "data": {"role": "user", "content": "go"}},
        ]
        trace = build_flow_trace({}, events, [], runtime="claude_code")
        reply = next(s for s in trace["stations"] if s["type"] == "reply")
        assert reply["latency_secs"] == 30.0


class TestHeadToHead:
    """REQ-HB-005: like-for-like cohorts only; declined otherwise."""

    def _chat_session(self, rt, cost, outcome="success", i=0):
        return {
            "session_id": "%s:h%d" % (rt, i),
            "cost_usd": cost,
            "total_tokens": 1000,
            "outcome": outcome,
            "metadata": {"channel": "telegram",
                         "quality": {"measurable": True, "verdicts": []}},
        }

    def test_comparable_cohorts_produce_a_matchup(self):
        from clawmetry.harness_bench import build_headtohead
        grouped = {
            "openclaw": [self._chat_session("openclaw", 1.0, i=i) for i in range(6)],
            "nanoclaw": [self._chat_session("nanoclaw", 2.0, i=i) for i in range(6)],
        }
        out = build_headtohead(grouped)
        assert out["declined_reason"] is None
        m = out["matchups"][0]
        assert m["profile"] == "chat_automation"
        assert [s["runtime"] for s in m["sides"]] == ["openclaw", "nanoclaw"]
        assert m["sides"][0]["dollars_per_done"] < m["sides"][1]["dollars_per_done"]

    def test_incomparable_work_is_declined_not_compared(self):
        from clawmetry.harness_bench import build_headtohead
        grouped = {
            "openclaw": [self._chat_session("openclaw", 1.0, i=i) for i in range(6)],
            # Only 2 sessions: below the cohort floor.
            "codex": [self._chat_session("codex", 1.0, i=i) for i in range(2)],
        }
        out = build_headtohead(grouped)
        assert out["matchups"] == []
        assert out["declined_reason"] == "no_comparable_cohorts"

    def test_blind_sessions_never_enter_a_cohort(self):
        from clawmetry.harness_bench import build_headtohead
        blind = [dict(self._chat_session("cursor", 0.5, i=i),
                      metadata={"channel": "telegram",
                                "quality": {"measurable": False}})
                 for i in range(10)]
        grouped = {
            "openclaw": [self._chat_session("openclaw", 1.0, i=i) for i in range(6)],
            "cursor": blind,
        }
        out = build_headtohead(grouped)
        assert out["matchups"] == []


class TestBenchSnapshotSlice:
    """The daemon's snapshot slice must mirror GET /api/bench so the cloud
    interceptor can be a pass-through, and must stay bounded."""

    def test_slice_shape_mirrors_the_api_payload(self):
        from clawmetry.sync import _build_bench_slice

        class FakeStore:
            def query_quality_sessions(self, **kw):
                return [_session(1.0, session_id="openclaw:s%d" % i)
                        | {"runtime": "openclaw"} for i in range(15)]

            def query_efficiency_rollup(self, **kw):
                return []

            def query_subagent_stats_by_runtime(self, **kw):
                return {}

        out = _build_bench_slice(FakeStore())
        for key in ("byRuntime", "ranked", "unranked", "profiles",
                    "recommendations", "headtohead", "store_available",
                    "min_sessions", "window_days"):
            assert key in out, key
        assert out["store_available"] is True
        assert "openclaw" in out["byRuntime"]

    def test_slice_failure_stays_with_the_caller(self):
        from clawmetry.sync import _build_bench_slice

        class BrokenStore:
            def query_quality_sessions(self, **kw):
                raise RuntimeError("db gone")

        import pytest as _pytest
        with _pytest.raises(RuntimeError):
            _build_bench_slice(BrokenStore())


class TestHeadToHeadBases:
    """AC-HB-005.1: cohorts match by workload profile OR same workspace."""

    def _ws_session(self, rt, cost, cwd, i=0, rough=False):
        row = _session(cost, rough=rough, session_id="%s:w%d" % (rt, i))
        row["cwd"] = cwd
        return row

    def test_same_workspace_produces_a_workspace_matchup(self):
        from clawmetry.harness_bench import build_headtohead
        grouped = {
            "claude_code": [self._ws_session("claude_code", 2.0,
                                             "/Users/x/projects/app", i=i)
                            for i in range(6)],
            "codex": [self._ws_session("codex", 3.0,
                                       "/Users/x/projects/app", i=i)
                      for i in range(6)],
        }
        out = build_headtohead(grouped)
        ws = [m for m in out["matchups"] if m["basis"] == "workspace"]
        assert ws and ws[0]["workspace"] == "app"
        assert {s["runtime"] for s in ws[0]["sides"]} == {"claude_code", "codex"}

    def test_rough_rate_is_reported_per_side(self):
        from clawmetry.harness_bench import build_headtohead
        grouped = {
            "claude_code": [self._ws_session("claude_code", 1.0, "/r/app",
                                             i=i, rough=(i < 3))
                            for i in range(6)],
            "codex": [self._ws_session("codex", 1.0, "/r/app", i=i)
                      for i in range(6)],
        }
        out = build_headtohead(grouped)
        sides = {s["runtime"]: s for m in out["matchups"] for s in m["sides"]}
        assert sides["claude_code"]["rough_rate"] == 0.5
        assert sides["codex"]["rough_rate"] == 0.0


class TestBenchEdgeCaseRegressions:
    def test_custom_min_sessions_is_reflected_in_stamp_reason(self):
        bench = build_bench({"codex": _cohort(15, 0)}, min_sessions=20)
        scope = bench["byRuntime"]["codex"]
        assert scope["stamp"] == STAMP_COASTING
        assert scope["dollars_per_done"]["value"] is None
        assert "only 15 measurable runs; needs 20 to price a job" == scope["stamp_reason"]

    def test_non_numeric_bool_context_score_and_whitespace_outcome_guards(self):
        for bad_score in ("bad", float("nan"), float("inf"), True, False):
            scope = build_runtime_scope(
                [_session(True, outcome="   ", tokens=True)],
                runtime="codex",
                eff_scope={"score": bad_score, "insufficient_data": False},
            )
            assert scope["marks"]["context"]["verdict"] == "unseen"
            assert scope["marks"]["context"]["state"] == "supported_none_seen"
            assert scope["spend_usd"] == 0.0

        blank_outcomes = [_session(1.0, outcome="   ") for _ in range(15)]
        bench = build_bench({"codex": blank_outcomes})
        assert bench["byRuntime"]["codex"]["dollars_per_done"]["basis"] == "outcomes_unavailable"

    def test_context_curves_handles_mixed_timestamps_unhashable_overflow_and_max_sessions(self):
        econ = {
            "utilization": [
                {"session_id": "a", "ts": "2026-09-01T10:00:00Z", "pct": 30},
                {"session_id": "a", "ts": None, "pct": 10},
                {"session_id": "b", "ts": 1700000000, "pct": 40},
                {"session_id": "b", "ts": "2026-09-01T09:00:00z", "pct": 80},
            ],
            "compactions": [
                {"session_id": "", "ts": 1, "trigger": "proactive"},
                {"session_id": "a", "ts": "2026-09-01T10:05:00Z", "trigger": "proactive", "reclaimed": 100},
                {"session_id": "a", "ts": "2026-09-01T09:05:00Z", "trigger": "auto", "reclaimed": 50},
            ],
            "overflow_sessions": [{"bad": "dict"}, "b"],
        }
        out = build_context_curves(econ, max_sessions=6)
        assert out["session_count"] == 2
        by_sid = {c["session_id"]: c for c in out["curves"]}
        assert by_sid["b"]["overflowed"] is True
        assert [c["trigger"] for c in by_sid["a"]["compactions"]] == ["auto", "proactive"]

        assert build_context_curves(econ, max_sessions=0)["curves"] == []
        assert build_context_curves(econ, max_sessions=-1)["curves"] == []

    def test_headtohead_normalizes_windows_cwd_and_avoids_false_cross_workspace_dedup(self):
        from clawmetry.harness_bench import build_headtohead

        def _ws(rt, cwd, i):
            row = _session(1.0, session_id="%s:w%d" % (rt, i))
            row["cwd"] = cwd
            return row

        grouped = {
            "claude_code": (
                [_ws("claude_code", r"C:\Users\dev\app\\", i) for i in range(5)]
                + [{
                    "session_id": "claude_code:chat%d" % i,
                    "cost_usd": 1.0,
                    "total_tokens": 1000,
                    "outcome": "success",
                    "metadata": {"channel": "telegram", "quality": {"measurable": True, "verdicts": []}},
                } for i in range(5)]
            ),
            "codex": [_ws("codex", r" C:\Users\dev\app ", i) for i in range(5)],
            "openclaw": (
                [_ws("openclaw", "/repos/other-app/", i) for i in range(5)]
                + [{
                    "session_id": "openclaw:chat%d" % i,
                    "cost_usd": 2.0,
                    "total_tokens": 1000,
                    "outcome": "success",
                    "metadata": {"channel": "telegram", "quality": {"measurable": True, "verdicts": []}},
                } for i in range(5)]
            ),
            "goose": [_ws("goose", "/repos/other-app", i) for i in range(5)],
        }
        out = build_headtohead(grouped, max_profiles=10)
        ws = {m["workspace"]: {s["runtime"] for s in m["sides"]}
              for m in out["matchups"] if m["basis"] == "workspace"}
        assert ws["app"] == {"claude_code", "codex"}
        assert ws["other-app"] == {"openclaw", "goose"}

        # claude_code vs openclaw never appeared together in any workspace matchup,
        # so their chat_automation workload-profile matchup must not be suppressed.
        chat = [m for m in out["matchups"]
                if m["basis"] == "workload_profile" and m["profile"] == "chat_automation"]
        assert len(chat) == 1
        assert {s["runtime"] for s in chat[0]["sides"]} == {"claude_code", "openclaw"}

        assert build_headtohead(grouped, max_profiles=0)["matchups"] == []
        assert build_headtohead(grouped, max_profiles=-1)["matchups"] == []

    def test_flow_trace_guards_infinite_numbers_string_ms_epochs_and_deferred_only_unobserved(self):
        from clawmetry.flow_trace import _epoch_of

        assert _epoch_of(True) is None
        assert _epoch_of(float("nan")) is None
        assert _epoch_of(float("inf")) is None
        assert _epoch_of("1700000000000") == 1700000000.0
        assert _epoch_of("2026-09-01T10:00:00.5z") is not None

        events = [
            {
                "session_id": "openclaw:inf",
                "event_type": "model.completed",
                "ts": "1700000000000",
                "model": "claude-opus-4-5",
                "cost_usd": float("inf"),
                "token_count": float("inf"),
                "data": {},
            },
            {
                "session_id": "openclaw:inf",
                "event_type": "model.completed",
                "ts": 1700000010,
                "model": "claude-opus-4-5",
                "cost_usd": -5.0,
                "token_count": -100,
                "data": {},
            },
        ]
        subs = [{
            "subagent_id": "cron-1",
            "status": "completed",
            "cost_usd": float("inf"),
            "token_count": float("inf"),
            "data": {"kind": "cron", "label": "nightly"},
        }]
        trace = build_flow_trace(
            {"session_id": "openclaw:inf", "last_active_at": "1700000000000", "message_count": float("inf")},
            events,
            subs,
            runtime="openclaw",
            now=1700001000.0,
        )
        assert trace["live"] is False
        model_station = next(s for s in trace["stations"] if s["type"] == "model")
        assert model_station["cost_usd"] == 0.0
        assert model_station["tokens"] == 0
        assert any(s["type"] == "deferred" for s in trace["stations"])
        assert not any(s["type"] == "subagent" for s in trace["stations"])
        assert any(u["type"] == "subagent" for u in trace["unobserved"])

    def test_flow_trace_compact_offsets_and_trailing_untimestamped_assistant_preserve_reply(self):
        from clawmetry.flow_trace import _epoch_of

        assert _epoch_of("2026-09-01T12:00:00+0200") == _epoch_of("2026-09-01T10:00:00+00:00")
        events = [
            {"id": "u1", "session_id": "openclaw:r", "event_type": "message",
             "ts": "2026-09-01T10:00:00+00:00", "data": {"role": "user", "content": "hi"}},
            {"id": "u2", "session_id": "openclaw:r", "event_type": "message",
             "ts": None, "data": {"role": "user", "content": "again"}},
            {"id": "a1", "session_id": "openclaw:r", "event_type": "message",
             "ts": "2026-09-01T10:00:05+00:00", "data": {"role": "assistant", "content": "done"}},
            {"id": "a2", "session_id": "openclaw:r", "event_type": "message",
             "ts": None, "data": {"role": "assistant", "content": "note"}},
        ]
        trace = build_flow_trace(
            {"session_id": "openclaw:r"}, events, [], runtime="openclaw", now=1788256810.0,
        )
        reply = next((s for s in trace["stations"] if s["type"] == "reply"), None)
        assert reply is not None
        assert reply["latency_secs"] == 5.0
        assert sum(1 for h in trace["hops"] if h["type"] == "origin") == 1

    def test_workload_profiles_handles_windows_paths_garbage_rows_and_nonfinite_spend(self):
        assert classify_session({"cwd": r"C:\Users\dev\projects\myapp", "metadata": {}}) == "coding"
        assert classify_session({"cwd": r"C:\Users\dev\Desktop\\", "metadata": {}}) == "general"
        assert classify_session({"total_tokens": float("inf"), "metadata": {}}) == "general"

        spend = profile_spend({
            "openclaw": [
                None,
                42,
                _session(float("inf"), session_id="openclaw:inf"),
                _session(True, session_id="openclaw:bool"),
                _session(2.5, session_id="openclaw:ok"),
            ],
        })
        assert spend["total_spend_usd"] == 2.5
        assert len(spend["profiles"]) == 1
        assert spend["profiles"][0]["spend_share"] == 1.0

        cards = build_recommendations(spend, {}, [None, {"harness": ""}, {"harness": "codex", "benchmark": "b"}])
        assert len(cards) == 1
        assert [c["runtime"] for c in cards[0]["candidates"]] == ["openclaw", "codex"]
