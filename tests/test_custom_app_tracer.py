"""APP-1: request context, failures, and bounded export for custom AI apps."""
import asyncio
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
