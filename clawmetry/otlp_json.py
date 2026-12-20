"""clawmetry/otlp_json.py: stdlib OTLP/JSON decoder (issue #4781).

Why this exists
---------------
``opentelemetry-proto`` + ``protobuf`` live behind the ``otel`` extra, so a
default ``pip install clawmetry`` answered **501** to every OTLP request. The
receiver we advertise in the README was off for most users on first run.

Moving those deps into ``install_requires`` would fix it in one line, but adds
~5 MB and a famously version-sensitive dependency to every install, against the
minimal-dependency rule (flask + waitress + cryptography + duckdb).

OTLP has a JSON encoding, and JSON is the one format the standard library can
always read. This module parses it and returns objects that **duck-type the
protobuf message API** -- ``req.resource_spans[i].scope_spans[j].spans[k]`` with
``.attributes``, ``.start_time_unix_nano``, ``.HasField("status")``, and friends.
That way ``dashboard._process_otlp_traces`` / ``_process_otlp_logs`` and
``_otel_to_row`` run **unchanged** over either wire format: one mapper, one set
of semantics, no second code path to drift.

Encoding details the OTLP/JSON spec mandates (and that trip people up):
  * ``traceId`` / ``spanId`` / ``parentSpanId`` are lowercase hex STRINGS, not
    bytes. ``dashboard._hex`` passes strings through untouched.
  * 64-bit ints (``startTimeUnixNano``, ``intValue``) are STRINGS, because JSON
    numbers cannot hold int64 without precision loss.
  * enums (``kind``, ``status.code``) may arrive as an int OR as their proto
    name (``"SPAN_KIND_CLIENT"``, ``"STATUS_CODE_ERROR"``).
  * protobuf's canonical JSON is lowerCamelCase, but its parser also accepts the
    original snake_case field names, so we accept both.

Not covered: metrics. ``_process_otlp_metrics`` reaches into sum/gauge/
histogram/summary point types and is a bigger surface; it keeps the protobuf
requirement until its own issue lands. :func:`decode` raises
:class:`OtlpProtobufUnavailable` for it so the caller answers an honest 501.
"""
from __future__ import annotations

import gzip
import io
import json
import logging
import math
from typing import Any

logger = logging.getLogger("clawmetry.otlp_json")

__all__ = ["decode", "OtlpProtobufUnavailable"]


class OtlpProtobufUnavailable(Exception):
    """Raised when a payload can only be read with ``opentelemetry-proto``.

    The HTTP layer turns this into 501 with the install hint. It means "this
    encoding needs the extra", never "the payload was bad" (that is a 400).
    """


# Decompression cap. Same knob the protobuf receiver uses
# (``dashboard._OTLP_MAX_DECOMPRESSED``): a small compressed body must not be
# allowed to inflate into an OOM, and both wire formats must agree on the cap.
try:
    import os as _os
    _MAX_DECOMPRESSED = int(
        _os.environ.get("CLAWMETRY_OTLP_MAX_DECOMPRESSED_MB", "64")) * 1024 * 1024
except (TypeError, ValueError):
    _MAX_DECOMPRESSED = 64 * 1024 * 1024

# Enum names -> proto ints. The mappers index _OTEL_SPAN_KIND_NAMES /
# _OTEL_STATUS_CODE_NAMES by int, so normalise here.
_SPAN_KINDS = {
    "SPAN_KIND_UNSPECIFIED": 0,
    "SPAN_KIND_INTERNAL": 1,
    "SPAN_KIND_SERVER": 2,
    "SPAN_KIND_CLIENT": 3,
    "SPAN_KIND_PRODUCER": 4,
    "SPAN_KIND_CONSUMER": 5,
}
_STATUS_CODES = {
    "STATUS_CODE_UNSET": 0,
    "STATUS_CODE_OK": 1,
    "STATUS_CODE_ERROR": 2,
}


class _JsonNumber(float):
    """Keep the source spelling for exact integer evidence without changing
    the legacy mapper's float-compatible projection."""

    def __new__(cls, text):
        value = super().__new__(cls, text)
        value.lexeme = text
        return value


class _JsonObject(dict):
    """Retain duplicate-member evidence before last-wins dictionary reduction."""

    __slots__ = ("_duplicate_keys",)

    def __init__(self, pairs):
        super().__init__()
        duplicates = set()
        for key, value in pairs:
            if key in self:
                duplicates.add(key)
            self[key] = value
        self._duplicate_keys = frozenset(duplicates)


def _ambiguous_field(raw, names):
    return bool(set(names).intersection(getattr(raw, "_duplicate_keys", ()))) or sum(
        name in raw for name in names) > 1


def _structural_fields(raw, *groups):
    # Validate only fields known at this message level. Unknown OTLP fields
    # remain ignored, including their duplicates, as required by the protocol.
    if any(_ambiguous_field(raw, names) for names in groups):
        raise ValueError("OTLP trace structure has duplicate fields")


def _source_field(raw, *names):
    if _ambiguous_field(raw, names):
        return None, "duplicate_field"
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name], None
    return None, "not_supplied"


def _get(d: dict, *names, default=None):
    """First present key among ``names`` (camelCase and snake_case aliases)."""
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return default


def _seq(v) -> list:
    """Every repeated OTLP/JSON field, coerced to a list we can safely iterate.

    The per-item ``isinstance(x, dict)`` guards below only help once iteration
    has started. A body like ``{"resourceSpans": 3}`` is well-formed JSON, so it
    reaches the decoder and ``for r in 3`` raises TypeError -- which is not the
    ValueError this module documents, and not the 400 the OTLP receiver is
    supposed to answer. A scalar (or null, or an object) where OTLP specifies an
    array is simply a malformed batch: decode it as empty rather than crashing.
    """
    return v if isinstance(v, (list, tuple)) else []


def _try_int(v) -> int | None:
    """Parse an int64-safe integer; return None for None, bool, or non-finite values."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def _as_int(v, default: int = 0) -> int:
    """int64-safe coercion. OTLP/JSON ships these as strings."""
    parsed = _try_int(v)
    return default if parsed is None else parsed


def _try_float(v) -> float | None:
    """Parse a finite float; return None for None, bool, non-finite, or overflow."""
    if v is None or isinstance(v, bool):
        return None
    try:
        num = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _as_float(v, default: float = 0.0) -> float:
    parsed = _try_float(v)
    return default if parsed is None else parsed


def _as_bool(v, default: bool = False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no", ""):
            return False
        return default
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return default
        return bool(v)
    return default


def _as_enum(v, names: dict, default: int = 0) -> int:
    if v is None or isinstance(v, bool):
        return default
    if isinstance(v, str):
        key = v.strip()
        if not key:
            return default
        up = key.upper()
        if up in names:
            return names[up]
        parsed = _try_int(key)
        return default if parsed is None else parsed
    parsed = _try_int(v)
    return default if parsed is None else parsed


def _as_hex(v) -> str:
    """Ids are already lowercase hex strings in OTLP/JSON. ``_hex`` in
    dashboard.py returns non-bytes unchanged, so pass the string through and
    keep '' for absent ids (root spans rely on parent_span_id being falsy)."""
    if not v or isinstance(v, bool):
        return ""
    if isinstance(v, memoryview):
        return v.tobytes().hex()
    if isinstance(v, (bytes, bytearray)):
        return v.hex()
    if isinstance(v, str):
        return v.strip().lower()
    return ""


class _AnyValue:
    """Duck-type of the proto ``AnyValue``, for ``_otel_attr_value``.

    That helper probes ``HasField("string_value")`` and friends, then falls back
    to ``str(val)``. Arrays and kvlists have no scalar field, so they report no
    field and stringify as compact JSON -- structurally the same outcome the
    protobuf path produces for them.
    """

    __slots__ = ("string_value", "int_value", "double_value", "bool_value", "_present", "_raw")

    def __init__(self, raw: Any):
        self.string_value = ""
        self.int_value = 0
        self.double_value = 0.0
        self.bool_value = False
        self._present: str | None = None
        self._raw = raw
        if not isinstance(raw, dict):
            # A bare scalar is not spec-shaped, but tolerate it rather than
            # dropping the attribute (never crash on bad input).
            if isinstance(raw, bool):
                self.bool_value, self._present = raw, "bool_value"
            elif isinstance(raw, int):
                self.int_value, self._present = raw, "int_value"
            elif isinstance(raw, float):
                self.double_value = raw if math.isfinite(raw) else 0.0
                self._present = "double_value"
            elif raw is not None:
                self.string_value, self._present = str(raw), "string_value"
            return
        if "stringValue" in raw or "string_value" in raw:
            self.string_value = str(_get(raw, "stringValue", "string_value", default="") or "")
            self._present = "string_value"
        elif "intValue" in raw or "int_value" in raw:
            self.int_value = _as_int(_get(raw, "intValue", "int_value"))
            self._present = "int_value"
        elif "doubleValue" in raw or "double_value" in raw:
            self.double_value = _as_float(_get(raw, "doubleValue", "double_value"))
            self._present = "double_value"
        elif "boolValue" in raw or "bool_value" in raw:
            self.bool_value = _as_bool(_get(raw, "boolValue", "bool_value"), default=False)
            self._present = "bool_value"
        elif "bytesValue" in raw or "bytes_value" in raw:
            self.string_value = str(_get(raw, "bytesValue", "bytes_value", default="") or "")
            self._present = "string_value"

    @property
    def nonfinite_double(self) -> str | None:
        """Keep the ProtoJSON spelling separate from the finite double_value default."""
        if self._present == "double_value" and isinstance(self._raw, dict):
            value = _get(self._raw, "doubleValue", "double_value")
            if value in ("NaN", "Infinity", "-Infinity"):
                return value
        return None

    def HasField(self, name: str) -> bool:  # noqa: N802 - mirrors the proto API
        return self._present == name

    def __str__(self) -> str:
        if self._present == "string_value":
            return self.string_value
        try:
            return json.dumps(_plain_value(self._raw), separators=(",", ":"))
        except Exception:
            return str(self._raw)


def _plain_value(raw: Any) -> Any:
    """Recursively reduce an AnyValue dict to plain Python, for arrays/kvlists."""
    if not isinstance(raw, dict):
        return raw
    if "stringValue" in raw or "string_value" in raw:
        return _get(raw, "stringValue", "string_value", default="")
    if "intValue" in raw or "int_value" in raw:
        return _as_int(_get(raw, "intValue", "int_value"))
    if "doubleValue" in raw or "double_value" in raw:
        return _as_float(_get(raw, "doubleValue", "double_value"))
    if "boolValue" in raw or "bool_value" in raw:
        return _as_bool(_get(raw, "boolValue", "bool_value"), default=False)
    if "bytesValue" in raw or "bytes_value" in raw:
        return str(_get(raw, "bytesValue", "bytes_value", default="") or "")
    arr = _get(raw, "arrayValue", "array_value")
    if isinstance(arr, dict):
        return [_plain_value(v) for v in _seq(arr.get("values"))]
    kv = _get(raw, "kvlistValue", "kvlist_value")
    if isinstance(kv, dict):
        return {
            str(item.get("key", "")): _plain_value(item.get("value"))
            for item in _seq(kv.get("values"))
            if isinstance(item, dict)
        }
    return raw


class _KeyValue:
    __slots__ = ("key", "value", "_issue", "_key_ambiguous")

    def __init__(self, raw: dict):
        self.key = str(raw.get("key", "") or "")
        self.value = _AnyValue(raw.get("value"))
        self._key_ambiguous = _ambiguous_field(raw, ("key",))
        self._issue = ("duplicate_keyvalue_field" if any(
            _ambiguous_field(raw, (name,)) for name in ("key", "value")) else "")


def _attrs(raw_list) -> list:
    out = []
    for item in _seq(raw_list):
        if isinstance(item, dict) and (item.get("key") or _ambiguous_field(item, ("key",))):
            out.append(_KeyValue(item))
    return out


class _Status:
    __slots__ = ("code", "message", "_raw")

    def __init__(self, raw: dict):
        self._raw = raw
        self.code = _as_enum(raw.get("code"), _STATUS_CODES)
        self.message = str(raw.get("message", "") or "")


class _SpanEvent:
    __slots__ = ("time_unix_nano", "name", "attributes")

    def __init__(self, raw: dict):
        self.time_unix_nano = _as_int(_get(raw, "timeUnixNano", "time_unix_nano"))
        self.name = str(raw.get("name", "") or "")
        self.attributes = _attrs(raw.get("attributes"))


class _SpanLink:
    __slots__ = ("trace_id", "span_id", "attributes")

    def __init__(self, raw: dict):
        self.trace_id = _as_hex(_get(raw, "traceId", "trace_id"))
        self.span_id = _as_hex(_get(raw, "spanId", "span_id"))
        self.attributes = _attrs(raw.get("attributes"))


class _Span:
    __slots__ = (
        "trace_id", "span_id", "parent_span_id", "name", "kind",
        "start_time_unix_nano", "end_time_unix_nano",
        "attributes", "events", "links", "status", "_has_status",
        "_raw_start_time", "_raw_start_issue", "_raw_end_time", "_raw_end_issue",
    )

    def __init__(self, raw: dict):
        _structural_fields(raw, ("traceId", "trace_id"), ("spanId", "span_id"),
                           ("parentSpanId", "parent_span_id"), ("name",), ("kind",),
                           ("attributes",), ("events",), ("links",), ("status",))
        self.trace_id = _as_hex(_get(raw, "traceId", "trace_id"))
        self.span_id = _as_hex(_get(raw, "spanId", "span_id"))
        self.parent_span_id = _as_hex(_get(raw, "parentSpanId", "parent_span_id"))
        self.name = str(raw.get("name", "") or "")
        self.kind = _as_enum(raw.get("kind"), _SPAN_KINDS)
        self.start_time_unix_nano = _as_int(
            _get(raw, "startTimeUnixNano", "start_time_unix_nano"))
        self.end_time_unix_nano = _as_int(
            _get(raw, "endTimeUnixNano", "end_time_unix_nano"))
        self._raw_start_time, self._raw_start_issue = _source_field(
            raw, "startTimeUnixNano", "start_time_unix_nano")
        self._raw_end_time, self._raw_end_issue = _source_field(
            raw, "endTimeUnixNano", "end_time_unix_nano")
        self.attributes = _attrs(raw.get("attributes"))
        self.events = [_SpanEvent(e) for e in _seq(raw.get("events")) if isinstance(e, dict)]
        self.links = [_SpanLink(ln) for ln in _seq(raw.get("links")) if isinstance(ln, dict)]
        raw_status = raw.get("status")
        self._has_status = isinstance(raw_status, dict)
        self.status = _Status(raw_status if self._has_status else {})

    def HasField(self, name: str) -> bool:  # noqa: N802 - mirrors the proto API
        if name == "status":
            return self._has_status
        return False


class _LogRecord:
    __slots__ = ("time_unix_nano", "observed_time_unix_nano", "event_name",
                 "severity_text", "severity_number", "trace_id", "span_id",
                 "body", "attributes")

    def __init__(self, raw: dict):
        self.time_unix_nano = _as_int(_get(raw, "timeUnixNano", "time_unix_nano"))
        # WO-7: the record's own clock is what the intake path stores, and an
        # exporter that sets only observedTimeUnixNano (legal per the OTLP/JSON
        # spec) used to fall through to receipt time here — misdating every
        # batched or retried delivery as "now".
        self.observed_time_unix_nano = _as_int(
            _get(raw, "observedTimeUnixNano", "observed_time_unix_nano"))
        self.event_name = str(_get(raw, "eventName", "event_name", default="") or "")
        self.severity_text = str(_get(raw, "severityText", "severity_text", default="") or "")
        self.severity_number = _as_int(_get(raw, "severityNumber", "severity_number"))
        self.trace_id = _as_hex(_get(raw, "traceId", "trace_id"))
        self.span_id = _as_hex(_get(raw, "spanId", "span_id"))
        body = raw.get("body")
        self.body = _plain_value(body) if isinstance(body, dict) else body
        self.attributes = _attrs(raw.get("attributes"))


class _Resource:
    __slots__ = ("attributes",)

    def __init__(self, raw: dict):
        _structural_fields(raw, ("attributes",))
        self.attributes = _attrs(raw.get("attributes"))


class _Scope:
    """The instrumentation scope (``scope.name`` / ``scope.version``). Read to
    recognise telemetry by the library that emitted it: LiteLLM's proxy exports
    every span under the ``litellm`` scope (REQ-OBS-GWY-001), and the protobuf
    decoder already exposed it, so an OTLP/JSON exporter must too."""
    __slots__ = ("name", "version", "_raw")

    def __init__(self, raw: dict, *, strict: bool = True):
        if strict:
            _structural_fields(raw, ("name",), ("version",), ("attributes",))
        self._raw = raw
        self.name = str(raw.get("name") or "")
        self.version = str(raw.get("version") or "")


class _ScopeSpans:
    __slots__ = ("scope", "spans", "schema_url")

    def __init__(self, raw: dict):
        _structural_fields(raw, ("scope",), ("spans",), ("schemaUrl", "schema_url"))
        scope = raw.get("scope")
        self.scope = _Scope(scope if isinstance(scope, dict) else {})
        self.schema_url = _get(raw, "schemaUrl", "schema_url", default="")
        self.spans = [_Span(s) for s in _seq(raw.get("spans")) if isinstance(s, dict)]


class _ScopeLogs:
    __slots__ = ("scope", "log_records", "schema_url")

    def __init__(self, raw: dict):
        scope = raw.get("scope")
        self.scope = _Scope(scope if isinstance(scope, dict) else {}, strict=False)
        self.schema_url = _get(raw, "schemaUrl", "schema_url", default="")
        records = _seq(_get(raw, "logRecords", "log_records"))
        self.log_records = [_LogRecord(r) for r in records if isinstance(r, dict)]


class _ResourceSpans:
    __slots__ = ("resource", "scope_spans", "schema_url")

    def __init__(self, raw: dict):
        _structural_fields(raw, ("resource",), ("scopeSpans", "scope_spans"),
                           ("schemaUrl", "schema_url"))
        self.schema_url = _get(raw, "schemaUrl", "schema_url", default="")
        res = raw.get("resource")
        self.resource = _Resource(res) if isinstance(res, dict) else None
        scopes = _seq(_get(raw, "scopeSpans", "scope_spans"))
        self.scope_spans = [_ScopeSpans(s) for s in scopes if isinstance(s, dict)]


class _ResourceLogs:
    __slots__ = ("resource", "scope_logs")

    def __init__(self, raw: dict):
        res = raw.get("resource")
        self.resource = _Resource(res) if isinstance(res, dict) else None
        scopes = _seq(_get(raw, "scopeLogs", "scope_logs"))
        self.scope_logs = [_ScopeLogs(s) for s in scopes if isinstance(s, dict)]


class _NumberDataPoint:
    """One ``NumberDataPoint`` (sum / gauge) or ``HistogramDataPoint``.

    Duck-types the protobuf fields ``dashboard._get_dp_value`` and
    ``_get_dp_attrs`` read: ``as_int`` / ``as_double`` for numbers,
    ``sum`` / ``count`` for histograms, ``attributes``, ``time_unix_nano``.
    OTLP/JSON encodes ``asInt`` as a STRING (int64) and ``asDouble`` as a
    number; both aliases and both spellings are accepted.
    """
    __slots__ = ("as_int", "as_double", "sum", "count", "attributes",
                 "time_unix_nano", "start_time_unix_nano", "_present")

    def __init__(self, raw: dict):
        parsed_int = _try_int(_get(raw, "asInt", "as_int"))
        parsed_dbl = _try_float(_get(raw, "asDouble", "as_double"))
        parsed_sum = _try_float(raw.get("sum"))
        parsed_cnt = _try_int(raw.get("count"))
        self._present = {
            "as_int": parsed_int is not None,
            "as_double": parsed_dbl is not None,
            "sum": parsed_sum is not None,
            "count": parsed_cnt is not None,
        }
        self.as_int = 0 if parsed_int is None else parsed_int
        self.as_double = 0.0 if parsed_dbl is None else parsed_dbl
        self.sum = 0.0 if parsed_sum is None else parsed_sum
        self.count = 0 if parsed_cnt is None else parsed_cnt
        self.attributes = _attrs(raw.get("attributes"))
        self.time_unix_nano = _as_int(_get(raw, "timeUnixNano", "time_unix_nano"))
        self.start_time_unix_nano = _as_int(
            _get(raw, "startTimeUnixNano", "start_time_unix_nano"))

    def HasField(self, name: str) -> bool:  # noqa: N802 - mirrors the proto API
        return bool(self._present.get(name))


_AGG_TEMPORALITY = {
    "AGGREGATION_TEMPORALITY_UNSPECIFIED": 0,
    "AGGREGATION_TEMPORALITY_DELTA": 1,
    "AGGREGATION_TEMPORALITY_CUMULATIVE": 2,
}


class _MetricData:
    """The ``sum`` / ``gauge`` / ``histogram`` / ``summary`` container.
    ``aggregation_temporality`` is kept (sum / histogram) so the mapper can
    refuse to add a CUMULATIVE running total to a tile."""
    __slots__ = ("data_points", "aggregation_temporality", "is_monotonic")

    def __init__(self, raw: dict):
        pts = _seq(_get(raw, "dataPoints", "data_points"))
        self.data_points = [_NumberDataPoint(x) for x in pts if isinstance(x, dict)]
        self.aggregation_temporality = _as_enum(
            _get(raw, "aggregationTemporality", "aggregation_temporality"),
            _AGG_TEMPORALITY)
        self.is_monotonic = _as_bool(_get(raw, "isMonotonic", "is_monotonic"), default=False)


class _Metric:
    """One OTLP Metric. ``HasField("sum"|"gauge"|"histogram"|"summary")``
    mirrors the proto oneof so ``dashboard._get_data_points`` runs unchanged."""
    __slots__ = ("name", "description", "unit", "_kinds")

    _KIND_NAMES = ("sum", "gauge", "histogram", "summary",
                   "exponentialHistogram", "exponential_histogram")

    def __init__(self, raw: dict):
        self.name = str(raw.get("name", "") or "")
        self.description = str(raw.get("description", "") or "")
        self.unit = str(raw.get("unit", "") or "")
        self._kinds = {}
        for k in self._KIND_NAMES:
            v = raw.get(k)
            if isinstance(v, dict):
                key = "exponential_histogram" if k.startswith("exponential") else k
                self._kinds[key] = _MetricData(v)

    def HasField(self, name: str) -> bool:  # noqa: N802 - mirrors the proto API
        return name in self._kinds

    def __getattr__(self, name):
        # Only reached for names NOT in __slots__ (sum / gauge / ...).
        kinds = object.__getattribute__(self, "_kinds")
        if name in kinds:
            return kinds[name]
        if name in ("sum", "gauge", "histogram", "summary", "exponential_histogram"):
            return _MetricData({})
        raise AttributeError(name)


class _ScopeMetrics:
    __slots__ = ("scope", "metrics", "schema_url")

    def __init__(self, raw: dict):
        scope = raw.get("scope")
        self.scope = _Scope(scope if isinstance(scope, dict) else {}, strict=False)
        self.schema_url = _get(raw, "schemaUrl", "schema_url", default="")
        self.metrics = [_Metric(m) for m in _seq(raw.get("metrics")) if isinstance(m, dict)]


class _ResourceMetrics:
    __slots__ = ("resource", "scope_metrics")

    def __init__(self, raw: dict):
        res = raw.get("resource")
        self.resource = _Resource(res) if isinstance(res, dict) else None
        scopes = _seq(_get(raw, "scopeMetrics", "scope_metrics"))
        self.scope_metrics = [_ScopeMetrics(s) for s in scopes if isinstance(s, dict)]


class _MetricsRequest:
    __slots__ = ("resource_metrics",)

    def __init__(self, raw: dict):
        items = _seq(_get(raw, "resourceMetrics", "resource_metrics"))
        self.resource_metrics = [_ResourceMetrics(r) for r in items if isinstance(r, dict)]


class _TraceRequest:
    __slots__ = ("resource_spans",)

    def __init__(self, raw: dict):
        _structural_fields(raw, ("resourceSpans", "resource_spans"))
        items = _seq(_get(raw, "resourceSpans", "resource_spans"))
        self.resource_spans = [_ResourceSpans(r) for r in items if isinstance(r, dict)]


class _LogsRequest:
    __slots__ = ("resource_logs",)

    def __init__(self, raw: dict):
        items = _seq(_get(raw, "resourceLogs", "resource_logs"))
        self.resource_logs = [_ResourceLogs(r) for r in items if isinstance(r, dict)]


def _gunzip(data: bytes) -> bytes:
    """Bounded gunzip. A 1 KB body must not inflate into an OOM.

    A body that claims ``Content-Encoding: gzip`` and is not gzip raises
    ``BadGzipFile`` (an OSError), and a truncated one raises ``EOFError`` --
    neither of which is the ValueError this module documents, so both are
    translated here. Without that, "malformed request body" reached callers as
    an error class they had no reason to catch.
    """
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            out = gz.read(_MAX_DECOMPRESSED + 1)
    except (OSError, EOFError) as e:
        raise ValueError(f"malformed gzip body: {e}") from e
    if len(out) > _MAX_DECOMPRESSED:
        raise ValueError("OTLP/JSON payload exceeds decompression cap")
    return out


def decode(payload, kind: str, content_encoding: str | None = None):
    """Decode an OTLP/JSON body into a protobuf-shaped request object.

    Args:
      payload: raw request body (bytes or str), optionally gzipped.
      kind: ``"traces"``, ``"logs"`` or ``"metrics"``. Metrics gained a
        JSON shape for Claude Code's native exporter (WO-57), which sends all
        three signals as OTLP/JSON when told ``http/json``; before that a
        vanilla install answered 501 to every metrics batch.
      content_encoding: the request's ``Content-Encoding`` header.

    Raises:
      ValueError: on a malformed body (the caller turns this into a 400).
    """
    if kind not in ("traces", "logs", "metrics"):
        raise ValueError(f"unknown OTLP kind: {kind}")

    if payload is None:
        payload = ""
    elif isinstance(payload, memoryview):
        payload = payload.tobytes()
    elif not isinstance(payload, (bytes, bytearray, str)):
        raise ValueError("OTLP/JSON payload must be bytes or str")

    if "gzip" in (content_encoding or "").lower():
        payload = _gunzip(payload if isinstance(payload, (bytes, bytearray)) else
                          payload.encode("utf-8"))
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8-sig")
    elif payload.startswith("\ufeff"):
        payload = payload.lstrip("\ufeff")
    raw = json.loads(payload or "{}", parse_float=_JsonNumber,
                     object_pairs_hook=_JsonObject)
    if not isinstance(raw, dict):
        raise ValueError("OTLP/JSON body must be an object")

    if kind == "traces":
        return _TraceRequest(raw)
    if kind == "metrics":
        return _MetricsRequest(raw)
    return _LogsRequest(raw)
