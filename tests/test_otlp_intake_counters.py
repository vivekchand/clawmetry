"""Unit tests for integer counter coercion in clawmetry.otlp_intake."""

import pytest

from clawmetry import otlp_intake


@pytest.fixture(autouse=True)
def _reset_intake_state():
    otlp_intake.reset_for_tests()
    yield
    otlp_intake.reset_for_tests()


def test_apply_batch_outcome_ignores_bool_non_finite_and_negative_counts():
    result = otlp_intake.new_result("logs")
    otlp_intake.apply_batch_outcome(
        result,
        {
            "records": float("inf"),
            "records_rejected": True,
            "records_already_stored": -4,
            "records_duplicate_in_batch": "bad",
            "events_skipped_other": float("nan"),
        },
    )
    assert result["stored"] == 0
    assert result["rejected"] == 0
    assert result["already_stored"] == 0
    assert result["skipped_other_source"] == 0
    assert result["durable"] is True


def test_build_response_guards_malformed_and_negative_rejected_counts():
    for bad in ("bad", float("inf"), float("nan"), True, -2):
        body, status, _ = otlp_intake.build_response(
            "logs", {"durable": True, "rejected": bad}, "application/json"
        )
        assert status == 200
        assert body == "{}"

    body_ok, status_ok, _ = otlp_intake.build_response(
        "logs", {"durable": True, "rejected": 2}, "application/json"
    )
    assert status_ok == 200
    assert '"rejectedLogRecords": "2"' in body_ok


def test_record_result_guards_malformed_counts_and_negative_rejected():
    otlp_intake.record_result(
        "logs",
        {
            "durable": True,
            "received": float("inf"),
            "stored": True,
            "rejected": -1,
            "already_stored": "bad",
        },
    )
    otlp_intake.record_result(
        "logs",
        {
            "durable": True,
            "received": 3,
            "stored": 3,
            "rejected": float("inf"),
        },
    )
    otlp_intake.record_result(
        "logs",
        {
            "durable": False,
            "received": True,
            "failure": "store_unavailable",
        },
    )
    snap = otlp_intake.snapshot()["signals"]["logs"]
    assert snap["items"]["received"] == 3
    assert snap["items"]["stored"] == 3
    assert snap["items"]["rejected"] == 0
    assert snap["items"]["retry_requested"] == 0
    assert snap["requests"]["acknowledged"] == 2
    assert snap["requests"]["partially_acknowledged"] == 0
    assert snap["requests"]["retry_requested"] == 1
