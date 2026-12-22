#!/usr/bin/env python3
"""Every `pip install` this repository runs is hash-pinned, or declared.

`scripts/check_action_refs.py` holds the `uses:` half of the pinning contract:
an action reference is a full commit SHA or it does not merge. This script
holds the other half of the same contract -- the `pip install` commands those
jobs run -- and it exists because that half had no gate at all.

The state it was written against: OSSF Scorecard's `Pinned-Dependencies` probe
reports 13 `pipCommand not pinned by hash` findings on this repository, every
one of them at score 9, in an undifferentiated pile. All 13 are deliberate, and
each already carries an inline comment saying so -- a wheel just built into
`dist/`, the PUBLISHED package a release canary exists to smoke, `-e .` (this
repo's own working tree), a sibling repository's `requirements.txt` that no
file here could carry hashes for, and the live resolve the SBOM is published to
describe. Pinning any of them would defeat the job it belongs to.

That is a fine state to be in and a bad state to leave ungated, for two
reasons that pull in the same direction:

  * A reader -- human or agent -- cannot tell the 13 known-safe findings from a
    14th that is not. Scorecard scores them identically, so the only way to
    know is to open every site and read the comment beside it. That has been
    done by hand on each hardening pass, and re-derived from scratch the next
    one, which is the shape of a check that wants to be a script.

  * Nothing stops a new unpinned `pip install` from landing. Several of these
    jobs hold `contents: write`, publish to PyPI, or carry
    `CI_ANTHROPIC_API_KEY`; `integrations/github-action/action.yml` runs in
    OTHER people's repositories with THEIR token. An unpinned install in any of
    them resolves whatever the index serves that minute. Scorecard reports it,
    at the same severity as the 13 already there, on a push-only schedule --
    so in practice it arrives as "14 findings instead of 13" in a list nobody
    reads line by line.

So the acceptances are written down, machine-checkable, in
`.github/requirements/pip-pin-exceptions.json`, and this script enforces both
directions:

  * An unpinned `pip install` that no entry declares FAILS. That is the
    ratchet: a new one has to be either hash-pinned or argued for in the same
    pull request that adds it.
  * A declaration that matches nothing in the tree FAILS. An acceptance that
    has rotted into a description of a repository that has moved on is worse
    than none, because it reads as cover for whatever took its place. Same
    rule `tests/test_python_pin_audit_coverage.py` applies to
    `audit-acceptance.json`.

Scope is every place this repository runs pip: workflow and action `run:`
blocks, `RUN` lines in Dockerfiles, and the shell installers shipped to users.
That is deliberately WIDER than Scorecard's probe, which does not read
`install.sh` or `integrations/github-action/action.yml` -- the published action
whose installs run with a stranger's token.

Pinned means `--require-hashes`. A version equality (`clawmetry==1.2.3`) is a
version, not a provenance guarantee, and this script does not accept one as a
pin: those sites are declared, with the reason the version is the point.

Usage::

    python3 scripts/check_pip_pins.py            # fail on undeclared / stale
    python3 scripts/check_pip_pins.py --list     # print what was found
"""

import argparse
import glob
import json
import os
import re
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXCEPTIONS_PATH = os.path.join(".github", "requirements", "pip-pin-exceptions.json")

# `--require-hashes` is the only thing that makes an install reproducible and
# integrity-checked. Nothing else counts, `==` included.
PIN_FLAG = "--require-hashes"

# A quoted region that contains a SPACE is prose -- an `echo`, an
# `::error::` annotation, a sentence in a gh issue body. A quoted region
# without one is a path or a variable (`"$INSTALL_DIR/bin/pip"`,
# `"clawmetry==${VERSION}"`) and is part of the command. Collapsing the first
# and unwrapping the second is what separates a pip install this repository
# RUNS from one it merely talks about, without having to enumerate every
# wrapper that can precede pip (`docker exec ... -- pip install`,
# `_step "..." 5 $USE_SUDO "$UV" pip install`, `ssh host pip install`). An
# earlier positional rule -- "pip must be the first token of its command" --
# missed exactly those three and reported the file as covered.
_PROSE = " \u2039prose\u203a "

_PIP_INSTALL = re.compile(
    r"""(?:^|[\s])                       # start of a command word
        (?:
            (?:[^\s]*/)?pip[0-9.]*       # pip, pip3, /tmp/v/bin/pip
          | python[0-9.]*\s+-m\s+pip     # python -m pip, python3.11 -m pip
          | uv\s+pip                      # uv's own pip front end
        )
        \s+install(?:\s|$)              # the subcommand, not `pip download`
    """,
    re.VERBOSE,
)


def _unwrap_quotes(segment):
    """Collapse quoted prose to a placeholder; unwrap quoted single tokens."""
    out, buf, quote = "", "", None
    i = 0
    while i < len(segment):
        ch = segment[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(segment):
                buf += segment[i : i + 2]
                i += 2
                continue
            if ch == quote:
                out += _PROSE if " " in buf else buf
                buf, quote = "", None
                i += 1
                continue
            buf += ch
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            i += 1
            continue
        out += ch
        i += 1
    if quote:  # unterminated: the segment is a fragment, treat it as prose
        out += _PROSE
    return out


def _is_pip_install(segment):
    """True when `segment` runs pip install, rather than merely naming it."""
    return bool(_PIP_INSTALL.search(_unwrap_quotes(segment)))


def _split_unquoted(line):
    """Split one logical line on shell separators that are OUTSIDE quotes.

    Splitting on a bare `&&` cuts `echo "pip install uv && uv pip install x"`
    in half and makes the tail look like a command at the start of a segment.
    Quote state is the difference between a separator and a character inside a
    string, so it is tracked rather than guessed. A trailing `#` comment is
    dropped on the same pass, for the same reason.
    """
    segments, buf = [], ""
    quote = None
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            buf += ch
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                buf += line[i + 1]
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf += ch
            i += 1
            continue
        if ch == "#" and (not buf or buf[-1].isspace()):
            break
        two = line[i : i + 2]
        if two in ("&&", "||"):
            segments.append(buf)
            buf = ""
            i += 2
            continue
        if ch in ";|&":
            segments.append(buf)
            buf = ""
            i += 1
            continue
        buf += ch
        i += 1
    segments.append(buf)
    return [s.strip() for s in segments if s.strip()]


def _balanced(segment):
    """False when a segment carries an unclosed quote -- i.e. it is a fragment."""
    return segment.count('"') % 2 == 0 and segment.count("'") % 2 == 0


def _segments(line):
    """Command segments of one logical line, comments and quoted text handled."""
    return [s for s in _split_unquoted(line) if _balanced(s)]


def _logical_lines(text):
    """Join backslash continuations, yielding (first_line_number, text)."""
    out = []
    buf, start = "", None
    for n, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if start is None:
            start = n
        if stripped.endswith("\\"):
            buf += stripped[:-1].rstrip() + " "
            continue
        out.append((start, (buf + stripped).strip()))
        buf, start = "", None
    if buf:
        out.append((start or 1, buf.strip()))
    return out


def _scan_text(text, yaml_aware=False):
    """Every pip install in `text`, as (line_number, command_text)."""
    found = []
    for lineno, line in _logical_lines(text):
        if line.lstrip().startswith("#"):
            continue
        if yaml_aware:
            line = _yaml_command_text(line)
            if line is None:
                continue
        for seg in _segments(line):
            if _is_pip_install(seg):
                found.append((lineno, seg))
    return found


def _workflow_and_action_files():
    paths = sorted(
        glob.glob(os.path.join(".github", "workflows", "*.yml"))
        + glob.glob(os.path.join(".github", "workflows", "*.yaml"))
    )
    for pattern in ("**/action.yml", "**/action.yaml"):
        for p in glob.glob(pattern, recursive=True):
            if "node_modules" not in p.split(os.sep):
                paths.append(p)
    return sorted(set(paths))


def _shell_and_docker_files():
    paths = []
    for pattern in ("**/Dockerfile", "**/Dockerfile.*", "**/*.sh"):
        for p in glob.glob(pattern, recursive=True):
            if "node_modules" not in p.split(os.sep):
                paths.append(p)
    return sorted(set(paths))


# A workflow line can carry pip text in a key that is not a command: `name:
# pip install (ubuntu-latest, py3.11)` is a step label. Only `run:` holds a
# script, so a line that opens a mapping key is scanned ONLY when that key is
# `run`; a line with no key at all is inside a block scalar and is scanned as
# written.
#
# This is a text scan rather than a yaml.safe_load for the same reason
# check_action_refs.py scans text: the `action-refs` job in supply-chain.yml
# installs no packages, so a PyYAML import there is an ERROR exit, not a
# check. A gate that cannot run on the runner it is wired into is not a gate.
_YAML_KEY = re.compile(r"^\s*-?\s*(?P<key>[A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(?P<rest>.*)$")


def _yaml_command_text(line):
    """The part of a workflow line that is shell, or None when it is metadata."""
    match = _YAML_KEY.match(line)
    if not match:
        return line
    if match.group("key").lower() == "run":
        return match.group("rest")
    return None


def discover():
    """Every pip install this repository runs, as a list of records."""
    records = []
    for path in _workflow_and_action_files():
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for _, cmd in _scan_text(text, yaml_aware=True):
            records.append({"file": path, "command": cmd})
    for path in _shell_and_docker_files():
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for _, cmd in _scan_text(text):
            records.append({"file": path, "command": cmd})
    for rec in records:
        rec["pinned"] = PIN_FLAG in rec["command"]
    return records


def load_exceptions(path=None):
    full = os.path.join(REPO_ROOT, path or EXCEPTIONS_PATH)
    with open(full, encoding="utf-8") as handle:
        return json.load(handle)


def _declarations(data):
    out = []
    for file_path, entries in sorted(data.get("unpinned", {}).items()):
        for entry in entries:
            out.append((file_path, entry))
    return out


def audit():
    """Return (undeclared, stale, matched) for the current tree."""
    records = discover()
    data = load_exceptions()
    decls = _declarations(data)

    unpinned = [r for r in records if not r["pinned"]]
    matched, undeclared = [], []
    used = set()

    for rec in unpinned:
        hit = None
        for idx, (file_path, entry) in enumerate(decls):
            if file_path != rec["file"]:
                continue
            if entry["match"] in rec["command"]:
                hit = idx
                break
        if hit is None:
            undeclared.append(rec)
        else:
            used.add(hit)
            matched.append((rec, decls[hit][1]))

    stale = [
        (file_path, entry)
        for idx, (file_path, entry) in enumerate(decls)
        if idx not in used
    ]
    return undeclared, stale, matched, records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="print every site found")
    args = parser.parse_args()

    os.chdir(REPO_ROOT)

    undeclared, stale, matched, records = audit()
    pinned = [r for r in records if r["pinned"]]

    if args.list:
        for rec in sorted(records, key=lambda r: (r["file"], r["command"])):
            flag = "PINNED  " if rec["pinned"] else "UNPINNED"
            print(f"{flag} {rec['file']}: {rec['command'][:110]}")
        print()

    print(
        f"pip install sites: {len(records)} "
        f"({len(pinned)} hash-pinned, {len(matched)} declared unpinned)"
    )

    failed = False
    if undeclared:
        failed = True
        print(
            f"\nFAIL: {len(undeclared)} unpinned `pip install` not declared in "
            f"{EXCEPTIONS_PATH}:",
            file=sys.stderr,
        )
        for rec in undeclared:
            print(f"  {rec['file']}: {rec['command'][:140]}", file=sys.stderr)
        print(
            "\nAdd `--require-hashes -r <a pin file>`, or declare the site with the\n"
            "reason a pin would defeat the job it belongs to.",
            file=sys.stderr,
        )
    if stale:
        failed = True
        print(
            f"\nFAIL: {len(stale)} declaration(s) match nothing in the tree:",
            file=sys.stderr,
        )
        for file_path, entry in stale:
            print(f"  {file_path}: {entry['match']!r}", file=sys.stderr)
        print(
            "\nThe command moved or was pinned. Drop the entry, or update its "
            "`match`.",
            file=sys.stderr,
        )

    if failed:
        return 1
    print("OK: every pip install is hash-pinned or declared, every declaration live.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
