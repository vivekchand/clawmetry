from routes.improve import _build_candidates


def _message(text, *, session="session-1", workspace="/work/app", ts="2026-10-01T12:00:00Z"):
    return {
        "session_id": session,
        "workspace_id": workspace,
        "agent_type": "codex",
        "ts": ts,
        "data": {"role": "user", "content": text},
    }


def test_build_candidates_groups_repeated_preferences_and_reports_scope():
    result = _build_candidates([
        _message("From now on, keep the answer concise.", session="one"),
        _message("Going forward, please keep the answer concise!", session="two", workspace="/work/other"),
        _message("The agent used the wrong file.", session="three"),
    ], window_days=30)

    assert result["message_count"] == 3
    assert result["conversation_count"] == 3
    assert result["project_count"] == 2
    preference = next(item for item in result["signals"] if item["kind"] == "preference")
    assert preference["seen_count"] == 2
    assert preference["conversation_count"] == 2
    assert preference["confidence"] == "high"
    assert preference["scope"] == "workspace"
    assert preference["pain_score"] == 3


def test_build_candidates_ignores_internal_and_blume_analysis_runs():
    result = _build_candidates([
        _message("Do not change this preference.", session="clawmetry-fix"),
        _message("Always use this rule.", session="blume-run", workspace="/Users/me/.blume/harnessruns123"),
        _message("Always use this rule.", session="real-session"),
    ], window_days=30)

    assert result["message_count"] == 1
    assert len(result["signals"]) == 1


def test_build_candidates_orders_examples_and_ties_chronologically():
    result = _build_candidates([
        _message(
            "Always keep answers concise please.",
            session="one",
            ts="2026-10-01T12:30:00+02:00",  # 10:30 UTC (older)
        ),
        _message(
            "Always keep answers concise!",
            session="two",
            ts="2026-10-01T11:00:00Z",  # 11:00 UTC (newer)
        ),
    ], window_days=30)

    signal = result["signals"][0]
    assert signal["last_seen"] == "2026-10-01T11:00:00Z"
    assert signal["excerpt"] == "Always keep answers concise!"
    assert [item["ts"] for item in signal["evidence"]] == [
        "2026-10-01T11:00:00Z",
        "2026-10-01T12:30:00+02:00",
    ]

    tied = _build_candidates([
        _message("Always prefer pytest.", session="s-old", ts=999999999),
        _message("Always prefer ruff.", session="s-new", ts=1000000000),
    ], window_days=30)
    assert [item["last_seen"] for item in tied["signals"]] == [1000000000, 999999999]


def test_build_candidates_reports_unknown_observed_harness_without_runtime():
    no_runtime = {
        "session_id": "s-1",
        "workspace_id": "/work/app",
        "ts": "2026-10-01T12:00:00Z",
        "data": {"role": "user", "content": "Always keep functions small."},
    }
    multi_runtime = [
        {**no_runtime, "session_id": "s-2", "runtime": "codex"},
        {**no_runtime, "session_id": "s-3", "runtime": "claude_code"},
    ]

    empty_res = _build_candidates([no_runtime], window_days=30)
    assert empty_res["signals"][0]["runtimes"] == []
    assert empty_res["signals"][0]["observed_harness"] == "unknown"

    multi_res = _build_candidates(multi_runtime, window_days=30)
    assert multi_res["signals"][0]["observed_harness"] == "multiple"


def test_build_candidates_skips_non_dict_rows_and_normalizes_whitespace_sessions():
    result = _build_candidates([
        None,
        "invalid-row",
        _message("Always keep logs clean.", session="   "),
        _message("Always write unit tests.", session=" sess-1 "),
        _message("Always write unit tests.", session="sess-1"),
    ], window_days=30)

    assert result["message_count"] == 2
    assert result["conversation_count"] == 1
    by_excerpt = {item["excerpt"]: item for item in result["signals"]}
    assert by_excerpt["Always write unit tests."]["seen_count"] == 1
    assert by_excerpt["Always write unit tests."]["conversation_count"] == 1
    assert by_excerpt["Always keep logs clean."]["conversation_count"] == 0


def test_excerpt_non_positive_limit_and_user_prompt_helper():
    from clawmetry import improve_candidates as ic

    assert ic._excerpt("Always keep this concise.", limit=0) == ""
    assert ic._excerpt("Always keep this concise.", limit=-5) == ""
    assert ic._excerpt("Always keep this concise.", limit=1) == "…"
    assert ic._is_user_message(
        {"event_type": "user_prompt", "session_id": "s1"},
        {},
        "Always keep answers concise.",
    ) is True
    assert ic._is_user_message(
        {"event_type": "USER_PROMPT", "session_id": " clawmetry-internal "},
        {},
        "Always keep answers concise.",
    ) is False
