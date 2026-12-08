"""
routes/trial.py — Local free-trial activation.

Owns the routes registered on ``bp_trial``:

  POST /api/trial/activate — verify an email OTP with the cloud, receive a
                             signed 7-day trial license key, and activate it
                             on THIS install. The user never leaves the
                             local dashboard.

Why this exists: the paid runtimes (Claude Code, Codex, Cursor, ...) need a
Trial/Pro entitlement, but until now the only path to a trial ran through
the full cloud sign-up (account page in a new tab, node registration, then
waiting for a daemon heartbeat to cache the plan). For someone who just
installed ClawMetry locally that is a funnel cliff. The flow here keeps the
account-creation requirement (email, verified by OTP; the cloud endpoint
also accepts its OAuth session) but completes everything else locally:

  browser modal -> POST /api/cloud-cta/send-otp   (existing proxy, sends code)
  browser modal -> POST /api/trial/activate       (this module)
                     -> cloud POST /api/license/trial  {email, code}
                     <- signed Ed25519 key, tier="trial", 7 days
                     -> clawmetry.license.activate(key)
                          writes ~/.clawmetry/license.key (0600)
                          invalidates the entitlement cache
                          best-effort installs the clawmetry-pro wheel

The signed key is the entitlement (verified offline by clawmetry.license),
so after this call the trial keeps working with no cloud session, no cm_
key, and no network.
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from flask import Blueprint, jsonify, request

from clawmetry import url_guard as _url_guard

bp_trial = Blueprint("trial", __name__)


def _ensure_local_daemon() -> None:
    """Best-effort: spawn the sync daemon detached so ingestion starts now.

    Safe to call when a daemon is already running — run_daemon() checks the
    pid lock and exits immediately. Detach semantics mirror the CLI's
    _start_subprocess: POSIX gets start_new_session, Windows gets
    DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP so the daemon survives the
    dashboard (and its console) exiting. Never raises.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        # Tests assert the spawn via monkeypatched Popen; never launch a
        # real daemon out of the test runner's sandbox.
        return
    try:
        # A daemon spawned without a config crash-loops: run_daemon() ->
        # load_config() raises FileNotFoundError, so the trial activates but
        # the DuckDB store is never created and every family runtime stays
        # invisible (live-hit 2026-08-01). Bootstrap a local-only config
        # first; no-op when one already exists.
        try:
            from clawmetry.sync import ensure_local_config
            ensure_local_config()
        except Exception:
            pass
        log_dir = os.path.expanduser("~/.clawmetry")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except Exception:
            pass
        with open(os.path.join(log_dir, "sync.log"), "a", encoding="utf-8") as log_fh:
            kwargs = {"stdin": subprocess.DEVNULL, "stdout": log_fh,
                      "stderr": subprocess.STDOUT, "close_fds": True,
                      # `python -m clawmetry.sync` puts the CWD on sys.path. When
                      # the dashboard was launched from a clawmetry source
                      # checkout, the spawned daemon silently ran the (possibly
                      # stale) repo copy instead of the installed wheel — pin the
                      # CWD to a neutral directory so imports resolve normally.
                      "cwd": os.path.expanduser("~")}
            if os.name == "nt":
                kwargs["creationflags"] = (
                    subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                )
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen([sys.executable, "-m", "clawmetry.sync"], **kwargs)
    except Exception:
        # A missed spawn must never fail the activation; the daemon also
        # starts on the next `clawmetry` launch / connect.
        pass

# The trial-mint endpoint lives on the license server (same app that hosts
# /api/license/activate). clawmetry.license._cloud_base honours
# CLAWMETRY_LICENSE_SERVER / CLAWMETRY_INGEST_URL for self-hosted setups.
_TRIAL_PATH = "/api/license/trial"


@bp_trial.route("/api/trial/activate", methods=["POST"])
def api_trial_activate():
    """Exchange a verified email OTP for a trial license and activate it."""
    raw_data = request.get_json(silent=True)
    data = raw_data if isinstance(raw_data, dict) else {}
    raw_email = data.get("email")
    raw_code = data.get("code")
    email = raw_email.strip().lower() if isinstance(raw_email, str) else ""
    code = raw_code.strip() if isinstance(raw_code, str) else ""
    if not email or "@" not in email:
        return jsonify({"ok": False, "error": "Enter a valid email."}), 400
    if not code or not code.isdigit() or len(code) != 6:
        return jsonify({"ok": False, "error": "Enter the 6-digit code from your email."}), 400

    from clawmetry import license as _lic

    base = _lic._cloud_base().rstrip("/")
    # `_cloud_base()` resolves CLAWMETRY_LICENSE_SERVER / CLAWMETRY_ENDPOINT /
    # ~/.clawmetry/config.json, so its scheme is configuration rather than a
    # literal, and urlopen also speaks file:// and ftp://. Screened before the
    # request is built. See clawmetry/url_guard.py.
    if not _url_guard.is_http_url(base):
        return jsonify({
            "ok": False,
            "error": "The configured license server is not an http(s) URL.",
        }), 502
    body = json.dumps({"email": email, "code": code}).encode("utf-8")
    req = urllib.request.Request(
        base + _TRIAL_PATH,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        # bandit B310: `base` passed the scheme screen above.
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310 - scheme screened
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        # The cloud replies with a JSON error body on 4xx (wrong code, trial
        # already used). Surface its message rather than a generic failure.
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        err = payload.get("error")
        msg = err if isinstance(err, str) and err else f"Trial request failed ({exc.code})."
        return jsonify({"ok": False, "error": msg}), 400
    except Exception:
        return jsonify({
            "ok": False,
            "error": "Could not reach the license server. Check your connection and try again.",
        }), 502

    payload = payload if isinstance(payload, dict) else {}
    raw_key = payload.get("key")
    key = raw_key.strip() if isinstance(raw_key, str) else ""
    if not payload.get("ok") or not key:
        err = payload.get("error")
        return jsonify({
            "ok": False,
            "error": err if isinstance(err, str) and err else "The license server did not return a key.",
        }), 502

    # activate() verifies the signature offline, writes the key 0600,
    # invalidates the entitlement cache, and best-effort installs the
    # clawmetry-pro wheel. Never raises.
    ok, msg = _lic.activate(key, actor="local-trial")
    if not ok:
        return jsonify({"ok": False, "error": msg}), 502

    # The trial is only real to the user when their runtime's data actually
    # shows up. Ingestion is the sync daemon's job, and a local-only install
    # has never started one — so activation without this spawn left the
    # Activity tab empty ("we don't seem to have started trial of pro",
    # founder live-hit 2026-07-28, 3 detected Claude Code sessions, zero
    # ingested). run_daemon() itself exits if another instance already holds
    # the pid lock, so the spawn is idempotent.
    _ensure_local_daemon()

    try:
        from clawmetry import entitlements as _ent

        ent = _ent.get_entitlement(force=True)
        tier = ent.tier
        tier_label = _ent.tier_label(ent.tier)
        expiry = getattr(ent, "expiry", None)
    except Exception:
        tier, tier_label, expiry = "trial", "Trial", None

    return jsonify({
        "ok": True,
        "tier": tier,
        "tier_label": tier_label,
        "expiry": expiry,
        "message": msg,
    })


# ── Trial-end hard-block surface ───────────────────────────────────────────
# The three routes below back the un-dismissable overlay in
# ``clawmetry/static/js/app.js`` (top-of-file IIFE
# ``initClawMetryHardBlockOverlay``). See ``docs/TRIAL_ENFORCEMENT.md`` and
# ``clawmetry/trial_enforcement.py`` for the full policy.
#
#   GET  /api/trial/status           — snapshot { hard_blocked, tier, source,
#                                                 expired, expiry,
#                                                 days_until_expiry, reason,
#                                                 upgrade_url, ... }
#   POST /api/trial/refresh-license  — invalidate entitlement cache so a
#                                     freshly-installed license lands NOW
#   POST /api/trial/mark-warned      — daemon-fired bookkeeping so a duplicate
#                                     "trial ending" toast doesn't double-fire
#
# All three are defensive — a resolver failure returns the safe not-blocked
# shape rather than 500-ing, so the overlay never has to handle a mid-flight
# resolver bug by locking the user out on its own.

import logging as _hb_logging
import time as _hb_time

_hb_log = _hb_logging.getLogger("clawmetry.routes.trial")
_HB_WARNINGS_PATH = os.path.expanduser("~/.clawmetry/trial_warnings.json")


def _hb_snapshot() -> dict:
    """Build the ``/api/trial/status`` payload. Never raises.

    Reads an optional ``?runtime=<name>`` (or ``?scope=`` / ``X-Clawmetry-Runtime``
    header) so the overlay poll sitting on ``/?runtime=openclaw`` sees
    ``hard_blocked=false`` in free-only mode and stays dismissed. The gate
    in ``dashboard.py`` uses the same hint sources so both stay in agreement."""
    try:
        from clawmetry import trial_enforcement as _te
        from clawmetry import entitlements as _ent

        ent = _ent.get_entitlement()
        rt_hint = None
        try:
            rt_hint = (
                (request.args.get("runtime") or "").strip()
                or (request.args.get("scope") or "").strip()
                or (request.headers.get("X-Clawmetry-Runtime") or "").strip()
                or None
            )
        except Exception:
            rt_hint = None
        blocked = _te.is_hard_blocked(ent, runtime=rt_hint)
        payload = _te.block_payload(ent)
        payload["hard_blocked"] = bool(blocked)
        payload["hard_block_enabled"] = bool(_te.hard_block_enabled())
        payload["warning_window_days"] = int(_te.warning_window_days())
        payload["free_only_mode"] = bool(_te.free_only_mode_enabled())
        return payload
    except Exception as exc:
        _hb_log.warning("trial.status: resolver failed: %s", exc)
        return {
            "hard_blocked": False,
            "hard_block_enabled": False,
            "warning_window_days": 2,
            "tier": "oss",
            "reason": "",
            "upgrade_url": "https://app.clawmetry.com/upgrade",
            "activation_endpoint": "/api/license/activate",
            "refresh_endpoint": "/api/trial/refresh-license",
            "status_endpoint": "/api/trial/status",
            "free_only_endpoint": "/api/trial/continue-free",
            "exit_free_endpoint": "/api/trial/exit-free",
            "free_only_mode": False,
            "free_runtimes": ["openclaw", "nemoclaw"],
        }


@bp_trial.route("/api/trial/status", methods=["GET"])
def api_trial_status():
    """Read the current hard-block state."""
    return jsonify(_hb_snapshot())


@bp_trial.route("/api/trial/refresh-license", methods=["POST"])
def api_trial_refresh_license():
    """Invalidate the entitlement cache so a freshly-arrived license file
    gets picked up immediately. Returns the post-refresh snapshot."""
    try:
        from clawmetry import entitlements as _ent
        _ent.invalidate()
    except Exception as exc:
        _hb_log.warning("trial.refresh: invalidate failed: %s", exc)
    return jsonify(_hb_snapshot())


@bp_trial.route("/api/trial/continue-free", methods=["POST"])
def api_trial_continue_free():
    """Opt into "free runtimes only" mode. Writes ``~/.clawmetry/free_only.marker``
    so the hard-block gate keeps 402-ing paid-runtime scoped requests but lets
    ``openclaw`` / ``nemoclaw`` scoped requests through. The overlay closes
    itself when the caller redirects to ``/?runtime=openclaw``. Never raises.

    Payload: none. Response: the fresh ``/api/trial/status`` snapshot so the
    overlay can update its state without a second round-trip."""
    try:
        from clawmetry import trial_enforcement as _te
        enabled = _te.set_free_only_mode(True)
        _hb_log.info(
            "trial.continue_free: free-only mode is now %s", enabled
        )
    except Exception as exc:
        _hb_log.warning("trial.continue_free: %s", exc)
    return jsonify(_hb_snapshot())


@bp_trial.route("/api/trial/exit-free", methods=["POST"])
def api_trial_exit_free():
    """Leave free-only mode. Removes the marker so the block reverts to
    "whole app locked" until a license lands. Idempotent. Never raises."""
    try:
        from clawmetry import trial_enforcement as _te
        enabled = _te.set_free_only_mode(False)
        _hb_log.info(
            "trial.exit_free: free-only mode is now %s", enabled
        )
    except Exception as exc:
        _hb_log.warning("trial.exit_free: %s", exc)
    return jsonify(_hb_snapshot())


@bp_trial.route("/api/trial/mark-warned", methods=["POST"])
def api_trial_mark_warned():
    """Record that the user has been notified of imminent expiry today.
    Payload: ``{"days_left": <int>}``. Best-effort; never raises."""
    try:
        raw_body = request.get_json(silent=True)
        body = raw_body if isinstance(raw_body, dict) else {}
    except Exception:
        body = {}
    try:
        raw_days = body.get("days_left", -1)
        days_left = -1 if isinstance(raw_days, bool) else int(raw_days)
    except Exception:
        days_left = -1
    try:
        os.makedirs(os.path.dirname(_HB_WARNINGS_PATH), exist_ok=True)
        today = _hb_time.strftime("%Y-%m-%d", _hb_time.gmtime())
        existing: dict = {}
        if os.path.isfile(_HB_WARNINGS_PATH):
            try:
                with open(_HB_WARNINGS_PATH, encoding="utf-8") as fh:
                    loaded = json.load(fh)
                existing = loaded if isinstance(loaded, dict) else {}
            except Exception:
                existing = {}
        existing[today] = days_left
        tmp = f"{_HB_WARNINGS_PATH}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(existing, fh)
            os.replace(tmp, _HB_WARNINGS_PATH)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return jsonify({"ok": True, "recorded": today, "days_left": days_left})
    except Exception as exc:
        _hb_log.warning("trial.mark_warned: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 200


# Cloud endpoint that mints a Stripe Checkout Session for the account this
# node belongs to (X-Api-Key auth). Lives on the license server / ingest app;
# clawmetry.license._cloud_base honours CLAWMETRY_LICENSE_SERVER /
# CLAWMETRY_INGEST_URL for self-hosted setups.
_CHECKOUT_SESSION_PATH = "/api/billing/checkout-session"


def _local_api_key() -> str:
    """The cloud account key this node is linked to, or ``""`` when the
    install has never run ``clawmetry connect``/``login``. Never raises."""
    try:
        from clawmetry.sync import load_config
        cfg = load_config() or {}
        return str(cfg.get("api_key") or "")
    except Exception:
        return ""


@bp_trial.route("/api/trial/checkout", methods=["POST"])
def api_trial_checkout():
    """Resolve the best "Continue to payment" destination for this install.

    The account is already known locally (the node's ``api_key`` from
    ``clawmetry connect``), so instead of dropping the user on the generic
    upgrade page we ask the cloud to mint a per-account Stripe Checkout
    Session and send the browser straight there: card form pre-scoped to the
    right account, and on completion the cloud attaches the freshly-minted
    license to the next daemon heartbeat, which unlocks the dashboard
    automatically (no key to copy-paste).

    Fallback chain — this endpoint always returns HTTP 200 with a usable URL:
      1. live Stripe Checkout Session minted by the cloud (``source: session``)
      2. per-account ``checkout_url`` cached from a heartbeat (``source: cached``)
      3. generic upgrade page (``source: upgrade``)
    """
    from clawmetry import trial_enforcement as _te

    # Plan choice from the overlay's picker. Both default conservatively so an
    # older overlay (or a direct curl) still gets a working monthly Starter
    # session rather than an error.
    try:
        raw_sel = request.get_json(silent=True)
        _sel = raw_sel if isinstance(raw_sel, dict) else {}
    except Exception:
        _sel = {}
    _tier = str(_sel.get("tier") or "starter").strip().lower()
    if _tier not in ("starter", "pro"):
        _tier = "starter"
    _plan = "yearly" if str(_sel.get("plan") or "").strip().lower() in (
        "yearly", "year", "annual", "annually") else "monthly"

    api_key = _local_api_key()
    if api_key:
        try:
            from clawmetry import license as _lic
            base = _lic._cloud_base().rstrip("/")
            # Same configured base as the redeem path above; a non-http(s)
            # value falls through to the cached / generic upgrade URL rather
            # than reaching urlopen. See clawmetry/url_guard.py.
            if not _url_guard.is_http_url(base):
                raise ValueError("configured license server is not an http(s) URL")
            body = json.dumps({
                "context": "trial_hard_block",
                "tier": _tier,
                "plan": _plan,
            }).encode("utf-8")
            req = urllib.request.Request(
                base + _CHECKOUT_SESSION_PATH,
                data=body,
                headers={"Content-Type": "application/json",
                         "X-Api-Key": api_key},
                method="POST",
            )
            # bandit B310: `base` passed the scheme screen above.
            with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - scheme screened
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            payload = payload if isinstance(payload, dict) else {}
            raw_url = payload.get("url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if payload.get("ok") and url.startswith("https://"):
                return jsonify({"ok": True, "url": url, "source": "session"})
        except Exception as exc:
            # Older cloud without the endpoint (404), network trouble, or a
            # malformed reply: all fall through to the cached / generic URL.
            _hb_log.debug("trial.checkout: session mint failed: %s", exc)

    cached = _te.resolved_checkout_url()
    if cached:
        return jsonify({"ok": True, "url": cached, "source": "cached"})
    return jsonify({"ok": True, "url": _te.resolved_upgrade_url(),
                    "source": "upgrade"})


@bp_trial.route('/api/trial/extension', methods=['GET', 'POST'])
def api_trial_extension():
    """Recover a server-authorized trial using the normal signed license path."""
    if os.environ.get('CLOUD_MODE') == '1':
        return jsonify({'error': 'Use the trial offer in your hosted account.'}), 409
    origin = request.headers.get('Origin')
    if ((origin and origin.strip().rstrip('/').lower() != request.host_url.rstrip('/').lower())
            or request.headers.get('Sec-Fetch-Site') == 'cross-site'):
        return jsonify({'error': 'Open this action from your ClawMetry dashboard.'}), 403
    data = {}
    if request.method == 'POST':
        data = request.get_json(silent=True) if request.is_json else None
        if (not isinstance(data, dict) or set(data) - {'reason', 'feedback'}
                or not isinstance(data.get('reason', ''), str)
                or not isinstance(data.get('feedback', ''), str)
                or len(data.get('feedback', '')) > 500):
            return jsonify({'error': 'Choose a reason and keep optional feedback to 500 characters.'}), 400
    from clawmetry import license as lic
    headers = {'Content-Type': 'application/json', 'User-Agent': 'ClawMetry-Trial-Recovery'}
    # Email/OTP activation installs a signed trial without necessarily replacing
    # the auto-registered machine key. Recover the account owning that trial,
    # even when config still carries an unlinked or revoked machine credential.
    trial_key = ''
    try:
        with open(lic.LICENSE_PATH, encoding='utf-8') as fh:
            candidate = fh.read(4097).strip()
        signed = lic.verify_token(candidate) if len(candidate) <= 4096 else None
        if signed and str(signed.get('tier', '')).strip().lower() == 'trial':
            trial_key = candidate
    except (OSError, UnicodeError):
        pass
    api_key = _local_api_key()
    if trial_key:
        headers['Authorization'] = 'Bearer ' + trial_key
    elif api_key:
        headers['X-Api-Key'] = api_key
    else:
        return jsonify({'error': 'Sign in to the account that owns your trial to continue.'}), 401
    base = lic._cloud_base().rstrip('/')
    try:
        address = urllib.parse.urlsplit(base)
        local_http = address.scheme == 'http' and address.hostname in {'localhost', '127.0.0.1', '::1'}
        valid_address = (address.scheme == 'https' or local_http) and address.hostname and not (
            address.username or address.password or address.query or address.fragment)
    except ValueError:
        valid_address = False
    if not valid_address:
        return jsonify({'error': 'The trial service address is unavailable. Please contact support@clawmetry.com.'}), 502
    req = urllib.request.Request(
        base + '/api/license/trial/extension',
        data=json.dumps(data).encode() if request.method == 'POST' else None,
        headers=headers, method=request.method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:  # nosec B310: HTTPS or loopback HTTP validated above.
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        # Do not reflect raw upstream codes, traces or credentials into UI.
        message = ('Sign in to the account that owns your trial to continue.'
                   if exc.code in (401, 403) else
                   'Could not confirm your trial extension. Please try again.')
        return jsonify({'error': message}), 401 if exc.code in (401, 403) else 502
    except Exception:
        return jsonify({'error': 'Could not reach the trial service. Check your connection and try again.'}), 502
    if not isinstance(payload, dict):
        return jsonify({'error': 'Could not confirm your trial extension. Please try again.'}), 502
    key = payload.pop('key', None)
    if request.method == 'POST' and payload.get('ok') and payload.get('grant_state') == 'applied':
        if not isinstance(key, str) or not key.strip():
            return jsonify({'error': 'Your extension is reserved. Try again to finish activating it.'}), 502
        from clawmetry import entitlements as ent
        try:
            current = ent.get_entitlement(force=True)
            # The shared license writer also checks under a cross-process lock,
            # so a paid heartbeat arriving after this check still wins.
            if current.tier not in {'starter', 'pro', 'cloud_pro', 'cloud_starter', 'enterprise'} or current.expired:
                ok, _ = lic.activate(key, actor='trial-recovery')
                if not ok:
                    return jsonify({'error': 'Your extension is reserved. Try again to finish activating it.'}), 502
            ent.invalidate()
        except Exception:
            _hb_log.warning('trial.extension: local activation could not finish')
            return jsonify({'error': 'Your extension is reserved. Try again to finish activating it.'}), 502
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'no-store'
    return response
