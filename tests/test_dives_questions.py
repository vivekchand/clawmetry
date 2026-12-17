"""Tests for DIVES-5: suggested-questions gallery (routes.dives.DIVES_GALLERY_QUESTIONS).

Regression guards:
- Fixed schema per entry (question, chart_type, category).
- No duplicate question text.
- All chart_type values are known Chart.js types.
- All category values are in the allowed set.
- Entry count pinned — new entries require an intentional bump here.

Sub-issue: https://github.com/vivekchand/clawmetry/issues/1003
Closes: part of https://github.com/vivekchand/clawmetry/issues/999
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# routes/dives.py imports Flask at module level; mock it so this test runs
# even when Flask is not installed (pure data validation, no HTTP needed).
# Only when it is genuinely missing: the old ``"flask" not in sys.modules``
# test also fired when Flask was installed but not yet imported, and the mock
# then leaked into every later test module in the same process (a later
# ``from flask import Flask`` got a MagicMock app whose test client answers
# nothing).
try:
    import flask  # noqa: F401
except ImportError:
    _flask_mock = MagicMock()
    sys.modules["flask"] = _flask_mock
    sys.modules["flask"].Blueprint = MagicMock(return_value=MagicMock())
    sys.modules["flask"].jsonify = MagicMock()
    sys.modules["flask"].request = MagicMock()

from clawmetry.dives_prompt import SUPPORTED_CHART_TYPES  # noqa: E402
from routes.dives import DIVES_GALLERY_QUESTIONS as SUGGESTED_QUESTIONS  # noqa: E402

_KNOWN_CHART_TYPES = frozenset(SUPPORTED_CHART_TYPES)
_KNOWN_CATEGORIES = frozenset({"cost", "activity", "sessions", "crons", "system", "memory"})

# One-way ratchet — update intentionally when adding or removing entries.
_EXPECTED_COUNT = 15


# ---------------------------------------------------------------------------
# Whole-list invariants
# ---------------------------------------------------------------------------


def test_non_empty():
    assert len(SUGGESTED_QUESTIONS) > 0


def test_count_pinned():
    assert len(SUGGESTED_QUESTIONS) == _EXPECTED_COUNT, (
        f"SUGGESTED_QUESTIONS has {len(SUGGESTED_QUESTIONS)} entries, expected "
        f"{_EXPECTED_COUNT}. Update _EXPECTED_COUNT in this file if intentional."
    )


def test_no_duplicate_question_text():
    texts = [q["question"] for q in SUGGESTED_QUESTIONS]
    assert len(texts) == len(set(texts)), "Duplicate question text found"


def test_multiple_chart_types_present():
    types = {q["chart_type"] for q in SUGGESTED_QUESTIONS}
    assert len(types) >= 2, "Gallery should use at least two chart types"


def test_cost_and_activity_categories_present():
    cats = {q["category"] for q in SUGGESTED_QUESTIONS}
    assert "cost" in cats, "No cost-category questions in gallery"
    assert "activity" in cats, "No activity-category questions in gallery"


# ---------------------------------------------------------------------------
# Per-entry invariants (parametrised so failures name the offending entry)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry,idx", [(q, i) for i, q in enumerate(SUGGESTED_QUESTIONS)])
def test_entry_is_dict(entry, idx):
    assert isinstance(entry, dict), f"Entry {idx} is not a dict"


@pytest.mark.parametrize("entry,idx", [(q, i) for i, q in enumerate(SUGGESTED_QUESTIONS)])
def test_entry_has_question(entry, idx):
    assert "question" in entry, f"Entry {idx} missing 'question'"
    assert isinstance(entry["question"], str) and entry["question"].strip(), (
        f"Entry {idx}: 'question' must be a non-empty string"
    )


@pytest.mark.parametrize("entry,idx", [(q, i) for i, q in enumerate(SUGGESTED_QUESTIONS)])
def test_entry_question_min_length(entry, idx):
    assert len(entry["question"].strip()) >= 10, (
        f"Entry {idx} question too short: {entry['question']!r}"
    )


@pytest.mark.parametrize("entry,idx", [(q, i) for i, q in enumerate(SUGGESTED_QUESTIONS)])
def test_entry_chart_type_valid(entry, idx):
    assert "chart_type" in entry, f"Entry {idx} missing 'chart_type'"
    assert entry["chart_type"] in _KNOWN_CHART_TYPES, (
        f"Entry {idx} unknown chart_type {entry['chart_type']!r}; "
        f"valid: {sorted(_KNOWN_CHART_TYPES)}"
    )


@pytest.mark.parametrize("entry,idx", [(q, i) for i, q in enumerate(SUGGESTED_QUESTIONS)])
def test_entry_category_valid(entry, idx):
    assert "category" in entry, f"Entry {idx} missing 'category'"
    assert entry["category"] in _KNOWN_CATEGORIES, (
        f"Entry {idx} unknown category {entry['category']!r}; "
        f"valid: {sorted(_KNOWN_CATEGORIES)}"
    )


# Route and persistence regression guards (routes/dives.py)


def _dives_client(monkeypatch, tmp_path):
    import flask as _flask
    if not isinstance(getattr(_flask, "Flask", None), type):
        pytest.skip("Flask not installed")
    import routes.dives as rd

    dives_dir = tmp_path / "dives"
    dives_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rd, "_dives_dir", lambda: str(dives_dir))
    app = _flask.Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(rd.bp_dives)
    return app.test_client(), rd, dives_dir


def test_dives_query_and_save_reject_non_dict_payloads_and_non_string_fields(monkeypatch, tmp_path):
    client, _rd, _dives_dir = _dives_client(monkeypatch, tmp_path)

    r_list_q = client.post("/api/dives/query", json=[1, 2])
    assert r_list_q.status_code == 400
    r_int_q = client.post("/api/dives/query", json={"question": 123})
    assert r_int_q.status_code == 400

    r_list_s = client.post("/api/dives/save", json=[1, 2])
    assert r_list_s.status_code == 400
    r_int_s = client.post("/api/dives/save", json={"question": 123, "sql": "SELECT 1", "name": "ok"})
    assert r_int_s.status_code == 400
    r_int_name = client.post("/api/dives/save", json={"question": "q", "sql": "SELECT 1", "name": 99})
    assert r_int_name.status_code == 400
    r_bad_spec = client.post(
        "/api/dives/save",
        json={"question": "Daily cost", "sql": "SELECT 1", "name": "Daily", "chart_spec": "bad"},
    )
    assert r_bad_spec.status_code == 400


def test_dives_query_filters_malformed_history_and_guards_non_list_store_rows(monkeypatch, tmp_path):
    client, rd, _dives_dir = _dives_client(monkeypatch, tmp_path)
    seen_history = []

    class _FakeStore:
        def __init__(self, result):
            self._result = result

        def dives_table_columns(self, table):
            return [{"name": "cost_usd", "ctype": "DOUBLE"}]

        def raw_select_safe(self, sql):
            return self._result

    def fake_llm(question, store, history=None):
        seen_history.append(history)
        from clawmetry.dives_prompt import build_dives_prompt
        build_dives_prompt(question, store, history=history)
        return {
            "sql": "SELECT 1 AS total",
            "chart_type": "number",
            "x": "total",
            "y": "total",
            "title": "Total sessions",
            "description": "Total recorded sessions.",
        }

    monkeypatch.setattr(rd, "_call_llm_for_sql", fake_llm)
    monkeypatch.setattr(rd, "_get_store", lambda: _FakeStore([{"total": 5}]))

    r_ok = client.post(
        "/api/dives/query",
        json={
            "question": "Show total sessions",
            "history": [
                "not-a-dict",
                {"question": 123, "sql": "SELECT 1"},
                {"question": "Prior question", "sql": "SELECT 1"},
            ],
        },
    )
    assert r_ok.status_code == 200
    assert seen_history[-1] == [{"question": "Prior question", "sql": "SELECT 1"}]
    assert len(rd._read_history()) == 1

    monkeypatch.setattr(rd, "_get_store", lambda: _FakeStore({"error": "store busy"}))
    r_bad_rows = client.post("/api/dives/query", json={"question": "Show total sessions again"})
    assert r_bad_rows.status_code == 200
    body = r_bad_rows.get_json()
    assert body["rows"] == []
    assert body.get("error")
    assert len(rd._read_history()) == 1


def test_dives_call_llm_guards_malformed_responses_uppercase_fence_and_blank_sql(monkeypatch, tmp_path):
    _client, rd, _dives_dir = _dives_client(monkeypatch, tmp_path)
    import routes.advisor as adv

    monkeypatch.setattr(adv, "_load_anthropic_auth", lambda: ("api_key", "sk-test"))

    monkeypatch.setattr(adv, "_call_anthropic_api", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="^upstream_error:"):
        rd._call_llm_for_sql("Show cost", store=None)

    monkeypatch.setattr(adv, "_call_anthropic_api", lambda *a, **kw: {"_error": True, "body": None})
    with pytest.raises(ValueError, match="^upstream_error:"):
        rd._call_llm_for_sql("Show cost", store=None)

    monkeypatch.setattr(
        adv,
        "_call_anthropic_api",
        lambda *a, **kw: {
            "content": [{
                "type": "text",
                "text": '```JSON\n{"sql": " SELECT 1 AS n ", "chart_type": "bar", "x": "n", "y": "n", "title": "Session count"}\n```',
            }]
        },
    )
    spec = rd._call_llm_for_sql("Show cost", store=None)
    assert spec["sql"] == "SELECT 1 AS n"
    assert spec["chart_type"] == "bar"

    monkeypatch.setattr(
        adv,
        "_call_anthropic_api",
        lambda *a, **kw: {
            "content": [{
                "type": "text",
                "text": '{"sql": "   ", "chart_type": "bar", "x": "a", "y": "b", "title": "Cost"}',
            }]
        },
    )
    with pytest.raises(ValueError, match="^incomplete_response:"):
        rd._call_llm_for_sql("Show cost", store=None)


def test_dives_list_read_get_delete_guard_empty_slug_history_and_corrupt_files(monkeypatch, tmp_path):
    client, _rd, dives_dir = _dives_client(monkeypatch, tmp_path)

    (dives_dir / ".json").write_text('{"name": "hidden-dot"}', encoding="utf-8")
    (dives_dir / "_history.json").write_text('[{"question": "q", "sql": "SELECT 1"}]', encoding="utf-8")
    (dives_dir / ".tmp-orphan.json").write_text('{"name": "tmp"}', encoding="utf-8")
    (dives_dir / "corrupt-list.json").write_text("[1, 2, 3]", encoding="utf-8")
    (dives_dir / "bad-spec.json").write_text(
        '{"slug": "bad-spec", "name": "Recovered", "question": "q", "sql": 123, "chart_spec": "bad"}',
        encoding="utf-8",
    )

    r_list = client.get("/api/dives")
    assert r_list.status_code == 200
    dives = r_list.get_json()["dives"]
    assert [d["slug"] for d in dives] == ["bad-spec"]
    assert dives[0]["chart_type"] is None

    assert client.get("/api/dives/!!!").status_code == 404
    assert client.delete("/api/dives/!!!").status_code == 404
    assert (dives_dir / ".json").is_file()

    assert client.get("/api/dives/corrupt-list").status_code == 404

    r_get = client.get("/api/dives/bad-spec")
    assert r_get.status_code == 200
    assert r_get.get_json()["rows"] == []


def test_dives_save_and_history_roundtrip_utf8_and_atomic_write(monkeypatch, tmp_path):
    client, rd, dives_dir = _dives_client(monkeypatch, tmp_path)

    r_save = client.post(
        "/api/dives/save",
        json={
            "question": "Show Café spend in € for 日本語 sessions",
            "sql": "SELECT 1 AS cost",
            "name": "Café € Spend",
            "chart_spec": {"chart_type": "bar", "x": "day", "y": "cost"},
        },
    )
    assert r_save.status_code == 201
    slug = r_save.get_json()["slug"]
    assert not any(p.name.startswith(".tmp-") for p in dives_dir.iterdir())

    monkeypatch.setattr(rd, "_get_store", lambda: type("S", (), {"raw_select_safe": lambda self, sql: [{"cost": 1}]})())
    r_get = client.get(f"/api/dives/{slug}")
    assert r_get.status_code == 200
    assert r_get.get_json()["name"] == "Café € Spend"

    (dives_dir / "_history.json").write_text('["bad", {"question": "Café €", "sql": "SELECT 1"}]', encoding="utf-8")
    r_hist = client.get("/api/dives/history")
    assert r_hist.status_code == 200
    assert r_hist.get_json()["history"] == [{"question": "Café €", "sql": "SELECT 1"}]
