"""Pass-through taps that let the interceptor see a streamed reply.

A ``stream=True`` call cannot be read ahead of the caller: that would turn
token-by-token delivery into a blocking wait. These taps sit where the caller
already pulls bytes, hand every chunk on unchanged and in order, and give a
copy to a :class:`Recorder`. The recorder reports once, when the stream is
exhausted, closed or raises.

A stream that is dropped without being finished or closed is reported later:
its finalizer only parks the result on a lock-free queue, and the next
recorded call (or interpreter exit) writes it. A finalizer can run inside
any allocation, including one made while the writer's lock is held, so it
must never write.

Nothing here may raise into the caller's code or change a byte it receives.
"""
from __future__ import annotations

import atexit
import threading
from collections import deque
from typing import Any, Callable, Dict, Optional

from clawmetry.interceptor_usage import StreamUsage, empty

_ABANDONED: "deque" = deque()  # (on_done, usage, model); append/popleft are atomic


def drain_abandoned() -> int:
    """Report streams whose owner dropped them. Never raises."""
    count = 0
    while True:
        try:
            on_done, usage, model = _ABANDONED.popleft()
        except IndexError:
            return count
        try:
            on_done(usage, model, False)
            count += 1
        except Exception:
            pass


atexit.register(drain_abandoned)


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

    def cancel(self) -> None:
        """Report nothing (another recorder already owns this reply)."""
        with self._lock:
            self._done = True

    def feed(self, chunk: Any) -> None:
        reader = self._reader
        if reader is not None and not self._done:
            reader.feed(chunk)

    def _outcome(self):
        reader = self._reader
        if reader is None:
            return empty(), None
        reader.finish()
        return reader.result(), reader.model

    def finish(self, complete: bool) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
        try:
            usage, model = self._outcome()
            self._on_done(usage, model, bool(complete))
        except Exception:
            pass

    def __del__(self) -> None:  # a stream nobody finished or closed
        try:
            if self._done:
                return
            self._done = True
            usage, model = self._outcome()
            _ABANDONED.append((self._on_done, usage, model))
        except Exception:
            pass


def _encoded(headers: Any) -> bool:
    try:
        value = str(headers.get("content-encoding") or "").strip().lower()
    except Exception:
        return False
    return value not in ("", "identity")


_HTTPX_TAPS: Dict[str, Any] = {}


def _httpx_taps() -> Dict[str, Any]:
    """The two tap classes, built once (a class per call is cyclic garbage
    that only the collector can free)."""
    if _HTTPX_TAPS:
        return _HTTPX_TAPS
    import httpx

    class _SyncTap(httpx.SyncByteStream):
        def __init__(self, inner: Any, recorder: Recorder) -> None:
            self._cm_inner = inner
            self._cm_recorder = recorder

        def __iter__(self):
            recorder = self._cm_recorder
            try:
                for chunk in self._cm_inner:
                    recorder.feed(chunk)
                    yield chunk
            except BaseException:
                recorder.finish(False)
                raise
            recorder.finish(True)

        def close(self) -> None:
            try:
                self._cm_inner.close()
            finally:
                self._cm_recorder.finish(False)

    class _AsyncTap(httpx.AsyncByteStream):
        def __init__(self, inner: Any, recorder: Recorder) -> None:
            self._cm_inner = inner
            self._cm_recorder = recorder

        async def __aiter__(self):
            recorder = self._cm_recorder
            try:
                async for chunk in self._cm_inner:
                    recorder.feed(chunk)
                    yield chunk
            except BaseException:
                recorder.finish(False)
                raise
            recorder.finish(True)

        async def aclose(self) -> None:
            try:
                await self._cm_inner.aclose()
            finally:
                self._cm_recorder.finish(False)

    _HTTPX_TAPS.update(sync=_SyncTap, asynchronous=_AsyncTap,
                       sync_base=httpx.SyncByteStream, async_base=httpx.AsyncByteStream)
    return _HTTPX_TAPS


def _already_read(response: Any, recorder: Recorder) -> bool:
    """A hook read the body before the caller saw the response: there is no
    stream left to watch, so account for the body that was read."""
    try:
        if not (response.is_stream_consumed or response.is_closed):
            return False
    except Exception:
        return False
    try:
        recorder.feed(response.content)  # decoded by httpx
        recorder.finish(True)
    except Exception:
        recorder.finish(False)
    return True


def tap_httpx(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.stream`` (sync). Leaves the response alone on any doubt."""
    taps = _httpx_taps()
    inner = getattr(response, "stream", None)
    if isinstance(inner, taps["sync"]):
        recorder.cancel()  # a redirect hop already tapped this reply
        return
    if _already_read(response, recorder):
        return
    if not isinstance(inner, taps["sync_base"]):
        recorder.finish(False)
        return
    if _encoded(response.headers):
        recorder.disable()  # raw bytes are compressed; do not guess
    response.stream = taps["sync"](inner, recorder)


def tap_httpx_async(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.stream`` (async)."""
    taps = _httpx_taps()
    inner = getattr(response, "stream", None)
    if isinstance(inner, taps["asynchronous"]):
        recorder.cancel()  # a redirect hop already tapped this reply
        return
    if _already_read(response, recorder):
        return
    if not isinstance(inner, taps["async_base"]):
        recorder.finish(False)
        return
    if _encoded(response.headers):
        recorder.disable()
    response.stream = taps["asynchronous"](inner, recorder)


class _RawTap:
    """Stand in for ``requests.Response.raw``.

    Reads and writes of every attribute this class does not define go to the
    real object, so ``raw.decode_content = True`` still reaches urllib3.
    """

    def __init__(self, raw: Any, recorder: Recorder, feed_reads: bool) -> None:
        object.__setattr__(self, "_cm_raw", raw)
        object.__setattr__(self, "_cm_recorder", recorder)
        object.__setattr__(self, "_cm_feed_reads", feed_reads)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cm_raw, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._cm_raw, name, value)

    def _cm_readable(self, decode: Any = None) -> bool:
        """Are the bytes about to be handed over plain text?"""
        if self._cm_feed_reads or decode:
            return True
        return decode is None and bool(getattr(self._cm_raw, "decode_content", False))

    def stream(self, amt: Any = 2 ** 16, decode_content: Any = None):
        recorder = self._cm_recorder
        readable = self._cm_readable(decode_content)
        try:
            for chunk in self._cm_raw.stream(amt, decode_content=decode_content):
                if readable:
                    recorder.feed(chunk)
                yield chunk
        except BaseException:
            recorder.finish(False)
            raise
        recorder.finish(True)

    def _cm_read(self, method: str, args: Any, kwargs: Any) -> Any:
        recorder = self._cm_recorder
        try:
            data = getattr(self._cm_raw, method)(*args, **kwargs)
        except BaseException:
            recorder.finish(False)
            raise
        decode = args[1] if len(args) > 1 else kwargs.get("decode_content")
        if self._cm_readable(decode):
            recorder.feed(data)
        asked = args[0] if args else kwargs.get("amt")
        read_all = asked is None or (
            isinstance(asked, int) and not isinstance(asked, bool) and asked < 0
        )
        if method == "read" and read_all:
            recorder.finish(True)  # one read of everything
        elif not data and asked != 0:
            recorder.finish(True)
        return data

    def read(self, *args: Any, **kwargs: Any) -> Any:
        return self._cm_read("read", args, kwargs)

    def read1(self, *args: Any, **kwargs: Any) -> Any:
        return self._cm_read("read1", args, kwargs)

    def readline(self, *args: Any, **kwargs: Any) -> Any:
        recorder = self._cm_recorder
        try:
            line = self._cm_raw.readline(*args, **kwargs)
        except BaseException:
            recorder.finish(False)
            raise
        if self._cm_readable():
            recorder.feed(line)
        asked = args[0] if args else kwargs.get("size", kwargs.get("limit"))
        if not line and asked != 0:
            recorder.finish(True)
        return line

    def readlines(self, *args: Any, **kwargs: Any) -> Any:
        recorder = self._cm_recorder
        try:
            lines = self._cm_raw.readlines(*args, **kwargs)
        except BaseException:
            recorder.finish(False)
            raise
        if self._cm_readable():
            for line in lines:
                recorder.feed(line)
        hint = args[0] if args else kwargs.get("hint")
        read_all = hint is None or (
            isinstance(hint, int) and not isinstance(hint, bool) and hint <= 0
        )
        if read_all or not lines:
            recorder.finish(True)
        return lines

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

    def __enter__(self) -> Any:
        self._cm_raw.__enter__()
        return self

    def __exit__(self, *exc: Any) -> Any:
        try:
            return self._cm_raw.__exit__(*exc)
        finally:
            self._cm_recorder.finish(False)

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> Any:
        recorder = self._cm_recorder
        try:
            line = next(self._cm_raw)
        except StopIteration:
            recorder.finish(True)
            raise
        except BaseException:
            recorder.finish(False)
            raise
        if self._cm_readable():
            recorder.feed(line)
        return line


def tap_requests(response: Any, recorder: Recorder) -> None:
    """Wrap ``response.raw`` of a ``stream=True`` requests response."""
    raw = getattr(response, "raw", None)
    if isinstance(raw, _RawTap):
        recorder.cancel()  # a redirect hop already tapped this reply
        return
    if raw is None or not hasattr(raw, "stream"):
        recorder.finish(False)
        return
    response.raw = _RawTap(raw, recorder, feed_reads=not _encoded(response.headers))
