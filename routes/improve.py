"""Read-only guidance evidence, shared with the encrypted daemon snapshot."""
from __future__ import annotations

import logging
from flask import Blueprint, jsonify, request

from clawmetry.improve_candidates import (  # compatibility for callers/tests
    _build_candidates,
    _normalize_window_days,
    unavailable,
)

bp_improve = Blueprint("improve", __name__)
_LOGGER = logging.getLogger(__name__)


def _store_call(method_name: str, **kwargs):
    # get_store returns the daemon proxy when another process owns the writer.
    from clawmetry import local_store
    return getattr(local_store.get_store(read_only=True), method_name)(**kwargs)


def _window_days() -> int:
    window = (request.args.get("window") or "").strip()
    days = (request.args.get("days") or "").strip()
    return _normalize_window_days(window or days or "30")


@bp_improve.route("/api/improve/candidates", methods=["GET"])
def get_improve_candidates():
    days = _window_days()
    runtime = (request.args.get("runtime") or "").strip() or None
    node_id = (request.args.get("node_id") or "").strip() or None
    # Hosted fallback must never inspect this container's local store. The
    # browser interceptor serves the node's encrypted snapshot in normal use.
    from helpers.node_store import running_in_cloud
    if running_in_cloud():
        body = unavailable(days=days, runtime=runtime, node_id=node_id)
        body["reason"] = "missing_snapshot"
        return jsonify(body), 200
    try:
        result = _store_call("query_improve_candidates", window_days=days,
                             runtime=runtime, node_id=node_id)
        if not isinstance(result, dict):
            raise RuntimeError("candidate query unavailable")
        status = {"locked": 402, "unavailable": 503, "invalid_scope": 400}.get(result.get("state"), 200)
        return jsonify(result), status
    except Exception:
        _LOGGER.warning("Improve candidate query unavailable", exc_info=False)
        return jsonify(unavailable(days=days, runtime=runtime, node_id=node_id)), 503
