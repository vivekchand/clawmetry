"""Owner-approved connection for a new, unattended cloud collector."""

import base64
import hashlib
import secrets
import socket
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

APP = "https://app.clawmetry.com"
API = APP + "/api/cloud/collector/"


def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def authorize(label, post, *, managed=False, sleep=time.sleep, clock=time.monotonic):
    # Only public material and hashes leave this process before confirmation.
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = base64.b64encode(
        private.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    ).decode("ascii")
    device = secrets.token_urlsafe(32)
    token = "cmnode_" + secrets.token_urlsafe(32)
    mode = "managed" if managed else "private"
    data, status = post(
        API + "start",
        {
            "public": public,
            "device_hash": _digest(device),
            "token_hash": _digest(token),
            "label": label,
            "mode": mode,
        },
    )
    if status != 200 or not data.get("code"):
        raise SystemExit(
            "Unable to start device pairing. Check Cloud availability and encryption mode."
        )
    print(f"Visit {APP}/activate/collector and enter {data['code']}", flush=True)
    print(
        f"Match fingerprint {_digest(public)[:12]} and {mode} mode before approving.",
        flush=True,
    )
    deadline = clock() + 600
    interval = 5
    while clock() + interval < deadline:
        sleep(interval)
        result, status = post(API + "poll", {"device": device})
        if status in (0, 429, 503):
            interval = min(30, interval + 5)
            continue
        if status == 202 or (
            status == 200 and result.get("error") == "authorization_pending"
        ):
            continue
        if status != 200 or result.get("mode") != mode:
            raise SystemExit("Pairing expired or was declined. Start a new connection.")
        try:
            key = private.decrypt(
                base64.b64decode(result["sealed"], validate=True),
                padding.OAEP(
                    mgf=padding.MGF1(hashes.SHA256()),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )
            if len(key) != 32 or not result["node_id"]:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise SystemExit("Invalid device response. Nothing saved.") from None
        return {
            "api_key": token,
            "node_id": result["node_id"],
            "key_mode": mode,
            "encryption_key": base64.urlsafe_b64encode(key).decode().rstrip("="),
        }
    raise SystemExit("Approval timed out. Start a new connection.")


def connect(args):
    from . import cli, endpoints, sync

    from .config import enable_cloud, is_cloud_disabled

    if args.keep_local or (is_cloud_disabled() and not args.force):
        raise SystemExit(
            "Local-only mode is active. Explicitly enable cloud sync before pairing."
        )
    if (
        endpoints.is_custom_endpoint()
        or getattr(args, "key", None)
        or getattr(args, "enc_key", None)
    ):
        raise SystemExit(
            "Device pairing requires managed Cloud and no supplied credentials."
        )
    if sync.CONFIG_FILE.exists() and sync.load_config().get("api_key"):
        raise SystemExit(
            "Already connected. Use a separate profile to pair another node."
        )
    label = getattr(args, "custom_node_id", None) or socket.gethostname()
    config = authorize(label, cli._post_json, managed=args.cloud_managed)
    if sync.CONFIG_FILE.exists() and sync.load_config().get("api_key"):
        raise SystemExit(
            "Another connection was saved during pairing. Existing configuration preserved."
        )
    sync.save_config(config)
    enable_cloud()
    cli._reset_family_sync_marks()
    print("Paired", config["node_id"], "with", config["key_mode"], "encryption.")
    if not (args.defer_sync or args.key_only or args.no_daemon):
        if not cli._start_daemon(config, args):
            raise SystemExit(
                "Paired but the service did not start. Run clawmetry sync."
            )
