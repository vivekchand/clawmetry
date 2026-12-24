#!/usr/bin/env python3
"""A hash-pinned requirement that changes version must change its hashes.

`scripts/check_action_refs.py` holds the `uses:` half of the pinning contract
and `scripts/check_pip_pins.py` holds the "is it pinned at all" half. This
script holds a third one that neither covers: whether the hashes beside a pin
still DESCRIBE the version beside them.

The state it was written against: Dependabot's `ci-scanners` group bump (#7214)
rewrote six pins in `.github/requirements/ci-litellm-proxy.txt` -- the
`opentelemetry-*` release train plus `python-multipart` -- by advancing the
version string and leaving `main`'s hash block byte-for-byte unchanged. So the
file declared, for example::

    opentelemetry-api==1.46.2 \\
        --hash=sha256:d1250d19...  # the 1.46.1 WHEEL
        --hash=sha256:07096595...  # the 1.46.1 SDIST

Both hashes are real, published, correct artifact digests. They are the digests
of the PREVIOUS release. PyPI served the genuine 1.46.2 wheel, pip compared it
against a 1.46.1 digest, and the install died with "THESE PACKAGES DO NOT MATCH
THE HASHES FROM THE REQUIREMENTS FILE" -- the error that, read quickly, says
somebody tampered with the index. Nobody had. The pinning worked exactly as
designed; what failed is the bump that wrote the pin.

Two reasons that is worth a gate of its own rather than leaving it to pip:

  * The failure arrives in the wrong vocabulary. A stale-hash bump and a
    compromised artifact produce the SAME pip error, several hundred lines into
    an install log, naming one package out of 130. Telling them apart costs a
    PyPI lookup per candidate -- which is how this one was diagnosed, by hand.
    A gate that names the package, both versions and the reason turns a
    tampering-shaped alarm into a one-line mechanical fact.

  * It blocks the security-update stream. A red bump pull request in a
    directory stops Dependabot opening SECURITY updates for every pin set under
    that directory -- `pull_request_exists_for_security_update`, the failure
    mode #6912, #6914 and #6919 each unstuck by hand after it had already cost
    weeks of missed advisories. `.github/requirements` holds the pin sets for
    the CI scanners themselves, so the stream this bug blocks is the one that
    patches the tools that find the next bug.

What is checked, against a base ref, for every pin present in both trees:

  * version changed, hash set byte-identical -- FAILS. Nothing legitimate
    advances a version and keeps the old digests; this is the #7214 shape.
  * version unchanged, a declared hash REMOVED or replaced -- FAILS. A
    published release's artifacts are immutable on PyPI, so a digest that
    changes underneath a fixed version is the shape the error message above
    actually describes.
  * version unchanged, hashes only ADDED -- passes. Declaring the sdist digest
    beside a wheel digest that was already there is a completed pin, not drift.

Deliberately NOT checked: whether a hash matches the artifact PyPI serves
today. That needs a network lookup per pin -- ~3,500 lines in the largest set
here -- and pip already does it at install time with --require-hashes. This
gate is offline, needs no token, and runs in the time a `git show` takes.

Usage::

    python3 scripts/check_pin_hash_drift.py --base origin/main   # CI gate
    python3 scripts/check_pin_hash_drift.py --list               # what parsed
"""

import argparse
import glob
import os
import re
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Where hash-pinned sets live. Every one of these is installed with
# --require-hashes by some job; a file with no --hash= line simply parses to
# nothing and is skipped, so a plain requirements list costs nothing here.
PIN_GLOBS = (
    ".github/requirements/*.txt",
    ".github/requirements/py39/*.txt",
)

_PIN_RE = re.compile(r"^([A-Za-z0-9._-]+)==([^\s;#]+)(.*)$")
_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")


def canonical(name):
    """PEP 503 normalisation, so `Flask` and `flask` are one package."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_pins(text):
    """Map canonical name -> (version, frozenset of sha256 hashes).

    Only entries that declare at least one hash are returned: an unpinned line
    is `check_pip_pins.py`'s business, not this script's.
    """
    # A pin spans continuation lines; fold them so one logical pin is one line.
    folded = text.replace("\\\n", " ").replace("\\\r\n", " ")
    pins = {}
    for line in folded.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _PIN_RE.match(line)
        if not match:
            continue
        hashes = _HASH_RE.findall(match.group(3))
        if not hashes:
            continue
        pins[canonical(match.group(1))] = (match.group(2), frozenset(hashes))
    return pins


def pin_files():
    found = []
    for pattern in PIN_GLOBS:
        for path in sorted(glob.glob(os.path.join(REPO_ROOT, pattern))):
            found.append(os.path.relpath(path, REPO_ROOT))
    return found


def read_at_ref(ref, path):
    """File contents at a git ref, or None when the file is not there."""
    try:
        return subprocess.run(
            ["git", "show", f"{ref}:{path}"],
            cwd=REPO_ROOT,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ).stdout.decode("utf-8", "replace")
    except subprocess.CalledProcessError:
        return None


def compare(base_pins, head_pins):
    """Return a list of (package, kind, detail) findings."""
    findings = []
    for name, (head_version, head_hashes) in sorted(head_pins.items()):
        if name not in base_pins:
            continue  # a new pin has nothing to have drifted from
        base_version, base_hashes = base_pins[name]
        if head_version != base_version:
            if head_hashes == base_hashes:
                detail = (
                    f"version moved {base_version} -> {head_version} but the hash "
                    f"block is unchanged, so it still describes {base_version}"
                )
                findings.append((name, "stale-hashes", detail))
        else:
            dropped = base_hashes - head_hashes
            if dropped:
                detail = (
                    f"version stayed {head_version} but {len(dropped)} declared "
                    "hash(es) were removed or replaced; a published release's "
                    "artifacts are immutable"
                )
                findings.append((name, "rewritten-hashes", detail))
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--base",
        help="git ref to compare against (e.g. origin/main). Without it the "
        "script only parses every pin set and reports what it found.",
    )
    parser.add_argument("--list", action="store_true", help="print per-file pin counts")
    args = parser.parse_args(argv)

    files = pin_files()
    if not files:
        print("check-pin-hash-drift: no pin sets found; nothing to check.")
        return 0

    if not args.base:
        total = 0
        for path in files:
            with open(os.path.join(REPO_ROOT, path), encoding="utf-8", errors="replace") as handle:
                count = len(parse_pins(handle.read()))
            total += count
            if args.list and count:
                print(f"  {path}: {count} hash-pinned requirement(s)")
        print(
            f"check-pin-hash-drift: parsed {total} hash-pinned requirement(s) across "
            f"{len(files)} file(s). Pass --base <ref> to check them for drift."
        )
        return 0

    failures = []
    checked_files = 0
    for path in files:
        base_text = read_at_ref(args.base, path)
        if base_text is None:
            continue  # new file in this branch: nothing to compare against
        with open(os.path.join(REPO_ROOT, path), encoding="utf-8", errors="replace") as handle:
            head_text = handle.read()
        base_pins = parse_pins(base_text)
        head_pins = parse_pins(head_text)
        if not base_pins and not head_pins:
            continue
        checked_files += 1
        for name, kind, detail in compare(base_pins, head_pins):
            failures.append((path, name, kind, detail))
            if args.list:
                print(f"  {path}: {name} [{kind}] {detail}")

    if failures:
        print(
            f"check-pin-hash-drift: FAIL -- {len(failures)} pin(s) whose hashes no "
            "longer describe their version:\n",
            file=sys.stderr,
        )
        for path, name, kind, detail in failures:
            print(f"  {path}", file=sys.stderr)
            print(f"    {name} [{kind}]: {detail}", file=sys.stderr)
        print(
            "\nRegenerate the hashes for these pins rather than editing the version "
            "alone. Left as is, pip fails the install with \"THESE PACKAGES DO NOT "
            "MATCH THE HASHES FROM THE REQUIREMENTS FILE\" -- which reads as a "
            "tampered index, and which turns this directory's Dependabot "
            "security-update stream red.",
            file=sys.stderr,
        )
        return 1

    print(
        f"check-pin-hash-drift: OK -- every pin changed against {args.base} across "
        f"{checked_files} file(s) carries hashes that describe its own version."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
