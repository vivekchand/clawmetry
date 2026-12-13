"""Which hosts speak the OpenAI model API besides OpenAI itself.

SDK capture recognises the large providers by name. An OpenAI-compatible
endpoint on any other host (a hosted inference platform, a gateway, a server
the user runs) used to be recorded as a plain external call: no model, no
tokens. This module is the contract that names such hosts.

Two sources, checked in this order:

* ``DECLARED``: hosts shipped with ClawMetry, each with the provider name its
  calls are recorded under.
* ``CLAWMETRY_INTERCEPT_LLM_HOSTS``: a comma list of ``host[:port][=provider]``
  for endpoints the user runs. With no provider name the call is recorded as
  ``openai-compatible``.

A match needs the exact host and a model-call path. A substring is never
enough: ``platform.openinfer.io.example.com`` is a different host.

A call recognised here is recorded with its model and token counts and with no
cost: a model name served by someone else's endpoint does not carry the list
price of the vendor that named the model.
"""
from __future__ import annotations

import os
import re
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit

# Bump when the meaning of an entry or of the environment syntax changes.
CONTRACT_VERSION = 1

ENV = "CLAWMETRY_INTERCEPT_LLM_HOSTS"
DEFAULT_PROVIDER = "openai-compatible"

# host -> provider name. Hosts are lower case, without a port.
DECLARED: Dict[str, str] = {
    "platform.openinfer.io": "openinfer",
}

# The OpenAI API calls that carry a model and report usage.
MODEL_PATHS = ("/chat/completions", "/responses", "/completions", "/embeddings")

# Hosts and provider names that belong to the providers capture already knows.
# The contract never claims one of these hosts, and a user entry cannot take
# one of these names: the name selects the usage parser and the price table.
NAMED_HOSTS = frozenset({
    "api.anthropic.com", "api.openai.com",
    "generativelanguage.googleapis.com", "openrouter.ai",
})
RESERVED_PROVIDERS = frozenset({
    "anthropic", "openai", "google", "openrouter", "azure-openai", "unknown"})

_DEFAULT_PORTS = {"http": 80, "https": 443}
_HOST_RE = re.compile(
    r"^(\[[0-9a-f:.]{2,45}\]|[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?)(:\d{1,5})?$")
_PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")


def configured() -> Dict[str, str]:
    """Hosts named in the environment. A malformed entry is ignored.

    An entry may be ``host``, ``host:port`` or a URL (its path is ignored),
    with an optional ``=provider``. A name reserved for a known provider is
    replaced by the default name.
    """
    out: Dict[str, str] = {}
    for part in (os.environ.get(ENV) or "").split(","):
        host, _, provider = part.strip().lower().rpartition("=") if "=" in part else (part.strip().lower(), "", "")
        host, provider = host.strip(), provider.strip() or DEFAULT_PROVIDER
        if "://" in host:
            host = host.split("://", 1)[1]
        host = host.split("/", 1)[0].rstrip(".")
        if provider in RESERVED_PROVIDERS:
            provider = DEFAULT_PROVIDER
        if _HOST_RE.match(host) and _PROVIDER_RE.match(provider):
            out.setdefault(host, provider)
    return out


def _parts(url: str) -> Tuple[str, Optional[int], bool, str]:
    """``(host, port, port_is_default, path)``; host is empty when unusable.
    An IPv6 host is returned in brackets, as it is written in a URL."""
    try:
        parts = urlsplit(str(url))
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
        scheme = parts.scheme.lower()
    except ValueError:
        return "", None, True, ""
    if not host or scheme not in _DEFAULT_PORTS:
        return "", None, True, ""
    if ":" in host:
        host = "[%s]" % host
    default = _DEFAULT_PORTS[scheme]
    return host, port or default, (port or default) == default, (parts.path or "").lower()


def match(url: str) -> Optional[Dict[str, str]]:
    """``{"provider", "host"}`` when the URL is a model call to a known
    OpenAI-compatible endpoint, else ``None``. Never raises.

    ``host`` carries the port only when it is not the scheme's default, so the
    same endpoint reads the same whichever HTTP library made the call.
    """
    try:
        host, port, is_default, path = _parts(url)
        if not host or host in NAMED_HOSTS or not path.rstrip("/").endswith(MODEL_PATHS):
            return None
        with_port = "%s:%d" % (host, port)
        provider = DECLARED.get(host)
        if provider is None:
            named = configured()
            provider = named.get(with_port) or named.get(host)
        if provider is None:
            return None
        return {"provider": provider, "host": host if is_default else with_port}
    except Exception:
        return None
