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


def test_invalid_cursor_cannot_issue_unbounded_read_or_hide_coverage_gap(
    tmp_path, monkeypatch
):
    import builtins
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps({"id": i}) + "\n" for i in range(1000)))
    first = read_jsonl_page(path, limit=1)
    cursor = dict(first["cursor"], head_length=-1)
    original_open = builtins.open
    reads = []

    class BoundedRead:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def __getattr__(self, key):
            return getattr(self.stream, key)

        def read(self, size=-1):
            reads.append(size)
            assert 0 <= size <= 64
            return self.stream.read(size)

    monkeypatch.setattr(
        builtins, "open", lambda *a, **k: BoundedRead(original_open(*a, **k))
    )
    page = read_jsonl_page(path, cursor, limit=1, max_bytes=128, max_record_bytes=128)
    assert reads and all(0 <= size <= 64 for size in reads)
    assert page["reset"] and page["error"] == "invalid_cursor"
    assert page["coverage"] == "partial"
    assert page["records"] == [{"id": 0}]
    while not page["caught_up"]:
        page = read_jsonl_page(path, page["cursor"], limit=500)
    assert page["coverage"] == "partial"
    assert page["error"] == "cursor_coverage_incomplete"


def test_cursor_metadata_is_whitelisted_and_invalid_counts_cannot_shift_ids(tmp_path):
    from clawmetry.native_pages import read_jsonl_page

    path = tmp_path / "session.jsonl"
    path.write_text('{"id":0}\n{"id":1}\n')
    first = read_jsonl_page(path, limit=1)
    extra = dict(
        first["cursor"], arbitrary_payload={"prompt": "synthetic private content"}
    )
    next_page = read_jsonl_page(path, extra, limit=1)
    assert next_page["records"] == [{"id": 1}]
    assert "arbitrary_payload" not in next_page["cursor"]
    assert "synthetic private content" not in json.dumps(next_page["cursor"])
    cases = [
        ("generation", -1),
        ("record_index", True),
        ("source_errors", -1),
        ("offset", 2**64),
        ("record_index", 1.5),
        ("head_length", 65),
        ("base_ts", float("inf")),
        ("base_ts", 10**400),
        ("identity", [1, -1]),
        ("head", "x" * 64),
    ]
    for key, value in cases:
        page = read_jsonl_page(path, dict(first["cursor"], **{key: value}), limit=1)
        assert page["reset"] and page["error"] == "invalid_cursor", key
        assert page["records"] == [{"id": 0}], key
        assert page["cursor"]["record_index"] == 1, key
        assert page["coverage"] == "partial", key


def test_unsupported_cursor_equality_is_not_called_and_warning_has_no_input(
    tmp_path, caplog
):
    from clawmetry.native_pages import read_jsonl_page

    class UnsupportedCursor:
        def __eq__(self, other):
            raise AssertionError("synthetic-private-cursor-payload")

    path = tmp_path / "private-source-name.jsonl"
    path.write_text('{"id":0}\n')
    page = read_jsonl_page(path, UnsupportedCursor(), limit=1)
    assert page["reset"] and page["error"] == "invalid_cursor"
    assert page["records"] == [{"id": 0}]
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 1
    assert "invalid saved cursor" in warnings[0]
    assert "synthetic-private-cursor-payload" not in warnings[0]
    assert str(path) not in warnings[0]
