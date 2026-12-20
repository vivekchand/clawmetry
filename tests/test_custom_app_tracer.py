"""APP-1: request context, failures, and bounded export for custom AI apps."""
import asyncio
import functools
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def server():
    """These tests own their receiver and never boot the installed dashboard."""
    yield None


@pytest.fixture
def tracer(monkeypatch):
    spec = importlib.util.spec_from_file_location("isolated_tracer", Path(__file__).parents[1] / "clawmetry/trace.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Most tests inspect the real OTLP output without opening sockets.
    module._real_ensure_worker = module._ensure_worker
    monkeypatch.setattr(module, "_ensure_worker", lambda **kw: None)
    return module


def queued(tracer):
    items = [tracer._span_queue.get_nowait() for _ in range(tracer._span_queue.qsize())]
    return [item[1] if isinstance(item, tuple) else item for item in items]


def test_concurrent_async_requests_have_separate_roots(tracer):
    async def work(name):
        with tracer.span(name):
            await asyncio.sleep(0)
            with tracer.span(name + " child"):
                await asyncio.sleep(0)
    async def main():
        await asyncio.gather(work("a"), work("b"))
    asyncio.run(main())
    spans = {s["name"]: s for s in queued(tracer)}
    for name in ("a", "b"):
        assert "parentSpanId" not in spans[name]
        assert spans[name + " child"]["parentSpanId"] == spans[name]["spanId"]
        assert spans[name + " child"]["traceId"] == spans[name]["traceId"]
    assert spans["a"]["traceId"] != spans["b"]["traceId"]


def test_child_task_inherits_parent_without_mutating_siblings(tracer):
    async def child(name):
        with tracer.span(name):
            await asyncio.sleep(0)
    async def main():
        with tracer.span("request"):
            await asyncio.gather(child("one"), child("two"))
    asyncio.run(main())
    spans = {s["name"]: s for s in queued(tracer)}
    assert spans["one"]["parentSpanId"] == spans["two"]["parentSpanId"] == spans["request"]["spanId"]


def test_async_decorator_waits_for_work_and_preserves_return(tracer):
    @tracer.trace
    async def handler():
        await asyncio.sleep(.01)
        with tracer.span("predict"):
            return 42
    assert asyncio.run(handler()) == 42
    child, root = queued(tracer)
    assert child["parentSpanId"] == root["spanId"]
    assert int(root["endTimeUnixNano"]) - int(root["startTimeUnixNano"]) >= 5_000_000


@pytest.mark.parametrize("asynchronous", [False, True])
def test_application_exception_is_unchanged_and_message_not_recorded(tracer, asynchronous):
    problem = ValueError("private message with a secret")
    @tracer.trace
    def handler():
        raise problem
    @tracer.trace
    async def async_handler():
        await asyncio.sleep(0)
        raise problem
    with pytest.raises(ValueError) as caught:
        asyncio.run(async_handler()) if asynchronous else handler()
    assert caught.value is problem
    [span] = queued(tracer)
    assert span["status"]["code"] == 2
    assert "private message" not in json.dumps(span)
    assert any(a["key"] == "error.type" for a in span["attributes"])
    assert tracer._current_stack() == ()


@pytest.mark.parametrize("final", [0, 1, 7])
def test_token_updates_export_one_value_per_key(tracer, final):
    with tracer.span("stream") as sp:
        sp.tokens(input=10, output=1).tokens(output=final)
        sp.tokens(input=True, output=-1)

    [span] = queued(tracer)
    # Costs treats repeated keys as conflicting evidence, even for equal values.
    assert span["attributes"] == [
        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 10}},
        {"key": "gen_ai.usage.output_tokens", "value": {"intValue": final}},
    ]


def test_set_updates_exact_keys_and_preserves_distinct_aliases(tracer):
    with tracer.span("chat", model="initial") as sp:
        sp.set("gen_ai.request.model", "final")
        sp.set("gen_ai.usage.input_tokens", 0).tokens(input=10)
        sp.set("llm.token_count.prompt", 12)
        sp.set("cached", "pending").set("cached", False)

    [span] = queued(tracer)
    assert span["attributes"] == [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
        {"key": "gen_ai.request.model", "value": {"stringValue": "final"}},
        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 10}},
        {"key": "llm.token_count.prompt", "value": {"intValue": 12}},
        {"key": "cached", "value": {"boolValue": False}},
    ]


def test_queued_span_keeps_attributes_at_exit(tracer):
    with tracer.span("read") as sp:
        sp.set("page", 1)
    sp.set("page", 2).set("late", True)
    [span] = queued(tracer)
    assert span["attributes"] == [{"key": "page", "value": {"intValue": 1}}]


def test_tool_failure_has_error_status_and_tool_identity(tracer):
    tracer.tool_call("lookup", error="sensitive detail")
    [span] = queued(tracer)
    assert span["status"]["code"] == 2
    assert {a["key"]: a["value"]["stringValue"] for a in span["attributes"]}["gen_ai.tool.name"] == "lookup"
    assert "sensitive detail" not in json.dumps(span)


@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf"), 1e20, "bad"])
def test_invalid_flush_timeout_returns_false(tracer, timeout):
    assert tracer.flush(timeout) is False


def test_flush_deadline_includes_an_inflight_export(tracer, monkeypatch):
    started, release = threading.Event(), threading.Event()
    def blocked_post(batch):
        started.set()
        release.wait(2)
        return True
    monkeypatch.setattr(tracer, "_post_batch", blocked_post)
    with tracer.span("request"):
        pass
    threading.Thread(target=tracer._worker_loop, daemon=True).start()
    tracer._wake.set()
    assert started.wait(1)
    before = time.monotonic()
    try:
        assert tracer.flush(.03) is False
        assert time.monotonic() - before < .3
    finally:
        release.set()
    assert tracer.flush(1) is True


def test_flush_reports_export_failure_and_wakes_sender(tracer, monkeypatch):
    monkeypatch.setattr(tracer, "_post_batch", lambda batch: False)
    threading.Thread(target=tracer._worker_loop, daemon=True).start()
    with tracer.span("request"):
        pass
    assert tracer.flush(1) is False
    assert tracer._span_queue.empty()


def test_full_queue_remains_bounded(tracer):
    for _ in range(tracer._QUEUE_MAXSIZE + 20):
        with tracer.span("request"):
            pass
    assert tracer._span_queue.qsize() == tracer._QUEUE_MAXSIZE


def test_flush_deadline_includes_worker_start_lock(tracer, monkeypatch):
    monkeypatch.setattr(tracer, "_ensure_worker", tracer._real_ensure_worker)
    tracer._worker_lock.acquire()
    before = time.monotonic()
    try:
        assert tracer.flush(.02) is False
        assert time.monotonic() - before < .3
    finally:
        tracer._worker_lock.release()


def test_partial_rejection_is_a_failed_delivery(tracer, monkeypatch):
    import io
    monkeypatch.setattr(tracer.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b'{"partialSuccess":{"rejectedSpans":"1"}}'))
    assert tracer._post_batch([{"name": "request"}]) is False


def test_versioned_resource_is_opt_in_and_reinitialization_keeps_legacy_default(tracer, monkeypatch):
    import io
    resources=[]
    def received(request, **kwargs):
        resources.append(json.loads(request.data)["resourceSpans"][0]["resource"]["attributes"])
        return io.BytesIO(b'{}')
    monkeypatch.setattr(tracer.urllib.request, "urlopen", received)
    tracer.init("app", application_version="1")
    assert tracer._post_batch([{"name":"request"}])
    assert {row["key"]:row["value"]["stringValue"] for row in resources[-1]}["clawmetry.application.version"] == "1"
    tracer.init("app")
    assert tracer._post_batch([{"name":"request"}])
    assert all(row["key"] != "clawmetry.application.version" for row in resources[-1])
    with pytest.raises(ValueError):
        tracer.init("app", application_version=True)


def test_post_batch_handles_nonfinite_attrs_null_partial_success_snake_case_and_endpoint_ws(tracer, monkeypatch):
    import io

    sent_bodies = []
    sent_urls = []
    responses = [
        b'{"partialSuccess": null}',
        b'{"partialSuccess": {"rejectedSpans": null}}',
        b'{"partial_success": {"rejected_spans": 2}}',
    ]

    def fake_urlopen(request, **kwargs):
        sent_urls.append(request.full_url)
        sent_bodies.append(request.data.decode("utf-8"))
        return io.BytesIO(responses.pop(0))

    monkeypatch.setattr(tracer.urllib.request, "urlopen", fake_urlopen)
    tracer.init("  my-app  ", endpoint="  http://127.0.0.1:4318/v1/traces  ")
    with tracer.span("calc") as sp:
        sp.set("nan_score", float("nan"))
        sp.set("inf_score", float("inf"))
        sp.tokens(input=True, output=-3)
    [span] = queued(tracer)

    assert tracer._post_batch([span]) is True
    assert sent_urls[-1] == "http://127.0.0.1:4318/v1/traces"
    # Strict RFC 8259 JSON must reject NaN/Infinity tokens.
    parsed = json.loads(
        sent_bodies[-1],
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"bad constant {c}")),
    )
    attrs = {a["key"]: a["value"] for a in parsed["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]}
    assert attrs["nan_score"] == {"stringValue": "nan"}
    assert attrs["inf_score"] == {"stringValue": "inf"}
    assert "gen_ai.usage.input_tokens" not in attrs
    assert "gen_ai.usage.output_tokens" not in attrs

    assert tracer._post_batch([span]) is True
    assert tracer._post_batch([span]) is False

    with pytest.raises(ValueError):
        tracer.init("   ")
    with pytest.raises(ValueError):
        tracer.init(None)


def test_worker_survives_post_batch_exception_and_flush_rejects_bool_timeout(tracer, monkeypatch):
    assert tracer.flush(True) is False
    assert tracer.flush(False) is False

    calls = [0]

    def flaky_post(batch):
        calls[0] += 1
        if calls[0] == 1:
            raise RuntimeError("transport exploded")
        return True

    monkeypatch.setattr(tracer, "_post_batch", flaky_post)
    worker = threading.Thread(target=tracer._worker_loop, daemon=True)
    worker.start()

    with tracer.span("first"):
        pass
    before = time.monotonic()
    assert tracer.flush(1.0) is False
    assert time.monotonic() - before < 0.5
    assert worker.is_alive()

    with tracer.span("second"):
        pass
    assert tracer.flush(1.0) is True


def test_span_duration_stays_nonnegative_when_wall_clock_steps_back(tracer, monkeypatch):
    times = iter([2_000_000_000_000_000_000, 1_000_000_000_000_000_000])
    monkeypatch.setattr(tracer, "_now_ns", lambda: next(times))
    with tracer.span("clock-step"):
        pass
    [span] = queued(tracer)
    assert int(span["endTimeUnixNano"]) >= int(span["startTimeUnixNano"])


def test_tool_call_serializes_non_json_input_and_span_survives_cross_context_reset(tracer):
    import contextvars

    tracer.tool_call("open_file", input={"path": Path("/tmp/demo.txt"), "score": float("nan")})
    [tool_span] = queued(tracer)
    attrs = {a["key"]: a["value"]["stringValue"] for a in tool_span["attributes"]}
    assert "gen_ai.tool.input" in attrs
    assert "/tmp/demo.txt" in attrs["gen_ai.tool.input"]

    def make_gen():
        with tracer.span("cross-ctx"):
            yield 1

    gen = make_gen()
    assert next(gen) == 1
    # Closing in a different context must not raise ValueError or drop the span.
    contextvars.copy_context().run(gen.close)
    [ctx_span] = queued(tracer)
    assert ctx_span["name"] == "cross-ctx"


def test_trace_decorator_handles_sync_and_async_generators_without_stack_leak(tracer):
    @tracer.trace
    def sync_stream():
        with tracer.span("chunk-a"):
            pass
        yield "a"
        with tracer.span("chunk-b"):
            pass
        yield "b"

    gen = sync_stream()
    assert next(gen) == "a"
    # While suspended at yield, unrelated spans must not become children of sync_stream.
    with tracer.span("unrelated-sync"):
        pass
    assert next(gen) == "b"
    with pytest.raises(StopIteration):
        next(gen)

    spans = {s["name"]: s for s in queued(tracer)}
    root_name = sync_stream.__qualname__
    assert spans["chunk-a"]["parentSpanId"] == spans[root_name]["spanId"]
    assert spans["chunk-b"]["parentSpanId"] == spans[root_name]["spanId"]
    assert "parentSpanId" not in spans["unrelated-sync"]
    assert spans[root_name]["status"]["code"] == 1

    @tracer.trace
    async def async_stream(fail=False):
        with tracer.span("achunk"):
            await asyncio.sleep(0)
        yield "x"
        if fail:
            raise ValueError("secret stream failure")
        yield "y"

    async def run_async():
        agen = async_stream(fail=False)
        assert await agen.__anext__() == "x"
        with tracer.span("unrelated-async"):
            pass
        await agen.aclose()

        bad = async_stream(fail=True)
        assert await bad.__anext__() == "x"
        with pytest.raises(ValueError):
            await bad.__anext__()

    asyncio.run(run_async())
    aspans = queued(tracer)
    by_name = {}
    for s in aspans:
        by_name.setdefault(s["name"], []).append(s)
    assert "parentSpanId" not in by_name["unrelated-async"][0]
    aroot = by_name[async_stream.__qualname__]
    assert len(aroot) == 2
    assert aroot[0]["status"]["code"] == 1
    assert aroot[1]["status"]["code"] == 2
    assert "secret stream failure" not in json.dumps(aroot[1])
    assert any(a["key"] == "error.type" and a["value"]["stringValue"] == "ValueError" for a in aroot[1]["attributes"])


@pytest.mark.parametrize("close", [False, True])
def test_sync_generator_keeps_open_span_across_yield(tracer, close):
    @tracer.trace
    def stream():
        with tracer.span("read"):
            try:
                value = yield "chunk"
            finally:
                tracer.tool_call("cleanup")
        tracer.tool_call("done")
        return value

    gen = stream()
    assert next(gen) == "chunk"
    with tracer.span("consumer"):
        if close:
            gen.close()
        else:
            with pytest.raises(StopIteration) as stop:
                gen.send(42)
            assert stop.value.value == 42
        tracer.tool_call("outside")

    spans = {s["name"]: s for s in queued(tracer)}
    assert spans["cleanup"]["parentSpanId"] == spans["read"]["spanId"]
    assert spans["read"]["status"]["code"] == 1
    assert not any(attr["key"] == "error.type" for attr in spans["read"]["attributes"])
    assert spans["outside"]["parentSpanId"] == spans["consumer"]["spanId"]
    if not close:
        assert spans["done"]["parentSpanId"] == spans[stream.__qualname__]["spanId"]


@pytest.mark.parametrize("close", [False, True])
def test_async_generator_resumes_open_span_in_another_task(tracer, close):
    @tracer.trace
    async def stream():
        with tracer.span("read"):
            try:
                yield "chunk"
            finally:
                tracer.tool_call("cleanup")
        tracer.tool_call("done")

    async def consume():
        gen = stream()
        assert await gen.__anext__() == "chunk"
        if close:
            await asyncio.create_task(gen.aclose())
        else:
            with pytest.raises(StopAsyncIteration):
                await asyncio.create_task(gen.__anext__())
        tracer.tool_call("outside")

    asyncio.run(consume())
    spans = {s["name"]: s for s in queued(tracer)}
    assert spans["cleanup"]["parentSpanId"] == spans["read"]["spanId"]
    assert spans["read"]["status"]["code"] == 1
    assert not any(attr["key"] == "error.type" for attr in spans["read"]["attributes"])
    assert "parentSpanId" not in spans["outside"]
    if not close:
        assert spans["done"]["parentSpanId"] == spans[stream.__qualname__]["spanId"]


def test_traced_generator_preserves_close_result(tracer):
    receipt = object()

    def stream():
        try:
            yield "chunk"
        except GeneratorExit:
            return receipt

    plain = stream()
    traced = tracer.trace(stream)()
    assert next(plain) == next(traced) == "chunk"
    # Python 3.13+ returns the generator's final value from close().
    assert traced.close() is plain.close()
    [root] = queued(tracer)
    assert root["status"]["code"] == 1


def test_traced_generator_can_handle_explicit_generator_exit(tracer):
    signal = GeneratorExit()

    @tracer.trace
    def stream():
        try:
            yield "chunk"
        except GeneratorExit as exc:
            return exc

    items = stream()
    assert next(items) == "chunk"
    with pytest.raises(StopIteration) as stopped:
        items.throw(signal)
    assert stopped.value.value is signal
    [root] = queued(tracer)
    assert root["status"]["code"] == 1


def test_generator_cleanup_failure_still_marks_nested_span(tracer):
    problem = ValueError("private cleanup detail")

    @tracer.trace
    def stream():
        with tracer.span("read"):
            try:
                yield "chunk"
            except GeneratorExit:
                raise problem

    gen = stream()
    assert next(gen) == "chunk"
    with pytest.raises(ValueError) as caught:
        gen.close()
    assert caught.value is problem
    child, root = queued(tracer)
    assert child["parentSpanId"] == root["spanId"]
    for item in (child, root):
        assert item["status"]["code"] == 2
        assert "private cleanup detail" not in json.dumps(item)


def test_trace_decorator_handles_partial_and_callable_objects(tracer):
    def add(a, b):
        return a + b

    class AsyncCallable:
        async def __call__(self, x):
            await asyncio.sleep(0)
            return x * 2

    traced_partial = tracer.trace(functools.partial(add, 2))
    assert traced_partial(3) == 5

    traced_async_obj = tracer.trace(AsyncCallable())
    assert asyncio.run(traced_async_obj(21)) == 42

    spans = queued(tracer)
    assert len(spans) == 2
    assert all(s["name"] and s["status"]["code"] == 1 for s in spans)


def test_partial_async_callable_reports_failure_after_await(tracer):
    problem = ValueError("private detail")

    class Handler:
        async def __call__(self, name):
            with tracer.span(name):
                raise problem

    handler = tracer.trace(functools.partial(Handler(), "predict"))
    with pytest.raises(ValueError) as caught:
        asyncio.run(handler())
    assert caught.value is problem
    spans = {s["name"]: s for s in queued(tracer)}
    child, root = spans["predict"], spans["partial"]
    assert root["status"]["code"] == 2
    assert child["parentSpanId"] == root["spanId"]
    assert "private detail" not in json.dumps(root)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_partial_streaming_callable_stays_open_until_close(tracer, asynchronous):
    class Stream:
        def __call__(self, item):
            with tracer.span("chunk"):
                yield item

    class AsyncStream:
        async def __call__(self, item):
            with tracer.span("chunk"):
                yield item

    handler = AsyncStream() if asynchronous else Stream()
    stream = tracer.trace(functools.partial(handler, "a"))()

    async def consume():
        try:
            assert await stream.__anext__() == "a"
            assert tracer._current_stack() == ()
        finally:
            await stream.aclose()

    if asynchronous:
        asyncio.run(consume())
    else:
        try:
            assert next(stream) == "a"
            assert tracer._current_stack() == ()
        finally:
            stream.close()

    child, root = queued(tracer)
    assert child["parentSpanId"] == root["spanId"]
    assert root["status"]["code"] == 1
