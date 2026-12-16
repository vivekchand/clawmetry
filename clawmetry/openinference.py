"""Bounded OpenInference/GenAI convenience projection without SDK dependencies.

Original attributes remain evidence. Versioned application accounting overrides
these legacy typed projections with its own strict evidence contract.
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal, InvalidOperation

MAX_CONTENT = 200000
MAX_COUNT = 2147483647
KINDS = {"AGENT": "agent", "CHAIN": "chain", "LLM": "llm", "TOOL": "tool",
         "RETRIEVER": "retrieval", "EMBEDDING": "embedding", "RERANKER": "reranker",
         "GUARDRAIL": "guardrail", "EVALUATOR": "evaluator"}


def _reject_json_constant(token):
    raise ValueError("Non-standard JSON constant: " + token)


def _within_json_limit(value, limit):
    try:
        size = 0
        for chunk in json.JSONEncoder(ensure_ascii=True, allow_nan=False).iterencode(value):
            size += len(chunk)
            if size > limit:
                return False
        return True
    except (ValueError, TypeError, RecursionError, OverflowError):
        return False


def _is_json_mime(mime):
    return isinstance(mime, str) and mime.split(";", 1)[0].strip().lower() == "application/json"


def bounded_source_metadata(value):
    """Stop before retaining/duplicating an oversized source context."""
    if value is None:
        return None
    if _within_json_limit(value, 65536):
        return value
    return {"content_limited": True, "message": "Source metadata exceeds the capture limit."}
ALIASES = {
    "model": ("gen_ai.request.model", "gen_ai.response.model", "llm.model", "llm.model_name", "model", "embedding.model_name", "reranker.model_name"),
    "provider": ("gen_ai.provider.name", "gen_ai.system", "llm.provider", "provider"),
    "tokens_input": ("gen_ai.usage.input_tokens", "llm.usage.prompt_tokens", "llm.token_count.prompt", "input_tokens"),
    "tokens_output": ("gen_ai.usage.output_tokens", "llm.usage.completion_tokens", "llm.token_count.completion", "output_tokens"),
    "token_count": ("gen_ai.usage.total_tokens", "llm.usage.total_tokens", "llm.token_count.total", "total_tokens"),
    "cache_read": ("gen_ai.usage.cache_read.input_tokens", "gen_ai.usage.cache_read_input_tokens", "llm.token_count.prompt_details.cache_read", "cache_read_input_tokens"),
    "cache_write": ("gen_ai.usage.cache_creation.input_tokens", "gen_ai.usage.cache_creation_input_tokens", "llm.token_count.prompt_details.cache_write", "cache_creation_input_tokens"),
    "cost_usd": ("gen_ai.usage.cost_usd", "llm.usage.cost", "llm.cost.total", "cost_usd"),
    "tool_name": ("gen_ai.tool.name", "tool.name", "code.function"),
}


def number(value, *, count=False):
    if value is None or isinstance(value, (bool, dict, list, tuple)):
        return None
    if count and isinstance(value, str):
        value = value.strip()
        if not re.fullmatch(r"\+?\d{1,10}", value):
            return None
        result = int(value)
        return result if result <= MAX_COUNT else None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(result) or result < 0:
        return None
    if isinstance(value, str) and result == 0:
        try:
            if Decimal(value) != 0:
                return None  # underflow is missing, never a measured free call
        except InvalidOperation:
            return None
    if count:
        return int(result) if result.is_integer() and result <= MAX_COUNT else None
    return 0.0 if result == 0 else result


def first(attrs, resource, keys, *, numeric=False, count=False):
    for key in keys:
        for source in (attrs, resource):
            if not isinstance(source, dict):
                continue
            value = source.get(key)
            if numeric:
                value = number(value, count=count)
                if value is not None:
                    return value
            elif isinstance(value, str) and value.strip() and len(value) <= 4096:
                return value
    return None


def semantic_kind(attrs):
    if not isinstance(attrs, dict):
        return None
    value = attrs.get("openinference.span.kind")
    if isinstance(value, str):
        kind_key = value.strip().upper()
        if kind_key in KINDS:
            return KINDS[kind_key]
    op = attrs.get("gen_ai.operation.name")
    if not isinstance(op, str):
        return None
    return {"chat": "llm", "text_completion": "llm", "generate_content": "llm",
            "execute_tool": "tool", "invoke_agent": "agent", "embeddings": "embedding",
            "retrieval": "retrieval", "rerank": "reranker"}.get(op.strip().lower())


def _index(value):
    return int(value) if re.fullmatch(r"\d{1,4}", value) else None


def _usable_message(message):
    def text(value):
        return isinstance(value, str) and bool(value.strip())
    def call(value):
        if not isinstance(value, dict):
            return False
        function = value.get("function", value)
        return isinstance(function, dict) and text(function.get("name"))
    content = message.get("content")
    if text(content) or text(message.get("text")):
        return True
    blocks = content if isinstance(content, list) else message.get("contents")
    if isinstance(blocks, list):
        for block in blocks[:64]:
            if text(block):
                return True
            if isinstance(block, dict) and (block.get("type") == "tool_use" and call(block)
                    or block.get("type") == "tool_result" and text(block.get("tool_use_id"))):
                return True
            if isinstance(block, dict) and (text(block.get("text")) or any(
                    key.split(".", 1)[0] in {"image", "image_url", "audio", "video", "document", "data"}
                    and isinstance(value, (str, dict)) and bool(value)
                    for key, value in block.items() if isinstance(key, str))):
                return True
    calls = message.get("tool_calls")
    return (isinstance(calls, list) and any(call(value) for value in calls[:64])) or call(message.get("function_call"))


def _indexed(attrs, prefix, *, oi=False):
    groups = {}
    limited = False
    for key, value in attrs.items():
        if not isinstance(key, str) or not key.startswith(prefix + "."):
            continue
        parts = key[len(prefix) + 1:].split(".", 1)
        if len(parts) != 2 or _index(parts[0]) is None:
            continue
        index = _index(parts[0])
        field = parts[1]
        if oi:
            if not field.startswith("message."):
                continue
            field = field[8:]
        # Bound group growth even for an adversarial set of sparse indices.
        if index not in groups and len(groups) >= 128:
            limited = True
            continue
        groups.setdefault(index, {})[field] = value
    result = []
    used = 0
    for index in sorted(groups):
        fields = groups[index]
        message = {key: fields[key] for key in ("role", "content", "name", "tool_call_id") if key in fields}
        if oi:
            calls, blocks = {}, {}
            for key, value in fields.items():
                call = re.fullmatch(r"tool_calls\.(\d{1,4})\.tool_call\.(id|function\.name|function\.arguments)", key)
                block = re.fullmatch(r"contents\.(\d{1,4})\.message_content\.(.+)", key)
                if call and (int(call[1]) in calls or len(calls) < 64):
                    calls.setdefault(int(call[1]), {})[call[2]] = value
                elif block and (int(block[1]) in blocks or len(blocks) < 64):
                    blocks.setdefault(int(block[1]), {})[block[2]] = value
                elif call or block:
                    limited = True
            if calls:
                message["tool_calls"] = [dict(id=call.get("id"), type="function", function={
                    "name": call.get("function.name"), "arguments": call.get("function.arguments")})
                    for _, call in sorted(calls.items())]
            if blocks:
                message["content"] = [block for _, block in sorted(blocks.items())]
            if "function_call_name" in fields:
                message["function_call"] = {"name": fields["function_call_name"],
                    "arguments": fields.get("function_call_arguments_json")}
        else:
            # Keep exporter-specific indexed tool fields as evidence.
            message.update({key: value for key, value in fields.items() if key not in message})
            calls = {}
            for key, value in fields.items():
                match = re.fullmatch(r"tool_calls\.(\d{1,4})\.(id|name|arguments|function\.name|function\.arguments)", key)
                if match and (int(match[1]) in calls or len(calls) < 64):
                    calls.setdefault(int(match[1]), {})[match[2]] = value
                elif match:
                    limited = True
            if calls:
                message["tool_calls"] = [dict(id=call.get("id"), type="function", function={
                    "name": call.get("function.name", call.get("name")),
                    "arguments": call.get("function.arguments", call.get("arguments"))})
                    for _, call in sorted(calls.items())]
        if not _usable_message(message):
            continue
        try:
            encoded = json.dumps(message, ensure_ascii=True, allow_nan=False)
        except (ValueError, TypeError, RecursionError, OverflowError):
            continue
        if used + len(encoded) > MAX_CONTENT:
            limited = True
            break
        used += len(encoded)
        result.append(message)
    if limited:
        result.append({"content_limited": True})
    return result or None


def _messages(value):
    if isinstance(value, str):
        if len(value) > MAX_CONTENT:
            return None
        try:
            value = json.loads(value, parse_constant=_reject_json_constant)
        except (ValueError, TypeError, RecursionError):
            return None
    if isinstance(value, dict) and isinstance(value.get("messages"), list):
        value = value["messages"]
    if not isinstance(value, list) or not value:
        return None
    result, used = [], 0
    limited = len(value) > 128
    for message in value[:128]:
        if not isinstance(message, dict):
            continue
        if not _usable_message(message):
            continue
        message = dict(message)
        for key in ("content", "contents", "tool_calls"):
            if isinstance(message.get(key), list):
                limited = limited or len(message[key]) > 64
                message[key] = message[key][:64]
        try:
            size = len(json.dumps(message, ensure_ascii=True, allow_nan=False))
        except (ValueError, TypeError, RecursionError, OverflowError):
            continue
        if used + size > MAX_CONTENT:
            limited = True
            break
        used += size
        result.append(message)
    if limited:
        result.append({"content_limited": True})
    return result or None


def _raw(value, mime=None):
    if isinstance(value, str):
        if not value.strip():
            return None
        if len(value) > MAX_CONTENT:
            return value[:MAX_CONTENT] + "[Unavailable: exceeds content limit]"
        if _is_json_mime(mime):
            try:
                parsed = json.loads(value, parse_constant=_reject_json_constant)
                structured = _messages(parsed)
                return structured if structured is not None else parsed
            except (ValueError, TypeError, RecursionError):
                pass
        return value
    if isinstance(value, (dict, list)):
        structured = _messages(value)
        if structured is not None:
            return structured
        if _within_json_limit(value, MAX_CONTENT):
            return value
    return None


def messages(attrs, direction):
    if not isinstance(attrs, dict) or direction not in ("input", "output"):
        return None
    input_side = direction == "input"
    flats = ("gen_ai.input.messages", "gen_ai.prompt", "llm.prompts") if input_side else ("gen_ai.output.messages", "gen_ai.completion", "llm.completions")
    for key in flats:
        selected = _messages(attrs.get(key))
        if selected is not None:
            return selected
        if key in ("gen_ai.prompt", "gen_ai.completion", "llm.prompts", "llm.completions"):
            value = attrs.get(key)
            if isinstance(value, str) and value.strip():
                return _raw(value)  # legacy flat text remains authoritative
    for prefix, oi in (("gen_ai.prompt" if input_side else "gen_ai.completion", False),
                       ("llm.input_messages" if input_side else "llm.output_messages", True)):
        selected = _indexed(attrs, prefix, oi=oi)
        if selected is not None:
            return selected
    for key in (direction + ".value", direction, "tool.parameters" if input_side and semantic_kind(attrs) == "tool" else ""):
        if key and attrs.get(key) is not None:
            selected = _raw(attrs[key], attrs.get(direction + ".mime_type"))
            if selected is not None:
                return selected
    # Existing unstructured GenAI strings are useful observed content.
    for key in flats:
        val = attrs.get(key)
        if isinstance(val, str) and val.strip():
            return _raw(val)
    return None


def project(attrs, resource=None, *, include_content=True):
    attrs = attrs if isinstance(attrs, dict) else {}
    resource = resource if isinstance(resource, dict) else {}
    row = {}
    for field, keys in ALIASES.items():
        numeric = field not in ("model", "provider", "tool_name")
        row[field] = first(attrs, resource, keys, numeric=numeric, count=numeric and field != "cost_usd")
    if row["token_count"] is None and row["tokens_input"] is not None and row["tokens_output"] is not None:
        total = row["tokens_input"] + row["tokens_output"]
        row["token_count"] = total if total <= MAX_COUNT else None
    row.update(input=messages(attrs, "input") if include_content else None,
               output=messages(attrs, "output") if include_content else None,
               semantic_kind=semantic_kind(attrs))
    return row
