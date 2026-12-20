"""
clawmetry.trace — Dependency-free Python tracing SDK for AI applications.

Emits OTLP/JSON spans to a local ClawMetry receiver with no external
dependencies — stdlib only (urllib.request, threading, queue, json, os, time).

Usage::

    import clawmetry.trace as ct

    ct.init(app="support-agent")

    with ct.span("plan", model="claude-opus-5") as s:
        result = llm.complete(prompt)
        s.tokens(input=1200, output=340)

    @ct.trace
    def handle(request):
        ...

    ct.tool_call("read_file", input={"path": "/tmp/x"}, output="contents...")

The SDK self-identifies via the OTLP ``service.name`` resource attribute so
the application appears in the ClawMetry runtime switcher automatically.
Background flush drops spans silently when nothing is listening — it never
raises into the host application and never blocks normal span recording. Call flush() before a
short-lived program exits.
"""
from __future__ import annotations

import functools
import inspect
import json
import math
import os
import queue
import threading
import time
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Generator, Optional

from clawmetry import url_guard as _url_guard

# ─────────────────────────────────────────────────────────────────────────────
# Defaults
# ─────────────────────────────────────────────────────────────────────────────

_DEFAULT_ENDPOINT = "http://localhost:4318/v1/traces"
_QUEUE_MAXSIZE = 512        # drop new spans when full; never block the host
_FLUSH_INTERVAL_S = 2.0     # background worker cadence
_FLUSH_BATCH = 64           # max spans per HTTP POST
_HTTP_TIMEOUT_S = 2.0       # connect + read timeout per flush

# ─────────────────────────────────────────────────────────────────────────────
# Module-level state
# ─────────────────────────────────────────────────────────────────────────────

_service_name: str = "clawmetry-app"
_application_version: Optional[str] = None
_endpoint: str = _DEFAULT_ENDPOINT
_span_queue: "queue.Queue[tuple]" = queue.Queue(maxsize=_QUEUE_MAXSIZE)
_worker: Optional[threading.Thread] = None
_worker_lock = threading.Lock()
# Immutable values prevent sibling asyncio tasks from mutating each other's parents.
_span_stack: ContextVar[tuple] = ContextVar("clawmetry_trace_stack", default=())
_wake = threading.Event()
_progress = threading.Condition()
_submitted = 0
_completed = 0
_failed = 0

# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _now_ns() -> int:
    return time.time_ns()


def _rand_hex(n_bytes: int) -> str:
    return os.urandom(n_bytes).hex()


def _otlp_attr(key: str, value: Any) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": value}}
    if isinstance(value, float):
        if math.isfinite(value):
            return {"key": key, "value": {"doubleValue": value}}
        return {"key": key, "value": {"stringValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _rejected_spans(result: Any) -> Optional[int]:
    if not isinstance(result, dict):
        return None
    partial = result.get("partialSuccess")
    if partial is None:
        partial = result.get("partial_success")
    if partial is None:
        return 0
    if not isinstance(partial, dict):
        return None
    raw = partial.get("rejectedSpans")
    if raw is None:
        raw = partial.get("rejected_spans")
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _reset_stack(token: Any, closing: Optional["_Span"] = None) -> None:
    try:
        _span_stack.reset(token)
    except ValueError:
        # A generator may resume in another task, where the original token
        # is invalid. Pop only the span that is actually leaving this stack.
        stack = _current_stack()
        if closing is not None and stack and stack[-1] is closing:
            _span_stack.set(stack[:-1])


def _post_batch(spans: list) -> bool:
    """Attempt one export. Failures never raise into the application."""
    if not spans:
        return True
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [_otlp_attr("service.name", _service_name)] + (
                        [_otlp_attr("clawmetry.application.version", _application_version)]
                        if _application_version is not None else [])
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "clawmetry.trace", "version": "1.0"},
                        "spans": spans,
                    }
                ],
            }
        ]
    }
    # `_endpoint` is whatever the embedding application passed to init(),
    # so its scheme is caller input rather than a literal. `urlopen` also
    # speaks file:// and ftp://, and it serves a file:// URL even when the
    # Request carries a data= body -- so a `file:///...` endpoint would read
    # that path instead of exporting. Screened before the request is built,
    # and refused as the export failure this function already reports
    # (False), which the worker counts in `_failed`. See
    # clawmetry/url_guard.py.
    endpoint = _endpoint.strip() if isinstance(_endpoint, str) else ""
    if not _url_guard.is_http_url(endpoint):
        return False
    try:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT_S) as response:  # nosec B310 - url_guard.is_http_url
            result = json.loads(response.read(65536) or b"{}")
        return _rejected_spans(result) == 0
    except Exception:
        return False


def _worker_loop() -> None:
    """One sender owns exports; flush callers only wake it and wait."""
    global _completed, _failed
    while True:
        _wake.wait(_FLUSH_INTERVAL_S)
        _wake.clear()
        batch: list = []
        try:
            while len(batch) < _FLUSH_BATCH:
                batch.append(_span_queue.get_nowait())
        except queue.Empty:
            pass
        if batch:
            try:
                delivered = bool(_post_batch([item[1] for item in batch]))
            except Exception:
                delivered = False
            with _progress:
                _completed = batch[-1][0]
                if not delivered:
                    _failed += 1
                _progress.notify_all()
            if not _span_queue.empty():
                _wake.set()


def _ensure_worker(timeout: Optional[float] = None) -> bool:
    global _worker
    acquired = (_worker_lock.acquire() if timeout is None
                else _worker_lock.acquire(timeout=max(0.0, timeout)))
    if not acquired:
        return False
    try:
        if _worker is None or not _worker.is_alive():
            t = threading.Thread(target=_worker_loop, daemon=True, name="clawmetry-trace")
            t.start()
            _worker = t
        return True
    finally:
        _worker_lock.release()


def _enqueue(span_dict: dict) -> None:
    global _submitted
    with _progress:
        try:
            _span_queue.put_nowait((_submitted + 1, span_dict))
            _submitted += 1
        except queue.Full:
            pass  # bounded queue full; drop, never block


def _current_stack() -> tuple:
    return _span_stack.get()


def flush(timeout: float = 5.0) -> bool:
    """Wait at most timeout seconds for spans queued now, including in-flight work.

    Return False on timeout, invalid timeout or an export failure while waiting.
    A True result covers the queue snapshot, not spans recorded later or dropped
    earlier by a full queue. This lightweight tracer does not retry failed sends.
    The background sender may finish after a timeout; callers never wait for its
    socket. Use a standard OTel SDK/Collector when delivery needs retries.
    """
    if isinstance(timeout, bool):
        return False
    try:
        timeout = float(timeout)
        if timeout < 0 or not math.isfinite(timeout) or timeout > threading.TIMEOUT_MAX:
            return False
    except (TypeError, ValueError, OverflowError):
        return False
    deadline = time.monotonic() + timeout
    if _ensure_worker(timeout=max(0.0, deadline - time.monotonic())) is False:
        return False
    if not _progress.acquire(timeout=max(0.0, deadline - time.monotonic())):
        return False
    try:
        target, failed_before = _submitted, _failed
        _wake.set()
        while _completed < target:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _progress.wait(remaining)
        return _failed == failed_before
    finally:
        _progress.release()

# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────

def init(
    app: str,
    *,
    endpoint: str = _DEFAULT_ENDPOINT,
    application_version: Optional[str] = None,
) -> None:
    """Configure the tracer and start the background flush thread.

    Call once near process start before recording any spans.

    Args:
        app:      Service name shown in the ClawMetry runtime switcher.
        endpoint: OTLP/JSON traces endpoint (default ``http://localhost:4318/v1/traces``).
        application_version: Set to the string ``"1"`` for validated Costs and
            exact application identities. Omit to keep existing trace identity.
    """
    global _service_name, _endpoint, _application_version
    if not isinstance(app, str) or not app.strip():
        raise ValueError("app must be a non-empty string")
    if application_version not in (None, "1"):
        raise ValueError("application_version must be the string 1 or None")
    _service_name = app.strip()
    _application_version = application_version
    _endpoint = endpoint.strip() if isinstance(endpoint, str) else ""
    _ensure_worker()


class _Span:
    """A single recorded span.  Obtained via the :func:`span` context manager."""

    def __init__(
        self,
        name: str,
        *,
        model: Optional[str] = None,
        trace_id: str,
        parent_span_id: Optional[str] = None,
    ) -> None:
        self._name = name
        self._trace_id = trace_id
        self._span_id = _rand_hex(8)
        self._parent_span_id = parent_span_id
        self._start_ns = _now_ns()
        self._start_mono_ns = time.monotonic_ns()
        self._attrs: dict[str, dict] = {}
        self._error = False
        if model:
            self.set("gen_ai.operation.name", "chat")
            self.set("gen_ai.request.model", model)

    # ── Attribute helpers ─────────────────────────────────────────────────

    def tokens(
        self,
        *,
        input: Optional[int] = None,
        output: Optional[int] = None,
    ) -> "_Span":
        """Update the supplied token counts. Omitted counts stay unchanged."""
        if isinstance(input, int) and not isinstance(input, bool) and input >= 0:
            self.set("gen_ai.usage.input_tokens", input)
        if isinstance(output, int) and not isinstance(output, bool) and output >= 0:
            self.set("gen_ai.usage.output_tokens", output)
        return self

    def set(self, key: str, value: Any) -> "_Span":
        """Set or replace one attribute. Returns *self* for chaining."""
        if isinstance(key, str):
            self._attrs[key] = _otlp_attr(key, value)
        return self

    # ── OTLP serialisation ────────────────────────────────────────────────

    def _to_otlp(self) -> dict:
        end_ns = self._start_ns + max(0, time.monotonic_ns() - self._start_mono_ns)
        d: dict = {
            "traceId": self._trace_id,
            "spanId": self._span_id,
            "name": self._name,
            "kind": 1,  # SPAN_KIND_INTERNAL
            "startTimeUnixNano": str(self._start_ns),
            "endTimeUnixNano": str(end_ns),
            "attributes": list(self._attrs.values()),
            "status": {"code": 2 if self._error else 1},
        }
        if self._parent_span_id:
            d["parentSpanId"] = self._parent_span_id
        return d

    # ── Context manager protocol ──────────────────────────────────────────

    def __enter__(self) -> "_Span":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            self._error = True
            self.set("error.type", exc_type.__name__)
        _enqueue(self._to_otlp())


@contextmanager
def span(
    name: str,
    *,
    model: Optional[str] = None,
) -> Generator[_Span, None, None]:
    """Context manager that records a named span.

    Spans nested inside other ``span()`` blocks are automatically linked as
    children via ``parentSpanId`` and share the same ``traceId``.

    Example::

        with ct.span("plan", model="claude-opus-5") as s:
            result = llm.complete(prompt)
            s.tokens(input=1200, output=340)
    """
    _ensure_worker()
    stack = _current_stack()
    parent_span_id = stack[-1]._span_id if stack else None
    trace_id = stack[-1]._trace_id if stack else _rand_hex(16)

    sp = _Span(name, model=model, trace_id=trace_id, parent_span_id=parent_span_id)
    token = _span_stack.set(stack + (sp,))
    try:
        yield sp
    except GeneratorExit:
        # close() and aclose() unwind spans across a yield on a normal stop.
        raise
    except BaseException as exc:
        sp._error = True
        sp.set("error.type", type(exc).__name__)
        raise
    finally:
        _reset_stack(token, closing=sp)
        _enqueue(sp._to_otlp())


def tool_call(
    name: str,
    *,
    input: Optional[dict] = None,
    output: Optional[Any] = None,
    error: Optional[str] = None,
) -> None:
    """Record a tool invocation as a fire-and-forget span (no context manager needed).

    If called inside a :func:`span` block, the tool span is automatically
    linked as a child of the enclosing span.

    Example::

        ct.tool_call("read_file", input={"path": "/tmp/x"}, output="contents...")
    """
    _ensure_worker()
    stack = _current_stack()
    parent_span_id = stack[-1]._span_id if stack else None
    trace_id = stack[-1]._trace_id if stack else _rand_hex(16)

    sp = _Span(name, trace_id=trace_id, parent_span_id=parent_span_id)
    sp.set("gen_ai.operation.name", "execute_tool")
    sp.set("gen_ai.tool.name", name)
    if input is not None:
        try:
            serialized: Optional[str] = json.dumps(input, default=str, allow_nan=False)[:4096]
        except Exception:
            try:
                serialized = str(input)[:4096]
            except Exception:
                serialized = None
        if serialized is not None:
            sp.set("gen_ai.tool.input", serialized)
    if output is not None:
        try:
            sp.set("gen_ai.tool.output", str(output)[:4096])
        except Exception:
            pass
    if error is not None:
        sp._error = True
        sp.set("error.type", "tool_error")
    _enqueue(sp._to_otlp())


def _callable_name(func: Any) -> str:
    return getattr(func, "__qualname__", None) or getattr(func, "__name__", None) or type(func).__qualname__


def trace(func: Any) -> Any:
    """Decorator: wraps a callable in a :func:`span` automatically.

    The span name is the function's qualified name.

    Example::

        @ct.trace
        def handle(request):
            ...
    """
    span_name = _callable_name(func)
    # A partial's own __call__ hides whether the wrapped object awaits or yields.
    # Inspect the target, but invoke func to keep the bound arguments.
    target = func
    while (isinstance(target, functools.partial)
           and type(target).__call__ is functools.partial.__call__):
        target = target.func
    call_attr = getattr(target, "__call__", None)

    if inspect.isasyncgenfunction(target) or inspect.isasyncgenfunction(call_attr):
        @functools.wraps(func)
        async def _agen_wrapper(*args: Any, **kwargs: Any) -> Any:
            _ensure_worker()
            stack = _current_stack()
            parent_span_id = stack[-1]._span_id if stack else None
            trace_id = stack[-1]._trace_id if stack else _rand_hex(16)
            sp = _Span(span_name, trace_id=trace_id, parent_span_id=parent_span_id)
            agen = func(*args, **kwargs)
            # A nested span can stay open while the caller consumes an item.
            resume_stack = stack + (sp,)
            sent: Any = None
            pending_exc: Optional[BaseException] = None
            started = False
            try:
                while True:
                    tok = _span_stack.set(resume_stack)
                    try:
                        if pending_exc is not None:
                            exc_to_throw = pending_exc
                            pending_exc = None
                            item = await agen.athrow(exc_to_throw)
                        elif not started:
                            started = True
                            item = await agen.__anext__()
                        else:
                            item = await agen.asend(sent)
                    except StopAsyncIteration:
                        return
                    finally:
                        resume_stack = _current_stack()
                        _reset_stack(tok)
                    try:
                        sent = yield item
                    except GeneratorExit:
                        tok = _span_stack.set(resume_stack)
                        try:
                            await agen.aclose()
                        finally:
                            _reset_stack(tok)
                        raise
                    except BaseException as exc:
                        pending_exc = exc
            except GeneratorExit:
                raise
            except BaseException as exc:
                sp._error = True
                sp.set("error.type", type(exc).__name__)
                raise
            finally:
                _enqueue(sp._to_otlp())
        return _agen_wrapper

    if inspect.isgeneratorfunction(target) or inspect.isgeneratorfunction(call_attr):
        @functools.wraps(func)
        def _gen_wrapper(*args: Any, **kwargs: Any) -> Any:
            _ensure_worker()
            stack = _current_stack()
            parent_span_id = stack[-1]._span_id if stack else None
            trace_id = stack[-1]._trace_id if stack else _rand_hex(16)
            sp = _Span(span_name, trace_id=trace_id, parent_span_id=parent_span_id)
            gen = func(*args, **kwargs)
            # A nested span can stay open while the caller consumes an item.
            resume_stack = stack + (sp,)
            sent: Any = None
            pending_exc: Optional[BaseException] = None
            started = False
            try:
                while True:
                    tok = _span_stack.set(resume_stack)
                    try:
                        if pending_exc is not None:
                            exc_to_throw = pending_exc
                            pending_exc = None
                            item = gen.throw(exc_to_throw)
                        elif not started:
                            started = True
                            item = next(gen)
                        else:
                            item = gen.send(sent)
                    except StopIteration as stop:
                        return stop.value
                    finally:
                        resume_stack = _current_stack()
                        _reset_stack(tok)
                    try:
                        sent = yield item
                    except GeneratorExit:
                        tok = _span_stack.set(resume_stack)
                        try:
                            gen.close()
                        finally:
                            _reset_stack(tok)
                        raise
                    except BaseException as exc:
                        pending_exc = exc
            except GeneratorExit:
                raise
            except BaseException as exc:
                sp._error = True
                sp.set("error.type", type(exc).__name__)
                raise
            finally:
                _enqueue(sp._to_otlp())
        return _gen_wrapper

    if inspect.iscoroutinefunction(target) or inspect.iscoroutinefunction(call_attr):
        @functools.wraps(func)
        async def _async_wrapper(*args: Any, **kwargs: Any) -> Any:
            with span(span_name):
                return await func(*args, **kwargs)
        return _async_wrapper

    @functools.wraps(func)
    def _wrapper(*args: Any, **kwargs: Any) -> Any:
        with span(span_name):
            return func(*args, **kwargs)
    return _wrapper


__all__ = ["flush", "init", "span", "tool_call", "trace"]
