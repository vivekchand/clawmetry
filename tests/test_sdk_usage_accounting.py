"""SDK capture accounts Responses, cached and streamed usage (P-020).

AC-OBS-SDK-USAGE-001. Calls go through a real patched ``requests`` session
with an inert adapter, so the patch, the stream taps and the event writer are
all the shipped code. No network. The httpx half lives in
``test_sdk_usage_accounting_httpx.py``, written for unittest so it can run in
the one CI job that installs httpx.
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clawmetry import interceptor_usage as iu  # noqa: E402

from sdk_usage_streams import (  # noqa: E402
    ANTHROPIC, ANTHROPIC_STREAM, CHAT_STREAM, CHAT_STREAM_NO_USAGE, OPENAI,
    RESPONSES, RESPONSES_STREAM, pieces,
)


@pytest.fixture
def events(tmp_path, monkeypatch):
    import sys
    import requests
    monkeypatch.setenv("CLAWMETRY_HOME", str(tmp_path))
    monkeypatch.delenv("CLAWMETRY_NO_INTERCEPT", raising=False)
    loaded = sys.modules.get("clawmetry.interceptor")
    ours = loaded is None or not (loaded._patched_requests or loaded._patched_httpx)
    if ours:
        # Nothing is patched yet, so these are the libraries' own methods.
        # monkeypatch puts them back, and the flags are cleared below, so no
        # other test file in this pytest process runs through the patch.
        monkeypatch.setattr(requests.Session, "send", requests.Session.send)
        try:
            import httpx as _httpx
            monkeypatch.setattr(_httpx.Client, "send", _httpx.Client.send)
            monkeypatch.setattr(_httpx.AsyncClient, "send", _httpx.AsyncClient.send)
        except ImportError:
            pass
    from clawmetry import interceptor
    assert interceptor.activate()["requests"]
    out = tmp_path / "intercepted.jsonl"

    def read():
        if not out.is_file():
            return []
        return [json.loads(line) for line in out.read_text().splitlines()
                if json.loads(line).get("type") == "llm_call"]

    yield read
    if ours:
        interceptor._patched_requests = False
        interceptor._patched_httpx = False


# ── pure extraction ──────────────────────────────────────────────────────────

def test_responses_usage_is_read():
    usage = iu.extract_usage({"usage": {
        "input_tokens": 200, "output_tokens": 40,
        "input_tokens_details": {"cached_tokens": 150},
        "output_tokens_details": {"reasoning_tokens": 16}}}, "openai")
    assert usage == {"input_tokens": 200, "output_tokens": 40, "reasoning_tokens": 16,
                     "cache_read_tokens": 150, "cache_write_tokens": 0, "reported": True}


def test_anthropic_cache_counters_are_read():
    usage = iu.extract_usage({"usage": {
        "input_tokens": 50, "output_tokens": 77,
        "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 300}}, "anthropic")
    assert (usage["cache_read_tokens"], usage["cache_write_tokens"]) == (4000, 300)


def test_gemini_cache_and_thought_counters_are_read():
    usage = iu.extract_usage({"usageMetadata": {
        "promptTokenCount": 9, "candidatesTokenCount": 4,
        "cachedContentTokenCount": 5, "thoughtsTokenCount": 2}}, "google")
    assert (usage["input_tokens"], usage["output_tokens"],
            usage["cache_read_tokens"], usage["reasoning_tokens"]) == (9, 4, 5, 2)


def test_an_explicit_zero_is_reported_and_an_absent_block_is_not():
    zero = iu.extract_usage({"usage": {"prompt_tokens": 0, "completion_tokens": 0}}, "openai")
    assert zero["reported"] is True and zero["input_tokens"] == 0
    for body in ({}, {"usage": None}, {"usage": {}}, {"usage": "x"}, None, [1]):
        assert iu.extract_usage(body, "openai")["reported"] is False


@pytest.mark.parametrize("bad", [True, -5, 1.5, "7", None, [3]])
def test_values_that_are_not_counts_are_ignored(bad):
    usage = iu.extract_usage({"usage": {"prompt_tokens": bad, "completion_tokens": 3}}, "openai")
    assert usage["input_tokens"] == 0 and usage["output_tokens"] == 3


@pytest.mark.parametrize("size", [1, 3, 64, 100000])
def test_stream_reader_is_independent_of_chunk_boundaries(size):
    reader = iu.StreamUsage("anthropic")
    for piece in pieces(ANTHROPIC_STREAM, size):
        reader.feed(piece)
    assert reader.result() == {
        "input_tokens": 50, "output_tokens": 77, "reasoning_tokens": 0,
        "cache_read_tokens": 4000, "cache_write_tokens": 300, "reported": True}
    assert reader.model == "claude-sonnet-4-5"


def test_an_overlong_line_is_dropped_not_buffered():
    reader = iu.StreamUsage("openai")
    block = b"x" * 65536
    reader.feed(b"data: {\"usage\": \"")
    for _ in range(80):  # 5 MiB with no newline
        reader.feed(block)
        assert len(reader._partial) <= iu.MAX_LINE_BYTES
    reader.feed(b"\"}\n")
    for piece in pieces(CHAT_STREAM, 50):
        reader.feed(piece)
    assert reader.result()["input_tokens"] == 120  # still reads what follows


def test_stream_reader_never_raises_on_garbage():
    reader = iu.StreamUsage("openai")
    for chunk in (b"\xff\xfe\n", b"data: {not json}\n", b"data: [1,2]\n", None, "text", 5,
                  b'data: {"usage": {"prompt_tokens": {"a": 1}}}\n'):
        reader.feed(chunk)
    assert reader.result()["reported"] is False


# ── requests ─────────────────────────────────────────────────────────────────

def _requests_session(body, headers=None, fail_after=None):
    import io
    import requests
    from requests.adapters import BaseAdapter
    from urllib3.response import HTTPResponse

    class Flaky(io.BytesIO):
        def read(self, *a, **k):
            if fail_after is not None and self.tell() >= fail_after:
                raise OSError("connection reset")
            return super().read(*a, **k)

    class Inert(BaseAdapter):
        def send(self, request, **kwargs):
            raw = HTTPResponse(body=Flaky(body), headers=headers or {}, status=200,
                               preload_content=False, decode_content=False)
            response = requests.Response()
            response.status_code = 200
            response.raw = raw
            response.headers = requests.structures.CaseInsensitiveDict(headers or {})
            response.url = request.url
            response.request = request
            return response

        def close(self):
            pass

    session = requests.Session()
    session.mount("https://", Inert())
    return session


def _post(session, url, stream=False, model="gpt-4o-mini"):
    return session.post(url, json={"model": model, "stream": stream}, stream=stream)


def test_requests_responses_reply_is_counted_and_priced(events):
    body = json.dumps({"model": "gpt-4o-mini", "usage": {
        "input_tokens": 200, "output_tokens": 40}}).encode()
    _post(_requests_session(body), RESPONSES)
    (event,) = events()
    assert (event["input_tokens"], event["output_tokens"]) == (200, 40)
    assert event["cost_usd"] > 0 and "usage_reported" not in event


def test_a_model_nobody_can_identify_is_counted_and_left_unpriced(events):
    """OBS-IMPL-032: it used to carry a generic rate as if it were the bill."""
    from clawmetry import track
    before = track.get_stats()
    body = json.dumps({"model": "acme-private-7", "usage": {
        "prompt_tokens": 1000, "completion_tokens": 500}}).encode()
    _post(_requests_session(body), "https://api.openai.com/v1/chat/completions",
          model="acme-private-7")
    (event,) = events()
    assert (event["model"], event["input_tokens"], event["output_tokens"]) == (
        "acme-private-7", 1000, 500)
    assert "cost_usd" not in event and "usage_reported" not in event
    after = track.get_stats()
    assert after["unpriced_calls"] - before["unpriced_calls"] == 1
    assert after["priced_calls"] == before["priced_calls"]
    assert after["cost_usd"] == before["cost_usd"]


def test_requests_anthropic_cache_changes_the_cost(events):
    def body(read, write):
        usage = {"input_tokens": 50, "output_tokens": 77}
        if read:
            usage.update(cache_read_input_tokens=read, cache_creation_input_tokens=write)
        return json.dumps({"model": "claude-sonnet-4-5", "usage": usage}).encode()

    _post(_requests_session(body(0, 0)), ANTHROPIC, model="claude-sonnet-4-5")
    _post(_requests_session(body(4000, 300)), ANTHROPIC, model="claude-sonnet-4-5")
    plain, cached = events()
    assert "cache_read_tokens" not in plain
    assert (cached["cache_read_tokens"], cached["cache_write_tokens"]) == (4000, 300)
    assert cached["cost_usd"] > plain["cost_usd"] > 0


@pytest.mark.parametrize("url,stream,expect", [
    (OPENAI, CHAT_STREAM, (120, 30, 100, 0)),
    (RESPONSES, RESPONSES_STREAM, (200, 40, 0, 16)),
    (ANTHROPIC, ANTHROPIC_STREAM, (50, 77, 4000, 0)),
])
def test_requests_stream_is_untouched_and_accounted(events, url, stream, expect):
    response = _post(_requests_session(stream), url, stream=True)
    assert events() == []  # nothing is read ahead of the caller
    got = b"".join(response.iter_content(chunk_size=11))
    assert got == stream
    (event,) = events()
    assert (event["input_tokens"], event["output_tokens"],
            event.get("cache_read_tokens", 0), event.get("reasoning_tokens", 0)) == expect
    assert event["streamed"] is True and "stream_complete" not in event
    assert event["cost_usd"] > 0 and event["model"]


def test_requests_iter_lines_sees_the_same_lines(events):
    response = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    assert list(response.iter_lines()) == CHAT_STREAM.splitlines()
    assert events()[0]["input_tokens"] == 120


def test_requests_stream_without_usage_is_unreported_not_zero_cost(events):
    response = _post(_requests_session(CHAT_STREAM_NO_USAGE), OPENAI, stream=True)
    assert b"".join(response.iter_content(64)) == CHAT_STREAM_NO_USAGE
    (event,) = events()
    assert event["usage_reported"] is False and "cost_usd" not in event


def test_requests_early_close_writes_one_incomplete_event(events):
    response = _post(_requests_session(ANTHROPIC_STREAM), ANTHROPIC, stream=True)
    iterator = response.iter_content(chunk_size=40)
    next(iterator)
    response.close()
    response.close()
    (event,) = events()
    assert event["streamed"] is True and event["stream_complete"] is False


def test_requests_midstream_error_reaches_the_caller_and_is_recorded(events):
    import requests
    response = _post(_requests_session(ANTHROPIC_STREAM, fail_after=60), ANTHROPIC, stream=True)
    with pytest.raises((OSError, requests.RequestException)):
        b"".join(response.iter_content(chunk_size=20))
    (event,) = events()
    assert event["stream_complete"] is False


def test_requests_compressed_stream_is_decoded_for_the_caller_and_accounted(events):
    import gzip
    response = _post(_requests_session(
        gzip.compress(CHAT_STREAM), {"Content-Encoding": "gzip"}), OPENAI, stream=True)
    assert b"".join(response.iter_content(chunk_size=13)) == CHAT_STREAM
    assert events()[0]["input_tokens"] == 120


def test_stats_count_cache_tokens_and_unreported_calls(events):
    from clawmetry import interceptor_stats
    interceptor_stats.reset()
    list(_post(_requests_session(ANTHROPIC_STREAM), ANTHROPIC, stream=True).iter_content(64))
    list(_post(_requests_session(CHAT_STREAM_NO_USAGE), OPENAI, stream=True).iter_content(64))
    stats = interceptor_stats.snapshot()
    assert stats["calls"] == 2 and stats["cache_read_tokens"] == 4000
    assert stats["usage_unreported_calls"] == 1 and stats["unpriced_calls"] == 1


# ── abandoned streams and the raw object (independent review of 27415ae869) ──
def test_a_finalizer_never_writes_it_parks_the_call_for_the_next_write():
    """A finalizer can run inside any allocation, including one made while
    the writer holds its lock; writing from it deadlocked the process."""
    import gc
    from clawmetry import interceptor_stream as taps
    taps.drain_abandoned()
    seen = []
    recorder = taps.Recorder("openai", lambda usage, model, complete: seen.append(complete))
    recorder.feed(CHAT_STREAM)
    del recorder
    gc.collect()
    assert seen == []  # nothing ran inside the collector
    assert taps.drain_abandoned() == 1
    assert seen == [False]
    assert taps.drain_abandoned() == 0


def test_a_dropped_stream_is_recorded_by_the_next_call_not_lost(events):
    import gc
    response = _post(_requests_session(ANTHROPIC_STREAM), ANTHROPIC, stream=True)
    del response
    gc.collect()
    assert events() == []
    _post(_requests_session(json.dumps({
        "model": "gpt-4o-mini", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()), OPENAI)
    rows = events()
    assert len(rows) == 2
    assert [r for r in rows if r.get("streamed")][0]["stream_complete"] is False


def test_concurrent_dropped_streams_do_not_stop_the_process(events):
    import threading
    done = []

    def work():
        for _ in range(150):
            _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
            _post(_requests_session(b"{}"), OPENAI)
        done.append(1)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert len(done) == 6, "a thread never finished: the writer lock is stuck"


def test_setting_decode_content_on_raw_reaches_the_real_object(events):
    import gzip
    import io
    import shutil
    response = _post(_requests_session(
        gzip.compress(CHAT_STREAM), {"Content-Encoding": "gzip"}), OPENAI, stream=True)
    response.raw.decode_content = True
    out = io.BytesIO()
    shutil.copyfileobj(response.raw, out)
    assert out.getvalue() == CHAT_STREAM
    (event,) = events()
    assert event["input_tokens"] == 120 and event["streamed"] is True and "stream_complete" not in event


def test_raw_works_as_a_context_manager_and_an_iterator(events):
    response = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    with response.raw as raw:
        first = next(raw)
        rest = b"".join(raw)
    assert first + rest == CHAT_STREAM
    (event,) = events()
    assert event["input_tokens"] == 120 and event["streamed"] is True and "stream_complete" not in event


def test_one_read_of_everything_is_a_complete_stream(events):
    response = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    assert response.raw.read() == CHAT_STREAM
    (event,) = events()
    assert event["input_tokens"] == 120 and event["streamed"] is True and "stream_complete" not in event


def test_a_reply_tapped_by_a_redirect_hop_is_recorded_once(events):
    from clawmetry import interceptor_stream as taps
    response = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    again = []
    taps.tap_requests(response, taps.Recorder("openai", lambda *a: again.append(a)))
    assert b"".join(response.iter_content(64)) == CHAT_STREAM
    assert again == [] and len(events()) == 1


def test_openrouter_cached_tokens_are_not_charged_twice_for_a_claude_model():
    from clawmetry import interceptor
    args = ("anthropic/claude-sonnet-4.5", 1_000_000, 100_000, 500_000, 0)
    routed = interceptor._estimate_cost_with_cache(args[0], "openrouter", *args[1:])
    plain = interceptor._estimate_cost_with_cache(args[0], "openrouter", 1_000_000, 100_000, 0, 0)
    assert routed is not None and plain is not None
    assert routed < plain  # half the prompt was read from cache, so it costs less


def test_stream_reader_captures_gemini_model_version_and_flushes_eof_without_newline():
    from clawmetry import interceptor_stream as taps
    stream = (
        b'data: {"modelVersion": "gemini-2.5-pro", "candidates": [{"content": {"parts": [{"text": "Hi"}]}}]}\n\n'
        b'data: {"usageMetadata": {"promptTokenCount": 42, "candidatesTokenCount": 18}}'
    )
    reader = iu.StreamUsage("google")
    cut = stream.index(b"\n\n") + 2
    reader.feed(stream[:cut])
    reader.feed(memoryview(stream[cut:]))
    reader.finish()
    assert reader.model == "gemini-2.5-pro"
    assert reader.result() == {
        "input_tokens": 42, "output_tokens": 18, "reasoning_tokens": 0,
        "cache_read_tokens": 0, "cache_write_tokens": 0, "reported": True,
    }

    seen = []
    rec = taps.Recorder("google", lambda usage, model, complete: seen.append((usage, model, complete)))
    rec.feed(stream)
    rec.finish(True)
    assert len(seen) == 1
    assert seen[0][1] == "gemini-2.5-pro"
    assert (seen[0][0]["input_tokens"], seen[0][0]["output_tokens"], seen[0][0]["reported"]) == (42, 18, True)
    assert seen[0][2] is True


def test_requests_stream_without_trailing_newline_is_accounted(events):
    stream = b'data: {"model": "gpt-4o-mini", "usage": {"prompt_tokens": 120, "completion_tokens": 30}}'
    response = _post(_requests_session(stream), OPENAI, stream=True)
    assert b"".join(response.iter_content(chunk_size=19)) == stream
    (event,) = events()
    assert (event["model"], event["input_tokens"], event["output_tokens"]) == ("gpt-4o-mini", 120, 30)
    assert event["streamed"] is True and "stream_complete" not in event


def test_raw_read_negative_amt_and_readline_readlines_are_accounted(events):
    r_neg = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    assert r_neg.raw.read(-1) == CHAT_STREAM

    r_rl = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    chunks = []
    while True:
        ln = r_rl.raw.readline()
        if not ln:
            break
        chunks.append(ln)
    assert b"".join(chunks) == CHAT_STREAM

    r_rls = _post(_requests_session(CHAT_STREAM), OPENAI, stream=True)
    assert b"".join(r_rls.raw.readlines()) == CHAT_STREAM

    rows = events()
    assert len(rows) == 3
    for row in rows:
        assert row["input_tokens"] == 120 and row["output_tokens"] == 30
        assert row["streamed"] is True and "stream_complete" not in row


def test_extract_usage_normalizes_provider_case_and_gemini_alias():
    for prov in ("Google", "gemini", " GEMINI "):
        usage = iu.extract_usage(
            {"usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 5}},
            prov,
        )
        assert (usage["input_tokens"], usage["output_tokens"], usage["reported"]) == (12, 5, True)
    anth = iu.extract_usage(
        {"usage": {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 80}},
        "ANTHROPIC",
    )
    assert (anth["input_tokens"], anth["output_tokens"], anth["cache_read_tokens"], anth["reported"]) == (
        10, 4, 80, True,
    )
