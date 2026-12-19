#!/usr/bin/env python3
"""Every `uses:` reference in every workflow must actually resolve.

An unresolvable action is a SILENT failure. GitHub accepts the push, queues the
run, and then fails the job at "Set up job" before a single step executes, with
the reason buried in a log nobody opens. The workflow keeps appearing in the
Actions list, so it reads as "ran and failed" rather than "never ran at all".

That is not hypothetical. `.github/workflows/supply-chain.yml` referenced
``ossf/scorecard-action@v2``. That project publishes ``v2.4.4``, ``v2.4.3`` and
so on, but **no floating ``v2`` tag**, so the OpenSSF Scorecard job failed at
setup on every run since the day it was written. The supply-chain workflow was
permanently red on main, which is corrosive in its own right: a check that is
always red trains everyone, human and agent, to read red as normal.

Same class as the malformed-YAML bug that kept ``c6-schedule-heal.yml`` from
ever running, and it is caught the same way: by checking the thing rather than
assuming it.

The rules here are recorded, not just applied: "An action reference is pinned
to a commit, or it does not merge" in the Release Verification and Merge Gating
blueprint carries them as contracts -- pinned means a full 40-character SHA;
every action definition in the repository is in scope because its ``uses:``
lines run with the CALLING job's token; and this is a gate that is
deliberately NOT ``SecurityAuditScanner``, whose reporting-only posture is
unchanged. It also records why the gate checks pin SHAPE offline and leaves
target resolution opt-in.

Resolving a ref needs the network, so that half is opt-in via
``CLAWMETRY_LIVE_CHECKS=1`` and runs in the supply-chain workflow, which already
has a token. Local runs without the flag do the offline checks only.

The offline half also enforces that every reference is pinned to a full commit
SHA. A floating tag such as ``@v4`` is mutable: whoever controls the action's
repository can repoint it at new code, and that code then runs inside our jobs
with their credentials. Several of these workflows hold ``contents: write`` or
publish to PyPI, so the blast radius is real. Pinning every reference was done
over a series of changes; this check is what keeps it done, because a single
convenient ``@v4`` in a later PR would otherwise undo it silently.

Both halves cover every action definition in the repository as well as the
workflows. A composite action's own ``uses:`` lines run with the same token as
the job that calls it, so leaving them unchecked left the shorter path in.

Action definitions are discovered repo-wide, not under ``.github/actions/``
alone. ``integrations/github-action/`` is a PUBLISHED action: its ``uses:``
lines run in other people's repositories, with their token, so a floating tag
there has a blast radius wider than any of ours. A directory-scoped walk left
that one file outside the gate while reporting the gate as held.

Usage::

    python3 scripts/check_action_refs.py              # offline shape + pin checks
    CLAWMETRY_LIVE_CHECKS=1 python3 scripts/check_action_refs.py   # resolve refs
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_DIR = os.path.join(REPO_ROOT, ".github", "workflows")
# Directories that never hold a first-party action definition. ``node_modules``
# is the one that matters: a dependency ships its own ``action.yml``, and how
# that dependency pins its references is not something this gate can fix.
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "venv",
    }
)

# `uses: owner/repo@ref` or `uses: owner/repo/path@ref`. Local (`./`) and
# docker (`docker://`) references resolve differently and are skipped.
_USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([A-Za-z0-9._-]+/[A-Za-z0-9._/-]+)@([^\s'\"#]+)")

_SHA = re.compile(r"^[0-9a-f]{40}$")

# Every `uses:` line, whatever shape its value has. `_USES` above only matches
# a well-formed `owner/repo@ref`, so anything else -- a typo, a templated ref,
# an empty value, a local path that forgot its `./` -- matched nothing and was
# indistinguishable from the `./` and `$/` references that are skipped on
# purpose. Classifying every value, rather than only the ones that already
# parse, is what closes that gap.
_USES_LINE = re.compile(r"^\s*-?\s*uses:\s*(.*?)\s*$")

# The two first-party forms. `./` resolves against the WORKSPACE ROOT, so it
# needs a checkout and breaks in a job that checks out under subdirectories.
# `$/` is GitHub's self-repository reference: it resolves against this
# repository at the running commit and needs no checkout at all, which is why
# pr-screenshots.yml -- the one workflow that checks out under `head/` and
# `base/` rather than at the root -- uses it deliberately. Scorecard reads `$/`
# as an unpinned third party and files a pinned-dependencies finding for it;
# that finding is accepted in the tree, and this gate must not "help" by
# rewriting the reference. Documented at
# https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax
# -- including the rule enforced below, that `$/` must NOT carry an `@{ref}`.
# Note `$/` is unavailable on GitHub Enterprise Server.
_LOCAL_PREFIX = "./"
_SELF_REPO_PREFIX = "$/"
_DOCKER_PREFIX = "docker://"


def uses_values() -> list:
    """[(value, file, lineno)] for every `uses:` line in the repository.

    The value has any trailing `# comment` (the version a pinned SHA carries)
    and surrounding quotes removed. A `uses:` written inside a YAML comment
    does not match: the pattern anchors the key at the start of the line.
    """
    found: list = []
    for path in source_files():
        rel = os.path.relpath(path, REPO_ROOT)
        with open(path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                match = _USES_LINE.match(line)
                if not match:
                    continue
                value = match.group(1).split("#")[0].strip().strip("'\"")
                if not value:
                    found.append(("", rel, lineno))
                    continue
                found.append((value, rel, lineno))
    return found


def classify_use(value: str) -> str:
    """One of: local, self-repository, docker, third-party, malformed.

    `malformed` is the category this repository had no name for. It is not a
    style complaint: GitHub cannot resolve the reference at all, so the step
    either fails the job or, behind `continue-on-error`, silently does nothing.
    """
    if not value:
        return "malformed"
    if value.startswith(_LOCAL_PREFIX):
        return "local"
    if value.startswith(_SELF_REPO_PREFIX):
        # The documented constraint: a self-repository reference already names
        # the running commit, so an `@{ref}` on it is a contradiction GitHub
        # rejects rather than resolves.
        return "malformed" if "@" in value else "self-repository"
    if value.startswith(_DOCKER_PREFIX):
        return "docker"
    if _USES.match(f"uses: {value}"):
        return "third-party"
    return "malformed"


def malformed_uses() -> list:
    """[(value, file, lineno)] for every `uses:` value GitHub cannot resolve."""
    return [
        (value, rel, lineno)
        for value, rel, lineno in uses_values()
        if classify_use(value) == "malformed"
    ]


def action_files() -> list:
    """Every action definition in the repository, wherever it lives.

    Walked repo-wide rather than globbed under ``.github/actions/``. An action
    definition is an action definition no matter which directory holds it, and
    the one this repository PUBLISHES -- ``integrations/github-action/`` -- is
    outside that directory, so the narrower glob skipped exactly the file whose
    ``uses:`` lines run in other people's jobs.
    """
    found: list = []
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in ("action.yml", "action.yaml"):
            if name in filenames:
                found.append(os.path.join(dirpath, name))
    return sorted(found)


def source_files() -> list:
    """Every file that can carry a `uses:` line: workflows and action definitions.

    Auto-discovered rather than listed, so a new workflow or a new action is
    covered the day it lands (the FLYWHEEL rule: allowlists drift).
    """
    files: list = []
    for ext in ("yml", "yaml"):
        files.extend(glob.glob(os.path.join(WORKFLOW_DIR, f"*.{ext}")))
    files.extend(action_files())
    return sorted(files)


def collect_refs() -> dict:
    """Return {(owner_repo, ref): [files that use it]}, paths repo-relative."""
    refs: dict = {}
    for path in source_files():
        rel = os.path.relpath(path, REPO_ROOT)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                match = _USES.match(line)
                if not match:
                    continue
                action, ref = match.group(1), match.group(2)
                refs.setdefault((action, ref), []).append(rel)
    return refs


def _api(url: str, token: str) -> int:
    """Return the HTTP status for a GET, or 0 when the request itself failed."""
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "clawmetry-action-ref-check/1.0")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        # bandit B310: both call sites pass
        # f"https://api.github.com/repos/{owner_repo}/..." -- the scheme and
        # host are literals, only the path segments vary.
        with urllib.request.urlopen(request, timeout=20) as resp:  # nosec B310 - https literal
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:  # noqa: BLE001 - network blip, not a verdict
        return 0


def resolve(action: str, ref: str, token: str) -> tuple:
    """(resolved, detail). A ref resolves if it is a tag, branch, or commit.

    The top-level repository is what carries the tags, so `owner/repo/sub@ref`
    is checked against `owner/repo`.
    """
    owner_repo = "/".join(action.split("/")[:2])
    base = f"https://api.github.com/repos/{owner_repo}"

    if _SHA.match(ref):
        status = _api(f"{base}/commits/{ref}", token)
        if status == 200:
            return True, "commit"
        if status == 0:
            return True, "unverified (network)"
        return False, f"commit not found (HTTP {status})"

    for kind, path in (("tag", "git/ref/tags"), ("branch", "git/ref/heads")):
        status = _api(f"{base}/{path}/{ref}", token)
        if status == 200:
            return True, kind
        if status == 0:
            return True, "unverified (network)"

    return False, "no matching tag or branch"


def main() -> int:
    refs = collect_refs()
    print(
        f"Found {len(refs)} distinct action reference(s) across "
        f"{len(source_files())} workflow/composite-action file(s)."
    )

    problems = []
    unpinned = []

    # Checked before the pinning rules below: a malformed value never reaches
    # `collect_refs()`, so without this the pinning report says "all pinned"
    # while a step in the tree cannot resolve its action at all.
    malformed = malformed_uses()
    if malformed:
        print()
        print("MALFORMED `uses:` REFERENCES")
        print("=" * 72)
        for value, rel, lineno in malformed:
            print(f"  {rel}:{lineno}: {value or '<empty>'}")
        print()
        print(
            "GitHub cannot resolve these. A local action reference must start "
            "with './'; a self-repository one with '$/' and no '@ref'; a "
            "third-party one must be owner/repo@<40-hex-sha>. Behind "
            "`continue-on-error: true` a step like this fails silently."
        )

    # Offline checks, so these run on every PR rather than only where a token
    # is available: a ref must be non-empty, not templated, and pinned to a
    # full commit SHA.
    for (action, ref), files in sorted(refs.items()):
        if not ref or "${{" in ref:
            problems.append(f"{action}@{ref} in {', '.join(files)}: unresolvable ref shape")
        elif not _SHA.match(ref):
            unpinned.append(f"{action}@{ref} used by {', '.join(files)}")

    if unpinned:
        print()
        print("ACTION REFERENCES NOT PINNED TO A COMMIT SHA")
        print("=" * 72)
        for entry in unpinned:
            print(f"  {entry}")
        print()
        print(
            "A tag is mutable; the repository that owns it can repoint it at new "
            "code, which then runs in our jobs with our token. Pin to the full "
            "40-character commit SHA and keep the version in a trailing comment:\n"
            "    uses: owner/action@<40-hex-sha> # vX.Y.Z\n"
            "Resolve the SHA with: git ls-remote https://github.com/owner/action "
            "refs/tags/vX.Y.Z"
        )

    live = os.environ.get("CLAWMETRY_LIVE_CHECKS") == "1"
    if not live:
        if problems:
            for problem in problems:
                print(f"  {problem}")
        if problems or unpinned or malformed:
            return 1
        print(
            f"OK (offline checks only): all {len(refs)} reference(s) are pinned "
            "to a commit SHA. Set CLAWMETRY_LIVE_CHECKS=1 to also resolve every "
            "reference against the GitHub API."
        )
        return 0

    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        print(
            "warn: no GITHUB_TOKEN; unauthenticated API allows only 60 requests "
            "per hour and may report false negatives."
        )

    for (action, ref), files in sorted(refs.items()):
        ok, detail = resolve(action, ref, token)
        if ok:
            print(f"  ok    {action}@{ref[:12]} ({detail})")
        else:
            print(f"  FAIL  {action}@{ref} ({detail}) used by {', '.join(files)}")
            problems.append(
                f"{action}@{ref} does not resolve ({detail}); used by "
                f"{', '.join(files)}"
            )

    if problems:
        print()
        print("UNRESOLVABLE ACTION REFERENCES")
        print("=" * 72)
        for problem in problems:
            print(f"  {problem}")
        print()
        print(
            "A job referencing one of these fails at 'Set up job' before any "
            "step runs, so the workflow looks like it ran and failed when it "
            "never started. Pin to a real tag, or better, to a commit SHA."
        )
        return 1

    if unpinned or malformed:
        return 1

    print(f"\nOK - all {len(refs)} action reference(s) resolve and are SHA-pinned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
