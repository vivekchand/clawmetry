"""routes/dives.py — ClawMetry Dives: NL-to-SQL-to-chart over the local DuckDB store.

Sub-issue https://github.com/vivekchand/clawmetry/issues/1002 (DIVES-3).

Depends on:
  clawmetry/dives_sql_safety.py  — SQL allowlist validator      (DIVES-1, done)
  clawmetry/dives_prompt.py      — LLM prompt builder           (DIVES-2, done)
  clawmetry/local_store.py       — raw_select_safe, dives_table_columns

Auth: same zero-config strategy as Advisor —
  1. ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / CLAUDE_API_KEY env var
  2. claude CLI (OAuth) via _call_via_claude_cli
  3. 412 with setup hint when neither is available

Storage: ~/.clawmetry/dives/<slug>.json — one JSON file per saved Dive.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time

from flask import Blueprint, jsonify, request

bp_dives = Blueprint("dives", __name__)

_MAX_QUESTION_LEN = 1_000
_MAX_NAME_LEN = 200
_QUERY_TIMEOUT_SEC = 30
_MAX_HISTORY_ENTRIES = 200
_HISTORY_CONTEXT_TURNS = 3


# ── Storage helpers ────────────────────────────────────────────────────────────


def _dives_dir() -> str:
    d = os.path.expanduser("~/.clawmetry/dives")
    os.makedirs(d, exist_ok=True)
    return d


def _history_path() -> str:
    return os.path.join(_dives_dir(), "_history.json")


def _write_json_atomic(path: str, payload) -> None:
    """Write UTF-8 JSON to a sibling temp file and atomically replace *path*."""
    parent = os.path.dirname(path) or "."
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=".tmp-",
            suffix=".json",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            json.dump(payload, tmp)
            tmp.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _json_object_body() -> tuple[dict | None, tuple | None]:
    """Return ``(payload, None)`` for a JSON object body or missing body, else ``(None, 400 response)``."""
    raw = request.get_json(silent=True)
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, (jsonify({"error": "Request body must be a JSON object."}), 400)
    return raw, None


def _valid_history_turns(items) -> list[dict]:
    """Keep only dict turns with non-empty string question and sql."""
    if not isinstance(items, list):
        return []
    valid = [
        t for t in items
        if isinstance(t, dict)
        and isinstance(t.get("question"), str) and t["question"].strip()
        and isinstance(t.get("sql"), str) and t["sql"].strip()
    ]
    return valid[-_HISTORY_CONTEXT_TURNS:]


def _read_history() -> list:
    path = _history_path()
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _append_history(entry: dict) -> None:
    history = _read_history()
    history.append(entry)
    if len(history) > _MAX_HISTORY_ENTRIES:
        history = history[-_MAX_HISTORY_ENTRIES:]
    try:
        _write_json_atomic(_history_path(), history)
    except OSError:
        pass


def _safe_slug(raw: str) -> str:
    """Sanitise a slug — alphanumeric + hyphens only, prevents path traversal."""
    return re.sub(r"[^a-z0-9\-]", "", raw.lower())[:80]


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:60] or "dive"


def _unique_slug(name: str) -> str:
    base = _slugify(name)
    d = _dives_dir()
    slug, n = base, 1
    while os.path.exists(os.path.join(d, slug + ".json")):
        n += 1
        slug = f"{base}-{n}"
    return slug


def _read_dive(slug: str) -> dict | None:
    safe = _safe_slug(slug) if isinstance(slug, str) else ""
    if not safe:
        return None
    path = os.path.join(_dives_dir(), safe + ".json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _list_dives() -> list[dict]:
    d = _dives_dir()
    out = []
    for fname in sorted(os.listdir(d)):
        if fname.startswith(("_", ".")) or not fname.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fname), encoding="utf-8") as f:
                obj = json.load(f)
            if not isinstance(obj, dict):
                continue
            cs = obj.get("chart_spec")
            out.append({
                "slug":       fname[:-5],
                "name":       obj.get("name", ""),
                "question":   obj.get("question", ""),
                "saved_at":   obj.get("saved_at"),
                "chart_type": cs.get("chart_type") if isinstance(cs, dict) else None,
            })
        except Exception:
            pass
    return out


# ── LLM dispatch ──────────────────────────────────────────────────────────────


def _call_llm_for_sql(question: str, store, history: list | None = None) -> dict:
    """Return the LLM-generated {sql, chart_type, x, y, title, description} spec."""
    from routes.advisor import (
        _load_anthropic_auth,
        _call_anthropic_api,
        _call_via_claude_cli,
    )
    from clawmetry.dives_prompt import build_dives_prompt
    from clawmetry.english import explanation_or_fallback

    mode, credential = _load_anthropic_auth()
    if not credential:
        raise ValueError(
            "no_auth: No Anthropic credential. "
            "Export ANTHROPIC_API_KEY or run `claude` CLI to set up OAuth."
        )

    msgs = build_dives_prompt(question, store, history=history)

    if mode == "claude_cli":
        raw = _call_via_claude_cli(
            credential,
            msgs["user"],
            system=msgs["system"],
            timeout=_QUERY_TIMEOUT_SEC,
        )
    else:
        raw = _call_anthropic_api(
            credential,
            msgs["user"],
            system=msgs["system"],
            max_tokens=512,
            timeout=_QUERY_TIMEOUT_SEC,
        )

    if not isinstance(raw, dict):
        raise ValueError("upstream_error: LLM returned invalid response")

    if raw.get("_error"):
        err_body = str(raw.get("body") or "")[:200]
        raise ValueError(f"upstream_error: {err_body}")

    raw_content = raw.get("content")
    content_blocks = raw_content if isinstance(raw_content, list) else []
    text = "".join(
        b.get("text", "")
        for b in content_blocks
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ).strip()

    # Strip optional markdown fences the model sometimes adds.
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```\s*$", "", text)

    try:
        spec = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"parse_error: LLM returned non-JSON ({e})")

    if not isinstance(spec, dict):
        raise ValueError("parse_error: LLM response must be a JSON object")

    for key in ("sql", "chart_type", "title"):
        val = spec.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"incomplete_response: LLM response missing '{key}'")
    for key in ("x", "y"):
        val = spec.get(key)
        if isinstance(val, str):
            if not val.strip():
                raise ValueError(f"incomplete_response: LLM response missing '{key}'")
        elif not val:
            raise ValueError(f"incomplete_response: LLM response missing '{key}'")

    spec["sql"] = spec["sql"].strip()
    spec["chart_type"] = spec["chart_type"].strip()
    spec["title"] = explanation_or_fallback(spec["title"], "chart_title", max_chars=200, max_sentences=1)
    if "description" in spec:
        spec["description"] = explanation_or_fallback(
            spec["description"], "chart_description", max_chars=1000, max_sentences=3,
        )
    return spec


# ── Store + SQL execution ──────────────────────────────────────────────────────


def _get_store():
    from clawmetry import local_store
    return local_store.get_store(read_only=True)


def _execute(sql: str, store) -> tuple[list[dict], str | None]:
    """Validate then run *sql*. Returns (rows, error_or_None)."""
    if not isinstance(sql, str) or not sql.strip():
        return [], "Empty SQL query."
    from clawmetry.dives_sql_safety import validate_sql
    ok, reason = validate_sql(sql)
    if not ok:
        return [], reason
    try:
        rows = store.raw_select_safe(sql=sql)
    except Exception as e:
        return [], str(e)[:200]
    if not isinstance(rows, list):
        return [], "Store returned an invalid query result."
    return rows, None


# ── Endpoints ──────────────────────────────────────────────────────────────────


@bp_dives.route("/api/dives/history")
def api_dives_history():
    """GET → {history: [{ts, question, sql, chart_spec}]} most-recent-first."""
    try:
        limit = max(1, min(200, int(request.args.get("limit", "50"))))
    except (TypeError, ValueError):
        limit = 50
    history = _read_history()
    recent = list(reversed(history[-limit:]))
    return jsonify({"history": recent})


@bp_dives.route("/api/dives/query", methods=["POST"])
def api_dives_query():
    """POST {question, history?} → {sql, chart_spec, rows, ms, error?}"""
    payload, err_resp = _json_object_body()
    if err_resp is not None:
        return err_resp
    raw_question = payload.get("question")
    question = raw_question.strip() if isinstance(raw_question, str) else ""
    if not question:
        return jsonify({"error": "Provide a non-empty 'question' field."}), 400
    if len(question) > _MAX_QUESTION_LEN:
        return jsonify({"error": f"Question too long (max {_MAX_QUESTION_LEN} chars)."}), 400

    try:
        store = _get_store()
    except Exception:
        # Cold/cloud fall-through: there's no local DuckDB to query here (the
        # cloud container has no ~/.clawmetry, and a keyless browser hasn't
        # rerouted through the cm-cloud-dives relay yet). Return a clean,
        # graceful message instead of leaking the raw DuckDB IO error — the
        # frontend renders `error` verbatim in its result box. When the cloud
        # interceptor IS active it reroutes POST /api/dives/query to the
        # heartbeat relay and this handler is never reached. (#2124)
        return jsonify({
            "error": "Dives runs SQL against your local data store, which isn't "
                     "reachable from here. Open your local dashboard at "
                     "http://localhost:8900 to run Dives — your raw event data "
                     "stays on your machine.",
        }), 200

    # Client may pass explicit history; fall back to last N turns from disk.
    client_history = payload.get("history")
    if isinstance(client_history, list):
        ctx_history = _valid_history_turns(client_history)
    else:
        ctx_history = _valid_history_turns(_read_history())

    t0 = time.monotonic()
    try:
        spec = _call_llm_for_sql(question, store, history=ctx_history or None)
    except ValueError as e:
        msg = str(e)
        if msg.startswith("no_auth"):
            return jsonify({"error": "no_auth", "message": msg[8:].strip()}), 412
        return jsonify({"error": "upstream_error", "detail": msg}), 502

    sql = spec["sql"]
    rows, sql_error = _execute(sql, store)
    ms = int((time.monotonic() - t0) * 1000)

    try:
        from routes.local_query import local_store_via_daemon
        local_store_via_daemon(
            "ingest_dive_run",
            question=question,
            sql=sql,
            chart_type=spec.get("chart_type", ""),
            row_count=len(rows),
            latency_ms=ms,
            had_error=bool(sql_error),
        )
    except Exception:
        pass

    chart_spec = {
        "chart_type":  spec.get("chart_type", "table"),
        "x":           spec.get("x"),
        "y":           spec.get("y"),
        "title":       spec.get("title", question[:60]),
        "description": spec.get("description", ""),
    }
    body: dict = {"sql": sql, "chart_spec": chart_spec, "rows": rows, "ms": ms}
    if sql_error:
        body["error"] = sql_error

    # Persist to history only on non-error queries so history stays meaningful.
    if not sql_error:
        _append_history({
            "ts":         time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "question":   question,
            "sql":        sql,
            "chart_spec": chart_spec,
        })

    return jsonify(body)


@bp_dives.route("/api/dives/save", methods=["POST"])
def api_dives_save():
    """POST {question, sql, chart_spec, name} → {slug}"""
    payload, err_resp = _json_object_body()
    if err_resp is not None:
        return err_resp
    raw_question = payload.get("question")
    raw_sql = payload.get("sql")
    raw_name = payload.get("name")
    raw_chart_spec = payload.get("chart_spec")

    question = raw_question.strip() if isinstance(raw_question, str) else ""
    sql = raw_sql.strip() if isinstance(raw_sql, str) else ""
    if raw_name is None:
        name = question[:60].strip()
    elif isinstance(raw_name, str):
        name = raw_name.strip() or question[:60].strip()
    else:
        return jsonify({"error": "Provide 'question', 'sql', and 'name'."}), 400

    if raw_chart_spec is None:
        chart_spec = {}
    elif isinstance(raw_chart_spec, dict):
        chart_spec = raw_chart_spec
    else:
        return jsonify({"error": "Field 'chart_spec' must be a JSON object."}), 400

    if not question or not sql or not name:
        return jsonify({"error": "Provide 'question', 'sql', and 'name'."}), 400
    if len(name) > _MAX_NAME_LEN:
        return jsonify({"error": f"Name too long (max {_MAX_NAME_LEN} chars)."}), 400

    from clawmetry.dives_sql_safety import validate_sql
    ok, reason = validate_sql(sql)
    if not ok:
        return jsonify({"error": f"SQL rejected: {reason}"}), 400

    slug = _unique_slug(name)
    record = {
        "slug":       slug,
        "name":       name,
        "question":   question,
        "sql":        sql,
        "chart_spec": chart_spec,
        "saved_at":   time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        path = os.path.join(_dives_dir(), slug + ".json")
        _write_json_atomic(path, record)
    except OSError as e:
        return jsonify({"error": f"Save failed: {e}"}), 500
    return jsonify({"slug": slug}), 201


@bp_dives.route("/api/dives")
def api_dives_list():
    """GET → {dives: [{slug, name, question, saved_at, chart_type}]}"""
    return jsonify({"dives": _list_dives()})


# ── Suggested-questions gallery (DIVES-5) ─────────────────────────────────────

#: Curated starter questions for the Dives UI gallery.  Each entry has
#: ``question`` (display text), ``chart_type`` (Chart.js type) and
#: ``category`` (for UI grouping).  Distinct from
#: ``clawmetry.dives_prompt.SUGGESTED_QUESTIONS``, which carries pre-validated
#: SQL answer objects for the LLM prompt builder.  The test suite pins the
#: count — update ``_EXPECTED_COUNT`` in ``tests/test_dives_questions.py``
#: whenever you add or remove entries.
DIVES_GALLERY_QUESTIONS: tuple[dict, ...] = (
    # ── Cost & spend ──────────────────────────────────────────────────────────
    {"question": "Show total cost per agent runtime over the last 7 days",
     "chart_type": "bar", "category": "cost"},
    {"question": "What is my total LLM spend per day for the past 30 days?",
     "chart_type": "line", "category": "cost"},
    {"question": "Which sessions cost the most? Show the top 10 by total cost.",
     "chart_type": "bar", "category": "cost"},
    {"question": "What fraction of my total spend goes to each LLM model?",
     "chart_type": "pie", "category": "cost"},
    # ── Usage & activity ──────────────────────────────────────────────────────
    {"question": "How many sessions have I started per day this month?",
     "chart_type": "line", "category": "activity"},
    {"question": "Show me total token consumption per agent runtime",
     "chart_type": "bar", "category": "activity"},
    {"question": "What are the most common event types across all agents?",
     "chart_type": "pie", "category": "activity"},
    {"question": "How many events were recorded per hour today?",
     "chart_type": "bar", "category": "activity"},
    # ── Sessions ──────────────────────────────────────────────────────────────
    {"question": "Show average message count per session, grouped by agent runtime",
     "chart_type": "bar", "category": "sessions"},
    {"question": "How many sub-agents were spawned per session this week?",
     "chart_type": "bar", "category": "sessions"},
    # ── Crons & ops ───────────────────────────────────────────────────────────
    {"question": "How many cron jobs are registered per agent runtime?",
     "chart_type": "pie", "category": "crons"},
    {"question": "Show daily cron run counts over the last 14 days",
     "chart_type": "line", "category": "crons"},
    # ── System health ─────────────────────────────────────────────────────────
    {"question": "Plot memory usage percentage over the last 24 hours",
     "chart_type": "line", "category": "system"},
    {"question": "Show CPU usage trend from system snapshots this week",
     "chart_type": "line", "category": "system"},
    # ── Memory & context ──────────────────────────────────────────────────────
    {"question": "How many memory blobs are stored per agent runtime?",
     "chart_type": "bar", "category": "memory"},
)


@bp_dives.route("/api/dives/questions")
def api_dives_questions():
    """GET → {questions: [{question, chart_type, category}, ...]}"""
    return jsonify({"questions": [dict(q) for q in DIVES_GALLERY_QUESTIONS]})


@bp_dives.route("/api/dives/<slug>")
def api_dives_get(slug: str):
    """GET → dive record + re-run rows against live data."""
    record = _read_dive(slug)
    if record is None:
        return jsonify({"error": "Not found."}), 404

    raw_sql = record.get("sql")
    sql = raw_sql.strip() if isinstance(raw_sql, str) else ""
    rows: list[dict] = []
    run_error: str | None = None
    if sql:
        try:
            store = _get_store()
            rows, run_error = _execute(sql, store)
        except Exception as e:
            run_error = str(e)[:200]

    body = dict(record)
    body["rows"] = rows
    if run_error:
        body["run_error"] = run_error
    return jsonify(body)


@bp_dives.route("/api/dives/<slug>", methods=["DELETE"])
def api_dives_delete(slug: str):
    """DELETE → {deleted: slug}"""
    safe = _safe_slug(slug) if isinstance(slug, str) else ""
    if not safe:
        return jsonify({"error": "Not found."}), 404
    path = os.path.join(_dives_dir(), safe + ".json")
    if not os.path.isfile(path):
        return jsonify({"error": "Not found."}), 404
    try:
        os.remove(path)
    except OSError as e:
        return jsonify({"error": f"Delete failed: {e}"}), 500
    return jsonify({"deleted": safe})
