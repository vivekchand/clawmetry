"""clawmetry/rbac.py: minimal role checks for dashboard principals.

Honest scope. ClawMetry has no human account system of its own yet: the
local dashboard is a single-operator surface, and the agent principals in
``routes/govern.py`` are observed agents, not people who sign in. So this
module does not pretend to be an identity provider. It is the role-check
half of RBAC, ready for the day a principal exists:

* A principal is present only when an upstream auth layer says so: Flask
  ``g.clawmetry_principal`` (dict with ``id`` and ``role``) set by an auth
  extension, or the ``X-ClawMetry-Principal`` and ``X-ClawMetry-Role``
  headers set by a reverse proxy or cloud relay that authenticates the
  caller and overwrites those headers. Deployments that accept the headers
  must strip client-supplied copies at that proxy.
* When a principal is present, role-gated routes enforce the role.
* When no principal is present (the local single-operator default), routes
  keep their existing entitlement gate and no role check applies. That is
  why RBAC is not advertised as a standalone capability yet: there is no
  principal to attach a role to until human identity ships. The
  entitlement key stays tiered in ``clawmetry.entitlements`` so the tier
  map does not contradict pricing copy when it does.

Claiming a role by header cannot grant more than the no-principal path
already allows on a local install, so this is not a privilege escalation
in the current model. It only ever narrows access for a named principal.
"""

from __future__ import annotations

# Ordered weakest to strongest. A role satisfies every requirement at or
# below its own rank.
ROLES = ("viewer", "operator", "admin", "owner")
_ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}

PRINCIPAL_HEADER = "X-ClawMetry-Principal"
ROLE_HEADER = "X-ClawMetry-Role"


def normalize_role(role) -> str | None:
    """Canonical role name, or None for anything unrecognised."""
    if not isinstance(role, str):
        return None
    normalized = role.strip().lower()
    return normalized if normalized in _ROLE_RANK else None


def has_role(role, minimum: str) -> bool:
    """True when ``role`` is at least ``minimum`` in the hierarchy.

    Unknown roles and unknown minimums fail closed."""
    normalized = normalize_role(role)
    minimum_normalized = normalize_role(minimum)
    if normalized is None or minimum_normalized is None:
        return False
    return _ROLE_RANK[normalized] >= _ROLE_RANK[minimum_normalized]


def principal_from_headers(headers) -> dict | None:
    """Principal named by the auth-proxy headers, or None.

    Both headers must be present and the role must be a known role: a
    principal with an unrecognised role is still a principal, returned
    with ``role`` None so role checks fail closed instead of silently
    falling back to the single-operator path."""
    try:
        principal_id = (headers.get(PRINCIPAL_HEADER) or "").strip()
        raw_role = (headers.get(ROLE_HEADER) or "").strip()
    except Exception:
        return None
    if not principal_id and not raw_role:
        return None
    return {"id": principal_id[:128], "role": normalize_role(raw_role)}


def current_principal(request=None, flask_g=None) -> dict | None:
    """The principal for this request, or None on a single-operator install.

    ``g.clawmetry_principal`` (set by an auth extension) wins over the
    proxy headers. Never raises."""
    try:
        candidate = getattr(flask_g, "clawmetry_principal", None)
        if isinstance(candidate, dict) and candidate:
            return {
                "id": str(candidate.get("id") or "")[:128],
                "role": normalize_role(candidate.get("role")),
            }
    except Exception:
        pass
    try:
        if request is not None:
            return principal_from_headers(request.headers)
    except Exception:
        pass
    return None


def role_denied(principal: dict | None, minimum: str) -> bool:
    """True when a present principal lacks ``minimum``.

    No principal means the single-operator path: not denied here, the
    entitlement gate still applies."""
    if principal is None:
        return False
    return not has_role(principal.get("role"), minimum)
