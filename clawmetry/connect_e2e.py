"""First-connection encryption choices for the CLI."""
import os


def add_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--e2e", action="store_true", default=None,
                       help="Enable end-to-end encryption on first connection.")
    group.add_argument("--no-e2e", dest="e2e", action="store_false",
                       help="Disable end-to-end encryption on first connection.")


def preference(args, api_key, saved_key, saved_node, interactive, read):
    if saved_node and api_key == saved_key:
        return None
    env = os.environ.get("CLAWMETRY_E2E", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    if env in ("1", "true", "yes", "on"):
        return True
    flag = getattr(args, "e2e", None)
    if flag is not None:
        return flag
    if not interactive:
        return True
    try:
        answer = read(
            "End-to-end encryption keeps your synced data readable only with your secret key. "
            "Enable it? [Y/n]: "
        ).strip().lower()
    except (EOFError, OSError):
        return True
    if answer in ("n", "no"):
        return False
    if answer not in ("", "y", "yes"):
        print("I could not recognize that answer. Encryption stays on.")
    return True


def save_opt_out(node_id):
    from clawmetry import sync

    sync._mirror_heartbeat_e2e({"e2e_enabled": False}, {"node_id": node_id})
    if sync._e2e_write_failed:
        print("Could not save the setting on this node. Encryption stays on until sync updates it.")
        return
    print("Encryption is off for this node. The cloud will store synced content unencrypted.")
    print("Anyone with access can read it without the secret key.")
    print("You can change this setting anytime in cloud Settings.")
