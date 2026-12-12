"""Bounded native pages preserve append/restart and torn-record boundaries.

AC-PROM-004.1: complete incremental native transcript pages and safe retries.
These are authored file fixtures, not a native runtime or hosted proof.
"""

import json


def test_restart_append_and_torn_record_do_not_skip_or_reread_prefix(tmp_path):
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_bytes(b'{"id":"a"}\n{"id":"b"}\n{"id":"c"')
    first = read_jsonl_page(str(path), limit=1)
    assert [r["id"] for r in first["records"]] == ["a"]
    assert not first["caught_up"]
    cursor = json.loads(json.dumps(first["cursor"]))
    second = read_jsonl_page(str(path), cursor=cursor, limit=1)
    assert [r["id"] for r in second["records"]] == ["b"]
    torn = read_jsonl_page(str(path), cursor=second["cursor"], limit=1)
    assert torn["records"] == []
    assert not torn["caught_up"]
    assert torn["cursor"]["offset"] == second["cursor"]["offset"]
    with path.open("ab") as stream:
        stream.write(b'}\n{"id":"d"}\n')
    resumed = read_jsonl_page(str(path), cursor=torn["cursor"], limit=2)
    assert [r["id"] for r in resumed["records"]] == ["c", "d"]
    assert resumed["caught_up"]
    assert resumed["bytes_read"] < path.stat().st_size


def test_budget_counts_malformed_and_non_event_records(tmp_path):
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_bytes(b'bad\n\n[]\n{"id":"last"}\n')
    page = read_jsonl_page(str(path), limit=2)
    assert page["records"] == []
    assert page["cursor"]["offset"] == 5
    assert not page["caught_up"]
    next_page = read_jsonl_page(str(path), cursor=page["cursor"], limit=2)
    assert next_page["records"] == [{"id": "last"}]
    assert next_page["caught_up"]


def test_replacement_and_truncation_are_explicit_rescans(tmp_path):
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_text('{"id":"old"}\n')
    page = read_jsonl_page(str(path), limit=2)
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_text('{"id":"new"}\n')
    replacement.replace(path)
    reset = read_jsonl_page(str(path), cursor=page["cursor"], limit=2)
    assert reset["reset"] is True
    assert reset["records"] == [{"id": "new"}]
    path.write_text("{}\n")
    shrunk = read_jsonl_page(str(path), cursor=reset["cursor"], limit=2)
    assert shrunk["reset"] is True
    assert shrunk["records"] == [{}]


def test_oversized_record_is_visible_and_never_acknowledged(tmp_path):
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_text(json.dumps({"text": "x" * 100}) + "\n")
    page = read_jsonl_page(str(path), limit=3, max_record_bytes=32)
    assert page["error"] == "record_too_large"
    assert page["cursor"]["offset"] == 0
    assert page["coverage"] == "partial"
    assert not page["caught_up"]
