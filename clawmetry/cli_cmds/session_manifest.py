"""CLI for frozen digital session directories."""
import json
from pathlib import Path

from clawmetry import session_manifest as manifest


def register(sub):
    parser = sub.add_parser("session-manifest", help="Check a frozen session directory")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("pin", "verify", "diff"):
        command = actions.add_parser(action, allow_abbrev=False)
        command.add_argument("--dir", required=True)
        command.add_argument("--json", action="store_true")
        if action == "pin":
            command.add_argument("--session-id", required=True)
            command.add_argument("--out", required=True)
        else:
            command.add_argument("--pin", required=action == "diff")
            command.add_argument("--pin-sha256", required=action == "diff")
        command.set_defaults(_handler=run, parser=command)


def _issue(code, message, path=None):
    return dict(code=code, message=message, position=None, path=path)


def _inspect(args, result):
    checks = result["checks"]
    pin = None
    if args.action == "pin":
        root = Path(args.dir).resolve(strict=True)
        if root in Path(args.out).resolve().parents:
            raise ValueError("Save the pin outside the session directory.")
        pin = manifest.build_pin(args.dir, args.session_id)
        checks.update(files="pass", manifest="pass")
        result["pin_sha256"] = manifest.write_pin(pin, args.out)
        result.update(verdict="pinned", message="Session pinned.", exit_code=0)
        return len(pin["files"])

    if args.pin is not None:
        checks.update(receipt="unchecked", manifest="unchecked")
        try:
            pin = manifest.load_pin(args.pin, args.pin_sha256)
        except manifest.ReceiptError:
            checks["receipt"] = "fail"
            raise
        except manifest.InvalidPin:
            checks.update(receipt="pass", manifest="fail")
            raise
        checks.update(receipt="pass", manifest="pass")
        result["pin_sha256"] = args.pin_sha256

    files = manifest.inspect_directory(args.dir)
    for entry in files:
        if entry["state"] != "verified":
            result["warnings"].append(_issue(entry["state"], "Cannot read this file.", entry["path"]))
    checks["files"] = "unchecked" if result["warnings"] else "pass"
    if pin is None:
        result.update(verdict="incomplete" if result["warnings"] else "intact")
    else:
        result.update(manifest.diff_pins(pin, files))
    code, message = {
        "intact": (0, "Files match the incident copy." if pin else "All files are readable."),
        "incomplete": (2, "Comparison incomplete." if pin else "File check incomplete."),
        "changed": (1, "Changed since the incident."),
    }[result["verdict"]]
    if pin is None:
        message += " No incident copy was compared."
    result.update(message=message, exit_code=code)
    return len(files)


def _measurement(entry):
    if entry is None:
        return "absent"
    if entry["state"] != "verified":
        return entry["state"]
    return f"{entry['sha256']} ({entry['size_bytes']} bytes)"


def _human(result, count, directory):
    print(result["message"])
    for issue in result["errors"] + result["warnings"]:
        print(json.dumps(issue["message"])[1:-1], json.dumps(issue["path"]) if issue["path"] else "")
    if count is not None:
        print(f"Directory {json.dumps(directory)}. File count {count}.")
    if result["files"]:
        for kind, pairs in result["files"].items():
            print(f"{kind.capitalize()} {len(pairs)}")
            for pair in pairs:
                print(json.dumps(pair["path"]), "before", _measurement(pair["before"]),
                      "after", _measurement(pair["after"]))
    if result["pin_sha256"]:
        print("SHA-256 receipt", result["pin_sha256"])
    if result["verdict"] == "pinned":
        print("Save the receipt separately in a trusted incident log.")


def run(args):
    if args.action == "verify" and (args.pin is None) != (args.pin_sha256 is None):
        args.parser.error("Supply the pin and its SHA-256 receipt together.")
    result = dict(format="clawmetry-verification/v1", verdict="failed", exit_code=2,
                  checks=dict(chain="na", signature="na", manifest="na", files="unchecked", receipt="na"),
                  pin_sha256=None, first_failure=None, first_difference=None, errors=[], warnings=[],
                  records=None, files=None, metadata=None)
    count = None
    try:
        count = _inspect(args, result)
    except KeyboardInterrupt:
        result.update(message="Session check cancelled.", first_failure=manifest.location("cancelled"))
        result["errors"].append(_issue("cancelled", "The session check did not finish."))
    except (OSError, ValueError, RuntimeError) as exc:
        checks = result["checks"]
        if (isinstance(exc, manifest.UnsafeEvidence) and checks["files"] == "unchecked"
                and checks["receipt"] != "unchecked"):
            checks["files"] = "fail"
            result["exit_code"] = 1
        code = next((k for k, v in checks.items() if v == "fail"), "input")
        result.update(message="Session check failed.", first_failure=manifest.location(code))
        result["errors"].append(_issue(code, str(exc), getattr(exc, "filename", None)))
    if args.json:
        print(json.dumps(result))
    else:
        _human(result, count, args.dir)
    return result["exit_code"]
