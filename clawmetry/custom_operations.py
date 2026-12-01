"""Pure, bounded identity and numeric evidence for custom OTLP operations.

This module performs no configuration, storage, pricing or network access.
Accepted scalars serialize as decimal strings so JSON/JavaScript cannot round
large counts before the daemon validates them. Missing evidence is never zero.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

CONTRACT = "custom-operation/1"
PRODUCER_DOMAIN = "custom-otlp-trace-v1"
INT64_MAX = (1 << 63) - 1
UINT64_MAX = (1 << 64) - 1
IDENTITY_BYTES = 4096
TEXT_BYTES = 1024
NUMBER_CHARS = 128
MAX_FIELD_OCCURRENCES = 16
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")
_ABSENT = object()

# Only structural identity, model and measurement evidence is captured. Content
# and arbitrary attributes never enter the accounting companion.
TOKEN_ALIASES = {
    "input": ("gen_ai.usage.input_tokens", "llm.token_count.prompt",
              "llm.usage.prompt_tokens", "input_tokens", "prompt_tokens", "tokens.input"),
    "output": ("gen_ai.usage.output_tokens", "llm.token_count.completion",
               "llm.usage.completion_tokens", "output_tokens", "completion_tokens", "tokens.output"),
    "total": ("gen_ai.usage.total_tokens", "llm.token_count.total",
              "llm.usage.total_tokens", "total_tokens"),
    "cache_read": ("gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cache_read_input_tokens",
                   "llm.token_count.prompt_details.cache_read", "cache_read_input_tokens"),
    "cache_write": ("gen_ai.usage.cache_creation.input_tokens", "gen_ai.usage.cache_creation_input_tokens",
                    "llm.token_count.prompt_details.cache_write", "cache_creation_input_tokens"),
    "cache_input": ("llm.token_count.prompt_details.cache_input",),
    "reasoning": ("gen_ai.usage.reasoning.output_tokens", "llm.token_count.completion_details.reasoning"),
}
MONEY_ALIASES = ("gen_ai.usage.cost_usd", "llm.cost.total", "llm.usage.cost", "cost_usd", "cost.usd")
TEXT_ALIASES = {
    "operation": ("gen_ai.operation.name",),
    "openinference_kind": ("openinference.span.kind",),
    "requested_model": ("gen_ai.request.model", "llm.request.model_name"),
    "response_model": ("gen_ai.response.model", "llm.response.model_name"),
    "model": ("llm.model_name", "llm.model", "model"),
    "provider": ("gen_ai.provider.name", "llm.provider", "provider"),
    "api_flavor": ("gen_ai.system", "llm.system"),
    "service_name": ("service.name",),
    "namespace": ("service.namespace",),
    "service_version": ("service.version",),
    "source_span_type": ("span.type",),
    "conversation": ("gen_ai.conversation.id", "traceloop.association.properties.thread_id",
                     "session.id", "conversation.id", "openclaw.session_id", "session_id"),
}
CAPTURE_KEYS = frozenset(
    key for aliases in (*TOKEN_ALIASES.values(), *TEXT_ALIASES.values(), MONEY_ALIASES)
    for key in aliases)
_TEXT_KEYS = frozenset(key for aliases in TEXT_ALIASES.values() for key in aliases)
MAX_SCANNED_ATTRIBUTES = 4096
MAX_CAPTURED_ATTRIBUTES = 256
_VALUE_FIELDS = (
    ("string_value", "stringValue", "string"), ("int_value", "intValue", "int"),
    ("double_value", "doubleValue", "double"), ("bool_value", "boolValue", "bool"),
    ("bytes_value", "bytesValue", "bytes"), ("array_value", "arrayValue", "array"),
    ("kvlist_value", "kvlistValue", "kvlist"),
)


@dataclass(frozen=True)
class Attribute:
    """One typed source occurrence; repeated keys remain separate evidence."""

    key: str
    kind: str
    value: Any
    issue: str = ""


@dataclass(frozen=True)
class Capture:
    attributes: tuple[Attribute, ...]
    complete: bool = True
    reason: str | None = None


def _wire_attribute(key, value):
    raw = getattr(value, "_raw", _ABSENT)
    if raw is not _ABSENT:
        if not isinstance(raw, dict):
            return Attribute(key, "unset", None, "malformed_anyvalue")
        if any(name in getattr(raw, "_duplicate_keys", ())
               for proto, camel, _ in _VALUE_FIELDS for name in (proto, camel)):
            return Attribute(key, "unset", None, "duplicate_anyvalue_field")
        fields = [(proto, kind, raw[name]) for proto, camel, kind in _VALUE_FIELDS
                  for name in (proto, camel) if name in raw]
        if len(fields) != 1:
            return Attribute(key, "unset", None, "malformed_oneof")
        _, kind, data = fields[0]
        if data is None:
            return Attribute(key, "unset", None, "value_unset")
        if (kind == "string" and not isinstance(data, str)) or (
                kind == "bool" and not isinstance(data, bool)):
            return Attribute(key, kind, None, "invalid_value_type")
        return Attribute(key, kind, data if kind not in ("array", "kvlist", "bytes") else None)
    for proto, _, kind in _VALUE_FIELDS:
        try:
            if value.HasField(proto):
                return Attribute(key, kind, getattr(value, proto) if kind not in (
                    "array", "kvlist", "bytes") else None)
        except (ValueError, AttributeError):
            continue
    return Attribute(key, "unset", None, "value_unset")


def capture_attributes(attributes, *, keys=CAPTURE_KEYS):
    """Preserve typed occurrences before the permissive legacy value flattener."""
    selected = []
    for index, attribute in enumerate(attributes):
        if getattr(attribute, "_key_ambiguous", False):
            return Capture(tuple(selected), False, "ambiguous_attribute_key")
        if index >= MAX_SCANNED_ATTRIBUTES:
            return Capture(tuple(selected), False, "attribute_scan_budget")
        key = getattr(attribute, "key", None)
        if not isinstance(key, str) or key not in keys:
            continue
        if len(selected) >= MAX_CAPTURED_ATTRIBUTES:
            return Capture(tuple(selected), False, "attribute_capture_budget")
        issue = getattr(attribute, "_issue", "")
        selected.append(Attribute(key, "unset", None, issue) if issue else
                        _wire_attribute(key, getattr(attribute, "value", None)))
    return Capture(tuple(selected))


@dataclass(frozen=True)
class Cell:
    state: str
    value: str | None = None
    sources: tuple[str, ...] = ()
    reason: str | None = None

    def as_dict(self):
        return dict(state=self.state, value=self.value,
                    sources=list(self.sources), reason=self.reason)


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("numeric_type")
    # Do not stringify pathological Python integers first. Normal JSON input
    # already has an independent request-body limit; proxy callers do not.
    if isinstance(value, int) and value.bit_length() > 425:
        raise ValueError("numeric_length")
    lexeme = getattr(value, "lexeme", _ABSENT)
    text = str(value) if lexeme is _ABSENT else lexeme
    if not isinstance(text, str):
        raise ValueError("numeric_form")
    if len(text) > NUMBER_CHARS or not _DECIMAL.fullmatch(text):
        raise ValueError("numeric_form")
    try:
        result = Decimal(text)
    except InvalidOperation:
        raise ValueError("numeric_form") from None
    if not result.is_finite():
        raise ValueError("nonfinite")
    return result


def integer_cell(value, *, kind="int", maximum=INT64_MAX, unspecified_zero=False):
    """Parse integer semantics, including exact integral ProtoJSON exponents."""
    try:
        if kind not in ("int", "double"):
            raise ValueError("numeric_type")
        # A rounded Python float cannot establish exact integer evidence. The
        # JSON shim may preserve the original lexical number on its float
        # wrapper; parse that text rather than its already-rounded numeric body.
        if kind == "int" and isinstance(value, float) and not isinstance(
                getattr(value, "lexeme", None), str):
            raise ValueError("integer_float_evidence")
        number = _decimal(value)
        if number < 0 or number > maximum:
            raise ValueError("integer_range")
        if not number:
            return (Cell("missing", reason="unspecified_zero") if unspecified_zero
                    else Cell("known", "0"))
        if number != number.to_integral_value():
            raise ValueError("fractional_count")
        if kind == "double" and number > (1 << 53) - 1:
            raise ValueError("unsafe_double_integer")
        return Cell("known", str(int(number)))
    except ValueError as error:
        return Cell("invalid", reason=str(error))


def timestamp_cell(value, *, kind="int"):
    return integer_cell(value, kind=kind, maximum=UINT64_MAX,
                        unspecified_zero=True)


def money_cell(value, *, kind="double"):
    """Producer USD, not an invoice; retain its accepted decimal representation."""
    try:
        if kind not in ("int", "double", "string"):
            raise ValueError("numeric_type")
        number = _decimal(value)
        if number < 0 or number > Decimal("1e18"):
            raise ValueError("money_range")
        if number and number < Decimal("1e-30"):
            raise ValueError("money_precision")
        # Bound exponents before formatting, so a tiny hostile exponent cannot
        # allocate an enormous string. Zero has one representation, including -0.
        text = format(number, "f") if number else "0"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        if len(text) > 160 or not math.isfinite(float(text)):
            raise ValueError("money_precision")
        return Cell("known", text)
    except (ValueError, OverflowError) as error:
        return Cell("invalid", reason=str(error))


def numeric_evidence(attributes: Iterable[Attribute], aliases, *, money=False):
    """Resolve all aliases; malformed or duplicate evidence cannot hide behind one."""
    aliases = tuple(aliases)
    if isinstance(attributes, Capture):
        if not attributes.complete:
            return Cell("invalid", reason=attributes.reason)
        attributes = attributes.attributes
    selected = []
    for attribute in attributes:
        if attribute.key in aliases:
            if len(selected) == MAX_FIELD_OCCURRENCES:
                return Cell("invalid", reason="attribute_budget")
            selected.append(attribute)
    if not selected:
        return Cell("missing")
    sources = tuple("span:" + a.key for a in selected)
    if len({a.key for a in selected}) != len(selected):
        return Cell("conflict", sources=sources, reason="duplicate_attribute")
    parsed = [(Cell("invalid", reason=a.issue) if a.issue else
               (money_cell(a.value, kind=a.kind) if money else
                integer_cell(a.value, kind=a.kind))) for a in selected]
    bad = [cell for cell in parsed if cell.state != "known"]
    if bad:
        return Cell("invalid" if len(parsed) == 1 else "conflict",
                    sources=sources, reason=bad[0].reason)
    values = {Decimal(cell.value) for cell in parsed}
    if len(values) != 1:
        return Cell("conflict", sources=sources, reason="alias_disagreement")
    return Cell("known", parsed[0].value, sources)


def text_evidence(attributes, aliases, *, resource=None, maximum=TEXT_BYTES,
                  allow_empty=False):
    """Span metadata wins as a level; malformed presence cannot expose a fallback."""
    aliases = tuple(aliases)
    selected = []
    for level, values in (("span", attributes), ("resource", resource)):
        if values is None:
            continue
        if isinstance(values, Capture):
            if not values.complete:
                return Cell("invalid", reason=values.reason)
            values = values.attributes
        selected = [(level, value) for value in values if value.key in aliases]
        if selected:
            break
    if not selected:
        return Cell("missing")
    if len(selected) > MAX_FIELD_OCCURRENCES:
        return Cell("invalid", reason="attribute_budget")
    sources = tuple(level + ":" + value.key for level, value in selected)
    if len({value.key for _, value in selected}) != len(selected):
        return Cell("conflict", sources=sources, reason="duplicate_attribute")
    for _, value in selected:
        if value.issue or value.kind != "string" or not isinstance(value.value, str):
            return Cell("invalid", sources=sources, reason=value.issue or "text_type")
        try:
            if len(value.value.encode("utf-8")) > maximum:
                return Cell("invalid", sources=sources, reason="text_length")
        except UnicodeError:
            return Cell("invalid", sources=sources, reason="text_encoding")
        if not allow_empty and not value.value.strip():
            return Cell("invalid", sources=sources, reason="empty_text")
    if len({value.value for _, value in selected}) != 1:
        return Cell("conflict", sources=sources, reason="alias_disagreement")
    return Cell("known", selected[0][1].value, sources)


def structural_text_map(capture):
    """Bounded source-compatibility evidence, not an authentication statement."""
    if not isinstance(capture, Capture) or not capture.complete:
        return {}, {"capture"}
    values, invalid, seen = {}, set(), set()
    for attribute in capture.attributes:
        key = attribute.key
        if key not in _TEXT_KEYS:
            continue
        if key in seen:
            invalid.add(key)
            values.pop(key, None)
            continue
        seen.add(key)
        if attribute.issue or attribute.kind != "string" or not isinstance(attribute.value, str):
            invalid.add(key)
            continue
        try:
            if len(attribute.value.encode("utf-8")) > IDENTITY_BYTES:
                invalid.add(key)
                continue
        except UnicodeError:
            invalid.add(key)
            continue
        values[key] = attribute.value
    return values, invalid


def _identity_text(value, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError("Application identity needs a service name.")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Application identity must be valid UTF-8.") from None
    if len(encoded) > IDENTITY_BYTES:
        raise ValueError("Application identity exceeds the supported size.")
    return encoded


def _digest(domain, parts):
    result = hashlib.sha256(domain.encode("ascii") + b"\x00")
    for part in parts:
        data = part.encode("utf-8") if isinstance(part, str) else part
        result.update(len(data).to_bytes(4, "big"))
        result.update(data)
    return result.hexdigest()


def application_key(service_name, namespace=None):
    """Exact effective resource identity; only absent/empty namespace coalesce."""
    name = _identity_text(service_name)
    space = _identity_text("" if namespace is None else namespace, empty=True)
    return "app_" + _digest("clawmetry/custom-app/1", (name, space))


def _wire_id(value, size):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{%d}" % size, value):
        raise ValueError("Choose a valid recorded operation identity.")
    value = value.lower()
    if not int(value, 16):
        raise ValueError("Choose a valid recorded operation identity.")
    return value


def _app_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"app_[0-9a-f]{64}", value):
        raise ValueError("Choose a canonical application identity.")
    return value


def storage_span_key(app, trace_id, span_id):
    """The same mapping handles observed spans and not-yet-observed parents."""
    parts = (_app_key(app), _wire_id(trace_id, 32), _wire_id(span_id, 16))
    return "cs_" + _digest("clawmetry/" + PRODUCER_DOMAIN + "/span", parts)


def compatibility_session_key(app, trace_id, conversation_id=None):
    app = _app_key(app)
    trace_id = _wire_id(trace_id, 32)
    if conversation_id is None:
        return app + ":trace:" + trace_id
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("A conversation needs an explicit nonempty identity.")
    try:
        encoded = conversation_id.encode("utf-8")
    except UnicodeError:
        raise ValueError("A conversation needs valid UTF-8.") from None
    if len(conversation_id) > 1024 or len(encoded) > IDENTITY_BYTES:
        raise ValueError("The conversation identity exceeds the supported size.")
    return app + ":conversation:" + _digest(
        "clawmetry/" + PRODUCER_DOMAIN + "/conversation", (app, encoded))
