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


def test_a_numeric_string_from_another_writer_is_a_price(fresh_store):
    _ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:00:08Z", "text", cost_usd="0.0123"))
    assert abs(_rows(store)["text"]["cost_usd"] - 0.0123) < 1e-12


@pytest.mark.parametrize("bad", ["", "n/a", [], {"usd": 1}, float("nan"), float("inf"),
                                 float("-inf"), "inf", "nan", True, 10 ** 400])
def test_a_cost_that_is_not_a_finite_number_is_unknown(fresh_store, bad):
    _ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:00:03Z", "odd", cost_usd=bad))
    assert _rows(store)["odd"]["cost_usd"] is None


def test_a_store_written_before_these_columns_existed_still_opens(tmp_path, monkeypatch):
    """A database whose table has the released 14 columns and a 0.0 row."""
    import duckdb
    path = tmp_path / "old.duckdb"
    con = duckdb.connect(str(path))
    con.execute("""CREATE TABLE external_api_calls (
        id VARCHAR PRIMARY KEY, node_id VARCHAR, ts VARCHAR NOT NULL, host VARCHAR,
        url VARCHAR, method VARCHAR, status_code INTEGER, latency_ms DOUBLE,
        library VARCHAR, source VARCHAR, cost_usd DOUBLE, input_tokens INTEGER,
        output_tokens INTEGER, model VARCHAR)""")
    con.execute("INSERT INTO external_api_calls VALUES ('old1','n','2026-12-01T00:00:00Z',"
                "'openai','u','POST',200,1.0,'requests','old',0.0,5,5,'m')")
    con.close()
    monkeypatch.setenv("CLAWMETRY_LOCAL_STORE_PATH", str(path))
    sys.modules.pop("clawmetry.local_store", None)
    import clawmetry.local_store as ls
    importlib.reload(ls)
    ls.mark_writer_owner()
    store = ls.get_store()
    try:
        store.ingest_external_call(
            _llm("2026-12-13T00:00:05Z", "new", endpoint_host="gw.internal:8443"))
        rows = _rows(store)
        assert rows["old"]["cost_usd"] == 0.0, "an old row is left as it was written"
        assert rows["old"]["endpoint_host"] == "" and rows["old"]["kind"] == ""
        assert rows["new"]["cost_usd"] is None
        assert rows["new"]["endpoint_host"] == "gw.internal:8443"
        assert rows["new"]["kind"] == "llm_call"
    finally:
        store.stop(flush=False)


def test_the_row_says_what_kind_of_call_it_was(fresh_store):
    _ls, store = fresh_store
    store.ingest_external_call(_llm("2026-12-13T00:01:00Z", "direct"))
    store.ingest_external_call(_llm("2026-12-13T00:01:01Z", "proxied", via_gateway="litellm"))
    store.ingest_external_call({
        "type": "external_api_call", "ts": "2026-12-13T00:01:02Z", "source": "plain",
        "url": "https://api.stripe.com/v1/charges", "host": "api.stripe.com",
        "method": "post", "status_code": 200, "latency_ms": 3.0, "library": "requests"})
    rows = _rows(store)
    assert rows["direct"]["kind"] == "llm_call"
    assert rows["proxied"]["kind"] == "gateway_llm_call"
    assert rows["plain"]["kind"] == "external_api_call"
    assert rows["plain"]["cost_usd"] is None and rows["plain"]["endpoint_host"] == ""


def test_a_session_scoped_read_keeps_unknown_and_the_endpoint(fresh_store):
    _ls, store = fresh_store
    store._conn.execute(
        "INSERT INTO sessions (session_id, started_at, updated_at) "
        "VALUES ('s-1', '2026-12-13T00:00:00Z', 1797300000)")
    store.ingest_external_call(
        _llm("2026-12-13T00:02:00Z", "in-session", endpoint_host="platform.openinfer.io"))
    rows = store.query_external_calls(session_id="s-1", limit=10)
    assert len(rows) == 1
    assert rows[0]["cost_usd"] is None
    assert rows[0]["endpoint_host"] == "platform.openinfer.io"
    assert rows[0]["kind"] == "llm_call"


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
    assert out["no-price"]["kind"] == "llm_call"
    long = "h" * 300
    store.ingest_external_call(_llm("2026-12-13T00:00:09Z", "long", endpoint_host=long))
    sliced = {r["source"]: r for r in sync._build_external_calls()}["long"]
    assert sliced["endpoint_host"] == "h" * 120, "the slice is field-trimmed"
    assert _rows(store)["long"]["endpoint_host"] == "h" * 255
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


_JS_FUNCS = ("_cmOutLoopGroups", "_cmOutLoopFmtCost", "_cmOutLoopCostText", "_cmOutLoopFleetText")


def _js(expr):
    """Evaluate ``expr`` in Node against the shipped functions."""
    src = open(_APP_JS, encoding="utf-8").read()
    bodies = []
    for name in _JS_FUNCS:
        start = src.index("function %s(" % name)
        depth = 0
        for i in range(src.index("{", start), len(src)):
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            if depth == 0:
                bodies.append(src[start:i + 1])
                break
    script = "\n".join(bodies) + "\nprocess.stdout.write(JSON.stringify(%s));" % expr
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _groups(rows):
    return _js("_cmOutLoopGroups(%s)" % json.dumps(rows))


def _card_text(rows):
    """What the card prints: per source, and in its header."""
    return _js("(function(){var g=_cmOutLoopGroups(%s);var o={fleet:_cmOutLoopFleetText(g),by:{}};"
               "g.keys.forEach(function(k){o.by[k]=_cmOutLoopCostText(g.by[k]);});return o;})()"
               % json.dumps(rows))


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


def _m(source, cost, **kw):
    row = {"source": source, "cost_usd": cost, "kind": "llm_call", "model": "m",
           "input_tokens": 1, "output_tokens": 1}
    row.update(kw)
    return row


@needs_node
def test_what_the_card_prints():
    t = _card_text([
        _m("mixed", 0.25), _m("mixed", None),
        _m("all-unknown", None), _m("all-unknown", None),
        _m("zero-and-unknown", 0), _m("zero-and-unknown", None), _m("zero-and-unknown", None),
        _m("priced", 2.5),
        {"source": "plain", "cost_usd": None, "kind": "external_api_call", "host": "api.stripe.com"},
    ])
    assert t["by"]["mixed"] == "$0.2500 + 1 not priced"
    assert t["by"]["all-unknown"] == "not priced"
    assert t["by"]["zero-and-unknown"] == "2 not priced", "one call here does have a price"
    assert t["by"]["priced"] == "$2.50"
    assert t["by"]["plain"] == ""
    assert t["fleet"] == " \u00b7 $2.75 total \u00b7 5 calls not priced"
    assert _card_text([_m("a", None)])["fleet"] == " \u00b7 1 call not priced"
    assert _card_text([_m("a", 1)])["fleet"] == " \u00b7 $1.00 total"


@needs_node
def test_a_model_call_with_no_model_and_no_usage_is_still_counted():
    # Raw Azure REST: the deployment is in the URL and the reply had no usage.
    g = _groups([{"source": "azure", "cost_usd": None, "kind": "llm_call", "model": "",
                  "input_tokens": 0, "output_tokens": 0}])
    assert g["by"]["azure"]["unpriced"] == 1 and g["fleetUnpriced"] == 1


@needs_node
def test_a_call_priced_by_the_gateway_is_not_reported_as_unpriced():
    g = _groups([{"source": "proxy", "cost_usd": None, "kind": "gateway_llm_call",
                  "model": "gpt-4o", "input_tokens": 10, "output_tokens": 10}])
    assert g["by"]["proxy"]["unpriced"] == 0 and g["by"]["proxy"]["calls"] == 1


@needs_node
@pytest.mark.parametrize("row,unpriced", [
    ({"model": "m"}, 1),
    ({"input_tokens": 3}, 1),
    ({"output_tokens": 3}, 1),
    ({"endpoint_host": "gw.internal"}, 1),
    ({"host": "api.stripe.com"}, 0),
    ({"kind": "external_api_call", "model": "looks-like-one", "input_tokens": 9}, 0),
])
def test_rows_with_no_kind_are_judged_by_what_they_carry(row, unpriced):
    row = dict(row, source="s", cost_usd=None)
    assert _groups([row])["by"]["s"]["unpriced"] == unpriced


@needs_node
@pytest.mark.parametrize("cost,priced", [
    (0, True), ("0", True), ("0.2", True), (-1, True),
    (None, False), ("", False), ("abc", False), ("Infinity", False), ("1e999", False),
])
def test_which_cost_values_count_as_a_price(cost, priced):
    g = _groups([_m("s", cost)])
    assert (g["by"]["s"]["unpriced"] == 0) is priced
    assert _groups([{"source": "s", "kind": "llm_call"}])["by"]["s"]["unpriced"] == 1, "absent"


@needs_node
def test_a_source_named_like_a_builtin_does_not_break_the_card():
    names = ["constructor", "toString", "hasOwnProperty", "__proto__"]
    g = _groups([_m(n, 1) for n in names])
    assert sorted(g["keys"]) == sorted(names)
    assert all(g["by"][n]["calls"] == 1 and g["by"][n]["cost"] == 1 for n in names)
    assert _js("(function(){_cmOutLoopGroups([{source:'__proto__',cost_usd:1}]);return ({}).calls===undefined;})()")


@needs_node
def test_the_order_does_not_depend_on_the_order_rows_arrived():
    rows = [_m("b", 1), _m("a", 1), _m("c", 2)]
    assert _groups(rows)["keys"] == _groups(rows[::-1])["keys"] == ["c", "a", "b"]


def test_the_card_uses_the_tested_functions_and_escapes_what_it_prints():
    src = open(_APP_JS, encoding="utf-8").read()
    card = src[src.index("function _renderOutLoopSources("):]
    card = card[:card.index("\n}\n") + 3]
    assert "_cmOutLoopGroups(named)" in card
    assert "var costStr = _cmOutLoopCostText(g);" in card
    assert "escHtml(costStr)" in card
    assert "var fleetStr = _cmOutLoopFleetText(groups);" in card
    assert "' reporting via the SDK' + fleetStr" in card
    assert "_fmtCost(" not in card and ".cost_usd" not in card, "no second copy of the sums"
