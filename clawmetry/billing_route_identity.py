"""Bounded configured Qwen route evidence, without inspecting credentials."""
from __future__ import annotations

from urllib.parse import urlsplit

_CODING_HOSTS = frozenset(("coding.dashscope.aliyuncs.com", "coding-intl.dashscope.aliyuncs.com"))


def _text(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    try:
        if len(value.encode("utf-8")) > 4096 or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
            return None
    except UnicodeError:
        return None
    return value


def _route(value):
    value = _text(value)
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)):
            return None
        return (parsed.hostname.lower(), parsed.path.rstrip("/"), parsed.query, parsed.fragment)
    except ValueError:
        return None


def qwen_configured_route(settings, selected, environment):
    """Return coding_plan/other/absent/unknown from the selected route only.

    An unresolved or conflicting route is not evidence that a plan covers
    requests. This describes configuration, never measured provider billing
    or a running interactive session's current hot model selection.
    """
    if settings is None:
        settings = {}
    if (not isinstance(settings, dict) or not isinstance(selected, str)
            or selected and _text(selected) is None):
        return "unknown"
    env_route = None
    if environment and selected in ("", "openai"):
        env_route = _route(environment)
        if env_route is None:
            return "unknown"
    configured_route = None
    providers = settings.get("modelProviders")
    if providers is not None:
        if not isinstance(providers, dict):
            return "unknown"
        models = providers.get(selected)
        if models is not None:
            if not isinstance(models, list) or not 1 <= len(models) <= 128:
                return "unknown"
            model = settings.get("model")
            model_id = _text(model.get("name")) if isinstance(model, dict) else None
            if model_id is None:
                return "unknown"
            candidates = set()
            for entry in models:
                if not isinstance(entry, dict) or _text(entry.get("id")) is None:
                    return "unknown"
                if entry["id"] != model_id:
                    continue
                wire = entry.get("wireApi")
                if wire not in (None, "chat-completions", "responses"):
                    return "unknown"
                route = _route(entry["baseUrl"]) if "baseUrl" in entry else None
                if "baseUrl" in entry and route is None:
                    return "unknown"
                candidates.add((route, wire))
            if len(candidates) != 1:
                return "unknown"
            configured_route, _ = candidates.pop()
    if configured_route is not None and env_route is not None and configured_route != env_route:
        return "unknown"
    route = configured_route or env_route
    if route is None:
        return "absent"
    if route[0] in _CODING_HOSTS:
        return "coding_plan" if selected in ("", "openai") else "unknown"
    return "other"
