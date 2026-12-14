"""Token usage out of a provider reply, whole or streamed.

Pure and dependency-free. Two entry points:

* :func:`extract_usage` reads one decoded JSON reply.
* :class:`StreamUsage` is fed the bytes of a server-sent-events stream as the
  caller receives them and folds the usage the provider reports along the way.

Both answer the same dict: ``input_tokens``, ``output_tokens``,
``reasoning_tokens``, ``cache_read_tokens``, ``cache_write_tokens`` and
``reported``. ``reported`` is False when the provider sent no usage at all,
which is not the same as a reply that reported zero.

Token fields keep each provider's own meaning: OpenAI counts cached input
inside ``input_tokens``; Anthropic reports its cache counters in addition to
``input_tokens``. ``providers_pricing.estimate_event_cost_usd`` prices both.

Shapes read:

* OpenAI Chat Completions: ``usage.prompt_tokens`` / ``completion_tokens``,
  ``prompt_tokens_details.cached_tokens``,
  ``completion_tokens_details.reasoning_tokens``.
* OpenAI Responses: ``usage.input_tokens`` / ``output_tokens``,
  ``input_tokens_details.cached_tokens``,
  ``output_tokens_details.reasoning_tokens``.
* Anthropic Messages: ``usage.input_tokens`` / ``output_tokens``,
  ``cache_read_input_tokens``, ``cache_creation_input_tokens``.
* Gemini: ``usageMetadata.promptTokenCount`` / ``candidatesTokenCount``,
  ``cachedContentTokenCount``, ``thoughtsTokenCount``.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

FIELDS = (
    "input_tokens", "output_tokens", "reasoning_tokens",
    "cache_read_tokens", "cache_write_tokens",
)
OPENAI_LIKE = ("openai", "openrouter", "azure-openai")

# One partial line is all the stream reader ever holds. A line longer than
# this is discarded as it arrives rather than buffered.
MAX_LINE_BYTES = 1 << 20
_USAGE_MARKERS = (b'"usage"', b'"usageMetadata"')
_MODEL_MARKERS = (b'"model"', b'"modelVersion"')


def _normalize_provider(provider: Any) -> str:
    norm = str(provider or "").strip().lower()
    return "google" if norm == "gemini" else norm


def empty() -> Dict[str, Any]:
    out: Dict[str, Any] = {name: 0 for name in FIELDS}
    out["reported"] = False
    return out


def _count(value: Any) -> Optional[int]:
    """A token count, or None when the value is not one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _first(mapping: Any, *keys: str) -> Optional[int]:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        found = _count(mapping.get(key))
        if found is not None:
            return found
    return None


def _put(out: Dict[str, Any], name: str, value: Optional[int]) -> None:
    if value is not None:
        out[name] = value
        out["reported"] = True


def _from_usage_block(usage: Any, provider: str) -> Dict[str, Any]:
    out = empty()
    if not isinstance(usage, dict):
        return out
    provider = _normalize_provider(provider)
    if provider == "google":
        _put(out, "input_tokens", _first(usage, "promptTokenCount"))
        _put(out, "output_tokens", _first(usage, "candidatesTokenCount"))
        _put(out, "cache_read_tokens", _first(usage, "cachedContentTokenCount"))
        _put(out, "reasoning_tokens", _first(usage, "thoughtsTokenCount"))
        return out
    if provider == "anthropic":
        _put(out, "input_tokens", _first(usage, "input_tokens"))
        _put(out, "output_tokens", _first(usage, "output_tokens"))
        _put(out, "cache_read_tokens", _first(usage, "cache_read_input_tokens"))
        _put(out, "cache_write_tokens", _first(usage, "cache_creation_input_tokens"))
        _put(out, "reasoning_tokens", _first(
            usage, "thinking_tokens", "reasoning_tokens", "thinking_input_tokens"))
        return out
    # OpenAI-compatible: Chat Completions names first, then Responses names.
    _put(out, "input_tokens", _first(usage, "prompt_tokens", "input_tokens"))
    _put(out, "output_tokens", _first(usage, "completion_tokens", "output_tokens"))
    _put(out, "cache_read_tokens", _first(
        usage.get("prompt_tokens_details"), "cached_tokens"))
    if not out["cache_read_tokens"]:
        _put(out, "cache_read_tokens", _first(
            usage.get("input_tokens_details"), "cached_tokens"))
    _put(out, "reasoning_tokens", _first(
        usage.get("completion_tokens_details"), "reasoning_tokens"))
    if not out["reasoning_tokens"]:
        _put(out, "reasoning_tokens", _first(
            usage.get("output_tokens_details"), "reasoning_tokens"))
    return out


def extract_usage(body: Any, provider: str) -> Dict[str, Any]:
    """Usage from one decoded reply. Never raises."""
    try:
        if not isinstance(body, dict):
            return empty()
        norm = _normalize_provider(provider)
        key = "usageMetadata" if norm == "google" else "usage"
        return _from_usage_block(body.get(key), norm)
    except Exception:
        return empty()


def extract_usage_from_bytes(body_bytes: bytes, provider: str) -> Dict[str, Any]:
    if not body_bytes:
        return empty()
    try:
        return extract_usage(
            json.loads(body_bytes.decode("utf-8", errors="replace")), provider)
    except Exception:
        return empty()


class StreamUsage:
    """Fold usage out of a server-sent-events stream, one chunk at a time.

    ``feed`` never raises and never keeps more than one partial line. Call
    ``result()`` at any point for the usage seen so far.
    """

    def __init__(self, provider: str) -> None:
        self.provider = _normalize_provider(provider)
        self.model: Optional[str] = None
        self._usage = empty()
        self._partial = bytearray()
        self._skipping = False  # inside a line that exceeded MAX_LINE_BYTES

    def feed(self, chunk: Any) -> None:
        try:
            if not isinstance(chunk, (bytes, bytearray, memoryview)) or not chunk:
                return
            data = bytes(chunk)
            start = 0
            while True:
                end = data.find(b"\n", start)
                if end == -1:
                    self._keep(data[start:])
                    return
                piece = data[start:end]
                if self._skipping:
                    self._skipping = False
                    self._partial = bytearray()
                else:
                    self._line(bytes(self._partial) + piece)
                    self._partial = bytearray()
                start = end + 1
        except Exception:
            self._partial = bytearray()

    def finish(self) -> None:
        """Flush any trailing buffered SSE line on EOF. Never raises."""
        try:
            if not self._skipping and self._partial:
                self._line(bytes(self._partial))
        except Exception:
            pass
        finally:
            self._partial = bytearray()
            self._skipping = False

    def _keep(self, tail: bytes) -> None:
        if self._skipping:
            return
        if len(self._partial) + len(tail) > MAX_LINE_BYTES:
            self._partial = bytearray()
            self._skipping = True
            return
        self._partial += tail  # bytearray: amortised, not a copy per chunk

    def _line(self, line: bytes) -> None:
        if len(line) > MAX_LINE_BYTES:
            return
        line = line.strip()
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload.startswith(b"{"):
            return
        wants_model = self.model is None and any(m in payload for m in _MODEL_MARKERS)
        if not wants_model and not any(m in payload for m in _USAGE_MARKERS):
            return
        try:
            obj = json.loads(payload.decode("utf-8", errors="replace"))
        except ValueError:
            return
        if isinstance(obj, dict):
            self._fold(obj)

    def _fold(self, obj: Dict[str, Any]) -> None:
        # Responses wraps the reply: {"type": "response.completed", "response": {...}}.
        # Anthropic's message_start wraps it as {"message": {...}}.
        inner = obj.get("response") if isinstance(obj.get("response"), dict) else None
        if inner is None and isinstance(obj.get("message"), dict):
            inner = obj["message"]
        for source in (obj, inner):
            if not isinstance(source, dict):
                continue
            model = source.get("model") or source.get("modelVersion")
            if self.model is None and isinstance(model, str) and model:
                self.model = model
            seen = extract_usage(source, self.provider)
            if not seen["reported"]:
                continue
            self._usage["reported"] = True
            for name in FIELDS:
                # Later events carry cumulative or final figures, so a later
                # non-zero value replaces an earlier one. A later event that
                # omits a counter (Anthropic's message_delta has no input
                # count) leaves the earlier value standing.
                if seen[name]:
                    self._usage[name] = seen[name]

    def result(self) -> Dict[str, Any]:
        return dict(self._usage)
