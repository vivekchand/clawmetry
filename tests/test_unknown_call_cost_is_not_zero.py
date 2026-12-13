"""An intercepted model call with no known price is stored as unknown, not $0.

SDK capture leaves ``cost_usd`` off a model-call event when no price is known
(an unknown model, a reply with no usage block, an OpenAI-compatible endpoint).
The store used to write that as ``0.0``, the snapshot slice sent ``0`` and the
Overview "Out-loop sources" card added it into a dollar total, so every reader
after the store saw "free" where the capture layer had said "unknown".

Record: unknown-call-cost-plan-claude.md (OBS-IMPL-030).
"""
import importlib
import json
import os
import shutil
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)
_APP_JS = os.path.join(_ROOT, "clawmetry", "static", "js", "app.js")


@pytest.fixture
def fresh_store(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(tmp_path / "events.duckdb"))
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_SECS", "0.05")
    monkeypatch.setenv("CLAWMETRY_LOCAL_FLUSH_BATCH", "1")
    sys.modules.pop("clawmetry.local_store", None)
    import clawmetry.local_store as ls
    importlib.reload(ls)
    ls.mark_writer_owner()
    store = ls.get_store()
    yield ls, store
    try:
        store.stop(flush=False)
    except Exception:
        pass


def _llm(ts, source, **extra):
    ev = {
        "type": "llm_call", "ts": ts, "provider": "openinfer", "host": "openinfer",
        "url": "https://platform.openinfer.io/v1/chat/completions?n=" + ts,
        "method": "post", "status_code": 200, "latency_ms": 12.0,
        "library": "requests", "source": source, "model": "gpt-4o-mini",
        "input_tokens": 1000, "output_tokens": 500,
    }
    ev.update(extra)
    return ev


def _rows(store):
    return {r["source"]: r for r in store.query_external_calls(limit=50)}


def test_a_call_with_no_price_is_stored_as_unknown(fresh_store):
    _ls, store = fresh_store
    store.ingest_external_call(
        _llm("2026-12-13T00:00:00Z", "no-price", endpoint_host="platform.openinfer.io"))
    row = _rows(store)["no-price"]
    assert row["cost_usd"] is None, "an unknown price must not be stored as 0.0"
    assert row["input_tokens"] == 1000 and row["output_tokens"] == 500
    assert row["endpoint_host"] == "platform.openinfer.io"


def test_a_known_price_and_a_real_zero_are_kept(fresh_store):
    _ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:00:01Z", "priced", cost_usd=0.0123))
    store.ingest_external_call(_llm("2026-12-13T00:00:02Z", "zero", cost_usd=0.0))
    rows = _rows(store)
    assert abs(rows["priced"]["cost_usd"] - 0.0123) < 1e-12
    assert rows["zero"]["cost_usd"] == 0.0
    assert rows["priced"]["endpoint_host"] in ("", None)


@pytest.mark.parametrize("bad", ["", "n/a", [], {"usd": 1}, float("nan"), float("inf"), True])
def test_a_cost_that_is_not_a_number_is_unknown_and_never_raises(fresh_store, bad):
    _ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:00:03Z", "odd", cost_usd=bad))
    assert _rows(store)["odd"]["cost_usd"] is None


def test_the_table_gains_the_column_on_a_store_that_predates_it(fresh_store):
    ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:00:04Z", "first"))
    store.stop(flush=True)
    importlib.reload(ls)
    ls.mark_writer_owner()
    again = ls.get_store()
    try:
        again.ingest_external_call(
            _llm("2026-12-13T00:00:05Z", "second", endpoint_host="gw.internal:8443"))
        rows = _rows(again)
        assert rows["second"]["endpoint_host"] == "gw.internal:8443"
        assert rows["first"]["cost_usd"] is None
    finally:
        again.stop(flush=False)


def test_the_snapshot_slice_sends_unknown_as_null(fresh_store, monkeypatch):
    ls, store = fresh_store
    store.ingest_external_call(
        _llm("2026-12-13T00:00:06Z", "no-price", endpoint_host="platform.openinfer.io"))
    store.ingest_external_call(_llm("2026-12-13T00:00:07Z", "priced", cost_usd=0.5))
    import clawmetry.sync as sync
    monkeypatch.setattr(ls, "get_store", lambda *a, **k: store)
    out = {r["source"]: r for r in sync._build_external_calls()}
    assert out["no-price"]["cost_usd"] is None
    assert out["no-price"]["endpoint_host"] == "platform.openinfer.io"
    assert out["priced"]["cost_usd"] == 0.5
    json.dumps(list(out.values()))


def test_from_a_real_captured_event_to_the_read_api_row(fresh_store, tmp_path, monkeypatch):
    """The whole lane: the event SDK capture builds for an OpenAI-compatible
    endpoint, written as the interceptor writes it, tailed as the daemon tails
    it, read back as the read API reads it."""
    _ls, store = fresh_store
    import clawmetry.interceptor as interceptor
    import clawmetry.sync as sync
    from pathlib import Path
    monkeypatch.delenv("CLAWMETRY_INTERCEPT_LLM_HOSTS", raising=False)
    unpriced = interceptor._build_event(
        interceptor._detect_provider("https://platform.openinfer.io/v1/chat/completions"),
        "https://platform.openinfer.io/v1/chat/completions", "gpt-4o-mini", 1000, 500,
        20.0, 200, "requests")
    priced = interceptor._build_event(
        interceptor._detect_provider("https://api.openai.com/v1/chat/completions"),
        "https://api.openai.com/v1/chat/completions", "gpt-4o-mini", 1000, 500,
        21.0, 200, "requests")
    assert "cost_usd" not in unpriced and priced["cost_usd"] > 0
    unpriced["source"], priced["source"] = "compat", "vendor"
    priced["ts"] = unpriced["ts"][:-1] + "9"  # the row id includes ts
    log = tmp_path / "intercepted.jsonl"
    log.write_text(json.dumps(unpriced) + "\n" + json.dumps(priced) + "\n", encoding="utf-8")
    assert sync._tail_intercepted_file(Path(log), "k", {}, store, "node-1") == 2
    rows = _rows(store)
    assert rows["compat"]["cost_usd"] is None
    assert rows["compat"]["endpoint_host"] == "platform.openinfer.io"
    assert rows["compat"]["host"] == "openinfer"
    assert rows["vendor"]["cost_usd"] == priced["cost_usd"]


def _groups(rows):
    """Run the shipped aggregation in Node against these rows."""
    src = open(_APP_JS, encoding="utf-8").read()
    start = src.index("function _cmOutLoopGroups(")
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            body = src[start:i + 1]
            break
    script = body + "\nprocess.stdout.write(JSON.stringify(_cmOutLoopGroups(%s)));" % json.dumps(rows)
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


@needs_node
def test_the_card_counts_calls_with_no_price_and_keeps_them_out_of_the_total():
    rows = [
        {"source": "mixed", "cost_usd": 0.25, "model": "gpt-4o", "input_tokens": 10, "output_tokens": 5},
        {"source": "mixed", "cost_usd": None, "model": "gpt-4o-mini", "input_tokens": 1000, "output_tokens": 500},
        {"source": "gateway-only", "cost_usd": None, "model": "llama-3", "input_tokens": 7, "output_tokens": 0},
        {"source": "free-tier", "cost_usd": 0, "model": "gemini-flash", "input_tokens": 3, "output_tokens": 1},
        # a plain external call: no model, no tokens. Never an unpriced model call.
        {"source": "mixed", "cost_usd": None, "host": "api.stripe.com", "status_code": 200},
        {"cost_usd": None, "model": "untagged"},
    ]
    g = _groups(rows)
    assert g["by"]["mixed"]["cost"] == 0.25
    assert g["by"]["mixed"]["unpriced"] == 1
    assert g["by"]["mixed"]["calls"] == 3
    assert g["by"]["gateway-only"]["unpriced"] == 1 and g["by"]["gateway-only"]["cost"] == 0
    assert g["by"]["free-tier"]["unpriced"] == 0, "an explicit zero is a price"
    assert g["fleetCost"] == 0.25 and g["fleetUnpriced"] == 2
    assert g["keys"][0] == "mixed"
    assert "untagged" not in json.dumps(g["keys"])


@needs_node
def test_rows_stored_before_this_change_still_add_up():
    g = _groups([{"source": "old", "cost_usd": 0.1, "model": "m", "input_tokens": 1},
                 {"source": "old", "cost_usd": "0.2", "model": "m", "input_tokens": 1}])
    assert abs(g["by"]["old"]["cost"] - 0.3) < 1e-9 and g["fleetUnpriced"] == 0


def test_the_card_says_when_calls_are_not_priced():
    src = open(_APP_JS, encoding="utf-8").read()
    card = src[src.index("function _renderOutLoopSources("):]
    card = card[:card.index("\n}\n") + 3]
    assert "_cmOutLoopGroups(" in card, "the card must use the tested aggregation"
    assert "not priced" in card
    assert "g.unpriced" in card and "fleetUnpriced" in card
