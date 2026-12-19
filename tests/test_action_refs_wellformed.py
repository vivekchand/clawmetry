"""Every `uses:` reference must be one GitHub can actually resolve.

``tests/test_action_refs_pinned.py`` checks that a third-party reference is
pinned to a commit SHA. It cannot see a reference that does not parse as one:
the shared ``_USES`` pattern matches ``owner/repo@ref`` and nothing else, so a
value that is none of the valid shapes matched no rule at all and was skipped
exactly as a deliberate ``./`` or ``$/`` reference is skipped. The pinning
report then says "all pinned" while a step in the tree cannot resolve its
action, and behind ``continue-on-error: true`` that step silently does nothing
-- the "control that quietly does nothing" shape CLAUDE.md calls out.

There are four valid shapes, and the distinction between the first two is load
bearing rather than cosmetic:

``./path``
    Resolves against the WORKSPACE ROOT, so it needs a checkout and does not
    work in a job that checks the repository out under subdirectories.
``$/path``
    GitHub's self-repository reference: resolves against this repository at the
    running commit, needs no checkout, and must NOT carry an ``@{ref}``.
    ``pr-screenshots.yml`` uses it deliberately because it checks out under
    ``head/`` and ``base/`` rather than at the root, so ``./`` would not
    resolve there. Scorecard reads ``$/`` as an unpinned third party and files
    a pinned-dependencies finding for it; that finding is accepted in the tree
    on purpose. This gate must therefore NOT treat ``$/`` as a defect -- a gate
    that pushed it to ``./`` would trade an accepted finding for a broken job.
    Unavailable on GitHub Enterprise Server.
``docker://image``
``owner/repo@ref``

Anything else -- a local path that forgot its ``./``, a ``$/`` carrying an
``@ref``, an expression, an empty value -- is malformed. The rule is about
*resolvability*, not style, which is why it is a hard failure rather than a
report.

Reference: https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax
"""
from __future__ import annotations

import os
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import check_action_refs  # noqa: E402


def test_repo_has_uses_lines_to_check():
    """Guard the guard: a discovery bug would make the check below vacuous."""
    values = check_action_refs.uses_values()
    assert values, (
        "No `uses:` lines found at all. The workflows certainly have some, so "
        "uses_values() is not discovering files."
    )


def test_no_malformed_uses_references():
    """The ratchet. Every `uses:` value is one of the four resolvable shapes."""
    malformed = check_action_refs.malformed_uses()
    assert not malformed, (
        "These `uses:` values are not references GitHub can resolve:\n  "
        + "\n  ".join(
            f"{rel}:{lineno}: {value or '<empty>'}" for value, rel, lineno in malformed
        )
        + "\nA local reference must start with './'; a self-repository one with "
        "'$/' and no '@ref'; a third-party one must be owner/repo@<40-hex-sha>. "
        "Anything else fails at 'Set up job' -- or, behind "
        "`continue-on-error: true`, silently does nothing."
    )


def test_self_repository_reference_is_not_reported_as_a_defect():
    """`$/` is deliberate in pr-screenshots.yml; this gate must leave it alone.

    Pinned here because the obvious "fix" is wrong twice over: that job has no
    root checkout for `./` to resolve against, and `./head/...` would address
    the PR head rather than the merge commit `$/` resolves to. A future change
    that folds `$/` into the malformed bucket breaks the job it is protecting.
    """
    values = [v for v, _, _ in check_action_refs.uses_values()]
    self_refs = [v for v in values if v.startswith("$/")]
    if not self_refs:
        pytest.skip("repository currently has no self-repository references")
    for value in self_refs:
        assert check_action_refs.classify_use(value) == "self-repository", (
            f"{value} is a valid self-repository reference and must not be "
            "reported as malformed."
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("./.github/actions/setup-openclaw", "local"),
        ("./integrations/github-action", "local"),
        # The form pr-screenshots.yml depends on.
        ("$/.github/actions/setup-openclaw", "self-repository"),
        # Documented constraint: a self-repository ref already names the commit.
        ("$/.github/actions/setup-openclaw@v1", "malformed"),
        ("docker://alpine:3.20", "docker"),
        ("actions/checkout@" + "a" * 40, "third-party"),
        # An unpinned tag is well-formed; test_action_refs_pinned.py owns it.
        ("actions/checkout@v4", "third-party"),
        # A reusable workflow reference carries a path before the `@`.
        ("owner/repo/.github/workflows/w.yml@" + "b" * 40, "third-party"),
        # A local path missing its './' prefix is not local to GitHub.
        (".github/actions/setup-openclaw", "malformed"),
        # An expression cannot be pinned or resolved offline.
        ("${{ matrix.action }}", "malformed"),
        ("", "malformed"),
    ],
)
def test_classify_use(value, expected):
    """Pin the classifier itself, so the ratchet cannot be loosened silently."""
    assert check_action_refs.classify_use(value) == expected
