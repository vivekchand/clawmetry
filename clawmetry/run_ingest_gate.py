"""Credentials for the custom run endpoints (``/api/v1/runs/*``).

``docs/CUSTOM_RUNTIME_INGEST.md`` gives three ways to call these endpoints:
loopback, the shared ``X-ClawMetry-Token``, and a scoped ingest key in
``x-clawmetry-key``. ``dashboard.py::_check_auth`` runs before the route and,
for ``/api/``, knew only loopback and the OpenClaw gateway bearer, so a remote
caller with either documented credential was refused before the route could
accept it.

This module is the one place that decides whether a request to those paths
has proved itself with a documented ingest credential. It verifies the
credential; it never steps aside on the strength of a header being present,
because the OSS stub route and older Pro wheels do not check a key themselves.

A verified request is marked in the WSGI environ under ``ENVIRON_MARK``. WSGI
puts client headers under ``HTTP_*`` keys, so a client cannot set that mark.
"""

from __future__ import annotations

import hmac
import os
from typing import Optional

RUN_PATH = "/api/v1/runs"
TOKEN_HEADER = "X-ClawMetry-Token"
TOKEN_ENV = "CLAWMETRY_INGEST_TOKEN"
ENVIRON_MARK = "clawmetry.ingest_credential"


def is_run_path(path: str) -> bool:
    """True for the run collection and anything under it, nothing else."""
    path = path or ""
    return path == RUN_PATH or path.startswith(RUN_PATH + "/")


def _refused(message: str) -> tuple:
    return {"error": "unauthorized", "message": message}, 401


def check(req) -> tuple:
    """Decide a request to a run path.

    Returns ``(kind, None)`` when a documented credential was presented and
    is valid (``kind`` is ``"key"`` or ``"token"``), ``(None, (body, status))``
    when one was presented and is not, and ``(None, None)`` when none was
    presented, in which case the caller applies its usual rule.
    """
    from clawmetry import ingest_auth

    clear(req)
    if not is_run_path(getattr(req, "path", "")):
        return None, None
    if ingest_auth.presented_key(req.headers):
        _record, err = ingest_auth.authenticate(req.headers)
        if err is not None:
            return None, err
        if (getattr(req, "method", "") or "").upper() != "POST":
            # An ingest key can only push (clawmetry/ingest_auth.py). The
            # run read-back returns the stored session, so it is not open
            # to a credential whose whole promise is that it cannot read.
            return None, ({
                "error": "forbidden",
                "message": "An ingest key can only push. Reading a run back "
                           "needs the dashboard's own access.",
            }, 403)
        req.environ[ENVIRON_MARK] = "key"
        return "key", None
    presented = (req.headers.get(TOKEN_HEADER) or "").strip()
    if not presented:
        return None, None
    expected = (os.environ.get(TOKEN_ENV) or "").strip()
    if not expected:
        return None, _refused(
            f"{TOKEN_HEADER} was sent, but no ingest token is configured on "
            f"this ClawMetry. Set {TOKEN_ENV}, or use an ingest key: "
            "clawmetry key create --name ci --scope write:ingest --origin none"
        )
    if not _same_secret(expected, presented):
        return None, _refused(
            f"The {TOKEN_HEADER} value does not match {TOKEN_ENV} on this "
            "ClawMetry."
        )
    req.environ[ENVIRON_MARK] = "token"
    return "token", None


def clear(req) -> None:
    """Drop any verdict already in the environ. Called for every request,
    whatever its path, so a value planted by something upstream never
    reaches a route as if this module had written it."""
    req.environ.pop(ENVIRON_MARK, None)


def _same_secret(expected: str, presented: str) -> bool:
    """Constant-time comparison of the configured token with a header value.

    WSGI hands header bytes over decoded as latin-1, so a token with
    non-ASCII characters sent as UTF-8 arrives mangled. Both readings of
    the header are compared, each in constant time, and neither result
    short-circuits the other.
    """
    want = expected.encode("utf-8")
    as_text = hmac.compare_digest(want, presented.encode("utf-8"))
    try:
        raw = presented.encode("latin-1")
    except UnicodeEncodeError:
        raw = b""
    as_bytes = hmac.compare_digest(want, raw)
    return bool(as_text | as_bytes)


def verified(req) -> Optional[str]:
    """The credential kind ``check`` verified for this request, if any.
    Only ever set on a run path."""
    if not is_run_path(getattr(req, "path", "")):
        return None
    kind = req.environ.get(ENVIRON_MARK)
    return kind if kind in ("key", "token") else None
