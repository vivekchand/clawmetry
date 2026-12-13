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

_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:\d{1,5})?$")
_PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")


def configured() -> Dict[str, str]:
    """Hosts named in the environment. A malformed entry is ignored."""
    out: Dict[str, str] = {}
    for part in (os.environ.get(ENV) or "").split(","):
        host, _, provider = part.strip().lower().partition("=")
        host, provider = host.strip(), provider.strip() or DEFAULT_PROVIDER
        if _HOST_RE.match(host) and _PROVIDER_RE.match(provider):
            out.setdefault(host, provider)
    return out


def _host_and_path(url: str) -> Tuple[str, str, str]:
    """``(host, host:port, path)`` of a URL, lower case; empty when unusable."""
    try:
        parts = urlsplit(str(url))
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return "", "", ""
    if not host or parts.scheme.lower() not in ("http", "https"):
        return "", "", ""
    return host, ("%s:%d" % (host, port)) if port else host, (parts.path or "").lower()


def match(url: str) -> Optional[Dict[str, str]]:
    """``{"provider", "host"}`` when the URL is a model call to a known
    OpenAI-compatible endpoint, else ``None``. Never raises."""
    try:
        host, host_port, path = _host_and_path(url)
        if not host or not path.rstrip("/").endswith(MODEL_PATHS):
            return None
        provider = DECLARED.get(host)
        if provider is None:
            named = configured()
            provider = named.get(host_port) or named.get(host)
        if provider is None:
            return None
        return {"provider": provider, "host": host_port}
    except Exception:
        return None
