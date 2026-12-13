"""Pass-through taps that let the interceptor see a streamed reply.

A ``stream=True`` call cannot be read ahead of the caller: that would turn
token-by-token delivery into a blocking wait. These taps sit where the caller
already pulls bytes, hand every chunk on unchanged and in order, and give a
copy to a :class:`Recorder`. The recorder reports once, when the stream is
exhausted, closed, raises, or is garbage collected.

Nothing here may raise into the caller's code or change a byte it receives.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from clawmetry.interceptor_usage import StreamUsage, empty


class Recorder:
    """Collect usage from a stream and report it exactly once."""

    def __init__(self, provider: str, on_done: Callable[[Dict[str, Any], Optional[str], bool], None]) -> None:
        self._reader: Optional[StreamUsage] = StreamUsage(provider)
        self._on_done = on_done
        self._done = False
        self._lock = threading.Lock()

    def disable(self) -> None:
        """Stop parsing (an encoded body); the call is still reported."""
        self._reader = None

    def feed(self, chunk: Any) -> None:
        reader = self._reader
        if reader is not None and not self._done:
            reader.feed(chunk)

    def finish(self, complete: bool) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
        try:
            reader = self._reader
            usage = reader.result() if reader is not None else empty()
            model = reader.model if reader is not None else None
            self._on_done(usage, model, bool(complete))
        except Exception:
            pass

    def __del__(self) -> None:  # a stream nobody finished or closed
        try:
            self.finish(False)
        except Exception:
            pass


def _encoded(headers: Any) -> bool:
    try:
        value = str(headers.get("content-encoding") or "").strip().lower()
    except Exception:
        return False
    return value not in ("", "identity")


def tap_httpx(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.stream`` (sync). Leaves the response alone on any doubt."""
    import httpx

    inner = response.stream
    if not isinstance(inner, httpx.SyncByteStream):
        recorder.finish(False)
        return
    if _encoded(response.headers):
        recorder.disable()  # raw bytes are compressed; do not guess

    class _Tap(httpx.SyncByteStream):
        def __iter__(self):
            try:
                for chunk in inner:
                    recorder.feed(chunk)
                    yield chunk
            except BaseException:
                recorder.finish(False)
                raise
            recorder.finish(True)

        def close(self) -> None:
            try:
                inner.close()
            finally:
                recorder.finish(False)

    response.stream = _Tap()


def tap_httpx_async(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.stream`` (async)."""
    import httpx

    inner = response.stream
    if not isinstance(inner, httpx.AsyncByteStream):
        recorder.finish(False)
        return
    if _encoded(response.headers):
        recorder.disable()

    class _Tap(httpx.AsyncByteStream):
        async def __aiter__(self):
            try:
                async for chunk in inner:
                    recorder.feed(chunk)
                    yield chunk
            except BaseException:
                recorder.finish(False)
                raise
            recorder.finish(True)

        async def aclose(self) -> None:
            try:
                await inner.aclose()
            finally:
                recorder.finish(False)

    response.stream = _Tap()


class _RawTap:
    """Stand in for ``requests.Response.raw``; everything else is delegated."""

    def __init__(self, raw: Any, recorder: Recorder, feed_reads: bool) -> None:
        self._cm_raw = raw
        self._cm_recorder = recorder
        self._cm_feed_reads = feed_reads

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cm_raw, name)

    def stream(self, amt: Any = 2 ** 16, decode_content: Any = None):
        recorder = self._cm_recorder
        try:
            for chunk in self._cm_raw.stream(amt, decode_content=decode_content):
                # Only decoded bytes are readable; requests asks for them.
                if decode_content or self._cm_feed_reads:
                    recorder.feed(chunk)
                yield chunk
        except BaseException:
            recorder.finish(False)
            raise
        recorder.finish(True)

    def read(self, *args: Any, **kwargs: Any) -> Any:
        recorder = self._cm_recorder
        try:
            data = self._cm_raw.read(*args, **kwargs)
        except BaseException:
            recorder.finish(False)
            raise
        if self._cm_feed_reads or kwargs.get("decode_content"):
            recorder.feed(data)
        asked = args[0] if args else kwargs.get("amt")
        if not data and asked != 0:
            recorder.finish(True)
        return data

    def close(self) -> Any:
        try:
            return self._cm_raw.close()
        finally:
            self._cm_recorder.finish(False)

    def release_conn(self) -> Any:
        try:
            return self._cm_raw.release_conn()
        finally:
            self._cm_recorder.finish(False)

    def __iter__(self):
        return iter(self._cm_raw)


def tap_requests(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.raw`` of a ``stream=True`` requests response."""
    raw = getattr(response, "raw", None)
    if raw is None or not hasattr(raw, "stream"):
        recorder.finish(False)
        return
    response.raw = _RawTap(raw, recorder, feed_reads=not _encoded(response.headers))
